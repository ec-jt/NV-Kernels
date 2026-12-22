#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-2.0
"""Generate a host-scoped recovery drop-in. Load the guard only from ExecStartPre."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

# A root-owned copy receives reviewed values during installation. The repository
# copy is inert. No controller package or /var mount is needed during generation.
PROFILE = None
MODULE = Path('/sys/module/lab_branch_guard')
HOST_CONFIG = Path('/etc/lab-gpu-recover/host.json')
UNIT = 'lab-gpu-recover.service'
PARAMETERS = {'close_branch', 'close_for_resize', 'ack_empty', 'finish_resize'}


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def checked(path, directory=False):
    for entry in (path, *path.parents):
        st = entry.lstat()
        kind = stat.S_ISDIR if directory or entry != path else stat.S_ISREG
        require(kind(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022,
                'Unexpected ownership, type or permissions on ' + str(entry))


def digest(path):
    checked(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def selected(profile):
    return (os.uname().release == profile['release']
            and profile['marker'] in Path('/proc/cmdline').read_text().split()
            and Path('/sys/class/dmi/id/product_uuid').read_text().strip() == profile['host_uuid'])


def validate(profile):
    for name in ('package', 'generator', 'deployment'):
        value = profile[name]
        require(re.fullmatch(r'/[a-zA-Z0-9_./-]+', value) and '..' not in Path(value).parts,
                'Invalid path')
    require(Path(profile['package']).parent == Path(profile['deployment']).parent,
            'Unexpected deployment directory')
    require(Path(profile['generator']).parent == Path('/etc/systemd/system-generators'),
            'Unexpected generator path')
    require(re.fullmatch(r'[0-9a-f]{64}', profile['manifest']) and
            re.fullmatch(r'[0-9a-f]{40}', profile['build_id']), 'Invalid build pin')
    if 'recorder_sha256' in profile:
        require(re.fullmatch(r'[0-9a-f]{64}', profile['recorder_sha256']), 'Invalid recorder pin')


def generate(profile, early):
    if not selected(profile):
        return
    validate(profile)
    out = early / (UNIT + '.d')
    out.mkdir(mode=0o755, parents=True, exist_ok=True)
    dest = out / 'zzzzz-switch-window.conf'
    # Keep the earlier generator's configuration mount and validation commands.
    # A missing or changed mount is a hard failure in ensure().
    body = f"""[Unit]
RequiresMountsFor={profile['package']}
[Service]
ExecStartPre=/usr/bin/python3 -IB {profile['generator']} --ensure
ExecStart=
ExecStart=/usr/bin/python3 -EsB {profile['package']}/controller.py tick
"""
    with dest.open('x') as stream:
        stream.write(body)
    if 'recorder_sha256' in profile:
        watch = early / 'lab-pcie-watch.service.d'
        watch.mkdir(mode=0o755, parents=True, exist_ok=True)
        with (watch / dest.name).open('x') as stream:
            stream.write(f"""[Unit]
RequiresMountsFor={profile['package']}
[Service]
ExecStartPre=/usr/bin/python3 -IB {profile['generator']} --recorder
ExecStart=
ExecStart=/usr/bin/python3 -EsB {profile['package']}/lab-pcie-watch.py
""")


def verify_recorder(profile):
    # The recorder starts independently, before the first recovery tick.
    require(selected(profile), 'Wrong boot or machine')
    validate(profile)
    require(digest(Path(profile['package']) / 'lab-pcie-watch.py') == profile['recorder_sha256'],
            'Recorder changed')


def verify_module(profile):
    require((MODULE / 'initstate').read_text().strip() == 'live', 'Guard is not live')
    note = (MODULE / 'notes/.note.gnu.build-id').read_bytes()
    require(note[16:].hex() == profile['build_id'], 'Loaded guard build mismatch')
    params = MODULE / 'parameters'
    require({p.name for p in params.iterdir()} == PARAMETERS and
            all(stat.S_IMODE((params / name).stat().st_mode) == 0o200 for name in PARAMETERS),
            'Unexpected guard interface')


def ensure(profile):
    require(selected(profile), 'Wrong boot or machine')
    validate(profile)
    package = Path(profile['package'])
    manifest = package / 'manifest.json'
    require(digest(manifest) == profile['manifest'], 'Unapproved manifest')
    meta = json.loads(manifest.read_text())
    require(meta['host_uuid'] == profile['host_uuid'] and meta['release'] == profile['release'],
            'Package belongs to another machine or kernel')
    require(os.path.samefile(HOST_CONFIG, Path(profile['deployment'])) and
            digest(HOST_CONFIG) == meta['config'], 'Host registration changed')
    files = meta['files']
    require({'controller.py', 'branch_recovery.py', 'switch_windows.py',
             'branch_persistence.py', 'lab_branch_guard.ko'} <= files.keys()
            and {p.name for p in package.iterdir()} == set(files) | {'manifest.json'},
            'Unexpected controller bundle')
    for name, expected in files.items():
        require(Path(name).name == name and digest(package / name) == expected,
                'Controller package changed at ' + name)
    if not MODULE.exists():
        # First tick of this boot. The build pin identifies the tested binary
        # even when two custom kernels have the same release string.
        require(digest(Path('/boot/vmlinuz-' + profile['release'])) == meta['kernel_sha'],
                'Kernel image changed')
        require(hashlib.sha256(Path('/sys/kernel/notes').read_bytes()).hexdigest()
                == profile['kernel_notes'], 'Running kernel changed')
        subprocess.run(['/usr/sbin/insmod', str(package / 'lab_branch_guard.ko')],
                       timeout=20, check=True)
    verify_module(profile)


def render(profile, source):
    """Prepare the generator in a private staging directory before publication."""
    validate(profile)
    marker = '\nPROFILE = None\n'
    require(source.count(marker) == 1, 'Expected a pristine generator template')
    return source.replace(marker, '\nPROFILE = ' + repr(profile) + '\n')


if __name__ == '__main__' and PROFILE is not None:
    if sys.argv[1:] == ['--ensure']:
        ensure(PROFILE)
    elif sys.argv[1:] == ['--recorder']:
        verify_recorder(PROFILE)
    else:
        require(len(sys.argv) == 4, 'Expected normal, early and late generator directories')
        os.umask(0o022)
        generate(PROFILE, Path(sys.argv[2]))
