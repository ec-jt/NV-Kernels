#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Bounded PCIe fault evidence recorder. Does not reset devices or alter links."""
import argparse
from collections import deque
import csv
from datetime import datetime, timezone
import fcntl
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time

VERSION = "1.5"
BDF = re.compile(r"\b[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]\b")
FAULT = re.compile(r"NVRM:.*(?:Xid|fallen|RmInitAdapter|GPU.*lost|LAB_REBOOT)|LAB_REBOOT|LAB\|GPU-REV RxErr|PCIe Bus Error|"
                   r"AER:.*(?:error|fail|received|recover)|DPC:.*(?:containment|fail)|"
                   r"pciehp.*(?:Link Down|Card not present)|"
                   r"\b(?:RxErr|BadTLP|BadDLLP|ReplayTimerTimeout|ReplayNumRollover)\b", re.I)
SEVERE = re.compile(r"LAB_REBOOT required=1|Xid|fallen|GPU.*lost|Uncorrect|Fatal|containment|Link Down|Card not present", re.I)
ROOT = Path("/sys/bus/pci/devices")
NOTE = ("Reporting/containment ports locate a fault domain, not a proven defective component. "
        "GPU UUID follows the GPU; BDFs and switchtec numbers are boot-specific. "
        "Unlabelled risers/connectors cannot be identified individually in software. "
        "Idle link-speed changes are not faults. Counter decreases start a new observation epoch. "
        "A chassis BMC cannot exclude an unmonitored external GPU power dip.")


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def atomic(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":")) + "\n")
    tmp.replace(path)


def command(args, timeout=10, limit=128 * 1024):
    # Temporary files bound Python memory even when a faulty tool floods output.
    import tempfile
    started = time.time()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            p = subprocess.Popen(args, stdout=out, stderr=err, env={**os.environ, "LC_ALL": "C"})
        except OSError as exc:
            return {"rc": 127, "error": str(exc), "started": started}
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # Do not keep spawning commands behind an unkillable driver call.
                raise RuntimeError("Unkillable diagnostic process: " + args[0])
            rc = 124
        sizes = [f.tell() for f in (out, err)]
        for f in (out, err):
            f.seek(0)
        return {"rc": rc, "out": out.read(limit).decode(errors="replace"),
                "err": err.read(limit).decode(errors="replace"), "started": started,
                "finished": time.time(), "truncated": any(n > limit for n in sizes)}


def counters(text):
    result = {}
    for line in (text or "").splitlines():
        fields = line.rsplit(None, 1)
        if len(fields) == 2 and fields[1].isdigit():
            result[fields[0]] = int(fields[1])
        elif len(fields) == 1 and fields[0].isdigit():
            result["total"] = int(fields[0])
    return result


def pci_snapshot():
    result = {}
    for p in sorted(ROOT.iterdir()):
        cls = read(p / "class")
        # All PCI devices allow NIC/NVMe/root-port faults to be distinguished from GPU faults.
        d = {k: read(p / k) for k in ("vendor", "device", "class", "physical_slot",
              "current_link_speed", "current_link_width", "max_link_speed", "max_link_width")}
        d["path"] = [v for v in p.resolve().parts if BDF.fullmatch(v)]
        d["driver"] = (p / "driver").resolve().name if (p / "driver").exists() else None
        d["aer"] = {f.name: counters(read(f)) for f in p.glob("aer_*") if f.is_file()}
        if cls == "0x060400":
            try:
                with (p / "config").open("rb") as stream:
                    data = stream.read(64)
                d["config64"] = data.hex()
                d["bus_numbers"] = list(data[0x18:0x1b]) if len(data) >= 0x1b else None
            except OSError as exc:
                d["config_error"] = str(exc)
        result[p.name] = d
    return {"time": time.time(), "monotonic": time.monotonic(), "pci": result}


def parse_gpu(text):
    fields = ("uuid", "bdf", "name", "serial", "temperature_c", "power_w", "utilization_percent", "recovery_action")
    rows = {}
    for row in csv.reader(io.StringIO(text), skipinitialspace=True):
        if len(row) != len(fields) or not row[0].strip().startswith("GPU-"):
            continue
        d = dict(zip(fields, (v.strip() for v in row)))
        d["bdf"] = d["bdf"][-12:].lower()
        if BDF.fullmatch(d["bdf"]):
            rows[d["uuid"]] = d
    return rows


