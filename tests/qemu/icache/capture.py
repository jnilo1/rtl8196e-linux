#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Capture one workload interval on the single-interface QEMU test guest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT))
from run_tests import Guest, LAN


def symbols(kernel, nm):
    text = subprocess.check_output([nm, "-n", str(kernel)], text=True)
    names = {"__iram", "__iram_tail", "version_proc_show"}
    values = {f[2]: int(f[0], 16) for f in map(str.split, text.splitlines())
              if len(f) == 3 and f[2] in names}
    if set(values) != names:
        raise ValueError(f"{kernel}: missing symbols {names - values.keys()}")
    return values


def counters(path):
    intervals = []
    for line in path.read_text().splitlines():
        if line.startswith("interval "):
            fields = line.split()
            intervals.append(dict(zip(fields[2::2], map(int, fields[3::2]))))
    if len(intervals) != 2 or any(i["colour_mismatch"] for i in intervals):
        raise ValueError(f"expected two complete intervals with valid set indices: {intervals}")
    return intervals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory for this capture")
    parser.add_argument("--out", type=Path, default=os.getenv("OUT", KIT / "out"))
    parser.add_argument("--qemu", type=Path, default=os.getenv("QEMU", KIT / "qemu-src/build/qemu-system-mips"))
    parser.add_argument("--nm", default=os.getenv("CROSS_COMPILE", "mips-lexra-linux-musl-") + "nm")
    parser.add_argument("--kernel", type=Path, help="unstripped test ELF, default OUT/vmlinux-off")
    parser.add_argument("--command", default="ping 192.168.1.2")
    parser.add_argument("--trace", action="store_true", help="record an empty-window trace for replay")
    args = parser.parse_args()
    kernel = (args.kernel or args.out / "vmlinux-off").resolve()
    plugin = (args.out / "icache.so").resolve()
    sym = symbols(kernel, args.nm)
    lo, hi = sym["__iram"], sym["__iram_tail"]
    if args.trace and lo != hi:
        parser.error("record with an empty I-MEM window")
    dest = args.directory.resolve()
    if "," in str(dest) or "," in str(plugin):
        parser.error("QEMU plugin paths cannot contain commas")
    dest.mkdir(parents=True)
    stats = dest / "counts"
    options = (f"{plugin},out={stats},trigger={sym['version_proc_show']:#x},"
               f"imem_lo={lo:#x},imem_hi={hi:#x}")
    if args.trace:
        options += f",trace={dest / 'fetch'}"
    guest = Guest(args.qemu, args.out, dest, "guest", kernel, "lidl.dtb", 4,
                  {4: LAN}, extra_args=["-plugin", options], forward=False)
    try:
        marker = "cat /proc/version >/dev/null"
        for cmd in (marker, args.command, marker):
            status, text = guest.sh(cmd, timeout=180)
            if status:
                raise RuntimeError(f"{cmd}: {status}\n{text}")
    finally:
        guest.stop()
    intervals = counters(stats)
    meta = {"kernel_sha256": hashlib.sha256(kernel.read_bytes()).hexdigest(),
            "symbols": sym, "intervals": intervals, "command": args.command}
    (dest / "capture.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(intervals[1], indent=2))


if __name__ == "__main__":
    main()
