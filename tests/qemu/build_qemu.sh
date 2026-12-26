#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build_qemu.sh — qemu-system-mips with the rtl8196e machine, into
# tests/qemu/qemu-src/build/ (or QEMU_SRC), by the build.sh of rtl8196e-qemu at
# qemu.pin (fetch_model.sh). Linux or macOS; it installs nothing (README.md
# lists the host packages). It refuses a tree patched for another revision:
# after a change of the pin, remove qemu-src/ first.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
model=$("$HERE/fetch_model.sh")
WIRE=0 PREPARE=0 QEMU_SRC=${QEMU_SRC:-$HERE/qemu-src} exec "$model/build.sh"
