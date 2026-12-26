#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build.sh — build what tests/qemu/run_tests.py boots, into $OUT (default tests/qemu/out):
#
#   vmlinux-on    6.18 kernel, reference config + kernel.config + CONFIG_RTL8196E_ETH_MULTI_IFACE=y
#   vmlinux-off   the same with the option off (the gateway's single interface)
#   n302r.dtb     dts/rtl8196e-totolink-n302r-plus.dts: eth0 = ports 1-4, eth1 = port 0
#   lidl.dtb      the platform's rtl8196e.dts: eth0 = port 4
#   initramfs.cpio  static BusyBox and init (a shell on ttyS0 and on TCP port 23)
#   dmem.elf      dmem/dmem.S: the D-MEM copy sequence of imem.S, bare-metal
#
# Linux host, with the Lexra toolchain found as kernel/build_kernel.sh finds it
# (on PATH, else TOOLCHAIN_DIR, else x-tools/mips-lexra-linux-musl), plus the
# host packages of README.md "Host requirements". The kernel trees go to
# BUILD_ROOT (default kernel/), as with build_kernel.sh.
#
#   KERNEL=<line>  kernel line (default 6.18)
#   SKIP_KERNEL=1  only the DTBs and the initramfs (kernels already built)
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
PLATFORM=$(cd "$HERE/../.." && pwd)
OUT=${OUT:-$HERE/out}
LINE=${KERNEL:-6.18}
X=mips-lexra-linux-musl
BUSYBOX=busybox-1.37.0
BUSYBOX_SHA256=3311dff32e746499f4df0d5df04d7eb396382d7e108bb9250e7b519b837043a4
command -v $X-gcc >/dev/null || export PATH="${TOOLCHAIN_DIR:-$PLATFORM/x-tools/$X}/bin:$PATH"
command -v $X-gcc >/dev/null || { echo "ERROR: $X-gcc not found (set TOOLCHAIN_DIR)" >&2; exit 1; }
BUILD_ROOT=${BUILD_ROOT:-$PLATFORM/kernel}
mkdir -p "$OUT" "$BUILD_ROOT"
OUT=$(cd "$OUT" && pwd)
BUILD_ROOT=$(cd "$BUILD_ROOT" && pwd)

# Kernels: build_kernel.sh copies KCONFIG_FILE only into a tree without .config
if [ "${SKIP_KERNEL:-0}" != 1 ]; then
  for opt in on off; do
    cfg=$OUT/kernel-$opt.config
    { grep -v '^#' "$HERE/kernel.config"
      [ $opt = on ] && echo "CONFIG_RTL8196E_ETH_MULTI_IFACE=y" || echo "# CONFIG_RTL8196E_ETH_MULTI_IFACE is not set"
    } > "$cfg.frag"
    # the reference config without the symbols the fragment sets, then the fragment
    syms=$(sed -n 's/^\(# \)\{0,1\}\(CONFIG_[A-Za-z0-9_]*\)[ =].*/\2/p' "$cfg.frag" | paste -sd'|' -)
    { grep -Ev "^(# )?($syms)[ =]" "$PLATFORM/kernel/configs/reference-$LINE.config"; cat "$cfg.frag"; } > "$cfg"
    rm "$cfg.frag"
    tree=$BUILD_ROOT/linux-$LINE-qemu-$opt-rtl8196e
    rm -f "$tree/.config"
    # These are empty-window references, even in a firmware build shell.
    IMEM_POLICY_DISABLE=1 TEXT_LAYOUT_DISABLE=1 IMEM_PROFILE=0 IMEM_EMPTY=0 \
    KERNEL=$LINE BOARD=lidl BUILD_TAG=qemu-$opt BUILD_ROOT=$BUILD_ROOT KCONFIG_FILE=$cfg \
      "$PLATFORM/kernel/build_kernel.sh" vmlinux
    for want in CONFIG_BLK_DEV_INITRD=y CONFIG_RTL8196E_ETH=y; do
      grep -qx "$want" "$tree/.config" || { echo "ERROR: $want lost in $tree/.config" >&2; exit 1; }
    done
    has=off
    grep -qx CONFIG_RTL8196E_ETH_MULTI_IFACE=y "$tree/.config" && has=on
    if [ $has != $opt ]; then
      echo "ERROR: CONFIG_RTL8196E_ETH_MULTI_IFACE is $has in $tree/.config, want $opt" >&2
      exit 1
    fi
    awk '$3 == "__iram" { lo=$1 } $3 == "__iram_tail" { hi=$1 }
         END { exit !(lo != "" && lo == hi) }' "$tree/System.map" || {
      echo "ERROR: expected an empty I-MEM window in $tree" >&2
      exit 1
    }
    cp "$tree/vmlinux" "$OUT/vmlinux-$opt"
  done
