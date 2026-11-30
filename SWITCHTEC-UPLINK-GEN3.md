# Switchtec shared uplink Gen3 ceiling

Kernel: `7.0.0-auto-recovery`. Hardware validation completed on 2026-11-30
on a G292-Z20-00/MZ22-G20-00 host with four Switchtec devices and eight GPUs.

`lab_switchtec_gen3=0000:c1:00.0` selects the Switchtec PCIe upstream
bridge, resolves its direct AMD Root Port from PCI topology, and limits that
parent's Target Link Speed to 8.0 GT/s. This example address is not portable
between hosts: inspect `lspci -D -t` and `lspci -Dvv` first.
The management function (for example `c1:00.1`) is not accepted.

The ceiling applies to the shared CPU-to-switch connection, including traffic
from every GPU or other endpoint beneath it. It can reduce aggregate throughput.
It does not change individual GPU-facing links. Use the independent existing
`lab_gpu_gen3=<downstream-port BDFs>` option for those links, and
`lab_gpu_isolate=<downstream-port BDFs>` for persistent quarantine. These flags
are explicit operator selections; none identifies a defective physical part.

The new option accepts up to 16 full, comma-separated BDFs. Malformed, duplicate
or repeated lists disable that option entirely. It is restricted to the
GIGABYTE G292-Z20-00/MZ22-G20-00 platform and 11f8:4052 upstream bridges directly
below an AMD PCIe Root Port. Unsupported topology or capabilities are logged
and left unchanged. No kernel release-name filter applies.

On the initial boot, the upstream HEADER fixup runs before child enumeration
and driver binding. It sets the parent cap and requests at most one retrain
if the link is active above Gen3. It preserves existing Gen1/Gen2 ceilings.
An inactive/inaccessible link is not repeatedly reset. Later rescans reapply
the ceiling without initiating a retrain from this fixup. The existing PCI
restore, retrain and bandwidth-control hooks enforce the selected parent cap.
This is not a guarantee that arbitrary userspace config writes or firmware
cannot override hardware registers.

`LAB|SWITCHTEC-GEN3` records matching, the resolved Root Port, retrain result,
unsupported targets and unmatched BDFs. The shared cap helper also emits the
existing `LAB|GPU-GEN3` marker against the actual controlled Root Port.
Check both negotiated link speed and the target ceiling after boot/recovery;
accepting a command-line option alone is not proof of success.

Host regression tests compile the actual parser and fixup C with synthetic
configuration access, including invalid input, parent mapping, capability
failures, bounded retraining and runtime no-retrain behavior:

```sh
python3 tools/testing/selftests/pci/lab-uplink-gen3-test.py
```

The full build and controlled hardware validation confirmed Gen3 x16 on the
selected shared uplink, while its two GPU-facing links remained Gen4 x16 under
load. Parent reset retained the cap. Removing, resetting and rescanning the
branch also retained the cap and Switchtec management access. Some BAR0/ROM/VF
assignments moved inside the reserved parent window; exact inside-branch
address identity did not pass and is not claimed. An independent register and
resource review confirmed valid forwarding, no overlaps, preserved BAR sizes,
unchanged 32 GiB GPU BAR1 addresses, and unchanged resources outside the branch.
CUDA, peer and direct GDS transfers passed afterward.

A subsequent boot without the shared-uplink flag restored Gen4 x16 and passed
eight-GPU CUDA, peer and direct GDS tests. These tests establish this hardware
path; they do not guarantee recovery of an electrically absent or defective
connection. Retain the previous kernel and matching modules as rollback.
The separate automatic recovery controller still has its one-attempt limit;
this flag does not introduce additional recovery attempts or automatic reboots.
