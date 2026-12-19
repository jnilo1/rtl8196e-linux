#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Count the D-cache misses of one workload on the single-interface QEMU guest.

Boots OUT/vmlinux-off with dcache.so, runs the workload between two reads of
/proc/version (the plugin's interval boundaries) and reports the interval of
the workload: totals, where the misses of kernel code fall (static data of
the image by symbol, or memory outside the image, init memory included since
it is freed after boot), and how much a D-MEM
window of 8 KiB could take if it held the static objects that miss most per
byte. That last figure is a first-order bound: it leaves the rest of the
cache as it was, and counts no cost for going through the window.

  capture.py DIRECTORY [--ways 1|2|4] [--command CMD] [--window LO:HI]
"""
import argparse
import bisect
import json
import os
from pathlib import Path
import subprocess
import sys

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT))
from run_tests import Guest, LAN

LINE = 16
DMEM = 8192


def symbols(kernel, nm):
    """Symbols by address: [(address, size, type, name)], sizes from nm -S where it has one."""
    table = []
    for f in map(str.split, subprocess.check_output([nm, "-n", "-S", str(kernel)], text=True).splitlines()):
        if len(f) == 4:
            table.append((int(f[0], 16), int(f[1], 16), f[2], f[3]))
        elif len(f) == 3:
            table.append((int(f[0], 16), 0, f[1], f[2]))
    return table


def intervals(path):
    blocks, lines = [], None
    for text in path.read_text().splitlines():
        f = text.split()
        if f[0] == "interval":
            lines = {}
            blocks.append((dict(zip(f[2::2], map(int, f[3::2]))), lines))
        elif f[0] == "D":
            lines[int(f[1], 16)] = (int(f[2]), int(f[3]))
    return blocks


def report(counts, lines, table):
    names = {s[3]: s[0] for s in table}
    lo, hi = names["_text"], names["_end"]
    init = names["__init_begin"], names["__init_end"]     # freed after boot: pages like any other
    addrs = [s[0] for s in table]
    by_symbol, groups = {}, {"static data": [0, 0], "image text": [0, 0], "outside the image": [0, 0]}
    for line, (acc, miss) in lines.items():
        if not lo <= line < hi or init[0] <= line < init[1]:
            group = "outside the image"
        else:
            addr, size, kind, name = table[bisect.bisect_right(addrs, line) - 1]
            if kind in "tT":
                group = "image text"
            else:
                group = "static data"
                e = by_symbol.setdefault(name, {"address": addr, "size": size, "accesses": 0, "misses": 0})
                e["accesses"] += acc
                e["misses"] += miss
        groups[group][0] += acc
        groups[group][1] += miss
    # the static objects that miss most per byte, up to 8 KiB (whole lines)
    room, taken = DMEM, {"objects": 0, "bytes": 0, "accesses": 0, "misses": 0}
    for name, e in sorted(by_symbol.items(), key=lambda kv: -kv[1]["misses"] / max(kv[1]["size"], LINE)):
        need = -(-max(e["size"], LINE) // LINE) * LINE
        if e["misses"] and need <= room:
            room -= need
            taken["objects"] += 1
            taken["bytes"] += need
            taken["accesses"] += e["accesses"]
            taken["misses"] += e["misses"]
    top = sorted(by_symbol.items(), key=lambda kv: -kv[1]["misses"])[:15]
    return {"counts": counts,
            "kseg0_lines": {g: {"accesses": a, "misses": m} for g, (a, m) in groups.items()},
            "best_8k_of_static_data": taken,
            "top_static_symbols": [dict(name=n, **e) for n, e in top]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("directory", type=Path, help="new directory for this capture")
    ap.add_argument("--out", type=Path, default=os.getenv("OUT", KIT / "out"))
    ap.add_argument("--qemu", type=Path, default=os.getenv("QEMU", KIT / "qemu-src/build/qemu-system-mips"))
    ap.add_argument("--nm", default=os.getenv("CROSS_COMPILE", "mips-lexra-linux-musl-") + "nm")
    ap.add_argument("--kernel", type=Path, help="unstripped test ELF, default OUT/vmlinux-off")
    ap.add_argument("--command", default="ping 192.168.1.2")
    ap.add_argument("--ways", type=int, choices=(1, 2, 4), default=2)
    ap.add_argument("--window", help="LO:HI, KSEG0 addresses of a candidate D-MEM placement (at most 8 KiB)")
    args = ap.parse_args()
    kernel = (args.kernel or args.out / "vmlinux-off").resolve()
    plugin = (args.out / "dcache.so").resolve()
    table = symbols(kernel, args.nm)
    trigger = next(s[0] for s in table if s[3] == "version_proc_show")
    dest = args.directory.resolve()
    if "," in str(dest) or "," in str(plugin):
        ap.error("QEMU plugin paths cannot contain commas")
    dest.mkdir(parents=True)
    stats = dest / "counts"
    options = f"{plugin},out={stats},ways={args.ways},trigger={trigger:#x}"
    if args.window:
        lo, hi = (int(v, 0) for v in args.window.split(":"))
        options += f",win_lo={lo:#x},win_hi={hi:#x}"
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
    blocks = intervals(stats)
    if len(blocks) != 2:
        raise ValueError(f"expected two complete intervals, got {len(blocks)}")
    result = report(*blocks[1], table)
    result.update(ways=args.ways, command=args.command, window=args.window)
    (dest / "capture.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in ("ways", "counts", "kseg0_lines", "best_8k_of_static_data")}, indent=2))
    for e in result["top_static_symbols"]:
        print(f"  {e['misses']:8d} misses {e['accesses']:9d} accesses {e['size']:6d} bytes  {e['name']}")


if __name__ == "__main__":
    main()
