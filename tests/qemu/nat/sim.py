# SPDX-License-Identifier: GPL-2.0-only
"""Run the rtl8196e machine on the clock of the cost model."""
import json
import os
import re
import struct
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get('OUT', HERE / 'out'))
QEMU = os.environ.get('QEMU', str(OUT / 'qemu-src/build/qemu-system-mips'))
COSTS = json.loads((HERE / 'costs.json').read_text())       # picoseconds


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

    def __init__(self, d, vmlinux, dtb, append, wire_ports, lanport=4, costs=None,
                 imem=True, extra=(), machine=''):
        self.d = Path(d)
        self.costs = costs or COSTS
        self.n = 0
        self.ctl = open(self.d / 'ctl', 'w+b')
        self.ctl.write(bytes(4))
        self.ctl.flush()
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
        self.n += 1
        self.ctl.seek(0)
        self.ctl.write(struct.pack('=I', self.n))
        self.ctl.flush()

    def stop(self):
        self.proc.terminate()
        self.proc.wait()

    def interval(self, i):
        iv = [dict((a, int(b)) for a, b in re.findall(r'(\w+) (\d+)', line[9:]))
              for line in open(self.d / 'cost.out') if line.startswith('interval ')]
        return iv[i] if len(iv) > i else None

    def busy_ns(self, c):
        """What the counters of an interval cost."""
        k = self.costs
        return (c['insn'] * k['insn'] + c['mem'] * k['mem'] +
                (c['imiss'] - c['iseq']) * k['imiss'] + c['iseq'] * k['iseq'] +
                (c['dload'] - c['dseq']) * k['dmiss'] + c['dseq'] * k['dseq'] +
                c['dstore'] * k['store'] + c['wback'] * k['wback'] +
                (c['uload'] + c['ustore']) * k['unc'] + c['cop'] * k['cop']) / 1000
