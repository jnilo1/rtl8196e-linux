// SPDX-License-Identifier: GPL-2.0-only
/*
 * icache.c - QEMU TCG plugin: RLX4181 L1 I-cache model for placement studies.
 *
 * Simulates the instruction cache only: 2 ways x 512 sets x 16-byte lines
 * (16 KiB; colour = address modulo 8 KiB), indexed and tagged by the
 * guest-physical address (taken from the host address of the guest RAM,
 * which keeps the low 21 bits). Fetches inside the I-MEM window
 * [imem_lo, imem_hi) bypass the cache and never miss.
 *
 * Counting is split into intervals by a trigger PC (ksys_sync: the guest
 * runs `sync` between phases). At each trigger the plugin appends the
 * interval's counters and its per-line kernel miss histogram to out=FILE,
 * then resets them. The cache state itself is never reset.
 *
 * Args: trigger=0xADDR imem_lo=0xADDR imem_hi=0xADDR out=FILE
 *       evict=lru|fifo|rand (default lru)
 */
#include <glib.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

#define WAYS 2
#define SETS 512
#define LINE 16

enum { EV_LRU, EV_FIFO, EV_RAND };

typedef struct {
    uint64_t pline;     /* guest-physical line address (low 21 bits exact) */
    uint32_t vaddr;     /* guest virtual address of the first insn */
    uint16_t ninsn;     /* insns of this TB inside the line */
    uint8_t kernel;     /* vaddr >= 0x80000000 */
    uint8_t imem;       /* inside the I-MEM window */
} LineRun;

static uint64_t tags[SETS][WAYS];
static uint8_t valid[SETS][WAYS];
static uint8_t order[SETS];         /* way to evict next (2 ways: one bit) */
static int evict = EV_LRU;
static uint64_t trig, imem_lo, imem_hi;
static FILE *out;
static unsigned interval;

/* interval counters */
static uint64_t k_fetch, k_miss, k_insn, u_fetch, u_miss, u_insn, i_fetch, i_insn;
static uint64_t colour_mismatch;   /* kernel lines whose host address breaks the colour */
static GHashTable *kmiss;           /* vaddr line -> misses (kernel) */
static GHashTable *kfetch;          /* vaddr line -> fetches (kernel) */

static void bump(GHashTable *h, uint32_t line)
{
    gpointer key = GUINT_TO_POINTER(line);
    guint v = GPOINTER_TO_UINT(g_hash_table_lookup(h, key));
    g_hash_table_insert(h, key, GUINT_TO_POINTER(v + 1));
}

static int access_line(uint64_t pline)
{
    unsigned set = (pline / LINE) % SETS;
    uint64_t tag = pline / (LINE * SETS);
    for (int w = 0; w < WAYS; w++) {
        if (valid[set][w] && tags[set][w] == tag) {
            if (evict == EV_LRU) {
                order[set] = !w;      /* the other way is now least recent */
            }
            return 0;
        }
    }
    int w;
    if (!valid[set][0]) {
        w = 0;
    } else if (!valid[set][1]) {
        w = 1;
    } else if (evict == EV_RAND) {
        w = rand() & 1;
    } else {
        w = order[set];
    }
    tags[set][w] = tag;
    valid[set][w] = 1;
    order[set] = !w;                 /* LRU and FIFO: the other way goes next */
    return 1;
}

