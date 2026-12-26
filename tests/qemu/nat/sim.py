# SPDX-License-Identifier: GPL-2.0-only
"""Run the rtl8196e machine on the clock of the cost model."""
import json
import mmap
import os
import re
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get('OUT', HERE / 'out'))
QEMU = os.environ.get('QEMU', str(OUT / 'qemu-src/build/qemu-system-mips'))
COSTS = json.loads((HERE / 'costs.json').read_text())       # picoseconds


def nudged(costs, i):
    """The costs of pass i. A device register 1 ns dearer changes no speed by itself,
    but shifts every event after it: the guest gets its memory in another order, as
    from one boot of a board to the next."""
    c = dict(costs or COSTS)
    c['io'] += 1000 * i
    return c


def imem_window(vmlinux):
    sym = {}
    for line in subprocess.run(['nm', vmlinux], capture_output=True, text=True,
                               check=True).stdout.splitlines():
        p = line.split()
        if len(p) == 3 and p[2] in ('__iram', '__iram_window_end'):
            sym[p[2]] = p[0]
    return f"{sym['__iram']}-{sym['__iram_window_end']}"


class Machine:
    """One QEMU on a wire. mark() closes a counting interval of the plugin."""

    def __init__(self, wire, d, vmlinux, dtb, append, wire_ports, lanport=4, costs=None,
                 imem=True, extra=(), machine=''):
        self.d = Path(d)
        self.costs = costs or COSTS
        (self.d / 'ctl').write_bytes(bytes(12))
        with open(self.d / 'ctl', 'r+b') as f:      # see cost.c
            self.ctl = memoryview(mmap.mmap(f.fileno(), 12)).cast('I')
        wire.on_dma = self.dma
        plugin = f'{OUT}/cost.so,' + ','.join(f'{k}={v}' for k, v in self.costs.items())
        if imem:
            plugin += f',imem={imem_window(vmlinux)}'
        self.proc = subprocess.Popen(
            [QEMU, '-M', f'rtl8196e,lanport={lanport}{machine}', '-m', '32',
             '-icount', 'shift=0,sleep=off', '-display', 'none', '-monitor', 'none',
             '-serial', f'file:{self.d}/console', '-kernel', str(vmlinux), '-dtb', str(dtb),
             '-append', f'console=ttyS0,38400 loglevel=4 {append}', '-nic', 'none',
             '-global', f'rtl8196e-nic.wire={self.d}/wire',
             '-global', f'rtl8196e-nic.wire-ports={wire_ports}',
             '-plugin', f'{plugin},ctl={self.d}/ctl,out={self.d}/cost.out', *extra],
            stdin=subprocess.DEVNULL, stderr=open(self.d / 'qemu.err', 'w'))

    def mark(self):
        self.ctl[0] += 1

    def dma(self, received, sent):
        self.ctl[1] = self.ctl[1] + received & 0xffffffff
        self.ctl[2] = self.ctl[2] + sent & 0xffffffff

    def stop(self):
        self.proc.terminate()
        self.proc.wait()

    def interval(self, i):
        iv = [dict((a, int(b)) for a, b in re.findall(r'(\w+) (\d+)', line[9:]))
              for line in open(self.d / 'cost.out') if line.startswith('interval ')]
        return iv[i] if len(iv) > i else None
