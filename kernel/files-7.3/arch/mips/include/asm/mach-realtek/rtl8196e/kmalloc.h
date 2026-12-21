/* SPDX-License-Identifier: GPL-2.0 */
#ifndef __ASM_MACH_REALTEK_RTL8196E_KMALLOC_H
#define __ASM_MACH_REALTEK_RTL8196E_KMALLOC_H

/*
 * The RLX4181 L1 D-cache line is 16 bytes: c-lexra.c sets
 * dcache.linesz = 16, and a cold-walk timing on the RTL8196E shows one
 * miss per 16 bytes. Cache maintenance for non-coherent DMA works on
 * whole lines, so a kmalloc buffer aligned to 16 bytes never shares a
 * line with another object.
 *
 * Without this header, mach-generic/kmalloc.h sets ARCH_DMA_MINALIGN to
 * 128 on every non-coherent system, which makes kmalloc-128 the smallest
 * kmalloc cache: each allocation of 1 to 128 bytes takes 128 bytes.
 */
#define ARCH_DMA_MINALIGN	16

#endif /* __ASM_MACH_REALTEK_RTL8196E_KMALLOC_H */
