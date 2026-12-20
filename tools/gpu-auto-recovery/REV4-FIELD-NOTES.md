# Rev4 trial on eight Switchtec GPU ports

Field observations from 19 December 2026 apply to the matched
`7.0.0-auto-recovery-rev4` kernel, NVIDIA 615.78.08 recovery modules,
recorder 1.3 and controller in the trial bundle with SHA-256
`b0caf466a2888c6bbffedbb4bdc1ac1da3c1a838717688e7c5b3054b4a7b1e54`.
These notes describe the candidate separately from the released branch.
Copying the bundle or installing the image does not select it or arm recovery.

## Decide whether a missing GPU is recoverable

Compare the PCI inventory, NVIDIA bindings, recovery enrollment and boot
arguments before changing a host. Keep a separate record of the default
GRUB entry, one-time selection and effective command line.

| Observation | Action |
| --- | --- |
| A port appears in `lab_gpu_isolate` | Check its quarantine and physical identity. A reversible trial can start with that port closed and validate the other GPUs first. |
| GPU present on PCIe but unbound | Check retained driver fences and workload ownership. Removing a boot argument cannot undo a separate driver fence. |
| Link down with no isolation argument | Check the downstream and root ports, recorded UUID, power and switch state. Never infer the missing device from a sibling or a GPU index. |
| Unresolved hold, unknown identity or changed registration | Preserve the hold and recovery history. Resolve the mismatch before attempting activation. |

The original 19 December candidate's guard and UVM opt-in require NVIDIA `10de:2b85`.
Reversible release additionally checks audio `10de:22e8`, a 32 GiB BAR1,
the other BARs, a full-width link and forwarding through every ancestor.
Confirm that the isolated bridge reserved its windows on the trial boot.
The earlier ReBAR sizing quirk supports more hardware than this path.
A seven-card RTX 5070 Ti host had `2c05/22e9` and 16 GiB BAR1 on each
visible card. It failed preflight before reboot. `2684/22ba` is outside
the tested profile too. Do not weaken the checks to admit either pair.

The subsequent [rev4m1 profiles](REV4.md#rev4m1-gpu-profiles) cover the
two additional pairs in a separate build. On 20 December the read-only
checks matched seven visible cards on each of the two new platforms
and eight on a 5090 control host. Both closed ports on the older boots
had only 2 MiB of prefetchable space. Both hidden endpoints were outside
the scope of that read-only check.

## Server27 rev4m1 cutover on 20 December 2026

The [setup guide](REV4M1-SETUP.md) records the procedure. On the RTX 4090
host the old boot isolated `0000:87:00.0`. The first drain stopped on the
final idle check. During a later drain a Flux process remained after its
shutdown handler reported success. Dispatch was restored on cancellation.
The final drain verified zero workers and no GPU clients before requesting
one normal reboot. No forced stop was issued by the operator.

All eight expected UUIDs appeared at ×16. The returning endpoint
`0000:88:00.0` passed the GPU and audio profile checks and both peer
directions with `0000:89:00.0`. Eight CUDA round trips, four bidirectional
peer checks and the four switch mailboxes passed. Validation saw no
AER deltas. The GPU quarantine was archived after validation. SISC
kept cards 0 through 6 and added card 7 alongside card 4 on `pcie-87`.
Use the physical parent rather than adjacent card numbers to find peers.

The saved default is `lab-recovery-rev4m1-507f9a7a`. The previous entry
remains available. The trial verified the same kernel and arguments in
one boot. The saved default has not been exercised by a second reboot.
SISC reconnected with eight parking contexts, the recorder was current,
and recovery armed with eight eligible ports, live-first recovery,
automatic rearm, branch reconstruction and an unused attempt. The first
tick succeeded. No spontaneous or injected loss occurred in this test.

All four data mounts were read-write. The Ethernet volume service was
active. The IPoIB unit failed to find an InfiniBand interface and the
two reported interfaces were in Ethernet mode. Network and storage
policy remained unchanged.

## Check AER before activating DPC

1. Trace each GPU-facing Switchtec `11f8:4052` port through the upstream
   bridge to its AMD root. Read capabilities on the root and downstream
   port, including AER on both, DPC downstream and native AER ownership.
   With `pcie_ports=native` a root can still lack the AER capability.
2. On the tested GIGABYTE G292-Z20-00, MZ22-G20-00, R23 systems,
   the registry mapped **Enable AER Cap** to `Rome0168` with value
   `Enable`. Verify the management and host identities, registry, old
   value and empty pending settings on each machine. Leave EDPC, error
   routing, platform-first handling and speed unchanged. Three controllers
   returned only the requested pending change while active remained
   `Disabled`. Preserve the old value for rollback.
3. At the next approved boot verify the active BIOS value and the actual
   PCI capabilities again. Check the bound DPC service on each selected
   port, control masked with `0x0b` equal to `0x09` and trigger status
   bit 0 clear. A four-GPU trial with no root AER had eight downstream DPC
   capabilities, zero working guards and an armed standard controller.

## Conduct a gated trial

Keep the fallback kernel, initramfs, modules, GRUB default, controller,
fences and attempt ledger. Require an approved workload drain. Use a
one-time entry and preserve unrelated flags, root filesystem and storage
holds. Use exactly one sorted `lab_switchtec_dpc=` list and match it to
`switch_fence.guarded_ports` and `nvidia_uvm.uvm_lab_loss_target=`.
Include verified offline positions that will be released on this boot.
Check for truncation and duplicates. A seven-position selection cannot
protect an eighth device added later on the same boot.

The corrected trial retained both `lab_gpu_isolate=0000:c2:00.0` and
`lab_gpu_reversible=0000:c2:00.0` for the single gated port. Exclude that
port from hotplug ownership. These addresses belong to that test system.
Seven GPUs passed admission and all eight DPC services passed readback
before releasing port 24 once. The returned GPU at `0000:c3:00.0` and its
sibling at `0000:c4:00.0` both ran at ×16. The other bindings and resources
stayed intact with the shared driver loaded. Eight CUDA copies, four
bidirectional sibling tests and cleanup passed. The controller validated
the full registration again with its original unused attempt.

Stop on changed clients, a partial return, new errors, failed identity,
unavailable guard or global reboot request. Preserve the logs and existing
rollback policy. Branch reconstruction is a separate opt-in for verified
GPU-only branches with two corroborated losses, no users on the failed
devices, lost bus configuration and healthy survivors. The controller
does not reboot a host. The earlier managed recovery path may pause jobs.

No spontaneous Surprise Down occurred during the corrected trial. The
observations establish live admission under controlled conditions. Whether
a future link loss leaves the sibling and independent jobs running through
CUDA teardown still needs a real fault with continuous workload evidence.
