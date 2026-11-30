#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Turn saved PCIe evidence into a location and an ordered physical repair test.

Reads recorder files only. No hardware queries, resets or background process.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

VERSION = "1.1"
BDF = r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]"


def boot(value):
    return str(value or "").replace("-", "").lower()


def utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else "unknown"


def load(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def timestamp(event):
    try:
        if event.get("realtime_us"):
            return int(event["realtime_us"]) / 1e6
        return float(event.get("time", 0))
    except (TypeError, ValueError):
        return 0


def event_address(event):
    message = event.get("message", "")
    source = re.search(r"received from (" + BDF + r")", message, re.I)
    if source:
        return source[1].lower(), "explicit AER source"
    source = re.search(r"Xid \(PCI:([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2})\)", message)
    if source:
        return source[1].lower() + ".0", "GPU reporting lost access or driver error"
    if event.get("bdf") and re.fullmatch(BDF, event["bdf"]):
        return event["bdf"].lower(), "counter or device-state observation"
    source = re.search(BDF, message)
    return (source[0].lower(), "reporting device") if source else (None, "unlocated")


def classify(address, inventory, pci):
    gpus = inventory["gpus"]
    direct = {u:g for u,g in gpus.items() if address in (g['bdf'],g.get('upstream_port'))}
    if len(direct)>1:
        return {"key":"ambiguous:"+address,"kind":"unmapped","gpus":sorted(direct),"path":[],"address":address,
                "mapping_warning":"Multiple GPU UUIDs were recorded on this address/port, possibly after a swap. Use incident-time inventories; do not assign all old events to the current occupant."}
    for uuid, g in gpus.items():
        audio_sibling = pci.get(address, {}).get("class") == "0x040300" and pci.get(address, {}).get("vendor") == "0x10de" and address.rsplit('.',1)[0] == g["bdf"].rsplit('.',1)[0]
        if address in (g["bdf"], g.get("upstream_port")) or audio_sibling:
            return {"key": "gpu:" + uuid, "kind": "gpu_connection", "gpus": [uuid],
                    "path": g["path"], "gpu": g, "switch": g.get("switch", {})}
    affected = {u:g for u,g in gpus.items() if address in g["path"] or address == g.get("switch", {}).get("management_bdf")}
    management = {g.get("switch", {}).get("management_bdf") for g in affected.values()}
    management.discard(None)
    if affected:
        key = next(iter(management)) if len(management) == 1 else address
        switch = {}
        if len(management) == 1:
            down = next(iter(affected.values())).get("switch", {})
            switch = {k:down.get(k) for k in ("management_bdf", "management_path", "device")}
            for port in inventory.get("switches", {}).get(key, {}).get("ports", []):
                if port.get("type") == "USP":
                    switch.update(upstream_bridge_bdf=port.get("bdf"), upstream_physical_port=port.get("physical_port"))
        return {"key": "uplink:" + key, "kind": "switch_uplink", "gpus": sorted(affected),
                "path": [], "switch": switch,
                "address": address}
    affected_devices = {b:d for b,d in pci.items() if b == address or address in d.get("path", [])}
    nic = [b for b,d in affected_devices.items() if d.get("driver", "") in ("mlx5_core", "mlx4_core", "hfi1")]
    return {"key": "network:" + nic[0] if nic else "other:" + str(address), "kind": "network_connection" if nic else "unmapped",
            "gpus": [], "path": [], "address": address, "network_devices": nic}


def newest_sample(directory):
    # A concurrent writer may leave an incomplete final line; use the last complete JSON record.
    path = directory / "samples.jsonl"
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 4 * 1024**2))
            lines = stream.read().splitlines()
        for line in reversed(lines):
            try:
                value = json.loads(line)
                if "pci" in value:
                    return value
            except ValueError:
                continue
    except OSError:
        pass
    return {}


