# One-attempt GPU recovery controller

This opt-in userspace controller accompanies the isolation-capable lab kernel.
Installing a kernel alone does not arm recovery. An attempt is one explicitly
authorized budget, **not one attempt per boot**. The controller never reboots.

A root-owned `/etc/lab-gpu-recover/host.json` records `version: 1`, `host_uuid`,
`expected_gpu_uuids`, `allow_managed_gpu_pause: true`, and the absolute
`peer_check` path and its `peer_sha256`. Enrollment verifies current host and
boot identity, fresh PCIe telemetry, expected GPU UUIDs, assigned BARs and
forwarding, CUDA transfers, and workload ownership. Only complete, previously
validated two-GPU branches containing GPU/switch devices are eligible for
branch recovery. Incomplete branches remain visible in the report.

## Recovery and the attempt budget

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
operator-disarmed or spent budget never re-arms itself. Quarantine/maintenance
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
