"""Rev4. Reconstruct one known, empty Switchtec branch with the GPU driver resident."""
from pathlib import Path
import re

import switch_fence as sf
import live_switch as live
from executor import BDF, ROOT, pci, read
from switch_fence import require

MODULE = Path('/sys/module')
BRANCH_GUARD = MODULE / 'lab_branch_guard/parameters/close_branch'
UUID = re.compile('GPU-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')


def domains(text):
    result, minors = {}, set()
    require(text, 'Missing driver loss witness')
    for line in text.splitlines():
        b, minor, state, refs, guard = line.split()
        m, s, n, g = map(int, (minor, state, refs, guard))
        require(BDF.fullmatch(b) and b not in result and m not in minors and
                0 <= m < 256 and s >= 0 and n >= 0 and g in (0, 1, 2),
                'Ambiguous or unguarded driver loss domain')
        result[b] = (m, s, n, g)
        minors.add(m)
    require(0 < len(result) <= 8, 'Invalid driver inventory')
    return result


def selectors(e, *, rebuilding=()):
    spec = e['switch_fence']
    rows = {**e.get('offline', {}), **e['gpus']}
    ports = sorted(g['port'] for g in rows.values())
    require(sf.per_gpu(e) and type(spec.get('branch_rebuild', False)) is bool
            and (not spec.get('branch_rebuild') or spec.get('auto_rearm') is True)
            and 1 <= len(rows) <= 8 and len(set(ports)) == len(rows)
            and len({g['bdf'] for g in rows.values()}) == len(rows)
            and spec.get('guarded_ports') == ports and all(
                UUID.fullmatch(u) and BDF.fullmatch(g['port']) and BDF.fullmatch(g['bdf'])
                for u, g in rows.items()), 'Require one guard per enrolled position')
    targets = sorted(u + '@' + g['bdf'] + '/' + g['port'] for u, g in rows.items())
    cmd = [x for x in read('/proc/cmdline').split() if x.startswith('lab_switchtec_dpc=')]
    if spec.get('runtime_ports') is True:
        require(not cmd and not spec.get('reversible_port') and
                spec.get('branch_rebuild') is True and spec.get('auto_rearm') is True,
                'Mixed runtime and boot-selected port policy')
        for g in e['gpus'].values():
            if g['port'] in rebuilding and not (ROOT / g['port']).exists():
                # Removing the validated upstream also removes both controls.
                # A reappearing bridge must provide its control immediately.
                continue
            # Also called during detach, when the selected control can be closed.
            require(read(ROOT / g['port'] / 'lab_gpu_isolation') in ('released', 'isolated'),
                    'Missing runtime isolation control')
    else:
        require(cmd == ['lab_switchtec_dpc=' + ','.join(ports)], 'Kernel DPC selection changed')
    require(targets ==
            sorted(read(MODULE / 'nvidia_uvm/parameters/uvm_lab_loss_target').split(',')),
            'Kernel or UVM guard inventory changed')


def witness():
    return domains(read(MODULE / 'nvidia/parameters/lab_loss_domains'))


def healthy(row):
    _, state, _, guard = row
    # An idle UVM parent can be disarmed. Sharing is allowed on survivors.
    return state not in (3, 4) and guard == 0


def dpc_ready(f):
    # Walk only the capability headers. A failed read is not evidence of DPC.
    pos, seen = 0x100, set()
    while 0x100 <= pos <= 0xffc and pos % 4 == 0 and pos not in seen:
        seen.add(pos)
        f.seek(pos)
        raw = f.read(4)
        require(len(raw) == 4, 'Unreadable PCI capability')
        header = int.from_bytes(raw, 'little')
        if header & 0xffff == 0x1d:
            f.seek(pos + 6)
            data = f.read(4)
            require(len(data) == 4 and data[0] & 0xb == 9 and not data[2] & 1,
                    'DPC disabled, nonfatal enabled or trigger pending')
            return
        pos = header >> 20
    raise ValueError('Missing or malformed DPC capability')


