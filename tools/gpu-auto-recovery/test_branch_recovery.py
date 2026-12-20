"""Offline simulations only. Use the existing temporary PCI and sysfs fixtures."""
import io
import unittest
from unittest.mock import Mock, patch

import branch_recovery as branch
import executor
import live_switch as live
import switch_fence as sf
import test_live_switch as fixtures


class WitnessTests(unittest.TestCase):
    def test_enrollment_requires_original_gpu_and_audio_profile(self):
        from test_resources import resources
        bdf, audio = '0000:04:00.0', '0000:04:00.1'
        gpu = {'vendor': '0x10de', 'device': '0x2684', 'class': '0x030000',
               'resource': resources((1 << 30, (1 << 30) + (16 << 20) - 1, 0x200),
                                     (64 << 30, (96 << 30) - 1, 0x2200))}
        pair = {bdf: gpu, audio: {'vendor': '0x10de', 'device': '0x22ba', 'class': '0x040300'}}
        e = dict(gpus={'gpu0': dict(bdf=bdf)}, ports={}, switch_fence={}, pci=pair)
        with patch.object(branch, 'selectors'), patch.object(branch, 'pci', return_value=pair), \
                patch.object(branch, 'witness', return_value={bdf: (0, 1, 0, 0)}):
            branch.verify_enrollment(e)
            e['pci'] = {bdf: dict(gpu, device='0x2b85'), audio: dict(pair[audio], device='0x22e8')}
            with self.assertRaisesRegex(ValueError, 'profile changed'):
                branch.verify_enrollment(e)
            del pair[audio]
            with self.assertRaisesRegex(ValueError, 'Missing GPU or audio'):
                branch.verify_enrollment(e)

    def test_refs_shared_and_closed(self):
        b = ['0000:04:00.0', '0000:05:00.0']
        for state in ('1 0 2', '4 0 2', '3 1 2', '3 0 1', '3 0 0', '0 0 2'):
            rows = branch.domains(f'{b[0]} 2 3 0 2\n{b[1]} 3 {state}')
            with self.assertRaises(ValueError):
                branch.lost_pair(rows, b)
        branch.lost_pair(branch.domains(f'{b[0]} 2 3 0 2\n{b[1]} 3 3 0 2'), b)

    def test_malformed(self):
        for value in (None, '', 'x 1 1 1 1', '0000:04:00.0 1 0 -1 0',
                      '0000:04:00.0 2 0 0 -1', '0000:04:00.0 2 1 0 0\n0000:05:00.0 2 1 0 0',
                      '0000:04:00.0 1 1 0 0\n0000:04:00.0 2 1 0 0'):
            with self.assertRaises(ValueError):
                branch.domains(value)

    def test_selectors(self):
        gpus = {f'GPU-00000000-0000-0000-0000-00000000000{i}':
                dict(port=f'0000:1{i}:00.0', bdf=f'0000:2{i}:00.0') for i in range(8)}
        ports = sorted(g['port'] for g in gpus.values())
        e = dict(gpus=gpus, switch_fence=dict(live_first=True, per_gpu=True,
                 guarded_ports=ports, auto_rearm=True, branch_rebuild=True))
        cmd = 'lab_switchtec_dpc=' + ','.join(ports)
        uv = ','.join(u + '@' + g['bdf'] + '/' + g['port'] for u, g in gpus.items())
        with patch.object(branch, 'read', side_effect=[cmd, uv]):
            branch.selectors(e)
        for args in ([cmd, uv + ','], [cmd + ' ' + cmd], [cmd, uv.split(',')[0]]):
            with patch.object(branch, 'read', side_effect=args), self.assertRaises(ValueError):
                branch.selectors(e)

    def test_driver_and_workload_identity(self):
        w = Mock()
        with patch.object(branch, 'selectors'), patch.object(branch.Continuity, 'sample', return_value={}), \
                patch.object(branch, 'signature', side_effect=[('drv', []), ('drv', []),
                    ('drv', [('123', '456', 'gpu')]), ('reloaded', [])]):
            proof = branch.Continuity(w)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    proof.check(w)

    def test_dpc_readback(self):
        buf = bytearray(512)
        buf[0x100:0x104] = (0x12000001).to_bytes(4, 'little')
        buf[0x120] = 0x1d
        buf[0x126] = 9
        branch.dpc_ready(io.BytesIO(buf))
        for idx, mask in ((0x126, 1), (0x126, 2), (0x126, 8), (0x128, 1), (0x120, 2), (0x103, 2)):
            buf[idx] ^= mask
            with self.assertRaises(ValueError):
                branch.dpc_ready(io.BytesIO(buf))
            buf[idx] ^= mask

    def test_zero_bus_only(self):
        buf = bytearray(64)
        buf[:4] = bytes.fromhex('f8115240')
        buf[14] = 0x81
        branch.bus_lost(buf)
        for i in (0, 4, 14, 24, 25, 26):
            buf[i] ^= 1
            with self.assertRaises(ValueError):
                branch.bus_lost(buf)
            buf[i] ^= 1


