import hashlib,json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
import controller
from executor import Executor

class QuarantineAdmission(unittest.TestCase):
 def test_retained_quarantine_requires_exact_operator_record(self):
  with tempfile.TemporaryDirectory() as tmp,patch.object(controller,'STATE',Path(tmp)):
   p=Path(tmp)/'QUARANTINE';q={'plan':{'source_port':'0000:c2:00.0','quarantine_gpu_uuid':'GPU-bad'}};p.write_text(json.dumps(q));probe=Mock()
   c={'retained_quarantine_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'isolated_connections':[{'port':'0000:c2:00.0','gpu_uuid':'GPU-bad'}]}
   controller.quarantine_valid(c,probe,boot_policy=True);probe.validate_isolations.assert_called_once_with(boot_policy=True)
   for bad in ({},c|{'isolated_connections':[]},c|{'retained_quarantine_sha256':'0'*64}):
    with self.assertRaises(AssertionError):controller.quarantine_valid(bad,probe)
   p.write_text(json.dumps(q|{'new_fault':True}))
   with self.assertRaises(AssertionError):controller.quarantine_valid(c,probe)
 def test_module_admission_needs_current_boot_proof_and_exact_file(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/'modules.conf';p.write_text('install nvidia /bin/false\n');ready=Path(tmp)/'ready';ready.write_text('boot1\n')
   w=Executor.__new__(Executor);w.e={'boot':'boot1','module_admission_blocks':[{'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'ready_file':str(ready)}]}
   self.assertEqual(set(w.approved_module_blocks()),{str(p)})
   ready.write_text('oldboot')
   with self.assertRaisesRegex(AssertionError,'incomplete'):w.approved_module_blocks()
   ready.write_text('boot1');p.write_text('changed')
   with self.assertRaisesRegex(AssertionError,'changed'):w.approved_module_blocks()
 def test_plain_host_has_no_bypass(self):
  w=Executor.__new__(Executor);w.e={};self.assertEqual(w.approved_module_blocks(),{})
if __name__=='__main__':unittest.main()
