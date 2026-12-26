# syntax=docker/dockerfile:1
# SPDX-License-Identifier: GPL-2.0-only
#
# Build image of rtl8196e-linux: what a CI job (here or in a firmware) needs to
# build the kernel and run the QEMU tests and the I-MEM replay campaign.
#
#   /opt/rtl8196e/x-tools/mips-lexra-linux-musl   Lexra toolchain, built from
#       toolchain/ by build_toolchain.sh (sources checked, recipe fingerprint
#       recorded in the prefix, as on a native host)
#   /opt/rtl8196e/bin/qemu-system-mips            tests/qemu/build_qemu.sh:
#       QEMU and the patches of rtl8196e-qemu at tests/qemu/qemu.pin
#       (rtl8196e machine, plugins on), fetched during the build
#   /opt/rtl8196e/kit/{icache.so,icache-replay}   tests/qemu/icache/build.sh,
#       from the same revision
#   /opt/rtl8196e/qemu-plugin/include/plugins     QEMU's plugin header, to
#       rebuild the cache tools from another checkout (QEMU_SRC)
#
# Host packages: README.md "Host requirements" (toolchain and kernel), the
# QEMU build dependencies of tests/qemu/README.md, and the host side of the
# replay campaign (ip, tc, iperf3, mksquashfs, a C++17 compiler with OpenMP
# and zlib, rootlesskit or unshare).
#
# Built from the repository root, with ci/image/Dockerfile.dockerignore:
#
#   docker buildx build -f ci/image/Dockerfile -t rtl8196e-linux-build:$(ci/image/image_tag.sh) .
#
# Published by .github/workflows/build-image.yml as
# ghcr.io/jnilo1/rtl8196e-linux-build:<ci/image/image_tag.sh>. Run it as the
# calling user so that files written to a bind-mounted tree keep their owner:
#
#   docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/src" -w /src <image> \
#       sh -c 'tests/qemu/build.sh && tests/qemu/run_tests.py'
#
# The base image is pinned by digest; the Ubuntu packages are whatever the
# archive serves on the day of the build. That is why a published tag is never
# rebuilt: the image under a tag is the one that passed the tests.

FROM ubuntu:24.04@sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential bison flex gawk texinfo help2man libtool-bin \
        autoconf automake pkg-config libncurses-dev python3 unzip file patch bzip2 \
        xz-utils wget curl ca-certificates rsync bc libssl-dev libelf-dev \
        git ninja-build libglib2.0-dev libslirp-dev python3-venv zlib1g-dev \
        iproute2 iperf3 squashfs-tools rootlesskit uidmap && \
    rm -rf /var/lib/apt/lists/*

# crosstool-NG refuses to build as root.
RUN useradd -m -s /bin/bash builder && \
    install -d -o builder -g builder -m 755 /opt/rtl8196e
USER builder

# Lexra toolchain. crosstool-NG is installed for this step only.
COPY --chown=builder:builder toolchain /opt/rtl8196e/src/toolchain
RUN PROJECT_ROOT=/opt/rtl8196e /opt/rtl8196e/src/toolchain/install_crosstool_ng.sh && \
    PROJECT_ROOT=/opt/rtl8196e /opt/rtl8196e/src/toolchain/build_toolchain.sh && \
    rm -rf /opt/rtl8196e/x-tools/crosstool-ng-* "$HOME/.crosstool-ng"

# Patched QEMU: keep the binary and the plugin header, drop the tree.
COPY --chown=builder:builder tests/qemu/qemu.pin tests/qemu/fetch_model.sh \
    tests/qemu/build_qemu.sh /opt/rtl8196e/src/qemu/
RUN QEMU_SRC=/opt/rtl8196e/qemu-src /opt/rtl8196e/src/qemu/build_qemu.sh && \
    install -D -m 755 /opt/rtl8196e/qemu-src/build/qemu-system-mips /opt/rtl8196e/bin/qemu-system-mips && \
    mkdir -p /opt/rtl8196e/qemu-plugin/include && \
    cp -r /opt/rtl8196e/qemu-src/include/plugins /opt/rtl8196e/qemu-plugin/include/ && \
    rm -rf /opt/rtl8196e/qemu-src

# I-MEM cache tools (plugin and replay).
COPY --chown=builder:builder tests/qemu/icache/build.sh /opt/rtl8196e/src/qemu/icache/
RUN QEMU_SRC=/opt/rtl8196e/qemu-plugin OUT=/opt/rtl8196e/kit /opt/rtl8196e/src/qemu/icache/build.sh

ENV PATH=/opt/rtl8196e/x-tools/mips-lexra-linux-musl/bin:/opt/rtl8196e/bin:$PATH \
    QEMU=/opt/rtl8196e/bin/qemu-system-mips \
    QEMU_KIT=/opt/rtl8196e/kit

RUN mips-lexra-linux-musl-gcc --version | sed -n 1p && \
    cat /opt/rtl8196e/x-tools/mips-lexra-linux-musl/.recipe-fingerprint && \
    qemu-system-mips -machine help | grep -w rtl8196e && \
    test -x /opt/rtl8196e/kit/icache-replay && test -f /opt/rtl8196e/kit/icache.so

WORKDIR /src
