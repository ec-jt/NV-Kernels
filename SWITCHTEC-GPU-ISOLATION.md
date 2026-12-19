# Boot-selected GPU connection isolation

For the later reversible isolation experiment, see the
[rev3 field results](#rev3-field-results) and the
[recovery controller](tools/gpu-auto-recovery/README.md).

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

## Independent training validation

**Rev2 rollout is on hold.** A subsequent hardware Surprise Down took
both endpoints offline. See [the failure timeline](#uncommanded-surprise-down-on-rev2).

The rev2 kernel, [continuity controller](tools/gpu-auto-recovery/README.md#independent-cuda-continuity-trial)
and [experimental NVIDIA/UVM pair](https://github.com/ec-jt/open-gpu-kernel-modules/tree/f843e18535ceed512faebfe987b1f6b4f714bffa/tests/lab)
were tested together on one eight-GPU system. The PCI code and controller
were checked against the tested source. The test retained a seven-GPU
boot fallback and the existing storage holds. This is a lab result.
There has been no fleet release of this combination.

| Trial | Result | Limit |
|---|---|---|
| Earlier spontaneous loss | The switch's port 24 counter incremented, the adjacent link remained available and the target later stalled in receiver detection. | Earlier driver. The new recovery sequence was unavailable. |
| Software DPC with an earlier DMA lifetime fix | Seven independent CUDA clients continued. The endpoint returned and all eight passed validation in 84.5 s. | Software containment with copy clients. |
| Commanded physical link interruption during training | Xid 79 on the selected GPU. Its new PCI instance passed validation in 90.0 s while all seven other jobs continued. | No spontaneous counter increment or DPC containment message. The link could retrain. |
| Subsequent uncommanded loss on rev2 | Fatal downstream Surprise Down followed by a fatal root Completion Timeout. Both GPUs were lost. | No active training jobs. Switch management failed. |

The commanded test used eight independent, paced MNIST classifiers. The
target link was inactive in 124 of 126 fast samples. Its sibling was
active throughout. Eight corrected Advisory Non-Fatal AER events appeared.
The masked Unsupported Request bit was already present before the command.
The switch read 54.5°C just before the interruption. Neither this temperature
nor the latched bit establishes the original fault's cause.

The original target process failed with CUDA 719. After the automatic
rebind a new process trained for 32 epochs and closed. Each of the seven
survivors completed at least 1,132 additional epochs after validation with
its original PID and CUDA context. The longest gap between survivor epoch
completions was below 178 ms. All seven reported successful exit. Fresh CUDA checks
and 64 MiB peer transfers in both directions on all four pairs passed
after exit. There was no branch reset, shared module reload or reboot.

Kernel teardown failed a separate check. In both the software DPC trial
and the commanded link trial, the allocator reported one object still in
`uvm_gpu_chunk_5` during `deinit_chunk_split_cache`. The diagnostic begins
with `BUG ` followed by a cache name. A check for `BUG:` alone misses it.

Two references on the unregistered device remained after cleanup. The
stall assertion flood stopped, but the driver counted 14,144,798 skipped
polls and recorded two MMU unmap errors. The surviving applications were
independent. Shared training collectives and peer DMA in flight at the
moment of loss still need separate validation.

During a separate passive run, the target trained for over 280 seconds
at the faster pace and idled for 34, 31 and 75 seconds between training
intervals. The link dropped to 2.5 GT/s and returned to 16 GT/s three times.
Width stayed at ×16. The sibling continued training. No spontaneous event
appeared through these transitions. This limited observation does not
establish long-term stability or confirm recovery from the original fault.

### Uncommanded Surprise Down on rev2

The same boot and experimental module pair later lost the selected GPU
and its sibling with no fault injection or active compute jobs. The last
PCI sample, about seven seconds earlier, had both downstream links at
Gen1 ×16. The last valid switch reading was 54.3 °C about 25 seconds
earlier. Management then returned EIO. Switch counter changes and the
instantaneous temperature are unknown.

| Elapsed from first trace | Kernel AER event | Subsequent effect |
|---|---|---|
| 0 ms | Downstream corrected Receiver Error | The first physical-layer indication. |
| 24.921 ms | Downstream fatal Surprise Down | Local DPC fired with status `0x0021`. |
| 204.655 ms | Root fatal Completion Timeout | Root DPC fired with status `0x1f01` across the shared branch. |

The sibling had no fatal Surprise Down count. Both GPUs reported Xid 79
after root containment. Both PCI recovery walks reported missing error
callbacks and ended in failure. Six devices remained visible. No driver
request for a host reboot was recorded for this event.

An NVIDIA device allocation request was outstanding across local DPC.
The root did not supply a usable transaction header. Timing alone cannot
identify the PCI transaction or explain the initial receiver fault.
The masked Unsupported Request bit had also been seen before the incident.

The trial authorization had ended. No automatic attempt ran. Replaying
the captured incident through `switch_fence.select` with the trial
inventory returned `ignore` with reason `Unrelated or ambiguous containment`.
The downstream was selected, but the second DPC had no explicit
`ERR_FATAL received from` source. The controller cannot safely treat
this as a single-device retry. The synthetic two-DPC regression in
`test_switch_fence.py` preserves that boundary. The root had already
contained the branch before userspace captured the incident.

### Evidence needed for a recovery claim

The [flight recorder](tools/testing/selftests/pci/switchtec-flight/README.md)
is independent of the PCI journal collector. The commanded and passive
training tests used PCI collector 1.1 with zero reported queue drops.
Collector 1.2 and its bounded journal replay tests are included separately.
Its presence in the repository does not change the service on a running host.

A same-boot fatal AER Surprise Down trace identifies the reporting port
even if management fails. To independently verify switch counters, obtain
successful reads bracketing a fresh increment. Confirm that the sibling and the other six
keep their original contexts, bindings and verified work through cleanup.
Check fresh training on the returned endpoint and compare DMA owners at
idle. Record a successful seven-GPU isolation separately if the endpoint
never retrains. A missing management path leaves switch attribution open.

### Rev3 trial for spontaneous loss

The kernel reports admission state for function zero of the selected
GB202 under the boot-selected reversible Switchtec port. A corrected
receiver error pauses new GSP requests for 250 ms in the matched driver.
The interval covers the previously observed 24.921 ms lead time. It is
experimental. A corrected error alone cannot authorize removal. Local
DPC closes admission until an explicit release verifies that the port is
isolated, empty and has valid bus numbers and windows. A new DPC during
retraining aborts publication. This cannot withdraw PCIe transactions
already in flight. Root protection and completion timeouts remain enabled.

The recovery selector separately recognizes the observed two-port DPC
sequence. It requires the selected downstream event followed by exactly
one enrolled root event within 500 ms, both corresponding Xid 79 reports
within two seconds of the root event, both UUIDs missing, matching healthy
survivors and switch management I/O failure. Ambiguous cases stay closed.
This selects the existing whole-branch policy only where authorized.
A continuity trial refuses any branch recovery, shared driver restart
or reboot, including when both GPUs disappear.

Run `python3 tools/testing/selftests/pci/lab-admission-test.py` and
`python3 tools/testing/selftests/pci/lab-reversible-test.py` to exercise
the admission and release decisions without hardware. A hardware pass
requires an uncommanded loss, continuous unaffected clients, bounded
local recovery and clean teardown. Allocator warnings now fail validation.
A run with no loss establishes compatibility only.

### Rev3 field results

**19 December 2026, through 17:38 UTC.** Three servers kept eight GPUs
visible on rev3. No spontaneous Surprise Down was observed on these boots.
The cause of the earlier receiver error remains open. Neither the 250 ms
guard nor the new lost-device cleanup has been proven during that failure.

The trial used kernel and controller revision `e52b375c`, kernel
`7.0.0-auto-recovery-rev3` and NVIDIA 615.78.08 recovery source
`7a9f4539`. The kernel image SHA-256 was
`ea2e6573f4e93ef8a499056a0edbaac137cb16004394b242bedbab1dfdbbfda7`.
The earlier [rev2 failure](#uncommanded-surprise-down-on-rev2) motivated
the change. No firmware write or forced fault was part of this trial.

| Server | Selected downstream port | Target / sibling | Trial and operating limits |
|---|---|---|---|
| 124 | 24 at `c2:00.0` | `c3:00.0` / `c4:00.0` | GPU 6 returned from isolation with GPU 7 present. The seven-GPU default remains available. Recovery is armed for idle operation. An independent storage hold kept SISC off. |
| 113 | 24 at `03:00.0` | `04:00.0` / `05:00.0` | SISC resumed and managed recovery was armed. The `c4:00.0` link was ×8. The GPUDirect module service still failed, so RDMA remains unverified. |
| 134 | 32 at `42:01.0` | `44:00.0` / `43:00.0` | SISC resumed and managed recovery was armed. Links at `43:00.0` and `c4:00.0` were ×8 and ×4 respectively. Correctable NIC-path errors persisted. |
| 148 | Staged only | Outside the rev3 trial | The earlier kernel stayed active with six GPUs and an existing operator fence. Its revalidation and rearm provide no rev3 evidence. |

Addresses above use PCI domain `0000`. They describe these boots only.
On each rev3 host, boot isolation allowed CUDA checks on seven GPUs and
peer checks on three pairs. Live release preserved the seven bindings.
All eight then passed CUDA checks and four pairs passed in both directions.
The original boot fallbacks remained available. A controlled release from
isolation starts with a reachable switch and cannot reproduce a dead link.

On server 124, eight independent MNIST clients ran for 24 minutes
32.5 seconds. Each epoch checked a changing 256 KiB round trip. GPU 6
completed 6,597 epochs and GPU 7 completed 6,574. Links sampled at Gen4 ×16
under load and Gen1 ×16 at idle. All clients closed, fresh CUDA and peer
checks passed, and outstanding DMA references returned from 648 to the idle
baseline of 328. There were no lost-device retirements. The selected switch
measured 51.1–56.7 °C during training and its prior Surprise Down count
stayed at one. Two fan alarms remained open. The following hour at idle
also passed without loss.

Between 11:32 and 17:38 UTC, repeated checks on the three rev3 hosts
found no new Xid, DPC containment or uncorrected PCIe event, no change
of boot or GPU binding, and no recovery start. SISC was active on 113 and
134. The retained hour ending at 17:38 UTC contained 178–183 samples per
rev3 host, with gaps of at most 28 seconds. All reported eight GPUs and
zero sampled utilization. We excluded earlier utilization summaries because
the local analysis read the serial column. Use the recorder's named `utilization_percent`
field. Service uptime and reserved GPU memory cannot establish training
activity between samples.

The [managed SISC policy](tools/gpu-auto-recovery/README.md#whole-switch-recovery-for-sisc)
can pause workloads and reload the shared driver. The idle-only trial on
124 and the independent-client continuity test have different limits.
[Health-based rearming](tools/gpu-auto-recovery/README.md#health-based-rearming)
requires five continuous healthy minutes, repeat validation and the rolling
attempt budget. No unplanned loss exercised rearming here.

For the next natural event, retain the same-boot AER and DPC timeline,
switch counters before and after, controller decision, driver messages
and per-client progress through cleanup. Verify the seven original
contexts, check a fresh context on any returned endpoint and compare idle
DMA owners and allocator warnings after exit. Report a fenced target,
shared restart or lost sibling separately. Neither a successful rebind
nor eight visible devices proves uninterrupted work.
