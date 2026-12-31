"""Exercise port ownership, local recovery, rebuild and negative paths."""
import copy
import unittest
from unittest.mock import call, patch

import executor
import gpu_recovery as gpu
import live_switch as live
import reversible as rev
import switch_fence as sf
import test_gpu_recovery as fixtures


class Reversible(unittest.TestCase):
    device = fixtures.IndividualGPU.device
    plan = fixtures.IndividualGPU.plan
    write = fixtures.IndividualGPU.write
    select = fixtures.IndividualGPU.select
    run_command = fixtures.IndividualGPU.run_command

    def setUp(self):
        fixtures.IndividualGPU.setUp(self)
        p = patch.object(rev, 'ROOT', self.root)
        p.start()
        self.addCleanup(p.stop)
        self.port = self.e['gpus']['gpu0']['port']
        self.e['switch_fence'].update(reversible_port=self.port, auto_rearm=True, idle_guard={})
        self.w.r.update(drain_started=True)
        self.select('gpu0')
        self.ctl = self.root / self.port / 'lab_gpu_isolation'
        self.ctl.write_text('isolated')
        self.dpc = dict(boot='abcd', time=199, kind='kernel',
                        message='pcieport ' + self.port + ': DPC: containment event, '
                                'status:0x0009: unmasked uncorrectable error detected')

    def test_no_release_replay_on_write_error(self):
        from unittest.mock import Mock
        w = Mock()
        rev.write(w, self.ctl, 'release')
        argv = w.run.call_args.args[0]
        with patch('sys.argv', ['-c', *argv[-2:]]), patch('os.open', return_value=99), \
                patch('os.close') as close, patch('os.write', side_effect=OSError(5, 'EIO')) as write:
            with self.assertRaises(OSError):
                exec(argv[3], {})
            write.assert_called_once_with(99, b'release\n')
            close.assert_called_once_with(99)

    def test_downstream_dpc_with_corroboration(self):
        self.i['trigger'].append(self.dpc)
        self.assertEqual(self.plan(), self.p)
        self.i['trigger'][1]['message'] = self.dpc['message'].replace(
            '0x0009: unmasked uncorrectable error', '0x0027: software trigger')
        self.assertEqual(self.plan(), self.p)
        self.i['trigger'] = [self.dpc]
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_wrong_or_unconfigured_port(self):
        self.i['trigger'].append(self.dpc)
        self.e['switch_fence']['reversible_port'] = self.e['gpus']['gpu1']['port']
        self.assertEqual(self.plan()['action'], 'ignore')
        self.assertIsNone(rev.selected(self.w))
        del self.e['switch_fence']['reversible_port']
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_expanded_fault(self):
        self.i['trigger'].append(self.dpc)
        self.i['trigger'].append(dict(self.dpc, message='pcieport 0000:00:03.1: '
                                      'DPC: containment event, ERR_FATAL received from ' + self.port))
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_reject_old_fence(self):
        self.e['offline'] = {'gpu0': {}}
        with self.assertRaises(ValueError):
            rev.selected(self.w)

    def test_preserve_driver_only_with_healthy_peers(self):
        visible = copy.deepcopy(self.full)
        del visible['gpu0']
        with patch.object(sf, 'confirm', return_value=visible):
            self.assertTrue(rev.keep_driver(self.w))
            visible['gpu1']['action'] = 'Reboot'
            self.assertFalse(rev.keep_driver(self.w))

    def test_single_path_does_not_unload(self):
        with patch.object(live, 'checked_tree'), patch.object(rev, 'keep_driver', return_value=True), \
                patch.object(rev, 'recover_local') as local:
            live.recover_hardware(self.w, self.file)
            local.assert_called_once_with(self.w, self.file)
            self.w.unload_driver.assert_not_called()
            self.w.write.assert_not_called()

    def enroll_pair(self):
        bdf = self.e['gpus']['gpu0']['bdf']
        self.e['pci'][bdf].update(vendor='0x10de', device='0x2b85')
        self.e['pci'][bdf[:-1] + '1'] = dict(vendor='0x10de', device='0x22e8')

    def test_rollback_verified_before_fencing(self):
        self.enroll_pair()
        def fail(*args):
            self.w.r['commands'].append(dict(rc=1, err='[Errno 5] Input/output error'))
            raise RuntimeError('link')
        with patch.object(rev, 'control', return_value=self.ctl), \
                patch.object(rev, 'empty', return_value=True), patch.object(rev, 'write', side_effect=fail):
            self.assertFalse(rev.release_once(self.w, 'gpu0', True))
            with self.assertRaises(ValueError):
                rev.release_once(self.w, 'gpu0', True)
            self.assertEqual(len(self.w.r['commands']), 1)

    def test_no_blind_retry_on_timeout(self):
        self.enroll_pair()
        self.w.r['commands'] = [dict(rc=124)]
        with patch.object(rev, 'control', return_value=self.ctl), \
                patch.object(rev, 'empty', return_value=True), patch.object(rev, 'write', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                rev.release_once(self.w, 'gpu0', True)

    def test_rebuilt_port_retried_only_if_empty_and_closed(self):
        self.w.plan = sf.branch(self.e, self.e['gpus']['gpu0']['root_port'])
        self.w.r['branch_reset_count'] = 1
        present = set(self.e['pci']) - {self.e['gpus']['gpu0']['bdf']}
        with patch.object(live, 'checked_tree', return_value=present), \
                patch.object(rev, 'empty', return_value=True), patch.object(rev, 'release_once') as retry:
            rev.retry_rebuilt(self.w)
            retry.assert_called_once_with(self.w, 'gpu0', loaded=False)
            retry.reset_mock()
            self.ctl.write_text('released')
            rev.retry_rebuilt(self.w)
            self.ctl.write_text('isolated')
            present.remove(self.w.plan['management'])
            rev.retry_rebuilt(self.w)
            retry.assert_not_called()

    def test_closed_failure_saves_only_target(self):
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != 'gpu0'}
        with patch.object(live, 'verify_idle'), patch.object(live, 'checked_tree'), \
                patch.object(rev, 'recycle', return_value=False), patch.object(rev, 'empty', return_value=True), \
                patch.object(sf, 'persist_pair') as fence:
            rev.recover_local(self.w, self.file)
            self.assertEqual(fence.call_args.kwargs['targets'], ['0000:03:00.0'])
            self.assertEqual(len(self.w.r['expected_after_recovery']), 7)
            self.w.unload_driver.assert_not_called()

    def test_driver_kept_and_all_return(self):
        self.w.gpu.return_value = self.full
        with patch.object(live, 'verify_idle'), patch.object(live, 'checked_tree'), \
                patch.object(rev, 'recycle', return_value=True), patch.object(sf, 'persist_pair') as fence:
            rev.recover_local(self.w, self.file)
            fence.assert_not_called()
            self.assertEqual(len(self.w.r['expected_after_recovery']), 8)
            self.assertTrue(self.w.r['live_recovered'])
            self.w.unload_driver.assert_not_called()

    def test_staged_release_verifies_both_functions_before_rebind(self):
        self.check_release('0x2b85', '0x22e8')

    def test_release_5070_ti(self):
        self.check_release('0x2c05', '0x22e9')

    def test_release_4090(self):
        self.check_release('0x2684', '0x22ba')

    def test_exact_bar_profiles(self):
        from test_resources import resources
        bdf = '0000:04:00.0'
        for model, audio, bar0, bar1 in [('0x2b85', '0x22e8', 64, 32),
                                         ('0x2c05', '0x22e9', 64, 16),
                                         ('0x2684', '0x22ba', 16, 32)]:
            gpu = {'vendor': '0x10de', 'device': model, 'class': '0x030000'}
            sound = {'vendor': '0x10de', 'device': audio, 'class': '0x040300'}
            devices = {bdf: gpu, '0000:04:00.1': sound}
            for start, m, g, flags in [(1 << 30, bar0, bar1, 0x2200),
                                       (1 << 30, 8, bar1, 0x2200),
                                       (1 << 30, bar0, 48 - bar1, 0x2200),
                                       ((1 << 30) + 1, bar0, bar1, 0x2200),
                                       (1 << 30, bar0, bar1, 0x200)]:
                gpu['resource'] = resources((start, start + (m << 20) - 1, 0x200),
                                            (64 << 30, ((64 + g) << 30) - 1, flags))
                if (start, m, g, flags) == (1 << 30, bar0, bar1, 0x2200):
                    self.assertEqual(rev.verify_profile(devices, bdf), (model, audio))
                else:
                    with self.assertRaisesRegex(ValueError, 'BAR profile'):
                        rev.verify_profile(devices, bdf)

    def test_wrong_enrollment_refused_before_link_write(self):
        self.enroll_pair()
        bdf = self.e['gpus']['gpu0']['bdf']
        with patch.object(rev, 'write') as write:
            for model in ('0x2684', '0x2c05', '0x2b87'):
                self.e['pci'][bdf]['device'] = model
                with self.assertRaisesRegex(ValueError, 'GPU/audio pair'):
                    rev.release_once(self.w, 'gpu0', True)
            self.assertNotIn('release_attempt', self.w.r)
            write.assert_not_called()

    def test_different_supported_model_after_scan_is_not_bound(self):
        with self.assertRaisesRegex(ValueError, 'Staged function mismatch'):
            self.check_release('0x2684', '0x22ba', swap=True)
        self.w.resource_check.assert_not_called()

    def runtime_width(self, width=8):
        self.e['switch_fence'].update(runtime_ports=True, guarded_ports=sorted(self.e['ports']))
        self.e['switch_fence'].pop('reversible_port')
        self.w.r.update(endpoint_scope=['gpu0'], driver_preserved=True)
        self.e['gpus']['gpu0']['width'] = width
        self.e['ports'][self.port]['baseline_link_width'] = width
        return self.ctl.with_name('lab_gpu_boot_width')

    def test_runtime_width_capability_and_legacy(self):
        attr = self.runtime_width()
        def command():
            return rev.release_command(self.w, 'gpu0', self.ctl)
        self.assertEqual(command(), ('release', None))
        attr.write_text('8\n')
        self.assertEqual(command(), ('release', 8))
        attr.write_text('4\n')
        self.assertEqual(command(), ('release x8', 4))
        for bad in ('', 'x8', '2', '16 extra'):
            attr.write_text(bad)
            with self.assertRaises(ValueError):
                command()
        self.e['switch_fence']['runtime_ports'] = False
        self.assertEqual(command(), ('release', None))

    def test_conflicting_width_rejected_before_write(self):
        self.runtime_width().write_text('16\n')
        self.enroll_pair()
        with patch.object(rev, 'control', return_value=self.ctl), patch.object(rev, 'empty',
                return_value=True), patch.object(rev, 'write') as write:
            for invalid in (16, 2, 8.0, None):
                self.e['ports'][self.port]['baseline_link_width'] = invalid
                with self.assertRaisesRegex(ValueError, 'width enrollment'):
                    rev.release_once(self.w, 'gpu0', True)
            write.assert_not_called()

    @patch('downstream.runtime_bridge')
    @patch('downstream.runtime_bars')
    def test_runtime_release_at_enrolled_width(self, check, bridge):
        self.runtime_width().write_text('16\n')
        self.check_release('0x2b85', '0x22e8', command='release x8', negotiated=8, bind=True)
        bridge.assert_called_once_with(self.w, 'gpu0')
        self.assertEqual(check.call_args_list, [call(self.w, 'gpu0', staged=True),
                                                call(self.w, 'gpu0', staged=False)])
        self.assertEqual(self.w.r['release_attempt']['boot_width'], 16)
        self.assertEqual(self.w.r['release_attempt']['negotiated_width'], 8)

    @patch('downstream.runtime_bridge')
    def test_no_bind_below_enrolled_width(self, bridge):
        self.runtime_width().write_text('16\n')
        with self.assertRaisesRegex(ValueError, 'Incomplete release'):
            self.check_release('0x2b85', '0x22e8', command='release x8', negotiated=4)
        self.w.resource_check.assert_not_called()

    @patch('downstream.runtime_bridge')
    @patch('downstream.runtime_bars', side_effect=ValueError('stale BAR1'))
    def test_stale_runtime_bar_keeps_probe_blocked(self, check, bridge):
        self.runtime_width(16)
        with self.assertRaisesRegex(ValueError, 'stale BAR1'):
            self.check_release('0x2b85', '0x22e8')
        b = self.e['gpus']['gpu0']['bdf']
        self.assertEqual(executor.read(self.root / b / 'driver_override'), rev.STAGED)
        check.assert_called_once_with(self.w, 'gpu0', staged=True)

    @patch('downstream.runtime_bridge', side_effect=ValueError('bridge changed'))
    def test_bad_bridge_stops_before_release(self, bridge):
        self.runtime_width(16)
        with self.assertRaisesRegex(ValueError, 'bridge changed'):
            self.check_release('0x2b85', '0x22e8')
        self.assertEqual(executor.read(self.ctl), 'isolated')
        self.assertNotIn('release_attempt', self.w.r)

    def check_release(self, model, sound, swap=False, command='release', negotiated=16, bind=False):
        bdf = self.e['gpus']['gpu0']['bdf']
        audio = bdf[:-1] + '1'
        self.device((self.root / self.port).resolve(), audio, '0x10de', '0x040300')
        for name, ident in ((bdf, model), (audio, sound)):
            (self.root / name / 'device').write_text(ident)
            (self.root / name / 'driver_override').write_text(rev.STAGED)
        self.e['pci'] = executor.pci()
        (self.root / self.port / 'current_link_width').write_text(str(negotiated))
        operations = []

        def write(w, path, value):
            operations.append((path.name, value))
            if value == command:
                self.ctl.write_text('released')
                if swap:
                    (self.root / bdf / 'device').write_text('0x2c05')
                    (self.root / audio / 'device').write_text('0x22e9')
            elif path.name == 'bind':
                w.resource_check.assert_called_once()
                if bind:
                    (self.root / bdf / 'driver').mkdir()
            else:
                path.write_text(value)

        with patch.object(rev, 'control', return_value=self.ctl), \
                patch.object(rev, 'empty', return_value=True), patch.object(rev, 'write', side_effect=write), \
                patch.object(live, 'checked_tree'):
            self.assertTrue(rev.release_once(self.w, 'gpu0', True))
        self.assertEqual(operations, [('lab_gpu_isolation', command),
                                      ('driver_override', ''), ('bind', bdf)])
        self.assertEqual(executor.read(self.root / audio / 'driver_override'), rev.STAGED)

    def test_switch_recovery_attempt_precedes_losses_and_driver_load(self):
        self.w.plan = sf.branch(self.e, self.e['gpus']['gpu0']['root_port'])
        order = []
        self.w.load_driver.side_effect = lambda block: order.append('load')
        self.w.gpu.return_value = self.full
        self.e['switch_fence']['auto_rearm'] = False
        with patch.object(live, 'rebuild', side_effect=lambda w: order.append('rebuild')), \
                patch.object(rev, 'retry_rebuilt', side_effect=lambda w: order.append('release')), \
                patch.object(gpu, 'pci_losses', side_effect=lambda w: (order.append('losses') or set())), \
                patch.object(live, 'checked_tree'):
            gpu.recover_devices(self.w, self.file, None)
        self.assertEqual(order, ['rebuild', 'release', 'losses', 'load'])
