#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check dcache.so against pattern.S, whose miss counts are known.

Runs dcache-pattern.elf under the plugin with 1, 2 and 4 ways and compares
intervals 0 to 6 with the counts worked out in pattern.S. Needs what
dcache/build.sh writes to OUT and a QEMU with tests/qemu/qemu/*.patch.

  test_dcache.py [--qemu PATH] [--out DIR]

Exit code 0 when every count matches, 1 otherwise.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

KIT = Path(__file__).resolve().parents[1]
WIN = (0x80300000, 0x80302000)
TIMEOUT = 20
FIELDS = ("k_load", "k_store", "k_miss", "u_load", "u_store", "u_miss",
          "w_load", "w_store", "uncached", "inval_line", "inval_all")


def expected(ways):
    """Counts per interval; a field not named is 0."""
    def turns(lines):   # `lines` lines of one set, read in turn 10 times
        return {"k_load": 10 * lines, "k_miss": lines if lines <= ways else 10 * lines}
    return [{}, turns(2), turns(3), turns(5),
            {"k_load": 3, "k_store": 1, "k_miss": 3, "inval_line": 1, "inval_all": 1},
            {"uncached": 4},
            {"k_load": 1, "k_miss": 1, "w_load": 3, "w_store": 2}]


def run(qemu, out, ways, work):
    nm = os.getenv("CROSS_COMPILE", "mips-lexra-linux-musl-") + "nm"
    elf = out / "dcache-pattern.elf"
    mark = next(int(f[0], 16) for f in map(str.split, subprocess.check_output([nm, str(elf)], text=True).splitlines())
                if f[-1] == "mark")
    counts = work / f"counts-{ways}"
    plugin = (f"{out / 'dcache.so'},out={counts},ways={ways},trigger={mark:#x},"
              f"win_lo={WIN[0]:#x},win_hi={WIN[1]:#x}")
    proc = subprocess.Popen([str(qemu), "-M", "rtl8196e", "-m", "32", "-display", "none", "-monitor", "none",
                             "-serial", "stdio", "-kernel", str(elf), "-plugin", plugin],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    console, end = b"", time.monotonic() + TIMEOUT
    try:
        os.set_blocking(proc.stdout.fileno(), False)
        while time.monotonic() < end and proc.poll() is None and b"pattern: done" not in console:
            time.sleep(0.1)
            console += proc.stdout.read() or b""
    finally:
        proc.kill()
        proc.wait()
    if b"pattern: done" not in console:
        raise RuntimeError(f"ways={ways}: the program did not finish: {console.decode(errors='replace').strip()!r}")
    got = []
    for line in counts.read_text().splitlines():
        m = re.match(r"interval (\d+) (.*)", line)
        if m:
            f = m.group(2).split()
            got.append(dict(zip(f[0::2], map(int, f[1::2]))))
    return got


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--qemu", default=os.environ.get("QEMU", KIT / "qemu-src/build/qemu-system-mips"), type=Path)
    ap.add_argument("--out", default=os.environ.get("OUT", KIT / "out"), type=Path)
    args = ap.parse_args()
    out = args.out.resolve()
    failed = 0
    with tempfile.TemporaryDirectory(prefix="rtl8196e-dcache-") as work:
        for ways in (1, 2, 4):
            got = run(args.qemu, out, ways, Path(work))
            want = expected(ways)
            for n, w in enumerate(want):
                full = {f: w.get(f, 0) for f in FIELDS}
                ok = n < len(got) and got[n] == full
                failed += not ok
                print(f"  {'ok  ' if ok else 'FAIL'} ways={ways} interval {n}"
                      + ("" if ok else f": got {got[n] if n < len(got) else None}, want {full}"))
    print("FAILED" if failed else "all passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
