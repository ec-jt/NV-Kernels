"""Compile the guard's ownership functions against a synthetic PCI tree."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

STUB = r"""
#include <assert.h>
#include <stdbool.h>
#include <string.h>
#include <stdint.h>
typedef uint32_t u32;
struct kernfs_node {int ok;};
struct pci_dev {
    struct pci_dev *up, *next, *subordinate;
    const char *name;
    struct { int driver; struct {struct kernfs_node *sd;} kobj; } dev;
    int is_hotplug_bridge, is_pciehp, lab_gpu_isolate, lab_gpu_guard;
    int lab_root_epoch, bad, disconnected, no_dpc, no_reg;
    u32 slot, link;
};
static struct pci_dev *sizing_root;
static int sizing_epoch;
#define ARRAY_SIZE(x) (sizeof(x)/sizeof(*(x)))
#define list_for_each_entry(it, ignored, member) for (it=up->subordinate;it;it=it->next)
#define sysfs_get_dirent(sd,name) (sd)
#define sysfs_put(p) ((void)0)
#define lockdep_assert_held(x) ((void)0)
#define pci_info(...) ((void)0)
#define smp_load_acquire(p) (*(p))
#define atomic_read(p) (*(p))
#define pci_name(p) ((p)->name)
#define pci_upstream_bridge(p) ((p)->up)
#define switch_function(p) (!(p)->bad)
#define pci_dev_is_disconnected(p) ((p)->disconnected)
#define pci_pcie_type(p) (!(p)->bad)
#define PCI_EXP_TYPE_UPSTREAM 1
#define pci_find_ext_capability(p, id) (!(p)->no_dpc)
#define PCI_EXP_LNKCAP_DLLLARC 0x100000
#define PCI_EXP_SLTCAP_HPC 64
#define PCI_EXP_SLTCAP_PCP 2
#define PCI_EXP_LNKCAP 1
#define PCI_EXP_SLTCAP 2
#define FIELD_GET(mask,x) (((x)>>4)&63)
#define pcie_capability_read_dword(p,k,x) (*(x)=((k)==1?(p)->link:(p)->slot),(p)->no_reg)
static int strscpy(char *d,const char *s,unsigned n){
    if (strlen(s)>=n) return -1;
    strcpy(d,s);return (int)strlen(s);
}
"""

CASES = r"""
int main(void) {
    struct kernfs_node file = {1};
    struct pci_dev root = {.lab_root_epoch=9}, other={.lab_root_epoch=9};
    struct pci_dev up={.up=&root,.name="0000:41:00.0"};
    struct pci_dev a={.up=&up,.name="0000:42:00.0",.lab_gpu_guard=1};
    struct pci_dev b=a;
    b.name="0000:42:01.0";
    a.next=&b;up.subordinate=&a;
    a.dev.kobj.sd=&file;
    remember_owner(&up);assert(!owner.valid);
    b.dev.kobj.sd=&file;
    b.is_pciehp=1;remember_owner(&up);assert(!owner.valid);b.is_pciehp=0;
    b.lab_gpu_guard=0;remember_owner(&up);assert(!owner.valid);b.lab_gpu_guard=1;
    b.lab_gpu_isolate=1;remember_owner(&up);assert(!owner.valid);b.lab_gpu_isolate=0;
    remember_owner(&up);assert(owner.valid);
    sizing_root=&root;sizing_epoch=9;
    struct pci_dev bridge=up;
    struct pci_dev slot={.up=&bridge,.is_pciehp=1,.is_hotplug_bridge=1,
                         .slot=64,.link=0x100100,.name=a.name};
    for (int i=0;i<16;i++) {
        struct pci_dev p=slot;
        bridge=up;sizing_root=&root;root.lab_root_epoch=9;
        switch(i) {
        case 0:break;
        case 1:p.name=b.name;break;
        case 2:p.name="0000:42:02.0";break;
        case 3:bridge.up=&other;break;
        case 4:bridge.name="0000:41:01.0";break;
        case 5:root.lab_root_epoch++;break;
        case 6:p.slot|=2;break;
        case 7:p.no_reg=1;break;
        case 8:p.no_dpc=1;break;
        case 9:p.slot=~0U;break;
        case 10:p.dev.driver=1;break;
        case 11:p.disconnected=1;break;
        case 12:sizing_root=NULL;break;
        case 13:p.link=0;break;
        case 14:bridge.bad=1;break;
        case 15:owner.valid=false;break;
        }
        retain_owner(&p);
        assert(p.is_hotplug_bridge==(i>=2) && p.is_pciehp==(i>=2));
    }
    return 0;
}
"""


class Ownership(unittest.TestCase):
    def test_paired_rescan(self):
        src = Path(__file__).with_name('lab_branch_guard.c').read_text()
        code = src[src.index('struct slot_owner {'):src.index('static int defer_probe(')]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'test'
            subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror',
                            '-x', 'c', '-', '-o', target], input=STUB + code + CASES,
                           text=True, check=True)
            subprocess.run([target], check=True)


if __name__ == '__main__':
    unittest.main()