def saved_events(directory, identity):
    result, warnings = [], []
    files = sorted(directory.glob("events.jsonl*"))
    for path in files:
        if path.suffix == ".tmp":
            continue
        try:
            stream = path.open(errors="replace")
        except FileNotFoundError:
            warnings.append("An event-log segment rotated during this report; rerun for a fresh snapshot.")
            continue
        with stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if boot(event.get("boot")) == boot(identity["boot"]):
                    event["evidence_file"] = str(path)
                    result.append(event)
    history = load(directory / "history-imported.json", {})
    if history:
        if history.get("host_uuid") == identity["host_uuid"] and boot(history.get("boot")) == boot(identity["boot"]):
            result.extend({**e, "evidence_file": str(directory / "history-imported.json"),
                           "provenance": history.get("provenance")} for e in history.get("events", []))
        else:
            warnings.append("Imported historical events belong to another host/boot; excluded from current address attribution.")
    unique = {}
    for e in result:
        # Config-change snapshots may contain JSON arrays or objects.
        # Canonical JSON keeps deduplication deterministic for every event shape.
        key = json.dumps([timestamp(e), e.get("message"), e.get("kind"), e.get("bdf"),
                          e.get("file"), e.get("counter"), e.get("after")],
                         sort_keys=True, separators=(",", ":"))
        unique[key] = e
    return sorted(unique.values(), key=timestamp), warnings


def repair_steps(kind):
    if kind == "gpu_connection":
        return [
            "At the next planned powered-off inspection, clean/reseat this GPU-to-riser and riser-to-Switchtec connection; record exactly which contacts were touched.",
            "If errors recur under comparable load, substitute a known-good riser while keeping the same GPU and switch port. If the fault follows that riser elsewhere, its assembly is implicated.",
            "If the same connection still faults, substitute a known-good GPU on the same riser and port. A fault following the original GPU across known-good connections supports replacing that GPU assembly.",
            "If known-good GPU and riser still fault at this physical port, inspect/clean its switch-side slot. Compare another port or switch assembly; a fault staying with the port supports a Switchtec port/board repair."]
    if kind == "switch_uplink":
        return [
            "At the next planned powered-off inspection, clean/reseat the motherboard-to-Switchtec uplink connectors/slot first. Do not start by swapping each downstream GPU.",
            "Retest with the downstream GPUs/risers unchanged. If the uplink uses a replaceable connection assembly, substitute a known-good one first.",
            "Compare the switch assembly in a known-good compatible motherboard slot/path, or a known-good switch in this slot. Fault following the switch implicates its assembly; fault staying with the motherboard slot implicates that slot/path."]
    if kind == "network_connection":
        return ["This evidence concerns the network adapter/its PCIe connection. Keep it separate from the GPU repair queue; investigate that adapter's slot/connection during its own maintenance."]
    if kind == "gpu_access_unknown":
        return ["GPU access/driver event without a localized link error: review the Xid and preceding PCIe/power/maintenance sequence before choosing a part. This alone does not justify cleaning or replacing a GPU, riser or switch."]
    return ["Obtain a valid topology map and the first error sequence before choosing a component to clean or replace."]


def replacement_evidence(case, tests):
    recommendations = []
    for test in tests:
        if test.get("path_key") != case["key"]:
            continue
        required = ("single_variable", "known_good_control", "comparable_workload", "comparable_link_policy")
        complete = all(test.get(k) is True for k in required) and all(test.get(k) for k in
                    ("before_evidence", "after_evidence", "operator", "recorded_at_utc", "asset_label"))
        component = test.get("component")
        if not complete or component not in ("gpu", "riser", "switchtec", "motherboard_slot"):
            continue
        outcome = test.get("outcome")
        if outcome == "fault_followed_component" or component in ("switchtec", "motherboard_slot") and outcome == "fault_stayed_with_slot":
            recommendations.append({"component": component, "asset_label": test["asset_label"],
                "basis": "Supported by operator-recorded controlled comparison; electronics versus connector within the assembly remains unresolved.",
                "test": test})
    return recommendations


