#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline tests of when kernel_watch.py starts the kernel bump."""
import argparse
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import kernel_watch as kw

T0 = dt.datetime(2026, 12, 23, 10, 23, tzinfo=dt.timezone.utc)
FAILED = {"status": "completed", "prepare": "failure", "url": "URL"}
PASSED = {"status": "completed", "prepare": "success", "url": "URL"}
RUNNING = {"status": "in_progress", "prepare": "", "url": "URL"}


def rows(lead=True, other=True, behind=1, latest="6.18.71"):
    return [{"line": "6.18", "latest": latest, "behind": behind, "eol": False, "listed": lead},
            {"line": "7.3", "latest": "7.3.11", "behind": 1, "eol": False, "listed": other}]


class Decide(unittest.TestCase):
    def step(self, lines, state=None, last=None, hours=0):
        return kw.decide_bump(lines, state, last, T0 + dt.timedelta(hours=hours))

    def test_listed_starts_once(self):
        d = self.step(rows(), last=FAILED)      # a failure from an older release
        self.assertTrue(d["start"])
        for last in (RUNNING, PASSED):
            self.assertFalse(self.step(rows(), d["state"], last, 30)["start"])

    def test_waits_for_the_tarball(self):
        d = self.step(rows(lead=False))
        self.assertFalse(d["start"])
        self.assertEqual(d["state"]["tries"], 0)
        self.assertTrue(self.step(rows(), d["state"], None, 1)["start"])

    def test_tarball_overdue_reports_once_and_still_starts(self):
        d = self.step(rows(lead=False))
        d = self.step(rows(lead=False), d["state"], None, 25)
        self.assertIn("sha256sums.asc", d["problem"])
        d = self.step(rows(lead=False), d["state"], None, 26)
        self.assertIsNone(d["problem"])
        self.assertTrue(self.step(rows(), d["state"], None, 27)["start"])

    def test_other_line_waits_a_day_at_most(self):
        d = self.step(rows(other=False))
        self.assertFalse(d["start"])
        d = self.step(rows(other=False), d["state"], None, 25)
        self.assertTrue(d["start"])
        self.assertIsNone(d["problem"])

    def test_retries_are_bounded_then_reported_once(self):
        state, starts, problems = None, 0, 0
        for hour in range(8):
            d = self.step(rows(), state, FAILED, hour)
            state = d["state"]
            starts += d["start"]
            problems += d["problem"] is not None
        self.assertEqual((starts, problems), (kw.MAX_TRIES, 1))
        self.assertTrue(self.step(rows(latest="6.18.72"), state, FAILED, 9)["start"])

    def test_up_to_date(self):
        d = self.step(rows(behind=0), {"version": "6.18.71"})
        self.assertEqual((d["start"], d["problem"], d["state"]), (False, None, None))


class Files(unittest.TestCase):
    def test_check_then_save(self):
        """A release already in the report, but never bumped, is started; the state survives."""
        sums = {"6.x": "a" * 64 + "  linux-6.18.71.tar.xz\n", "7.x": "b" * 64 + "  linux-7.3.11.tar.xz\n"}

        def fetch(url):
            if url.endswith("releases.json"):
                return json.dumps({"releases": [{"version": "6.18.71"}, {"version": "7.3.11"}]})
            return sums[url.split("/v")[1].split("/")[0]]

        hidden = {"latest": {"6.18": "6.18.71", "7.3": "7.3.11"},
                  "pinned": {"6.18": "6.18.70", "7.3": "7.3.10"}, "eol": []}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(kw, "fetch", fetch):
            t = Path(tmp)
            (t / "lines").write_text("6.18\t6.18.70\t6.x\n7.3\t7.3.10\t7.x\n")
            (t / "body").write_text(f"text\n<!-- {kw.STATE_MARK} {json.dumps(hidden)} -->\n")
            args = argparse.Namespace(lines=t / "lines", previous=t / "body", last_bump=None,
                                      out_json=t / "state", state=t / "state", out_md=t / "out")
            kw.check(args)
            state = json.loads((t / "state").read_text())
            self.assertTrue(state["bump"]["start"])
            self.assertFalse(state["refresh"] or state["notify"])
            kw.save(args)
            self.assertTrue((t / "out").read_text().startswith("text\n"))
            saved = kw.previous_state(t / "out")
            self.assertEqual(saved.pop("bump")["tries"], 1)
            self.assertEqual(saved, hidden)


if __name__ == "__main__":
    unittest.main()
