import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import controller
import executor
import live_switch as live
import switch_fence as sf
import test_live_switch as fixtures


class FleetProfiles(unittest.TestCase):
    job = fixtures.LiveTests.job

    def test_managed_pause_excludes_only_stopped_jobs(self):
        item = self.job(0)
        item['Config']['Labels'] = {}
        item['HostConfig']['RestartPolicy']['Name'] = 'unless-stopped'
        item['State'].update(Running=False, Status='exited')
        self.assertEqual(live.managed_devices([item], []), set())
        for change in (dict(Restarting=True), dict(Status='paused'), dict(Running=True)):
            with patch.dict(item['State'], change), self.assertRaisesRegex(ValueError, 'Unmanaged'):
                live.managed_devices([item], [])

    def test_auxiliary_registration_requires_matching_unit_and_dropins(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'disc-disk-guard.timer'
            p.write_text('timer')
            units = {p.name: {str(p):sf.digest(p)}}
            w = Mock(e={'switch_fence':{'auxiliary_units':units}})
            w.run.return_value = 'FragmentPath=' + str(p) + '\nDropInPaths='
            self.assertTrue(live.auxiliary(w, p.name))
            self.assertFalse(live.auxiliary(w, 'another.service'))
            w.run.return_value += '/new.conf'
            with self.assertRaisesRegex(ValueError, 'changed'):
                live.auxiliary(w, p.name)
            units['unregistered.service'] = {}
            with self.assertRaisesRegex(ValueError, 'Unknown'):
                live.auxiliary(w, 'unregistered.service')

    def test_engine_core_and_worker_are_gpu_jobs(self):
        w = Mock()
        w.run.return_value = 'GPU-1, VLLM::EngineCore\nGPU-2, VLLM::Worker_TP0\nGPU-3, parkd'
        self.assertEqual(live.vllm_workers(w), {'GPU-1','GPU-2'})

    def test_reviewed_quarantine_requires_matching_hash_and_port(self):
        with tempfile.TemporaryDirectory() as d, patch.object(controller, 'STATE', Path(d)):
            p = Path(d) / 'QUARANTINE'
            p.write_text(json.dumps(dict(plan=dict(source_port='port', quarantine_gpu_uuid='off'))))
            e = dict(retained_quarantine_sha256=sf.digest(p), switch_fence=dict(per_gpu=True),
                     isolated_connections=[dict(port='port', gpu_uuid='off')])
            worker = Mock()
            controller.quarantine_valid(e, worker)
            worker.validate_isolations.assert_called_once()
            with patch.dict(e, isolated_connections=[]), self.assertRaises(AssertionError):
                controller.quarantine_valid(e, worker)
            p.write_text('changed')
            with self.assertRaises(AssertionError):
                controller.quarantine_valid(e, worker)
            p.unlink()
            with self.assertRaises(AssertionError):
                controller.quarantine_valid(e, worker)

    def test_empty_port_requires_zero_width_no_children_and_matching_path(self):
        with tempfile.TemporaryDirectory() as d, patch.object(executor, 'ROOT', Path(d)):
            p = Path(d) / '0000:01:00.0'
            p.mkdir()
            for f, value in [('device','0x4052'), ('vendor','0x11f8'), ('current_link_width','0')]:
                (p/f).write_text(value)
            item = dict(port=p.name,path=str(p.resolve()))
            w = Mock(e=dict(ports={},switch_fence=dict(per_gpu=True, empty_ports=[item])))
            w.reg.return_value = 0x60
            executor.Executor.validate_isolations(w)
            with patch.dict(item, path='moved'), self.assertRaises(AssertionError):
                executor.Executor.validate_isolations(w)
            (p/'current_link_width').write_text('16')
            with self.assertRaisesRegex(AssertionError,'active link'):
                executor.Executor.validate_isolations(w)
            (p/'current_link_width').write_text('0')
            (Path(d)/'0000:02:00.0').symlink_to(p/'child')
            with self.assertRaisesRegex(AssertionError,'populated'):
                executor.Executor.validate_isolations(w)

    def test_retry_only_cuda_context_allocation_failure(self):
        error = RuntimeError('RuntimeError: CUDA error 2')
        with patch.object(controller, 'command', side_effect=[error,error,'passed']) as cmd, \
             patch.object(controller.time,'sleep') as sleep:
            self.assertEqual(controller.enrollment_transfer('test', 'bdf'), 'passed')
            self.assertEqual(cmd.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
        for failure, count in [(error,3), (RuntimeError('CUDA error 209'),1), (RuntimeError(''),1)]:
            with patch.object(controller,'command',side_effect=failure) as cmd, \
                 patch.object(controller.time, 'sleep'), self.assertRaises(RuntimeError):
                controller.enrollment_transfer('test','bdf')
            self.assertEqual(cmd.call_count,count)
