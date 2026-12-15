# rtl8196e-linux

Linux platform support for the Realtek RTL8196E SoC (Lexra RLX4181 core, 400 MHz, non-coherent DMA): the patched Lexra toolchain recipe and the kernel port — architecture patches, from-scratch drivers and board devicetrees.

The port was developed in [rtl8196e-gateway](https://github.com/jnilo1/rtl8196e-gateway) and imported from its public release v4.8.2 (commit `b02ce075de5a676a912035a248c7df552f08e784`). This repository holds what any RTL8196E firmware needs; each firmware keeps its own kernel configuration, I-MEM policies, images and test benches.

**Status:** local experiment, not published. Linux 6.18 only for now.

## Layout

```
toolchain/                 crosstool-NG recipe + GCC / binutils / musl patches for Lexra
kernel/
  lines.tsv                supported kernel lines (line, exact version, kernel.org dir)
  build_kernel.sh          fetch, patch, overlay, configure, build, package
  lint_patches.sh          from-clean dry run of a line's patch set
  patches-<line>/          patches against the vanilla kernel, applied in name order
  files-<line>/            overlay synced into the tree: arch/mips/realtek, drivers, DTS
  configs/                 reference configuration per line
  imem/                    I-MEM placement tools (policies belong to each firmware)
  scripts/                 maintenance tools (extract_patches.sh)
docs/                      porting notes (POST-MORTEM-6.18.md)
```

## Building

```bash
toolchain/build_toolchain.sh          # installs x-tools/mips-lexra-linux-musl
kernel/build_kernel.sh                # default line, board lidl, reference config
KERNEL=6.18 BOARD=sengled-e39-g8c kernel/build_kernel.sh
kernel/lint_patches.sh                # check the patch set against a pristine tree
```

Without `CVIMG`, the build stops at `vmlinuz.bin`. A firmware passes its own settings through the environment; `kernel/build_kernel.sh --help` lists them: `KCONFIG_FILE`, `IMEM_POLICY_DIR`, `TEXT_LAYOUT_ROOT`, `TOOLCHAIN_DIR`, `CVIMG`, `LOCALVERSION_BASE`, `BUILD_ROOT`, `IMAGE_OUT`.

## Adding a kernel line

Add `kernel/patches-<line>/`, `kernel/files-<line>/` and `kernel/configs/reference-<line>.config`, then one row in `kernel/lines.tsv`. Both scripts read that table and nothing else.

## Licensing

Kernel sources carry their own SPDX headers (GPL-2.0). Toolchain patches follow the licenses of the projects they patch. A top-level license statement is still to be decided.
