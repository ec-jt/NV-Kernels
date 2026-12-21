"""Offline reproduction of a sibling returning before a latched port."""
from contextlib import ExitStack
from unittest.mock import patch
import unittest

import branch_recovery as br
import executor
import live_switch as live
import switch_fence as sf
import switch_windows as win
import test_branch_recovery as fixture


def resources(rows):
    return '\n'.join('%x %x %x' % rows.get(i, (0, 0, 0)) for i in range(16))


class Sizing(unittest.TestCase):
    device = fixture.ReconstructionTests.device
    plan = fixture.ReconstructionTests.plan
    config_loss = fixture.ReconstructionTests.config_loss

    def setUp(self):
        self.write = lambda x: self.fail(str(x))
        fixture.ReconstructionTests.setUp(self)
        self.config_loss()
        self.p = self.w.plan
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.buses = self.tmp / 'buses'
        self.buses.mkdir()
        for obj, name, value in [(win, 'ROOT', self.root), (win, 'BUSES', self.buses),
                                 (br, 'witness', lambda: {}), (win, 'put', self.put)]:
            self.stack.enter_context(patch.object(obj, name, value))
        self.w.r.update(sizing_active=True, branch_driver_kept=True, switch_admission_closed=True,
                        branch_reset_count=1)
        self.w.reg.side_effect = lambda b, k: {'12': 0x3104, '10': 0, '0a': 0}[k]
        self.w.write.side_effect = self.change
        self.paths = {}
        self.a, self.b = self.p['quarantine_gpu_bdfs']
        self.pa, self.pb = self.p['ports']
        self.up, self.mgmt = self.p['upstream'], self.p['management']
        self.parent = self.p['root_port']
        self.nvidia = self.tmp / 'nvidia'
        self.nvidia.mkdir()
        self.grow = True
        self.trace = []
        for i, b in enumerate([self.a, self.b]):
            gpu = self.root / b
            (gpu / 'device').write_text('0x2b85')
            sound = self.device(gpu.resolve().parent, b[:-1]+'1', '0x10de', '0x040300')
            (sound / 'device').write_text('0x22e8')
            for path in [gpu, sound]:
                (path / 'config').write_bytes(bytes(64))
                (path / 'driver_override').write_text(sf.SIZING)
            base = (i + 1) << 36
            low = (i + 1) << 28
            (gpu / 'resource').write_text(resources({
                0: (low, low + (64 << 20)-1, 0x200),
                1: (base, base + (32 << 30)-1, 0x2200),
                3: (base + (32 << 30), base + (32 << 30) + (32 << 20)-1, 0x2200)}))
            (sound / 'resource').write_text(resources({0: (low + (64 << 20),
                                                           low + (64 << 20) + 16383, 0x200)}))
        for k, b in [(self.pa, self.a), (self.pb, self.b), (self.parent, self.up)]:
            d = (self.root / k).resolve()
            for n in ('secondary', 'subordinate'):
                (d / (n + '_bus_number')).write_text(str(int(b[5:7], 16)))
            bus = d / 'pci_bus' / b[:7]
            bus.mkdir(parents=True)
            (self.buses / b[:7]).symlink_to(bus)
            self.status(k)
            (d / 'current_link_width').write_text('16')
        for b in (self.up, self.parent):
            (self.root / b / 'current_link_speed').write_text('16.0 GT/s PCIe')
            (self.root / b / 'current_link_width').write_text('16')
        for b in (self.up, self.mgmt):
            (self.root / b / 'config').write_bytes(bytes(64))
        self.e['pci'] = executor.pci()
        self.w.r['pci_before'] = executor.pci()
        self.paths = {p.name:p.resolve() for p in self.root.iterdir()
                      if self.root_port.resolve() in p.resolve().parents}

    def status(self, b, status=0, source=0):
        data = bytearray(0x200)
        data[0x100:0x104] = (0x10001 | (0x178 << 20)).to_bytes(4, 'little')
        data[0x178] = 0x1d
        data[0x17e] = 9
        data[0x180:0x182] = status.to_bytes(2, 'little')
        data[0x182:0x184] = source.to_bytes(2, 'little')
        (self.root / b / 'config').write_bytes(data)

    def late(self):
        for n in (self.b, self.b[:-1]+'1'):
            (self.root / n).unlink()
        self.status(self.pb, 5, 0x400)

    def put(self, w, path, arg):
        self.trace.append((path.name, arg))
        if path.name == 'ack_empty':
            self.assertEqual(arg, self.pb)
            self.status(self.pb, 4)
        elif path.name == 'driver_override':
            self.assertEqual(arg, '')
            path.write_text('(null)')
        elif path == win.PROBE:
            (self.root / arg / 'driver').symlink_to(self.nvidia)
        elif path.name != 'finish_resize':
            self.fail(str(path))

    def change(self, path):
        key = path.parent.name
        self.trace.append((path.name, key))
        if path.name == 'remove':
            self.assertIn(key, (self.up, self.mgmt))
            for name, real in self.paths.items():
                if name == key or self.paths[key] in real.parents:
                    (self.root / name).unlink()
            return
        self.assertEqual(path.name, 'rescan')
        self.assertIn(key, (self.b[:7], self.up[:7]))
        for b, real in self.paths.items():
            if not (self.root / b).exists():
                (self.root / b).symlink_to(real)
        if self.grow and key == self.up[:7]:
            for b in (self.a, self.b):
                (self.root / b / 'resource').write_text(self.e['pci'][b]['resource'])
        else:
            (self.root / self.b / 'resource').write_text(resources({}))

    def finish(self):
        win.finish(self.w, lambda: live.checked_tree(self.w))

    def test_late_detect_resize_and_release(self):
        self.late()
        self.finish()
        self.assertEqual(self.trace[:6], [('ack_empty', self.pb), ('rescan', self.b[:7]),
                         ('remove', self.up), ('remove', self.mgmt), ('rescan', self.up[:7]),
                         ('finish_resize', self.parent)])
        self.assertEqual([b for k,b in self.trace if k == 'drivers_probe'], [self.a, self.b])
        self.assertFalse(self.w.r['sizing_active'])
        self.assertEqual(self.w.r['resize_count'], 1)
        self.w.unload_driver.assert_not_called()
        with self.assertRaises(ValueError):
            self.finish()

    def test_no_growth_if_complete(self):
        self.w.reg.side_effect = lambda b, k: 0x3101 if k == '12' else 0
        self.finish()
        self.assertEqual(self.trace[0], ('finish_resize', self.parent))
        self.assertNotIn('resize_count', self.w.r)

    def test_early_both_bars_missing(self):
        (self.root / self.a / 'resource').write_text(resources({}))
        self.finish()
        self.assertNotIn('ack_empty', self.w.r)
        self.assertEqual(self.w.r['resize_count'], 1)

    def test_busy_or_mismatched_latch_never_acked(self):
        self.late()
        for status, source in [(0, 0), (13, 0x400), (5, 0x300), (0x21, 0x400), (0xffff, 0xffff)]:
            self.status(self.pb, status, source)
            self.w.r.pop('sizing_started', None)
            with self.assertRaises(ValueError):
                self.finish()
            self.assertFalse(self.trace)

    def test_held_by_driver(self):
        self.late()
        (self.root / self.a / 'driver').symlink_to(self.nvidia)
        with self.assertRaises(ValueError):
            self.finish()
        self.assertFalse(self.trace)

    def test_second_allocation_failure_stops(self):
        self.grow = False
        self.late()
        with self.assertRaisesRegex(ValueError, 'still unassigned'):
            self.finish()
        self.assertEqual(self.trace.count(('rescan', self.up[:7])), 1)
        self.assertEqual(self.trace[-1], ('rescan', self.up[:7]))

    def test_outside_change(self):
        (self.root / self.parent / 'resource').write_text('moved')
        with self.assertRaisesRegex(ValueError, 'root'):
            self.finish()
        self.assertFalse(self.trace)

    def test_fault_while_waiting(self):
        self.late()
        with patch.object(win.time, 'sleep', side_effect=lambda _:self.status(self.parent, 1)):
            with self.assertRaisesRegex(ValueError, 'Root containment'):
                self.finish()
        self.assertFalse(self.trace)

    def test_previous_reset_error(self):
        self.w.r['reset_io_error'] = True
        with self.assertRaisesRegex(ValueError, 'fresh'):
            self.finish()
        self.assertFalse(self.trace)

    def test_occupied_port_with_latch_not_acknowledged(self):
        self.status(self.pb, 5, 0x400)
        with self.assertRaisesRegex(ValueError, 'active DPC'):
            self.finish()
        self.assertFalse(self.trace)

    def test_assigned_overlap_never_justifies_new_scan(self):
        (self.root / self.a / 'resource').write_text(self.e['pci'][self.b]['resource'])
        with self.assertRaisesRegex(ValueError, 'Overlapping'):
            self.finish()
        self.assertFalse(self.trace)

    def test_bar_shrink_never_justifies_new_scan(self):
        vals = win.bars(self.e['pci'][self.a]['resource'])
        lo, hi, flags = vals[1]
        vals[1] = (lo, hi-1, flags)
        (self.root / self.a / 'resource').write_text(resources(dict(enumerate(vals))))
        with self.assertRaisesRegex(ValueError, 'BAR size'):
            self.finish()
        self.assertFalse(self.trace)
