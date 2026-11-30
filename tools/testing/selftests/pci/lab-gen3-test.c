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
/* REGISTERS */
struct pci_bus { unsigned int number, domain; };
struct pci_dev {
    unsigned int vendor, device, class, devfn, type;
    bool pcie, lab_gpu_gen3, lab_gpu_isolate;
    struct pci_bus *bus;
};
static const char *dmi[] = {"GIGABYTE", "G292-Z20-00", "MZ22-G20-00"};
static u16 flags, ctl, status;
static u32 link_cap;
static int read_error, write_error, writes, retrains, retrain_rc;
static bool ignore_write;
static bool dmi_match(int field, const char *s) { return !strcmp(dmi[field], s); }
static int pci_domain_nr(struct pci_bus *b) { return b->domain; }
static bool pci_is_pcie(struct pci_dev *d) { return d->pcie; }
static unsigned int pci_pcie_type(struct pci_dev *d) { return d->type; }
static int pcie_capability_read_word(struct pci_dev *d, int r, u16 *v)
{
    (void)d;
    switch (r) {
    case PCI_EXP_FLAGS: *v = flags; break;
    case PCI_EXP_LNKCTL2: *v = ctl; break;
    case PCI_EXP_LNKSTA: *v = status; break;
    default: abort();
    }
    return read_error;
}
static int pcie_capability_read_dword(struct pci_dev *d, int r, u32 *v)
{ (void)d; assert(r == PCI_EXP_LNKCAP); *v = link_cap; return read_error; }
static int pcie_capability_write_word(struct pci_dev *d, int r, u16 v)
{
    (void)d; assert(r == PCI_EXP_LNKCTL2); writes++;
    if (!ignore_write && !write_error) ctl = v;
    return write_error;
}
static int pcie_retrain_link(struct pci_dev *d, bool use_lt)
{
    (void)d; assert(!use_lt); retrains++;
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
static void reset(void)
{
    lab_gpu_gen3_count = 0; lab_gpu_gen3_invalid = false;
    memset(lab_gpu_gen3_ports, 0, sizeof(lab_gpu_gen3_ports));
    flags = PCI_EXP_FLAGS_SLOT | 2; link_cap = PCI_EXP_LNKCAP_DLLLARC | 4;
    ctl = 0x804; status = PCI_EXP_LNKSTA_DLLLA | 4;
    writes = retrains = read_error = write_error = retrain_rc = 0;
    ignore_write = false;
}
static void setup(const char *s)
{
    char *copy = s ? strdup(s) : NULL;
    assert(lab_gpu_gen3_setup(copy) == 1); free(copy);
}
static void expect(struct pci_dev d, bool enabled)
{
    d.lab_gpu_gen3 = false;
    quirk_lab_gpu_gen3(&d);
    assert(d.lab_gpu_gen3 == enabled);
}
int main(void)
{
    struct pci_bus bus = {.number = 0xc2, .domain = 0};
    struct pci_dev good = {.vendor = 0x11f8, .device = 0x4052,
        .class = 0x060400, .devfn = 8, .type = PCI_EXP_TYPE_DOWNSTREAM,
        .pcie = true, .bus = &bus}, bad;
    const char *invalid[] = {NULL, "", "0000:c2:01.0,", ",0000:c2:01.0",
        "0000:c2:01.0,garbage", "0000:c2:01.0,0000:C2:01.0", "c2:01.0",
        "0000:c2:20.0", "0000:c2:01.8", "0000:cg:01.0", "0000-c2:01.0",
        "0000:c2:01.0x", "0000: 2:01.0"};
    reset(); expect(good, false); assert(!writes && !retrains);
    setup("0000:C2:01.0"); expect(good, true);
    assert(ctl == 0x803 && writes == 1 && retrains == 1);
    assert(lab_gpu_gen3_ports[0].matched);
    bad = good; bad.lab_gpu_isolate = true;
    writes = retrains = 0; expect(bad, false);
    assert(!writes && !retrains); /* quarantine wins over a speed cap */
    bad = good; bad.vendor = 0xffff; expect(bad, false);
    bad = good; bad.device = 0x8532; expect(bad, false);
    bad = good; bad.class = 0x058000; expect(bad, false);
    bad = good; bad.type = 5; expect(bad, false);
    bad = good; bad.pcie = false; expect(bad, false);
    bad = good; bad.devfn = 0; expect(bad, false);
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
    link_cap = PCI_EXP_LNKCAP_DLLLARC | 2; expect(good, false);
    link_cap = 4; expect(good, false);
    link_cap = PCI_EXP_LNKCAP_DLLLARC | 4;
    read_error = 1; expect(good, false); read_error = 0;
    setup("0000:c2:01.0"); expect(good, false);
    for (unsigned int i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++) {
        reset(); setup(invalid[i]); expect(good, false);
        assert(lab_gpu_gen3_invalid && !writes && !retrains);
        setup("0000:c2:01.0"); expect(good, false);
    }
    char many[512] = "";
    for (unsigned int i = 0; i < 17; i++) {
        char entry[24]; snprintf(entry, sizeof(entry), "%s0000:c2:%02x.0", i ? "," : "", i);
        strcat(many, entry);
    }
    reset(); setup(many); expect(good, false);
    *strrchr(many, ',') = '\0'; reset(); setup(many); expect(good, true);
    assert(lab_gpu_gen3_count == 16);
    reset(); setup("0000:c2:01.0"); status = 0; expect(good, true);
    assert(ctl == 0x803 && retrains == 0); /* absent GPU: arm, don't reset */
    good.lab_gpu_gen3 = true;
    for (int speed = 1; speed <= 3; speed++) {
        ctl = 0x800 | speed; writes = 0;
        assert(!pci_lab_gpu_gen3_cap(&good)); assert(!writes);
    }
    ctl = 0; assert(pci_lab_gpu_gen3_cap(&good) == -EIO);
    ctl = 0xffff; assert(pci_lab_gpu_gen3_cap(&good) == -EIO);
    ctl = 4; ignore_write = true; assert(pci_lab_gpu_gen3_cap(&good) == -EIO);
    ignore_write = false; write_error = 1;
    assert(pci_lab_gpu_gen3_cap(&good) == -EIO);
    write_error = 0; read_error = 1; assert(pci_lab_gpu_gen3_cap(&good) == -EIO);
    good.lab_gpu_gen3 = false; assert(!pci_lab_gpu_gen3_cap(&good));
    reset(); setup("0000:c2:01.0"); retrain_rc = -ETIMEDOUT;
    expect(good, true); assert(retrains == 1); /* no retry loop */
    assert(!lab_gpu_gen3_unmatched());
    puts("PASS: Gen3 allowlist, hardware gates, config failures and bounded retrain");
    return 0;
}
