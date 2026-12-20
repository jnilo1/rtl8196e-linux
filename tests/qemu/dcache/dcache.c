// SPDX-License-Identifier: GPL-2.0-only
/*
 * dcache.c - QEMU TCG plugin: RLX4181 L1 D-cache model for placement studies.
 *
 * Counts the data-cache misses of loads and stores, and which kernel data
 * lines take them. The cache is 8 KiB with 16-byte lines (datasheet and
 * c-lexra.c). It is 2-way: dcache_probe.c on a Lidl board shows a step at
 * three lines for strides of 4, 8 and 16 KiB, so ways=2 is the default and
 * 1 or 4 remain for what-if studies.
 *
 * What the board measurement supports: 2 ways, and LRU (or FIFO) replacement,
 * which a cyclic walk cannot tell apart. What the model assumes beyond it:
 *   - LRU rather than FIFO, physically indexed;
 *   - a store miss fills the line, as a load miss does (write-allocate);
 *   - KSEG1 and device accesses do not touch the cache;
 *   - "cache 0x15, off(base)" drops one line and a 0 -> 1 edge of CCTL bit 0
 *     or bit 9 drops them all (c-lexra.c: CACHE_DCACHE_FLUSH and
 *     CCTL_DCACHE_FLUSH); write-back alone changes nothing here.
 *
 * win_lo/win_hi name a candidate D-MEM placement: accesses to that KSEG0
 * range (at most 8 KiB) bypass the cache and are counted apart. The window is
 * a what-if on the plugin's side: the guest need not turn D-MEM on, and the
 * kernel's data need not move.
 *
 * A trigger PC closes an interval before that instruction runs, as in
 * icache.c. The cache stays warm across intervals.
 *
 * Args: out=FILE ways=1|2|4 (default 2) trigger=0xADDR
 *       win_lo=0xADDR win_hi=0xADDR
 *
 * Output, one block per interval:
 *   interval N k_load .. k_store .. k_miss ..   accesses by kernel code
 *              u_load .. u_store .. u_miss ..   accesses by user code
 *              w_load .. w_store ..             accesses in the window
 *              uncached ..                      KSEG1 and device accesses
 *              inval_line .. inval_all ..       invalidations seen
 *   D <KSEG0 line> <accesses> <misses>          per cached KSEG0 data line
 *   end N
 */
#include <glib.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

#define LINE 16
#define SIZE 8192
#define MAX_WAYS 4
#define MAX_SETS (SIZE / LINE)

#define OP_CACHE 0x2f
#define CACHE_DCACHE_FLUSH 0x15
#define CCTL_DINVAL 0x001
#define CCTL_DWB_INVAL 0x200

static unsigned ways = 2, sets;
static uint64_t tags[MAX_SETS][MAX_WAYS];
static uint8_t valid[MAX_SETS][MAX_WAYS];
static uint32_t stamp[MAX_SETS][MAX_WAYS];   /* last use, for LRU */
static uint32_t clock_now;

static uint64_t trig, win_lo, win_hi;
static FILE *out;
static unsigned interval;

static uint64_t k_load, k_store, k_miss, u_load, u_store, u_miss;
static uint64_t w_load, w_store, uncached, inval_line, inval_all;
static GHashTable *dacc;            /* KSEG0 line -> accesses */
static GHashTable *dmiss;           /* KSEG0 line -> misses */

static struct qemu_plugin_register *gpr[32];
static GByteArray *regbuf;
static uint32_t cctl;

static void bump(GHashTable *h, uint32_t line)
{
    gpointer key = GUINT_TO_POINTER(line);
    guint v = GPOINTER_TO_UINT(g_hash_table_lookup(h, key));
    g_hash_table_insert(h, key, GUINT_TO_POINTER(v + 1));
}

/* Returns 1 on a miss; the line is in the cache afterwards. */
static int access_line(uint64_t pline)
{
    unsigned set = (pline / LINE) % sets;
    uint64_t tag = pline / LINE / sets;
    unsigned victim = 0;

    clock_now++;
    for (unsigned w = 0; w < ways; w++) {
        if (valid[set][w] && tags[set][w] == tag) {
            stamp[set][w] = clock_now;
            return 0;
        }
    }
    for (unsigned w = 0; w < ways; w++) {
        if (!valid[set][w]) {
            victim = w;
            break;
        }
        if (stamp[set][w] < stamp[set][victim]) {
            victim = w;
        }
    }
    tags[set][victim] = tag;
    valid[set][victim] = 1;
    stamp[set][victim] = clock_now;
    return 1;
}

