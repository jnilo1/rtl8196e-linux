# rtl8196e-linux — agent instructions

Linux platform support for the Realtek RTL8196E (Lexra RLX4181): toolchain recipe and kernel port, shared by several firmwares. The first consumer is rtl8196e-gateway, which pins a commit of this repository (`platform.pin`) and builds its kernel from it with its own configuration, I-MEM policies and cvimg.

`AGENTS.md` is a symbolic link to `CLAUDE.md` (for agents that read the tool-neutral name): edit `CLAUDE.md` only.

## Language

Everything in this repository is written in **English**: code, comments, documentation, commit messages, pull request titles and descriptions, review comments, and replies to issues. No exception.

## Commits

- Conventional Commits (`feat(eth): …`, `fix(irqchip): …`, `docs: …`, `chore: …`).
- No `Co-Authored-By` trailer.
- Commit only when asked.
- Versions are tagged by the maintainer, following README.md "Versioning" (semantic, on the consumer interface). The one exception is a PATCH that only moves kernel lines to new point releases: `.github/workflows/kernel-bump.yml` commits it on `main`, tags it, publishes it and merges `main` into `dev` (README.md, "Kernel bump"). Do not tag or rewrite such a release by hand; a bump whose patches needed rewriting arrives as a pull request to `main`.
- `CHANGELOG.md`: a change a consumer can notice (kernel point release, driver, interface, toolchain, CI artefact, documentation they rely on) adds its entry under `## [Unreleased]` in the same commit. A release renames that heading to `## [X.Y.Z] - <date>`, names the kernel point releases it carries, and updates the compare links at the bottom; its GitHub release notes are taken from that section, with one line per paragraph and list item (GitHub shows each newline as a line break): `ci/bump/kernel_bump.py notes --version X.Y.Z` prints them.

## Scope

- Belongs here: what follows from the silicon — toolchain patches, kernel patches, overlay (`arch/mips/realtek`, drivers), board devicetrees, I-MEM tools, reference configurations used to check that everything builds.
- Belongs to [rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu): the QEMU patches, the plugins and the tests of the model that need no kernel. `tests/qemu/qemu.pin` names the commit used here. Change the model there, try it here with `MODEL_SRC=<checkout>`, then move the pin to a release.
- Stays in each firmware: full kernel configuration, I-MEM policies and text layouts, images, flash scripts, benches, throughput figures. The platform places nothing in I-MEM by itself: no `__iram`-style annotation in the sources, no default set; without a policy the window is empty.
- Documents here name driver versions only, never a firmware's release number, its kernel pins or the versions of its userland (no "Active release" rows, no SSH server version): those change with each firmware release and mean nothing to the others. Past releases quoted as history ("shipped in v4.0.0") are fine.
- Kernel lines are listed in `kernel/lines.tsv`. Keep scripts line-agnostic: a new line is a new row plus its `patches-<line>/`, `files-<line>/` and reference config, never a new code path.

## Target hardware

- **SoC**: Realtek RTL8196E — Lexra **RLX4181** core, MIPS-I-like, single-core, **400 MHz CPU, 200 MHz LX bus** (the bus clock feeds the UART and the timer: all baud-rate and timer math uses 200 MHz), no FPU, non-coherent write-back L1, 16 KB on-chip I-MEM.
- Boards supported by the devicetrees: Lidl Silvercrest gateway (`lidl`, `rtl8196e.dtb`) and Sengled Smart Hub G4 (`sengled-e39-g8c`). A board is a dts in `files-<line>/arch/mips/boot/dts/realtek/` plus a choice entry in `arch/mips/realtek/Kconfig` and a `dtb-` line in that directory's Makefile.

### Lexra quirks that shape the port

