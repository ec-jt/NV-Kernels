# GPU link policy and boot diagnostics

Kernel `7.0.0-hotplug-gpu`, based on
`a75690917801d5a6250517933c3d647ff01ac202` of
`experimental/rebar-switchtec-hotplug`. The full kernel, modules and Debian
packages have built; hardware results and limitations are recorded below. The older
`7.0.0-hotplug` kernel does not implement the new option. Retain the working
kernel as the default during testing.

## Select links to cap at Gen3

```text
lab_gpu_gen3=0000:c2:01.0
lab_gpu_gen3=0000:c2:00.0,0000:c2:01.0
```

Use one of those examples, not both. Entries are **GPU-facing Switchtec
downstream ports**, not GPU endpoints or NVIDIA indices. On the recorded
`.118` topology, `0000:c2:01.0` feeds GPU `0000:c4:00.0`. Verify each server's
topology using `lspci -Dtv` and the GPU's resolved sysfs path. BDF numbering
can change after BIOS, firmware or topology changes. Correct port selection
is required: a BDF alone cannot distinguish an otherwise identical port
connected to a NIC.

Only GIGABYTE G292-Z20-00 / MZ22-G20-00 ports with vendor/device `11f8:4052`,
PCIe downstream type, Slot capability, link-active reporting, PCIe capability
version 2 or later and at least Gen3 capability qualify. Up to 16 full BDFs
are accepted. Invalid entries, duplicates and repeated options disable the
entire GPU policy. There is no global default cap. Software hotplug remains
an independent opt-in, with its existing bound-GPU teardown guards.

Selected links have a maximum target of 8.0 GT/s; existing Gen1/Gen2 targets
are preserved. At port enumeration, an active faster link receives one
bounded retrain before child drivers bind. An absent GPU leaves the cap
armed without resetting or retrying. The cap is reapplied during PCI state
restoration, kernel link retraining and pciehp insertion. The bandwidth
control API clamps higher speed requests to Gen3.

This is kernel policy, not a hardware access-control boundary. Privileged
direct PCI writes or vendor reset paths that bypass these hooks may defeat
it. Verify target and negotiated speed after recovery. It does not increase
lane width, restore power, repair failed hardware or recover an active CUDA
context. The whole link, including GPU audio, shares the cap.

`LAB|GPU-GEN3` messages report option acceptance, matched/unmatched ports,
configuration failures, whether a retrain occurred, its return code and
resulting LnkSta. Acceptance alone is not proof of a match or working GPU.
Check LnkCtl2 for the target and LnkSta under load for speed/width; idle speed
may be lower due to power management.

The recorded `.118` recovery passed transfers and a loaded observation
period after a temporary Gen3 cap. `.106` suffered another link-loss/DPC
event after Gen3 testing. Neither proves a universal Gen3 fix or a failed
PSU. No automatic fault-triggered GPU unbind/reset loop is introduced. Drain
workloads and device references before controlled recovery, and stop
escalating when a fault recurs.

## Empty-port memory reservation

Assigned firmware windows and the original primary sizing sum are preserved.
Unassigned lab NP windows on an empty bus have no mandatory 24 MiB floor.
Their reserve is optional and is discarded on the final allocation pass.
Populated branches retain the minimum and descending-alignment floor.

The observed `.102` GPU/audio branch needs 65 MiB, with an empty sibling and
a 4 MiB Switchtec management BAR. The aligned required parent floor becomes
72 MiB; including the empty sibling raises the optional floor to 96 MiB.
The old mandatory 96 MiB request failed in the available 73 MiB contiguous
gap. Host tests cover both sibling orders and retain mixed GPU/NIC, two-GPU,
optional VF/ROM and management accounting. The allocation-node boot test
recovered the previously unassigned GPU and switch-management BARs. This
change does not recover GPUs whose links are down.

## Read-only boot reports

```sh
sudo python3 tools/testing/selftests/pci/lab-boot-report.py \
    --expected-gpus 8 --expected-switches 4 --output-dir /var/lib/lab-boot-report
sudo python3 tools/testing/selftests/pci/lab-boot-report.py --boot=-1 --json
python3 tools/testing/selftests/pci/lab-boot-report.py --snapshot saved-maintenance.json --json
python3 tools/testing/selftests/pci/lab-boot-report.py --journal saved-kernel.jsonl
```

Expected counts are optional and must reflect that host. Switch counts mean
PCI management functions, not successfully opened `/dev/switchtec*` devices;
unassigned management BARs are reported separately.

The report groups unknown command-line options, allocation failures, NVIDIA
faults, AER/DPC, link loss, kernel/storage/IOMMU faults and policy messages.
JSON retains each matching event and timestamp. Journal JSON separates the
first 180 seconds from runtime; this configurable threshold is a heuristic,
not a boot-complete signal. Plain text has unknown phase. Previous-boot
collection excludes today's PCI snapshot. Boot-ID mismatches are flagged.
Historic allocation errors may have been resolved by retries; a snapshot
cannot date a disappearance. Current idle link speed is not classified as a
fault. Reporting/containment BDFs do not establish the initiating component.

