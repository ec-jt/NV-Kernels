"""Offline runtime port tests. No PCI, service or driver operations."""
import json
import unittest
import runpy
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import branch_persistence as persistence
import branch_recovery as branch
import endpoint_recovery as ep
import executor
import reversible
import switch_fence as sf
import test_switch_fence as fixtures


class RuntimePorts(unittest.TestCase):
    device = fixtures.SwitchTests.device

    def setUp(self):
        fixtures.SwitchTests.setUp(self)
        e = self.e
        e['switch_fence'].update(live_first=True, per_gpu=True, runtime_ports=True,
                                 auto_rearm=True, branch_rebuild=True,
                                 guarded_ports=sorted(e['ports']))
        e['gpus'] = {f'GPU-00000000-0000-0000-0000-00000000000{i}': g
                     for i, g in enumerate(e['gpus'].values())}
        for u, g in e['gpus'].items():
            e['ports'][g['port']]['gpu_uuid'] = u
        self.targets = ','.join(u + '@' + g['bdf'] + '/' + g['port']
                                for u, g in e['gpus'].items())
        self.w.e = e

    def test_discovered(self):
        inputs = ['ro', *(['released'] * 8), self.targets]
        with patch.object(branch, 'read', side_effect=inputs):
            branch.selectors(self.e)
        for idx, bad in [(0, 'lab_switchtec_dpc=0000:02:00.0'), (7, 'absent'), (9, '')]:
            values = list(inputs)
            values[idx] = bad
            with patch.object(branch, 'read', side_effect=values), self.assertRaises(ValueError):
                branch.selectors(self.e)

    def test_each_endpoint(self):
        for i, (u, g) in enumerate(self.e['gpus'].items()):
            self.w.plan = sf.single_plan(self.e, u, 'missing')
            for width in (16, 8, 4):
                g['width'] = width
                self.assertEqual(reversible.selected(self.w), u)
            with patch.object(ep, 'read', return_value='released'), patch.object(branch, 'witness') as sample:
                sample.return_value = {g['bdf']: (i, 3, 0, 2)}
                self.assertEqual(ep.target(self.w, allow_persistence=False), sample.return_value)
                for row in ((i, 3, 0, 0), (i, 4, 0, 2), (i, 1, 0, 0)):
                    sample.return_value = {g['bdf']: row}
                    with self.assertRaises(ValueError):
                        ep.target(self.w, allow_persistence=False)
                sample.return_value = {g['bdf']: (i, 3, 1, 2)}
                with self.assertRaises(branch.BranchPending):
                    ep.target(self.w, allow_persistence=False)
                with patch.object(persistence, 'owner', side_effect=ValueError), self.assertRaises(branch.BranchPending):
                    ep.target(self.w, allow_persistence=True)

    def test_runtime_generator(self):
        runtime = runpy.run_path(str(Path(__file__).parent / 'branch-guard/boot_guard.py'))['runtime']
        p = dict(targets=self.targets.split(','), package='/reviewed', deployment='/profile',
                 marker='lab.rev5=test', skip_port24_gate=True)
        for n in range(2):
            out = self.tmp / str(n)
            out.mkdir()
            runtime(p, out, self.tmp)
            self.assertIn('/reviewed/controller.py boot-gate',
                          (out / 'lab-gpu-recover-boot.service.d/zzzz-runtime-ports.conf').read_text())
            self.assertTrue((out / 'sisc-gpu-fence.service.d/zzzz-no-port24.conf').exists())
        self.assertIn(self.targets, (self.tmp / 'modprobe.d/97-lab-runtime-ports.conf').read_text())
        with self.assertRaises(RuntimeError):
            runtime(dict(p, targets=p['targets'][:7]), self.tmp, self.tmp)

    def test_only_removed_controls_exempt_during_rebuild(self):
        ports = self.e['switch_fence']['guarded_ports'][:2]
        with patch.object(branch, 'ROOT', self.tmp / 'absent'), patch.object(
                branch, 'read', side_effect=['ro', *(['released'] * 6), self.targets]):
            branch.selectors(self.e, rebuilding=ports)
        with patch.object(branch, 'ROOT', self.root), patch.object(
                branch, 'read', side_effect=['ro', 'absent']), self.assertRaises(ValueError):
            branch.selectors(self.e, rebuilding=ports)

    def test_no_shared_driver(self):
        with self.assertRaisesRegex(AssertionError, 'teardown prohibited'):
            executor.Executor.unload_driver(self.w)

    def test_single_gpu_journal_arrives_during_probes(self):
        from policy import decide
        watch = runpy.run_path(str(Path(__file__).parents[1] / 'testing/selftests/pci/lab-pcie-watch.py'))
        follow = watch['late_loss_evidence']
        e = self.e
        u = list(e['gpus'])[1]
        g = e['gpus'][u]
        anchor = dict(_BOOT_ID='abcd', __REALTIME_TIMESTAMP='194150000', __MONOTONIC_TIMESTAMP='150000',
                      MESSAGE=f"pcieport {g['port']}: DPC: containment event, status:0x0001: "
                              "unmasked uncorrectable error detected")
        xid = dict(anchor, __REALTIME_TIMESTAMP='195049225', __MONOTONIC_TIMESTAMP='1049225',
                   MESSAGE=f"NVRM: Xid (PCI:{g['bdf'][:-2]}): 79, GPU has fallen off the bus.")
        incident = dict(identity=dict(boot=e['boot'], host_uuid=e['host_uuid']), captured_at=195,
                        trigger=[watch['kernel_event'](anchor)], recent_events=[], manual=False,
                        inventory={k: dict(bdf=v['bdf'], upstream_port=v['port']) for k, v in e['gpus'].items()},
                        gpu_after=dict(rc=0, gpus={k: dict(bdf=v['bdf'], recovery_action='None')
                                                  for k, v in e['gpus'].items() if k != u}))
        self.assertEqual(decide(e, incident, self.h, 205)['reason'], 'Missing GPU without corroboration')
        for messages in ([anchor], [anchor, xid, dict(xid, MESSAGE='NVRM: LAB_REBOOT required=1')],
                         [anchor, xid]):
            case = deepcopy(incident)
            response = dict(rc=0, out='\n'.join(map(json.dumps, messages)), truncated=False)
            with patch.dict(follow.__globals__, command=Mock(return_value=response)):
                follow(case)
            decision = decide(e, case, self.h, 205)
            if messages == [anchor, xid]:
                self.assertEqual(decision, sf.single_plan(e, u, 'missing'))
                stale = decide(e, case, dict(self.h, updated_at=376), 376)
                self.assertEqual(stale['action'], 'ignore')
            else:
                self.assertEqual(decision['action'], 'ignore')

    def test_sampler_beats_journal(self):
        from policy import decide
        e = self.e
        u = list(e['gpus'])[6]
        port = e['gpus'][u]['port']
        before = dict(time=175, boot=e['boot'], pci={port: {'current_link_width': '16'}},
                      loss_domains='\n'.join(g['bdf'] + f' {i} 5 4 0'
                                             for i, g in enumerate(e['gpus'].values())))
        after = dict(time=194, boot=e['boot'], pci={port: {'current_link_width': '0'}},
                     loss_domains=before['loss_domains'].replace(' 6 5 4 0', ' 6 3 4 2'))
        event = dict(time=194.5, boot=e['boot'], bdf=port, severe=True)
        incident = dict(identity=dict(boot=e['boot'], host_uuid=e['host_uuid']), captured_at=195,
                        before=[before, after], manual=False,
                        gpu_after=dict(rc=0, gpus={k: dict(bdf=g['bdf'], recovery_action='None')
                                                   for k, g in e['gpus'].items() if k != u}),
                        trigger=[dict(event, kind='link_width_changed', before=16, after=0),
                                 dict(event, kind='aer_increase', file='aer_dev_fatal',
                                      counter='SDES', before=0, after=1, delta=1)])
        self.assertEqual(decide(e, incident, self.h, 200), sf.single_plan(e, u, 'missing'))
        for key, value in [('bdf', e['gpus'][list(e['gpus'])[7]]['port']), ('counter', 'RxErr'),
                           ('boot', 'prior'), ('time', 80), ('delta', 0), ('after', 2)]:
            stale = deepcopy(incident)
            stale['trigger'][1][key] = value
            self.assertEqual(decide(e, stale, self.h, 200)['action'], 'ignore')
        for samples in ([before], [before, before], [after, after],
                        [before, dict(after, loss_domains=before['loss_domains'])],
                        [before, dict(after, boot='wrong')]):
            self.assertEqual(decide(e, dict(incident, before=samples), self.h, 200)['action'], 'ignore')
        self.assertEqual(decide(e, incident, dict(self.h, updated_at=400), 400)['action'], 'ignore')
        self.assertEqual(decide(e, dict(incident, manual=True), self.h, 200)['action'], 'ignore')
        e['switch_fence'].pop('runtime_ports')
        self.assertEqual(decide(e, incident, self.h, 200)['action'], 'ignore')

    def test_dependency_exception(self):
        path = '/etc/systemd/system/nvidia-persistenced.service.d/92-port24-124.conf'
        self.e['switch_fence']['pinned_files'] = {path: 'pin'}
        text = '[Unit]\nRequires=sisc-gpu-fence.service\nAfter=sisc-gpu-fence.service'
        self.w.run = Mock(side_effect=['inactive', 'no', 'active'])
        with patch.object(sf, 'digest', return_value='pin'), patch.object(persistence, 'read', return_value=text):
            persistence.check_dropins(self.w, path)
            for bad in (path, path + ' /other'):
                with self.assertRaises(ValueError):
                    persistence.check_dropins(self.w, bad)
