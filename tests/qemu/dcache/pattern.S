/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * pattern.S — bare-metal access patterns with a known miss count, to check
 * dcache.c (test_dcache.py holds the expected counts for 1, 2 and 4 ways).
 *
 * The program keeps everything in registers: its only data accesses are the
 * ones listed here. `mark` is the plugin's trigger: each call closes an
 * interval, so interval n holds what runs between mark n-1 and mark n.
 *
 * Addresses 8 KiB apart share a set whatever the associativity (8 KiB is a
 * multiple of every way size), so k such lines read in turn miss on every
 * access when k exceeds the number of ways, and k times in all otherwise.
 * Each phase uses lines of its own.
 *
 *   interval 0  nothing
 *   interval 1  2 lines in turn, 10 rounds
 *   interval 2  3 lines in turn, 10 rounds
 *   interval 3  5 lines in turn, 10 rounds
 *   interval 4  one line: store, load, cache 0x15, load, CCTL bit 9, load
 *   interval 5  4 loads through KSEG1
 *   interval 6  3 loads and 2 stores in WIN (the plugin's win_lo/win_hi),
 *               1 load just above it
 */

#define UART0		0xb8002000
#define UART_LSR	0x14
#define UART_LSR_THRE	0x20

#define AREA		0x80200000
#define WAY_SPAN	0x2000
#define WIN		0x80300000

	.set	mips1

	/* \k lines at AREA + \off, WAY_SPAN apart, read in turn 10 times */
	.macro	rounds k, off
	li	$10, 10
1:
	li	$4, (AREA + \off)
	li	$9, \k
2:
	lw	$8, 0($4)
	addiu	$4, $4, WAY_SPAN
	addiu	$9, $9, -1
	bnez	$9, 2b
	addiu	$10, $10, -1
	bnez	$10, 1b
	.endm

	.text
	.globl	_start
	.ent	_start
_start:
	jal	mark			/* closes interval 0 */

	rounds	2, 0x000
	jal	mark

	rounds	3, 0x100
	jal	mark

	rounds	5, 0x200
	jal	mark

	li	$4, (AREA + 0x300)
	sw	$0, 0($4)		/* miss */
	lw	$8, 0($4)		/* hit */
	.set	push
	.set	mips3
	cache	0x15, 0($4)
	.set	pop
	lw	$8, 0($4)		/* miss */
	mtc0	$0, $20
	nop
	nop
	li	$8, 0x200
	mtc0	$8, $20
	nop
	nop
	lw	$8, 0($4)		/* miss */
	mtc0	$0, $20
	nop
	nop
	jal	mark

	li	$4, (AREA + 0x400 + 0x20000000)
	lw	$8, 0($4)
	lw	$8, 4($4)
	lw	$8, 8($4)
	lw	$8, 12($4)
	jal	mark

	li	$4, WIN
	lw	$8, 0($4)
	lw	$8, 0x10($4)
	lw	$8, (WAY_SPAN - 4)($4)
	sw	$0, 0x20($4)
	sw	$0, 0x30($4)
	lw	$8, WAY_SPAN($4)	/* first word above the window: miss */
	jal	mark

	la	$4, msg_done
	li	$8, UART0
1:
	lbu	$10, 0($4)
	beqz	$10, hang
2:
	lbu	$9, UART_LSR($8)
	andi	$9, $9, UART_LSR_THRE
	beqz	$9, 2b
	sb	$10, 0($8)
	addiu	$4, $4, 1
	b	1b
hang:
	b	hang
	.end	_start

	.globl	mark
	.ent	mark
mark:
	jr	$31
	.end	mark

	.section .rodata
msg_done:
	.asciz	"pattern: done\n"
