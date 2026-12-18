#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Small, deterministic tests independent of the kernel and QEMU."""
import gzip
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from replay import KIT, ranges

EXE = Path(os.getenv("OUT", KIT / "out")) / "icache-replay"
PC = 0x80000000


class ReplayTest(unittest.TestCase):
    def run_trace(self, boot, work, moves=""):
        with tempfile.TemporaryDirectory() as d:
            paths = [Path(d) / name for name in ("boot", "work")]
            for path, runs in zip(paths, (boot, work)):
                with gzip.open(path, "wb") as stream:
                    stream.write(b"RLX1")
                    for pc, n, token in runs:
                        stream.write(struct.pack("<II", pc | (n - 1), token))
            result = subprocess.run([EXE, *paths], input=moves, text=True,
                                    capture_output=True, check=True)
            return [tuple(map(int, row.split())) for row in result.stdout.splitlines()]

    def test_warm_lru_with_user_eviction(self):
        a, b = (PC, 1, 512), (PC + 8192, 1, 1024)
        user = (0x4000, 1, 1536)
        _, _, ref, alt = self.run_trace([a, b, a], [user, a, b], f"{PC} 4")
        self.assertEqual(ref, (2, 1, 2, 1, 1, 1, 0))
        self.assertEqual(alt, (1, 0, 1, 1, 1, 1, 1))

    def test_partial_line(self):
        _, _, ref, alt = self.run_trace([], [(PC, 4, 512)], f"{PC + 4} 8")
        self.assertEqual(ref, (1, 1, 4, 0, 0, 0, 0))
        self.assertEqual(alt, (2, 1, 2, 0, 0, 0, 2))

    def test_invalid_run(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_trace([], [(PC + 12, 2, 512)])

    def test_linked_placement(self):
        base = PC + 0x4000
        common = [(base, "__iram"), (PC + 16, "_etext")]
        ref = common + [(base, "__iram_tail"), (PC, "foo")]
        candidate = common + [(base + 4, "__iram_tail"), (base, "foo"),
                              (PC, "__imem_hole_0000")]
        entry = dict(root="__imem_hole_0000", size=4, alignment=4, order=0)
        report = dict(schema=1, sections=1, occupation=4, entries=[entry])
        self.assertEqual(ranges(ref, candidate, report), [(PC, 4)])
        with self.assertRaises(ValueError):
            ranges(ref + [(PC + 8, "changed")], candidate, report)


if __name__ == "__main__":
    unittest.main()
