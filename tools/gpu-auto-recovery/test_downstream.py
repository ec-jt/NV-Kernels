"""Offline register captures and a simulated single-port PCI lifetime."""
import io
import struct
import unittest
from unittest.mock import Mock, patch

import branch_persistence
import branch_recovery as branch
import controller
import downstream as ds
import executor
import live_switch as live
import reversible
import switch_fence as sf
import test_live_switch as fixtures
from test_resources import resources

RESOURCE = resources((0xb8000000, 0xbbffffff, 0x200), (0x11800000000, 0x11fffffffff, 0x2200))


def image(lo=0xb8000000, mid=12, hi=0x118, index=15):
    cfg = bytearray(4096)
    struct.pack_into('<II', cfg, 0, 0x2b8510de, 3)
    struct.pack_into('<III', cfg, 16, lo, mid, hi)
    struct.pack_into('<I', cfg, 256, 0x13410001)
    struct.pack_into('<III', cfg, 0x134, 0x14010015, 0xffc00, 33 | index << 8)
    return cfg


class RegisterTests(unittest.TestCase):
    def test_runtime_window_decode(self):
        cfg = bytearray.fromhex(
            'f81152400704100000000406100001000000000000000000c2c3c300d1d10000'
            '00c000c4010001140801000010010000')
        windows = [(0xc0000000, 0xc40fffff, 0x200), (0x10800000000, 0x110140fffff, 0x2200)]
        res = '0 0 0\n' * 13 + resources(*windows)
        def decode(data):
            return ds.bridge_decode(io.BytesIO(data), '0000:c2:00.0', '0000:c3:00.0', res)
        self.assertEqual(decode(cfg), [x[:2] for x in windows])
        for index in (0, 4, 14, 24, 25, 26, 33, 35, 36, 40, 44):
            changed = cfg.copy()
            changed[index] ^= 2 if index == 4 else 1
            with self.subTest(index=index), self.assertRaises(ValueError):
                decode(changed)

    def test_runtime_staged_and_bound_readback(self):
        w = Mock(e={'gpus': {'u': {'bdf': 'b'}}}, r={'release_attempt': {}})
        row = dict(resource=RESOURCE, driver=None)
        windows = [(v[0], v[1]) for v in ds.bars(RESOURCE)]
        with patch.object(ds, 'runtime_bridge', return_value=windows), \
                patch.object(ds, 'pci', return_value={'b': row}), \
                patch.object(ds, 'read', return_value=reversible.STAGED), \
                patch.object(ds, 'inspect') as inspect:
            for cfg, cmd, staged, valid in (
                    (image(), 0, True, True), (image(), 6, True, False),
                    (image(lo=0), 0, True, False), (image(index=8), 0, True, False),
                    (image(), 0, False, False), (image(), 6, False, True)):
                cfg[4] = cmd
                row['driver'] = None if staged else 'nvidia'
                inspect.return_value = ds.decode(io.BytesIO(cfg), RESOURCE)
                if valid:
                    ds.runtime_bars(w, 'u', staged=staged)
                else:
                    with self.assertRaises(ValueError):
                        ds.runtime_bars(w, 'u', staged=staged)

    def test_high_address_and_zeroed_hardware(self):
        restored = ds.decode(io.BytesIO(image()), RESOURCE)
        self.assertTrue(restored['valid'])
        self.assertEqual(restored['addresses'], [0xb8000000, 0x11800000000])
        for cfg in (image(lo=0), image(hi=0x108), image(index=8), image(lo=0, hi=0, index=8)):
            self.assertFalse(ds.decode(io.BytesIO(cfg), RESOURCE)['valid'])
        self.assertEqual(ds.decode(io.BytesIO(cfg), RESOURCE)['bar1_size'], 256 << 20)

    def test_bad_header_type_capability_count_and_selector(self):
        for offset, value in [(0, 0xffffffff), (20, 4), (256, 0x10010001),
                              (0x13c, 1), (0x13c, 0xf20), (0x13c, 0xf41),
                              (0x13c, 0x3f21), (0x138, 0)]:
            bad = image()
            struct.pack_into('<I', bad, offset, value)
            with self.subTest(offset=offset, value=value), self.assertRaises(ValueError):
                ds.decode(io.BytesIO(bad), RESOURCE)
        with self.assertRaises(ValueError):
            ds.decode(io.BytesIO(image()[:0x13e]), RESOURCE)

    def test_only_io_alignment_flag_can_change(self):
        old = '0 0 0\n' * 13 + 'e000 efff 101\n'
        self.assertTrue(ds.same_windows(old, old.replace('101', '80101')))
        for new in (old.replace('e000', 'c000'), old.replace('101', '201'), old + '0 0 0\n'):
            self.assertFalse(ds.same_windows(old, new))
        self.assertFalse(ds.same_windows(old.replace('101', '200'), old.replace('101', '80200')))


