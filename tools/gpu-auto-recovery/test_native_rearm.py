"""Native recovery controller tests, with simulated GPU faults and real marker files."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import auto_rearm as ar
import executor
import live_switch as live
import native_jobs as jobs


class NativeProfiles(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.marker = self.root / 'HOLD'
        self.stop = self.root / 'pp-server.stop'
        self.module = self.root / 'process.py'
        self.module.write_text(str(self.marker))
        self.keeper = self.root / 'pp_keep.sh'
        self.keeper.write_text('test ! -e pp-server.stop')
        self.brigid = [dict(uid=1000, kind='brigid', hashes={str(self.module):jobs.digest(self.module)},
                            launch_module=str(self.module))]
        self.prefill = [dict(uid=1000, kind='prefill', stop_marker=str(self.stop),
                             keeper_script=str(self.keeper), hashes={str(self.keeper):jobs.digest(self.keeper)})]
        # The production predicate requires root. Substitute only UID for our local fixtures.
        original = Path.stat
        def stat(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            if path in (self.root, self.marker, self.stop):
                return Mock(st_uid=0, st_mode=info.st_mode, st_nlink=info.st_nlink,
                            st_ino=info.st_ino, st_dev=info.st_dev, st_ctime_ns=info.st_ctime_ns,
                            st_size=info.st_size)
            return info
        for p in (patch.object(Path, 'stat', stat), patch.object(Path, 'lstat', stat),
                  patch.object(jobs, 'MARKER', self.marker)):
            p.start()
            self.addCleanup(p.stop)

    def test_second_fault_reuses_both_own_markers_only_while_idle(self):
        original = jobs.NativeJobs(self.prefill, self.root)
        record = original.hold()
        self.assertEqual(set(record), {str(self.marker), str(self.stop)})
        with self.assertRaisesRegex(AssertionError, 'held for review'):
            jobs.NativeJobs(self.prefill, self.root).verify()
        again = jobs.NativeJobs(self.prefill, self.root, record)
        with patch.object(jobs, 'send') as send:
            self.assertEqual(again.hold(), record)
            again.drain()
            send.assert_not_called()
            again.rows['unexpected'] = {}
            with self.assertRaisesRegex(AssertionError, 'started while held'):
                again.hold()
        other = self.root / 'replacement'
        other.write_text(self.stop.read_text())
        os.replace(other, self.stop)
        with self.assertRaisesRegex(AssertionError, 'hold changed'):
            again.verify()

    def test_never_overwrite_external_or_dangling_marker(self):
        self.stop.write_text('manual')
        w = jobs.NativeJobs(self.prefill, self.root)
        with self.assertRaises(AssertionError):
            w.hold()
        self.assertEqual(self.stop.read_text(), 'manual')
        self.assertFalse(self.marker.exists())
        self.stop.unlink()
        self.stop.symlink_to(self.root/'missing')
        with self.assertRaises(AssertionError):
            w.hold()
        self.assertFalse(self.stop.exists())

    def worker(self):
        record = jobs.NativeJobs(self.brigid, self.root).hold()
        e = dict(native_units=[], native_job_adapters=self.brigid, gpus={'A':{},'B':{}},
                 switch_fence=dict(native_rearm=True, auto_rearm=True, live_first=True, per_gpu=True))
        result = dict(native_hold=record, managed_before=[], vllm_before=[], cpu_kept=['cpu'],
                      survivors={'A':{}}, failed_uuids=['B'], live_recovered=False,
                      expected_after_recovery=['A'], guards={}, services={'docker.service':{'ActiveState':'active'}})
        w = Mock(e=e, r=result, plan={'quarantine_gpu_uuids':['B']})
        self.pids = ''
        self.containers = 'cpu'
        def run(args, *unused):
            if args[0]=='nvidia-smi':
                return self.pids
            if args[:2]==['docker','ps']:
                return self.containers
            if args == ['systemctl','daemon-reload']:
                return ''
            if args[:2]==['systemctl','is-active']:
                return 'active'
            if args[:3]==['systemctl','show',live.SISC]:
                return 'not-found'
            self.fail(args)
        w.run.side_effect = run
        w.gpu.return_value = result['survivors']
        return w

    def test_restore_opens_only_the_system_hold(self):
        w = self.worker()
        state = self.root / 'state'
        state.mkdir()
        (state/'HOLD').write_text('One recovery attempt in progress; do not auto-rearm.\n')
        with patch.object(live, 'STATE', state):
            live.restore(w)
        self.assertTrue(self.marker.is_file())
        self.assertFalse((state/'HOLD').exists())
        self.assertEqual(w.r['native_workloads'], 'held_for_binding_review')
        self.assertTrue(w.r['survivor_admission_opened'])
        self.assertEqual(w.r['managed_after'], [])

    def test_role_and_workload_requirements(self):
        w = self.worker()
        live.native_quiet(w, w.r)
        for change in (dict(idle_guard={}), dict(managed_pairs=[['A','B']]), dict(auto_rearm=False)):
            with patch.dict(w.e['switch_fence'], change), self.assertRaises(ValueError):
                live.native_quiet(w, w.r)
        self.pids = '77'
        with self.assertRaisesRegex(ValueError, 'GPU work returned'):
            live.native_quiet(w, w.r)
        self.pids = ''
        self.containers = 'other'
        with self.assertRaisesRegex(ValueError, 'CPU workload'):
            live.native_quiet(w, w.r)
        self.containers = 'cpu'
        self.module.write_text('changed')
        with self.assertRaisesRegex(AssertionError, 'launcher or executable changed'):
            live.native_quiet(w, w.r)

    def test_native_samples_verify_docker_recorder_and_unchanged_markers(self):
        w = self.worker()
        w.e.update(host_uuid='h', boot='b')
        c = Mock()
        c.command.return_value = 'docker-epoch'
        with patch.object(ar, 'HealthProbe', return_value=w), \
             patch.object(ar, 'read', side_effect=['h','b']*2), \
             patch.object(ar, 'telemetry', return_value=[1,2]):
            self.assertEqual(ar.sample(c,w.e,w.r), [1,2,'native','docker-epoch'])
            w.validate_isolations.assert_called_once()
            self.marker.unlink()
            with self.assertRaises(FileNotFoundError):
                ar.sample(c,w.e,w.r)

    def test_dashboard_resumed_on_native_failure(self):
        w = self.worker()
        w.capture_and_drain.side_effect = RuntimeError('refused')
        with self.assertRaisesRegex(RuntimeError, 'refused'):
            live.recover(w, Mock(), Mock(), self.root)
        w.native_jobs.resume_dashboard_readers.assert_called_once()
        w.native_jobs.drain.assert_not_called()

    def test_second_native_drain_is_non_destructive_to_existing_guards_and_cpu(self):
        state = self.root/'recovery'
        state.mkdir()
        held = jobs.NativeJobs(self.prefill, state).hold()
        e = dict(native_job_adapters=self.prefill, switch_fence={'native_rearm':True})
        def run(args, *unused):
            if args[0] == 'systemctl':
                return 'active' if args[1]=='show' else ''
            if args[:2] == ['docker','ps']:
                return 'one'
            if args[:2] == ['docker','inspect']:
                return ('[{"Id":"one","Name":"/cpu","State":{"Running":true},'
                        '"HostConfig":{"RestartPolicy":{"Name":"always"}},"Config":{}}]')
            if args[0] in ('journalctl','nvidia-smi'):
                return ''
            self.fail(args)
        with patch.object(executor, 'STATE', state), patch.object(executor, 'pci', return_value={}), \
             patch.object(executor, 'aer', return_value={}), patch.object(jobs.NativeJobs, 'inspect_all'), \
             patch.object(jobs,'send') as send:
            w = executor.Executor(e, {'action':'recover_gpu'})
            w.native_hold = held
            w.services = lambda: {}
            w.run = run
            w.ensure_devices_idle = Mock()
            w.capture_and_drain(before_drain=Mock())
            self.assertEqual(w.r['cpu_kept'], ['one'])
            self.assertEqual(w.r['native_hold'], held)
            w.native_jobs.verify_hold()
            send.assert_not_called()
            w.ensure_devices_idle.assert_called_once()

    def test_removed_marker_cannot_be_mistaken_for_operator_release_during_validation(self):
        w = self.worker()
        self.marker.unlink()
        with patch.object(executor, 'STATE', self.root), patch.object(jobs.NativeJobs,'inspect_all'):
            for action in ['rearm_validation','recover_switch']:
                worker = executor.Executor(w.e, dict(action=action))
                worker.run = lambda args, *a: 'active' if args[0]=='systemctl' else ''
                worker.native_hold = w.r['native_hold']
                if action=='rearm_validation':
                    with self.assertRaises(FileNotFoundError):
                        worker.preflight_workloads()
                else:
                    worker.preflight_workloads()
                    self.assertIsNone(worker.native_jobs.owned_hold)
                    worker.native_jobs.inspect_all.assert_called_once()
