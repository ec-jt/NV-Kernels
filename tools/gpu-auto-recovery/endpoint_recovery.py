"""One local DPC loss, no shared-driver fallback, no survivor drain."""
import branch_persistence as persistence
import branch_recovery as branch
import live_switch as live
import reversible as rev
import switch_fence as sf
from executor import ROOT, pci, read
from switch_fence import require


def target(w, *, allow_persistence):
    """Require independent RM loss and a closed PCI guard on this exact BDF."""
    u, = w.plan['quarantine_gpu_uuids']
    require(w.plan == sf.single_plan(w.e, u, 'missing'), 'Not a confirmed single endpoint loss')
    g = w.e['gpus'][u]
    b = g['bdf']
    if w.e['switch_fence'].get('downstream_rebuild') is True:
        import downstream
        downstream.profile(w.e)
    else:
        require(w.e['switch_fence'].get('runtime_ports') is True and rev.selected(w) == u
                and read(ROOT / g['port'] / 'lab_gpu_isolation') == 'released',
                'Unexpected runtime gate')
    rows = branch.witness()
    require(b in rows and rows[b][1] == 3 and rows[b][3] == 2,
            'Target not independently lost and closed')
    if rows[b][2]:
        if not allow_persistence:
            raise branch.BranchPending('Target references remain')
        try:
            owner = persistence.owner(w, rows)
        except (ValueError, RuntimeError, OSError, AssertionError) as exc:
            raise branch.BranchPending('Waiting for target owners to exit') from exc
        require(owner == w.r.setdefault('persistence_owner', owner), 'Target owner changed')
    return {b: rows[b]}


class Survivors:
    def __init__(self, w, initial):
        self.proof = branch.Continuity(w)
        self.initial = initial

    def check(self, w, step):
        self.proof.check(w)
        if step == 'bridge_absent':
            # reconstruct() immediately compares the full tree minus the
            # selected bridge and its two children before permitting rescan.
            require(w.e['switch_fence'].get('downstream_rebuild') is True,
                    'Unexpected bridge removal')
            return
        live.checked_tree(w)
        if step == 'before_detach':
            now = target(w, allow_persistence=False)
            for b in now:
                require(now[b] == (self.initial[b][0], 3, 0, 2),
                        'Target changed before detach')
        elif step == 'before_fence':
            b, = w.plan['quarantine_gpu_bdfs']
            row = branch.witness().get(b)
            require(not row or row[2] == 0, 'New endpoint has active users')
        w.r['continuity_step'] = step

    def prove(self, w, expected):
        self.check(w, 'after_rebind')
        rows = branch.witness()
        require(set(rows) == {w.e['gpus'][u]['bdf'] for u in expected} and
                all(branch.healthy(v) for v in rows.values()), 'Unhealthy driver return')


def recover(w, recheck, consume, enrollment):
    e, p = w.e, w.plan
    require(not live.native(e) and not e.get('native_job_adapters') and
            e['switch_fence'].get('branch_rebuild') is True, 'Unsupported workload profile')
    w.start_kernel_log_window()
    w.validate_isolations()
    w.r['pci_before'] = pci()
    containers = w.preflight_workloads()
    live.preflight(w, containers, w.services())
    if not set(w.r['managed_before'] + w.r['vllm_before']) <= set(p['expected_survivors']):
        raise branch.BranchPending('Waiting for target workload to exit')
    sf.confirm(w, p)
    live.checked_tree(w)
    initial = target(w, allow_persistence=True)
    proof = Survivors(w, initial)
    rebuild = e['switch_fence'].get('downstream_rebuild') is True
    if rebuild:
        import downstream
        downstream.preflight(w)
    recheck()
    proof.check(w, 'authorization')
    require(target(w, allow_persistence=True) == initial, 'Target changed before recovery')
    consume(w)
    w.r.update(endpoint_scope=p['quarantine_gpu_uuids'], drain_scope=p['quarantine_gpu_uuids'],
               driver_preserved=True, branch_driver_kept=True,
               survivor_processes=proof.proof.start[1], driver_witness=proof.proof.start[0])
    w.save()
    try:
        if w.r.get('persistence_owner'):
            persistence.pause(w, initial)
        if rebuild:
            downstream.reconstruct(w, proof)
        else:
            rev.recover_endpoint(w, enrollment, continuity=proof)
    finally:
        if w.r.get('persistence_stop_requested'):
            persistence.resume(w)
    proof.prove(w, w.r['expected_after_recovery'])
    require(set(w.r['survivors']) == set(w.r['expected_after_recovery']),
            'Missing survivor validation')
    if w.r['live_recovered']:
        branch.verify_enrollment(e)
        if rebuild:
            w.resource_check(e['gpus'])
    w.r.update(managed_after=w.r['managed_before'], vllm_after=w.r['vllm_before'],
               survivor_admission_opened=True, passed=True)
    w.phase('gpu_recovered_validated' if w.r['live_recovered'] else 'gpu_isolation_validated')
