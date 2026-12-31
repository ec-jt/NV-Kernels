"""Rediscover just one closed GPU-facing bridge after a confirmed, returned link."""
from pathlib import Path
import time

import branch_recovery as branch
import live_switch as live
import reversible as rev
import switch_fence as sf
from executor import ROOT, assigned, pci, read
from switch_fence import require
from switch_windows import BUSES, bars, dpc


def profile(e):
    spec = e['switch_fence']
    require(spec.get('enabled') is True and spec.get('downstream_rebuild') is True and sf.per_gpu(e)
            and spec.get('auto_rearm') is True and spec.get('branch_rebuild') is True
            and not any(spec.get(k) for k in ('runtime_ports', 'reversible_port', 'retained'))
            and not e.get('offline') and not e.get('isolated_connections')
            and not e.get('native_job_adapters') and len(e['gpus']) == 8
            and spec.get('guarded_ports') == sorted(g['port'] for g in e['gpus'].values()),
            'Require a complete boot-guarded downstream enrollment')
    for g in e['gpus'].values():
        require(rev.verify_profile(e['pci'], g['bdf'])[0] == '0x2b85'
                and g['width'] in (8, 16), 'Unsupported downstream profile')


def get(f, pos, size=4):
    require(0 <= pos <= 4096 - size, 'Invalid PCI configuration offset')
    f.seek(pos)
    data = f.read(size)
    require(len(data) == size and data != bytes([255]) * size, 'Unreadable PCI configuration')
    return int.from_bytes(data, 'little')


def rebar1(f):
    """Read only. The first control encodes the number of BAR entries."""
    pos, seen = 0x100, set()
    while 0x100 <= pos <= 0xffc and not pos % 4 and pos not in seen:
        seen.add(pos)
        header = get(f, pos)
        if header & 0xffff == 0x15:
            count = get(f, pos + 8) >> 5 & 7
            end = pos + 4 + count * 8
            nxt = header >> 20
            require(1 <= count <= 6 and (not nxt or nxt < pos or end <= nxt),
                    'Invalid ReBAR capability length')
            sizes = {}
            for offset in range(pos + 4, end, 8):
                supported, ctl = get(f, offset), get(f, offset + 4)
                index, size = ctl & 7, ctl >> 8 & 63
                require(index < 6 and index not in sizes and size < 28
                        and supported & (16 << size), 'Invalid ReBAR entry')
                sizes[index] = (1 << 20) << size
            require(1 in sizes, 'No BAR1 control')
            return sizes[1]
        pos = header >> 20
    raise ValueError('Missing or malformed ReBAR capability')


def decode(f, resource):
    require(get(f, 0) == 0x2b8510de and get(f, 14, 1) & 127 == 0,
            'Unexpected GPU configuration identity')
    command = get(f, 4, 2)
    lo, mid, hi = (get(f, i) for i in (16, 20, 24))
    require(lo & 15 == 0 and mid & 15 == 12, 'Unexpected BAR type')
    real = [lo, (hi << 32) | (mid & ~15)]
    expected = [v[0] for v in bars(resource)[:2]]
    size = rebar1(f)
    return dict(addresses=real, assigned=expected, bar1_size=size,
                decode=bool(command & 2), master=bool(command & 4),
                valid=real == expected and size == 32 << 30 and bool(command & 2))


def inspect(snapshot, b):
    require(rev.verify_profile(snapshot, b)[0] == '0x2b85', 'Unsupported BAR layout')
    with (ROOT / b / 'config').open('rb', buffering=0) as f:
        return decode(f, snapshot[b]['resource'])


def bridge_decode(f, port, b, resource):
    """Check the actual Type 1 routing and windows, including high address bits."""
    require(get(f, 0) == 0x405211f8 and get(f, 14, 1) & 127 == 1
            and get(f, 4, 2) & 2, 'Unexpected or disabled Switchtec bridge')
    child = int(b[5:7], 16)
    require(child and get(f, 0x18) & 0xffffff ==
            int(port[5:7], 16) | child << 8 | child << 16, 'Changed downstream bus')
    mem, pref = get(f, 0x20), get(f, 0x24)
    require(pref & 0x000f000f == 0x00010001, 'Expected 64-bit prefetch window')
    windows = [((mem & 0xfff0) << 16, mem | 0xfffff),
               (get(f, 0x28) << 32 | (pref & 0xfff0) << 16,
                get(f, 0x2c) << 32 | pref | 0xfffff)]
    for i, (lo, hi) in enumerate(windows):
        require(lo <= hi and any(assigned(row) and row[:2] == (lo, hi)
                and bool(row[2] & 0x2000) == bool(i) for row in bars(resource)[7:]),
                'Hardware bridge window differs from Linux')
    return windows


