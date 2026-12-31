"""One live Switchtec rebuild under the controller's maintenance lock.

Only the enrolled SISC supervisor may recreate GPU jobs. An incomplete
branch is fenceable. Unknown ownership, identity changes and unrelated
failures are not evidence against either endpoint.
"""
import json
import time
from pathlib import Path

import switch_fence as sf
from executor import Executor, ROOT, STATE, pci, read
from switch_fence import require

MODULE = Path('/sys/module')
SISC = 'sisc-node.service'
DOCKER = ('docker.service', 'docker.socket')
GROUPS = ('/system.slice/' + SISC, '/sisc.slice/' + SISC)


def cpu_scheduler(c, spec):
    """Keep only a pinned, CPU-only decider without local Docker/GPU access."""
    pin = spec.get('cpu_scheduler')
    if not pin or pin.get('id') != c['Id']:
        return False
    h = c['HostConfig']
    protected = [Path('/var/run/docker.sock'), Path('/run/docker.sock'), Path('/dev/nvidiactl')]
    return (c['Name'] == pin['name'] and c['Name'].startswith('/disc_node_decider_')
            and c['Image'] == pin['image'] and c['State']['Running'] and h['Runtime'] == 'runc'
            and not h.get('Privileged') and not h.get('Devices') and not h.get('DeviceRequests')
            and not h.get('AutoRemove') and h['RestartPolicy']['Name'] == 'always'
            and not any(v.startswith(('DOCKER_HOST=', 'NVIDIA_VISIBLE_DEVICES='))
                        for v in c['Config'].get('Env') or [])
            and not any('docker.sock' in p or 'nvidia' in p or
                        any(Path(p) in t.parents for t in protected)
                        for mount in c.get('Mounts', []) for p in [mount['Source'], mount['Destination']]))


def managed_devices(containers, allowed, offline=(), spec=None):
    used = set()
    for c in containers:
        # The daemon remains running. An inert container is never launched
        # by the controller. The drain rechecks the complete running ID set.
        if (c['State']['Running'] is False and c['State'].get('Status') in ('exited', 'created')
                and not c['State'].get('Restarting') and not c['HostConfig'].get('AutoRemove')
                and c['HostConfig']['RestartPolicy']['Name'] in ('no', 'unless-stopped')):
            continue
        devices = Executor.binding(c)
        if devices == []:
            require('decider' not in c['Name'] or cpu_scheduler(c, spec or {}), 'Unmanaged launcher')
            continue
        labels = c['Config'].get('Labels') or {}
        pair = (devices and len(devices) == 2 and len(set(devices)) == 2
                and labels.get('sisc.uuid') == devices[0]
                and sorted(devices) in (spec or {}).get('managed_pairs', []))
        require(devices and (len(devices) == 1 or pair) and (set(devices) <= set(allowed) or
                (not c['State']['Running'] and set(devices) <= set(offline)))
                and labels.get('sisc') and str(labels.get('sisc.card', '')).isdigit()
                and c['HostConfig']['RestartPolicy']['Name'] == 'no'
                and not c['HostConfig'].get('AutoRemove'), 'Unmanaged GPU job')
        if c['State']['Running']:
            used.update(devices)
    return used


def vllm_workers(w):
    rows = w.run(['nvidia-smi', '--query-compute-apps=gpu_uuid,process_name',
                  '--format=csv,noheader'], 30)
    return {row.partition(',')[0].strip() for row in rows.splitlines()
            if row.partition(',')[2].strip().startswith(('VLLM::Worker', 'VLLM::EngineCore'))}


def check_reset_support(e, plan):
    # Enroll only capable ports. At fault time the failed switch may have
    # disappeared from sysfs, leaving only its parent available for reset.
    roots = {g['root_port'] for g in e['gpus'].values()}
    if sf.per_gpu(e) and plan['action'] == 'recover_switch':
        ports = {plan['root_port']}
    elif sf.per_gpu(e) and plan['action'] == 'recover_gpu':
        ports = set(plan['ports'])
    else:
        ports = roots | set(e['ports']) if sf.per_gpu(e) else roots
    for b in ports:
        require((ROOT / b / 'reset_subordinate').is_file(), 'No subordinate reset on ' + b)


