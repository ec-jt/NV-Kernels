# 7.0.0-auto-recovery

Kernel `7.0.0-auto-recovery`, source branch `auto-recovery`.
Package version `7.0.0-1+auto.recovery`.
Release tag `auto-recovery-7.0.0`.

This release includes the existing GPU ReBAR allocation/empty-port fixes,
individual GPU-link Gen3 policy, and boot-selected GPU-port isolation, plus a
new opt-in ceiling for the shared CPU-to-Switchtec link. It retains the NVMe
Gen3 initramfs helper without a kernel-name filter, BTF, IOMMUFD, built-in AST,
and the in-tree NVMe/Mellanox drivers.

| Option | BDF selects | Effect |
| --- | --- | --- |
| `lab_gpu_gen3=` | Switchtec GPU-facing downstream port | Caps that individual GPU link at Gen3 |
| `lab_switchtec_gen3=` | Switchtec upstream bridge | Caps its direct AMD Root Port and shared uplink at Gen3 |
| `lab_gpu_isolate=` | Switchtec GPU-facing downstream port | Disables and excludes children on that explicitly selected connection |

All accept full BDF lists on the documented lab platform. They are separate
options and are not enabled merely by installing this kernel. Existing lower
speed ceilings and host-specific selections are preserved. An uplink cap can
reduce aggregate bandwidth even while GPU-facing links remain Gen4. Verify
actual topology and negotiated speed; do not substitute a management-function
BDF for an upstream bridge.

The separate userspace controller supports one automatic attempt per explicit
validated enrollment. It does not rearm itself after an attempt or a reboot.
Corrected errors and narrow links do not trigger a reset. Fresh, attributable
GPU-loss/DPC evidence can trigger a host-wide managed GPU workload pause and
NVIDIA/UVM reload, with PCI recovery confined to the identified GPU branch.
After isolating the explicitly reported source connection, only validated
survivor-bound workloads are restarted. Unknown bindings remain held, and a
post-drain recovery failure leaves the host held. There is no automatic reboot.

Installing the kernel does not enroll a server. Enrollment requires an explicit
host/GPU identity configuration, current watcher evidence, valid BAR forwarding,
and supported workload/topology checks. Native GPU jobs, running CPU/storage
containers and existing module-admission blocks require separate handling.
The rollout report must distinguish kernel-updated hosts from controller-armed
hosts. See [controller details](tools/gpu-auto-recovery/README.md).

Runtime quarantine is guarded across a reboot, but does not silently add a
persistent boot flag. An operator must validate the survivor configuration and
select `lab_gpu_isolate` when persistent boot isolation is intended. Existing
quarantines must remain protective when booting an older fallback kernel.

This release also backports the upstream PF and VF Resizable BAR restore guards
([PF fix](https://github.com/torvalds/linux/commit/ee7471fe968d210939be9046089a924cd23c8c3b),
[VF fix](https://github.com/torvalds/linux/commit/f34f1712229d71ce4286440fef12526fd4590b37)).
An unreachable device can return all ones from configuration reads. Restore now
stops before interpreting those values as BAR indexes or sizes. This prevents
the observed VF-array overrun; it does not make an unreachable device responsive.
UBSAN diagnostics are included in kernel-fault reports and validation gates.

Boot diagnostics separately record `LAB|SWITCHTEC-GEN3` and `LAB|GPU-ISOLATE`
selection, matching and failure messages, alongside GPU/PCIe/storage faults.
A logged port identifies a connection to investigate; it does not prove the
GPU, riser, connector or switch hardware is the defective component.

## Build inputs and installation

The build configuration is `configs/config-7.0.0-auto-recovery`.
Exact image/package hashes, build inputs and completed hardware evidence belong
in the release provenance and `SHA256SUMS` assets. Matching external modules
use NVIDIA open modules `615.78.08` at commit
`eb91be6804e45be056a120390639f27cab592069` and NVIDIA filesystem modules `2.31.5`
at commit `6a65099b667e1838109952a87dcc6c9414ebf81f`; NVIDIA peer-memory is excluded.
The build also supplies matching KNEM and MFT modules used by the lab.

Retain the installed working kernel, modules and initramfs. Install the new
image and headers, install external modules built for this exact release,
regenerate only the new initramfs, verify the GRUB entry and use a one-time boot
before making it the default. Preserve current root/network/storage options
and per-host Gen3/isolation flags. The libc development package is a separate
build artifact; it is not needed just to boot the new kernel.

Private workload definitions and host archives stay on their hosts and are not
release assets. Kernel, module and controller validation results must be reviewed
before publication or fleet activation.

## Validation

The full kernel/module/package build, headers ELF compatibility checks and an
external-module compile against the packaged headers passed. The only kernel
configuration change from `7.0.0-hotplug-gpu` is `CONFIG_LOCALVERSION`.

On 2026-11-30, a four-Switchtec/eight-GPU G292 host passed:

- Seven-GPU boot with one explicitly isolated connection and one shared uplink
  capped at Gen3 x16, followed by CUDA, peer and direct GDS transfers.
- Isolated-port rescan and reset refusal, parent reset retaining isolation,
  and shared-uplink parent reset retaining Gen3, without UBSAN/kernel faults.
- Shared-branch removal/reset/rescan, then independent hardware-register,
  allocation-capacity, forwarding and non-overlap checks and repeated transfers.
- Plain boot with all eight GPUs, Gen4 x16 shared uplink, eight loaded CUDA and
  direct GDS tests, and four peer pairs. The existing individual GPU Gen3
  selection and working fallback kernel were preserved.

The strict remove/rescan address-identity check failed because BAR0/ROM/VF
allocations moved inside the reserved branch window. That failed evidence is
retained. The independent review confirmed unchanged resources outside the
branch, unchanged management BAR0 and 32 GiB GPU BAR1 addresses, and valid
hardware forwarding. Byte-for-byte address preservation inside a rebuilt
branch is not promised.

Regression checks passed for the actual uplink parser and parent mapping,
individual Gen3 policy, isolation, PF/VF ReBAR restore guards, allocation,
console preservation, boot reporting and PCIe attribution. The controller has
43 passing policy, binding, resource and durable-budget tests.

The idle-host controller canary used a synthetic attributable incident to
exercise a real GPU-branch removal/reset/rescan, source-port isolation, seven
survivor CUDA transfers and three peer pairs. Service admission passed; a
second tick did nothing. Explicit test restoration returned all eight GPUs,
passed eight CUDA transfers and four peer pairs, and preserved every container
definition captured immediately before the controller test. No running jobs
were present, so this does not constitute a loaded-application restart test.
The consumed attempt survived restoration; ordinary `prepare` and `arm` both
refused to replenish it. An explicit operator enrollment after successful
test restoration establishes a separate production attempt.
