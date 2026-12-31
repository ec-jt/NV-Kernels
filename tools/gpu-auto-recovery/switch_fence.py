"""Opt-in SISC recovery for proven switch and GPU faults.

The enrolled tree is the authority for membership. An incident can select a
tree, never supply a PCI write address. Only live_first permits a managed drain.
"""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from executor import BDF, ROOT, STATE, atomic, pci, read

MARKER = STATE / 'switch-fence.json'
FENCE = 'fenced-none'
SIZING = 'lab-gpu-sizing'
PCI_FIELDS = ('path', 'vendor', 'device', 'class')
DPC = re.compile(r'pcieport (\S+): DPC: containment.*ERR_FATAL received from (\S+)')
LOCAL_DPC = re.compile(
    r'pcieport (\S+): DPC: containment event, status:0x[0-9a-fA-F]{4}: '
    r'(?:unmasked uncorrectable error|software trigger) detected$')
XID = re.compile(r'Xid \(PCI:([0-9a-fA-F:]+)\):\s*79\b')
CONFIG_LOSS = 'switch_config_lost'
ROOT_CONFIG_LOSS = 'root_dpc_switch_config_lost'
ROOT_DPC = 'pcieport {}: DPC: containment event, status:0x1f01: unmasked uncorrectable error detected'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_files(spec):
    for section in ('pinned_files', 'sisc_dropins'):
        for path, expected in spec.get(section, {}).items():
            require(digest(path) == expected, 'Changed switch fence dependency: ' + path)


def check_retained(spec, active, snapshot):
    """Existing SISC boot fences are separate from link-disable isolations."""
    retained = spec.get('retained', {})
    check_files(spec)
    if not retained:
        return
    require(len(retained) == 2 and len({x['uuid'] for x in retained.values()}) == 2,
            'Expected one retained pair')
    require(len({x['root'] for x in retained.values()}) == 1, 'Mixed retained roots')
    for bdf, old in retained.items():
        require(BDF.fullmatch(bdf) and old['uuid'] not in active and
                old['root'] not in {g['root_port'] for g in active.values()},
                'Retained branch overlaps live enrollment')
        if bdf not in snapshot:
            require(not (ROOT / bdf).exists(), 'Unstable retained address')
            continue
        p = snapshot[bdf]
        require(all(p[k] == old[k] for k in PCI_FIELDS) and p['vendor'] == '0x10de'
                and ('/' + old['root'] + '/') in p['path'] and p['driver'] is None
                and read(ROOT / bdf / 'driver_override') == FENCE,
                'Existing SISC fence missing or changed: ' + bdf)


def validate_branches(e):
    """A GPU beside a verified isolated port cannot authorize a switch reset."""
    for pair in e['switch_fence'].get('managed_pairs', []):
        require(per_gpu(e) and len(pair) == 2 and pair == sorted(set(pair))
                and set(pair) <= set(e['gpus'])
                and len({e['gpus'][u]['root_port'] for u in pair}) == 1,
                'Invalid managed GPU pair')
    for root in {g['root_port'] for g in e['gpus'].values()}:
        group = [(u, g) for u, g in e['gpus'].items() if g['root_port'] == root]
        if len(group) != 1:
            branch(e, root, inventory_only=True)
            continue
        u, g = group[0]
        p = e['ports'][g['port']]
        up, mgmt = p['upstream'], p['management']
        rows = {b: row for b, row in e['pci'].items() if '/' + root + '/' in row['path']}
        # Executor.validate_isolations independently checks link disable and
        # absence of children at enrollment, arm and before an attempt.
        isolated = [item for item in e.get('isolated_connections', [])
                    if item['port'] in rows and item['path'] == rows[item['port']]['path']]
        if per_gpu(e):
            isolated.extend(item for item in e['switch_fence'].get('empty_ports', [])
                            if item['port'] in rows and item['path'] == rows[item['port']]['path'])
        require(len(isolated) == 1 and not p['eligible'] and p['gpu_uuid'] == u
                and p['root_port'] == root and isolated[0].get('gpu_uuid') not in e['gpus'],
                'Single active GPU requires verified sibling isolation')
        offline = isolated[0]['port']
        required = {g['port'], offline, up, mgmt, g['bdf']}
        audio = g['bdf'][:-1] + '1'
        require(len(required) == 5 and required <= set(rows) <= required | {audio},
                'Unexpected device on partially isolated switch')
        for b in (g['port'], offline, up, mgmt):
            row = rows[b]
            require(row['vendor'] == '0x11f8' and row['device'] == '0x4052'
                    and row['class'] == ('0x058000' if b == mgmt else '0x060400')
                    and Path(row['path']).parent.name == (root if b in (up, mgmt) else up),
                    'Unexpected isolated switch path')
        for b in {audio, g['bdf']} & set(rows):
            row = rows[b]
            require(row['vendor'] == '0x10de' and Path(row['path']).parent.name == g['port']
                    and row['class'] in (('0x040300',) if b == audio else ('0x030000', '0x030200')),
                    'Unexpected endpoint beside isolation')


