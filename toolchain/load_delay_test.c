// SPDX-License-Identifier: GPL-2.0-only
/*
 * Atomic operations on a pointer that has just been loaded, for
 * check_load_delay.py: without a nop between the load and the ll, the RLX4181
 * uses the previous value of the pointer register. Compiled, never run.
 *
 * GCC inserts that nop itself in most functions. In one that contains inline
 * assembly, it leaves the nop to the assembler: hence the empty asm.
 */
#define LEAVE_NOPS_TO_THE_ASSEMBLER() __asm__ volatile("")

int fetch_add(int **p)
{
	LEAVE_NOPS_TO_THE_ASSEMBLER();
	return __atomic_fetch_add(*p, 1, __ATOMIC_ACQ_REL);
}

int fetch_add_relaxed(int **p)
{
	LEAVE_NOPS_TO_THE_ASSEMBLER();
	return __atomic_fetch_add(*p, 1, __ATOMIC_RELAXED);
}

int exchange(int **p, int v)
{
	LEAVE_NOPS_TO_THE_ASSEMBLER();
	return __atomic_exchange_n(*p, v, __ATOMIC_SEQ_CST);
}

int compare_exchange(int **p, int old, int new)
{
	LEAVE_NOPS_TO_THE_ASSEMBLER();
	return __atomic_compare_exchange_n(*p, &old, new, 0, __ATOMIC_SEQ_CST,
					   __ATOMIC_RELAXED);
}

int fetch_or_byte(unsigned char **p)
{
	LEAVE_NOPS_TO_THE_ASSEMBLER();
	return __atomic_fetch_or(*p, 1, __ATOMIC_SEQ_CST);
}
