"""Opt-in temporary release of the NVIDIA persistence daemon's device handles."""
import json
from pathlib import Path
import time

from executor import read
import switch_fence as sf
from switch_fence import require

UNIT = 'nvidia-persistenced.service'
PROFILE = Path(__file__).with_name('persistence-release.json')
BINARY = Path('/usr/bin/nvidia-persistenced')
GROUP = '/system.slice/' + UNIT
FILES = {str(BINARY), '/etc/systemd/system/' + UNIT,
         '/usr/local/sbin/nvidia-gpu-setup.sh', '/usr/bin/nvidia-modprobe', '/usr/bin/nvidia-smi'}
VETO = ('PartOf', 'ConsistsOf', 'BoundBy', 'RequiredBy', 'PropagatesStopTo',
        'TriggeredBy')


def check_dropins(w, paths):
    if not paths:
        return
    # The retired port gate remains installed for the manual rescue entry.
    # Accept exactly its enrollment-pinned ordering edges, only while skipped.
    spec = w.e['switch_fence']
    path = '/etc/systemd/system/nvidia-persistenced.service.d/92-port24-124.conf'
    require(spec.get('runtime_ports') is True and paths == path and
            spec.get('pinned_files', {}).get(path) == sf.digest(path) and
            read(path).splitlines() == ['[Unit]', 'Requires=sisc-gpu-fence.service',
                                        'After=sisc-gpu-fence.service'] and
            w.run(['systemctl', 'show', 'sisc-gpu-fence.service',
                   '-p', 'ActiveState', '--value'], 10) == 'inactive' and
            w.run(['systemctl', 'show', 'sisc-gpu-fence.service',
                   '-p', 'ConditionResult', '--value'], 10) == 'no',
            'Unverified persistence drop-in or active boot fence')


def verify_stop(w):
    # systemctl show can omit an empty command array even with --all.
    # Require positive evidence from the loaded service on the system bus.
    prop = json.loads(w.run([
        'busctl', '--system', '--json=short', 'get-property', 'org.freedesktop.systemd1',
        '/org/freedesktop/systemd1/unit/nvidia_2dpersistenced_2eservice',
        'org.freedesktop.systemd1.Service', 'ExecStop'], 10))
    require(prop == {'type': 'a(sasbttttuii)', 'data': []},
            'Unexpected or unreadable persistence stop command')


def pinned(w):
    for item in (PROFILE.parent, PROFILE):
        require(not item.is_symlink() and item.stat().st_uid == 0 and not item.stat().st_mode & 0o022,
                'Untrusted persistence profile')
    profile = json.loads(PROFILE.read_text())
    require(profile['host_uuid'] == w.e['host_uuid'] and
            profile['config_sha256'] == w.e['switch_fence']['config_sha256'] and
            set(profile['files']) == FILES and all(sf.digest(k) == v for k, v in profile['files'].items()),
            'Persistence profile changed')
    return sf.digest(PROFILE)


def single_allowed(w):
    if w.e['switch_fence'].get('downstream_rebuild') is True:
        from downstream import profile
        profile(w.e)
        return True
    return w.e['switch_fence'].get('runtime_ports') is True


def sole_holder(w, rows):
    """Read-only process evidence. This cannot authorize a reset or a stop."""
    targets = w.plan['quarantine_gpu_bdfs']
    single = w.plan.get('action') == 'recover_gpu' and single_allowed(w)
    count = 1 if single else 2
    require(len(targets) == len(set(targets)) == count and
            len({rows[b][0] for b in targets}) == count, 'Ambiguous persistence devices')
    stamp = pinned(w)
    fields = ['MainPID', 'ActiveState', 'ControlGroup', 'FragmentPath', 'NeedDaemonReload',
              'DropInPaths', *VETO]
    info = dict(line.split('=', 1) for line in w.run(
        ['systemctl', 'show', UNIT, '--property=' + ','.join(fields)], 15).splitlines())
    pid = info['MainPID']
    require(info['ActiveState'] == 'active' and pid.isdigit() and int(pid) > 1
            and info['ControlGroup'] == GROUP and info['FragmentPath'] == '/etc/systemd/system/' + UNIT
            and info['NeedDaemonReload'] == 'no' and all(info[key] == '' for key in VETO),
            'Unexpected persistence service dependencies')
    check_dropins(w, info['DropInPaths'])
    verify_stop(w)
    proc = Path('/proc') / pid
    require((proc / 'exe').resolve(strict=True) == BINARY and
            sf.digest(proc / 'exe') == sf.digest(BINARY) and
            read(Path('/sys/fs/cgroup' + GROUP) / 'cgroup.procs').split() == [pid],
            'Unexpected persistence process')
    start = read(proc / 'stat').rsplit(')', 1)[1].split()[19]
    for b in targets:
        minor, _, users, _ = rows[b]
        require(users > 0 and
                w.run(['fuser', '/dev/nvidia' + str(minor)], 12).split() == [pid],
                'An application or unknown owner still holds a target')
    require(read(proc / 'stat').rsplit(')', 1)[1].split()[19] == start and
            w.run(['systemctl', 'show', UNIT, '-p', 'MainPID', '--value'], 10) == pid,
            'Persistence process changed during ownership check')
    return dict(pid=pid, start=start, profile=stamp,
                minors={b: rows[b][0] for b in targets})


def owner(w, rows):
    p = w.plan
    if p.get('action') == 'recover_gpu':
        u, = p['quarantine_gpu_uuids']
        require(single_allowed(w) and p == sf.single_plan(w.e, u, 'missing') and
                rows[w.e['gpus'][u]['bdf']][1::2] == (3, 2),
                'Missing independent, contained endpoint loss')
        return sole_holder(w, rows)
    guard = {sf.CONFIG_LOSS: 0, sf.ROOT_CONFIG_LOSS: 2}.get(p.get('evidence'))
    require(guard is not None and p == sf.expected_branch(w.e, p) and
            all(rows[b][1] == 3 and rows[b][3] == guard for b in p['quarantine_gpu_bdfs']),
            'Independent losses with matching guards required')
    return sole_holder(w, rows)


def pause(w, rows):
    proof = w.r['persistence_owner']
    require(owner(w, rows) == proof, 'Persistence ownership changed')
    _stop_verified(w, rows)


def _stop_verified(w, rows):
    from branch_recovery import witness
    proof = w.r['persistence_owner']
    current = witness()
    require(all(current[b] == rows[b] for b in w.plan['quarantine_gpu_bdfs']),
            'Target state changed before stopping persistence')
    require(sole_holder(w, current) == proof, 'Persistence ownership changed before stop')
    w.identity()
    w.r['persistence_stop_requested'] = True
    w.save()
    w.run(['systemctl', 'stop', UNIT], 60)
    require(w.run(['systemctl', 'show', UNIT, '-p', 'ActiveState', '--value'], 10) == 'inactive'
            and not (Path('/proc') / proof['pid']).exists(), 'Persistence did not release')
    time.sleep(1)


def resume(w):
    require(pinned(w) == w.r['persistence_owner']['profile'], 'Persistence profile changed')
    w.identity()
    w.run(['systemctl', 'start', UNIT], 90)
    require(w.run(['systemctl', 'is-active', UNIT], 10) == 'active', 'Persistence did not return')
    w.r['persistence_restored'] = True
    w.save()
