#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# fetch_model.sh — rtl8196e-qemu (the QEMU patches and the plugins) at the
# commit of qemu.pin, into tests/qemu/model/. Prints that directory. Nothing is
# downloaded when it already holds that commit. The build scripts here call it.
#
#   MODEL_SRC=<dir>  use this checkout of rtl8196e-qemu as it is, whatever
#                    qemu.pin says: to try a change of the model
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
if [ -n "${MODEL_SRC:-}" ]; then
  [ -x "$MODEL_SRC/plugins/build.sh" ] || { echo "ERROR: no rtl8196e-qemu in MODEL_SRC=$MODEL_SRC" >&2; exit 1; }
  (cd "$MODEL_SRC" && pwd)
  exit 0
fi
pin() { sed -n "s/^$1=//p" "$HERE/qemu.pin"; }
DIR=$HERE/model
COMMIT=$(pin commit)
[ -d "$DIR/.git" ] || git init -q "$DIR"
if [ "$(git -C "$DIR" rev-parse -q --verify HEAD || true)" != "$COMMIT" ]; then
  git -C "$DIR" fetch -q --depth 1 "$(pin url)" "$COMMIT"
  git -C "$DIR" -c advice.detachedHead=false checkout -q --detach "$COMMIT"
fi
if ! git -C "$DIR" diff --quiet HEAD --; then
  echo "ERROR: $DIR is modified. Remove it, or name your own checkout in MODEL_SRC." >&2
  exit 1
fi
echo "$DIR"
