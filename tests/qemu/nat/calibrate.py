#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Compare the cost model with a board, and fit it.

  calibrate.py [--fit] [--costs FILE] [--no-imem] VMLINUX DTB IPERF3 [BOARD.json]

VMLINUX, DTB and IPERF3 are those the board ran (a firmware's kernel, booted
here from a flash image with a small root file system around its iperf3), and
BOARD.json what the board gave: see board-lidl-6.18.68.json.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import sim
import wire as w

# name: iperf3 options, kernel trust switch, seconds of the spare-CPU loop
CASES = {
    'rx1': ({}, '', ''), 'rx8': (dict(streams=8), '', ''),
    'tx1': (dict(reverse=True), '', ''), 'tx8': (dict(reverse=True, streams=8), '', ''),
    'udp-rx': (dict(udp=True, rate=100e6), '', ''), 'udp-tx': (dict(udp=True, reverse=True), '', ''),
    'cpu-rx1': (dict(rate=60e6), '0', '1'), 'cpu-rx1-trust': (dict(rate=60e6), '1', '1'),
    'cpu-rx8': (dict(streams=8, rate=7.5e6), '0', '1'),
    'cpu-rx8-trust': (dict(streams=8, rate=7.5e6), '1', '1'),
    'idle': (None, '', '2'),
}
# insn, mem, dmiss and cop were measured on a board: --fit leaves them alone. A
# free cop once went to nine times its measured value to make up for another error.
FREE = {'imiss': ('imiss',), 'iseq': ('iseq',), 'dseq': ('dseq',)}


def flash(iperf3):
    """A 16 MiB flash image with the root file system in the rootfs partition."""
    root = sim.OUT / 'board-root'
    for d in ('dev', 'proc', 'sys', 'tmp', 'bin', 'sbin'):
        (root / d).mkdir(parents=True, exist_ok=True)
    base = Path(os.environ.get('BASE_OUT', sim.HERE.parent / 'out'))
    bb = next((base / 'src').glob('busybox-*/busybox'))
    for src, dst in ((bb, 'bin/busybox'), (sim.OUT / 'soak', 'bin/soak'), (iperf3, 'bin/iperf3'),
                     (sim.HERE / 'guest/init-board', 'sbin/init')):
        (root / dst).write_bytes(Path(src).read_bytes())
        (root / dst).chmod(0o755)
    for a in bb.with_name('busybox.links').read_text().split():
        p = root / 'bin' / Path(a).name
        if not p.is_symlink():
            p.symlink_to('busybox')
    sq = sim.OUT / 'board.sqfs'
    sq.unlink(missing_ok=True)
    subprocess.run(['mksquashfs', root, sq, '-noappend', '-all-root', '-comp', 'xz', '-b', '256k',
                    '-mkfs-time', '0', '-all-time', '0',        # the same image every time
                    '-p', '/dev/console c 600 0 0 5 1', '-p', '/dev/null c 666 0 0 1 3',
                    '-quiet', '-no-progress'], check=True, stdout=subprocess.DEVNULL)
    img = bytearray(b'\xff' * (16 << 20))
    data = sq.read_bytes()
    if len(data) > 2 << 20:
        sys.exit('calibrate: the root file system does not fit its partition')
    img[0x200000:0x200000 + len(data)] = data
    (sim.OUT / 'board-flash.bin').write_bytes(img)


