# Boot-selected GPU connection isolation

Candidate release: `7.0.0-hotplug-gpu-isolate1`. Hardware validation passed
on servers 143 and 139 on 2026-11-30; this is not a fleetwide release.
The existing `7.0.0-hotplug-gpu` release does not implement this flag.

```
lab_gpu_isolate=0000:c2:00.0
```

This opt-in disables one explicitly selected GPU-facing Switchtec downstream
link. It selects the port BDF, not the GPU endpoint or NVIDIA index. On the
recorded server 139 topology, c2:00.0 is Switchtec3 physical port 24 feeding
GPU c3:00.0; c2:01.0 feeds the surviving c4 GPU. Verify topology per host.
BDFs can change after BIOS, firmware or topology changes. The selected
connection must be verified as GPU-only before adding the flag.

Up to 16 full BDFs are accepted on GIGABYTE G292-Z20-00 / MZ22-G20-00 with
11f8:4052 downstream ports, PCIe version 2+, Slot and link-active reporting
capabilities. Missing flags perform no hardware writes. Malformed, duplicate
or repeated options reject the entire list and emit a warning. Boot admission
must check actual matched ports and successful disable, not just the command
line. No kernel release-name filter is used.

The early PCI quirk runs before automatic failed-link retraining and child
enumeration. It sets Link Disable, checks readback and prevents enumeration
of children even if readback fails. Isolation takes precedence over Gen3 on
the same port. Other ports, Switchtec management BARs, ASPEED and storage
allocation policy are unchanged.

Covered kernel paths preserve Link Disable on PCI state restore, reject
retrain/speed-change requests and pciehp insertion/power-on, and reapply the
early quirk when a removed port is rediscovered. Reset of the isolated
port's own secondary bus is refused. Scanning an isolated child bus returns
without enumerating children or resizing bridge resources. Parent branch
resets still require normal PCI save/restore or removal/re-enumeration;
do not use raw bridge-register writes to bypass those paths.

This is a Linux policy, not a hardware or security boundary. Firmware runs
before Linux, and an upstream reset can temporarily restore hardware defaults
before Linux regains access and restores isolation. Privileged raw PCI writes
and vendor switch resets may bypass these hooks. It does not cut external GPU
power, permit powered physical replacement, repair a faulty component, or
guarantee the healthy neighbour survives every shared-switch failure.

`LAB|GPU-ISOLATE` logs distinguish accepted lists, matched ports, disable
failures and unmatched ports. Verify Link Disable, no children on the selected
port, the expected survivor UUIDs and all four management functions. Workloads
must remain held until survivor BAR forwarding, CUDA/peer tests and error
checks pass. Persistent quarantine must remain protective when a fallback
kernel that lacks this policy is selected.

## Validation

`tools/testing/selftests/pci/lab-isolate-test.py` compiles the actual C parser,
policy, disable helper and rescan entry points against mocked config I/O. It
checks no-op behaviour, exact hardware selection, invalid lists, failed config
reads/writes, healthy-neighbour exclusion and no allocator invocation on an
isolated child rescan. These are not hardware tests.

Build the full kernel/modules/packages with a unique release name; retain
BTF, IOMMUFD, AST and working fallback images. Build matching NVIDIA/NVFS
modules. First test on server 143 with port 87:01.0 (GPU 89), requiring seven
validated survivors including GPU 88. Test guarded rescans and normal branch
reset/restore while drained, then reboot without isolation and require all
eight GPUs. Only then test server 139 with c2:00.0 and its seven-GPU baseline.

## Hardware results

- Server 143: port 87:01.0 isolated GPU 89 while seven GPUs passed CUDA,
  three peer-pair tests, loaded transfers and direct GDS. An isolated-bus
  rescan preserved all PCI resources; direct reset of that port was refused.
  A normal parent reset preserved isolation/resources, followed by another
  successful seven-GPU validation. Rebooting without isolation restored all
  eight GPUs and retained GPU 89's existing Gen3 x16 setting. Eight GPU/GDS
  tests and four peer pairs passed. All 118 saved container states/policies
  and original services were restored; the separate runtime recovery pilot
  was rearmed for this boot.
- Server 139: port c2:00.0 isolated c3 before driver loading. Seven GPUs,
  including neighbour c4, passed CUDA, three peer pairs and direct GDS at
  Gen4 x16. Four original models were restored. A second normal reboot
  selected the persistent default, automatically validated seven GPUs and
  restarted the same four models, followed by at least 180 seconds of
  healthy operation with stable AER counters. The c3-bound model remains
  stopped. The underlying connection still needs physical diagnosis.
