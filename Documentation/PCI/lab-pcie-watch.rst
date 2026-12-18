PCIe fault identification recorder
=================================

``tools/testing/selftests/pci/lab-pcie-watch.py`` is a userspace evidence
recorder. It works with the running kernel and requires no reboot. It never
resets a GPU, retrains a link, clears a counter, binds a driver, changes a
kernel parameter, or launches a workload. Keep the existing boot reports
and two-second fleet PCI/journal recorders running.

Read the current map and recorder status with::

  sudo python3 /usr/local/libexec/lab-pcie-watch.py --report
  systemctl status lab-pcie-watch.service

Evidence is private to root in ``/var/lib/lab-pcie-watch``. The mapping records
GPU UUID, current PCI address, all ancestor bridges, Switchtec management
address, physical port/stack, and observed lane layout. A management function
and a downstream bridge are different PCI functions. ``switchtecN`` and PCI
addresses are enumeration identities, not permanent chassis labels. Reports
include host UUID and boot ID; do not correlate addresses across boots without
checking the new inventory. Mapping entries survive a device disappearing in
the same boot. One previous-boot inventory is retained for comparison.

Capture and interpretation
--------------------------

The recorder follows the kernel journal and timestamps AER, DPC, Xid and
hotplug events. It samples PCI configuration, links and AER counters every
15 seconds, and NVML UUID/recovery/temperature/power/utilization every minute.
On a trigger it saves the recent samples and first event sequence before
performing slower diagnostics. The bundle then adds detailed PCI status
(including lane-error registers where exposed), Switchtec status, NVML and
local BMC chassis status/SEL. Later measurements carry separate timestamps;
they are not instantaneous measurements at the original fault.

The first reporter and the containment boundary are shown separately in the
event sequence. GPUs sharing a failed root or bridge are listed as potentially
affected; this does not imply that each GPU failed independently. A receiver
error identifies the detecting receiver/path, not which transmitter, connector
or cable is defective. Xid 79 establishes loss of GPU access, not a failed GPU
diagnosis. BMC evidence does not cover unmonitored external GPU supplies.

Normal idle Gen1/Gen4 speed changes do not trigger incidents. Width changes,
device loss, bridge bus-number changes and error-counter growth do. Counter
decreases are recorded as new observation epochs, never huge positive deltas.
This recorder does not automatically cap links at Gen3 or recover devices.

Full ordinary captures are limited to one per ten minutes, severe captures
to one per minute and repeated identical trigger sets to one per ten minutes.
All matching events continue into the bounded event log between captures.
A full 4096-entry queue pauses the journal reader until space is available.
Each batch is bounded to keep sampling responsive during replay. While
queued entries remain, ``status.json`` reports ``catching_up`` and automatic
rearming waits for current telemetry. Invalid JSON increments ``journal_queue_drops``.
Journal retention still limits how far the reader can resume after a pause.
Collection can pause sampling while slower incident diagnostics run; existing
independent fleet recorders provide additional timing evidence. NVML errors
are reported as unknown inventory rather than healthy hardware. No recorded
faults is not proof of stability, particularly on idle hardware.

There are four 8 MiB sample-log segments and four 8 MiB event-log segments.
Incident retention is capped at 64 files and approximately 64 MiB; the newest
bundle is retained. Retention is size-based, not a guaranteed number of days.
The recorder stops when less than 1 GiB is free. A heartbeat older than two
minutes or from another boot is displayed as stale/unknown. The systemd unit
limits memory, CPU, task count, per-file size and restart attempts. It has no
remote upload, notification channel or central alert delivery.

Physical labels and component isolation
---------------------------------------

``labels.example.json`` contains the observed connections with empty physical
asset labels. Copy it to ``/etc/lab-pcie-watch-labels.json`` and fill in riser,
cable and connector labels after physical inspection. Include the inspection
date and revalidate labels after moving hardware. Restart only
``lab-pcie-watch.service`` to reload the file. Operator-supplied labels are
included with incident evidence; they are not automatically verified identities.
The host UUID must match. Keep a dated record of any swap and the old/new GPU
UUID and port/asset labels.

