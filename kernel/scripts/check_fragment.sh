#!/bin/bash
# check_fragment.sh <patched-tree> [--build]
#
# Prove that configs/rtl8196e.config is enough to target the RTL8196E:
# start from allnoconfig, merge the fragment with merge_config.sh, run
# olddefconfig, then check that every fragment symbol survived and that the
# platform symbols the SoC must select are set. With --build, also compile
# vmlinux from that minimal config.
#
# <patched-tree> is a kernel tree with this port's patches and files applied
# (build_kernel.sh leaves one in kernel/linux-<line>-rtl8196e). It is only
# read: the check builds out of tree, in a temporary directory, which needs
# the source tree to be clean (no in-tree build). Pass a pristine copy
# (vanilla + patches + overlay) when the tree has been built in place.
#
#   TOOLCHAIN_DIR=<prefix>   Lexra toolchain if mips-lexra-linux-musl-gcc
#                            is not on PATH (default: <repo>/x-tools/...)
#   KEEP=1                   keep the output directory and print its path
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
KERNEL_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
FRAGMENT="${KERNEL_DIR}/configs/rtl8196e.config"
TREE="${1:?usage: check_fragment.sh <patched-tree> [--build]}"
BUILD="${2:-}"
TREE="$(cd "$TREE" && pwd)"

TOOLCHAIN_DIR="${TOOLCHAIN_DIR:-$(cd "${KERNEL_DIR}/.." && pwd)/x-tools/mips-lexra-linux-musl}"
command -v mips-lexra-linux-musl-gcc >/dev/null 2>&1 || export PATH="${TOOLCHAIN_DIR}/bin:${PATH}"
command -v mips-lexra-linux-musl-gcc >/dev/null 2>&1 || {
    echo "ERROR: mips-lexra-linux-musl-gcc not found (set TOOLCHAIN_DIR)" >&2; exit 1; }

[ -f "$TREE/arch/mips/realtek/Kconfig" ] || {
    echo "ERROR: $TREE is not a patched RTL8196E tree (no arch/mips/realtek/Kconfig)" >&2; exit 1; }

OUT="$(mktemp -d)"
[ "${KEEP:-0}" = "1" ] && echo "Output directory: $OUT" || trap 'rm -rf "$OUT"' EXIT
MK=(make -s -C "$TREE" O="$OUT" ARCH=mips CROSS_COMPILE=mips-lexra-linux-musl-)

"${MK[@]}" allnoconfig
(cd "$OUT" && "$TREE/scripts/kconfig/merge_config.sh" -m -O "$OUT" "$OUT/.config" "$FRAGMENT" >/dev/null)
"${MK[@]}" olddefconfig

fail=0
check() {   # check <SYMBOL> <expected value> <why>
    local got
    got="$(grep -E "^CONFIG_$1=" "$OUT/.config" | cut -d= -f2- || true)"
    if [ "$got" = "$2" ]; then
        printf '  ok    CONFIG_%-26s = %s   (%s)\n' "$1" "$got" "$3"
    else
        printf '  FAIL  CONFIG_%-26s = %s, expected %s   (%s)\n' "$1" "${got:-unset}" "$2" "$3"
        fail=1
    fi
}

echo "Fragment symbols after olddefconfig:"
while IFS='=' read -r sym val; do
    check "${sym#CONFIG_}" "$val" "fragment"
done < <(grep -E '^CONFIG_' "$FRAGMENT")

echo "Platform symbols the fragment must bring in:"
check DMA_NONCOHERENT        y "REALTEK: non-coherent L1, manual cache ops"
check IRQ_MIPS_CPU           y "REALTEK"
check USE_OF                 y "REALTEK: devicetree"
check SYS_HAS_EARLY_PRINTK   y "REALTEK"
check RTL819X_INTC           y "SOC_RTL8196E: interrupt controller"
check CLKSRC_RTL819X         y "SOC_RTL8196E: clocksource / clockevent"
check SYS_HAS_CPU_RLX4181    y "SOC_RTL8196E"
check SYS_SUPPORTS_ZBOOT     y "SOC_RTL8196E"
check CPU_R3K_TLB            y "CPU_RLX4181"

if [ "$fail" -ne 0 ]; then
    echo "RESULT: FAIL — the fragment does not yield the platform" >&2
    exit 1
fi

if [ "$BUILD" = "--build" ]; then
    echo "Building vmlinux from the minimal config..."
    "${MK[@]}" -j"$(nproc)" vmlinux
    ls -l "$OUT/vmlinux" | awk '{print "  vmlinux " $5 " bytes"}'
fi
echo "RESULT: OK"
