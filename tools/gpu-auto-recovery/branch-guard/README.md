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
* Closing the branch advances the existing root admission epoch for the old
  downstream objects without a PCI configuration write. This closes
  admission in software. It does not generate hardware DPC, power off
  the devices, cancel in-flight DMA or release references. The module
  has no independent view of NVIDIA users. Only the controller may request
  closure after its driver checks. Never write the module parameter by hand.
* Both driver rows must then report state 3, zero users and guard 2. The
  controller checks again before PCI removal, removes only that branch,
  requests one subordinate reset on the empty root, and rescans its bus.
  It keeps NVIDIA and UVM resident. A partial return after the bounded
  sizing step or a failed check after consumption requires review. There is no shared unload, persistent
  fence, second reset or reboot fallback on this path.
* A successful return still needs UUID, CUDA transfer, peer transfer,
  resource, mailbox, DPC and survivor continuity validation. Normal
  stability and rate limits apply before automatic rearm.

## Late sibling and bridge windows

The matched controller uses `close_for_resize` for a verified loss of
switch configuration. The companion installs a PCI bus notifier which
defers new NVIDIA GPU and audio probes below the selected root and
Switchtec during this operation. The original `close_branch` interface
remains available to earlier controllers. The new logic does not turn off
global PCI autoprobe. Use the new companion with the new controller.

1. After the single subordinate reset, verify that both returned endpoint
   functions on each populated port carry the temporary
   `lab-gpu-sizing` override. Require the original bus numbers, healthy
   uplink, unchanged outside devices, no active bus masters, transaction
   backlog, competing containment or driver binding. A populated link
   can downshift at idle.
2. If one empty port has a stable Gen4 link and exactly DPC status
   `0x0005` with the expected endpoint as source, confirm the same
   evidence twice. `ack_empty` rechecks the empty bus, root epoch,
   local guard and absence of an interrupt under the PCI rescan lock.
   It can write just the trigger bit once. A fresh interrupt, disabled
   guard or changed source stops the operation. Only rescan the enrolled
   secondary bus when still empty.
3. If a required memory BAR is unassigned on either GPU or audio
   function, remove only the two switch functions and their descendants
   from Linux after checking both cards are still unbound. Require an
   empty root secondary bus and rescan that bus once. Linux selects
   `pci_rescan_bus_bridge_resize()`. No extra reset, global scan, root
   resource movement, BAR programming by userspace, or ROM/VF growth
   request is part of this path.
4. Recheck the resource sizes, both profiles, windows, driver state and
   device paths. End sizing only on the same root and epoch. Release the
   temporary overrides and explicitly probe only the two GPU functions.
   Continue with the controller's CUDA, peer, mailbox and survivor checks.
   After a failed check, preserve the attempt evidence and review any
   remaining deferred probes before further maintenance. Never force a
   driver bind or repeat the reset based on a stale incident.

### Runtime isolation after a switch reset

A Switchtec reset can restore the Hot-Plug Capable bit on a port that
booted without it. The native hotplug driver can then claim the returning
port. Rev5 deliberately refuses to create `lab_gpu_isolation` on a
hotplug-managed slot. Check the kernel messages for `pciehp` on the
specific downstream BDFs immediately after the rescan.

For `close_for_resize`, the guard now remembers the upstream address and
both downstream addresses only if both original ports had runtime
controls, active guard ownership and no hotplug owner. It retains no
pointer to a removed port. During device addition, before binding, the
guard checks that the same root object and recovery epoch are active.
Only the matched Switchtec ports with DPC, x16 capability, link reporting
and no slot power controller can retain their original ownership.
The notifier changes Linux hotplug flags on those new port objects.
Firmware and slot registers are unchanged. Other roots, power-controlled
slots and the separate root-DPC path are unaffected.

Check for `LAB|GPU-REV kept runtime ownership for switch rebuild` followed
by a successful runtime control and native DPC registration on each
returning port. The controller must still refuse a missing control.
Preserve both the manifest hash and module build ID checks when deploying
the updated companion. Run `python3 -B -m unittest discover` here and in
the parent directory. A clean boot exercises initial discovery only.
Confirm the rescan path on a real configuration loss by checking the
capture, both returned UUIDs, CUDA and peer results, the same boot ID,
unchanged survivor clients and automatic rearm.

### Optional persistence release

By default any reference blocks recovery. An installation can supply a
root-owned `persistence-release.json` alongside `branch_persistence.py`
with the enrolled `host_uuid`, `config_sha256` and a `files` object
containing the exact path-to-SHA256 mapping for every entry in `FILES`.
Review the unit, its startup hooks and dependencies on each host. The
reviewed setup hook can reapply power limits when persistence restarts.
Never copy a profile from another host.

The controller checks the service process, start time, cgroup, systemd
relationships, and exclusive ownership of both target device nodes.
The system bus must explicitly report an empty `ExecStop` command array.
An omitted property from `systemctl show` is insufficient. The service
manager must also report that no unit reload is pending.
Only the matching daemon can be paused after consuming authorization.
This applies to confirmed configuration loss with both guards open
and to a correlated root DPC with both guards already closed. A mixed
guard state blocks either path. On both paths verify zero references
on the same minors after release. For a root DPC leave the kernel's
closure intact and repeat the check immediately before PCI removal.
On the open path close admission only after release. Restart the
same pinned service after the rebuild, including the error path. An
unknown owner, a running target job or a shared loss remains a veto.

