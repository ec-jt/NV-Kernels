# Switchtec flight recorder

This optional Linux service records temperatures and link evidence across boots. It can run alongside the existing PCI polling, firmware logging and GPU recovery services. It does not add a recovery action, disable PCIe reporting, send Switchtec commands or clear counters.

## Inputs

* `/var/lib/node_exporter/textfile_collector/switchtec.prom` supplied by the local Switchtec exporter. Each atomic update is identified by file modification time. The parser keeps die temperatures, read success, port mapping, negotiated speed and width, LTSSM state, event counts and stack counters including the port mask. These are sampled observations, so a brief excursion between exports can go unseen.
* `/var/lib/switchtec-exporter/switchtecN.last` file modification times give the age of the firmware log collector's last update. They do not date the last switch event.
* Linux journal with kernel and Switchtec firmware entries. The recorder follows live events from service start. Earlier boot entries remain in the host journal.
* A private tracefs instance named `lab_switchtec_flight` receives `pci:pcie_link_event` and `ras:aer_event` using the monotonic clock. The kernel only emits events it observes. A missing tracepoint, pre-existing instance or restricted tracefs is reported in the service journal and sets `trace=false`. Temperature logging remains available.
* On an AER trace from a mapped 11f8:4052 PCI bridge, the recorder tries one read-only configuration snapshot of uncorrectable status, mask, severity, first-error pointer, correctable status and mask. This is limited to one attempt per two seconds across the host. The registers may already have been cleared by the kernel or the device may be inaccessible. Use the first-error pointer only with valid uncorrectable status. A DPC fatal message alone does not identify its original cause.

## Deployment and verification

Use a host with the specified exporter paths and Python 3.10 or later. Check for existing files and local modifications before installing. Run the tests from this directory with `python3 -B -m unittest -v test_flight`.

```sh
install -m 0644 flight.py /usr/local/libexec/lab-switchtec-flight.py
install -m 0644 lab-switchtec-flight.service /etc/systemd/system/lab-switchtec-flight.service
systemd-analyze verify /etc/systemd/system/lab-switchtec-flight.service
systemctl daemon-reload
systemctl enable --now lab-switchtec-flight.service
systemctl status lab-switchtec-flight.service
cat /var/lib/lab-switchtec-flight/health.json
```

The recorder directory is private to root. Verify that the boot ID matches, the health timestamp is recent, the trace flag is true, export age is below 90 seconds, and each expected management BDF has a valid sensor. An unreadable or missing temperature remains null. A stale export flag invalidates the snapshot even if it retains a previous number. The firmware collector has a separate 155-second freshness check. A missing switch may disappear entirely from the exporter, so compare the list against the expected inventory.

## Evidence and rollback

* `flight.jsonl` stores Unix UTC seconds, monotonic time and boot ID. The active log and five previous segments are each limited to approximately 16 MiB. Recording stops if less than 2 GiB is free.
* `dpc-00.json` through `dpc-11.json` rotate across boots. Each contains the trigger, last parsed export with timestamp, and up to 100 preceding records including the trigger. DPC messages within three seconds share the same capture. Consult the main log for subsequent events. Check for stale data and gaps even when the service is active.
* Stop and disable only `lab-switchtec-flight.service` to roll back the collector. Normal shutdown releases its private tracing instance. Keep the evidence and the original exporter and recovery services intact.
* Per-lane analog measurements and switch status once the PCIe management path is cut off require separate hardware access. A private kernel trace cannot provide those signals.