def auxiliary(w, name):
    """Only registered support units enter the managed pause and restart."""
    units = w.e['switch_fence'].get('auxiliary_units', {})
    if name not in units:
        return False
    require(name in ('disc-disk-guard.timer', 'disc-eyes-agent-v2.service',
                     'disc-decider-updater-v2.timer', 'disc-eyes-stock.timer'),
            'Unknown support unit')
    props = dict(line.split('=', 1) for line in w.run(
        ['systemctl', 'show', name, '-p', 'FragmentPath', '-p', 'DropInPaths']).splitlines())
    paths = {props['FragmentPath'], *props['DropInPaths'].split()}
    require(paths == set(units[name]) and all(sf.digest(p) == units[name][p] for p in paths),
            'Support unit changed: ' + name)
    return True


def idle_only(e):
    return 'idle_guard' in e.get('switch_fence', {})


def verify_idle(w):
    """A deliberately inactive Docker daemon must never be socket-activated."""
    e = w.e
    spec = e['switch_fence']
    guard = spec['idle_guard']
    require(sf.per_gpu(e) and not e.get('native_units') and not e.get('native_job_adapters')
            and not spec.get('cpu_scheduler') and not spec.get('managed_pairs'),
            'Idle profile has a workload manager')
    if 'offline_mount' in guard:
        from storage_guard import verify
        verify(w)
        require(not w.run(['nvidia-smi', '--query-compute-apps=pid', '--format=csv,noheader'], 30),
                'Idle host has GPU work')
        return
    path, marker = guard['drop_in'], guard['marker']
    pins = spec['pinned_files']
    require(path.startswith('/etc/systemd/system/docker.service.d/') and marker.startswith('/var/lib/')
            and all(sf.digest(f) == pins[f] for f in (path, marker))
            and read(path) == '[Unit]\nConditionPathExists=!' + marker, 'Changed Docker hold')
    def prop(name, field):
        return w.run(['systemctl', 'show', name, '-p', field, '--value'])
    require(path in prop('docker.service', 'DropInPaths').split()
            and prop('docker.service', 'ActiveState') == 'inactive'
            and prop('docker.socket', 'ActiveState') == guard['socket'] in ('inactive', 'active')
            and prop(SISC, 'LoadState') == 'not-found', 'Idle host changed role')
    require(not w.run(['nvidia-smi', '--query-compute-apps=pid', '--format=csv,noheader'], 30),
            'Idle host has GPU work')


def native(e):
    return e.get('switch_fence', {}).get('native_rearm') is True


def native_role(w):
    e = w.e
    spec = e['switch_fence']
    kinds = [item['kind'] for item in e['native_job_adapters']]
    require(native(e) and sf.per_gpu(e) and spec.get('auto_rearm') is True
            and not idle_only(e) and not e.get('native_units') and not spec.get('managed_pairs')
            and kinds in (['brigid'], ['brigid', 'brigid_drafter'], ['prefill']),
            'Invalid native recovery profile')
    require(w.run(['systemctl', 'show', SISC, '-p', 'LoadState', '--value']) == 'not-found'
            and w.run(['systemctl', 'is-active', 'docker.service']) == 'active',
            'Native host changed role')


def native_quiet(w, result):
    """Only the controller's own native admission markers can remain in effect."""
    from native_jobs import NativeJobs
    native_role(w)
    require(result.get('native_hold') and not result['managed_before']
            and not result['vllm_before'], 'Missing native drain evidence')
    jobs = NativeJobs(w.e['native_job_adapters'], STATE, result['native_hold'])
    jobs.verify()
    require(not w.run(['nvidia-smi', '--query-compute-apps=pid', '--format=csv,noheader'], 30),
            'Native GPU work returned during hold')
    require(set(w.run(['docker', 'ps', '-q', '--no-trunc']).splitlines()) == set(result['cpu_kept']),
            'CPU workload changed during native recovery')


