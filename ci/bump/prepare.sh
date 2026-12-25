#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# prepare.sh — first job of .github/workflows/kernel-bump.yml. Run from a
# checkout of main with its tags. Writes to $GITHUB_OUTPUT:
#
#   mode     none | auto | pr | draft | release
#   sha      the commit the checks run on and publish.sh publishes
#   lines    JSON array of the kernel lines to check
#   version  X.Y.Z of the release this makes
#
# EVENT=push (main moved, e.g. a bump pull request was merged): "release" when
# main is not tagged, everything since the last tag lies in kernel/lines.tsv,
# kernel/patches-*/ and CHANGELOG.md, and the top section of CHANGELOG.md is
# the next PATCH. Otherwise "none": a release of anything else is tagged by
# the maintainer.
#
# Any other EVENT (dispatched by the kernel watch, or by hand): when the
# long-term line (first row of kernel/lines.tsv) is behind kernel.org, try
# its patches on the new release (ci/bump/kernel_bump.py refresh) and those of
# every other line behind. On a new branch ci/kernel-bump from main, the bump
# commit moves the lines taken, rewrites the patches that only applied with an
# offset or fuzz, and adds the release section to CHANGELOG.md. Taken:
#
#   long-term line clean   -> it, plus each other line that is clean   -> auto
#   long-term line offset  -> it, plus each other line not rejected    -> pr
#   any line taken fuzz                                                 -> draft
#
# A rejected line, and a line left out of an auto bump, gets an issue
# (label kernel-bump). A rejected long-term line stops the bump: "none".
# A new release that kernel.org's sha256sums.asc does not name yet cannot be
# verified: another line stays where it is, the long-term line fails the job,
# and the kernel watch starts the bump again (ci/watch/kernel_watch.py).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
cd "$root"
tool=ci/bump/kernel_bump.py
work=${RUNNER_TEMP:-$(mktemp -d)}/kernel-bump
mkdir -p "$work"
out=${GITHUB_OUTPUT:-/dev/stdout}
LABEL=kernel-bump
ALLOWED='^(kernel/lines\.tsv|kernel/patches-[^/]+/[^/]+\.patch|CHANGELOG\.md)$'

emit() { printf '%s=%s\n' "$1" "$2" >> "$out"; }
none() { echo "nothing to publish: $*"; emit mode none; exit 0; }
next_patch() { local v=${1#v}; echo "${v%.*}.$(( ${v##*.} + 1 ))"; }
kernels() { awk -F '\t' '!/^#/ && NF >= 3 {printf "%s%s", (n++ ? ", " : ""), $2}' kernel/lines.tsv; }

# One open issue per line, label kernel-bump; a new version comments with a
# mention so that the owner is mailed.
line_issue() {   # line_issue <line> <version> <body file>
    local line=$1 version=$2 body=$3 title number
    title="Kernel bump: $line → $version needs manual patch work"
    gh label create "$LABEL" --color d93f0b --force --description "Kernel bump the CI could not finish" >/dev/null
    number=$(gh issue list --label "$LABEL" --state open --limit 50 --json number,title \
        --jq "map(select(.title | startswith(\"Kernel bump: $line \")))[0].number // empty")
    if [ -z "$number" ]; then
        gh issue create --title "$title" --label "$LABEL" --body-file "$body" >/dev/null
    elif [ "$(gh issue view "$number" --json title --jq .title)" != "$title" ]; then
        gh issue edit "$number" --title "$title" --body-file "$body" >/dev/null
        gh issue comment "$number" --body "@${OWNER:-jnilo1} $line $version is out and still needs manual patch work."
    else
        gh issue edit "$number" --body-file "$body" >/dev/null
    fi
}

issue_body() {   # issue_body <report json> <why> > file
    python3 - "$1" "$2" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
print(f"{sys.argv[2]}\n")
print(f"`kernel/patches-{r['line']}/` on Linux {r['to']} (pinned {r['from']}):\n")
for p in r["patches"]:
    if p["class"] != "clean":
        print(f"<details><summary><code>{p['name']}</code>: {p['class']}</summary>\n\n```\n{p.get('output','')}\n```\n</details>\n")
print("Refresh the patches so that they apply with no offset and no fuzz "
      "(`ci/bump/kernel_bump.py refresh --write` rewrites those that only need an offset or fuzz; "
      "a rejected hunk needs a hand port), check with `kernel/lint_patches.sh`, then bump `kernel/lines.tsv`.")
PY
}

git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'

if git tag --points-at HEAD | grep -q '^v'; then head_tagged=yes; else head_tagged=no; fi
last=$(git describe --tags --abbrev=0 --match 'v[0-9]*' HEAD)

# ── main moved ──────────────────────────────────────────────────────────────
if [ "${EVENT:-}" = push ]; then
    [ $head_tagged = no ] || none "main is already tagged"
    if git diff --name-only "$last" HEAD | grep -Ev "$ALLOWED" | grep -q .; then
        none "main changed more than kernel point releases since $last: the maintainer tags it"
    fi
    version=$({ grep -m1 -oE '^## \[[0-9]+\.[0-9]+\.[0-9]+\]' CHANGELOG.md || true; } | tr -d '#[] ')
    [ "$version" = "$(next_patch "$last")" ] ||
        none "the top section of CHANGELOG.md is ${version:-missing}, not $(next_patch "$last")"
    lines=$({ diff <(git show "$last:kernel/lines.tsv" | grep -v '^#') <(grep -v '^#' kernel/lines.tsv) || true; } |
        sed -n 's/^> \([^\t]*\)\t.*/\1/p' | jq -R . | jq -sc .)
    [ "$lines" != '[]' ] || none "no kernel line moved since $last"
    emit mode release; emit sha "$(git rev-parse HEAD)"; emit lines "$lines"; emit version "$version"
    echo "release v$version: $lines"
    exit 0
fi

# ── kernel.org moved ────────────────────────────────────────────────────────
[ $head_tagged = yes ] || none "main is not a release ($(git rev-parse --short HEAD) is not tagged)"
python3 "$tool" plan --out-json "$work/plan.json"
long=$(jq -r '.[0].line' "$work/plan.json")
[ "$(jq -r '.[0].behind' "$work/plan.json")" = true ] || none "the long-term line $long is up to date"

git switch -q -C ci/kernel-bump
taken=() changes=() worst=clean
take() {   # take <line> <report>: the refresh was written
    local line=$1 r=$2 n rewritten cls
    cls=$(jq -r .class "$r"); n=$(jq '.patches | length' "$r"); rewritten=$(jq -r '.rewritten | join(", ")' "$r")
    taken+=("$line")
    case $cls in
        clean)  changes+=("- The $line line moves from $(jq -r .from "$r") to $(jq -r .to "$r"). Its $n patches apply unchanged, with no offset and no fuzz.") ;;
        offset) changes+=("- The $line line moves from $(jq -r .from "$r") to $(jq -r .to "$r"). Their context moved, so these patches were rewritten to apply with no offset: $rewritten.") ;;
        fuzz)   changes+=("- The $line line moves from $(jq -r .from "$r") to $(jq -r .to "$r"). These patches applied only with an offset or fuzz and were rewritten; the fuzzed ones need review: $rewritten.") ;;
    esac
    case $cls in fuzz) worst=fuzz ;; offset) [ $worst = fuzz ] || worst=offset ;; esac
}

