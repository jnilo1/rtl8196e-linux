#!/bin/sh
# recipe_fingerprint.sh [<recipe dir>]
#
# Print the fingerprint of the Lexra toolchain recipe: a SHA-256 over the
# crosstool-NG version pin, the crosstool-NG config, the source archive
# digests and every GCC / binutils / musl patch, each listed by its relative
# path in C collation order. The
# recipe dir defaults to the directory of this script.
#
# build_toolchain.sh (native) and the Docker image write it into the installed
# prefix as .recipe-fingerprint; the builds that use the toolchain compare it
# with the recipe of the tree being built (rtl8196e-gateway:
# lib/lexra_toolchain.sh, before every Lexra build). The value does
# not depend on where the recipe is checked out (this tree, the Docker build
# context, another repository), only on its content.
set -e
recipe=${1:-$(cd "$(dirname "$0")" && pwd)}
for f in crosstool-ng.version crosstool-ng.config sources.sha512 patches; do
    [ -e "$recipe/$f" ] || { echo "recipe_fingerprint.sh: no $f in $recipe" >&2; exit 1; }
done
patches=$recipe/patches
{
    printf '%s  crosstool-ng.version\n' "$(sha256sum < "$recipe/crosstool-ng.version" | cut -d' ' -f1)"
    printf '%s  crosstool-ng.config\n' "$(sha256sum < "$recipe/crosstool-ng.config" | cut -d' ' -f1)"
    printf '%s  sources.sha512\n' "$(sha256sum < "$recipe/sources.sha512" | cut -d' ' -f1)"
    (cd "$patches" && find . -type f | LC_ALL=C sort | while IFS= read -r f; do
        printf '%s  patches/%s\n' "$(sha256sum < "$f" | cut -d' ' -f1)" "${f#./}"
    done)
} | sha256sum | cut -d' ' -f1