def gpu_snapshot():
    r = command(["nvidia-smi", "--query-gpu=uuid,pci.bus_id,name,serial,temperature.gpu,power.draw,utilization.gpu,gpu_recovery_action",
                 "--format=csv,noheader,nounits"], timeout=12)
    r["gpus"] = parse_gpu(r.get("out", "")) if r["rc"] == 0 else {}
    return r


def parse_switch(text):
    ports, current = [], None
    partition = None
    for line in text.splitlines():
        match = re.search(r"Partition (\d+):", line)
        if match:
            partition = int(match[1])
        match = re.search(r"Logical Port ID (\d+) \((USP|DSP)\)", line)
        if match:
            current = {"logical_port": int(match[1]), "type": match[2], "partition": partition}
            ports.append(current)
        elif current is not None and ":" in line:
            key, value = line.strip().split(":", 1)
            current[key.strip()] = value.strip()
    for port in ports:
        match = re.match(r"(\d+) \(Stack (\d+), Port (\d+)\)", port.get("Phys Port ID", ""))
        if match:
            port.update(physical_port=int(match[1]), stack=int(match[2]), stack_port=int(match[3]))
        port["bdf"] = port.get("Bus-Dev-Func", "").lower()
    return ports


def switches():
    result = {}
    for p in sorted(Path("/sys/class/switchtec").glob("switchtec*")):
        bdf = (p / "device").resolve().name
        # Explicitly no --reset; no LTSSM-log read (that command freezes the Gen4 log).
        status = command(["switchtec", "status", "--verbose", "/dev/" + p.name], timeout=8)
        result[bdf] = {"device": p.name, "management_bdf": bdf,
                       "path": str((p / "device").resolve()), "status": status,
                       "ports": parse_switch(status.get("out", "")) if status["rc"] == 0 else []}
    return result


def mapping(gpus, pci, switch_state, previous=None):
    # Preserve previously observed GPU paths when a device disappears or the mailbox fails.
    result = dict(previous or {})
    for uuid, gpu in gpus.items():
        bdf = gpu["bdf"]
        chain = pci.get(bdf, {}).get("path", [])
        if not chain:
            continue
        d = {**gpu, "path": chain, "upstream_port": chain[-2] if len(chain) > 1 else None,
             "physical_slot": pci.get(bdf, {}).get("physical_slot"), "observed_at": time.time()}
        old = result.get(uuid, {})
        if old.get("path") == chain and old.get("switch"):
            d["switch"] = old["switch"]
        for mgmt, switch in switch_state.items():
            for port in switch["ports"]:
                if port["bdf"] == d["upstream_port"]:
                    d["switch"] = {"management_bdf": mgmt, "device": switch["device"],
                                   "management_path": switch["path"], **port}
        result[uuid] = d
    return result


def differences(before, after):
    events = []
    for bdf, old in before.get("pci", {}).items():
        new = after["pci"].get(bdf)
        if not new:
            events.append({"kind": "device_disappeared", "bdf": bdf, "severe": True})
            continue
        if old.get("bus_numbers") and new.get("bus_numbers") and old["bus_numbers"] != new["bus_numbers"]:
            events.append({"kind": "bridge_bus_numbers_changed", "bdf": bdf,
                           "before": old["bus_numbers"], "after": new["bus_numbers"], "severe": True})
        try:
            ow, nw = int(old["current_link_width"]), int(new["current_link_width"])
            if ow != nw:
                events.append({"kind": "link_width_changed", "bdf": bdf, "before": ow, "after": nw,
                               "severe": nw == 0 or nw > 32})
        except (TypeError, ValueError):
            pass
        for filename, values in new["aer"].items():
            for counter, count in values.items():
                previous = old["aer"].get(filename, {}).get(counter)
                if previous is None or count == previous:
                    continue
                events.append({"kind": "counter_epoch_changed" if count < previous else "aer_increase",
                               "bdf": bdf, "file": filename, "counter": counter,
                               "before": previous, "after": count,
                               "delta": count - previous if count >= previous else None,
                               "severe": count > previous and ("fatal" in filename or "nonfatal" in filename)})
    return events


