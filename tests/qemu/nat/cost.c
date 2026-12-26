/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * cost.c - TCG plugin: what the code costs on an RLX4181, and the guest clock
 * that follows it.
 *
 * It counts instructions and models what the board measurements of 2026-12-26
 * showed (README.md, "Costs"):
 *
 * - the pipeline: load-use, multiplier and branch stalls;
 * - the L1 caches: I$ 16 KiB and D$ 8 KiB, 2-way, 16-byte lines, LRU. The D$ is
 *   write-back and a store miss does not load the line. I-MEM fetches bypass
 *   the I$;
 * - a buffer of posted writes, that the next fill waits for;
 * - the SDRAM: one open row of 1 KiB in each bank of 8 MiB, closed by a write;
 * - the Ethernet DMA, which takes bus time.
 *
 * Under -icount shift=0 an instruction is 1 ns; the plugin adds the rest with
 * qemu_plugin_update_ns() every few microseconds (needs patches/0001).
 *
 * Arguments, in picoseconds: those of the table `prices` below, and
 *   imem=LO-HI  addresses fetched from the I-MEM (hex, __iram-__iram_window_end)
 *   ctl=FILE    three shared 32-bit words: a counter, each change closes an
 *               interval; the bytes the DMA wrote to RAM; those it read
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
#define RAM_SIZE 0x2000000u          /* 32 MiB */

typedef struct { uint32_t pc, n, nl, l[40], stall; bool cond; uint64_t ex, im; } TB;
typedef struct { uint32_t pc, at; uint64_t acc, miss; } MI;
typedef struct { uint64_t tag[2]; uint32_t st[2]; bool dirty[2]; } Set;

static GPtrArray *tbs, *mis;
static Set ic[512], dc[256];
static uint32_t lru, imem_lo, imem_hi, cctl;
static uint64_t p_insn, p_iline, p_dline, p_tail, p_row, p_store, p_wrow, p_overlap, p_wback,
                p_ram, p_io, p_cop, p_dmain, p_dmaout;
static const struct { const char *name; uint64_t *p; } prices[] = {
    { "insn", &p_insn },            /* one cycle */
    { "iline", &p_iline },          /* I$ line, row open */
    { "dline", &p_dline },          /* D$ line, row open */
    { "tail", &p_tail },            /* second load from the line just filled */
    { "row", &p_row },              /* a read that opens a row, on top */
    { "store", &p_store },          /* a word stored on a miss: bus time */
    { "wrow", &p_wrow },            /* a write that opens a row, on top */
    { "overlap", &p_overlap },      /* what a fill does not wait of the last write */
    { "wback", &p_wback },          /* eviction of a dirty line: bus time */
    { "ram", &p_ram },              /* uncached load from RAM, row open */
    { "io", &p_io },                /* device register */
    { "cop", &p_cop },              /* D$ line operation */
    { "dmain", &p_dmain },          /* bus time of a byte received */
    { "dmaout", &p_dmaout },        /* bus time of a byte sent */
};
static uint64_t pend, stalled_ps;
static uint64_t tb_ps, extra_ps;    /* start of the current TB, stalls since */
static struct { uint64_t insn, user, mem, imem, imiss, dload, dstore, wback, uload, ustore, cop, row, stall, ps; } c;
static const void *tctl;
static volatile uint32_t *ctl;
static uint32_t ctl_seen[3];
static FILE *out;
static struct qemu_plugin_register *gpr[32];
static GByteArray *rb;

/* Returns 1 on a miss; *wb is the dirty line evicted, if any. A store miss
 * leaves the cache as it is. */
static int look(Set *s, uint64_t t, bool store, uint64_t *wb)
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
    if (s->tag[v] != EMPTY && s->dirty[v]) {
        *wb = s->tag[v];
    }
    s->tag[v] = t;
    s->st[v] = lru;
    s->dirty[v] = false;
    return 1;
}

