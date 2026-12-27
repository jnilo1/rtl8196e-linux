# Changelog — rtl8196e-linux

All notable changes to the RTL8196E platform (Lexra toolchain recipe and Linux
port) are documented here. Versions follow README.md, "Versioning": semantic, on
the interface a consuming firmware relies on. Each entry names the kernel
point releases it carries; driver versions are those of the driver's own
`DESIGN.md`.

---

## [Unreleased]

### Fixed

- Kernel bump: the notes of an automatic release have one line per paragraph. They
  copied the line wraps of this file, which GitHub shows as line breaks.

## [1.6.0] - 2026-12-27

Linux 6.18.71 and 7.3.11, as in v1.5.1. The toolchain recipe changes
(fingerprint `18e53922`): rebuild the toolchain, then the userland. Programs
built with the toolchain of v1.5.0 or v1.5.1 can crash; see "Fixed".

### Changed

- The QEMU patches and the plugins move to
  [rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu). `tests/qemu/qemu.pin` names the
  commit used here, v1.0.0, and the build scripts fetch it: they need the network the first
  time. The commands and the files they write stay the same, except that `nat/build.sh`
  no longer needs `build_qemu.sh` first.
  - Removed: `tests/qemu/qemu/`, `nat/patches/`, `nat/cost.c`, `icache/icache.c`,
    `icache/replay.cpp`, and in `dcache/` the plugin, its self-test and `build.sh`
    (`icache/build.sh` builds all the plugins). A project that takes the patches from
    `tests/qemu/qemu/` finds them in `patches/` of rtl8196e-qemu.
  - The model follows the measurements made on a Lidl gateway: code in I-MEM runs from
    a copy, `sc` fails only after an exception or another `sc`, the windows end at their
    top register, and the machine shows the chip id and straps of that board. The
    D-cache plugin no longer loads a line on a store miss.
  - Remove an existing `tests/qemu/qemu-src/`: it holds the former patches, and
    `build_qemu.sh` refuses it.
- `tests/qemu/nat`: the cost model takes its memory and pipeline costs from probes run
  on a board, and fits none on throughput. It gains the pipeline stalls, the SDRAM
  rows and banks, the write buffer and the bus time of the Ethernet DMA; a store miss
  no longer loads a cache line, and the I-cache is indexed by the physical address. The
  TCP peer announces a 256 KiB window instead of 64. On nineteen released gateway
  kernels the RMS error is 3 % for TCP TX, 2 % for UDP TX and 4 % for UDP RX (22 %
  before, on thirteen of them). The keys of `costs.json` change. Predictions made with the former model do
  not compare with new ones.
- `tests/qemu/nat`: `nat.py` and `calibrate.py` run each case four times (`--passes`), with
  another memory layout each time, and print the mean and the standard deviation; each
  pass has its own directory. The README says from what size a forecast change can be
  trusted: 3 %, or 5 % for UDP RX, checked against A/B tests done on a board.
- `docs/ARCHITECTURE.md`: open points settled by measurements on a Lidl gateway: 4
  wired TLB entries, what the I-MEM and D-MEM windows serve, where they end, what
  they do when they overlap or start off their alignment, DMA that never reaches the
  on-chip memories, no line allocated on a store miss. Pipeline and memory costs are added.
- `docs/ARCHITECTURE.md`: six more open points settled on the same board: what makes
  `sc` fail, the priority of the vectored interrupt lines, the buffer runout bit (16),
  the reset cause (bit 23 of the strap register), the clock of the SPI controller, and
  the starts at 380 MHz: a serial adapter connected at power-on can cause them, so
  remove it before a bench.
- `lxregs.h` loses `CCTL_ILock`, `CCTL_IROM0ON` and `CCTL_IROM0OFF`: nothing used
  them, and bits 7:6 do nothing on a Lidl gateway.
- `calibrate.py` only compares: `--fit` is gone, and the `fit` list of a board file is
  no longer read.

### Fixed

- `irq-rtl819x` v1.4: the cascaded handler no longer dispatches Timer 0, which has its own
  CPU line. A tick pending at that moment could mask the timer for good. Found by reading
  the source, never seen on a board.
