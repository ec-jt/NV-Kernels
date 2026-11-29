# Hotplug GPU kernel 7.0.0

Release name: `7.0.0-hotplug-gpu`. Debian package version:
`7.0.0-1+hotplug.gpu`. Based on the experimental Switchtec hotplug branch at
`a75690917801d5a6250517933c3d647ff01ac202`.

Validated on an eight-RTX-5090 canary and an allocation-limited RTX-5070-Ti
node. This is an experimental release for the documented lab hardware.

## Hardware results

- The eight-GPU canary passed boot, BAR forwarding, CUDA, all four paired
  peer-copy tests and direct GDS on every GPU. Its selected Gen3 x16 link
  survived drained remove/reprobe and reset/reprobe. One corrected receiver
  error occurred on a different, uncapped Gen4 link; a further 200-second
  load and peer test had no recurrence. This warning remains in the audit.
- The allocation node recovered GPU `0000:43:00.0` and Switchtec management
  function `0000:41:00.1`. It now has six usable GPUs and four usable switch
  management interfaces. All six CUDA/GDS tests, both available peer pairs
  and at least 190 seconds of observation passed without AER counter growth.
- Two pre-existing absent GPU links (`04` and `44`) and pre-existing x8
  widths on GPUs `43` and `88` remain hardware/topology limitations. The
  allocation fix does not claim to repair them.

## Changes

- `lab_gpu_gen3=` selects up to 16 GPU-facing Switchtec downstream ports.
  Their Gen3 target is maintained through the covered PCI restore, retrain
  and hotplug paths. The policy is opt-in and restricted to the documented
  GIGABYTE lab platform. It does not launch automatic GPU-reset loops.
- Empty, unassigned lab non-prefetchable bridge windows reserve their
  24 MiB growth space optionally. Populated branches and assigned firmware
  windows retain their existing rules. This allows final allocation retries
  to discard empty-port growth when required GPU and management BARs fit.
- The supplied NVMe initramfs helper accepts **any kernel release name**.
  `lab_nvme_gen3=1` remains required; omitted, zero or invalid values perform
  no hardware operations. Existing platform, unbound-controller and
  dedicated-parent checks remain in place.
- `lab-boot-report.py` captures allocation, GPU, PCIe, kernel and storage
  events as JSON and text, separating historical logs from current PCI
  state. Optional systemd units capture a report three minutes after boot.

## Flags and reports

Use the downstream **port** BDF, not the GPU endpoint or NVIDIA index:

```text
lab_gpu_gen3=0000:87:01.0
lab_nvme_gen3=1
```

On the tested canary, port `0000:87:01.0` feeds GPU `0000:89:00.0`.
Verify the topology on each host before selecting a port. Do not copy this
address across hosts without checking. Software hotplug has its independent
existing `lab_switchtec_hotplug=` opt-in and bound-GPU teardown guards.

The NVMe helper belongs at
`/etc/initramfs-tools/scripts/init-top/00-lab-nvme-gen3`; install its hook at
`/etc/initramfs-tools/hooks/lab-nvme-gen3`. Both must be executable. Include
them when generating the **new** kernel's initramfs, preserving the working
fallback initramfs. The kernel's unknown-parameter message for
`lab_nvme_gen3` is expected: initramfs consumes it. Confirm `LAB_NVME_GEN3`
helper events and actual link speeds.

```sh
sudo /usr/local/sbin/lab-boot-report --expected-gpus 8 --expected-switches 4
sudo /usr/local/sbin/lab-boot-report --boot=-1 --json
```

Install the report script as `/usr/local/sbin/lab-boot-report`. Its optional
service/timer write private reports under `/var/lib/lab-boot-report` and do
no remediation. Configure expected counts per host; the generic service
leaves them unset. Management-function count and usable management BARs are
reported separately. AER reporting/containment ports do not establish a
fault's physical cause.

## Build and deployment boundaries

The full image, modules and Debian packages built on Ubuntu 22.04 with
GCC 12.3. The packaged headers compiled an external module, and their host
ELF tools require no GLIBC newer than 2.35. Use the supplied actual
`config-7.0.0-hotplug-gpu`; retain BTF, IOMMUFD and built-in AST.

Keep the previous image/modules/initramfs and a working boot entry. Install
the new image and headers side by side, prepare matching external modules,
verify the new initramfs and perform a one-time test boot before changing
the default. `linux-libc-dev` is an optional build artifact, not required to
boot the new kernel; it was not installed on the test nodes.

The tests use existing NVIDIA 615.78.08 userspace and matching open modules
from `ec-jt/open-gpu-kernel-modules` commit
`eb91be6804e45be056a120390639f27cab592069`, with nvidia-fs 2.31.5 from
`NVIDIA/gds-nvidia-fs` commit `6a65099b667e1838109952a87dcc6c9414ebf81f`.
Rebuild external modules for the target kernel. NVFS must use the matching
NVIDIA `Module.symvers`, not symbols from an older running kernel. The
validated network and NVMe drivers are in-tree; existing unrelated legacy
OFED DKMS packages were not substituted for them. Display modules remained
blacklisted on the compute-only test nodes.

The canary used CUDA 13.4; the allocation node retained CUDA 13.1 and used
a private copy of the same GDS probe. Secure Boot was disabled on both test
nodes. No NVIDIA userspace installation was performed during these tests.

The kernel packages do not install or change NVIDIA userspace. Direct GDS
validation uses the explicit GeForce prototype and does not establish
transparent GDS support for arbitrary applications.

See [SWITCHTEC-GEN3-RECOVERY.md](SWITCHTEC-GEN3-RECOVERY.md) for implementation
scope, test details and retained warnings. GPU power loss, missing devices
and marginal physical links can still require hardware work. Privileged
PCI writes or vendor reset paths outside the covered hooks can override a
link target; verify negotiated speed and width after recovery.
