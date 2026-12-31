# Rev5 runtime GPU port isolation

Use this profile on an enrolled GIGABYTE G292-Z20-00 with an MZ22-G20-00
board, AMD roots, native AER and four Switchtec 4052 GPU branches. The
supported GPU and audio pairs are listed in `reversible.PROFILES`.

## Boot and registration

1. Match the kernel, headers, guard and NVIDIA modules. Build the open
   modules with the PCI guard ABI, loss-state V2 and the approved Gen4
   defaults. Verify their build IDs, module dependencies and the startup
   storage and network drivers. Keep NVIDIA and UVM out of the initramfs.
2. Start from a known-good boot entry. Keep its storage, root, console,
   IOMMU and native PCIe settings. Omit `lab_switchtec_hotplug`,
   `lab_switchtec_dpc`, `lab_gpu_isolate`, `lab_gpu_reversible` and
   `nvidia_uvm.uvm_lab_loss_target` from the new entry. Preserve a manual
   rescue entry. A legacy explicit DPC selection still restricts discovery.
3. Discovery pins each supported populated downstream port, its parent
   switch, root, GPU model and initial link width. Empty slots and ports
   owned by native hotplug are excluded. The kernel exposes
   `lab_gpu_isolation` on each accepted port. Initial state is `released`.
4. Render the scoped generator in `branch-guard/boot_guard.py` with the
   host UUID, boot marker, matching kernel and module pins, signed-off
   manifest, eight sorted `GPU-UUID@endpoint/port` targets from the previous
   verified inventory, and the appropriate parking daemon or storage hold.
   It supplies UVM targets from /run/modprobe.d before udev. The controller
   checks actual UVM readback, DPC controls, port identities, GPU/audio
   pairs, BARs, and driver health. The same generator binds the boot gate,
   recorder and timer to the reviewed deployment only on the selected boot.
5. Set `switch_fence.runtime_ports`, `enabled`, `live_first`, `per_gpu`,
   `auto_rearm` and `branch_rebuild` to true. Set `guarded_ports` to all
   eight sorted registered downstream addresses. Omit `reversible_port`
   and disable the old GRUB editor (`persist_failed_isolation`). Preserve
   existing holds. A retained fence requires separate review. Revalidate
   the existing unused authorization under the maintenance lock. Check
   eight individual CUDA transfers, four bidirectional peer pairs, eight
   released controls, service restoration and a fresh recorder heartbeat.

## Targeted Gen3 and persistent boot

Use `lab_gpu_gen3=` with the comma-separated downstream port BDFs from
the verified topology. A GPU endpoint BDF or Switchtec physical port
number cannot substitute for a downstream bridge address. The cap
limits speed. Sustaining Gen3 when idle also requires the matching
NVIDIA module with the Gen3 ×8 and ×16 policy. Check both ends for
8.0 GT/s and the expected width at idle and during CUDA and peer traffic.
Verify the other ports independently. A relaxed speed limit cannot
restore missing lanes or guarantee that a switch stays online.

Some earlier eight-GPU deployments gated Docker, its socket and SISC on
the rev4 command line. For those hosts set `rev4_workload_marker` in
the scoped rev5 generator profile to the exact old `lab.rev4_eight=…`
argument. The generator checks the three original `99-rev4-profile.conf`
files and emits matching early drop-ins with the selected rev5 marker
and the original HOLD condition. Pin the generated SISC path under
`/run/systemd/generator.early/sisc-node.service.d/` and its digest in
`switch_fence.sisc_dropins`. Recompute the registration, persistence
release, manifest and generator pins together. Confirm the effective
`DropInPaths` before enrollment. Keep the old files for rescue boots.

After testing a one-time boot, confirm all eight identities, the active
SISC connection, zero blocked cards, eight released controls, a fresh
recorder, a successful timer tick and an unused recovery attempt.
Check that `revalidate_after_boot` is enabled. Promotion must preserve
the current authorization, including any incident that arrives during
maintenance.

1. Back up GRUB and its custom entries. Check for pending boots, active
   package updates, unexpected holds or changed kernel and module pins.
2. Copy the verified menu entry into an executable GRUB generator with
   a unique ID. Change only its title and ID. Preserve the entire Linux
   line including the selected generator marker and the initramfs.