def related(events, inventory):
    bdfs = set()
    sequence = []
    explicit_sources = []
    for event in events:
        event_bdfs = set(b.lower() for b in BDF.findall(event.get("message", "")))
        if event.get("bdf"):
            event_bdfs.add(event["bdf"])
        for b in re.findall(r"Xid \(PCI:([0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2})\)", event.get("message", "")):
            event_bdfs.add(b.lower() + ".0")
        bdfs.update(event_bdfs)
        # A root reporting "received from" is distinct from the named source port.
        source = re.search(r"received from (" + BDF.pattern.replace(r"\b", "") + r")", event.get("message", ""), re.I)
        if source:
            address = source[1].lower()
            explicit_sources.append({"bdf": address, "event": event,
                "gpu_uuids_on_reported_path": sorted(uuid for uuid, gpu in inventory.items() if address in gpu["path"])})
        if event_bdfs:
            sequence.append({"event": event, "reporting_bdfs": sorted(event_bdfs),
                             "gpu_uuids_on_reported_paths": sorted(uuid for uuid, gpu in inventory.items()
                                                                  if event_bdfs.intersection(gpu["path"]))})
    return {"reporting_bdfs": sorted(bdfs), "potentially_affected_gpus": {
        uuid: gpu for uuid, gpu in inventory.items() if bdfs.intersection(gpu["path"])},
        "earliest_observed_report": sequence[0] if sequence else None,
        "first_explicit_error_source": explicit_sources[0] if explicit_sources else None,
        "event_sequence": sequence[:100],
        "interpretation": "Includes collateral GPUs under a reporting root/bridge; earliest reporter is not proof of the failed component."}


def cached_fault_state(paths):
    """Sample kernel-maintained state without probing BARs or switch mailboxes.
    Busy or absent telemetry stays unknown. This is never reset authority."""
    result = {"time": time.time(), "loss_domains": read("/sys/module/nvidia/parameters/lab_loss_domains"),
              "aer": {}}
    for b in sorted(paths)[:32]:
        if BDF.fullmatch(b):
            result["aer"][b] = {name: counters(read(ROOT / b / name)) or None
                                for name in ("aer_dev_fatal", "aer_dev_nonfatal",
                                             "aer_dev_correctable", "aer_rootport_total_err_fatal")}
    result["finished"] = time.time()
    return result


def pair_followup(events, history, inventory, boot, now):
    """Evidence only. A first Xid can consume the normal severe cooldown
    before the slow NVML sample has recorded the loss of both siblings."""
    lost = [v for v in events if v.get("kind") == "gpu_missing_from_nvml"]
    if len(lost) != 2:
        return False
    targets, paths = set(), []
    for event in lost:
        row = inventory.get(event.get("uuid"), {})
        path = row.get("path", [])
        if (len(path) < 4 or path[-1] != event.get("bdf") or event.get("boot") != boot
                or not now - 5 <= event.get("time", 0) <= now):
            return False
        targets.add(path[-1])
        paths.append(path)
    if len(targets) != 2 or paths[0][:-2] != paths[1][:-2] or paths[0][-2] == paths[1][-2]:
        return False
    root = paths[0][-4]
    seen, dpc = set(), False
    for event in history:
        if event.get("kind") != "kernel" or str(event.get("boot")).replace("-", "") != boot.replace("-", ""):
            continue
        us = str(event.get("realtime_us"))
        if not us.isdecimal() or not (now - 90) * 1e6 <= int(us) <= now * 1e6:
            continue
        msg = event.get("message", "")
        if msg.startswith("pcieport " + root + ": DPC: containment event, status:0x1f01:"):
            dpc = True
        seen.update(b.lower() + ".0" for b in re.findall(r"Xid \(PCI:([0-9a-fA-F:]+)\):\s*79\b", msg))
    return dpc and seen == targets


def kernel_event(entry):
    message = entry.get("MESSAGE", "")
    if isinstance(message, str) and FAULT.search(message):
        return {"kind": "kernel", "message": message[:12000], "severe": bool(SEVERE.search(message)),
                "realtime_us": entry.get("__REALTIME_TIMESTAMP"),
                "monotonic_us": entry.get("__MONOTONIC_TIMESTAMP"), "boot": entry.get("_BOOT_ID")}


