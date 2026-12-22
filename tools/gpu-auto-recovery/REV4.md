# Rev4 candidate for paired Switchtec losses

This revision requires the matched Linux image, NVIDIA 615.78.08 modules,
flight recorder and controller. Files in the staging directory are inert.
Keep the previous kernel, its initramfs, module tree, controller and boot
policy for rollback. The software has no authority to lift earlier GPU or
storage holds. Review live identities again before any activation.

## Rev4m1 GPU profiles

The separate `7.0.0-auto-recovery-rev4m1` candidate extends the Linux
guard, UVM loss handler and controller. Use the matching modules and
controller from the same build. The original rev4 bundle supports only
the first row. PCI vendor 10de is required on both functions.

| Model | GPU ID | Audio ID | BAR0 | BAR1 |
| --- | --- | --- | --- | --- |
| RTX 5090 | 2b85 | 22e8 | 64 MiB | 32 GiB |
| RTX 5070 Ti | 2c05 | 22e9 | 64 MiB | 16 GiB |
| RTX 4090 | 2684 | 22ba | 16 MiB | 32 GiB |

On enrollment, check the GPU and audio pair, BAR sizes, alignment and
prefetch flags. A released port must return the enrolled functions. Linux
also verifies BAR3, the I/O BAR and audio resources before publishing
the unbound functions. The controller checks the same registered PCI path
and both IDs before binding. Keep the existing UUID and port selectors.
A different supported card still requires a separate identity review.

Keep the full worst-case bridge reservation. A port can be empty at
boot, so Linux cannot assume the neighboring GPU's BAR sizes. To allow
later live release, review `lab_gpu_reversible` and verify the reserved
windows and ancestor forwarding before starting work. A normal isolated
boot with undersized windows cannot safely grow them during recovery.

The 4090 passed a supervised eight-GPU boot on Server27. The 5070 Ti
still needs a hardware trial. Follow the [rev4m1 setup guide](REV4M1-SETUP.md).
Check all eight positions against recorded identities, then run the GPU
and bidirectional sibling tests below. Preserve separate storage holds.
No claim of natural link-loss containment follows from a profile match.

## Driver build compatibility

Kbuild checks the target kernel output's Module.symvers, including separate
source and output trees. A unique built-in export enables the guard on any
release. Pass NV_REQUIRE_LAB_PCI_GUARD=1 for recovery builds so a missing,
ambiguous or unsupported export stops compilation. Generic builds on stock
kernels omit the optional integration. New kernel headers publish version 1
of the guard API. An incompatible version or declaration fails compilation.
Older exporting kernels use the same prototype from the driver. The build
check does not configure DPC, change the boot inventory or arm recovery.

## What changes

1. A single `lab_switchtec_dpc=` parameter takes one to eight distinct,
   comma-separated PCI addresses. Use the sorted GPU-facing downstream
   ports, excluding every unrelated device. A repeated parameter, duplicate,
   malformed or ninth entry disables the override. Board, vendor, topology,
   native AER, DPC, link capability and isolation checks still apply.
   Each selected port has its own 250 ms receiver-error admission pause
   and latched DPC state. A root event closes both old children by advancing
   the root generation. Reprobing the same port cannot clear the latch.
   A new bridge gets a new lifetime. An existing reversible guard can be
   cleared only through the separate checked release path.
2. The UVM parameter `uvm_lab_loss_target` takes comma-separated
   `GPU-uuid@GPU-BDF/port-BDF` tuples. Use canonical lowercase hex digits,
   full domain and the literal uppercase GPU prefix. The list must agree
   with the selected ports. Each qualifying GPU can claim its own Xid 79.
   BAR1 peer discovery remains enabled. A live multi-GPU VA holds both
   participating domains against local loss. Rollback releases only newly
   acquired holds. Active sharing, unsupported peers, an unarmed device,
   unexpected errors and failed notification retain vendor escalation.
   A job using a failed GPU, including a distributed job, can still fail.
3. In addition to existing enabled, live_first, per_gpu and auto_rearm
   enrollment, set `switch_fence.guarded_ports` to the sorted list and
   explicitly opt in with `switch_fence.branch_rebuild = true` only on a
   reviewed SISC or idle profile. Never copy a registration between hosts.
   The loss must fit one verified GPU-only branch, with two matching Xids,
   signed-off topology, corroborating containment, a failed mailbox,
   healthy survivors and a readable upstream bridge with disabled decoding
   and zero bus numbers. Only independently lost, closed endpoints with
   zero driver users qualify. The controller does not terminate jobs to
   satisfy this condition. A global reboot request vetoes the attempt.
   The maintenance lock, current enrollment, incident freshness and one
   attempt budget remain mandatory.

   Remove the failed upstream and its management function, verify that the
   root is empty, request one subordinate reset and rescan its existing
   secondary bus. Use the kernel PCI core for allocation. Keep the shared
   driver loaded. Check the surviving driver instances, GPU bindings, link
   widths, compute process identities, PCI resources and new errors around
   the operation. A complete return must validate UUIDs, CUDA copies,
   bidirectional peer transfers, DPC and mailboxes. If the whole subtree
   stays empty, extend the existing fence by the two failed positions and
   validate survivors. Partial returns, ambiguous state or changed clients
   require review. No branch fallback unload, firmware write or automatic
   reboot is provided. The earlier single-GPU managed recovery path can
   still pause workloads. Other enrollment profiles keep their existing
   behavior. Successful validation enters the existing stability and rate
   checks before automatic rearm.