def branch(e, root, *, inventory_only=False):
    """Derive the pair solely from one previously verified GPU-only switch."""
    pair = {u: g for u, g in e['gpus'].items() if g['root_port'] == root}
    reduced = per_gpu(e) and e['switch_fence'].get('auto_rearm') is True
    # The last pair can still handle a single loss. It cannot reset as a
    # whole unless another live GPU will remain outside the reset scope.
    enough = len(e['gpus']) >= 4 or (reduced and (inventory_only or len(e['gpus']) > 2))
    require(len(pair) == 2 and enough, 'No complete pair or no survivors')
    devices = {g['bdf'] for g in pair.values()}
    ports = {g['port'] for g in pair.values()}
    require(len(ports) == len(devices) == 2, 'Duplicate port or GPU')
    paths = set()
    for u, g in pair.items():
        p = e['ports'][g['port']]
        require(p['eligible'] and p['gpu_uuid'] == u and p['root_port'] == root
                and p['baseline_link_width'] > 0, 'Unverified pair')
        paths.add((p['upstream'], p['management']))
    require(len(paths) == 1, 'Different switches')
    up, mgmt = paths.pop()
    required = {up, mgmt} | ports | devices
    require(len(required) == 6 and all(BDF.fullmatch(b) for b in required | {root}),
            'Invalid switch topology')
    rows = {b: d for b, d in e['pci'].items() if '/' + root + '/' in d['path']}
    allowed = required | {b[:-1] + '1' for b in devices}
    require(required <= set(rows) <= allowed, 'Non-GPU device in branch')
    for b in ports | {up, mgmt}:
        p = rows[b]
        require(p['vendor'] == '0x11f8' and p['device'] == '0x4052' and
                p['class'] == ('0x058000' if b == mgmt else '0x060400') and
                Path(p['path']).parent.name == (up if b in ports else root),
                'Switch path mismatch')
    for g in pair.values():
        b = g['bdf']
        row = rows[b]
        require(row['vendor'] == '0x10de' and row['class'] in ('0x030000', '0x030200')
                and row['path'] == rows[g['port']]['path'] + '/' + b,
                'GPU path mismatch')
    for b in set(rows) - required:
        require(rows[b]['vendor'] == '0x10de' and rows[b]['class'] == '0x040300',
                'Unexpected secondary device')
    action = 'recover_switch' if e['switch_fence'].get('live_first') is True else 'fence_switch'
    return dict(action=action, root_port=root, upstream=up, management=mgmt,
                ports=sorted(ports), quarantine_gpu_bdfs=sorted(devices),
                quarantine_gpu_uuids=sorted(pair), expected_survivors=sorted(set(e['gpus']) - set(pair)),
                attempt_limit=1, allow_automatic_reboot=False)


def per_gpu(e):
    spec = e.get('switch_fence', {})
    return spec.get('live_first') is True and spec.get('per_gpu') is True


def single_plan(e, uuid, fault):
    """Only the enrolled downstream port may be reset for a single GPU."""
    require(per_gpu(e) and fault in ('missing', 'Reset', 'Reboot'), 'No single GPU permission')
    validate_branches(e)
    g = e['gpus'][uuid]
    port, bdf, root = g['port'], g['bdf'], g['root_port']
    p = e['ports'][port]
    require(len(e['gpus']) > 1 and p['gpu_uuid'] == uuid and p['baseline_link_width'] > 0
            and all(BDF.fullmatch(b) for b in (bdf, port, root, p['upstream'], p['management'])),
            'Invalid GPU mapping')
    require(e['pci'][bdf]['path'] == e['pci'][port]['path'] + '/' + bdf,
            'GPU is not under registered port')
    return dict(action='recover_gpu', fault=fault, root_port=root, upstream=p['upstream'],
                management=p['management'], ports=[port], quarantine_gpu_bdfs=[bdf],
                quarantine_gpu_uuids=[uuid], expected_survivors=sorted(set(e['gpus']) - {uuid}),
                attempt_limit=1, allow_automatic_reboot=False)


def config_loss_plan(e, root):
    p = branch(e, root)
    require(per_gpu(e) and e['switch_fence'].get('branch_rebuild') is True
            and e['switch_fence'].get('auto_rearm') is True
            and len(e['gpus']) == 8 and not e.get('offline')
            and e['switch_fence'].get('guarded_ports') == sorted(e['ports']),
            'Switch configuration loss requires a fully guarded enrollment')
    return dict(p, evidence=CONFIG_LOSS)


def expected_branch(e, plan):
    if plan.get('evidence') in (CONFIG_LOSS, ROOT_CONFIG_LOSS):
        return dict(config_loss_plan(e, plan['root_port']), evidence=plan['evidence'])
    return branch(e, plan['root_port'])


