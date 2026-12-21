/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * dmem.S — bare-metal check of the QEMU model's D-MEM data window.
 *
 * Runs the four-stage SDRAM -> D-MEM copy of arch/mips/realtek/imem.S on a
 * scratch area and checks what the kernel sequence relies on. No kernel is
 * involved: the platform keeps .dram empty, so the kernel never takes that
 * path, and this program is what exercises it.
 *
 * Scratch area (KSEG0, SDRAM), three 8 KiB blocks:
 *
 *   A  WIN            the future .dram: the payload to move into D-MEM
 *   B  WIN + 8 KiB    what follows it in the image; stage (c) points the
 *                     window here so that its stores land in D-MEM
 *   G  WIN + 16 KiB   guard: nothing may write here
 *
 * Word i of a block filled with tag T holds T | (4 * i).
 *
 * Result on UART0, then the program loops:
 *
 *   dmem: PASS
 *   dmem: FAIL <n>     n = the check that failed (1-9 or G, see below)
 *
 * The window is only ever moved while D-MEM is off: whether the hardware
 * applies a new DW base while the window is on is not known, and nothing
 * here depends on it.
 */

#define UART0		0xb8002000
#define UART_LSR	0x14
#define UART_LSR_THRE	0x20

#define WIN		0x80200000
#define DMEM_SIZE	0x2000
#define BLK_A		(WIN)
#define BLK_B		(WIN + DMEM_SIZE)
#define BLK_G		(WIN + 2 * DMEM_SIZE)

#define TAG_A		0xa0000000	/* SDRAM content of A */
#define TAG_B		0xb0000000	/* SDRAM content of B */
#define TAG_G		0x60000000	/* SDRAM content of G */
#define TAG_S		0x50000000	/* SDRAM content of A once the payload is in D-MEM */
#define TAG_C		0xc0000000	/* written through the window only */

#define CCTL_DMEM_ON	0x00000400	/* CCTL bit 10, on a 0 -> 1 edge */
#define CCTL_DMEM_OFF	0x00000800	/* CCTL bit 11, on a 0 -> 1 edge */

	.set	mips1

	/* DW base/top = the 8 KiB block at KSEG0 address \addr */
	.macro	set_dw addr
	li	$8, ((\addr) & 0x0fffe000)
	mtc3	$8, $4
	nop
	nop
	li	$8, (((\addr) & 0x0fffe000) + DMEM_SIZE - 1)
	mtc3	$8, $5
	nop
	nop
	.endm

	.macro	cctl_edge bit
	mtc0	$0, $20
	nop
	nop
	li	$8, \bit
	mtc0	$8, $20
	nop
	nop
	.endm

	.macro	fill blk, tag
	li	$4, \blk
	li	$5, \tag
	jal	fill_block
	.endm

	/* check number \n: block \blk reads back as tag \tag */
	.macro	expect n, blk, tag
	li	$4, \blk
	li	$5, \tag
	li	$6, \n
	jal	check_block
	.endm

	.text
	.globl	_start
	.ent	_start
_start:
	/* COP3 usable, as _imem_dmem_init does */
	mfc0	$8, $12
	li	$9, 0x80000000
	or	$8, $8, $9
	mtc0	$8, $12
	nop
	nop

	fill	BLK_A, TAG_A
	fill	BLK_B, TAG_B
	fill	BLK_G, TAG_G

	/* 1: plain SDRAM, window off */
	expect	'1', BLK_A, TAG_A

	/* (a) DW = B, (b) D-MEM on */
	set_dw	BLK_B
	cctl_edge CCTL_DMEM_ON

	/* (c) backward word copy A -> B; the stores go to D-MEM */
	li	$10, DMEM_SIZE
	li	$8, (BLK_B + DMEM_SIZE - 4)
	li	$9, (BLK_A + DMEM_SIZE - 4)
1:
	lw	$12, 0($9)
	addiu	$9, $9, -4
	addiu	$10, $10, -4
	sw	$12, 0($8)
	addiu	$8, $8, -4
	bnez	$10, 1b

	/* 2: the window at B reads back the payload */
	expect	'2', BLK_B, TAG_A

	/* (d) D-MEM off */
	cctl_edge CCTL_DMEM_OFF

	/* 3: the copy did not reach the SDRAM behind the window */
	expect	'3', BLK_B, TAG_B

	/* the SDRAM under the future window now differs from the payload */
	fill	BLK_A, TAG_S

	/* (e) DW = A, D-MEM on */
	set_dw	BLK_A
	cctl_edge CCTL_DMEM_ON

	/* 4: loads at A come from D-MEM, which kept the payload while off */
	expect	'4', BLK_A, TAG_A

	/* 5: stores at A go to D-MEM */
	fill	BLK_A, TAG_C
	expect	'5', BLK_A, TAG_C

	/* 6: they did not reach the SDRAM behind the window */
	cctl_edge CCTL_DMEM_OFF
	expect	'6', BLK_A, TAG_S

	/* 7: D-MEM off does not invalidate its content */
	cctl_edge CCTL_DMEM_ON
	expect	'7', BLK_A, TAG_C

	/* 8: the same D-MEM is addressed by offset wherever the window sits */
	cctl_edge CCTL_DMEM_OFF
	set_dw	BLK_B
	cctl_edge CCTL_DMEM_ON
	expect	'8', BLK_B, TAG_C

	/* 9, G: with the window off, B and the guard are as first written */
	cctl_edge CCTL_DMEM_OFF
	expect	'9', BLK_B, TAG_B
	expect	'G', BLK_G, TAG_G

	la	$4, msg_pass
	jal	puts
hang:
	b	hang
	.end	_start

/* fill_block($4 = block, $5 = tag) */
	.ent	fill_block
fill_block:
	li	$8, 0
	li	$11, DMEM_SIZE
1:
	or	$9, $5, $8
	addu	$10, $4, $8
	sw	$9, 0($10)
	addiu	$8, $8, 4
	bne	$8, $11, 1b
	jr	$31
	.end	fill_block

/* check_block($4 = block, $5 = tag, $6 = check name, one ASCII character) */
	.ent	check_block
check_block:
	li	$8, 0
	li	$11, DMEM_SIZE
1:
	or	$9, $5, $8
	addu	$10, $4, $8
	lw	$12, 0($10)
	bne	$12, $9, fail
	addiu	$8, $8, 4
	bne	$8, $11, 1b
	jr	$31
	.end	check_block

/* fail($6 = check name): leave the window off, report, loop */
	.ent	fail
fail:
	cctl_edge CCTL_DMEM_OFF
	la	$4, msg_fail
	jal	puts
	move	$4, $6
	jal	putc
	li	$4, '\n'
	jal	putc
	b	hang
	.end	fail

/* putc($4 = character) */
	.ent	putc
putc:
	li	$8, UART0
1:
	lbu	$9, UART_LSR($8)
	andi	$9, $9, UART_LSR_THRE
	beqz	$9, 1b
	sb	$4, 0($8)
	jr	$31
	.end	putc

/* puts($4 = NUL-terminated string) */
	.ent	puts
puts:
	li	$8, UART0
1:
	lbu	$10, 0($4)
	beqz	$10, 3f
2:
	lbu	$9, UART_LSR($8)
	andi	$9, $9, UART_LSR_THRE
	beqz	$9, 2b
	sb	$10, 0($8)
	addiu	$4, $4, 1
	b	1b
3:
	jr	$31
	.end	puts

	.section .rodata
msg_pass:
	.asciz	"dmem: PASS\n"
msg_fail:
	.asciz	"dmem: FAIL "
