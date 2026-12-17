// SPDX-License-Identifier: GPL-2.0
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdbool.h>
#include <string.h>

typedef uint16_t u16;
typedef uint32_t u32;
#define U16_MAX UINT16_MAX
#define U32_MAX UINT32_MAX
#define __ro_after_init
#define __init
#define __initdata
#define __setup(name, fn)
#define pr_warn(...) ((void)0)
#define pci_info(p, ...) ((void)(p), (void)snprintf(logbuf, sizeof(logbuf), __VA_ARGS__))
#define pci_warn pci_info
#define PCI_SLOT(n) ((n) >> 3)
#define PCI_FUNC(n) ((n) & 7)
/* REGISTERS */
enum { DMI_SYS_VENDOR, DMI_PRODUCT_NAME, DMI_BOARD_NAME };
static const char * const dmi[] = { "GIGABYTE", "G292-Z20-00", "MZ22-G20-00" };
enum { SYSTEM_SCHEDULING, SYSTEM_RUNNING };
static int system_state, bad_dmi;
struct pci_bus {
	struct pci_dev *self;
	int devices, domain, number, is_added;
};
struct pci_dev {
	int vendor, device, devfn, type, class, bus_list;
	bool pcie, lab_gpu_isolate, lab_gpu_gen3, multifunction, added;
	struct { void *driver; } dev;
	struct pci_bus *bus;
};
static struct pci_bus host, bus;
static struct pci_dev root, disk;
static int reads, writes, retrains;
static u16 ctl, status, command;
static u32 cap, speeds;
static bool bad_caps, ignore_write, fail_retrain, unchanged, narrow;
static char logbuf[256];

#define list_is_singular(head) (*(head) == 1)
#define list_first_entry(head, type, member) \
	((void)(head), (void)sizeof(((type *)0)->member), &disk)
#define pci_domain_nr(b) ((b)->domain)
#define pci_is_root_bus(b) (!(b)->self)
#define pci_dev_is_added(d) ((d)->added)
#define pci_is_pcie(d) ((d)->pcie)
#define pci_pcie_type(d) ((d)->type)
#define pci_name(d) ((void)(d), "data-drive")
#define dmi_match(i, s) ((i) != bad_dmi && !strcmp(dmi[i], s))
#define pcie_cap_has_lnkctl2(d) ((d)->pcie && !bad_caps)
#define msleep(ms) assert((ms) == 100)

static int pci_read_config_word(struct pci_dev *d, int reg, u16 *value)
{
	assert(d == &disk && reg == PCI_COMMAND);
	reads++;
	*value = command;
	return 0;
}

static int pcie_capability_read_dword(struct pci_dev *d, int reg, u32 *value)
{
	reads++;
	assert(reg == PCI_EXP_LNKCAP2 || (reg == PCI_EXP_LNKCAP && d == &root));
	*value = reg == PCI_EXP_LNKCAP2 ? speeds : cap;
	return 0;
}

static int pcie_capability_read_word(struct pci_dev *d, int reg, u16 *value)
{
	assert(d == &root && (reg == PCI_EXP_LNKCTL2 || reg == PCI_EXP_LNKSTA));
	reads++;
	*value = reg == PCI_EXP_LNKCTL2 ? ctl : status;
	return 0;
}

static int pcie_capability_write_word(struct pci_dev *d, int reg, u16 value)
{
	assert(d == &root && reg == PCI_EXP_LNKCTL2);
	assert((value & ~PCI_EXP_LNKCTL2_TLS) == (ctl & ~PCI_EXP_LNKCTL2_TLS));
	writes++;
	if (!ignore_write)
		ctl = value;
	return 0;
}

static int pcie_retrain_link(struct pci_dev *d, bool use_lt)
{
	assert(d == &root && !use_lt && ctl == 0x43);
	retrains++;
	if (fail_retrain)
		return -1;
	if (!unchanged)
		status = PCI_EXP_LNKSTA_DLLLA | (narrow ? 0x20 : 0x40) | 3;
	return 0;
}

/* POLICY */