static void dump(void)
{
    fprintf(out, "interval insn %"PRIu64" user %"PRIu64" mem %"PRIu64" imem %"PRIu64" imiss %"PRIu64
            " dload %"PRIu64" dstore %"PRIu64" wback %"PRIu64" uload %"PRIu64" ustore %"PRIu64
            " cop %"PRIu64" row %"PRIu64" stall %"PRIu64" ps %"PRIu64"\n",
            c.insn, c.user, c.mem, c.imem, c.imiss, c.dload, c.dstore,
            c.wback, c.uload, c.ustore, c.cop, c.row, c.stall, c.ps);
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

/* The bus. A row stays open in each bank until another one, or a write, closes it. */
#define DEPTH 7                     /* posted writes */
static uint64_t bus_free, row_open[4] = { EMPTY, EMPTY, EMPTY, EMPTY }, posted[DEPTH];
static bool wrote;

static uint64_t access_ps(uint64_t a, uint64_t cost, bool write)
{
    unsigned bank = a >> 23 & 3;
    bool open = row_open[bank] == a >> 10 && (write || !wrote);

    wrote = write;
    row_open[bank] = a >> 10;
    c.row += !open;
    return cost + (open ? 0 : write ? p_wrow : p_row);
}

static uint64_t now_ps(void)
{
    return tb_ps + extra_ps;
}

static void stall(uint64_t ps)
{
    extra_ps += ps;
    pend += ps;
    c.ps += ps;
}

/* The CPU waits for a read, and the read for the writes posted before it. */
static void fill(uint64_t now, uint64_t a, uint64_t cost)
{
    uint64_t start = MAX(now, bus_free - MIN(bus_free, p_overlap));

    bus_free = start + access_ps(a, cost, false);
    stall(bus_free - now);
}

/* A write waits only when the buffer is full. */
static void post(uint64_t now, uint64_t ps)
{
    static unsigned n;
    uint64_t *slot = &posted[n++ % DEPTH];

    if (*slot > now) {
        stall(*slot - now);
        now = *slot;
    }
    bus_free = *slot = MAX(bus_free, now) + ps;
}

static void dma(void)
{
    uint32_t in = ctl[1] - ctl_seen[1], sent = ctl[2] - ctl_seen[2];

    if (in || sent) {
        bus_free = MAX(bus_free, now_ps()) + in * p_dmain + sent * p_dmaout;
        ctl_seen[1] += in;
        ctl_seen[2] += sent;
        for (int i = 0; i < 4; i++) {
            row_open[i] = EMPTY;
        }
    }
}

static void tb_ex(unsigned cpu, void *u)
{
    static TB *prev;
    TB *t = u;
    uint32_t cycles = t->stall;
    uint64_t wb;

    if (prev) {
        tb_ps += prev->n * p_insn + extra_ps;
        extra_ps = 0;
        cycles += prev->cond && t->pc == prev->pc + 4 * prev->n ? 2 : 0;    /* not taken */
    }
    prev = t;
    if (ctl) {
        dma();
    }
    t->ex++;
    c.insn += t->n;
    c.stall += cycles;
    stall(cycles * p_insn);
    if (t->pc >= imem_lo && t->pc < imem_hi) {
        c.imem += t->n;
    } else {
        for (uint32_t i = 0; i < t->nl; i++) {
            if (look(&ic[t->l[i] & 511], t->l[i], false, &wb)) {
                t->im++;
                c.imiss++;
                fill(now_ps(), (uint64_t)t->l[i] << 4, p_iline);
            }
        }
    }
    if (t->pc < 0x80000000u) {
        c.user += t->n;
    }
    pend += t->n * (p_insn - 1000);
    c.ps += t->n * p_insn;
    if (pend >= QUANTUM_PS) {
        stalled_ps += pend;
        pend = 0;
        if (tctl) {
            qemu_plugin_update_ns(tctl, stalled_ps / 1000);
        }
        if (ctl && *ctl != ctl_seen[0]) {
            ctl_seen[0] = *ctl;
            dump();
        }
    }
}

static void mem(unsigned cpu, qemu_plugin_meminfo_t info, uint64_t va, void *u)
{
    static uint64_t filled = EMPTY;     /* line of the last fill, until it is read again */
    MI *m = u;
    uint32_t a = va;
    bool store = qemu_plugin_mem_is_store(info);
    struct qemu_plugin_hwaddr *h = qemu_plugin_get_hwaddr(info, va);
    uint64_t pa, p, now, wb = EMPTY;

    if (!h || qemu_plugin_hwaddr_is_io(h)) {
        store ? c.ustore++ : c.uload++;
        stall(p_io);
        return;
    }
    pa = qemu_plugin_hwaddr_phys_addr(h);
    p = pa >> 4;
    now = now_ps() + m->at * p_insn;
    if (a >= 0xa0000000u && a < 0xc0000000u) {
        if (store) {
            c.ustore++;
            post(now, access_ps(pa, p_store, true));
        } else {
            c.uload++;
            fill(now, pa, p_ram);
        }
        return;
    }
    m->acc++;
    c.mem++;
    if (p == filled && !store) {
        filled = EMPTY;
        stall(p_tail);
    }
    if (!look(&dc[p & 255], p, store, &wb)) {
        return;
    }
    m->miss++;
    if (store) {
        c.dstore++;
        post(now, access_ps(pa, p_store, true));
        return;
    }
    c.dload++;
    filled = p;
    fill(now, pa, p_dline);
    if (wb != EMPTY) {
        c.wback++;
        access_ps(wb << 4, 0, true);
        post(now_ps() + m->at * p_insn, p_wback);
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
 * just written, write-back included.
 */
static void cop(unsigned cpu, void *u)
{
    uint32_t op = GPOINTER_TO_UINT(u), a = reg((op >> 21) & 31) + (int16_t)op;
    uint64_t p = (a & 0x1fffffff) >> 4;
    Set *s = &dc[p & 255];

    c.cop++;
    stall(p_cop);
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

/* Stalls known from the code: a loaded register used two instructions later, a
 * load of the word just stored, mflo and mfhi too soon, jr. */
static void hazards(TB *t, size_t i, uint32_t op)
{
    static unsigned loaded[2], hilo;
    static uint32_t before;
    unsigned o = op >> 26, f = op & 63, rs = op >> 21 & 31, rt = op >> 16 & 31;
    bool load = o >= 0x20 && o <= 0x26, special = o == 0;
    bool reads_rs = o != 2 && o != 3 && o != 15, reads_rt = special || o == 4 || o == 5 || o >= 0x28;

    if (!i) {
        loaded[0] = loaded[1] = hilo = 0;
        before = 0;
    }
    if (loaded[1] && ((reads_rs && rs == loaded[1]) || (reads_rt && rt == loaded[1]))) {
        t->stall++;
    }
    hilo -= hilo > 0;
    if (special && (f == 16 || f == 18)) {              /* mfhi, mflo */
        t->stall += hilo;
        hilo = 0;
    } else if (special && (f == 24 || f == 25)) {       /* mult, multu */
        hilo = 4;
    } else if (special && (f == 26 || f == 27)) {       /* div, divu */
        hilo = 20;
    } else if (special && (f == 8 || f == 9)) {         /* jr, jalr */
        t->stall += 2;
    }
    if (load && before >> 26 >= 0x28 && before >> 26 <= 0x2e && !((op ^ before) & 0x03e0fffc)) {
        t->stall += 2;
    }
    t->cond |= (o == 1 || (o >= 4 && o <= 7)) && !(o == 4 && !rs && !rt) && !(o == 1 && !rs && rt == 17);
    loaded[1] = loaded[0];
    loaded[0] = load ? rt : 0;
    before = op;
}

/* The I$ is indexed and tagged by the physical address. For a mapped page it
 * comes from where QEMU keeps the RAM, learnt from the first kernel block. */
static uint32_t phys(struct qemu_plugin_insn *in, uint32_t pc)
{
    static const uint8_t *ram;
    const uint8_t *h = qemu_plugin_insn_haddr(in);

    if (pc >= 0x80000000u && pc < 0xc0000000u) {
        if (!ram && h && pc < 0x80000000u + RAM_SIZE) {
            ram = h - (pc & 0x1fffffff);
        }
        return pc & 0x1fffffff;
    }
    return ram && h >= ram && h < ram + RAM_SIZE ? h - ram : pc;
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
        uint32_t l = phys(in, pc) >> 4;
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
        if (w) {
            hazards(t, i, op);
        }
        if (!w || (o >= 0x20 && o <= 0x2e) || o >= 0x30) {
            MI *m = g_new0(MI, 1);
            m->pc = pc;
            m->at = i;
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
            ctl = mmap(NULL, 12, PROT_READ, MAP_SHARED, fd, 0);
            if (ctl == MAP_FAILED) {
                return -1;
            }
        } else if (!strcmp(argv[i], "imem")) {
            imem_lo = strtoul(v, &v, 16);
            imem_hi = strtoul(v + 1, NULL, 16);
        } else if (!strcmp(argv[i], "timed")) {
            timed = atoi(v);
        } else {
            uint64_t *p = NULL;

            for (size_t k = 0; k < G_N_ELEMENTS(prices); k++) {
                p = strcmp(argv[i], prices[k].name) ? p : prices[k].p;
            }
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
