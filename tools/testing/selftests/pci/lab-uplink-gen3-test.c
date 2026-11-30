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
#define DECLARE_PCI_FIXUP_HEADER(a, b, c)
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
#define PCI_VENDOR_ID_AMD 0x1022
#define SYSTEM_RUNNING 3
static int system_state;
/* REGISTERS */
struct pci_bus { unsigned int number, domain; struct pci_dev *self; };
struct pci_dev {
    unsigned int vendor, device, class, devfn, type;
    bool pcie, lab_gpu_gen3, lab_gpu_isolate;
    struct pci_bus *bus;
};
static const char *dmi[] = {"GIGABYTE", "G292-Z20-00", "MZ22-G20-00"};
static u16 flags, ctl, status;
static struct pci_dev *expected_root;
static int reads;
static unsigned int root_only_read_error, child_only_read_error;
static u32 link_cap;
static int read_error, write_error, writes, retrains, retrain_rc;
static bool ignore_write;
static bool dmi_match(int field, const char *s) { return !strcmp(dmi[field], s); }
static int pci_domain_nr(struct pci_bus *b) { return b->domain; }
static struct pci_dev *pci_upstream_bridge(struct pci_dev *d) { return d->bus->self; }
static const char *pci_name(struct pci_dev *d) { (void)d; return "0000:c0:01.1"; }
static bool pci_is_pcie(struct pci_dev *d) { return d->pcie; }
static unsigned int pci_pcie_type(struct pci_dev *d) { return d->type; }
static int pcie_capability_read_word(struct pci_dev *d, int r, u16 *v)
{
    reads++;
    if (d == expected_root ? root_only_read_error : child_only_read_error) return 1;
    if (r == PCI_EXP_LNKCTL2 || r == PCI_EXP_LNKSTA) assert(d == expected_root);
    switch (r) {
    case PCI_EXP_FLAGS: *v = flags; break;
    case PCI_EXP_LNKCTL2: *v = ctl; break;
    case PCI_EXP_LNKSTA: *v = status; break;
    default: abort();
    }
    return read_error;
}
static int pcie_capability_read_dword(struct pci_dev *d, int r, u32 *v)
{ reads++; if (d == expected_root ? root_only_read_error : child_only_read_error) return 1; assert(r == PCI_EXP_LNKCAP); *v = link_cap; return read_error; }
static int pcie_capability_write_word(struct pci_dev *d, int r, u16 v)
{
    assert(d == expected_root); assert(r == PCI_EXP_LNKCTL2); writes++;
    if (!ignore_write && !write_error) ctl = v;
    return write_error;
}
static int pcie_retrain_link(struct pci_dev *d, bool use_lt)
{
    assert(d == expected_root); assert(!use_lt); retrains++;
    if (!retrain_rc) status = (status & ~PCI_EXP_LNKSTA_CLS) | 3;
    return retrain_rc;
}
static int hex_to_bin(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}
/* POLICY */
static struct pci_bus bus, root_bus;
static struct pci_dev root, good;
static void reset(void)
{
    lab_switchtec_gen3_count = 0; lab_switchtec_gen3_invalid = false;
    memset(lab_switchtec_gen3_ports, 0, sizeof(lab_switchtec_gen3_ports));
    root_bus = (struct pci_bus){.number = 0xc0};
    root = (struct pci_dev){.vendor = PCI_VENDOR_ID_AMD, .device = 0x1483,
        .class = 0x060400, .devfn = 9, .type = PCI_EXP_TYPE_ROOT_PORT,
        .pcie = true, .bus = &root_bus};
    bus = (struct pci_bus){.number = 0xc1, .self = &root};
    good = (struct pci_dev){.vendor = 0x11f8, .device = 0x4052,
        .class = 0x060400, .devfn = 0, .type = PCI_EXP_TYPE_UPSTREAM,
        .pcie = true, .bus = &bus};
    expected_root = &root;
    flags = 2; link_cap = PCI_EXP_LNKCAP_DLLLARC | 4;
    ctl = 0x804; status = PCI_EXP_LNKSTA_DLLLA | 4;
    writes = retrains = reads = read_error = write_error = retrain_rc = 0;
    root_only_read_error = child_only_read_error = 0;
    system_state = 1; ignore_write = false;
}
static void setup(const char *s)
{
    char *copy = s ? strdup(s) : NULL;
    assert(lab_switchtec_gen3_setup(copy) == 1); free(copy);
}
static void expect(bool enabled)
{
    root.lab_gpu_gen3 = false;
    quirk_lab_switchtec_gen3(&good);
    assert(root.lab_gpu_gen3 == enabled);
    assert(!good.lab_gpu_gen3); /* never target the wrong end of the link */
}
static void refused(void)
{
    expect(false); assert(!writes && !retrains);
}
int main(void)
{
    const char *invalid[] = {NULL, "", "0000:c1:00.0,", ",0000:c1:00.0",
        "0000:c1:00.0,garbage", "0000:c1:00.0,0000:C1:00.0", "c1:00.0",
        "0000:c1:20.0", "0000:c1:00.8", "0000:cg:00.0", "0000-c1:00.0",
        "0000:c1:00.0x", "0000: 1:00.0"};
    reset(); refused(); assert(!reads);
    setup("0000:C1:00.0"); expect(true);
    assert(ctl == 0x803 && writes == 1 && retrains == 1);
    assert(lab_switchtec_gen3_ports[0].matched);
    /* A management function, leaf bridge or arbitrary root is not a switch uplink. */
    reset(); setup("0000:c1:00.0"); good.vendor = 0xffff; refused();
    reset(); setup("0000:c1:00.0"); good.device = 0x8532; refused();
    reset(); setup("0000:c1:00.0"); good.class = 0x058000; refused();
    reset(); setup("0000:c1:00.0"); good.type = PCI_EXP_TYPE_ROOT_PORT; refused();
    reset(); setup("0000:c1:00.0"); good.pcie = false; refused();
    reset(); setup("0000:c1:00.1"); refused();
    reset(); setup("0000:c2:00.0"); refused();
    reset(); setup("0000:c0:01.1"); refused();
    reset(); setup("0001:c1:00.0"); refused();
    reset(); setup("0000:c1:00.0"); bus.self = NULL; refused();
    reset(); setup("0000:c1:00.0"); root.vendor = 0x11f8; refused();
    reset(); setup("0000:c1:00.0"); root.class = 0x058000; refused();
    reset(); setup("0000:c1:00.0"); root.type = PCI_EXP_TYPE_UPSTREAM; refused();
    reset(); setup("0000:c1:00.0"); root.pcie = false; refused();
    for (unsigned int i = 0; i < 3; i++) {
        reset(); setup("0000:c1:00.0");
        const char *saved = dmi[i]; dmi[i] = "other";
        refused(); dmi[i] = saved;
    }
    for (unsigned int i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        reset(); setup(invalid[i]); refused(); assert(!reads);
        assert(lab_switchtec_gen3_invalid);
        setup("0000:c1:00.0"); refused();
    }
    reset(); setup("0000:c1:00.0"); setup("0000:c1:01.0"); refused();
    char many[512] = "";
    for (unsigned int i = 0; i < 17; i++) {
        char entry[24]; snprintf(entry, sizeof(entry), "%s0000:c1:%02x.0", i ? "," : "", i);
        strcat(many, entry);
    }
    reset(); setup(many); refused();
    *strrchr(many, ',') = '\0'; reset(); setup(many); expect(true);
    assert(lab_switchtec_gen3_count == 16);
    reset(); setup("0000:c1:00.0"); flags = 0xffff; refused();
    reset(); setup("0000:c1:00.0"); flags = 1; refused();
    reset(); setup("0000:c1:00.0"); link_cap = 0xffffffff; refused();
    reset(); setup("0000:c1:00.0"); link_cap = PCI_EXP_LNKCAP_DLLLARC | 2; refused();
    reset(); setup("0000:c1:00.0"); link_cap = 4; refused();
    reset(); setup("0000:c1:00.0"); root_only_read_error = 1; refused();
    reset(); setup("0000:c1:00.0"); child_only_read_error = 1; refused();
    reset(); setup("0000:c1:00.0"); status = 0; expect(true);
    assert(ctl == 0x803 && !retrains); /* no blind retrain of an inactive link */
    for (int speed = 1; speed <= 3; speed++) {
        reset(); setup("0000:c1:00.0"); ctl = 0x800 | speed;
        status = PCI_EXP_LNKSTA_DLLLA | speed; expect(true);
        assert(!writes && !retrains); /* preserve firmware's lower ceiling */
    }
    reset(); setup("0000:c1:00.0"); ctl = 0; expect(true); assert(!retrains);
    reset(); setup("0000:c1:00.0"); ctl = 0xffff; expect(true); assert(!retrains);
    reset(); setup("0000:c1:00.0"); ignore_write = true; expect(true); assert(!retrains);
    reset(); setup("0000:c1:00.0"); write_error = 1; expect(true); assert(!retrains);
    reset(); setup("0000:c1:00.0"); retrain_rc = -ETIMEDOUT;
    expect(true); assert(retrains == 1); /* never a retry loop */
    reset(); setup("0000:c1:00.0"); system_state = SYSTEM_RUNNING;
    expect(true); assert(writes == 1 && !retrains); /* rescan does not disrupt siblings */
    ctl = 0x804; writes = 0;
    assert(!pci_lab_gpu_gen3_cap(&root)); assert(ctl == 0x803 && writes == 1);
    assert(!lab_switchtec_gen3_unmatched());
    puts("PASS: shared-uplink BDF, parent mapping, gates, invalid inputs, failures and no runtime retrain");
    return 0;
}
