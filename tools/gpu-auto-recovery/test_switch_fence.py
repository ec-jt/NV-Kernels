import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import controller
import executor
import switch_fence as sf
from policy import decide


class SwitchTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.root = self.tmp / 'pci'
        self.root.mkdir()
        self.state = self.tmp / 'state'
        self.state.mkdir()
        self.marker = self.state / 'switch-fence.json'
        for obj, name, val in [(sf, 'ROOT', self.root), (sf, 'MARKER', self.marker),
                               (sf, 'STATE', self.state), (executor, 'ROOT', self.root),
                               (controller, 'STATE', self.state), (executor, 'STATE', self.state)]:
            p = patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.e = dict(boot='ab-cd', host_uuid='host', armed_at=120, native_units=[],
                      switch_fence={'enabled': True}, gpus={}, ports={})
        for n in range(4):
            root = self.device(self.tmp, f'0000:{n}0:03.1', '0x1022')
            up = self.device(root, f'0000:{n}1:00.0')
            mg = self.device(root, f'0000:{n}1:00.1', cls='0x058000')
            for i in range(2):
                port = self.device(up, f'0000:{n}2:0{i}.0')
                b = self.device(port, f'0000:{n}{3+i}:00.0', '0x10de', '0x030000')
                u = 'gpu' + str(2*n + i)
                self.e['gpus'][u] = dict(port=port.name, root_port=root.name, bdf=b.name, width=16)
                self.e['ports'][port.name] = dict(gpu_uuid=u, eligible=True, root_port=root.name,
                                                  upstream=up.name, management=mg.name, baseline_link_width=16)
        self.e['pci'] = executor.pci()
        self.survivors = {u: dict(bdf=g['bdf'], width=16, action='None')
                          for u, g in self.e['gpus'].items() if u not in ('gpu0', 'gpu1')}
        self.h = dict(boot='abcd', updated_at=200, journal_queue_drops=0)
        self.i = dict(identity=dict(host_uuid='host', boot='abcd'), captured_at=200,
                      gpu_after=dict(rc=0, gpus=copy.deepcopy(self.survivors)),
                      switch_status_after={'0000:01:00.1': {'status': dict(rc=1, err='Input/output error')}},
                      trigger=[dict(kind='kernel', boot='abcd', realtime_us='184600000', message=s) for s in (
                          'pcieport 0000:00:03.1: DPC: containment event, ERR_FATAL received from 0000:02:00.0',
                          'NVRM: Xid (PCI:0000:03:00): 79, GPU has fallen off the bus.',
                          'NVRM: Xid (PCI:0000:04:00): 79, GPU has fallen off the bus.')])
        self.p = sf.branch(self.e, '0000:00:03.1')
        self.file = self.state / 'enrollment.json'
        executor.atomic(self.file, self.e)
        self.w = Mock(e=self.e, plan=self.p, r={}, w=self.tmp)
        self.w.gpu.return_value = self.survivors
        self.w.run.side_effect = lambda args, _: json.dumps(dict(passed=True, bdf=args[-1]))

    def device(self, parent, name, vendor='0x11f8', cls='0x060400'):
        d = parent / name
        d.mkdir()
        (self.root / name).symlink_to(d)
        for k, v in dict(vendor=vendor, device='0x4052', driver_override='(null)').items():
            (d/k).write_text(v)
        (d/'class').write_text(cls)
        (d/'config').write_bytes(b'\xff' * 32)
        return d

    def plan(self, **kw):
        return decide(self.e, self.i, self.h, 205, **kw)

    def test_delayed_capture_two_gpus(self):
        self.assertEqual(self.plan(), self.p)
        self.assertEqual(self.p['quarantine_gpu_bdfs'], ['0000:03:00.0', '0000:04:00.0'])
        self.assertEqual(len(self.p['expected_survivors']), 6)
        self.assertFalse(self.p['allow_automatic_reboot'])

    def mixed_incident(self):
        # Same timing and port roles as the spontaneous loss, synthetic IDs.
        self.e['switch_fence']['reversible_port'] = '0000:02:00.0'
        local = self.i['trigger'][0]
        local['message'] = ('pcieport 0000:02:00.0: DPC: containment event, '
                            'status:0x0021: unmasked uncorrectable error detected')
        root = dict(local, realtime_us='184779760',
                    message=('pcieport 0000:00:03.1: DPC: containment event, '
                             'status:0x1f01: unmasked uncorrectable error detected'))
        self.i['trigger'].insert(1, root)
        for event, timestamp in zip(self.i['trigger'][2:], ('184781267', '184791105')):
            event['realtime_us'] = timestamp
        for gpu in self.i['gpu_after']['gpus'].values():
            gpu['recovery_action'] = 'None'

    def test_local_surprise_down_then_root_completion_timeout(self):
        self.mixed_incident()
        self.i['recent_events'] = copy.deepcopy(self.i['trigger'])
        self.assertEqual(self.plan(), self.p)
        self.e['switch_fence'].update(live_first=True, per_gpu=True)
        plan = self.plan()
        self.assertEqual(plan['action'], 'recover_switch')
        self.assertEqual(plan['quarantine_gpu_uuids'], ['gpu0', 'gpu1'])
        self.assertFalse(plan['allow_automatic_reboot'])
        self.assertEqual(self.plan(attempt_used=True)['action'], 'wait')
        self.assertEqual(self.plan(maintenance=True)['action'], 'wait')

    def test_mixed_containment_needs_full_corroboration(self):
        self.mixed_incident()
        active = self.i['gpu_after']['gpus']
        events = self.i['trigger']
        for k in (0, 2, 3):
            with patch.dict(self.i, trigger=events[:k] + events[k+1:]):
                self.assertEqual(self.plan()['action'], 'ignore')
        for ev, changes in [
            (events[0], dict(message=events[0]['message'].replace('0021', '0027'))),
            (events[0], dict(boot='wrong')),
            (events[0], dict(realtime_us='184800000')),
            (events[1], dict(realtime_us='186600000')),
            (events[1], dict(message=events[1]['message'].replace('00:03', '10:03'))),
            (events[2], dict(realtime_us='183000000')),
            (active['gpu2'], dict(recovery_action='Reboot')),
            (self.i, dict(switch_status_after={})),
            (self.i, dict(recent_events=[dict(events[1], realtime_us='184800000')]))]:
            with patch.dict(ev, changes):
                self.assertEqual(self.plan()['action'], 'ignore', changes)

    def test_mixed_containment_degraded_survivor(self):
        self.mixed_incident()
        self.e['switch_fence'].update(live_first=True, per_gpu=True)
        self.survivors['gpu2']['width'] = 4
        with self.assertRaisesRegex(ValueError, 'Survivor health'):
            sf.confirm(self.w, self.plan())

    def test_single_live_gpu_needs_an_isolated_empty_sibling(self):
        off = self.e['gpus'].pop('gpu6')
        self.e['ports'].pop(off['port'])
        self.e['pci'].pop(off['bdf'])
        self.e['ports'][self.e['gpus']['gpu7']['port']]['eligible'] = False
        del self.i['gpu_after']['gpus']['gpu6']
        with self.assertRaisesRegex(ValueError, 'verified sibling'):
            sf.validate_branches(self.e)
        port = off['port']
        self.e['isolated_connections'] = [dict(port=port, gpu_uuid='gpu6',
                                                path=self.e['pci'][port]['path'])]
        sf.validate_branches(self.e)
        self.assertIn('gpu7', self.plan()['expected_survivors'])
        with self.assertRaises(ValueError):
            sf.branch(self.e, off['root_port'])
        for changes in (dict(gpu_uuid='gpu7'), dict(path='/wrong'), dict(port='missing')):
            with patch.dict(self.e['isolated_connections'][0], changes), self.assertRaises(ValueError):
                sf.validate_branches(self.e)
        self.e['pci'][off['bdf']] = dict(path=self.e['pci'][port]['path'] + '/' + off['bdf'])
        with self.assertRaisesRegex(ValueError, 'Unexpected device'):
            sf.validate_branches(self.e)

    def test_complete_subtree_disappearance(self):
        self.i['trigger'] = [dict(kind='device_disappeared', bdf=b, time=199, boot='abcd')
                             for b in self.p['ports'] + self.p['quarantine_gpu_bdfs'] +
                             [self.p['upstream'], self.p['management']]]
        self.assertEqual(self.plan(), self.p)

    def test_only_active_members_of_reviewed_six(self):
        for u in ('gpu6', 'gpu7'):
            del self.e['ports'][self.e['gpus'].pop(u)['port']]
            del self.i['gpu_after']['gpus'][u]
        self.assertEqual(self.plan()['expected_survivors'], ['gpu2', 'gpu3', 'gpu4', 'gpu5'])

    def test_wrong_boot_stale_prearm_and_manual(self):
        for key, value in [('manual', True), ('captured_at', 119), ('captured_at', 206)]:
            with patch.dict(self.i, {key: value}):
                self.assertNotEqual(self.plan()['action'], 'fence_switch')
        for key, value in [('boot', 'old'), ('realtime_us', '119000000')]:
            with patch.dict(self.i['trigger'][0], {key: value}):
                self.assertEqual(self.plan()['action'], 'ignore')
        for key, value in [('updated_at', 20), ('journal_queue_drops', 1), ('boot', 'x')]:
            with patch.dict(self.h, {key: value}):
                self.assertEqual(self.plan()['action'], 'hold')
        self.assertEqual(self.plan(attempt_used=True)['action'], 'wait')

    def test_single_gpu_mixed_roots_or_unknown_inventory(self):
        snap = self.i['gpu_after']
        for key, value in [('rc', 1), ('truncated', True), ('gpus', {})]:
            with patch.dict(snap, {key: value}):
                self.assertEqual(self.plan()['action'], 'ignore')
        snap['gpus']['gpu0'] = self.e['gpus']['gpu0']
        self.assertEqual(self.plan()['action'], 'ignore')
        del snap['gpus']['gpu3']
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_no_action_on_xids_alone_or_conflicting_source_or_changed_tree(self):
        with patch.dict(self.i, trigger=self.i['trigger'][1:]):
            self.assertEqual(self.plan()['action'], 'ignore')
        with patch.dict(self.i, switch_status_after={}):
            self.assertEqual(self.plan()['action'], 'ignore')
        with patch.dict(self.i['trigger'][0], message='RxErr (First)'):
            self.assertEqual(self.plan()['action'], 'ignore')
        with patch.dict(self.i, recent_events=[dict(self.i['trigger'][0],
                       message='pcieport 0000:10:03.1: DPC: containment ERR_FATAL received from 0000:12:01.0')]):
            self.assertEqual(self.plan()['action'], 'ignore')
        self.e['pci']['nic'] = {'path': '/pci/0000:00:03.1/nic'}
        self.assertEqual(self.plan()['action'], 'ignore')

    def test_recheck_before_consumption(self):
        consume = Mock()
        with patch('switch_fence.time.sleep'), self.assertRaises(ValueError):
            sf.execute(self.w, Mock(side_effect=ValueError('stale')), consume, self.file)
        consume.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_returning_endpoint_and_moved_bdf_rejected(self):
        b = self.p['quarantine_gpu_bdfs'][0]
        (self.root/b/'config').write_bytes(b'\x01' * 32)
        with self.assertRaises(ValueError):
            sf.confirm(self.w, self.p)
        (self.root/b/'vendor').write_text('0x15b3')
        with self.assertRaises(ValueError):
            sf.apply_pair(self.e, self.p, boot=True)

    def test_pair_persisted_before_first_write_and_only_two_changed(self):
        calls = []
        original = sf.apply_pair
        def apply(e, p, boot=False):
            self.assertFalse(boot)
            self.assertTrue(self.marker.is_file())
            self.assertEqual(calls, ['recheck', 'consume'])
            original(e, p)
        with patch('switch_fence.apply_pair', apply), patch('switch_fence.time.sleep'):
            sf.execute(self.w, lambda: calls.append('recheck'), lambda w: calls.append('consume'), self.file)
        self.assertTrue(self.w.r['passed'])
        self.assertEqual(self.w.run.call_count, 6)
        self.w.capture_and_drain.assert_not_called()
        self.assertEqual(sorted(d.name for d in self.root.iterdir()
                                if (d/'driver_override').read_text().strip() == sf.FENCE),
                         self.p['quarantine_gpu_bdfs'])
        with patch('switch_fence.read', side_effect=['different-host']):
            with self.assertRaises(ValueError):
                sf.boot_gate(self.file)

    def test_driver_request_prevents_success_with_fence_retained(self):
        self.survivors['gpu2']['action'] = 'Reboot'
        with patch('switch_fence.time.sleep'), self.assertRaises(ValueError):
            sf.execute(self.w, Mock(), Mock(), self.file)
        self.assertTrue(self.marker.exists())
        self.assertTrue(self.w.r['fenced'])
        self.assertFalse(self.w.r.get('passed'))
        self.w.run.assert_not_called()

    def test_existing_sisc_fence_validated(self):
        b = self.p['quarantine_gpu_bdfs'][0]
        spec = {'retained': {g['bdf']: dict(self.e['pci'][g['bdf']], uuid=u, root=g['root_port'])
                             for u, g in self.e['gpus'].items() if u in ('gpu0', 'gpu1')}}
        with self.assertRaises(ValueError):
            sf.check_retained(spec, self.survivors_with_paths(), executor.pci())
        sf.apply_pair(self.e, self.p)
        sf.check_retained(spec, self.survivors_with_paths(), executor.pci())
        with self.assertRaises(ValueError):
            sf.check_retained(spec, self.e['gpus'], executor.pci())

    def test_boot_guard_rejects_running_workloads_and_reapplies_only_saved_pair(self):
        with patch('switch_fence.time.sleep'):
            sf.execute(self.w, Mock(), Mock(), self.file)
        def fake_read(path):
            return {'/sys/class/dmi/id/product_uuid': 'host',
                    '/proc/sys/kernel/random/boot_id': 'next'}.get(str(path))
        with patch('switch_fence.read', side_effect=fake_read), patch('switch_fence.apply_pair') as apply:
            with patch('switch_fence.subprocess.check_output', return_value='active'):
                with self.assertRaises(ValueError):
                    sf.boot_gate(self.file)
                apply.assert_not_called()
            with patch('switch_fence.subprocess.check_output', return_value='inactive'):
                sf.boot_gate(self.file)
                apply.assert_called_once_with(self.e, self.p, boot=True)
            self.file.write_text('{}')
            with self.assertRaises(ValueError):
                sf.boot_gate(self.file)

    def test_bound_endpoints_are_both_pinned_before_first_unbind(self):
        driver = self.tmp / 'nvidia'
        driver.mkdir()
        pair = self.p['quarantine_gpu_bdfs']
        unbound = []
        for b in pair:
            (self.root/b/'driver').symlink_to(driver)
        write = Path.write_text
        def intercept(path, value):
            if path.name == 'unbind':
                self.assertTrue(all((self.root/b/'driver_override').read_text().strip() == sf.FENCE
                                    for b in pair))
                unbound.append(value.strip())
                (self.root/value.strip()/'driver').unlink()
            else:
                return write(path, value)
        with patch.object(Path, 'write_text', intercept):
            sf.apply_pair(self.e, self.p)
        self.assertEqual(unbound, pair)

    def test_stale_tick_does_not_consume_new_budget(self):
        executor.atomic(self.state/'control.json', dict(armed=True, attempt_used=False))
        executor.atomic(self.file, dict(self.e, armed_at=201))
        with patch('controller.open', return_value=(self.tmp/'lock').open('w')), \
             patch('controller.Executor') as factory:
            controller.perform_switch(self.e, self.p, self.i)
            factory.assert_not_called()

    def test_real_controller_one_attempt_then_no_repeat(self):
        executor.atomic(self.state/'control.json', dict(armed=True, attempt_used=False, budget_id='keep'))
        executor.atomic(self.state/'status.json', self.h)
        executor.atomic(self.state/'latest-incident.json', dict(captured_at=200))
        with patch('controller.WATCH', self.state), patch('controller.Executor', return_value=self.w), \
             patch('controller.open', return_value=(self.tmp/'lock').open('w')), \
             patch('switch_fence.time.sleep'), patch('switch_fence.check_registration'), \
             patch('controller.time.time', return_value=205), patch('controller.print'):
            controller.perform_switch(self.e, self.p, self.i)
            c = controller.load(self.state/'control.json')
            self.assertEqual(c['state'], 'switch_fenced_validated')
            self.assertTrue(c['attempt_used'])
            self.assertFalse(c['armed'])
            self.assertEqual(c['budget_id'], 'keep')
            controller.tick()
            self.assertEqual(c, controller.load(self.state/'control.json'))
            self.w.capture_and_drain.assert_not_called()

    def survivors_with_paths(self):
        return {u: self.e['gpus'][u] for u in self.survivors}


if __name__ == '__main__':
    unittest.main()
