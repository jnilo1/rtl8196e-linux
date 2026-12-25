#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Kernel watch: new kernel.org point releases of the lines in kernel/lines.tsv.

    kernel_watch.py check  --previous <issue body> [--last-bump <run.json>]
                           --out-json <state.json>
    kernel_watch.py save   --state <state.json> --previous <issue body> --out-md <body.md>
    kernel_watch.py report --state <state.json> --deps-dir <dir> --vulns <vulns.git>
                           --out-md <report.md>

check (seconds, no build): reads kernel/lines.tsv and kernel.org releases.json.
For each line it records the version this tree pins, the latest point release
of its kernel.org series, and whether the series is end of life. "new" is set
when a latest version or an end of life appears that the previous report (the
hidden state at the end of the issue body) did not name: that is the event
that mails the maintainer. "refresh" is also set when the pinned versions
changed (a bump landed): the report is rewritten, silently. "behind" lists the
lines pinned below kernel.org.

"bump" says what to do about the kernel bump workflow while the long-term line
(first row of lines.tsv) is behind. "start": start it. A release is announced
in releases.json before its tarball enters sha256sums.asc, and the bump
refuses a tarball it cannot verify, so the start waits for every line behind
to be listed; after WAIT_HOURS the long-term line goes without the others. A
bump whose prepare job (--last-bump) did not succeed is started again at the
next check, MAX_TRIES times in all. A bump that got past prepare is not: it
published, or left a pull request or an issue. "problem": the text of the
issue to open, once per release, when the tries are used up or the tarball is
still not listed after WAIT_HOURS. "state" is what the next check needs, kept
in the hidden state; save writes it there without redoing the report.

