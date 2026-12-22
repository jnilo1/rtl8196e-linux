#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Known-good and known-bad frames for the RX checksum bits of the RTL8196E.

  corpus   one frame per case, slowly; writes frames.pcap and manifest.json
  flood    the corpus with varying payloads, in random order at a given rate
  session  an established TCP connection to csum_sink with corrupted segments
           mixed in; checks that none of them is acknowledged
  check    compare a dump of /proc/rtl8196e_csum_obs with manifest.json

Frames leave through an AF_PACKET socket, so the host stack and the NIC do not
touch their checksums; only the Ethernet FCS is added. Needs CAP_NET_RAW.
Python 3.9+ and the standard library only. See README.md.
"""
import argparse
import json
import os
import random
import re
import socket
import struct
import sys
import time

SRC_MAC = bytes.fromhex("024353000001")     # 02:43:53:* is what the kernel logs
TAG = b"CSUM"
FIN, SYN, RST, PSH, ACK = 1, 2, 4, 8, 16
CLOSED_PORT = 9


def csum(data):
    if len(data) & 1:
        data += b"\0"
    s = sum(struct.unpack(f">{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def pseudo(src, dst, proto, length):
    return src + dst + struct.pack(">BBH", 0, proto, length)


def ip4(src, dst, proto, payload, ident=0, opts=b"", frag=0x4000, tot_len=None, check=None,
        ihl=None, version=4, ttl=64, tos=0):
    hlen = 20 + len(opts)
    h = struct.pack(">BBHHHBBH", version << 4 | (hlen // 4 if ihl is None else ihl), tos,
                    hlen + len(payload) if tot_len is None else tot_len, ident, frag, ttl,
                    proto, 0) + src + dst + opts
    c = csum(h)
    if check is not None:
        c = check(c)
    return h[:10] + struct.pack(">H", c) + h[12:] + payload


def tcp(src, dst, sport, dport, seq, ack, flags, data=b"", opts=b"", check=None, doff=None,
        extra_sum=b"", window=8192):
    hlen = 20 + len(opts)
    h = struct.pack(">HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF,
                    (hlen // 4 if doff is None else doff) << 4, flags, window, 0, 0) + opts
    c = csum(pseudo(src, dst, 6, len(h) + len(data) + len(extra_sum)) + h + data + extra_sum)
    if check is not None:
        c = check(c)
    return h[:16] + struct.pack(">H", c) + h[18:] + data


def udp(src, dst, sport, dport, data=b"", check=None):
    h = struct.pack(">HHHH", sport, dport, 8 + len(data), 0)
    c = csum(pseudo(src, dst, 17, len(h) + len(data)) + h + data) or 0xFFFF
    if check is not None:
        c = check(c)
    return h[:6] + struct.pack(">H", c) + data


def bad(c):
    """A wrong checksum that is not the other representation of zero."""
    return c ^ 0x5A5A


def tag(n):
    return TAG + struct.pack(">I", n)


class Corpus:
    def __init__(self, src, dst, dst_mac, seed):
        self.src, self.dst, self.mac = src, dst, dst_mac
        self.rng = random.Random(seed)
        self.frames, self.cases = [], []

    def eth(self, payload, etype=0x0800):
        return self.mac + SRC_MAC + struct.pack(">H", etype) + payload

    def data(self, n, idx):
        """n payload bytes that end with the tag of this frame when it fits."""
        t = tag(idx)
        return self.rng.randbytes(n - 8) + t if n >= 8 else self.rng.randbytes(n)

    def add(self, name, frame, ip=1, l4=1, cls="tcp"):
        """Expected software results: 0 wrong, 1 right, 2 not checked."""
        idx = len(self.frames)
        if len(frame) < 60:                 # the tag goes into the Ethernet padding
            pad = 60 - len(frame)
            frame += (b"\0" * pad + tag(idx))[-pad:]
        self.frames.append(frame)
        self.cases.append({"idx": idx, "name": name, "len": len(frame), "cls": cls,
                           "ip": ip, "l4": l4})

    def build(self):
        s, d, rng = self.src, self.dst, self.rng
        seg = lambda flags, data=b"", **k: tcp(s, d, 40000, CLOSED_PORT, rng.getrandbits(32),
                                               rng.getrandbits(32) if flags & ACK else 0, flags, data, **k)
        ts = b"\x01\x01\x08\x0a" + b"\x11\x22\x33\x44\x55\x66\x77\x88"
        syn = b"\x02\x04\x05\xb4\x04\x02" + ts[2:] + b"\x01\x03\x03\x07"
        nxt = lambda: len(self.frames)
        shapes = [("syn", SYN, 0, b""), ("syn-opts", SYN, 0, syn), ("ack", ACK, 0, b""),
                  ("ack-ts", ACK, 0, ts), ("rst", RST | ACK, 0, b""), ("fin", FIN | ACK, 0, b"")]
        shapes += [(f"data{n}", ACK | PSH, n, b"") for n in
                   (1, 2, 5, 6, 7, 8, 9, 15, 16, 17, 64, 100, 101, 511, 512, 535, 536, 1024, 1447, 1459, 1460)]
        shapes += [(f"data{n}-ts", ACK | PSH, n, ts) for n in (1, 6, 101, 1000, 1447, 1448)]
        # IP checksum x TCP checksum, for every shape
        for name, fl, n, op in shapes:
            for ipok in (1, 0):
                for l4ok in (1, 0):
                    p = seg(fl, self.data(n, nxt()), opts=op, check=None if l4ok else bad)
                    self.add(f"{name}/ip{ipok}/tcp{l4ok}",
                             self.eth(ip4(s, d, 6, p, nxt(), check=None if ipok else bad)), ipok, l4ok)
        for n in (0, 1, 64, 101, 1000, 1460):
            # special values of the field; 0 means "none" in UDP only
            for v in (0x0000, 0xFFFF, 0x0001):
                p = seg(ACK, self.data(n, nxt()), check=lambda c, v=v: v)
                self.add(f"tcp-field-{v:04x}/{n}", self.eth(ip4(s, d, 6, p, nxt())), 1, 0)
            p = seg(ACK, self.data(n, nxt()), check=lambda c: c ^ 0xFFFF)
            self.add(f"tcp-inverted/{n}", self.eth(ip4(s, d, 6, p, nxt())), 1, 0)
            for bit in (0, 7, 8, 15):
                p = seg(ACK, self.data(n, nxt()), check=lambda c, bit=bit: c ^ 1 << bit)
                self.add(f"tcp-check-bit{bit}/{n}", self.eth(ip4(s, d, 6, p, nxt())), 1, 0)
            # damaged after the checksum was computed: first, middle and last payload byte
            for where in ("first", "mid", "last") if n else ():
                p = bytearray(seg(ACK, self.data(n, nxt())))
                p[{"first": 20, "mid": 20 + n // 2, "last": len(p) - 1}[where]] ^= 0x10
                self.add(f"payload-{where}/{n}", self.eth(ip4(s, d, 6, bytes(p), nxt())), 1, 0)
            # damaged TCP header fields
            for fname, off in (("sport", 1), ("seq", 7), ("ack", 11), ("window", 15), ("urg", 19)):
                p = bytearray(seg(ACK, self.data(n, nxt())))
                p[off] ^= 0x04
                self.add(f"hdr-{fname}/{n}", self.eth(ip4(s, d, 6, bytes(p), nxt())), 1, 0)
            # pseudo-header: checksum computed for other addresses, protocol or length
            other = bytes((s[0], s[1], s[2], s[3] ^ 1))
            p = tcp(other, d, 40000, CLOSED_PORT, 1, 1, ACK, self.data(n, nxt()))
            self.add(f"pseudo-saddr/{n}", self.eth(ip4(s, d, 6, p, nxt())), 1, 0)
            other = bytes((d[0], d[1], d[2], d[3] ^ 1))
            p = tcp(s, other, 40000, CLOSED_PORT, 1, 1, ACK, self.data(n, nxt()))
            self.add(f"pseudo-daddr/{n}", self.eth(ip4(s, d, 6, p, nxt())), 1, 0)
            p = seg(ACK, self.data(n, nxt()), check=lambda c: csum(struct.pack(">HH", ~c & 0xFFFF, 1)))
            self.add(f"pseudo-length+1/{n}", self.eth(ip4(s, d, 6, p, nxt())), 1, 0)
        # tot_len and bytes behind the datagram
        for n in (40, 101, 1000):
            t = rng.randbytes(24)
            self.add(f"trailer/{n}/tcp1", self.eth(ip4(s, d, 6, seg(ACK, rng.randbytes(n)), nxt())
                                                   + t + tag(nxt())), 1, 1)
            self.add(f"trailer/{n}/tcp0", self.eth(ip4(s, d, 6, seg(ACK, rng.randbytes(n), check=bad), nxt())
                                                   + t + tag(nxt())), 1, 0)
            # right only if the hardware sums to the end of the frame, not to tot_len
            data, tr = rng.randbytes(n), t + tag(nxt())
            p = seg(ACK, data, extra_sum=tr)
            self.add(f"trailer-summed/{n}", self.eth(ip4(s, d, 6, p, nxt()) + tr), 1, 0)
            p = seg(ACK, self.data(n, nxt()))
            self.add(f"tot_len-too-long/{n}", self.eth(ip4(s, d, 6, p, nxt(), tot_len=20 + len(p) + 40)),
                     1, 2, "ip-malformed")
            self.add(f"tot_len-short/{n}", self.eth(ip4(s, d, 6, p, nxt(), tot_len=len(p))), 1, 0)
        self.add("tot_len-below-ihl", self.eth(ip4(s, d, 6, seg(ACK, self.data(40, nxt())), nxt(), tot_len=16)),
                 1, 2, "ip-malformed")
        # TCP header lengths
        for doff in (0, 4, 15):
            p = seg(ACK, self.data(24, nxt()), doff=doff)
            self.add(f"doff{doff}", self.eth(ip4(s, d, 6, p, nxt())), 1, 1, "tcp-malformed")
        self.add("tcp-short", self.eth(ip4(s, d, 6, seg(ACK)[:12], nxt())), 1, 2, "tcp-malformed")
        # IP options, versions and header fields
        for words in (1, 2, 5, 10):
            for l4ok in (1, 0):
                p = seg(ACK, self.data(64, nxt()), check=None if l4ok else bad)
                self.add(f"ipopt{words}/tcp{l4ok}",
                         self.eth(ip4(s, d, 6, p, nxt(), opts=b"\x01" * (4 * words))), 1, l4ok, "tcp-ipopt")
        p = seg(ACK, self.data(64, nxt()))
        self.add("ip-version5", self.eth(ip4(s, d, 6, p, nxt(), version=5)), 2, 2, "ip-malformed")
        p = seg(ACK, self.data(64, nxt()))
        self.add("ip-ihl4", self.eth(ip4(s, d, 6, p, nxt(), ihl=4)), 2, 2, "ip-malformed")
        for kw in ({"tos": 0xB8}, {"ttl": 1}, {"ttl": 255}, {"frag": 0}, {"frag": 0x8000}):
            for l4ok in (1, 0):
                p = seg(ACK, self.data(64, nxt()), check=None if l4ok else bad)
                self.add(f"ip-{kw}/tcp{l4ok}", self.eth(ip4(s, d, 6, p, nxt(), **kw)), 1, l4ok)
        # fragments: the checksum covers the datagram, so no single frame can be verified
        whole = seg(ACK, rng.randbytes(992))
        self.add("frag-first", self.eth(ip4(s, d, 6, whole[:512], nxt(), frag=0x2000)), 1, 2, "ip-frag")
        self.add("frag-last", self.eth(ip4(s, d, 6, whole[512:], nxt(), frag=64)), 1, 2, "ip-frag")
        self.add("frag-first/tcp0", self.eth(ip4(s, d, 6, seg(ACK, rng.randbytes(488), check=bad), nxt(),
                                                 frag=0x2000)), 1, 2, "ip-frag")
        # UDP control
        for n in (1, 8, 101, 1472):
            for ipok in (1, 0):
                for l4ok in (1, 0):
                    p = udp(s, d, 40000, CLOSED_PORT, self.data(n, nxt()), None if l4ok else bad)
                    self.add(f"udp{n}/ip{ipok}/udp{l4ok}",
                             self.eth(ip4(s, d, 17, p, nxt(), check=None if ipok else bad)), ipok, l4ok, "udp")
            p = udp(s, d, 40000, CLOSED_PORT, self.data(n, nxt()), lambda c: 0)
            self.add(f"udp{n}/zero", self.eth(ip4(s, d, 17, p, nxt())), 1, 2, "udp-zero")
        # other encapsulations: must stay CHECKSUM_NONE whatever the bits say
        for vid in (0, 1, 5):
            for l4ok in (1, 0):
                p = ip4(s, d, 6, seg(ACK, self.data(64, nxt()), check=None if l4ok else bad), nxt())
                self.add(f"vlan{vid}/tcp{l4ok}", self.eth(struct.pack(">HH", vid, 0x0800) + p, 0x8100),
                         2, 2, "vlan")
        for l4ok in (1, 0):
            p = ip4(s, d, 6, seg(ACK, self.data(64, nxt()), check=None if l4ok else bad), nxt())
            p = b"\xaa\xaa\x03\0\0\0\x08\x00" + p
            self.add(f"snap/tcp{l4ok}", self.eth(p, len(p)), 2, 2, "non-ip")
            s6 = bytes.fromhex("fe80000000000000004353fffe000001")
            d6 = bytes.fromhex("fe80000000000000004353fffe000002")
            data = self.data(64, nxt())
            h = struct.pack(">HHIIBBHHH", 40000, CLOSED_PORT, 1, 1, 0x50, ACK, 8192, 0, 0)
            c = csum(s6 + d6 + struct.pack(">II", 84, 6) + h + data)
            h = h[:16] + struct.pack(">H", c if l4ok else bad(c)) + h[18:]
            self.add(f"ipv6/tcp{l4ok}", self.eth(struct.pack(">IHBB", 6 << 28, 84, 6, 64) + s6 + d6 + h + data,
                                                 0x86DD), 2, 2, "ipv6")
        return self


def link(iface):
    if iface.startswith("udp:"):            # a QEMU "dgram" netdev: udp:LOCAL:REMOTE ports
        local, remote = map(int, iface.split(":")[1:])
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", local))
        s.connect(("127.0.0.1", remote))
        return s
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
    s.bind((iface, 0))
    return s


def promisc(s, iface):
    if s.family != socket.AF_PACKET:
        return
    # PACKET_ADD_MEMBERSHIP, PACKET_MR_PROMISC: our source MAC is not the NIC's
    s.setsockopt(263, 1, struct.pack("iHH8s", socket.if_nametoindex(iface), 1, 0, b""))


def arp(op, smac, sip, tmac, tip, dst=b"\xff" * 6):
    return (dst + smac + b"\x08\x06" + struct.pack(">HHBBH", 1, 0x0800, 6, 4, op)
            + smac + sip + tmac + tip).ljust(60, b"\0")


def check_address(s, src, dst):
    """MAC of the gateway; refuse a source address that another host uses."""
    gw = None
    for tip, probe in ((src, b"\0" * 4), (dst, src)):
        for _ in range(3):
            s.send(arp(1, SRC_MAC, probe, b"\0" * 6, tip))
            end = time.monotonic() + 0.5
            while (left := end - time.monotonic()) > 0:
                s.settimeout(left)
                try:
                    f = s.recv(2048)
                except socket.timeout:
                    break
                if f[12:14] == b"\x08\x06" and f[28:32] == tip and f[22:28] != SRC_MAC:
                    if tip == src:
                        sys.exit(f"{socket.inet_ntoa(src)} is in use by {f[22:28].hex(':')}")
                    gw = f[22:28]
            if gw:
                break
    if not gw:
        sys.exit(f"no ARP reply from {socket.inet_ntoa(dst)}")
    return gw


def setup(a):
    s = link(a.iface)
    promisc(s, a.iface)
    src, dst = socket.inet_aton(a.src), socket.inet_aton(a.dst)
    gw = check_address(s, src, dst)
    s.settimeout(2)
    return s, src, dst, gw


def write_pcap(path, frames):
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for i, fr in enumerate(frames):
            f.write(struct.pack("<IIII", i, 0, len(fr), len(fr)) + fr)


def cmd_corpus(a):
    s, src, dst, mac = setup(a)
    c = Corpus(src, dst, mac, a.seed).build()
    os.makedirs(a.out, exist_ok=True)
    write_pcap(os.path.join(a.out, "frames.pcap"), c.frames)
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump({"seed": a.seed, "repeat": a.repeat, "cases": c.cases}, f, indent=0)
    order = [i for i in range(len(c.frames)) for _ in range(a.repeat)]
    if a.shuffle:
        random.Random(a.seed).shuffle(order)
    for i in order:
        s.send(c.frames[i])
        time.sleep(a.gap)
    print(f"{len(c.frames)} cases x {a.repeat} sent")


def cmd_flood(a):
    s, src, dst, mac = setup(a)
    rng = random.Random(a.seed)
    # Corpus frames only: a flood with random damage to the headers made the
    # sending host's RTL8125B stop transmitting. Each seed gives other payloads.
    frames = []
    for i in range(12):
        c = Corpus(src, dst, mac, a.seed * 100 + i).build()
        pick = [k for k, case in enumerate(c.cases) if a.size is None or case["len"] <= a.size]
        good = [k for k in pick if c.cases[k]["cls"] == "tcp" and c.cases[k]["ip"] == c.cases[k]["l4"] == 1]
        frames += [c.frames[k] for k in pick + good * 3]
    s.settimeout(2)
    mean = sum(len(f) + 24 for f in frames) / len(frames)
    pps = a.mbps * 1e6 / 8 / mean
    t0 = time.monotonic()
    sent = 0
    while (now := time.monotonic() - t0) < a.seconds:
        due = int(now * pps)
        for _ in range(min(due - sent, 64)):
            s.send(frames[rng.randrange(len(frames))])
            sent += 1
        if sent >= due:
            time.sleep(0.0005)
    dt = time.monotonic() - t0
    print(json.dumps({"sent": sent, "seconds": round(dt, 2), "pps": round(sent / dt),
                      "mbps_on_wire": round(sent * mean * 8 / dt / 1e6, 1)}))


def pattern(off, n):
    return bytes((i * 131 + (i >> 8) * 17 + 7) & 0xFF for i in range(off, off + n))


def cmd_session(a):
    s, src, dst, mac = setup(a)
    rng = random.Random(a.seed)
    sport = rng.randrange(20000, 60000)
    iss = rng.getrandbits(32)
    ident = 0
    res = {"bytes": 0, "invalid": {}, "acked_invalid": 0, "retransmits": 0, "resets": 0}

    def send(seq, ack, flags, data=b"", opts=b"", mutate=None):
        nonlocal ident
        ident += 1
        kw, ipkw, saddr = {}, {}, src
        if mutate in ("bad-tcp", "bad-both"):
            kw["check"] = bad
        elif mutate == "tcp-zero":
            kw["check"] = lambda c: 0
        elif mutate == "pseudo":
            saddr = bytes((src[0], src[1], src[2], src[3] ^ 1))
        if mutate in ("bad-ip", "bad-both"):
            ipkw["check"] = bad
        p = bytearray(tcp(saddr, dst, sport, a.port, seq, ack, flags, data, opts, **kw))
        if mutate == "payload" and data:
            p[len(p) - 1 - rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        s.send((mac + SRC_MAC + b"\x08\x00"
                + ip4(src, dst, 6, bytes(p), ident & 0xFFFF, **ipkw)).ljust(60, b"\0"))

    def recv(timeout):
        """Next segment of our connection as (seq, ack, flags, length), or None."""
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                f = s.recv(2048)
            except socket.timeout:
                return None
            if f[6:12] != mac:
                continue
            if f[12:14] == b"\x08\x06" and f[20:22] == b"\0\x01" and f[38:42] == src:
                s.send(arp(2, SRC_MAC, src, mac, dst, mac))
                continue
            if f[12:14] != b"\x08\x00" or f[23] != 6 or f[30:34] != src:
                continue
            ihl = (f[14] & 15) * 4
            t = f[14 + ihl:]
            sp, dp, sq, ak, off, fl = struct.unpack(">HHIIBB", t[:14])
            if (sp, dp) == (a.port, sport):
                return sq, ak, fl, struct.unpack(">H", f[16:18])[0] - ihl - (off >> 4) * 4
        return None

    for _ in range(5):
        send(iss, 0, SYN, opts=b"\x02\x04\x05\xb4")
        r = recv(1.0)
        if r and r[2] & (SYN | ACK) == SYN | ACK:
            break
    else:
        sys.exit("no SYN|ACK")
    una, rcv = iss + 1 & 0xFFFFFFFF, r[0] + 1 & 0xFFFFFFFF
    send(una, rcv, ACK)
    kinds = ("bad-tcp", "tcp-zero", "payload", "pseudo", "bad-ip", "bad-both", "rst", "fin")
    end = time.monotonic() + a.seconds
    off = 0
    while time.monotonic() < end:
        n = rng.choice((1, 7, 100, 101, 512, 1459, 1460))
        good = pattern(off, n)
        kind = kinds[res.setdefault("steps", 0) % len(kinds)]
        res["steps"] += 1
        # The corrupted segment arrives first, at the sequence number the socket expects.
        wrong = good if kind == "payload" else bytes(b ^ 0xFF for b in good)
        if kind == "rst":
            send(una, rcv, RST | ACK, mutate="bad-tcp")
        elif kind == "fin":
            send(una, rcv, FIN | ACK, mutate="bad-tcp")
        else:
            send(una, rcv, ACK | PSH, wrong, mutate=kind)
        res["invalid"][kind] = res["invalid"].get(kind, 0) + 1
        while (r := recv(a.wait)):
            if r[2] & RST:
                res["resets"] += 1
            if r[1] != una:
                res["acked_invalid"] += 1
        if res["resets"] or res["acked_invalid"]:
            break
        want = una + n & 0xFFFFFFFF
        for attempt in range(6):
            send(una, rcv, ACK | PSH, good)
            t = time.monotonic() + 0.5
            while (left := t - time.monotonic()) > 0 and una != want:
                r = recv(left)
                if r and r[1] == want:
                    una = want
            if una == want:
                break
            res["retransmits"] += 1
        else:
            res["error"] = f"valid segment at {off} never acknowledged"
            break
        off += n
    res["bytes"] = off
    send(una, rcv, FIN | ACK)
    fin = time.monotonic() + 2
    while time.monotonic() < fin and (r := recv(0.5)):
        if r[2] & FIN:
            send(una + 1, r[0] + r[3] + 1, ACK)
    res["ok"] = not (res["resets"] or res["acked_invalid"] or "error" in res)
    print(json.dumps(res))
    sys.exit(0 if res["ok"] else 1)


REC = re.compile(r"^([RF]) (\S+) (\d) (\d) (\d) (.*)$")


def cmd_check(a):
    """Exit code 1 when a trusted-class frame is a false positive, 2 on a broken run."""
    totals, recs, fps, lost, fp_total = [], {}, [], 0, None
    for line in open(a.dump):
        f = line.split()
        if not f:
            continue
        if f[0] == "T":
            totals.append((f[1], *map(int, f[2:])))
        elif f[0] == "X":
            fp_total = int(f[1])
        elif f[0] == "L":
            lost = int(f[1]) - int(f[2])
        elif (m := REC.match(line)):
            kv = dict(x.split("=") for x in m[6].split())
            r = (m[2], int(m[3]), int(m[4]), int(m[5]), kv)
            if m[1] == "F":
                fps.append(r)
            else:
                # the IP ID carries the case number; other frames end with a tag
                t = bytes.fromhex(kv["tail"])
                if m[2].startswith(("ip-", "tcp", "udp")):
                    recs.setdefault(int(kv["id"]), []).append(r)
                elif t[:4] == TAG:
                    recs.setdefault(struct.unpack(">I", t[4:])[0], []).append(r)
    if fp_total is None:
        sys.exit(2)                         # not a dump
    print("class          ip l4 | IP_OK,L4_OK:  0,0       0,1       1,0       1,1")
    table = {}
    for c, i, l, h, n in totals:
        table.setdefault((c, i, l), [0] * 4)[h] = n
    for (c, i, l), n in sorted(table.items()):
        print(f"{c:14s} {'01-'[i]}  {'01-'[l]}  |      " + "".join(f"{x:10d}" for x in n))
    trusted = sum(n for c, i, l, h, n in totals if c in ("tcp", "udp") and h == 3 and 0 in (i, l))
    print(f"false positives: {fp_total} in all, {trusted} in plain tcp/udp; log overflow: {lost}")
    broken = 0
    if a.manifest:
        man = json.load(open(a.manifest))
        missing, wrong, groups = [], [], {}
        for case in man["cases"]:
            rs = recs.get(case["idx"], [])
            if len(rs) != man["repeat"]:
                missing.append(f"{case['name']} ({len(rs)}/{man['repeat']})")
            for r in rs:
                if r[:3] != (case["cls"], case["ip"], case["l4"]):
                    wrong.append(f"{case['name']}: want {case['cls']} {case['ip']} {case['l4']}, got {r[:3]}")
            hw = sorted({r[3] for r in rs})
            groups.setdefault((case["cls"], case["ip"], case["l4"], tuple(hw)), []).append(case["name"])
        print("\ncorpus: class ip l4 -> observed bits (2 IP_OK, 1 L4_OK): cases")
        for k, names in sorted(groups.items()):
            print(f"  {k[0]} {'01-'[k[1]]} {'01-'[k[2]]} -> {list(k[3])}: {len(names)}  {', '.join(names[:a.names])}"
                  + (" ..." if len(names) > a.names else ""))
        print(f"cases not logged {man['repeat']} time(s): {len(missing)} {missing[:20]}")
        print(f"software result differs from the manifest: {len(wrong)} {wrong[:10]}")
        broken = bool(wrong)
    sys.exit(2 if broken else 1 if trusted else 0)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("corpus", cmd_corpus), ("flood", cmd_flood), ("session", cmd_session)):
        q = sub.add_parser(name)
        q.set_defaults(fn=fn)
        q.add_argument("--iface", required=True, help="interface, or udp:LOCAL:REMOTE for QEMU")
        q.add_argument("--src", required=True, help="unused IPv4 address of the LAN, not the host's")
        q.add_argument("--dst", required=True, help="address of the gateway")
        q.add_argument("--seed", type=int, default=1)
        if name == "corpus":
            q.add_argument("--out", required=True)
            q.add_argument("--repeat", type=int, default=3)
            q.add_argument("--gap", type=float, default=0.002)
            q.add_argument("--shuffle", action="store_true")
        elif name == "flood":
            q.add_argument("--mbps", type=float, default=50)
            q.add_argument("--seconds", type=float, default=20)
            q.add_argument("--size", type=int, help="only frames up to this length")
        else:
            q.add_argument("--port", type=int, default=7777)
            q.add_argument("--seconds", type=float, default=30)
            q.add_argument("--wait", type=float, default=0.01, help="listening time after a corrupted segment")
    q = sub.add_parser("check")
    q.set_defaults(fn=cmd_check)
    q.add_argument("dump")
    q.add_argument("--manifest")
    q.add_argument("--names", type=int, default=6)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
