"""One bounded, audited branch recovery with source-specific quarantine.

After draining starts, an exception leaves persistent workload holds.
Preflight rejection changes no workload state. There is no reboot path,
counter clearing, live BAR writing, firmware write, or reset retry loop.
"""
import fcntl,hashlib,json,os,re,signal,subprocess,time,traceback
from pathlib import Path
from policy import workload_subset
from enrollment_config import metadata_complete

ROOT=Path('/sys/bus/pci/devices')
STATE=Path('/var/lib/lab-gpu-recover')
BDF=re.compile(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]')

def read(path):
 try:return Path(path).read_text().strip()
 except OSError:return None
def atomic(path,value):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 tmp=path.with_suffix(path.suffix+'.tmp')
 with tmp.open('w') as f:
  os.chmod(tmp,0o600);f.write(json.dumps(value,indent=2)+'\n');f.flush();os.fsync(f.fileno())
 os.replace(tmp,path)
 fd=os.open(path.parent,os.O_RDONLY)
 try:os.fsync(fd)
 finally:os.close(fd)
def pci():
 return {p.name:{'vendor':read(p/'vendor'),'device':read(p/'device'),'class':read(p/'class'),'resource':read(p/'resource'),'driver':(p/'driver').resolve().name if (p/'driver').exists() else None,'path':str(p.resolve())} for p in ROOT.iterdir()}
def aer():return {str(p):read(p) for p in ROOT.glob('*/aer_*') if p.is_file()}
def assigned(v):return v[0]>0 and v[1]>=v[0] and v[2]&0x200 and not v[2]&(0x20000000|0x10000000)

def preserve_weights_store(w, unit, state):
 """Leave only the enrolled CPU file server out of the GPU service drain."""
 spec=w.e.get('switch_fence',{})
 pins=spec.get('cpu_weights_store')
 if unit!='disc-weights-store.service' or not pins or state['ActiveState']!='active':return False
 assert spec.get('per_gpu') and spec.get('live_first') and not spec.get('idle_guard')
 fields='FragmentPath,DropInPaths,NeedDaemonReload,MainPID,ControlGroup,User,ActiveState'
 props=dict(s.split('=',1) for s in w.run(['systemctl','show',unit,'--property='+fields]).splitlines())
 group='/system.slice/'+unit
 pid=props['MainPID']
 assert props['ActiveState']=='active' and props['NeedDaemonReload']=='no' and props['User']=='ubuntu'
 assert props['ControlGroup']==group and pid.isdigit() and int(pid)>1
 proc=Path('/proc')/pid
 exe=(proc/'exe').resolve(strict=True)
 assert exe==Path('/usr/bin/python3').resolve(strict=True) and props['FragmentPath']=='/etc/systemd/system/'+unit
 assert {props['FragmentPath'],*props['DropInPaths'].split(),str(exe)}==set(pins)
 for name,digest in pins.items():
  p=Path(name)
  assert p.resolve(strict=True)==p and p.stat().st_uid==0 and not p.stat().st_mode&0o022
  assert hashlib.sha256(p.read_bytes()).hexdigest()==digest,'Weights server registration changed'
 assert read(proc/'cgroup')=='0::'+group and read('/sys/fs/cgroup'+group+'/cgroup.procs').split()==[pid]
 assert (proc/'cmdline').read_bytes().split(b'\0')==[b'/usr/bin/python3',b'-m',b'http.server',b'8088',b'--bind',b'0.0.0.0',b'--directory',b'/mnt/nvme0/weights-store',b'']
 assert not any(os.readlink(fd).startswith(('/dev/nvidia','/dev/dri/','/dev/switchtec')) for fd in (proc/'fd').iterdir())
 assert (proc/'exe').resolve(strict=True)==exe
 return True

