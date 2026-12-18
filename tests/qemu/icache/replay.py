#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Compare an unpadded candidate with a recorded empty-window run."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess

KIT = Path(__file__).resolve().parents[1]
FIELDS = "k_fetch k_miss k_insn u_fetch u_miss u_insn i_insn".split()


def read_symbols(nm, kernel):
    output = subprocess.check_output([nm, "-n", str(kernel)], text=True)
    return [(int(a, 16), name) for line in output.splitlines()
            if len(line.split()) == 3 for a, kind, name in [line.split()]
            if kind in "tTwW" or name in ("__iram", "__iram_tail")]


def ranges(reference, candidate, report):
    symbols = {name: addr for addr, name in candidate}
    ref = {name: addr for addr, name in reference}
    cursor = symbols["__iram"]
    if ref["__iram"] != ref["__iram_tail"] or ref["__iram"] != cursor:
        raise ValueError("expected an empty reference and matching I-MEM bases")
    moved = {}
    sections = []
    if report["schema"] != 1 or len(report["entries"]) != report["sections"]:
        raise ValueError("invalid policy report")
    for number, item in enumerate(report["entries"]):
        start = symbols[item["root"]]
        size, align = item["size"], item["alignment"]
        if (item["order"] != number or align <= 0 or align & (align - 1)
                or size <= 0 or (start | size) & 3
                or not 0x80000000 <= start < start + size <= ref["_etext"]):
            raise ValueError(f"invalid input section {item}")
        cursor = (cursor + align - 1) & -align
        if cursor + size > symbols["__iram"] + 15872:
            raise ValueError("policy exceeds the I-MEM budget")
        for offset in range(0, size, 4):
            if start + offset in moved:
                raise ValueError("overlapping holes")
            moved[start + offset] = cursor + offset
        sections.append((start, size))
        cursor += size
    if cursor != symbols["__iram_tail"] or cursor - symbols["__iram"] != report["occupation"]:
        raise ValueError("I-MEM bounds disagree with the policy report")

    def code(rows):
        return [(a, n) for a, n in rows if n not in ("__iram", "__iram_tail")
                and not n.startswith("__imem_hole_")]

    projected = Counter((moved.get(a, a), n) for a, n in code(reference))
    if projected != Counter(code(candidate)):
        raise ValueError("text symbols differ beyond the selected moves. Check config and padding")
    return sections


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, default=os.getenv("OUT", KIT / "out"))
    parser.add_argument("--kernel", type=Path, help="empty reference ELF, default OUT/vmlinux-off")
    parser.add_argument("--candidate", type=Path, help="build tree with vmlinux and .imem-policy-report.json")
    parser.add_argument("--nm", default=os.getenv("CROSS_COMPILE", "mips-lexra-linux-musl-") + "nm")
    args = parser.parse_args()
    meta = json.loads((args.directory / "capture.json").read_text())
    kernel = args.kernel or args.out / "vmlinux-off"
    if hashlib.sha256(kernel.read_bytes()).hexdigest() != meta["kernel_sha256"]:
        parser.error("capture and reference ELF do not match")
    sections = []
    if args.candidate:
        sections = ranges(read_symbols(args.nm, kernel),
                          read_symbols(args.nm, args.candidate / "vmlinux"),
                          json.loads((args.candidate / ".imem-policy-report.json").read_text()))
    cmd = [args.out / "icache-replay", args.directory / "fetch.0.gz", args.directory / "fetch.1.gz"]
    raw = subprocess.check_output(cmd, text=True, input="".join(f"{a} {n}\n" for a, n in sections))
    rows = [dict(zip(FIELDS, map(int, line.split()))) for line in raw.splitlines()]
    if len(rows) != 4 or len(meta["intervals"]) != 2:
        parser.error("incomplete replay")
    for i, observed in enumerate(meta["intervals"]):
        base, test = rows[2*i:2*i+2]
        if observed["colour_mismatch"] or any(base[k] != observed[k] for k in FIELDS):
            parser.error(f"reference replay mismatch at interval {i}")
        if test["k_insn"] + test["i_insn"] != base["k_insn"] or test["u_insn"] != base["u_insn"]:
            parser.error(f"instruction totals changed at interval {i}")
    print(json.dumps({"reference": rows[2], "candidate": rows[3],
                      "misses_saved": rows[2]["k_miss"] - rows[3]["k_miss"]}, indent=2))


if __name__ == "__main__":
    main()
