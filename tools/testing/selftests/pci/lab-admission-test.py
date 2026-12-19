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
struct pci_dev { int vendor,device,devfn,dpc_cap; const char *name; struct pci_dev *port; };
static char lab_root[]="root", lab_port[]="dsp0";
static s64 now;
#define ktime_get_ns() now
"""
test += body[body.index('static atomic64_t lab_pause_until'):body.index('EXPORT_SYMBOL_GPL(pci_lab_gpu_fault_state)')]
test += r"""
int main(void) {
 struct pci_dev a={0x11f8,0x4052,0,1,"dsp0",NULL}, b=a;
 struct pci_dev x={0x10de,0x2b85,0,0,"target",&a}, y=x;
 b.name="dsp1"; y.port=&b;
 assert(pci_lab_gpu_fault_state(&x)==0);
 pci_lab_gpu_dpc(&b); assert(pci_lab_gpu_fault_state(&x)==0);
 pci_lab_gpu_rxerr(&a); now=3212000;
 assert(pci_lab_gpu_fault_state(&x)==1 && pci_lab_gpu_fault_state(&y)==-1);
 now=250000000; assert(pci_lab_gpu_fault_state(&x)==0);
 pci_lab_gpu_rxerr(&a); now+=24921000; pci_lab_gpu_dpc(&a);
 now+=179734000; assert(pci_lab_gpu_fault_state(&x)==2);
 pci_lab_gpu_rxerr(&a); now+=1000000000;
 assert(pci_lab_gpu_fault_state(&x)==2 && pci_lab_gpu_fault_state(&y)==-1);
 x.devfn=1; assert(pci_lab_gpu_fault_state(&x)==-1);
 puts("PASS RxErr admission, expiry, selected DPC latch, sibling and audio exclusion");
}
"""
release = body[body.index('static int lab_release('):]
assert release.index('!list_empty') < release.index('atomic_set_release') < release.index('pcie_capability_clear_word')
assert body.count('atomic_set_release(&lab_dpc_closed, 0)') == 1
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
