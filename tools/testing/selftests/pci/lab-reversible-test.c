// SPDX-License-Identifier: GPL-2.0
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define __init
#define pr_warn(...) ((void)0)
#define pci_err(...) ((void)0)
#define pci_info(...) ((void)0)
#define WARN_ON_ONCE(x) (x)
#define max(a, b) ((a) > (b) ? (a) : (b))
#define strscpy(d, s, n) snprintf(d, n, "%s", s)
#define SZ_1M (1ULL << 20)
#define SZ_16M (16 * SZ_1M)
#define SZ_16G (16384 * SZ_1M)
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define PCI_VENDOR_ID_NVIDIA 0x10de
#define SZ_64M (64 * SZ_1M)
#define SZ_256M (256 * SZ_1M)
#define SZ_32G (32768 * SZ_1M)
#define IORESOURCE_UNSET 1
#define IORESOURCE_DISABLED 2
#define ALIGN(v, a) (((v) + (a) - 1) & ~((a) - 1))
#define IS_ALIGNED(v, a) (!((v) & ((a) - 1)))
#define resource_size(r) ((r)->end - (r)->start + 1)
#define PCI_PRIMARY_BUS 0x18
#define PCI_EXP_LNKCTL 0x10
#define PCI_EXP_LNKCTL_LD 0x10
#define PCI_EXP_LNKCTL_RL 0x20
#define PCI_EXP_LNKSTA 0x12
#define PCI_EXP_LNKSTA_DLLLA 0x2000
#define atomic64_set(p, v) (*(p) = (v))
#define atomic_set_release atomic64_set
#define atomic_read_acquire(p) (*(p))
#define lab_fault_port(p) true
#define lab_branch_closed(p) root_closed
#define pci_dev_is_disconnected(p) gone
static bool root_closed, gone, bad_read, bad_status, lost_enable, wrong_width;
static int elapsed, activate_at, fault_at, close_at, requests;
typedef int ktime_t;
#define ktime_get() elapsed
#define ktime_add_ms(start, delay) ((start) + (delay))
#define ktime_before(now, end) ((now) < (end))
#define list_empty(p) (!*(p))
#define list_for_each_entry_safe_reverse(d, t, head, member) \
	for ((d) = *(head), (t) = (d) ? (d)->member : NULL; (d); (d) = (t))
#define pci_dev_is_added(d) ((d)->added)

typedef uint64_t resource_size_t;
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t u8;
struct resource {
	void *parent, *child;
	unsigned long flags;
	resource_size_t start, end;
};
struct pci_bus {
	u8 number;
	struct pci_dev *devices;
};
struct pci_dev {
	struct pci_bus *bus, *subordinate;
	struct pci_dev *bus_list;
	bool lab_gpu_isolate, added, link_active_reporting;
	int lab_pause_until, lab_dpc_closed;
	struct { void *driver; } dev;
};

static struct pci_bus bus = { .number = 0xc3 }, parent = { .number = 0xc2 };
static struct pci_dev endpoint, port = {
	.bus = &parent, .subordinate = &bus, .lab_gpu_isolate = true,
	.link_active_reporting = true,
};
struct lab_binding { u16 device; };
static const struct lab_binding *binding;
#define lab_binding_for(p) binding
static char lab_port[13];
static bool lab_seen, disabled = true, ready = true, training_ok = true;
static bool wrong_id, bad_audio;
static int stage_error, links, scans, removals;
static u32 buses = 0x00c3c3c2;

static int hex_to_bin(char c)
{
	return strchr("0123456789abcdefABCDEF", c) ? 0 : -1;
}

static bool lab_link(struct pci_dev *p, bool up)
{
	return p == &port && up != disabled && (!up || !wrong_width);
}

static bool lab_windows_ready(struct pci_dev *p)
{
	return p == &port && ready;
}

static int pci_read_config_dword(struct pci_dev *p, int where, u32 *v)
{
	assert(p == &port && where == PCI_PRIMARY_BUS);
	*v = buses;
	return 0;
}

static int pcie_capability_clear_word(struct pci_dev *p, int where, int mask)
{
	assert(p == &port && p->lab_gpu_isolate && disabled && mask == 0x30);
	assert(where == PCI_EXP_LNKCTL);
	disabled = false;
	elapsed = 0;
	links++;
	return 0;
}

