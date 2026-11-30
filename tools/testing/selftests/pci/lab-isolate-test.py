#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Compile actual isolation policy and rescan guards with mocked PCI I/O."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def function(text, name):
    match = re.search(r"^(?:static )?(?:unsigned int|int) " +
                      re.escape(name) + r"\([^;]*?\)\n\{", text, re.M)
    assert match, name
    start = match.start()
    brace = text.index("{", start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


def main():
    quirks = (ROOT / "drivers/pci/quirks.c").read_text()
    policy = quirks[quirks.index("#define LAB_GPU_ISOLATE_MAX"):
                    quirks.index("late_initcall(lab_gpu_isolate_unmatched);")]
    pci = (ROOT / "drivers/pci/pci.c").read_text()
    helper = function(pci, "pci_lab_gpu_isolate")
    probe = (ROOT / "drivers/pci/probe.c").read_text()
    rescans = "\n".join(function(probe, n) for n in
                        ("pci_rescan_bus_bridge_resize", "pci_rescan_bus"))
    regs = (ROOT / "include/uapi/linux/pci_regs.h").read_text()
    names = set(re.findall(r"\bPCI_EXP_[A-Z0-9_]+", policy + helper))
    defs = "\n".join(line for line in regs.splitlines()
                     if any(re.match(r"#define\s+" + n + r"\s", line) for n in names))
    harness = (HERE / "lab-isolate-test.c").read_text()
    harness = harness.replace("/* REGISTERS */", defs)
    harness = harness.replace("/* POLICY */", helper + "\n" + policy)
    harness = harness.replace("/* RESCANS */", rescans)
    with tempfile.TemporaryDirectory(prefix="lab-isolate-test-") as directory:
        source, binary = Path(directory) / "test.c", Path(directory) / "test"
        source.write_text(harness)
        subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
            "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(source),
            "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
