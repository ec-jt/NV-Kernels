#!/usr/bin/python3 -I
"""Select a versioned rev5 recovery controller without replacing the boot or SISC policy."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

# A root-owned copy receives the reviewed host profile at install time.
PROFILE = None
CONFIG = Path('/etc/lab-gpu-recover/host.json')
DROP = 'lab-gpu-recover.service.d/zzzzzzzzzz-controller-pin.conf'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def checked(path):
    for p in [path, *path.parents]:
        s = p.lstat()
        require(s.st_uid == 0 and not s.st_mode & 0o022 and
                (stat.S_ISREG if p == path else stat.S_ISDIR)(s.st_mode),
                'Unsafe file or parent ' + str(p))
    return path.read_bytes()


def digest(path):
    return hashlib.sha256(checked(path)).hexdigest()


def select(profile, source):
    # Parse literal metadata only. The existing verifier still runs first.
    rows = [s for s in source.splitlines() if s.startswith('PROFILE = ')]
    require(len(rows) == 1, 'Expected one runtime profile')
    runtime = ast.literal_eval(rows[0].split(' = ', 1)[1])
    require(all(runtime[k] == profile[k] for k in ('host_uuid', 'release', 'marker', 'generator')),
            'Wrong runtime policy')
    entry = profile['packages'][runtime['manifest']]
    require(entry['deployment'] == runtime['deployment'], 'Wrong deployment')
    for name in (profile['installed'], entry['package'], entry['deployment']):
        require(re.fullmatch('/[a-zA-Z0-9_./-]+', name) and '..' not in Path(name).parts,
                'Unsafe unit path')
    return entry


def verify(profile, entry):
    root = Path(entry['package'])
    manifest = root / 'manifest.json'
    require(digest(manifest) == entry['sha256'], 'Changed release')
    data = json.loads(checked(manifest))
    require(data['controller_commit'] == profile['commit'] and
            data['host_uuid'] == profile['host_uuid'] and data['release'] == profile['release']
            and CONFIG.samefile(entry['deployment']) and digest(CONFIG) == data['config'],
            'Incorrect controller binding')
    files = data['files']
    require({'controller.py', 'reversible.py', 'downstream.py', 'endpoint_recovery.py'} <= files.keys()
            and {x.name for x in root.iterdir()} == set(files) | {'manifest.json'},
            'Incomplete controller bundle')
    for name, pin in files.items():
        require(Path(name).name == name and digest(root / name) == pin,
                'Unverified file ' + name)


def unit(profile, entry):
    return ('[Unit]\nRequiresMountsFor=' + entry['package'] +
            '\n[Service]\nExecStartPre=/usr/bin/python3 -IB ' + profile['installed'] +
            ' --check ' + entry['sha256'] + '\nExecStart=\nExecStart=/usr/bin/python3 -EsB ' +
            entry['package'] + '/controller.py tick\n')


def main(profile, args):
    active = (os.uname().release == profile['release'] and
              profile['marker'] in Path('/proc/cmdline').read_text().split() and
              Path('/sys/class/dmi/id/product_uuid').read_text().strip() == profile['host_uuid'])
    if not active:
        require(args[:1] != ['--check'], 'Inactive controller profile')
        return
    entry = select(profile, checked(Path(profile['generator'])).decode())
    if args[:1] == ['--check']:
        require(args == ['--check', entry['sha256']], 'Generated unit is stale')
        verify(profile, entry)
        return
    require(len(args) == 3, 'Expected normal, early and late generator directories')
    path = Path(args[1]) / DROP
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as out:
        out.write(unit(profile, entry))


if __name__ == '__main__' and PROFILE is not None:
    main(PROFILE, sys.argv[1:])
