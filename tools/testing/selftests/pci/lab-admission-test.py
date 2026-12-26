#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Compile the actual selected-port decision functions with mock time and PCI."""
import subprocess
import tempfile
from pathlib import Path

src = (Path(__file__).resolve().parents[4] / 'drivers/pci').resolve()
body = (src / 'lab-gpu-reversible.c').read_text()
test = r"""
#include <assert.h>
#include <stdio.h>
#include <strings.h>
typedef long long s64, atomic64_t;
typedef unsigned long long resource_size_t;
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define SZ_16M (16ULL << 20)
#define SZ_64M (64ULL << 20)
#define SZ_16G (16ULL << 30)
#define SZ_32G (32ULL << 30)
typedef int atomic_t;
#define ATOMIC_INIT(x) x
#define ATOMIC64_INIT(x) x
#define NSEC_PER_MSEC 1000000LL
#define PCI_VENDOR_ID_NVIDIA 0x10de
#define dev_info_ratelimited(...)
#define atomic64_set(p,n) (*(p)=(n))
#define atomic_set_release atomic64_set
#define atomic64_read(p) (*(p))
#define atomic_read_acquire atomic64_read
#define pci_upstream_bridge(d) ((d)->port)
#define pci_name(d) ((d)->name)
#include <stdbool.h>
#define smp_load_acquire(p) (*(p))
#define smp_store_release atomic64_set
#define atomic_inc_return(p) ((void)++*(p))
#define pci_pcie_type(p) ((p)->type)
#define PCI_EXP_TYPE_ROOT_PORT 4
struct pci_dev { int vendor,device,devfn,dpc_cap; int type; struct pci_dev *port;
 bool lab_gpu_guard; int lab_parent_epoch,lab_root_epoch,lab_dpc_closed; s64 lab_pause_until; };
static s64 now;
#define ktime_get_ns() now
static int controls;
#define lab_binding_for(p) ((p)->port != NULL)
#define lab_create_control(p) ((void)++controls)
"""
test += body[body.index('void pci_lab_gpu_arm('):body.index('/* The PCI core has scanned')]
test += body[body.index('int pci_lab_gpu_fault_state('):body.index('EXPORT_SYMBOL_GPL(pci_lab_gpu_fault_state)')]
test += r"""
int main(void) {
 const int models[] = {0x2b85, 0x2c05, 0x2684};
 struct pci_dev root[4]={0},up[4]={0},port[8]={0},gpu[8]={0},x, fresh;
 for (int i=0; i<8; ++i) {
  root[i/2].type=4;
  up[i/2].port=&root[i/2];
  port[i].dpc_cap=1; port[i].port=&up[i/2];
  gpu[i]=(struct pci_dev){.vendor=0x10de,.device=models[i%3],.port=&port[i]};
  assert(pci_lab_gpu_fault_state(&gpu[i])==-1);
  pci_lab_gpu_arm(&port[i],&root[i/2]);
  assert(pci_lab_gpu_fault_state(&gpu[i])==0);
 }
 x=gpu[0]; x.device=0x2b87; assert(pci_lab_gpu_fault_state(&x)==-1);
 x=gpu[2]; x.vendor=0x1234; assert(pci_lab_gpu_fault_state(&x)==-1);
 pci_lab_gpu_rxerr(&port[1]); now=3212000;
 assert(pci_lab_gpu_fault_state(&gpu[1])==1 && !pci_lab_gpu_fault_state(&gpu[0]));
 now=250000000; assert(!pci_lab_gpu_fault_state(&gpu[1]));
 pci_lab_gpu_rxerr(&port[1]); now+=25123000; pci_lab_gpu_dpc(&root[0]);
 for (int i=0;i<8;i++) assert(pci_lab_gpu_fault_state(&gpu[i])==(i<2 ? 2:0));
 pci_lab_gpu_arm(&port[1],&root[0]); assert(pci_lab_gpu_fault_state(&gpu[1])==2);
 assert(controls==8);
 fresh=(struct pci_dev){.dpc_cap=1,.port=&up[0]};
 pci_lab_gpu_arm(&fresh,&root[0]);
 assert(controls==9);
 x=gpu[1]; x.port=&fresh; assert(!pci_lab_gpu_fault_state(&x));
 assert(pci_lab_gpu_fault_state(&gpu[1])==2);
 pci_lab_gpu_dpc(&port[5]); pci_lab_gpu_rxerr(&port[5]); now+=1000000000;
 assert(pci_lab_gpu_fault_state(&gpu[5])==2 && !pci_lab_gpu_fault_state(&gpu[4]));
 x.devfn=1; assert(pci_lab_gpu_fault_state(&x)==-1);
 puts("PASS RxErr admission, expiry, selected DPC latch, sibling and audio exclusion");
}
"""
release = body[body.index('static int lab_release('):]
assert release.index('!list_empty') < release.index('atomic_set_release') < release.index('pcie_capability_clear_word')
assert body.count('atomic_set_release(&port->lab_dpc_closed, 0)') == 1
assert 'PCI_ERR_COR_RCVR' in (src/'pcie/aer.c').read_text()
assert 'pci_lab_gpu_dpc(pdev)' in (src/'pcie/dpc.c').read_text()
with tempfile.TemporaryDirectory() as temp:
    path = Path(temp)/'test.c'
    path.write_text(test)
    subprocess.run(['cc', '-Wall', '-Werror', '-DCONFIG_PCIE_DPC', str(path), '-o', temp+'/test'], check=True)
    subprocess.run([temp+'/test'], check=True)
    # With DPC disabled the kernel has no pci_dev.dpc_cap field.
    path.write_text(test.split('int main(void)')[0].replace(',dpc_cap;', ';'))
    subprocess.run(['cc', '-fsyntax-only', '-Werror', str(path)], check=True)
