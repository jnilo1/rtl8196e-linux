#!/bin/bash
# install_crosstool_ng.sh — install the crosstool-NG release this recipe pins
#
# Usage: toolchain/install_crosstool_ng.sh [<prefix>]
#
# Downloads the release named in crosstool-ng.version from the crosstool-NG
# GitHub releases, checks the tarball against crosstool-ng.sha256, builds it
# and installs it into <prefix>. Needs no root: run it as the user who will
# build the toolchain.
#
# <prefix> defaults to ${PROJECT_ROOT}/x-tools/crosstool-ng-<version>, where
# PROJECT_ROOT is, as for build_toolchain.sh, the consumer's root when set and
# this repository's root otherwise. build_toolchain.sh looks there first, so
# with the default prefix nothing needs to be added to PATH.
#
# A prefix that already holds the pinned release is left as it is.
#
# The host packages crosstool-NG and the toolchain build need are listed in
# README.md, "Host requirements".

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -z "${PROJECT_ROOT:-}" ]; then
    PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi

CT_NG_PIN="$(cat "${SCRIPT_DIR}/crosstool-ng.version")"
CT_NG_NAME="crosstool-ng-${CT_NG_PIN}"
CT_NG_URL="https://github.com/crosstool-ng/crosstool-ng/releases/download/${CT_NG_NAME}/${CT_NG_NAME}.tar.bz2"
PREFIX="${1:-${PROJECT_ROOT}/x-tools/${CT_NG_NAME}}"

# The whole output is read before it is matched: a reader that stops early
# (head, grep -q) makes ct-ng's make die of SIGPIPE.
if [ -x "${PREFIX}/bin/ct-ng" ] &&
   "${PREFIX}/bin/ct-ng" version 2>/dev/null | sed -n 1p | grep -F "version ${CT_NG_PIN}" >/dev/null; then
    echo "crosstool-NG ${CT_NG_PIN} already installed in ${PREFIX}"
    exit 0
fi

WORK_DIR="$(mktemp -d)"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT
cd "$WORK_DIR"

echo "Downloading ${CT_NG_NAME}.tar.bz2..."
if command -v wget >/dev/null 2>&1; then
    wget -q "$CT_NG_URL"
elif command -v curl >/dev/null 2>&1; then
    curl -fsSLO "$CT_NG_URL"
else
    echo "ERROR: neither wget nor curl is installed" >&2
    exit 1
fi
if ! sha256sum -c "${SCRIPT_DIR}/crosstool-ng.sha256"; then
    echo "ERROR: ${CT_NG_NAME}.tar.bz2 does not match crosstool-ng.sha256" >&2
    exit 1
fi

echo "Building ${CT_NG_NAME} (log: ${WORK_DIR}/build.log, kept on failure)..."
tar xjf "${CT_NG_NAME}.tar.bz2"
cd "$CT_NG_NAME"
if ! { ./configure --prefix="$PREFIX" && make -j"$(nproc)" && make install; } \
        > "${WORK_DIR}/build.log" 2>&1; then
    trap - EXIT
    tail -n 20 "${WORK_DIR}/build.log" >&2
    echo "ERROR: building ${CT_NG_NAME} failed; see ${WORK_DIR}/build.log" >&2
    echo "  (a missing host package is the usual cause: README.md, \"Host requirements\")" >&2
    exit 1
fi

echo "crosstool-NG ${CT_NG_PIN} installed in ${PREFIX}"
