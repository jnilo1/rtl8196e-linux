# rtl8196e-linux

Linux platform support for the Realtek RTL8196E SoC (Lexra RLX4181 core, 400 MHz, non-coherent DMA): the patched Lexra toolchain recipe and the kernel port — architecture patches, from-scratch drivers and board devicetrees.

The port was developed in [rtl8196e-gateway](https://github.com/jnilo1/rtl8196e-gateway) and imported from its public release v4.8.2 (commit `b02ce075de5a676a912035a248c7df552f08e784`). This repository holds what any RTL8196E firmware needs; each firmware keeps its own kernel configuration, I-MEM policies, images and test benches.

Two kernel lines: Linux 6.18 (long-term) and 7.3. Consumers: [rtl8196e-gateway](https://github.com/jnilo1/rtl8196e-gateway).

## Layout

```
toolchain/                 Lexra toolchain recipe: crosstool-NG pin and config,
                           source digests, Alpine + Lexra patches, build scripts
kernel/
  lines.tsv                supported kernel lines (line, exact version, kernel.org dir)
  build_kernel.sh          fetch, patch, overlay, configure, build, package
  lint_patches.sh          from-clean dry run of a line's patch set
  patches-<line>/          patches against the vanilla kernel, applied in name order
  files-<line>/            overlay synced into the tree: arch/mips/realtek, drivers, DTS
  configs/                 reference configuration per line
  imem/                    I-MEM placement tools (policies belong to each firmware)
  scripts/                 maintenance tools (extract_patches.sh)
docs/                      ARCHITECTURE.md: the SoC and its core, with the evidence for each fact;
                           CONFIGURATION.md: every option of the port;
                           PORTING.md: what carries over to a new kernel line, how to debug a port
CHANGELOG.md               what each release changes, and what is not released yet
tests/qemu/                QEMU Ethernet regression tests and optional I-cache replay
ci/image/                  build image: toolchain, patched QEMU, cache tools (ghcr)
ci/watch/                  kernel watch: new kernel.org releases, CVEs on compiled files
ci/bump/                   kernel bump: move the lines to new point releases, PATCH release
```

## Toolchain

The RLX4181 is not a stock MIPS core: it is a MIPS I class core without
`sync` or 64-bit instructions, and it has Lexra-specific instructions. It does execute the unaligned
load/store instructions (`lwl`/`lwr`/`swl`/`swr`), which the toolchain leaves
enabled. The kernel and everything that runs on the SoC are built with
`mips-lexra-linux-musl`, a GCC / binutils / musl toolchain patched for Lexra.
A stock `mips-linux-gnu-gcc` emits instructions this core does not have.

Where each part comes from:

| Part | Source of truth | Role |
|---|---|---|
| Versions of binutils, GCC, musl | Alpine Linux edge (`aports` `main/<package>/APKBUILD`) | binutils 2.45.1, GCC 15.2.0, musl 1.2.6 |
| Source archives | The upstream release archives, the ones Alpine itself builds from; their SHA-512 are Alpine's (`sources.sha512`) | Checked before anything is built |
| Downstream patches | Alpine's patches for each package, filtered for MIPS / musl (`patches/<pkg>/<ver>/0NN-alpine-*`) | Applied first |
| Lexra support | This repository (`600-Lexra.patch`, `970-Lexra.patch`, `900-Lexra.patch`) | Applied last, on top of the Alpine-patched sources |
| Kernel headers | kernel.org, Linux 6.16 (digest from kernel.org's `sha256sums.asc`) | Userspace ABI headers only; independent of the kernel lines built here |

crosstool-NG is only the orchestrator: it downloads the archives, applies the
patches, builds the cross toolchain in the right order (binutils, a first GCC,
musl, the final GCC) and installs it as `x-tools/mips-lexra-linux-musl/`. Its
own bundled patches are not used (`CT_PATCH_ORDER="local"`), and its release is
pinned (`crosstool-ng.version`, tarball checked against `crosstool-ng.sha256`):
`toolchain/install_crosstool_ng.sh` installs that release, without root, into
`x-tools/crosstool-ng-<version>/`, where `build_toolchain.sh` looks first.
The versions in `crosstool-ng.config` are set by hand to Alpine's, which are
not always in crosstool-NG's own tables.

`toolchain/build_toolchain.sh` builds in two passes. The first only downloads;
`verify_sources.sh` then checks the archives crosstool-NG has no digest for
against `sources.sha512`, and fails on any archive nobody can verify. The second
pass builds with downloads forbidden, from the checked archives only, and with
the recipe's patches read in place (never copied to `~/.crosstool-ng`).

The installed toolchain records the fingerprint of the recipe it was built from
(`recipe_fingerprint.sh`: crosstool-NG pin, config, source digests, patches) in
`x-tools/mips-lexra-linux-musl/.recipe-fingerprint`. `kernel/build_kernel.sh`
compares it with this tree's recipe through `toolchain/lexra_toolchain.sh`:
a toolchain built from another recipe — a patch changed with the same GCC
version, for instance — is refused, and one built before fingerprinting gets a
warning (an error with `LEXRA_TOOLCHAIN_STRICT=1`). `build_toolchain.sh` reuses
a matching toolchain, and rebuilds a different one only with `LEXRA_REBUILD=1`,
moving the old prefix aside.

Do not run `ct-ng menuconfig` or `olddefconfig` on `crosstool-ng.config`: the
"local patches only" choice depends on `CT_EXPERIMENTAL`, which is off, so
crosstool-NG silently switches back to its bundled patches (no Lexra support)
and resets the versions to the ones it knows. Edit the file by hand; when the
versions change, update `sources.sha512` and the patch directories with them.
`toolchain/TOOLCHAIN_UPDATE.md` describes how a rebase on Alpine is done.

## Host requirements

A Linux host (checked on x86-64). On Debian or Ubuntu, crosstool-NG, the
toolchain build and the kernel build need:

```bash
sudo apt-get install build-essential bison flex gawk texinfo help2man libtool-bin \
    autoconf automake pkg-config libncurses-dev python3 unzip file patch bzip2 \
    xz-utils wget curl ca-certificates rsync bc libssl-dev libelf-dev
```

This list is checked by building crosstool-NG, the toolchain and the default
kernel line in a fresh `ubuntu:22.04` container with only these packages
(`--no-install-recommends`), as an unprivileged user. crosstool-NG refuses to
build as root. Nothing in this repository installs host packages; a firmware's
own setup script may.

The QEMU tests (`tests/qemu/`) are optional; only they need QEMU's build
dependencies: `ninja-build pkg-config libglib2.0-dev libslirp-dev python3-venv`.

## Build image

`ci/image/Dockerfile` puts all of the above in one image, for CI jobs here and in
the firmwares: the Lexra toolchain built from `toolchain/` (sources checked, recipe
fingerprint recorded), `qemu-system-mips` and the cache tools (`QEMU_KIT`) of
[rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu) at `tests/qemu/qemu.pin`, and the host side of the I-MEM replay
campaign (`ip`, `tc`, `iperf3`, `mksquashfs`, OpenMP, `rootlesskit`). It installs
packages inside the image only, never on a host.

The image is published as `ghcr.io/jnilo1/rtl8196e-linux-build:<tag>` by
`.github/workflows/build-image.yml`, after it has built the QEMU test kernels and
passed `tests/qemu/run_tests.py`. The tag is printed by `ci/image/image_tag.sh`:
the first 12 digits of the toolchain recipe fingerprint, then 12 digits of a hash of
every file the image is built from. It depends on content only, so a firmware
computes it from the platform revision it pins and gets that exact image. A
published tag is never rebuilt or overwritten.

```bash
image=ghcr.io/jnilo1/rtl8196e-linux-build:$(ci/image/image_tag.sh)
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/src" -w /src "$image" \
    sh -c 'tests/qemu/build.sh && tests/qemu/run_tests.py'
```

## Kernel watch

`.github/workflows/kernel-watch.yml` checks kernel.org every hour for a new
point release of each line in `kernel/lines.tsv` (`releases.json`, a few
seconds). When a series has a new release or reaches end of life, it builds
the reference configuration of every line still behind, at its pinned version,
in the build image, and lists the files it compiles (`ci/watch/kernel_deps.py`).
`ci/watch/kernel_watch.py` then crosses them with the kernel CNA records
(kernel.org `vulns.git`): the CVEs fixed since the pinned version that touch a
compiled file, network stack first.

The report is a single issue labelled `kernel-watch`, rewritten in place. A
comment mentioning the owner, which GitHub mails, is posted only for a new
release or an end of life; a bump that catches up rewrites the report without
one. The watch changes no file. A new release of the long-term line (the first
row of `lines.tsv`) also starts the kernel bump below, once kernel.org's
`sha256sums.asc` names the tarballs: they are announced before they are listed
there. If the bump fails before it has tried the patches, the next check starts
it again, three times in all. When the tries are used up, or a tarball is still
not listed after a day, the watch opens an issue labelled `kernel-bump`.
`python3 ci/watch/test_kernel_watch.py` tests these rules offline.

## Kernel bump

`.github/workflows/kernel-bump.yml` moves the lines to their latest point
release and publishes the PATCH release that carries them. The long-term line
leads; the other lines come along when they can and never hold it back.

1. `ci/bump/prepare.sh` tries every patch set on the new release
   (`ci/bump/kernel_bump.py refresh`, tarball checked against kernel.org's
   `sha256sums.asc`). A patch that applies only with an offset or fuzz is
   rewritten as the diff of its one file, and the rewritten set must apply with
   neither and give the same files. The bump commit (`lines.tsv`, the rewritten
   patches, a `CHANGELOG.md` section) goes to the branch `ci/kernel-bump`.
2. For each line that moves, in the build image: `kernel/lint_patches.sh`, the
   reference configuration built for every board, `tests/qemu`.
3. `ci/bump/publish.sh`, after green checks only:

| Patches on the new release | Result |
|---|---|
| all apply unchanged | `main` fast-forwards to the bump, tag `vX.Y.Z+1` ("Linux 6.18.70, 7.3.10"), GitHub release from the `CHANGELOG.md` section, `main` merged into `dev` |
| some rewritten (offset) | pull request to `main`; merging it tags and releases the same way |
| some rewritten (fuzz) | draft pull request: the rewritten hunks need review |
| a hunk does not apply | issue (label `kernel-bump`) for that line; a rejected long-term line stops the bump |
| checks fail | issue, nothing published |

A bump starts only from a tagged `main`, so a release made by the workflow
holds nothing but kernel point releases. The merge into `dev` keeps `dev`'s
`CHANGELOG.md` and inserts the release section into it, then checks that
`dev`'s patch sets still apply to the new versions before pushing.

## QEMU and I-MEM placement

[Run the Ethernet tests](tests/qemu/README.md) to boot the platform directly
with a test devicetree and BusyBox initramfs. The emulator is
[rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu), at the commit that
`tests/qemu/qemu.pin` names. Both reference kernels use
**0 bytes of I-MEM**. The build checks that `__iram == __iram_tail`.

[Record and replay a workload](tests/qemu/icache/README.md) to compare a
firmware-supplied policy with the empty reference. The optional TCG plugin
models L1 instruction-cache misses. It needs a C++17 compiler for the replay
tool and zlib development headers. The firmware maintains its own policies
and measures throughput on hardware.

## Building

```bash
toolchain/install_crosstool_ng.sh     # crosstool-NG 1.29.0 into x-tools/crosstool-ng-1.29.0 (no root)
toolchain/build_toolchain.sh          # installs x-tools/mips-lexra-linux-musl
kernel/build_kernel.sh                # default line, board lidl, reference config
KERNEL=7.3 BOARD=sengled-e39-g8c kernel/build_kernel.sh
kernel/lint_patches.sh                # check the patch set against a pristine tree
kernel/scripts/check_fragment.sh <patched tree> --build   # configs/rtl8196e.config is enough
```

A firmware builds from its own kernel configuration. `kernel/configs/rtl8196e.config`
is the minimum it must contain to target this SoC (`CONFIG_REALTEK`,
`CONFIG_SOC_RTL8196E`, `CONFIG_CPU_RLX4181`, `CONFIG_CPU_BIG_ENDIAN`); merge it
over any base with `scripts/kconfig/merge_config.sh`, then `olddefconfig`.
[docs/CONFIGURATION.md](docs/CONFIGURATION.md) lists every option of the port,
with its default and the value to use.

Without `CVIMG`, the build stops at `vmlinuz.bin`. A firmware passes its own settings through the environment; `kernel/build_kernel.sh --help` lists them: `KCONFIG_FILE`, `IMEM_POLICY_DIR`, `TEXT_LAYOUT_ROOT`, `TOOLCHAIN_DIR`, `CVIMG`, `LOCALVERSION_BASE`, `BUILD_ROOT`, `IMAGE_OUT`. The platform places nothing in the on-chip I-MEM by itself: a firmware fills it with its own policy (`IMEM_POLICY_DIR`, tools in `kernel/imem/`), and without one the window stays empty.

## Adding a kernel line

Add `kernel/patches-<line>/`, `kernel/files-<line>/` and `kernel/configs/reference-<line>.config`, then one row in `kernel/lines.tsv`. Both scripts read that table and nothing else.

## Versioning

Releases are tagged `vMAJOR.MINOR.PATCH`, independently of the firmwares that use the
platform. The version describes what a consumer relies on: the environment interface
of `kernel/build_kernel.sh`, the format of `kernel/lines.tsv`, the symbols of
`kernel/configs/rtl8196e.config`, the devicetree bindings and compatibles, and the set
of kernel lines.

- **MAJOR**: a change a consumer must adapt to — a variable renamed or removed, a
  binding changed incompatibly, a long-term kernel line retired.
- **MINOR**: something added that breaks nothing — a kernel line, a board, a driver or
  a driver feature, a patch that brings a feature, an optional build variable or
  I-MEM tool, a toolchain update (consumers rebuild their toolchain).
- **PATCH**: a change a consumer takes by moving its pin and nothing else — a new
  point release of a kernel line, a fix (in a driver or elsewhere), a patch
  regenerated without a change of content, documentation.

What decides the level is the nature of the change, not where it lands: a driver fix
is a PATCH, a new driver feature a MINOR. A driver's own version (`rcN`, see its
`DESIGN.md`) is a separate numbering.

Of the kernel lines, only one on a kernel.org long-term series (6.18 today) is part of
the interface the version describes. A line that follows the latest stable series (7.3
today) is not: replacing it with the next series, when it reaches end of life, is a
MINOR, and a consumer that builds it adapts at that point.

The number does not name the kernels it carries. From v1.4.0 on, the tag message and
the GitHub release title name them (`git tag -n`: `v1.4.0  Linux 6.18.68, 7.3.9`);
`kernel/lines.tsv` at the tagged commit is the reference.

The maintainer tags releases, except a PATCH that only moves kernel lines to
new point releases: `.github/workflows/kernel-bump.yml` tags and publishes
that one (see "Kernel bump").

A firmware pins an exact commit (rtl8196e-gateway: `platform.pin`) and names the tag it
corresponds to. v1.0.0 is the port of rtl8196e-gateway v4.8.2 with the 6.18.66 and
7.3.7 lines. Up to v1.3.0 these rules ranked a new point release as a MINOR; it is a
PATCH from then on.

## Licensing

The repository as a whole is distributed under the GNU General Public License version 2
only (`LICENSE`), the license of the kernel it extends. Files with an SPDX header keep
the license it names. The toolchain patches follow the licenses of the projects they
patch (binutils, GCC, musl).
