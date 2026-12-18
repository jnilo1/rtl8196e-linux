#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=${QEMU_SRC:-$here/../qemu-src}
out=${OUT:-$here/../out}
mkdir -p "$out"
test -f "$src/include/plugins/qemu-plugin.h" || { echo "Run build_qemu.sh first or set QEMU_SRC" >&2; exit 1; }
"${CC:-cc}" -O3 -Wall -shared -fPIC -I "$src/include/plugins" "$here/icache.c" \
    $(pkg-config --cflags --libs glib-2.0 zlib) -o "$out/icache.so"
"${CXX:-c++}" -std=c++17 -O3 -Wall -Wextra "$here/replay.cpp" \
    $(pkg-config --cflags --libs zlib) -o "$out/icache-replay"
