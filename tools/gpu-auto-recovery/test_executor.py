import contextlib,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from executor import Executor
import controller

class ExecutionGuards(unittest.TestCase):
 def test_unit_inventory_ignores_multiline_descriptions(self):
  worker=Executor.__new__(Executor);worker.e={'native_units':[{'unit':'sisc-node.service'}]}
  worker.run=Mock(side_effect=[json.dumps([
   {'unit':'storage.service','description':'Storage\n\n nvidia-fake.service'},
   {'unit':'sisc-node.service','description':'GPU supervisor'}]),'ActiveState=active'])
  self.assertEqual(worker.services(),{'sisc-node.service':{'ActiveState':'active'}})
  self.assertIn('--output=json',worker.run.call_args_list[0].args[0])
  self.assertEqual(worker.run.call_count,2)
 def test_fault_during_reset_is_not_hidden_by_later_validation_start(self):
  worker=Executor.__new__(Executor);worker.r={'validation_started':9999,'commands':[{'rc':0,'err':''}]};worker.save=Mock()
  worker.run=Mock(side_effect=['old triggering fault\n-- cursor: s=abc;i=123\n','UBSAN: array-index-out-of-bounds during reset'])
  worker.start_kernel_log_window()
  with self.assertRaises(AssertionError):worker.check_kernel_log_window()
  self.assertIn('--after-cursor=s=abc;i=123',worker.run.call_args.args[0])
 def test_uvm_slab_teardown_fails_validation(self):
  worker=Executor.__new__(Executor)
  worker.r={'kernel_log_cursor':'cursor','commands':[{'rc':0,'err':''}]}
  for line in ('BUG uvm_gpu_chunk_5 (Tainted: G B W)', 'Objects remaining on __kmem_cache_shutdown()',
               'kmem_cache_destroy uvm_gpu_chunk_5: Slab cache still has objects',
               'WARNING: mm/slub.c:1227 at __kmem_cache_shutdown'):
   worker.run=Mock(return_value=line)
   with self.assertRaises(AssertionError):worker.check_kernel_log_window()
 def test_missing_cursor_refuses_hardware_window(self):
  worker=Executor.__new__(Executor);worker.r={};worker.save=Mock();worker.run=Mock(return_value='No journal cursor')
  with self.assertRaises(AssertionError):worker.start_kernel_log_window()
  self.assertNotIn('kernel_log_cursor',worker.r)
 def test_empty_kernel_window_is_valid_but_journal_failure_is_not(self):
  worker=Executor.__new__(Executor);worker.r={'kernel_log_cursor':'cursor','commands':[{'rc':1,'err':''}]}
  worker.run=Mock(return_value='-- No entries --')
  worker.check_kernel_log_window()
  worker.r['commands'][-1]['err']='Failed to open journal'
  with self.assertRaises(AssertionError):worker.check_kernel_log_window()
  worker.r['commands'][-1]={'rc':1,'err':''};worker.run=Mock(return_value='')
  with self.assertRaises(AssertionError):worker.check_kernel_log_window()
 def test_survivors_admitted_only_after_launchers_guarded(self):
  with tempfile.TemporaryDirectory() as d,patch('executor.STATE',Path(d)):
   state=Path(d);(state/'HOLD').write_text('held')
   worker=Executor.__new__(Executor);worker.w=state/'attempt';worker.e={'boot':'same-boot'}
   worker.plan={'expected_survivors':['healthy']}
   worker.r={'survivors':{'healthy':{}},'services':{'docker.service':{},'disc-eyes.service':{}}}
   (state/'QUARANTINE').write_text(json.dumps({'attempt':str(worker.w),'boot':'same-boot'}))
   worker.release=Mock();worker.save=Mock()
   worker.guard=Mock(side_effect=lambda u,m:self.assertTrue((state/'HOLD').exists()))
   worker.run=Mock(side_effect=lambda a:self.assertTrue((state/'HOLD').exists()))
   worker.admit_validated_survivors()
   worker.guard.assert_called_once_with('disc-eyes.service',state/'QUARANTINE')
   self.assertFalse((state/'HOLD').exists());self.assertTrue(worker.r['survivor_admission_opened'])
 def test_unvalidated_survivors_keep_host_held(self):
  with tempfile.TemporaryDirectory() as d,patch('executor.STATE',Path(d)):
   state=Path(d);(state/'HOLD').write_text('held')
   worker=Executor.__new__(Executor);worker.w=state/'attempt';worker.e={'boot':'same-boot'}
   worker.plan={'expected_survivors':['healthy']};worker.r={'survivors':{}}
   (state/'QUARANTINE').write_text(json.dumps({'attempt':str(worker.w),'boot':'same-boot'}))
   with self.assertRaises(AssertionError):worker.admit_validated_survivors()
   self.assertTrue((state/'HOLD').exists())
 def test_capture_failure_does_not_stop_services(self):
  with tempfile.TemporaryDirectory() as d,patch('executor.STATE',Path(d)),patch('executor.fcntl.flock'),patch('builtins.open',unittest.mock.mock_open()),contextlib.redirect_stdout(io.StringIO()):
   worker=Executor.__new__(Executor);worker.e={};worker.plan={'action':'hold'};worker.w=Path(d)
   worker.r={'commands':[],'passed':False,'services':{'lab-pcie-watch.service':{'ActiveState':'active'}}}
   worker.identity=Mock();worker.save=Mock();worker.run=Mock()
   worker.capture_and_drain=Mock(side_effect=RuntimeError('bad preflight metadata'))
   result=worker.execute('')
   self.assertEqual(result['phase'],'preflight_rejected');worker.run.assert_not_called()
   self.assertFalse((Path(d)/'HOLD').exists())
 def test_busy_maintenance_does_not_consume_attempt(self):
  with patch('controller.Executor') as factory,patch('controller.atomic') as write,contextlib.redirect_stdout(io.StringIO()):
   factory.return_value.execute.side_effect=BlockingIOError()
   controller.perform({}, {'action':'hold'})
   write.assert_not_called()
 def test_second_invocation_cannot_overwrite_consumed_attempt(self):
  control={'state':'partial_recovery_validated','attempt_used':True}
  def execute(_roundtrip,on_locked):
   try:on_locked(Mock())
   except AssertionError:return {'passed':False,'phase':'preflight_rejected'}
   raise AssertionError('Should have refused used attempt')
  with patch('controller.Executor') as factory,patch('controller.load',return_value=control),patch('controller.atomic') as write:
   factory.return_value.execute.side_effect=execute
   controller.perform({}, {'action':'hold'})
   write.assert_not_called()

 def test_disarm_wins_before_hardware_lock(self):
  control={'armed':False,'attempt_used':False,'state':'operator_disarmed'}
  def execute(_roundtrip,on_locked):
   try:on_locked(Mock())
   except AssertionError:return {'passed':False,'phase':'preflight_rejected'}
   raise AssertionError('Disarmed recovery was accepted')
  with patch('controller.Executor') as factory,patch('controller.load',return_value=control),patch('controller.atomic') as write:
   factory.return_value.execute.side_effect=execute
   controller.perform({}, {'action':'hold'})
   write.assert_not_called()

if __name__=='__main__':unittest.main()
