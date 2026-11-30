#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Exercise the actual PF/VF restore functions with unreachable config reads."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]

def function(path, signature):
    text = (ROOT / path).read_text()
    start = text.index(signature)
    return text[start:text.index('\n}', start) + 2]

def main():
    code = function('drivers/pci/rebar.c', 'void pci_restore_rebar_state(')
    code += '\n' + function('drivers/pci/iov.c', 'static void sriov_restore_vf_rebar_state(')
    regs = (ROOT / 'include/uapi/linux/pci_regs.h').read_text()
    names = set(re.findall(r'\bPCI_(?:VF_)?REBAR_[A-Z0-9_]+', code))
    defs = '\n'.join(line for line in regs.splitlines()
                     if any(re.match(r'#define\s+' + n + r'\s', line) for n in names))
    harness = (HERE / 'lab-rebar-restore-test.c').read_text()
    harness = harness.replace('/* REGISTERS */', defs).replace('/* RESTORE */', code)
    with tempfile.TemporaryDirectory(prefix='lab-rebar-restore-') as directory:
        src, binary = Path(directory) / 'test.c', Path(directory) / 'test'
        src.write_text(harness)
        subprocess.run(shlex.split(os.environ.get('CC', 'cc')) + [
            '-std=gnu11', '-Wall', '-Wextra', '-Werror',
            '-fsanitize=undefined', '-fno-sanitize-recover=all',
            str(src), '-o', str(binary)], check=True)
        subprocess.run([str(binary)], check=True)

if __name__ == '__main__':
    main()