to=$(jq -r '.[0].latest' "$work/plan.json")
python3 "$tool" refresh --line "$long" --version "$to" --write --out-json "$work/$long.json"
if [ "$(jq -r .class "$work/$long.json")" = reject ]; then
    issue_body "$work/$long.json" "At least one patch of the long-term line does not apply to $to. The bump stops here; no line moves." > "$work/issue.md"
    line_issue "$long" "$to" "$work/issue.md"
    git checkout -q -- kernel; none "the long-term line $long does not apply to $to"
fi
take "$long" "$work/$long.json"
long_class=$(jq -r .class "$work/$long.json")

for line in $(jq -r '.[1:][] | select(.behind and .listed and (.eol | not)) | .line' "$work/plan.json"); do
    to_l=$(jq -r --arg l "$line" '.[] | select(.line == $l) | .latest' "$work/plan.json")
    python3 "$tool" refresh --line "$line" --version "$to_l" --out-json "$work/$line.json"
    cls=$(jq -r .class "$work/$line.json")
    if [ "$cls" = reject ]; then
        issue_body "$work/$line.json" "At least one patch does not apply to $to_l. The other lines moved without it." > "$work/issue.md"
        line_issue "$line" "$to_l" "$work/issue.md"
    elif [ "$long_class" = clean ] && [ "$cls" != clean ]; then
        issue_body "$work/$line.json" "These patches apply to $to_l only with an offset or fuzz. The $long line was released without this one; \`kernel_bump.py refresh --write\` rewrites them." > "$work/issue.md"
        line_issue "$line" "$to_l" "$work/issue.md"
    else
        python3 "$tool" refresh --line "$line" --version "$to_l" --write --out-json "$work/$line.json"
        take "$line" "$work/$line.json"
    fi
done

version=$(next_patch "$last")
{
    echo "Linux $(kernels | sed 's/, \([^,]*\)$/ and \1/')."
    echo
    echo "### Changed"
    echo
    printf '%s\n' "${changes[@]}"
} > "$work/section.md"
python3 "$tool" changelog --version "$version" --previous "$last" --body-file "$work/section.md"

subject="chore(kernel): update Linux"
for line in "${taken[@]}"; do subject+=" $line to $(jq -r .to "$work/$line.json"),"; done
git add kernel/lines.tsv CHANGELOG.md "kernel/patches-"*
git commit -q -F - <<EOF
${subject%,}

$(sed -n '/^### Changed/,$p' "$work/section.md" | tail -n +3)

Prepared by .github/workflows/kernel-bump.yml for v$version.
EOF
git push -q --force origin HEAD:refs/heads/ci/kernel-bump

case $worst in clean) mode='auto' ;; offset) mode='pr' ;; fuzz) mode='draft' ;; esac
emit mode "$mode"; emit sha "$(git rev-parse HEAD)"; emit version "$version"
emit lines "$(printf '%s\n' "${taken[@]}" | jq -R . | jq -sc .)"
echo "v$version ($mode): ${taken[*]}"
