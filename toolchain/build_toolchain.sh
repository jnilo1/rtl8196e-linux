#!/bin/bash
# build_toolchain.sh — Build Lexra MIPS toolchain with crosstool-ng
#
# Builds the toolchain with the crosstool-NG release the recipe pins
# (toolchain/install_crosstool_ng.sh installs it): a first pass downloads the
# source archives and verify_sources.sh checks them, a second pass builds
# offline with the recipe's patches read in place. The recipe fingerprint is
# recorded in the installed prefix.
#
# Output: ${PROJECT_ROOT}/x-tools/mips-lexra-linux-musl/
# PROJECT_ROOT: the consumer's root when set, this repository's root otherwise.
#
# J. Nilo - November 2025

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Install root: PROJECT_ROOT if set (a consuming firmware passes its own),
# otherwise the root of this repository (parent of toolchain/).
if [ -z "$PROJECT_ROOT" ]; then
    PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi

TOOLCHAIN_PREFIX="${PROJECT_ROOT}/x-tools/mips-lexra-linux-musl"
# Fingerprint of the recipe (config + patches), stored in the installed prefix
# and checked by every Lexra build (toolchain/lexra_toolchain.sh).
RECIPE_FP="$(sh "${SCRIPT_DIR}/recipe_fingerprint.sh")"

echo "========================================="
echo "  LEXRA MIPS TOOLCHAIN BUILD"
echo "========================================="
echo ""
echo "Project root: ${PROJECT_ROOT}"
echo "Toolchain will be installed to: ${TOOLCHAIN_PREFIX}"
echo ""

# The crosstool-NG release is part of the recipe (crosstool-ng.version).
# install_crosstool_ng.sh puts it in x-tools/crosstool-ng-<version> by
# default; that install is used first, then whatever ct-ng is on PATH.
CT_NG_PIN="$(cat "${SCRIPT_DIR}/crosstool-ng.version")"
CT_NG_DEFAULT="${PROJECT_ROOT}/x-tools/crosstool-ng-${CT_NG_PIN}/bin"
if [ -x "${CT_NG_DEFAULT}/ct-ng" ]; then
    export PATH="${CT_NG_DEFAULT}:${PATH}"
fi

if ! command -v ct-ng >/dev/null 2>&1; then
    echo "ERROR: crosstool-NG ${CT_NG_PIN} not found" >&2
    echo "  Install it with toolchain/install_crosstool_ng.sh (no root needed)." >&2
    exit 1
fi

# sed -n 1p, not head -1: it reads all of ct-ng's output, which would
# otherwise die of SIGPIPE ("Broken pipe" from its make).
CT_NG_BANNER="$(ct-ng version | sed -n 1p)"
echo "crosstool-ng found: $(command -v ct-ng): ${CT_NG_BANNER}"
if ! printf '%s\n' "$CT_NG_BANNER" | grep -qF "version ${CT_NG_PIN}"; then
    echo "ERROR: this recipe needs crosstool-NG ${CT_NG_PIN} (crosstool-ng.version)" >&2
    echo "  Install it with toolchain/install_crosstool_ng.sh (no root needed)." >&2
    exit 1
fi
echo ""