class ReconstructionTests(unittest.TestCase):
    device = fixtures.LiveTests.device
    plan = fixtures.LiveTests.plan
    write = fixtures.LiveTests.write

    def setUp(self):
        fixtures.LiveTests.setUp(self)
        self.e['switch_fence'].update(per_gpu=True, branch_rebuild=True, auto_rearm=True,
                                     guarded_ports=sorted(self.e['ports']))
        for row in self.i['gpu_after']['gpus'].values():
            row['recovery_action'] = 'None'
        (live.MODULE / 'nvidia').mkdir(parents=True)
        self.w.r.update(managed_before=[], vllm_before=[])
        executor.atomic(self.file, self.e)

    def test_hold_on_reboot(self):
        self.assertEqual(self.plan(), self.p)
        for row in self.i['gpu_after']['gpus'].values():
            row['recovery_action'] = 'Reboot'
            self.assertEqual(self.plan()['action'], 'hold')
            row['recovery_action'] = 'None'
        self.i['trigger'].append(dict(self.i['trigger'][0], message='NVRM: LAB_REBOOT required=1'))
        self.assertEqual(self.plan()['action'], 'hold')

    def test_ambiguous_fault(self):
        self.i['trigger'].pop()
        self.assertEqual(self.plan()['action'], 'hold')

    def test_reconstruction_without_shared_unload(self):
        self.assertEqual(self.plan(), self.p)
        self.w.r['survivors'] = self.full
        owner = Mock(start=({}, []))
        rows = {g['bdf']: (i, 1, 1, 0) for i, g in enumerate(self.full.values())}
        spend = Mock()
        with patch.object(live, 'preflight'), patch.object(branch, 'Continuity', return_value=owner), \
                patch.object(branch, 'witness', return_value=rows), patch.object(sf, 'check_prior'), \
                patch.object(branch, 'verify_enrollment'):
            sf.execute(self.w, Mock(), spend, self.file)
        spend.assert_called_once_with(self.w)
        self.assertTrue(self.w.r['passed'])
        self.assertEqual(self.operations, ['remove', 'remove', 'reset_subordinate', 'rescan'])
        self.assertEqual(owner.before_remove.call_count, 3)
        self.assertTrue(self.w.r['branch_driver_kept'])
        self.w.capture_and_drain.assert_not_called()
        self.w.unload_driver.assert_not_called()
        self.w.load_driver.assert_not_called()

    def test_no_writes_when_busy(self):
        self.w.r['managed_before'] = ['gpu0']
        spend = Mock()
        with patch.object(live, 'preflight'), self.assertRaisesRegex(ValueError, 'workload'):
            branch.recover(self.w, Mock(), spend, self.file)
        spend.assert_not_called()
        self.assertEqual(self.operations, [])

    def test_stop_on_change_before_reset(self):
        owner = Mock()
        owner.before_remove.side_effect = [None, ValueError('witness changed')]
        with self.assertRaisesRegex(ValueError, 'witness'):
            live.rebuild(self.w, continuity=owner)
        self.assertEqual(self.operations, ['remove'])
        self.w.unload_driver.assert_not_called()

    def test_dead_empty_branch_only_fences_both(self):
        self.returning = 'down'
        self.w.r['survivors'] = self.survivors
        owner = Mock(start=({}, []))
        rows = {g['bdf']: (i, 1, 1, 0) for i, g in enumerate(self.survivors.values())}
        with patch.object(live, 'preflight'), patch.object(branch, 'Continuity', return_value=owner), \
                patch.object(branch, 'witness', return_value=rows), patch.object(sf, 'persist_pair') as persist:
            branch.recover(self.w, Mock(), Mock(), self.file)
        persist.assert_called_once_with(self.w, self.file, drained=True, targets=self.p['quarantine_gpu_bdfs'])
        self.assertEqual(self.operations, ['remove', 'remove', 'reset_subordinate'])
        self.assertEqual(self.w.r['expected_after_recovery'], sorted(self.survivors))
        self.assertTrue(self.w.r['passed'])
        self.w.unload_driver.assert_not_called()

    def test_partial_is_not_success(self):
        self.returning = 'partial'
        owner = Mock(start=({}, []))
        rows = {g['bdf']: (i, 1, 1, 0) for i, g in enumerate(self.survivors.values())}
        with patch.object(live, 'preflight'), patch.object(branch, 'Continuity', return_value=owner), \
                patch.object(branch, 'witness', return_value=rows), self.assertRaisesRegex(ValueError, 'Partial'):
            branch.recover(self.w, Mock(), Mock(), self.file)
        self.w.unload_driver.assert_not_called()
        self.assertFalse(self.w.r['passed'])
        self.assertFalse(self.marker.exists())


if __name__ == '__main__':
    unittest.main()
