// SPDX-License-Identifier: GPL-2.0
/*
 * Guarded release of individual GPU ports at boot or after rediscovery. No autonomous
 * link retries, bridge resizing, slot power operations or driver unbinds.
 */
#include <linux/capability.h>
#include <linux/delay.h>
#include <linux/device/driver.h>
#include <linux/hex.h>
#include <linux/init.h>
#include <linux/ktime.h>
#include <linux/export.h>
#include <linux/pci.h>
#include <linux/pm_runtime.h>
#include "pci.h"
#include "lab-gpu-reversible.h"

#if defined(CONFIG_X86_64) && defined(CONFIG_SYSFS)

static char lab_port[13] __ro_after_init;
static bool lab_seen __ro_after_init;

/* Pin the boot topology. Never retain a pointer to a removed bridge. */
static char lab_up[13] __ro_after_init;
static char lab_root[13] __ro_after_init;

/* A record belongs to the boot topology, never to a recycled pci_dev.
 * Keep this separate from the legacy, initially disabled slot selector.
 */
struct lab_binding {
	char port[13], up[13], root[13];
	u16 device;
	u8 width;
};

static struct lab_binding lab_bindings[8];
static unsigned int lab_count;
static DEFINE_MUTEX(lab_discovery_lock);
static void lab_create_control(struct pci_dev *port);

static const struct lab_binding *lab_binding_for(struct pci_dev *port)
{
	struct pci_dev *up, *root;
	unsigned int i, n = smp_load_acquire(&lab_count);

	if (!n || !port || port->vendor != 0x11f8 || port->device != 0x4052 ||
	    pci_pcie_type(port) != PCI_EXP_TYPE_DOWNSTREAM)
		return NULL;
	up = pci_upstream_bridge(port);
	root = up ? pci_upstream_bridge(up) : NULL;
	if (!root || up->vendor != 0x11f8 || up->device != 0x4052 ||
	    pci_pcie_type(up) != PCI_EXP_TYPE_UPSTREAM ||
	    root->vendor != PCI_VENDOR_ID_AMD || !pci_is_root_bus(root->bus) ||
	    pci_pcie_type(root) != PCI_EXP_TYPE_ROOT_PORT)
		return NULL;
	for (i = 0; i < n; i++) {
		const struct lab_binding *s = lab_bindings + i;

		if (!strcmp(s->port, pci_name(port)) &&
		    !strcmp(s->up, pci_name(up)) && !strcmp(s->root, pci_name(root)))
			return s;
	}
	return NULL;
}

static bool lab_valid_bdf(const char *s)
{
	int i;

	if (!s || strlen(s) != 12 || s[4] != ':' || s[7] != ':' ||
	    s[10] != '.' || s[8] > '1' || s[11] > '7')
		return false;
	for (i = 0; i < 12; i++)
		if (i != 4 && i != 7 && i != 10 && hex_to_bin(s[i]) < 0)
			return false;
	return true;
}

static int __init lab_gpu_reversible_setup(char *str)
{
	if (!lab_seen && lab_valid_bdf(str)) {
		strscpy(lab_port, str, sizeof(lab_port));
	} else {
		lab_port[0] = '\0';
		pr_warn("LAB|GPU-REV invalid or repeated selector, override off\n");
	}
	lab_seen = true;
	return 1;
}
__setup("lab_gpu_reversible=", lab_gpu_reversible_setup);

/* The existing early isolation quirk enforces the platform and slot gates. */
static bool lab_path(struct pci_dev *port)
{
	struct pci_dev *up, *root;

	if (lab_binding_for(port))
		return true;
	if (!lab_port[0] || !port || strcasecmp(pci_name(port), lab_port) ||
	    port->vendor != 0x11f8 || port->device != 0x4052 ||
	    pci_pcie_type(port) != PCI_EXP_TYPE_DOWNSTREAM)
		return false;
	up = pci_upstream_bridge(port);
	if (!up || up->vendor != 0x11f8 || up->device != 0x4052 ||
	    pci_pcie_type(up) != PCI_EXP_TYPE_UPSTREAM)
		return false;
	root = pci_upstream_bridge(up);
	if (system_state >= SYSTEM_RUNNING &&
	    (!root || !lab_root[0] || strcmp(lab_up, pci_name(up)) ||
	     strcmp(lab_root, pci_name(root))))
		return false;
	return root && root->vendor == PCI_VENDOR_ID_AMD &&
	       pci_pcie_type(root) == PCI_EXP_TYPE_ROOT_PORT &&
	       pci_is_root_bus(root->bus) &&
	       !pci_find_host_bridge(port->bus)->preserve_config;
}

