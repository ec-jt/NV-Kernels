#!/usr/bin/env python3
"""Explicitly enrolled same-boot recovery; one attempt per authorization with opt-in health checks."""
import argparse,fcntl,hashlib,json,os,shutil,subprocess,sys,time
from pathlib import Path
from policy import decide
from enrollment_config import validate_config,prepare_allowed,metadata_complete,active_config
from executor import Executor,STATE,ROOT,atomic,pci,read

WATCH=Path('/var/lib/lab-pcie-watch')
CONFIG=Path('/etc/lab-gpu-recover/host.json')
def maintenance_lock():
 return open('/run/lock/danucore-gpu-maintenance.lock','a+')
def current_enrollment(control):
 path=STATE/'enrollment.json'
 base=load(path)
 if 'auto_cycle' in control:
  from auto_rearm import active
  return active(base,control,path)
 return base
def command(args,timeout=40):
 p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
 if p.returncode:raise RuntimeError(p.stderr or p.stdout)
 return p.stdout.strip()
def enrollment_transfer(script,bdf,uuid=None):
 # A busy GPU can briefly lack memory for a second CUDA context. Repeat
 # only the read-only enrollment probe, never a hardware action.
 for attempt in range(3):
  try:return command(['python3',str(script),bdf]+([uuid] if uuid else []),45)
  except RuntimeError as exc:
   if attempt==2 or not str(exc).rstrip().endswith('RuntimeError: CUDA error 2'):raise
   time.sleep(2)
def load(path):return json.loads(Path(path).read_text())
def quarantine_valid(config,probe,boot_policy=False):
 if config.get('retained_quarantine_sha256') and config.get('switch_fence',{}).get('per_gpu'):
  assert (STATE/'QUARANTINE').is_file(), 'Missing reviewed quarantine'
 if (STATE/'QUARANTINE').exists():
  expected=config.get('retained_quarantine_sha256')
  assert expected and hashlib.sha256((STATE/'QUARANTINE').read_bytes()).hexdigest()==expected, 'Quarantine needs operator review'
  q=load(STATE/'QUARANTINE');source=q['plan']['source_port'];uuid=q['plan']['quarantine_gpu_uuid']
  assert any(x['port']==source and x['gpu_uuid']==uuid for x in config.get('isolated_connections',[])), 'Quarantine missing verified isolation'
 probe.validate_isolations(boot_policy=boot_policy)
def reviewed_expansion(config,old,gpus,devices,boot):
 """Check explicitly reviewed additions to a legacy Docker-only registration."""
 if set(old['gpus'])==set(gpus):return False
 check=config.get('reviewed_expansion') or {}
 assert check.get('boot')==boot and check.get('previous')==hashlib.sha256((STATE/'enrollment.json').read_bytes()).hexdigest(),'GPU inventory change requires review'
 assert old['host_uuid']==config['host_uuid'] and set(old['gpus'])<set(gpus) and len(gpus)==8
 assert not any(record.get(key) for record in (config,old) for key in ('switch_fence','native_units','native_job_adapters','isolated_connections','offline'))
 assert not any((STATE/name).exists() for name in ('switch-fence.json','QUARANTINE','storage-offline'))
 assert check['gpus']==gpus and all(gpus[u]==g for u,g in old['gpus'].items()),'GPU topology changed'
 from reversible import verify_profile
 for g in gpus.values():verify_profile(devices,g['bdf'])
 return True

