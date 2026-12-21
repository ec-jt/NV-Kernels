"""One guarded return of a completely lost two-GPU switch, with NVIDIA resident."""
from pathlib import Path
import time

import branch_recovery as br
from executor import ROOT, assigned, pci, read
from reversible import enrolled_pair, verify_profile
import switch_fence as sf
from switch_fence import require

BUSES = Path('/sys/class/pci_bus')
PROBE = Path('/sys/bus/pci/drivers_probe')


def put(w, path, value):
    w.identity()
    w.run(['python3', '-I', '-c',
           'import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2]+"\\n")',
           str(path), value], 10)


def dpc(b, downstream=True):
    """Follow the capability list. Never infer a register from a bus number."""
    with (ROOT / b / 'config').open('rb', buffering=0) as f:
        pos, seen = 0x100, set()
        while 0x100 <= pos <= 0xffc and not pos % 4 and pos not in seen:
            seen.add(pos)
            f.seek(pos)
            raw = f.read(4)
            require(len(raw) == 4, 'Short capability read')
            header = int.from_bytes(raw, 'little')
            if header & 0xffff == 0x1d:
                f.seek(pos + 6)
                data = f.read(6)
                require(len(data) == 6, 'Short DPC read')
                ctl, status, source = (int.from_bytes(data[i:i+2], 'little') for i in (0, 2, 4))
                require(ctl != 0xffff and status != 0xffff and
                        (not downstream or ctl & 0xb == 9), 'DPC unavailable')
                return status, source
            pos = header >> 20
    raise ValueError('DPC capability absent')


def rescan(w, parent, child):
    bus = BUSES / child[:7]
    require(bus.resolve(strict=True).parent == (ROOT / parent).resolve(strict=True) / 'pci_bus'
            and read(ROOT / parent / 'secondary_bus_number') == str(int(child[5:7], 16)),
            'Bus moved before rescan')
    w.write(bus / 'rescan')
    w.run(['udevadm', 'settle', '--timeout=30'], 35)


def pair(w):
    return [w.e['gpus'][u] for u in w.plan['quarantine_gpu_uuids']]


def bars(text):
    return [tuple(int(x, 16) for x in line.split()) for line in text.splitlines()]


def inspect(w, check, *, partial=False):
    p = w.plan
    live = check()
    root = p['root_port']
    required = {b for b, row in w.e['pci'].items() if '/' + root + '/' in row['path']}
    require({p['management'], p['upstream'], *p['ports']} <= live <= required and
            all(w.config_valid(b) for b in live), 'Incomplete or unreadable switch')
    require(not dpc(root, False)[0] & 0x19 and
            all(read(ROOT / b / 'current_link_width') == '16' and
                read(ROOT / b / 'current_link_speed') == '16.0 GT/s PCIe'
                for b in (root, p['upstream'])), 'Root containment or uplink changed')
    require(not set(br.witness()).intersection(p['quarantine_gpu_bdfs']),
            'NVIDIA bound before sizing')
    absent = []
    for g in pair(w):
        b, port = g['bdf'], g['port']
        sound = b[:-1] + '1'
        enrolled_pair(w.e['pci'], b)
        bus = str(int(b[5:7], 16))
        link = w.reg(port, '12')
        require(read(ROOT / port / 'secondary_bus_number') == bus ==
                read(ROOT / port / 'subordinate_bus_number') and
                (link & 15) in (1, 2, 3, 4) and
                int(read(ROOT / port / 'current_link_width')) >= g['width'] and
                link & 0x2000 and not link & 0x800 and not w.reg(port, '10') & 0x10 and
                not w.reg(port, '0a') & 0x20, 'Unstable link or changed bus')
        status, source = dpc(port)
        if not live.intersection((b, sound)):
            require(partial and link & 15 == 4 and status == 5 and source == int(bus) << 8,
                    'Missing endpoint without matching latched ERR_FATAL')
            absent.append((port, b, status, source))
        else:
            require({b, sound} <= live and not status & 0x19, 'Partial endpoint or active DPC')
            for dev in (b, sound):
                path = ROOT / dev
                require(not (path / 'driver').exists() and
                        read(path / 'driver_override') == sf.SIZING and
                        not w.reg(dev, '0a') & 0x20, 'Unprotected or busy function')
                with (path / 'config').open('rb', buffering=0) as f:
                    header = f.read(8)
                require(len(header) == 8 and not header[4] & 4, 'Bus master active')
    require(len(absent) <= 1, 'Two missing endpoints')
    return absent


