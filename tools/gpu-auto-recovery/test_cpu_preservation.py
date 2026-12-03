import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import executor

class CpuPreservation(unittest.TestCase):
 def container(self,ident,gpu=False,auto=False):
  return {'Id':ident,'Name':'/'+ident,'State':{'Running':True},'Config':{'Env':['NVIDIA_VISIBLE_DEVICES=GPU-test'] if gpu else []},'HostConfig':{'RestartPolicy':{'Name':'always','MaximumRetryCount':0},'AutoRemove':auto}}
 def test_cpu_autoremove_is_not_a_gpu_drain_blocker(self):
  with tempfile.TemporaryDirectory() as temp,patch.object(executor,'STATE',Path(temp)):
   w=executor.Executor({},{});cs=[self.container('cpu',auto=True),self.container('gpu',gpu=True)]
   def run(args,*a):
    if args[0]=='systemctl':return 'active'
    if args[:2]==['docker','inspect']:return json.dumps(cs)
    if args[:2]==['docker','ps']:return 'cpu\ngpu'
    if args[0]=='nvidia-smi':return ''
    self.fail(args)
   w.run=run;w.preflight_workloads();self.assertEqual(w.r['cpu_kept'],['cpu'])
   cs[1]['HostConfig']['AutoRemove']=True
   with self.assertRaisesRegex(AssertionError,'AutoRemove GPU'):w.preflight_workloads()
 def test_drain_keeps_cpu_daemon_and_restart_policy(self):
  with tempfile.TemporaryDirectory() as temp,patch.object(executor,'STATE',Path(temp)),patch.object(executor,'pci',return_value={}),patch.object(executor,'aer',return_value={}):
   w=executor.Executor({},{});calls=[]
   cs=[{'id':n,'name':n,'running':True,'policy':{'Name':'always'},'gpu_uuids':[] if n=='cpu' else ['GPU-test']} for n in ['cpu','gpu']]
   def preflight():w.r.update(containers=cs,cpu_kept=['cpu'])
   w.preflight_workloads=preflight;w.services=lambda:{};w.stop_native_children=lambda:None
   def run(args,*a):
    calls.append(args)
    if args[:2]==['docker','ps']:return 'cpu'
    if args[0]=='fuser':w.r['commands'].append({'rc':1,'out':'','err':''})
    return ''
   w.run=run;w.capture_and_drain()
   self.assertIn(['docker','stop','--time','60','gpu'],calls)
   self.assertFalse(any(c[:2]==['docker','stop'] and 'cpu' in c for c in calls))
   self.assertFalse(any(c[:2]==['docker','update'] and 'cpu' in c for c in calls))
   self.assertFalse(any(c[:2]==['systemctl','stop'] and ('docker.service' in c or 'docker.socket' in c) for c in calls))
if __name__=='__main__':unittest.main()
