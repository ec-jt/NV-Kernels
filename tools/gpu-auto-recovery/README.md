# GPU recovery controller

For rev5, see [runtime GPU port isolation](REV5.md). It covers boot
topology discovery, host-specific UVM registration, targeted Gen3 links
and promotion of a validated boot to the persistent default.

Start with the [rev4m1 setup and rollback guide](REV4M1-SETUP.md) for
the matched build, inactive staging, SISC drain, eight-port boot and
current-boot enrollment. See the [model profiles](REV4.md#rev4m1-gpu-profiles)
before reusing any existing boot policy. For guarded RTX 5090 hosts see
[single downstream bridge recovery and BAR readback](REV4M1-SETUP.md#reconstruct-a-single-downstream-bridge-on-a-returned-link).

See the [rev4 trial notes](REV4-FIELD-NOTES.md) for the candidate hardware
checks, BIOS AER readback and gated eight-port test.

This opt-in userspace controller accompanies the isolation-capable lab kernel.
Installing a kernel alone does not arm recovery. Each authorization covers
one attempt. By default an operator must authorize the next one. SISC, verified idle
and registered native hosts can opt into health-based rearming below. The
controller never reboots.

See the [rev3 field results](../../SWITCHTEC-GPU-ISOLATION.md#rev3-field-results)
for the tested kernel and NVIDIA revisions, seven-to-eight GPU checks,
and limits of the evidence for automatic recovery after a hardware loss.

A root-owned `/etc/lab-gpu-recover/host.json` records `version: 1`, `host_uuid`,
`expected_gpu_uuids`, `allow_managed_gpu_pause: true`, and the absolute
`peer_check` path and its `peer_sha256`. Enrollment verifies current host and
boot identity, fresh PCIe telemetry, expected GPU UUIDs, assigned BARs and
forwarding, CUDA transfers, and workload ownership. Only complete, previously
validated two-GPU branches containing GPU/switch devices are eligible for
branch recovery. Incomplete branches remain visible in the report.

## Whole-switch recovery for SISC

Set `"switch_fence": {"enabled": true, "live_first": true}` in the
root-owned host configuration to opt into one live recovery attempt.
Install `live_switch.py` and `switch_fence.py` with the controller, policy,
executor and their existing dependencies. Verify that Docker requires
the boot gate. Keep the reviewed SISC service and executable hashes in
`native_units`, its systemd drop-in paths and SHA-256 digests in
`switch_fence.sisc_dropins`, and the PCIe recorders in `recorder_units`.
The host must permit a managed GPU pause. This mode never changes GRUB,
stages a boot isolation, or reboots.

Enroll the active UUIDs. Each reset-eligible branch must have two known NVIDIA
GPUs under distinct ports on one Switchtec, its management function,
and no unrelated devices. An existing SISC boot fence can be recorded
in `switch_fence.retained` as two BDF keys with the prior `uuid`, `root`,
`path`, `vendor`, `device` and `class` values. Pin the reviewed fence
service and script in `switch_fence.pinned_files` by absolute path and
SHA-256. Retained devices must be absent or unbound with driver override
`fenced-none`. The controller excludes that root from recovery.

A single active GPU on an otherwise complete switch can serve alongside
a verified empty, link-disabled sibling in `isolated_connections`. Pin the
disabled port's `port`, `path` and original `gpu_uuid`. That branch is
ineligible for a whole-switch reset or pair selection. The survivor must still pass all
checks, including after recovery of another switch. Runtime link disable
expires on reboot. Boot revalidation requires the enrolled topology and
the matching kernel isolation policy before another attempt can run.

For a temporary return from a retained pair, leave the six-UUID baseline
and both entries in `retained` intact. After manual validation, set
`switch_fence.runtime_sibling` with the current `boot` ID, the returning
`gpu_uuid` and the partner's `isolation` record. The controller derives
the seven-GPU set for that boot only. It does not bind devices or change
the external boot fence. On the next boot it validates the original six
and both fences before using any unspent authorization.

In the default pair mode the recorder must report both members of one branch
missing on the current boot. The controller correlates the fatal source,
bridge routing loss, management I/O failure, Xids or subtree disappearance.
Xids alone, a failed inventory query, corrected errors, narrow links,
single-device loss and mixed-root loss cannot select a pair. Evidence
must postdate arming and fit a 45-second correlation window within the
180-second incident limit. The controller checks surviving UUIDs and
PCI addresses and confirms both ports and endpoints remain absent or
return all-ones device IDs twice under the maintenance lock.

1. Recheck telemetry, topology, service ownership and workload bindings.
   Require SISC-managed GPU containers with one explicit UUID, SISC labels,
   no Docker restart policy and no auto-remove. Consume the one attempt
   immediately before draining. Pause the managed GPU services and jobs,
   keep Docker and CPU containers running and verify device users are gone.
2. Block automatic NVIDIA loading, unload the driver, remove only the
   selected switch subtree, and issue one subordinate reset. Rescan only
   the enrolled secondary bus on a live link. Verify paths, PCI identities
   and unchanged allocations outside the branch.
3. If the full set returns, reload NVIDIA and validate all enrolled GPUs.
   A dead link, missing branch, incomplete pair, or a driver inventory
   missing only target GPUs leads to fencing both physical positions.
   Persist `switch-fence.json`, pin any present endpoints to `fenced-none`
   with the driver down and reload NVIDIA. No second PCI reset is allowed.
4. Check exact GPU identities, recovery actions, widths, BARs, CUDA
   transfers, peer copies, active switch mailboxes, AER and kernel logs.
   Only then release the hold and restart SISC. SISC recreates its jobs.
   Check the previously active surviving UUIDs for running containers
   and the return of their vLLM workers. Never replay old container IDs.
   Serial model startup can take several minutes per GPU. Observe startup
   for up to 30 minutes, returning as soon as the checks pass. Install the
   matching 45-minute recovery service timeout with the updated controller.

`switch_recovered_validated` means the full enrolled set returned.
`switch_fenced_validated` means the reduced set passed. Eight active GPUs
can continue on six. A six-GPU enrollment with one retained pair would
have four left after a second switch loss. After a drain, an unsafe reset,
unexpected PCI change or validation failure leaves `switch_recovery_held`
for operator review. A failure after admission is recorded separately as
`switch_restore_review_required`. Review the attempt directory, workload
guards, module block and any fence before authorizing another attempt.
One budget covers both the recovery and its fallback.

The boot gate checks host, enrollment digest and PCI paths before
reapplying the saved physical fence ahead of Docker. A replacement in
that position remains fenced pending review. An absent device has no
sysfs override to write. The controller does not monitor later hot
insertion or support powered replacement.

With `enabled` alone, the controller only pins and unbinds the proven
inaccessible pair, then checks survivors without interrupting jobs or
resetting hardware. A driver requesting recovery can leave that mode in
`switch_fenced_review_required`. A refusal before drain or a partial
fence requires inspection of `switch_fence_refused` and the saved marker.
Hosts without `switch_fence` retain the single-connection policy below.

## Automatic recovery of individual SISC GPUs

To keep a healthy GPU after a partial switch recovery and cover single-GPU
failures, install `gpu_recovery.py` alongside the matching controller, executor,
switch fence and live switch modules. Add `"per_gpu": true` to the existing
`switch_fence` section with `enabled` and `live_first` both true. Keep all
existing pins, fences and service registrations. Include the host's active
Switchtec polling timers in `recorder_units`. Revalidate the enrollment before
arming. Every enrolled GPU port must support a subordinate reset.

Selection uses the recorded UUID, PCI address and topology for each position.
The same age, telemetry, maintenance lock and managed workload checks apply.

- One missing UUID requires a matching report of NVML loss, device
  disappearance, Xid 79 or downstream fatal source. If the endpoint still
  responds, reload the driver. For an unreachable endpoint, reset only its
  downstream bus once and rescan only if the link and bus numbers check out.
  This also covers the sole active GPU beside a verified isolated port.
- A single visible GPU requesting `Reset` or `Reboot` needs a matching fresh
  recorder event and a persistent, unique live request. Try a driver reload.
  Neither request authorizes a host reboot.
- For two missing GPUs on one enrolled switch, the pair evidence above or
  explicit disappearance reports for both can select the branch. Verify
  that both endpoints remain unreachable. A responding downstream bridge
  is allowed if its configuration is valid. Try one whole-switch reset.

If the switch returns with just one working GPU, keep that GPU and fence
the failed position. A dead switch costs both GPUs. An endpoint missing from
the driver or still requesting recovery can be isolated after a reload.
There is no second hardware reset. Save the exact failed positions in
`switch-fence.json` before isolation. Disable a single failed GPU's verified
downstream link for this boot. The boot gate pins the saved positions before
workloads start. Existing external boot fences still apply independently.

A shared driver reload pauses managed GPU workloads across the node. Admit
only the exact surviving UUIDs after the hardware, CUDA, peer and kernel
checks above. Verify SISC and the returning workers. The control record
lists `active_uuids` and `isolated_uuids`. A successful single recovery
reports `gpu_recovered_validated`. A reduced set reports
`gpu_isolation_validated`. A complete switch recovery reports
`switch_recovered_validated`.

Unreliable inventory, losses across multiple switches, corrected errors
alone or a slow link alone cannot select an automatic reset. An unexpected
device, fault outside the selected scope or failed validation after the drain
keeps workloads held for review. The single authorization covers the full
attempt, including any fallback.

### Existing fleet configurations

Keep reviewed GPU isolations and their quarantine files in place. The
registered digest, disabled port and original UUID must agree. An already
guarded, inactive launcher remains guarded. For physically empty positions,
`switch_fence.empty_ports` records each port BDF as `port` and its full PCI
`path`. The controller requires the original Switchtec port, zero negotiated
width and no children. It never disables a port to satisfy enrollment.

Register active DISC support timers or monitoring services separately in
`switch_fence.auxiliary_units`. Each name maps to the absolute unit and
drop-in paths with their SHA-256 digests. A change blocks the managed pause.
Stopped containers with no automatic restart during normal daemon operation
stay stopped. Active GPU jobs still require explicit SISC ownership.
A reviewed two-UUID assignment in `managed_pairs` must belong to one
switch and match the SISC primary UUID label. If the separate CPU scheduler
is present, pin its exact container ID, image and name in `cpu_scheduler`.
It must be unprivileged, with no GPU bindings or Docker socket access.
The controller keeps this CPU container running and checks its ID on restore.
Enrollment probes use a process-local connection limit and target UUID.
Enrollment retries a transient CUDA out-of-memory error twice, two seconds
apart. Every GPU must complete the transfer. These checks issue no PCI reset.

## Health-based rearming

Deploy `auto_rearm.py` with the matching controller and GPU recovery modules.
For automatic rearming add `"auto_rearm": true` alongside `enabled`, `live_first`
and `per_gpu` in the registered `switch_fence` section. Keep the existing
identity, boot fence and service settings. The flag takes effect only on an
enrollment that includes it. It cannot revive a previously spent attempt.

1. Leave the attempt spent through hardware validation, workload restoration
   and five continuous minutes of healthy readings on the same boot. Check
   the survivor UUIDs, PCI addresses, link widths, recovery actions, vLLM
   processes, SISC, Docker, recorder freshness, journal loss and prior fences.
   A failed sample, a gap over 45 seconds, a new incident or a supervisor
   or recorder restart starts the observation window again.
2. Permit at most two automatic recovery starts in a rolling hour. Continue
   checking health while waiting for the older start to expire. No reset or
   workload pause is part of rearming.
3. Under the maintenance lock, repeat service and container preflight,
   PCI path and BAR checks, CUDA transfers, and kernel and telemetry checks.
   Keep the spent control record in the attempt directory. Atomically issue
   a fresh budget with the exact survivors and a new incident cutoff.
   Evidence from before that cutoff cannot trigger another recovery.

The timer requires a completed recovery and validated workload state.
A failed recovery, an operator disarm, fewer than two active GPUs or a change
of boot during observation cannot issue a new budget. Maintenance holds,
registration changes and missing fences block rearming. Inspect
`controller.py status` for `rearm_pending` and `rearm_reason`. After rearming,
`auto_cycle`, `previous_budget_id`, `active_uuids` and `isolated_uuids` describe
the new scope. Use `controller.py disarm` to cancel automatic rearming.

For a host deliberately kept idle, register `idle_guard` under `switch_fence`.
Record the Docker service condition file as `drop_in`, its existing hold file
as `marker`, and the current active or inactive Docker socket state as `socket`.
Pin both file hashes in `pinned_files`. This profile requires Docker inactive,
SISC absent, no native adapters and no GPU jobs. It checks these conditions
before and during recovery, on restoration and throughout rearming. The idle
path never calls the Docker CLI or starts a workload supervisor. A role change
requires new enrollment. The same stability and rate limits apply.

For registered Brigid or prefill hosts, set `"native_rearm": true` alongside
`enabled`, `live_first`, `per_gpu` and `auto_rearm` in `switch_fence`. This
profile requires the native adapters below, SISC absent, Docker active and all
running containers CPU-only. A matching CPU scheduler must be pinned. Every
GPU job must have a registered owner. The controller can drain those jobs
and attempt live recovery for one GPU or a switch. It preserves CPU jobs.

A successful native recovery restores system services and keeps the native
launchers stopped for GPU binding review, even if all devices return.
`native_workloads` reports `held_for_binding_review` in the attempt result
and renewed control record. An armed controller can protect healthy GPUs
while application capacity remains offline. It never replays saved launch
arguments or translates numerical GPU indexes to a smaller topology.

The same five-minute window, minimum of two survivors and two-start limit
apply. During observation the controller checks for no GPU jobs, unchanged
CPU containers, matching native registration and the exact root-owned
markers it created. Changed, missing or unrelated holds prevent renewal.
A subsequent fault can use those same markers only while native work is
absent. The controller never removes them. After an operator reviews the
new bindings and releases all native markers, the next recovery rechecks
ownership of every new GPU job. A system-wide hold always blocks rearming.

The original `enrollment.json` stays intact. The boot gate uses its hash
and physical identities to reapply the cumulative version 2 fence. Each
subsequent recovery can add failed positions. It cannot remove an earlier
fence. A lone survivor beside a disabled port is eligible for single-GPU
recovery. A switch with no survivors stays excluded. After a reboot with
a saved fence, review it before establishing a new baseline. Never roll
back the boot gate to a version that cannot read an active fence.

## Single-connection recovery and the attempt budget

Fresh DPC containment or Xid 79 evidence must identify exactly one enrolled
GPU-facing fatal-source port. A collateral Xid alone cannot select the faulty
connection. Corrected errors and reduced link width/speed are recorded without
reset. Ambiguous GPU-loss evidence drains and holds the host. Stale telemetry
prevents recovery writes; historical journal queue losses can be accepted only
at healthy enrollment, and any subsequent loss or counter reset blocks recovery.

The executor acquires the maintenance lock and durably consumes its attempt
before capture. It holds managed GPU launchers and stops GPU jobs across the
host because NVIDIA/UVM modules are shared. CPU-only containers retain their
processes and restart policies; Docker stays running when it was already active.
An originally inactive Docker daemon remains inactive. Registered recorders are
paused for driver teardown and restored even on failure.

The confirmed source connection is isolated and survivors are recovered live.
If bridge routing has been lost, the executor removes only the enrolled branch,
performs at most one subordinate reset, and rebuilds within its saved allocation
before isolating the source. It does not reset the bad GPU repeatedly or try to
expand into unrelated resource windows. Root-link-down prevents a rescan.

Survivor checks cover UUIDs, BAR capacity, forwarding, non-overlap, CUDA, peer
transfers, switch management, and new uncorrected/kernel errors. Only explicitly
survivor-UUID-bound containers restart automatically. Unknown bindings and native
launchers remain held for review. A successful partial recovery still consumes
the attempt. Failure after draining leaves persistent holds. A preflight refusal
interrupts no jobs but consumes the attempt for operator review.

An operator uses `controller.py prepare` and then `arm`. A consumed attempt
requires `prepare --new-attempt` after review and validation; deployment and boot
services must never invoke that option. Enrollment history and full private
container/native launch metadata stay on the source host.

## Revalidation after reboot

With `revalidate_after_boot: true`, an **armed, unused** budget survives a reboot
only through fresh validation. The controller checks the new inventory and
heartbeat, exact expected GPU UUIDs, recovery actions, link widths, BAR capacity,
resource forwarding, workload ownership, and CUDA transfers. A successful check
updates the boot enrollment while preserving `budget_id` and `attempt_used`.

A failed check enters `boot_revalidation_pending` and can retry the read-only
validation after five minutes. It does not reset hardware or stop jobs. An
operator-disarmed or spent budget cannot be renewed by boot validation. Quarantine/maintenance
holds and pending boot isolation still require their own operator review.

A real upgrade reboot verified this path with eight GPUs: the new boot was
validated automatically and retained the exact unused budget. This is separate
from the unit state-machine tests.

## Workload registration

`native_units` registers systemd units using their unit name, executable and
fragment paths, and both SHA-256 digests. GPU process cgroups must belong to a
registered unit. Remaining children of a unit using `KillMode=process` are
stopped through verified cgroup ownership before driver teardown. A unit or
binary change requires registration review.

`native_job_adapters` supports reviewed Brigid endpoints/home services, their
drafter stop interface, and a prefill keeper. Registration pins executable and
launcher hashes and verifies process ancestry and UID. Full argv/environment
snapshots are private on-host. Process discovery also finds owned jobs omitted
from NVML after their GPU disappears.

Brigid launch entry points check the root-owned public marker
`/etc/lab-gpu-recover-native/HOLD`. The prefill keeper uses its existing stop
marker. Native jobs stay held after partial recovery until their GPU bindings
are reviewed. Private application source patches/backups are not part of this
public repository. Application upgrades must retain/review the admission hook;
hash changes fail preflight instead of authorizing an unsafe reset.

Only the specifically recognized read-only Brigid `nvidia-smi` dashboard loop
can be paused: its verified parent is suspended, its reader exits, and the parent
is resumed after the attempt. Unknown device users cause a hold. Persistent
NVIDIA module admission blocks require exact registered file hashes and a
current-boot admission token; only those blocks may be bypassed for module load.

## Failed live recovery: next-boot isolation

`persist_failed_isolation: true` enables the operator-requested fallback.
`isolation_kernel_sha256` identifies a reviewed kernel image supporting
`lab_gpu_isolate`. Selection is independent of the kernel's release name.
Enrollment records the explicit GRUB default entry, its hash, and the reviewed
image digest. A pending one-time boot or unsupported default is refused.

If a **confirmed-source hardware recovery has started and then fails**, the
controller can append the source's **Switchtec downstream-port BDF**, not its
GPU endpoint BDF, to the next-boot `lab_gpu_isolate=` parameter. It merges existing
isolated ports into one parameter and preserves other arguments, including
`lab_gpu_gen3` and `lab_switchtec_gen3`. The previous boot entry remains available.

The GRUB entry and kernel must still match enrollment. The transaction checks
syntax and the generated default; a failed update restores the prior settings.
Ambiguous faults, preflight/drain failures before hardware recovery, changed boot
configuration, or an unreviewed kernel do not select a GPU to disable. The hold
and refusal reason remain recorded instead.

`pending-boot-isolation.json` records the source, GPU UUID, generated entry,
previous entry, and required review. **No reboot is issued.** The one-attempt
budget stays spent. After a manual reboot, the boot gate keeps workloads held
until an operator validates the survivors and reviews/archives the pending plan
before preparing another attempt. Successfully recovered runtime quarantines
still require reviewed persistence before a later boot; the fallback above is
specifically for a failed live hardware attempt.

For an already reviewed persistent quarantine, `isolated_connections` records
port paths and GPU identity, and `retained_quarantine_sha256` pins the quarantine
record. Admission verifies the disabled, empty ports. New-boot validation also
requires the matching single `lab_gpu_isolate` parameter. It never clears a
spent attempt or unrelated storage hold.

## Validation

Run the regression suite with:

```sh
python3 -m unittest discover -s tools/gpu-auto-recovery -p 'test_*.py'
```

Tests cover budget preservation, boot revalidation, private metadata, CPU
preservation, native ownership and PID reuse, quarantine admission, resource
checks, and GRUB isolation merging/rollback. Fleet rollout performs a syntax-only
preview against each host's actual boot entry; it does not alter healthy hosts'
boot defaults. Kernel boot isolation and Gen3 controls have separate hardware
validation. Native adapter enrollment is not a claim that every workload has
undergone a destructive fault-injection test.

`canary` and `restore_canary.py` remain explicit idle-host maintenance tests.
They are never called by the timer and do not automatically replenish a budget.

## GPU validation with a held data volume

The GPU boot gate can validate hardware independently of storage. In a
GPU-only admission check, pass the reviewed data controller address to
`worker.start_kernel_log_window(admission_nvme="0000:45:00.0")` before
`worker.validate(...)`. This example address is specific to one host.
Do not pass it when validating a managed workload. Keep the gate and
executor digests in the host's boot configuration current.

Install `storage_guard.py` with the controller. The checker resolves
each reported NVMe namespace or partition through the kernel's block-device
symlinks, so changes to device numbering do not move the exception to
another disk. The enrolled PCI path must identify the selected NVMe
controller outside every GPU root port. Only the recognized block, NVMe
command and XFS log recovery I/O errors are recorded separately under
`separate_storage_errors`. Unknown or mixed errors, ambiguous topology,
Xids, DPC events, kernel faults and uncorrected errors still fail validation.
Managed recovery retains its all-device I/O check.

A separate, opt-in profile lets an idle machine revalidate and recover GPUs
while SISC is installed and its data volume is explicitly held. A disk error
alone never selects this profile. Preserve the managed configuration for
later review. Enable `live_first`, `per_gpu`, `auto_rearm` and `enabled`
in `switch_fence`. Set `revalidate_after_boot` at the top level. Keep the
existing GPU identity, isolation, peer checker and recovery budget. Remove
workload adapters and native units from the idle configuration. Do not use
managed pairs, a CPU scheduler or native rearming in this profile.

For the example volume, set the following value under `switch_fence`.

```json
"idle_guard": {"offline_mount": "/mnt/nvme0", "nvme_bdf": "0000:45:00.0"}
```

Provision the holds only on a verified idle host with the volume unmounted.
The controller verifies them and never installs, removes or repairs them.

- Permanently mask the corresponding mount unit and `docker.socket`
  with links to `/dev/null` in `/etc/systemd/system`.
- Create the root-owned marker `/var/lib/lab-gpu-recover/storage-offline`
  containing the host UUID, mount path and controller address on one line,
  separated by single spaces.
- For each of `sisc-node.service`, `docker.service` and `containerd.service`,
  install `99-lab-storage-offline.conf` in its system drop-in directory
  under `/etc/systemd/system`. Use the two lines below and pin their files
  and the marker by absolute path and SHA-256 in `switch_fence.pinned_files`.

```ini
[Unit]
ConditionPathExists=!/var/lib/lab-gpu-recover/storage-offline
```

The controller requires the services and socket to stay inactive, no pending
jobs, no GPU clients and the mount to stay absent. It rejects a changed
role or guard before acting. The normal automatic rearm and boot budget
rules apply. No boot, mount, workload restart or GPU reset is needed to
validate an already healthy set. Restoring production requires separate
storage recovery, removal of the reviewed holds and fresh validation of
the managed workload profile. Never replay a saved budget over a later
attempt or remove any GPU quarantine as part of a storage change.

## Reversible downstream recovery

Use `switch_fence.reversible_port` only with a validated, active GPU on
the same port as `lab_gpu_isolate`, `lab_gpu_reversible` and
`lab_switchtec_dpc`. Set `live_first`, `per_gpu` and `auto_rearm` true.
Verify the sysfs gate, matching boot selectors, DPC interrupt, complete
GPU plus audio identity and resources before enrollment. Include
`reversible.py` in the deployed controller. The port is never inferred
from a fault message. The boot isolation still applies on a new boot.

The controller accepts a local downstream DPC record only for this port,
with independent inventory evidence. In the idle profile, if all peers
remain healthy after draining, it detaches only the affected GPU, closes
the empty port and requests one guarded release. The shared NVIDIA driver
stays loaded. A driver-wide recovery action still requires the normal
drain and driver reload. A confirmed switch loss retains the one existing
branch reset. After rediscovery the same attempt can request one release
of the isolated endpoint before deciding which GPUs to fence. Neither
case can retry an earlier fence or authorize another reboot or reset.

Check the attempt record for `driver_preserved`, `branch_reset_count`,
`release_attempt`, `live_recovered` and `failed_uuids`. A synchronous
training failure requires verified closed-state readback before the
controller can fence just the failed GPU. Unknown hardware state, timeouts
or unexpected devices require review. Existing survivor tests, observation
period, rate limit and admission guards still apply. A healthy survivor
set does not establish uninterrupted workload execution.

## Independent CUDA continuity trial

The boot-scoped diagnostic uses the
[matched NVIDIA/UVM experiment](https://github.com/ec-jt/open-gpu-kernel-modules/tree/f843e18535ceed512faebfe987b1f6b4f714bffa/tests/lab)
and the [Switchtec flight recorder](../testing/selftests/pci/switchtec-flight/README.md).
Install `continuity.py` and `reversible.py` with the controller sources.
Ordinary enrollment leaves `LAB_GPU_CONTEXT_TRIAL` unset. The lab path
requires its value to match the SHA-256 of a root-owned, short-lived
`/run/lab-gpu-context/active.json`. Keep trial files, workload logs and
host identity outside source control. This mode requires a separate
maintenance window with production workloads held.

The manifest binds the host, boot, control budget, enrollment, process
identities, context handles, module instances, PCI devices, target and
client script. All eight jobs must be independent and confined to one GPU
each. Check the target's passive BAR1 peers and bidirectional peer copies
before the trial. An independently verified missing endpoint on the
selected port is the only eligible action. A delayed Xid can corroborate
one matching local DPC using real same-boot kernel messages in the
bounded incident window. A DPC message alone is insufficient.

1. Request that the target diagnostic release its context. Verify it has
   exited and there are no unknown open handles. Reject a changed target,
   stale manifest, unexpected owner, shared failure or unhealthy survivor.
2. Recheck authorization and consume one attempt. Keep the shared driver
   loaded and process only the selected endpoint. This trial has no
   fallback to a branch reset, global workload drain or driver reload.
3. Check survivor PIDs, process start times, CUDA contexts, device handles,
   forward progress and uninterrupted PCI bindings at every checkpoint.
   Validate fresh CUDA on a returning GPU and check all survivor devices
   and peer pairs. The original failing job needs a new process or a
   checkpoint restart even if the endpoint returns.
4. Close clients cooperatively. Verify context destruction, unchanged boot
   and module identities, fresh CUDA and peer transfers, and compare DMA
   owners at the same idle state. Remove trial overrides, verify the
   original service command and confirm actual controller state separately
   from timer activity. Keep storage holds and existing fences in place.

See [hardware validation and remaining gaps](../../SWITCHTEC-GPU-ISOLATION.md#independent-training-validation).

### Boot revalidation with a changed GPU count

Revalidation carries an existing unused attempt across a boot. It cannot
authorize another attempt or release a GPU from quarantine.

* With the offline-mount idle guard, a single saved GPU fence can remain in
  effect while the controller rechecks seven survivors. The original
  eight-GPU enrollment stays intact. The excluded link must have zero width
  and its GPU must remain unbound with the expected driver override. A
  returning link needs separate review. Check the recorder, PCI paths,
  allocations, CUDA and peer results before admitting the card.
* A Docker-only host can expand a smaller registration to eight GPUs with
  `reviewed_expansion`. Pin the new boot ID in `boot`, the SHA-256 of the
  original enrollment file in `previous` and the exact eight GPU records in
  `gpus`. The original cards must keep their topology. Docker must be up,
  with no running containers or GPU compute clients. This path rejects
  existing fences, native jobs and storage holds.
* For per-GPU live recovery, `switch_fence.cpu_weights_store` can pin the
  unit, drop-ins and Python executable of the CPU-only weights server by
  absolute path and SHA-256. The controller checks the process, command
  line, cgroup and open devices before leaving that service running.

Verify the current boot ID, active GPU UUIDs, controller state and unused
attempt after a restart. An active timer alone does not establish readiness.
