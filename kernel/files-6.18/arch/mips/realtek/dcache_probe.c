// SPDX-License-Identifier: GPL-2.0
/*
 * dcache_probe.c - measure the RLX4181 data cache geometry from KSEG0.
 *
 * Why this exists
 * ---------------
 * The D-cache is documented as 8 KB with 16-byte lines, and its associativity
 * has no source, exactly as for the I-cache (see icache_probe.c): CP0 Config
 * reads zero on this part and the public datasheet is silent. Any estimate of
 * what a D-MEM placement could save counts conflict misses, and those depend
 * on the number of ways.
 *
 * There is no PMU and no CP0 Count, so timing is the only instrument.
 *
 * Method
 * ------
 * The same as icache_probe.c, with loads in place of fetches. Read one word
 * from each of N lines in turn, the lines one `stride` apart, in a loop that
 * keeps everything else in registers. Lines separated by a multiple of the
 * way size all map to the same set. With A ways the first A fit; the (A+1)th
 * evicts one and every later load misses. Sweeping N at a candidate way size
 * should show a step at N = A + 1.
 *
 * The arena is one high-order alloc_pages() allocation reached through KSEG0:
 * no TLB is consulted, the low address bits are the physical ones whatever
 * the indexing mode, and the arena is physically contiguous by construction.
 *
 * Every point is reported as the paired difference against a matched control:
 * the same number of lines over the same span, each shifted one line further
 * so that they land in consecutive distinct sets. Raw ns/load is never the
 * result -- only conflict minus control.
 *
 * What can blur the step:
 *
 *  - The replacement policy. A stable pattern across several base offsets is
 *    the read-out, not a single perfect knee.
 *  - The loop only loads. Nothing here says how a store miss behaves, nor
 *    what a write-back costs.
 *  - The loop's own stack and the timekeeper are touched outside the timed
 *    loads only; the loop body is checked to hold a single load (see
 *    touch_lines()).
 *
 * Timer resolution
 * ----------------
 * The rtl819x clocksource runs at 25 kHz: ktime_get_ns() moves in 40 us
 * steps, longer than most batches here (200 traversals of 1 to 12 loads).
 * A median of batch timings would keep that quantisation. Each point is
 * instead the sum of BATCHES batch durations divided by the loads they
 * made, and every batch starts after a random spin with interrupts enabled,
 * so its start falls at a uniform phase within a tick. A quantised duration
 * is then an unbiased estimate of the true one, and the error of the sum
 * shrinks as the square root of BATCHES. Conflict and control batches
 * alternate, so a slow drift hits both alike.
 *
 * Safety
 * ------
 * Nothing runs at boot. The sweep executes only on an explicit read of
 * /proc/rtl8196e_dcache_probe (mode 0400, root only). Each timed batch runs
 * under local_irq_save(): 200 traversals of at most 12 lines, 2400 loads;
 * the random spin between batches runs with interrupts enabled. The
 * miss penalty is not known (it is what the probe reads), so neither is the
 * longest batch: about a quarter of a millisecond if a miss costs 100 ns.
 * icache_probe.c runs 2000 traversals; the batch is ten times shorter here
 * because the board is a gateway in service, whose UART must not
 * overrun while interrupts are masked. Masking interrupts does not stop the
 * clocksource but defers clockevents. The arena is only read.
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/proc_fs.h>
#include <linux/seq_file.h>
#include <linux/mm.h>
#include <linux/gfp.h>
#include <linux/random.h>
#include <linux/sched.h>
#include <linux/ktime.h>
#include <linux/math64.h>
#include <linux/irqflags.h>
#include <linux/compiler.h>
#include <asm/page.h>

#define LINE_BYTES	16		/* documented D-cache line */
#define BATCHES		64		/* timed batches summed per point */
#define ITERS		200		/* traversals inside one timed batch */
#define DITHER_SPINS	32768		/* upper bound of the pre-batch spin */

/*
 * Candidate way sizes for an 8 KB cache: direct-mapped -> 8 KB, 2-way -> 4 KB,
 * 4-way -> 2 KB, 8-way -> 1 KB. A stride of 16 KB is included as a consistency
 * check: it must alias exactly like 8 KB does if the cache really is 8 KB.
 */
static const unsigned int strides[] = { 1024, 2048, 4096, 8192, 16384 };
static const unsigned int lines[]   = { 1, 2, 3, 4, 5, 6, 8, 10, 12 };

/*
 * Several base offsets = several cache colours. A geometry that only shows up
 * at one of them is not a geometry.
 */
static const unsigned int base_offsets[] = { 0, 64, 512, 2048 + 128 };

struct probe_arena {
	struct page	*pages;
	unsigned int	order;
	void		*va;		/* KSEG0 */
	unsigned long	size;
};

/*
 * `iters` traversals of `n` lines, `step` bytes apart from `base`. The inner
 * loop must hold one load and no other memory access: with -O2 the compiler
 * keeps base, step, n and iters in registers. Check it after any change to
 * the build flags (objdump -d dcache_probe.o, one lw in the inner loop).
 */
static noinline void touch_lines(unsigned long base, unsigned long step,
				 int n, long iters)
{
	do {
		unsigned long p = base;
		int i = n;

		do {
			(void)READ_ONCE(*(const u32 *)p);
			p += step;
		} while (--i);
	} while (--iters);
}

/*
 * Register-only spin of a random length, interrupts enabled: it moves the
 * start of the next batch to a random phase of the 40 us clocksource tick.
 */
