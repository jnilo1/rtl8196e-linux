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
 *   D <KSEG0 line> <accesses> <misses> <first> <inval> <capacity> <conflict>
 *                                               per cached KSEG0 data line
 *   P <pc> <accesses> <misses> <first> <inval> <capacity> <conflict>
 *          <sp_accesses> <sp_misses>            per instruction that accessed
 *                                               cached memory (kernel or user)
 *   S <set> <misses> <conflict>                 per set of the modelled cache
 *   end N
 *
 * Every miss of the modelled cache gets one class, in this order:
 *   first     the line was never accessed before (since the plugin started);
 *   inval     the line was dropped by an invalidation since its last access
 *             (cache 0x15 on that line, or a CCTL flush while it was held);
 *   capacity  a fully associative LRU cache of the same size would also miss;
 *   conflict  that fully associative cache would have held the line.
 * sp_* count the accesses whose base register is $sp (stack frames).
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

/* fully associative LRU shadow of the same size, for the capacity/conflict split */
#define FA_N (SIZE / LINE)
static uint64_t fa_line[FA_N];
static int fa_prev[FA_N], fa_next[FA_N], fa_head = -1, fa_tail = -1, fa_free[FA_N], fa_nfree;
static GHashTable *fa_map;          /* physical line number -> slot + 1 */

/* one bit per physical line: seen once, and invalidated since its last access */
#define PHYS_LINES ((256u << 20) / LINE)
static uint8_t *seen, *invpend;

struct pcstat {
    uint64_t acc, miss, first, inval, cap, conf, sp_acc, sp_miss;
};
struct linestat {
    uint32_t acc, miss, first, inval, cap, conf;
};
static GHashTable *pcs;             /* pc -> struct pcstat */
static GHashTable *lines;           /* KSEG0 line -> struct linestat */
static uint64_t set_miss[MAX_SETS], set_conf[MAX_SETS];

static struct qemu_plugin_register *gpr[32];
static GByteArray *regbuf;
static uint32_t cctl;

static bool bit_get(const uint8_t *map, uint64_t pline)
{
    uint64_t n = pline / LINE;

    return n < PHYS_LINES && (map[n / 8] >> (n % 8)) & 1;
}

static void bit_put(uint8_t *map, uint64_t pline, bool on)
{
    uint64_t n = pline / LINE;

    if (n >= PHYS_LINES) {
        return;
    }
    if (on) {
        map[n / 8] |= 1u << (n % 8);
    } else {
        map[n / 8] &= ~(1u << (n % 8));
    }
}

static void fa_unlink(int i)
{
    if (fa_prev[i] >= 0) {
        fa_next[fa_prev[i]] = fa_next[i];
    } else {
        fa_head = fa_next[i];
    }
    if (fa_next[i] >= 0) {
        fa_prev[fa_next[i]] = fa_prev[i];
    } else {
        fa_tail = fa_prev[i];
    }
}

static void fa_push_head(int i)
{
    fa_prev[i] = -1;
    fa_next[i] = fa_head;
    if (fa_head >= 0) {
        fa_prev[fa_head] = i;
    }
    fa_head = i;
    if (fa_tail < 0) {
        fa_tail = i;
    }
}

/* Returns 1 on a miss of the fully associative shadow; the line is in it afterwards. */
static int fa_access(uint64_t pline)
{
    gpointer key = GUINT_TO_POINTER((guint)(pline / LINE));
    int i = GPOINTER_TO_INT(g_hash_table_lookup(fa_map, key)) - 1;

    if (i >= 0) {
        fa_unlink(i);
        fa_push_head(i);
        return 0;
    }
    if (fa_nfree) {
        i = fa_free[--fa_nfree];
    } else {
        i = fa_tail;
        fa_unlink(i);
        g_hash_table_remove(fa_map, GUINT_TO_POINTER((guint)(fa_line[i] / LINE)));
    }
    fa_line[i] = pline;
    g_hash_table_insert(fa_map, key, GINT_TO_POINTER(i + 1));
    fa_push_head(i);
    return 1;
}

static void fa_drop(uint64_t pline)
{
    gpointer key = GUINT_TO_POINTER((guint)(pline / LINE));
    int i = GPOINTER_TO_INT(g_hash_table_lookup(fa_map, key)) - 1;

    if (i >= 0) {
        fa_unlink(i);
        g_hash_table_remove(fa_map, key);
        fa_free[fa_nfree++] = i;
    }
}

static void fa_reset(void)
{
    g_hash_table_remove_all(fa_map);
    fa_head = fa_tail = -1;
    fa_nfree = FA_N;
    for (int i = 0; i < FA_N; i++) {
        fa_free[i] = FA_N - 1 - i;
    }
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
    fa_drop(pline);
    bit_put(invpend, pline, true);
}

