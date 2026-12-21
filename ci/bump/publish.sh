#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# publish.sh — last job of .github/workflows/kernel-bump.yml, after the checks.
# Run from a checkout with all branches and tags. Environment:
#
#   MODE     auto | pr | draft | release (prepare.sh)
#   SHA      the commit that was checked
#   VERSION  X.Y.Z
#   LINES    JSON array of the lines that moved
#   CHECKS   result of the checks job (success, failure, cancelled)
#   RUN_URL  link to this run
#
# Checks not green: an issue, nothing published. Otherwise:
#
#   auto     main fast-forwards to SHA, then as release
#   release  annotated tag vVERSION on SHA ("Linux 6.18.70, 7.3.10"), GitHub
#            release with the CHANGELOG.md section as notes, then main is
#            merged into dev. CHANGELOG.md is the one file both may have
#            changed: dev's copy is kept and the release section inserted
#            into it. Before dev is pushed, the patch sets of the lines that
#            moved must still apply to the new versions on dev
#            (kernel/lint_patches.sh). Any other conflict, or a lint failure,
#            leaves dev alone and opens an issue: the release stands.
#   pr       a pull request from ci/kernel-bump to main (draft for fuzz).
#            Merging it moves main, and this workflow then runs as release.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
cd "$root"
tool=ci/bump/kernel_bump.py
work=${RUNNER_TEMP:-$(mktemp -d)}/kernel-publish
mkdir -p "$work"
LABEL=kernel-bump
OWNER=${OWNER:-jnilo1}
: "${MODE:?}" "${SHA:?}" "${VERSION:?}" "${LINES:?}" "${CHECKS:?}"
RUN_URL=${RUN_URL:-}

git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
gh label create "$LABEL" --color d93f0b --force --description "Kernel bump the CI could not finish" >/dev/null

problem() {   # problem <title> <text>: one issue per title, a comment when it recurs
    local number
    number=$(gh issue list --label "$LABEL" --state open --limit 50 --json number,title \
        --jq "map(select(.title == \"$1\"))[0].number // empty")
    if [ -n "$number" ]; then
        gh issue comment "$number" --body "@$OWNER again: $2"
    else
        gh issue create --title "$1" --label "$LABEL" --body "$2" >/dev/null
    fi
}

tag=v$VERSION
if [ "$CHECKS" != success ]; then
    problem "Kernel bump $tag: checks failed" \
        "The checks of $(git log -1 --format='%h %s' "$SHA") did not pass ($CHECKS): $RUN_URL. Nothing was published."
    exit 1
fi

if [ "$MODE" = pr ] || [ "$MODE" = draft ]; then
    git show -s --format=%B "$SHA" > "$work/body.md"
    cat >> "$work/body.md" <<EOF

---
Checks passed on $(git rev-parse --short "$SHA"): \`kernel/lint_patches.sh\`, the reference configuration
built for every board, \`tests/qemu\` ($RUN_URL).

Review the rewritten patches. Merging this pull request into \`main\` makes the workflow tag
\`$tag\`, publish the release and merge \`main\` into \`dev\`.
EOF
    title=$(git show -s --format=%s "$SHA")
    number=$(gh pr list --head ci/kernel-bump --base main --state open --json number --jq '.[0].number // empty')
    if [ -n "$number" ]; then
        gh pr edit "$number" --title "$title" --body-file "$work/body.md" >/dev/null
        gh pr comment "$number" --body "@$OWNER updated to $title."
    else
        draft=(); [ "$MODE" = draft ] && draft=(--draft)
        gh pr create --base main --head ci/kernel-bump --title "$title" --body-file "$work/body.md" "${draft[@]}"
    fi
    exit 0
fi

if [ "$MODE" = auto ]; then
    git push -q origin "$SHA:refs/heads/main"   # fast-forward only: refused if main moved
fi

kernels=$(git show "$SHA:kernel/lines.tsv" | awk -F '\t' '!/^#/ && NF >= 3 {printf "%s%s", (n++ ? ", " : ""), $2}')
git tag -a "$tag" -m "Linux $kernels" "$SHA"
git push -q origin "refs/tags/$tag"
git -c advice.detachedHead=false checkout -q "$SHA"
python3 "$tool" notes --version "$VERSION" > "$work/notes.md"
date=$(grep -m1 -E "^## \[$VERSION\] - " CHANGELOG.md | sed 's/.* - //')
previous=$(git describe --tags --abbrev=0 --match 'v[0-9]*' "$tag^")
gh release create "$tag" --verify-tag --title "$tag — Linux $kernels" --notes-file "$work/notes.md"
git push -q origin --delete ci/kernel-bump 2>/dev/null || true

# main into dev
git checkout -q -B dev origin/dev
if ! git merge -q --no-ff --no-edit -m "merge: $tag into dev" "$tag"; then
    conflicts=$(git diff --name-only --diff-filter=U)
    if [ "$conflicts" = CHANGELOG.md ]; then
        git checkout -q --ours CHANGELOG.md
        python3 "$tool" changelog --version "$VERSION" --previous "$previous" \
            --body-file "$work/notes.md" --date "$date"
        git add CHANGELOG.md
        git commit -q --no-edit
    else
        git merge --abort
        problem "Kernel bump $tag: merge into dev" \
            "$tag is released, but merging it into dev conflicts in: $(echo "$conflicts" | tr '\n' ' '). Merge it by hand."
        exit 0
    fi
fi
for line in $(jq -r '.[]' <<<"$LINES"); do
    version=$(awk -F '\t' -v l="$line" '!/^#/ && $1 == l {print $2}' kernel/lines.tsv)
    python3 "$tool" fetch --version "$version" >/dev/null
    if ! KERNEL=$line kernel/lint_patches.sh > "$work/lint-$line.log" 2>&1; then
        problem "Kernel bump $tag: dev does not apply" \
            "$tag is released, but on dev the $line patches no longer apply to $version (merge not pushed):
\`\`\`
$(grep -E 'WARN|FAIL|RESULT' "$work/lint-$line.log" | head -20)
\`\`\`"
        exit 0
    fi
done
git push -q origin dev
echo "released $tag ($kernels), merged into dev"
