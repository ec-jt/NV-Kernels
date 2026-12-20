import json
import unittest
from unittest.mock import Mock, patch

import controller
import executor
import live_switch as live
import switch_fence as sf
import test_switch_fence as fixtures


class LiveTests(unittest.TestCase):
    device = fixtures.SwitchTests.device
    plan = fixtures.SwitchTests.plan

    def setUp(self):
        fixtures.SwitchTests.setUp(self)
        for obj, name, value in [(live, 'ROOT', self.root), (live, 'STATE', self.state),
                                 (live, 'MODULE', self.tmp / 'mock-module'),
                                 (live.time, 'sleep', Mock())]:
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.e['switch_fence']['live_first'] = True
        self.w.plan = self.p = self.plan()
        self.assertEqual(self.p['action'], 'recover_switch')
        self.root_port = self.root / self.p['root_port']
        (self.root_port / 'resource').write_text('reserved')
        (self.root_port / 'current_link_width').write_text('16')
        (self.root_port / 'config').write_bytes(bytes(25) + b'\x01' + bytes(38))
        self.w.r.update(pci_before=executor.pci(), commands=[], passed=False)
        self.e['pci'] = executor.pci()
        self.e['peer_check'] = str(self.root_port / 'resource')
        self.e['peer_sha256'] = sf.digest(self.e['peer_check'])
        self.w.config_valid.return_value = True
        self.w.run.side_effect = None
        self.full = {u: dict(bdf=g['bdf'], width=16, action='None') for u, g in self.e['gpus'].items()}
        self.w.write.side_effect = self.write
        self.returning = 'both'
        self.removed = {}
        self.operations = []
        self.w.unload_driver.side_effect = lambda: self.operations.append('unload')
        self.w.load_driver.side_effect = lambda block: self.operations.append('load')
        executor.atomic(self.file, self.e)

    def write(self, path):
        self.operations.append(path.name)
        if path.name == 'remove':
            self.assertIn(path.parent.name, [self.p['upstream'], self.p['management']])
            parent = path.parent.resolve()
            for b in list(self.root.iterdir()):
                if b == path.parent or parent in b.resolve().parents:
                    self.removed[b.name] = b.resolve()
                    b.unlink()
        elif path.name == 'reset_subordinate':
            self.assertEqual(path.parent, self.root_port)
            if self.returning == 'down':
                (path.parent / 'current_link_width').write_text('0')
        elif path.name == 'rescan':
            self.assertEqual(str(path), '/sys/class/pci_bus/0000:01/rescan')
            if self.returning == 'empty':
                return
            for b, d in self.removed.items():
                if self.returning == 'partial' and b == self.p['quarantine_gpu_bdfs'][0]:
                    continue
                (self.root / b).symlink_to(d)
                (d / 'config').write_bytes(b'\x01' * 64)
        else:
            self.fail(str(path))

    def test_legacy_rebuild_still_requires_unloaded_driver(self):
        (live.MODULE / 'nvidia').mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'NVIDIA loaded during rebuild'):
            live.rebuild(self.w)
        self.assertFalse(self.operations)

    def test_full_recovery_resets_once_without_pin(self):
        self.w.gpu.return_value = self.full
        live.recover_hardware(self.w, self.file)
        self.assertEqual(self.operations, ['unload', 'remove', 'remove', 'reset_subordinate', 'rescan', 'load'])
        self.assertTrue(self.w.r['live_recovered'])
        self.assertEqual(self.w.validate.call_args.kwargs['expected'], sorted(self.full))
        self.assertFalse(self.marker.exists())

    def fallback(self, state):
        self.returning = state
        live.recover_hardware(self.w, self.file)
        self.assertEqual(self.operations.count('reset_subordinate'), 1)
        self.assertEqual(self.operations[-1], 'load')
        self.assertEqual(controller.load(self.marker)['plan'], self.p)
        self.assertEqual(self.w.validate.call_args.kwargs['expected'], sorted(self.survivors))
        self.assertFalse(self.w.r['live_recovered'])
        for b in self.p['quarantine_gpu_bdfs']:
            if (self.root / b).exists():
                self.assertEqual(executor.read(self.root / b / 'driver_override'), sf.FENCE)

    def test_dead_link_no_scan(self):
        self.fallback('down')
        self.assertNotIn('rescan', self.operations)

    def test_live_link_but_switch_absent(self):
        self.fallback('empty')
        self.assertIn('rescan', self.operations)

    def test_partial_rescan_pins_returning_half(self):
        self.fallback('partial')

    def test_driver_does_not_see_returned_pair(self):
        self.fallback('both')
        self.assertEqual(self.operations.count('unload'), 2)
        self.w.ensure_devices_idle.assert_called_once()

    def test_outside_device_or_allocation_change_is_not_a_fallback(self):
        for failure in ('missing', 'unknown'):
            with self.subTest(failure):
                self.w.gpu.return_value = dict(self.survivors)
                if failure == 'missing':
                    self.w.gpu.return_value.pop('gpu3')
                else:
                    self.w.gpu.return_value['other'] = self.full['gpu0']
                with patch.object(live, 'rebuild', return_value=True), self.assertRaisesRegex(ValueError, 'Unexpected GPU'):
                    live.recover_hardware(self.w, self.file)
                self.assertFalse(self.marker.exists())
        (self.root / self.full['gpu6']['bdf'] / 'resource').write_text('moved')
        with self.assertRaisesRegex(ValueError, 'Outside-branch'):
            live.recover_hardware(self.w, self.file)
        self.assertFalse(self.marker.exists())

    def test_new_child_never_resets(self):
        self.device(self.root_port, '0000:01:01.0', '0x1234')
        with self.assertRaises(ValueError):
            live.recover_hardware(self.w, self.file)
        self.w.unload_driver.assert_not_called()

    def test_no_scan_on_corrupt_width_or_moved_secondary_bus(self):
        (self.root_port / 'config').write_bytes(b'\x05' * 64)
        with self.assertRaisesRegex(ValueError, 'Secondary bus'):
            live.recover_hardware(self.w, self.file)
        self.assertNotIn('rescan', self.operations)
        self.assertFalse(self.marker.exists())

    def test_timed_out_reset_cannot_be_retried_or_classified(self):
        def timeout(path):
            if path.name == 'reset_subordinate':
                self.w.r['commands'].append(dict(rc=124))
                raise RuntimeError('timeout')
            self.write(path)
        self.w.write.side_effect = timeout
        with self.assertRaises(RuntimeError):
            live.recover_hardware(self.w, self.file)
        with self.assertRaisesRegex(ValueError, 'already attempted'):
            live.rebuild(self.w)
        self.assertFalse(self.marker.exists())
        self.w.load_driver.assert_not_called()

    def test_controller_uses_one_budget_for_reset_and_fallback(self):
        self.returning = 'down'
        executor.atomic(self.state / 'control.json', dict(armed=True, attempt_used=False, budget_id='one'))
        executor.atomic(self.state / 'status.json', self.h)
        executor.atomic(self.state / 'latest-incident.json', dict(captured_at=200))
        def drain(before_drain):
            self.w.r['services'] = {}
            before_drain([])
            self.assertTrue(controller.load(self.state / 'control.json')['attempt_used'])
            self.w.r['drain_started'] = True
        self.w.capture_and_drain.side_effect = drain
        with patch('controller.WATCH', self.state), patch('controller.Executor', return_value=self.w), \
             patch('controller.open', return_value=(self.tmp / 'lock').open('w')), \
             patch('switch_fence.check_registration'), patch('controller.print'), \
             patch('controller.time.time', return_value=205), patch('live_switch.preflight'), \
             patch('live_switch.restore') as restore:
            controller.perform_switch(self.e, self.p, self.i)
            c = controller.load(self.state / 'control.json')
            self.assertEqual(c['state'], 'switch_fenced_validated', c)
            self.assertFalse(c['armed'])
            self.assertTrue(c['attempt_used'])
            self.assertEqual(c['budget_id'], 'one')
            controller.tick()
            restore.assert_called_once()
            self.assertEqual(self.operations.count('reset_subordinate'), 1)

    def test_preflight_denial_cannot_consume(self):
        self.w.r['services'] = {}
        self.w.capture_and_drain.side_effect = lambda before_drain: before_drain([])
        consume = Mock()
        with self.assertRaises(ValueError):
            sf.execute(self.w, Mock(), consume, self.file)
        consume.assert_not_called()
        self.assertFalse(self.operations)

    def job(self, number):
        uuid = 'GPU-' + str(number)
        return dict(Id='job' + str(number), Name='/managed', State={'Running': True},
                    Config=dict(Env=['NVIDIA_VISIBLE_DEVICES=' + uuid],
                                Labels={'sisc': 'host/job', 'sisc.card': str(number)}),
                    HostConfig={'RestartPolicy': {'Name': 'no'}})

    def test_only_managed_explicit_jobs(self):
        for change in ({'Privileged': True}, {'AutoRemove': True},
                       {'RestartPolicy': {'Name': 'always'}}, {'Devices': ['nvidia0']}):
            job = self.job(1)
            job['HostConfig'].update(change)
            with self.assertRaises(ValueError):
                live.managed_devices([job], ['GPU-1'])
        job = self.job(1)
        job['Config']['Labels'] = {}
        with self.assertRaises(ValueError):
            live.managed_devices([job], ['GPU-1'])
        with self.assertRaises(ValueError):
            live.managed_devices([self.job(1)], ['GPU-2'])

    def test_serial_model_startup_has_a_bounded_window(self):
        self.assertEqual(live.startup_limit(1), 420)
        for n in (6, 7, 8):
            self.assertGreater(live.startup_limit(n), 190*n)
        self.assertEqual(live.startup_limit(20), 1800)

    def test_restore_sisc_on_six_preserves_cpu_and_waits_for_workers(self):
        (self.state / 'HOLD').write_text('One recovery attempt in progress; do not auto-rearm.\n')
        jobs = [self.job(i) for i in range(2, 8)]
        survivors = {'GPU-' + str(i): {} for i in range(2, 8)}
        self.w.plan['expected_survivors'] = sorted(survivors)
        self.w.gpu.return_value = survivors
        busy = ['GPU-' + str(i) for i in range(8)]
        self.w.r.update(expected_after_recovery=sorted(survivors), live_recovered=False,
                        services={u: {'ActiveState': 'active'} for u in
                                  (live.SISC, 'docker.service', 'lab-pcie-watch.service')},
                        managed_before=busy, vllm_before=busy, survivors=survivors,
                        guards={}, cpu_kept=['cpu'])
        calls = []
        def run(args, *other):
            calls.append(args)
            if args[:2] == ['docker', 'ps']:
                if (self.state / 'HOLD').exists():
                    return 'cpu'
                return '\n'.join(['cpu'] + [c['Id'] for c in jobs])
            if args[:2] == ['docker', 'inspect']:
                return json.dumps(jobs)
            if args[:2] == ['systemctl', 'is-active']:
                return 'active'
            if args[:2] in (['systemctl', 'start'], ['systemctl', 'daemon-reload']):
                self.assertFalse((self.state / 'HOLD').exists())
                return ''
            self.fail(args)
        self.w.run.side_effect = run
        with patch('live_switch.time.monotonic', side_effect=[0, 31, 41]), \
             patch('live_switch.vllm_workers', side_effect=[set(), set(survivors)]) as workers:
            live.restore(self.w)
        self.assertEqual(workers.call_count, 2)
        self.assertEqual(self.w.r['managed_after'], sorted(survivors))
        self.assertEqual(calls.count(['systemctl', 'start', live.SISC]), 1)
        self.assertNotIn(['systemctl', 'start', 'docker.service'], calls)

    def test_unvalidated_survivors_cannot_open_hold(self):
        (self.state / 'HOLD').write_text('held')
        self.w.r.update(live_recovered=False, expected_after_recovery=sorted(self.survivors),
                        survivors=self.full)
        with self.assertRaises(ValueError):
            live.restore(self.w)
        self.assertTrue((self.state / 'HOLD').exists())
        self.w.run.assert_not_called()

    def test_validation_error_after_reset_never_restarts_jobs(self):
        self.e['recorder_units'] = []
        self.w.r.update(drain_started=True, services={})
        self.w.gpu.return_value = self.full
        self.w.validate.side_effect = ValueError('bad peer test')
        with patch('live_switch.restore') as restore, self.assertRaisesRegex(ValueError, 'bad peer'):
            live.recover(self.w, Mock(), Mock(), self.file)
        restore.assert_not_called()
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.w.r['passed'])

    def test_custom_slice_only_for_exact_supervisor(self):
        w = executor.Executor.__new__(executor.Executor)
        w.r = {'native_units': {live.SISC: '/sisc.slice/' + live.SISC}}
        w.e = {'switch_fence': {}}
        with self.assertRaises(AssertionError):
            w.stop_native_children()
        w.e = self.e
        with patch('executor.Path.rglob', return_value=[]):
            w.stop_native_children()
            w.r['native_units'][live.SISC] = '/sisc.slice/other.service'
            with self.assertRaises(AssertionError):
                w.stop_native_children()


if __name__ == '__main__':
    unittest.main()
