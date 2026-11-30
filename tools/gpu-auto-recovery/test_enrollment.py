import unittest
from enrollment_config import validate_config,prepare_allowed,metadata_complete

class EnrollmentGuards(unittest.TestCase):
 def test_requires_exact_identity_and_gpu_uuid_set(self):
  uuid='e9184000-7983-11ec-8000-000000000001'
  g=['GPU-e9184000-7983-11ec-8000-00000000000'+str(i) for i in (1,2)]
  c=dict(version=1,host_uuid=uuid,allow_managed_gpu_pause=True,expected_gpu_uuids=g,peer_check='/opt/peer',peer_sha256='a'*64)
  self.assertEqual(validate_config(c,uuid),set(g))
  for changes in ({'host_uuid':'other'},{'allow_managed_gpu_pause':False},{'expected_gpu_uuids':[g[0],g[0]]},{'peer_sha256':'bad'}):
   with self.assertRaises(AssertionError):validate_config(c|changes,uuid)
 def test_deployment_cannot_reset_attempt_budget(self):
  prepare_allowed(None)
  prepare_allowed({'armed':False,'attempt_used':False,'state':'maintenance_disarmed'})
  for state in ('held_after_failure','partial_recovery_validated','preflight_rejected'):
   with self.assertRaises(AssertionError):prepare_allowed({'armed':False,'attempt_used':True,'state':state})
   prepare_allowed({'armed':False,'attempt_used':True,'state':state},new_attempt=True)
  for c in ({'armed':True},{'state':'attempt_started'}):
   with self.assertRaises(AssertionError):prepare_allowed(c,new_attempt=True)
 def test_stale_stopped_entries_do_not_hide_running_jobs(self):
  self.assertEqual(metadata_complete(['a','b'],['a'],[{'Id':'a','State':{'Running':True}}]),['b'])
  with self.assertRaises(AssertionError):metadata_complete(['a','b'],['a','b'],[{'Id':'a','State':{'Running':True}}])
  with self.assertRaises(AssertionError):metadata_complete(['a'],[],[{'Id':'a','State':{'Running':True}}])
if __name__=='__main__':unittest.main()
