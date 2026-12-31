"""One guarded release inside a spent, drained PCI recovery attempt.

The kernel owns link training and PCI discovery. A recreated port always
starts closed. Never turn an operator fence or an old loss into a retry.
"""
import errno
from pathlib import Path

import live_switch as live
import switch_fence as sf
from executor import ROOT, assigned, read
from switch_fence import require

STAGED = 'lab-gpu-staged'
# Match lab_gpu_lookup(). Entries give audio ID, BAR0 bytes and BAR1 bytes.
PROFILES = {
    '0x2b85': ('0x22e8', 64 << 20, 32 << 30),
    '0x2c05': ('0x22e9', 64 << 20, 16 << 30),
    '0x2684': ('0x22ba', 16 << 20, 32 << 30),
}


def enrolled_pair(devices, bdf):
    audio = bdf[:-1] + '1'
    require(bdf.endswith(':00.0') and bdf in devices and audio in devices,
            'Missing GPU or audio function')
    model = devices[bdf]['device']
    require(model in PROFILES and devices[bdf]['vendor'] == devices[audio]['vendor'] == '0x10de'
            and devices[audio]['device'] == PROFILES[model][0], 'Unrecognized enrolled GPU/audio pair')
    return model, PROFILES[model][0]


def verify_profile(devices, bdf):
    model, sound = enrolled_pair(devices, bdf)
    audio = bdf[:-1] + '1'
    require(devices[bdf]['class'].startswith('0x03') and devices[audio]['class'] == '0x040300',
            'Unexpected GPU or audio class')
    _, bar0, bar1 = PROFILES[model]
    for i, size in enumerate((bar0, bar1)):
        bar = tuple(int(x, 16) for x in devices[bdf]['resource'].splitlines()[i].split())
        require(assigned(bar) and bar[1] - bar[0] + 1 == size and bar[0] % size == 0
                and bool(bar[2] & 0x2000) == bool(i), 'Unexpected GPU BAR profile')
    return model, sound


def selected(w):
    spec = w.e['switch_fence']
    runtime = spec.get('runtime_ports') is True
    if runtime:
        require(w.plan['action'] == 'recover_gpu' and len(w.plan['ports']) == 1
                and not spec.get('reversible_port'), 'Expected one runtime port')
        port = w.plan['ports'][0]
        require(port in spec['guarded_ports'], 'Unprotected runtime port')
    else:
        port = spec.get('reversible_port')
    if not port or port not in w.plan['ports']:
        return None
    require(port in w.e['ports'], 'Missing enrolled reversible port')
    u = w.e['ports'][port]['gpu_uuid']
    g = w.e['gpus'][u]
    require(sf.per_gpu(w.e) and w.e['switch_fence'].get('auto_rearm') is True
            and u in w.plan['quarantine_gpu_uuids'] and u not in w.e.get('offline', {})
            and g['port'] == port and g['width'] in ((4, 8, 16) if runtime else (16,))
            and sf.BDF.fullmatch(port)
            and g['bdf'].endswith(':00.0'), 'Unregistered reversible target')
    return u


def keep_driver(w):
    if w.plan['action'] != 'recover_gpu' or not selected(w) or not live.idle_only(w.e):
        return False
    # A global NVIDIA recovery request already affects the other GPUs.
    # Leave such an incident to the existing drained driver recovery.
    gpus = sf.confirm(w, w.plan)
    return all(gpus[u]['action'] == 'None' and gpus[u]['width'] == w.e['gpus'][u]['width']
               for u in w.plan['expected_survivors'])


def control(w, u):
    runtime = w.e['switch_fence'].get('runtime_ports') is True
    if runtime:
        require(selected(w) == u and w.r.get('endpoint_scope') == [u]
                and w.r.get('driver_preserved'), 'Missing endpoint owner')
    else:
        require(selected(w) == u and w.r.get('drain_started'), 'Missing recovery owner')
    g = w.e['gpus'][u]
    port = g['port']
    path = ROOT / port
    flags = read('/proc/cmdline').split()
    for key in ('lab_gpu_isolate=', 'lab_gpu_reversible=', 'lab_switchtec_dpc='):
        if runtime:
            require(not any(f.startswith(key) for f in flags), 'Unexpected boot selector')
            continue
        if key == 'lab_switchtec_dpc=' and 'guarded_ports' in w.e['switch_fence']:
            ports = w.e['switch_fence']['guarded_ports']
            require(port in ports and [f for f in flags if f.startswith(key)] ==
                    [key + ','.join(ports)], 'Wrong DPC port selection')
        else:
            require([f for f in flags if f.startswith(key)] == [key + port], 'Wrong boot policy')
    require((path / 'lab_gpu_isolation').is_file() and w.config_valid(port)
            and str(path.resolve()) == w.e['pci'][port]['path']
            and (path / 'driver').resolve().name == 'pcieport'
            and read(path / 'vendor') == '0x11f8' and read(path / 'device') == '0x4052'
            and (w.reg(port, '02') >> 4) & 15 == 6, 'Port identity or control changed')
    services = {(d / 'driver').resolve().name for d in
                Path('/sys/bus/pci_express/devices').glob(port + ':*') if (d / 'driver').exists()}
    require('dpc' in services and 'pciehp' not in services, 'Missing exclusive DPC service')
    ctl = int(w.run(['setpci', '-s', port, 'ECAP_DPC+6.w'], 10), 16)
    sta = int(w.run(['setpci', '-s', port, 'ECAP_DPC+8.w'], 10), 16)
    require(ctl & 11 == 9 and not sta & 1, 'Downstream containment not ready')
    return path / 'lab_gpu_isolation'