/* The core allocates zeroed pci_dev objects. A reprobe of the same
 * bridge must not clear its latch. A root event invalidates both siblings
 * without traversing a mutable device list in interrupt context.
 */
void pci_lab_gpu_arm(struct pci_dev *port, struct pci_dev *root)
{
	if (smp_load_acquire(&port->lab_gpu_guard))
		return;
	port->lab_parent_epoch = atomic_read_acquire(&root->lab_root_epoch);
	smp_store_release(&port->lab_gpu_guard, true);
	if (lab_binding_for(port))
		lab_create_control(port);
}

static bool lab_fault_port(struct pci_dev *port)
{
#ifdef CONFIG_PCIE_DPC
	return port && smp_load_acquire(&port->lab_gpu_guard) && port->dpc_cap;
#else
	return false;
#endif
}

static bool lab_branch_closed(struct pci_dev *port)
{
	struct pci_dev *up = pci_upstream_bridge(port);
	struct pci_dev *root = up ? pci_upstream_bridge(up) : NULL;

	return !root || atomic_read_acquire(&root->lab_root_epoch) !=
		       port->lab_parent_epoch;
}

void pci_lab_gpu_rxerr(struct pci_dev *port)
{
	if (!lab_fault_port(port))
		return;

	atomic64_set(&port->lab_pause_until, ktime_get_ns() + 250 * NSEC_PER_MSEC);
	dev_info_ratelimited(&port->dev, "LAB|GPU-REV RxErr admission pause 250ms\n");
}

void pci_lab_gpu_dpc(struct pci_dev *port)
{
	if (lab_fault_port(port))
		atomic_set_release(&port->lab_dpc_closed, 1);
	else if (port && pci_pcie_type(port) == PCI_EXP_TYPE_ROOT_PORT)
		atomic_inc_return(&port->lab_root_epoch);
}

struct lab_gpu_profile {
	unsigned int gpu, audio;
	resource_size_t bar0, bar1;
};

static const struct lab_gpu_profile *lab_gpu_lookup(unsigned int device)
{
	static const struct lab_gpu_profile profiles[] = {
		{ 0x2b85, 0x22e8, SZ_64M, SZ_32G }, /* RTX 5090 */
		{ 0x2c05, 0x22e9, SZ_64M, SZ_16G }, /* RTX 5070 Ti */
		{ 0x2684, 0x22ba, SZ_16M, SZ_32G }, /* RTX 4090 */
	};
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(profiles); i++)
		if (profiles[i].gpu == device)
			return &profiles[i];
	return NULL;
}

/* The PCI core has scanned both functions before binding the port driver.
 * Never claim a hotplug-managed slot, an empty spare, or an unknown pair.
 * Rediscovery after a branch reset may reuse a pinned path, not add one.
 */