def late_loss_evidence(first):
    """Reconcile a local DPC with a missing GPU before publishing the bundle.

    The streaming reader can be behind even when the probes have finished.
    Do not drain it, move its cursor, refresh the incident time or widen the
    controller's five-second evidence window. Keep the original trigger.
    """
    snap = first.get("gpu_after", {})
    if first["manual"] or snap.get("rc") != 0 or snap.get("truncated"):
        return
    boot = first["identity"]["boot"].replace("-", "")
    local = [e for e in first["trigger"] if e.get("kind") == "kernel" and
             "DPC: containment" in e["message"]]
    if len(local) != 1 or local[0]["boot"].replace("-", "") != boot:
        return
    dpc = local[0]
    m = re.fullmatch(r"pcieport (\S+): DPC: containment event, status:0x[0-9a-fA-F]{4}: "
                     r"unmasked uncorrectable error detected", dpc["message"])
    if not m or not BDF.fullmatch(m[1]):
        return
    missing = [row["bdf"] for u, row in first["inventory"].items()
               if row.get("upstream_port") == m[1] and u not in snap.get("gpus", {})]
    if len(missing) != 1 or not BDF.fullmatch(missing[0]) or not snap.get("gpus"):
        return
    target = missing[0][:-2].lower()
    stamp = first["captured_at"]
    start = int(dpc["realtime_us"])
    if not stamp - 45 <= start / 1e6 <= stamp:
        return
    end = int(stamp * 1e6) + 5_000_000
    # On machines without a BMC probe, the snapshot can finish in <1 s.
    delay = stamp + 5 - time.time()
    if delay > 5:
        return
    if delay > 0:
        time.sleep(delay)
    result = command(["journalctl", "-k", "-b", boot, "--no-pager", "-q", "-o", "json",
                      "--since=@" + str(start // 1_000_000), "--until=@" + str(end // 1_000_000 + 1),
                      "-g", "DPC: containment|NVRM: Xid |LAB_REBOOT|UVM.*fatal|GPU reset required",
                      "--output-fields=MESSAGE,_BOOT_ID", "-n", "301"], timeout=5, limit=512 * 1024)
    if result.get("rc") != 0 or result.get("truncated") or result.get("err"):
        first["journal_followup"] = "unavailable"
        return
    lines = result["out"].splitlines()
    if len(lines) > 300:
        first["journal_followup"] = "overflow"
        return
    seen = {(e.get("realtime_us"), e.get("message"))
            for e in first["recent_events"] + first["trigger"] if e.get("kind") == "kernel"}
    found = False
    additions = []
    for line in lines:
        row = json.loads(line)
        when = int(row["__REALTIME_TIMESTAMP"])
        if row["_BOOT_ID"] != boot or not isinstance(row["MESSAGE"], str):
            raise ValueError("Incomplete journal or wrong boot")
        if not start <= when <= end:
            continue
        msg = row["MESSAGE"]
        if when == start and msg == dpc["message"] and row["__MONOTONIC_TIMESTAMP"] == dpc["monotonic_us"]:
            found = True
            continue
        # Only a matching Xid 79 and its non-global recovery advice can
        # corroborate this path. No partial promotion on competing faults.
        xid = re.match(r"NVRM: Xid \(PCI:([0-9a-fA-F:]+)\):\s*(\d+),", msg)
        if (not xid or xid[1].lower() != target or
                not (xid[2] == "79" or (xid[2] == "154" and msg.endswith("(PF FLR)"))) or
                int(row["__MONOTONIC_TIMESTAMP"]) < int(dpc["monotonic_us"])):
            first["journal_followup"] = "conflicting"
            return
        key = (row["__REALTIME_TIMESTAMP"], msg)
        if key not in seen:
            additions.append(kernel_event(row))
            seen.add(key)
    if not found:
        first["journal_followup"] = "missing_anchor"
        return
    first["journal_followup"] = "complete"
    first["recent_events"].extend(additions)


class Journal:
    def __init__(self, cursor=None):
        self.queue = queue.Queue(maxsize=4096)
        self.dropped = 0
        self.dead = None
        args = ["journalctl", "-k", "-b", "--follow", "--no-pager", "-o", "json"]
        args += ["--after-cursor=" + cursor] if cursor else ["--lines=0"]
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        threading.Thread(target=self.consume, daemon=True).start()

    def consume(self):
        try:
            for line in self.proc.stdout:
                try:
                    entry = json.loads(line)
                except ValueError:
                    self.dropped += 1
                    continue
                # A driver fault can produce tens of thousands of messages
                # while sampling is paused. Backpressure journalctl instead
                # of advancing the saved cursor across unprocessed records.
                self.queue.put(entry)
        finally:
            self.dead = "Kernel journal reader exited"

    def drain(self):
        result = []
        # Bound one pass even if the reader keeps refilling the FIFO.
        while len(result) < self.queue.maxsize:
            try:
                result.append(self.queue.get_nowait())
            except queue.Empty:
                break
        return result


class Recorder:
    def __init__(self, directory, labels=None):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = (directory / ".lock").open("w")
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.boot = read("/proc/sys/kernel/random/boot_id")
        self.identity = {"host_uuid": read("/sys/class/dmi/id/product_uuid"), "boot": self.boot,
                         "hostname": os.uname().nodename, "kernel": os.uname().release,
                         "cmdline": read("/proc/cmdline"), "version": VERSION}
        self.labels = json.loads(labels.read_text()) if labels and labels.exists() else {}
        if self.labels and self.labels.get("host_uuid") != self.identity["host_uuid"]:
            raise ValueError("Physical-label file belongs to a different host")
        self.history = deque(maxlen=20)
        self.inventory = {}
        self.switch_state = {}
        self.gpu = {}
        self.previous = {}
        self.event_window = deque(maxlen=300)
        self.last_capture = {}
        self.last_heavy = 0
        self.last_full = -1e12
        self.last_severe = -1e12
        self.last_pair = -1e12
        self.start = time.time()
        self.sample_log = self.logger("samples")
        self.event_log = self.logger("events")
        self.incidents = directory / "incidents"
        self.incidents.mkdir(exist_ok=True)
        self.last_cursor = None
        self.previous_gpu = None
        try:
            old = json.loads((directory / "inventory.json").read_text())
            if old.get("identity", {}).get("boot") == self.boot and old["identity"]["host_uuid"] == self.identity["host_uuid"]:
                self.inventory = old["gpus"]
                self.previous_gpu = self.inventory.copy()
            else:
                atomic(directory / "previous-boot-inventory.json", old)
            state = json.loads((directory / "status.json").read_text())
            if state.get("boot") == self.boot:
                self.last_cursor = state.get("journal_cursor")
        except (OSError, ValueError, KeyError):
            pass

    def logger(self, name):
        logger = logging.getLogger(str(self.directory) + name)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.addHandler(RotatingFileHandler(self.directory / (name + ".jsonl"), maxBytes=8 * 1024**2, backupCount=3))
        return logger

    def disk_check(self):
        if shutil.disk_usage(self.directory).free < 1024**3:
            raise RuntimeError("Recorder stopped: less than 1 GiB free; health is UNKNOWN")

    def save_inventory(self):
        atomic(self.directory / "inventory.json", {"identity": self.identity, "gpus": self.inventory,
               "switches": self.switch_state, "labels": self.labels, "limitations": NOTE})
        example = self.directory / "labels.example.json"
        if not example.exists():
            atomic(example, {"host_uuid": self.identity["host_uuid"],
                   "instructions": "Copy to /etc/lab-pcie-watch-labels.json. Fill physical asset labels after inspection; revalidate after topology changes. Restart only lab-pcie-watch.service to reload. This is operator-supplied evidence, not automatic part identification.",
                   "connections": [{"gpu_uuid_at_inspection": uuid, "gpu_bdf_at_inspection": g["bdf"],
                       "switch_management_path": g.get("switch", {}).get("management_path"),
                       "switch_physical_port": g.get("switch", {}).get("physical_port"),
                       "riser_id": None, "cable_id": None, "switch_connector_label": None,
                       "gpu_connector_label": None, "inspected_at_utc": None} for uuid, g in self.inventory.items()]})

    def sample(self, refresh=False):
        self.disk_check()
        snapshot = pci_snapshot()
        events = differences(self.previous, snapshot)
        if refresh or time.monotonic() - self.last_heavy >= 60:
            gpu = gpu_snapshot()
            if gpu["rc"] == 0:
                if self.previous_gpu is not None:
                    for uuid in set(self.previous_gpu) - set(gpu["gpus"]):
                        events.append({"kind": "gpu_missing_from_nvml", "uuid": uuid,
                                       "bdf": self.inventory.get(uuid, {}).get("bdf"), "severe": True})
                for uuid, g in gpu["gpus"].items():
                    if g["recovery_action"] not in ("None", "N/A", "[N/A]", "Not Supported", "[Not Supported]"):
                        events.append({"kind": "gpu_recovery_requested", "uuid": uuid, "bdf": g["bdf"],
                                       "action": g["recovery_action"], "severe": True})
                self.previous_gpu = gpu["gpus"]
            elif self.inventory:
                events.append({"kind": "nvml_inventory_unknown", "rc": gpu["rc"], "severe": True})
            self.gpu = gpu
            self.last_heavy = time.monotonic()
        if refresh:
            self.switch_state = switches()
        self.inventory = mapping(self.gpu.get("gpus", {}), snapshot["pci"], self.switch_state, self.inventory)
        self.save_inventory()
        snapshot.update(boot=self.boot, gpu=self.gpu,
                        loss_domains=read("/sys/module/nvidia/parameters/lab_loss_domains"))
        self.sample_log.info(json.dumps(snapshot, separators=(",", ":")))
        self.history.append(snapshot)
        self.previous = snapshot
        return events

    def capture(self, events, manual=False):
        now = time.monotonic()
        severe = any(e.get("severe") for e in events)
        signature = json.dumps(sorted(set((e.get("kind", "kernel"), e.get("bdf", "")) for e in events)))
        followup = (not manual and severe and now - self.last_pair >= 90 and
                    pair_followup(events, self.event_window, self.inventory, self.boot, time.time()))
        if not manual and not followup and (
                now - (self.last_severe if severe else self.last_full) < (60 if severe else 600)
                or now - self.last_capture.get(signature, -1e12) < 600):
            return None
        self.disk_check()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        correlation = related(events, self.inventory)
        bdfs = set(correlation["reporting_bdfs"])
        for g in correlation["potentially_affected_gpus"].values():
            bdfs.update(g["path"])
        # Save the first evidence before any slower NVML/mailbox diagnostics.
        first = {"identity": self.identity, "captured_at": time.time(), "manual": manual,
                 "trigger": events, "correlation": correlation, "inventory": self.inventory,
                 "labels": self.labels, "before": list(self.history), "recent_events": list(self.event_window),
                 "cached_before_probes": cached_fault_state(bdfs), "limitations": NOTE}
        path = self.incidents / (stamp + ".json")
        atomic(path, first)
        self.prune()
        if followup:
            self.last_pair = now
        self.last_full = now
        if severe:
            self.last_severe = now
        self.last_capture[signature] = now
        self.switch_state = switches()
        first["switch_status_after"] = self.switch_state
        first["pci_details_after"] = {b: command(["lspci", "-Dnnvv", "-s", b], timeout=3, limit=24000)
                                       for b in sorted(bdfs)[:24] if BDF.fullmatch(b)}
        first["gpu_after"] = gpu_snapshot()
        first["cached_after_probes"] = cached_fault_state(bdfs)
        if Path("/dev/ipmi0").exists():
            first["bmc_after"] = {key: command(["ipmitool", *args], timeout=5, limit=24000) for key, args in (
                ("clock", ["sel", "time", "get"]), ("chassis", ["chassis", "status"]),
                ("events", ["sel", "elist", "last", "20"]))}
        try:
            late_loss_evidence(first)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            first["journal_followup"] = "invalid"
        first["capture_finished_at"] = time.time()
        atomic(path, first)
        self.prune()
        atomic(self.directory / "latest-incident.json", {"path": str(path), "captured_at": first["captured_at"],
               "manual": manual, "trigger": events, "correlation": correlation, "limitations": NOTE})
        print("PCIe evidence captured: " + str(path), flush=True)
        return str(path)

    def prune(self):
        files = sorted(self.incidents.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        used = 0
        for index, p in enumerate(files):
            size = p.stat().st_size
            if index >= 64 or (used + size > 64 * 1024**2 and index > 0):
                p.unlink()
            else:
                used += size

    def run(self):
        journal = Journal(self.last_cursor)
        pending = self.sample(refresh=True)
        next_sample = time.monotonic() + 15
        # No synthetic fault on startup; manual --capture exercises packaging separately.
        while True:
            if journal.dead:
                raise RuntimeError(journal.dead + "; telemetry is UNKNOWN")
            self.disk_check()
            for entry in journal.drain():
                self.last_cursor = entry.get("__CURSOR", self.last_cursor)
                event = kernel_event(entry)
                if not event:
                    continue
                if len(pending) < 300:
                    pending.append(event)
                self.event_window.append(event)
                self.event_log.info(json.dumps(event, separators=(",", ":")))
            if time.monotonic() >= next_sample or pending:
                changes = self.sample() if time.monotonic() >= next_sample else []
                pending.extend(changes)
                for event in changes:
                    event.update(time=time.time(), boot=self.boot)
                    self.event_window.append(event)
                    self.event_log.info(json.dumps(event, separators=(",", ":")))
                if changes or time.monotonic() >= next_sample:
                    next_sample = time.monotonic() + 15
                if pending:
                    self.capture(pending)
                    pending = []
            atomic(self.directory / "status.json", {"version": VERSION, "boot": self.boot,
                   "updated_at": time.time(), "started_at": self.start,
                   "state": "recording" if journal.queue.empty() else "catching_up",
                   "journal_cursor": self.last_cursor, "journal_queue_drops": journal.dropped,
                   "last_sample_at": self.previous.get("time"), "last_gpu_query_rc": self.gpu.get("rc"),
                   "visible_gpus": len(self.gpu.get("gpus", {})), "remembered_gpus": len(self.inventory),
                   "known_missing_gpu_uuids": sorted(set(self.inventory) - set(self.gpu.get("gpus", {}))) if self.gpu.get("rc") == 0 else None,
                   "full_capture_minimum_interval_seconds": {"ordinary": 600, "severe": 60, "pair_followup": 90},
                   "limitations": NOTE})
            time.sleep(2)


def render_status(directory):
    inventory = json.loads((directory / "inventory.json").read_text())
    identity = inventory["identity"]
    lines = [f"PCIe fault recorder: {identity['hostname']} / {identity['host_uuid']}",
             f"Boot: {identity['boot']}"]
    try:
        status = json.loads((directory / "status.json").read_text())
        age = time.time() - status["updated_at"]
        live_boot = read("/proc/sys/kernel/random/boot_id")
        state = "recording" if 0 <= age <= 120 and status["boot"] == live_boot else "STALE / UNKNOWN"
        lines.append(f"Recorder: {state}; heartbeat age {age:.0f}s; journal queue losses {status['journal_queue_drops']}")
        lines.append(f"NVML query rc={status['last_gpu_query_rc']}; visible={status['visible_gpus']}; remembered={status['remembered_gpus']}")
    except (OSError, KeyError, ValueError):
        lines.append("Recorder: UNKNOWN (no heartbeat); this may be a one-shot snapshot")
    lines.append("GPU UUID | PCI address | Switch management address / physical port | upstream port")
    for uuid, g in sorted(inventory["gpus"].items(), key=lambda item: item[1]["bdf"]):
        s = g.get("switch", {})
        lines.append(f"{uuid} | {g['bdf']} | {s.get('management_bdf', '?')} / {s.get('physical_port', '?')} | {g.get('upstream_port', '?')}")
    try:
        incident = json.loads((directory / "latest-incident.json").read_text())
        lines += ["Latest evidence: " + incident["path"], "Manual capture: " + str(incident["manual"]),
                  "Reporting addresses: " + ", ".join(incident["correlation"]["reporting_bdfs"])]
        lines.extend("  " + json.dumps(event) for event in incident["trigger"][:5])
    except (OSError, KeyError, ValueError):
        lines.append("No incident bundle saved. This is not proof of fault-free hardware.")
    lines.append(NOTE)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("/var/lib/lab-pcie-watch"))
    parser.add_argument("--labels", type=Path, default=Path("/etc/lab-pcie-watch-labels.json"))
    parser.add_argument("--once", action="store_true", help="Collect a mapping/snapshot and exit")
    parser.add_argument("--capture", action="store_true", help="Save a manual evidence bundle and exit; no hardware fault injection")
    parser.add_argument("--report", action="store_true", help="Read the saved map and recorder heartbeat without hardware queries")
    args = parser.parse_args()
    if args.report:
        print(render_status(args.directory))
        return
    os.umask(0o077)
    recorder = Recorder(args.directory, args.labels)
    if args.once or args.capture:
        recorder.sample(refresh=True)
        if args.capture:
            recorder.capture([{"kind": "manual_evidence_test", "severe": False}], manual=True)
        print(json.dumps({"gpu_count": len(recorder.inventory), "directory": str(args.directory), "identity": recorder.identity}))
    else:
        recorder.run()


if __name__ == "__main__":
    main()
