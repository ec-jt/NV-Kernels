#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Read-only PCI/GPU boot diagnostics. Never resets, binds or writes PCI config."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

BDF = re.compile(r"\b[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]\b")
PATTERNS = {
    "unknown_kernel_option": r"Unknown kernel command line parameters",
    "resource_allocation": r"(?:BAR \d+|bridge window).*?(?:no space|failed to assign|can't assign)|BAR.*(?:invalid|unassigned)",
    "gpu_driver_fault": r"NVRM:.*(?:Xid|fallen off|RmInitAdapter failed|GPU.*lost)|GPU has fallen off",
    "pcie_error": r"AER:.*(?:error|received)|PCIe Bus Error|DPC:.*(?:containment event|ERR_FATAL|recovery.*fail|reset.*fail)|\b(?:BadTLP|BadDLLP|ReplayTimerTimeout|ReplayNumRollover|RxErr)\b",
    "link_loss": r"Link Down|Card not present|link down|link training.*(?:fail|timeout)|retrain.*(?:fail|timeout)",
    "kernel_fault": r"\bBUG:|\bOops:|\bWARNING: CPU:|\bUBSAN:|Kernel panic|watchdog:.*lockup|blocked for more than",
    "storage_fault": r"I/O error|Buffer I/O|nvme.*(?:timeout|reset.*fail|Device not ready)|EXT4-fs error|XFS.*(?:Corruption|error)",
    "iommu_fault": r"IO_PAGE_FAULT|DMAR:.*fault|AMD-Vi:.*(?:fault|timeout)",
    "gen3_policy": r"LAB\|GPU-GEN3",
    "gen3_policy_failure": r"LAB\|GPU-GEN3.*(?:invalid|disabled|unmatched|refused|failed|unavailable|rc=-\d)",
    "switchtec_gen3_policy": r"LAB\|SWITCHTEC-GEN3",
    "switchtec_gen3_policy_failure": r"LAB\|SWITCHTEC-GEN3.*(?:invalid|disabled|unmatched|refused|failed|unavailable|deferred|rc=-\d)",
    "gpu_isolation_policy": r"LAB\|GPU-ISOLATE",
    "gpu_isolation_failure": r"LAB\|GPU-ISOLATE.*(?:invalid|unmatched|refused|failed|rc=-\d)",
    "nvme_gen3_helper": r"LAB_NVME_GEN3:",
    "nvme_gen3_helper_failure": r"LAB_NVME_GEN3:.*(?:ERROR|failed)",
    "allocation_policy": r"LAB\|(?:NP-FLOOR|MEM-FLOOR)",
}


def records(text, boot_seconds=180):
    """Keep journal boot identity/time; plain text has unknown boot phase."""
    for line in text.splitlines():
        if not line.strip():
            continue
        entry = {"message": line, "phase": "unknown", "boot_id": None}
        try:
            value = json.loads(line)
        except (ValueError, TypeError):
            value = None
        if isinstance(value, dict) and isinstance(value.get("MESSAGE"), str):
            entry["message"] = value["MESSAGE"]
            entry["syslog_identifier"] = value.get("SYSLOG_IDENTIFIER")
            # journald separates this /dev/kmsg helper's prefix from MESSAGE.
            # Restore it for classification while preserving the raw message.
            if entry["syslog_identifier"] == "LAB_NVME_GEN3" and not entry["message"].startswith("LAB_NVME_GEN3:"):
                entry["journal_message"] = entry["message"]
                entry["message"] = "LAB_NVME_GEN3: " + entry["message"]
            entry["boot_id"] = value.get("_BOOT_ID")
            entry["realtime_us"] = value.get("__REALTIME_TIMESTAMP")
            try:
                seconds = int(value["__MONOTONIC_TIMESTAMP"]) / 1e6
                entry["seconds_since_boot"] = seconds
                entry["phase"] = "boot" if seconds <= boot_seconds else "runtime"
            except (KeyError, ValueError, TypeError):
                pass
        entry["bdfs"] = sorted(set(b.lower() for b in BDF.findall(entry["message"])))
        yield entry


def pci_findings(pci, expected_gpus=None, expected_switches=None):
    findings, gpus, switches = [], [], []
    for bdf, dev in sorted(pci.items()):
        try:
            vendor = int(dev.get("vendor", "0"), 16)
            device = int(dev.get("device", "0"), 16)
            cls = int(dev.get("class", "0"), 16)
        except (ValueError, TypeError):
            findings.append({"kind": "unreadable_pci_identity", "bdf": bdf})
            continue
        gpu = vendor == 0x10de and cls >> 16 == 3
        switch = vendor == 0x11f8 and device == 0x4052 and cls >> 16 == 5
        if gpu:
            gpus.append(bdf)
            if not dev.get("driver"):
                findings.append({"kind": "gpu_unbound", "bdf": bdf})
        if switch:
            switches.append(bdf)
        if gpu or switch:
            try:
                start, end, flags = (int(v, 16) for v in dev["resource"].splitlines()[0].split())
                if start == 0 or end < start or not flags & 0x200 or flags & 0x30000000:
                    findings.append({"kind": "bar0_unassigned", "bdf": bdf})
            except (KeyError, IndexError, ValueError, AttributeError):
                findings.append({"kind": "bar0_unknown", "bdf": bdf})
        if gpu:
            try:
                width = int(dev["current_link_width"])
                maximum = int(dev.get("max_link_width", width))
                if width == 0 or width < maximum:
                    findings.append({"kind": "gpu_link_width", "bdf": bdf,
                                     "width": width, "maximum": maximum})
            except (KeyError, ValueError, TypeError):
                findings.append({"kind": "gpu_link_width_unknown", "bdf": bdf})
    for name, found, expected in (("gpu", gpus, expected_gpus),
                                  ("switch_management", switches, expected_switches)):
        if expected is not None and len(found) != expected:
            findings.append({"kind": name + "_count_mismatch", "observed": len(found),
                             "expected": expected})
    return {"gpu_bdfs": gpus, "switch_management_bdfs": switches, "findings": findings}