- Kconfig: an RTL8196E kernel can only be configured as a big-endian RLX4181. MIPS32 and
  little-endian could be selected, and neither runs on the core.
- The boot code that fills I-MEM restores CP0 Status, which leaves COP3 closed again.
- The kernel's own `strcmp()`, `strncmp()`, `strcpy()` and `strncpy()` replace the inline
  assembly versions, which could read past the end of a string and, for `strncpy()`, did
  not pad with zeros.
- Kernels for a classic R3000 keep their own CPU probe and TLB flush boundary.
- `spi-rtl819x` v1.4: the parent clock is the DRAM clock (`dramclk`, 156.25 MHz), not
  the 200 MHz LX bus. The flash of the two boards runs at 25.9 MHz; it ran at 19.4
  while the driver reported 25. This was measured on a Lidl gateway; for the Sengled board
  it assumes the same DRAM clock. A board devicetree that keeps
  `spi-max-frequency = <25000000>` stays at 19.4 MHz.
- `rtl819x-wdt` v1.13: the `last reset:` line reads the strap register, through a new
  `realtek,syscon` property of the watchdog node. It says `power-on` or `watchdog
  timeout or reboot`; it used to say power-on after every reset.
  The devicetree binding describes the property.
- `tests/qemu/nat`: `build.sh` could stop without a message (status 141), and `nat.py`
  could find no measurement for a guest left idle at the end of its run.
- Kernel watch: a kernel bump that failed before trying the patches was never
  started again for that release, and only a red workflow run showed it. The
  watch now starts the bump once kernel.org's `sha256sums.asc` names the
  tarballs, starts it again when its first job fails (three tries in all), and
  opens an issue when that is not enough. The bump leaves out a line whose
  tarball is not listed yet, instead of failing, unless it is the long-term
  line.
- Ethernet driver 2.28: a program sending UDP as fast as it can no longer stops when
  the board receives nothing. It could sleep on its full send buffer until a frame
  arrived.
- Toolchain: GCC could place an `ll` right after the load of its address, without the
  `nop` the RLX4181 needs there. The program then used a wrong address, and usually died
  of `SIGBUS`. v1.5.0 exposed it by removing the `sync` that kept the two apart: the
  otbr-agent built with it has 15 such places. C and C++ atomic operations are
  concerned, musl's own are not. The recipe fingerprint changes: rebuild the toolchain
  (`LEXRA_REBUILD=1`), then the userland.
- Toolchain: `check_load_delay.py` finds loads whose result is used too early, in an
  object, a library or a stripped program. `build_toolchain.sh` runs it on what it
  builds; a firmware can run it on the programs it ships.

## [1.5.1] - 2026-12-25

Linux 6.18.71 and 7.3.11.

### Changed

- The 6.18 line moves from 6.18.70 to 6.18.71. Its 53 patches apply unchanged, with no offset and no fuzz.
- The 7.3 line moves from 7.3.10 to 7.3.11. Its 53 patches apply unchanged, with no offset and no fuzz.

## [1.5.0] - 2026-12-24

Linux 6.18.70 and 7.3.10, as in v1.4.1. The toolchain recipe changes
(fingerprint `47102b79`): rebuild the toolchain, then the userland.

### Added

- RX checksum observation for the Ethernet switch:
  `CONFIG_RTL8196E_ETH_CSUM_OBSERVE`, default `n`, compares the switch's two
  checksum bits with a software checksum of every received frame, through
  `/proc/rtl8196e_csum_obs`. `tests/csum` generates the valid and corrupted
  frames and checks the result, to characterise a board.
- Ethernet driver 2.27: `CONFIG_RTL8196E_ETH_RX_CSUM_TCP`, default `n`, accepts
  the switch's checksum verification for unfragmented IPv4 TCP, as the driver
  already does for UDP. It is meant for devices that receive a lot of TCP
  themselves: on the Lidl gateway, CPU use at 60 Mbit/s went from 58 to 49 %
  with one stream. The software check it replaces also covers the path from the
  switch to memory. Characterise another board with `tests/csum` first. A
  firmware that enables it may want to select its I-MEM policy again. With the
  option off, the generated code does not change.
