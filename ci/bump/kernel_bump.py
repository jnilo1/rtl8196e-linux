#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Move the kernel lines of kernel/lines.tsv to their latest kernel.org point release.

    kernel_bump.py plan    --out-json <f>             which lines are behind kernel.org
    kernel_bump.py refresh --line L --version V [--write] --out-json <f>
                                                      try the patch set on V; with --write,
                                                      move the line and rewrite the patches
                                                      that only applied with an offset or fuzz
    kernel_bump.py fetch   --version V                download and verify a tarball into kernel/
    kernel_bump.py changelog --version X.Y.Z --previous vA.B.C --body-file <f>
                                                      add a release section to CHANGELOG.md
    kernel_bump.py notes   --version X.Y.Z            print that section (release notes),
                                                      one line per paragraph

refresh applies the patches of the line, in the order build_kernel.sh uses,
to the pristine tree of the new version (tarball checked against kernel.org's
sha256sums.asc) and classifies each one:

  clean   applies with no offset and no fuzz
  offset  applies only with an offset: its context moved
  fuzz    applies only with fuzz (up to 3 lines): its context changed
  reject  does not apply

Every patch here changes exactly one existing file and no two patches change
the same file, so a patch that applied with an offset or fuzz is rewritten as
the diff between the pristine file and the patched one (`diff -u`, labels
a/<path> and b/<path>, no timestamps, as the patches are written). The
rewritten set is then applied again from a fresh tree: it must apply with no
offset and no fuzz and give the same files byte for byte. The class of the
line is the worst class of its patches.

The first row of lines.tsv is the long-term line: a release follows it (see
.github/workflows/kernel-bump.yml).
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KERNEL = ROOT / "kernel"
LINES = KERNEL / "lines.tsv"
CHANGELOG = ROOT / "CHANGELOG.md"
MIRROR = os.environ.get("KERNEL_MIRROR", "https://cdn.kernel.org/pub/linux/kernel").rstrip("/")
REPO_URL = "https://github.com/jnilo1/rtl8196e-linux"
ORDER = ["clean", "offset", "fuzz", "reject"]


