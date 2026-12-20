#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Regression tests for evidence attribution, epochs and missing-device retention."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock
import queue
import threading

spec = importlib.util.spec_from_file_location("watch", Path(__file__).with_name("lab-pcie-watch.py"))
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


class JournalTests(unittest.TestCase):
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
