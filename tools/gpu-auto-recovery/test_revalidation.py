import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import controller

class BootRevalidation(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.state=self.root/'state';self.state.mkdir();self.config=self.root/'host.json'
  self.config.write_text(json.dumps({'revalidate_after_boot':True}))
  self.write('enrollment.json',{'boot':'old','armed_at':1})
  self.patches=[patch.object(controller,'STATE',self.state),patch.object(controller,'CONFIG',self.config),patch.object(controller,'read',return_value='new'),patch.object(controller.fcntl,'flock'),patch.object(controller,'open',side_effect=lambda p,*a,**kw: open(self.root/'lock' if str(p)=='/run/lock/danucore-gpu-maintenance.lock' else p,*a,**kw),create=True)]
  for p in self.patches:p.start()
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.tmp.cleanup()
 def write(self,n,d):(self.state/n).write_text(json.dumps(d))
 def control(self,**kw):
  d={'armed':True,'attempt_used':False,'budget_id':'budget-unchanged','state':'armed'};d.update(kw);self.write('control.json',d);return d
 def test_unused_boot_runs_only_validation(self):
  before=self.control()
  with patch.object(controller,'enrollment') as validate,patch.object(controller,'perform') as reset:
   controller.tick();validate.assert_called_once_with(after_boot=True);reset.assert_not_called()
  self.assertEqual(json.loads((self.state/'control.json').read_text()),before)
 def test_spent_budget_never_boot_revalidates(self):
  before=self.control(attempt_used=True)
  with patch.object(controller,'enrollment') as validate:
   controller.tick();validate.assert_not_called()
  self.assertEqual(json.loads((self.state/'control.json').read_text()),before)
 def test_operator_disarm_stays_disarmed(self):
  self.control(armed=False,state='operator_disarmed')
  with patch.object(controller,'enrollment') as validate:
   controller.tick();validate.assert_not_called()
 def test_failed_validation_preserves_budget_and_waits(self):
  self.control()
  with patch.object(controller,'enrollment',side_effect=AssertionError('missing GPU')) as validate:
   controller.tick();controller.tick();self.assertEqual(validate.call_count,1)
  c=json.loads((self.state/'control.json').read_text());self.assertEqual(c['budget_id'],'budget-unchanged');self.assertFalse(c['attempt_used']);self.assertEqual(c['state'],'boot_revalidation_pending')
 def test_boot_validation_does_not_bypass_explicit_permission(self):
  self.config.write_text('{}');self.control()
  with patch.object(controller,'enrollment') as validate:
   controller.tick();validate.assert_not_called()
  self.assertFalse(json.loads((self.state/'control.json').read_text())['armed'])

if __name__=='__main__':unittest.main()
