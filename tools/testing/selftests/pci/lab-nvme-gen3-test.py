#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Run the boot policy against simulated PCI config space, without hardware."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def main():
    pci = ROOT / 'drivers/pci'
    probe = (pci / 'probe.c').read_text()
    hook = probe.index('pci_lab_nvme_gen3_early(bus);')
    assert probe.rindex('pci_scan_slot(bus,', 0, hook) < probe.rindex(
        'if (!bus->is_added)', 0, hook) < hook < probe.index('bus->is_added = 1;', hook)
    policy = (pci / 'lab-nvme-gen3.c').read_text()
    policy = policy[policy.index('static bool early_gen3'):]
    harness = (HERE / 'lab-nvme-gen3-test.c').read_text()
    names = set(re.findall(r'\bPCI_[A-Z0-9_]+', policy + harness))
    lines = (ROOT / 'include/uapi/linux/pci_regs.h').read_text().splitlines()
    lines += (ROOT / 'include/linux/pci_ids.h').read_text().splitlines()
    regs = '\n'.join(line for line in lines if line.startswith('#define ')
                     and len(line.split()) >= 3 and line.split()[1] in names)
    code = harness.replace('/* REGISTERS */', regs).replace('/* POLICY */', policy)
    with tempfile.TemporaryDirectory(prefix='nvme-gen3-') as directory:
        source, binary = Path(directory) / 'test.c', Path(directory) / 'test'
        source.write_text(code)
        subprocess.run(shlex.split(os.environ.get('CC', 'cc')) + [
            '-std=gnu11', '-Wall', '-Werror', '-Wextra', str(source), '-o', str(binary)],
            check=True)
        for mode in ('absent', 'off', 'invalid', 'repeat', 'enabled'):
            subprocess.run([str(binary), mode], check=True)
    print('PASS: boot NVMe Gen3 selection, link cap, readback and fallback')


if __name__ == '__main__':
    main()