- No 64-bit integer division: use the `div_u64()` family. 32-bit `div`/`divu` are native.
- No `sync`: the kernel emulates it, at about 1.2 µs each. `ll`/`sc` do execute, and musl uses them without `sync` (`900-Lexra`). The kernel does not use them: `cpu_has_llsc` is 0 in `cpu-feature-overrides.h`, so its atomics are sequences that disable interrupts (single core) (`toolchain/TOOLCHAIN_UPDATE.md`, "Lexra constraints").
- `lwl`/`lwr`/`swl`/`swr` (unaligned load/store) do execute on the RLX4181, and the toolchain deliberately leaves them enabled (`toolchain/TOOLCHAIN_UPDATE.md`, "Lexra constraints").
- No CP0 `Count` register: the clocksource is the RTL819x hardware timer (`timer-rtl819x.c`, 40 µs resolution: 25 kHz tick).
- Non-coherent write-back L1: every DMA path flushes and invalidates by hand. This is the biggest source of Ethernet corruption on this platform; `rtl8196e-eth` is the reference for any new DMA code.
- Never substitute a stock `mips-linux-gnu-gcc`: it emits instructions the core does not have.

`docs/PORTING.md` is the checklist for a new kernel line: what the patch set relies on in mainline, the API drift to expect, and how to debug a port that does not boot or does not probe.

## Custom drivers

From-scratch rewrites on modern kernel APIs (devicetree, platform drivers, regmap/syscon), in `kernel/files-<line>/drivers/`:

| Subsystem | Path |
|---|---|
| Ethernet (NAPI, DMA, phylib) | `net/ethernet/rtl8196e-eth/` |
| UART↔TCP bridge | `net/rtl8196e-uart-bridge/` |
| UART (8250-compatible) | `tty/serial/8250/8250_rtl819x.c` |
| SPI controller | `spi/spi-rtl819x.c` |
| GPIO bank | `gpio/gpio-rtl819x.c` |
| LEDs (PWM brightness modes) | `leds/leds-gpio-pwm.c` |
| Hardware timer / clocksource | `clocksource/timer-rtl819x.c` |
| IRQ controller | `irqchip/irq-rtl819x.c` |
| Watchdog | `watchdog/rtl819x_wdt.c` |

There is no pinctrl driver: pin muxing is done ad hoc by the consumers — `8250_rtl819x` (`PIN_MUX_SEL` bits 1/3/6 via syscon), `gpio-rtl819x` (pads B2–B6 via `PIN_MUX_SEL_2`), `rtl8196e-eth` (`PIN_MUX_SEL` bits [4:3]) and the uart-bridge pulse paths.

Each driver directory carries its `DESIGN.md` and `AUDIT.md` (plus `SPECIFICATIONS.md`, `README.md`, `SECURITY.md` or `VALIDATION.md` where they exist). Throughput figures are not kept here: they depend on a firmware's configuration and I-MEM policy, and rtl8196e-gateway records its own in its `PERFORMANCE.md`. Read `DESIGN.md`, `SPECIFICATIONS.md` and `AUDIT.md` before changing a driver, and update them with the change. For an independent audit, invert the order: read the source, record the findings, only then open `AUDIT.md`.

A driver's version string, its banner and its documentation move together. A driver at release candidate `rcN` goes to exactly `rcN + 1`; do not open a second numbering scheme.

The legacy Realtek SDK (V3.4.7.3) is the behavioural-parity reference for the Ethernet switch (`drivers/net/rtl819x/rtl_nic.c`, `rtl865xc_swNic.c`). Do not download it from SourceForge: ask the maintainer for the local copy.

### Driver safety

- Shared MMIO (SPI, watchdog, GPIO, UART, Ethernet, pin mux): use regmap or the subsystem API, and preserve unrelated bits with a masked read-modify-write.
- DMA: audit the cache flush/invalidate paths and the descriptor ownership transitions explicitly, every time.
- UART bridge: one client holds the TCP port at a time. Any change to the accept path is tested three ways: one accepted connection, a second one that replaces the first (the old client is dropped), and a clean accept after a client closes.

## Hot paths

On the gateway, `rtl8196e_ring_rx_poll` runs from I-MEM under the shipped policies, and `rtl8196e_start_xmit`, the Ethernet ISR and the UART paths are hot paths a policy may also place there; the 16 KiB window has little slack. An optional feature must cost nothing to a configuration that does not enable it: gate it at compile time (Kconfig + `IS_ENABLED()`), and check with the feature off that those functions disassemble to the same instructions (`objdump -d` without `-r`, addresses stripped; byte compares of MIPS o32 objects are meaningless because REL relocations keep their addend in the instruction).

