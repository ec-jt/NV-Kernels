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
        'TriggeredBy', 'DropInPaths', 'ExecStop')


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


def owner(w, rows):
    stamp = pinned(w)
    fields = ['MainPID', 'ActiveState', 'ControlGroup', 'FragmentPath', *VETO]
    info = dict(line.split('=', 1) for line in w.run(
        ['systemctl', 'show', UNIT, '--property=' + ','.join(fields)], 15).splitlines())
    pid = info['MainPID']
    require(info['ActiveState'] == 'active' and pid.isdigit() and int(pid) > 1
            and info['ControlGroup'] == GROUP and info['FragmentPath'] == '/etc/systemd/system/' + UNIT
            and all(info[key] == '' for key in VETO), 'Unexpected persistence service dependencies')
    proc = Path('/proc') / pid
    require((proc / 'exe').resolve(strict=True) == BINARY and
            sf.digest(proc / 'exe') == sf.digest(BINARY) and
            read(Path('/sys/fs/cgroup' + GROUP) / 'cgroup.procs').split() == [pid],
            'Unexpected persistence process')
    start = read(proc / 'stat').rsplit(')', 1)[1].split()[19]
    for b in w.plan['quarantine_gpu_bdfs']:
        minor, state, users, guard = rows[b]
        require(state == 3 and users > 0 and guard == 0 and
                w.run(['fuser', '/dev/nvidia' + str(minor)], 12).split() == [pid],
                'An application or unknown owner still holds a target')
    return dict(pid=pid, start=start, profile=stamp)


def pause(w, rows):
    proof = w.r['persistence_owner']
    require(owner(w, rows) == proof, 'Persistence ownership changed')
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
