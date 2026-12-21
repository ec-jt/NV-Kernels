# Switch configuration loss on a live uplink

This optional rev4 controller and kernel extension is experimental.
The existing rev4m1 bundle does not include it. A hardware recovery through
this path remains unproven. Keep the deployed controller and its signed-off
manifest intact during evaluation.

## Selection and limits

The controller requires the usual same-host, same-boot, current telemetry,
180-second incident limit, unused authorization and maintenance lock.
It derives the addresses from a fully guarded eight-GPU registration
with live-first, per-GPU, automatic rearm and branch reconstruction enabled.

* Both Xid 79 events must be in the same trigger, within 500 ms of each
  other and within 15 seconds before capture. Both UUIDs must disappear
  from one enrolled GPU-only branch. The other six must be healthy.
* Exactly the affected mailbox reports an I/O error. The other three must
  succeed. The root and upstream links must still report Gen4 ×16, the
  root must report no active DPC or Surprise Down, and the upstream must
  report disabled decoding, disabled bus mastering and three zero bus
  numbers. Both ports and GPUs must have unreadable headers. A conflicting
  source, ambiguous DPC or incomplete evidence blocks this path.
* The controller checks live hardware, driver, workloads, topology and
  identities again. Each target needs independent loss state 3, zero
  users and an initially open guard. Each survivor must keep its GPU
  identity, link width, driver binding, client PIDs and process start times.
  Busy targets or a missing module leave the attempt unused. The controller
  may recheck while the same incident is fresh. A later incident cannot
  borrow Xids from the event history. Never refresh the timestamp to retry.
* The controller spends the attempt before requesting guard closure.
  The module serializes with PCI rescan and removal, checks the original
  root, switch, management function, two guarded ports, two GPUs and
  their audio functions. It checks the non-forwarding switch state and
  pending-transaction bits twice across a 250 ms interval. A concurrent
  root containment event invalidates the request.
* The module advances the existing root admission epoch for the old
  downstream objects. It makes no PCI configuration writes. This closes
  admission in software. It does not generate hardware DPC, power off
  the devices, cancel in-flight DMA or release references. The module
  has no independent view of NVIDIA users. Only the controller may request
  closure after its driver checks. Never write the module parameter by hand.
* Both driver rows must then report state 3, zero users and guard 2. The
  controller checks again before PCI removal, removes only that branch,
  requests one subordinate reset on the empty root, and rescans its bus.
  It keeps NVIDIA and UVM resident. A partial return or a failed check
  after consumption requires review. There is no shared unload, persistent
  fence, second reset or reboot fallback on this path.
* A successful return still needs UUID, CUDA transfer, peer transfer,
  resource, mailbox, DPC and survivor continuity validation. Normal
  stability and rate limits apply before automatic rearm.

## Build and check

Run from this directory on a build host with the matching lab kernel
headers, compiler, Module.symvers and guard ABI 1. Use a clean build
directory. The controller never installs or autoloads the module.

```sh
make -C "/lib/modules/$(uname -r)/build" M="$PWD" W=1 modules
modinfo -F vermagic ./lab_branch_guard.ko
python3 -B test_guard.py
(cd .. && python3 -B -m unittest discover)
```

Verify the module build and signing requirements on the intended kernel.
A separately reviewed module load and matched controller are required for
an active trial. Loading the module creates the privileged request entry
and leaves the current epoch unchanged. Unloading it cannot reopen old
objects. Review aborts after consumption before attempting any further work.

## Field check on 2026-12-21 UTC

At 00:27:17 two RTX 5090s on the same switch reported Xid 79. The root
remained at Gen4 ×16, the switch's bus registers were zero, both
downstreams returned all ones, and only the affected mailbox failed.
The data establishes the observed switch state. It does not identify
what caused the reset.

The controller classified the original capture offline and confirmed
the same branch with live read-only checks. The NVIDIA rows showed 39
and 37 users with both guards open. All six surviving SISC parking workers
held both failed device files despite per-worker CUDA visibility. Two
additional parking workers and NVIDIA persistence also held those files.
PCI removal can wait indefinitely in the driver's nonzero usage loop.
The preflight stopped before consumption. The worker identities, boot,
driver instances and recovery budget remained unchanged.

The companion module compiled against the running rev4m1 headers. It
was never loaded. The userspace register fixture checks a successful
closure, 29 refusals and a competing epoch update. The closure, removal,
reset and rescan sequence was tested in simulation only. A safe hardware trial still needs zero
references to both lost GPUs and a fresh, complete incident.