def runtime_bridge(w, u):
    """The runtime gate owns guard reset and rediscovery. Never remove its port."""
    g = w.e['gpus'][u]
    port, b = g['port'], g['bdf']
    require(w.e['switch_fence'].get('runtime_ports') is True and rev.selected(w) == u
            and not dpc(w.plan['root_port'], False)[0] & 0x19
            and not dpc(port)[0] & 0x19, 'DPC busy or unexpected runtime port')
    resource = read(ROOT / port / 'resource')
    require(resource == w.r['pci_before'][port]['resource'], 'Runtime bridge allocation changed')
    with (ROOT / port / 'config').open('rb', buffering=0) as f:
        return bridge_decode(f, port, b, resource)


def runtime_bars(w, u, *, staged):
    """Compare physical BARs before allowing probe and again after binding."""
    windows = runtime_bridge(w, u)
    b = w.e['gpus'][u]['bdf']
    now = pci()
    state = inspect(now, b)
    w.r['release_attempt']['staged_bars' if staged else 'bound_bars'] = state
    w.save()
    require(state['addresses'] == state['assigned'] and state['bar1_size'] == 32 << 30,
            'Hardware BAR0/BAR1 or ReBAR differs from Linux: ' + b)
    for (lo, hi), row in zip(windows, bars(now[b]['resource'])[:2]):
        require(lo <= row[0] <= row[1] <= hi, 'BAR outside the hardware bridge window')
    # A staged function can have memory decode off. Never accept active DMA.
    if staged:
        require(not state['master'] and now[b]['driver'] is None
                and read(ROOT / b / 'driver_override') == rev.STAGED, 'Unsafe staged GPU')
    else:
        require(state['valid'] and now[b]['driver'] == 'nvidia', 'GPU decode or binding missing')


def audit(e, gpus):
    profile(e)
    now = pci()
    for u, gpu in gpus.items():
        b = gpu['bdf']
        require(e['gpus'][u]['bdf'] == b and inspect(now, b)['valid'],
                'Hardware BAR0/BAR1 or ReBAR differs from Linux: ' + b)


def same_windows(before, after):
    # Linux can add IORESOURCE_STARTALIGN to the I/O window on rediscovery.
    old, new = bars(before), bars(after)
    return len(old) == len(new) and all(
        a == b or (i >= 7 and a[:2] == b[:2] and a[2] & 0x1f00 == 0x100
                   and (a[2] ^ b[2]) == 0x80000)
        for i, (a, b) in enumerate(zip(old, new)))


def parent_bus(p):
    port, = p['ports']
    up = ROOT / p['upstream']
    bus = BUSES / port[:7]
    require(bus.resolve(strict=True).parent == up.resolve(strict=True) / 'pci_bus'
            and read(up / 'secondary_bus_number') == str(int(port[5:7], 16))
            and (bus / 'rescan').is_file(), 'Parent bus changed')
    return bus / 'rescan'


