/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * cost.c - TCG plugin: what the code costs on an RLX4181, and the guest clock
 * that follows it.
 *
 * It counts instructions, models the L1 caches (I$ 16 KiB and D$ 8 KiB, both
 * 2-way, 16-byte lines, LRU; I-MEM fetches bypass the I$) and prices them. The D$
 * does not allocate on a store miss: the word goes to memory, at store= when it
 * follows the previous one and strand= otherwise (measured, README.md).
 *
 *   time = insn * I + mem * M + imiss * IM + dmiss * DM + writeback * WB + uncached * U
 *
 * Under -icount shift=0 an instruction is 1 ns; the plugin adds the rest with
 * qemu_plugin_update_ns() every few microseconds (needs patches/0001).
 *
 * Arguments (picoseconds): insn= mem= imiss= iseq= dmiss= dseq= store= strand=
 *   wback= cop= unc=
 *   imem=LO-HI  addresses fetched from the I-MEM (hex, __iram-__iram_window_end)
 *   ctl=FILE    4-byte shared counter; each change closes an interval
 *   out=FILE    one block per interval: totals, then TB and memory-op counts
 */
#include <fcntl.h>
#include <glib.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

#define EMPTY (~0ull)
#define QUANTUM_PS 4000000

typedef struct { uint32_t pc, n, nl, l[40]; uint64_t ex, im; } TB;
typedef struct { uint32_t pc; uint64_t acc, miss; } MI;
typedef struct { uint64_t tag[2]; uint32_t st[2]; bool dirty[2]; } Set;

static GPtrArray *tbs, *mis;
static Set ic[512], dc[256];
static uint32_t lru, imem_lo, imem_hi, cctl;
static uint64_t p_insn = 2500, p_imiss = 192000, p_iseq = 192000, p_dmiss = 192000, p_dseq = 192000, p_store, p_cop,
                p_mem, p_wback, p_unc = 192000;
static uint64_t p_strand;
static uint64_t last_st = EMPTY;     /* line of the last store miss, if nothing missed since */
static uint64_t pend, stalled_ps;
static struct { uint64_t insn, user, mem, imem, imiss, iseq, dload, dseq, dstore, wback, uload, ustore, cop; } c;
static const void *tctl;
static volatile uint32_t *ctl;
static uint32_t ctl_seen;
static FILE *out;
static struct qemu_plugin_register *gpr[32];
static GByteArray *rb;

/* Returns 1 on a miss; *wb is set when a dirty line is evicted. A store miss
 * leaves the cache as it is. */
static int look(Set *s, uint64_t t, bool store, bool *wb)
{
    int v;

    lru++;
    for (int w = 0; w < 2; w++) {
        if (s->tag[w] == t) {
            s->st[w] = lru;
            s->dirty[w] |= store;
            return 0;
        }
    }
    if (store) {
        return 1;
    }
    v = s->tag[0] == EMPTY ? 0 : s->tag[1] == EMPTY ? 1 : s->st[0] <= s->st[1] ? 0 : 1;
    *wb = s->tag[v] != EMPTY && s->dirty[v];
    s->tag[v] = t;
    s->st[v] = lru;
    s->dirty[v] = false;
    return 1;
}

static void dump(void)
{
    fprintf(out, "interval insn %"PRIu64" user %"PRIu64" mem %"PRIu64" imem %"PRIu64" imiss %"PRIu64" iseq %"PRIu64
            " dload %"PRIu64" dseq %"PRIu64" dstore %"PRIu64" wback %"PRIu64" uload %"PRIu64
            " ustore %"PRIu64" cop %"PRIu64"\n", c.insn, c.user, c.mem, c.imem, c.imiss, c.iseq,
            c.dload, c.dseq, c.dstore, c.wback, c.uload, c.ustore, c.cop);
    for (guint i = 0; i < tbs->len; i++) {
        TB *t = tbs->pdata[i];
        if (t->ex) {
            fprintf(out, "T %08x %u %"PRIu64" %"PRIu64"\n", t->pc, t->n, t->ex, t->im);
        }
        t->ex = t->im = 0;
    }
    for (guint i = 0; i < mis->len; i++) {
        MI *m = mis->pdata[i];
        if (m->miss) {
            fprintf(out, "M %08x %"PRIu64" %"PRIu64"\n", m->pc, m->acc, m->miss);
        }
        m->acc = m->miss = 0;
    }
    fprintf(out, "end\n");
    fflush(out);
    memset(&c, 0, sizeof(c));
}

