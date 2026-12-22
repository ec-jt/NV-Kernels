import unittest
from unittest.mock import Mock, patch

import auto_rearm as ar
import controller as ct
import executor as ex
import switch_fence as sf
import test_switch_fence as fixtures


class FencedBoot(unittest.TestCase):
    device = fixtures.SwitchTests.device

    def setUp(self):
        fixtures.SwitchTests.setUp(self)
        self.g = self.e['gpus']['gpu0']
        self.port = self.root / self.g['port']
        self.endpoint = self.root / self.g['bdf']
        self.audio = self.device(self.port.resolve(), self.g['bdf'][:-1]+'1', '0x10de', '0x040300')
        (self.endpoint / 'driver_override').write_text(sf.FENCE)
        (self.port / 'current_link_width').write_text('0')
        self.e['pci'] = ex.pci()
        self.e['switch_fence'].update(auto_rearm=True, per_gpu=True, live_first=True,
                                      idle_guard={'offline_mount': '/mnt/nvme0'})
        self.info = dict(boot='new', uuid='gpu0')
        ex.atomic(self.file, self.e)
        self.cycle = dict(enrollment_sha256=sf.digest(self.file), armed_at=160,
                          offline=['gpu0'], resumed_fence=self.info)
        ex.atomic(self.marker, ar.marker(self.e, self.file, ['gpu0']))
        for p in (patch.object(ar, 'ROOT', self.root),
                  patch.object(ar, 'read', side_effect=lambda path: 'new'
                               if str(path).endswith('/random/boot_id') else ex.read(path))):
            p.start()
            self.addCleanup(p.stop)
        self.active = ar.active(self.e, {'auto_cycle': self.cycle}, self.file)

    def test_immutable_boot_fence_and_sibling(self):
        ar.verify_prior(self.active, self.file)
        self.assertEqual(len(self.active['gpus']), 7)
        self.assertEqual(self.active['boot'], 'new')
        self.assertEqual(ct.load(self.file)['boot'], 'ab-cd')
        self.assertFalse(self.active['ports'][self.e['gpus']['gpu1']['port']]['eligible'])
        with self.assertRaises(ValueError):
            sf.config_loss_plan(self.active, self.g['root_port'])

    def test_no_cross_boot_for_normal_workloads(self):
        self.e['switch_fence'].pop('idle_guard')
        with self.assertRaises(ValueError):
            ar.project(self.e, ['gpu0'], 160, self.info)

    def test_retrain_or_rebind_rejected(self):
        (self.port / 'current_link_width').write_text('16')
        with self.assertRaises(ValueError):
            ar.verify_prior(self.active, self.file)
        (self.port / 'current_link_width').write_text('0')
        (self.audio / 'driver').mkdir()
        with self.assertRaises(ValueError):
            ar.verify_prior(self.active, self.file)

    def test_changed_override_rejected(self):
        (self.endpoint / 'driver_override').write_text('(null)')
        with self.assertRaises(ValueError):
            ar.verify_prior(self.active, self.file)

    def test_foreign_function_or_missing_marker_rejected(self):
        self.device(self.port.resolve(), self.g['bdf'][:-1]+'2')
        with self.assertRaises(ValueError):
            ar.verify_prior(self.active, self.file)
        self.marker.unlink()
        with self.assertRaises(FileNotFoundError):
            ar.verify_prior(self.active, self.file)

    def test_spent_control_does_not_revalidate(self):
        cfg = self.state / 'config.json'
        ex.atomic(cfg, dict(revalidate_after_boot=True))
        self.cycle.pop('resumed_fence')
        with patch.object(ct, 'CONFIG', cfg), self.assertRaises(ValueError):
            ar.revalidate_fenced(ct, dict(armed=True, attempt_used=True, state='armed',
                                         auto_cycle=self.cycle))


class CpuStore(unittest.TestCase):
    def test_does_not_exempt_unregistered_units(self):
        w = Mock(e={'switch_fence': {'per_gpu': True, 'live_first': True}})
        state = dict(ActiveState='active')
        self.assertFalse(ex.preserve_weights_store(w, 'disc-weights-store.service', state))
        w.e['switch_fence']['cpu_weights_store'] = {'unit': 'pin'}
        self.assertFalse(ex.preserve_weights_store(w, 'disc-other.service', state))
        self.assertFalse(ex.preserve_weights_store(w, 'disc-weights-store.service', dict(ActiveState='inactive')))
        w.run.assert_not_called()

    def test_changed_unit_requires_review(self):
        w = Mock(e={'switch_fence': {'per_gpu': True, 'live_first': True, 'cpu_weights_store': {'unit': 'pin'}}})
        w.run.return_value = 'MainPID=123\nActiveState=active\nNeedDaemonReload=yes'
        with self.assertRaises(AssertionError):
            ex.preserve_weights_store(w, 'disc-weights-store.service', dict(ActiveState='active'))


class Expansion(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        scoped = patch.object(ct, 'STATE', state)
        scoped.start()
        self.addCleanup(scoped.stop)
        self.devices = {str(n): {'bdf': str(n)} for n in range(8)}
        self.old = dict(host_uuid='host', gpus=dict(list(self.devices.items())[:4]))
        ex.atomic(state / 'enrollment.json', self.old)
        self.cfg = dict(host_uuid='host', reviewed_expansion=dict(
            previous=sf.digest(state / 'enrollment.json'), boot='new', gpus=self.devices))

    def test_reviewed_topology_checked_once(self):
        with patch('reversible.verify_profile') as verify:
            self.assertTrue(ct.reviewed_expansion(self.cfg, self.old, self.devices, {}, 'new'))
            self.assertEqual(verify.call_count, 8)
            self.assertFalse(ct.reviewed_expansion(self.cfg, {'gpus': self.devices}, self.devices, {}, 'new'))

    def test_different_boot_or_binding_rejected(self):
        with self.assertRaises(AssertionError):
            ct.reviewed_expansion(self.cfg, self.old, self.devices, {}, 'next')
        moved = dict(self.devices)
        moved['7'] = dict(bdf='unapproved')
        with self.assertRaises(AssertionError):
            ct.reviewed_expansion(self.cfg, self.old, moved, {}, 'new')
        (ct.STATE / 'switch-fence.json').write_text('{}')
        with self.assertRaises(AssertionError):
            ct.reviewed_expansion(self.cfg, self.old, self.devices, {}, 'new')

    def test_busy_workers_never_drained(self):
        for replies in (['active', 'container'], ['active', '', '111']):
            with patch.object(ct, 'command', side_effect=replies) as run, self.assertRaises(AssertionError):
                ct.expansion_idle()
            self.assertNotIn('stop', str(run.call_args_list))
