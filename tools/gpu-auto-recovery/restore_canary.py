"""Undo only a successful, idle-host canary quarantine and verify all GPUs."""
import fcntl,json,subprocess,time,traceback
from pathlib import Path
from executor import Executor,STATE,ROOT,atomic,read,pci

control=json.loads((STATE/'control.json').read_text());e=json.loads((STATE/'enrollment.json').read_text())
original=json.loads((Path(control['attempt'])/'result.json').read_text())
assert original['canary'] and original['passed'] and not any(c['running'] for c in original['containers'])
assert read('/sys/class/dmi/id/product_uuid')==e['host_uuid'] and read('/proc/sys/kernel/random/boot_id')==e['boot']
q=json.loads((STATE/'QUARANTINE').read_text());assert q['attempt']==control['attempt']
lock=open('/run/lock/danucore-gpu-maintenance.lock','a+');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
plan=dict(original['plan']);plan['expected_survivors']=sorted(e['gpus'])
worker=Executor(e,plan,canary=True);worker.r['canary_restore_of']=control['attempt'];worker.save()
block=Path('/run/modprobe.d/98-lab-gpu-recover.conf')
try:
 worker.phase('restoring_canary_connection');(STATE/'HOLD').write_text('Restoring all eight GPUs after the idle-host canary.\n')
 assert not worker.run(['docker','ps','-q'])
 for c in original['containers']:worker.run(['docker','update','--restart=no',c['id']],25)
 for u,s in original['services'].items():
  if u not in ('docker.service','docker.socket') and s['ActiveState'] in ('active','activating'):worker.run(['systemctl','stop',u],65)
 worker.run(['systemctl','stop','docker.socket','docker.service'],100)
 devices=[str(p) for p in Path('/dev').glob('nvidia*') if p.is_char_device()]+[str(p) for p in Path('/dev').glob('switchtec*')]
 worker.run(['fuser','-v',*devices],20,False);last=worker.r['commands'][-1];assert last['rc']==1 and not last['out'].strip() and not last['err'].strip()
 worker.start_kernel_log_window()
 assert not block.exists();block.parent.mkdir(parents=True,exist_ok=True);block.write_text('install nvidia /bin/false\ninstall nvidia_uvm /bin/false\ninstall nvidia_fs /bin/false\n')
 for m in ['nvidia_fs','nvidia_uvm','nvidia']:
  if Path('/sys/module',m).exists():worker.run(['modprobe','-r',m],60)
 port=ROOT/plan['source_port'];assert read(port/'vendor')=='0x11f8' and read(port/'device')=='0x4052' and worker.reg(port.name,'10')&0x10
 worker.run(['setpci','-s',port.name,'CAP_EXP+10.w=0000:0010'],10);time.sleep(5)
 assert int(read(port/'current_link_width') or 0)>0,'Canary connection did not return; do not rescan'
 with (port/'config').open('rb') as f:cfg=f.read(64)
 assert cfg[0x19] and cfg[0x19]==int(plan['quarantine_gpu_bdf'][5:7],16)
 before=pci();worker.write(Path('/sys/class/pci_bus')/f'0000:{cfg[0x19]:02x}'/'rescan');worker.run(['udevadm','settle','--timeout=30'],35)
 after=pci()
 for b,v in before.items():
  if b!=port.name:assert b in after and all(after[b][k]==v[k] for k in ('vendor','device','resource')),(b,'Unexpected allocation change during canary restoration')
 block.unlink()
 for m in ['nvidia','nvidia_uvm']+(['nvidia_fs'] if e.get('nvidia_fs') else []):worker.run(['modprobe',m],90)
 worker.validate(Path(__file__).with_name('roundtrip.py').read_text())
 for u,g in original['guards'].items():
  p=Path(g['path'])
  if p.exists():
   assert p.read_text() in ('[Unit]\nConditionPathExists=!'+str(STATE/'HOLD')+'\n','[Unit]\nConditionPathExists=!'+str(STATE/'QUARANTINE')+'\n');p.unlink()
 (STATE/'QUARANTINE').unlink();(STATE/'HOLD').unlink();worker.run(['systemctl','daemon-reload'])
 for u in ['nvidia-persistenced.service','nvidia-cdi-refresh.service','nvidia-cdi-refresh.path','docker.socket','docker.service']:
  if original['services'].get(u,{}).get('ActiveState')=='active':worker.run(['systemctl','start',u],120)
 assert not worker.run(['docker','ps','-q'])
 for c in original['containers']:
  p=c['policy'];value=p['Name']+(':'+str(p['MaximumRetryCount']) if p['Name']=='on-failure' and p['MaximumRetryCount'] else '')
  worker.run(['docker','update','--restart='+value,c['id']],25)
 saved={c['Id']:c for c in json.loads((Path(control['attempt'])/'containers.private.json').read_text())}
 cs=json.loads(worker.run(['docker','inspect',*saved],90)) if saved else []
 for c in cs:
  old=saved[c['Id']];assert c['Config']==old['Config'] and c['HostConfig']==old['HostConfig'] and c['State']['Running']==old['State']['Running']
 for u,s in original['services'].items():
  if s['ActiveState']=='active':worker.run(['systemctl','start',u],90)
 assert set(worker.gpu())==set(e['gpus'])
 worker.r['passed']=True;worker.r['containers_verified']=len(cs);worker.phase('canary_restored_eight')
 control.update(state='canary_restored_eight',armed=False,canary_restore=str(worker.w));atomic(STATE/'control.json',control)
except Exception as exc:
 worker.r.update(error=str(exc),traceback=traceback.format_exc());(STATE/'HOLD').write_text('Canary restoration requires review.\n')
 for u in ('docker.service','docker.socket'):
  p=Path('/etc/systemd/system')/(u+'.d')/'98-lab-gpu-recover.conf';p.parent.mkdir(parents=True,exist_ok=True);p.write_text('[Unit]\nConditionPathExists=!'+str(STATE/'HOLD')+'\n')
 worker.run(['systemctl','daemon-reload'],check=False);worker.run(['systemctl','stop','docker.socket','docker.service'],120,False);worker.phase('canary_restore_held')
finally:
 worker.r['finished']=time.time();worker.save()
print(json.dumps({'passed':worker.r['passed'],'phase':worker.r['phase'],'path':str(worker.w),'error':worker.r.get('error')}),flush=True)
raise SystemExit(0 if worker.r['passed'] else 1)
