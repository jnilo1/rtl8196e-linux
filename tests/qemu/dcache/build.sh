#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build.sh — the D-cache plugin and its self-test program, into $OUT (default
# tests/qemu/out): dcache.so (host) and dcache-pattern.elf (Lexra toolchain).
# QEMU_SRC holds QEMU's plugin header (default tests/qemu/qemu-src), as for
# icache/build.sh.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=${QEMU_SRC:-$here/../qemu-src}
out=${OUT:-$here/../out}
X=mips-lexra-linux-musl
mkdir -p "$out"
test -f "$src/include/plugins/qemu-plugin.h" || { echo "Run build_qemu.sh first or set QEMU_SRC" >&2; exit 1; }
command -v $X-gcc >/dev/null || { echo "ERROR: $X-gcc not found on PATH" >&2; exit 1; }
"${CC:-cc}" -O3 -Wall -shared -fPIC -I "$src/include/plugins" "$here/dcache.c" \
    $(pkg-config --cflags --libs glib-2.0) -o "$out/dcache.so"
$X-gcc -nostdlib -static -mno-abicalls -fno-pic -G0 -Wl,--build-id=none \
    -T "$here/../dmem/dmem.ld" -o "$out/dcache-pattern.elf" "$here/pattern.S"