def verify_enrollment(e):
    from reversible import enrolled_pair, verify_profile
    selectors(e)
    rows = witness()
    require(set(rows) == {g['bdf'] for g in e['gpus'].values()} and
            all(healthy(v) for v in rows.values()), 'Unhealthy or unprotected GPU')
    snapshot = pci()
    for g in e['gpus'].values():
        bdf = g['bdf']
        pair = verify_profile(snapshot, bdf)
        if 'pci' in e:
            require(pair == enrolled_pair(e['pci'], bdf), 'GPU profile changed since enrollment')
    for port in e['ports']:
        if e['switch_fence'].get('runtime_ports') is True:
            require(read(ROOT / port / 'lab_gpu_isolation') == 'released',
                    'Populated port is isolated')
        with (ROOT / port / 'config').open('rb', buffering=0) as f:
            dpc_ready(f)
    if e['switch_fence'].get('branch_rebuild'):
        require(not live.native(e) and not e.get('native_job_adapters'),
                'No branch reconstruction adapter for native jobs')


def lost_pair(rows, bdfs):
    require(len(set(bdfs)) == 2 and all(b in rows and rows[b][1:] == (3, 0, 2)
                                        for b in bdfs),
            'Both GPU domains must be independently lost, closed and unused')


def bus_lost(config):
    require(len(config) == 64 and config[:4] == bytes.fromhex('f8115240')
            and config[14] & 0x7f == 1 and not config[4] & 7
            and config[24:27] == bytes(3), 'Switch not in confirmed bus-reset state')


def check_bus(p):
    with (ROOT / p['upstream'] / 'config').open('rb') as f:
        bus_lost(f.read(64))
    with (ROOT / p['root_port'] / 'config').open('rb') as f:
        config = f.read(64)
    require(len(config) == 64 and config[25] == int(p['upstream'][5:7], 16)
            and config[26] >= config[25] > 0, 'Parent bus changed')


class BranchPending(ValueError):
    """No hardware operation attempted. Never consume or renew authorization."""


def reset_snapshot(p):
    check_bus(p)
    if p.get('evidence') == sf.ROOT_CONFIG_LOSS:
        # The software epoch remains closed on the old children. Hardware
        # containment and the interrupt must have completed at the parent.
        from switch_windows import dpc
        require(not dpc(p['root_port'], False)[0] & 0x19, 'Root DPC still active')
    for b in (p['root_port'], p['upstream']):
        require(read(ROOT / b / 'current_link_width') == '16' and
                read(ROOT / b / 'current_link_speed') == '16.0 GT/s PCIe',
                'Switch uplink changed: ' + b)
    with (ROOT / p['management'] / 'config').open('rb', buffering=0) as f:
        cfg = f.read(64)
    require(len(cfg) == 64 and cfg[:4] == bytes.fromhex('f8115240') and
            not cfg[4] & 7 and cfg[14] & 0x7f == 0, 'Management function still active')
    for b in p['ports'] + p['quarantine_gpu_bdfs']:
        with (ROOT / b / 'config').open('rb', buffering=0) as f:
            require(f.read(32) == b'\xff' * 32, 'Reachability changed: ' + b)


def ready_pair(w, *, allow_persistence=False):
    """Check both PCI lifetimes without changing the hardware admission epoch."""
    p = w.plan
    closed = p.get('evidence') == sf.ROOT_CONFIG_LOSS
    require((closed or p.get('evidence') == sf.CONFIG_LOSS)
            and p == sf.expected_branch(w.e, p), 'Unapproved switch recovery')
    reset_snapshot(p)
    rows = witness()
    targets = p['quarantine_gpu_bdfs']
    require(set(rows) == {g['bdf'] for g in w.e['gpus'].values()} and
            all(healthy(r) for b, r in rows.items() if b not in targets) and
            all(rows[b][1] == 3 and rows[b][3] == (2 if closed else 0) for b in targets),
            'Expected both GPUs independently lost with matching guards and healthy survivors')
    if any(rows[b][2] for b in targets):
        if allow_persistence and BRANCH_GUARD.with_name('close_for_resize').is_file():
            from branch_persistence import PROFILE, owner
            if PROFILE.is_file():
                try:
                    holder = owner(w, rows)
                    require(w.r.setdefault('persistence_owner', holder) == holder,
                            'Persistence process changed')
                    return {b: rows[b] for b in targets}
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    raise BranchPending('Persistence is not the sole verified holder') from exc
        counts = ', '.join(f'{b}={rows[b][2]}' for b in targets)
        raise BranchPending('NVIDIA users still hold independently lost GPUs: ' + counts)
    if not closed and not BRANCH_GUARD.is_file():
        raise BranchPending('Branch guard module not loaded')
    return {b: rows[b] for b in targets}