def analyse(inventory, status, events, sample=None, repair_results=None, now=None):
    now = time.time() if now is None else now
    sample = sample or {}
    pci = sample.get("pci", {}) if boot(sample.get("boot")) == boot(inventory["identity"]["boot"]) else {}
    cases = {}
    recent = []
    recovery_notices = []
    for event in sorted(events, key=timestamp):
        if boot(event.get("boot")) != boot(inventory["identity"]["boot"]):
            continue
        if event.get("kind") == "counter_epoch_changed":
            continue
        if event.get("kind") == "gpu_recovery_requested" or re.search(r"Xid \(PCI:[^)]+\):\s*154\b", event.get("message", "")):
            recovery_notices.append(event)
            continue  # A requested recovery action is not another failed component or proof a reset ran.
        if event.get("kind") == "aer_increase" and str(event.get("counter", "")).startswith("TOTAL_"):
            continue  # Detailed counters carry the same event; do not count the aggregate twice.
        if event.get("kind") == "aer_increase" and str(event.get("file", "")).startswith("aer_rootport_total_"):
            continue  # A root's forwarded total does not localize the fault to its own uplink.
        address, source_type = event_address(event)
        if not address:
            continue
        location = classify(address, inventory, pci)
        message = event.get("message", "")
        text = message + " " + str(event.get("counter", ""))
        if location["kind"] == "gpu_connection" and (re.search(r"Xid|GPU.*lost|fallen off", message, re.I)
                or event.get("kind") in ("gpu_recovery_requested", "device_disappeared", "gpu_missing_from_nvml")):
            location = {**location, "kind": "gpu_access_unknown", "key": "access:" + location["gpus"][0]}
        # A downstream receiver fault can cause DPC at the root and loss of its sibling GPU.
        # Preserve the initiating link rather than declaring the root and every GPU defective.
        collateral = bool(re.search(r"DPC:|Xid.*79|GPU.*lost|fallen off|device recovery failed|can't recover|no error_detected callback", message, re.I))
        if collateral:
            for previous_time, previous in reversed(recent):
                if 0 <= timestamp(event) - previous_time <= 30 and set(location["gpus"]).intersection(previous["gpus"]):
                    location = previous.copy()
                    break
                if 0 <= timestamp(event) - previous_time <= 30 and previous.get("switch") and location.get("switch"):
                    if previous["switch"].get("management_bdf") == location["switch"].get("management_bdf"):
                        location = previous.copy()
                        break
        if not collateral and location["kind"] == "gpu_connection":
            recent.append((timestamp(event), location.copy()))
            recent = recent[-100:]
        key = location["key"]
        if key not in cases:
            cases[key] = {**location, "first_at": timestamp(event), "last_at": timestamp(event),
                          "observations": 0, "error_types": set(), "evidence": [], "severity": "corrected",
                          "reporting_addresses": set(), "collateral_addresses": set()}
        case = cases[key]
        case["observations"] += 1
        case["last_at"] = max(case["last_at"], timestamp(event))
        case["reporting_addresses"].add(address)
        if collateral:
            case["collateral_addresses"].add(address)
        for pattern, label in ((r"RxErr", "receiver error"), (r"BadTLP", "bad TLP"), (r"BadDLLP", "bad DLLP"),
                               (r"Timeout", "replay timeout"), (r"DPC:", "containment"),
                               (r"Xid.*79|fallen off|GPU.*lost", "GPU access lost"), (r"no error_detected callback|device recovery failed", "automatic recovery failed")):
            if re.search(pattern, text, re.I):
                case["error_types"].add(label)
        if event.get("severe") or re.search(r"DPC:|Xid|Uncorrect|fallen off|device recovery failed", message, re.I):
            case["severity"] = "loss_or_uncorrected_history"
        # Retain first evidence plus the latest, not every repeated console line.
        evidence = {"at": timestamp(event), "source_type": source_type, "address": address,
                    "message": message or json.dumps({k:event.get(k) for k in ('kind','file','counter','before','after','delta')}),
                    "file": event.get("evidence_file")}
        if len(case["evidence"]) < 6:
            case["evidence"].append(evidence)
        case["latest_evidence"] = evidence
    for case in cases.values():
        physical = set(case["error_types"]).intersection({"receiver error", "bad TLP", "bad DLLP", "replay timeout"})
        if case["kind"] in ("gpu_connection", "switch_uplink") and not physical:
            case["kind"] = "unmapped"
        case["location_confidence"] = "identified connection" if case["kind"] != "unmapped" else "insufficient mapping"
        if case["kind"] == "gpu_access_unknown":
            case["location_confidence"] = "affected GPU identified; failed connection/part not localized"
        case["part_diagnosis"] = "Unresolved: no component is condemned by these telemetry events alone."
        case["first_action"] = repair_steps(case["kind"])[0]
        case["ordered_tests"] = repair_steps(case["kind"])
        case["replacement_supported"] = replacement_evidence(case, (repair_results or {}).get("tests", []))
        if case["replacement_supported"]:
            case["part_diagnosis"] = "Replacement supported by the recorded controlled comparison; review its evidence before ordering parts."
        case["priority"] = "next maintenance: previous loss" if case["severity"] == "loss_or_uncorrected_history" else "watch / scheduled connection check"
        if case["kind"] == "network_connection":
            case["priority"] = "separate network maintenance"
        for field in ("error_types", "reporting_addresses", "collateral_addresses"):
            case[field] = sorted(case[field])
        case["physical_labels"] = [label for label in inventory.get("labels", {}).get("connections", [])
            if label.get("gpu_uuid_at_inspection") in case["gpus"] and label.get("switch_management_path") == case.get("switch", {}).get("management_path")]
    same_boot = boot(status.get("boot")) == boot(inventory["identity"]["boot"])
    fresh = same_boot and 0 <= now - status.get("updated_at", 0) < 120
    current_missing = status.get("known_missing_gpu_uuids") if fresh else None
    actions = {u:g.get("recovery_action") for u,g in inventory["gpus"].items()
               if g.get("recovery_action") not in (None, "None", "N/A", "[N/A]", "Not Supported", "[Not Supported]")}
    if fresh:
        for case in cases.values():
            if set(case['gpus']).intersection(set(current_missing or [])|set(actions)):
                case['priority']='current GPU fault: investigate first'
    return {"report_version": VERSION, "generated_at": now, "identity": inventory["identity"],
            "telemetry": {"fresh": fresh, "last_sample_at": status.get("last_sample_at"),
                          "visible_gpus": status.get("visible_gpus") if fresh else None,
                          "nvml_query_rc": status.get("last_gpu_query_rc"),
                          "current_missing_known_gpu_uuids": current_missing,
                          "recovery_actions": actions if fresh else None,
                          "journal_queue_drops": status.get("journal_queue_drops")},
            "cases": sorted(cases.values(), key=lambda c:(c["kind"]=="network_connection",c["severity"]!="loss_or_uncorrected_history",-c["last_at"])),
            "driver_recovery_notices": recovery_notices[-50:],
            "limits": ["Connection confidence is separate from part diagnosis. No probability percentages are inferred from error counts.",
                       "Observations are log/counter records, not a deduplicated count of physical failures; logs have bounded retention.",
                       "Normal idle speed changes and stable narrow links alone do not justify replacement.",
                       "Cleaning/reseating and a power cycle change multiple conditions; a temporary recovery alone does not prove dirty contacts.",
                       "Check recorded maintenance against event timestamps before treating a reset, removal or driver event as a spontaneous failure.",
                       "Physical work requires a planned shutdown and removal of chassis/external GPU power. Record one change at a time and retest with comparable workload and link policy.",
                       "Unmonitored external power and clock problems remain possible; shared losses alone do not prove a bad switch."]}


