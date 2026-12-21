# SPDX-License-Identifier: GPL-2.0
"""Compile the guard decision functions against a PCI register fixture.

This tests topology, register checks and the epoch transition in userspace.
It cannot exercise locking, the parameter interface, real DMA or hotplug.
No running kernel access is required.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile

src=Path(__file__).with_name('lab_branch_guard.c').read_text()
logic=src[src.index('static bool switch_function'):src.index('#define SIZING_DRIVER')]
logic+=src[src.index('static bool stale_trigger'):src.index('static int ack_empty')]
headers=r"""
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <errno.h>
#include <assert.h>
typedef uint16_t u16;
typedef uint32_t u32;
#define PCI_EXP_LNKSTA 18
#define PCI_EXP_LNKSTA_LT 0x0800
#define PCI_EXP_LNKSTA_CLS 15
#define PCI_EXP_LNKSTA_CLS_16_0GB 4
#define PCI_EXP_LNKSTA_NLW 0x3f0
#define PCI_EXP_LNKSTA_DLLLA 0x2000
#define PCI_VENDOR_ID 0
#define PCI_COMMAND 4
#define PCI_COMMAND_IO 1
#define PCI_COMMAND_MEMORY 2
#define PCI_COMMAND_MASTER 4
#define PCI_EXP_DEVSTA 10
#define PCI_EXP_DEVSTA_TRPND 32
#define PCI_EXP_TYPE_DOWNSTREAM 6
#define PCI_EXP_TYPE_UPSTREAM 5
#define PCI_EXP_TYPE_ROOT_PORT 4
#define PCI_VENDOR_ID_NVIDIA 0x10de
#define PCI_VENDOR_ID_AMD 0x1022
#define PCI_CLASS_DISPLAY_VGA 0x0300
#define PCI_CLASS_MULTIMEDIA_HD_AUDIO 0x0403
#define PCI_PRIMARY_BUS 24
#define PCI_EXP_DPC_STATUS 8
#define PCI_EXP_DPC_STATUS_TRIGGER 1
#define PCI_EXP_DPC_RP_BUSY 16
#define PCI_EXP_DPC_STATUS_TRIGGER_RSN_FE 4
#define PCI_EXP_DPC_STATUS_INTERRUPT 8
#define PCI_EXP_DPC_CTL 6
#define PCI_EXP_DPC_SOURCE_ID 10
#define list_empty(x) (*(x)==NULL)
#define smp_load_acquire(x) (*(x))
#define FIELD_GET(mask,v) (((v)&(mask))>>4)
#define BIT(n) (1U<<(n))
#define pci_is_root_bus(bus) (!(bus)->parent)
#define pci_upstream_bridge(g) ((g)->bus->parent)
#define pci_pcie_type(g) ((g)->kind)
#define pci_dev_is_disconnected(g) ((g)->disconnected)
#define pci_lab_gpu_fault_state(g) ((g)->guard)
#define pci_info(...) ((void)0)
#define atomic_read(x) (*(x))
#define atomic_cmpxchg(x,old,new) __sync_val_compare_and_swap((x),(old),(new))
#define list_for_each_entry(d,list,field) for(d=*(list);d;d=d->next)
struct pci_bus {struct pci_dev *devices,*parent; int number; struct {int end;} busn_res;};
struct pci_dev {struct pci_bus *bus,*subordinate; struct pci_dev *next;
 unsigned vendor,device,class,kind,devfn,guard,disconnected,link_active_reporting,dpc_cap;
 int lab_root_epoch,lab_parent_epoch,lab_dpc_closed,lab_gpu_guard; u32 regs[512]; int read_failed;};
static struct pci_dev *sizing_root;
static int sizing_epoch,acknowledged;
static struct pci_dev root,up,mgmt,port[2],gpu[2],audio[2],intruder;
static struct pci_bus top,parent,sub,children[2];
static int race;
static void msleep(int n){
 assert(n==250);
 if(race==1)root.lab_root_epoch++;
 if(race==2)up.regs[PCI_COMMAND]=4;
 if(race==3)gpu[1].regs[PCI_VENDOR_ID]=0x2b8510de;
}
static int pci_read_config_dword(struct pci_dev*d,int offset,u32*v){*v=d->regs[offset];return d->read_failed;}
static int pci_read_config_word(struct pci_dev*d,int offset,u16*v){*v=d->regs[offset];return d->read_failed;}
#define pcie_capability_read_word pci_read_config_word
"""
main=r"""
/* Synthetic topology matching the lost switch. The register array uses
 * byte offsets as indices. Capability and standard offsets queried by the
 * guard are disjoint here. The two endpoint functions return all ones.
 */
