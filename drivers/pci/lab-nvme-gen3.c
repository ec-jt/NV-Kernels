// SPDX-License-Identifier: GPL-2.0
/* Boot-only Gen3 ceiling for the G292-Z20 data-drive links. */
#include <linux/delay.h>
#include <linux/dmi.h>
#include <linux/init.h>
#include <linux/pci.h>
#include "pci.h"

static bool early_gen3 __ro_after_init;

static int __init lab_nvme_gen3_setup(char *value)
{
	static bool seen __initdata;

	early_gen3 = !seen && value && !strcmp(value, "1");
	if (seen || (!early_gen3 && (!value || strcmp(value, "0"))))
		pr_warn("LAB|NVME-GEN3 invalid or repeated option, disabled\n");
	seen = true;
	return 1;
}
__setup("lab_nvme_gen3_early=", lab_nvme_gen3_setup);

/* Match the physical data ports, never the dynamically assigned child bus. */
static bool lab_nvme_port(struct pci_dev *port)
{
	return port && port->vendor == PCI_VENDOR_ID_AMD && port->device == 0x1483 &&
		pci_is_root_bus(port->bus) && !pci_domain_nr(port->bus) &&
		port->bus->number == 0x40 && PCI_SLOT(port->devfn) == 3 &&
		PCI_FUNC(port->devfn) >= 1 && PCI_FUNC(port->devfn) <= 4 &&
		pci_is_pcie(port) && pci_pcie_type(port) == PCI_EXP_TYPE_ROOT_PORT &&
		!port->dev.driver && !port->lab_gpu_isolate && !port->lab_gpu_gen3 &&
		dmi_match(DMI_SYS_VENDOR, "GIGABYTE") &&
		dmi_match(DMI_PRODUCT_NAME, "G292-Z20-00") &&
		dmi_match(DMI_BOARD_NAME, "MZ22-G20-00");
}

static bool lab_nvme_gen3_supported(struct pci_dev *dev)
{
	u32 speeds;

	return pcie_cap_has_lnkctl2(dev) &&
		!pcie_capability_read_dword(dev, PCI_EXP_LNKCAP2, &speeds) &&
		speeds != U32_MAX && (speeds & PCI_EXP_LNKCAP2_SLS_8_0GB);
}

static bool lab_nvme_link(struct pci_dev *port, u16 *speed)
{
	u16 sta;

	if (pcie_capability_read_word(port, PCI_EXP_LNKSTA, &sta) ||
	    sta == U16_MAX || (sta & PCI_EXP_LNKSTA_LT) ||
	    !(sta & PCI_EXP_LNKSTA_DLLLA) ||
	    (sta & PCI_EXP_LNKSTA_NLW) != PCI_EXP_LNKSTA_NLW_X4)
		return false;

	*speed = sta & PCI_EXP_LNKSTA_CLS;
	return *speed && *speed <= PCI_EXP_LNKSTA_CLS_16_0GB;
}

static bool lab_nvme_target(struct pci_dev *port, u16 target)
{
	u16 value;

	if (pcie_capability_read_word(port, PCI_EXP_LNKCTL2, &value) ||
	    value == U16_MAX || (value & PCI_EXP_LNKCTL2_ENTER_COMP))
		return false;
	value = (value & ~PCI_EXP_LNKCTL2_TLS) | target;
	if (pcie_capability_write_word(port, PCI_EXP_LNKCTL2, value) ||
	    pcie_capability_read_word(port, PCI_EXP_LNKCTL2, &value))
		return false;
	return value != U16_MAX && (value & PCI_EXP_LNKCTL2_TLS) == target;
}

void pci_lab_nvme_gen3_early(struct pci_bus *bus)
{
	struct pci_dev *port = bus->self, *dev;
	u16 ctl, old, speed, cmd;
	u32 cap;
	bool restored, retrain;

	if (!early_gen3 || system_state != SYSTEM_SCHEDULING || bus->is_added ||
	    !lab_nvme_port(port))
		return;

	if (!list_is_singular(&bus->devices))
		goto skip;
	dev = list_first_entry(&bus->devices, struct pci_dev, bus_list);
	if (dev->devfn || dev->multifunction || dev->dev.driver ||
	    pci_dev_is_added(dev) || dev->class != PCI_CLASS_STORAGE_EXPRESS ||
	    dev->vendor != 0x1d97 || dev->device != 0x1602 ||
	    !pci_is_pcie(dev) || pci_pcie_type(dev) != PCI_EXP_TYPE_ENDPOINT ||
	    pci_read_config_word(dev, PCI_COMMAND, &cmd) || (cmd & PCI_COMMAND_MASTER))
		goto skip;

	if (!lab_nvme_gen3_supported(port) || !lab_nvme_gen3_supported(dev) ||
	    pcie_capability_read_dword(port, PCI_EXP_LNKCAP, &cap) ||
	    cap == U32_MAX || !(cap & PCI_EXP_LNKCAP_DLLLARC) ||
	    pcie_capability_read_word(port, PCI_EXP_LNKCTL2, &ctl) ||
	    ctl == U16_MAX || (ctl & PCI_EXP_LNKCTL2_ENTER_COMP) ||
	    !lab_nvme_link(port, &speed))
		goto skip;

	old = ctl & PCI_EXP_LNKCTL2_TLS;
	if (!old || old > PCI_EXP_LNKCTL2_TLS_16_0GT)
		goto skip;
	if (old <= PCI_EXP_LNKCTL2_TLS_8_0GT) {
		pci_info(port, "LAB|NVME-GEN3 %s keeping target Gen%u, link Gen%u x4\n",
			 pci_name(dev), old, speed);
		return;
	}

	if (!lab_nvme_target(port, PCI_EXP_LNKCTL2_TLS_8_0GT))
		goto restore;
	retrain = speed > PCI_EXP_LNKSTA_CLS_8_0GB;
	if (retrain) {
		if (pcie_retrain_link(port, false))
			goto restore;
		/* Allow the link to settle before checking its negotiated speed. */
		msleep(100);
	}
	if (!lab_nvme_link(port, &speed) || speed > PCI_EXP_LNKSTA_CLS_8_0GB)
		goto restore;

	pci_info(port, "LAB|NVME-GEN3 %s target Gen3, link Gen%u x4, retrained=%d\n",
		 pci_name(dev), speed, retrain);
	return;

restore:
	/* No resets or repeated training here. Leave the initramfs fallback. */
	restored = lab_nvme_target(port, old);
	pci_warn(port, "LAB|NVME-GEN3 %s cap failed, target Gen%u restore %s\n",
		 pci_name(dev), old, restored ? "verified" : "failed");
	return;
skip:
	pci_warn(port, "LAB|NVME-GEN3 skipped, need one idle supported NVMe on a stable x4 link\n");
}