static void setup(void)
{
	host = (struct pci_bus){ .number = 0x40 };
	bus = (struct pci_bus){ .self = &root, .devices = 1, .number = 0x45 };
	root = (struct pci_dev){ .bus = &host, .vendor = 0x1022, .device = 0x1483,
		.devfn = 3 * 8 + 1, .pcie = true, .type = PCI_EXP_TYPE_ROOT_PORT };
	disk = (struct pci_dev){ .bus = &bus, .vendor = 0x1d97, .device = 0x1602,
		.class = 0x010802, .pcie = true, .type = PCI_EXP_TYPE_ENDPOINT };
	reads = writes = retrains = command = 0;
	system_state = SYSTEM_SCHEDULING;
	bad_dmi = -1;
	bad_caps = ignore_write = fail_retrain = unchanged = narrow = false;
	cap = PCI_EXP_LNKCAP_DLLLARC;
	speeds = PCI_EXP_LNKCAP2_SLS_8_0GB;
	ctl = 0x44;
	status = PCI_EXP_LNKSTA_DLLLA | 0x44;
	logbuf[0] = 0;
}

#define SKIP(change) do { \
	setup(); \
	change; \
	pci_lab_nvme_gen3_early(&bus); \
	assert(!writes && !retrains); \
} while (0)

#define FAIL(change) do { \
	setup(); \
	change; \
	pci_lab_nvme_gen3_early(&bus); \
	assert(ctl == 0x44 && writes == 2 && retrains == 1); \
	assert(strstr(logbuf, "restore verified")); \
} while (0)

int main(int argc, char **argv)
{
	assert(argc == 2);
	if (!strcmp(argv[1], "invalid"))
		lab_nvme_gen3_setup("1x");
	if (!strcmp(argv[1], "off"))
		lab_nvme_gen3_setup("0");
	if (!strcmp(argv[1], "repeat")) {
		lab_nvme_gen3_setup("1");
		lab_nvme_gen3_setup("1");
	}
	if (strcmp(argv[1], "enabled")) {
		SKIP((void)0);
		assert(!reads);
		return 0;
	}

	lab_nvme_gen3_setup("1");
	for (int fn = 1; fn <= 4; fn++) {
		setup();
		root.devfn = 3 * 8 + fn;
		bus.number += fn;
		pci_lab_nvme_gen3_early(&bus);
		assert(ctl == 0x43 && writes == 1 && retrains == 1);
		assert(strstr(logbuf, "target Gen3, link Gen3 x4"));
	}
	SKIP(system_state = SYSTEM_RUNNING);
	SKIP(bus.is_added = 1);
	SKIP(bus.self = NULL);
	SKIP(bus.devices = 0);
	SKIP(bus.devices = 2);
	SKIP(host.domain = 1);
	SKIP(host.number = 0x80);
	SKIP(host.self = &root);
	SKIP(root.devfn = 3 * 8);
	SKIP(root.devfn = 3 * 8 + 5);
	SKIP(root.vendor = 0x11f8);
	SKIP(root.device++);
	SKIP(root.type = PCI_EXP_TYPE_DOWNSTREAM);
	SKIP(root.dev.driver = &root);
	SKIP(root.lab_gpu_gen3 = true);
	SKIP(root.lab_gpu_isolate = true);
	SKIP(disk.vendor = 0x126f);
	SKIP(disk.device = 0x2263);
	SKIP(disk.class = 0x030000);
	SKIP(disk.multifunction = true);
	SKIP(disk.added = true);
	SKIP(disk.dev.driver = &disk);
	SKIP(disk.devfn = 1);
	SKIP(disk.pcie = false);
	SKIP(command = PCI_COMMAND_MASTER);
	SKIP(bad_caps = true);
	SKIP(speeds = 0);
	SKIP(cap = U32_MAX);
	SKIP(status = U16_MAX);
	SKIP(status |= PCI_EXP_LNKSTA_LT);
	SKIP(status = 0x44);
	SKIP(status = PCI_EXP_LNKSTA_DLLLA | 0x24);
	SKIP(ctl = U16_MAX);
	SKIP(ctl = 0);
	SKIP(ctl = 15);
	SKIP(ctl = 2);
	SKIP(ctl = 3);
	for (int i = 0; i < 3; i++)
		SKIP(bad_dmi = i);
	setup();
	status--;
	pci_lab_nvme_gen3_early(&bus);
	assert(ctl == 0x43 && writes == 1 && !retrains);
	setup();
	ignore_write = true;
	pci_lab_nvme_gen3_early(&bus);
	assert(ctl == 0x44 && !retrains && strstr(logbuf, "cap failed"));
	FAIL(fail_retrain = true);
	FAIL(unchanged = true);
	FAIL(narrow = true);
	return 0;
}
