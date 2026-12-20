/* SPDX-License-Identifier: GPL-2.0 */
#ifndef _LINUX_LAB_GPU_GUARD_H
#define _LINUX_LAB_GPU_GUARD_H

struct pci_dev;

/* A version change requires a driver review even if the symbol is unchanged. */
#define PCI_LAB_GPU_GUARD_ABI 1

#if defined(CONFIG_X86_64) && defined(CONFIG_PCI_QUIRKS) && defined(CONFIG_SYSFS)
/* -1 unmanaged, 0 open, 1 receiver-error pause, 2 DPC closed. */
int pci_lab_gpu_fault_state(struct pci_dev *gpu);
#endif

#endif
