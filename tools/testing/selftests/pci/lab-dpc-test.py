#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Exercise the portdrv selector and service condition with fake PCI devices."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

here = Path(__file__).resolve().parent
src = (here.parents[3] / "drivers/pci/pcie/portdrv.c").read_text()
start = src.index("static char lab_switchtec_dpc_bdf")
end = src.index("/**", start)
selection = src.index("if (pci_find_ext_capability(dev, PCI_EXT_CAP_ID_DPC)", end)
end_sel = src.index(";", src.index("services |= PCIE_PORT_SERVICE_DPC", selection))
test = (here / "lab-dpc-test.c").read_text()
test = test.replace("/* SELECTOR */", src[start:end])
test = test.replace("/* CONDITION */", src[selection:end_sel + 1])
with tempfile.TemporaryDirectory(prefix="lab-dpc-") as directory:
    c = Path(directory) / "test.c"
    c.write_text(test)
    exe = c.with_suffix("")
    subprocess.run(shlex.split(os.getenv("CC", "cc")) + [
        "-std=gnu11", "-Wall", "-Wextra", "-Werror",
        str(c), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