## Build trees

Never edit `kernel/linux-<line>-rtl8196e/`: it is regenerated from the tarball, `patches-<line>/` and `files-<line>/`, and the next sync or `clean` overwrites an edit without a word. All changes go to `patches-<line>/` or `files-<line>/`. `build_kernel.sh` rsyncs the overlay on every run, keeping mtimes, so an incremental build recompiles only what changed; `clean` (re-extract, re-patch, re-overlay) is slow and is for a toolchain change or a suspected corrupt tree, not a substitute for diagnosing an incremental-build problem.

When several kernel lines exist, keep their overlays byte-identical wherever no kernel API difference forces them apart, and prove it with `cmp` after syncing a change across lines. A change is complete only when it builds on every line and board it touches; the default line and board are not a proxy for the others.

## Checks before proposing a change

```bash
git diff --check                    # whitespace damage, conflict markers
bash -n <edited script>.sh          # syntax of any edited shell script
kernel/lint_patches.sh              # the patch set still applies to a pristine tree
```

For kernel C, run `scripts/checkpatch.pl` on the patch, not on the whole file, and report new warnings separately from inherited ones. After a build, check the driver banners in the image (`strings vmlinux | grep rtl8196e`): a stale banner means the image is not the one just built.

Comparing two builds: set `KBUILD_BUILD_TIMESTAMP`, `KBUILD_BUILD_USER`, `KBUILD_BUILD_HOST` and `KBUILD_BUILD_VERSION`, and build from the same absolute path, otherwise the vmlinux and vDSO build-ids differ. Between toolchains the kernel banner (it names the compiler) shifts the data that follows it, so compare the disassembly instruction by instruction rather than image bytes.

After any change to `rtl8196e-eth` (or to `setup.c`, which takes the devicetree QEMU passes), run the QEMU tests: `tests/qemu/build.sh` then `tests/qemu/run_tests.py`, all green. They check the port choice, the PVIDs and the interfaces without hardware; they do not check DMA coherency, the I-MEM placement or timing (`tests/qemu/README.md`).

Hardware validation (flash, boot, benches) happens in a consuming firmware; the gateway's procedures live in its own repository.

## Toolchain

`toolchain/` is the recipe; README.md explains it. The rules that are easy to break:

- Alpine Linux edge is the source of truth for the versions of binutils, GCC and musl and for their downstream patches; the Lexra patch of each component is applied last. Upstream release archives, checked against Alpine's SHA-512 (`sources.sha512`).
- crosstool-NG is only the orchestrator, pinned in `crosstool-ng.version` (tarball digest in `crosstool-ng.sha256`); `install_crosstool_ng.sh` installs that release into `x-tools/crosstool-ng-<version>/`, where `build_toolchain.sh` looks first. Host packages are listed in README.md, "Host requirements": a script added here never installs any. Never run `ct-ng menuconfig` / `olddefconfig` on `crosstool-ng.config`: it silently drops the local patches and resets the versions. Edit it by hand.
- Changing a version means changing, together: `crosstool-ng.config`, `sources.sha512` and `patches/<package>/<version>/`. Any recipe change changes the fingerprint, so every existing toolchain built from the old recipe is refused until rebuilt (`LEXRA_REBUILD=1`).
- Every patch applies to its tree, at its place in the stack, with no offset and no fuzz. Check each stack in order with `patch -p1` before integrating a patch; regenerate one that needs an offset (Alpine patches often do on this stack), keep its header, and prove the tree the stack produces is unchanged.
- Show that a toolchain change does not alter generated code by building the same kernel with both and comparing the disassembly.
- `ci/image/` builds the CI image from this recipe and from rtl8196e-qemu at `tests/qemu/qemu.pin` (QEMU and the cache tools). Its tag (`ci/image/image_tag.sh`) hashes the files the image is built from: the script's `INPUTS` and `ci/image/Dockerfile.dockerignore` name the same files and change together. A published tag is never rebuilt or overwritten; a change to an input makes a new tag.