# An existing toolchain is reused only if it was built from this recipe. One
# built from another recipe (patches changed with the same GCC version, for
# instance) must be rebuilt; one built before fingerprinting is kept, with a
# warning, unless LEXRA_REBUILD=1. LEXRA_REBUILD=1 moves the old prefix aside
# (never deletes it) and rebuilds.
if [ -d "$TOOLCHAIN_PREFIX" ]; then
    HAVE_FP="$(cat "$TOOLCHAIN_PREFIX/.recipe-fingerprint" 2>/dev/null || true)"
    if [ "$HAVE_FP" = "$RECIPE_FP" ]; then
        echo "Toolchain already exists at: $TOOLCHAIN_PREFIX"
        echo "It matches this recipe ($RECIPE_FP). Skipping build."
        exit 0
    fi
    if [ -z "$HAVE_FP" ]; then
        echo "WARNING: the toolchain at $TOOLCHAIN_PREFIX has no recipe fingerprint"
        echo "  (built before fingerprinting): it cannot be matched with this recipe."
    else
        echo "The toolchain at $TOOLCHAIN_PREFIX was built from another recipe:"
        echo "  installed: $HAVE_FP"
        echo "  this tree: $RECIPE_FP"
    fi
    if [ "${LEXRA_REBUILD:-0}" != "1" ]; then
        if [ -z "$HAVE_FP" ]; then
            echo "Keeping it. Rerun with LEXRA_REBUILD=1 to rebuild a verified toolchain."
            exit 0
        fi
        echo "ERROR: rerun with LEXRA_REBUILD=1 to move it aside and rebuild." >&2
        exit 1
    fi
    OLD_PREFIX="${TOOLCHAIN_PREFIX}.old-$(date +%Y%m%d-%H%M%S)"
    chmod -R u+w "$TOOLCHAIN_PREFIX"
    mv "$TOOLCHAIN_PREFIX" "$OLD_PREFIX"
    echo "LEXRA_REBUILD=1: previous toolchain moved to $OLD_PREFIX"
    echo ""
fi

# Create temporary build directory (kept on failure for inspection)
# A failed build leaves a partial prefix without a fingerprint, which the next
# run would take for a toolchain built before fingerprinting and keep: move it
# aside, so that rerunning after the fix rebuilds.
BUILD_DIR=$(mktemp -d)
cleanup() {
    rc=$?
    if [ "$rc" -eq 0 ]; then
        rm -rf "$BUILD_DIR"
        return
    fi
    echo "Build dir kept for inspection: $BUILD_DIR"
    if [ -d "$TOOLCHAIN_PREFIX" ] && [ ! -e "$TOOLCHAIN_PREFIX/.recipe-fingerprint" ]; then
        FAILED_PREFIX="${TOOLCHAIN_PREFIX}.failed-$(date +%Y%m%d-%H%M%S)"
        chmod -R u+w "$TOOLCHAIN_PREFIX"
        mv "$TOOLCHAIN_PREFIX" "$FAILED_PREFIX"
        echo "Incomplete toolchain moved to $FAILED_PREFIX"
    fi
}
trap cleanup EXIT

cd "$BUILD_DIR"
echo "Build directory: $BUILD_DIR"
echo ""

# Generate config with correct prefix path
echo "Generating configuration..."
sed "s|CT_PREFIX_DIR=.*|CT_PREFIX_DIR=\"${TOOLCHAIN_PREFIX}\"|" \
    "${SCRIPT_DIR}/crosstool-ng.config" > .config

# Apply exactly the recipe's patches: point crosstool-NG at them instead of
# merging them into ~/.crosstool-ng/patches, where a stale file left by an
# older recipe would be applied too.
sed -i "s|^CT_LOCAL_PATCH_DIR=.*|CT_LOCAL_PATCH_DIR=\"${SCRIPT_DIR}/patches\"|" .config
grep -qx "CT_LOCAL_PATCH_DIR=\"${SCRIPT_DIR}/patches\"" .config || {
    echo "ERROR: could not point CT_LOCAL_PATCH_DIR at the recipe patches" >&2; exit 1; }

# Downloaded archives go to a private directory of this build, where they are
# checked before anything is built from them (see below).
SOURCES_DIR="${BUILD_DIR}/sources"
mkdir -p "$SOURCES_DIR"
sed -i "s|^CT_LOCAL_TARBALLS_DIR=.*|CT_LOCAL_TARBALLS_DIR=\"${SOURCES_DIR}\"|" .config
grep -qx "CT_SAVE_TARBALLS=y" .config && grep -qx "# CT_TARBALLS_BUILDROOT_LAYOUT is not set" .config || {
    echo "ERROR: crosstool-ng.config must save tarballs to a flat directory" >&2; exit 1; }

echo "Configuration loaded"
echo ""

