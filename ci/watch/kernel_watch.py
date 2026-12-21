#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Kernel watch: new kernel.org point releases of the lines in kernel/lines.tsv.

    kernel_watch.py check  --previous <issue body> --out-json <state.json>
    kernel_watch.py report --state <state.json> --deps-dir <dir> --vulns <vulns.git>
                           --out-md <report.md>

check (seconds, no build): reads kernel/lines.tsv and kernel.org releases.json.
For each line it records the version this tree pins, the latest point release
of its kernel.org series, and whether the series is end of life. "new" is set
when a latest version or an end of life appears that the previous report (the
hidden state at the end of the issue body) did not name: that is the event
that mails the maintainer. "refresh" is also set when the pinned versions
changed (a bump landed): the report is rewritten, silently. "behind" lists the
lines pinned below kernel.org. "bump" is set when the new release is one of the
long-term line (first row of lines.tsv): the workflow then starts the kernel
bump workflow.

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
    m = re.search(r"<!-- " + STATE_MARK + r" (\{.*?\}) -->", Path(path).read_text(), re.S)
    return json.loads(m.group(1)) if m else {}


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
        lines.append({**row, "latest": latest, "eol": eol, "behind": behind})
        if behind and seen.get(line) != latest:
            new.append(f"{line}: {latest} released (pinned {row['pinned']})")
        if eol and line not in seen_eol:
            new.append(f"{line}: the series is end of life or no longer listed by kernel.org")
    pinned = {l["line"]: l["pinned"] for l in lines}
    # The long-term line (first row) drives a release: a new release of it
    # starts the kernel bump workflow.
    bump = bool(lines) and lines[0]["behind"] and seen.get(lines[0]["line"]) != lines[0]["latest"]
    state = {"date": dt.datetime.now(dt.timezone.utc).date().isoformat(), "lines": lines,
             "behind": [l["line"] for l in lines if l["behind"]], "new": new,
             "notify": bool(new), "bump": bump, "refresh": bool(new) or prev.get("pinned") != pinned,
             "title": title(lines)}
    Path(args.out_json).write_text(json.dumps(state, indent=2) + "\n")
    print(state["title"])
    for n in new:
        print("  new:", n)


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
              "eol": [l["line"] for l in state["lines"] if l["eol"]]}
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
    c.add_argument("--out-json", required=True)
    r = sub.add_parser("report")
    r.add_argument("--state", required=True, help="check's JSON; updated with the CVE counts")
    r.add_argument("--deps-dir", required=True, type=Path)
    r.add_argument("--vulns", required=True, type=Path)
    r.add_argument("--out-md", required=True)
    args = ap.parse_args()
    (check if args.cmd == "check" else report)(args)


if __name__ == "__main__":
    sys.exit(main())