class OnePort(unittest.TestCase):
    device = fixtures.LiveTests.device
    plan = fixtures.LiveTests.plan
    write = fixtures.LiveTests.write

    def override(self, obj, name, value):
        p = patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def bind(self, b, driver):
        path = self.tmp / 'drivers' / driver
        path.mkdir(exist_ok=True, parents=True)
        (self.root / b / 'driver').symlink_to(path)

    def setUp(self):
        fixtures.LiveTests.setUp(self)
        for mod in (branch, ds):
            self.override(mod, 'ROOT', self.root)
        self.override(ds, 'BUSES', self.tmp / 'bus')
        ds.BUSES.mkdir()
        self.e['switch_fence'].update(per_gpu=True, downstream_rebuild=True,
                                      auto_rearm=True, branch_rebuild=True,
                                      guarded_ports=sorted(self.e['ports']))
        self.rows = {}
        for i, g in enumerate(self.e['gpus'].values()):
            b, port = g['bdf'], g['port']
            self.rows[b] = (i, 0, 2, 0)
            self.bind(b, 'nvidia')
            self.bind(port, 'pcieport')
            service = self.root / port / (port + ':pcie208')
            service.mkdir()
            self.bind(service, 'dpc')
            sound = self.device(self.root / port, b[:-1] + '1', '0x10de', '0x040300')
            (sound / 'device').write_text('0x22e8')
            (sound / 'config').write_bytes(struct.pack('<II', 0x22e810de, 0))
            gpu = self.root / b
            (gpu / 'device').write_text('0x2b85')
            (gpu / 'config').write_bytes(image())
            (gpu / 'resource').write_text(RESOURCE)
            (gpu / 'boot_vga').write_text('0')
            for d in (sound, gpu, self.root / port):
                (d / 'current_link_width').write_text('16')
            for f in ('secondary_bus_number', 'subordinate_bus_number'):
                (self.root / port / f).write_text(str(int(b[5:7], 16)))
            (self.root / port / 'resource').write_text('0 0 0\n' * 13 + 'e000 efff 101\n')
        self.target = 'gpu0'
        self.w.plan = self.p = sf.single_plan(self.e, self.target, 'missing')
        self.b, = self.p['quarantine_gpu_bdfs']
        self.port, = self.p['ports']
        self.up = self.p['upstream']
        self.bind(self.up, 'pcieport')
        self.bind(self.p['management'], 'switchtec')
        bus = self.root / self.up / 'pci_bus' / self.port[:7]
        bus.mkdir(parents=True)
        (bus / 'rescan').touch()
        (ds.BUSES / self.port[:7]).symlink_to(bus)
        (self.root / self.up / 'secondary_bus_number').write_text('2')
        (self.root / self.port / 'config').write_bytes(struct.pack('<I20xI', 0x405211f8, 0x030302))
        self.e['pci'] = executor.pci()
        self.rows[self.b] = (0, 3, 0, 2)
        (self.root / self.b / 'config').write_bytes(image(lo=0, hi=0, index=8))
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != self.target}
        self.w.r.update(managed_before=['gpu1'], vllm_before=[])
        self.w.reg.side_effect = lambda b, k: {'02': 0x60, '12': 0x2104, '10': 0, '0a': 0}[k]
        self.w.validate.side_effect = lambda *a, **kw: self.w.r.update(survivors=self.full)
        self.w.resource_check.side_effect = lambda g: ds.audit(self.e, g)
        self.override(sf, 'check_prior', Mock())
        self.override(live, 'preflight', Mock())
        self.override(live, 'recover', Mock(side_effect=AssertionError('shared fallback')))
        self.override(branch, 'selectors', Mock())
        self.override(branch, 'signature', Mock(return_value=({'nvidia': 97}, [(45, 729, 'gpu1')])))
        self.override(branch, 'witness', Mock(side_effect=lambda: dict(self.rows)))
        self.override(branch, 'verify_enrollment', Mock())
        self.override(ds, 'dpc', Mock(return_value=(0, 0)))
        self.override(reversible, 'write', self.sysfs)
        self.consume = Mock()
        self.rebind = image()

    def sysfs(self, w, path, value):
        self.consume.assert_called_once_with(w)
        self.operations.append((path, value))
        if path.name == 'unbind':
            self.assertEqual(self.rows.pop(self.b), (0, 3, 0, 2))
            (self.root / self.b / 'driver').unlink()
        elif path.name == 'remove':
            for k in (self.b, self.b[:-1] + '1', self.port):
                q = self.root / k
                self.removed[k] = q.resolve()
                q.unlink()
        else:
            for k, q in self.removed.items():
                (self.root / k).symlink_to(q)
            self.bind(self.b, 'nvidia')
            (self.root / self.b / 'config').write_bytes(self.rebind)
            q = self.root / self.port / 'resource'
            q.write_text(q.read_text().replace('101', '80101'))
            self.rows[self.b] = (0, 0, 0, 0)
            self.w.gpu.return_value = self.full

    def execute(self):
        sf.execute(self.w, Mock(), self.consume, self.file)

    def test_zeroed_bars_reconstructed_with_seven_survivors(self):
        self.execute()
        self.assertEqual(self.operations, [
            (self.root.parent / 'drivers/nvidia/unbind', self.b),
            (self.root / self.port / 'remove', '1'),
            (ds.BUSES / self.port[:7] / 'rescan', '1')])
        self.assertTrue(self.w.r['passed'] and self.w.r['driver_preserved'])
        self.assertFalse(self.w.r['downstream_before']['valid'])
        self.assertTrue(self.w.r['downstream_after']['valid'])
        self.assertEqual(self.w.r['drain_scope'], ['gpu0'])
        self.w.unload_driver.assert_not_called()
        self.w.write.assert_not_called()

    def test_sticky_guard_with_restored_bars(self):
        (self.root / self.b / 'config').write_bytes(image())
        self.execute()
        self.assertTrue(self.w.r['downstream_before']['valid'])
        self.assertTrue(self.w.r['passed'])

    def test_refuse_unverified_owner_loss_or_conflicting_guard(self):
        with patch.object(branch_persistence, 'owner', side_effect=ValueError):
            for state in [(0, 3, 1, 2), (0, 0, 0, 0), (0, 4, 0, 2), (0, 3, 0, 0)]:
                self.rows[self.b] = state
                with self.assertRaises(ValueError):
                    self.execute()
        self.consume.assert_not_called()
        self.assertFalse(self.operations)

    def test_wrong_parent(self):
        (self.root / self.up / 'secondary_bus_number').write_text('4')
        with self.assertRaisesRegex(ValueError, 'Parent bus'):
            self.execute()
        self.consume.assert_not_called()

    def test_active_dpc(self):
        ds.dpc.return_value = (1, 0)
        with self.assertRaisesRegex(ValueError, 'DPC'):
            self.execute()
        self.consume.assert_not_called()

    def test_target_users_pending(self):
        self.w.r.update(managed_before=['gpu0'])
        with self.assertRaises(branch.BranchPending):
            self.execute()
        self.consume.assert_not_called()

    def test_new_references_before_detach(self):
        self.consume.side_effect = lambda _: self.rows.update({self.b: (0, 3, 1, 2)})
        with self.assertRaises(branch.BranchPending):
            self.execute()
        self.assertFalse(self.operations)

    def test_failure_after_rescan_never_escalates(self):
        self.rebind = image(index=8)
        with self.assertRaisesRegex(ValueError, 'Hardware BAR'):
            self.execute()
        self.assertFalse(self.w.r['passed'])
        self.assertEqual(len(self.operations), 3)
        self.w.validate.assert_not_called()
        self.w.unload_driver.assert_not_called()

    def test_wrong_real_bar_and_bad_survivor_block(self):
        for b in (self.b, self.e['gpus']['gpu1']['bdf']):
            (self.root / b / 'config').write_bytes(image(hi=0x218))
            with self.assertRaisesRegex(ValueError, 'BAR'):
                self.execute()
            (self.root / b / 'config').write_bytes(image())
        self.consume.assert_not_called()

    def test_pending_reboot_request_cannot_trigger_bridge_removal(self):
        self.i['trigger'] = [self.i['trigger'][1]]
        self.i['gpu_after']['gpus'] = {u: dict(g, recovery_action='None')
                                         for u, g in self.w.gpu.return_value.items()}
        self.assertEqual(controller.decide(self.e, self.i, self.h, 200), self.p)
        self.i['gpu_after']['gpus']['gpu1']['recovery_action'] = 'Reboot'
        self.assertEqual(controller.decide(self.e, self.i, self.h, 200)['action'], 'hold')

    def test_changed_client_after_unbind_stops_before_removal(self):
        self.consume.side_effect = lambda _: setattr(branch.signature, 'side_effect',
                                                     [branch.signature.return_value, ({}, [])])
        with self.assertRaisesRegex(ValueError, 'survivor process'):
            self.execute()
        self.assertEqual(len(self.operations), 1)

    def test_untrained_link_waits_without_consuming(self):
        (self.root / self.port / 'current_link_width').write_text('0')
        with self.assertRaises(branch.BranchPending):
            self.execute()
        self.consume.assert_not_called()
        self.assertFalse(self.operations)

    def test_residual_bus_master_stops_after_unbind(self):
        cfg = image()
        cfg[4] |= 4
        (self.root / self.b / 'config').write_bytes(cfg)
        with self.assertRaisesRegex(ValueError, 'detach cleanly'):
            self.execute()
        self.assertEqual(len(self.operations), 1)

    def test_non_gpu_child_blocks_removal(self):
        self.device(self.root / self.port, self.b[:-1] + '2', '0x1234', '0x010800')
        with self.assertRaises(ValueError):
            self.execute()
        self.consume.assert_not_called()

    def test_released_persistence_restored_after_failure(self):
        self.rows[self.b] = (0, 3, 4, 2)
        self.rebind = image(hi=0)
        def pause(w, rows):
            self.assertEqual(rows[self.b], (0, 3, 4, 2))
            w.r['persistence_stop_requested'] = True
            self.rows[self.b] = (0, 3, 0, 2)
        with patch.object(branch_persistence, 'sole_holder', return_value={'pid': '32'}), \
                patch.object(branch_persistence, 'pause', side_effect=pause), \
                patch.object(branch_persistence, 'resume') as resume, \
                self.assertRaisesRegex(ValueError, 'Hardware BAR'):
            self.execute()
        resume.assert_called_once_with(self.w)
        self.assertFalse(self.w.r['passed'])

    def test_changed_sibling_after_remove_stops_before_rescan(self):
        def write(w, path, value):
            self.sysfs(w, path, value)
            if path.name == 'remove':
                (self.root / '0000:02:01.0' / 'resource').write_text('changed')
        with patch.object(reversible, 'write', side_effect=write), \
                self.assertRaisesRegex(ValueError, 'Unexpected PCI changes'):
            self.execute()
        self.assertEqual(len(self.operations), 2)

    def test_cannot_unload_or_mix_runtime_profile(self):
        self.e['switch_fence']['runtime_ports'] = True
        with self.assertRaises(ValueError):
            self.execute()
        self.consume.assert_not_called()
        del self.e['switch_fence']['runtime_ports']
        with self.assertRaisesRegex(AssertionError, 'teardown prohibited'):
            executor.Executor.unload_driver(self.w)