# Show configuration summary
echo "========================================="
echo "  TOOLCHAIN CONFIGURATION"
echo "========================================="
ct-ng show-config 2>/dev/null | grep -E "(Target|Vendor|OS|Kernel|C library|GCC|Binutils)" || true
echo "========================================="
echo ""

# Pass 1: download every source archive, nothing else (retried: mirrors are
# the flaky part). crosstool-NG checks the archives it has digests for.
set_opt() {   # set_opt <CT_SYMBOL> y|n
    sed -i -e "/^$1=/d" -e "/^# $1 is not set\$/d" .config
    if [ "$2" = "y" ]; then echo "$1=y" >> .config; else echo "# $1 is not set" >> .config; fi
}
# No progress bar: it redraws a spinner for every line the build tools print,
# so the log of a non-interactive build (Docker, CI) runs to megabytes, and
# BuildKit cuts a step's log at 2 MiB. This is a log setting, not part of the
# recipe: it is set here, not in crosstool-ng.config, so that the recipe
# fingerprint does not change.
set_opt CT_LOG_PROGRESS_BAR n
cp .config config.base
set_opt CT_ONLY_DOWNLOAD y
echo "Downloading source archives..."
for try in 1 2 3; do
    ct-ng build && break
    [ "$try" -lt 3 ] || { echo "ERROR: download failed 3 times" >&2; exit 1; }
    echo "Download attempt $try failed, retrying..."
done
cp build.log download.log

# Check the archives crosstool-NG cannot verify against the recipe's digests
# (sources.sha512: Alpine's for binutils / gcc / musl, kernel.org's for the
# kernel headers). An archive nobody can verify stops the build.
echo ""
echo "Verifying source archives (sources.sha512)..."
"${SCRIPT_DIR}/verify_sources.sh" "$SOURCES_DIR" download.log
echo ""

# Pass 2: build offline, from the checked archives only.
rm -rf .build
cp config.base .config
set_opt CT_FORBID_DOWNLOAD y
echo "Building toolchain (downloads forbidden)..."
echo ""
ct-ng build

# The core has a load delay slot and QEMU does not model it: look for code that
# ignores it, in atomic operations and in the static libraries every program is
# linked with (check_load_delay.py).
echo ""
echo "Checking load delay slots..."
CROSS="${TOOLCHAIN_PREFIX}/bin/mips-lexra-linux-musl-"
"${CROSS}gcc" -Os -c "${SCRIPT_DIR}/load_delay_test.c" -o load_delay_test.o
check_libs=
for lib in libc.a libstdc++.a libgcc.a libgcc_eh.a libatomic.a; do
    file="$("${CROSS}gcc" -print-file-name="$lib")"
    [ -f "$file" ] || { echo "ERROR: $lib not found in the new toolchain" >&2; exit 1; }
    check_libs="$check_libs $file"
done
# shellcheck disable=SC2086  # a list of paths, split on purpose
python3 "${SCRIPT_DIR}/check_load_delay.py" --objdump "${CROSS}objdump" load_delay_test.o $check_libs || {
    echo "ERROR: this toolchain generates code the RLX4181 runs wrongly" >&2; exit 1; }

# Record which recipe this toolchain was built from (the prefix is read-only
# after ct-ng: CT_PREFIX_DIR_RO).
chmod u+w "$TOOLCHAIN_PREFIX"
printf '%s\n' "$RECIPE_FP" > "$TOOLCHAIN_PREFIX/.recipe-fingerprint"
chmod u-w "$TOOLCHAIN_PREFIX"

echo ""
echo "========================================="
echo "  BUILD COMPLETE!"
echo "========================================="
echo ""
echo "Toolchain installed to: $TOOLCHAIN_PREFIX"
echo "Recipe fingerprint:     $RECIPE_FP"
echo ""
echo "Add to your ~/.bashrc:"
echo "  export PATH=\"$TOOLCHAIN_PREFIX/bin:\$PATH\""
echo ""
echo "Verify installation:"
echo "  mips-lexra-linux-musl-gcc --version"
echo ""