def root_loss_capture(e, p, incident, now):
    """Correlate a fresh NVML pair with one root DPC after both Xids.

    Only this evidence path can look back through a full 60 s NVML period
    plus sampling delay. Never extend the authorization or other plans.
    None delegates to the existing downstream and no-DPC classifiers.
    """
    stamp, root = incident['captured_at'], p['root_port']
    start = max(e['armed_at'], stamp - 90, now - 180)
    boot = e['boot'].replace('-', '')
    targets = {u: e['gpus'][u]['bdf'] for u in p['quarantine_gpu_uuids']}
    trigger = incident.get('trigger', [])
    missing = [v for v in trigger if v.get('kind') == 'gpu_missing_from_nvml']
    if len(missing) != 2:
        return None

    def current(v):
        return str(v.get('boot', '')).replace('-', '') == boot

    events = []
    for v in trigger + incident.get('recent_events', []):
        if not current(v):
            continue
        ts = int(v['realtime_us']) / 1e6 if v.get('realtime_us') else v.get('time', 0)
        if start <= ts <= stamp:
            events.append((ts, v))
    dpc = ROOT_DPC.format(root)
    times = {t for t, v in events if v.get('kind') == 'kernel' and v.get('message') == dpc}
    if not times or any(v.get('kind') == 'kernel' and 'DPC: containment' in v.get('message', '')
                        and v['message'] != dpc for _, v in events):
        return None
    require(len(times) == 1 and all(current(v) and stamp - 5 <= v.get('time', 0) <= stamp
                                   for v in missing) and
            {v.get('uuid'): v.get('bdf') for v in missing} == targets,
            'Ambiguous root DPC or missing pair trigger')
    parent, = times
    require(incident['gpu_after'].get('truncated') is False and
            all(g.get('recovery_action') == 'None' for g in incident['gpu_after']['gpus'].values()),
            'Incomplete or unhealthy survivor snapshot')
    for b in {port['management'] for port in e['ports'].values()}:
        status = incident.get('switch_status_after', {}).get(b, {}).get('status', {})
        failed = b == p['management']
        require(status.get('truncated') is False and status.get('rc') == int(failed) and
                (not failed or 'Input/output error' in status.get('err', '')),
                'Expected one failed Switchtec mailbox')

    xids, bridges, timeouts = set(), set(), set()
    tree = {p['upstream'], *p['ports']}
    children = {e['gpus'][u]['port']: b for u, b in targets.items()}
    children[p['upstream']] = p['ports'][0]
    allowed = tree | set(targets.values()) | {root, p['management']}
    allowed.update(b[:-1] + '1' for b in targets.values())
    for t, v in events:
        kind, b = v.get('kind'), v.get('bdf')
        if kind == 'kernel':
            msg = v.get('message', '')
            if msg == dpc or msg == f'pcieport {root}: AER: device recovery failed':
                continue
            if 'AER:' in msg or 'GPU has fallen off the bus' in msg:
                addresses = re.findall(r'\b[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]\b', msg.lower())
                require(set(addresses) <= allowed, 'Unrelated PCI error or lost GPU')
            if 'Xid' in msg:
                m = re.fullmatch(r'NVRM: Xid \(PCI:([0-9a-fA-F:]+)\): (79, GPU has fallen off the bus\.'
                                 r'|154, GPU recovery action changed from 0x0 \(None\) to 0x1 \(PF FLR\))', msg)
                require(m and m[1].lower() + '.0' in targets.values(), 'Conflicting Xid')
                if m[2].startswith('79,'):
                    xids.add((t, m[1].lower() + '.0'))
            require(not re.search(r'LAB_REBOOT required=1|ERR_FATAL|Surprise[ _]?Down|Uncorrected|'
                                  r'UVM.*fatal|OS Reboot|device recovery failed|GPU reset required|'
                                  r'RmInitAdapter.*fail|Link Down|Card not present', msg, re.I),
                    'Another kernel fault during root DPC')
        elif kind == 'bridge_bus_numbers_changed':
            before = v.get('before')
            require(b in tree and t >= parent and before and len(before) == 3 and
                    before[0] == int(b[5:7], 16) and
                    0 < before[1] == int(children[b][5:7], 16) <= before[2] < 256 and
                    v.get('after') == ([0, 0, 0] if b == p['upstream'] else [255] * 3),
                    'Unexpected bridge transition')
            bridges.add(b)
        elif kind == 'aer_increase' and v.get('severe'):
            counter = (v.get('file'), v.get('counter'))
            require(b == root and t >= parent and v.get('delta') == 1 and
                    0 <= v.get('before', -1) == v.get('after', 0) - 1 and counter in (
                    ('aer_dev_fatal', 'CmpltTO'), ('aer_dev_fatal', 'TOTAL_ERR_FATAL'),
                    ('aer_rootport_total_err_fatal', 'total')), 'Conflicting PCIe counters')
            if counter == ('aer_dev_fatal', 'CmpltTO'):
                timeouts.add(t)
        elif kind == 'gpu_missing_from_nvml':
            require(v in missing, 'Unrelated missing device')
        elif kind in ('device_disappeared', 'counter_epoch_changed', 'gpu_recovery_requested',
                      'nvml_inventory_unknown') or v.get('severe'):
            require(kind == 'link_width_changed' and b in tree | set(targets.values()),
                    'Competing hardware event')
    require(len(xids) == 2 and {b for _, b in xids} == set(targets.values()) and
            bridges == tree and len(timeouts) == 1, 'Incomplete root DPC or switch reset evidence')
    first, second = sorted(t for t, _ in xids)
    require(0 <= second - first <= 3 and 0 <= parent - second <= 1 and
            parent <= min(v['time'] for v in missing), 'Xids outside root DPC sequence')
    return dict(config_loss_plan(e, root), evidence=ROOT_CONFIG_LOSS)


