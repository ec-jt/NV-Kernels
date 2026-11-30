# One-attempt GPU recovery controller

This opt-in userspace controller accompanies `7.0.0-auto-recovery`.
Installing the kernel alone does not arm automatic recovery.

A root-owned `/etc/lab-gpu-recover/host.json` explicitly records `version: 1`,
`host_uuid`, `expected_gpu_uuids`, `allow_managed_gpu_pause: true`, and the
absolute `peer_check` path and its `peer_sha256`. No host is implicitly enrolled
by IP address, kernel name or a missing GPU. Enrollment checks the current
PCIe watcher inventory, same-boot telemetry, assigned resources, GPU UUIDs and
workload state. Complete two-GPU, GPU-only branches are eligible. Incomplete
branches remain in the inventory but cannot be selected for automatic reset.
Native GPU jobs, running CPU/storage containers, automatic-removal containers,
and existing NVIDIA admission blocks require separate manual maintenance.

An operator runs `controller.py prepare` and then `controller.py arm` after
validation. An active enrollment must be disarmed before preparing another.
Installing this software, restarting its timer and rebooting do not replenish
the attempt budget. A reboot disarms the controller. A consumed attempt requires
explicit `prepare --new-attempt` after resolving its hold/quarantine and
revalidating the host; the installer must never invoke this option.
Prior enrollment records are archived on-host. Full container metadata is
private and must not be included in public releases or operational reports.

Fresh DPC containment or Xid 79 evidence must identify exactly one enrolled
GPU-facing fatal-source port to permit isolation and branch recovery. A
collateral GPU error alone is not enough to select the faulty connection.
Corrected errors and reduced link width/speed alone are logged, not reset.
Ambiguous GPU-loss evidence drains and holds the host. Identity or stale
telemetry failures disarm it for review without hardware or workload writes.

The automatic attempt acquires the maintenance lock, consumes its durable
budget before starting recovery, snapshots the host, pauses managed GPU jobs
host-wide, stops Docker, and unloads the shared NVIDIA/UVM modules. SSH and the
OS remain running. PCI reset/removal is restricted to the identified branch;
no unrelated BAR writes, automatic reboot or repeated reset loop is used.
After isolating the source connection, the controller validates survivor UUIDs,
BAR capacity, forwarding and non-overlap, CUDA transfers, peer transfers, switch management and new
uncorrected errors. A journal cursor captured before driver teardown keeps
reset-time kernel faults in the validation window, including UBSAN diagnostics.
Only explicitly survivor-UUID-bound workloads are restarted;
unknown bindings and launchers remain held. A post-drain failure leaves persistent
holds. A preflight refusal stops before interrupting jobs and still leaves the
attempt consumed for review.

Removing and re-enumerating a branch may change BAR addresses within its
reserved parent windows. GPU BAR capacity must not shrink, assignments must
remain valid, and resources outside the rebuilt branch must stay unchanged.

Runtime quarantine does not by itself persist a kernel isolation flag. The boot
gate holds previously quarantined workloads after reboot until topology and
survivors are revalidated. Persistent operator-selected isolation uses
`lab_gpu_isolate=<downstream-port BDF>`. Shared uplink and individual GPU link
ceilings are separate: `lab_switchtec_gen3=<upstream-bridge BDF>` and
`lab_gpu_gen3=<downstream-port BDF>` respectively.

Run the policy, binding, durable-budget and preflight regression tests with:

```sh
python3 -m unittest discover -s tools/gpu-auto-recovery -p 'test_*.py'
```

Hardware validation and exact enrollment coverage must be stated in the release
report. A policy test or installed timer is not proof of a successful recovery.

`canary` and `restore_canary.py` are explicit maintenance-only tests on an idle
host. They exercise real PCI reset/isolation/rescan operations with a synthetic
incident; they are never called by the timer. Restoration requires proof of a
successful idle-host canary and leaves the attempt consumed until an operator
explicitly prepares a new validated enrollment.