def preflight(w, containers, services):
    e = w.e
    if native(e):
        native_role(w)
        require(w.r['docker_running'] and services['lab-pcie-watch.service']['ActiveState'] == 'active'
                and w.native_jobs and (not w.native_jobs.owned_hold or not w.native_jobs.rows),
                'Native admission changed')
    elif idle_only(e):
        verify_idle(w)
        require(not containers and not w.r['docker_running']
                and services['lab-pcie-watch.service']['ActiveState'] == 'active',
                'Idle preflight failed')
    else:
        require([u['unit'] for u in e['native_units']] == [SISC] and not e.get('native_job_adapters')
                and w.r['native_units'].get(SISC) in GROUPS, 'Expected one managed SISC unit')
        require(all(services.get(name, {}).get('ActiveState') == 'active'
                    for name in (SISC, 'docker.service', 'lab-pcie-watch.service')), 'Inactive supervisor')
    for name, s in services.items():
        require(s['ActiveState'] in ('active', 'inactive', 'failed'), 'Unstable service: ' + name)
        if s['ActiveState'] == 'active':
            require(name in DOCKER + (SISC,) or name in e['recorder_units'] or
                    name.startswith(('nvidia', 'dcgm', 'snap.dcgm')) or auxiliary(w, name),
                    'Unexpected launcher: ' + name)
        require(not (Path('/etc/systemd/system') / (name + '.d') /
                     '98-lab-gpu-recover.conf').exists(), 'Existing workload guard')
    if not idle_only(e) and not native(e):
        unit = e['native_units'][0]
        props = dict(line.split('=', 1) for line in w.run(
            ['systemctl', 'show', SISC, '-p', 'MainPID', '-p', 'DropInPaths']).splitlines())
        exe = Path('/proc') / str(int(props['MainPID'])) / 'exe'
        require(exe.resolve() == Path(unit['executable']).resolve() and
                sf.digest(exe) == unit['executable_sha256'], 'Running SISC executable changed')
        pins = e['switch_fence'].get('sisc_dropins', {})
        require(set(props['DropInPaths'].split()) == set(pins) and
                all(sf.digest(p) == v for p, v in pins.items()), 'SISC overrides changed')
    require(sf.digest(e['peer_check']) == e['peer_sha256'], 'Peer checker changed')
    require(not any((MODULE / m).exists() for m in ('nvidia_drm', 'nvidia_modeset')),
            'Display driver present')
    check_reset_support(e, w.plan)
    spec = e['switch_fence']
    w.r['managed_before'] = sorted(managed_devices(containers, e['gpus'], e.get('offline', ()), spec))
    for c in containers:
        if cpu_scheduler(c, spec):
            require(Executor.binding(c) == [] and c['Id'] not in w.r['cpu_kept'],
                    'Scheduler binding changed')
            w.r['cpu_kept'].append(c['Id'])
    w.r['vllm_before'] = sorted(vllm_workers(w))
    if native(e):
        require(not w.r['managed_before'] and not w.r['vllm_before']
                and {c['Id'] for c in containers if c['State']['Running']} == set(w.r['cpu_kept']),
                'Unexpected managed workload on native host')
    w.save()