static noinline void dither(void)
{
	u32 i = get_random_u32_below(DITHER_SPINS);

	while (i--)
		barrier();
}

/* One timed batch: ITERS traversals, interrupts masked. Returns ns. */
static u64 time_batch(unsigned long base, unsigned long step, int n)
{
	unsigned long flags;
	u64 t0, t1;

	touch_lines(base, step, n, 4);	/* warm the lines back in */
	dither();
	local_irq_save(flags);
	t0 = ktime_get_ns();
	touch_lines(base, step, n, ITERS);
	t1 = ktime_get_ns();
	local_irq_restore(flags);
	return t1 - t0;
}

/*
 * Conflict minus control, in picoseconds per load, from BATCHES alternating
 * batches of each. No hardware 64-bit divide on this core: use div_u64().
 * The divisor is BATCHES * ITERS * n, at most 64 * 200 * 12, so it fits u32.
 */
static s64 time_pair(unsigned long base, unsigned long stride, int n)
{
	u64 sum_c = 0, sum_k = 0;
	u32 loads = (u32)BATCHES * ITERS * (u32)n;
	int r;

	for (r = 0; r < BATCHES; r++) {
		sum_c += time_batch(base, stride, n);
		sum_k += time_batch(base, stride + LINE_BYTES, n);
		/*
		 * A full sweep takes seconds on a PREEMPT_NONE kernel whose
		 * soft-lockup detector panics: yield between pairs.
		 */
		cond_resched();
	}
	return (s64)div_u64(sum_c * 1000ull, loads) -
	       (s64)div_u64(sum_k * 1000ull, loads);
}

static struct probe_arena arena;

static int arena_alloc(struct probe_arena *a)
{
	int order;

	/*
	 * Largest footprint: max stride * max lines, plus the control's skew.
	 * Try progressively smaller orders rather than fail.
	 */
	for (order = 6; order >= 4; order--) {
		a->pages = alloc_pages(GFP_KERNEL | __GFP_NOWARN, order);
		if (a->pages) {
			a->order = order;
			a->size = PAGE_SIZE << order;
			a->va = page_address(a->pages);
			return 0;
		}
	}
	return -ENOMEM;
}

static void arena_free(struct probe_arena *a)
{
	if (a->pages) {
		__free_pages(a->pages, a->order);
		a->pages = NULL;
	}
}

static int dcache_probe_show(struct seq_file *m, void *v)
{
	unsigned long phys_lo, phys_hi;
	int si, li, oi;

	if (arena_alloc(&arena)) {
		seq_puts(m, "arena: allocation failed, no contiguous region\n");
		return 0;
	}

	phys_lo = virt_to_phys(arena.va);
	phys_hi = phys_lo + arena.size - 1;

	seq_puts(m, "RLX4181 D-cache probe (KSEG0)\n");
	seq_printf(m, "arena  va 0x%08lx  phys 0x%08lx-0x%08lx  %lu KB (order %u)\n",
		   (unsigned long)arena.va, phys_lo, phys_hi,
		   arena.size >> 10, arena.order);
	seq_printf(m, "batch  %d traversals, IRQs masked; %d dithered batches summed per point\n",
		   ITERS, BATCHES);
	seq_printf(m, "line   %d bytes assumed\n\n", LINE_BYTES);

	seq_puts(m, "Values are ps/load: CONFLICT lines minus MATCHED CONTROL.\n"
		    "The control reads the same number of lines over the same\n"
		    "span, each shifted one line so they occupy consecutive\n"
		    "distinct sets. A step at N lines suggests associativity\n"
		    "N-1. Read a pattern stable across base offsets, not one\n"
		    "perfect knee.\n\n");

	for (oi = 0; oi < ARRAY_SIZE(base_offsets); oi++) {
		seq_printf(m, "=== base offset %u ===\n", base_offsets[oi]);
		seq_printf(m, "%8s", "stride");
		for (li = 0; li < ARRAY_SIZE(lines); li++)
			seq_printf(m, "%8u", lines[li]);
		seq_puts(m, "   <- lines\n");

		for (si = 0; si < ARRAY_SIZE(strides); si++) {
			unsigned int stride = strides[si];

			seq_printf(m, "%8u", stride);
			for (li = 0; li < ARRAY_SIZE(lines); li++) {
				unsigned long base = (unsigned long)arena.va
						   + base_offsets[oi];
				int n = lines[li];
				unsigned long need;

				/* the control's last line is the furthest load */
				need = (unsigned long)(n - 1) * (stride + LINE_BYTES)
				     + LINE_BYTES;
				if (base_offsets[oi] + need > arena.size) {
					seq_printf(m, "%8s", "-");
					continue;
				}

				seq_printf(m, "%8lld",
					   (long long)time_pair(base, stride, n));
			}
			seq_puts(m, "\n");
		}
		seq_puts(m, "\n");
	}

	arena_free(&arena);
	return 0;
}

static int dcache_probe_open(struct inode *inode, struct file *file)
{
	return single_open(file, dcache_probe_show, NULL);
}

static const struct proc_ops dcache_probe_ops = {
	.proc_open	= dcache_probe_open,
	.proc_read	= seq_read,
	.proc_lseek	= seq_lseek,
	.proc_release	= single_release,
};

static int __init dcache_probe_init(void)
{
	proc_create("rtl8196e_dcache_probe", 0400, NULL, &dcache_probe_ops);
	pr_info("rtl8196e: D-cache probe armed at /proc/rtl8196e_dcache_probe (read to run)\n");
	return 0;
}
late_initcall(dcache_probe_init);
