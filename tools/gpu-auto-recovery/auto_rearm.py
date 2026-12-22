"""Opt-in same-boot rearming for verified GPU recoveries.

The enrollment stays immutable. One atomic control record advances the active
subset and the incident cutoff. A separate cumulative boot fence always uses
the original PCI identities, including when an attempt is interrupted.
"""
import copy
import json
import time
from pathlib import Path

import live_switch as live
import switch_fence as sf
from executor import Executor, ROOT, atomic, pci, read
from switch_fence import require

STABLE = 300
MAX_GAP = 45
WINDOW = 3600
LIMIT = 2
SUCCESS = {'gpu_isolation_validated', 'gpu_recovered_validated', 'switch_recovered_validated'}


def enabled(e):
    return sf.per_gpu(e) and e['switch_fence'].get('auto_rearm') is True


def project(base, offline, armed_at, resumed=None):
    """Derive a runtime inventory without changing the boot gate's authority."""
    require(enabled(base) and set(offline) < set(base['gpus']), 'Invalid survivor set')
    e = copy.deepcopy(base)
    e['armed_at'] = armed_at
    e['offline'] = {u: e['gpus'].pop(u) for u in sorted(offline)}
    if resumed:
        require(resumed['uuid'] in e['offline'] and resumed['boot'] != base['boot']
                and 'offline_mount' in base['switch_fence'].get('idle_guard', {}),
                'Invalid cross-boot fence')
        e['boot'] = resumed['boot']
        e['resumed_fence'] = resumed
        b = e['offline'][resumed['uuid']]['bdf']
        e['fenced_functions'] = {n: base['pci'][n] for n in (b, b[:-1] + '1')}
    if 'managed_pairs' in e['switch_fence']:
        e['switch_fence']['managed_pairs'] = [p for p in e['switch_fence']['managed_pairs']
                                               if set(p) <= set(e['gpus'])]
    for u, g in e['offline'].items():
        port = g['port']
        del e['ports'][port]
        siblings = [x for x in e['gpus'].values() if x['root_port'] == g['root_port']]
        if siblings:
            e['ports'][siblings[0]['port']]['eligible'] = False
            e.setdefault('isolated_connections', []).append(
                dict(port=port, path=e['pci'][port]['path'], gpu_uuid=u))
            del e['pci'][g['bdf']]
            e['pci'].pop(g['bdf'][:-1] + '1', None)
    sf.validate_branches(e)
    return e


def active(base, control, enrollment):
    if 'auto_cycle' not in control:
        return base
    cycle = control['auto_cycle']
    require(sf.digest(enrollment) == cycle['enrollment_sha256'], 'Original enrollment changed')
    return project(base, cycle['offline'], cycle['armed_at'], cycle.get('resumed_fence'))


def marker(base, enrollment, offline):
    require(enabled(base) and set(offline) < set(base['gpus']), 'Invalid cumulative fence')
    return dict(version=2, host_uuid=base['host_uuid'], boot=base['boot'],
                enrollment_sha256=sf.digest(enrollment),
                targets=sorted(base['gpus'][u]['bdf'] for u in offline))


def verify_marker(base, enrollment, offline):
    if not offline:
        require(not sf.MARKER.exists(), 'Unexpected switch fence')
        return
    require(json.loads(sf.MARKER.read_text()) == marker(base, enrollment, offline),
            'Missing or changed cumulative fence')


def verify_boot_pin(e):
    """Require a zero-width, unbound, driver-fenced position after boot."""
    resumed = e['resumed_fence']
    g = e['offline'][resumed['uuid']]
    port = ROOT / g['port']
    require(e['boot'] == resumed['boot'] == read('/proc/sys/kernel/random/boot_id')
            and str(port.resolve()) == e['pci'][g['port']]['path']
            and read(port / 'current_link_width') == '0', 'Fenced port changed or retrained')
    children = {p.name for p in ROOT.iterdir() if port.resolve() in p.resolve().parents}
    require(children == set(e['fenced_functions']) == {g['bdf'], g['bdf'][:-1] + '1'},
            'Unexpected functions at the fenced position')
    for b, row in e['fenced_functions'].items():
        p = ROOT / b
        require(str(p.resolve()) == row['path'] and p.resolve().parent == port.resolve()
                and all(read(p / k) == row[k] for k in ('vendor', 'device', 'class'))
                and not (p / 'driver').exists(), 'Fenced function moved or bound')
    require(read(ROOT / g['bdf'] / 'driver_override') == sf.FENCE, 'GPU fence changed')