def config_loss_capture(e, p, incident, xid_events):
    """An intact uplink can hide a switch reset. Never infer one from Xids alone."""
    if len(xid_events) != 2:
        return False
    first, last = sorted(t for _, t in xid_events)
    stamp = incident['captured_at']
    if last - first > .5 or not stamp - 15 <= first <= last <= stamp:
        return False
    # Require both losses in this trigger. Context from the event ring alone
    # must never promote a later unrelated incident to a branch operation.
    trigger_ids = {(b.lower() + '.0', int(v['realtime_us']) / 1e6)
                   for v in incident.get('trigger', [])
                   if v.get('kind') == 'kernel' and v.get('realtime_us')
                   and str(v.get('boot', '')).replace('-', '') == e['boot'].replace('-', '')
                   for b in XID.findall(v.get('message', ''))}
    if trigger_ids != xid_events:
        return False
    switches = incident.get('switch_status_after', {})
    for b in {port['management'] for port in e['ports'].values()}:
        status = switches.get(b, {}).get('status', {})
        if status.get('truncated') is not False or status.get('rc') != int(b == p['management']):
            return False

    def details(b):
        row = incident.get('pci_details_after', {}).get(b, {})
        out = row.get('out', '')
        if (row.get('rc') == 0 and row.get('truncated') is False
                and isinstance(out, str) and out.startswith(b + ' ')):
            return out
        return ''

    root, up = details(p['root_port']), details(p['upstream'])
    link = r'LnkSta:\s+Speed 16GT/s \(ok\), Width x16 \(ok\)'
    return bool(re.search(link, root) and re.search(link, up)
                and re.search(r'DpcSta:\s+Trigger- .*RPBusy-', root)
                and re.search(r'UESta:.*\bSDES-', root)
                and 'Bus: primary=00, secondary=00, subordinate=00,' in up
                and 'Control: I/O- Mem- BusMaster-' in up
                and all('!!! Unknown header type 7f' in details(b)
                        for b in p['ports'] + p['quarantine_gpu_bdfs']))