static void drop_line(uint64_t pline)
{
    unsigned set = (pline / LINE) % sets;
    uint64_t tag = pline / LINE / sets;

    for (unsigned w = 0; w < ways; w++) {
        if (valid[set][w] && tags[set][w] == tag) {
            valid[set][w] = 0;
        }
    }
}

static void dump(void)
{
    GHashTableIter it;
    gpointer k, v;

    fprintf(out, "interval %u k_load %" PRIu64 " k_store %" PRIu64 " k_miss %" PRIu64
            " u_load %" PRIu64 " u_store %" PRIu64 " u_miss %" PRIu64
            " w_load %" PRIu64 " w_store %" PRIu64 " uncached %" PRIu64
            " inval_line %" PRIu64 " inval_all %" PRIu64 "\n",
            interval, k_load, k_store, k_miss, u_load, u_store, u_miss,
            w_load, w_store, uncached, inval_line, inval_all);
    g_hash_table_iter_init(&it, dacc);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        guint m = GPOINTER_TO_UINT(g_hash_table_lookup(dmiss, k));
        fprintf(out, "D %08x %u %u\n", GPOINTER_TO_UINT(k), GPOINTER_TO_UINT(v), m);
    }
    fprintf(out, "end %u\n", interval);
    fflush(out);
    interval++;
    k_load = k_store = k_miss = u_load = u_store = u_miss = 0;
    w_load = w_store = uncached = inval_line = inval_all = 0;
    g_hash_table_remove_all(dacc);
    g_hash_table_remove_all(dmiss);
}

static bool kseg0(uint32_t a)
{
    return a >= 0x80000000u && a < 0xa0000000u;
}

static bool kseg1(uint32_t a)
{
    return a >= 0xa0000000u && a < 0xc0000000u;
}

static void mem(unsigned int cpu, qemu_plugin_meminfo_t info, uint64_t vaddr64, void *data)
{
    uint32_t pc = GPOINTER_TO_UINT(data);
    uint32_t vaddr = vaddr64;
    bool store = qemu_plugin_mem_is_store(info);
    bool kernel = pc >= 0x80000000u;
    struct qemu_plugin_hwaddr *hw = qemu_plugin_get_hwaddr(info, vaddr64);
    uint32_t last = vaddr + (1u << qemu_plugin_mem_size_shift(info)) - 1;
    uint64_t phys;

    if (!hw || qemu_plugin_hwaddr_is_io(hw) || kseg1(vaddr)) {
        uncached++;
        return;
    }
    if (vaddr >= win_lo && vaddr < win_hi) {
        if (store) {
            w_store++;
        } else {
            w_load++;
        }
        return;
    }
    if (kernel) {
        if (store) {
            k_store++;
        } else {
            k_load++;
        }
    } else if (store) {
        u_store++;
    } else {
        u_load++;
    }
    phys = qemu_plugin_hwaddr_phys_addr(hw);
    /* an access is within one line unless it is unaligned across two */
    for (uint32_t v = vaddr & ~(LINE - 1); v <= (last & ~(LINE - 1)); v += LINE) {
        uint64_t pline = (phys & ~(uint64_t)(LINE - 1)) + (v - (vaddr & ~(LINE - 1)));
        int miss = access_line(pline);

        if (kernel) {
            k_miss += miss;
        } else {
            u_miss += miss;
        }
        if (kseg0(v)) {
            bump(dacc, v);
            if (miss) {
                bump(dmiss, v);
            }
        }
    }
}

static bool read_gpr(unsigned n, uint32_t *value)
{
    if (!n) {
        *value = 0;
        return true;
    }
    if (!gpr[n]) {
        return false;
    }
    g_byte_array_set_size(regbuf, 0);
    if (!qemu_plugin_read_register(gpr[n], regbuf) || regbuf->len < 4) {
        return false;
    }
    /* big-endian guest: the low 32 bits are the last four bytes */
    const uint8_t *b = regbuf->data + regbuf->len - 4;
    *value = (uint32_t)b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3];
    return true;
}

/* cache 0x15, off(base): drop that line. Only KSEG0 addresses are followed. */
static void cache_op(unsigned int cpu, void *data)
{
    uint32_t op = GPOINTER_TO_UINT(data), base;

    if (!read_gpr((op >> 21) & 31, &base)) {
        g_error("dcache: cannot read the base register of a cache instruction");
    }
    uint32_t addr = base + (int16_t)(op & 0xffff);
    if (kseg0(addr)) {
        drop_line((addr & 0x1fffffff) & ~(uint64_t)(LINE - 1));
        inval_line++;
    }
}

