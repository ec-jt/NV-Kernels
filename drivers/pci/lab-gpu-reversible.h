/* SPDX-License-Identifier: GPL-2.0 */
#ifndef PCI_LAB_GPU_REVERSIBLE_H
#define PCI_LAB_GPU_REVERSIBLE_H

#include <linux/pci.h>
#include <linux/lab-gpu-guard.h>
#include <linux/sizes.h>

/* Reserve for the largest approved GPU, its audio and optional resources. */
#define LAB_GPU_NP_SIZE		(SZ_64M + SZ_1M)
#define LAB_GPU_PREF_SIZE	(SZ_32G + SZ_256M + SZ_64M + SZ_1M)

#if defined(CONFIG_X86_64) && defined(CONFIG_PCI_QUIRKS) && defined(CONFIG_SYSFS)
void pci_lab_gpu_arm(struct pci_dev *port, struct pci_dev *root);
bool pci_lab_gpu_discover(struct pci_dev *port, struct pci_dev *root);
void pci_lab_gpu_rxerr(struct pci_dev *port);
void pci_lab_gpu_dpc(struct pci_dev *port);
bool pci_lab_gpu_reserve(struct pci_bus *bus);
bool pci_lab_gpu_pair(struct pci_bus *bus);
bool pci_lab_gpu_reversible(struct pci_dev *port);
void pci_lab_gpu_reprobe(struct pci_dev *port);
void pci_lab_gpu_add_files(struct pci_dev *port);
void pci_lab_gpu_del_files(struct pci_dev *port);
#else
static inline void pci_lab_gpu_arm(struct pci_dev *port, struct pci_dev *root) { }
static inline bool pci_lab_gpu_discover(struct pci_dev *port, struct pci_dev *root)
{
	return false;
}
static inline void pci_lab_gpu_rxerr(struct pci_dev *port) { }
static inline void pci_lab_gpu_dpc(struct pci_dev *port) { }
static inline bool pci_lab_gpu_reversible(struct pci_dev *port)
{
	return false;
}
static inline void pci_lab_gpu_reprobe(struct pci_dev *port) { }
static inline void pci_lab_gpu_add_files(struct pci_dev *port) { }
static inline void pci_lab_gpu_del_files(struct pci_dev *port) { }
static inline bool pci_lab_gpu_pair(struct pci_bus *bus)
{
	return false;
}
static inline bool pci_lab_gpu_reserve(struct pci_bus *bus)
{
	return false;
}
#endif

#endif