bool pci_lab_gpu_discover(struct pci_dev *port, struct pci_dev *root)
{
	const struct lab_gpu_profile *profile;
	struct pci_dev *gpu, *audio;
	struct lab_binding *s;
	u16 sta;
	unsigned int width;
	bool ok = false;

	if (lab_seen || !port->subordinate || port->is_hotplug_bridge ||
	    port->is_pciehp || !pci_is_root_bus(root->bus) ||
	    pci_find_host_bridge(port->bus)->preserve_config ||
	    PCI_SLOT(port->devfn) > 1 || PCI_FUNC(port->devfn))
		return false;
	mutex_lock(&lab_discovery_lock);
	if (lab_binding_for(port)) {
		ok = true;
		goto out;
	}
	if (system_state >= SYSTEM_RUNNING || lab_count == ARRAY_SIZE(lab_bindings) ||
	    pcie_capability_read_word(port, PCI_EXP_LNKSTA, &sta) ||
	    !(sta & PCI_EXP_LNKSTA_DLLLA) || (sta & PCI_EXP_LNKSTA_LT))
		goto out;
	width = FIELD_GET(PCI_EXP_LNKSTA_NLW, sta);
	if (width != 16 && width != 8 && width != 4)
		goto out;
	gpu = pci_get_slot(port->subordinate, 0);
	audio = pci_get_slot(port->subordinate, 1);
	profile = gpu ? lab_gpu_lookup(gpu->device) : NULL;
	if (profile && audio && gpu->vendor == PCI_VENDOR_ID_NVIDIA &&
	    list_is_first(&gpu->bus_list, &port->subordinate->devices) &&
	    list_is_last(&audio->bus_list, &port->subordinate->devices) &&
	    gpu->bus_list.next == &audio->bus_list &&
	    gpu->class >> 16 == 0x03 && audio->vendor == PCI_VENDOR_ID_NVIDIA &&
	    audio->device == profile->audio &&
	    audio->class >> 8 == PCI_CLASS_MULTIMEDIA_HD_AUDIO) {
		s = lab_bindings + lab_count;
		strscpy(s->port, pci_name(port), sizeof(s->port));
		strscpy(s->up, pci_name(pci_upstream_bridge(port)), sizeof(s->up));
		strscpy(s->root, pci_name(root), sizeof(s->root));
		s->device = gpu->device;
		s->width = width;
		smp_store_release(&lab_count, lab_count + 1);
		ok = true;
	}
	pci_dev_put(audio);
	pci_dev_put(gpu);
out:
	mutex_unlock(&lab_discovery_lock);
	return ok;
}

/* -1 unrelated, 0 open, 1 transient RxErr, 2 contained until replacement. */
int pci_lab_gpu_fault_state(struct pci_dev *gpu)
{
	struct pci_dev *port;
	s64 until;

	if (!gpu || gpu->vendor != PCI_VENDOR_ID_NVIDIA || gpu->devfn ||
	    !lab_gpu_lookup(gpu->device))
		return -1;
	port = pci_upstream_bridge(gpu);
	if (!lab_fault_port(port))
		return -1;

	until = atomic64_read(&port->lab_pause_until);
	if (atomic_read_acquire(&port->lab_dpc_closed) || lab_branch_closed(port))
		return 2;
	return until && ktime_get_ns() < until;
}
EXPORT_SYMBOL_GPL(pci_lab_gpu_fault_state);

static bool lab_target(struct pci_dev *port)
{
	return lab_path(port) && !port->is_hotplug_bridge && !port->is_pciehp;
}

bool pci_lab_gpu_reversible(struct pci_dev *port)
{
	return port && port->lab_gpu_isolate && lab_target(port);
}

/*
 * The switch may re-advertise HPC after a reset. Keep software ownership
 * only on the original isolated slot, without slot power control. Run
 * before the separate explicit hotplug allowlist, which takes precedence.
 */
void pci_lab_gpu_reprobe(struct pci_dev *port)
{
	u32 slot;

	if (system_state < SYSTEM_RUNNING || !port->lab_gpu_isolate ||
	    !lab_path(port) || !port->is_hotplug_bridge ||
	    pcie_capability_read_dword(port, PCI_EXP_SLTCAP, &slot) ||
	    !(slot & PCI_EXP_SLTCAP_HPC) || (slot & PCI_EXP_SLTCAP_PCP))
		return;
	port->is_hotplug_bridge = 0;
	port->is_pciehp = 0;
	pci_info(port, "LAB|GPU-REV retained isolated slot ownership after reset\n");
}

bool pci_lab_gpu_reserve(struct pci_bus *bus)
{
	/* Use the same optional allocation request on a rebuilt branch. */
	return lab_port[0] && pci_lab_gpu_reversible(bus->self) &&
	       list_empty(&bus->devices);
}

/* Only the recreated switch upstream, never the live root window. */
bool pci_lab_gpu_pair(struct pci_bus *bus)
{
	struct pci_dev *dev;

	if (system_state < SYSTEM_RUNNING || !lab_up[0] || !bus->self ||
	    strcmp(pci_name(bus->self), lab_up))
		return false;
	for_each_pci_bridge(dev, bus)
		if (dev->subordinate && pci_lab_gpu_reserve(dev->subordinate))
			return true;
	return false;
}