For a controlled maintenance comparison, move one variable at a time and
repeat the same representative workload and link policy:

* If the fault follows a GPU UUID onto a known-good connection, investigate the
  GPU, its local connector and its power supply.
* If it follows a labelled riser/cable across GPUs and ports, investigate that
  assembly and its connectors.
* If it stays at the same physical switch port after the GPU and connection
  assembly are replaced, investigate that port, its board connector and board.
* Simultaneous losses across independent ports warrant checking shared
  upstream links, switch reset/power and external supplies.

These comparisons narrow suspects rather than proving a component defective.
A targeted Gen3 trial may distinguish a speed-sensitive path but does not
identify the part. Equal workload, duration, temperature and power conditions
matter. Active eye/margin/loopback tests belong in controlled maintenance with
vendor guidance. In particular, switchtec-user v4.5 ``diag ltssm-log`` freezes
the Gen4 log internally, and early error returns can skip unfreezing it; this
recorder deliberately uses ordinary ``status --verbose`` without ``--reset``.

Validation and removal
----------------------

Run the attribution/epoch tests with::

  python3 tools/testing/selftests/pci/lab-pcie-watch-test.py

A one-shot ``--capture --directory /var/lib/lab-pcie-watch-test`` exercises
evidence packaging without injecting hardware faults. Test service operation
and mappings on a canary before fleet installation. A manual capture is marked
as such and does not prove that real hardware fault handling has been exercised.

To stop future collection without touching workloads::

  sudo systemctl disable --now lab-pcie-watch.service

Preserve the evidence directory for analysis. Removing this service has no
effect on the earlier boot-report or switchtec-fleet-recorder services.

On-demand physical repair report
-------------------------------

Run ``sudo lab-pcie-report`` for the repair queue, or add ``--json`` for
structured output. This companion reads the existing recorder files only;
it adds no background sampling or hardware queries. It shows the connection
to inspect, the first cleaning/reseating action, the ordered substitution
tests, evidence timestamps and the distinction between location confidence
and a component diagnosis. NIC paths and unlocalized driver events are kept
separate. Root forwarded totals are not treated as evidence of a bad uplink.
Nearby DPC and sibling Xid 79 events are associated with the preceding link
fault where the recorded topology supports that association. Xid 154 is a
requested recovery action, not another defective component or proof a reset
executed.

Historical evidence can be imported in ``history-imported.json`` with host
UUID, boot ID, provenance and timestamped events. Another host or boot is
excluded from current-address attribution. If multiple GPU UUIDs have used
the same recorded address/port, the report withholds component attribution
until incident-time inventory or controlled comparison evidence resolves
the ambiguity. This is particularly important after hardware swaps.

Record controlled substitutions in ``/var/lib/lab-pcie-watch/repair-results.json``.
For example, the following is an incomplete template, not a completed test::

  {
    "tests": [{
      "path_key": "gpu:GPU-REPLACE-WITH-UUID",
      "component": "riser",
      "asset_label": "REPLACE-WITH-PHYSICAL-LABEL",
      "outcome": "fault_followed_component",
      "single_variable": false,
      "known_good_control": false,
      "comparable_workload": false,
      "comparable_link_policy": false,
      "before_evidence": null,
      "after_evidence": null,
      "operator": null,
      "recorded_at_utc": null
    }]
  }

Supported component values are ``gpu``, ``riser``, ``switchtec`` and
``motherboard_slot``. A replacement is supported only when the required
control fields are true and both evidence references, asset label, operator
and timestamp are supplied. The report explicitly identifies this as an
operator-recorded comparison, not an independently verified electronics
diagnosis. Cleaning plus a power cycle alone does not establish that dirty
contacts caused the fault. Keep the before/after inventories and test load.

Validate the attribution rules with::

  python3 tools/testing/selftests/pci/lab-pcie-report-test.py