def fetch_url(url):
    req = urllib.request.Request(url, headers={"User-Agent": "kernel-bump"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def read_lines():
    rows = []
    for row in LINES.read_text().splitlines():
        if row.startswith("#") or not row.strip():
            continue
        line, version, major = row.split("\t")[:3]
        rows.append({"line": line, "version": version, "major": major})
    return rows


def set_line_version(line, version):
    out, done = [], False
    for row in LINES.read_text().splitlines(keepends=True):
        cols = row.rstrip("\n").split("\t")
        if not row.startswith("#") and len(cols) >= 3 and cols[0] == line:
            cols[1] = version
            row = "\t".join(cols) + "\n"
            done = True
        out.append(row)
    if not done:
        sys.exit(f"kernel_bump.py: line {line} not in {LINES}")
    LINES.write_text("".join(out))


def point(version):
    return int(version.rsplit(".", 1)[1])


def tarball_sum(version, major):
    """The sha256 of linux-<version>.tar.xz in kernel.org's sha256sums.asc, or None."""
    sums = fetch_url(f"{MIRROR}/v{major}/sha256sums.asc").decode()
    m = re.search(r"^([0-9a-f]{64})\s+linux-" + re.escape(version) + r"\.tar\.xz$", sums, re.M)
    return m.group(1) if m else None


def tarball(version, major):
    """kernel/linux-<version>.tar.xz, downloaded if needed, checked against sha256sums.asc."""
    name = f"linux-{version}.tar.xz"
    expected = tarball_sum(version, major)
    if not expected:
        sys.exit(f"kernel_bump.py: {name} is not listed in {MIRROR}/v{major}/sha256sums.asc")
    path = KERNEL / name
    for attempt in range(2):
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() == expected:
                return path
            path.unlink()
        if attempt == 0:
            print(f"downloading {name}", file=sys.stderr)
            tmp = path.with_suffix(".part")
            req = urllib.request.Request(f"{MIRROR}/v{major}/{name}", headers={"User-Agent": "kernel-bump"})
            with urllib.request.urlopen(req, timeout=600) as r, tmp.open("wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            tmp.rename(path)
    sys.exit(f"kernel_bump.py: {name} does not match its sha256 in sha256sums.asc")


def extract(tar, dest, version):
    with tarfile.open(tar) as t:
        t.extractall(dest, filter="data")
    return Path(dest) / f"linux-{version}"


def patch_target(patch):
    files = re.findall(r"^\+\+\+ b/(\S+)", patch.read_text(errors="replace"), re.M)
    if len(files) != 1:
        sys.exit(f"kernel_bump.py: {patch.name} must change exactly one file (it names {len(files)})")
    return files[0]


def apply(tree, patch):
    p = subprocess.run(["patch", "-p1", "-f", "-F3", "--no-backup-if-mismatch"], cwd=tree,
                       stdin=patch.open("rb"), capture_output=True, text=True)
    out = p.stdout + p.stderr
    if p.returncode != 0 or re.search(r"FAILED|reject|malformed|Reversed|previously applied", out, re.I):
        return "reject", out
    if re.search(r"fuzz", out, re.I):
        return "fuzz", out
    if re.search(r"offset|warning|misordered", out, re.I):
        return "offset", out
    return "clean", out


def run_set(tree, patches):
    """Apply patches in order; return {name: (class, output, target)}."""
    result = {}
    for patch in patches:
        target = patch_target(patch)
        cls, out = apply(tree, patch)
        result[patch.name] = (cls, out, target)
    return result


def refresh(args):
    row = next((r for r in read_lines() if r["line"] == args.line), None)
    if not row:
        sys.exit(f"kernel_bump.py: line {args.line} not in {LINES}")
    pdir = KERNEL / f"patches-{args.line}"
    patches = sorted(pdir.glob("*.patch"), key=lambda p: p.name.encode())  # C collation, as the shell glob
    tar = tarball(args.version, row["major"])
    report = {"line": args.line, "from": row["version"], "to": args.version, "patches": []}
    with tempfile.TemporaryDirectory() as work:
        pristine = extract(tar, Path(work, "a"), args.version)
        tree = extract(tar, Path(work, "b"), args.version)
        result = run_set(tree, patches)
        rewritten = {}
        for patch in patches:
            cls, out, target = result[patch.name]
            entry = {"name": patch.name, "class": cls}
            if cls != "clean":
                entry["output"] = out.strip()
            if cls in ("offset", "fuzz"):
                diff = subprocess.run(["diff", "-u", "--label", f"a/{target}", "--label", f"b/{target}",
                                       pristine / target, tree / target], capture_output=True)
                if diff.returncode != 1:
                    sys.exit(f"kernel_bump.py: diff of {target} failed or found no change")
                rewritten[patch] = diff.stdout
            report["patches"].append(entry)
        report["class"] = max((e["class"] for e in report["patches"]), key=ORDER.index, default="clean")
        report["rewritten"] = sorted(p.name for p in rewritten)
        if report["class"] != "reject" and rewritten:
            # The rewritten set must apply exactly and give the same files.
            check = extract(tar, Path(work, "c"), args.version)
            for patch in patches:
                tmp = Path(work, "p", patch.name)
                tmp.parent.mkdir(exist_ok=True)
                tmp.write_bytes(rewritten.get(patch, patch.read_bytes()))
                cls, out = apply(check, tmp)
                target = result[patch.name][2]
                if cls != "clean" or (check / target).read_bytes() != (tree / target).read_bytes():
                    sys.exit(f"kernel_bump.py: rewritten {patch.name} does not reproduce its file ({cls})")
        if args.write and report["class"] != "reject":
            for patch, text in rewritten.items():
                patch.write_bytes(text)
            set_line_version(args.line, args.version)
    Path(args.out_json).write_text(json.dumps(report, indent=2) + "\n")
    counts = {c: sum(1 for e in report["patches"] if e["class"] == c) for c in ORDER}
    print(f"{args.line} {report['from']} -> {args.version}: {report['class']} "
          + ", ".join(f"{n} {c}" for c, n in counts.items() if n))


def plan(args):
    releases = json.loads(fetch_url("https://www.kernel.org/releases.json"))["releases"]
    lines = []
    for i, row in enumerate(read_lines()):
        rel = next((r for r in releases if r["version"].startswith(row["line"] + ".")), None)
        latest = rel["version"] if rel else row["version"]
        behind = point(latest) > point(row["version"])
        lines.append({**row, "latest": latest, "long_term": i == 0,
                      "eol": rel is None or bool(rel.get("iseol")), "behind": behind,
                      "listed": behind and tarball_sum(latest, row["major"]) is not None})
    Path(args.out_json).write_text(json.dumps(lines, indent=2) + "\n")
    for l in lines:
        print(f"{l['line']}: {l['version']} pinned, {l['latest']} on kernel.org"
              + (" (behind)" if l["behind"] else "")
              + (" (not in sha256sums.asc yet)" if l["behind"] and not l["listed"] else "") + (" (end of life)" if l["eol"] else ""))


def fetch(args):
    row = next((r for r in read_lines() if r["version"] == args.version), None)
    major = row["major"] if row else f"{args.version.split('.')[0]}.x"
    print(tarball(args.version, major))


SECTION = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.M)


def changelog(args):
    text = CHANGELOG.read_text()
    if re.search(r"^## \[" + re.escape(args.version) + r"\]", text, re.M):
        sys.exit(f"kernel_bump.py: CHANGELOG.md already has a section {args.version}")
    m = SECTION.search(text)
    if not m:
        sys.exit("kernel_bump.py: CHANGELOG.md has no release section")
    body = Path(args.body_file).read_text().strip()
    date = args.date or dt.datetime.now(dt.timezone.utc).date().isoformat()
    section = f"## [{args.version}] - {date}\n\n{body}\n\n"
    text = text[:m.start()] + section + text[m.start():]
    new, prev = f"v{args.version}", args.previous
    text = re.sub(r"^\[Unreleased\]: .*$", f"[Unreleased]: {REPO_URL}/compare/{new}...dev", text, flags=re.M)
    link = f"[{args.version}]: {REPO_URL}/compare/{prev}...{new}\n"
    m = re.search(r"^\[\d+\.\d+\.\d+\]: ", text, re.M)
    if not m:
        sys.exit("kernel_bump.py: CHANGELOG.md has no compare links at the bottom")
    text = text[:m.start()] + link + text[m.start():]
    CHANGELOG.write_text(text)


def unwrap(text):
    """Join the wrapped lines of each paragraph and list item.

    GitHub shows every newline of a release body as a line break. Code blocks,
    headings, tables and quotes keep their lines.
    """
    out, fence = [], False
    for line in text.split("\n"):
        mark = line.lstrip().startswith("```")
        prev = out[-1] if out else ""
        if (fence or mark or not line.strip() or not prev.strip()
                or re.match(r"\s*([-*+]|\d+\.) |#+ |\||>", line)
                or re.match(r"#+ |\||>|\s*```", prev)):
            out.append(line)
        else:
            out[-1] = f"{prev.rstrip()} {line.strip()}"
        if mark:
            fence = not fence
    return "\n".join(out)


def notes(args):
    text = CHANGELOG.read_text()
    m = re.search(r"^## \[" + re.escape(args.version) + r"\][^\n]*\n(.*?)(?=^## \[|^\[Unreleased\]: )",
                  text, re.M | re.S)
    if not m:
        sys.exit(f"kernel_bump.py: no section {args.version} in CHANGELOG.md")
    print(unwrap(m.group(1).strip()))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--out-json", required=True)
    p = sub.add_parser("refresh")
    p.add_argument("--line", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--write", action="store_true")
    p.add_argument("--out-json", required=True)
    p = sub.add_parser("fetch")
    p.add_argument("--version", required=True)
    p = sub.add_parser("changelog")
    p.add_argument("--version", required=True)
    p.add_argument("--previous", required=True, help="previous tag, vA.B.C")
    p.add_argument("--body-file", required=True)
    p.add_argument("--date")
    p = sub.add_parser("notes")
    p.add_argument("--version", required=True)
    args = ap.parse_args()
    {"plan": plan, "refresh": refresh, "fetch": fetch, "changelog": changelog, "notes": notes}[args.cmd](args)


if __name__ == "__main__":
    main()