def check_pins(e):
    for u, g in e.get('offline', {}).items():
        if e.get('resumed_fence', {}).get('uuid') == u:
            verify_boot_pin(e)
            continue
        b = g['bdf']
        path = ROOT / b
        if not path.exists():
            continue
        row = e['pci'].get(b)
        require(row and str(path.resolve()) == row['path'] and
                all(read(path / k) == row[k] for k in ('vendor', 'device', 'class')) and
                read(path / 'driver_override') == sf.FENCE and not (path / 'driver').exists(),
                'Inactive GPU returned or lost its fence')


def verify_prior(e, enrollment):
    base = json.loads(enrollment.read_text())
    offline = set(e.get('offline', {}))
    require(e == (project(base, offline, e['armed_at'], e.get('resumed_fence')) if 'offline' in e else base),
            'Enrollment changed')
    verify_marker(base, enrollment, offline)
    check_pins(e)


def persist(w, enrollment, targets):
    """Add only this attempt's failed positions. Never shrink an older fence."""
    base = json.loads(enrollment.read_text())
    e, plan = w.e, w.plan
    old = set(e.get('offline', {}))
    require(e == (project(base, old, e['armed_at'], e.get('resumed_fence')) if 'offline' in e else base),
            'Enrollment changed before fencing')
    selected = {u for u in plan['quarantine_gpu_uuids'] if e['gpus'][u]['bdf'] in targets}
    require(selected and sorted(targets) == sorted(e['gpus'][u]['bdf'] for u in selected),
            'Target outside this recovery')
    previous = set(w.r.get('new_fences', []))
    require(previous < selected, 'Invalid fence expansion')
    verify_marker(base, enrollment, old | previous)
    check_pins(e)
    atomic(sf.MARKER, marker(base, enrollment, old | selected))
    w.r['new_fences'] = sorted(selected)
    w.phase('fencing_switch')
    sf.apply_pair(e, plan, boot=True, targets=targets)
    w.r['fenced'] = True


def boot_gate(base, enrollment, saved):
    targets = saved['targets']
    uuids = {u for u, g in base['gpus'].items() if g['bdf'] in targets}
    require(uuids and saved == marker(base, enrollment, uuids), 'Invalid saved GPU positions')
    plans = [sf.single_plan(base, u, 'missing') for u in sorted(uuids)]
    for plan in plans:
        sf.apply_pair(base, plan, boot=True, targets=plan['quarantine_gpu_bdfs'])


def pending(control):
    return (control.get('state') in SUCCESS and control.get('attempt_used') is True
            and control.get('armed') is False and 'rearm_pending' in control)


def schedule(control, e, enrollment, result):
    """Only a successful, fully restored, opted-in live attempt can enter here."""
    if not enabled(e):
        return
    require(control['state'] in SUCCESS and result['passed'] and
            result['phase'] == control['state'] and result['survivor_admission_opened'],
            'Recovery has not completed')
    old = set(e.get('offline', {}))
    newly = set(result['failed_uuids'])
    require(newly <= set(control['plan']['quarantine_gpu_uuids']) and
            set(result['survivors']) == set(e['gpus']) - newly, 'Recovery result mismatch')
    if len(result['survivors']) < 2:
        control['rearm_reason'] = 'No spare GPU for another recovery'
        return
    verify_marker(json.loads(enrollment.read_text()), enrollment, old | newly)
    pending_cycle = dict(enrollment_sha256=sf.digest(enrollment),
                         offline=sorted(old | newly), boot=e['boot'])
    if 'resumed_fence' in e:
        pending_cycle['resumed_fence'] = e['resumed_fence']
    if live.native(e):
        require(result.get('native_workloads') == 'held_for_binding_review'
                and result.get('native_hold'), 'Missing native launch hold evidence')
        pending_cycle['native_hold'] = result['native_hold']
    control['rearm_pending'] = pending_cycle


def telemetry(c, e):
    now = time.time()
    h = c.load(c.WATCH / 'status.json')
    require(h['boot'] == e['boot'] and h['state'] == 'recording'
            and h['journal_queue_drops'] == e['journal_queue_drop_baseline']
            and h['last_gpu_query_rc'] == 0 and h['visible_gpus'] == len(e['gpus'])
            and all(0 <= now - h[k] <= MAX_GAP for k in ('updated_at', 'last_sample_at')),
            'Recorder stale, incomplete or unhealthy')
    last = c.load(c.WATCH / 'latest-incident.json')['captured_at']
    require(last <= now, 'Invalid incident timestamp')
    return [h['started_at'], last]


