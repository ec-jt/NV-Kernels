// SPDX-License-Identifier: GPL-2.0
/*
 * Optional companion for rev4. Close admission on the two old GPU objects
 * behind an already reset, non-forwarding Switchtec. Never generate DPC or
 * write BARs. Only newly enumerated ports can inherit
 * the new epoch. The controller also requires independent loss and zero
 * NVIDIA users before the request and verifies the result before removal.
 */
#include <linux/bitfield.h>
#include <linux/capability.h>
#include <linux/delay.h>
#include <linux/device/driver.h>
#include <linux/lab-gpu-guard.h>
#include <linux/module.h>
#include <linux/pci.h>

#if PCI_LAB_GPU_GUARD_ABI != 1
#error "Review the PCI GPU guard ABI before building this module"
#endif

static bool switch_function(struct pci_dev *dev)
{
	return dev->vendor == 0x11f8 && dev->device == 0x4052;
}

static bool link_ready(struct pci_dev *dev)
{
	u16 status;

	return !pcie_capability_read_word(dev, PCI_EXP_LNKSTA, &status) &&
	       !(status & PCI_EXP_LNKSTA_LT) &&
	       (status & PCI_EXP_LNKSTA_CLS) == PCI_EXP_LNKSTA_CLS_16_0GB &&
	       FIELD_GET(PCI_EXP_LNKSTA_NLW, status) == 16 &&
	       (!dev->link_active_reporting || (status & PCI_EXP_LNKSTA_DLLLA));
}

/* A config read error or an all-ones reply from the switch is a veto. */
static bool inactive(struct pci_dev *dev)
{
	u32 id;
	u16 cmd, status;

	return !pci_dev_is_disconnected(dev) &&
	       !pci_read_config_dword(dev, PCI_VENDOR_ID, &id) &&
	       id == 0x405211f8 &&
	       !pci_read_config_word(dev, PCI_COMMAND, &cmd) &&
	       !(cmd & (PCI_COMMAND_IO | PCI_COMMAND_MEMORY | PCI_COMMAND_MASTER)) &&
	       !pcie_capability_read_word(dev, PCI_EXP_DEVSTA, &status) &&
	       !(status & PCI_EXP_DEVSTA_TRPND);
}

static bool inaccessible(struct pci_dev *dev)
{
	u32 id;

	return !pci_dev_is_disconnected(dev) &&
	       !pci_read_config_dword(dev, PCI_VENDOR_ID, &id) && id == ~0U;
}

static bool guarded_pair(struct pci_dev *up)
{
	struct pci_dev *port, *dev;
	int ports = 0;

	list_for_each_entry(port, &up->subordinate->devices, bus_list) {
		unsigned int functions = 0;

		if (!switch_function(port) || !port->subordinate ||
		    pci_pcie_type(port) != PCI_EXP_TYPE_DOWNSTREAM ||
		    !inaccessible(port) || ++ports > 2)
			return false;
		list_for_each_entry(dev, &port->subordinate->devices, bus_list) {
			if (dev->vendor != PCI_VENDOR_ID_NVIDIA ||
			    dev->subordinate || !inaccessible(dev))
				return false;
			if (dev->devfn == 0 &&
			    (dev->class >> 8) == PCI_CLASS_DISPLAY_VGA &&
			    pci_lab_gpu_fault_state(dev) == 0)
				functions |= BIT(0);
			else if (dev->devfn == 1 &&
				 (dev->class >> 8) == PCI_CLASS_MULTIMEDIA_HD_AUDIO)
				functions |= BIT(1);
			else
				return false;
		}
		if (functions != 3)
			return false;
	}
	return ports == 2;
}

static bool reset_state(struct pci_dev *root, struct pci_dev *up,
			struct pci_dev *mgmt)
{
	u32 buses;
	u16 status;

	return link_ready(root) && link_ready(up) &&
	       !pci_dev_is_disconnected(root) && root->dpc_cap &&
	       !pci_read_config_word(root, root->dpc_cap + PCI_EXP_DPC_STATUS, &status) &&
	       !(status & (PCI_EXP_DPC_STATUS_TRIGGER | PCI_EXP_DPC_RP_BUSY)) &&
	       !pci_read_config_dword(root, PCI_PRIMARY_BUS, &buses) &&
	       ((buses >> 8) & 0xff) == up->bus->number &&
	       ((buses >> 16) & 0xff) == up->bus->busn_res.end &&
	       inactive(up) && inactive(mgmt) &&
	       !pci_read_config_dword(up, PCI_PRIMARY_BUS, &buses) &&
	       !(buses & 0xffffff);
}

