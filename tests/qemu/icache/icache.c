// SPDX-License-Identifier: GPL-2.0-only
/*
 * icache.c - QEMU TCG plugin: RLX4181 L1 I-cache model for placement studies.
 *
 * Simulates the instruction cache only: 2 ways x 512 sets x 16-byte lines
 * (16 KiB). QEMU supplies host RAM pointers as physical address proxies.
 * Check kernel set indices on executed fetches. I-MEM bypasses the cache.
 * A trigger at version_proc_show closes an interval before its first
 * instruction. The cache stays warm across intervals.
 *
 * Args: trigger=0xADDR imem_lo=0xADDR imem_hi=0xADDR out=FILE
 *       evict=lru|fifo|rand (default lru)
 */
#include <glib.h>
#include <zlib.h>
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
    uint64_t pline;
    uint32_t pc;
    uint32_t token;
    bool first;
    bool missing;
} Instruction;

static GPtrArray *blocks;
static uint32_t previous;
static uint64_t previous_line;
static bool previous_imem;
static bool have_previous;
static GRand *rng;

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
        w = g_rand_int(rng) & 1;
    } else {
        w = order[set];
    }
    tags[set][w] = tag;
    valid[set][w] = 1;
    order[set] = !w;                 /* LRU and FIFO: the other way goes next */
    return 1;
}

/* A trace contains only guest PCs and opaque, set-preserving line IDs.
 * Finish each file before publishing its interval. A killed guest may
 * leave an incomplete .part file after the last requested interval. */
static const char *trace;
static GHashTable *lines;
static gzFile stream;
static uint32_t run_pc, run_token, run_length;

static uint32_t token(uint64_t line)
{
    gpointer key = (gpointer)(uintptr_t)line;
    unsigned tag = GPOINTER_TO_UINT(g_hash_table_lookup(lines, key));
    if (!tag) {
        tag = g_hash_table_size(lines) + 1;
        if (tag > UINT32_MAX / SETS) {
            g_error("too many physical lines");
        }
        g_hash_table_insert(lines, key, GUINT_TO_POINTER(tag));
    }
    return tag * SETS + (line / LINE) % SETS;
}

static void write_run(void)
{
    if (!run_length) {
        return;
    }
    if (!stream) {
        char *tmp = g_strdup_printf("%s.part", trace);
        stream = gzopen(tmp, "wb1");
        g_free(tmp);
        if (!stream || gzwrite(stream, "RLX1", 4) != 4) {
            g_error("cannot open I-cache trace");
        }
    }
    /* The low two PC bits encode the number of instructions minus one. */
    uint32_t pair[] = { GUINT32_TO_LE(run_pc | (run_length - 1)),
                        GUINT32_TO_LE(run_token) };
    if (gzwrite(stream, pair, sizeof(pair)) != sizeof(pair)) {
        g_error("cannot write I-cache trace");
    }
    run_length = 0;
}

static void finish_trace(void)
{
    write_run();
    if (stream) {
        char *tmp = g_strdup_printf("%s.part", trace);
        char *name = g_strdup_printf("%s.%u.gz", trace, interval);
        if (gzclose(stream) != Z_OK || rename(tmp, name)) {
            g_error("cannot close I-cache trace");
        }
        stream = NULL;
        g_free(tmp);
        g_free(name);
    }
}

static void dump(void)
{
    finish_trace();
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
    colour_mismatch = 0;
    g_hash_table_remove_all(kmiss);
    g_hash_table_remove_all(kfetch);
}