class HealthProbe(Executor):
    """Use only inventory queries without creating an attempt on every tick."""
    def __init__(self, e, run):
        self.e = e
        self.run = run


def sample(c, e, result):
    """Short read-only timer probe. No per-sample attempt directory."""
    require(read('/sys/class/dmi/id/product_uuid') == e['host_uuid'] and
            read('/proc/sys/kernel/random/boot_id') == e['boot'], 'Different host or boot')
    probe = HealthProbe(e, c.command)
    require(probe.gpu() == result['survivors'], 'Survivor inventory or health changed')
    if live.native(e):
        live.native_quiet(probe, result)
        probe.validate_isolations()
        check_pins(e)
        return telemetry(c, e) + ['native', c.command(['systemctl', 'show', 'docker.service',
                                                       '-p', 'ActiveEnterTimestampMonotonic', '--value'])]
    if live.idle_only(e):
        live.verify_idle(probe)
        probe.validate_isolations()
        check_pins(e)
        return telemetry(c, e) + ['idle']
    require(c.command(['systemctl', 'is-active', live.SISC]) == 'active', 'SISC inactive')
    require(set(result['vllm_after']) <= live.vllm_workers(probe) <= set(e['gpus']),
            'Worker inventory changed')
    require(c.command(['systemctl', 'is-active', 'docker.service']) == 'active', 'Docker inactive')
    probe.validate_isolations()
    check_pins(e)
    return telemetry(c, e) + [c.command(['systemctl', 'show', '-p',
                                         'ActiveEnterTimestampMonotonic', '--value', live.SISC])]


def final_check(c, e, result):
    """Recheck readiness on the current workloads without stopping them."""
    w = Executor(e, {'action': 'rearm_validation'})
    w.identity()
    w.start_kernel_log_window()
    w.validate_isolations()
    snapshot = pci()
    sf.check_retained(e['switch_fence'], e['gpus'], snapshot)
    for u, g in e['gpus'].items():
        p = e['ports'][g['port']]
        for b in (g['bdf'], g['port'], g['root_port'], p['upstream'], p['management']):
            require(all(snapshot[b][k] == e['pci'][b][k] for k in sf.PCI_FIELDS),
                    'GPU or Switchtec path changed')
        require(snapshot[g['bdf']]['driver'] == 'nvidia' and
                read(ROOT / g['bdf'] / 'driver_override') in ('', '(null)'),
                'Unexpected GPU binding')
    if live.native(e):
        w.native_hold = result['native_hold']
    containers = w.preflight_workloads()
    live.preflight(w, containers, w.services())
    require(set(result['managed_after']) <= set(w.r['managed_before']) and
            all(x['State'].get('Health', {}).get('Status') in (None, 'healthy')
                for x in containers if x['State']['Running'] and Executor.binding(x) != []),
            'Managed workload missing or unhealthy')
    w.resource_check(e['gpus'])
    for u, g in e['gpus'].items():
        transfer = json.loads(w.run(['python3', str(Path(__file__).with_name('roundtrip.py')),
                                     g['bdf'], u], 45))
        require(transfer['passed'] is True and transfer['bdf'] == g['bdf'], 'CUDA check failed')
    w.check_kernel_log_window()
    if 'guarded_ports' in e['switch_fence']:
        from branch_recovery import verify_enrollment
        verify_enrollment(e)
    w.r['passed'] = True
    w.phase('rearm_validated')
    return str(w.w)


def guards(c, e, enrollment, offline):
    require(not any((c.STATE / n).exists() for n in
                    ('HOLD', 'pending-boot-isolation.json')), 'Maintenance hold')
    if (c.STATE / 'QUARANTINE').exists() or e.get('retained_quarantine_sha256'):
        require((c.STATE / 'QUARANTINE').is_file(), 'Missing reviewed quarantine')
        c.quarantine_valid(e, HealthProbe(e, c.command))
    sf.check_registration(e, c.CONFIG)
    verify_marker(c.load(enrollment), enrollment, offline)