def run(d, case, vmlinux, dtb, costs, imem):
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    opts, trust, soak = CASES[case]
    (d / 'flash.bin').write_bytes((sim.OUT / 'board-flash.bin').read_bytes())
    W = w.Wire(f'{d}/wire')
    host = w.Host(W, 4, '02000000aa01', '192.168.1.1')
    st = {}

    def end():
        W.stop = True

    def ready(_):
        if opts is None:
            W.at(W.now + 4 * w.SEC, end)
            return
        st['c'] = w.Iperf3(host, '192.168.1.88', dur=1.5, on_window=lambda b: m.mark(),
                           on_end=end, **opts)
        W.at(W.now + 20 * w.SEC, end)
    host.on_ping = ready
    m = sim.Machine(d, vmlinux, dtb, 'root=/dev/mtdblock2 rootfstype=squashfs' +
                    (f' trust={trust}' if trust else '') + (f' soak={soak}' if soak else ''),
                    0x10, costs=costs, imem=imem, machine=f',flash={d}/flash.bin')
    try:
        W.run()
    finally:
        m.stop()
        (d / 'flash.bin').unlink()
    if soak:
        return int(re.search(r'SOAK (\d+)', (d / 'console').read_text())[1])
    win, res = st['c'].win, st['c'].res
    if case == 'udp-rx':                # what the server read, not what the wire carried
        s = res['streams'][0]
        return s['bytes'] * 8 / s['end_time'] / 1e6
    return (win['got'] or win['sent']) * 8e3 / win['ns']


def job(a):
    try:
        return run(*a)
    except Exception as e:
        print(f'{a[1]}: {e!r}', file=sys.stderr)
        return None


def sweep(ex, tag, a, costs):
    r = dict(zip(CASES, ex.map(job, [(f'{sim.OUT}/runs/cal-{tag}/{c}', c, a.vmlinux, a.dtb, costs,
                                      not a.no_imem) for c in CASES])))
    for c in r:
        if c.startswith('cpu') and r[c] is not None and r['idle']:
            r[c] = 100 * (1 - r[c] / r['idle'])
    return r


def solve(J, r, lam):
    n = len(J[0])
    A = [[sum(j[a] * j[b] for j in J) + (lam if a == b else 0) for b in range(n)] +
         [-sum(j[a] * q for j, q in zip(J, r))] for a in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda k: abs(A[k][i]))
        A[i], A[p] = A[p], A[i]
        for k in range(n):
            if k != i:
                f = A[k][i] / A[i][i]
                A[k] = [x - f * y for x, y in zip(A[k], A[i])]
    return [A[i][n] / A[i][i] for i in range(n)]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('vmlinux')
    ap.add_argument('dtb')
    ap.add_argument('iperf3')
    ap.add_argument('board', nargs='?', default=str(sim.HERE / 'board-lidl-6.18.68.json'))
    ap.add_argument('--fit', action='store_true')
    ap.add_argument('--costs')
    ap.add_argument('--no-imem', action='store_true')
    ap.add_argument('-j', type=int, default=max((os.cpu_count() or 2) * 3 // 4, 1))
    a = ap.parse_args()
    board = json.loads(Path(a.board).read_text())
    want, fit = board['measured'], board['fit']
    costs = json.loads(Path(a.costs).read_text()) if a.costs else dict(sim.COSTS)
    flash(a.iperf3)

    def err(r):
        return [math.log(r[c] / want[c]) if r[c] else 1.0 for c in fit]

    with ProcessPoolExecutor(a.j) as ex:
        for it in range(4 if a.fit else 1):
            r = sweep(ex, str(it), a, costs)
            e = err(r)
            print(json.dumps(costs))
            for c in want:
                if r.get(c) is not None:
                    print('  %-14s %8.1f   board %8.1f   %+5.1f %%%s' % (
                        c, r[c], want[c], 100 * (r[c] / want[c] - 1), '' if c in fit else '   (not fitted)'))
            print('  rms error of the fitted cases: %.1f %%' %
                  (100 * math.sqrt(sum(x * x for x in e) / len(e))), flush=True)
            if not a.fit or it == 3:
                break
            J = [[0] * len(FREE) for _ in fit]
            for i, (name, keys) in enumerate(FREE.items()):
                c2 = dict(costs, **{k: costs[k] + 30000 for k in keys})
                for q, (x, y) in enumerate(zip(err(sweep(ex, f'{it}{name}', a, c2)), e)):
                    J[q][i] = (x - y) * 50 / 30
            for keys, x in zip(FREE.values(), solve(J, e, .02)):
                for k in keys:
                    costs[k] = max(0, int(costs[k] + 1000 * max(-80, min(80, 50 * x))))
    return 0 if all(v is not None for v in r.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
