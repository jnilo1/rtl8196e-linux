#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build.sh — what nat.py and calibrate.py run, into $OUT (default tests/qemu/nat/out).
# Run tests/qemu/build_qemu.sh and tests/qemu/build.sh first.
#
#   qemu-src/     the patched QEMU of tests/qemu plus patches/, in a tree of its own
#   cost.so       the cost plugin
#   vmlinux-nat   reference config + nat.config, with the I-MEM policy IMEM_POLICY
#   n302r.dtb     eth0 = ports 1-4, eth1 = port 0
#   nat.cpio      BusyBox, a static nft, feat and the rules
#   soak          the spare-CPU loop of calibrate.py
#
#   KERNEL=<line>       kernel line (default 6.18)
#   IMEM_POLICY=<file>  I-MEM policy of the kernel (default: none, an empty window)
#   QEMU_SRC, BASE_OUT  where tests/qemu/build_qemu.sh and build.sh wrote
#   SKIP_KERNEL=1       keep the kernel already built
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
PLATFORM=$(cd "$HERE/../../.." && pwd)
OUT=${OUT:-$HERE/out}
QEMU_SRC=${QEMU_SRC:-$HERE/../qemu-src}
BASE_OUT=${BASE_OUT:-$HERE/../out}
LINE=${KERNEL:-6.18}
X=mips-lexra-linux-musl
command -v $X-gcc >/dev/null || export PATH="${TOOLCHAIN_DIR:-$PLATFORM/x-tools/$X}/bin:$PATH"
command -v $X-gcc >/dev/null || { echo "ERROR: $X-gcc not found (set TOOLCHAIN_DIR)" >&2; exit 1; }
for f in gen_init_cpio n302r.dtb initramfs.list; do
  [ -s "$BASE_OUT/$f" ] || { echo "ERROR: no $BASE_OUT/$f (run tests/qemu/build.sh)" >&2; exit 1; }
done
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
BUILD_ROOT=${BUILD_ROOT:-$PLATFORM/kernel}
jobs=$(nproc)

