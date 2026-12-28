#!/usr/bin/python3 -IB
"""Apply the five-second GPU release fix to the original rev5 image only."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import time

root = Path(__file__).resolve().parent
release = '7.0.0-auto-recovery-rev5'
name = 'lab_gpu_wait24'
live = Path('/sys/kernel/livepatch')
patch = live/name
ko = root/(name+'.ko')

def require(ok, why):
    if not ok:
        raise SystemExit(why)

def verify(p, digest):
    require(p.is_file() and not p.is_symlink() and p.stat().st_uid == 0 and not p.stat().st_mode & 0o022, str(p))
    require(hashlib.sha256(p.read_bytes()).hexdigest() == digest, 'wrong digest for '+str(p))

def value(path):
    return path.read_text().strip()

require(root.stat().st_uid == 0 and not root.stat().st_mode & 0o022, 'unsafe directory')
if sys.argv[1:] == ['--recorder']:
    verify(root/'lab-pcie-watch.py', '3fbd6ff64a8210f912c95ab9b44068a8fdb1b0fc0f4c2748a333208cc4728397')
    sys.exit(0)
require(len(sys.argv) == 1 and os.uname().release == release, 'unsupported release')
require('lab.rev5=9fe920f683-228fe22092' in value(Path('/proc/cmdline')).split(), 'missing marker')
verify(Path('/boot/vmlinuz-'+release), '9fe920f6836d368461cf63029726d52c11ed63ace2d51bc5480dee22ae37a07e')
verify(Path('/sys/kernel/notes'), 'ed1306b60c0462e5148983c4d931e78650fb020dee51c73493800c2fe53c2487')
verify(ko, 'f1de1fe16c161643e77228b8d11638c3238e01065ebf774cb8eb17a30540798b')
require(set(live.iterdir()) <= {patch}, 'another livepatch present')
if not patch.exists():
    subprocess.run(['/usr/sbin/insmod',str(ko)],check=True,timeout=30)
for _ in range(300):
    if value(patch/'transition') == '0':
        break
    time.sleep(.1)
require(value(patch/'enabled') == '1' and value(patch/'transition') == '0', 'incomplete transition')
require(value(patch/'vmlinux/patched') == '1' and {i.name for i in (patch/'vmlinux').iterdir() if i.is_dir()} == {'lab_gpu_isolation_store,1'}, 'wrong target')
require((Path('/sys/module')/name/'notes/.note.gnu.build-id').read_bytes()[16:].hex() == '47da999255ddd4d8b0d0ee2cf1842e2d4fd67405', 'wrong module')
print('Verified five-second rev5 GPU release livepatch')
