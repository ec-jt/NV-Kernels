#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Regression tests for evidence attribution, epochs and missing-device retention."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import tempfile
import time
import queue
import threading

spec = importlib.util.spec_from_file_location("watch", Path(__file__).with_name("lab-pcie-watch.py"))
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


class LateEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.anchor = dict(MESSAGE='pcieport 0000:03:01.0: DPC: containment event, status:0x0001: '
                           'unmasked uncorrectable error detected', _BOOT_ID='abcd',
                           __MONOTONIC_TIMESTAMP='2123', __REALTIME_TIMESTAMP='99800000')
        self.xid = dict(self.anchor, MESSAGE='NVRM: Xid (PCI:0000:05:00): 79, GPU has fallen off the bus.',
                        __REALTIME_TIMESTAMP='100049225', __MONOTONIC_TIMESTAMP='251348')
        self.i = dict(captured_at=100, identity=dict(boot='ab-cd'), manual=False,
                      trigger=[w.kernel_event(self.anchor)], recent_events=[],
                      inventory={'u': dict(bdf='0000:05:00.0', upstream_port='0000:03:01.0')},
                      gpu_after=dict(rc=0, gpus={'sibling': {}}))

    def follow(self, *rows, **changes):
        result = dict(rc=0, out='\n'.join(map(w.json.dumps, rows)), truncated=False, err='')
        result.update(changes)
        with patch.object(w, 'command', return_value=result), patch.object(w.time, 'time', return_value=104), \
                patch.object(w.time, 'sleep') as sleep:
            w.late_loss_evidence(self.i)
        return sleep

    def test_late_xid_is_deduplicated_without_refreshing_incident(self):
        sleep = self.follow(self.anchor, self.xid, self.xid)
        sleep.assert_called_once_with(1)
        self.follow(self.anchor, self.xid)
        self.assertEqual(self.i['recent_events'], [w.kernel_event(self.xid)])
        self.assertEqual(self.i['trigger'], [w.kernel_event(self.anchor)])
        self.assertEqual(self.i['captured_at'], 100)

    def test_scope_and_conflicting_faults(self):
        for row in (dict(self.xid, _BOOT_ID='bad'), dict(self.xid, __MONOTONIC_TIMESTAMP='1'),
                    dict(self.xid, MESSAGE=self.xid['MESSAGE'].replace('05:00', '04:00')),
                    dict(self.xid, MESSAGE='NVRM: LAB_REBOOT required=1'),
                    dict(self.anchor, __REALTIME_TIMESTAMP='101000000')):
            with self.subTest(row=row):
                try:
                    self.follow(self.anchor, self.xid, row)
                except ValueError:
                    self.assertEqual(row['_BOOT_ID'], 'bad')
                self.assertEqual(self.i['recent_events'], [])
        self.follow(self.anchor, dict(self.xid, __REALTIME_TIMESTAMP='105000001'))
        self.assertEqual(self.i['recent_events'], [])

    def test_no_evidence_from_incomplete_query(self):
        for kw in ({'truncated': True}, {'rc': 124}, {'err': 'journal rotated'}):
            self.follow(self.anchor, self.xid, **kw)
            self.assertEqual(self.i['recent_events'], [])
        self.follow(self.xid)
        self.follow(self.anchor)
        self.follow(self.anchor, *([self.xid] * 300))
        self.assertEqual(self.i['recent_events'], [])

    def test_manual_and_visible_target_are_skipped(self):
        self.i['manual'] = True
        self.follow(self.anchor, self.xid).assert_not_called()
        self.i['manual'] = False
        self.i['gpu_after']['gpus']['u'] = {}
        self.follow(self.anchor, self.xid).assert_not_called()
        self.assertEqual(self.i['recent_events'], [])