static bool pcie_wait_for_link(struct pci_dev *p, bool active)
{
	assert(p->lab_gpu_isolate && !active && disabled);
	return true;
}

static void msleep(int ms)
{
	assert(!disabled && port.lab_gpu_isolate);
	elapsed += ms;
	if (fault_at && elapsed >= fault_at)
		port.lab_dpc_closed = 1;
	if (close_at && elapsed >= close_at)
		root_closed = true;
}

static int pcie_capability_read_word(struct pci_dev *p, int where, u16 *v)
{
	assert(p == &port && !disabled && p->lab_gpu_isolate);
	if (where == PCI_EXP_LNKCTL) {
		*v = lost_enable ? PCI_EXP_LNKCTL_LD : 0;
		return 0;
	}
	assert(where == PCI_EXP_LNKSTA && elapsed >= 20);
	*v = bad_status ? 0xffff : (training_ok && elapsed >= activate_at ?
				    PCI_EXP_LNKSTA_DLLLA : 0);
	return bad_read ? -EIO : 0;
}

/* PROFILES */
static u32 gpu_id = 0x2b8510de, audio_id = 0x22e810de;

static bool pci_bus_read_dev_vendor_id(struct pci_bus *b, int n, u32 *id, int timeout)
{
	assert(b == &bus && !disabled && port.lab_gpu_isolate && timeout == 1000);
	assert(!root_closed && !port.lab_dpc_closed && elapsed >= activate_at + 100);
	requests++;
	*id = n ? (bad_audio ? 0 : audio_id) : (wrong_id ? 0 : gpu_id);
	return true;
}

static int pci_lab_gpu_isolate(struct pci_dev *p)
{
	assert(!p->subordinate->devices && p->lab_gpu_isolate);
	disabled = true;
	return 0;
}

static int pci_save_state(struct pci_dev *p)
{
	assert(p->lab_gpu_isolate && disabled);
	return 0;
}

static int lab_stage(struct pci_dev *p, const struct lab_gpu_profile *profile)
{
	assert(profile->gpu == gpu_id >> 16 && profile->audio == audio_id >> 16);
	assert(profile->bar0 == (profile->gpu == 0x2684 ? SZ_16M : SZ_64M));
	assert(profile->bar1 == (profile->gpu == 0x2c05 ? SZ_16G : SZ_32G));
	assert(!p->lab_gpu_isolate && !disabled);
	scans++;
	bus.devices = &endpoint;
	return stage_error;
}

static void pci_stop_and_remove_bus_device(struct pci_dev *p)
{
	assert(p == &endpoint && !p->added && !p->dev.driver);
	removals++;
	bus.devices = NULL;
}

/* KERNEL */

