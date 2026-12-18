"""Separate GPU validation from one explicitly held data volume."""
import re
from pathlib import Path

from executor import BDF, read
from switch_fence import digest, require

SYSTEM = Path('/etc/systemd/system')
MARKER = Path('/var/lib/lab-gpu-recover/storage-offline')
BLOCK = Path('/sys/class/block')
SERVICES = ('docker.service', 'containerd.service', 'sisc-node.service')
DROP_IN = '99-lab-storage-offline.conf'


def verify(w):
    """An installed supervisor is safe to leave idle only behind verified holds."""
    e = w.e
    spec = e['switch_fence']
    guard = spec['idle_guard']
    pins = spec['pinned_files']
    mount = guard['offline_mount']
    bdf = guard['nvme_bdf']
    require(set(guard) == {'offline_mount', 'nvme_bdf'}
            and re.fullmatch(r'/mnt/nvme[0-9]+', mount) and BDF.fullmatch(bdf)
            and spec.get('auto_rearm') is True and not spec.get('native_rearm'),
            'Invalid storage hold')
    w.identity()
    require(digest(MARKER) == pins[str(MARKER)]
            and read(MARKER) == ' '.join((e['host_uuid'], mount, bdf)),
            'Wrong storage hold')
    require(not any(row.split()[4] == mount for row in read('/proc/self/mountinfo').splitlines()),
            'Held storage is mounted')
    volume = 'mnt-' + Path(mount).name + '.mount'
    for unit in (volume, 'docker.socket', *SERVICES):
        fields = ('LoadState', 'ActiveState', 'Job', 'DropInPaths', 'MainPID')
        args = ['systemctl', 'show', unit] + ['--property=' + key for key in fields]
        props = dict(line.split('=', 1) for line in w.run(args).splitlines())
        require(not props['Job'] and (props['ActiveState'] == 'inactive'
                or (unit == volume and props['ActiveState'] == 'failed')),
                'Active or queued unit ' + unit)
        if unit in (volume, 'docker.socket'):
            path = SYSTEM / unit
            require(props['LoadState'] == 'masked' and path.is_symlink()
                    and path.readlink() == Path('/dev/null'), 'Missing persistent mask ' + unit)
        else:
            drop = SYSTEM / (unit + '.d') / DROP_IN
            require(props['LoadState'] == 'loaded' and props['MainPID'] == '0'
                    and str(drop) in props['DropInPaths'].split()
                    and digest(drop) == pins[str(drop)]
                    and read(drop) == '[Unit]\nConditionPathExists=!' + str(MARKER),
                    'Missing workload hold ' + unit)


# Only complete kernel messages from a mapped block device qualify. Never
# suppress a line because it happens to contain the name of an NVMe device.
_DEVICE = r'(nvme[0-9]+n[0-9]+(?:p[0-9]+)?)'
_ERRORS = [
    re.compile(r'I/O error, dev ' + _DEVICE + r', sector [0-9]+ op 0x[0-9a-f]+:\([A-Z]+\)'
               r' flags 0x[0-9a-f]+ phys_seg [0-9]+ prio class [0-9]+'),
    re.compile(_DEVICE + r': I/O Cmd\(0x[0-9a-f]+\) @ LBA [0-9]+, [0-9]+ blocks,'
               r' I/O Error \(sct 0x[0-9a-f]+ / sc 0x[0-9a-f]+\)'),
    re.compile(r'XFS \(' + _DEVICE + r'\): log recovery write I/O error at daddr'
               r' 0x[0-9a-f]+ len [0-9]+ error -[0-9]+'),
]


def attributable(line, e, bdf):
    """Use kernel topology metadata only. Never open the device or its mount."""
    if not BDF.fullmatch(bdf):
        return False
    controller = e['pci'].get(bdf, {})
    path = Path(controller.get('path', ''))
    if (controller.get('class') != '0x010802' or not path.is_absolute() or path.name != bdf
            or any(g['root_port'] in path.parts for g in e['gpus'].values())):
        return False
    for pattern in _ERRORS:
        match = pattern.fullmatch(line.strip())
        if match:
            node = BLOCK / match[1]
            try:
                return path / 'nvme' in node.resolve(strict=True).parents
            except (OSError, RuntimeError):
                return False
    return False
