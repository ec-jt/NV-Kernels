/* SPDX-License-Identifier: GPL-2.0 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#define __init
#define __setup(a, b)
#define DECLARE_PCI_FIXUP_EARLY(a, b, c)
#define pr_warn(...) ((void)0)
#define pr_info(...) ((void)0)
#define pci_warn(...) ((void)0)
static void log_noop(const char *format, ...) { (void)format; }
#define pci_info(dev, ...) ((void)(dev), log_noop(__VA_ARGS__))
typedef uint32_t u32;
typedef uint16_t u16;
#define DMI_SYS_VENDOR 0
#define DMI_PRODUCT_NAME 1
#define DMI_BOARD_NAME 2
#define PCI_CLASS_BRIDGE_PCI 0x0604
#define PCI_SLOT(n) ((n) >> 3)
#define PCI_FUNC(n) ((n) & 7)
/* REGISTERS */
struct pci_dev;
struct pci_bus {
    unsigned int number, domain;
    struct pci_dev *self;
    struct { unsigned int start; } busn_res;
};
struct pci_dev {
    unsigned int vendor, device, class, devfn, type;
    bool pcie, lab_gpu_isolate;
    struct pci_bus *bus, *subordinate;
};
static const char *dmi[] = {"GIGABYTE", "G292-Z20-00", "MZ22-G20-00"};
static u16 flags, ctl;
static u32 link_cap;
static int read_error, write_error, writes, reads, scans, allocations, adds;
static bool ignore_write;
static bool dmi_match(int field, const char *s) { return !strcmp(dmi[field], s); }
static int pci_domain_nr(struct pci_bus *b) { return b->domain; }
static bool pci_is_pcie(struct pci_dev *d) { return d->pcie; }
static unsigned int pci_pcie_type(struct pci_dev *d) { return d->type; }
static int pcie_capability_read_word(struct pci_dev *d, int r, u16 *v)
{
    (void)d; reads++;
    switch (r) {
    case PCI_EXP_FLAGS: *v = flags; break;
    case PCI_EXP_LNKCTL: *v = ctl; break;
    default: abort();
    }
    return read_error;
}
static int pcie_capability_read_dword(struct pci_dev *d, int r, u32 *v)
{ (void)d; assert(r == PCI_EXP_LNKCAP); reads++; *v = link_cap; return read_error; }
static int pcie_capability_write_word(struct pci_dev *d, int r, u16 v)
{
    (void)d; assert(r == PCI_EXP_LNKCTL); writes++;
    assert(v & PCI_EXP_LNKCTL_LD);
    assert(!(v & PCI_EXP_LNKCTL_RL));
    if (!ignore_write && !write_error) ctl = v;
    return write_error;
}
static int hex_to_bin(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}
/* POLICY */
static unsigned int pci_scan_child_bus(struct pci_bus *b)
{ scans++; return b->busn_res.start + 1; }
static void pci_assign_unassigned_bridge_resources(struct pci_dev *d)
{ (void)d; allocations++; }
static void pci_assign_unassigned_bus_resources(struct pci_bus *b)
{ (void)b; allocations++; }
static void pci_bus_add_devices(struct pci_bus *b) { (void)b; adds++; }
/* RESCANS */
static void reset(void)
{
    lab_gpu_isolate_count = 0; lab_gpu_isolate_invalid = false;
    memset(lab_gpu_isolate_ports, 0, sizeof(lab_gpu_isolate_ports));
    flags = PCI_EXP_FLAGS_SLOT | 2; link_cap = PCI_EXP_LNKCAP_DLLLARC | 4;
    ctl = 0x140; writes = reads = read_error = write_error = 0;
    scans = allocations = adds = 0; ignore_write = false;
}
static void setup(const char *s)
{
    char *copy = s ? strdup(s) : NULL;
    assert(lab_gpu_isolate_setup(copy) == 1); free(copy);
}
static void expect(struct pci_dev d, bool enabled)
{
    d.lab_gpu_isolate = false;
    quirk_lab_gpu_isolate(&d);
    assert(d.lab_gpu_isolate == enabled);
}
int main(void)
{
    struct pci_bus bus = {.number = 0xc2, .domain = 0};
    struct pci_bus child = {.number = 0xc3, .busn_res.start = 0xc3};
    struct pci_dev good = {.vendor = 0x11f8, .device = 0x4052,
        .class = 0x060400, .devfn = 0, .type = PCI_EXP_TYPE_DOWNSTREAM,
        .pcie = true, .bus = &bus, .subordinate = &child}, bad;
    child.self = &good;
    const char *invalid[] = {NULL, "", "0000:c2:00.0,", ",0000:c2:00.0",
        "0000:c2:00.0,garbage", "0000:c2:00.0,0000:C2:00.0", "c2:00.0",
        "0000:c2:20.0", "0000:c2:00.8", "0000:cg:00.0", "0000-c2:00.0",
        "0000:c2:00.0x", "0000: 2:00.0"};
    reset(); expect(good, false); assert(!writes && !reads);
    setup("0000:C2:00.0"); expect(good, true);
    assert(ctl == 0x150 && writes == 1 && lab_gpu_isolate_ports[0].matched);
    bad = good; bad.vendor = 0x10de; expect(bad, false);
    bad = good; bad.device = 0x8532; expect(bad, false);
    bad = good; bad.class = 0x058000; expect(bad, false); /* management */
    bad = good; bad.type = 5; expect(bad, false); /* upstream */
    bad = good; bad.pcie = false; expect(bad, false);
    bad = good; bad.devfn = 8; expect(bad, false); /* healthy neighbour */
    bus.domain = 1; expect(good, false); bus.domain = 0;
    bus.number = 3; expect(good, false); bus.number = 0xc2;
    for (unsigned int i = 0; i < 3; i++) {
        const char *saved = dmi[i]; dmi[i] = "other";
        expect(good, false); dmi[i] = saved;
    }
    flags = 0xffff; expect(good, false); flags = PCI_EXP_FLAGS_SLOT | 1;
    expect(good, false); flags = 2; expect(good, false);
    flags = PCI_EXP_FLAGS_SLOT | 2;
    link_cap = 0xffffffff; expect(good, false);
    link_cap = 4; expect(good, false);
    link_cap = PCI_EXP_LNKCAP_DLLLARC | 4;
    read_error = 1; expect(good, false); read_error = 0;
    setup("0000:c2:00.0"); expect(good, false);
    for (unsigned int i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        reset(); setup(invalid[i]); expect(good, false);
        assert(lab_gpu_isolate_invalid && !writes && !reads);
        setup("0000:c2:00.0"); expect(good, false);
    }
    char many[512] = "";
    for (unsigned int i = 0; i < 17; i++) {
        char entry[24]; snprintf(entry, sizeof(entry), "%s0000:c2:%02x.0", i ? "," : "", i);
        strcat(many, entry);
    }
    reset(); setup(many); expect(good, false);
    *strrchr(many, ',') = '\0'; reset(); setup(many); expect(good, true);
    assert(lab_gpu_isolate_count == 16);
    reset(); setup("0000:c2:00.0"); ctl |= PCI_EXP_LNKCTL_RL;
    expect(good, true); assert(!(ctl & PCI_EXP_LNKCTL_RL));
    good.lab_gpu_isolate = true;
    writes = 0; assert(!pci_lab_gpu_isolate(&good)); assert(!writes);
    ctl = 0x140; ignore_write = true; assert(pci_lab_gpu_isolate(&good) == -EIO);
    expect(good, true); /* config failure never authorises child enumeration */
    assert(pci_rescan_bus_bridge_resize(&good) == 0xc3);
    assert(pci_rescan_bus(&child) == 0xc3);
    assert(!scans && !allocations && !adds);
    ignore_write = false; write_error = 1; assert(pci_lab_gpu_isolate(&good) == -EIO);
    write_error = 0; read_error = 1; assert(pci_lab_gpu_isolate(&good) == -EIO);
    read_error = 0; ctl = 0xffff; assert(pci_lab_gpu_isolate(&good) == -EIO);
    good.lab_gpu_isolate = false; reads = 0;
    assert(!pci_lab_gpu_isolate(&good) && !reads);
    assert(pci_rescan_bus_bridge_resize(&good) == 0xc4);
    assert(pci_rescan_bus(&child) == 0xc4);
    assert(scans == 2 && allocations == 2 && adds == 2);
    assert(!lab_gpu_isolate_unmatched());
    puts("PASS: isolation selection, hardware gates, config failures, no-op and no-resize rescans");
    return 0;
}