/* A whole-cache invalidation: every line either cache held is now pending. */
static void drop_all(void)
{
    for (unsigned s = 0; s < sets; s++) {
        for (unsigned w = 0; w < ways; w++) {
            if (valid[s][w]) {
                bit_put(invpend, (tags[s][w] * sets + s) * LINE, true);
            }
        }
    }
    for (int i = fa_head; i >= 0; i = fa_next[i]) {
        bit_put(invpend, fa_line[i], true);
    }
    memset(valid, 0, sizeof(valid));
    fa_reset();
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
    g_hash_table_iter_init(&it, lines);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        const struct linestat *l = v;
        fprintf(out, "D %08x %u %u %u %u %u %u\n", GPOINTER_TO_UINT(k),
                l->acc, l->miss, l->first, l->inval, l->cap, l->conf);
    }
    g_hash_table_iter_init(&it, pcs);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        const struct pcstat *p = v;
        fprintf(out, "P %08x %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64
                " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n", GPOINTER_TO_UINT(k),
                p->acc, p->miss, p->first, p->inval, p->cap, p->conf, p->sp_acc, p->sp_miss);
    }
    for (unsigned s = 0; s < sets; s++) {
        if (set_miss[s]) {
            fprintf(out, "S %u %" PRIu64 " %" PRIu64 "\n", s, set_miss[s], set_conf[s]);
        }
    }
    fprintf(out, "end %u\n", interval);
    fflush(out);
    interval++;
    k_load = k_store = k_miss = u_load = u_store = u_miss = 0;
    w_load = w_store = uncached = inval_line = inval_all = 0;
    g_hash_table_remove_all(lines);
    g_hash_table_remove_all(pcs);
    memset(set_miss, 0, sizeof(set_miss));
    memset(set_conf, 0, sizeof(set_conf));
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
    uint32_t pc = GPOINTER_TO_UINT(data) & ~1u;
    bool on_sp = GPOINTER_TO_UINT(data) & 1;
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
    struct pcstat *ps = g_hash_table_lookup(pcs, GUINT_TO_POINTER(pc));
    if (!ps) {
        ps = g_new0(struct pcstat, 1);
        g_hash_table_insert(pcs, GUINT_TO_POINTER(pc), ps);
    }
    /* an access is within one line unless it is unaligned across two */
    for (uint32_t v = vaddr & ~(LINE - 1); v <= (last & ~(LINE - 1)); v += LINE) {
        uint64_t pline = (phys & ~(uint64_t)(LINE - 1)) + (v - (vaddr & ~(LINE - 1)));
        int miss = access_line(pline);
        int fa_miss = fa_access(pline);
        bool first = !bit_get(seen, pline), inval = bit_get(invpend, pline);
        struct linestat *ls = NULL;

        bit_put(seen, pline, true);
        bit_put(invpend, pline, false);
        if (kernel) {
            k_miss += miss;
        } else {
            u_miss += miss;
        }
        ps->acc++;
        ps->sp_acc += on_sp;
        if (kseg0(v)) {
            ls = g_hash_table_lookup(lines, GUINT_TO_POINTER(v));
            if (!ls) {
                ls = g_new0(struct linestat, 1);
                g_hash_table_insert(lines, GUINT_TO_POINTER(v), ls);
            }
            ls->acc++;
        }
        if (!miss) {
            continue;
        }
        unsigned set = (pline / LINE) % sets;
        ps->miss++;
        ps->sp_miss += on_sp;
        set_miss[set]++;
        if (ls) {
            ls->miss++;
        }
        if (first) {
            ps->first++;
            if (ls) {
                ls->first++;
            }
        } else if (inval) {
            ps->inval++;
            if (ls) {
                ls->inval++;
            }
        } else if (fa_miss) {
            ps->cap++;
            if (ls) {
                ls->cap++;
            }
        } else {
            ps->conf++;
            set_conf[set]++;
            if (ls) {
                ls->conf++;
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
        drop_all();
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
        uint32_t op = 0;
        bool word = qemu_plugin_insn_size(insn) == 4 && qemu_plugin_insn_data(insn, raw, 4) == 4;

        if (word) {
            op = (uint32_t)raw[0] << 24 | raw[1] << 16 | raw[2] << 8 | raw[3];
        }
        /* loads and stores (opcodes 0x20-0x2e) based on $sp are stack accesses */
        bool on_sp = word && op >> 26 >= 0x20 && op >> 26 <= 0x2e && ((op >> 21) & 31) == 29;
        qemu_plugin_register_vcpu_mem_cb(insn, mem, QEMU_PLUGIN_CB_NO_REGS, QEMU_PLUGIN_MEM_RW,
                                         GUINT_TO_POINTER(pc | on_sp));
        if (!word) {
            continue;
        }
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
    g_hash_table_destroy(lines);
    g_hash_table_destroy(pcs);
    g_hash_table_destroy(fa_map);
    g_free(seen);
    g_free(invpend);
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
    lines = g_hash_table_new_full(NULL, NULL, NULL, g_free);
    pcs = g_hash_table_new_full(NULL, NULL, NULL, g_free);
    fa_map = g_hash_table_new(NULL, NULL);
    fa_reset();
    seen = g_malloc0(PHYS_LINES / 8);
    invpend = g_malloc0(PHYS_LINES / 8);
    regbuf = g_byte_array_new();
    qemu_plugin_register_vcpu_init_cb(id, vcpu_init, NULL);
    qemu_plugin_register_vcpu_tb_trans_cb(id, tb_trans, NULL);
    qemu_plugin_register_atexit_cb(id, at_exit, NULL);
    return 0;
}