class JournalTests(unittest.TestCase):
    def test_cached_counters_are_diagnostic_and_missing_is_unknown(self):
        b = '0000:c0:01.1'
        def cached(path):
            name = Path(path).name
            self.assertIn(name, ('lab_loss_domains', 'aer_dev_fatal', 'aer_dev_nonfatal',
                                 'aer_dev_correctable', 'aer_rootport_total_err_fatal'))
            return 'CmpltTO 1\nSDES 0\n' if name == 'aer_dev_fatal' else None
        with patch.object(w, 'read', side_effect=cached):
            sample = w.cached_fault_state([b, 'bad-address'])
        self.assertEqual(list(sample['aer']), [b])
        self.assertEqual(sample['aer'][b]['aer_dev_fatal'], {'CmpltTO': 1, 'SDES': 0})
        self.assertIsNone(sample['aer'][b]['aer_dev_nonfatal'])
        self.assertIsNone(sample['loss_domains'])

    def test_pair_capture_during_first_xid_cooldown(self):
        when = time.time() - 1
        root = '0000:c0:01.1'
        events, history, inventory = [], [], {}
        for i in (0, 1):
            b = '0000:c%d:00.0' % (3 + i)
            u = 'GPU-%d' % i
            inventory[u] = dict(path=[root, '0000:c1:00.0', '0000:c2:0%d.0' % i, b])
            events.append(dict(boot='ab-cd', kind='gpu_missing_from_nvml', uuid=u, bdf=b, severe=True, time=when))
            history.append(dict(boot='abcd', kind='kernel', realtime_us=str(int((when-4+i*2)*1e6)),
                                message='NVRM: Xid (PCI:%s): 79, GPU has fallen off the bus.' % b[:-2]))
        history.append(dict(boot='abcd', kind='kernel', realtime_us=str(int((when-1.99)*1e6)),
                            message='pcieport ' + root + ': DPC: containment event, status:0x1f01: '
                                    'unmasked uncorrectable error detected'))
        self.assertTrue(w.pair_followup(events, history, inventory, 'ab-cd', when))
        for subset in (history[1:], history[:-1], [*history[:2], dict(history[2], boot='wrong')]):
            self.assertFalse(w.pair_followup(events, subset, inventory, 'ab-cd', when))
        self.assertFalse(w.pair_followup(events[:1], history, inventory, 'ab-cd', when))
        self.assertFalse(w.pair_followup(events, history, inventory, 'ab-cd', when+10))
        with tempfile.TemporaryDirectory() as directory, patch.object(w, 'switches', return_value={}), \
                patch.object(w, 'read', return_value=None), \
                patch.object(w, 'gpu_snapshot', return_value={}), patch.object(w, 'command', return_value={}):
            r = w.Recorder.__new__(w.Recorder)
            r.directory = r.incidents = Path(directory)
            r.inventory, r.event_window, r.boot = inventory, history, 'ab-cd'
            r.history, r.labels, r.identity = [], {}, {}
            r.disk_check = r.prune = Mock()
            r.last_full = r.last_severe = time.monotonic()
            r.last_pair, r.last_capture = -1e12, {}
            self.assertIsNone(r.capture(events[:1]))
            self.assertTrue(r.capture(events))
            self.assertIsNone(r.capture(events))

    def test_reboot_decision_and_rxerr(self):
        message = 'NVRM: LAB_REBOOT required=1 origin=uvm-channel instance=0x6 cause=0x4f detail=0x1'
        self.assertTrue(w.FAULT.search(message))
        self.assertTrue(w.SEVERE.search(message))
        self.assertFalse(w.SEVERE.search(message.replace('required=1', 'required=0')))
        self.assertTrue(w.FAULT.search('pcieport 0000:03:01.0: LAB|GPU-REV RxErr admission pause 250ms'))

    def test_replay_blocks_without_losing_or_reordering_entries(self):
        journal = w.Journal.__new__(w.Journal)
        journal.queue = queue.Queue(maxsize=2)
        journal.dropped = 0
        full = threading.Event()

        def records():
            yield '{"n": 1}'
            yield '{"n": 2}'
            full.set()
            yield '{"n": 3}'
            yield 'invalid'

        journal.proc = Mock(stdout=records())
        reader = threading.Thread(target=journal.consume, daemon=True)
        reader.start()
        self.assertTrue(full.wait(3))
        self.assertTrue(reader.is_alive())
        self.assertEqual(journal.drain(), [{"n": 1}, {"n": 2}])
        reader.join(3)
        self.assertFalse(reader.is_alive())
        self.assertEqual(journal.drain(), [{"n": 3}])
        self.assertEqual(journal.dropped, 1)  # Only the invalid record.

    def test_batch_stays_bounded_during_continuous_refill(self):
        journal = w.Journal.__new__(w.Journal)
        journal.queue = Mock(maxsize=2)
        journal.queue.get_nowait.side_effect = [1, 2, 3, queue.Empty]
        self.assertEqual(journal.drain(), [1, 2])
        self.assertEqual(journal.drain(), [3])