fi
tree=$BUILD_ROOT/linux-$LINE-qemu-on-rtl8196e
[ -x "$tree/scripts/dtc/dtc" ] || { echo "ERROR: no kernel tree at $tree (run without SKIP_KERNEL)" >&2; exit 1; }

# DTBs, preprocessed as the kernel's dtc_cpp rule does
dtb() {
  $X-gcc -E -nostdinc -undef -D__DTS__ -x assembler-with-cpp \
    -I "$tree/arch/mips/boot/dts/realtek" -I "$tree/include" -I "$tree/scripts/dtc/include-prefixes" \
    -o "$OUT/$2.dts.tmp" "$1"
  "$tree/scripts/dtc/dtc" -q -I dts -O dtb -o "$OUT/$2.dtb" "$OUT/$2.dts.tmp"
  rm "$OUT/$2.dts.tmp"
}
dtb "$HERE/dts/rtl8196e-totolink-n302r-plus.dts" n302r
dtb "$tree/arch/mips/boot/dts/realtek/rtl8196e.dts" lidl

# The D-MEM copy sequence of imem.S: a bare-metal program, no kernel (dmem/dmem.S)
$X-gcc -nostdlib -static -mno-abicalls -fno-pic -G0 -Wl,--build-id=none \
  -T "$HERE/dmem/dmem.ld" -o "$OUT/dmem.elf" "$HERE/dmem/dmem.S"

# BusyBox
SRC=$OUT/src
mkdir -p "$SRC"
TAR=$SRC/$BUSYBOX.tar.bz2
[ -s "$TAR" ] || curl -fsSL --retry 5 -o "$TAR" "https://busybox.net/downloads/$BUSYBOX.tar.bz2"
echo "$BUSYBOX_SHA256  $TAR" | sha256sum -c --quiet || { rm -f "$TAR"; exit 1; }
rm -rf "${SRC:?}/$BUSYBOX" && tar -C "$SRC" -xjf "$TAR"
(
  cd "$SRC/$BUSYBOX"
  make -s allnoconfig >/dev/null
  # allnoconfig writes "# CONFIG_X is not set"; flip them in place
  while read -r o; do
    sed -i "s/^# CONFIG_$o is not set/CONFIG_$o=y/" .config
  done < "$HERE/busybox.applets"
  sed -i "s/^CONFIG_SH_IS_NONE=y/# CONFIG_SH_IS_NONE is not set/" .config
  sed -i "s|^CONFIG_CROSS_COMPILER_PREFIX=.*|CONFIG_CROSS_COMPILER_PREFIX=\"$X-\"|" .config
  { yes "" || true; } | make -s oldconfig >/dev/null
  while read -r o; do
    grep -qx "CONFIG_$o=y" .config || { echo "ERROR: BusyBox lost CONFIG_$o" >&2; exit 1; }
  done < "$HERE/busybox.applets"
  make -s -j"$(nproc)" busybox busybox.links >/dev/null
  $X-strip busybox
)

# initramfs: gen_init_cpio needs no root for /dev/console; busybox.links names the applets
cc -O2 -o "$OUT/gen_init_cpio" "$tree/usr/gen_init_cpio.c"
{
  echo "dir /bin 755 0 0"
  echo "dir /dev 755 0 0"
  echo "dir /proc 755 0 0"
  echo "dir /sys 755 0 0"
  echo "nod /dev/console 600 0 0 c 5 1"
  echo "file /bin/busybox $SRC/$BUSYBOX/busybox 755 0 0"
  echo "file /init $HERE/init 755 0 0"
  sed -n 's|^/bin/\(.*\)|slink /bin/\1 busybox 777 0 0|p; s|^/sbin/\(.*\)|slink /bin/\1 busybox 777 0 0|p; s|^/usr/s\?bin/\(.*\)|slink /bin/\1 busybox 777 0 0|p' \
    "$SRC/$BUSYBOX/busybox.links"
} > "$OUT/initramfs.list"
"$OUT/gen_init_cpio" "$OUT/initramfs.list" > "$OUT/initramfs.cpio"
ls -l "$OUT"/vmlinux-on "$OUT"/vmlinux-off "$OUT"/n302r.dtb "$OUT"/lidl.dtb "$OUT"/initramfs.cpio "$OUT"/dmem.elf