def report(text, snapshot=None, expected_gpus=None, expected_switches=None, boot_seconds=180):
    events = list(records(text, boot_seconds))
    groups = {}
    for name, pattern in PATTERNS.items():
        matches = [entry for entry in events if re.search(pattern, entry["message"], re.I)]
        if matches:
            groups[name] = {"count": len(matches), "phases": dict(Counter(e["phase"] for e in matches)),
                            "bdfs": sorted({b for e in matches for b in e["bdfs"]}),
                            "first": matches[0], "last": matches[-1], "events": matches}
    boot_ids = sorted({e["boot_id"] for e in events if e["boot_id"]})
    result = {"schema": 1, "log_lines": len(events), "boot_ids": boot_ids,
              "boot_window_seconds": boot_seconds, "categories": groups,
              "notes": ["Log events are historical evidence, not proof a fault remains active.",
                        "Kernel-unrecognized parameters may be consumed by initramfs/userspace; check helper evidence before calling them unused.",
                        "The early-boot time window is a reporting heuristic, not a boot-complete signal.",
                        "AER/DPC identifies reporting or containment ports; it does not prove a failed PSU or component.",
                        "Current PCI state is a separate observation; it does not establish when a GPU disappeared."]}
    if snapshot and "pci" in snapshot:
        result["snapshot"] = {"time": snapshot.get("time"), "boot": snapshot.get("boot"),
                              "kernel": snapshot.get("kernel"),
                              **pci_findings(snapshot["pci"], expected_gpus, expected_switches)}
        normalize = lambda value: str(value).replace("-", "").lower()
        if boot_ids and {normalize(b) for b in boot_ids} != {normalize(snapshot.get("boot"))}:
            result["notes"].append("WARNING: snapshot and log boot identities differ; do not correlate them as one boot.")
    else:
        result["notes"].append("No PCI snapshot supplied; current device/resource health is unknown.")
    if not events:
        result["notes"].append("WARNING: empty kernel log; no clean-boot conclusion is possible.")
    return result


def collect(boot):
    command = ["journalctl", "-k", "-b", boot, "--no-pager", "-o", "json"]
    proc = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if proc.returncode or not proc.stdout.strip():
        raise RuntimeError("Cannot read the kernel journal: " + proc.stderr.strip())
    snapshot = None
    if boot == "0":
        snapshot = {"boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    "kernel": Path("/proc/sys/kernel/osrelease").read_text().strip(), "pci": {}}
        for path in Path("/sys/bus/pci/devices").iterdir():
            dev = {}
            for key in ("vendor", "device", "class", "resource", "current_link_width",
                        "current_link_speed", "max_link_width", "max_link_speed"):
                try:
                    dev[key] = (path / key).read_text().strip()
                except OSError:
                    dev[key] = None
            dev["driver"] = (path / "driver").resolve().name if (path / "driver").exists() else None
            snapshot["pci"][path.name] = dev
    return proc.stdout, snapshot


def render(result):
    lines = ["PCI/GPU boot diagnostic report", "Log lines: " + str(result["log_lines"])]
    for name, group in result["categories"].items():
        lines += ["", f"{name}: {group['count']} matching lines; phases={group['phases']}",
                  "  First: " + group["first"]["message"], "  Last:  " + group["last"]["message"]]
    if "snapshot" in result:
        state = result["snapshot"]
        lines += ["", f"Snapshot: {len(state['gpu_bdfs'])} GPU functions; "
                  f"{len(state['switch_management_bdfs'])} switch management functions"]
        lines.extend("  " + json.dumps(item, sort_keys=True) for item in state["findings"])
    lines += ["", *result["notes"]]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, help="Saved journal JSONL or plain kernel log")
    parser.add_argument("--snapshot", type=Path, help="Maintenance JSON with pci and optional kernel_log.out")
    parser.add_argument("--boot", default="0", help="Live journal boot selector, e.g. 0 or -1")
    parser.add_argument("--boot-seconds", type=int, default=180)
    parser.add_argument("--expected-gpus", type=int)
    parser.add_argument("--expected-switches", type=int)
    parser.add_argument("--json", action="store_true", help="Emit full event details as JSON")
    parser.add_argument("--output-dir", type=Path, help="Also save timestamped JSON and text reports")
    args = parser.parse_args()
    if args.boot_seconds < 0 or any(v is not None and v < 0 for v in (args.expected_gpus, args.expected_switches)):
        parser.error("counts and boot window must be nonnegative")
    try:
        snapshot = json.loads(args.snapshot.read_text()) if args.snapshot else None
        if args.journal:
            text = args.journal.read_text()
        elif snapshot is not None:
            log = snapshot.get("kernel_log", {})
            if log.get("rc") != 0 or not log.get("out", "").strip():
                raise ValueError("Snapshot has no successful kernel log; supply --journal")
            text = log["out"]
        else:
            text, snapshot = collect(args.boot)
        result = report(text, snapshot, args.expected_gpus, args.expected_switches, args.boot_seconds)
        if args.output_dir:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            for suffix, content in (("json", json.dumps(result, indent=2) + "\n"),
                                    ("txt", render(result))):
                path = args.output_dir / ("boot-report-" + stamp + "." + suffix)
                with path.open("x") as stream:
                    stream.write(content)
        print(json.dumps(result, indent=2) if args.json else render(result), end="\n" if args.json else "")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
