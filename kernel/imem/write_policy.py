#!/usr/bin/env python3
"""Write a production I-MEM policy from a selection manifest.

A policy is what kernel/build_kernel.sh applies (IMEM_POLICY, or
IMEM_POLICY_DIR/<exact version>.tsv): one ``object<TAB>section`` line per
selected input section, in the manifest's order, after ``#`` comment lines
that record where the selection came from. The build relinks those sections
into the I-MEM window in that order; verify_policy.py and apply_local_holes.py
read the same format and ignore the comments.

The manifest is select_profile.py's output. A manifest whose bootstrap gate
failed is refused: its selection is not stable enough to ship.
"""
import argparse
import json
import sys

HEADER = "# RTL8196E production I-MEM policy v1"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("manifest", help="selection manifest (select_profile.py --out)")
    parser.add_argument("--out", required=True, help="policy file to write")
    parser.add_argument("--release",
                        help="refuse a manifest selected on another kernel release")
    args = parser.parse_args()

    with open(args.manifest, encoding="utf-8") as stream:
        manifest = json.load(stream)
    if manifest.get("schema") != 1:
        raise SystemExit("unsupported or missing manifest schema")
    release = manifest.get("release")
    if args.release and release != args.release:
        raise SystemExit(f"manifest release {release} != {args.release}")
    bootstrap = manifest.get("bootstrap", {})
    if not bootstrap.get("pass"):
        raise SystemExit("manifest bootstrap gate did not pass")

    selected = [c for c in manifest["candidates"] if c.get("selected")]
    if not selected:
        raise SystemExit("manifest selects no section")
    entries = [(c["object"], c["section"]) for c in selected]
    for obj, section in entries:
        if not obj or not section or any(ch in obj + section for ch in "\t\n"):
            raise SystemExit(f"unwritable entry: {obj!r} {section!r}")
    if len(set(entries)) != len(entries):
        raise SystemExit("manifest selects a section twice")
    occupation = sum(c["size"] for c in selected)
    budget = manifest["budget"]
    if occupation > budget:
        raise SystemExit(f"selected occupation {occupation} exceeds {budget} bytes")

    weight = manifest.get("solver", {}).get("rx_weight", 0) or 0
    objective = "TX coverage" if not weight else f"TX + {weight:g} x RX coverage"
    profiles = manifest.get("profiles", {})
    lines = [
        HEADER,
        f"# Linux {release}; {len(entries)} sections; "
        f"selected occupation {occupation}/{budget} bytes.",
        f"# Selected from empty-window profiles captured on {release} "
        f"({len(profiles.get('tx', []))} TX, {len(profiles.get('rx', []))} RX),",
        f"# objective {objective}; bootstrap median byte retention "
        f"{100 * bootstrap['median_byte_retention']:.1f}% "
        f"({bootstrap['replicates']} replicates).",
    ]
    lines += [f"{obj}\t{section}" for obj, section in entries]
    with open(args.out, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    print(f"{args.out}: {len(entries)} sections, {occupation}/{budget} bytes")


if __name__ == "__main__":
    sys.exit(main())
