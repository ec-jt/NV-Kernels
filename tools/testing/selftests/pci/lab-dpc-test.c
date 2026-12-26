// SPDX-License-Identifier: GPL-2.0
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define __init
#define __ro_after_init
#define __setup(key, fn)
#define pr_warn(...) ((void)0)
#define pci_info(...) ((void)0)
#define strscpy(d, s, n) snprintf(d, n, "%s", s)
#define CONFIG_PCIE_DPC enabled
#define IS_ENABLED(CONFIG_option) (CONFIG_option)
#define pci_name(dev) ((dev)->name)
#define pci_pcie_type(dev) ((dev)->type)
#define pci_upstream_bridge(dev) ((dev)->parent)
#define pcie_aer_is_native(dev) ((dev)->native)
#define PCI_EXT_CAP_ID_DPC 0x1d
#define pci_find_ext_capability(dev, cap) ((cap) == PCI_EXT_CAP_ID_DPC && (dev)->dpc)
#define pci_aer_available() available
#define FIELD_GET(mask, value) (((value) & (mask)) >> 4)
#define PCI_EXP_TYPE_ROOT_PORT 4
#define PCI_EXP_TYPE_UPSTREAM 5
#define PCI_EXP_TYPE_DOWNSTREAM 6
#define PCI_VENDOR_ID_AMD 0x1022
#define PCI_EXP_LNKCAP_DLLLARC (1 << 20)
#define PCI_EXP_LNKCAP_MLW 0x3f0
#define PCI_EXP_LNKCAP 12
#define PCIE_PORT_SERVICE_AER 2
#define PCIE_PORT_SERVICE_DPC 8

typedef uint32_t u32;
static bool enabled = true, platform = true, available = true;
static bool pcie_ports_dpc_native, read_error;
static u32 linkcap = PCI_EXP_LNKCAP_DLLLARC | 16 << 4;
struct pci_dev {
	char *name;
	int vendor, device, type;
	bool native, dpc, lab_gpu_isolate;
	struct pci_dev *parent;
};

enum { DMI_SYS_VENDOR, DMI_PRODUCT_NAME, DMI_BOARD_NAME };

static bool dmi_match(int field, const char *name)
{
	static const char * const expected[] = {
		"GIGABYTE", "G292-Z20-00", "MZ22-G20-00"
	};

	return platform && !strcmp(expected[field], name);
}

static int pcie_capability_read_dword(struct pci_dev *dev, int reg, u32 *value)
{
	assert(dev && reg == PCI_EXP_LNKCAP);
	*value = linkcap;
	return read_error;
}

static bool reversible;
static bool pci_lab_gpu_reversible(struct pci_dev *dev)
{
	return reversible && dev->lab_gpu_isolate;
}

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define hex_to_bin(c) (strchr("0123456789abcdefABCDEF", (c)) ? 0 : -1)
#define pci_lab_gpu_arm(dev, root) ((void)0)
static bool discovered;
static bool pci_lab_gpu_discover(struct pci_dev *dev, struct pci_dev *root)
{
	assert(dev && dev->parent && dev->parent->parent == root);
	return discovered;
}
/* SELECTOR */

static int select_services(struct pci_dev *dev, int services)
{
	/* CONDITION */
	return services;
}

static struct pci_dev root = {"0000:c0:01.1", 0x1022, 1, 4, true, true, false, NULL};
static struct pci_dev usp = {"0000:c1:00.0", 0x11f8, 0x4052, 5, true, false, false, &root};
static struct pci_dev port = {"0000:c2:00.0", 0x11f8, 0x4052, 6, true, true, false, &usp};

#define REJECT(var, v) do {			\
	__typeof__(var) saved = (var);		\
	(var) = (v);				\
	assert(select_services(&port, 0) == 0);	\
	(var) = saved;				\
} while (0)

int main(void)
{
	static char * const bad[] = {
		NULL, "", "0000:c2:00.00", "c2:00.0", "0000:c2:00.x",
		"0000:c2:01.0", "0000:c2:00.0,0000:C2:00.0",
		"0000:c2:00.0,", "0000:c2:00.0,0000:gg:00.0",
		"0000:c2:00.0,0000:c2:01.0,0000:42:00.0,0000:42:01.0,"
		"0000:03:00.0,0000:03:01.0,0000:87:00.0,0000:87:01.0,0000:01:00.0"
	};
	unsigned int i;

	assert(select_services(&port, 0) == 0);
	discovered = true;
	assert(select_services(&port, 0) == 8);
	REJECT(port.native, false);
	REJECT(root.native, false);
	discovered = false;
	assert(select_services(&root, 2) == 10);
	pcie_ports_dpc_native = true;
	assert(select_services(&port, 0) == 8);
	pcie_ports_dpc_native = false;
	for (i = 0; i < sizeof(bad) / sizeof(*bad); ++i) {
		assert(lab_switchtec_dpc_setup(bad[i]) == 1);
		assert(select_services(&port, 0) == 0);
		lab_switchtec_dpc_count = 0;
		lab_switchtec_dpc_invalid = false;
	}
	lab_switchtec_dpc_setup("0000:C2:00.0");
	assert(select_services(&port, 16) == 24);
	assert(select_services(&root, 2) == 10);
	REJECT(port.name, "0000:c2:01.0");
	REJECT(port.name, "0001:c2:00.0");
	REJECT(port.vendor, 0x10de);
	REJECT(port.device, 1);
	REJECT(port.type, 5);
	REJECT(port.dpc, false);
	REJECT(port.native, false);
	REJECT(port.lab_gpu_isolate, true);
	port.lab_gpu_isolate = true;
	reversible = true;
	assert(select_services(&port, 0) == 8);
	REJECT(port.native, false);
	REJECT(port.name, "0000:c2:01.0");
	reversible = false;
	port.lab_gpu_isolate = false;
	REJECT(port.parent, NULL);
	REJECT(usp.parent, NULL);
	REJECT(usp.type, 6);
	REJECT(usp.vendor, 0);
	REJECT(usp.device, 0);
	REJECT(root.vendor, 0);
	REJECT(root.type, 5);
	REJECT(root.native, false);
	REJECT(read_error, true);
	REJECT(linkcap, 0xffffffff);
	REJECT(linkcap, 16 << 4);
	REJECT(linkcap, PCI_EXP_LNKCAP_DLLLARC | 8 << 4);
	REJECT(platform, false);
	REJECT(enabled, false);
	REJECT(available, false);
	assert(select_services(&port, 0) == 8);
	lab_switchtec_dpc_setup(port.name);
	assert(select_services(&port, 0) == 0);
	lab_switchtec_dpc_setup(port.name);
	assert(select_services(&port, 0) == 0);
	assert(select_services(&root, 2) == 10);
	lab_switchtec_dpc_invalid = false;
	lab_switchtec_dpc_setup("0000:c2:00.0,0000:c2:01.0,0000:42:00.0,0000:42:01.0,"
				"0000:03:00.0,0000:03:01.0,0000:87:00.0,0000:87:01.0");
	assert(lab_switchtec_dpc_count == 8);
	for (i = 0; i < 8; ++i) {
		port.name = lab_switchtec_dpc_bdf[i];
		assert(select_services(&port, 0) == 8);
	}
	REJECT(port.name, "0000:08:01.0");
	REJECT(platform, false);
	REJECT(linkcap, PCI_EXP_LNKCAP_DLLLARC | 8 << 4);
	puts("PASS single and eight-port Switchtec DPC, malformed selectors and native services");
	return 0;
}
