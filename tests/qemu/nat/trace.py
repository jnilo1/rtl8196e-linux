#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Record the instruction fetches of routed traffic, to select an I-MEM policy.

  trace.py --vmlinux REF --nm NM --icache DIR --out DIR CASE:GRO/OFFLOAD:GROUP...

REF is an empty-window kernel (IMEM_EMPTY=1, VMLINUX_LINK_MAP=1), --icache the
directory of icache.so and icache-replay (tests/qemu/icache/build.sh, built
against this bench's QEMU). Each capture is a directory of the format
tests/qemu/icache/replay.py reads, plus what the gateway's search_replay.py
wants: its "direction" is only the name of a group of captures, TX (weight 1)
or RX (the weight given to the search).
"""
import argparse
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import nat
import sim

sys.path.insert(0, str(sim.HERE.parent / 'icache'))
from capture import symbols   # noqa: E402


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def counters(path):
    """The two intervals of the trace: boot, then traffic."""
    rows = [x.split() for x in path.read_text().splitlines() if x.startswith('interval ')][:2]
    iv = [dict(zip(x[2::2], map(int, x[3::2]))) for x in rows]
    if len(iv) != 2 or any(x['colour_mismatch'] for x in iv):
        raise RuntimeError(f'{path}: not two complete intervals')
    return iv


def record(a, spec):
    case, conf, group = spec.split(':')
    d = Path(a.out).resolve() / f'{case}-{conf.replace("/", "-")}'
    d.mkdir(parents=True)
    sym = symbols(a.vmlinux, a.nm)
    if sym['__iram'] != sym['__iram_tail']:
        sys.exit('trace: the window of the reference is not empty')
    trig = [int(x.split()[0], 16) for x in
            nat_symbols(a.nm, a.vmlinux) if x.split()[-1] == 'icmp_echo']
    plugin = (f'{a.icache}/icache.so,out={d}/counts,trigger={trig[0]:#x},'
              f'imem_lo={sym["__iram"]:#x},imem_hi={sym["__iram_tail"]:#x},trace={d}/fetch')
    r = nat.run(d, case, conf, a.vmlinux, imem=False, plugin=('-plugin', plugin), boot=a.boot)
    if not (d / 'fetch.1.gz').exists():
        raise RuntimeError(f'{spec}: a ping was lost, no complete interval')
    size = int(case[3:].split('-')[0]) if case.startswith('udp') else 1
    (d / 'capture.json').write_text(json.dumps(dict(
        kernel_sha256=sha(a.vmlinux), flash_sha256=sha(a.boot[1] if a.boot else sim.OUT / 'nat.cpio'),
        qemu_sha256=sha(sim.QEMU), plugin_sha256=sha(f'{a.icache}/icache.so'),
        symbols=sym, intervals=counters(d / 'counts'), direction=group,
        receiver_bytes=r['win']['rx'] * size if 'rx' in r['win'] else r['win']['got'],
        seconds=1, shift=0, case=case, conf=conf), indent=2) + '\n')
    return f'{spec}: {r["mbps"]:.1f} Mbit/s with an empty window'


def nat_symbols(nm, vmlinux):
    return subprocess.check_output([nm, str(vmlinux)], text=True).splitlines()


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    for x in ('vmlinux', 'nm', 'icache', 'out'):
        ap.add_argument('--' + x, required=True)
    ap.add_argument('--dtb', help='as for nat.py')
    ap.add_argument('--rootfs', help='as for nat.py')
    ap.add_argument('spec', nargs='+')
    a = ap.parse_args()
    a.boot = (a.dtb, *nat.flash(a.dtb, a.rootfs)) if a.dtb else None
    with ProcessPoolExecutor(8) as ex:
        for r in ex.map(record, [a] * len(a.spec), a.spec):
            print(r)


if __name__ == '__main__':
    main()