def close_admission(w, proof, initial):
    p = w.plan
    require(p == sf.config_loss_plan(w.e, p['root_port']), 'Unapproved closure')
    proof.check(w)
    live.checked_tree(w)
    sf.confirm(w, p)
    require(ready_pair(w) == initial, 'Target identities changed')
    staged = BRANCH_GUARD.with_name('close_for_resize')
    sizing = staged.is_file()
    if sizing:
        require(all(staged.with_name(name).is_file() for name in ('ack_empty', 'finish_resize')),
                'Incomplete sizing guard')
    w.identity()
    w.run(['python3', '-I', '-c',
           'import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2]+"\\n")',
           str(staged if sizing else BRANCH_GUARD), p['upstream']], 10)
    # Never assume that a successful write is equivalent to verified closure.
    rows = witness()
    lost_pair(rows, p['quarantine_gpu_bdfs'])
    require(all(rows[b][:3] == row[:3] for b, row in initial.items()),
            'Target changed during closure')
    w.r['switch_admission_closed'] = True
    w.r['sizing_active'] = sizing
    w.save()


def clients(w):
    rows = w.run(['nvidia-smi', '--query-compute-apps=pid,gpu_uuid', '--format=csv,noheader'], 30)
    apps = []
    for row in rows.splitlines():
        pid, u = map(str.strip, row.split(','))
        require(pid.isdigit() and int(pid) > 1 and u in w.plan['expected_survivors'],
                'Unknown client or target still in use')
        start = read(Path('/proc') / pid / 'stat').rsplit(')', 1)[1].split()[19]
        apps.append((pid, start, u))
    return sorted(apps)


def signature(w):
    require(not (MODULE / 'nvidia_peermem').exists(), 'Unverified external peer ownership')
    modules = {m: ((MODULE / m).stat().st_ino, sf.digest(MODULE / m / 'notes/.note.gnu.build-id'))
               for m in ('nvidia', 'nvidia_uvm', 'nvidia_fs') if m != 'nvidia_fs' or w.e.get(m)}
    require((MODULE / 'nvidia_fs').exists() == bool(w.e.get('nvidia_fs')), 'GDS driver changed')
    return modules, clients(w)


class Continuity:
    def __init__(self, w):
        self.start = signature(w)
        self.survivors = self.sample(w)
        self.check(w)

    @staticmethod
    def sample(w):
        gpus, rows = w.gpu(), witness()
        keep = {}
        for uuid in w.plan['expected_survivors']:
            g = w.e['gpus'][uuid]
            b = g['bdf']
            d = ROOT / b
            require(gpus[uuid]['action'] == 'None' and gpus[uuid]['bdf'] == b
                    and gpus[uuid]['width'] >= g['width'] and healthy(rows[b])
                    and (d / 'driver').resolve().name == 'nvidia', 'Survivor unhealthy')
            keep[uuid] = (d.stat().st_ino, (d / 'driver').lstat().st_ino, rows[b][0])
        allowed = {g['bdf'] for g in w.e['gpus'].values()}
        require(set(gpus) <= set(w.e['gpus']) and set(rows) <= allowed, 'Unregistered GPU')
        return keep

    def check(self, w):
        rebuilding = ()
        if (w.e.get('switch_fence', {}).get('runtime_ports') is True and
                w.plan['action'] == 'recover_switch' and w.r.get('branch_driver_kept')):
            require(w.plan == sf.expected_branch(w.e, w.plan) and
                    w.r.get('drain_scope') == w.plan['quarantine_gpu_uuids'],
                    'Unexpected branch removal')
            rebuilding = w.plan['ports']
        selectors(w.e, rebuilding=rebuilding)
        require(self.start == signature(w) and self.survivors == self.sample(w),
                'Driver, binding or survivor process changed')
        w.check_kernel_log_window()

    def before_remove(self, w, b):
        p = w.plan
        self.check(w)
        sf.confirm_pair(w, p)
        if b == p['upstream']:
            if p.get('evidence') == sf.CONFIG_LOSS:
                require(w.r.get('switch_admission_closed') is True, 'Missing branch closure')
            if p.get('evidence') in (sf.CONFIG_LOSS, sf.ROOT_CONFIG_LOSS):
                reset_snapshot(p)
            else:
                check_bus(p)
            rows = witness()
            lost_pair(rows, p['quarantine_gpu_bdfs'])
            if p.get('evidence') == sf.ROOT_CONFIG_LOSS:
                require({b: rows[b] for b in p['quarantine_gpu_bdfs']} == self.root_empty,
                        'Closed target identity changed')
        else:
            require(b == p['management'] and not (ROOT / p['upstream']).exists()
                    and not set(witness()).intersection(p['quarantine_gpu_bdfs']),
                    'Target driver did not detach')