report: for every line behind, the release dates of the missing versions
(kernel.org tarball index), then the CVE records of the kernel CNA (vulns.git,
cve/published/*/*.json) whose fix entered the series after the pinned
version, crossed with the files the reference build of the pinned version
compiles (<deps-dir>/<line>.txt, from kernel_deps.py). The report is the body
of a single GitHub issue and ends with the state the next check compares to.
"""
import argparse
import datetime as dt
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NETWORK = ("net/", "drivers/net/", "include/net/", "include/linux/netdevice.h",
           "include/linux/skbuff.h", "include/uapi/linux/if_")
STATE_MARK = "kernel-watch-state"
STATE_RE = re.compile(r"<!-- " + STATE_MARK + r" (\{.*?\}) -->", re.S)
MIRROR = "https://cdn.kernel.org/pub/linux/kernel"
WAIT_HOURS = 24
MAX_TRIES = 3


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "kernel-watch"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()


def point(version):
    return int(version.rsplit(".", 1)[1])


def read_lines(path):
    rows = []
    for row in Path(path).read_text().splitlines():
        if row.startswith("#") or not row.strip():
            continue
        line, version, major = row.split("\t")[:3]
        rows.append({"line": line, "pinned": version, "major": major})
    return rows


def previous_state(path):
    if not path or not Path(path).is_file():
        return {}
    m = STATE_RE.search(Path(path).read_text())
    return json.loads(m.group(1)) if m else {}


def listed(version, major):
    """Whether kernel.org's sha256sums.asc names the tarball of this version."""
    sums = fetch(f"{MIRROR}/v{major}/sha256sums.asc")
    return bool(re.search(r"^[0-9a-f]{64}\s+linux-" + re.escape(version) + r"\.tar\.xz$", sums, re.M))


def decide_bump(lines, previous, last, now):
    """What to do about the kernel bump workflow: {"start", "problem", "state"}.

    lines: check's rows, "listed" set on those behind. previous: the "state"
    this returned at the last check, or None. last: the latest dispatched bump
    run ({"status", "prepare", "url"}), or None.
    """
    lead = lines[0] if lines else None
    if not lead or not lead["behind"]:
        return {"start": False, "problem": None, "state": None}
    version = lead["latest"]
    state = dict(previous or {})
    if state.get("version") != version:
        state = {"version": version, "since": now.isoformat(timespec="seconds"),
                 "tries": 0, "reported": False}
    overdue = now - dt.datetime.fromisoformat(state["since"]) >= dt.timedelta(hours=WAIT_HOURS)
    missing = [l["latest"] for l in lines if l["behind"] and not l["eol"] and not l["listed"]]
    last = last or {}
    start, problem = False, None
    if state["tries"] and (last.get("status") != "completed" or last.get("prepare") == "success"):
        pass    # still running, or past prepare
    elif state["tries"] >= MAX_TRIES:
        problem = (f"The kernel bump to {version} stopped before trying the patches, {MAX_TRIES} times. "
                   f"Last run: {last.get('url')}. The watch does not start it again for this release.")
    elif not lead["listed"]:
        if overdue:
            problem = (f"kernel.org announced {version} more than {WAIT_HOURS} hours ago, but its "
                       f"sha256sums.asc still does not name linux-{version}.tar.xz. The watch starts "
                       "the kernel bump once it does.")
    elif not missing or overdue:
        start = True
        state["tries"] += 1
    if problem and state["reported"]:
        problem = None
    state["reported"] = state["reported"] or bool(problem)
    return {"start": start, "problem": problem, "missing": missing, "state": state}


def check(args):
    releases = json.loads(fetch("https://www.kernel.org/releases.json"))["releases"]
    prev = previous_state(args.previous)
    seen = prev.get("latest", {})
    seen_eol = set(prev.get("eol", []))
    lines, new = [], []
    for row in read_lines(args.lines):
        line = row["line"]
        rel = next((r for r in releases if r["version"].startswith(line + ".")), None)
        latest = rel["version"] if rel else row["pinned"]
        eol = rel is None or bool(rel.get("iseol"))
        behind = max(point(latest) - point(row["pinned"]), 0)
        lines.append({**row, "latest": latest, "eol": eol, "behind": behind,
                      "listed": bool(behind) and listed(latest, row["major"])})
        if behind and seen.get(line) != latest:
            new.append(f"{line}: {latest} released (pinned {row['pinned']})")
        if eol and line not in seen_eol:
            new.append(f"{line}: the series is end of life or no longer listed by kernel.org")
    pinned = {l["line"]: l["pinned"] for l in lines}
    # The long-term line (first row) drives a release.
    last = json.loads(Path(args.last_bump).read_text() or "null") if args.last_bump else None
    bump = decide_bump(lines, prev.get("bump"), last, dt.datetime.now(dt.timezone.utc))
    state = {"date": dt.datetime.now(dt.timezone.utc).date().isoformat(), "lines": lines,
             "behind": [l["line"] for l in lines if l["behind"]], "new": new,
             "notify": bool(new), "bump": bump, "refresh": bool(new) or prev.get("pinned") != pinned,
             "title": title(lines)}
    Path(args.out_json).write_text(json.dumps(state, indent=2) + "\n")
    print(state["title"])
    for n in new:
        print("  new:", n)
    if bump["state"]:
        print("  bump:", "start" if bump["start"] else "no start", json.dumps(bump["state"]),
              *(["not in sha256sums.asc: " + ", ".join(bump["missing"])] if bump["missing"] else []))


def save(args):
    """The previous issue body, with only the bump state replaced."""
    state = json.loads(Path(args.state).read_text())
    text = Path(args.previous).read_text()
    hidden = {**previous_state(args.previous), "bump": state["bump"]["state"]}
    mark = f"<!-- {STATE_MARK} {json.dumps(hidden)} -->"
    text, n = STATE_RE.subn(lambda m: mark, text)
    if n != 1:
        sys.exit(f"kernel_watch.py: {n} hidden states in the issue body, expected 1")
    Path(args.out_md).write_text(text)


def title(lines):
    parts = [f"{l['line']} {l['pinned']}" + (f" → {l['latest']}" if l["behind"] else "")
             + (" (EOL)" if l["eol"] else "") for l in lines]
    status = "update available" if any(l["behind"] for l in lines) else "up to date"
    return f"Kernel watch: {status} — " + ", ".join(parts)


def release_dates(major, line):
    index = fetch(f"https://cdn.kernel.org/pub/linux/kernel/v{major}/")
    return {v: dt.datetime.strptime(d, "%d-%b-%Y").date() for v, d in re.findall(
        r"linux-(" + re.escape(line) + r"\.\d+)\.tar\.xz</a>\s+(\d{2}-\w{3}-\d{4})", index)}


def cves_fixed_between(vulns, line, low, high):
    """CVE records whose fix entered <line> in a release in (low, high]."""
    found = []
    for path in sorted(Path(vulns, "cve/published").glob("*/*.json")):
        try:
            cna = json.loads(path.read_text())["containers"]["cna"]
        except (ValueError, KeyError):
            continue
        fixed, files = None, set()
        for aff in cna.get("affected", []):
            files.update(aff.get("programFiles", []))
            for v in aff.get("versions", []):
                if (v.get("versionType") == "semver" and v.get("status") == "unaffected"
                        and v.get("lessThanOrEqual") == f"{line}.*"
                        and re.fullmatch(re.escape(line) + r"\.\d+", v.get("version", ""))):
                    fixed = v["version"]
        if fixed and low < point(fixed) <= high:
            found.append({"id": path.stem, "fixed": fixed, "files": sorted(files)})
    return found


def report(args):
    state = json.loads(Path(args.state).read_text())
    today = dt.date.fromisoformat(state["date"])
    # An empty or failed vulns.git checkout must not read as "no CVE".
    if state["behind"] and not next(Path(args.vulns, "cve/published").glob("*/*.json"), None):
        sys.exit(f"kernel_watch.py: no CVE record under {args.vulns}/cve/published")
    md = [f"Kernel watch, {state['date']}: the point releases of `kernel/lines.tsv` against "
          "kernel.org. A new release of the long-term line (first row) starts the kernel bump "
          "workflow.", "",
          "| Line | Pinned | kernel.org | Missing since |", "|---|---|---|---|"]
    sections = []
    for l in state["lines"]:
        line, pinned, latest = l["line"], l["pinned"], l["latest"]
        since = "—"
        if l["behind"]:
            first = f"{line}.{point(pinned) + 1}"
            day = release_dates(l["major"], line).get(first)
            since = f"{first}, {day} ({(today - day).days} days)" if day else first
        md.append(f"| {line} | {pinned} | {latest}{' (end of life)' if l['eol'] else ''} | {since} |")
        if not l["behind"]:
            continue
        deps_file = Path(args.deps_dir, f"{line}.txt")
        if not deps_file.is_file():
            sections += [f"### {line}", "", f"No compiled-file list for {pinned}: CVEs not crossed.", ""]
            continue
        deps = {p for p in deps_file.read_text().splitlines() if p and not p.startswith("#")}
        cves = cves_fixed_between(args.vulns, line, point(pinned), point(latest))
        ours = []
        for c in cves:
            hit = sorted(set(c["files"]) & deps)
            if hit:
                ours.append({**c, "hit": hit, "network": any(f.startswith(NETWORK) for f in hit)})
        unknown = sum(1 for c in cves if not c["files"])
        net = sum(1 for c in ours if c["network"])
        l["cves"], l["network"] = len(ours), net
        first = f"{line}.{point(pinned) + 1}"
        span = latest if first == latest else f"{first}…{latest}"
        sections += [f"### {line}: {pinned} → {latest}", "",
                     f"{len(cves)} CVEs fixed in {span}; "
                     f"{len(ours)} touch a file the reference build of {pinned} compiles "
                     f"({net} in the network stack)"
                     + (f"; {unknown} name no file" if unknown else "") + ".", ""]
        if ours:
            sections += ["| CVE | Fixed in | Compiled files touched | |", "|---|---|---|---|"]
            for c in sorted(ours, key=lambda c: (not c["network"], point(c["fixed"]), c["id"])):
                files = ", ".join(f"`{f}`" for f in c["hit"][:4]) + (" …" if len(c["hit"]) > 4 else "")
                sections.append(f"| [{c['id']}](https://www.cve.org/CVERecord?id={c['id']}) | "
                                f"{c['fixed']} | {files} | {'network' if c['network'] else ''} |")
            sections.append("")
    hidden = {"latest": {l["line"]: l["latest"] for l in state["lines"]},
              "pinned": {l["line"]: l["pinned"] for l in state["lines"]},
              "eol": [l["line"] for l in state["lines"] if l["eol"]],
              "bump": state["bump"]["state"]}
    md += [""] + sections + [
        "Compiled files: the reference configuration (`kernel/configs/reference-<line>.config`, "
        "board lidl) built at the pinned version, listed by `ci/watch/kernel_deps.py`. "
        "CVE records: kernel.org vulns.git.", "",
        f"<!-- {STATE_MARK} {json.dumps(hidden)} -->", ""]
    Path(args.out_md).write_text("\n".join(md))
    Path(args.state).write_text(json.dumps(state, indent=2) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--lines", default=ROOT / "kernel/lines.tsv", type=Path)
    c.add_argument("--previous", help="previous issue body (its hidden state)")
    c.add_argument("--last-bump", help="latest dispatched bump run: JSON with status, prepare, url")
    c.add_argument("--out-json", required=True)
    s = sub.add_parser("save")
    s.add_argument("--state", required=True, help="check's JSON")
    s.add_argument("--previous", required=True, help="previous issue body")
    s.add_argument("--out-md", required=True)
    r = sub.add_parser("report")
    r.add_argument("--state", required=True, help="check's JSON; updated with the CVE counts")
    r.add_argument("--deps-dir", required=True, type=Path)
    r.add_argument("--vulns", required=True, type=Path)
    r.add_argument("--out-md", required=True)
    args = ap.parse_args()
    {"check": check, "save": save, "report": report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