3. Set the explicit ID in the last effective GRUB defaults fragment
   with `GRUB_SAVEDEFAULT=false`. Generate a candidate separately,
   check it with `grub-script-check` and verify a single effective default,
   the old manual rescue entry and no automatic fallback.
4. Publish atomically, generate again and compare the effective entry.
   Check that no one-time selection remains and that the current boot,
   enrollment, SISC service and recovery budget are unchanged. After a
   future boot confirm that the new boot ID passed revalidation.

### Deployment verification on 26 December 2026

| Server | Gen3 downstream → endpoint | Width | Branch guard build ID prefix |
| --- | --- | --- | --- |
| 118 | `c2:01.0` → `c4:00.0` | ×16 | `188faeb354` |
| 134 | `42:00.0` → `43:00.0`, `42:01.0` → `44:00.0` | ×8, ×16 | `768e811eab` |
| 147 | `87:00.0` → `88:00.0` | ×16 | `188faeb354` |

All three hosts ran the rev5 image with SHA-256 prefix `9fe920f683`
and NVIDIA build ID prefix `3c93be9060`. Each passed eight CUDA transfers
and four bidirectional peer tests before promotion. The saved defaults
were verified by regeneration without another reboot. Server 118 used
the scoped workload condition override. Only server 134 loaded the
[revised branch guard](branch-guard/README.md#runtime-isolation-after-a-switch-reset).
Its earlier switch reset had exposed hotplug capability on both returning
ports, leading to missing runtime controls. Initial discovery passed.
Confirmation of live reconstruction still requires a matching switch
loss. The five-second release change below postdates these kernel binaries.

## Natural loss

A single confirmed missing GPU requires matching NVIDIA loss state,
a closed PCI guard and an unambiguous enrolled path. An occupied target
waits. Only a verified persistence daemon holding the target alone can
be paused and restarted. The controller records driver identities,
survivor bindings and compute clients before consuming the attempt.
It removes only the lost endpoint functions, isolates the empty port
and requests one checked release. Driver overrides keep newly scanned
functions unbound until validation. A rejected return with proven
rollback can fence the failed position. Inconsistent state stops for
review. A separate validated pair-loss plan can reconstruct a branch.
There is no shared NVIDIA unload fallback for either path.

Review the current boot, incident, attempt result, retained fence and
automatic rearm observations together. Check survivor processes, module
identities, link widths, CUDA transfers and peer copies before reporting
a recovery. A normal eight-GPU boot demonstrates readiness only. A lost
receiver, an inaccessible switch or a global driver failure may still
require hardware service. This trial does not inject DPC, cycle slot
power, write firmware or schedule recovery reboots.

## Physical BAR checks on an RTX 5090 return

Use the rev5 runtime enrollment. Leave the rev4m1-only
`downstream_rebuild` flag unset. Install `downstream.py` alongside
`reversible.py` in the hash-checked controller bundle. The runtime kernel
owns the downstream bridge. Its release clears the local fault latch,
trains the link and rediscovers only the GPU and audio functions in the
existing windows. Removing the bridge would also remove its isolation
control.

Before release the controller checks DPC, physical bus routing and both
memory windows against the current Linux allocations. While both functions
are still staged it verifies that the GPU cannot initiate DMA, reads the
actual BAR0 and BAR1 addresses, checks the 32 GiB BAR1 size in the ReBAR
capability and verifies window coverage. It checks again after NVIDIA
binds, including memory decode. The attempt record contains `staged_bars`
and `bound_bars` under `release_attempt` when those checks run. A mismatch
blocks admission. The controller never programs a live BAR or retries a
failed release.

If the link stays in Detect, no GPU configuration space is available.
Confirm that the port rolled back to isolated and empty, that all other
bindings and client identities survived, and that the remaining cards pass
CUDA and bidirectional peer checks. Keep the existing fence and recovery
budget when an operator checks an already isolated position.

## Recovery after an intentional width change

Re-enroll a changed port only after validating the running GPU and
the new width. In the runtime profile the GPU and port enrollment must
identify the same UUID and agree on a width of 4, 8 or 16. The minimum
comes from the healthy enrollment. A failing link cannot set its own
minimum by negotiating fewer lanes.

A kernel with the width extension exposes a read-only
`lab_gpu_boot_width` on each discovered port. If the enrolled width
differs, the controller issues one write such as `release x8` for that
attempt. The kernel checks the minimum after settling and before
publishing staged devices. The controller also checks the link before
binding. The ordinary `release` operation retains its original discovery
minimum. The firmware width, speed and boot binding are unchanged.

The controller records the boot width, enrolled width, command and, on
a successful return, negotiated width. A missing boot-width attribute
selects the existing plain command. It cannot relax an older kernel's
minimum. A failed command is never retried with another width. Keep
unsupported widths, inconsistent enrollment and ambiguous rollback
closed for review. Deploy the kernel and controller together using the
normal kernel, module and manifest checks.

### Server 147, 28 December 2026

The original rev5 image discovered port 24 at ×16. A subsequent
Gen4 ×8 trial registered GPU 4 at ×8. After a natural Surprise Down,
an operator restored the empty downstream port to ×16 and exercised
the controller's compatibility path once. The other seven bindings
and client identities were unchanged. All seven CUDA round trips
passed. The existing kernel allowed about one second of training.
All 30 Switchtec receiver reads bracketed by enabled port samples
returned zero. No width was negotiated. The port was isolated again.
This tests the compatibility path. The new kernel command was tested
with simulated PCI I/O and compiled against rev5 headers. Hardware
validation of a successful reduced-width return is still required.

## Five-second guarded release

This source change postdates the original rev5 image. Verify the running
build or an active, verified livepatch before relying on the longer wait.
The original rev5 kernel had a fixed wait of about one second. On server
124 the switch configuration specifies a one-second down-port hold-off.
That setting alone does not show whether a particular release started a
new hold-off.

One write of `release` to an eligible, isolated port clears Link Disable
once. The software gate stays closed. After 20 ms the kernel polls for an
active data link, with a five-second deadline from the start of the wait.
On success it allows 100 ms for settling before checking width and
probing the GPU and audio functions. It stops early on a disconnected
bridge, failed config read, renewed Link Disable, latched downstream DPC
or a changed root containment generation. A timeout logs the elapsed
time and final link registers before the existing rollback runs.

The PCI rescan/remove lock is held during the wait. Other topology
changes can be delayed. The generic PCIe waits and the isolation path
are unchanged. No extra release, shared reset, speed change or automatic
retry is added. A longer wait helps only when the endpoint resumes
signalling. It cannot prevent a Surprise Down.

For a hardware check, sample the target's Link Disable and Link Status,
the sibling and the root port during the same interval. Bracket each
Switchtec receiver read with a check that Link Disable is clear. A
zero mask during isolation is ambiguous. Compare boot ID, driver and
device bindings, CUDA transfers, peer copies and controller state before
and after. Preserve unrelated storage holds. The simulated delay and
rollback tests run with `python3 tools/testing/selftests/pci/lab-reversible-test.py`.

## Checks learned on the first rollout

* Check the effective unit files for SISC, Docker, GPU admission and
  `sisc-gpu-fence.service` before changing a boot marker. On server 148
  a legacy oneshot applied `fenced-none` to two healthy, enumerated GPUs
  because its skip conditions only matched rev4. This happened even
  with all eight new kernel controls released. The reviewed rev5 profile
  uses the generator's `skip_port24_gate` option for this legacy service.
  Only select it when the prior eight-GPU policy and explicit targets
  have been verified and there is no independent hold. Never infer
  authority to clear a fence from the number of missing GPUs.
* When a GPU returns after startup, allow the recorder to refresh its
  UUID-to-port inventory before enrollment. Confirm the new boot ID in
  the enrollment, an unused budget and the armed state together.
* Check the dedicated model interface and read-only model mount even
  when SSH works. On server 145 the management bond came up while the
  model NIC was absent. A scan of only the verified empty NIC bus
  restored it. The original MAC and direct model routes were checked
  before starting its guarded reader. This was a separate maintenance
  action and is outside automatic GPU recovery.
* Require a complete service inventory before declaring a host idle.
  Include FoundationDB, SeaweedFS, Redis, OpenSM, routing and native
  workloads alongside containers, GPU handles and interactive users.
  Compare running services to that inventory after startup. On server
  156 the BIOS stopped at a PCI Express PERR/SERR warning before Linux.
  A watchdog expiry alone does not identify the device or boot phase.
  Inspect the console before considering any further power action.

## Surprise Down before journal delivery

On 2026-12-23 server 124 passed eight CUDA transfers and all four peer
pairs. At 00:34:59 UTC port 24 (`c2:00.0`) dropped from ×16 to zero.
The kernel recorded DPC status 0x0001, Xid 79 on `c3:00.0`, then Xid 154
requesting function-level recovery. The first sampler capture already
showed the failed GPU missing and an SDES increment. The recorder had
yet to include the Xid or its separate missing-GPU event in that capture.
The initial selector ignored the incident and did not spend an attempt.

Seven devices remained visible to NVML, including the sibling on
`c4:00.0`. The lost endpoint remained registered. New processes failed
at `cuInit` with CUDA error 101, including with the sibling's UUID as
the only visible device. Treat this state as degraded. A preserved
driver, visible GPUs and an armed timer alone cannot certify CUDA service.

The additional selector accepts a single missing GPU only with a fresh
same-boot transition backed by adjacent samples, a matching port width
drop and fatal SDES increment, the same driver slots, independent loss
and closed admission on the target, and healthy siblings. Normal
registration, freshness, ownership and live rechecks still apply. A replay
of the captured data at its original time selected only `c3:00.0`.
The same data outside the time window was ignored. Never rewrite the
incident clock or clear a consumed attempt to force a replay.

When testing a natural event, verify both new CUDA contexts and any
pre-existing client processes. Record the actual switch or endpoint
action, post-action transfers, peer copies, surviving driver bindings and
rearm result. A replay proves selection only.

## Recorder 1.5 and a late Xid on an individual port

An incident can already contain downstream DPC and a seven-GPU NVML
snapshot while the background journal reader still has the matching
Xid 79 queued. The original event list is frozen before the slow probes
begin. A second capture may be suppressed by the recorder cooldown.

For a local, unmasked hardware DPC with a missing endpoint on its
inventoried downstream port, the recorder now checks the current boot's
kernel journal before publishing the completed incident. It matches
the original DPC message and both timestamps, scans through the existing
five-second evidence cutoff and merges matching late Xids into
`recent_events`. A short capture waits only for the remaining interval.
The early evidence file, original trigger, incident clock, streaming
cursor, cooldown and controller freshness budget are preserved.

An incomplete query, overflow, missing anchor, mismatched identity or
conflicting fault supplies no additional authority. Check
`journal_followup` in the saved incident when diagnosing a missed
selection. Rely on the controller's normal identity, owner, isolation and
freshness checks before any recovery. The recorder does not issue PCI
commands to recover a card.

On 2026-12-28 the Xid for server 148 arrived 49.225 ms after capture.
An offline replay using the retained boot journal and all 11 original
controller check times selected only port 32 on the affected switch.
The policy still rejected expired evidence. The subsequent live
attempt was separately authorized by the operator. It did not replay
the expired incident or demonstrate a new automatic trigger.

### Field checks for the five-second kernel wait

The rev5 kernel source already specifies a 5,000 ms guard. Earlier
images with the same release string can still have the old wait.
Check the running image and notes against the approved build. A
livepatch used on the matching image replaced only
`lab_gpu_isolation_store`. It affects this boot and sets the kernel
livepatch taint. Do not install that module on the basis of the
release string alone.

| Server | GPU | Physical port | Kernel timeout | Enabled reads with no receivers |
|---|---|---|---:|---:|
| 124 | c3:00.0 | 24 | 5,000 ms | 147 of 147 |
| 147 | 88:00.0 | 24 | 5,008 ms | 146 of 146 |
| 148 | 05:00.0 | 32 | 5,004 ms | 146 of 146 |

All three guarded attempts rolled back to isolation. The healthy sibling
on each switch showed all 16 receivers. The seven surviving GPUs per
host retained their NVIDIA bindings and pre-existing CUDA clients and
passed independent CUDA transfers. Server 148 also passed three
bidirectional peer-copy pairs. No host reboot, shared driver reload,
switch reset or link-width change was used.

When deploying a recorder, verify the manifest and generator pins and
check for a boot-specific bind mount on the generator before replacing
any file. Keep the package used by the recovery service distinct from
an upstream trial's private mount namespace. Verify the live process
path, fresh heartbeat, same boot, journal drop count and the next
controller tick. A runtime-only override must be packaged separately
for the next boot.

### Boot persistence on the original rev5 image

The release wait and the recorder evidence window are independent.
The kernel waits up to five seconds for a link during a guarded release.
Recorder 1.5 reconciles late Xids from the same incident before the
controller evaluates it. Neither change provides a slot power cycle.

The three cold-start deployments use the original rev5 boot image
and a pinned livepatch. The boot service and its verifier are in
`rev5-wait5/`. The module was built using the kernel livepatch tools
with `--no-replace` against the exact original tree and configuration.
The module binary is a separate build artifact. The hashes in the
verifier identify that deployment only. New images containing
`LAB_GPU_RELEASE_WAIT_MS 5000` in the built-in driver need no livepatch.

* On the matching image the root-only directory
  `/var/lib/lab-rev5-wait5/` contains the verifier and the verified
  `lab_gpu_wait24.ko`. The service runs at each selected boot before the
  recovery timer. It checks the image, running kernel notes and module,
  refuses competing livepatches, and checks the single patched function
  and completed transition. It never forces a transition.
* Ordering alone does not block the original recovery service if the
  patch fails. Check that `lab-gpu-wait5.service` is active and rerun
  the verifier before declaring the longer wait available. The original
  image by itself still has the shorter wait.
* Servers 147 and 148 pin the recorder in their controller packages.
  Server 124 has separate storage-gated and SISC profiles. A persistent
  `lab-pcie-watch.service` override selects the same verified recorder
  under both profiles. It adds a digest check using `--recorder` and
  keeps the existing pre-start checks. Its storage hold stays in force.
* After a cold start compare all eight UUIDs, PCI addresses and parent
  ports with inventory. Check runtime isolation, negotiated width and
  DPC protection. Run a CUDA round trip on each GPU and peer copies in
  both directions on all four sibling pairs. Check the fresh recorder
  heartbeat, SISC card blocks, registration, recovery timer, unused
  attempt and a successful controller tick. A cold start cannot prove
  automatic recovery from a spontaneous link loss.

## Persist the controller independently of the storage profile

The original rev5 generator selects the boot gate, host config, branch
guard, recorder and workload mounts. A second generator from
`rev5-controller/controller_pin.py` selects a versioned controller for
`lab-gpu-recover.service` only. Its repository copy is inert. A reviewed
root-owned installation replaces the single `PROFILE = None` line with a
Python literal containing these deployment pins.

| Field | Value |
|---|---|
| `host_uuid`, `release`, `marker` | The specific DMI UUID, kernel release and exact existing rev5 command line marker |
| `generator`, `installed` | Absolute original and additional generator paths under `/etc/systemd/system-generators` |
| `commit` | Full controller source commit recorded in the candidate manifest |
| `packages` | Map from each accepted original manifest SHA-256 to its original `deployment` config path, new `package` directory and new manifest `sha256` |

Stage one root-owned directory per approved profile. Use the tested
controller modules and preserve profile-specific files and guard binaries.
Pin the complete directory in `manifest.json`, recording the
`controller_commit`, `release`, `host_uuid`, `config` SHA-256 and `files`
map. Test the generated drop-in and verify both manifests in the same
read-only host-config binding used by the service. The original pre-start
checks run first. The additional check rejects config changes, a stale
selection, unexpected files and mismatched hashes.

On a host with a storage hold, preserve the separate storage-held and
admitted packages. The active profile must still pass its own storage
checks before SISC starts. This generator grants no mount permission.
Keep the original packages as rollback copies. After a daemon reload and
again after a cold boot, compare the service's `ExecStart`, both
verification steps and selected package digest against the release record.
Confirm a successful fresh tick and a current-boot enrollment. To revert
during maintenance, remove only the additional generator and reload the
unit definitions, then verify the original selection and a fresh tick.