static void tb_ex(unsigned cpu, void *u)
{
    TB *t = u;
    static uint32_t last;
    uint32_t miss = 0, seq = 0;
    bool wb;

    t->ex++;
    c.insn += t->n;
    if (t->pc >= imem_lo && t->pc < imem_hi) {
        c.imem += t->n;
    } else {
        for (uint32_t i = 0; i < t->nl; i++) {
            if (look(&ic[t->l[i] & 511], t->l[i], false, &wb)) {
                miss++;
                last_st = EMPTY;
                seq += t->l[i] == last + 1;
                last = t->l[i];
            }
        }
    }
    if (t->pc < 0x80000000u) {
        c.user += t->n;
    }
    t->im += miss;
    c.imiss += miss;
    c.iseq += seq;
    pend += t->n * (p_insn - 1000) + (miss - seq) * p_imiss + seq * p_iseq;
    if (pend >= QUANTUM_PS) {
        stalled_ps += pend;
        pend = 0;
        if (tctl) {
            qemu_plugin_update_ns(tctl, stalled_ps / 1000);
        }
        if (ctl && *ctl != ctl_seen) {
            ctl_seen = *ctl;
            dump();
        }
    }
}

static void mem(unsigned cpu, qemu_plugin_meminfo_t info, uint64_t va, void *u)
{
    MI *m = u;
    uint32_t a = va;
    bool store = qemu_plugin_mem_is_store(info), wb = false;
    struct qemu_plugin_hwaddr *h = qemu_plugin_get_hwaddr(info, va);
    uint64_t p;

    if (!h || qemu_plugin_hwaddr_is_io(h) || (a >= 0xa0000000u && a < 0xc0000000u)) {
        store ? c.ustore++ : c.uload++;
        pend += p_unc;
        return;
    }
    p = qemu_plugin_hwaddr_phys_addr(h) >> 4;
    m->acc++;
    c.mem++;
    pend += p_mem;
    if (look(&dc[p & 255], p, store, &wb)) {
        m->miss++;
        c.wback += wb;
        pend += wb ? p_wback : 0;
        if (store) {
            c.dstore++;
            pend += p == last_st || p == last_st + 1 ? p_store : p_strand;
            last_st = p;
        } else {
            static uint64_t last[4];
            static unsigned n;
            bool seq = false;

            for (int i = 0; i < 4; i++) {       /* up to four streams */
                if (last[i] + 1 == p) {
                    last[i] = p;
                    seq = true;
                    break;
                }
            }
            if (!seq) {
                last[n++ & 3] = p;
            }
            last_st = EMPTY;
            c.dload++;
            c.dseq += seq;
            pend += seq ? p_dseq : p_dmiss;
        }
    }
}

static uint32_t reg(unsigned n)
{
    const uint8_t *b;

    if (!n) {
        return 0;
    }
    g_byte_array_set_size(rb, 0);
    if (!gpr[n] || !qemu_plugin_read_register(gpr[n], rb) || rb->len < 4) {
        g_error("cost: no register r%u (is the QEMU patched?)", n);
    }
    b = rb->data + rb->len - 4;
    return (uint32_t)b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3];
}

/*
 * cache 0x15 (D hit write-back invalidate, the DMA paths). cop= is the price
 * of the line whatever its state: the board's 17 ns were measured on frames
 * just written, write-back included. wback= is for evictions only.
 */
static void cop(unsigned cpu, void *u)
{
    uint32_t op = GPOINTER_TO_UINT(u), a = reg((op >> 21) & 31) + (int16_t)op;
    uint64_t p = (a & 0x1fffffff) >> 4;
    Set *s = &dc[p & 255];

    c.cop++;
    pend += p_cop;
    if (a < 0x80000000u || a >= 0xa0000000u) {
        return;
    }
    for (int w = 0; w < 2; w++) {
        if (s->tag[w] == p) {
            s->tag[w] = EMPTY;
            s->dirty[w] = false;
        }
    }
}

/* CP0 CCTL: a rising bit invalidates a whole cache */
static void cctlw(unsigned cpu, void *u)
{
    uint32_t v = reg((GPOINTER_TO_UINT(u) >> 16) & 31);

    if (v & ~cctl & 0x201) {
        for (int i = 0; i < 256; i++) {
            dc[i] = (Set){ .tag = { EMPTY, EMPTY } };
        }
    }
    if (v & ~cctl & 0x002) {
        for (int i = 0; i < 512; i++) {
            ic[i] = (Set){ .tag = { EMPTY, EMPTY } };
        }
    }
    cctl = v;
}