static bool lab_range_ok(struct resource *r, unsigned long flags,
			 resource_size_t size, resource_size_t align)
{
	return r->parent && !r->child && (r->flags & flags) == flags &&
	       !(r->flags & (IORESOURCE_UNSET | IORESOURCE_DISABLED)) &&
	       r->start && r->end >= r->start && resource_size(r) >= size &&
	       IS_ALIGNED(r->start, align);
}

static bool lab_windows_ready(struct pci_dev *port)
{
	const struct lab_binding *binding = lab_binding_for(port);
	const struct lab_gpu_profile *profile = binding ? lab_gpu_lookup(binding->device) : NULL;
	resource_size_t bar0 = profile ? profile->bar0 : SZ_64M;
	resource_size_t bar1 = profile ? profile->bar1 : SZ_32G;
	struct resource *io = &port->resource[PCI_BRIDGE_IO_WINDOW];
	struct resource *np = &port->resource[PCI_BRIDGE_MEM_WINDOW];
	struct resource *pref = &port->resource[PCI_BRIDGE_PREF_MEM_WINDOW];
	unsigned long flags = IORESOURCE_MEM | IORESOURCE_PREFETCH | IORESOURCE_MEM_64;
	struct pci_dev *bridge;
	u16 cmd;

	if (!lab_range_ok(io, IORESOURCE_IO, SZ_4K, SZ_4K) ||
	    !lab_range_ok(np, IORESOURCE_MEM, bar0 + SZ_1M, bar0) ||
	    (np->flags & IORESOURCE_PREFETCH) ||
	    !lab_range_ok(pref, flags, profile ? bar1 + SZ_32M : LAB_GPU_PREF_SIZE, bar1))
		return false;

	/* All ancestors must forward the existing ranges before link enable. */
	for (bridge = port; bridge; bridge = pci_upstream_bridge(bridge)) {
		if (pci_read_config_word(bridge, PCI_COMMAND, &cmd) ||
		    cmd == 0xffff || !(cmd & PCI_COMMAND_MEMORY) ||
		    !(cmd & PCI_COMMAND_IO) ||
		    !resource_contains(&bridge->resource[PCI_BRIDGE_IO_WINDOW], io) ||
		    !resource_contains(&bridge->resource[PCI_BRIDGE_MEM_WINDOW], np) ||
		    !resource_contains(&bridge->resource[PCI_BRIDGE_PREF_MEM_WINDOW], pref))
			return false;
	}
	return true;
}

/* A zero floor means that the link must be disabled. */
static bool lab_link(struct pci_dev *port, unsigned int min_width)
{
	unsigned int width;
	u16 ctl, sta;

	if (pcie_capability_read_word(port, PCI_EXP_LNKCTL, &ctl) ||
	    pcie_capability_read_word(port, PCI_EXP_LNKSTA, &sta) ||
	    ctl == 0xffff || sta == 0xffff || (sta & PCI_EXP_LNKSTA_LT))
		return false;
	if (!min_width)
		return (ctl & PCI_EXP_LNKCTL_LD) && !(sta & PCI_EXP_LNKSTA_DLLLA);
	if ((ctl & PCI_EXP_LNKCTL_LD) || !(sta & PCI_EXP_LNKSTA_DLLLA))
		return false;

	width = FIELD_GET(PCI_EXP_LNKSTA_NLW, sta);
	if ((width != 4 && width != 8 && width != 16) || width < min_width) {
		pci_info(port, "LAB|GPU-REV release width x%u rejected, minimum x%u\n",
			 width, min_width);
		return false;
	}
	return true;
}

static int lab_isolate(struct pci_dev *port)
{
	if (!list_empty(&port->subordinate->devices))
		return -EBUSY;
	port->lab_gpu_isolate = 1;
	if (pci_lab_gpu_isolate(port) || !pcie_wait_for_link(port, false) ||
	    !lab_link(port, 0))
		return -EIO;
	return pci_save_state(port);
}

