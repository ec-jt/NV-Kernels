import copy
import json
import unittest
from unittest.mock import Mock, patch

import controller
import executor
import gpu_recovery as gpu
import live_switch as live
import switch_fence as sf
import test_live_switch as fixtures


class IndividualGPU(unittest.TestCase):
    device = fixtures.LiveTests.device
    plan = fixtures.LiveTests.plan
    write = fixtures.LiveTests.write

    def setUp(self):
        fixtures.LiveTests.setUp(self)
        root = patch.object(gpu, 'ROOT', self.root)
        root.start()
        self.addCleanup(root.stop)
        self.e['switch_fence']['per_gpu'] = True
        self.ports = {}
        self.w.reg.side_effect = lambda b, off: 0x60 if off == '02' else self.ports.get(b, 0)
        self.w.run.side_effect = self.run_command
        executor.atomic(self.file, self.e)

    def run_command(self, args, *rest):
        if args[0] == 'setpci':
            self.assertTrue(self.marker.exists())
            self.assertEqual(args[-1], 'CAP_EXP+10.w=0010:0010')
            self.ports[args[2]] = 0x10
        else:
            self.assertEqual(args[0], 'udevadm')

    def select(self, uuid, fault='missing'):
        self.i['gpu_after']['gpus'] = copy.deepcopy(self.full)
        if fault == 'missing':
            self.i['gpu_after']['gpus'].pop(uuid)
        else:
            self.i['gpu_after']['gpus'][uuid]['recovery_action'] = fault
        self.i['trigger'] = [dict(boot='abcd', time=199, uuid=uuid, action=fault,
                                  bdf=self.e['gpus'][uuid]['bdf'],
                                  kind='gpu_missing_from_nvml' if fault == 'missing'
                                  else 'gpu_recovery_requested')]
        self.p = self.w.plan = self.plan()
        for b in (self.p['upstream'], self.p['management'], *self.p['ports']):
            (self.root / b / 'config').write_bytes(b'\x01' * 64)
        return self.p

    def test_all_slots_derive_only_their_own_path(self):
        for uuid, row in self.e['gpus'].items():
            for fault in ['missing', 'Reset', 'Reboot']:
                p = self.select(uuid, fault)
                self.assertEqual(p['action'], 'recover_gpu')
                self.assertEqual(p['quarantine_gpu_bdfs'], [row['bdf']])
                self.assertEqual(p['ports'], [row['port']])
                self.assertEqual(set(p['expected_survivors']), set(self.full) - {uuid})
                self.assertFalse(p['allow_automatic_reboot'])
                self.assertEqual(p['attempt_limit'], 1)

    def test_lone_gpu_next_to_known_isolation_can_be_recovered(self):
        g = self.e['gpus'].pop('gpu0')
        self.full.pop('gpu0')
        self.e['ports'].pop(g['port'])
        self.e['pci'].pop(g['bdf'])
        self.e['ports'][self.e['gpus']['gpu1']['port']]['eligible'] = False
        self.e['isolated_connections'] = [
            dict(port=g['port'], gpu_uuid='gpu0', path=self.e['pci'][g['port']]['path'])]
        self.assertEqual(self.select('gpu1')['action'], 'recover_gpu')
        self.assertEqual(self.p['ports'], ['0000:02:01.0'])
        self.assertEqual(len(self.p['expected_survivors']), 6)
        self.e['isolated_connections'] = []
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_stale_manual_unconfirmed_and_ambiguous(self):
        self.select('gpu0')
        event = self.i['trigger'][0]
        for change in [dict(bdf='other'), dict(uuid='other'), dict(boot='other'),
                       dict(time=101), dict(time=207), dict(kind='correctable_error')]:
            with patch.dict(event, change):
                self.assertEqual(self.plan()['action'], 'ignore')
        for change in [dict(manual=True), dict(trigger=[]), dict(captured_at=100)]:
            with patch.dict(self.i, change):
                self.assertEqual(self.plan()['action'], 'ignore')
        with patch.dict(self.e['switch_fence'], per_gpu=False):
            self.assertEqual(self.plan()['action'], 'ignore')
        self.assertEqual(self.plan(attempt_used=True)['action'], 'wait')
        self.i['gpu_after']['gpus'].pop('gpu4')
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_kernel_evidence_requires_exact_target(self):
        self.select('gpu0')
        event = dict(kind='kernel', boot='abcd', time=200,
                     message='NVRM: Xid (PCI:0000:03:00): 79, fallen off the bus')
        self.i['trigger'] = [event]
        self.assertEqual(self.plan()['action'], 'recover_gpu')
        event['message'] = event['message'].replace('03:00', '04:00')
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_two_confirmed_missing_endpoints_same_switch(self):
        events = []
        for u in ('gpu0', 'gpu1'):
            self.select(u)
            events.extend(self.i['trigger'])
        self.i['trigger'] = events
        self.i['gpu_after']['gpus'].pop('gpu0')
        self.assertEqual(self.plan()['action'], 'recover_switch')
        self.i['trigger'].pop()
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_no_reset_for_cleared_or_multiple_actions(self):
        self.select('gpu0', 'Reset')
        self.w.gpu.return_value = self.full
        with self.assertRaisesRegex(ValueError, 'cleared'):
            sf.confirm(self.w, self.p)
        self.full['gpu0']['action'] = 'Reset'
        sf.confirm(self.w, self.p)
        self.i['gpu_after']['gpus']['gpu1']['recovery_action'] = 'Reboot'
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_schedule_no_longer_matches_after_recovery(self):
        self.select('gpu0')
        self.w.gpu.return_value = self.full
        with self.assertRaises(ValueError):
            sf.execute(self.w, Mock(), Mock(), self.file)
        self.w.capture_and_drain.assert_not_called()

    def test_partial_switch_return_keeps_either_member(self):
        for absent in ('gpu0', 'gpu1'):
            with self.subTest(absent):
                missing = self.e['gpus'][absent]
                self.w.r.update(pci_before=executor.pci(), disabled_ports=[])
                self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != absent}
                self.ports.clear()
                self.w.r.pop('branch_reset_count', None)
                self.removed.clear()
                self.operations.clear()
                original = self.write
                def scan(path):
                    original(path)
                    if path.name == 'rescan':
                        (self.root / missing['bdf']).unlink()
                self.w.write.side_effect = scan
                live.recover_hardware(self.w, self.file)
                self.assertEqual(self.operations.count('reset_subordinate'), 1)
                self.assertEqual(self.w.r['failed_uuids'], [absent])
                self.assertEqual(self.ports, {missing['port']: 0x10})
                self.assertEqual(controller.load(self.marker)['targets'], [missing['bdf']])
                self.assertEqual(self.w.validate.call_args.kwargs['expected'],
                                 sorted(set(self.full) - {absent}))
                self.marker.unlink()
                (self.root / missing['bdf']).symlink_to(self.removed[missing['bdf']])
                for b in self.p['ports'] + self.p['quarantine_gpu_bdfs']:
                    (self.root / b / 'config').write_bytes(b'\xff' * 32)

    def test_dead_switch_retains_both_without_empty_scan(self):
        self.returning = 'down'
        live.recover_hardware(self.w, self.file)
        self.assertEqual(self.w.r['failed_uuids'], ['gpu0', 'gpu1'])
        self.assertEqual(controller.load(self.marker)['targets'], self.p['quarantine_gpu_bdfs'])
        self.assertEqual(self.ports, {})
        self.assertNotIn('rescan', self.operations)

    def endpoint(self, width):
        self.select('gpu0')
        self.u = 'gpu0'
        port = self.root / self.p['ports'][0]
        endpoint = self.root / self.p['quarantine_gpu_bdfs'][0]
        device = endpoint.resolve()
        (port / 'resource').write_text('reserved')
        (port / 'config').write_bytes(bytes(25) + b'\x03\x03' + bytes(37))
        (port / 'current_link_width').write_text(width)
        (port / 'reset_subordinate').touch()
        self.w.r['pci_before'] = self.e['pci'] = executor.pci()
        executor.atomic(self.file, self.e)
        def write(path):
            self.operations.append(path.name)
            if path.name == 'remove':
                self.assertEqual(path.parent, endpoint)
                endpoint.unlink()
            elif path.name == 'reset_subordinate':
                self.assertEqual(path.parent, port)
            elif path.name == 'rescan':
                self.assertEqual(str(path), '/sys/class/pci_bus/0000:03/rescan')
                endpoint.symlink_to(device)
                (endpoint / 'config').write_bytes(b'\x01' * 64)
            else:
                self.fail(path)
        self.w.write.side_effect = write

    def test_single_downstream_reset_recovers_all(self):
        self.endpoint('16')
        self.w.gpu.return_value = self.full
        live.recover_hardware(self.w, self.file)
        self.assertEqual(self.operations, ['unload', 'remove', 'reset_subordinate', 'rescan', 'load'])
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.w.r['expected_after_recovery'], sorted(self.full))

    def test_dead_gpu_leaves_seven_even_after_boot(self):
        self.endpoint('0')
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != self.u}
        live.recover_hardware(self.w, self.file)
        self.assertNotIn('rescan', self.operations)
        self.assertEqual(self.ports, {'0000:02:00.0': 0x10})
        self.assertEqual(len(self.w.r['expected_after_recovery']), 7)
        with patch('switch_fence.read', side_effect=['host', 'new-boot']), \
             patch('switch_fence.subprocess.check_output', return_value='inactive'), \
             patch('switch_fence.apply_pair') as apply:
            sf.boot_gate(self.file)
            self.assertEqual(apply.call_args.kwargs['targets'], ['0000:03:00.0'])

    def test_controller_reloads_driver_once_and_preserves_budget(self):
        self.select('gpu0', 'Reboot')
        b = self.root / self.p['quarantine_gpu_bdfs'][0]
        (b / 'config').write_bytes(b'\x01' * 64)
        fault = copy.deepcopy(self.full)
        fault['gpu0']['action'] = 'Reboot'
        self.w.gpu.side_effect = lambda: self.full if 'load' in self.operations else fault
        executor.atomic(self.state / 'control.json', dict(armed=True, attempt_used=False, budget_id='keep'))
        executor.atomic(self.state / 'status.json', self.h)
        executor.atomic(self.state / 'latest-incident.json', dict(captured_at=200))
        def drain(before_drain):
            self.w.r['services'] = {}
            before_drain([])
            self.w.r['drain_started'] = True
        self.w.capture_and_drain.side_effect = drain
        with patch('controller.WATCH', self.state), patch('controller.Executor', return_value=self.w), \
             patch('controller.open', return_value=(self.tmp / 'lock').open('w')), \
             patch('controller.time.time', return_value=205), patch('controller.print'), \
             patch('switch_fence.check_registration'), patch('live_switch.preflight'), \
             patch('live_switch.restore') as restore:
            controller.perform_switch(self.e, self.p, self.i)
            c = controller.load(self.state / 'control.json')
            self.assertEqual(c['state'], 'gpu_recovered_validated', c)
            self.assertTrue(c['attempt_used'])
            self.assertFalse(c['armed'])
            self.assertEqual(c['budget_id'], 'keep')
            self.assertEqual(self.operations, ['unload', 'load'])
            controller.tick()
            restore.assert_called_once()

    def test_reused_bdf_or_changed_neighbor_never_fenced(self):
        self.endpoint('16')
        (self.root / self.full['gpu1']['bdf'] / 'resource').write_text('moved')
        with self.assertRaisesRegex(ValueError, 'Outside-branch'):
            live.recover_hardware(self.w, self.file)
        self.assertFalse(self.marker.exists())

    def test_incomplete_inventory_never_fences_an_unrelated_gpu(self):
        self.endpoint('16')
        self.w.gpu.return_value = self.survivors
        with self.assertRaisesRegex(ValueError, 'Unexpected GPU'):
            live.recover_hardware(self.w, self.file)
        self.assertFalse(self.marker.exists())

    def test_modified_marker_cannot_fence_a_neighbor(self):
        self.endpoint('0')
        with self.assertRaisesRegex(ValueError, 'outside plan'):
            sf.apply_pair(self.e, self.p, boot=True, targets=[self.full['gpu1']['bdf']])
        self.assertFalse(self.operations)

    def test_driver_recognises_just_one_member(self):
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != 'gpu1'}
        original = self.write
        def remove_or_scan(path):
            if path.name == 'remove' and path.parent.name == self.full['gpu1']['bdf']:
                self.assertEqual(self.ports, {'0000:02:01.0': 0x10})
                path.parent.unlink()
            else:
                original(path)
        self.w.write.side_effect = remove_or_scan
        live.recover_hardware(self.w, self.file)
        self.assertEqual(self.operations.count('reset_subordinate'), 1)
        self.assertEqual(self.operations.count('load'), 2)
        self.assertEqual(self.w.r['failed_uuids'], ['gpu1'])
        self.assertEqual(controller.load(self.marker)['targets'], ['0000:04:00.0'])
        self.assertIn('gpu0', self.w.r['expected_after_recovery'])

    def test_partial_then_failed_driver_can_only_expand_own_fence(self):
        self.returning = 'partial'
        self.w.gpu.return_value = self.survivors
        live.recover_hardware(self.w, self.file)
        self.assertEqual(self.operations.count('reset_subordinate'), 1)
        self.assertEqual(controller.load(self.marker)['targets'], self.p['quarantine_gpu_bdfs'])
        self.assertEqual(self.w.r['failed_uuids'], ['gpu0', 'gpu1'])

    def test_unrelated_marker_never_expanded(self):
        executor.atomic(self.marker, dict(attempt='foreign', targets=[self.full['gpu1']['bdf']]))
        with self.assertRaisesRegex(ValueError, 'Existing switch fence'):
            sf.persist_pair(self.w, self.file, drained=True, targets=self.p['quarantine_gpu_bdfs'])
        self.assertEqual(controller.load(self.marker)['attempt'], 'foreign')

    def test_port_control_unchanged_when_a_foreign_fence_exists(self):
        self.endpoint('16')
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != self.u}
        (self.root / self.full[self.u]['bdf'] / 'driver_override').write_text(sf.FENCE)
        with self.assertRaisesRegex(ValueError, 'operator override'):
            sf.confirm(self.w, self.p)
        self.assertFalse(self.operations)

    def test_wrong_secondary_bus_is_not_scanned(self):
        self.endpoint('16')
        (self.root / self.p['ports'][0] / 'config').write_bytes(b'\x06' * 64)
        with self.assertRaisesRegex(ValueError, 'Changed downstream bus'):
            live.recover_hardware(self.w, self.file)
        self.assertNotIn('rescan', self.operations)

    def test_unknown_inventory_and_single_xid_without_loss_are_ignored(self):
        self.select('gpu0')
        for change in ({'rc': 1}, {'truncated': True}, {'gpus': self.full}):
            with patch.dict(self.i['gpu_after'], change):
                self.assertEqual(self.plan()['action'], 'ignore')
        self.i['trigger'][0].update(kind='kernel', message='NVRM: Xid (PCI:0000:03:00): 79')
        self.i['gpu_after']['gpus'] = self.full
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_no_quarantine_for_a_narrow_but_responsive_card(self):
        self.endpoint('16')
        self.full['gpu0']['width'] = 8
        self.w.gpu.return_value = self.full
        with self.assertRaisesRegex(ValueError, 'degraded link'):
            live.recover_hardware(self.w, self.file)
        self.assertFalse(self.marker.exists())

    def test_vanished_switch_needs_its_parent_only(self):
        for port in self.p['ports']:
            (self.root / port).unlink()
        with self.assertRaisesRegex(ValueError, 'No subordinate reset'):
            live.check_reset_support(self.e, self.p)
        (self.root_port / 'reset_subordinate').touch()
        live.check_reset_support(self.e, self.p)
        with self.assertRaisesRegex(ValueError, 'No subordinate reset'):
            live.check_reset_support(self.e, {'action': 'preflight'})

    def fail_reset(self, width, rc):
        self.endpoint(width)
        self.w.gpu.return_value = {u: g for u, g in self.full.items() if u != self.u}
        original = self.w.write.side_effect
        def fail(path):
            original(path)
            if path.name == 'reset_subordinate':
                self.w.r['commands'].append(dict(rc=rc, err='[Errno 5] Input/output error'))
                raise RuntimeError('reset failed')
        self.w.write.side_effect = fail

    def test_reset_io_error_with_dead_empty_link_fences_only_that_gpu(self):
        self.fail_reset('0', 1)
        live.recover_hardware(self.w, self.file)
        self.assertTrue(self.w.r['reset_io_error'])
        self.assertEqual(self.w.r['failed_uuids'], [self.u])
        self.assertEqual(self.operations.count('reset_subordinate'), 1)
        self.assertNotIn('rescan', self.operations)

    def test_reset_error_on_live_link_never_rescans(self):
        self.fail_reset('16', 1)
        with self.assertRaisesRegex(ValueError, 'Reset I/O failure'):
            live.recover_hardware(self.w, self.file)
        self.assertFalse(self.marker.exists())
        self.assertNotIn('rescan', self.operations)

    def test_reset_timeout_never_authorizes_a_fence(self):
        self.fail_reset('0', 124)
        with self.assertRaisesRegex(RuntimeError, 'reset failed'):
            live.recover_hardware(self.w, self.file)
        self.assertFalse(self.marker.exists())
        self.w.load_driver.assert_not_called()


if __name__ == '__main__':
    unittest.main()
