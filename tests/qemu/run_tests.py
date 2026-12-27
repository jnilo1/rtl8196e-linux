#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Ethernet regression tests for rtl8196e-eth on the QEMU rtl8196e machine,
and a check of the machine's D-MEM model.

Direct boot: -kernel vmlinux -dtb DTB -initrd initramfs.cpio, no flash, no
bootloader. Each switch port with a cable is a QEMU netdev (slirp); every
cable is captured to a pcap. What build.sh writes to OUT is booted:

  n302r  vmlinux-on (CONFIG_RTL8196E_ETH_MULTI_IFACE=y) with n302r.dtb:
         eth0 = LAN ports 1-4 (VLAN 1), eth1 = WAN port 0 (VLAN 2)
    lan-pN   cable in LAN port N only: carrier on eth0, none on eth1, the
             guest pings the host and the host reaches the guest's TCP port 23
    wan      cables in port 4 and port 0: eth1 pings slirp's 10.0.2.2, PVIDs
             read back 2 (port 0) and 1 (ports 1-5), and neither capture
             carries the other side's MAC or addresses
  single vmlinux-off (option off) with lidl.dtb: eth0 = port 4 and no eth1;
         carrier, ping and TCP over port 4
  dmem   dmem.elf alone, no kernel: the SDRAM -> D-MEM copy sequence of
         imem.S and what it relies on; the verdict is read on the console

Limits (README.md, "The model"): no throughput is measured, see nat/ for that;
QEMU does not model L2 or VLAN switching between ports; the test kernels have
nothing in I-MEM.

  run_tests.py [--qemu PATH] [--out DIR] [--logs DIR] [TEST...]