- `docs/CONFIGURATION.md`: every kernel option the port adds, with its default
  and its value in the reference configurations, and the run-time settings of
  the drivers.
- `docs/ARCHITECTURE.md`: reference on the RTL8196E and its RLX4181 core. Each
  fact says whether it was measured on a board, comes from a document or was
  deduced; contradictions between sources and open points are listed.
- `tests/qemu/nat`: estimates routed (NAT) throughput under QEMU on the clock of
  a cost model fitted on the Lidl gateway, by GRO mode, software flow offload,
  I-MEM policy and kind of traffic. First result: software flow offload with
  GRO off routes one TCP flow at 2.6 to 3.0 times the default (GRO on, no
  offload), and comes first for every kind of traffic tried. The bench ranks
  configurations; no routed figure has been checked on a board. It is a study
  tool, outside the CI image and the test suite.

### Changed

- `CONFIG_RTL819X_TC0_DNT` now defaults to `y`: Timer 0 stays enabled between
  events, as in every image shipped since v4.0.0 and in the reference
  configurations. The default was `n`, a path no shipped image uses, and its
  help advised against `y`. A configuration that already names the option does
  not change. One made from `kernel/configs/rtl8196e.config` alone moves to `y`
  at the next `olddefconfig`, unless its `.config` says `n`.
- Toolchain: musl's atomics no longer execute `sync` for `lx4380`
  (`900-Lexra`). The RLX4181 does not have the instruction: the kernel emulates
  it, at about 1.2 µs each, and musl placed one before and one after every
  atomic operation. A compiler barrier is enough on a single core. GCC did the
  same around the C and C++ atomics and stops too (`970-Lexra`). The recipe
  fingerprint changes: rebuild the toolchain (`LEXRA_REBUILD=1`), then the
  userland.
- QEMU model: patch `0009` aligns the core with a Lidl gateway. `sync` raises
  Reserved Instruction, `sc` fails after an exception, PRId reads `0x0000cd01`,
  and 4 TLB entries are wired instead of 8. A `tests/qemu/qemu-src` tree built
  before must be built again in a fresh directory.

### Fixed

- Ethernet driver 2.27: the second interface (`interface@1`,
  `CONFIG_RTL8196E_ETH_MULTI_IFACE`) now advertises RX checksum offload. Its
  frames were always checked in software, UDP included, and `ethtool -K` could
  not change it; `CONFIG_RTL8196E_ETH_RX_CSUM_TCP` would have had no effect
  there. Not yet run on a board. With one interface, nothing changes.
- Kernel watch: the report says that a new release of the long-term line starts
  the kernel bump workflow (it still said "informs only"), and names a single
  missing release once instead of as a range.

- Toolchain: `pthread_cancel()` of a thread blocked in a system call crashed the
  program. `900-Lexra` put an `#if`/`#else` in musl's `syscall_cp.s`, which is
  not preprocessed: both branches were assembled. Programs must be linked again
  with the rebuilt toolchain.
- Toolchain: in a static program built without PIC, `sigsetjmp()`, `dlsym()`
  and a failing `pipe()` could crash. Their musl assembly computes `$gp` from
  `$25`, which a direct call does not set, and the linker added no stub because
  the objects were not marked PIC. `900-Lexra` now marks them. The defect is in
  musl 1.2.6 itself. Programs must be linked again with the rebuilt toolchain.
- Documentation: `toolchain/TOOLCHAIN_UPDATE.md` and `CLAUDE.md` said that the
  core has no `ll`/`sc` and that musl avoids them. The core executes them, and
  musl uses them.

### Removed

- What was left of `CONFIG_RTL8196E_IMEM_DEFAULT_PLACEMENT`, removed in v1.2.0:
  the branches in `memcpy.S` and `csum_partial.S` that nothing could enable.
  The generated code does not change.

## [1.4.1] - 2026-12-21

Linux 6.18.70 and 7.3.10.

### Changed

- The 6.18 line moves from 6.18.68 to 6.18.70. Its 53 patches apply unchanged, with no offset and no fuzz.
- The 7.3 line moves from 7.3.9 to 7.3.10. Its 53 patches apply unchanged, with no offset and no fuzz.

## [1.4.0] - 2026-12-21

