#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Host config-space tests of the actual shared-uplink Gen3 policy C; no hardware emulation."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def main():
    quirks = (ROOT / "drivers/pci/quirks.c").read_text()
    policy = quirks[quirks.index("#define LAB_SWITCHTEC_GEN3_MAX"):
                    quirks.index("late_initcall(lab_switchtec_gen3_unmatched);")]
    pci = (ROOT / "drivers/pci/pci.c").read_text()
    cap = pci[pci.index("int pci_lab_gpu_gen3_cap("):
              pci.index("EXPORT_SYMBOL_GPL(pci_lab_gpu_gen3_cap);")]
    # Use the real register definitions, not a second set of numeric constants.
    regs = (ROOT / "include/uapi/linux/pci_regs.h").read_text()
    names = set(re.findall(r"\bPCI_EXP_[A-Z0-9_]+", policy + cap))
    defs = "\n".join(line for line in regs.splitlines()
                     if any(re.match(r"#define\s+" + n + r"\s", line) for n in names))
    harness = (HERE / "lab-uplink-gen3-test.c").read_text()
    harness = harness.replace("/* REGISTERS */", defs).replace("/* POLICY */", cap + policy)
    with tempfile.TemporaryDirectory(prefix="lab-uplink-gen3-test-") as directory:
        source, binary = Path(directory) / "test.c", Path(directory) / "test"
        source.write_text(harness)
        subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
            "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(source),
            "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