def capacity(w):
    """Only absent required BARs justify reallocating. Ignore VF and ROM space."""
    missing, ranges = [], []
    for g in pair(w):
        for b, indices in ((g['bdf'], (0, 1, 3)), (g['bdf'][:-1] + '1', (0,))):
            old = bars(w.e['pci'][b]['resource'])
            new = bars(read(ROOT / b / 'resource'))
            for idx in indices:
                a, z = old[idx], new[idx]
                require(assigned(a), 'Missing baseline allocation')
                if not assigned(z):
                    require(z[0] == 0, 'Ambiguous allocation')
                    missing.append((b, idx))
                else:
                    require(z[1] - z[0] == a[1] - a[0] and (z[2] ^ a[2]) & 0x2200 == 0,
                            'Unexpected required BAR size or type')
                    require(all(z[1] < lo or hi < z[0] for lo, hi in ranges),
                            'Overlapping branch allocations')
                    ranges.append(z[:2])
    return missing


def resize(w, check, missing):
    p = w.plan
    require(missing and not w.r.get('resize_count'), 'Duplicate or unjustified resize')
    inspect(w, check)
    require(capacity(w) == missing, 'Required BARs changed')
    w.r.update(resize_count=1, unassigned_bars=missing)
    w.save()
    # No second hardware reset. The empty secondary bus selects the kernel's
    # pci_rescan_bus_bridge_resize() path. Never touch outside allocations.
    w.write(ROOT / p['upstream'] / 'remove')
    require(check() == {p['management']}, 'Unexpected devices during resize')
    w.write(ROOT / p['management'] / 'remove')
    require(not check() and not dpc(p['root_port'], False)[0] & 0x19,
            'Root not empty or DPC active before resize')
    rescan(w, p['root_port'], p['upstream'])
    inspect(w, check)
    require(not capacity(w), 'Required BAR still unassigned after resize')


def finish(w, check):
    p = w.plan
    require(p.get('evidence') == sf.CONFIG_LOSS and p == sf.config_loss_plan(w.e, p['root_port'])
            and w.r.get('switch_admission_closed') and w.r.get('branch_driver_kept')
            and w.r.get('sizing_active') and w.r.get('branch_reset_count') == 1
            and not w.r.get('reset_io_error') and not w.r.get('sizing_started'),
            'No fresh guarded switch rebuild')
    w.r['sizing_started'] = True
    w.save()
    pending = inspect(w, check, partial=True)
    if pending:
        port, b, status, source = pending[0]
        time.sleep(2)
        require(inspect(w, check, partial=True) == pending, 'Trigger changed during observation')
        w.r['ack_empty'] = dict(port=port, status=status, source=source)
        w.save()
        put(w, br.BRANCH_GUARD.with_name('ack_empty'), port)
        time.sleep(3)
        require(not dpc(port)[0] & 0x19, 'Trigger did not clear')
        present = check()
        if b not in present:
            require(b[:-1] + '1' not in present and not dpc(p['root_port'], False)[0] & 0x19 and
                    w.reg(port, '12') & 0x2800 == 0x2000, 'Bus changed after DPC acknowledgement')
            rescan(w, port, b)
    inspect(w, check)
    missing = capacity(w)
    if missing:
        resize(w, check, missing)
    snapshot = pci()
    for g in pair(w):
        verify_profile(snapshot, g['bdf'])
    w.resource_check(w.e['gpus'])
    inspect(w, check)
    put(w, br.BRANCH_GUARD.with_name('finish_resize'), p['root_port'])
    for g in pair(w):
        b = g['bdf']
        for dev in (b[:-1] + '1', b):
            path = ROOT / dev
            require(dev in check() and read(path / 'driver_override') == sf.SIZING
                    and not (path / 'driver').exists(), 'Unexpected driver or override at release')
            put(w, path / 'driver_override', '')
            require(read(path / 'driver_override') in ('', '(null)'), 'Override not released')
        require(not dpc(g['port'])[0] & 0x19 and b in check(), 'Lost endpoint before probe')
        put(w, PROBE, b)
        require((ROOT / b / 'driver').resolve().name == 'nvidia', 'GPU did not bind')
    w.run(['udevadm', 'settle', '--timeout=30'], 35)
    w.r['sizing_active'] = False
    check()
    w.save()