Linux 6.18.68 and 7.3.9, as in v1.3.0. The toolchain recipe is unchanged
(fingerprint `31e6f406`).

### Added

- `kmalloc` is aligned to the 16-byte D-cache line of the RLX4181
  (`arch/mips/include/asm/mach-realtek/rtl8196e/kmalloc.h`, both lines):
  `ARCH_DMA_MINALIGN` goes from 128, the generic value for non-coherent
  systems, to 16. `kmalloc-16`, `-32`, `-64`, `-96` and `-192` appear, and
  `dma_get_cache_alignment()` returns 16. The one DMA master, the Ethernet
  switch, takes its rings, descriptor pools and RX buffers from allocations
  that do not depend on this value.
  - On the Lidl gateway with its 6.18 configuration, it frees about 140 kB of
    non-reclaimable slab at every point measured (idle, after traffic, after
    a reboot). A paired campaign of 5 rounds found no change in Ethernet
    throughput or UART bridge latency, and no integrity fault.
  - **For firmwares with an I-MEM policy:** the SDRAM text below the window
    moves by 44 to 64 bytes. The build still verifies a policy carried over
    (`verify_policy.py`); a firmware that selected its policy on the old
    placement may want to select it again.
- QEMU D-MEM model (`tests/qemu/qemu/0007-lexra-dmem.patch`): the 8 KiB data
  RAM window of the RLX4181, switched by `CCTL` and placed by `DW base`, seen
  by the CPU only (the switch's DMA still reads the SDRAM behind it). The new
  test `dmem` runs the copy sequence of `imem.S` bare-metal and checks it. Up
  to now the model stored those registers without effect. Where the hardware
  is not known, the choices made are listed in `tests/qemu/README.md`.
- QEMU D-cache miss counter (`tests/qemu/dcache/`, with
  `0008-lexra-core-registers.patch`, which lets plugins read the Lexra
  registers): models the 8 KiB, 2-way D-cache, counts load and store misses by
  data line, instruction and set, classifies them (first touch, invalidation,
  capacity, conflict), and estimates what an 8 KiB D-MEM placement would
  avoid. Under a TCP workload on the reference kernel, that is about 3 % of the
  kernel's D-cache misses, since most of them fall in memory allocated at run
  time. The platform still places nothing in D-MEM.
- D-cache geometry probe (`arch/mips/realtek/dcache_probe.c`, both lines):
  `CONFIG_RTL8196E_DCACHE_PROBE`, default `n`, the data counterpart of the
  I-cache probe, read through `/proc/rtl8196e_dcache_probe`. On a Lidl
  gateway it measured a 2-way D-cache of 4 KiB per way with 16-byte lines,
  LRU or FIFO replacement, and about 192 ns per conflict miss. Diagnostic only:
  each timed batch masks interrupts briefly.
- Build image (`ci/image/`): the Lexra toolchain built from `toolchain/`, the
  patched `qemu-system-mips` and the I-MEM cache tools, in one image published
  as `ghcr.io/jnilo1/rtl8196e-linux-build:<tag>`. The tag
  (`ci/image/image_tag.sh`) depends only on the files the image is built from,
  so a firmware derives it from the revision it pins. An image is published
  only after it has built the QEMU test kernels and passed
  `tests/qemu/run_tests.py`, and a published tag is never rebuilt.
- Kernel watch (`ci/watch/`, `.github/workflows/kernel-watch.yml`): an hourly
  check of kernel.org against `kernel/lines.tsv`. On a new point release or an
  end of life, it builds the reference configuration of each line behind and
  lists the CVEs fixed since the pinned version that touch a compiled file, in
  a single issue labelled `kernel-watch`. It changes no file. A new release of
  the long-term line starts the kernel bump.
- Kernel bump (`ci/bump/`, `.github/workflows/kernel-bump.yml`): tries the
  patch sets on the new point releases, rewrites a patch that only applies
  with an offset or fuzz, checks each line moved (patch lint, reference
  builds for every board, QEMU tests) in the build image, then publishes.
  When every patch applies unchanged, it commits the bump on `main`, tags the
  PATCH release, publishes it and merges `main` into `dev`; rewritten patches
  arrive as a pull request (a draft for fuzz), a patch that does not apply as
  an issue. The long-term line leads, and the others never hold it back.
- This changelog.

### Changed

- Versioning (README.md): a new point release of a kernel line is a PATCH, not
  a MINOR; what decides the level is the nature of a change, not the directory
  it touches. Only the long-term line (6.18) is part of the versioned
  interface: replacing the line that follows the latest stable series (7.3) is
  a MINOR. A PATCH that only moves kernel lines is tagged by the kernel bump
  workflow; every other release by the maintainer.
- Ethernet documentation (`DESIGN.md` §3 and invariant 11, `SPECIFICATIONS.md`,
  `AUDIT.md` F2, the comment on `struct rtl8196e_pkthdr_slot`): the hardware
  D-cache line is 16 bytes, measured on the SoC; `L1_CACHE_BYTES` (32) is the
  kernel's alignment constant. The pkthdr slot fix still holds at 16-byte
  lines. No code change.

## [1.3.0] - 2026-12-18

Linux 6.18.68 and 7.3.9. The toolchain recipe is unchanged (fingerprint
`31e6f406`).

### Added

- QEMU Ethernet regression suite (`tests/qemu/`, Leon Weber, #5): QEMU v11.1.4
  with the `rtl8196e` machine (patches vendored in `tests/qemu/qemu/`) boots the
  platform kernel directly, with a devicetree and a BusyBox initramfs, no flash
  and no bootloader. The tests check the port choice, the PVIDs, the WAN/LAN
  isolation and the single-interface case without hardware
  (`tests/qemu/build.sh`, `tests/qemu/run_tests.py`).
- Instruction cache study (`tests/qemu/icache/`): a TCG plugin that models the
  RLX4181 I-cache, captures workload intervals as fixed fetch traces, and
  replays them offline against a linked I-MEM policy. A firmware can compare
  policies on the same execution stream; the result is a change in modelled
  kernel I-cache misses, not a throughput.
- A devicetree passed by the loader through the UHI convention (`a0 = -2`,
  `a1` its KSEG0 address), as QEMU's direct boot does, takes precedence over
  the built-in one. The Realtek bootloader passes none, so a board boots as
  before.

### Changed

- The 6.18 line moves from 6.18.66 to 6.18.68. Its 53 patches apply unchanged,
  with no offset and no fuzz.
- `kernel/imem/README.md` explains the empty platform baseline and how to
  compare policies under QEMU.

## [1.2.0] - 2026-12-17

Linux 6.18.66 and 7.3.9. The toolchain recipe is unchanged (fingerprint
`31e6f406`).

### Changed — the platform no longer fills I-MEM

Up to v1.1.0, functions annotated `__iram` in the patches went into the on-chip
I-MEM whenever `CONFIG_RTL8196E_IMEM` was set, unless a firmware policy
replaced them. That default is gone: the `__iram` markers, the five patches
that only carried them (`kernel/irq/{chip,handle,irqdesc}.c`,
`net/core/{dev,gro}.c`; the 6.18 line goes from 58 to 53 patches) and the
options `CONFIG_RTL8196E_IMEM_DEFAULT_PLACEMENT` and
`CONFIG_RTL8196E_IMEM_POC_IRAM` are removed.

**Without a policy, the I-MEM window now stays empty, and the build does not
warn.** To keep it filled, give `kernel/build_kernel.sh` a policy
(`IMEM_POLICY_DIR=<dir>`, which looks for `<dir>/<exact version>.tsv`, or
`IMEM_POLICY=<file>`), or follow the "Build contract" of `kernel/imem/README.md`
in your own build script.

### Added

- PCIe: the PCIe interrupt is routed to the IP2 cascade, irqchip driver 1.3
  (Leon Weber, #1).
- The MIPS DMA cache helpers (`dma_cache_wback_inv` and friends) are exported
  to modules, for out-of-tree vendor drivers such as PCIe Wi-Fi (Leon Weber,
  #2).
- Ethernet driver 2.25: every member port of `interface@0` gets its PHY
  initialised, gives carrier and is watched by the PHY-interface watchdog,
  instead of the lowest one only (Leon Weber, #3).
- Ethernet driver 2.26: `CONFIG_RTL8196E_ETH_MULTI_IFACE` (default `n`) creates
  a second netdev from an `interface@1` devicetree node, on its own VLAN, FID
  and NETIF entry, sharing the first interface's rings and NAPI context
  (Leon Weber, #4). With the option off, the hot paths keep their instructions.
- `kernel/imem/write_policy.py` writes a policy from a selection manifest;
  `kernel/imem/README.md` documents the build contract and the policy format.

### Changed

- The 7.3 line moves from 7.3.7 to 7.3.9. The 6.18 line stays at 6.18.66.
- The Ethernet driver matches `interface@0` by `reg = <0>` only; the fallback
  on the node name is gone.
- Documentation: the RLX4181 executes `lwl`/`lwr`/`swl`/`swr`; what it lacks is
  `ll`/`sc` (`toolchain/TOOLCHAIN_UPDATE.md`, "Lexra constraints").

## [1.1.0] - 2026-12-16

Linux 6.18.66 and 7.3.7. The toolchain recipe is unchanged (fingerprint
`31e6f406`).

### Added

- `toolchain/install_crosstool_ng.sh` installs the crosstool-NG release the
  recipe pins (`crosstool-ng.version`, tarball checked against
  `crosstool-ng.sha256`), without root, into `x-tools/crosstool-ng-<version>/`
  or a prefix given as argument. `toolchain/build_toolchain.sh` looks there
  first, then on `PATH`.
- README.md, "Host requirements": the Debian/Ubuntu packages that crosstool-NG,
  the toolchain build and the kernel build need. Nothing in this repository
  installs host packages.

### Fixed

- `toolchain/build_toolchain.sh` no longer sends the user to `install_deps.sh`,
  a script this repository does not have.
- A failed toolchain build moves its partial prefix aside (`.failed-<date>`)
  instead of leaving it in place without a fingerprint, where the next run
  took it for a toolchain built before fingerprinting.
- The crosstool-NG version check no longer prints "Broken pipe".

## [1.0.1] - 2026-12-15

Documentation only.

- `docs/POST-MORTEM-6.18.md` is removed: `docs/PORTING.md` is the guide for
  porting to a new kernel line, and the UART findings of the 6.18 port are in
  the 8250 driver's `DESIGN.md`. The full account of the 5.10 → 6.18 port
  remains in rtl8196e-gateway v4.8.2.

## [1.0.0] - 2026-12-15

First release: the Lexra toolchain recipe and the Linux port, moved out of
rtl8196e-gateway (as of its v4.8.2) so that other RTL8196E firmwares can build
on it. Linux 6.18.66 and 7.3.7.

- **Kernel port**: architecture patches for the Lexra RLX4181, from-scratch
  drivers (Ethernet, UART, UART↔TCP bridge, SPI, GPIO, LEDs, timer, irqchip,
  watchdog) with their design and audit documents, and the board devicetrees
  (Lidl Silvercrest gateway, Sengled Smart Hub G4).
- **Two kernel lines** (`kernel/lines.tsv`). Every patch applies to its
  pristine tree with no offset and no fuzz (`kernel/lint_patches.sh`).
- **Build interface** for firmwares: `kernel/build_kernel.sh` takes the
  firmware's kernel configuration, I-MEM policy and layouts, image tool and
  version stamp from the environment (`--help`). `kernel/configs/rtl8196e.config`
  is the minimum Kconfig fragment for this SoC.
- **Toolchain recipe** (`toolchain/`): binutils 2.45.1, GCC 15.2.0 and musl
  1.2.6 with Alpine's patches and the Lexra patches, built by crosstool-NG
  1.29.0 from source archives checked against Alpine's SHA-512. The installed
  toolchain records the fingerprint of its recipe, and the kernel build refuses
  one built from another recipe.
- **I-MEM tools** (`kernel/imem/`) and the porting guide (`docs/PORTING.md`).
- License GPL-2.0-only; files with an SPDX header keep theirs.

[Unreleased]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.6.0...dev
[1.6.0]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.5.1...v1.6.0
[1.5.1]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.4.1...v1.5.0
[1.4.1]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/jnilo1/rtl8196e-linux/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/jnilo1/rtl8196e-linux/releases/tag/v1.0.0