def write(w, path, value):
    w.identity()
    # A buffered stream can retry a failed flush during close. One failed
    # sysfs command must never issue a second release or bind.
    w.run(['python3', '-IB', '-c',
           'import os,sys\ndata=os.fsencode(sys.argv[2])+bytes([10])\n'
           'fd=os.open(sys.argv[1],os.O_WRONLY)\ntry:\n'
           ' if os.write(fd,data)!=len(data):raise RuntimeError("short sysfs write")\n'
           'finally:os.close(fd)',
           str(path), value], 40)


def empty(w, port):
    from gpu_recovery import children
    return (not children(port) and read(ROOT / port / 'current_link_width') == '0'
            and bool(w.reg(port, '10') & 0x10))


def release_command(w, u, ctl):
    """Use only the width pinned while this endpoint was healthy."""
    if w.e['switch_fence'].get('runtime_ports') is not True:
        return 'release', None
    g = w.e['gpus'][u]
    port = w.e['ports'][g['port']]
    width = g['width']
    require(port['gpu_uuid'] == u and type(width) is int and width in (4, 8, 16)
            and type(port.get('baseline_link_width')) is int
            and width == port['baseline_link_width'], 'Conflicting GPU and port width enrollment')
    try:
        boot = ctl.with_name('lab_gpu_boot_width').read_text().strip()
    except FileNotFoundError:
        # Older kernels only understand plain release. Never probe by writing
        # a new command and then retrying an ambiguous error.
        return 'release', None
    require(boot in ('4', '8', '16'), 'Invalid kernel boot width')
    return ('release' if int(boot) == width else f'release x{width}'), int(boot)


def release_once(w, u, loaded):
    from gpu_recovery import children
    g = w.e['gpus'][u]
    b, port = g['bdf'], g['port']
    audio = b[:-1] + '1'
    model, sound = enrolled_pair(w.e['pci'], b)
    ctl = control(w, u)
    require(not w.r.get('release_attempt') and read(ctl) == 'isolated' and empty(w, port),
            'Retry spent or gate not closed')
    command, boot_width = release_command(w, u, ctl)
    check_bars = w.e['switch_fence'].get('runtime_ports') is True and model == '0x2b85'
    if check_bars:
        import downstream
        downstream.runtime_bridge(w, u)
    w.r['release_attempt'] = dict(uuid=u, port=port, driver_kept=loaded,
                                  boot_width=boot_width, enrolled_width=g['width'], command=command)
    w.phase('releasing_isolated_gpu')
    try:
        write(w, ctl, command)
    except RuntimeError:
        last = w.r['commands'][-1]
        # Only a synchronous kernel refusal with proven rollback can be fenced.
        if (last.get('rc') != 1 or not any('[Errno %d]' % n in last.get('err', '')
                for n in (errno.EIO, errno.ENODEV, errno.ENOSPC)) or
                read(ctl) != 'isolated' or not empty(w, port)):
            raise
        w.r['release_attempt']['result'] = 'closed_after_failure'
        w.save()
        return False
    w.run(['udevadm', 'settle', '--timeout=30'], 35)
    negotiated = int(read(ROOT / port / 'current_link_width'))
    w.r['release_attempt']['negotiated_width'] = negotiated
    require(read(ctl) == 'released' and children(port) == {b, audio}
            and negotiated in (4, 8, 16) and negotiated >= g['width'], 'Incomplete release')
    for name, device in ((b, model), (audio, sound)):
        path = ROOT / name
        row = w.e['pci'][name]
        require(str(path.resolve()) == row['path'] and read(path / 'vendor') == '0x10de'
                and read(path / 'device') == row['device'] == device
                and read(path / 'driver_override') == STAGED and not (path / 'driver').exists()
                and w.config_valid(name), 'Staged function mismatch')
    control(w, u)
    w.resource_check({u: g})
    if check_bars:
        downstream.runtime_bars(w, u, staged=True)
    write(w, ROOT / b / 'driver_override', '')
    live.checked_tree(w, unloaded=not loaded)
    if loaded and not (ROOT / b / 'driver').exists():
        try:
            write(w, ROOT.parent / 'drivers/nvidia/bind', b)
        except RuntimeError:
            last = w.r['commands'][-1]
            if last.get('rc') != 1 or '[Errno ' not in last.get('err', ''):
                raise
            w.r['bind_error'] = True
    if check_bars and loaded and (ROOT / b / 'driver').exists():
        downstream.runtime_bars(w, u, staged=False)
    w.r['release_attempt']['result'] = 'staged'
    w.save()
    return True