Exit code 0 when every selected test passes, 1 otherwise. Python 3.8+ and the
standard library only; Linux and macOS hosts.
"""
import argparse
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAN = "net=192.168.1.0/24,host=192.168.1.2,restrict=on"
WAN = "net=10.0.2.0/24,restrict=on"
PVCR = (0x1B804A08, 0x1B804A0C, 0x1B804A10)   # PVIDs of ports 0/1, 2/3, 4/5
BOOT_TIMEOUT = 120
DMEM_TIMEOUT = 20


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pcap_frames(path):
    data = Path(path).read_bytes()
    if len(data) < 24:
        return []
    endian = "<" if data[:4] == b"\xd4\xc3\xb2\xa1" else ">"
    frames, off = [], 24
    while off + 16 <= len(data):
        incl = struct.unpack(endian + "I", data[off + 8:off + 12])[0]
        frames.append(data[off + 16:off + 16 + incl])
        off += 16 + incl
    return frames


def ipv4_addrs(frame):
    """Source and destination of an IPv4 frame, and the sender and target of an ARP frame."""
    kind = frame[12:14]
    if kind == b"\x08\x00" and len(frame) >= 34:
        return [socket.inet_ntoa(frame[26:30]), socket.inet_ntoa(frame[30:34])]
    if kind == b"\x08\x06" and len(frame) >= 42:
        return [socket.inet_ntoa(frame[28:32]), socket.inet_ntoa(frame[38:42])]
    return []


class Guest:
    """One QEMU run: console on stdin/stdout, cables {port: slirp options}."""

    def __init__(self, qemu, out, logdir, name, kernel, dtb, lanport, cables, extra_args=(), forward=True):
        self.dir = logdir / name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tcp = free_port() if forward else None
        # the cable in lanport is the machine's -nic; the others are -netdev pN=ID
        nets, machine = [], f"rtl8196e,lanport={lanport}"
        for port, opts in sorted(cables.items()):
            nid = "lan" if port == lanport else f"p{port}"
            if port == lanport:
                redirect = f",hostfwd=tcp:127.0.0.1:{self.tcp}-192.168.1.1:23" if forward else ""
                nets += ["-nic", f"user,id=lan,{opts}{redirect}"]
            else:
                nets += ["-netdev", f"user,id={nid},{opts}"]
                machine += f",p{port}={nid}"
            nets += ["-object", f"filter-dump,id={nid}dump,netdev={nid},file={self.dir / f'p{port}.pcap'}"]
        cmd = [str(qemu), "-M", machine, "-m", "32", "-display", "none", "-monitor", "none",
               "-serial", "stdio", "-kernel", str(out / kernel), "-dtb", str(out / dtb),
               "-initrd", str(out / "initramfs.cpio"),
               "-append", "console=ttyS0,38400 loglevel=7 rdinit=/init", *nets, *extra_args]
        (self.dir / "cmd.txt").write_text(" ".join(cmd) + "\n")
        self.log = open(self.dir / "console.log", "wb")
        self.buf = b""
        self.lock = threading.Condition()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self._reader, daemon=True).start()
        self.n = 0
        try:
            self.expect(rb"rtl8196e-qemu: ready", BOOT_TIMEOUT)
        except BaseException:
            self.stop()
            raise
        self.boot_log = (self.dir / "console.log").read_bytes().decode(errors="replace")

    def _reader(self):
        while True:
            b = self.proc.stdout.read1(4096)
            if not b:
                with self.lock:
                    self.lock.notify_all()
                return
            self.log.write(b)
            self.log.flush()
            with self.lock:
                self.buf += b
                self.lock.notify_all()

    def expect(self, pattern, timeout):
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        with self.lock:
            while True:
                m = rx.search(self.buf)
                if m:
                    self.buf = self.buf[m.end():]
                    return m
                left = end - time.monotonic()
                status = self.proc.poll()
                if left <= 0 or status is not None:
                    why = "timeout" if status is None else f"QEMU exited with status {status}"
                    tail = self.buf.decode(errors="replace").replace("\r", "").splitlines()[-10:]
                    raise AssertionError(f"{why} waiting for {pattern!r} (console.log in {self.dir})"
                                         + "".join(f"\n    | {line}" for line in tail))
                self.lock.wait(min(left, 1))

    def sh(self, cmd, timeout=60):
        """Runs cmd in the console shell; returns (exit status, output)."""
        self.n += 1
        # the tty echoes the command line with B""EGIN and E""ND: only the output matches
        line = f'echo "@@B""EGIN{self.n}"; {{ {cmd}; }} 2>&1; echo "@@E""ND{self.n} $?"\n'
        self.proc.stdin.write(line.encode())
        self.proc.stdin.flush()
        m = self.expect(rb"(?s)@@BEGIN%d\r?\n(.*?)@@END%d (\d+)" % (self.n, self.n), timeout)
        return int(m.group(2)), m.group(1).decode(errors="replace").replace("\r", "")

    def tcp_shell(self, cmd, timeout=20):
        """Runs cmd in the guest's TCP shell through the LAN cable's host forward."""
        with socket.create_connection(("127.0.0.1", self.tcp), timeout=timeout) as s:
            s.sendall(cmd.encode() + b"; exit\n")
            data = b""
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    b = s.recv(4096)
                except socket.timeout:
                    break
                if not b:
                    break
                data += b
            return data.decode(errors="replace")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        if not self.log.closed:
            self.log.close()


class Runner:
    def __init__(self, args):
        self.qemu, self.out, self.logs = args.qemu, args.out, args.logs
        self.failed = []

    def check(self, name, ok, detail=""):
        print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f": {detail}" if detail and not ok else ""))
        if not ok:
            self.failed.append(name)
        return ok

    def boot(self, name, kernel, dtb, lanport, cables):
        print(f"{name}: {kernel} + {dtb}, cables in port(s) {', '.join(map(str, sorted(cables)))}")
        return Guest(self.qemu, self.out, self.logs, name, kernel, dtb, lanport, cables)

    def lan_basics(self, g, port, eth1):
        # the WAN interface stays down until brought up: up it to read its carrier
        g.sh("ifconfig eth1 up; sleep 2" if eth1 else "sleep 2")
        st, carrier = g.sh("cat /sys/class/net/eth0/carrier")
        self.check(f"p{port}: eth0 has carrier", st == 0 and carrier.split() == ["1"], carrier)
        if eth1:
            st, c1 = g.sh("cat /sys/class/net/eth1/carrier")
            self.check(f"p{port}: eth1 has no carrier without a WAN cable", st == 0 and c1.split() == ["0"], c1)
        else:
            st, ls = g.sh("ls /sys/class/net")
            self.check(f"p{port}: no eth1 with the option off", st == 0 and "eth1" not in ls, ls)
        st, ping = g.sh("ping 192.168.1.2", timeout=30)
        self.check(f"p{port}: guest pings the host over port {port}", "192.168.1.2 is alive!" in ping, ping)
        out = g.tcp_shell(f"echo reached-over-p{port}")
        self.check(f"p{port}: host reaches the guest's TCP port over port {port}", f"reached-over-p{port}" in out, out)

    def n302r_lan(self, port):
        g = self.boot(f"n302r-lan-p{port}", "vmlinux-on", "n302r.dtb", port, {port: LAN})
        try:
            self.check(f"p{port}: the driver took both interfaces from the passed DT",
                       "eth0: ports 0x1e vid 1, eth1: ports 0x1 vid 2" in g.boot_log)
            self.lan_basics(g, port, eth1=True)
            # give eth1 its WAN address and make it send: none of it may reach the LAN cable
            status, _ = g.sh("ifconfig eth1 10.0.2.15 netmask 255.255.255.0 up")
            self.check(f"p{port}: configured eth1", status == 0)
            # Minimal BusyBox ping takes just a host. No WAN cable is connected.
            status, reply = g.sh("ping 10.0.2.2", timeout=30)
            self.check(f"p{port}: WAN ping has no reply", status == 1 and "bad address" not in reply)
            st, macs = g.sh("cat /sys/class/net/eth1/address")
            wan_mac = bytes.fromhex(macs.split()[0].replace(":", ""))
        finally:
            g.stop()
        frames = pcap_frames(g.dir / f"p{port}.pcap")
        self.check(f"p{port}: the LAN capture has no WAN addresses",
                   not [a for f in frames for a in ipv4_addrs(f) if a.startswith("10.0.2.")])
        self.check(f"p{port}: the LAN capture has no eth1 frame", not [f for f in frames if f[6:12] == wan_mac])

    def n302r_wan(self):
        g = self.boot("n302r-wan", "vmlinux-on", "n302r.dtb", 4, {4: LAN, 0: WAN})
        try:
            g.sh("ifconfig eth1 10.0.2.15 netmask 255.255.255.0 up; sleep 2")
            st, c1 = g.sh("cat /sys/class/net/eth1/carrier")
            self.check("wan: eth1 has carrier with a cable in port 0", c1.split() == ["1"], c1)
            st, ping = g.sh("ping 10.0.2.2", timeout=30)
            self.check("wan: eth1 pings slirp's 10.0.2.2 over port 0", "10.0.2.2 is alive!" in ping, ping)
            st, ping = g.sh("ping 192.168.1.2", timeout=30)
            self.check("wan: eth0 still pings the host over port 4", "192.168.1.2 is alive!" in ping, ping)
            st, macs = g.sh("cat /sys/class/net/eth0/address /sys/class/net/eth1/address")
            found = re.findall(r"^([0-9a-f]{2}(?::[0-9a-f]{2}){5})$", macs, re.M)
            assert len(found) == 2, f"no MAC for eth0 and eth1: {macs}"
            lan_mac, wan_mac = (bytes.fromhex(m.replace(":", "")) for m in found)
            st, pv = g.sh("; ".join(f"devmem 0x{a:08x}" for a in PVCR))
            vals = [int(v, 16) for v in re.findall(r"^0x([0-9A-Fa-f]{8})$", pv, re.M)]
            self.check("wan: PVIDs read back 2 on port 0 and 1 on ports 1-5",
                       vals == [0x00010002, 0x00010001, 0x00010001], pv)
        finally:
            g.stop()
        wan = pcap_frames(g.dir / "p0.pcap")
        lan = pcap_frames(g.dir / "p4.pcap")
        self.check("wan: eth1 sent frames on the WAN cable", any(f[6:12] == wan_mac for f in wan))
        self.check("wan: no eth0 frame on the WAN cable", not [f for f in wan if f[6:12] == lan_mac])
        self.check("wan: no LAN address on the WAN cable",
                   not [a for f in wan for a in ipv4_addrs(f) if a.startswith("192.168.1.")])
        self.check("wan: eth0 sent frames on the LAN cable", any(f[6:12] == lan_mac for f in lan))
        self.check("wan: no eth1 frame on the LAN cable", not [f for f in lan if f[6:12] == wan_mac])
        self.check("wan: no WAN address on the LAN cable",
                   not [a for f in lan for a in ipv4_addrs(f) if a.startswith("10.0.2.")])

    def single(self):
        g = self.boot("single-p4", "vmlinux-off", "lidl.dtb", 4, {4: LAN})
        try:
            self.lan_basics(g, 4, eth1=False)
        finally:
            g.stop()

    def dmem(self):
        """dmem.elf alone on the machine: it prints its verdict on the console and loops."""
        print("dmem: dmem.elf, no kernel")
        logdir = self.logs / "dmem"
        logdir.mkdir(parents=True, exist_ok=True)
        cmd = [str(self.qemu), "-M", "rtl8196e", "-m", "32", "-display", "none", "-monitor", "none",
               "-serial", "stdio", "-kernel", str(self.out / "dmem.elf")]
        (logdir / "cmd.txt").write_text(" ".join(cmd) + "\n")
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out, end = b"", time.monotonic() + DMEM_TIMEOUT
        try:
            os.set_blocking(proc.stdout.fileno(), False)
            while time.monotonic() < end and proc.poll() is None and not re.search(rb"dmem: (PASS|FAIL .)", out):
                select.select([proc.stdout], [], [], 0.2)
                out += proc.stdout.read() or b""
        finally:
            proc.kill()
            proc.wait()
        (logdir / "console.log").write_bytes(out)
        text = out.decode(errors="replace").replace("\r", "").strip()
        self.check("dmem: dmem.elf reports PASS",
                   "dmem: PASS" in text, text or "no verdict on the console")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--qemu", default=os.environ.get("QEMU", HERE / "qemu-src/build/qemu-system-mips"), type=Path)
    ap.add_argument("--out", default=os.environ.get("OUT", HERE / "out"), type=Path)
    ap.add_argument("--logs", type=Path, help="keep console logs and captures here (default: a temporary directory)")
    ap.add_argument("tests", nargs="*", help="n302r-lan-p1..p4, n302r-wan, single, dmem (default: all)")
    args = ap.parse_args()
    for f in ("vmlinux-on", "vmlinux-off", "n302r.dtb", "lidl.dtb", "initramfs.cpio", "dmem.elf"):
        if not (args.out / f).exists():
            sys.exit(f"{args.out / f} is missing: run build.sh first")
    if not args.qemu.exists():
        sys.exit(f"{args.qemu} is missing: run build_qemu.sh first, or pass --qemu")
    tmp = None
    if not args.logs:
        tmp = args.logs = Path(tempfile.mkdtemp(prefix="rtl8196e-qemu-"))
    r = Runner(args)
    tests = {**{f"n302r-lan-p{p}": (lambda p=p: r.n302r_lan(p)) for p in (1, 2, 3, 4)},
             "n302r-wan": r.n302r_wan, "single": r.single, "dmem": r.dmem}
    for name in args.tests or tests:
        if name not in tests:
            sys.exit(f"unknown test {name}; known: {', '.join(tests)}")
        try:
            tests[name]()
        except Exception as e:     # a crash in one test fails it, the others still run
            r.check(name, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(r.failed) if r.failed else 'all passed'} (logs in {args.logs})")
    if tmp and not r.failed:
        shutil.rmtree(tmp)
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(main())
