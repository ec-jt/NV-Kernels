// SPDX-License-Identifier: GPL-2.0
/*
 * Optional companion for rev4. Close admission on the two old GPU objects
 * behind an already reset, non-forwarding Switchtec. Never generate DPC,
 * program a bridge or clear a latch. Only newly enumerated ports can inherit
 * the new epoch. The controller also requires independent loss and zero
 * NVIDIA users before the request and verifies the result before removal.
 */
#include <linux/bitfield.h>
#include <linux/capability.h>
#include <linux/delay.h>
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

static int close_branch(struct pci_dev *up)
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
	pci_info(root, "LAB|GPU-REV switch config loss on %s, closed old branch admission\n",
		 pci_name(up));
	return 0;
}

static int request_close(const char *value, const struct kernel_param *kp)
{
	struct pci_dev *dev = NULL;
	int ret = -ENODEV;

	if (!capable(CAP_SYS_ADMIN) || THIS_MODULE->state != MODULE_STATE_LIVE)
		return -EPERM;
	pci_lock_rescan_remove();
	while ((dev = pci_get_device(0x11f8, 0x4052, dev))) {
		if (sysfs_streq(value, pci_name(dev))) {
			ret = close_branch(dev);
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
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Guard lost Switchtec GPU branches without a root DPC event");
