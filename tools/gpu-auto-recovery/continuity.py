"""One boot-scoped trial with independently confined CUDA diagnostic clients.

The systemd unit pins a root-created manifest by SHA-256. Absence of the
opt-in keeps the normal workload adapters. Invalid opt-in always fails closed.
No process signals, global drain, module changes or branch reset here.
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path

import live_switch as live
import reversible as rev
import storage_guard
import switch_fence as sf
from executor import ROOT, STATE, pci, read
from switch_fence import require

RUN = Path('/run/lab-gpu-context')
MANIFEST = RUN / 'active.json'
PROBE = RUN / 'copy.py'
CTL = STATE / 'control.json'


def load_trial(pin, w, enrollment):
    require(re.fullmatch('[0-9a-f]{64}', pin) and RUN.is_dir() and not RUN.is_symlink()
            and RUN.stat().st_uid == 0 and not RUN.stat().st_mode & 0o022, 'Untrusted trial directory')
    data = MANIFEST.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin and MANIFEST.stat().st_uid == 0
            and not MANIFEST.is_symlink() and not MANIFEST.stat().st_mode & 0o022, 'Trial changed')
    m = json.loads(data)
    require(m['boot'] == w.e['boot'] and m['host_uuid'] == w.e['host_uuid']
            and m['enrollment'] == sf.digest(enrollment) and m['script'] == sf.digest(PROBE)
            and 0 < m['expires'] - time.monotonic() <= 1800, 'Wrong or expired trial')
    return m


def scope(w, m):
    e, p = w.e, w.plan
    u = m['target']
    require(p['action'] == 'recover_gpu' and p['fault'] == 'missing'
            and rev.selected(w) == u and p == sf.single_plan(e, u, 'missing')
            and m['port'] == e['gpus'][u]['port'] and m['bdf'] == e['gpus'][u]['bdf']
            and not e.get('offline') and not e.get('native_units') and not e.get('native_job_adapters')
            and not e['switch_fence'].get('managed_pairs') and not e['switch_fence'].get('cpu_scheduler')
            and live.idle_only(e) and len(e['gpus']) == len(m['jobs']) == 8
            and set(m['jobs']) == set(e['gpus']) and m['scope'] == 'independent',
            'Only the independent trial endpoint may be recovered')
    proof = m.get('p2p_before', {})
    require(proof.get('boot') == e['boot'] and proof.get('target') == m['bdf']
            and proof.get('output', '').count('PASS 64MiB peer copy') == 2
            and m.get('bar1_peers', 0) > 0, 'Missing bidirectional P2P or live BAR1 evidence')
    for key in ('pid', 'minor', 'unit'):
        require(len({j[key] for j in m['jobs'].values()}) == len(m['jobs']), 'Overlapping diagnostics')
    require(all(g['bdf'] == m['jobs'][k]['bdf'] for k, g in e['gpus'].items()), 'GPU moved')


def driver(m):
    base = Path('/sys/module')
    for name in ('nvidia', 'nvidia_uvm'):
        path = base / name
        require(path.stat().st_ino == m['modules'][name]['inode']
                and sf.digest(path / 'notes/.note.gnu.build-id') == m['modules'][name]['sha256'],
                'Driver incarnation changed')
    target = m['target'] + '@' + m['bdf'] + '/' + m['port']
    targets = read(base / 'nvidia_uvm/parameters/uvm_lab_loss_target').split(',')
    require(targets == m.get('uvm_targets', [target]) and targets.count(target) == 1,
            'Missing UVM containment')


def progress(job):
    path = RUN / (job['unit'] + '.jsonl')
    with path.open('rb') as f:
        f.seek(max(0, path.stat().st_size - 4096))
        rows = f.read().split(b'\n')
    return json.loads(rows[-2])


def attest(job, uuid):
    pid = job['pid']
    proc = Path('/proc') / str(pid)
    unit = job['unit']
    require(re.fullmatch(r'lab-ctx-[0-9]+', unit) and int(pid) > 1
            and read(proc / 'cgroup') == '0::/system.slice/' + unit + '.service'
            and read(proc / 'stat').rsplit(')', 1)[1].split()[19] == job['start']
            and (proc / 'cmdline').read_bytes().split(b'\0') == [
                b'/usr/bin/python3', b'-IB', os.fsencode(PROBE), uuid.encode(), job['bdf'].encode(), b''],
            'Diagnostic PID or ownership changed')
    nodes = set()
    for fd in (proc / 'fd').iterdir():
        try:
            name = os.readlink(fd)
        except FileNotFoundError:
            continue
        if re.fullmatch(r'/dev/nvidia[0-9]+', name):
            nodes.add(name)
    require(nodes == {'/dev/nvidia' + str(job['minor'])}, 'Foreign or missing device handle')
    row = progress(job)
    require(row['uuid'] == uuid and row['pid'] == pid and row['bdf'] == job['bdf']
            and row['context'] == job['context'] and row['tag'] == 'ok'
            and row['copies'] > job['copies'] and 0 <= time.monotonic() - row['stamp'] < 2,
            'CUDA context stalled, exited or changed')
    return row


def check_apps(output, jobs):
    pairs = [tuple(x.strip() for x in line.split(',')) for line in output.splitlines()]
    expected = {(str(j['pid']), u) for u, j in jobs.items()}
    require(len(pairs) == len(expected) and set(pairs) == expected, 'Unexpected CUDA clients')


def clean_target(w, m):
    # The NVIDIA driver waits indefinitely on removal with an open device.
    # Refuse unknown owners. Read-only monitoring clients can be transient.
    path = '/dev/nvidia' + str(m['jobs'][m['target']]['minor'])
    for _ in range(6):
        w.run(['fuser', '-v', path], 5, False)
        row = w.r['commands'][-1]
        if row['rc'] == 1 and not row['out'].strip() and not row['err'].strip():
            return
        time.sleep(0.3)
    raise ValueError('Target has an open client or ownership could not be verified')


class Trial:
    def __init__(self, m):
        self.m = m
        self.survivors = {u: j for u, j in m['jobs'].items() if u != m['target']}

    def check(self, w, tag):
        m = self.m
        driver(m)
        storage_guard.verify(w)
        require(time.monotonic() < m['expires'] and sf.digest(PROBE) == m['script']
                and not (RUN / 'stop').exists(), 'Trial ended or script changed')
        for name in ('nvidia-persistenced', 'nvidia_gpu_exporter'):
            require(w.run(['systemctl', 'show', '-p', 'ActiveState', '--value', name]) == 'inactive',
                    'Unexpected monitoring client')
        check_apps(w.run(['nvidia-smi', '--query-compute-apps=pid,gpu_uuid', '--format=csv,noheader'], 20),
                   self.survivors)
        gpus = w.gpu()
        require(set(self.survivors) <= set(gpus) <= set(m['jobs']), 'Survivor lost or unknown GPU')
        samples = {}
        for u, job in self.survivors.items():
            dev = ROOT / job['bdf']
            require(gpus[u] == dict(action='None', width=16, bdf=job['bdf'])
                    and dev.stat().st_ino == job['inode'] and (dev / 'driver').resolve().name == 'nvidia'
                    and (dev / 'driver').lstat().st_ino == job['binding'], 'Survivor changed')
            samples[u] = attest(job, u)
        w.r.setdefault('continuity', {})[tag] = samples
        w.save()
        if tag in ('before_detach', 'before_fence'):
            clean_target(w, m)

    def prove(self, w, expected):
        # First prove fresh CUDA on the endpoint with the original seven
        # contexts alive. The standard full validation follows this sample.
        m = self.m
        self.check(w, 'after_rebind')
        if m['target'] in expected:
            result = json.loads(w.run(['/usr/bin/python3', '-IB', str(Path(__file__).with_name('roundtrip.py')),
                                       m['bdf'], m['target']], 35))
            require(result['passed'] and result['bdf'] == m['bdf'], 'Returned GPU failed CUDA')
            w.r['endpoint_cuda'] = result
        time.sleep(1)
        self.check(w, 'after_cuda')


def recover(w, recheck, consume, enrollment, pin):
    m = load_trial(pin, w, enrollment)
    scope(w, m)
    require(sf.digest(CTL) == m['control'] and not (RUN / 'stop').exists(), 'Trial budget changed')
    trial = Trial(m)
    w.r['pci_before'] = pci()
    live.checked_tree(w)
    require(rev.keep_driver(w), 'Peer recovery requested')
    # Only this trial's single-GPU process observes this file. Never signal
    # another process or fall back to draining healthy jobs.
    (RUN / 'release-target').touch(exist_ok=True)
    for _ in range(40):
        if not Path('/proc', str(m['jobs'][m['target']]['pid'])).exists():
            break
        time.sleep(0.25)
    else:
        raise ValueError('Target context did not exit')
    trial.check(w, 'preflight')
    clean_target(w, m)
    require(rev.keep_driver(w), 'Peer health changed')
    recheck()
    require(load_trial(pin, w, enrollment) == m and sf.digest(CTL) == m['control'], 'Authorization changed')
    consume(w)
    w.r.update(drain_started=True, drain_scope=[m['target']], trial_sha256=pin,
               managed_before=[], managed_after=[], vllm_before=[], vllm_after=[], cpu_kept=[])
    w.phase('target_released')
    w.start_kernel_log_window()
    rev.recover_endpoint(w, enrollment, continuity=trial)
    trial.check(w, 'validated')
    require(w.gpu() == w.r['survivors'], 'Final population changed')
    w.check_kernel_log_window()
    w.r.update(passed=True, survivor_admission_opened=True)
    w.phase('gpu_isolation_validated' if w.r['failed_uuids'] else 'gpu_recovered_validated')


def corroborate(incident, pin, command):
    """Join a locally contained DPC with an Xid logged during slow sampling.

    Never rewrite the recorder's capture or infer Xid from a missing card.
    Use only actual same-boot kernel rows inside the original policy window.
    """
    data = MANIFEST.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin, 'Changed pilot manifest')
    m = json.loads(data)
    stamp = incident['captured_at']
    if not m['utc'] <= stamp <= time.time() or time.monotonic() >= m['expires']:
        return None
    if incident.get('manual') or time.time() - stamp > 180:
        return incident
    port = m['port']
    local = [event for event in incident.get('trigger', [])
             if event.get('kind') == 'kernel' and event.get('boot', '').replace('-', '') == m['boot'].replace('-', '')
             and (match := sf.LOCAL_DPC.fullmatch(event['message'])) and match[1].lower() == port]
    if len(local) != 1:
        return incident
    start = int(local[0]['realtime_us']) / 1e6
    if not max(stamp - 5, m['utc']) <= start <= stamp:
        return incident
    args = ['journalctl', '-b', '-k', '--no-pager', '-o', 'json', '--since=@' + str(int(start)),
            '--until=@' + str(int(stamp + 6)), '-g', 'NVRM: Xid|DPC: containment']
    rows = []
    for line in command(args, 12).splitlines():
        event = json.loads(line)
        ts = int(event['__REALTIME_TIMESTAMP']) / 1e6
        if (event['_BOOT_ID'] != m['boot'].replace('-', '') or event['_TRANSPORT'] != 'kernel'
                or not start <= ts <= stamp + 5):
            continue
        rows.append(dict(kind='kernel', boot=event['_BOOT_ID'], realtime_us=event['__REALTIME_TIMESTAMP'],
                         message=event['MESSAGE']))
    if (sum('DPC: containment' in r['message'] for r in rows) != 1
            or not any(r['message'] == local[0]['message'] for r in rows)
            or {b.lower() + '.0' for r in rows for b in sf.XID.findall(r['message'])} != {m['bdf']}):
        return incident
    return dict(incident, recent_events=incident.get('recent_events', []) + rows)