static bool lab_bar(struct pci_dev *dev, int bar, int window, resource_size_t size)
{
	struct resource *r = &dev->resource[bar];
	struct pci_dev *port = dev->bus->self;

	return r->parent == &port->resource[window] &&
	       resource_size(r) == size && IS_ALIGNED(r->start, size) &&
	       !(r->flags & (IORESOURCE_UNSET | IORESOURCE_DISABLED));
}

/* Probe only slot zero. Keep both functions unbound for operator validation. */
static int lab_stage(struct pci_dev *port, const struct lab_gpu_profile *profile,
		     unsigned int min_width)
{
	struct pci_bus *bus = port->subordinate;
	struct pci_dev *dev, *gpu = NULL, *audio = NULL;
	const char *hold = "lab-gpu-staged";
	int ret;

	if (pci_scan_slot(bus, 0) != 2)
		return -ENODEV;
	list_for_each_entry(dev, &bus->devices, bus_list) {
		if (dev->vendor != PCI_VENDOR_ID_NVIDIA || pci_is_bridge(dev) ||
		    pci_dev_is_added(dev) || dev->dev.driver || dev->driver_override)
			return -EBUSY;
		if (!dev->devfn && dev->device == profile->gpu && dev->class >> 16 == 0x03)
			gpu = dev;
		else if (dev->devfn == 1 && dev->device == profile->audio &&
			 dev->class >> 8 == PCI_CLASS_MULTIMEDIA_HD_AUDIO)
			audio = dev;
		else
			return -ENODEV;
		ret = driver_set_override(&dev->dev, &dev->driver_override, hold,
					  strlen(hold));
		if (ret)
			return ret;
	}
	if (!gpu || !audio)
		return -ENODEV;

	/* Assign only the new endpoints. Never resize the parent hierarchy. */
	pci_assign_unassigned_bus_resources(bus);
	if (!lab_bar(gpu, 0, PCI_BRIDGE_MEM_WINDOW, profile->bar0) ||
	    !lab_bar(gpu, 1, PCI_BRIDGE_PREF_MEM_WINDOW, profile->bar1) ||
	    !lab_bar(gpu, 3, PCI_BRIDGE_PREF_MEM_WINDOW, SZ_32M) ||
	    !lab_bar(gpu, 5, PCI_BRIDGE_IO_WINDOW, 128) ||
	    !lab_bar(audio, 0, PCI_BRIDGE_MEM_WINDOW, SZ_16K))
		return -ENOSPC;
	if (!lab_link(port, min_width) || !pci_device_is_present(gpu) ||
	    !pci_device_is_present(audio) || pci_save_state(port))
		return -EIO;
	pci_bus_add_devices(bus);
	return 0;
}

/*
 * A Switchtec down-port hold-off can consume the entire normal PCIe
 * timeout. Give only this explicit release one continuous enable window.
 * Keep isolation asserted and never restart training or change speed here.
 * Bound the time spent holding pci_rescan_remove_lock.
 */
#define LAB_GPU_RELEASE_WAIT_MS 5000

static bool lab_release_cancelled(struct pci_dev *port)
{
	return pci_dev_is_disconnected(port) ||
	       atomic_read_acquire(&port->lab_dpc_closed) ||
	       (lab_fault_port(port) && lab_branch_closed(port));
}

static bool lab_wait_release_link(struct pci_dev *port, unsigned int min_width)
{
	ktime_t start = ktime_get();
	ktime_t end = ktime_add_ms(start, LAB_GPU_RELEASE_WAIT_MS);
	u16 ctl, sta;

	if (!port->link_active_reporting)
		return false;

	/* Match the initial Detect and post-link delays in pcie_wait_for_link(). */
	msleep(20);
	for (;;) {
		if (lab_release_cancelled(port) ||
		    pcie_capability_read_word(port, PCI_EXP_LNKCTL, &ctl) ||
		    pcie_capability_read_word(port, PCI_EXP_LNKSTA, &sta) ||
		    ctl == 0xffff || sta == 0xffff || (ctl & PCI_EXP_LNKCTL_LD))
			return false;
		if (sta & PCI_EXP_LNKSTA_DLLLA)
			break;
		if (!ktime_before(ktime_get(), end)) {
			pci_info(port, "LAB|GPU-REV release timeout %lld ms ctl=%04x sta=%04x\n",
				 ktime_ms_delta(ktime_get(), start), ctl, sta);
			return false;
		}
		msleep(10);
	}

	msleep(100);
	return !lab_release_cancelled(port) && lab_link(port, min_width);
}