def topology(w, *, detached=False):
    e, p = w.e, w.plan
    u, = p['quarantine_gpu_uuids']
    require(p == sf.single_plan(e, u, 'missing'), 'Not an enrolled single loss')
    profile(e)
    port, = p['ports']
    b, = p['quarantine_gpu_bdfs']
    audio = b[:-1] + '1'
    pair = sf.branch(e, p['root_port'])
    other, = set(pair['ports']) - {port}
    require(port[:7] == other[:7]
            and not (ROOT / port / 'lab_gpu_isolation').exists(),
            'Unexpected switch or runtime isolation')
    parent_bus(p)
    live.checked_tree(w)
    now = pci()
    sf.check_tree(e, p, now)
    require({k for k in now if k[:7] == port[:7]} == {port, other}
            and {k for k, v in now.items() if '/' + port + '/' in v['path']} == {b, audio}
            and all(now[k]['driver'] == 'pcieport' for k in (port, other, p['upstream']))
            and now[p['management']]['driver'] == 'switchtec'
            and now[b]['driver'] == (None if detached else 'nvidia')
            and now[audio]['driver'] is None and read(ROOT / b / 'boot_vga') == '0'
            and all(read(ROOT / k / 'driver_override') in ('', '(null)') for k in (port, b, audio)),
            'Changed downstream contents or owner')
    for k in (port, other):
        require((ROOT / k / (k + ':pcie208') / 'driver').resolve(strict=True).name == 'dpc'
                and not dpc(k)[0] & 0x19, 'Downstream DPC missing or busy')
    require(not dpc(p['root_port'], False)[0] & 0x19, 'Root DPC busy')
    number = str(int(b[5:7], 16))
    link = w.reg(port, '12')
    require(read(ROOT / port / 'secondary_bus_number') == number ==
            read(ROOT / port / 'subordinate_bus_number') and link & 0x2000 and not link & 0x800
            and link & 15 in (1, 2, 3, 4) and not w.reg(port, '10') & 0x10
            and (w.reg(port, '02') >> 4) & 15 == 6
            and all(int(read(ROOT / k / 'current_link_width')) >= e['gpus'][u]['width']
                    and not w.reg(k, '0a') & 0x20 for k in (port, b, audio)),
            'Private bus, stable active link and drained transactions required')
    for k, ident in ((port, 0x405211f8), (audio, 0x22e810de)):
        with (ROOT / k / 'config').open('rb', buffering=0) as f:
            require(get(f, 0) == ident, 'Unexpected downstream hardware')
            if k == audio:
                require(not get(f, 4, 2) & 4, 'Audio bus master active')
            else:
                require(get(f, 24) & 0xffffff == (int(port[5:7], 16) | int(number) * 0x10100),
                        'Hardware bridge buses differ from Linux')
    state = inspect(now, b)
    require(all(x in (0, y) for x, y in zip(state['addresses'], state['assigned'])),
            'Unknown BAR assignment')
    if detached:
        require(not state['master'] and b not in branch.witness(), 'GPU did not detach cleanly')
    return state


def preflight(w):
    port, = w.plan['ports']
    if read(ROOT / port / 'current_link_width') == '0':
        raise branch.BranchPending('Waiting for physical downstream link to return')
    state = topology(w)
    w.resource_check({u: w.e['gpus'][u] for u in w.plan['expected_survivors']})
    before = w.r.setdefault('downstream_before', state)
    require(before == state or (before['master'] and dict(before, master=False) == state),
            'Downstream configuration changed before detach')


def reconstruct(w, proof):
    p = w.plan
    port, = p['ports']
    b, = p['quarantine_gpu_bdfs']
    audio = b[:-1] + '1'
    expected = sorted(w.e['gpus'])
    require(not w.r.get('hardware_recovery_started'), 'Repeated downstream attempt')
    w.phase('reconstructing_downstream')
    preflight(w)
    proof.check(w, 'before_detach')
    w.r['hardware_recovery_started'] = True
    w.save()
    rev.write(w, ROOT.parent / 'drivers/nvidia/unbind', b)
    proof.check(w, 'before_bridge_remove')
    topology(w, detached=True)
    rev.write(w, ROOT / port / 'remove', '1')
    proof.check(w, 'bridge_absent')
    # A parent-bus rescan is safe only with the other port still populated
    # and unchanged. Never remove the upstream, mailbox or root.
    unchanged = {k: v for k, v in w.r['pci_before'].items() if k not in (port, b, audio)}
    require(pci() == unchanged and b not in branch.witness()
            and not dpc(p['root_port'], False)[0] & 0x19, 'Unexpected PCI changes during detach')
    w.r['downstream_removed'] = port
    w.save()
    rev.write(w, parent_bus(p), '1')
    w.run(['udevadm', 'settle', '--timeout=30'], 35)
    # The kernel sizes BAR1 during discovery, ahead of normal driver probe.
    # Allow asynchronous NVIDIA registration but never retry any write.
    for _ in range(10):
        time.sleep(1)
        proof.check(w, 'after_rescan')
        if b in branch.witness() and set(w.gpu()) == set(expected):
            break
    else:
        raise ValueError('Incomplete NVIDIA return')
    proof.prove(w, expected)
    w.r['downstream_after'] = topology(w)
    require(w.r['downstream_after']['valid'], 'Hardware BAR mismatch after rescan')
    w.resource_check(w.e['gpus'])
    branch.verify_enrollment(w.e)
    require(sf.digest(w.e['peer_check']) == w.e['peer_sha256'], 'Peer checker changed')
    w.validate(Path(__file__).with_name('roundtrip.py').read_text(), expected=expected)
    w.validate_isolations()
    w.r.update(live_recovered=True, failed_uuids=[], expected_after_recovery=expected)
