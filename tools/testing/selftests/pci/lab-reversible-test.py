#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Compile the real reservation and transition logic against simulated PCI I/O."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
PCI = HERE.parents[3] / "drivers/pci"


def function(source, name):
    match = re.search(r"^static (?:bool|int|void) (?:__init )?" + name + r"\(", source, re.M)
    assert match, name
    brace = source.index("{", match.start())
    depth, end = 1, brace + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[match.start():end]


def main():
    source = (PCI / "lab-gpu-reversible.c").read_text()
    setup = (PCI / "setup-bus.c").read_text()
    header = (PCI / "lab-gpu-reversible.h").read_text()
    defs = [line for line in header.splitlines() if line.startswith("#define LAB_GPU_")]
    defs += [line for line in source.splitlines() if line.startswith("#define LAB_GPU_RELEASE_WAIT_MS ")]
    stages = function(source, "lab_stage")
    profiles = source[source.index("struct lab_gpu_profile {"):source.index("/* The PCI core has scanned")]
    assert "dev->device == profile->gpu" in stages and "dev->device == profile->audio" in stages
    assert "PCI_BRIDGE_MEM_WINDOW, profile->bar0" in stages
    assert "PCI_BRIDGE_PREF_MEM_WINDOW, profile->bar1" in stages
    assert stages.index("driver_set_override") < stages.index("pci_bus_add_devices")
    assert stages.index("lab_link(port, min_width)") < stages.index("pci_bus_add_devices")
    assert stages.index("lab_bar(") < stages.index("pci_bus_add_devices")
    assert "pci_assign_unassigned_bridge_resources" not in source
    assert "pci_rescan_bus" not in source and "reset_subordinate" not in source
    assert "capable(CAP_SYS_ADMIN)" in source and "mutex_trylock" in source
    assert setup.count("pci_lab_gpu_reserve(bus)") == 2
    sysfs = (PCI / "pci-sysfs.c").read_text()
    assert "pci_lab_gpu_add_files(pdev)" in sysfs
    assert "pci_lab_gpu_del_files(pdev)" in sysfs
    assert "late_initcall" not in source
    assert "else if (realloc_head && pci_lab_gpu_pair(bus))" in setup
    body = [function(setup, "lab_gpu_window")] + [
        function(source, name) for name in ("lab_valid_bdf", "lab_gpu_reversible_setup",
                                             "lab_range_ok", "lab_link", "lab_command", "lab_isolate", "lab_release_cancelled",
                                             "lab_wait_release_link", "lab_release")]
    harness = (HERE / "lab-reversible-test.c").read_text()
    harness = harness.replace("/* PROFILES */", profiles)
    with tempfile.TemporaryDirectory() as d:
        cfile, exe = Path(d) / "test.c", Path(d) / "test"
        cfile.write_text(harness.replace("/* KERNEL */", "\n".join(defs + body)))
        subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
            "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(cfile), "-o", str(exe)],
            check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    main()