def sampled_surprise_down(e, incident, uuid, now):
    """A sampler can capture SDES before the journal or heavy NVML poll.

    Prove the transition from the two adjacent samples and the independent
    RM/PCI witness. Never promote a steady-state missing link or an RxErr.
    Live identity, closed admission and exclusive ownership are checked again
    by endpoint_recovery before consuming the attempt.
    """
    if e['switch_fence'].get('runtime_ports') is not True:
        return False
    from branch_recovery import domains, healthy
    try:
        gpu = e['gpus'][uuid]
        b, port = gpu['bdf'], gpu['port']
        if port not in e['switch_fence']['guarded_ports']:
            return False
        stamp = incident['captured_at']
        old, new = incident['before'][-2:]
        if not (old['boot'] == new['boot'] == e['boot'] and
                max(e['armed_at'], stamp - 45) <= old['time'] < new['time'] <= stamp <= now
                and stamp - new['time'] <= 5 and now - new['time'] <= 180 and
                int(old['pci'][port]['current_link_width']) == gpu['width'] > 0 and
                int(new['pci'][port]['current_link_width']) == 0):
            return False
        previous, current = (domains(sample['loss_domains']) for sample in (old, new))
        if not (set(previous) == set(current) == {v['bdf'] for v in e['gpus'].values()}
                and all(healthy(row) and row[0] == current[key][0]
                        for key, row in previous.items())
                and current[b][1::2] == (3, 2)
                and all(healthy(row) for key, row in current.items() if key != b)):
            return False
        sdes = down = 0
        for event in incident['trigger']:
            if not event.get('severe'):
                continue
            if event['boot'] != e['boot'] or not new['time'] <= event['time'] <= stamp:
                return False
            addr = event['bdf']
            if event['kind'] == 'aer_increase' and addr == port:
                if (event['file'] != 'aer_dev_fatal' or
                        event['counter'] not in ('SDES', 'TOTAL_ERR_FATAL') or
                        event['after'] - event['before'] != 1 or event['delta'] != 1):
                    return False
                sdes += event['counter'] == 'SDES'
            elif event['kind'] == 'link_width_changed' and addr == port:
                if event['before'] != gpu['width'] or event['after'] != 0:
                    return False
                down += 1
            elif not (event['kind'] == 'link_width_changed' and addr in (b, b[:-1] + '1')
                      and event['after'] in (0, 63)):
                return False
        return sdes == down == 1
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def select(e, incident, now):
    """Called after policy's host, boot, heartbeat, budget and age checks."""
    def skip(reason):
        return dict(action='ignore', reason=reason)

    snap = incident.get('gpu_after', {})
    if incident.get('manual') or snap.get('rc') != 0 or snap.get('truncated'):
        return skip('No reliable automatic GPU snapshot')
    visible = snap.get('gpus', {})
    lost = set(e['gpus']) - set(visible)
    if not visible or set(visible) - set(e['gpus']):
        return skip('Unverified GPU inventory')
    if any(g.get('bdf') != e['gpus'][u]['bdf'] for u, g in visible.items()):
        return skip('Survivor identity changed')
    requested = {u: g['recovery_action'] for u, g in visible.items()
                 if g.get('recovery_action') in ('Reset', 'Reboot')}
    single = per_gpu(e) and (len(lost) == 1 or (not lost and len(requested) == 1))
    try:
        if single:
            uuid = next(iter(lost or requested))
            fault = 'missing' if lost else requested[uuid]
            plan = single_plan(e, uuid, fault)
        elif len(lost) == 2:
            roots = {e['gpus'][u]['root_port'] for u in lost}
            if len(roots) != 1:
                return skip('Loss spans different roots')
            plan = branch(e, roots.pop())
            if set(plan['quarantine_gpu_uuids']) != lost:
                return skip('Loss does not match enrolled pair')
            if e['switch_fence'].get('branch_rebuild') is True:
                try:
                    confirmed = root_loss_capture(e, plan, incident, now)
                except (KeyError, TypeError, ValueError) as exc:
                    return dict(action='hold', reason=str(exc))
                if confirmed:
                    return confirmed
        else:
            return skip('No unambiguous enrolled GPU fault')
    except (KeyError, ValueError) as exc:
        return skip(str(exc))
    stamp = incident['captured_at']
    up, mgmt = plan['upstream'], plan['management']
    targets = set(plan['quarantine_gpu_bdfs'])
    root = plan['root_port']
    lost_paths = set()
    vanished = set()
    sources = set()
    contained = set()
    local_events, root_events, xid_events = set(), set(), set()
    xids = set()
    reports = set()
    other_fault = False
    for v in incident.get('trigger', []) + incident.get('recent_events', []):
        if str(v.get('boot', '')).replace('-', '') != e['boot'].replace('-', ''):
            continue
        ts = int(v['realtime_us']) / 1e6 if v.get('realtime_us') else v.get('time', 0)
        # The hardware sampler can lag the kernel message by a full 15 s cycle.
        if not max(e['armed_at'], stamp - 45, now - 180) <= ts <= min(now, stamp + 5):
            continue
        if v.get('kind') == 'kernel':
            msg = v.get('message', '')
            if re.search(r'ERR_FATAL|Surprise[ _]?Down|Uncorrected|UVM.*fatal|OS Reboot|'
                         r'device recovery failed|GPU reset required', msg, re.I) or (
                    'NVRM: Xid' in msg and not XID.search(msg) and
                    not any(f'Xid (PCI:{b[:-2]}): 154,' in msg and msg.endswith('(PF FLR)')
                            for b in targets)):
                other_fault = True
            if e['switch_fence'].get('branch_rebuild') and 'LAB_REBOOT required=1' in msg:
                return dict(action='hold', reason='NVIDIA requested OS reboot')
            if 'DPC: containment' in msg:
                m = DPC.search(msg)
                local = LOCAL_DPC.fullmatch(msg)
                selected = e['switch_fence'].get('reversible_port')
                guarded = e['switch_fence'].get('guarded_ports', [])
                if (local and local[1].lower() in plan['ports'] and
                        (local[1].lower() == selected or local[1].lower() in guarded)):
                    selected = local[1].lower()
                    contained.add(selected)
                    local_events.add((ts, msg))
                elif local and not single and msg == ROOT_DPC.format(root):
                    # No explicit forwarded ERR_FATAL source. This indication
                    # alone cannot authorize a reset, even with a missing pair.
                    root_events.add(ts)
                elif m and m[1].lower() == root:
                    sources.add(m[2].lower())
                else:
                    return skip('Unrelated or ambiguous containment')
            for b in XID.findall(msg):
                xids.add(b.lower() + '.0')
                xid_events.add((b.lower() + '.0', ts))
        elif v.get('kind') == 'aer_increase' and v.get('severe'):
            other_fault = True
        elif v.get('kind') in ('gpu_missing_from_nvml', 'gpu_recovery_requested'):
            u = v.get('uuid')
            if (v['kind'] == 'gpu_missing_from_nvml' and u in e.get('offline', {})
                    and e['offline'][u]['bdf'] == v.get('bdf')):
                continue
            if u not in e['gpus'] or e['gpus'][u]['bdf'] != v.get('bdf'):
                return skip('Conflicting GPU report')
            reports.add((u, 'missing' if v['kind'] == 'gpu_missing_from_nvml' else v.get('action')))
        elif v.get('kind') == 'device_disappeared':
            vanished.add(v['bdf'])
        elif (v.get('kind') == 'bridge_bus_numbers_changed'
              and v.get('after') in ([0, 0, 0], [255, 255, 255])):
            lost_paths.add(v['bdf'])
    # Local DPC is not proof of a lost GPU. Require a fresh, independent
    # NVML, Xid or disappearance report, just as for other single faults.
    if contained and single and sources:
        return skip('Containment reached the root')
    topology_lost = (up in lost_paths and set(plan['ports']) <= lost_paths | vanished)
    disappeared = {up, mgmt} | targets | set(plan['ports'])
    if sources - ({up, mgmt, root} | set(plan['ports'])) or xids - targets:
        return skip('Conflicting fault source')
    if (vanished | lost_paths) - {b for b, row in e['pci'].items() if '/' + root + '/' in row['path']}:
        return skip('Another PCI path disappeared')
    if any(a == 'missing' and u not in lost for u, a in reports):
        return skip('Conflicting GPU loss')
    if single:
        if e['switch_fence'].get('downstream_rebuild') is True and (
                fault != 'missing' or requested or sources or
                any(g.get('recovery_action') != 'None' for g in visible.values())):
            return dict(action='hold', reason='Need one missing GPU and healthy, contained survivors')
        bdf, port = plan['quarantine_gpu_bdfs'][0], plan['ports'][0]
        if sources - {port} or lost_paths or vanished - {bdf, bdf[:-1] + '1'}:
            return skip('Fault extends beyond the selected port')
        if fault == 'missing':
            if not (xids or sources or bdf in vanished or (uuid, fault) in reports):
                if requested or not sampled_surprise_down(e, incident, uuid, now):
                    return skip('Missing GPU without corroboration')
        elif (uuid, fault) not in reports or any(u != uuid for u, _ in reports):
            return skip('Uncorroborated or ambiguous recovery action')
        return plan
    status = incident.get('switch_status_after', {}).get(mgmt, {}).get('status', {})
    mailbox_lost = status.get('rc') == 1 and 'Input/output error' in status.get('err', '')
    if e['switch_fence'].get('branch_rebuild') is True:
        if (xids != targets or not mailbox_lost or status.get('truncated')
                or len(contained) > 1 or (sources and contained and sources != contained)
                or any(g.get('recovery_action') != 'None' for g in visible.values())
                or any(a not in ('missing', 'None') for _, a in reports)):
            return dict(action='hold', reason='Branch reconstruction requires two Xid 79 losses, '
                        'failed mailbox and healthy survivors')
        if not root_events and not sources and not contained:
            if (not other_fault and not vanished and not (lost_paths - {up, *plan['ports']})
                    and all(u in lost and a == 'missing' for u, a in reports)
                    and config_loss_capture(e, plan, incident, xid_events)):
                try:
                    return config_loss_plan(e, root)
                except ValueError as exc:
                    return dict(action='hold', reason=str(exc))
            return dict(action='hold', reason='No corroborated root event or switch configuration loss')
        if not (root_events or len(sources) == 1 and sources <= set(plan['ports'])):
            return dict(action='hold', reason='Unverified branch containment source')
    if root_events:
        # Deduplicate overlap between trigger and recent_events. Match the
        # observed local hardware DPC followed by a second root DPC, without
        # interpreting a status word as a PCI transaction or a source ID.
        if (len(root_events) != 1 or len(local_events) != 1 or sources
                or not mailbox_lost or status.get('truncated')
                or xids != targets or len(xid_events) != len(targets)
                or any(g.get('recovery_action') != 'None' for g in visible.values())
                or any(a != 'missing' or u not in lost for u, a in reports)):
            return skip('Unrelated or ambiguous containment')
        if len(contained) != 1:
            return skip('Ambiguous downstream ports')
        start, msg = next(iter(local_events))
        parent = next(iter(root_events))
        selected, = contained
        if (msg != f'pcieport {selected}: DPC: containment event, status:0x0021: '
                   'unmasked uncorrectable error detected'
                or not 0 < parent - start <= 0.5
                or not all(0 <= t - parent <= 2 for _, t in xid_events)):
            return skip('Unrelated or ambiguous containment')
        # branch() has checked both UUIDs, the GPU-only topology and every
        # device on it. Reuse the enrolled pair policy, never an endpoint plan.
        return plan
    endpoints = per_gpu(e) and all(
        e['gpus'][u]['bdf'] in vanished or (u, 'missing') in reports for u in lost)
    if not (disappeared <= vanished or endpoints or
            (sources and (topology_lost or (mailbox_lost and xids == targets))) or
            (topology_lost and mailbox_lost)):
        return skip('No corroborated switch loss')
    return plan


