# Rev4m1 setup for eight Switchtec GPUs

This is the supervised path used for Server27 on 20 December 2026.
An inactive copy, an installed kernel, a successful boot and an armed
controller are four separate states. Record all four for each server.
Use an approved maintenance window for the last two. Apply one canary at
a time. Retain a console path and a working fallback.

## Match the release

| Component | Reference |
| --- | --- |
| Linux source on `auto-recovery` | `c771cb23bcaa845b6a6fc23f7ad1f34124a1e557` |
| Forge `james/open-gpu-kernels` on `615.78.08-recovery` | `bef68332ca6374cca9c5056f09c1b5e63310370e` |
| Kernel | `7.0.0-auto-recovery-rev4m1` |
| NVIDIA userspace and open modules | `615.78.08` |
| Reference archive | `gpu-recovery-rev4m1-20261220.tar.gz` |
| Archive SHA-256 | `507f9a7a1344437140259bf3f0dc0701c2ce4259f8042914d9206540fcb79fb8` |
| SHA256SUMS digest | `518c2c2432211be158a859d351f371cbd8fc9dc8e79075c37e36549617523e20` |
| Kernel image SHA-256 | `2d01704fad4085792c5114a09082f480381e7b7492b30ecffcf95024d4568708` |

For a rebuild use a clean Linux checkout and an empty absolute build
directory `O`. Start from the reviewed fleet config, preserving storage,
ASPEED console, USB, SATA, IOMMUFD and BTF support. Review the entire
config diff. Use a distinct release name and new manifest for a changed
build. The commands below reproduce the reference configuration workflow
on a Linux builder with GCC 12 and Debian packaging dependencies.

```sh
set -eu
: "${O:?absolute path to empty output}" "${BASE_CONFIG:?reviewed config path}"
export CC=gcc-12 HOSTCC=gcc-12 HOSTCXX=g++-12 LOCALVERSION=
cp "$BASE_CONFIG" "$O/.config"
scripts/config --file "$O/.config" --set-str LOCALVERSION -auto-recovery-rev4m1
make O="$O" olddefconfig
scripts/diffconfig "$BASE_CONFIG" "$O/.config"
# Review before continuing. Only LOCALVERSION changed on the reference build.
make -j10 O="$O" all
test "$(cat "$O/include/config/kernel.release")" = 7.0.0-auto-recovery-rev4m1
grep -w pci_lab_gpu_fault_state "$O/Module.symvers"
make -j10 O="$O" bindeb-pkg
(cd tools/gpu-auto-recovery && python3 -B -m unittest discover)
(
    cd tools/testing/selftests/pci
    for t in dpc admission reversible pcie-watch rebar console
    do
        python3 -B "lab-$t-test.py"
    done
)
```

Follow the driver repository's `tests/lab/REV4M1-SETUP.md`. Require
`NV_REQUIRE_LAB_PCI_GUARD=1`. Match module vermagic, build IDs, exported
guard and user libraries. Preserve the kernel config, patches, validation
logs, controller, recorder and module hashes together. The original
archive predates these documentation commits. Use the branch guides for
the field procedure.

## Inventory before changing anything

Verify the SSH host key and product UUID against trusted inventory.
Record the boot ID, current command line, permanent default and any
one-time selection independently. Obtain the existing workload, GPU
and storage hold records. Keep restricted configuration local.

```sh
cat /sys/class/dmi/id/product_uuid /proc/sys/kernel/random/boot_id
uname -r
cat /proc/cmdline
grub-editenv /boot/grub/grubenv list
grep -E '^[[:space:]]*set default=|^menuentry ' /boot/grub/grub.cfg
nvidia-smi --query-gpu=uuid,pci.bus_id,name,pcie.link.width.current,gpu_recovery_action --format=csv
lspci -Dnn -t
systemctl is-active lab-pcie-watch lab-gpu-recover.timer sisc-node docker
journalctl -k -b --no-pager -g 'Surprise Down|Xid|fallen off|DPC: containment|LAB_REBOOT|Uncorrected'
```

Cross-check the PCI devices with the driver, recorder, enrollment and
expected count of eight. If the journal is unavailable, save the kernel
ring and record its limited history. A recorded port isolation can explain
an absent card. A previously released reversible device can also be
present with that argument. An empty physical link without isolation
needs link and identity evidence. Never invent the missing UUID.

