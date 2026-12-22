#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Throughput of a routed (masqueraded) flow, by GRO mode and flow offload.

  nat.py [--cases tcp1-down,...] [--confs on/0,off/1,...] [--no-imem]
         [--costs FILE] [--vmlinux FILE] [--runs DIR] [-j N]

A configuration is GRO/offload: GRO is on (the default), off, or frag
(rx-gro-list); offload is 1 with the software flowtable. Prints useful Mbit/s,
the CPU used in percent, and the datagrams lost (UDP) or segments resent (TCP).
"""
import argparse
import json
import os
import socket
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import sim
import wire as w

SRV, WAN = '198.51.100.1', '10.0.2.15'
# flows for TCP, datagram payload for UDP (offered at the rate of the wire)
CASES = {'tcp1-down': 1, 'tcp1-up': 1, 'tcp8-down': 8, 'tcp8-up': 8, 'tcp1-bidir': 1,
         'udp1400-down': 1400, 'udp1400-up': 1400, 'udp64-down': 64, 'udp64-up': 64}
CONFS = ['on/0', 'off/0', 'frag/0', 'on/1', 'off/1', 'frag/1']
WARM, DUR = w.SEC // 2, w.SEC


class Bench:
    def __init__(self, d, case):
        self.case, self.k = case, CASES[case]
        self.down, self.bidir = 'down' in case, 'bidir' in case
        self.W = w.Wire(f'{d}/wire')
        self.lan = w.Host(self.W, 4, '02000000aa01', '192.168.1.2')
        self.wan = w.Host(self.W, 0, '02000000bb01', SRV, also=('10.0.2.2',))
        self.clients, self.servers = [], []
        self.udp = dict(rx=0, tx=0)
        self.port = None                # the masqueraded UDP port
        self.started = self.stopped = False
        self.t0 = 0
        self.win = {}
        self.lan.on_ping = self.start   # the guest pings when it is ready
        self.mark = None
        self.trace = False

    def start(self, _):
        if self.started:
            return
        self.started = True
        self.W.at(self.W.now + WARM, self.begin)
        self.W.at(self.W.now + WARM + DUR, self.end)
        if self.case.startswith('udp'):
            self.wan.udp[5201] = self.udp_wan
            self.lan.udp[40000] = self.udp_lan
            self.lan.udp_tx(40000, socket.inet_aton(SRV), 5201, b'h' * 32)
            return
        self.wan.listen[5201] = self.accept
        for i in range(self.k):
            self.W.at(self.W.now + i * w.MS, lambda i=i: self.connect(i))

    # TCP: clients on the LAN, servers on the WAN
    def accept(self, t):
        self.servers.append(t)
        if self.down or self.bidir:
            t.on_open = lambda: self.feed(t)

    def connect(self, i):
        t = w.Tcp(self.lan, 40000 + i, socket.inet_aton(SRV), 5201)
        self.clients.append(t)
        if not self.down or self.bidir:
            t.on_open = lambda: self.feed(t)
        t.connect()

    def feed(self, t):
        def more():
            while not self.stopped and t.end - t.una < 4 << 17:
                t.more(1 << 17)
        t.on_acked = more
        more()

    # UDP: one datagram each way first, so that the flow can be offloaded
    def udp_wan(self, src, sp, p):
        if self.port is None:
            self.port = sp
            self.wan.udp_tx(5201, src, sp, b'r' * 32)
        elif len(p) == self.k and not self.down:
            self.udp['rx'] += 1

    def udp_lan(self, src, sp, p):
        if len(p) == 32:
            if not self.t0:
                self.t0 = self.W.now
                self.lan.udp_tx(40000, src, sp, b'a' * 32)
                self.W.at(self.W.now + 5 * w.MS, self.pump)
        elif len(p) == self.k:
            self.udp['rx'] += 1

    def pump(self):
        if self.stopped:
            return
        p = w.PAY[:self.k]
        if self.down:
            self.wan.udp_tx(5201, socket.inet_aton(WAN), self.port, p)
        else:
            self.lan.udp_tx(40000, socket.inet_aton(SRV), 5201, p)
        self.udp['tx'] += 1
        self.W.at(self.W.now + (max(self.k + 42, 60) + 24) * 80, self.pump)

    def count(self):
        if self.case.startswith('udp'):
            return dict(self.udp)
        t = self.clients + self.servers
        return dict(got=sum(x.got for x in t), retx=sum(x.retx for x in t),
                    ooo=sum(x.ooo for x in t))

    def edge(self):
        self.mark()
        if self.trace:                  # the I-cache plugin closes its interval on icmp_echo()
            self.lan.ping(socket.inet_aton('192.168.1.1'))

    def begin(self):
        self.edge()
        self.c0, self.t1 = self.count(), self.W.now

    def end(self):
        self.edge()
        c = self.count()
        self.win = {k: c[k] - self.c0[k] for k in c}
        self.win['ns'] = self.W.now - self.t1
        self.stopped = True
        self.W.at(self.W.now + 20 * w.MS, lambda: setattr(self.W, 'stop', True))


def run(d, case, conf, vmlinux, imem=True, costs=None, plugin=()):
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    gro, off = conf.split('/')
    b = Bench(d, case)
    b.trace = bool(plugin)
    m = sim.Machine(d, vmlinux, sim.OUT / 'n302r.dtb', f'rdinit=/init gro={gro} off={off}',
                    0x11, lanport=1, costs=costs, imem=imem,
                    extra=('-initrd', str(sim.OUT / 'nat.cpio'), *plugin))
    b.mark = m.mark
    b.W.at(60 * w.SEC, lambda: setattr(b.W, 'stop', True))
    try:
        b.W.run()
    finally:
        m.stop()
    c = m.interval(1)
    if not b.win or not c or 'NFTOK' not in (d / 'console').read_text():
        raise RuntimeError(f'{case} {conf}: no measurement, see {d}/console')
    win = b.win
    pk = win['rx'] if 'rx' in win else win['got'] / w.MSS
    r = dict(case=case, conf=conf, win=win, counters=c, lan=b.lan.st, wan=b.wan.st,
             mbps=pk * (b.k if 'rx' in win else w.MSS) * 8e3 / win['ns'],
             pps=pk * 1e9 / win['ns'], cpu=m.busy_ns(c) / win['ns'],
             insn_per_packet=c['insn'] / max(pk, 1),
             bad=sum(h.st[k] for h in (b.lan, b.wan) for k in ('bad', 'foreign')))
    (d / 'result.json').write_text(json.dumps(r, indent=1))
    return r


def job(a):
    try:
        return a[:2], run(*a[2:])
    except Exception:
        return a[:2], traceback.format_exc(limit=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--cases', default=','.join(CASES))
    ap.add_argument('--confs', default=','.join(CONFS))
    ap.add_argument('--no-imem', action='store_true', help='fetch the I-MEM code through the I$')
    ap.add_argument('--costs')
    ap.add_argument('--vmlinux', default=str(sim.OUT / 'vmlinux-nat'))
    ap.add_argument('--runs', default=str(sim.OUT / 'runs'))
    ap.add_argument('-j', type=int, default=max((os.cpu_count() or 2) * 3 // 4, 1))
    a = ap.parse_args()
    cases, confs = a.cases.split(','), a.confs.split(',')
    costs = json.loads(Path(a.costs).read_text()) if a.costs else None
    todo = [(c, f, f'{a.runs}/{c}-{f.replace("/", "-")}', c, f, a.vmlinux, not a.no_imem, costs)
            for c in cases for f in confs]
    with ProcessPoolExecutor(a.j) as ex:
        res = dict(ex.map(job, todo))
    print('%-14s' % 'GRO/offload' + ''.join('%17s' % f for f in confs))
    rc = 0
    for c in cases:
        line = '%-14s' % c
        for f in confs:
            r = res[c, f]
            if isinstance(r, str):
                print(r, file=sys.stderr)
                line += '%17s' % 'FAILED'
                rc = 1
                continue
            x = r['win']
            lost = '-%.0f%%' % (100 * (1 - x['rx'] / x['tx'])) if 'tx' in x else 'r%d' % x['retx']
            line += '%17s' % ('%.1f %3.0f%% %s' % (r['mbps'], 100 * r['cpu'], lost))
            if r['bad']:
                line += '!'
                rc = 1
        print(line)
    return rc


if __name__ == '__main__':
    sys.exit(main())