static void setup(void){
 race=0;
 top=(struct pci_bus){.devices=&root};
 root=(struct pci_dev){.bus=&top,.subordinate=&parent,.vendor=0x1022,.kind=4,.link_active_reporting=1,.dpc_cap=0x100,.lab_root_epoch=17};
 root.regs[18]=0x3104;root.regs[24]=0x00444140;
 parent=(struct pci_bus){.parent=&root,.devices=&up,.number=0x41,.busn_res={.end=0x44}};
 up=(struct pci_dev){.vendor=0x11f8,.device=0x4052,.kind=5,.bus=&parent,.subordinate=&sub,.next=&mgmt};
 up.regs[18]=0x1104;up.regs[0]=0x405211f8;up.regs[10]=0xb;
 mgmt=(struct pci_dev){.vendor=0x11f8,.device=0x4052,.devfn=1,.bus=&parent,.class=0x058000};
 mgmt.regs[0]=0x405211f8;mgmt.regs[10]=0xb;
 sub=(struct pci_bus){.parent=&up,.devices=port};
 for(int i=0;i<2;i++){
  port[i]=(struct pci_dev){.vendor=0x11f8,.device=0x4052,.kind=6,.subordinate=&children[i],.bus=&sub,.next=i==0?&port[1]:NULL};
  children[i]=(struct pci_bus){.parent=&port[i],.devices=&gpu[i]};
  gpu[i]=(struct pci_dev){.vendor=0x10de,.class=0x030000,.bus=&children[i],.next=&audio[i]};
  audio[i]=(struct pci_dev){.vendor=0x10de,.class=0x040300,.bus=&children[i],.devfn=1};
  port[i].regs[0]=gpu[i].regs[0]=audio[i].regs[0]=~0U;
 }
}
static void late(void){
 setup();
 sizing_root=&root; sizing_epoch=17; acknowledged=0;
 children[1].number=0x44; children[1].devices=NULL;
 port[1].dpc_cap=0x100; port[1].lab_gpu_guard=1; port[1].lab_parent_epoch=17;
 port[1].regs[24]=0x444442; port[1].regs[18]=0x3104;
 port[1].regs[262]=9; port[1].regs[264]=5; port[1].regs[266]=0x4400;
}
#define REFUSE(statement) do {late();statement;assert(!stale_trigger(&port[1]));blocked++;}while(0)
#define VETO(statement) do {setup();statement;assert(close_branch(&up,NULL)<0);assert(root.lab_root_epoch==17);count++;}while(0)
int main(void){
 int blocked=0;
 late();assert(stale_trigger(&port[1]));
 REFUSE(acknowledged=1);
 REFUSE(port[1].lab_dpc_closed=1);
 REFUSE(sizing_epoch++);
 REFUSE(root.lab_root_epoch++);
 REFUSE(root.regs[264]=1);
 REFUSE(port[1].regs[264]=13);
 REFUSE(port[1].regs[264]=33);
 REFUSE(port[1].regs[266]=0x4300);
 REFUSE(port[1].regs[10]=32);
 REFUSE(port[1].regs[18]=0x3904);
 REFUSE(port[1].regs[262]=0);
 REFUSE(port[1].lab_gpu_guard=0);
 REFUSE(port[1].read_failed=1);
 REFUSE(children[1].devices=&gpu[1]);
 REFUSE(port[1].regs[24]=0x454442);
 printf("Empty-port fixture passed, 1 positive and %d vetoes\n",blocked);
 int count=0;
 int closed=0;
 setup();assert(close_branch(&up,&closed)==0 && closed==18 && root.lab_root_epoch==18);
 VETO(root.dpc_cap=0);
 VETO(root.regs[264]=16);
 VETO(root.regs[264]=1);
 VETO(up.regs[24]=0x444241);
 VETO(root.regs[24]=0x444240);
 VETO(mgmt.regs[4]=4);
 VETO(up.regs[4]=1);
 VETO(up.regs[4]=2);
 VETO(up.regs[4]=4);
 VETO(mgmt.regs[10]=32);
 VETO(up.regs[10]=32);
 VETO(mgmt.regs[0]=~0U);
 VETO(up.regs[0]=~0U);
 VETO(mgmt.next=&intruder);
 VETO(audio[0].next=&intruder);
 VETO(port[1].next=&intruder);
 VETO(port[0].next=NULL);
 VETO(gpu[1].next=NULL);
 VETO(gpu[0].guard=1);
 VETO(gpu[1].guard=2);
 VETO(root.regs[18]=0x1104);
 VETO(up.regs[18]=0x1084);
 VETO(up.regs[18]=0x1904);
 VETO(audio[1].regs[0]=0x22e810de);
 VETO(gpu[1].read_failed=1);
 VETO(port[0].read_failed=1);
 VETO(up.regs[18]=0x1103);
 VETO(race=2);
 VETO(race=3);
 setup();race=1;assert(close_branch(&up,NULL)==-EAGAIN && root.lab_root_epoch==18);
 printf("Register fixture passed, 1 positive, %d vetoes, 1 competing epoch\n",count);
}
"""
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / 'proof.c'
    p.write_text(headers+logic+main)
    subprocess.run([shutil.which('cc') or 'clang','-Wall','-Werror','-std=c11',p,'-o',p.with_suffix('')],check=True)
    subprocess.run([p.with_suffix('')],check=True)