def revalidate_fenced(c, control, *, dry=False):
    """Recheck the same seven idle survivors without replacing the boot fence or budget."""
    path = c.STATE / 'control.json'
    enrollment = c.STATE / 'enrollment.json'
    base = c.load(enrollment)
    boot = read('/proc/sys/kernel/random/boot_id')
    cfg = c.load(c.CONFIG)
    cycle = control['auto_cycle']
    offline = cycle['offline']
    require(control['state'] in ('armed', 'boot_revalidation_pending') and control['armed']
            and not control['attempt_used'] and 'rearm_pending' not in control
            and len(offline) == 1 and control['isolated_uuids'] == offline
            and cycle['enrollment_sha256'] == sf.digest(enrollment)
            and active(base, control, enrollment)['boot'] != boot and base['boot'] != boot
            and cfg.get('revalidate_after_boot') is True and enabled(base)
            and base['switch_fence'].get('branch_rebuild') is True
            and 'offline_mount' in base['switch_fence'].get('idle_guard', {})
            and not base.get('isolated_connections') and not base.get('native_units')
            and not base.get('native_job_adapters') and len(base['gpus']) == 8
            and not (c.STATE / 'QUARANTINE').exists(), 'Fence needs operator review')
    resumed = dict(boot=boot, uuid=offline[0])
    e = project(base, offline, cycle['armed_at'], resumed)
    require(sorted(e['gpus']) == control['active_uuids'] and len(e['gpus']) == 7
            and not any(Path('/sys/module', n).exists() for n in ('nvidia_drm', 'nvidia_modeset'))
            and Path('/sys/module/nvidia_fs').exists() == base['nvidia_fs'],
            'Survivor registration or module inventory changed')
    guards(c, e, enrollment, offline)
    inv = c.load(c.WATCH / 'inventory.json')
    require(inv['identity']['boot'].replace('-', '') == boot.replace('-', '')
            and inv['identity']['host_uuid'] == base['host_uuid'], 'Stale recorder inventory')
    snap = pci()
    for u, g in e['gpus'].items():
        p = e['ports'][g['port']]
        chain = [g['root_port'], p['upstream'], g['port'], g['bdf']]
        require(inv['gpus'][u]['path'] == chain and
                inv['gpus'][u]['switch']['management_bdf'] == p['management'],
                'Survivor path changed')
        for b in chain + [p['management']]:
            require(all(snap[b][key] == base['pci'][b][key] for key in sf.PCI_FIELDS + ('resource',)),
                    'PCI identity or allocation changed')
    result = dict(survivors={u: dict(bdf=g['bdf'], width=g['width'], action='None')
                             for u, g in e['gpus'].items()}, managed_after=[])
    def settled_sample():
        # Wait for the recorder to drain current kernel messages before either sample.
        for _ in range(20):
            if c.load(c.WATCH / 'status.json')['state'] != 'catching_up':
                break
            time.sleep(1)
        return sample(c, e, result)
    stamp = settled_sample()
    require(sf.digest(e['peer_check']) == e['peer_sha256'], 'Peer probe changed')
    validation = final_check(c, e, result)
    w = Executor(e, {'action': 'preflight', 'expected_survivors': sorted(e['gpus'])})
    w.r.update(manual_maintenance=True, branch_driver_kept=True)
    w.start_kernel_log_window()
    w.validate(Path(__file__).with_name('roundtrip.py').read_text(), expected=sorted(e['gpus']))
    require(len(w.r['cuda_tests']) == 7 and len(w.r['peer_tests']) == 3
            and settled_sample() == stamp, 'Incomplete validation or incident during recheck')
    guards(c, e, enrollment, offline)
    verify_prior(e, enrollment)
    require(c.load(path) == control and sf.digest(enrollment) == cycle['enrollment_sha256']
            and not (c.STATE / 'QUARANTINE').exists(), 'Authorization changed')
    w.r.update(passed=True)
    w.phase('fenced_boot_validated')
    if dry:
        return
    now = time.time()
    require(now > stamp[1], 'Invalid incident cutoff')
    updated = dict(control, state='armed', previous_boot=active(base, control, enrollment)['boot'],
                   revalidated_after_boot=True, validation=validation, boot_validation=str(w.w),
                   auto_cycle=dict(cycle, armed_at=now, resumed_fence=resumed))
    updated.pop('revalidation_error', None)
    updated.pop('last_revalidation', None)
    atomic(path, updated)