static int lab_release(struct pci_dev *port, unsigned int min_width)
{
	const struct lab_binding *s = lab_binding_for(port);
	struct pci_bus *bus = port->subordinate;
	struct pci_dev *dev, *tmp;
	const struct lab_gpu_profile *profile;
	u32 id, buses;
	int ret;

	if (!port->lab_gpu_isolate || !list_empty(&bus->devices))
		return -EBUSY;
	if (!lab_link(port, 0) || !lab_windows_ready(port))
		return -ENOSPC;
	if (pci_read_config_dword(port, PCI_PRIMARY_BUS, &buses) ||
	    (u8)buses != port->bus->number || (u8)(buses >> 8) != bus->number ||
	    (u8)(buses >> 16) != bus->number)
		return -EINVAL;

	/* Empty, isolated, bus numbers verified. Arm before touching Link Disable
	 * so any DPC racing retraining wins over this new generation.
	 */
	if (lab_fault_port(port) && lab_branch_closed(port))
		return -EIO;
	atomic64_set(&port->lab_pause_until, 0);
	atomic_set_release(&port->lab_dpc_closed, 0);

	/* Keep the software gate closed through link training and ID checks. */
	ret = -EIO;
	if (pcie_capability_clear_word(port, PCI_EXP_LNKCTL,
				       PCI_EXP_LNKCTL_LD | PCI_EXP_LNKCTL_RL) ||
	    !lab_wait_release_link(port, min_width))
		goto rollback;
	ret = -ENODEV;
	if (!pci_bus_read_dev_vendor_id(bus, 0, &id, 1000) ||
	    (id & 0xffff) != PCI_VENDOR_ID_NVIDIA)
		goto rollback;
	profile = lab_gpu_lookup(id >> 16);
	if (!profile || (s && s->device != id >> 16) ||
	    !pci_bus_read_dev_vendor_id(bus, 1, &id, 1000) ||
	    (id & 0xffff) != PCI_VENDOR_ID_NVIDIA || (id >> 16) != profile->audio)
		goto rollback;

	if (atomic_read_acquire(&port->lab_dpc_closed) ||
	    (lab_fault_port(port) && lab_branch_closed(port))) {
		ret = -EIO;
		goto rollback;
	}
	port->lab_gpu_isolate = 0;
	ret = lab_stage(port, profile, min_width);
	if (!ret)
		return 0;

	/* Only our newly scanned, unpublished devices can be on this bus. */
	list_for_each_entry_safe_reverse(dev, tmp, &bus->devices, bus_list) {
		if (WARN_ON_ONCE(pci_dev_is_added(dev) || dev->dev.driver))
			return -EBUSY;
		pci_stop_and_remove_bus_device(dev);
	}
rollback:
	if (lab_isolate(port)) {
		pci_err(port, "LAB|GPU-REV isolation readback failed after error %d\n", ret);
		return -EIO;
	}
	return ret;
}

static ssize_t lab_gpu_isolation_show(struct device *dev,
				      struct device_attribute *attr, char *buf)
{
	struct pci_dev *port = to_pci_dev(dev);
	ssize_t ret;

	if (!mutex_trylock(&pci_rescan_remove_lock))
		return -EBUSY;
	ret = sysfs_emit(buf, "%s\n", port->lab_gpu_isolate ? "isolated" : "released");
	pci_unlock_rescan_remove();
	return ret;
}

/*
 * A runtime enrollment can follow a deliberate width change after PCI
 * discovery. Keep the override on this call's stack, never in the binding.
 * Zero selects isolation. Legacy selectors have no runtime enrollment.
 */
static int lab_command(const struct lab_binding *binding, const char *buf, size_t count)
{
	if (memchr(buf, 0, count))
		return -EINVAL;
	if (sysfs_streq(buf, "isolate"))
		return 0;
	if (sysfs_streq(buf, "release"))
		return binding ? binding->width : 16;
	if (binding) {
		if (sysfs_streq(buf, "release x4"))
			return 4;
		if (sysfs_streq(buf, "release x8"))
			return 8;
		if (sysfs_streq(buf, "release x16"))
			return 16;
	}
	return -EINVAL;
}