- Both hosts retain their previous kernel/image/initramfs as fallback.
  Server 139's startup gate checks the current boot's policy log, actual
  link disable, topology, survivor UUIDs/resources and transfers before
  allowing Docker/NVIDIA services. Fallback without this policy leaves
  those workloads held. Full private workload records remain on-host.
  After physical repair, revalidate all eight GPUs and update the admission
  configuration before removing server 139's quarantine. Removing only the flag
  deliberately leaves its workloads held.

The local maintenance report is
`outputs/gpu-isolate-20261130/recovery-report.txt`; allowlisted JSON evidence
is alongside it. The original build manifest and source patch remain in
`work/gpu-isolate-20261130`. No firmware or fleetwide deployment occurred.
The tests exercise controlled isolation and normal kernel reset/restore,
not every possible physical fault or vendor reset path.

## Reversible port isolation for maintenance

The reversible option applies to a single previously verified G292-Z20
PM40052 downstream port under an AMD root, with the GPU and audio pair
`10de:2b85` and `10de:22e8`. It requires both boot flags. For example,
on a host where the verified GPU port is `0000:c2:00.0`, use
`lab_gpu_isolate=0000:c2:00.0 lab_gpu_reversible=0000:c2:00.0`.
Do not include the port in the software hotplug list. Without the second
flag the existing isolation policy is unchanged.

The allocator requests 4 KiB I/O, 65 MiB non-prefetchable memory aligned
to 64 MiB, and 33,089 MiB prefetchable memory aligned to 32 GiB. It
preserves assigned windows and treats additional space as optional on the
last retry. Insufficient resources keep the connection isolated. A release
does not request allocation changes on any other branch.

1. Use a one-time boot with a known isolated fallback. Verify the kernel
   match and disable logs, `LAB|GPU-REV` readiness, empty child bus,
   upstream forwarding, switch management and all survivor UUIDs.
2. Hold the maintenance lock, pause conflicting recovery, drain users and
   keep workload services held. Retain any independent storage holds.
   Write `release` to the selected bridge's `lab_gpu_isolation` file.
   The kernel waits for an active ×16 link, checks both IDs, scans only
   slot zero, assigns endpoint resources and checks the BARs. A failure
   rolls back before driver binding. Verify hardware readback after errors.
3. Both functions start with driver override `lab-gpu-staged`. Verify
   identities, assignments, unchanged peers and error logs. Explicitly
   release the GPU override and bind the driver only for a controlled
   diagnostic. Verify the expected UUID, CUDA results and health. If the
   GPU is retained, revalidate the expanded enrollment before resuming
   automatic recovery. A newly detected GPU cannot enroll itself.
4. To close the port, drain all users of the returning card, prevent
   rebinding, unbind only its drivers and remove both unbound functions
   through normal PCI removal. Write `isolate` to the bridge control.
   The kernel refuses to close a populated bus. Verify Link Disable,
   zero children, unchanged sibling allocations and the original survivor
   set before restoring the previous recovery policy.

The release is local to the running port instance. Early isolation applies
again on the next boot or rediscovery of the bridge. This facility cannot
supply slot power or guarantee containment of a new electrical fault.

## Recovery after a downstream fault

Use the same canonical port for all three selectors. The third selector
is `lab_switchtec_dpc=0000:c2:00.0` on the example topology. Linux binds
the native DPC service at the selected downstream port and retains root
containment. Verify the IRQ, driver, fatal enable, interrupt enable and
clear trigger before release. Keep pciehp off that port.

Bridge removal drops its sysfs file. A rescan on the pinned AMD root and
Switchtec upstream recreates the file in isolated state. An HPC bit that
reappears on this port after reset must not transfer ownership to pciehp.
This exception requires a boot-verified reversible port without a slot
power controller. The new bridge requests aligned windows through the PCI
allocator. For a pair of these cards the optional upstream floor is
193 MiB non-prefetchable and 98,625 MiB prefetchable. The live root and
assigned peer windows are left alone. Any missing space keeps the gate
closed. The controller verifies newly allocated addresses and capacities.

See `tools/gpu-auto-recovery/README.md` for the extra opt-in needed to
retry a previously admitted GPU. A DPC software trigger exercises the
containment path. Confirm a physical Surprise Down separately with the
switch counter and event timeline.