def observe(c, control):
    """Called with the maintenance lock. The spent record remains until commit."""
    path = c.STATE / 'control.json'
    enrollment = c.STATE / 'enrollment.json'
    original = copy.deepcopy(control)
    p = control['rearm_pending']
    base = c.load(enrollment)
    if read('/proc/sys/kernel/random/boot_id') != p['boot']:
        return
    require(enabled(base) and p.get('resumed_fence', base)['boot'] == p['boot'] and
            sf.digest(enrollment) == p['enrollment_sha256'], 'Changed enrollment or boot')
    e = project(base, p['offline'], base['armed_at'], p.get('resumed_fence'))
    result = c.load(Path(control['attempt']) / 'result.json')
    require(pending(control) and result['passed'] and result['phase'] == control['state']
            and result['survivor_admission_opened'] and result['plan'] == control['plan']
            and result['expected_after_recovery'] == control['active_uuids'] == sorted(e['gpus'])
            and result['failed_uuids'] == control['isolated_uuids']
            and set(result['survivors']) == set(e['gpus']) and len(e['gpus']) >= 2
            and all(g['action'] == 'None' and g['bdf'] == e['gpus'][u]['bdf'] and
                    g['width'] >= e['gpus'][u]['width'] for u, g in result['survivors'].items()),
            'Invalid successful attempt record')
    if live.native(e):
        require(result.get('native_workloads') == 'held_for_binding_review'
                and p.get('native_hold') and p['native_hold'] == result.get('native_hold'),
                'Changed native hold evidence')
    guards(c, e, enrollment, p['offline'])
    stamp = sample(c, e, result)
    now = time.monotonic()
    if (p.get('stamp') != stamp or not 0 <= now - p.get('last', -MAX_GAP) <= MAX_GAP):
        p.update(since=now, stamp=stamp)
    p.update(last=now)
    control.pop('rearm_reason', None)
    history = [v for v in control.get('recovery_times', []) + [control['started']]
               if time.time() - v < WINDOW]
    if now - p['since'] < STABLE or len(history) >= LIMIT:
        if len(history) >= LIMIT:
            control['rearm_reason'] = 'Recovery rate limit'
        require(c.load(path) == original, 'Control changed')
        atomic(path, control)
        return
    validation = final_check(c, e, result)
    require(sample(c, e, result) == stamp and time.monotonic() - now <= MAX_GAP,
            'Monitoring changed during validation')
    guards(c, e, enrollment, p['offline'])
    require(sf.digest(enrollment) == p['enrollment_sha256'] and c.load(path) == original,
            'Enrollment or authorization changed')
    # No new incident can be admitted until after all checks and the final
    # atomic write. Retain the consumed authorization with its original result.
    atomic(Path(control['attempt']) / 'spent-control.json', original)
    armed = time.time()
    require(armed > control['finished'] and armed > stamp[1], 'Non-monotonic incident cutoff')
    cycle = dict(armed_at=armed, offline=p['offline'], enrollment_sha256=p['enrollment_sha256'])
    if 'resumed_fence' in p:
        cycle['resumed_fence'] = p['resumed_fence']
    renewed = dict(state='armed', armed=True, attempt_used=False, budget_id=str(time.time_ns()),
                   enrolled_at=armed, auto_cycle=cycle, recovery_times=history,
                   previous_budget_id=control['budget_id'], previous_attempt=control['attempt'],
                   active_uuids=sorted(e['gpus']), isolated_uuids=p['offline'], validation=validation)
    if live.native(e):
        renewed.update(native_hold=p['native_hold'], native_workloads=result['native_workloads'])
    require(renewed['budget_id'] != control['budget_id'], 'Duplicate budget ID')
    atomic(path, renewed)


def poll(c, current):
    if not pending(current):
        return
    with c.maintenance_lock() as lock:
        try:
            c.fcntl.flock(lock, c.fcntl.LOCK_EX | c.fcntl.LOCK_NB)
        except BlockingIOError:
            return
        path = c.STATE / 'control.json'
        if c.load(path) != current:
            return
        try:
            observe(c, copy.deepcopy(current))
        except Exception as exc:
            if c.load(path) != current:
                return
            p = current['rearm_pending']
            for name in ('since', 'stamp', 'last'):
                p.pop(name, None)
            current['rearm_reason'] = str(exc)[:300] or type(exc).__name__
            atomic(path, current)