Inspect each endpoint and audio function against the
[profile table](REV4.md#rev4m1-gpu-profiles). Verify bridge windows and
the four GPU-only Switchtec pairs. Each GPU-facing downstream must provide
DPC and AER. Check native AER at the AMD root and the corresponding sysfs
counters. Stop activation if any capability is absent. ChipLink can help
interpret switch settings. The procedure needs no ChipLink or firmware
write and makes no change to global hotplug behavior.

## Stage without activation

Authenticate the archive and its independently supplied manifest digest
before extracting it into a fresh, root-only directory on the system
disk. Reject links, special files, duplicate names, absolute paths and
parent traversal. Verify the exact inventory and preserve the previous
boot image, initramfs, module directory, configuration and recovery tools.

```sh
K=7.0.0-auto-recovery-rev4m1
D=/var/lib/gpu-fault-control/rev4m1-candidate-507f9a7a1344
(cd "$D" && echo '518c2c2432211be158a859d351f371cbd8fc9dc8e79075c37e36549617523e20  SHA256SUMS' | sha256sum -c - && sha256sum -c SHA256SUMS)
for f in "$D"/modules/*.ko
do
    test "$(modinfo -F vermagic "$f" | cut -d' ' -f1)" = "$K" || exit 1
done
```

There are 79 archive files including the manifest, plus a locally
generated `host-plan.json`. Keep this plan separate from the release.
Record the observed host and boot, UUIDs, BDFs, ports and any gaps.
Recheck hashes and ownership before an atomic rename into the final
location. Compare boot ID, module instances, default, next entry, holds,
registration and services with the original sample. **Stop here for a
stage-only request.** A normal reboot still uses the previous default.

## Prepare a one-boot trial

1. Obtain change approval. Recheck maintenance locks, repair activity,
   free space, module signing policy, initramfs hooks and the fallback.
   Stop if an existing next entry is in use. Save root-owned backups of
   GRUB files, host registration, control and enrollment, SISC node
   records, service drop-ins and the exact GPU isolation evidence.
2. Extract the verified image and headers packages with `dpkg-deb -x` in
   a private scratch directory. Check release and hashes. Install only
   fresh paths for this release under `/boot`, `/usr/src` and
   `/lib/modules/$K`. Put the eight external modules under
   `updates/hotplug-gpu` in that module tree and check its build link.
   Run `depmod -a "$K"` and review
   `depmod -n -e -F "/boot/System.map-$K" "$K" >/dev/null` for unresolved
   symbols. Check `modinfo -k "$K"` and `modprobe --show-depends --set-version "$K"`
   for the NVIDIA pair, nvidia-fs, NVMe, mlx5, XFS and Switchtec.
   Build a fresh initramfs with `mkinitramfs -o "$INIT" "$K"` in scratch.
   Inspect it with `unmkinitramfs`, including the approved
   `scripts/init-top/00-lab-nvme-gen3` hash, before installing it.
3. Build the trial from the known working entry. Retain root UUID,
   consoles, NVMe, PCI allocation, service masks and unrelated settings.
   Check `pcie_ports=native`. Remove only the approved GPU isolation and
   matching reversible argument from the trial. Replace old selectors
   exactly once. The following example expects reviewed JSON keyed by
   canonical GPU UUID, each with `bdf` and `port` including domain.
   Compare it to the physical PCI paths before using the output.

```sh
python3 -B - inventory.json <<'PY'
import json, re, sys
with open(sys.argv[1]) as stream:
    rows = json.load(stream)
ports = sorted(g['port'] for g in rows.values())
assert len(rows) == len(set(ports)) == len({g['bdf'] for g in rows.values()}) == 8
for u, g in rows.items():
    assert re.fullmatch(r'GPU-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', u)
    for b in (g['bdf'], g['port']):
        assert re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]', b)
targets = sorted(u + '@' + g['bdf'] + '/' + g['port'] for u, g in rows.items())
print('lab_switchtec_hotplug=' + ','.join(ports))
print('lab_switchtec_dpc=' + ','.join(ports))
print('nvidia_uvm.uvm_lab_loss_target=' + ','.join(targets))
PY
```

4. Check the complete command line fits the bootloader and kernel.
   Give the trial a unique menu ID and marker, for example
   `lab.rev4m1_eight=127-507f9a7a` on Server27. Install a systemd
   generator scoped to that exact marker and kernel. In its early output
   directory, write per-unit drop-ins with an unmet `ConditionPathExists`
   under `/run` until explicit per-unit release. Gate Docker including
   its socket, SISC, persistence, CDI, exporters, recovery service and
   timer, recorder and local GPU agents. Test the generator and the
   fallback path. Include the one-time menu entry in GRUB's sourced
   `custom.cfg` without removing existing content. Run
   `grub-script-check` on the candidate and verify GRUB clears
   `next_entry` on consumption.

## Drain and validate

Stop dispatch only after checking workload ownership, executable pins,
cgroups, queues, open requests and active work. With a verified
`KillMode=process` dispatcher, inhibit forced termination during the
drain. Check the workers again twice after dispatch stops. Gemma uses
running and waiting request metrics, Flux uses its job queue or lifecycle
endpoint, and managed adapters must report no accepted or pipeline work.
Use the approved graceful stop for each idle worker. A successful exit
message can precede actual process exit. Verify Docker, containerd and
GPU client PIDs. Stop only identified idle parking contexts. Require
several idle GPU samples after teardown. If work remains, cancel the
trial and restore dispatch safely. Preserve unrelated jobs and holds.

With the maintenance lock held, recheck boot and config hashes, the
storage services and all client gates. Select only the approved trial
with `grub-reboot "$TRIAL_ID"`, verify the recorded next entry, then
request one normal reboot. On return require a different boot ID,
the exact release and selectors, a consumed next entry, unchanged
fallback and inactive workload gates. Verify mounts and storage health
independently. Keep the prior quarantine through validation.

* Inspect all eight port services, native root AER, BAR forwarding,
  model and audio IDs. DPC control masked with `0x0b` must equal `0x09`
  and status bit 0 must be clear. Record actual widths and investigate
  any degradation.
* Verify the loaded module build IDs using the NVIDIA guide. Compare all
  eight UUIDs, original BDFs, parents and recovery actions. Use
  `branch_recovery.verify_enrollment` against the complete trial inventory.
* From the verified controller directory, run
  `python3 -B roundtrip.py "$BDF"` for every GPU and the pinned
  `"$PEER_CHECK" "$BDF_A" "$BDF_B"` for each sibling pair. Expect
  eight 1 MiB round trips and two 64 MiB passes per pair. Check all four
  Switchtec mailboxes. The controller's `Executor.validate` performs
  these tests and records AER deltas. Recheck guards, identities, client
  cleanup, AER, DPC, Xid and reboot origin after validation.

## Promote and rearm only after success

Keep the old menu entry. For an approved persistent cutover, generate a
top-level GRUB entry with the validated command line, verify the proposed
default with `boot_isolation.default_entry` and `grub-script-check`, and
compare the fallback verbatim. Restore the previous custom menu content.
Install the reviewed controller and recorder under a release-specific
root-owned path. Point the boot gate, recorder and recovery units at it.
Keep the profile and HOLD conditions on Docker and SISC.

Preserve SISC card numbers and UUIDs. Map any returned UUID to a free card
and label its pair from the actual switch. Confirm two cards per switch.
Archive the reviewed GPU quarantine and remove only its obsolete
registration fields. Leave storage and unrelated holds intact. Update
`/etc/lab-gpu-recover/host.json` with the exact eight expected UUIDs,
kernel digest, peer checker and reviewed service hashes. Reconcile a
changed binary with the approved deployment and pre-drain running inode
before updating its pin. Follow the [registration rules](README.md).
Set `switch_fence.enabled`, `live_first`, `per_gpu` and `auto_rearm` true
and `guarded_ports` to the sorted ports. Use `branch_rebuild` only on
validated GPU-only branches with compatible workload adapters.

Release each gate separately. Start the boot gate and recorder, verify
a fresh eight-GPU sample and zero missing GPUs or queue drops, then
restore approved auxiliary services, Docker and SISC. Keep the timer
gated through preparation. For the previously armed, unused enrollment
from an older boot, verify its hash and history before disarming. Skip
disarm for a fresh installation. Stop for a used attempt or separate
hold. Do not reset the budget.

```sh
C=/opt/lab-gpu-recover-rev4m1
python3 -EsB "$C/controller.py" status
# Only for the reviewed stale, unused enrollment
python3 -EsB "$C/controller.py" disarm
python3 -EsB "$C/controller.py" prepare
# Verify current boot, pins, eight eligible ports, eight UUIDs and saved entry.
python3 -EsB "$C/controller.py" arm
# Remove only the temporary trial generator after all checks pass.
systemctl daemon-reload
systemctl start lab-gpu-recover.timer
systemctl start lab-gpu-recover.service
systemctl show lab-gpu-recover.service -p Result
systemctl is-active sisc-node docker lab-pcie-watch lab-gpu-recover.timer
python3 -EsB "$C/controller.py" status
```

Confirm enabled units, a successful tick, the current enrollment, an
unused armed attempt, SISC connections and the eight GPU contexts.
Record parked contexts separately from running jobs. Automatic rearm
needs 300 seconds of stable evidence with at most 45 seconds between
samples and a limit of two recoveries per hour. Ambiguous or unsafe
failures can still leave a hold. Recovery never schedules a reboot.

## Rollback and evidence

Before reboot, undo only this trial's unused next entry, temporary gates
and menu changes if preflight fails. After a failed boot or validation,
keep workloads held. Save kernel logs, boot ID, recorder incident,
witness rows, CUDA and peer results, registration and marker hashes.
Restore the matching saved boot policy, units, controller, node map and
GPU fence together from the protected backup. Keep attempt history and
unrelated holds. An approved fallback boot may be necessary. Revalidate
the actual boot and survivors before reenrolling. Never replay an old
armed enrollment against a different boot ID.

See the [field notes](REV4-FIELD-NOTES.md) for the observed result. A
successful admission does not prove spontaneous fault containment. For
that, retain survivor job identities and progress before, during and
after a real loss, through CUDA teardown and rearm.

## Reconstruct a single downstream bridge on a returned link

The controller has an opt-in path for a failed GPU whose PCIe link trains
again while Linux still owns the old bridge. It uses the existing kernel
DPC guards and early GB202 ReBAR quirk. It requires no boot argument
change on an already guarded rev4m1 host. The original rev4m1 archive
predates this controller.

### Enrollment

Use a versioned, root-owned copy of all controller Python modules including
`downstream.py`. Enable `switch_fence.downstream_rebuild` in the active
host JSON alongside `enabled`, `live_first`, `per_gpu`, `branch_rebuild`,
`guarded_ports` and `auto_rearm`. The profile requires eight verified
RTX 5090s with their audio functions, ×8 or ×16 widths, four GPU-only
pairs and matching kernel and UVM guard selectors. Leave `runtime_ports`
and `reversible_port` unset. Rev5 uses its separate release interface.

Check both recovery services with `systemctl cat`. A boot generator can
bind the active configuration over the default host JSON. Pin the same
release and configuration in both the timer's service and boot gate.
Keep the original release, generator, settings and enrollment for review.
Use the normal full validation for new enrollment. On a healthy, already
armed host, a same-boot migration under the maintenance lock may add
only the new flag and update the config digest in the enrollment after
verifying all eight hardware profiles, controller registrations and
guards. Preserve the arm time, attempt budget, history, holds and boot
policy. Never migrate an in-flight, spent or reduced enrollment this way.

The existing optional `persistence-release.json` must match the host,
new config digest and hashes in `branch_persistence.FILES`. Only a
verified sole holder can be paused and restored. A job using the lost
GPU or an unknown owner blocks removal. Other GPU jobs stay running.
Check service commands, the running timer and its next successful tick
after reloading systemd. Verify the same configuration and a fresh
enrollment after the next normal boot.

### Recovery and limits

1. A fresh single missing-GPU incident must pass the recorder, enrollment
   and live confirmation checks. NVIDIA must report that exact device
   lost (state 3) with its kernel guard closed (2). Corrected errors,
   BAR differences or a missing UUID alone cannot authorize removal.
2. Compare the real BAR0 and 64-bit BAR1 addresses with Linux resources.
   Read BAR1 size from the physical ReBAR capability. Verify a stable,
   private secondary bus, both DPC services, inactive containment,
   expected GPU and unbound audio, and no pending transactions.
3. Consume one attempt, require zero target users and unbind only its
   NVIDIA function. Verify both functions have stopped bus mastering.
   Remove just the downstream PCI bridge and its two children. Check
   the complete remaining PCI inventory, driver identity, survivor
   bindings, compute clients and journal before one parent-bus rescan.
   The sibling stays attached. The kernel sizes BARs during discovery.
   The controller never writes BARs, resets the switch or unloads NVIDIA.
4. Require the original UUID and path, healthy guards, unchanged outside
   allocations, matching hardware BARs, 64 MiB BAR0 and 32 GiB BAR1,
   successful CUDA and peer tests and a stable observation window.
   Normal health-based rearm follows. Inspect `downstream_before`,
   `downstream_after`, `downstream_removed` and the continuity evidence
   in the attempt's `result.json`. A failed operation requires review.
   There is no second hardware attempt or automatic reboot.

The motivating incident on December 30 returned to L0 after about 41 ms.
The GPU later read back zero addresses and 256 MiB BAR1 while Linux
retained a 32 GiB allocation. Rediscovering the endpoint fixed the BARs
but retained the bridge's closed guard. Operator-directed downstream
rediscovery restored the GPU. This is evidence for the mechanism. A
natural recurrence is needed to verify automated recovery with live jobs.
A physical link that stays down, a lost switch and scheduler restrictions
on old Xids require independent handling.

Run `python3 -B -m unittest test_downstream` from this directory for
simulated configuration loss, stale guards, ownership races and failures.