static void dump(void)
{
    GHashTableIter it;
    gpointer k, v;
    fprintf(out, "interval %u k_fetch %" PRIu64 " k_miss %" PRIu64 " k_insn %" PRIu64
            " u_fetch %" PRIu64 " u_miss %" PRIu64 " u_insn %" PRIu64
            " i_fetch %" PRIu64 " i_insn %" PRIu64 " colour_mismatch %" PRIu64 "\n",
            interval, k_fetch, k_miss, k_insn, u_fetch, u_miss, u_insn, i_fetch, i_insn, colour_mismatch);
    g_hash_table_iter_init(&it, kfetch);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        guint m = GPOINTER_TO_UINT(g_hash_table_lookup(kmiss, k));
        fprintf(out, "L %08x %u %u\n", GPOINTER_TO_UINT(k), GPOINTER_TO_UINT(v), m);
    }
    fprintf(out, "end %u\n", interval);
    fflush(out);
    interval++;
    k_fetch = k_miss = k_insn = u_fetch = u_miss = u_insn = i_fetch = i_insn = 0;
    g_hash_table_remove_all(kmiss);
    g_hash_table_remove_all(kfetch);
}

static void exec_line(unsigned int vcpu, void *udata)
{
    LineRun *r = udata;
    if (r->imem) {
        i_fetch++;
        i_insn += r->ninsn;
        return;
    }
    int m = access_line(r->pline);
    if (r->kernel) {
        uint32_t vl = r->vaddr & ~(LINE - 1);
        k_fetch++;
        k_insn += r->ninsn;
        k_miss += m;
        bump(kfetch, vl);
        if (m) {
            bump(kmiss, vl);
        }
    } else {
        u_fetch++;
        u_insn += r->ninsn;
        u_miss += m;
    }
}

static void exec_trigger(unsigned int vcpu, void *udata)
{
    dump();
}

static void tb_trans(struct qemu_plugin_tb *tb, void *udata)
{
    size_t n = qemu_plugin_tb_n_insns(tb);
    LineRun *cur = NULL;
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint64_t va = qemu_plugin_insn_vaddr(insn);
        uint64_t ha = (uint64_t)(uintptr_t)qemu_plugin_insn_haddr(insn);
        if (trig && va == trig) {
            qemu_plugin_register_vcpu_insn_exec_cb(insn, exec_trigger, QEMU_PLUGIN_CB_NO_REGS, NULL);
        }
        if (!cur || (va & (LINE - 1)) == 0) {
            cur = g_new0(LineRun, 1);
            cur->pline = ha & ~(uint64_t)(LINE - 1);
            cur->vaddr = (uint32_t)va;
            cur->kernel = (uint32_t)va >= 0x80000000u;
            cur->imem = (uint32_t)va >= imem_lo && (uint32_t)va < imem_hi;
            if (cur->kernel && ha && ((ha ^ va) & 0x1fff)) {
                colour_mismatch++;
            }
            qemu_plugin_register_vcpu_insn_exec_cb(insn, exec_line, QEMU_PLUGIN_CB_NO_REGS, cur);
        }
        cur->ninsn++;
    }
}

static void at_exit(void *p)
{
    dump();
    fclose(out);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    const char *path = "icache.out";
    for (int i = 0; i < argc; i++) {
        char *v = strchr(argv[i], '=');
        if (!v) {
            continue;
        }
        *v++ = 0;
        if (!strcmp(argv[i], "trigger")) {
            trig = strtoull(v, NULL, 0);
        } else if (!strcmp(argv[i], "imem_lo")) {
            imem_lo = strtoull(v, NULL, 0);
        } else if (!strcmp(argv[i], "imem_hi")) {
            imem_hi = strtoull(v, NULL, 0);
        } else if (!strcmp(argv[i], "out")) {
            path = v;
        } else if (!strcmp(argv[i], "evict")) {
            evict = !strcmp(v, "rand") ? EV_RAND : !strcmp(v, "fifo") ? EV_FIFO : EV_LRU;
        }
    }
    out = fopen(path, "w");
    if (!out) {
        return -1;
    }
    srand(1);
    kmiss = g_hash_table_new(NULL, NULL);
    kfetch = g_hash_table_new(NULL, NULL);
    qemu_plugin_register_vcpu_tb_trans_cb(id, tb_trans, NULL);
    qemu_plugin_register_atexit_cb(id, at_exit, NULL);
    return 0;
}
