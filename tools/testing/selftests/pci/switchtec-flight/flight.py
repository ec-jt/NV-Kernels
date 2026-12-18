#!/usr/bin/env python3
"""Switchtec flight recorder. Consume exported data and a private trace instance."""
import json
import logging
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path

HOME = Path('/var/lib/lab-switchtec-flight')
EXPORT = Path('/var/lib/node_exporter/textfile_collector/switchtec.prom')
FW = Path('/var/lib/switchtec-exporter')
TRACE = Path('/sys/kernel/tracing/instances/lab_switchtec_flight')
PCI = Path('/sys/bus/pci/devices')
BOOT = Path('/proc/sys/kernel/random/boot_id')
BDF = r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]'
LINK = re.compile(r'(?:aer_event|pcie_link_event):\s*(' + BDF + r')\b')
METRIC = re.compile(r'^switchtec_(\w+)\{([^}]*)\} ([-.\d]+)$')
KERNEL = re.compile(r'DPC:|PCIe Bus Error:|AER:|RxErr|Xid |Surprise Down|link (?:up|down)|error status/mask', re.I)


def decode(text):
    """Store raw counters including zeros. Never substitute a valid value on failure."""
    result = {}
    for line in text.splitlines():
        m = METRIC.fullmatch(line)
        if not m:
            continue
        key, labels, value = m.groups()
        label = dict(re.findall(r'(\w+)="([^"]*)"', labels))
        dev, bdf = label.get('device', ''), label.get('bdf', '')
        if not (re.fullmatch(r'switchtec\d+', dev) and re.fullmatch(BDF, bdf)):
            continue
        row = result.setdefault(bdf, dict(device=dev, ports={}, events={}, stacks={}))
        if key.startswith('port_'):
            port = row['ports'].setdefault(label.get('pport', '?'), {})
            if key == 'port_info':
                port.update(bdf=label.get('port_bdf'), role=label.get('role'))
            elif key == 'port_ltssm_info':
                port['ltssm'] = label.get('state')
            else:
                port[key[5:]] = int(value)
        elif key == 'event_count':
            row['events'][label['lport'] + '/' + label['event']] = int(value)
        elif key == 'stack_event_counter':
            idx = '/'.join(label[n] for n in ('stack', 'port_mask', 'counter', 'event'))
            row['stacks'][idx] = int(value)
        elif key == 'info':
            row['firmware'] = label.get('fw_version')
        elif key.endswith('_read_success') or key == 'die_temp_celsius':
            row[key] = float(value)
    for row in result.values():
        if row.get('temp_read_success') != 1 or 'die_temp_celsius' not in row:
            row.update(temp_read_success=0, die_temp_celsius=None)
    if not result:
        raise ValueError('empty switch export')
    return result


def snapshot(bdf, pci=PCI):
    """One read-only AER snapshot on an AER notification from a known switch bridge."""
    if not re.fullmatch(BDF, bdf):
        return {}
    dev = pci / bdf
    if (dev/'vendor').read_text().strip() != '0x11f8' or (dev/'device').read_text().strip() != '0x4052':
        return {}
    if not (dev/'class').read_text().startswith('0x0604'):
        return {}
    with (dev/'config').open('rb', buffering=0) as cfg:
        def read(pos):
            raw = os.pread(cfg.fileno(), 4, pos)
            if len(raw) != 4 or raw == b'\xff'*4:
                raise OSError('config unavailable or invalid')
            return int.from_bytes(raw, 'little')
        if read(0) != 0x405211f8:
            raise OSError('identity unavailable')
        offset = 0x100
        seen = set()
        while 0x100 <= offset <= 0xffc and offset not in seen and len(seen) < 32:
            seen.add(offset)
            cap = read(offset)
            if cap & 65535 == 1 and offset <= 0xfe4:
                regs = {key: read(offset + 4*i) for i, key in enumerate(
                    ['ue_status','ue_mask','ue_severity','ce_status','ce_mask','cap_control'],1)}
                regs['first_error_pointer'] = regs['cap_control'] & 31
                return regs
            offset = (cap >> 20) & 0xffc
    return {}


def atomic(path, obj):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as tmp:
        json.dump(obj, tmp, separators=(',', ':'), allow_nan=False)
        tmp.write('\n')
    os.replace(tmp.name, path)


def trace_start():
    # This path is reserved exclusively for this service. Refuse to adopt an existing instance.
    TRACE.mkdir()
    try:
        for name, value in [('tracing_on','0'), ('buffer_size_kb','64'), ('trace_clock','mono'),
                            ('events/ras/aer_event/enable','1'), ('events/pci/pcie_link_event/enable','1'),
                            ('tracing_on','1')]:
            (TRACE/name).write_text(value + '\n')
        return os.open(TRACE/'trace_pipe', os.O_RDONLY | os.O_NONBLOCK)
    except BaseException:
        TRACE.rmdir()
        raise


def read_export():
    with EXPORT.open() as f:
        modified = os.fstat(f.fileno()).st_mtime
        data = f.read(1048577)
    if len(data) > 1048576:
        raise ValueError('export too large')
    return modified, decode(data)


def age(path, now):
    try:
        return round(now - path.stat().st_mtime, 3)
    except OSError:
        return None