def prepare(w):
    """Read-only hardware preflight shared with incident diagnostics."""
    e, p = w.e, w.plan
    require(e['switch_fence'].get('branch_rebuild') is True and sf.per_gpu(e)
            and not live.native(e) and not e.get('native_job_adapters')
            and p == sf.expected_branch(e, p) and p['action'] == 'recover_switch',
            'Unapproved branch')
    w.start_kernel_log_window()
    w.validate_isolations()
    w.r['pci_before'] = pci()
    containers = w.preflight_workloads()
    live.preflight(w, containers, w.services())
    require(set(w.r['managed_before'] + w.r['vllm_before']) <= set(p['expected_survivors']),
            'Target workload still present')
    sf.confirm(w, p)
    live.checked_tree(w)
    if p.get('evidence') in (sf.CONFIG_LOSS, sf.ROOT_CONFIG_LOSS):
        # A park process may still be exiting. Classify an occupied failed
        # pair as pending before collecting the six surviving clients.
        initial = ready_pair(w, allow_persistence=True)
        proof = Continuity(w)
    else:
        proof = Continuity(w)
        proof.before_remove(w, p['upstream'])
        initial = None
    return proof, initial


def recover(w, recheck, consume, enrollment):
    e, p = w.e, w.plan
    proof, initial = prepare(w)
    config_loss = p.get('evidence') == sf.CONFIG_LOSS
    if config_loss and BRANCH_GUARD.with_name('close_for_resize').is_file():
        import switch_windows  # Resolve dependencies before spending authorization.
        require(all(BRANCH_GUARD.with_name(k).is_file() for k in ('ack_empty', 'finish_resize')),
                'Incomplete sizing guard')
    recheck()
    if initial is not None:
        proof.check(w)
        live.checked_tree(w)
        require(ready_pair(w, allow_persistence=True) == initial,
                'Target changed before branch recovery')
    consume(w)
    w.r.update(branch_driver_kept=True, drain_scope=p['quarantine_gpu_uuids'],
               survivor_processes=proof.start[1], driver_witness=proof.start[0])
    w.save()
    try:
        if w.r.get('persistence_owner'):
            from branch_persistence import pause
            pause(w, initial)
            proof.check(w)
            live.checked_tree(w)
            empty = ready_pair(w)
            require(all(empty[b][0] == initial[b][0] for b in initial), 'Target changed during release')
            initial = empty
        if config_loss:
            close_admission(w, proof, initial)
        elif p.get('evidence') == sf.ROOT_CONFIG_LOSS:
            # Old children are already closed by the kernel's root DPC epoch.
            # Do not write close_branch or enable the no-DPC sizing path.
            proof.root_empty = initial
            proof.before_remove(w, p['upstream'])
            require(ready_pair(w) == initial, 'Closed targets changed before removal')
        complete = live.rebuild(w, continuity=proof)
    finally:
        if w.r.get('persistence_stop_requested'):
            from branch_persistence import resume
            resume(w)
    proof.check(w)
    require(complete or p.get('evidence') not in (sf.CONFIG_LOSS, sf.ROOT_CONFIG_LOSS),
            'Branch did not return intact. Leave boot policy unchanged for review')
    failed = [] if complete else p['quarantine_gpu_uuids']
    expected = sorted(set(e['gpus']) - set(failed))
    rows = witness()
    require(set(rows) == {e['gpus'][u]['bdf'] for u in expected}
            and all(healthy(v) for v in rows.values()), 'Incomplete or unguarded driver return')
    if failed:
        require(not live.checked_tree(w), 'Partial branch return requires review')
        sf.persist_pair(w, enrollment, drained=True, targets=p['quarantine_gpu_bdfs'])
    w.r.update(live_recovered=complete, failed_uuids=failed, expected_after_recovery=expected)
    require(sf.digest(e['peer_check']) == e['peer_sha256'], 'Peer probe changed')
    w.validate(Path(__file__).with_name('roundtrip.py').read_text(), expected=expected)
    proof.check(w)
    live.checked_tree(w)
    w.validate_isolations()
    if complete:
        verify_enrollment(e)
    require(set(w.r['survivors']) == set(expected), 'Validation incomplete')
    w.r.update(managed_after=w.r['managed_before'], vllm_after=w.r['vllm_before'],
               survivor_admission_opened=True, passed=True)
    w.phase('gpu_isolation_validated' if failed else 'switch_recovered_validated')