/* mtc0 rt, $20: a 0 -> 1 edge of an invalidate bit empties the cache */
static void cctl_write(unsigned int cpu, void *data)
{
    uint32_t op = GPOINTER_TO_UINT(data), value;

    if (!read_gpr((op >> 16) & 31, &value)) {
        g_error("dcache: cannot read the source register of mtc0 CCTL");
    }
    if (value & ~cctl & (CCTL_DINVAL | CCTL_DWB_INVAL)) {
        memset(valid, 0, sizeof(valid));
        inval_all++;
    }
    cctl = value;
}

static void boundary(unsigned int cpu, void *data)
{
    dump();
}

static void tb_trans(struct qemu_plugin_tb *tb, void *data)
{
    size_t n = qemu_plugin_tb_n_insns(tb);

    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint32_t pc = qemu_plugin_insn_vaddr(insn);
        uint8_t raw[4];

        if (trig && pc == trig) {
            qemu_plugin_register_vcpu_insn_exec_cb(insn, boundary, QEMU_PLUGIN_CB_NO_REGS, NULL);
        }
        qemu_plugin_register_vcpu_mem_cb(insn, mem, QEMU_PLUGIN_CB_NO_REGS, QEMU_PLUGIN_MEM_RW,
                                         GUINT_TO_POINTER(pc));
        if (qemu_plugin_insn_size(insn) != 4 || qemu_plugin_insn_data(insn, raw, 4) != 4) {
            continue;
        }
        uint32_t op = (uint32_t)raw[0] << 24 | raw[1] << 16 | raw[2] << 8 | raw[3];
        if (op >> 26 == OP_CACHE && ((op >> 16) & 31) == CACHE_DCACHE_FLUSH) {
            qemu_plugin_register_vcpu_insn_exec_cb(insn, cache_op, QEMU_PLUGIN_CB_R_REGS,
                                                  GUINT_TO_POINTER(op));
        } else if ((op & 0xffe0ffff) == 0x4080a000) {     /* mtc0 rt, $20, 0 */
            qemu_plugin_register_vcpu_insn_exec_cb(insn, cctl_write, QEMU_PLUGIN_CB_R_REGS,
                                                  GUINT_TO_POINTER(op));
        }
    }
}

static void vcpu_init(unsigned int cpu, void *data)
{
    GArray *regs = qemu_plugin_get_registers();

    for (guint i = 0; i < regs->len; i++) {
        qemu_plugin_reg_descriptor *d = &g_array_index(regs, qemu_plugin_reg_descriptor, i);
        char *end;

        if (d->name[0] == 'r' && g_ascii_isdigit(d->name[1])) {
            unsigned long n = strtoul(d->name + 1, &end, 10);
            if (!*end && n < 32) {
                gpr[n] = d->handle;
            }
        }
    }
    g_array_free(regs, true);
}

static void at_exit(void *data)
{
    dump();
    fclose(out);
    g_hash_table_destroy(dacc);
    g_hash_table_destroy(dmiss);
    g_byte_array_free(regbuf, true);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    const char *path = "dcache.out";

    if (!info->system_emulation || info->system.smp_vcpus != 1) {
        return -1;
    }
    for (int i = 0; i < argc; i++) {
        const char *arg = argv[i];
        const char *v = strchr(arg, '=');
        char *end;

        if (!v || !v[1]) {
            return -1;
        }
        if (g_str_has_prefix(arg, "out=")) {
            path = v + 1;
            continue;
        }
        uint64_t value = g_ascii_strtoull(v + 1, &end, 0);
        if (*end || value > UINT32_MAX) {
            return -1;
        }
        if (g_str_has_prefix(arg, "ways=")) {
            ways = value;
        } else if (g_str_has_prefix(arg, "trigger=")) {
            trig = value;
        } else if (g_str_has_prefix(arg, "win_lo=")) {
            win_lo = value;
        } else if (g_str_has_prefix(arg, "win_hi=")) {
            win_hi = value;
        } else {
            return -1;
        }
    }
    if (ways != 1 && ways != 2 && ways != 4) {
        return -1;
    }
    if (win_hi < win_lo || win_hi - win_lo > SIZE ||
        (win_lo != win_hi && (!kseg0(win_lo) || !kseg0(win_hi - 1)))) {
        return -1;
    }
    sets = SIZE / LINE / ways;
    out = fopen(path, "w");
    if (!out) {
        return -1;
    }
    dacc = g_hash_table_new(NULL, NULL);
    dmiss = g_hash_table_new(NULL, NULL);
    regbuf = g_byte_array_new();
    qemu_plugin_register_vcpu_init_cb(id, vcpu_init, NULL);
    qemu_plugin_register_vcpu_tb_trans_cb(id, tb_trans, NULL);
    qemu_plugin_register_atexit_cb(id, at_exit, NULL);
    return 0;
}