def render(report):
    t = report["telemetry"]
    lines = ["PCIe REPAIR TRIAGE", report["identity"]["hostname"] + " | " + report["identity"]["host_uuid"],
             "Generated: " + utc(report["generated_at"]),
             f"Telemetry: {'fresh' if t['fresh'] else 'STALE / UNKNOWN'} | visible GPUs: {t['visible_gpus']} | NVML rc: {t['nvml_query_rc']}"]
    if t["current_missing_known_gpu_uuids"] or t["recovery_actions"]:
        lines += ["CURRENT GPU FAULT: " + json.dumps({"missing":t["current_missing_known_gpu_uuids"],"recovery":t["recovery_actions"]})]
    if report.get("driver_recovery_notices"):
        lines.append(f"HISTORY: {len(report['driver_recovery_notices'])} retained driver recovery-action notices; these are not additional failed parts or proof a reset executed.")
    if not report["cases"]:
        lines += ["No attributable fault retained in this report window. This does not certify every GPU or connector healthy."]
    for case in report["cases"]:
        lines += ["", "[" + case["priority"] + "] " + case["key"]]
        if case["kind"] == "gpu_connection":
            g,s = case["gpu"],case["switch"]
            lines += [f"LOCATE: GPU {g['bdf']} ({g['uuid']}) -> riser/connection -> {s.get('device','unknown switch')} physical port {s.get('physical_port','unknown')}",
                      f"        Bridge {g.get('upstream_port')} | switch management {s.get('management_bdf')}"]
        elif case["kind"] == "switch_uplink":
            s=case["switch"]
            lines += [f"LOCATE: motherboard <-> {s.get('device','Switchtec')} uplink; switch management {s.get('management_bdf','unknown')}",
                      "        Reporting addresses: " + ", ".join(case["reporting_addresses"])]
        else:
            lines += ["LOCATE: " + case["kind"] + " at " + str(case.get("address"))]
        if case.get('mapping_warning'):
            lines.append('MAPPING: '+case['mapping_warning'])
        lines += ["EVIDENCE: " + ", ".join(case["error_types"] or ["PCIe observation"]),
                  f"          First {utc(case['first_at'])}; last {utc(case['last_at'])}",
                  "LOCATION: " + case["location_confidence"], "PART: " + case["part_diagnosis"],
                  "FIRST ACTION: " + case["first_action"]]
        for i, step in enumerate(case["ordered_tests"][1:], 2):
            lines.append(f"TEST {i}: {step}")
        if not case["physical_labels"]:
            lines.append("PHYSICAL LABELS: not recorded; use the mapped addresses/physical port, then label the assembly and slot during inspection.")
        else:
            lines.append("PHYSICAL LABELS (operator supplied): " + json.dumps(case["physical_labels"]))
        for finding in case["replacement_supported"]:
            lines.append("SUPPORTED REPLACEMENT: " + finding["component"] + " / " + finding["asset_label"])
        if case["collateral_addresses"]:
            lines.append("COLLATERAL/RECOVERY REPORTERS: " + ", ".join(case["collateral_addresses"]) + "; these do not establish additional defective parts.")
    lines += ["", *report["limits"]]
    return "\n".join(lines) + "\n"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory",type=Path,default=Path('/var/lib/lab-pcie-watch'))
    parser.add_argument("--json",action='store_true')
    args=parser.parse_args()
    inventory=load(args.directory/'inventory.json')
    if not inventory:
        parser.error('No saved inventory; no component attribution is possible')
    events,warnings=saved_events(args.directory,inventory['identity'])
    result=analyse(inventory,load(args.directory/'status.json',{}),events,newest_sample(args.directory),load(args.directory/'repair-results.json',{}))
    result['limits'].extend(warnings)
    print(json.dumps(result,indent=2) if args.json else render(result),end='\n' if args.json else '')


if __name__=='__main__':
    main()