int main(void)
{
	resource_size_t need = 0, extra = 0, align = SZ_1M, add_align = 0;
	struct resource r = { &port, NULL, 4, SZ_32G, 2 * SZ_32G - 1 };

	assert(lab_valid_bdf("0000:c2:00.0"));
	assert(!lab_valid_bdf("0000:c2:20.0"));
	assert(!lab_valid_bdf("0000:c2:00.8"));
	assert(!lab_valid_bdf("0000:c2:00.0,0000:c2:01.0"));
	assert(!lab_valid_bdf("0000:c2:0z.0"));
	assert(!lab_valid_bdf(NULL));
	lab_gpu_reversible_setup("0000:c2:00.0");
	assert(!strcmp(lab_port, "0000:c2:00.0"));
	lab_gpu_reversible_setup("0000:c2:00.0");
	assert(!*lab_port);
	lab_gpu_window(true, false, false, &need, &extra, &align, &add_align);
	assert(need == 33089 * SZ_1M && align == SZ_32G && !extra);
	need = 0;
	align = SZ_1M;
	lab_gpu_window(false, false, true, &need, &extra, &align, &add_align);
	assert(!need && extra == 65 * SZ_1M && add_align == SZ_64M);
	assert(align == SZ_1M);
	lab_gpu_window(false, true, true, &need, &extra, &align, &add_align);
	assert(!need && extra == 193 * SZ_1M && add_align == SZ_64M);
	lab_gpu_window(true, true, true, &need, &extra, &align, &add_align);
	assert(!need && extra == 98625 * SZ_1M && add_align == SZ_32G);
	assert(lab_range_ok(&r, 4, SZ_32G, SZ_32G));
	assert(!lab_range_ok(&r, 4, LAB_GPU_PREF_SIZE, SZ_32G));
	r.child = &endpoint;
	assert(!lab_range_ok(&r, 4, SZ_32G, SZ_32G));
	r.child = NULL;
	r.flags |= IORESOURCE_DISABLED;
	assert(!lab_range_ok(&r, 4, SZ_32G, SZ_32G));

	port.lab_dpc_closed = port.lab_pause_until = 1;
	ready = false;
	assert(lab_release(&port) == -ENOSPC && links == 0);
	ready = true;
	buses++;
	assert(lab_release(&port) == -EINVAL && links == 0);
	assert(port.lab_dpc_closed && port.lab_pause_until);
	buses--;
	fault_at = 60;
	assert(lab_release(&port) == -EIO && disabled && !scans);
	assert(port.lab_dpc_closed && !port.lab_pause_until && !requests);
	fault_at = 0;
	training_ok = false;
	close_at = 1530;
	assert(lab_release(&port) == -EIO && disabled && !scans);
	assert(root_closed && elapsed == close_at && !requests);
	root_closed = false;
	close_at = 0;
	fault_at = 2460;
	assert(lab_release(&port) == -EIO && disabled && elapsed == fault_at);
	fault_at = 0;
	assert(lab_release(&port) == -EIO && disabled && !scans);
	assert(elapsed == 5000 && links == 4 && !requests);
	training_ok = true;
	gone = true;
	assert(lab_release(&port) == -EIO && disabled && elapsed == 20);
	gone = false;
	bad_read = true;
	assert(lab_release(&port) == -EIO && disabled && elapsed == 20);
	bad_read = false;
	bad_status = true;
	assert(lab_release(&port) == -EIO && disabled && elapsed == 20);
	bad_status = false;
	lost_enable = true;
	assert(lab_release(&port) == -EIO && disabled && elapsed == 20);
	lost_enable = false;
	port.link_active_reporting = false;
	assert(lab_release(&port) == -EIO && disabled && !elapsed);
	port.link_active_reporting = true;
	wrong_width = true;
	assert(lab_release(&port) == -EIO && disabled && !requests);
	wrong_width = false;
	activate_at = 5010;
	assert(lab_release(&port) == -EIO && disabled && elapsed == 5000 && !requests);
	activate_at = 0;
	binding = &(struct lab_binding){ .device = 0x2684 };
	assert(lab_release(&port) == -ENODEV && disabled && !scans);
	binding = NULL;
	wrong_id = true;
	assert(lab_release(&port) == -ENODEV && disabled && !scans);
	wrong_id = false;
	bad_audio = true;
	assert(lab_release(&port) == -ENODEV && disabled && !scans);
	bad_audio = false;
	stage_error = -ENOSPC;
	assert(lab_release(&port) == -ENOSPC && disabled && removals == 1);
	assert(port.lab_gpu_isolate && !bus.devices);
	stage_error = 0;
	activate_at = 4120;
	assert(!lab_release(&port) && !disabled && !port.lab_gpu_isolate);
	assert(elapsed == 4220);
	activate_at = 0;
	assert(!port.lab_dpc_closed);
	port.lab_dpc_closed = 1;
	assert(lab_release(&port) == -EBUSY && scans == 2);
	assert(port.lab_dpc_closed);
	assert(lab_isolate(&port) == -EBUSY && !disabled);
	bus.devices = NULL;
	assert(!lab_isolate(&port) && disabled && port.lab_gpu_isolate);
	gpu_id = 0x2b8710de;
	assert(lab_release(&port) == -ENODEV && disabled && scans == 2);
	gpu_id = 0x2c0510de;
	assert(lab_release(&port) == -ENODEV && disabled && scans == 2);
	audio_id = 0x22e910de;
	assert(!lab_release(&port) && scans == 3);
	bus.devices = NULL;
	assert(!lab_isolate(&port) && disabled);
	gpu_id = 0x268410de;
	assert(lab_release(&port) == -ENODEV && disabled && scans == 3);
	audio_id = 0x22ba10de;
	assert(!lab_release(&port) && scans == 4);
	puts("PASS: reservation, isolation guards, failure rollback and live release");
	return 0;
}
