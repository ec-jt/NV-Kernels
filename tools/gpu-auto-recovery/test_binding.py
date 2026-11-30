import unittest
from executor import Executor
class BindingTests(unittest.TestCase):
 def make(self,env=None,devices=None,requests=None,runtime='runc'):
  return {'Config':{'Env':env},'HostConfig':{'Devices':devices,'DeviceRequests':requests,'Runtime':runtime}}
 def test_nullable_cpu_metadata(self):self.assertEqual(Executor.binding(self.make()),[])
 def test_unknown_nvidia_runtime(self):self.assertIsNone(Executor.binding(self.make(runtime='nvidia')))
 def test_uuid_environment(self):self.assertEqual(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=GPU-a,GPU-b'])),['GPU-a','GPU-b'])
 def test_numeric_environment_unresolved(self):self.assertIsNone(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=0'])))
 def test_all_unresolved(self):self.assertIsNone(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=all'])))
 def test_uuid_device_request(self):self.assertEqual(Executor.binding(self.make(requests=[{'DeviceIDs':['GPU-a']} ])),['GPU-a'])
 def test_null_device_request_unresolved(self):self.assertIsNone(Executor.binding(self.make(requests=[{'DeviceIDs':None,'Count':-1}])))
 def test_host_nvidia_device_unresolved(self):self.assertIsNone(Executor.binding(self.make(devices=[{'PathOnHost':'/dev/nvidia0'}])))
 def test_conflicting_requests_unresolved(self):self.assertIsNone(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=GPU-a'],requests=[{'DeviceIDs':['GPU-b']}])))
 def test_all_request_overrides_specific_environment(self):self.assertIsNone(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=GPU-a'],requests=[{'DeviceIDs':None,'Count':-1}])))
 def test_host_device_overrides_none_environment(self):self.assertIsNone(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=none'],devices=[{'PathOnHost':'/dev/nvidia0'}])))
 def test_matching_requests(self):self.assertEqual(Executor.binding(self.make(env=['NVIDIA_VISIBLE_DEVICES=GPU-a'],requests=[{'DeviceIDs':['GPU-a'],'Count':0}])),['GPU-a'])
 def test_privileged_unresolved(self):
  c=self.make(env=['NVIDIA_VISIBLE_DEVICES=GPU-a']);c['HostConfig']['Privileged']=True;self.assertIsNone(Executor.binding(c))
if __name__=='__main__':unittest.main()