static void trans(struct qemu_plugin_tb *tb, void *d)
{
    size_t n = qemu_plugin_tb_n_insns(tb);
    TB *t = g_new0(TB, 1);

    t->pc = qemu_plugin_tb_vaddr(tb);
    t->n = n;
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *in = qemu_plugin_tb_get_insn(tb, i);
        uint32_t pc = qemu_plugin_insn_vaddr(in), op = 0;
        uint32_t l = pc >= 0x80000000u && pc < 0xc0000000u ?
                     (pc & 0x1fffffff) >> 4 : pc >> 4 | 0x80000000u;
        uint8_t r[4];
        bool w = qemu_plugin_insn_size(in) == 4 && qemu_plugin_insn_data(in, r, 4) == 4;
        unsigned o;

        if ((!t->nl || t->l[t->nl - 1] != l) && t->nl < 40) {
            t->l[t->nl++] = l;
        }
        if (w) {
            op = (uint32_t)r[0] << 24 | r[1] << 16 | r[2] << 8 | r[3];
        }
        o = op >> 26;
        if (!w || (o >= 0x20 && o <= 0x2e) || o >= 0x30) {
            MI *m = g_new0(MI, 1);
            m->pc = pc;
            g_ptr_array_add(mis, m);
            qemu_plugin_register_vcpu_mem_cb(in, mem, QEMU_PLUGIN_CB_NO_REGS,
                                             QEMU_PLUGIN_MEM_RW, m);
        }
        if (w && o == 0x2f && ((op >> 16) & 31) == 0x15) {
            qemu_plugin_register_vcpu_insn_exec_cb(in, cop, QEMU_PLUGIN_CB_R_REGS,
                                                   GUINT_TO_POINTER(op));
        } else if (w && (op & 0xffe0ffff) == 0x4080a000) {
            qemu_plugin_register_vcpu_insn_exec_cb(in, cctlw, QEMU_PLUGIN_CB_R_REGS,
                                                   GUINT_TO_POINTER(op));
        }
    }
    g_ptr_array_add(tbs, t);
    qemu_plugin_register_vcpu_tb_exec_cb(tb, tb_ex, QEMU_PLUGIN_CB_NO_REGS, t);
}

static void vinit(unsigned cpu, void *d)
{
    GArray *r = qemu_plugin_get_registers();

    for (guint i = 0; i < r->len; i++) {
        qemu_plugin_reg_descriptor *x = &g_array_index(r, qemu_plugin_reg_descriptor, i);
        if (x->name[0] == 'r' && g_ascii_isdigit(x->name[1])) {
            char *e;
            unsigned long n = strtoul(x->name + 1, &e, 10);
            if (!*e && n < 32) {
                gpr[n] = x->handle;
            }
        }
    }
    g_array_free(r, true);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    bool timed = true;

    for (int i = 0; i < argc; i++) {
        char *v = strchr(argv[i], '=');
        if (!v) {
            return -1;
        }
        *v++ = 0;
        if (!strcmp(argv[i], "out")) {
            out = fopen(v, "w");
        } else if (!strcmp(argv[i], "ctl")) {
            int fd = open(v, O_RDONLY);
            ctl = mmap(NULL, 4, PROT_READ, MAP_SHARED, fd, 0);
            if (ctl == MAP_FAILED) {
                return -1;
            }
        } else if (!strcmp(argv[i], "imem")) {
            imem_lo = strtoul(v, &v, 16);
            imem_hi = strtoul(v + 1, NULL, 16);
        } else if (!strcmp(argv[i], "timed")) {
            timed = atoi(v);
        } else {
            uint64_t *p = !strcmp(argv[i], "insn") ? &p_insn :
                          !strcmp(argv[i], "mem") ? &p_mem :
                          !strcmp(argv[i], "imiss") ? &p_imiss :
                          !strcmp(argv[i], "dmiss") ? &p_dmiss :
                          !strcmp(argv[i], "iseq") ? &p_iseq :
                          !strcmp(argv[i], "dseq") ? &p_dseq :
                          !strcmp(argv[i], "store") ? &p_store :
                          !strcmp(argv[i], "strand") ? &p_strand :
                          !strcmp(argv[i], "cop") ? &p_cop :
                          !strcmp(argv[i], "wback") ? &p_wback :
                          !strcmp(argv[i], "unc") ? &p_unc : NULL;
            if (!p) {
                fprintf(stderr, "cost: unknown argument %s\n", argv[i]);
                return -1;
            }
            *p = strtoull(v, NULL, 0);
        }
    }
    if (!out || p_insn < 1000) {
        fprintf(stderr, "cost: needs out=FILE and insn >= 1000\n");
        return -1;
    }
    tbs = g_ptr_array_new();
    mis = g_ptr_array_new();
    rb = g_byte_array_new();
    for (int i = 0; i < 512; i++) {
        ic[i] = dc[i & 255] = (Set){ .tag = { EMPTY, EMPTY } };
    }
    if (timed) {
        tctl = qemu_plugin_request_time_control();
    }
    qemu_plugin_register_vcpu_init_cb(id, vinit, NULL);
    qemu_plugin_register_vcpu_tb_trans_cb(id, trans, NULL);
    return 0;
}
