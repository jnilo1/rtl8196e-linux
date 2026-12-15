#!/bin/bash
# verify_sources.sh <sources dir> <crosstool-NG download log>
#
# Check the archives crosstool-NG downloaded (CT_ONLY_DOWNLOAD pass) before
# anything is built from them:
#   - every archive listed in sources.sha512 is present and matches it;
#   - every archive crosstool-NG reported as unverified ("digest missing") is
#     listed in sources.sha512, so no archive goes unchecked.
# crosstool-NG verifies the others itself (CT_VERIFY_DOWNLOAD_DIGEST=y) and
# aborts on a mismatch.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LIST="${SCRIPT_DIR}/sources.sha512"
SRC="${1:?usage: verify_sources.sh <sources dir> <download log>}"
LOG="${2:?usage: verify_sources.sh <sources dir> <download log>}"

fail=0
listed=" "
while read -r sum file; do
    case "$sum" in ''|'#'*) continue ;; esac
    listed="${listed}${file} "
    if [ ! -r "${SRC}/${file}" ]; then
        echo "  MISSING   ${file}"; fail=1; continue
    fi
    if [ "$(sha512sum < "${SRC}/${file}" | cut -d' ' -f1)" = "$sum" ]; then
        echo "  ok        ${file}"
    else
        echo "  MISMATCH  ${file}"; fail=1
    fi
done < "$LIST"

# crosstool-NG: "Not verifying '<file>': digest missing"
while read -r file; do
    case "$listed" in
        *" ${file} "*) ;;
        *) echo "  UNCHECKED ${file} (no digest in crosstool-NG nor in sources.sha512)"; fail=1 ;;
    esac
done < <(grep -o "Not verifying '[^']*': digest missing" "$LOG" | sed "s/^Not verifying '\([^']*\)'.*/\1/" | sort -u)

if [ "$fail" -ne 0 ]; then
    echo "ERROR: source archives failed verification (see above)" >&2
    exit 1
fi
