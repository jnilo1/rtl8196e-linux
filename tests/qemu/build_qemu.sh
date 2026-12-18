#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build_qemu.sh — qemu-system-mips with the rtl8196e machine, into
# tests/qemu/qemu-src/build/ (or QEMU_SRC): QEMU v11.1.4 plus the patches in
# tests/qemu/qemu/, applied in name order. Linux or macOS; it installs nothing
# (README.md lists the host packages).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${QEMU_SRC:-$HERE/qemu-src}
TAG=v11.1.4
COMMIT=d82d183997549b1c62836a19621dad1cb48fbaf5   # what TAG named when the patches were tested
if [ ! -d "$SRC/.git" ]; then
  git clone -q --depth 1 -b $TAG https://gitlab.com/qemu-project/qemu.git "$SRC"
  got=$(git -C "$SRC" rev-parse HEAD)
  if [ "$got" != $COMMIT ]; then
    echo "ERROR: $TAG is $got, not $COMMIT; remove $SRC and check the tag" >&2
    exit 1
  fi
  git -C "$SRC" -c user.name=build -c user.email=build@localhost am -q "$HERE"/qemu/*.patch
fi
cd "$SRC"
# A failed clone or git am can leave .git present on the next invocation.
TREE=989d879eb910a2ca6ebb3237f9d54bb60b61b3cd
if [ "$(git rev-parse HEAD^{tree})" != "$TREE" ] || ! git diff --quiet HEAD --; then
  echo "ERROR: expected the clean patched QEMU tree $TREE. Set QEMU_SRC to a fresh directory." >&2
  exit 1
fi
[ -f build/build.ninja ] || ./configure --target-list=mips-softmmu --enable-plugins --enable-slirp --disable-docs \
  --disable-werror --disable-cocoa --disable-sdl --disable-gtk --disable-vnc --disable-tools \
  --disable-guest-agent >/dev/null
jobs=$( (nproc || sysctl -n hw.ncpu) 2>/dev/null)
make -C build -j"$jobs" qemu-system-mips >/dev/null
echo "built $SRC/build/qemu-system-mips"
