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