For a permanent installation, include the matching `lab-pcie-watch.py`
in the verified controller manifest and set the generator profile's
optional `recorder_sha256` to the digest of that file. This selects and
verifies the recorder on the same host, kernel and boot marker as the
controller. Its pre-start check never loads the branch guard. Verify both
effective service commands after daemon reload, the recorder heartbeat,
the first successful controller tick and the next-boot module paths.

SISC independently replays the boot's kernel log and stores its own
reboot request. Successful GPU recovery alone cannot clear those SISC
records. Preserve the incident and check actual SISC admission separately.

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

## Recovery follow-up on 2026-12-21 UTC

With all callers drained and the shared driver unloaded, the operator
recovered both devices on the same boot. A latched event on the empty
port was acknowledged, and a second enumeration of the empty parent bus
restored both 32 GiB GPU BARs. This manual sequence motivated the guarded
implementation. The new automatic sequence with six clients present has
only been simulated. Do not treat the manual success as a fault-injection
or workload-continuity test of the module.

SISC still blocked all eight cards on that boot. After installing the
matching NVIDIA modules and scoped parkd, one normal rev4m1 reboot
restored eight unblocked SISC cards, eight independent parking daemons,
both directions of all four peer pairs and automatic boot revalidation.

### Single-host trial

On server 134 the new guard and matched controller were enabled for the
current rev4m1 boot only at 09:05 UTC. A second build matched after
excluding debug information and the build ID. The runtime systemd drop-in
checks the staged hashes before each tick and keeps the registered host
configuration. The first tick passed under the maintenance lock. The
eight parking process IDs, recorder, SISC node, persistence service and
unused recovery budget were unchanged. No fault was injected. No active
inference work was present. A real failure is still needed to validate
the automatic reset, window resizing and continuity of the other six.

The next boot reverts to the previously installed controller. The scoped
NVIDIA modules and parkd remain selected on the registered rev4m1 boot.
Do not switch controllers in the middle of a rebuild. Review any consumed
attempt, outstanding driver overrides and admission state before rollback.

## Retaining a validated trial across boots

`boot_guard.py` is an optional systemd generator template. The copy in
the repository is inert. Use a separate root-owned copy on the host
after the matched controller and guard have passed a live preflight.
The existing boot gate, registration mount, recorder and automatic
boot revalidation remain in place. Only the recovery timer's service
gets a new start command. The generator never loads a driver during
early boot.

1. Verify the running kernel image, the exact module and its loaded
   build ID, registration, controller, current health and unused
   recovery budget. Preserve the previous generator and runtime
   drop-ins. Keep the bundle in its own root-owned directory with
   no writable ancestors, symlinks, caches or extra files.
2. Supply `render(profile, source)` with the reviewed template and
   the values below. Save the result in a temporary location as
   root with mode 0755. These values are specific to one validated
   machine and one kernel build.

   | Key | Source |
   | --- | --- |
   | `host_uuid`, `release`, `marker` | DMI product UUID, running kernel release, exact normal-boot command line token |
   | `package`, `deployment` | Absolute controller directory and existing host registration file beside it |
   | `generator` | Absolute installation path under `/etc/systemd/system-generators` |
   | `manifest` | Independently verified SHA-256 of the package's `manifest.json` |
   | `build_id`, `kernel_notes` | Loaded guard's GNU build ID and SHA-256 of `/sys/kernel/notes` |

   The manifest contains `host_uuid`, `release`, `kernel_sha` for the
   kernel image, `config` for the registered host file and `files`
   mapping each packaged filename to its SHA-256. The manifest itself
   is pinned separately. Historical build timestamps and boot IDs
   never authorize recovery on a new boot.
3. Test generation with separate normal, early and late directories
   and verify the merged unit. Under the maintenance lock, pause the
   recovery timer, wait for its service to finish, publish the
   generator and retire only the trial override. Reload systemd and
   verify the effective service command, registration binding and
   pre-start checks. Test one tick under the lock, restore the timer,
   then verify a scheduled tick and unchanged client identities.
   On failure restore the original trial files and timer.
4. On each matching boot, the first recovery tick verifies the kernel
   and loads the pinned guard if absent. Subsequent ticks check the
   controller files, registration, guard build and interface. A mismatch
   stops that invocation. Inspect the service journal before intervening.
   A rescue boot without the selected marker gets no override.
5. Verify the first real boot separately. Check the generated unit,
   loaded module, enrollment boot ID, recovery status, journal, all
   expected GPUs and SISC admission. No reboot or fault is triggered
   by the installer. To withdraw the override, pause the timer under
   the maintenance lock while idle, remove only this generator, reload
   systemd, verify the previous controller and restore the timer. Leave
   any loaded guard in place until its state has been reviewed.

Run `python3 -B test_boot_guard.py` for the offline load and refusal
tests. These tests use simulated files and never call insmod.
