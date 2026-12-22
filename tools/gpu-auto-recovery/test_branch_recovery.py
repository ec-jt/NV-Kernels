"""Offline simulations only. Use the existing temporary PCI and sysfs fixtures."""
import io
import unittest
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import Mock, patch

import branch_recovery as branch
import controller
import executor
import live_switch as live
import switch_fence as sf
import test_live_switch as fixtures


class WitnessTests(unittest.TestCase):
    def test_persistence_requires_explicit_empty_stop_array(self):
        from branch_persistence import verify_stop
        w = Mock()
        w.run.return_value = '{"type":"a(sasbttttuii)","data":[]}'
        verify_stop(w)
        cmd = w.run.call_args[0][0]
        self.assertEqual(cmd[0], 'busctl')
        self.assertEqual(cmd[-1], 'ExecStop')
        for result in ('', '{}', '{"type":"as","data":[]}',
                       '{"type":"a(sasbttttuii)","data":[["/bin/true"]]}'):
            w.run.return_value = result
            with self.assertRaises(ValueError):
                verify_stop(w)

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
        for state in ('1 0 2', '4 0 2', '3 1 2', '3 0 1', '3 0 0', '0 0 2', '5 0 2', '6 0 2'):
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

    def config_loss(self):
        self.i['trigger'].pop(0)
        for item, us in zip(self.i['trigger'], (198039690, 198041834)):
            item['realtime_us'] = str(us)
        self.i['recent_events'] = deepcopy(self.i['trigger'])
        p = self.p
        link = '\nLnkSta:\tSpeed 16GT/s (ok), Width x16 (ok)\n'
        details = {p['upstream']: link + 'Control: I/O- Mem- BusMaster-\n'
                   'Bus: primary=00, secondary=00, subordinate=00, sec-latency=0',
                   p['root_port']: link + 'UESta: DLP- SDES-\nDpcSta: Trigger- Reason:00 RPBusy-'}
        for b in p['ports'] + p['quarantine_gpu_bdfs']:
            details[b] = '\n!!! Unknown header type 7f'
        self.i['pci_details_after'] = {b: dict(rc=0, truncated=False, out=b+' desc'+v)
                                       for b, v in details.items()}
        for port in self.e['ports'].values():
            b = port['management']
            self.i['switch_status_after'][b] = dict(status=dict(
                rc=int(b == p['management']), truncated=False,
                err='Input/output error' if b == p['management'] else ''))
        self.w.plan = dict(p, evidence=sf.CONFIG_LOSS)
        self.assertEqual(self.plan(), self.w.plan)

    def test_no_dpc_requires_exact_corroboration(self):
        self.config_loss()
        self.assertEqual(self.plan(attempt_used=True)['action'], 'wait')
        good = deepcopy(self.i)
        for b, row in good['pci_details_after'].items():
            for fault in (dict(truncated=True), dict(rc=1), dict(out=''), dict(out='unknown '+row['out'])):
                with patch.dict(self.i['pci_details_after'][b], fault):
                    self.assertEqual(self.plan()['action'], 'hold')
        for name, word in [('upstream', 'secondary=00'), ('upstream', 'BusMaster-'),
                           ('root_port', 'SDES-'), ('root_port', 'Trigger-'), ('root_port', 'x16')]:
            detail = self.i['pci_details_after'][self.p[name]]
            with patch.dict(detail, out=detail['out'].replace(word, 'other')):
                self.assertEqual(self.plan()['action'], 'hold')
        for item in good['switch_status_after']:
            with patch.dict(self.i['switch_status_after'][item]['status'], truncated=True):
                self.assertEqual(self.plan()['action'], 'hold')
        with patch.dict(self.e['switch_fence'], guarded_ports=[]):
            self.assertEqual(self.plan()['action'], 'hold')
        with patch.dict(self.i, captured_at=10):
            self.assertEqual(self.plan()['action'], 'ignore')
        with patch.dict(self.i, trigger=[]):
            self.assertEqual(self.plan()['action'], 'hold')
        with patch.dict(self.i, recent_events=[]):
            for changes in [dict(realtime_us='197041833'), dict(boot='wrong')]:
                with patch.dict(self.i['trigger'][0], changes):
                    self.assertEqual(self.plan()['action'], 'hold')
        for event in (dict(message='NVRM: LAB_REBOOT required=1'),
                      dict(message='NVRM: Xid (PCI:0000:13:00): 154, GPU reset (PF FLR)'),
                      dict(message='pcieport 0000:02:00.0: DPC: containment event, status:0x0021: '
                                   'unmasked uncorrectable error detected'),
                      dict(message='pcieport 0000:10:03.1: AER: Uncorrected'),
                      dict(kind='aer_increase', severe=True),
                      dict(message='NVRM: Xid (PCI:0000:03:00): 79', realtime_us='198045000')):
            self.i['trigger'].append(dict(self.i['trigger'][0], **event))
            self.assertEqual(self.plan()['action'], 'hold')
            self.i['trigger'].pop()
        self.assertEqual(self.i, good)
        with self.assertRaisesRegex(ValueError, 'Plan differs'):
            sf.check_tree(self.e, dict(self.w.plan, upstream='0000:11:00.0'), self.e['pci'])

    def reset_tree(self):
        self.config_loss()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(branch, 'ROOT', self.root))
        guard = self.tmp / 'close_branch'
        guard.touch()
        stack.enter_context(patch.object(branch, 'BRANCH_GUARD', guard))
        p = self.w.plan
        for b in (p['root_port'], p['upstream']):
            (self.root / b / 'current_link_width').write_text('16')
            (self.root / b / 'current_link_speed').write_text('16.0 GT/s PCIe')
        (self.root_port / 'config').write_bytes(bytes(25) + b'\x01\x04' + bytes(37))
        for b in (p['upstream'], p['management']):
            cfg = bytearray(64)
            cfg[:4] = bytes.fromhex('f8115240')
            cfg[14] = int(b == p['upstream'])
            (self.root / b / 'config').write_bytes(cfg)
        self.rows = {g['bdf']: (j, 1 if u in self.survivors else 3, 0, 0)
                     for j, (u, g) in enumerate(self.full.items())}
        stack.enter_context(patch.object(branch, 'witness', side_effect=lambda: dict(self.rows)))
        stack.enter_context(patch.object(live, 'preflight'))
        stack.enter_context(patch.object(branch, 'verify_enrollment'))
        stack.enter_context(patch.object(branch, 'selectors'))
        stack.enter_context(patch.object(branch, 'signature', return_value=({}, [])))
        stack.enter_context(patch.object(branch.Continuity, 'sample', return_value={}))
        return guard

    def test_failed_switch_no_dpc_busy_or_unguarded(self):
        guard = self.reset_tree()
        b, other = self.p['quarantine_gpu_bdfs']
        self.rows[other] = (1, 3, 37, 0)
        self.rows[b] = (2, 3, 39, 0)
        spend = Mock()
        with self.assertRaisesRegex(branch.BranchPending, '39.*37'):
            branch.recover(self.w, Mock(), spend, self.file)
        self.rows[other] = (1, 3, 0, 0)
        for state in [(2, 4, 0, 0), (2, 3, 1, 0), (2, 3, 0, 1), (2, 3, 0, 2)]:
            self.rows[b] = state
            with self.assertRaises(ValueError):
                branch.recover(self.w, Mock(), spend, self.file)
        self.rows[b] = (2, 3, 0, 0)
        guard.unlink()
        with self.assertRaisesRegex(branch.BranchPending, 'not loaded'):
            branch.recover(self.w, Mock(), spend, self.file)
        self.assertEqual(self.operations, [])
        spend.assert_not_called()
        self.w.run.assert_not_called()

    def test_config_loss_no_closure_no_removal(self):
        self.reset_tree()
        spend = Mock()
        with self.assertRaisesRegex(ValueError, 'closed and unused'):
            branch.recover(self.w, Mock(), spend, self.file)
        spend.assert_called_once()
        self.w.run.assert_called_once()
        self.assertEqual(self.operations, [])

    def persistence_case(self):
        guard = self.reset_tree()
        for name in ['close_for_resize', 'finish_resize', 'ack_empty']:
            guard.with_name(name).touch()
        for b in self.w.plan['quarantine_gpu_bdfs']:
            self.rows[b] = (self.rows[b][0], 3, 4, 0)
        return patch('branch_persistence.PROFILE', guard)

    def test_unrecognized_or_changed_holder_never_stopped(self):
        with self.persistence_case(), patch('branch_persistence.pause') as pause:
            for cases in ([ValueError('another owner')], [dict(pid='a'), dict(pid='b')]):
                self.w.r.pop('persistence_owner', None)
                with patch('branch_persistence.owner', side_effect=cases), \
                     self.assertRaises(branch.BranchPending):
                    branch.recover(self.w, Mock(), self.fail, self.file)
            pause.assert_not_called()
        self.assertEqual(self.operations, [])

    def test_persistence_stop_is_never_proof_of_zero_references(self):
        events = []
        def pause(w, initial):
            events.append('pause')
            w.r['persistence_stop_requested'] = True
        with self.persistence_case(), patch('branch_persistence.owner', return_value=dict(pid='abc')), \
             patch('branch_persistence.pause', side_effect=pause), \
             patch('branch_persistence.resume', side_effect=lambda w: events.append('resume')), \
             self.assertRaises(branch.BranchPending):
            branch.recover(self.w, Mock(), lambda w: events.append('consume'), self.file)
        self.assertEqual(events, ['consume', 'pause', 'resume'])
        self.assertFalse(self.operations)
        self.w.unload_driver.assert_not_called()

    def test_sole_persistence_holder_released_before_guard(self):
        def pause(w, initial):
            self.operations.append('pause')
            w.r['persistence_stop_requested'] = True
            for b in initial:
                self.rows[b] = (self.rows[b][0], 3, 0, 0)
        def close(w, proof, initial):
            self.assertTrue(all(row[2] == 0 for row in initial.values()))
            self.operations.append('close')
        with self.persistence_case(), patch('branch_persistence.owner', return_value=dict(pid='abc')), \
             patch('branch_persistence.pause', side_effect=pause), \
             patch('branch_persistence.resume', side_effect=lambda w: self.operations.append('resume')), \
             patch.object(branch, 'close_admission', side_effect=close), \
             patch.object(live, 'rebuild', side_effect=ValueError('failed scan')), \
             self.assertRaisesRegex(ValueError, 'failed scan'):
            branch.recover(self.w, Mock(), lambda w: self.operations.append('consume'), self.file)
        self.assertEqual(self.operations, ['consume', 'pause', 'close', 'resume'])
        self.w.unload_driver.assert_not_called()

    def test_controller_no_users_required_before_spending(self):
        self.reset_tree()
        initial = dict(armed=True, attempt_used=False, budget_id='same')
        executor.atomic(self.state / 'control.json', initial)
        executor.atomic(self.state / 'status.json', self.h)
        executor.atomic(self.state / 'latest-incident.json', dict(captured_at=200))
        with patch('controller.WATCH', self.state), patch('controller.Executor', return_value=self.w), \
             patch('controller.open', side_effect=lambda *a: (self.tmp / 'lock').open('a+')), \
             patch('switch_fence.check_registration'), patch('controller.print'), \
             patch('controller.time.time', return_value=205), patch('switch_fence.check_prior'):
            b = self.p['quarantine_gpu_bdfs'][0]
            self.rows[b] = (0, 3, 1, 0)
            controller.perform_switch(self.e, self.w.plan, self.i)
            self.assertEqual(initial, controller.load(self.state / 'control.json'))
            self.assertIn('users', controller.load(self.state / 'latest-plan.json')['blocked'])
            self.w.run.assert_not_called()
            self.rows[b] = (0, 3, 0, 0)
            self.w.run.side_effect = branch.BranchPending('guard changed after consumption')
            controller.perform_switch(self.e, self.w.plan, self.i)
            current = controller.load(self.state / 'control.json')
            self.assertFalse(current['armed'])
            self.assertTrue(current['attempt_used'])
            self.assertEqual(current['budget_id'], 'same')
            controller.perform_switch(self.e, self.w.plan, self.i)
            self.w.run.assert_called_once()
            self.assertEqual(self.operations, [])

    def test_config_loss_race_after_consumption(self):
        self.reset_tree()
        for b in [self.p['management'], *self.p['ports'], self.p['upstream']]:
            cfg = self.root / b / 'config'
            orig = cfg.read_bytes()
            with self.assertRaises(ValueError):
                branch.recover(self.w, Mock(), lambda w: cfg.write_bytes(bytes(64)), self.file)
            cfg.write_bytes(orig)
        self.w.run.assert_not_called()
        self.assertEqual(self.operations, [])

    def root_loss(self):
        # Relative timestamps from .106, with the fixture topology. The
        # counter and bridge payloads model the recorder's delta format.
        self.reset_tree()
        import switch_windows
        patcher = patch.object(switch_windows, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        cfg = self.root_port / 'config'
        cfg.write_bytes(cfg.read_bytes().ljust(256, b'\0') + bytes.fromhex('1d00000000000900001f0000'))
        p = self.p
        self.i['gpu_after']['truncated'] = False
        events = self.i['recent_events']
        for event, ts in zip(events, ('136602249', '138616995')):
            event['realtime_us'] = ts
        events.append(dict(kind='kernel', boot='abcd', realtime_us='138617265',
                           message=sf.ROOT_DPC.format(p['root_port'])))
        events.append(dict(kind='kernel', boot='abcd', realtime_us='138905000',
                           message='pcieport ' + p['root_port'] + ': AER: device recovery failed'))
        sample = dict(boot='ab-cd', time=155, severe=True)
        for b, before, after in zip([p['upstream'], *p['ports']],
                                    ([1, 2, 4], [2, 3, 3], [2, 4, 4]),
                                    ([0] * 3, [255] * 3, [255] * 3)):
            events.append(dict(sample, kind='bridge_bus_numbers_changed', bdf=b, before=before, after=after))
        events.append(dict(sample, kind='aer_increase', bdf=p['root_port'], file='aer_dev_fatal',
                           counter='CmpltTO', before=0, after=1, delta=1))
        self.i['trigger'] = [dict(sample, kind='gpu_missing_from_nvml', uuid=u, time=199.99,
                                  bdf=self.e['gpus'][u]['bdf']) for u in p['quarantine_gpu_uuids']]
        events.extend(deepcopy(self.i['trigger']))
        for b in p['quarantine_gpu_bdfs']:
            self.rows[b] = (*self.rows[b][:3], 2)
        self.w.plan = dict(p, evidence=sf.ROOT_CONFIG_LOSS)
        self.assertEqual(self.plan(), self.w.plan)

    def test_root_dpc_evidence_and_expiry(self):
        self.root_loss()
        good = deepcopy(self.i)
        self.assertEqual(self.plan(attempt_used=True)['action'], 'wait')
        for pos, change in [(0, dict(boot='other')), (1, dict(realtime_us='145000000')),
                            (0, dict(realtime_us='109000000')), (2, dict(realtime_us='138000000')),
                            (4, dict(after=[1, 2, 4])), (5, dict(before=None)), (5, dict(before=[2, 4, 4])),
                            (6, dict(bdf='0000:11:00.0')), (7, dict(counter='SDES')),
                            (7, dict(delta=2)), (7, dict(after=0)), (7, dict(bdf='0000:10:03.1'))]:
            self.i = deepcopy(good)
            self.i['recent_events'][pos].update(change)
            self.assertNotEqual(self.plan()['action'], 'recover_switch', change)
        for msg in ('NVRM: LAB_REBOOT required=1', 'NVRM: Xid (PCI:0000:13:00): 79, GPU has fallen off the bus.',
                    'NVRM: Xid (PCI:0000:03:00): 79, GPU has fallen off the bus.',
                    'pcieport 0000:10:03.1: AER: device recovery failed', 'NVRM: Xid (PCI:0000:03:00): 154, OS Reboot',
                    'NVRM: GPU 0000:13:00.0: GPU has fallen off the bus.'):
            self.i = deepcopy(good)
            self.i['recent_events'].append(dict(kind='kernel', boot='abcd', realtime_us='139000000', message=msg))
            self.assertEqual(self.plan()['action'], 'hold', msg)
        for key, value in [('time', 180), ('boot', 'other'), ('uuid', 'gpu7'), ('bdf', '0000:13:00.0')]:
            self.i = deepcopy(good)
            self.i['trigger'][0][key] = value
            self.assertEqual(self.plan()['action'], 'hold')
        self.i = deepcopy(good)
        self.i['switch_status_after']['0000:11:00.1']['status']['rc'] = 1
        self.assertEqual(self.plan()['action'], 'hold')
        self.i = deepcopy(good)
        self.i['gpu_after']['gpus']['gpu2']['recovery_action'] = 'Reset'
        self.assertEqual(self.plan()['action'], 'hold')
        self.i = good
        self.e['armed_at'] = 137
        self.assertNotEqual(self.plan()['action'], 'recover_switch')

    def test_root_dpc_requires_both_terminal_witnesses_and_closed_guards(self):
        self.root_loss()
        b = self.p['quarantine_gpu_bdfs'][0]
        spend = Mock()
        for bad in [(0, 0, 2), (3, 0, 0), (3, 1, 2), (4, 0, 2), (5, 0, 2)]:
            self.rows[b] = (0, *bad)
            with self.assertRaisesRegex(ValueError, 'independently lost'):
                branch.recover(self.w, Mock(), spend, self.file)
        self.rows[b] = (0, 3, 0, 2)
        cfg = self.root_port / 'config'
        idle = cfg.read_bytes()
        for status in (1, 8, 16):
            def change():
                cfg.write_bytes(idle[:264] + bytes([status]) + idle[265:])
            with self.assertRaisesRegex(ValueError, 'DPC still active'):
                branch.recover(self.w, change, spend, self.file)
            cfg.write_bytes(idle)
        (self.root / self.p['management'] / 'config').write_bytes(bytes(64))
        with self.assertRaisesRegex(ValueError, 'Management'):
            branch.recover(self.w, Mock(), spend, self.file)
        spend.assert_not_called()
        self.assertEqual(self.operations, [])

    def test_preclosed_root_dpc_pair_returns(self):
        self.run_closed_branch('both', preclosed=True)

    def test_preclosed_root_partial_no_fence_or_retry(self):
        self.run_closed_branch('partial', preclosed=True)

    def test_closed_branch_reconstruction(self):
        self.run_closed_branch('both')

    def test_partial_config_loss_never_retries_or_persists(self):
        self.run_closed_branch('partial')

    def root_persistence(self):
        self.root_loss()
        branch.BRANCH_GUARD.with_name('close_for_resize').touch()
        for b in self.w.plan['quarantine_gpu_bdfs']:
            self.rows[b] = (self.rows[b][0], 3, 4, 2)
        profile = patch('branch_persistence.PROFILE', branch.BRANCH_GUARD)
        profile.start()
        self.addCleanup(profile.stop)

    def test_root_dpc_unknown_or_changed_persistence_holder(self):
        self.root_persistence()
        with patch('branch_persistence.pause') as stop:
            for cases in ([ValueError('busy')], [dict(pid='1'), dict(pid='2')]):
                self.w.r.pop('persistence_owner', None)
                with patch('branch_persistence.sole_holder', side_effect=cases), \
                     self.assertRaises(branch.BranchPending):
                    branch.recover(self.w, Mock(), self.fail, self.file)
            stop.assert_not_called()
        self.assertFalse(self.operations)

    def test_root_dpc_mixed_guards_never_release(self):
        self.root_persistence()
        b = self.w.plan['quarantine_gpu_bdfs'][0]
        self.rows[b] = (self.rows[b][0], 3, 4, 0)
        with patch('branch_persistence.sole_holder') as inspect, \
             self.assertRaisesRegex(ValueError, 'matching guards'):
            branch.recover(self.w, Mock(), self.fail, self.file)
        inspect.assert_not_called()

    def test_root_dpc_residual_users_or_changed_minor(self):
        self.root_persistence()
        def pause(w, rows):
            w.r['persistence_stop_requested'] = True
            for b, row in rows.items():
                self.rows[b] = (row[0] + delta, 3, refs, 2)
        for delta, refs, error in [(0, 1, branch.BranchPending), (1, 0, ValueError)]:
            with patch('branch_persistence.sole_holder', return_value=dict(pid='1')), \
                 patch('branch_persistence.pause', side_effect=pause), \
                 patch('branch_persistence.resume') as resume, self.assertRaises(error):
                branch.recover(self.w, Mock(), Mock(), self.file)
            resume.assert_called_once_with(self.w)
        self.assertFalse(self.operations)

    def test_root_dpc_persistence_released_and_restored(self):
        self.run_closed_branch('both', preclosed=True, persistence=True)

    def test_root_dpc_persistence_restored_on_partial_return(self):
        self.run_closed_branch('partial', preclosed=True, persistence=True)

    def run_closed_branch(self, returning, preclosed=False, persistence=False):
        self.returning = returning
        if persistence:
            self.root_persistence()
            for name, kw in [('sole_holder', dict(return_value=dict(pid='999999999', profile='ok'))),
                             ('pinned', dict(return_value='ok')), ('time.sleep', {})]:
                mock = patch('branch_persistence.' + name, **kw)
                mock.start()
                self.addCleanup(mock.stop)
        elif preclosed:
            self.root_loss()
        else:
            guard = self.reset_tree()
        p = self.w.plan
        self.w.r['survivors'] = self.full
        def close(args, timeout):
            if args == ['udevadm', 'settle', '--timeout=30']:
                return
            if persistence and args[0] == 'systemctl':
                self.assertEqual(args[2], 'nvidia-persistenced.service')
                if args[1] == 'stop':
                    self.operations.append('stop')
                    for b in p['quarantine_gpu_bdfs']:
                        self.rows[b] = (self.rows[b][0], 3, 0, 2)
                elif args[1] == 'start':
                    self.operations.append('start')
                else:
                    return {'show': 'inactive', 'is-active': 'active'}[args[1]]
                return
            self.assertFalse(preclosed)
            self.assertEqual(args[-2:], [str(guard), p['upstream']])
            self.operations.append('close')
            for b in p['quarantine_gpu_bdfs']:
                self.rows[b] = (*self.rows[b][:3], 2)
        def hardware(path):
            self.write(path)
            if path.name == 'remove' and path.parent.name == p['upstream']:
                for b in p['quarantine_gpu_bdfs']:
                    del self.rows[b]
            if path.name == 'rescan':
                for j, b in enumerate(p['quarantine_gpu_bdfs']):
                    if (self.root / b).exists():
                        self.rows[b] = (j, 1, 0, 0)
        self.w.run.side_effect = close
        self.w.write.side_effect = hardware
        spend = Mock()
        with patch.object(sf, 'check_prior'), patch.object(sf, 'persist_pair') as persist:
            if returning == 'both':
                sf.execute(self.w, Mock(), spend, self.file)
            else:
                with self.assertRaisesRegex(ValueError, 'did not return'):
                    sf.execute(self.w, Mock(), spend, self.file)
            persist.assert_not_called()
        self.assertEqual(self.operations, (['stop'] if persistence else []) +
                         ([] if preclosed else ['close']) +
                         ['remove', 'remove', 'reset_subordinate', 'rescan'] +
                         (['start'] if persistence else []))
        spend.assert_called_once()
        self.w.capture_and_drain.assert_not_called()
        self.w.unload_driver.assert_not_called()
        self.assertEqual(self.w.r['passed'], returning == 'both')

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