static int close_branch(struct pci_dev *up, int *closed_epoch)
{
	struct pci_dev *root = pci_upstream_bridge(up), *dev, *mgmt = NULL;
	int epoch;

	if (!root || !pci_is_root_bus(root->bus) ||
	    root->vendor != PCI_VENDOR_ID_AMD ||
	    pci_pcie_type(root) != PCI_EXP_TYPE_ROOT_PORT ||
	    !root->link_active_reporting || !up->subordinate || up->devfn ||
	    pci_pcie_type(up) != PCI_EXP_TYPE_UPSTREAM)
		return -EINVAL;

	list_for_each_entry(dev, &up->bus->devices, bus_list) {
		if (dev == up)
			continue;
		if (mgmt || dev->devfn != 1 || !switch_function(dev) ||
		    dev->subordinate || dev->class != 0x058000)
			return -EINVAL;
		mgmt = dev;
	}
	if (!mgmt)
		return -ENODEV;
	epoch = atomic_read(&root->lab_root_epoch);
	if (!reset_state(root, up, mgmt) || !guarded_pair(up))
		return -EBUSY;
	msleep(250);
	if (!reset_state(root, up, mgmt) || !guarded_pair(up) ||
	    !reset_state(root, up, mgmt))
		return -EBUSY;

	/* The rescan lock pins the tree. A real concurrent DPC wins. */
	if (atomic_cmpxchg(&root->lab_root_epoch, epoch, epoch + 1) != epoch)
		return -EAGAIN;
	if (closed_epoch)
		*closed_epoch = epoch + 1;
	pci_info(root, "LAB|GPU-REV switch config loss on %s, closed old branch admission\n",
		 pci_name(up));
	return 0;
}

/*
 * Opt-in interlock for the new controller. During a paired reconstruction
 * prevent the first GPU from probing before both BAR layouts are known.
 * Match an exact root object, two switch functions and the original slots.
 * Never disable bus-wide autoprobe. Keep the old close_branch ABI separate.
 */
#define SIZING_DRIVER "lab-gpu-sizing"
static struct pci_dev *sizing_root;
static int sizing_epoch;
static bool acknowledged;
static DEFINE_MUTEX(sizing_lock);

/*
 * A self-reset can restore Switchtec's hotplug-capable bit. On rev5 this
 * used to divert both ports to pciehp and prevent runtime DPC discovery.
 * Record only a pair already owned by the runtime guard. Never retain
 * pointers to the old switch or ports across the remove/rescan.
 */
struct slot_owner {
	char up[13];
	char port[2][13];
	bool valid;
};

static struct slot_owner owner;

static void remember_owner(struct pci_dev *up)
{
	struct pci_dev *port;
	int i = 0;

	owner.valid = false;
	list_for_each_entry(port, &up->subordinate->devices, bus_list) {
		struct kernfs_node *control;

		if (i >= ARRAY_SIZE(owner.port) || port->is_hotplug_bridge ||
		    port->is_pciehp || port->lab_gpu_isolate ||
		    !smp_load_acquire(&port->lab_gpu_guard))
			return;
		control = sysfs_get_dirent(port->dev.kobj.sd, "lab_gpu_isolation");
		if (!control)
			return;
		sysfs_put(control);
		if (strscpy(owner.port[i++], pci_name(port), sizeof(owner.port[0])) < 0)
			return;
	}
	if (i == ARRAY_SIZE(owner.port) &&
	    strscpy(owner.up, pci_name(up), sizeof(owner.up)) >= 0)
		owner.valid = true;
}

/* Called at BUS_NOTIFY_ADD_DEVICE before the port service driver binds.
 * Preserve power-controlled slots and reject a late event or stale epoch.
 * This does not publish a control, arm DPC or admit either endpoint.
 * The port driver and controller still have to pass their own checks.
 */
static void retain_owner(struct pci_dev *port)
{
	struct pci_dev *up = pci_upstream_bridge(port);
	u32 slot, cap;

	lockdep_assert_held(&sizing_lock);
	if (!sizing_root || !owner.valid || !up || !switch_function(up) ||
	    pci_pcie_type(up) != PCI_EXP_TYPE_UPSTREAM ||
	    pci_upstream_bridge(up) != sizing_root ||
	    atomic_read(&sizing_root->lab_root_epoch) != sizing_epoch ||
	    strcmp(owner.up, pci_name(up)) ||
	    (strcmp(owner.port[0], pci_name(port)) &&
	     strcmp(owner.port[1], pci_name(port))) ||
	    port->dev.driver || port->lab_gpu_isolate ||
	    !port->is_hotplug_bridge || !port->is_pciehp ||
	    pci_dev_is_disconnected(port) || pci_dev_is_disconnected(up) ||
	    pci_dev_is_disconnected(sizing_root) ||
	    !pci_find_ext_capability(port, PCI_EXT_CAP_ID_DPC) ||
	    pcie_capability_read_dword(port, PCI_EXP_LNKCAP, &cap) ||
	    !(cap & PCI_EXP_LNKCAP_DLLLARC) || FIELD_GET(PCI_EXP_LNKCAP_MLW, cap) != 16 ||
	    pcie_capability_read_dword(port, PCI_EXP_SLTCAP, &slot) ||
	    !(slot & PCI_EXP_SLTCAP_HPC) || (slot & PCI_EXP_SLTCAP_PCP))
		return;

	port->is_hotplug_bridge = 0;
	port->is_pciehp = 0;
	pci_info(port, "LAB|GPU-REV kept runtime ownership for switch rebuild\n");
}