def check_tree(e, plan, snapshot, *, sizing=False):
    root = plan['root_port']
    expected = (single_plan(e, plan['quarantine_gpu_uuids'][0], plan['fault'])
                if plan['action'] == 'recover_gpu' else expected_branch(e, plan))
    require(expected == plan, 'Plan differs from verified enrollment')
    require(root in snapshot, 'Root port missing')
    for b, row in snapshot.items():
        if (b == root or '/' + root + '/' in row['path'] or
                '/' + root + '/' in e['pci'].get(b, {}).get('path', '')):
            require(b in e['pci'] and all(row[k] == e['pci'][b][k] for k in PCI_FIELDS),
                    'Changed PCI identity or branch contents: ' + b)
    for b in plan['quarantine_gpu_bdfs']:
        if b in snapshot:
            allowed = ('', '(null)', SIZING) if sizing else ('', '(null)', FENCE)
            require(snapshot[b]['driver'] in (None, 'nvidia')
                    and read(ROOT / b / 'driver_override') in allowed,
                    'Unexpected target binding: ' + b)


def unreachable(bdf):
    path = ROOT / bdf
    if not path.exists():
        return True
    # An ordinary read error, short read or transient timeout is not proof.
    with (path / 'config').open('rb') as f:
        data = f.read(32)
    return len(data) == 32 and data[:4] == b'\xff' * 4


