#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# image_tag.sh [<repository root>]
#
# Print the tag of the build image (ci/image/Dockerfile) for this tree:
#
#   <toolchain>-<inputs>
#
#   toolchain  first 12 hex digits of the toolchain recipe fingerprint
#              (toolchain/recipe_fingerprint.sh): two images with the same
#              prefix carry the same Lexra toolchain
#   inputs     first 12 hex digits of a SHA-256 over every file the image is
#              built from — the Dockerfile and its ignore file, toolchain/
#              (documentation aside), the scripts that build QEMU and the I-MEM
#              cache tools, and the commit of rtl8196e-qemu they take
#              (tests/qemu/qemu.pin) — each listed by its relative path in C
#              collation order
#
# The tag depends on the content of those files only, not on where the tree
# is checked out or on its git history: a firmware computes it from the
# platform revision it pins and pulls that exact image. A published tag is
# never rebuilt or overwritten.
#
# INPUTS below and Dockerfile.dockerignore name the same files: change them
# together.
set -e
root=${1:-$(cd "$(dirname "$0")/../.." && pwd)}
INPUTS="ci/image/Dockerfile ci/image/Dockerfile.dockerignore toolchain
tests/qemu/build_qemu.sh tests/qemu/fetch_model.sh tests/qemu/qemu.pin
tests/qemu/icache/build.sh"
cd "$root"
for p in $INPUTS; do
    [ -e "$p" ] || { echo "image_tag.sh: no $p in $root" >&2; exit 1; }
done
toolchain=$(sh toolchain/recipe_fingerprint.sh toolchain | cut -c1-12)
# shellcheck disable=SC2086  # INPUTS is a list of paths without spaces
inputs=$(find $INPUTS -type f ! -name '*.md' | LC_ALL=C sort | while IFS= read -r f; do
    printf '%s  %s\n' "$(sha256sum < "$f" | cut -d' ' -f1)" "$f"
done | sha256sum | cut -c1-12)
echo "${toolchain}-${inputs}"