def monitor():
    os.umask(0o077)
    HOME.mkdir(exist_ok=True)
    boot = BOOT.read_text().strip()
    log = logging.getLogger('evidence')
    log.setLevel(logging.INFO)
    log.addHandler(RotatingFileHandler(HOME/'flight.jsonl', maxBytes=16*1024**2, backupCount=5))
    ring = deque(maxlen=100)
    def emit(kind, **data):
        obj = dict(boot=boot, utc=time.time(), mono=time.monotonic(), kind=kind, **data)
        log.info(json.dumps(obj, separators=(',', ':'), allow_nan=False))
        ring.append(obj)
    trace = None
    sources = {}
    try:
        trace = trace_start()
        sources[trace] = 'trace'
    except OSError as e:
        print('Trace unavailable:', str(e), file=sys.stderr, flush=True)
    emit('start', trace=trace is not None, kernel=os.uname().release)
    journal = subprocess.Popen(['/usr/bin/journalctl','-b','-n','0','-f','--no-pager','-o','json',
                                '--output-fields=MESSAGE,SYSLOG_IDENTIFIER,_TRANSPORT',
                                '_TRANSPORT=kernel','+','SYSLOG_IDENTIFIER=switchtec-fw'],
                               stdout=subprocess.PIPE)
    sources[journal.stdout.fileno()] = 'journal'
    partial = {fd:b'' for fd in sources}
    next_poll = next_status = next_snapshot = next_pin = 0
    modified, switches, ports, fault = None, {}, set(), None
    boot_start = time.time()-time.clock_gettime(time.CLOCK_BOOTTIME)
    try:
        while True:
            now = time.time()
            mono = time.monotonic()
            if mono >= next_poll:
                next_poll = mono + 1
                if shutil.disk_usage(HOME).free < 2*1024**3:
                    raise RuntimeError('less than 2 GiB free')
                try:
                    if EXPORT.stat().st_mtime != modified:
                        stamp, rows = read_export()
                        if stamp < boot_start - 1:
                            raise ValueError('previous boot export')
                        modified, switches = stamp, rows
                        ports = {p.get('bdf') for row in rows.values() for p in row['ports'].values()}
                        emit('export', written=stamp, switches=rows)
                        next_status = 0
                    fault = None
                except (OSError, ValueError, KeyError) as e:
                    if str(e) != fault:
                        emit('export_error', reason=str(e))
                    fault = str(e)
                if mono >= next_status:
                    next_status = mono + 15
                    lag = round(now - modified, 3) if modified else None
                    status = {}
                    for bdf, row in switches.items():
                        fw_age = age(FW/(row['device']+'.last'), now)
                        status[bdf] = dict(device=row['device'], temperature=row.get('die_temp_celsius'),
                                           temp_ok=bool(row.get('temp_read_success')), fw_age=fw_age,
                                           fw_stale=fw_age is None or not 0 <= fw_age < 155,
                                           status_ok=bool(row.get('status_read_success')))
                    health = dict(trace=trace is not None, export_age=lag, export_error=fault,
                                  stale=bool(fault) or lag is None or not -2 <= lag < 90, sensors=status)
                    atomic(HOME/'health.json', dict(boot=boot, utc=now, **health))
                    emit('health', **health)
            for fd in select.select(list(sources), [], [], 0.5)[0]:
                try:
                    buf = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if not buf:
                    raise RuntimeError('input stream closed')
                lines = (partial[fd]+buf).split(b'\n')
                partial[fd] = lines.pop()[-65536:]
                for raw in lines:
                    if not raw:
                        continue
                    if sources[fd] == 'trace':
                        line = raw.decode(errors='replace').strip()
                        match = LINK.search(line)
                        attrs = {}
                        if match and 'aer_event:' in line and match[1] in ports and time.monotonic() >= next_snapshot:
                            next_snapshot = time.monotonic()+2
                            try:
                                attrs['aer'] = snapshot(match[1])
                            except OSError as e:
                                attrs['aer_error'] = str(e)
                        emit('trace', record=line[:1600], **attrs)
                    else:
                        try:
                            entry = json.loads(raw)
                        except ValueError:
                            continue
                        msg = entry.get('MESSAGE')
                        if not isinstance(msg, str):
                            continue
                        if entry.get('_TRANSPORT') == 'kernel' and not KERNEL.search(msg):
                            continue
                        emit('journal', message=msg[:1600], realtime_us=entry.get('__REALTIME_TIMESTAMP'),
                             mono_us=entry.get('__MONOTONIC_TIMESTAMP'))
                        if 'DPC: containment event' in msg and mono >= next_pin:
                            next_pin = mono + 3
                            # Keep the last valid export and trace context across log rotation.
                            slot = int((HOME/'pin').read_text()) % 12 if (HOME/'pin').exists() else 0
                            atomic(HOME/f'dpc-{slot:02}.json', dict(boot=boot, utc=time.time(), trigger=msg[:512],
                                    export_time=modified, switches=switches, before=list(ring)))
                            atomic(HOME/'pin', (slot+1)%12)
    finally:
        journal.terminate()
        if trace is not None:
            os.close(trace)
            TRACE.rmdir()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    monitor()