# QEMU
TREE=0ec8d6ef3460654029d32a6873106833969f1b5e       # as in ../build_qemu.sh
Q=$OUT/qemu-src
want=$(cat "$HERE"/patches/*.patch | sha256sum)
if [ "$(cat "$OUT/qemu.stamp" 2>/dev/null)" != "$want" ]; then
  rm -rf "$Q"
  git clone -q "$QEMU_SRC" "$Q"
  git -C "$Q" log --format='%H %T' | awk -v t=$TREE '$2 == t && !n++ { print $1 }' > "$OUT/base"
  [ -s "$OUT/base" ] || { echo "ERROR: $QEMU_SRC does not hold the tree $TREE" >&2; exit 1; }
  git -C "$Q" checkout -q --detach "$(cat "$OUT/base")"
  git -C "$Q" -c user.name=build -c user.email=build@localhost am -q "$HERE"/patches/*.patch
  # the subprojects ./configure would download are in the first tree
  for d in "$QEMU_SRC"/subprojects/*/; do
    [ -e "$Q/subprojects/$(basename "$d")" ] || cp -a "$d" "$Q/subprojects/"
  done
  (cd "$Q" && ./configure --target-list=mips-softmmu --enable-plugins --enable-slirp \
    --disable-docs --disable-werror --disable-sdl --disable-gtk --disable-vnc --disable-tools \
    --disable-guest-agent >/dev/null)
  echo "$want" > "$OUT/qemu.stamp"
fi
make -C "$Q/build" -j"$jobs" qemu-system-mips >/dev/null
# shellcheck disable=SC2046  # pkg-config prints several words
cc -O2 -Wall -shared -fPIC -o "$OUT/cost.so" "$HERE/cost.c" -I "$Q/include/plugins" \
  $(pkg-config --cflags glib-2.0)

# Kernel
if [ "${SKIP_KERNEL:-0}" != 1 ]; then
  syms=$(sed -n 's/^\(CONFIG_[A-Za-z0-9_]*\)=.*/\1/p' "$HERE/nat.config" | paste -sd'|' -)
  { grep -Ev "^(# )?($syms)[ =]" "$PLATFORM/kernel/configs/reference-$LINE.config"
    grep -v '^#' "$HERE/nat.config"; } > "$OUT/kernel.config"
  tree=$BUILD_ROOT/linux-$LINE-qemu-nat-rtl8196e
  rm -f "$tree/.config"
  if [ -n "${IMEM_POLICY:-}" ]; then export IMEM_POLICY; else export IMEM_POLICY_DISABLE=1; fi
  TEXT_LAYOUT_DISABLE=1 IMEM_PROFILE=0 IMEM_EMPTY=0 KERNEL=$LINE BOARD=lidl BUILD_TAG=qemu-nat \
    BUILD_ROOT=$BUILD_ROOT KCONFIG_FILE=$OUT/kernel.config "$PLATFORM/kernel/build_kernel.sh" vmlinux
  while read -r o; do
    grep -qx "$o" "$tree/.config" || { echo "ERROR: $o lost in $tree/.config" >&2; exit 1; }
  done < <(grep '^CONFIG' "$HERE/nat.config")
  cp "$tree/vmlinux" "$OUT/vmlinux-nat"
fi
cp "$BASE_OUT/n302r.dtb" "$OUT/"

# nft, static
SRC=$OUT/src P=$OUT/sysroot
mkdir -p "$SRC"
fetch() { # path sha256
  local f=$SRC/${1##*/} d
  [ -s "$f" ] || curl -fsSL --retry 5 -o "$f" "https://www.netfilter.org/pub/$1"
  echo "$2  $f" | sha256sum -c --quiet || { rm -f "$f"; exit 1; }
  d=${f%.tar.*}
  rm -rf "$d" && mkdir "$d" && tar -C "$d" --strip-components=1 -xf "$f"
}
lib() { # directory [configure options]
  local d=$SRC/$1; shift
  (cd "$d" && PKG_CONFIG_LIBDIR=$P/lib/pkgconfig ./configure --host=$X --prefix="$P" \
    --enable-static --disable-shared -q "$@" && make -s -j"$jobs" $MAKEARGS) >"$d.log" 2>&1 ||
    { tail -20 "$d.log" >&2; exit 1; }
}
if [ ! -s "$OUT/nft" ]; then
  fetch libmnl/libmnl-1.0.5.tar.bz2 274b9b919ef3152bfb3da3a13c950dd60d6e2bcd54230ffeca298d03b40d0525
  fetch libnftnl/libnftnl-1.3.2.tar.xz c97abc3409f8fa396b4462b2bb7f147a3a47a4ddc97cfa0b2f18890c9cfde8b0
  fetch nftables/nftables-1.1.7.tar.xz a6fbf060d8d4fff001517a2b94f356bb4366bfbf0ba366366f9d27cc38caa58f
  MAKEARGS=install lib libmnl-1.0.5
  MAKEARGS=install lib libnftnl-1.3.2
  MAKEARGS="LDFLAGS=-all-static" lib nftables-1.1.7 --with-mini-gmp --without-cli \
    --disable-man-doc --disable-debug LDFLAGS="-L$P/lib"
  $X-strip "$SRC/nftables-1.1.7/src/nft" -o "$OUT/nft"
fi

# The rest of the guest
$X-gcc -O2 -static -s -o "$OUT/feat" "$HERE/guest/feat.c"
$X-gcc -O2 -static -o "$OUT/soak" "$HERE/guest/soak.c"
sed 's/ #offload$//' "$HERE/guest/fw4.nft" > "$OUT/fw1.nft"
sed '/ #offload$/d' "$HERE/guest/fw4.nft" > "$OUT/fw0.nft"
{ grep -v '^file /init ' "$BASE_OUT/initramfs.list"
  echo "file /init $HERE/guest/init-nat 755 0 0"
  echo "file /bin/nft $OUT/nft 755 0 0"
  echo "file /bin/feat $OUT/feat 755 0 0"
  echo "file /fw0.nft $OUT/fw0.nft 644 0 0"
  echo "file /fw1.nft $OUT/fw1.nft 644 0 0"
} > "$OUT/nat.list"
"$BASE_OUT/gen_init_cpio" "$OUT/nat.list" > "$OUT/nat.cpio"
ls -l "$OUT"/cost.so "$OUT"/vmlinux-nat "$OUT"/nat.cpio "$OUT"/soak
