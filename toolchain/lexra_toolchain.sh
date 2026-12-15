# lexra_toolchain.sh — check that the Lexra toolchain a build is about to use
# was built from this repository's recipe. Sourced by kernel/build_kernel.sh
# right after it has put the compiler on PATH:
#
#   . "${PLATFORM_ROOT}/toolchain/lexra_toolchain.sh"; lexra_toolchain_check || exit 1
#
# The recipe is this directory (crosstool-NG version pin and config + GCC /
# binutils / musl patches). build_toolchain.sh and the Docker image write
# its fingerprint (recipe_fingerprint.sh) into the installed prefix as
# .recipe-fingerprint. A compiler already on PATH keeps precedence (Docker
# images rely on it), so the check reads the prefix of the compiler that PATH
# actually selects, not the one the script would have added.
#
#   fingerprints match   → ok
#   fingerprints differ  → error: built from another recipe (patches changed
#                          with the same GCC version, for instance); rebuild it
#   no fingerprint       → warning: built before fingerprinting, recipe unknown;
#                          an error when LEXRA_TOOLCHAIN_STRICT=1 (release builds)
#
#   LEXRA_RECIPE_DIR=<d>   recipe to compare with (default: this tree's)
#   LEXRA_TOOLCHAIN_QUIET=1  no message when the fingerprints match

lexra_toolchain_check() {
    local recipe gcc prefix want have
    recipe="${LEXRA_RECIPE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
    gcc="$(command -v mips-lexra-linux-musl-gcc 2>/dev/null)" || {
        echo "ERROR: mips-lexra-linux-musl-gcc not found on PATH" >&2
        return 1
    }
    prefix="$(cd "$(dirname "$gcc")/.." && pwd)"
    want="$(sh "${recipe}/recipe_fingerprint.sh")" || {
        echo "ERROR: cannot fingerprint the toolchain recipe in $recipe" >&2
        return 1
    }
    have="$(cat "${prefix}/.recipe-fingerprint" 2>/dev/null || true)"
    if [ "$have" = "$want" ]; then
        [ "${LEXRA_TOOLCHAIN_QUIET:-0}" = "1" ] || echo "Toolchain recipe: ${want} (matches ${prefix})"
        return 0
    fi
    if [ -z "$have" ]; then
        echo "WARNING: the Lexra toolchain at ${prefix} has no recipe fingerprint" >&2
        echo "  (built before fingerprinting): it cannot be matched with this tree's recipe." >&2
        echo "  Rebuild it to verify: LEXRA_REBUILD=1 toolchain/build_toolchain.sh" >&2
        if [ "${LEXRA_TOOLCHAIN_STRICT:-0}" = "1" ]; then
            echo "ERROR: LEXRA_TOOLCHAIN_STRICT=1 requires a fingerprinted toolchain" >&2
            return 1
        fi
        return 0
    fi
    echo "ERROR: the Lexra toolchain at ${prefix} was built from another recipe" >&2
    echo "  installed: ${have}" >&2
    echo "  this tree: ${want}" >&2
    echo "  Rebuild it: LEXRA_REBUILD=1 toolchain/build_toolchain.sh" >&2
    return 1
}