def detach(w, u, loaded):
    from gpu_recovery import children
    b = w.e['gpus'][u]['bdf']
    port = w.e['gpus'][u]['port']
    ctl = control(w, u)
    require(read(ctl) == 'released' and not w.reg(port, '10') & 0x10, 'Unexpected isolation')
    for name in (b[:-1] + '1', b):
        snapshot = live.checked_tree(w, unloaded=not loaded)
        if name not in snapshot:
            continue
        path = ROOT / name
        require(name in children(port) and str(path.resolve()) == w.e['pci'][name]['path'],
                'Changed target before detach')
        if (path / 'driver').exists():
            require(loaded and name == b and (path / 'driver').resolve().name == 'nvidia',
                    'Unexpected driver on target')
            write(w, ROOT.parent / 'drivers/nvidia/unbind', b)
        require(not (path / 'driver').exists(), 'Endpoint busy')
        w.write(path / 'remove')
    live.checked_tree(w, unloaded=not loaded)
    require(not children(port), 'Unexpected port children')
    write(w, ctl, 'isolate')
    require(read(ctl) == 'isolated' and empty(w, port), 'Link did not isolate')


def recycle(w, u, loaded):
    require(not w.r.get('release_attempt') and not w.r.get('branch_reset_count'),
            'Recovery already attempted')
    w.r['hardware_recovery_started'] = True
    w.phase('recycling_gpu_port')
    detach(w, u, loaded)
    return release_once(w, u, loaded)


def retry_rebuilt(w):
    u = selected(w)
    if not u:
        return
    require(w.r.get('branch_reset_count') == 1 and not w.r.get('release_attempt'),
            'Missing or repeated switch reset')
    g = w.e['gpus'][u]
    present = live.checked_tree(w, unloaded=True)
    if g['bdf'] in present:
        return
    if not all(b in present and w.config_valid(b) for b in
               [w.plan['upstream'], w.plan['management'], *w.plan['ports']]):
        return
    # Lack of a rebuilt control or insufficient space must leave the
    # existing survivor/fence flow intact. Never force the port open.
    path = ROOT / g['port'] / 'lab_gpu_isolation'
    if read(path) == 'isolated' and empty(w, g['port']):
        release_once(w, u, loaded=False)


def recover_local(w, enrollment):
    """Idle-only endpoint hotplug, without tearing down the shared driver."""
    live.verify_idle(w)
    w.ensure_devices_idle()
    recover_endpoint(w, enrollment)


def recover_endpoint(w, enrollment, *, continuity=None):
    """Caller owns the attempt and proves exclusive access to the target."""
    from gpu_recovery import driver_losses
    u = selected(w)
    port = w.e['gpus'][u]['port']
    if continuity:
        continuity.check(w, 'before_detach')
    w.r['driver_preserved'] = True
    staged = recycle(w, u, loaded=True)
    failed = driver_losses(w, set() if staged else {u})
    if failed:
        require(failed == {u}, 'Unexpected losses after local release')
        if staged:
            if continuity:
                continuity.check(w, 'before_fence')
            detach(w, u, loaded=True)
        require(empty(w, port), 'Fence requires a closed port')
        sf.persist_pair(w, enrollment, drained=True, targets=[w.e['gpus'][u]['bdf']])
        w.r['disabled_ports'] = [port]
    expected = sorted(set(w.e['gpus']) - failed)
    if not failed and 'staged_bars' in w.r.get('release_attempt', {}):
        require('bound_bars' in w.r['release_attempt'], 'Returned GPU lacked BAR verification')
    w.r.update(failed_uuids=sorted(failed), expected_after_recovery=expected,
               live_recovered=not failed)
    live.checked_tree(w)
    require(sf.digest(w.e['peer_check']) == w.e['peer_sha256'], 'Peer checker changed')
    if continuity:
        continuity.prove(w, expected)
    w.validate(Path(__file__).with_name('roundtrip.py').read_text(), expected=expected,
               **({'independent': u} if continuity and not w.r.get('endpoint_scope') else {}))
    live.checked_tree(w)
    w.validate_isolations()
    if failed:
        require(empty(w, port), 'Isolation changed')
    w.save()
