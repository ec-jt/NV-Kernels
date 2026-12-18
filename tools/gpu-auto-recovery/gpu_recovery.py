"""Recover the largest verified set within one enrolled fault domain.

Called only while drained, with the maintenance lock and the attempt spent.
A missing endpoint never authorizes a reset of its upstream switch.
"""
import time
from pathlib import Path

import live_switch as live
import switch_fence as sf
from executor import ROOT, read
from switch_fence import require


def children(port):
    parent = (ROOT / port).resolve()
    return {p.name for p in ROOT.iterdir() if parent in p.resolve().parents}


def check_port(w, u):
    g = w.e['gpus'][u]
    port, bdf = g['port'], g['bdf']
    require(u in w.plan['quarantine_gpu_uuids'] and port in w.plan['ports'] and
            w.config_valid(port) and (ROOT / port).resolve().parent.name == w.plan['upstream']
            and (w.reg(port, '02') >> 4) & 15 == 6, 'Unverified downstream port')
    present = children(port)
    require(present <= {bdf, bdf[:-1] + '1'} and
            all(str((ROOT / b).resolve()) == w.e['pci'][b]['path'] and
                read(ROOT / b / 'vendor') == '0x10de' and
                not (ROOT / b / 'driver').exists() for b in present),
            'Unexpected child or driver on selected port')
    return port, present


def remove_children(w, u):
    port, present = check_port(w, u)
    for b in sorted(present, reverse=True):
        live.checked_tree(w, unloaded=True)
        require(b in check_port(w, u)[1], 'Child changed before removal')
        w.write(ROOT / b / 'remove')
    require(not children(port), 'Port still populated')


def reset_endpoint(w, u):
    """One secondary-bus reset. Never scan a down link or another bus."""
    g = w.e['gpus'][u]
    bdf = g['bdf']
    live.checked_tree(w, unloaded=True)
    port, _ = check_port(w, u)
    require(not w.r.get('branch_reset_count') and not w.reg(port, '10') & 0x10,
            'Repeated reset or disabled port')
    require(read(ROOT / port / 'resource') == w.e['pci'][port]['resource']
            and (ROOT / port / 'reset_subordinate').is_file(), 'Unverified reset allocation')
    w.phase('recovering_gpu_port')
    w.r['hardware_recovery_started'] = True
    w.save()
    remove_children(w, u)
    live.checked_tree(w, unloaded=True)
    w.r['branch_reset_count'] = 1
    w.save()
    try:
        w.write(ROOT / port / 'reset_subordinate')
    except RuntimeError:
        last = w.r['commands'][-1]
        if last.get('rc') != 1 or '[Errno 5]' not in last.get('err', ''):
            raise
        w.r['reset_io_error'] = True
        w.save()
    time.sleep(3)
    live.checked_tree(w, unloaded=True)
    width = read(ROOT / port / 'current_link_width')
    if width == '0':
        require(not children(port), 'Down link with live children')
        return
    require(not w.r.get('reset_io_error'), 'Reset I/O failure with a live link')
    require(width in ('1', '2', '4', '8', '12', '16', '32'), 'Unknown downstream width')
    with (ROOT / port / 'config').open('rb') as f:
        cfg = f.read(64)
    require(len(cfg) == 64 and bdf[:4] == port[:4] and
            cfg[0x19] == cfg[0x1a] == int(bdf[5:7], 16) != 0, 'Changed downstream bus')
    if not children(port):
        w.write(Path('/sys/class/pci_bus') / bdf[:7] / 'rescan')
    w.run(['udevadm', 'settle', '--timeout=30'], 35)
    live.checked_tree(w, unloaded=True)


def disable_failed_port(w, u):
    """Only the verified GPU's port. Preserve every other Link Control bit."""
    live.checked_tree(w, unloaded=True)
    port, _ = check_port(w, u)
    if not w.reg(port, '10') & 0x10:
        w.identity()
        w.run(['setpci', '-s', port, 'CAP_EXP+10.w=0010:0010'], 10)
        time.sleep(1)
    require(w.reg(port, '10') & 0x10, 'Link disable failed')
    remove_children(w, u)
    w.r.setdefault('disabled_ports', []).append(port)
    w.save()