class Attribution(unittest.TestCase):
    def setUp(self):
        self.switch = {"0000:c1:00.1": {"device": "switchtec3", "path": "/sys/devices/pci0000:c0/0000:c0:01.1/0000:c1:00.1", "ports":
            w.parse_switch("""Partition 0: (LOCAL)
    Logical Port ID 2 (DSP):
        Phys Port ID: 32 (Stack 4, Port 0)
        Bus-Dev-Func: 0000:c2:01.0
        Status: UP
        LTSSM: L0 (L0)
""")}}
        self.gpu = {"GPU-A": {"uuid": "GPU-A", "bdf": "0000:c4:00.0"}, "GPU-B": {"uuid": "GPU-B", "bdf": "0000:c3:00.0"}}
        self.pci = {"0000:c4:00.0": {"path": ["0000:c0:01.1", "0000:c1:00.0", "0000:c2:01.0", "0000:c4:00.0"]},
                    "0000:c3:00.0": {"path": ["0000:c0:01.1", "0000:c1:00.0", "0000:c2:00.0", "0000:c3:00.0"]}}

    def test_first_receiver_port_localizes_one_gpu_not_sibling(self):
        m = w.mapping(self.gpu, self.pci, self.switch)
        r = w.related([{"message": "pcieport 0000:c2:01.0: [0] RxErr (First)"}], m)
        self.assertEqual(set(r["potentially_affected_gpus"]), {"GPU-A"})
        self.assertEqual(m["GPU-A"]["switch"]["physical_port"], 32)

    def test_root_containment_includes_collateral_gpu(self):
        m = w.mapping(self.gpu, self.pci, self.switch)
        r = w.related([{"message": "pcieport 0000:c0:01.1: DPC: containment event"}], m)
        self.assertEqual(set(r["potentially_affected_gpus"]), {"GPU-A", "GPU-B"})

    def test_root_message_retains_explicit_source(self):
        m = w.mapping(self.gpu, self.pci, self.switch)
        r = w.related([{"message": "pcieport 0000:c0:01.1: AER: Correctable error message received from 0000:c2:01.0"}], m)
        self.assertEqual(r["first_explicit_error_source"]["bdf"], "0000:c2:01.0")
        self.assertEqual(r["first_explicit_error_source"]["gpu_uuids_on_reported_path"], ["GPU-A"])
        self.assertEqual(set(r["potentially_affected_gpus"]), {"GPU-A", "GPU-B"})

    def test_xid_without_function(self):
        m = w.mapping(self.gpu, self.pci, self.switch)
        self.assertEqual(set(w.related([{"message": "NVRM: Xid (PCI:0000:c4:00): 79"}], m)["potentially_affected_gpus"]), {"GPU-A"})

    def test_disappearance_preserves_uuid_and_port(self):
        m = w.mapping(self.gpu, self.pci, self.switch)
        self.assertEqual(w.mapping({}, {}, {}, m), m)
        self.assertEqual(w.mapping(self.gpu, self.pci, {}, m)["GPU-A"]["switch"]["physical_port"], 32)

    def test_gpu_moves_do_not_inherit_old_switch_label(self):
        m = w.mapping(self.gpu, self.pci, self.switch)
        new = w.mapping({"GPU-A": {"uuid": "GPU-A", "bdf": "0000:c3:00.0"}}, self.pci, {}, m)
        self.assertNotIn("switch", new["GPU-A"])

    def test_csv_quoted_gpu_name(self):
        gpu = w.parse_gpu('GPU-A, 00000000:C4:00.0, "GPU, test", N/A, 45, 30, 0, None\n')
        self.assertEqual(gpu["GPU-A"]["bdf"], "0000:c4:00.0")
        self.assertEqual(gpu["GPU-A"]["name"], "GPU, test")


class Changes(unittest.TestCase):
    def compare(self, old, new):
        base = {"aer": {}, "current_link_width": "16"}
        return w.differences({"pci": {"0000:c2:01.0": {**base, **old}}}, {"pci": {"0000:c2:01.0": {**base, **new}}})

    def test_idle_speed_change_not_fault(self):
        self.assertEqual(self.compare({"current_link_speed": "16.0 GT/s"}, {"current_link_speed": "2.5 GT/s"}), [])

    def test_counter_reset_not_large_delta(self):
        e = self.compare({"aer": {"aer_dev_correctable": {"RxErr": 400}}}, {"aer": {"aer_dev_correctable": {"RxErr": 0}}})
        self.assertEqual(e[0]["kind"], "counter_epoch_changed")
        self.assertIsNone(e[0]["delta"])
        self.assertFalse(e[0]["severe"])

    def test_cleared_bridge_is_severe(self):
        e = self.compare({"bus_numbers": [193, 194, 196]}, {"bus_numbers": [0, 0, 0]})
        self.assertTrue(e[0]["severe"])

    def test_ffffffff_width_not_real_63_lanes(self):
        e = self.compare({}, {"current_link_width": "63"})
        self.assertTrue(e[0]["severe"])


if __name__ == "__main__":
    unittest.main()