static int defer_probe(struct notifier_block *nb, unsigned long event, void *data)
{
	struct device *dev = data;
	struct pci_dev *gpu, *port, *up;

	if (event != BUS_NOTIFY_ADD_DEVICE || !dev_is_pci(dev))
		return NOTIFY_DONE;
	gpu = to_pci_dev(dev);
	if (switch_function(gpu) && pci_pcie_type(gpu) == PCI_EXP_TYPE_DOWNSTREAM) {
		mutex_lock(&sizing_lock);
		retain_owner(gpu);
		mutex_unlock(&sizing_lock);
		return NOTIFY_DONE;
	}
	if (gpu->vendor != PCI_VENDOR_ID_NVIDIA || gpu->devfn > 1)
		return NOTIFY_DONE;
	port = pci_upstream_bridge(gpu);
	up = port ? pci_upstream_bridge(port) : NULL;
	if (!up || !switch_function(up) || !switch_function(port) || up->devfn ||
	    pci_pcie_type(port) != PCI_EXP_TYPE_DOWNSTREAM ||
	    pci_pcie_type(up) != PCI_EXP_TYPE_UPSTREAM)
		return NOTIFY_DONE;

	mutex_lock(&sizing_lock);
	if (sizing_root && pci_upstream_bridge(up) == sizing_root &&
	    !gpu->driver_override &&
	    driver_set_override(dev, &gpu->driver_override,
				SIZING_DRIVER, strlen(SIZING_DRIVER)))
		pci_err(gpu, "Failed to defer probe during switch recovery\n");
	mutex_unlock(&sizing_lock);
	return NOTIFY_DONE;
}

static struct notifier_block sizing_notifier = {
	.notifier_call = defer_probe,
};

static int request_close(const char *value, const struct kernel_param *kp)
{
	struct pci_dev *dev = NULL;
	int ret = -ENODEV;

	if (!capable(CAP_SYS_ADMIN) || THIS_MODULE->state != MODULE_STATE_LIVE)
		return -EPERM;
	pci_lock_rescan_remove();
	while ((dev = pci_get_device(0x11f8, 0x4052, dev))) {
		if (sysfs_streq(value, pci_name(dev))) {
			mutex_lock(&sizing_lock);
			ret = sizing_root ? -EBUSY : close_branch(dev, &sizing_epoch);
			if (!ret && kp->arg) {
				remember_owner(dev);
				sizing_root = pci_dev_get(pci_upstream_bridge(dev));
				acknowledged = false;
			}
			mutex_unlock(&sizing_lock);
			pci_dev_put(dev);
			break;
		}
	}
	pci_unlock_rescan_remove();
	return ret;
}

static const struct kernel_param_ops close_ops = { .set = request_close };
module_param_cb(close_branch, &close_ops, NULL, 0200);
MODULE_PARM_DESC(close_branch, "Close both old admission guards on a verified reset switch");
module_param_cb(close_for_resize, &close_ops, &sizing_root, 0200);
MODULE_PARM_DESC(close_for_resize, "Close guards and defer binding on the returning branch");

/* A port can have an inherited trigger with no pending interrupt before
 * the DPC service starts. Never acknowledge a fresh interrupt, a closed
 * port, or a trigger on a populated bus. Recheck under the PCI tree lock.
 */