def pci_losses(w):
    """A switch may return one valid GPU. Do not discard it with the other."""
    p, e = w.plan, w.e
    scope = set(p['quarantine_gpu_uuids'])
    present = live.checked_tree(w, unloaded=True)
    infrastructure = [p['upstream'], p['management']] + p['ports']
    if any(b not in present or sf.unreachable(b) for b in infrastructure):
        require(p['action'] == 'recover_switch', 'Unexpected loss above the selected GPU')
        return scope
    require(all(w.config_valid(b) for b in infrastructure), 'Ambiguous switch state')
    missing = set()
    for u in scope:
        g = e['gpus'][u]
        b = g['bdf']
        if b not in present or sf.unreachable(b):
            missing.add(u)
        else:
            require(w.config_valid(b) and read(ROOT / b / 'driver_override') in ('', '(null)'),
                    'Unexpected endpoint or existing operator fence')
    w.resource_check({u: g for u, g in e['gpus'].items() if u not in missing})
    return missing


def fence(w, enrollment, failed):
    scope = set(w.plan['quarantine_gpu_uuids'])
    require(failed and failed <= scope, 'Invalid GPU fence')
    live.checked_tree(w, unloaded=True)
    targets = sorted(w.e['gpus'][u]['bdf'] for u in failed)
    sf.persist_pair(w, enrollment, drained=True, targets=targets)
    # A whole lost switch may have no reachable ports. Its endpoint overrides
    # and durable boot marker already cover the pair.
    if len(failed) == 1:
        disable_failed_port(w, next(iter(failed)))


def driver_losses(w, already_offline):
    gpus = w.gpu()
    expected = w.e['gpus']
    scope = set(w.plan['quarantine_gpu_uuids'])
    require(set(expected) - scope <= set(gpus) <= set(expected) - already_offline,
            'Unexpected GPU population after reload')
    losses = set(expected) - set(gpus)
    for u, g in gpus.items():
        require(g['bdf'] == expected[u]['bdf'], 'Moved GPU after reload')
        if g['action'] != 'None' or g['width'] < expected[u]['width']:
            require(u in scope and g['action'] in ('Reset', 'Reboot'),
                    'Unrelated recovery action or degraded link')
            losses.add(u)
    return losses


def recover_devices(w, enrollment, block):
    p, e = w.plan, w.e
    if p['action'] == 'recover_gpu':
        u = p['quarantine_gpu_uuids'][0]
        # For an electrically present device, rebuilding the driver is the
        # first recovery attempt. An inaccessible endpoint needs a port reset.
        if e['switch_fence'].get('reversible_port') == e['gpus'][u]['port']:
            from reversible import recycle
            recycle(w, u, loaded=False)
        elif sf.unreachable(e['gpus'][u]['bdf']):
            reset_endpoint(w, u)
    else:
        require(p['action'] == 'recover_switch', 'Unknown recovery action')
        live.rebuild(w)
        if e['switch_fence'].get('reversible_port'):
            from reversible import retry_rebuilt
            retry_rebuilt(w)
    failed = pci_losses(w)
    if failed:
        fence(w, enrollment, failed)
    w.load_driver(block)
    losses = driver_losses(w, failed)
    if losses != failed:
        # PCI configuration returned but the driver still rejected a member.
        # There is no second reset. Only expand this attempt's own marker.
        w.ensure_devices_idle()
        block = w.unload_driver()
        fence(w, enrollment, losses)
        w.load_driver(block)
        failed = losses
    expected = sorted(set(e['gpus']) - failed)
    require(expected, 'No healthy survivor')
    w.r.update(failed_uuids=sorted(failed), expected_after_recovery=expected,
               live_recovered=not failed)
    w.save()
    live.checked_tree(w)
    require(sf.digest(e['peer_check']) == e['peer_sha256'], 'Peer checker changed')
    w.validate(Path(__file__).with_name('roundtrip.py').read_text(), expected=expected)
    present = live.checked_tree(w)
    w.validate_isolations()
    if e['switch_fence'].get('auto_rearm'):
        import auto_rearm
        import json
        auto_rearm.check_pins(e)
        auto_rearm.verify_marker(json.loads(enrollment.read_text()), enrollment,
                                 set(e.get('offline', {})) | failed)
    for port in w.r.get('disabled_ports', []):
        require(not children(port) and w.reg(port, '10') & 0x10, 'Lost port isolation')
    for u in failed:
        b = e['gpus'][u]['bdf']
        require(b not in present or (read(ROOT / b / 'driver_override') == sf.FENCE and
                                     not (ROOT / b / 'driver').exists()), 'Fence lost')
    w.save()