def confirm(worker, plan):
    worker.identity()
    e = worker.e
    snapshot = pci()
    check_retained(e['switch_fence'], e['gpus'], snapshot)
    check_tree(e, plan, snapshot)
    if per_gpu(e):
        require(all(b not in snapshot or read(ROOT / b / 'driver_override') in ('', '(null)')
                    for b in plan['quarantine_gpu_bdfs']), 'Target under operator override')
    gpus = worker.gpu()
    single = plan['action'] == 'recover_gpu'
    expected = set(e['gpus'] if single and plan['fault'] != 'missing' else plan['expected_survivors'])
    require(set(gpus) == expected and all(g['bdf'] == e['gpus'][u]['bdf']
                                          for u, g in gpus.items()), 'Live UUIDs differ from incident')
    if single:
        uuid = plan['quarantine_gpu_uuids'][0]
        bdf, port = plan['quarantine_gpu_bdfs'][0], plan['ports'][0]
        require(all(worker.config_valid(b) for b in (plan['root_port'], plan['upstream'],
                                                     plan['management'], port)),
                'Upstream fault cannot authorize an endpoint reset')
        require((worker.reg(port, '02') >> 4) & 15 == 6 and not worker.reg(port, '10') & 0x10,
                'Expected an enabled downstream port')
        if plan['fault'] == 'missing':
            if unreachable(bdf):
                require((ROOT / port / 'reset_subordinate').is_file(),
                        'No downstream reset available')
            else:
                require(worker.config_valid(bdf) and snapshot[bdf]['driver'] in (None, 'nvidia')
                        and read(ROOT / bdf / 'driver_override') in ('', '(null)'),
                        'Indeterminate or operator-fenced device')
        else:
            require(gpus[uuid]['action'] == plan['fault'] and worker.config_valid(bdf)
                    and all(gpus[u]['action'] == 'None' for u in expected - {uuid}),
                    'GPU recovery request cleared or spread')
    else:
        if plan['action'] == 'recover_switch':
            require(all(g.get('action') == 'None' and g.get('width', 0) >= e['gpus'][u]['width']
                        for u, g in gpus.items()), 'Survivor health or link width changed')
        confirm_pair(worker, plan)
    return gpus


def confirm_pair(worker, plan):
    require(all(unreachable(b) for b in plan['quarantine_gpu_bdfs']),
            'Both endpoints must remain inaccessible')
    require(all(unreachable(b) or (per_gpu(worker.e) and worker.config_valid(b))
                for b in plan['ports']), 'Indeterminate downstream port state')


def apply_pair(e, plan, boot=False, *, targets=None):
    """Pin every selected position before unbinding any selected endpoint."""
    if targets is None:
        targets = plan['quarantine_gpu_bdfs']
    require(targets and set(targets) <= set(plan['quarantine_gpu_bdfs']), 'Fence outside plan')
    for phase in ('pin', 'unbind', 'verify'):
        snapshot = pci()
        check_tree(e, plan, snapshot)
        for b in targets:
            p = ROOT / b
            if b not in snapshot:
                require(not p.exists(), 'Endpoint reappeared mid-fence')
                continue
            require(str(p.resolve()) == e['pci'][b]['path'], 'Endpoint path changed')
            if not boot:
                require(unreachable(b), 'Endpoint recovered mid-fence')
            if phase == 'pin':
                (p / 'driver_override').write_text(FENCE + '\n')
                continue
            require(read(p / 'driver_override') == FENCE, 'Fence did not stick')
            if phase == 'unbind' and (p / 'driver').exists():
                require((p / 'driver').resolve().name == 'nvidia', 'Driver changed')
                (p / 'driver' / 'unbind').write_text(b + '\n')
            if phase == 'verify':
                require(not (p / 'driver').exists(), 'Endpoint still bound')


def check_registration(e, config):
    require(digest(config) == e['switch_fence']['config_sha256'], 'Host settings changed')
    check_files(e['switch_fence'])
    for item in e['native_units']:
        for key in ('fragment', 'executable'):
            require(digest(item[key]) == item[key + '_sha256'], 'Native service changed since enrollment')


