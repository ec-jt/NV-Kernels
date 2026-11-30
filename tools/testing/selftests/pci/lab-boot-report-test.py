#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Synthetic logs exercise classification, missing data and boot boundaries."""
import json
from pathlib import Path
import runpy
import unittest

REPORT = runpy.run_path(str(Path(__file__).with_name("lab-boot-report.py")))


class ReportTest(unittest.TestCase):
    def test_reset_ubsan_is_a_kernel_fault(self):
        report = REPORT["report"]("UBSAN: array-index-out-of-bounds in drivers/pci/iov.c:948:51\n"
                                 "UBSAN: shift-out-of-bounds in include/linux/log2.h:57:13")
        self.assertEqual(report["categories"]["kernel_fault"]["count"], 2)

    def test_incident(self):
        messages = [
            'Unknown kernel command line parameters "lab_nvme_gen3=1"',
            "pci 0000:40:01.1: bridge window [mem size 0x06000000]: no space",
            "pcieport 0000:c2:00.0: PCIe Bus Error: severity=Correctable",
            "pcieport 0000:c0:01.1: DPC: containment event, ERR_FATAL",
            "NVRM: Xid (PCI:0000:c3:00): 79, GPU has fallen off the bus.",
        ]
        log = "\n".join(json.dumps({"MESSAGE": m, "_BOOT_ID": "a", "__MONOTONIC_TIMESTAMP":
                                  str((i * 100 + 1) * 1000000)}) for i, m in enumerate(messages))
        report = REPORT["report"](log)
        self.assertEqual(report["categories"]["unknown_kernel_option"]["count"], 1)
        self.assertEqual(report["categories"]["pcie_error"]["count"], 2)
        self.assertEqual(report["categories"]["gpu_driver_fault"]["phases"], {"runtime": 1})
        self.assertNotIn("snapshot", report)

    def test_snapshot_is_separate(self):
        dev = {"vendor": "0x10de", "device": "0x2c05", "class": "0x030000",
               "driver": None, "resource": "0x0 0x0 0x0", "current_link_width": "8", "max_link_width": "16"}
        snapshot = {"boot": "b", "pci": {"0000:43:00.0": dev}}
        report = REPORT["report"](json.dumps({"MESSAGE": "boot", "_BOOT_ID": "a"}), snapshot, 8, 4)
        kinds = {f["kind"] for f in report["snapshot"]["findings"]}
        self.assertEqual(kinds, {"gpu_unbound", "bar0_unassigned", "gpu_link_width",
                                 "gpu_count_mismatch", "switch_management_count_mismatch"})
        self.assertTrue(any("identities differ" in n for n in report["notes"]))

    def test_plain_log_and_empty_log(self):
        report = REPORT["report"]("LAB|GPU-GEN3 unmatched port 0000:c2:01.0")
        self.assertEqual(report["categories"]["gen3_policy"]["phases"], {"unknown": 1})
        self.assertEqual(report["categories"]["gen3_policy_failure"]["count"], 1)
        self.assertTrue(any("empty kernel log" in n for n in REPORT["report"]("")["notes"]))

    def test_uplink_and_isolation_reports_are_distinct(self):
        report = REPORT["report"]("pci 0000:c1:00.0: LAB|SWITCHTEC-GEN3 root=0000:c0:01.1 matched; retrained=1 rc=0\n"
                                 "pci 0000:c1:00.0: LAB|SWITCHTEC-GEN3 root=0000:c0:01.1 cap set; runtime retrain deferred\n"
                                 "pci 0000:c2:00.0: LAB|GPU-ISOLATE policy matched; disable rc=0")
        self.assertEqual(report["categories"]["switchtec_gen3_policy"]["count"], 2)
        self.assertEqual(report["categories"]["switchtec_gen3_policy_failure"]["count"], 1)
        self.assertEqual(report["categories"]["gpu_isolation_policy"]["count"], 1)
        self.assertNotIn("gpu_isolation_failure", report["categories"])

    def test_capabilities_not_errors(self):
        report = REPORT["report"]("pcieport: AER: enabled\npcieport: DPC: enabled with IRQ 44\n"
                                 "pcieport: DPC: error containment capabilities: Int Msg #0, RPExt+")
        self.assertFalse(report["categories"])

    def test_userspace_parameter_is_not_proof_of_no_effect(self):
        report = REPORT["report"]('Unknown kernel command line parameters "lab_nvme_gen3=1"\n'
                                 'LAB_NVME_GEN3: 0000:45:00.0 parent=0000:40:01.1 capped Gen3 negotiated Gen3 x4\n'
                                 'LAB_NVME_GEN3: complete')
        self.assertEqual(report["categories"]["unknown_kernel_option"]["count"], 1)
        self.assertEqual(report["categories"]["nvme_gen3_helper"]["count"], 2)
        self.assertNotIn("nvme_gen3_helper_failure", report["categories"])
        self.assertTrue(any("initramfs/userspace" in n for n in report["notes"]))

    def test_journal_separates_helper_identifier(self):
        message = "0000:45:00.0 ERROR training failed; restored previous target=4"
        report = REPORT["report"](json.dumps({"MESSAGE": message,
            "SYSLOG_IDENTIFIER": "LAB_NVME_GEN3", "_BOOT_ID": "a",
            "__MONOTONIC_TIMESTAMP": "19889328"}))
        self.assertEqual(report["categories"]["nvme_gen3_helper"]["count"], 1)
        event = report["categories"]["nvme_gen3_helper_failure"]["first"]
        self.assertEqual(event["journal_message"], message)
        self.assertEqual(event["bdfs"], ["0000:45:00.0"])
        self.assertEqual(event["phase"], "boot")

    def test_bar_size_is_not_an_assigned_address(self):
        dev = {"vendor": "0x11f8", "device": "0x4052", "class": "0x058000"}
        for resource in ("0 3fffff 200", "10000000 103fffff 20000200", "10000000 103fffff 10000200"):
            with self.subTest(resource=resource):
                result = REPORT["pci_findings"]({"0000:41:00.1": {**dev, "resource": resource}})
                self.assertEqual(result["findings"], [{"kind": "bar0_unassigned", "bdf": "0000:41:00.1"}])


if __name__ == "__main__":
    unittest.main()
