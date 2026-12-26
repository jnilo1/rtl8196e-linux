#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build.sh — the plugins and the replay of rtl8196e-qemu at ../qemu.pin, into
# $OUT (default tests/qemu/out): icache.so, dcache.so, cost.so, icache-replay.
# QEMU_SRC holds QEMU's plugin header (default tests/qemu/qemu-src).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
model=$("$here/../fetch_model.sh")
QEMU_SRC=${QEMU_SRC:-$here/../qemu-src} OUT=${OUT:-$here/../out} exec "$model/plugins/build.sh"