def checked_tree(w, *, unloaded=False):
    """Only previously enrolled descendants of this one root may change."""
    w.identity()
    e, p = w.e, w.plan
    root = p['root_port']
    now = pci()
    sf.check_retained(e['switch_fence'], e['gpus'], now)
    sf.check_tree(e, p, now, sizing=w.r.get('sizing_active') is True)
    require(w.config_valid(root) and now[root]['class'] == '0x060400' and
            now[root]['resource'] and now[root]['resource'] == e['pci'][root]['resource'],
            'Invalid root or changed allocation')
    allowed = {b for b, row in e['pci'].items() if '/' + root + '/' in row['path']}
    before = w.r['pci_before']
    if p['action'] == 'recover_gpu':
        # Keep the other endpoint, both ports and the switch allocation fixed.
        bdf = p['quarantine_gpu_bdfs'][0]
        mutable = {bdf, bdf[:-1] + '1'}
    else:
        mutable = allowed
    require(set(before) - mutable == set(now) - mutable, 'Outside-branch PCI population changed')
    for b in set(now) - mutable:
        if (e['switch_fence'].get('downstream_rebuild') is True and p['action'] == 'recover_gpu'
                and p['ports'] == [b] and w.r.get('downstream_removed') == b):
            from downstream import same_windows
            require(same_windows(before[b]['resource'], now[b]['resource']),
                    'Reconstructed port windows changed')
            continue  # sf.check_tree already matched the enrolled port identity above.
        require(all(now[b][k] == before[b][k] for k in sf.PCI_FIELDS + ('resource',)),
                'Outside-branch allocation changed: ' + b)
    for b in allowed & set(now):
        row = now[b]
        if row['vendor'] == '0x10de':
            require(row['driver'] is None or (not unloaded and row['driver'] == 'nvidia'),
                    'Unexpected target driver: ' + b)
        else:
            require(row['driver'] in (None, 'switchtec' if b == p['management'] else 'pcieport'),
                    'Unexpected bridge driver: ' + b)
    if unloaded:
        require(not (MODULE / 'nvidia').exists(), 'NVIDIA loaded during rebuild')
    return allowed & set(now)


def rebuild(w, *, continuity=None):
    """Return False only for a down link or a demonstrably incomplete branch."""
    def check():
        if continuity is not None:
            continuity.check(w)
        return checked_tree(w, unloaded=continuity is None)

    p = w.plan
    root = ROOT / p['root_port']
    bus = int(p['upstream'][5:7], 16)
    require(bus and p['upstream'][:4] == root.name[:4], 'Invalid secondary bus')
    require(not w.r.get('branch_reset_count'), 'Reset already attempted')
    w.phase('rebuilding_switch')
    check()
    sf.confirm_pair(w, p)
    w.r['hardware_recovery_started'] = True
    w.save()
    for b in (p['upstream'], p['management']):
        if b in check():
            if continuity is not None:
                continuity.before_remove(w, b)
            w.write(ROOT / b / 'remove')
    require(not check(), 'Unexpected remaining devices')
    w.r['branch_reset_count'] = 1
    w.save()
    try:
        w.write(root / 'reset_subordinate')
    except RuntimeError:
        # A synchronous device I/O failure can leave an empty, dead root.
        # Never infer this from a timeout or an arbitrary command error.
        last = w.r['commands'][-1]
        if last.get('rc') != 1 or '[Errno 5]' not in last.get('err', ''):
            raise
        w.r['reset_io_error'] = True
    time.sleep(3)
    present = check()
    width = read(root / 'current_link_width')
    if width == '0':
        require(not present, 'Contradictory link and device state')
        return False
    require(width in ('1', '2', '4', '8', '12', '16', '32'), 'Unknown root link width')
    with (root / 'config').open('rb') as f:
        config = f.read(64)
    require(len(config) == 64 and config[0x19] == bus, 'Secondary bus changed')
    if not present:
        if continuity is not None:
            require(not check(), 'Branch reappeared before rescan')
        w.write(Path('/sys/class/pci_bus') / p['upstream'][:7] / 'rescan')
    w.run(['udevadm', 'settle', '--timeout=30'], 35)
    present = check()
    if w.r.get('sizing_active'):
        from switch_windows import finish
        finish(w, check)
        present = check()
    required = [p['upstream']] + p['ports'] + p['quarantine_gpu_bdfs']
    if any(b not in present or sf.unreachable(b) for b in required):
        return False
    require(all(w.config_valid(b) for b in required + [p['management']]),
            'Ambiguous config after rescan')
    w.resource_check(w.e['gpus'])
    return True