static bool stale_trigger(struct pci_dev *port)
{
	struct pci_dev *up = pci_upstream_bridge(port);
	struct pci_bus *bus = port->subordinate;
	int cap = port->dpc_cap;
	u16 ctl, status, source, link, devsta, rootsta;
	u32 buses;

	return sizing_root && !acknowledged && up && switch_function(up) &&
	       !up->devfn && pci_upstream_bridge(up) == sizing_root &&
	       pci_pcie_type(port) == PCI_EXP_TYPE_DOWNSTREAM &&
	       bus && bus->number && list_empty(&bus->devices) && cap &&
	       !pci_dev_is_disconnected(port) && link_ready(sizing_root) &&
	       !pci_read_config_word(sizing_root, sizing_root->dpc_cap +
				     PCI_EXP_DPC_STATUS, &rootsta) &&
	       !(rootsta & (PCI_EXP_DPC_STATUS_TRIGGER | PCI_EXP_DPC_STATUS_INTERRUPT |
			    PCI_EXP_DPC_RP_BUSY)) &&
	       !pci_read_config_dword(port, PCI_PRIMARY_BUS, &buses) &&
	       ((buses >> 8) & 0xff) == bus->number &&
	       ((buses >> 16) & 0xff) == bus->number &&
	       !pcie_capability_read_word(port, PCI_EXP_LNKSTA, &link) &&
	       !(link & PCI_EXP_LNKSTA_LT) && (link & PCI_EXP_LNKSTA_DLLLA) &&
	       (link & PCI_EXP_LNKSTA_CLS) == PCI_EXP_LNKSTA_CLS_16_0GB &&
	       !pcie_capability_read_word(port, PCI_EXP_DEVSTA, &devsta) &&
	       !(devsta & PCI_EXP_DEVSTA_TRPND) &&
	       !pci_read_config_word(port, cap + PCI_EXP_DPC_CTL, &ctl) &&
	       ctl != 0xffff && (ctl & 0xb) == 9 &&
	       !pci_read_config_word(port, cap + PCI_EXP_DPC_SOURCE_ID, &source) &&
	       source == (bus->number << 8) &&
	       !pci_read_config_word(port, cap + PCI_EXP_DPC_STATUS, &status) &&
	       status == (PCI_EXP_DPC_STATUS_TRIGGER | PCI_EXP_DPC_STATUS_TRIGGER_RSN_FE) &&
	       smp_load_acquire(&port->lab_gpu_guard) &&
	       !atomic_read(&port->lab_dpc_closed) &&
	       port->lab_parent_epoch == sizing_epoch &&
	       atomic_read(&sizing_root->lab_root_epoch) == sizing_epoch;
}

static int ack_empty(const char *value, const struct kernel_param *kp)
{
	struct pci_dev *port = NULL;
	int ret = -ENODEV;

	if (!capable(CAP_SYS_ADMIN) || THIS_MODULE->state != MODULE_STATE_LIVE)
		return -EPERM;
	pci_lock_rescan_remove();
	mutex_lock(&sizing_lock);
	while ((port = pci_get_device(0x11f8, 0x4052, port))) {
		if (!sysfs_streq(value, pci_name(port)))
			continue;
		ret = -EBUSY;
		if (stale_trigger(port)) {
			acknowledged = true;
			ret = pci_write_config_word(port, port->dpc_cap + PCI_EXP_DPC_STATUS,
						    PCI_EXP_DPC_STATUS_TRIGGER) ? -EIO : 0;
		}
		pci_dev_put(port);
		break;
	}
	mutex_unlock(&sizing_lock);
	pci_unlock_rescan_remove();
	return ret;
}

static const struct kernel_param_ops ack_ops = { .set = ack_empty };
module_param_cb(ack_empty, &ack_ops, NULL, 0200);
MODULE_PARM_DESC(ack_empty, "Acknowledge one inherited ERR_FATAL on an empty returning port");

/* Ending the interlock never clears a driver override or binds a device.
 * The controller explicitly releases only the revalidated PCI functions.
 */
static int finish_resize(const char *value, const struct kernel_param *kp)
{
	struct pci_dev *root = NULL;

	if (!capable(CAP_SYS_ADMIN) || THIS_MODULE->state != MODULE_STATE_LIVE)
		return -EPERM;
	pci_lock_rescan_remove();
	mutex_lock(&sizing_lock);
	if (sizing_root && sysfs_streq(value, pci_name(sizing_root)) &&
	    !pci_dev_is_disconnected(sizing_root) &&
	    atomic_read(&sizing_root->lab_root_epoch) == sizing_epoch &&
	    link_ready(sizing_root)) {
		root = sizing_root;
		sizing_root = NULL;
		owner.valid = false;
	}
	mutex_unlock(&sizing_lock);
	pci_unlock_rescan_remove();
	if (!root)
		return -EBUSY;
	pci_dev_put(root);
	return 0;
}

static const struct kernel_param_ops finish_ops = { .set = finish_resize };
module_param_cb(finish_resize, &finish_ops, NULL, 0200);
MODULE_PARM_DESC(finish_resize, "End sizing on the same root and epoch without binding devices");

static int __init branch_guard_init(void)
{
	return bus_register_notifier(&pci_bus_type, &sizing_notifier);
}

static void __exit branch_guard_exit(void)
{
	bus_unregister_notifier(&pci_bus_type, &sizing_notifier);
	pci_dev_put(sizing_root);
}
module_init(branch_guard_init);
module_exit(branch_guard_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Guard lost Switchtec GPU branches without a root DPC event");