class Executor:
 def __init__(self,enrollment,plan,canary=False):
  self.e=enrollment;self.plan=plan;self.canary=canary
  self.w=STATE/('attempt-'+str(time.time_ns()));self.w.mkdir(parents=True,mode=0o700)
  self.r={'started':time.time(),'passed':False,'phase':'created','plan':plan,'canary':canary,'commands':[]}
  self.save()
 def save(self):atomic(self.w/'result.json',self.r)
 def phase(self,name):self.r['phase']=name;self.save();print(name,flush=True)
 def run(self,args,timeout=45,check=True):
  entry={'time':time.time(),'args':list(map(str,args)),'state':'started'};self.r['commands'].append(entry);self.save()
  try:
   p=subprocess.run(['timeout','-k','3',str(timeout),*map(str,args)],capture_output=True,text=True,timeout=timeout+6)
   # Docker metadata is already captured in the private workload snapshot.
   output='' if list(args[:2])==['docker','inspect'] else p.stdout
   entry.update(state='finished',rc=p.returncode,out=output,err=p.stderr);self.save()
   if check and p.returncode:raise RuntimeError(json.dumps(entry))
   return p.stdout.strip()
  except subprocess.TimeoutExpired:
   entry.update(state='timed_out');self.save();raise
 def identity(self):
  assert read('/sys/class/dmi/id/product_uuid')==self.e['host_uuid']
  assert read('/proc/sys/kernel/random/boot_id')==self.e['boot']
 def write(self,p):self.identity();self.run(['python3','-c','import pathlib,sys;pathlib.Path(sys.argv[1]).write_text("1\\n")',str(p)],60)
 def reg(self,port,offset):
  v=self.run(['setpci','-s',port,'CAP_EXP+'+offset+'.w'],10)
  assert re.fullmatch('[0-9a-fA-F]{4}',v) and v.lower()!='ffff';return int(v,16)
 def config_valid(self,bdf):
  try:
   with (ROOT/bdf/'config').open('rb') as f:c=f.read(64)
   return len(c)==64 and c[:2]!=b'\xff\xff' and (read(ROOT/bdf/'class')!='0x060400' or c[0x19]!=0)
  except OSError:return False
 def start_kernel_log_window(self,*,admission_nvme=None):
  self.admission_nvme=admission_nvme
  log=self.run(['journalctl','-b','-n','1','--show-cursor','--no-pager'],30)
  cursors=re.findall(r'^-- cursor: (.+)$',log,re.M)
  assert len(cursors)==1,'Cannot delimit recovery kernel evidence'
  self.r['kernel_log_cursor']=cursors[0];self.save()
 def check_kernel_log_window(self):
  log=self.run(['journalctl','-k','-b','--after-cursor='+self.r['kernel_log_cursor'],'--no-pager','-o','cat'],30,False)
  result=self.r['commands'][-1]
  assert result['rc']==0 or (result['rc']==1 and log=='-- No entries --' and not result['err'].strip()), 'Kernel journal query failed'
  assert not re.search(r'LAB_REBOOT required=1|NVRM: Xid|DPC: containment|Uncorrected|device recovery failed|RmInitAdapter.*fail|BUG:|BUG uvm_gpu_chunk|Objects remaining on __kmem_cache_shutdown|Slab cache still has objects|Oops:|UBSAN:|WARNING: (?:CPU:|mm/sl(?:ub|ab_common)\.c:)',log,re.I),log
  errors=[line for line in log.splitlines() if re.search(r'I/O error',line,re.I)]
  if errors:
   # Managed workloads keep the original all-device I/O veto. GPU-only
   # validation may account for an explicitly separate NVMe controller.
   bdf=getattr(self,'admission_nvme',None)
   if not bdf:
    guard=getattr(self,'e',{}).get('switch_fence',{}).get('idle_guard',{})
    if guard.get('offline_mount'):
     from live_switch import verify_idle
     verify_idle(self)
     bdf=guard['nvme_bdf']
   assert bdf,log
   from storage_guard import attributable
   assert all(attributable(line,self.e,bdf) for line in errors),log
   self.r['separate_storage_errors']={'controller':bdf,'messages':errors}
   self.save()
 def gpu(self):
  value=self.run(['nvidia-smi','--query-gpu=uuid,pci.bus_id,gpu_recovery_action,pcie.link.width.current','--format=csv,noheader,nounits'],30)
  g={}
  for line in value.splitlines():
   u,b,a,w=map(str.strip,line.split(','))
   assert u not in g,'Duplicate NVIDIA UUID'
   if w in ('N/A','[N/A]') and a in ('Reset','Reboot'):w='0'
   g[u]={'bdf':b[-12:].lower(),'action':a,'width':int(w)}
  return g
 def resource_check(self,gpus):
  if self.e.get('switch_fence',{}).get('downstream_rebuild') is True:
   from downstream import audit
   audit(self.e,gpus)
  allocations=[]
  for u,g in gpus.items():
   p=ROOT/g['bdf'];assert self.config_valid(p.name)
   bars=[tuple(int(x,16) for x in l.split()) for l in read(p/'resource').splitlines()]
   baseline=[tuple(int(x,16) for x in l.split()) for l in self.e['pci'][p.name]['resource'].splitlines()]
   for index,bar in enumerate(bars[:2]):
    assert assigned(bar),(p.name,bar)
    assert assigned(baseline[index]) and bar[1]-bar[0]>=baseline[index][1]-baseline[index][0],(p.name,index,'GPU BAR capacity shrank')
    assert all(bar[1]<start or end<bar[0] for start,end in allocations),(p.name,index,'GPU BAR allocations overlap')
    allocations.append(bar[:2])
    for parent in p.resolve().parents:
     if not BDF.fullmatch(parent.name):continue
     assert self.config_valid(parent.name)
     wins=[tuple(int(x,16) for x in l.split()) for l in read(parent/'resource').splitlines()][7:]
     assert any(assigned(w) and bool(w[2]&0x2000)==bool(bar[2]&0x2000) and w[0]<=bar[0]<=bar[1]<=w[1] for w in wins),(p.name,parent.name)
 def services(self):
  result={}
  # A service description can contain blank lines and unit-like text.
  units=json.loads(self.run(['systemctl','list-units','--all','--plain','--no-legend','--output=json']))
  for row in units:
   u=row['unit']
   if u.endswith(('.service','.timer','.path','.socket')) and (u.startswith(('disc-','nvidia','brigid','dcgm','snap.dcgm','lab-pcie-watch','switchtec-fleet-recorder','barfix139-')) or u in ('docker.service','docker.socket','install-p2p-kernel.service','geforce-gds-verify.service') or u in [x['unit'] for x in self.e.get('native_units',[])] or u in self.e.get('recorder_units',[])):
    result[u]=dict(x.split('=',1) for x in self.run(['systemctl','show',u,'-p','LoadState','-p','ActiveState','-p','SubState','-p','UnitFileState']).splitlines())
    if preserve_weights_store(self,u,result[u]):del result[u]
  if self.e.get('retained_quarantine_sha256') and self.e.get('switch_fence',{}).get('per_gpu'):
   # Already protected inactive launchers stay under their original guard.
   for name in list(result):
    file=Path('/etc/systemd/system')/(name+'.d')/'98-lab-gpu-recover.conf'
    if read(file)=='[Unit]\nConditionPathExists=!/var/lib/lab-gpu-recover/QUARANTINE':
     assert result[name]['ActiveState'] in ('inactive','failed') and (STATE/'QUARANTINE').is_file()
     assert hashlib.sha256((STATE/'QUARANTINE').read_bytes()).hexdigest()==self.e['retained_quarantine_sha256']
     del result[name]
  return result
 @staticmethod
 def binding(c):
  env=dict(x.split('=',1) for x in (c['Config'].get('Env') or []) if '=' in x)
  value=env.get('NVIDIA_VISIBLE_DEVICES')
  req=c['HostConfig'].get('DeviceRequests') or []
  devices=c['HostConfig'].get('Devices') or []
  if c['HostConfig'].get('Privileged') or any('nvidia' in str(x).lower() for x in devices):return None
  requested=[]
  for r in req:
   ids=r.get('DeviceIDs') or []
   if not ids or r.get('Count',0) or not all(x.startswith('GPU-') for x in ids):return None
   requested.extend(ids)
  if value is not None:
   values=[] if value in ('none','void','') else value.split(',')
   if not all(v.startswith('GPU-') for v in values):return None
   if req and set(requested)!=set(values):return None
   return values
  if req:return requested
  if c['HostConfig'].get('Runtime')=='nvidia':return None
  return []
 def guard(self,unit,marker):
  p=Path('/etc/systemd/system')/(unit+'.d')/'98-lab-gpu-recover.conf'
  text='[Unit]\nConditionPathExists=!'+str(marker)+'\n'
  if p.exists():assert p.read_text()==text
  else:p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
  self.r.setdefault('guards',{})[unit]={'path':str(p),'text':text};self.save()
 def validate_isolations(self,boot_policy=False):
  spec=self.e.get('switch_fence',{})
  for item in spec.get('empty_ports',[]):
   port=ROOT/item['port']
   assert spec.get('per_gpu') and BDF.fullmatch(port.name)
   assert str(port.resolve())==item['path'] and read(port/'vendor')=='0x11f8' and read(port/'device')=='0x4052'
   assert port.name not in self.e['ports'] and self.config_valid(port) and (self.reg(port.name,'02')>>4)&15==6
   assert read(port/'current_link_width')=='0', 'Previously empty port has an active link'
   assert not any(port.resolve() in p.resolve().parents for p in ROOT.iterdir()), 'Previously empty port is populated'
  connections=self.e.get('isolated_connections',[])
  if boot_policy and connections:
   flags=[v.split('=',1)[1] for v in read('/proc/cmdline').split() if v.startswith('lab_gpu_isolate=')]
   assert len(flags)==1 and {v['port'] for v in connections}<=set(flags[0].split(',')), 'Persistent isolation missing from boot command line'
  for item in connections:
   port=ROOT/item['port'];assert BDF.fullmatch(port.name)
   assert read(port/'vendor')=='0x11f8' and read(port/'device')=='0x4052'
   assert str(port.resolve())==item['path'], 'Isolation topology changed'
   if self.e.get('resumed_fence') and item.get('gpu_uuid')==self.e['resumed_fence']['uuid']:
    from auto_rearm import verify_boot_pin
    assert item['gpu_uuid'] not in self.e['gpus'] and port.name not in self.e['ports']
    assert port.name==self.e['offline'][item['gpu_uuid']]['port']
    assert self.config_valid(port.name) and (self.reg(port.name,'02')>>4)&15==6
    verify_boot_pin(self.e)
    continue
   assert self.reg(port.name,'10')&0x10, 'Isolated connection is enabled'
   assert not [p for p in ROOT.iterdir() if port.resolve() in p.resolve().parents], 'Isolated connection has children'
   assert item['gpu_uuid'] not in self.e.get('gpus',{}), 'Isolated GPU was admitted'
 def approved_module_blocks(self):
  result={}
  for item in self.e.get('module_admission_blocks',[]):
   p=Path(item['path']);assert p.is_absolute() and p.is_file()
   assert hashlib.sha256(p.read_bytes()).hexdigest()==item['sha256'], 'Module admission policy changed'
   assert read(item['ready_file'])==self.e['boot'], 'Boot admission validation is incomplete'
   result[str(p)]=item
  return result
 def preflight_workloads(self):
  self.phase('capturing')
  self.r['docker_running']=self.run(['systemctl','show','docker.service','-p','ActiveState','--value'])=='active'
  if 'idle_guard' in self.e.get('switch_fence',{}):assert not self.r['docker_running'], 'Idle host changed role'
  ids=self.run(['docker','ps','-aq','--no-trunc']).splitlines() if self.r['docker_running'] else []
  cs=json.loads(self.run(['docker','inspect',*ids],90,False)) if ids else []
  running=self.run(['docker','ps','-q','--no-trunc']).splitlines() if self.r['docker_running'] else []
  self.r['uninspectable_stopped_container_ids']=metadata_complete(ids,running,cs)
  assert not any(c['State']['Running'] and c['HostConfig'].get('AutoRemove') and self.binding(c)!=[] for c in cs), 'AutoRemove GPU jobs need a restart adapter'
  self.r['containers']=[{'id':c['Id'],'name':c['Name'],'running':c['State']['Running'],'health':c['State'].get('Health',{}).get('Status'),'policy':c['HostConfig']['RestartPolicy'],'gpu_uuids':self.binding(c)} for c in cs]
  atomic(self.w/'containers.private.json',cs);self.save()
  # CPU containers keep their processes, policies and daemon. A final fuser
  # check still refuses teardown if an unclassified process holds a device.
  self.r['cpu_kept']=[c['id'] for c in self.r['containers'] if c['running'] and c['gpu_uuids']==[] and 'decider' not in c['name']]
  native={}
  for item in self.e.get('native_units',[]):
   u=item['unit'];assert re.fullmatch(r'[A-Za-z0-9_.@:-]+\.service',u)
   for key in ('fragment','executable'):
    path=Path(item[key]);assert path.is_absolute() and path.is_file()
    assert hashlib.sha256(path.read_bytes()).hexdigest()==item[key+'_sha256'], 'Native service changed since enrollment'
   props=dict(x.split('=',1) for x in self.run(['systemctl','show',u,'-p','ControlGroup','-p','FragmentPath']).splitlines())
   assert props['FragmentPath']==item['fragment']
   native[u]=props['ControlGroup']
  self.r['native_units']=native;self.save()
  self.native_jobs=None
  if self.e.get('native_job_adapters'):
   from native_jobs import NativeJobs
   owned=getattr(self,'native_hold',None) if self.e.get('switch_fence',{}).get('native_rearm') else None
   self.native_jobs=NativeJobs(self.e['native_job_adapters'],self.w,owned)
   # After operator review all native holds can be removed together. Require
   # fresh ownership verification for the next fault, never during rearming.
   if owned and self.plan['action'] in ('recover_gpu','recover_switch') and self.native_jobs.unheld():
    self.native_jobs.owned_hold=None
   self.native_jobs.verify();self.native_jobs.inspect_all()
  jobs=self.run(['nvidia-smi','--query-compute-apps=pid,gpu_uuid','--format=csv,noheader'],30)
  for line in jobs.splitlines():
   pid=line.split(',')[0].strip()
   assert pid.isdigit(), 'GPU process enumeration failed'
   if self.native_jobs and self.e.get('switch_fence',{}).get('native_rearm'):
    self.native_jobs.match(int(pid))
    continue
   group=read(Path('/proc')/pid/'cgroup')
   assert group is None or any(cid in group for cid in running) or any(v and any(line.split(':',2)[-1]==v or line.split(':',2)[-1].startswith(v+'/') for line in group.splitlines()) for v in native.values()) or (self.native_jobs and self.native_jobs.match(int(pid))),'Native GPU jobs require a registered service adapter'
  approved=self.approved_module_blocks()
  for folder in ('/etc/modprobe.d','/run/modprobe.d'):
   for path in Path(folder).glob('*.conf'):
    if re.search(r'^\s*install\s+nvidia(?:_uvm|_fs)?\s',path.read_text(),re.M):
     assert str(path) in approved, 'Existing NVIDIA module admission block requires manual recovery'
  return cs
 def capture_and_drain(self,before_drain=None):
  containers=self.preflight_workloads()
  self.r['services']=self.services();self.r['pci_before']=pci();self.r['aer_before']=aer();self.save()
  self.run(['journalctl','-k','-b','--no-pager','-n','3000'],40)
  if before_drain:before_drain(containers)
  self.r['drain_started']=True
  if getattr(self,'native_jobs',None):
   reusing_hold=self.native_jobs.owned_hold is not None
   self.r['native_hold']=self.native_jobs.hold()
   self.save()
  self.phase('draining');(STATE/'HOLD').write_text('One recovery attempt in progress; do not auto-rearm.\n')
  for u,s in self.r['services'].items():
   if s['LoadState']=='loaded' and not s['UnitFileState'].startswith('masked'):self.guard(u,STATE/'HOLD')
  self.run(['systemctl','daemon-reload'])
  for u,s in sorted(self.r['services'].items(),key=lambda x:0 if x[0].endswith(('.timer','.path')) else 1):
   if u not in ('docker.service','docker.socket') and s['ActiveState'] in ('active','activating'):self.run(['systemctl','stop',u],135 if u=='sisc-node.service' else 65)
  if before_drain and not self.r.get('docker_running',True):
   from live_switch import verify_idle
   verify_idle(self)
  elif before_drain:
   # SISC may already have removed its own workers while stopping.
   current=set(self.run(['docker','ps','-q','--no-trunc']).splitlines())
   assert current<={c['id'] for c in self.r['containers'] if c['running']}, 'New containers during drain'
   managed=sorted(current-set(self.r['cpu_kept']))
   if getattr(self,'native_jobs',None):assert not managed,'Unexpected container during native drain'
   if managed:self.run(['docker','stop','--time','60',*managed],90)
  else:self.stop_containers()
  if self.r.get('docker_running',True):assert set(self.run(['docker','ps','-q','--no-trunc']).splitlines())==set(self.r.get('cpu_kept',[]))
  self.stop_native_children()
  if getattr(self,'native_jobs',None):
   self.native_jobs.inspect_all()
   for line in self.run(['nvidia-smi','--query-compute-apps=pid,gpu_uuid','--format=csv,noheader'],30).splitlines():self.native_jobs.match(int(line.split(',')[0]))
   if reusing_hold and self.native_jobs.rows:
    raise AssertionError('Native work returned while held')
   self.native_jobs.drain()
   self.native_jobs.verify_hold()
  self.ensure_devices_idle()
 def stop_containers(self):
  for c in self.r['containers']:
   if c['id'] not in self.r.get('cpu_kept',[]) and c['policy']['Name']!='no':self.run(['docker','update','--restart=no',c['id']],25)
  for c in sorted(self.r['containers'],key=lambda c:0 if 'decider' in c['name'] else 1):
   if c['running'] and c['id'] not in self.r.get('cpu_kept',[]):self.run(['docker','stop','--time','60',c['id']],90)
 def ensure_devices_idle(self):
  devices=[str(p) for p in Path('/dev').glob('nvidia*') if p.is_char_device()]+[str(p) for p in Path('/dev').glob('switchtec*')]
  if getattr(self,'native_jobs',None):
   readers=self.run(['fuser',*devices],20,False)
   self.native_jobs.pause_dashboard_readers([int(p) for p in readers.split() if p.isdigit()])
  self.run(['fuser','-v',*devices],20,False);last=self.r['commands'][-1]
  assert last['rc']==1 and not last['out'].strip() and not last['err'].strip(),'GPU or switch management users remain'
 def stop_native_children(self):
  for unit,group in self.r.get('native_units',{}).items():
   if not group:continue
   managed=(self.e.get('switch_fence',{}).get('live_first') is True and
            unit=='sisc-node.service' and group=='/sisc.slice/sisc-node.service')
   assert managed or (group.startswith('/system.slice/') and '..' not in group)
   path=Path('/sys/fs/cgroup')/group.lstrip('/')
   for file in path.rglob('cgroup.procs'):
    for value in file.read_text().split():
     pid=int(value)
     try:
      fd=os.pidfd_open(pid)
      try:
       current=read(Path('/proc')/str(pid)/'cgroup') or ''
       assert any(l.split(':',2)[-1]==group or l.split(':',2)[-1].startswith(group+'/') for l in current.splitlines())
       signal.pidfd_send_signal(fd,signal.SIGTERM)
      finally:os.close(fd)
     except ProcessLookupError:pass
   deadline=time.monotonic()+60
   while any(f.read_text().strip() for f in path.rglob('cgroup.procs')):
    assert time.monotonic()<deadline,'Native service workers did not stop';time.sleep(1)
 def unload_driver(self):
  assert not any(self.e.get('switch_fence',{}).get(key) for key in ('runtime_ports','downstream_rebuild')), 'Shared NVIDIA teardown prohibited'
  self.identity();self.phase('driver_teardown')
  assert not any(Path('/sys/module',m).exists() for m in ['nvidia_drm','nvidia_modeset'])
  block=Path('/run/modprobe.d/98-lab-gpu-recover.conf');assert not block.exists();block.parent.mkdir(parents=True,exist_ok=True)
  block.write_text('install nvidia /bin/false\ninstall nvidia_uvm /bin/false\ninstall nvidia_fs /bin/false\n')
  self.r['module_block']=str(block);self.save()
  for m in ['nvidia_fs','nvidia_uvm','nvidia']:
   if Path('/sys/module',m).exists():self.run(['modprobe','-r',m],60)
  assert not any(Path('/sys/module',m).exists() for m in ['nvidia','nvidia_uvm','nvidia_fs'])
  return block
 def isolate(self):
  self.start_kernel_log_window()
  block=self.unload_driver()
  plan=self.plan;root=ROOT/plan['root_port'];usp=ROOT/plan['upstream'];mgmt=ROOT/plan['management'];port=ROOT/plan['source_port']
  assert read(root/'vendor')==self.e['pci'][root.name]['vendor'] and self.config_valid(root.name)
  actual={p.name for p in ROOT.iterdir() if root.resolve() in p.resolve().parents}
  allowed={b for b,v in self.e['pci'].items() if '/'+root.name+'/' in v['path']}
  assert actual<=allowed and {usp.name,mgmt.name,port.name}<=allowed
  assert all(v['vendor'] in ('0x11f8','0x10de') for b,v in self.e['pci'].items() if b in allowed)
  rebuild=self.canary or not self.config_valid(usp.name) or not self.config_valid(port.name)
  self.r['branch_rebuild']=rebuild;self.r['branch_scope']=sorted(allowed);self.save()
  if rebuild:
   # Only enroll fully populated, preallocated branches. Never grow into a
   # working sibling's MMIO space, and never scan an electrically down link.
   assert read(root/'resource')==self.e['pci'][root.name]['resource'],'Root allocation changed'
   self.r['hardware_recovery_started']=True;self.save()
   self.phase('rebuilding_gpu_branch')
   for p in [usp,mgmt]:
    if p.exists():self.write(p/'remove')
   assert not [p for p in ROOT.iterdir() if root.resolve() in p.resolve().parents]
   assert not self.r.get('branch_reset_count');self.r['branch_reset_count']=1;self.save()
   self.write(root/'reset_subordinate');time.sleep(3)
   assert int(read(root/'current_link_width') or 0)>0,'Root link did not return; do not rescan'
   with (root/'config').open('rb') as f:cfg=f.read(64)
   assert cfg[0x19] and cfg[0x19]==int(plan['upstream'][5:7],16)
   self.write(Path('/sys/class/pci_bus')/f'0000:{cfg[0x19]:02x}'/'rescan')
   self.run(['udevadm','settle','--timeout=30'],35)
   now=pci()
   for b,v in self.r['pci_before'].items():
    if b not in allowed:
     # NVIDIA is deliberately unloaded; resource identity must be exact.
     assert b in now and all(now[b][k]==v[k] for k in ('vendor','device','class','resource')),(b,'Outside-branch allocation changed')
  self.phase('isolating_source_connection')
  assert self.config_valid(port.name) and read(port/'vendor')=='0x11f8' and read(port/'device')=='0x4052'
  assert port.resolve().parent.name==usp.name
  assert (self.reg(port.name,'02')>>4)&15==6
  self.r['port_control_before']=self.reg(port.name,'10');self.save()
  self.r['hardware_recovery_started']=True;self.save()
  self.run(['setpci','-s',port.name,'CAP_EXP+10.w=0010:0010'],10);time.sleep(1)
  children=[p for p in ROOT.iterdir() if port.resolve() in p.resolve().parents]
  assert all(read(p/'vendor')=='0x10de' for p in children)
  for p in sorted(children,key=lambda p:p.name,reverse=True):
   assert not (p/'driver').exists(),('Unexpected bound GPU/audio driver',p.name)
   self.write(p/'remove')
  assert not [p for p in ROOT.iterdir() if port.resolve() in p.resolve().parents]
  assert self.reg(port.name,'10')&0x10
  atomic(STATE/'QUARANTINE',{'host_uuid':self.e['host_uuid'],'boot':self.e['boot'],'plan':plan,'attempt':str(self.w),'runtime_only':True,'reboot_requires_revalidation':True})
  self.load_driver(block)
 def load_driver(self,block):
  self.identity()
  assert str(block)==self.r['module_block']
  block.unlink()
  approved=self.approved_module_blocks()
  for m in ['nvidia','nvidia_uvm']+(['nvidia_fs'] if self.e.get('nvidia_fs') else []):
   bypass=any(re.search(r'^\s*install\s+'+re.escape(m)+r'\s',Path(p).read_text(),re.M) for p in approved)
   self.run(['modprobe']+(['--ignore-install'] if bypass else [])+[m],90)
  self.run(['udevadm','settle','--timeout=30'],35)
 def validate(self,roundtrip,expected=None,*,independent=None):
  if independent is not None:
   assert self.r.get('trial_sha256') and self.r['drain_scope']==[independent] and self.plan['quarantine_gpu_uuids']==[independent]
   self.r['isolated_cuda_probe']=independent
  self.phase('validating_survivors');g=self.gpu()
  assert set(g)==set(self.plan['expected_survivors'] if expected is None else expected) and all(x['action']=='None' for x in g.values()),g
  assert all(x['bdf']==self.e['gpus'][u]['bdf'] and x['width']>=self.e['gpus'][u]['width'] for u,x in g.items())
  self.resource_check(g);before=aer();self.r['validation_started']=time.time();self.r['cuda_tests']=[];self.save()
  for u,x in g.items():
   result=json.loads(self.run(['python3','-c',roundtrip,x['bdf']]+([u] if independent or self.r.get('branch_driver_kept') else []),35))
   assert result['passed'] is True and result['bdf']==x['bdf']
   self.r['cuda_tests'].append(result)
  self.r['peer_tests']=[]
  byroot={}
  for u,x in g.items():
   byroot.setdefault(self.e['gpus'][u]['root_port'],[]).append(x['bdf'])
  if independent in g:
   # A returned diagnostic endpoint must complete both directions of its peer test.
   assert len(byroot[self.e['gpus'][independent]['root_port']])==2,'Missing peer for returned GPU'
  for pair in byroot.values():
   if len(pair)==2:
    out=self.run([self.e['peer_check'],*pair],65);assert out.count('PASS 64MiB peer copy')==2;self.r['peer_tests'].append(pair)
  devices=list(Path('/sys/class/switchtec').glob('*'))
  if expected is None:assert len(devices)==4
  else:
   # A retained or failed switch can have a present but dead mailbox.
   wanted={self.e['ports'][self.e['gpus'][u]['port']]['management'] for u in g}
   devices=[p for p in devices if (p/'device').resolve().name in wanted]
   assert {(p/'device').resolve().name for p in devices}==wanted and len(devices)==len(wanted)
  for p in devices:self.run(['switchtec','info','/dev/'+p.name],20)
  time.sleep(30);assert self.gpu()==g
  after=aer();changes={k:{'before':v,'after':after.get(k)} for k,v in before.items() if after.get(k)!=v}
  assert not {k:v for k,v in changes.items() if 'nonfatal' in k or 'fatal' in k},changes
  self.check_kernel_log_window()
  self.r['survivors']=g;self.r['validation_aer_changes']=changes;self.save()
 def release(self,u):
  g=self.r.get('guards',{}).get(u)
  if g:
   p=Path(g['path'])
   if not p.exists():return
   assert p.read_text()==g['text'];p.unlink()
 def admit_validated_survivors(self):
  # Keep automatic launchers quarantined before releasing the host-wide hold.
  # The persistent boot guard also tests HOLD, so it must be removed before
  # Docker can start. Container restart policies are still disabled here.
  q=json.loads((STATE/'QUARANTINE').read_text())
  assert q['attempt']==str(self.w) and q['boot']==self.e['boot']
  assert set(self.r['survivors'])==set(self.plan['expected_survivors'])
  for u in self.r['services']:
   if u.startswith(('disc-','brigid','install-p2p','geforce-gds')) or u in self.r.get('native_units',{}):
    self.release(u);self.guard(u,STATE/'QUARANTINE')
  self.run(['systemctl','daemon-reload'])
  (STATE/'HOLD').unlink()
  self.r['survivor_admission_opened']=True;self.save()
 def restore_survivors(self):
  self.phase('restoring_survivor_workloads')
  selected=workload_subset(self.r['containers'],self.plan['expected_survivors'],self.plan['quarantine_gpu_uuid'])
  launcher_ids={c['id'] for c in self.r['containers'] if 'decider' in c['name']}
  failed_ids={c['id'] for c in self.r['containers'] if self.plan['quarantine_gpu_uuid'] in (c['gpu_uuids'] or [])}
  unknown_ids={c['id'] for c in self.r['containers'] if c['gpu_uuids'] is None}
  selected['restart']=[cid for cid in selected['restart'] if cid not in launcher_ids and cid not in self.r.get('cpu_kept',[])]
  selected['quarantine']=sorted(set(selected['quarantine'])|launcher_ids|failed_ids)
  selected['unresolved']=sorted(set(selected['unresolved'])|unknown_ids);self.r['workload_selection']=selected;self.save()
  self.admit_validated_survivors()
  first=['nvidia-persistenced.service','nvidia-cdi-refresh.service','nvidia-cdi-refresh.path','docker.socket','docker.service']
  for u in first:self.release(u)
  self.run(['systemctl','daemon-reload'])
  if 'nvidia-cdi-refresh.service' in self.r['services']:self.run(['systemctl','start','nvidia-cdi-refresh.service'],90)
  for u in first:
   if self.r['services'].get(u,{}).get('ActiveState')=='active':self.run(['systemctl','start',u],120)
  if self.r.get('docker_running',True):assert set(self.run(['docker','ps','-q','--no-trunc']).splitlines())==set(self.r.get('cpu_kept',[]))
  for c in self.r['containers']:
   if c['id'] in selected['quarantine']+selected['unresolved']+self.r.get('cpu_kept',[]):continue
   p=c['policy'];value=p['Name']+(':'+str(p['MaximumRetryCount']) if p['Name']=='on-failure' and p['MaximumRetryCount'] else '')
   self.run(['docker','update','--restart='+value,c['id']],25)
  for cid in selected['restart']:self.run(['docker','start',cid],120)
  started=time.monotonic();deadline=started+300
  while True:
   current=self.gpu();assert set(current)==set(self.plan['expected_survivors']) and all(x['action']=='None' for x in current.values())
   cs=json.loads(self.run(['docker','inspect',*selected['restart']],60)) if selected['restart'] else []
   assert all(c['State']['Running'] for c in cs)
   if time.monotonic()-started>=30 and all(c['State'].get('Health',{}).get('Status') in (None,'healthy') for c in cs):break
   assert time.monotonic()<deadline,'Workload health timeout';time.sleep(10)
  for u,s in self.r['services'].items():
   if u in first:continue
   if u.startswith(('disc-','brigid','install-p2p','geforce-gds')) or u in self.r.get('native_units',{}):
    self.release(u);self.guard(u,STATE/'QUARANTINE');continue
   self.release(u)
  assert not (STATE/'HOLD').exists();self.run(['systemctl','daemon-reload'])
  for u,s in self.r['services'].items():
   if s['ActiveState']=='active' and not u.startswith(('disc-','brigid','install-p2p','geforce-gds')) and u not in self.r.get('native_units',{}):self.run(['systemctl','start',u],90)
  self.check_kernel_log_window()
  self.r['passed']=True;self.phase('partial_recovery_validated')
 def execute(self,roundtrip,on_locked=None):
  self.identity();assert self.plan['action'] in ('isolate_recover','hold')
  lock=open('/run/lock/danucore-gpu-maintenance.lock','a+');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  try:
   self.identity()
   if on_locked:on_locked(self)
   self.capture_and_drain()
   if self.plan['action']=='hold':
    self.r['hold_reason']=self.plan['reason'];self.phase('held_for_ambiguous_gpu_fault')
   else:self.isolate();self.validate(roundtrip);self.restore_survivors()
  except Exception as exc:
   if not self.r.get('drain_started'):
    self.r.update(error=str(exc),traceback=traceback.format_exc());self.phase('preflight_rejected');return self.r
   self.r.update(error=str(exc),traceback=traceback.format_exc());(STATE/'HOLD').write_text('Recovery failed; one attempt used. Inspect evidence before rearming.\n')
   # Re-establish this attempt's launch holds, even if restoration had begun.
   for u,g in self.r.get('guards',{}).items():
    p=Path(g['path']);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(g['text'])
   self.run(['systemctl','daemon-reload'],check=False)
   if self.run(['systemctl','is-active','docker.service'],check=False)=='active':
    active=[c for c in self.run(['docker','ps','-q','--no-trunc'],check=False).splitlines() if c not in self.r.get('cpu_kept',[])]
    if active:self.run(['docker','stop','--time','30',*active],120,False)
   if self.r.get('hardware_recovery_started') and self.e.get('boot_isolation') and self.plan['action']=='isolate_recover':
    try:
     from boot_isolation import stage
     self.r['next_boot_isolation']=stage(self.e,self.plan,STATE,self.w)
    except Exception as boot_error:
     self.r['boot_isolation_error']=str(boot_error)
   # Preserve CPU/storage services even when GPU recovery fails.
   # GPU restart policies and launch guards remain held.
   self.phase('held_after_failure')
  finally:
   if getattr(self,'native_jobs',None):self.native_jobs.resume_dashboard_readers()
   for u,s in (self.r.get('services',{}) if self.r.get('drain_started') else {}).items():
    if s['ActiveState']=='active' and (u.startswith(('lab-pcie-watch','switchtec-fleet-recorder')) or u in self.e.get('recorder_units',[])):
     self.release(u);self.run(['systemctl','daemon-reload'],check=False);self.run(['systemctl','start',u],60,False)
   self.r['finished']=time.time();self.save()
  return self.r
