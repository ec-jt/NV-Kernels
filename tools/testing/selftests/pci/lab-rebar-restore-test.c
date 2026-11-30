/* SPDX-License-Identifier: GPL-2.0 */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t resource_size_t;
#define FIELD_GET(mask, value) (((value) & (mask)) >> __builtin_ctz(mask))
#define FIELD_PREP(mask, value) (((value) << __builtin_ctz(mask)) & (mask))
#define PCI_POSSIBLE_ERROR(value) ((value) == UINT32_MAX)
/* REGISTERS */
struct resource { resource_size_t size; };
struct pci_sriov { resource_size_t barsz[6]; unsigned int vf_rebar_cap; };
struct pci_dev { struct resource resource[6]; struct pci_sriov *sriov; unsigned int rebar_cap; };
static u32 responses[4], written[6];
static unsigned int reads, writes, response_count;
static void pci_read_config_dword(struct pci_dev *dev, unsigned int pos, u32 *v)
{
    (void)dev; (void)pos;
    assert(reads < response_count);
    *v = responses[reads++];
}
static void pci_write_config_dword(struct pci_dev *dev, unsigned int pos, u32 v)
{
    (void)dev; (void)pos;
    assert(writes < 6); written[writes++] = v;
}
static unsigned int pci_iov_vf_rebar_cap(struct pci_dev *dev)
{ return dev->sriov->vf_rebar_cap; }
static struct resource *pci_resource_n(struct pci_dev *dev, int bar)
{ assert(bar >= 0 && bar < 6); return &dev->resource[bar]; }
static resource_size_t resource_size(struct resource *res) { return res->size; }
static int pci_rebar_bytes_to_size(resource_size_t size)
{ assert(size >= (1ULL << 20)); return 63 - __builtin_clzll(size) - 20; }
/* RESTORE */
static void check(void (*restore)(struct pci_dev *), struct pci_dev *dev,
                  unsigned int fail_read, unsigned int expected_writes)
{
    reads = writes = 0; response_count = 3;
    responses[0] = FIELD_PREP(PCI_REBAR_CTRL_NBAR_MASK, 2);
    responses[1] = 0;
    responses[2] = 2;
    if (fail_read < 3) responses[fail_read] = UINT32_MAX;
    restore(dev);
    assert(writes == expected_writes);
    if (writes) assert(FIELD_GET(PCI_REBAR_CTRL_BAR_SIZE, written[0]) == 5);
    if (writes == 2) assert(FIELD_GET(PCI_REBAR_CTRL_BAR_SIZE, written[1]) == 8);
    assert(reads == (fail_read < 3 ? fail_read + 1 : 3));
}
int main(void)
{
    struct pci_sriov iov = {.vf_rebar_cap = 0x400};
    struct pci_dev dev = {.sriov = &iov, .rebar_cap = 0x300};
    void (*restore[])(struct pci_dev *) = {pci_restore_rebar_state, sriov_restore_vf_rebar_state};
    dev.resource[0].size = iov.barsz[0] = 1ULL << 25;
    dev.resource[2].size = iov.barsz[2] = 1ULL << 28;
    for (unsigned int i = 0; i < 2; i++) {
        check(restore[i], &dev, 3, 2);
        check(restore[i], &dev, 0, 0);
        check(restore[i], &dev, 1, 0);
        check(restore[i], &dev, 2, 1);
    }
    dev.rebar_cap = iov.vf_rebar_cap = 0;
    reads = writes = 0;
    for (unsigned int i = 0; i < 2; i++) restore[i](&dev);
    assert(!reads && !writes);
    puts("PF/VF ReBAR restore: successful, initial/later read-error and absent-capability cases passed");
    return 0;
}
