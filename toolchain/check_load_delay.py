#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""check_load_delay.py [--objdump OBJDUMP] FILE...

Report every load whose result is used by the next instruction. The RLX4181 has
a load delay slot: that instruction reads the previous value of the register
(TOOLCHAIN_UPDATE.md, "Lexra constraints"). QEMU does not model it, so only a
look at the code, or a board, shows the defect.

FILE is a big-endian MIPS executable, object or static library; stripped files
are fine. The check follows the order of the instructions in the file, and also
reports a load placed in a branch delay slot, whose next instruction is
elsewhere. ll is not counted as a load: it has no delay on this core.

A kernel is not clean: it carries code for other CPUs (hardware page table
walker, virtual coherency exceptions), which this core never runs. Compare the
reports of two builds instead.

Exit status: 0 no defect, 1 at least one, 2 a file could not be read.
OBJDUMP defaults to mips-lexra-linux-musl-objdump.
"""
import argparse
import re
import subprocess
import sys

INSN = re.compile(r'^\s*[0-9a-f]+:\t([0-9a-f]{8}) \t')
# lb lh lwl lw lbu lhu lwr
LOADS = {0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26}
# beq bne, sb sh swl sw swr, sc
READ_RS_RT = {0x04, 0x05, 0x28, 0x29, 0x2a, 0x2b, 0x2e, 0x38}


def fields(word):
    return word >> 26, word >> 21 & 31, word >> 16 & 31, word & 63


def sources(word):
    """General registers an instruction reads."""
    op, rs, rt, funct = fields(word)
    if op == 0:                         # SPECIAL
        return {rt} if funct in (0, 2, 3) else {rs, rt}
    if op == 0x1c:                      # SPECIAL2 (mad, msub)
        return {rs, rt}
    if op in (0x02, 0x03, 0x0f):        # j, jal, lui
        return set()
    if op in (0x10, 0x11, 0x12, 0x13):  # coprocessors: mtcX, ctcX
        return {rt} if rs in (4, 6) else set()
    if op in READ_RS_RT:
        return {rs, rt}
    return {rs}                         # lwl and lwr merge into rt: no hazard


def is_branch(word):
    op, rs, _, funct = fields(word)
    return (0x01 <= op <= 0x07 or 0x14 <= op <= 0x17
            or (op == 0 and funct in (8, 9))
            or (op in (0x10, 0x11, 0x12) and rs == 8))


def check(objdump, path):
    """Print the defects of one file; return their number and that of the
    instructions read."""
    proc = subprocess.Popen([objdump, '-d', '-z', path], text=True,
                            stdout=subprocess.PIPE)
    defects = count = 0
    where = ''
    prev = prev_line = None             # last instruction of this run of code
    for line in proc.stdout:
        m = INSN.match(line)
        if not m:
            if line.endswith(('>:\n', 'format elf32-tradbigmips\n')):
                where = line.strip()
            if not line.startswith('\t\t\t'):   # a relocation line is not a break
                prev = None
            continue
        word = int(m[1], 16)
        count += 1
        if prev is not None:
            op, _, rt, _ = fields(prev)
            if op in LOADS and rt and rt in sources(word):
                defects += 1
                print(f'{path}: {where}\n{prev_line}{line}', end='')
            op, _, rt, _ = fields(word)
            if op in LOADS and rt and is_branch(prev):
                defects += 1
                print(f'{path}: {where} load in a branch delay slot\n'
                      f'{prev_line}{line}', end='')
        prev, prev_line = word, line
    if proc.wait() or not count:
        print(f'{path}: no MIPS code read', file=sys.stderr)
        sys.exit(2)
    return defects, count


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[1],
                                 usage=__doc__.split('\n')[0])
    ap.add_argument('--objdump', default='mips-lexra-linux-musl-objdump')
    ap.add_argument('files', nargs='+', metavar='FILE')
    args = ap.parse_args()
    total = 0
    for path in args.files:
        defects, count = check(args.objdump, path)
        print(f'{path}: {count} instructions, {defects} load delay defects')
        total += defects
    return 1 if total else 0


if __name__ == '__main__':
    sys.exit(main())
