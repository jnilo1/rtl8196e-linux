# SPDX-License-Identifier: GPL-2.0-only
"""Peers of the rtl8196e machine that live in its virtual time.

QEMU (patches-wire/ of rtl8196e-qemu, -global rtl8196e-nic.wire=SOCK) hands every frame to this
process with its arrival time and waits for the answer: the frames to send and
the time of the next wake-up. A peer therefore never runs late or early,
whatever the load of the host, and a run repeats itself.
"""
import heapq
import json
import os
import socket
import struct

HDR = struct.Struct('=BBHIq')
MS = 1000000
SEC = 1000 * MS
MSS = 1448
# Segments a flow sends before fq_codel passes to the next one. Eight gives the
# board's figures with eight iperf3 streams (README.md, "Calibration").
BURST = int(os.environ.get('WIRE_BURST', 8))


def fold(s):
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return s


def csum(b):
    if len(b) & 1:
        b += b'\0'
    return fold(sum(struct.unpack('!%dH' % (len(b) // 2), b)))


class Wire:
    """Event loop: hosts by port, timers, and the socket to QEMU."""

    def __init__(self, path):
        self.srv = socket.socket(socket.AF_UNIX)
        if os.path.exists(path):
            os.unlink(path)
        self.srv.bind(path)
        self.srv.listen(1)
        self.now = 0
        self.hosts = {}
        self.timers = []
        self.n = 0
        self.out = bytearray()
        self.stop = False
        self.on_dma = lambda received, sent: None       # bytes in and out of the guest

    def at(self, t, fn):
        self.n += 1
        heapq.heappush(self.timers, (max(t, self.now), self.n, fn))

    def send(self, port, frame):
        self.out += HDR.pack(ord('F'), port, len(frame), 0, self.now) + frame
        self.on_dma(len(frame), 0)

    def _read(self, n):
        b = self.f.read(n)
        if len(b) != n:
            raise EOFError('QEMU closed the wire')
        return b

    def run(self):
        c, _ = self.srv.accept()
        self.f = c.makefile('rb')
        while not self.stop:
            try:
                typ, port, ln, _, t = HDR.unpack(self._read(HDR.size))
                data = self._read(ln)
            except EOFError:
                break
            self.now = max(self.now, t)
            if typ == ord('F'):
                self.on_dma(0, ln)
            if typ == ord('F') and port in self.hosts:
                self.hosts[port].frame(data)
            while self.timers and self.timers[0][0] <= self.now:
                heapq.heappop(self.timers)[2]()
            nxt = self.timers[0][0] if self.timers else -1
            c.sendall(self.out + HDR.pack(ord('E'), 0, 0, 0, nxt))
            self.out.clear()
        self.f.close()
        c.close()


PAY = bytes(range(256)) * 8                     # any 1448-byte window of it


class Host:
    """One machine on a port: ARP, ICMP echo, TCP and UDP sockets."""

    def __init__(self, wire, port, mac, ip, also=()):
        self.w, self.port = wire, port
        self.mac, self.ip = bytes.fromhex(mac), socket.inet_aton(ip)
        self.also = {socket.inet_aton(a) for a in also}  # answers ARP for these
        self.gw_mac = b'\xff' * 6
        self.tcp, self.udp = {}, {}
        self.listen = {}
        self.on_ping = None
        self.id = 0
        self.st = dict(frames=0, bad=0, foreign=0)
        self.flows, self.rr, self.busy = {}, [], False
        wire.hosts[port] = self

    def queue(self, flow, frames):
        """fq_codel on the way out: one burst per flow in turn."""
        q = self.flows.setdefault(flow, [])
        if not q:
            self.rr.append(flow)
        q.append(frames)
        if not self.busy:
            self.serve()

    def serve(self):
        self.busy = bool(self.rr)
        if not self.busy:
            return
        flow = self.rr.pop(0)
        q = self.flows[flow]
        ns = 0
        for l4 in q.pop(0):
            self.ip_tx(flow[1], 6, l4)
            ns += (max(34 + len(l4), 60) + 24) * 80
        if q:
            self.rr.append(flow)
        self.w.at(self.w.now + ns, self.serve)

    def ip_tx(self, dst, proto, l4):
        self.id = (self.id + 1) & 0xffff
        h = struct.pack('!BBHHHBBH', 0x45, 0, 20 + len(l4), self.id, 0x4000, 64,
                        proto, 0) + self.ip + dst
        h = h[:10] + struct.pack('!H', 0xffff - csum(h)) + h[12:]
        self.w.send(self.port, self.gw_mac + self.mac + b'\x08\0' + h + l4)

    def frame(self, f):
        self.st['frames'] += 1
        if f[:6] != self.mac and not f[0] & 1:
            self.st['foreign'] += 1
            return
        if f[12:14] == b'\x08\x06':
            if f[20:22] == b'\0\1' and (f[38:42] == self.ip or f[38:42] in self.also):
                self.gw_mac = f[6:12]
                self.w.send(self.port, f[6:12] + self.mac + b'\x08\x06\0\1\x08\0\6\4\0\2' +
                            self.mac + f[38:42] + f[22:32] + bytes(18))
            return
        if f[12:14] != b'\x08\0':
            return
        n = struct.unpack('!H', f[16:18])[0]
        ip = f[14:14 + n]
        src, dst, l4 = ip[12:16], ip[16:20], ip[20:]
        if len(ip) != n or csum(ip[:20]) != 0xffff:
            self.st['bad'] += 1
            return
        if ip[8] not in (63, 64):
            self.st['ttl'] = self.st.get('ttl', 0) + 1
        if ip[9] == 1:
            if l4[0] == 8:
                r = b'\0\0\0\0' + l4[4:]
                self.ip_tx(src, 1, b'\0\0' + struct.pack('!H', 0xffff - csum(r)) + l4[4:])
                if self.on_ping:
                    self.on_ping(struct.unpack('!H', ip[2:4])[0] - 28)
            return
        if ip[9] == 17 and l4[6:8] == b'\0\0':
            pass
        elif csum(ip[12:20] + struct.pack('!HH', ip[9], len(l4)) + l4) != 0xffff:
            self.st['bad'] += 1
            return
        sp, dp = struct.unpack('!HH', l4[:4])
        if ip[9] == 17:
            s = self.udp.get((dp, src, sp)) or self.udp.get(dp)
            if s:
                s(src, sp, l4[8:])
        elif ip[9] == 6:
            s = self.tcp.get((dp, src, sp))
            if s:
                s.rx(l4)
            elif dp in self.listen and l4[13] & 0x12 == 2:
                s = Tcp(self, dp, src, sp)
                self.listen[dp](s)
                s.rx(l4)

    def udp_tx(self, sp, dst, dp, data):
        self.ip_tx(dst, 17, struct.pack('!HHHH', sp, dp, 8 + len(data), 0) + data)


class Tcp:
    """Enough TCP: window scale, timestamps, an ACK every second segment, a
    40 ms delayed ACK, SACK both ways, slow start, a congestion window that
    loses 30 % per loss event (cubic's factor) and grows by one segment per
    round trip, a 200 ms retransmission timer.

    Data to send is either bytes (send) or a count of pattern bytes (more)."""

    def __init__(self, h, sp, dst, dp):
        self.h, self.w = h, h.w
        self.key = (sp, dst, dp)
        h.tcp[self.key] = self
        self.iss = 1000 * sp
        self.una = self.nxt = self.end = 0      # stream offsets
        self.head = b''                         # explicit bytes, from offset 0
        self.rcv = self.irs = None
        self.wnd, self.wsc = 0, 0
        self.tsr = 0
        self.state = 'new'
        self.pend = 0
        self.gen = 0
        self.on_data = self.on_open = self.on_acked = None
        self.got = self.segs = self.retx = self.ooo = 0
        self.wscale_us, self.win = 7, 2048      # 256 KiB: 64 would cut the guest's GSO
        self.burst = []
        self.cwnd, self.ssth = 10.0, 1e9        # segments
        self.sacked, self.hole, self.recover = [], 0, 0
        self.segs_ooo = {}                      # received beyond a hole
        self.limit = 1 << 60                    # cap on the flight, bytes
        self.pat0 = 0

    def seg(self, fl, seq, data=b'', syn=False):
        opt = struct.pack('!BBBBII', 1, 1, 8, 10, (self.w.now // MS) & 0xffffffff, self.tsr)
        if syn:
            opt = b'\2\4\5\xb4\4\2' + opt[2:] + struct.pack('!BBBB', 1, 3, 3, self.wscale_us)
        if self.segs_ooo and not data:
            iv = []
            for q in sorted(self.segs_ooo):
                e = q + len(self.segs_ooo[q])
                if iv and iv[-1][1] == q:
                    iv[-1][1] = e
                else:
                    iv.append([q, e])
            iv = iv[-3:]
            opt += struct.pack('!BBBB', 1, 1, 5, 2 + 8 * len(iv))
            for q, e in iv:
                opt += struct.pack('!II', q & 0xffffffff, e & 0xffffffff)
        sp, dst, dp = self.key
        t = struct.pack('!HHIIBBHHH', sp, dp, seq & 0xffffffff,
                        (self.rcv or 0) & 0xffffffff, (5 + len(opt) // 4) << 4, fl,
                        65535 if syn else self.win, 0, 0) + opt
        ln = len(t) + len(data)
        c = fold(csum(self.h.ip + dst + struct.pack('!HH', 6, ln)) + csum(t) + csum(data))
        self.burst.append(t[:16] + struct.pack('!H', 0xffff - c) + t[18:] + data)
        self.pend = 0
        if not data or len(self.burst) >= BURST:
            self.flush()

    def flush(self):
        if self.burst:
            self.h.queue(self.key, self.burst)
            self.burst = []

    def connect(self):
        self.state = 'syn'
        self.seg(2, self.iss - 1, syn=True)

    def send(self, b):
        self.head += b
        self.end += len(b)
        self.pat0 = self.end
        self.push()

    def more(self, n):
        self.end += n
        self.push()

    def data_at(self, o, n):
        if o < len(self.head):
            return self.head[o:min(o + n, len(self.head))]
        k = (o - self.pat0) & 255
        return PAY[k:k + n]

    def push(self):
        while self.state == 'open' and self.nxt < self.end:
            n = min(MSS, self.end - self.nxt)
            if self.nxt < len(self.head):
                n = min(n, len(self.head) - self.nxt)
            fl = self.nxt + n - self.una
            if fl > self.wnd or fl > self.limit or fl > self.cwnd * MSS:
                break
            self.seg(0x18 if self.nxt + n == self.end else 0x10, self.iss + self.nxt,
                     self.data_at(self.nxt, n))
            if self.nxt == self.una:
                self.arm()
            self.nxt += n
        self.flush()

    def arm(self):
        self.gen += 1
        g = self.gen
        self.w.at(self.w.now + 200 * MS, lambda: self.rto(g))

    def rto(self, g):
        if g == self.gen and self.una < self.nxt:
            self.retx += 1
            self.nxt = self.una
            self.ssth, self.cwnd = max(self.cwnd / 2, 2), 1.0
            self.sacked, self.hole, self.recover = [], 0, 0
            self.push()

    def sack(self, a, blocks):
        """Merge the peer's SACK blocks; resend each hole once per event."""
        off = lambda x: ((x - self.iss + (1 << 31)) & 0xffffffff) - (1 << 31)
        iv = sorted([[off(q), off(e)] for q, e in blocks] + self.sacked)
        out = []
        for q, e in iv:
            if e <= a:
                continue
            if out and q <= out[-1][1]:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([q, e])
        self.sacked = out
        if not out or out[-1][1] - a < 3 * MSS:
            return
        if a >= self.recover:                   # a new loss event
            self.recover = self.nxt
            self.hole = a
            self.ssth = self.cwnd = max(self.cwnd * .7, 2)
        self.hole = max(self.hole, a)
        for q, e in out:
            while self.hole < q:
                n = min(MSS, q - self.hole)
                self.seg(0x10, self.iss + self.hole, self.data_at(self.hole, n))
                self.retx += 1
                self.hole += n
            self.hole = max(self.hole, e)
        self.flush()

    def delack(self):
        if self.pend:
            self.seg(0x10, self.iss + self.nxt)

    def rx(self, l4):
        _, _, seq, ack, off, fl, wnd = struct.unpack('!HHIIBBH', l4[:16])
        off = (off >> 4) * 4
        data, i, blocks = l4[off:], 20, []
        while i < off:
            k = l4[i]
            if k == 0:
                break
            if k == 1:
                i += 1
                continue
            if k == 3:
                self.wsc = l4[i + 2]
            if k == 8:
                self.tsr = struct.unpack('!I', l4[i + 2:i + 6])[0]
            if k == 5:
                blocks = [struct.unpack('!II', l4[j:j + 8])
                          for j in range(i + 2, i + l4[i + 1], 8)]
            i += l4[i + 1]
        if fl & 4:
            self.state = 'reset'
            return
        if fl & 2:
            self.irs = self.rcv = seq + 1
            if fl & 0x10:
                self.state = 'open'
                self.wnd = wnd
                self.seg(0x10, self.iss)
                if self.on_open:
                    self.on_open()
            else:
                self.state = 'synrcvd'
                self.seg(0x12, self.iss - 1, syn=True)
            return
        if self.state == 'synrcvd':
            self.state = 'open'
            if self.on_open:
                self.on_open()
        a = ((ack - self.iss + (1 << 31)) & 0xffffffff) - (1 << 31)
        neww = wnd << self.wsc
        if a > self.una:
            k = (a - self.una) / MSS
            if a >= self.recover:
                self.cwnd += k if self.cwnd < self.ssth else k / self.cwnd
            self.una = a
            self.nxt = max(self.nxt, a)
            self.arm()
            if self.on_acked:
                self.on_acked()
        if blocks or self.sacked:
            self.sack(self.una, blocks)
        self.wnd = neww
        self.push()
        if data or fl & 1:
            d = ((seq - self.rcv + (1 << 31)) & 0xffffffff) - (1 << 31)
            if d != 0:
                self.ooo += 1
                if d > 0 and data:
                    self.segs_ooo[self.rcv + d] = data
                self.seg(0x10, self.iss + self.nxt)
                return
            self.rcv += len(data) + (fl & 1)
            self.got += len(data)
            self.segs += 1
            self.pend += 1
            if self.on_data and data:
                self.on_data(data)
            while self.rcv in self.segs_ooo:
                d = self.segs_ooo.pop(self.rcv)
                self.rcv += len(d)
                self.got += len(d)
                self.segs += 1
                self.pend = 2
                if self.on_data:
                    self.on_data(d)
            if self.pend >= 2 or fl & 1:
                self.seg(0x10, self.iss + self.nxt)
            elif self.pend == 1:
                self.w.at(self.w.now + 40 * MS, self.delack)


class Iperf3:
    """An iperf3 client: control connection, streams, results."""

    PARAM, CREATE, START, RUNNING, END = 9, 10, 1, 2, 4
    EXCHANGE, DISPLAY, DONE = 13, 14, 16

    def __init__(self, h, dst, streams=1, reverse=False, udp=False, rate=0, dur=2.0,
                 omit=0.5, blk=None, on_window=None, on_end=None, sport=41000):
        self.h, self.w, self.dst = h, h.w, socket.inet_aton(dst)
        self.n, self.rev, self.isudp, self.rate = streams, reverse, udp, rate
        self.dur, self.omit = int(dur * SEC), int(omit * SEC)
        self.blk = blk or (MSS if udp else 131072)
        self.on_window, self.on_end = on_window or (lambda b: None), on_end
        self.sport = sport
        self.cookie = b'abcdefghijklmnopqrstuvwxyz0123456789'[:36] + b'\0'
        self.data = []
        self.buf = b''
        self.exp = 'state'
        self.udp_got = self.udp_sent = 0
        self.udp_rx = 0
        self.udp_seq = {}
        self.t0 = self.t1 = 0
        self.res = {}
        self.ctl = Tcp(h, sport, self.dst, 5201)
        self.ctl.on_open = lambda: self.ctl.send(self.cookie)
        self.ctl.on_data = self.feed
        self.ctl.connect()

    def js(self, d):
        b = json.dumps(d).encode()
        self.ctl.send(struct.pack('!I', len(b)))
        self.ctl.send(b)

    def feed(self, b):
        self.buf += b
        while self.buf:
            if self.exp == 'state':
                s, self.buf = self.buf[0], self.buf[1:]
                self.on_state(s if s < 128 else s - 256)
            else:
                if len(self.buf) < 4:
                    return
                n = struct.unpack('!I', self.buf[:4])[0]
                if len(self.buf) < 4 + n:
                    return
                self.res = json.loads(self.buf[4:4 + n].rstrip(b'\0'))
                self.buf = self.buf[4 + n:]
                self.exp = 'state'

    def on_state(self, s):
        if s == self.PARAM:
            d = {'udp' if self.isudp else 'tcp': True, 'omit': 0, 'time': 3600, 'num': 0,
                 'blockcount': 0, 'parallel': self.n, 'len': self.blk, 'pacing_timer': 1000,
                 'client_version': '3.16'}
            if self.isudp or self.rate:
                d['bandwidth'] = self.rate
            if self.isudp:
                d['udp_counters_64bit'] = 0
            if self.rev:
                d['reverse'] = True
            self.js(d)
        elif s == self.CREATE:
            for i in range(self.n):
                self.w.at(self.w.now + i * MS, lambda i=i: self.open(i))
        elif s == self.RUNNING:
            self.t0 = self.w.now
            for i in range(self.n):
                if not self.rev:
                    self.w.at(self.w.now, lambda i=i: self.feed_stream(i))
            self.w.at(self.t0 + self.omit, lambda: self.window(True))
            self.w.at(self.t0 + self.omit + self.dur, lambda: self.window(False))
        elif s == self.EXCHANGE:
            self.js({'cpu_util_total': 0, 'cpu_util_user': 0, 'cpu_util_system': 0,
                     'sender_has_retransmits': 0, 'streams': [
                         {'id': [1, 3, 4, 5, 6, 7, 8, 9, 10][i], 'bytes': 0, 'retransmits': 0,
                          'jitter': 0, 'errors': 0, 'packets': 0} for i in range(self.n)]})
            self.exp = 'json'
        elif s == self.DISPLAY:
            self.ctl.send(bytes([self.DONE]))
            if self.on_end:
                self.w.at(self.w.now + 5 * MS, self.on_end)

    def open(self, i):
        p = self.sport + 1 + i
        if self.isudp:
            self.h.udp[p] = lambda src, sp, d, i=i: self.on_udp(i, d)
            self.h.udp_tx(p, self.dst, 5201, struct.pack('=I', 0x36373839))
            self.data.append(p)
            return
        t = Tcp(self.h, p, self.dst, 5201)
        t.on_open = lambda: t.send(self.cookie)
        t.connect()
        self.data.append(t)

    def on_udp(self, i, d):
        if len(d) > 16:
            self.udp_got += len(d)
            self.udp_rx += 1

    def counters(self):
        if self.isudp:
            return dict(got=self.udp_got, pk=self.udp_rx, sent=self.udp_sent)
        return dict(got=sum(t.got for t in self.data), pk=sum(t.segs for t in self.data),
                    sent=sum(t.una for t in self.data), retx=sum(t.retx for t in self.data),
                    ooo=sum(t.ooo for t in self.data))

    def window(self, begin):
        if begin:
            self.c0, self.t1 = self.counters(), self.w.now
        else:
            c = self.counters()
            self.win = {k: c[k] - self.c0[k] for k in c}
            self.win['ns'] = self.w.now - self.t1
            self.stopped = True
            self.w.at(self.w.now + 100 * MS, lambda: self.ctl.send(bytes([self.END])))
        self.on_window(begin)

    stopped = False

    def feed_stream(self, i):
        """The sending side of iperf3: blocks of blk bytes, at the target rate."""
        if self.stopped:
            return
        el = self.w.now - self.t0
        if self.isudp:
            p = self.data[i]
            self.udp_seq[i] = n = self.udp_seq.get(i, 0) + 1
            hd = struct.pack('!III', el // SEC, el % SEC // 1000, n)
            self.h.udp_tx(p, self.dst, 5201, hd + PAY[:self.blk - 12])
            self.udp_sent += self.blk
            line = max(self.blk + 42, 60) + 24
            gap = max(line * 80, self.blk * 8 * self.n * SEC // self.rate if self.rate else 0)
            self.w.at(self.t0 + (n * gap if self.n == 1 else el + gap), lambda: self.feed_stream(i))
            return
        t = self.data[i]
        if self.rate:
            # the sender sleeps until the average is below the target, 1 ms at a time
            if t.end * 8 * SEC < self.rate * max(el, 1) and t.end - t.una < 4 * self.blk:
                t.more(self.blk)
            self.w.at(self.w.now + MS, lambda: self.feed_stream(i))
        else:
            def refill():
                while not self.stopped and t.end - t.una < 4 * self.blk:
                    t.more(self.blk)
            t.on_acked = refill
            refill()