4. The first transition to a global reboot requirement and the transition
   back produce `LAB_REBOOT` records. Origin distinguishes a UVM channel,
   failed notification, GSP request, UVM global failure and other calls.
   Instance, cause and detail are raw origin-dependent values. An instance
   of 0xffffffff means unknown. Preserve preceding Xid, RxErr, DPC,
   configuration, mailbox and GPU records. The transition identifies a
   software decision, not necessarily the electrical cause of a drop.

## Paired loss followed by root DPC

Use the V2 NVIDIA and UVM pair together. Keep all eight guarded identities
and the branch reconstruction opt-in. After independent UVM teardown the
PCI device retains idle eligibility until its next UVM registration. Only
a confirmed RM Xid 79 disconnect can claim that idle state. The driver
avoids a second hardware crash probe on that terminal instance. Shared
dependencies and reboot requests still block local recovery.

Recorder 1.4 can save one extra incident per 90 seconds for a newly
missing sibling pair after two Xids and root DPC. It records cached driver
states and AER counters around the slower probes for diagnosis. The
controller accepts a lookback of up to 90 seconds only for this fresh
two-UUID NVML trigger. The ordinary 45-second correlation, 180-second
maximum age, arming time, telemetry and attempt checks still apply.

The two Xids must fall within three seconds, followed within one second
by one root 0x1f01 DPC. Require a new fatal completion timeout on that
root, three matching bridge bus changes, a single failed management
mailbox and six healthy survivors. Neither the DPC status nor the timeout
identifies the initiating component. The selector derives all addresses
from enrollment. It rejects other faults and incomplete records.

Before consuming authorization and again before removal, require inactive
hardware DPC at the root, both uplinks at Gen4 ×16, disabled switch decoding,
zero upstream bus numbers, inaccessible ports and endpoints, and both
driver rows independently lost with closed guards. Before authorization
the only permitted holder is the [opted-in persistence daemon](branch-guard/README.md#optional-persistence-release)
alone on both GPUs. Recheck its identity before stopping it and verify
both original minors at zero users before removal. Never close the guards
again. The branch alone gets one reset and rescan with the shared driver
resident. Restore persistence even if the branch fails to return. This
path has no job drain, window resize, persistent fence, retry or reboot
fallback. An incomplete
return requires review. Check ongoing survivor workloads throughout and
validate all eight before rearm. A simulation does not establish live
workload continuity or correct the initiating hardware fault.

## Switch configuration loss with the uplink still up and no DPC

This experimental path requires the separate [branch guard](branch-guard/README.md).
The rev4m1 deployment bundle predates it. For a fully guarded eight-card
enrollment with branch reconstruction enabled, the controller can identify
two simultaneous Xid 79 losses on a switch that lost its bus numbers even
when no root DPC fired. An idle branch can enter the existing one-reset
rebuild after the kernel confirms the reset state and both guards close.
Open NVIDIA references block hardware changes. The optional
[persistence release and late sibling handling](branch-guard/README.md#late-sibling-and-bridge-windows)
can pause a pinned persistence daemon when it alone owns both failed
cards, defer probing and let Linux resize the affected switch's memory
windows once. A failed or incomplete return requires review and leaves
boot policy unchanged. SISC admission is a separate check.

## Limits and validation

DPC can interrupt a marginal link. The pause cannot cancel in-flight DMA,
and an error can still propagate upstream before containment. Driver usage
and process checks are samples, not a hardware interlock. A kernel or
firmware hang, a failed retrain, an asynchronous rescan or a new client
can still prevent clean recovery. A failure after mutation spends the
attempt and requires inspection. Run a supervised canary with the rollback
entry retained. Verify each real DPC control word, visible GPU UUID, BAR
allocation, link width, peer copy, CUDA process and recovery timer. Check
the origin log and actively verify workload progress through a loss and
CUDA cleanup. Keep injection results separate from natural failures.
Validate GDS and GPUDirect RDMA with real applications before promotion.

Read-only driver witness rows in `/sys/module/nvidia/parameters/lab_loss_domains`
are PCI address, minor, loss state, usage count and PCI guard. Loss states
0, 1, 2, 3 and 4 mean off, independent, shared, lost and lost while
shared. In the V2 pair, 5 means retired independent parent and 6+ means
multi-GPU VA holds. Older modules count VA holds from 5. Only state 3
qualifies for branch removal. Guard values -1, 0, 1 and 2 mean unmanaged,
open, temporarily paused and closed. A busy or incomplete read is a veto.
Never override it to force recovery.