static void execute(unsigned int cpu, void *data)
{
    const Instruction *insn = data;
    uint32_t pc = insn->pc;
    bool kernel = pc >= 0x80000000u;
    bool imem = pc >= imem_lo && pc < imem_hi;
    bool boundary = trig && pc == trig;

    if (boundary) {
        dump();
    }
    /* A TB can exit before its last instruction. Only count callbacks
     * that ran, and split a fetch at an interval or I-MEM boundary. */
    bool fetch = boundary || insn->first || !have_previous ||
                 pc != previous + 4 || !(pc & (LINE - 1)) ||
                 insn->pline != previous_line || imem != previous_imem;
    if (trace) {
        if (fetch) {
            write_run();
            run_pc = pc;
            run_token = insn->token;
        }
        run_length++;
    }
    previous = pc;
    previous_line = insn->pline;
    previous_imem = imem;
    have_previous = true;
    if (imem) {
        i_insn++;
        i_fetch += fetch;
        return;
    }
    if (kernel) {
        k_insn++;
    } else {
        u_insn++;
    }
    if (!fetch) {
        return;
    }
    if (insn->missing || (kernel && ((insn->pline ^ pc) & 0x1ff0))) {
        colour_mismatch++;
    }
    int miss = access_line(insn->pline);
    if (kernel) {
        uint32_t line = pc & ~(LINE - 1);
        k_fetch++;
        k_miss += miss;
        bump(kfetch, line);
        if (miss) {
            bump(kmiss, line);
        }
    } else {
        u_fetch++;
        u_miss += miss;
    }
}

static void tb_trans(struct qemu_plugin_tb *tb, void *data)
{
    size_t n = qemu_plugin_tb_n_insns(tb);
    Instruction *block = g_new(Instruction, n);
    g_ptr_array_add(blocks, block);
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uintptr_t ha = (uintptr_t)qemu_plugin_insn_haddr(insn);
        block[i] = (Instruction) {
            .pc = (uint32_t)qemu_plugin_insn_vaddr(insn),
            .pline = ha & ~(uint64_t)(LINE - 1),
            .first = i == 0,
            .token = trace ? token(ha & ~(uint64_t)(LINE - 1)) : 0,
            .missing = !ha,
        };
        qemu_plugin_register_vcpu_insn_exec_cb(insn, execute,
                                              QEMU_PLUGIN_CB_NO_REGS, &block[i]);
    }
}

static void flush_blocks(void *data)
{
    g_ptr_array_set_size(blocks, 0);
}

static void at_exit(void *data)
{
    dump();
    fclose(out);
    g_ptr_array_free(blocks, true);
    g_hash_table_destroy(kmiss);
    g_hash_table_destroy(kfetch);
    g_rand_free(rng);
    g_hash_table_destroy(lines);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    const char *path = "icache.out";
    if (!info->system_emulation || info->system.smp_vcpus != 1) {
        return -1;
    }
    for (int i = 0; i < argc; i++) {
        const char *arg = argv[i];
        if (g_str_has_prefix(arg, "out=")) {
            path = arg + 4;
        } else if (g_str_has_prefix(arg, "trace=") && arg[6]) {
            trace = arg + 6;
        } else if (!strcmp(arg, "evict=rand")) {
            evict = EV_RAND;
        } else if (!strcmp(arg, "evict=fifo")) {
            evict = EV_FIFO;
        } else if (!strcmp(arg, "evict=lru")) {
            evict = EV_LRU;
        } else {
            const char *v = strchr(arg, '=');
            char *end;
            if (!v || !v[1]) {
                return -1;
            }
            uint64_t value = g_ascii_strtoull(v + 1, &end, 0);
            if (*end || value > UINT32_MAX || (value & 3)) {
                return -1;
            }
            if (g_str_has_prefix(arg, "trigger=")) {
                trig = value;
            } else if (g_str_has_prefix(arg, "imem_lo=")) {
                imem_lo = value;
            } else if (g_str_has_prefix(arg, "imem_hi=")) {
                imem_hi = value;
            } else {
                return -1;
            }
        }
    }
    if (imem_hi < imem_lo || imem_hi - imem_lo > 16384) {
        return -1;
    }
    if (trace && (imem_lo != imem_hi || evict != EV_LRU)) {
        return -1;
    }
    lines = g_hash_table_new(NULL, NULL);
    out = fopen(path, "w");
    if (!out) {
        return -1;
    }
    rng = g_rand_new_with_seed(1);
    blocks = g_ptr_array_new_with_free_func(g_free);
    qemu_plugin_register_flush_cb(id, flush_blocks, NULL);
    kmiss = g_hash_table_new(NULL, NULL);
    kfetch = g_hash_table_new(NULL, NULL);
    qemu_plugin_register_vcpu_tb_trans_cb(id, tb_trans, NULL);
    qemu_plugin_register_atexit_cb(id, at_exit, NULL);
    return 0;
}