static ssize_t lab_gpu_isolation_store(struct device *dev,
				       struct device_attribute *attr,
				       const char *buf, size_t count)
{
	struct pci_dev *port = to_pci_dev(dev);
	const struct lab_binding *binding;
	int ret, width;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	if (!mutex_trylock(&pci_rescan_remove_lock))
		return -EBUSY;
	ret = -ENODEV;
	if (!lab_target(port) || !port->subordinate ||
	    pci_dev_is_disconnected(port))
		goto out;
	binding = lab_binding_for(port);
	width = lab_command(binding, buf, count);
	if (width < 0) {
		ret = width;
		goto out;
	}
	if (binding) {
		u16 ctl, sta;

		if (!lab_fault_port(port) || lab_branch_closed(port) ||
		    pci_read_config_word(port, port->dpc_cap + PCI_EXP_DPC_CTL, &ctl) ||
		    pci_read_config_word(port, port->dpc_cap + PCI_EXP_DPC_STATUS, &sta) ||
		    (ctl & 0xb) != 9 || (sta & (PCI_EXP_DPC_STATUS_TRIGGER |
					      PCI_EXP_DPC_RP_BUSY)))
			goto out;
	}
	ret = pm_runtime_resume_and_get(dev);
	if (ret < 0)
		goto out;
	ret = width ? lab_release(port, width) : lab_isolate(port);
	pci_info(port, "LAB|GPU-REV %s rc=%d min_width=%d\n",
		 width ? "release" : "isolate", ret, width);
	pm_runtime_put(dev);
out:
	pci_unlock_rescan_remove();
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(lab_gpu_isolation);

static ssize_t lab_gpu_boot_width_show(struct device *dev,
				       struct device_attribute *attr, char *buf)
{
	const struct lab_binding *binding = lab_binding_for(to_pci_dev(dev));

	if (!binding)
		return -ENODEV;
	return sysfs_emit(buf, "%u\n", binding->width);
}
static DEVICE_ATTR_RO(lab_gpu_boot_width);

static void lab_create_control(struct pci_dev *port)
{
	int ret;

	ret = device_create_file(&port->dev, &dev_attr_lab_gpu_boot_width);
	if (ret) {
		pci_warn(port, "LAB|GPU-REV boot width unavailable rc=%d\n", ret);
		return;
	}
	ret = device_create_file(&port->dev, &dev_attr_lab_gpu_isolation);
	if (ret)
		device_remove_file(&port->dev, &dev_attr_lab_gpu_boot_width);

	pci_info(port, "LAB|GPU-REV runtime control rc=%d\n", ret);
}

/* PCI creates these files after allocating the branch, including rescans. */
void pci_lab_gpu_add_files(struct pci_dev *port)
{
	struct pci_dev *up;
	u32 cap;
	int ret;

	if (lab_binding_for(port) || !pci_lab_gpu_reversible(port) || !port->subordinate ||
	    !port->link_active_reporting ||
	    pcie_capability_read_dword(port, PCI_EXP_LNKCAP, &cap) ||
	    FIELD_GET(PCI_EXP_LNKCAP_MLW, cap) != 16 ||
	    !lab_link(port, 0))
		return;
	up = pci_upstream_bridge(port);
	if (system_state < SYSTEM_RUNNING && !lab_root[0]) {
		strscpy(lab_up, pci_name(up), sizeof(lab_up));
		strscpy(lab_root, pci_name(pci_upstream_bridge(up)), sizeof(lab_root));
	}
	ret = device_create_file(&port->dev, &dev_attr_lab_gpu_isolation);
	pci_info(port, "LAB|GPU-REV control rc=%d windows=%s\n", ret,
		 lab_windows_ready(port) ? "ready" : "insufficient");
}

void pci_lab_gpu_del_files(struct pci_dev *port)
{
	if (lab_binding_for(port) || (lab_port[0] && !strcasecmp(pci_name(port), lab_port)))
		device_remove_file(&port->dev, &dev_attr_lab_gpu_isolation);
	if (lab_binding_for(port))
		device_remove_file(&port->dev, &dev_attr_lab_gpu_boot_width);
}
#endif