def boot_gate(enrollment):
    if not MARKER.exists():
        return
    m = json.loads(MARKER.read_text())
    require(m['host_uuid'] == read('/sys/class/dmi/id/product_uuid') and
            m['enrollment_sha256'] == digest(enrollment), 'Switch fence identity changed')
    e = json.loads(enrollment.read_text())
    require(m['host_uuid'] == e['host_uuid'] and e['boot'] == m['boot'], 'Wrong enrollment')
    require(m['boot'] != read('/proc/sys/kernel/random/boot_id'),
            'Boot fence cannot be replayed during the fault boot')
    # This gate is ordered before Docker. A manual invocation on a live
    # machine must never evict an active device.
    for unit in ('docker.service', 'sisc-node.service'):
        state = subprocess.check_output(['systemctl', 'show', '-p', 'ActiveState',
                                         '--value', unit], text=True, timeout=8).strip()
        require(state in ('inactive', 'failed'), 'Workloads already started')
    check_files(e['switch_fence'])
    if m.get('version') == 2:
        from auto_rearm import boot_gate as apply_saved
        apply_saved(e, enrollment, m)
    elif 'targets' in m:
        apply_pair(e, m['plan'], boot=True, targets=m['targets'])
    else:
        apply_pair(e, m['plan'], boot=True)


def persist_pair(worker, enrollment, *, drained=False, targets=None):
    e, plan = worker.e, worker.plan
    if e['switch_fence'].get('auto_rearm'):
        from auto_rearm import persist
        require(drained and per_gpu(e) and targets, 'Expected drained GPU recovery')
        return persist(worker, enrollment, targets)
    require(json.loads(enrollment.read_text()) == e, 'Enrollment changed')
    # The original policy fences the pair. Per-GPU recovery can reduce
    # that scope after a partial return, only with the driver down.
    record = dict(host_uuid=e['host_uuid'], boot=e['boot'], plan=plan,
                  enrollment_sha256=digest(enrollment), attempt=str(worker.w))
    if targets is not None:
        require(drained and per_gpu(e) and targets and set(targets) <= set(plan['quarantine_gpu_bdfs']),
                'Unexpected fence scope')
        record['targets'] = sorted(targets)
    if MARKER.exists():
        prior = json.loads(MARKER.read_text())
        old_targets = prior.pop('targets', [])
        require(targets and old_targets and set(old_targets) < set(targets) and
                prior == {k: v for k, v in record.items() if k != 'targets'},
                'Existing switch fence needs review')
    atomic(MARKER, record)
    worker.phase('fencing_switch')
    if targets is None:
        apply_pair(e, plan, boot=drained)
    else:
        apply_pair(e, plan, boot=True, targets=targets)
    worker.r['fenced'] = True


def check_prior(e, enrollment):
    if e['switch_fence'].get('auto_rearm'):
        from auto_rearm import verify_prior
        verify_prior(e, enrollment)
    else:
        require(not MARKER.exists(), 'Existing switch fence needs review')


def execute(worker, recheck, consume, enrollment):
    """The caller holds the maintenance lock throughout, including consumption."""
    e, plan = worker.e, worker.plan
    worker.identity()
    check_prior(e, enrollment)
    require(not (STATE / 'pending-boot-isolation.json').exists(), 'Pending boot isolation')
    confirm(worker, plan)
    time.sleep(2)
    confirm(worker, plan)
    recheck()
    # A continuity trial must never fall back to a switch or shared driver
    # reset, even if the manifest is missing, expired or the fault spreads.
    if 'LAB_GPU_CONTEXT_TRIAL' in os.environ:
        from continuity import recover
        return recover(worker, recheck, consume, enrollment, os.environ['LAB_GPU_CONTEXT_TRIAL'])
    rebuild = e['switch_fence'].get('downstream_rebuild', False)
    if rebuild is not False:
        from downstream import profile
        profile(e)
    if rebuild or e['switch_fence'].get('runtime_ports') is True:
        require(plan['action'] in ('recover_gpu', 'recover_switch') and
                e['switch_fence'].get('branch_rebuild') is True, 'No shared-driver fallback')
        if plan['action'] == 'recover_gpu':
            from endpoint_recovery import recover
            return recover(worker, recheck, consume, enrollment)
    if plan['action'] == 'recover_switch' and e['switch_fence'].get('branch_rebuild') is True:
        from branch_recovery import recover
        return recover(worker, recheck, consume, enrollment)
    if plan['action'] in ('recover_switch', 'recover_gpu'):
        from live_switch import recover
        return recover(worker, recheck, consume, enrollment)
    consume(worker)
    persist_pair(worker, enrollment)
    worker.phase('validating_switch_survivors')
    worker.start_kernel_log_window()
    live = confirm(worker, plan)
    worker.r['survivors'] = live
    require(all(g['action'] == 'None' and g['width'] >= e['gpus'][u]['width']
                for u, g in live.items()), 'Survivors require driver recovery or link review')
    worker.resource_check(live)
    worker.r['cuda_tests'] = []
    test = Path(__file__).with_name('roundtrip.py')
    for gpu in live.values():
        result = json.loads(worker.run(['python3', str(test), gpu['bdf']], 45))
        require(result['passed'] and result['bdf'] == gpu['bdf'], 'CUDA validation failed')
        worker.r['cuda_tests'].append(result)
    require(confirm(worker, plan) == live, 'Unstable survivors')
    worker.check_kernel_log_window()
    worker.r['passed'] = True
    worker.phase('switch_fenced_validated')