def recover_hardware(w, enrollment):
    w.start_kernel_log_window()
    checked_tree(w)
    if sf.per_gpu(w.e) and w.e['switch_fence'].get('reversible_port'):
        from reversible import keep_driver, recover_local
        if keep_driver(w):
            return recover_local(w, enrollment)
    block = w.unload_driver()
    if sf.per_gpu(w.e):
        from gpu_recovery import recover_devices
        return recover_devices(w, enrollment, block)
    complete = rebuild(w)
    if complete:
        w.load_driver(block)
        visible = w.gpu()
        require(set(w.plan['expected_survivors']) <= set(visible) <= set(w.e['gpus'])
                and all(x['bdf'] == w.e['gpus'][u]['bdf'] for u, x in visible.items()),
                'Unexpected GPU after reload')
        # A successful PCI enumeration does not guarantee NVIDIA found both.
        if set(visible) != set(w.e['gpus']):
            w.ensure_devices_idle()
            block = w.unload_driver()
            complete = False
    if not complete:
        checked_tree(w, unloaded=True)
        sf.persist_pair(w, enrollment, drained=True)
        w.load_driver(block)
    expected = sorted(w.e['gpus']) if complete else w.plan['expected_survivors']
    w.r['expected_after_recovery'] = expected
    checked_tree(w)
    require(sf.digest(w.e['peer_check']) == w.e['peer_sha256'], 'Peer checker changed')
    w.validate(Path(__file__).with_name('roundtrip.py').read_text(), expected=expected)
    present = checked_tree(w)
    w.validate_isolations()
    if not complete:
        require(all(read(ROOT / b / 'driver_override') == sf.FENCE and
                    not (ROOT / b / 'driver').exists()
                    for b in present & set(w.plan['quarantine_gpu_bdfs'])), 'Fence lost')
    w.r['live_recovered'] = complete
    w.save()


def recorders(w):
    return [u for u, s in w.r['services'].items()
            if u in w.e['recorder_units'] and s['ActiveState'] == 'active']


def startup_limit(count):
    # SISC can load models serially, around three minutes per worker.
    # Bound the observation period independently of the one reset budget.
    return min(1800, max(420, 60 + 210 * count))