def expansion_idle():
 assert command(['systemctl','is-active','docker.service'])=='active'
 assert not command(['docker','ps','-q','--no-trunc']),'Waiting for idle Docker'
 assert not command(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader']),'Waiting for idle GPUs'

def enrollment(new_attempt=False,after_boot=False):
 assert os.geteuid()==0
 assert CONFIG.stat().st_uid==0 and not CONFIG.stat().st_mode&0o022, 'Enrollment config must be root-owned and not writable by other users'
 boot=read('/proc/sys/kernel/random/boot_id')
 config=active_config(load(CONFIG),boot);host_uuid=read('/sys/class/dmi/id/product_uuid');expected=validate_config(config,host_uuid)
 previous=load(STATE/'control.json') if (STATE/'control.json').exists() else None
 if after_boot:
  assert previous and previous.get("armed") and not previous.get("attempt_used"), "Boot validation cannot authorize or replenish recovery"
  assert config.get("revalidate_after_boot") is True
 else:prepare_allowed(previous,new_attempt)
 assert not (STATE/'HOLD').exists()
 assert not (STATE/'pending-boot-isolation.json').exists(),'Pending boot isolation requires operator survivor validation'
 assert not any(Path('/sys/module',m).exists() for m in ['nvidia_drm','nvidia_modeset'])
 assert shutil.disk_usage(STATE).free>1024**3
 inventory=load(WATCH/'inventory.json');heartbeat=load(WATCH/'status.json')
 assert inventory['identity']['host_uuid']==host_uuid and inventory['identity']['boot'].replace('-','')==boot.replace('-','') and heartbeat['boot']==boot and time.time()-heartbeat['updated_at']<120
 assert isinstance(heartbeat['journal_queue_drops'],int) and heartbeat['journal_queue_drops']>=0
 gpus={}
 for l in command(['nvidia-smi','--query-gpu=uuid,pci.bus_id,gpu_recovery_action,pcie.link.width.current','--format=csv,noheader,nounits']).splitlines():
  u,b,a,w=map(str.strip,l.split(','));assert a=='None';gpus[u]={'bdf':b[-12:].lower(),'width':int(w)}
 assert set(gpus)==expected
 snapshot=pci();ports={}
 for u,g in gpus.items():
  prior=inventory['gpus'][u];path=prior['path'];assert len(path)==4 and path[-1]==g['bdf']
  root,upstream,port,gpu=path;mgmt=prior['switch']['management_bdf']
  assert snapshot[port]['vendor']=='0x11f8' and snapshot[port]['device']=='0x4052'
  assert str((ROOT/gpu).resolve())==snapshot[gpu]['path']
  g.update(port=port,root_port=root)
  ports[port]={'gpu_uuid':u,'root_port':root,'upstream':upstream,'management':mgmt,'physical_port':prior['switch']['physical_port'],'baseline_link_width':g['width'],'eligible':True}
 for p in ports.values():
  branch={b:v for b,v in snapshot.items() if '/'+p['root_port']+'/' in v['path']}
  p['eligible']=sum(g['root_port']==p['root_port'] for g in gpus.values())==2 and all(v['vendor'] in ('0x11f8','0x10de') for v in branch.values())
 assert any(p['eligible'] for p in ports.values()),'No complete GPU-only branch eligible'
 peer=Path(config['peer_check']);assert hashlib.sha256(peer.read_bytes()).hexdigest()==config['peer_sha256']
 e={'version':1,'journal_queue_drop_baseline':heartbeat['journal_queue_drops'],'host_uuid':host_uuid,'boot':boot,'armed_at':time.time(),'gpus':gpus,'ports':ports,'pci':snapshot,'peer_check':str(peer),'peer_sha256':hashlib.sha256(peer.read_bytes()).hexdigest(),'nvidia_fs':Path('/sys/module/nvidia_fs').exists(),'explicitly_enrolled':True,'native_job_adapters':config.get('native_job_adapters',[]),'native_units':config.get('native_units',[]),'recorder_units':config.get('recorder_units',[]),'module_admission_blocks':config.get('module_admission_blocks',[]),'isolated_connections':config.get('isolated_connections',[]),'retained_quarantine_sha256':config.get('retained_quarantine_sha256')}
 if config.get('switch_fence'):
  import switch_fence as sf
  assert config['switch_fence'].get('enabled') is True, 'Invalid switch fence mode'
  assert isinstance(config['switch_fence'].get('live_first',False),bool), 'Invalid live recovery mode'
  assert isinstance(config['switch_fence'].get('per_gpu',False),bool), 'Invalid GPU recovery mode'
  assert isinstance(config['switch_fence'].get('auto_rearm',False),bool), 'Invalid auto rearm mode'
  assert type(config['switch_fence'].get('downstream_rebuild',False)) is bool
  if config['switch_fence'].get('downstream_rebuild'):
   import endpoint_recovery,downstream
   downstream.profile(dict(e,switch_fence=config['switch_fence']))
  assert type(config['switch_fence'].get('runtime_ports',False)) is bool
  if config['switch_fence'].get('runtime_ports'):
   assert config['switch_fence'].get('branch_rebuild') is True and len(gpus)==8
   assert not config.get('persist_failed_isolation') and not e['native_job_adapters']
   assert all(read(ROOT/p/'lab_gpu_isolation')=='released' for p in ports)
   import endpoint_recovery
  if config['switch_fence'].get('auto_rearm'):
   assert config['switch_fence'].get('per_gpu') is True
   import auto_rearm
  if config['switch_fence'].get('per_gpu'):
   assert config['switch_fence'].get('live_first') is True
   import gpu_recovery  # Verify the deployed module before arming.
  if (STATE/'QUARANTINE').exists():
   assert e.get('retained_quarantine_sha256') and config['switch_fence'].get('per_gpu'), 'Review previous GPU quarantine first'
  assert not sf.MARKER.exists(), 'Review the persistent switch fence before changing enrollment'
  e['switch_fence']={**config['switch_fence'],'config_sha256':sf.digest(CONFIG)}
  sf.check_retained(e['switch_fence'],gpus,snapshot)
  sf.validate_branches(e)
  if 'guarded_ports' in e['switch_fence'] or 'branch_rebuild' in e['switch_fence']:
   from branch_recovery import verify_enrollment
   verify_enrollment(e)
 if config.get('persist_failed_isolation'):
  from boot_isolation import snapshot as boot_snapshot
  e['boot_isolation']=boot_snapshot(config)
 probe=Executor(e,{'action':'preflight'});probe.resource_check({u:{**g,'action':'None'} for u,g in gpus.items()})
 quarantine_valid(config,probe,boot_policy=after_boot)
 expanding=False
 if after_boot and config.get('reviewed_expansion'):
  expanding=reviewed_expansion(config,load(STATE/'enrollment.json'),gpus,snapshot,boot)
  if expanding:expansion_idle()
 containers=probe.preflight_workloads()
 if e.get('switch_fence',{}).get('live_first'):
  from live_switch import preflight
  preflight(probe,containers,probe.services())
 # Revalidation is non-disruptive: no reset, unbind, module reload or job stop.
 if after_boot:
  old=load(STATE/'enrollment.json')
  for u,g in gpus.items():
   if expanding and u not in old['gpus']:continue
   assert g['width']>=old['gpus'][u]['width'],'Link width shrank after boot'
   oldbars=[tuple(int(x,16) for x in l.split()) for l in old['pci'][old['gpus'][u]['bdf']]['resource'].splitlines()]
   newbars=[tuple(int(x,16) for x in l.split()) for l in snapshot[g['bdf']]['resource'].splitlines()]
   assert all(newbars[i][1]-newbars[i][0]>=oldbars[i][1]-oldbars[i][0] for i in (0,1)), 'GPU BAR capacity shrank after boot'
 probe.start_kernel_log_window()
 roundtrip=Path(__file__).with_name('roundtrip.py')
 for u,g in gpus.items():enrollment_transfer(roundtrip,g['bdf'],u)
 assert probe.gpu()=={u:{'bdf':g['bdf'],'action':'None','width':g['width']} for u,g in gpus.items()}
 probe.resource_check(gpus)
 probe.check_kernel_log_window()
 if expanding:
  expansion_idle()
  assert heartbeat['journal_queue_drops']==0
  assert reviewed_expansion(config,old,gpus,pci(),boot) and load(STATE/'control.json')==previous
  assert not any((STATE/name).exists() for name in ('HOLD','pending-boot-isolation.json'))
 if 'offline_mount' in e.get('switch_fence',{}).get('idle_guard',{}):
  from live_switch import verify_idle
  verify_idle(probe)
 fresh=load(WATCH/'status.json')
 assert fresh['boot']==boot and 0<=time.time()-fresh['updated_at']<120 and fresh['journal_queue_drops']==heartbeat['journal_queue_drops'], 'Telemetry changed or lost events during validation'
 atomic(probe.w/'enrollment-telemetry.json',{'before':heartbeat,'after':fresh})
 cs=load(probe.w/'containers.private.json')
 if previous is not None:
  archive=STATE/'enrollment-history'/str(time.time_ns());archive.mkdir(parents=True,mode=0o700)
  for name in ('control.json','enrollment.json','enrollment-containers.private.json'):
   if (STATE/name).exists():shutil.copy2(STATE/name,archive/name)
 atomic(STATE/'enrollment.json',e)
 atomic(STATE/'enrollment-containers.private.json',cs)
 budget=(previous or {}).get('budget_id') if after_boot else str(time.time_ns())
 control=dict(state='armed' if after_boot else 'prepared',attempt_used=False,armed=after_boot,
              enrolled_at=e['armed_at'],budget_id=budget,revalidated_after_boot=after_boot,
              previous_boot=old['boot'] if after_boot else None)
 if after_boot and 'recovery_times' in previous:control['recovery_times']=previous['recovery_times']
 atomic(STATE/'control.json',control)
 print(json.dumps({'state':'prepared','gpus':len(gpus),'containers':len(cs),'boot':boot}))
 return e

def perform(e,plan,canary=False):
 control={}
 def consume_locked(worker):
  current=load(STATE/'control.json');assert not current['attempt_used']
  assert current.get('armed') or canary, 'Recovery was disarmed before acquiring the lock'
  assert not (STATE/'HOLD').exists()
  quarantine_valid(e,worker)
  assert hashlib.sha256(Path(e['peer_check']).read_bytes()).hexdigest()==e['peer_sha256']
  control.update(current)
  control.update(attempt_used=True,armed=False,state='attempt_started',plan=plan,started=time.time(),attempt=str(worker.w));atomic(STATE/'control.json',control)
 worker=Executor(e,plan,canary=canary)
 try:result=worker.execute(Path(__file__).with_name('roundtrip.py').read_text(),on_locked=consume_locked)
 except BlockingIOError:
  print(json.dumps({'state':'waiting_for_maintenance_lock','attempt_used':False}),flush=True);return
 if not control.get('attempt_used'):return
 control.update(state='partial_recovery_validated' if result['passed'] else result['phase'],finished=time.time());atomic(STATE/'control.json',control)
 print(json.dumps({k:v for k,v in control.items() if k!='plan'}),flush=True)

def perform_switch(e,plan,incident):
 import switch_fence as sf
 from branch_recovery import BranchPending
 with open('/run/lock/danucore-gpu-maintenance.lock','a+') as lock:
  try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  except BlockingIOError:return
  current=load(STATE/'control.json')
  if not current.get('armed') or current.get('attempt_used') or current_enrollment(current)!=e:return
  worker=Executor(e,plan)
  if e['switch_fence'].get('native_rearm'):
   worker.native_hold=current.get('native_hold')
  def recheck():
   assert load(STATE/'control.json')==current and current_enrollment(current)==e
   assert not (STATE/'HOLD').exists() and not (STATE/'pending-boot-isolation.json').exists()
   if (STATE/'QUARANTINE').exists():assert sf.per_gpu(e) and e.get('retained_quarantine_sha256')
   sf.check_prior(e,STATE/'enrollment.json')
   worker.identity()
   quarantine_valid(e,worker)
   sf.check_registration(e,CONFIG)
   assert load(WATCH/'latest-incident.json')['captured_at']==incident['captured_at']
   assert decide(e,incident,load(WATCH/'status.json'),time.time())==plan
  def consume(w):
   current.update(attempt_used=True,armed=False,state='attempt_started',plan=plan,
                  started=time.time(),attempt=str(w.w))
   atomic(STATE/'control.json',current)
  try:
   recheck()
   sf.execute(worker,recheck,consume,STATE/'enrollment.json')
   assert worker.r['passed']
   state='switch_recovered_validated' if worker.r.get('live_recovered') else 'switch_fenced_validated'
   if worker.r.get('failed_uuids'):
    state='gpu_isolation_validated'
   elif plan['action']=='recover_gpu':state='gpu_recovered_validated'
   current.update(state=state,finished=time.time(),active_uuids=sorted(worker.r.get('survivors',{})),
                  isolated_uuids=worker.r.get('failed_uuids',[]))
   if e['switch_fence'].get('auto_rearm'):
    from auto_rearm import schedule
    schedule(current,e,STATE/'enrollment.json',worker.r)
  except Exception as exc:
   worker.r['error']=str(exc)[:500]
   if isinstance(exc,BranchPending) and not current['attempt_used']:
    worker.phase('branch_recovery_pending')
    atomic(STATE/'latest-plan.json',dict(plan,blocked=worker.r['error']))
    print(worker.r['error'],flush=True)
    return
   if worker.r.get('drain_started'):
    state='switch_restore_review_required' if worker.r.get('survivor_admission_opened') else 'switch_recovery_held'
   else:state='switch_fenced_review_required' if worker.r.get('fenced') else 'switch_fence_refused'
   worker.phase(state)
   current.update(armed=False,state=state,reason=worker.r['error'],attempt=str(worker.w))
  worker.r['finished']=time.time();worker.save()
  atomic(STATE/'control.json',current)
  print(json.dumps({k:v for k,v in current.items() if k!='plan'}),flush=True)

def tick():
 control=load(STATE/'control.json')
 if not control.get('armed') or control.get('attempt_used'):
  if 'rearm_pending' in control:
   from auto_rearm import poll
   poll(sys.modules[__name__],control)
  return
 e=current_enrollment(control)
 if read('/proc/sys/kernel/random/boot_id')!=e['boot']:
  if not load(CONFIG).get('revalidate_after_boot'):
   control.update(armed=False,state='rearm_required_after_boot');atomic(STATE/'control.json',control);return
  with open('/run/lock/danucore-gpu-maintenance.lock','a+') as lock:
   try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
   except BlockingIOError:return
   control=load(STATE/'control.json')
   if not control.get('armed') or control.get('attempt_used'):return
   if time.time()-control.get('last_revalidation',0)<300:return
   try:
    if (control.get('auto_cycle',{}).get('offline') and
        'offline_mount' in e.get('switch_fence',{}).get('idle_guard',{})):
     from auto_rearm import revalidate_fenced
     revalidate_fenced(sys.modules[__name__],control)
    else:enrollment(after_boot=True)
   except Exception as exc:
    # Keep authorization and the unused budget, but no recovery may run until
    # a complete new-boot validation succeeds. Persist failures for operators.
    control.update(state='boot_revalidation_pending',last_revalidation=time.time(),revalidation_error=str(exc))
    atomic(STATE/'control.json',control)
   return
 path=WATCH/'latest-incident.json'
 if not path.exists():return
 latest=load(path)
 if latest.get('captured_at',0)<e['armed_at']:return
 incident_path=Path(latest['path']).resolve()
 assert incident_path.parent==(WATCH/'incidents').resolve()
 incident=load(incident_path);heartbeat=load(WATCH/'status.json')
 if 'LAB_GPU_CONTEXT_TRIAL' in os.environ:
  from continuity import corroborate
  incident=corroborate(incident,os.environ['LAB_GPU_CONTEXT_TRIAL'],command)
  if incident is None:return
 # The executor acquires the maintenance lock before consuming its one attempt.
 plan=decide(e,incident,heartbeat,time.time())
 atomic(STATE/'latest-plan.json',plan)
 if e.get('switch_fence'):
  if plan['action'] in ('recover_gpu','recover_switch','fence_switch'):perform_switch(e,plan,incident)
  elif plan['action']=='hold':print('Switch fencing blocked: '+plan['reason'],flush=True)
  return
 if plan['action']=='isolate_recover':perform(e,plan)
 elif plan['action']=='hold':
  trustworthy_fault_reasons=('No single explicit fatal source','Fatal source is not an enrolled GPU-facing port','Branch was not validated','GPU-to-port mapping is inconsistent','Expected one independently identified')
  if plan['reason'].startswith(trustworthy_fault_reasons):perform(e,plan)
  else:
   # Identity/staleness failures cannot authorise hardware or workload writes.
   if plan['reason']=='Telemetry is stale or has lost journal events':
    control.update(state='waiting_for_telemetry',reason=plan['reason'])
   else:control.update(state='manual_review_required',armed=False,reason=plan['reason'])
   atomic(STATE/'control.json',control)

def main():
 os.umask(0o077);STATE.mkdir(parents=True,exist_ok=True,mode=0o700)
 parser=argparse.ArgumentParser();parser.add_argument('action',choices=['prepare','arm','disarm','tick','status','canary','boot-gate']);parser.add_argument('--gpu');parser.add_argument('--new-attempt',action='store_true');args=parser.parse_args()
 assert not args.new_attempt or args.action=='prepare'
 operator_lock=None
 if args.action in ('prepare','arm','disarm'):
  operator_lock=open('/run/lock/danucore-gpu-maintenance.lock','a+')
  fcntl.flock(operator_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 if args.action=='prepare':enrollment(args.new_attempt)
 elif args.action=='disarm':
  control=load(STATE/'control.json');assert control.get('state')!='attempt_started'
  control.update(armed=False,state='operator_disarmed');atomic(STATE/'control.json',control)
 elif args.action=='status':print(json.dumps(load(STATE/'control.json'),indent=2))
 elif args.action=='boot-gate':
  if (STATE/'switch-fence.json').exists():
   from switch_fence import boot_gate
   boot_gate(STATE/'enrollment.json')
  if (STATE/'pending-boot-isolation.json').exists():
   (STATE/'HOLD').write_text('Boot isolation is staged; validate survivors and review the consumed attempt before rearming.\n')
  if (STATE/'QUARANTINE').exists() and load(STATE/'QUARANTINE')['boot']!=read('/proc/sys/kernel/random/boot_id'):
   config=load(CONFIG)
   try:quarantine_valid(config,Executor(config,{'action':'boot_validation'}),boot_policy=True)
   except Exception:(STATE/'HOLD').write_text('Quarantine requires topology and survivor validation after reboot.\n')
 elif args.action=='arm':
  e=load(STATE/'enrollment.json');control=load(STATE/'control.json')
  assert control['state']=='prepared' and not control['attempt_used'] and read('/proc/sys/kernel/random/boot_id')==e['boot']
  assert not (STATE/'HOLD').exists()
  quarantine_valid(e,Executor(e,{'action':'arm_validation'}))
  if e.get('switch_fence'):
   import switch_fence as sf
   assert not sf.MARKER.exists() and not (STATE/'pending-boot-isolation.json').exists()
   sf.check_registration(e,CONFIG)
   sf.check_retained(e['switch_fence'],e['gpus'],pci())
   if 'offline_mount' in e['switch_fence'].get('idle_guard',{}):
    from live_switch import verify_idle
    from auto_rearm import HealthProbe
    verify_idle(HealthProbe(e,command))
   assert time.time()-control['enrolled_at']<300, 'Prepare again with fresh enrollment'
   heartbeat=load(WATCH/'status.json')
   assert heartbeat['boot']==e['boot'] and 0<=time.time()-heartbeat['updated_at']<120
   assert heartbeat['journal_queue_drops']==e['journal_queue_drop_baseline']
  e['armed_at']=time.time();atomic(STATE/'enrollment.json',e);control.update(state='armed',armed=True);atomic(STATE/'control.json',control)
 elif args.action=='canary':
  e=load(STATE/'enrollment.json');assert args.gpu in e['gpus']
  assert not e.get('switch_fence'), 'No destructive canary for switch-fence mode'
  assert not command(['docker','ps','-q']), 'Canary requires no running containers'
  assert not command(['nvidia-smi','--query-compute-apps=pid,gpu_uuid','--format=csv,noheader']), 'Canary requires no GPU jobs'
  port=e['gpus'][args.gpu]['port'];now=time.time()
  incident={'identity':{'host_uuid':e['host_uuid'],'boot':e['boot']},'captured_at':now,'trigger':[{'boot':e['boot'],'time':now,'message':'TEST ONLY: DPC: containment event, ERR_FATAL received from '+port}]}
  plan=decide(e,incident,{'boot':e['boot'],'updated_at':now,'journal_queue_drops':0},now)
  assert plan['action']=='isolate_recover';perform(e,plan,canary=True)
 else:tick()
if __name__=='__main__':main()