The kernel does not parse `lab_nvme_gen3=1`, but the fleet's initramfs helper
does. Its kernel "unknown parameter" message is not evidence that the option
is unused. Look for `LAB_NVME_GEN3:` messages and verify the links. The old
helper was restricted to a kernel named `7.0.0-hotplug`; the release includes
the already published release-name-independent helper from
`hotplug-barfix1-7.0.0`. Install it and its setpci hook before regenerating the
new initramfs. It retains platform, unbound-controller and dedicated-parent
checks. Absent, zero or invalid values do nothing; the last explicit value
wins. Preserve the working fallback initramfs during candidate testing.

Optional report capture three minutes after boot:

```sh
sudo install -m 0755 tools/testing/selftests/pci/lab-boot-report.py /usr/local/sbin/lab-boot-report
sudo install -m 0644 tools/testing/selftests/pci/lab-boot-report.service /etc/systemd/system/
sudo install -m 0644 tools/testing/selftests/pci/lab-boot-report.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lab-boot-report.timer
```

Reports accumulate in `/var/lib/lab-boot-report`; apply site retention policy.
The supplied service has passed a manual systemd execution on the canary.
It performs no remediation.

## Validation boundary

Run `lab-rebar-test.py`, `lab-gen3-test.py`, `lab-hotplug-test.py`,
`lab-console-test.py` and `lab-boot-report-test.py` in
`tools/testing/selftests/pci/`. Host tests compile the actual policy/helpers
with synthetic resources and config-space I/O. They are not a kernel build.

Use a full checkout on a case-sensitive Linux filesystem for the build.
The sparse Mac checkout cannot faithfully materialize upstream netfilter
headers differing only in case; those unrelated collisions are excluded
from the patch. Start with `configs/config-7.0.0-hotplug`, set
`CONFIG_LOCALVERSION="-hotplug-gpu"`, retain BTF/IOMMUFD/built-in AST,
run `olddefconfig`, and complete the full image/modules/packages build with
`LOCALVERSION=`. Verify the release is `7.0.0-hotplug-gpu`.

Build matching NVIDIA/GDS modules, inspect initramfs and a one-time GRUB
entry, retain fallback, then conduct a controlled boot. Do not change SATA
relief, IOMMU, AER or ACPI-window policy incidentally. Require assigned BARs,
complete bridge forwarding, working management/storage/BMC console, all
expected GPUs and management interfaces, GPU memory/peer tests and clean
counter deltas. Verify the selected cap survives a drained recovery.

The full Linux build and systemd service check passed on Ubuntu 22.04 with
GCC 12.3. The packaged headers compiled an external test module, and their
host tools require no GLIBC newer than 2.35. Hardware results follow.

### Completed RTX 5090 canary checks

The eight-GPU G292 canary booted the exact `7.0.0-hotplug-gpu` image with
NVIDIA 615.78.08 and nvidia-fs 2.31.5. All eight GPU identities and BAR
forwarding, four Switchtec management interfaces, five NVMe controllers,
AST and management/storage networking passed. The selected downstream port
`0000:87:01.0`, feeding GPU `0000:89:00.0`, retained its Gen3 target through
a drained remove/reprobe and a separate drained reset/reprobe. The loaded
GPU link was 8.0 GT/s x16. CUDA memory checks, all four paired peer copies
and strict direct GDS reads passed on every GPU before and after recovery.

The initial loaded observation had no AER counter changes. The strict
post-recovery observation recorded **one corrected receiver error** on a
different, uncapped Gen4 port (`0000:c2:00.0`, feeding GPU `c3`). Transfers
passed and no uncorrected error occurred. A further 200-second CUDA load at
Gen4 x16 plus peer transfers produced no additional counter growth. The
original strict check remains recorded as failed; the canary was accepted
with this warning after the follow-up. The cause is undetermined. This is
not evidence that every physical link is fault-free.

The name-independent NVMe helper ran in the new initramfs, and automatic
boot-report capture ran under systemd. On the canary, a service override
sets `--expected-gpus 8 --expected-switches 4` so missing devices are
explicit findings. The generic supplied service leaves expected counts
unset for other topologies.

### Completed RTX 5070 Ti allocation checks

The allocation node booted the identical image without a `lab_gpu_gen3`
option. GPU `0000:43:00.0` acquired its 64 MiB BAR0 at `0x90000000` and a
16 GiB BAR1, then bound successfully to NVIDIA. Switchtec management
`0000:41:00.1` acquired its 4 MiB BAR0 at `0x94400000`, restoring the fourth
usable management interface. Ancestor-window checks passed for every GPU.

All six present GPUs passed CUDA and strict direct GDS reads; the two
available sibling pairs passed peer copies. Sustained loaded checks and
at least 190 seconds of observation had no AER counter changes. Two GPU
links (`04` and `44`) were absent before and after; the existing x8 widths
on GPUs `43` and `88` also remain. These are separate from the fixed BAR
allocation failure.