def restore(w):
    """SISC owns its no-restart containers and recreates them by GPU UUID."""
    r = w.r
    w.identity()
    expected = set(r['expected_after_recovery'])
    if sf.per_gpu(w.e):
        failed = set(r['failed_uuids'])
        require(failed <= set(w.plan['quarantine_gpu_uuids']) and
                expected == set(w.e['gpus']) - failed and
                r['live_recovered'] == (not failed), 'Unexpected admission set')
    else:
        require(expected == (set(w.e['gpus']) if r['live_recovered']
                             else set(w.plan['expected_survivors'])), 'Unexpected admission set')
    require(set(r['survivors']) == expected and w.gpu() == r['survivors'],
            'Unvalidated survivor set')
    idle = idle_only(w.e)
    held_native = native(w.e)
    if held_native:
        native_quiet(w, r)
    elif idle:
        verify_idle(w)
        require(not r['docker_running'] and not r['cpu_kept'] and not r['managed_before']
                and not r['vllm_before'], 'Unexpected idle workload')
    else:
        require(set(w.run(['docker', 'ps', '-q', '--no-trunc']).splitlines()) == set(r['cpu_kept']),
                'Unexpected workload before admission')
    w.phase('restoring_switch_workloads')
    # Keep HOLD effective through validation. The marker is exclusively ours.
    hold = STATE / 'HOLD'
    require(read(hold) == 'One recovery attempt in progress; do not auto-rearm.', 'Hold changed')
    for u in r['guards']:
        guard = r['guards'][u]
        require(Path(guard['path']).read_text() == guard['text'], 'Workload guard changed')
    w.check_kernel_log_window()
    hold.unlink()
    r['survivor_admission_opened'] = True
    w.save()
    for u in r['guards']:
        w.release(u)
    w.run(['systemctl', 'daemon-reload'])
    active = [u for u, s in r['services'].items() if s['ActiveState'] == 'active'
              and u not in DOCKER + (SISC,)]
    for u in ('nvidia-persistenced.service', 'nvidia-cdi-refresh.service'):
        if u in active or (not idle and not held_native and u == 'nvidia-cdi-refresh.service' and u in r['services']):
            w.run(['systemctl', 'start', u], 90)
            if u in active:
                active.remove(u)
    for u in active + ([] if idle or held_native else [SISC]):
        w.run(['systemctl', 'start', u], 120)
    if held_native:
        native_quiet(w, r)
        require(w.gpu() == r['survivors'], 'GPU changed during native restoration')
        r.update(managed_after=[], vllm_after=[], native_workloads='held_for_binding_review')
        w.check_kernel_log_window()
        return
    if idle:
        verify_idle(w)
        require(w.gpu() == r['survivors'], 'GPU changed after idle restoration')
        r.update(managed_after=[], vllm_after=[])
        w.check_kernel_log_window()
        return
    # Never start stale container IDs alongside the supervisor. Require the
    # previously busy surviving GPUs to have running, UUID-bound jobs again.
    wanted = expected & set(r['managed_before'])
    busy = expected & set(r['vllm_before'])
    started = time.monotonic()
    while True:
        require(w.gpu() == r['survivors'], 'GPU changed after admission')
        require(w.run(['systemctl', 'is-active', SISC]) == 'active', 'SISC inactive')
        ids = set(w.run(['docker', 'ps', '-q', '--no-trunc']).splitlines())
        require(set(r['cpu_kept']) <= ids, 'CPU workload lost')
        jobs = sorted(ids - set(r['cpu_kept']))
        containers = json.loads(w.run(['docker', 'inspect', *jobs], 30)) if jobs else []
        require({c['Id'] for c in containers} == set(jobs), 'Incomplete job inventory')
        running = managed_devices(containers, expected, spec=w.e.get('switch_fence', {}))
        ready = all(c['State'].get('Health', {}).get('Status') in (None, 'healthy')
                    for c in containers)
        elapsed = time.monotonic() - started
        workers = vllm_workers(w)
        if elapsed >= 30 and ready and wanted <= running and busy <= workers <= expected:
            r['managed_after'] = sorted(running)
            r['vllm_after'] = sorted(workers)
            break
        require(elapsed < startup_limit(len(wanted | busy)), 'SISC jobs have not returned')
        time.sleep(10)
    w.check_kernel_log_window()


def recover(w, recheck, consume, enrollment):
    def authorize(containers):
        preflight(w, containers, w.r['services'])
        sf.confirm(w, w.plan)
        checked_tree(w)
        recheck()
        consume(w)

    try:
        w.capture_and_drain(before_drain=authorize)
        if native(w.e):
            w.native_jobs.verify()
        recover_hardware(w, enrollment)
        restore(w)
    except Exception:
        # A partially restored supervisor needs review. Never kill validated
        # jobs merely because another worker is slow to come back.
        if w.r.get('drain_started'):
            for unit in recorders(w):
                try:
                    w.release(unit)
                    w.run(['systemctl', 'daemon-reload'])
                    w.run(['systemctl', 'start', unit], 60)
                except Exception as exc:
                    w.r.setdefault('recorder_errors', {})[unit] = str(exc)[:300]
        raise
    finally:
        if native(w.e) and getattr(w, 'native_jobs', None):
            w.native_jobs.resume_dashboard_readers()
    if native(w.e):
        require(all('resume_error' not in p for p in getattr(w.native_jobs, 'paused_readers', [])),
                'Dashboard reader failed to resume')
        native_quiet(w, w.r)
    w.r['passed'] = True
    if w.r.get('failed_uuids'):
        w.phase('gpu_isolation_validated')
    elif w.plan['action'] == 'recover_gpu':
        w.phase('gpu_recovered_validated')
    else:
        w.phase('switch_recovered_validated' if w.r['live_recovered'] else 'switch_fenced_validated')
