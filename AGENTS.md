# rtl8196e-linux — agent instructions

Linux platform support for the Realtek RTL8196E (Lexra RLX4181): toolchain recipe and kernel port, shared by several firmwares. The first consumer is rtl8196e-gateway, which builds its kernel from this repository through `PLATFORM_SRC` and its own configuration, I-MEM policies and cvimg.

`CLAUDE.md` and `AGENTS.md` hold the same content: edit both together.

## Language

Everything in this repository is written in **English**: code, comments, documentation, commit messages, pull request titles and descriptions, review comments, and replies to issues. No exception.

## Commits

- Conventional Commits (`feat(eth): …`, `fix(irqchip): …`, `docs: …`, `chore: …`).
- No `Co-Authored-By` trailer.
- Commit only when asked.

## Scope

- Belongs here: what follows from the silicon — toolchain patches, kernel patches, overlay (`arch/mips/realtek`, drivers), board devicetrees, I-MEM tools, reference configurations used to check that everything builds.
- Stays in each firmware: full kernel configuration, I-MEM policies and text layouts, images, flash scripts, benches.
- Kernel lines are listed in `kernel/lines.tsv`. Keep scripts line-agnostic: a new line is a new row plus its `patches-<line>/`, `files-<line>/` and reference config, never a new code path.

## Hot paths

`rtl8196e_ring_rx_poll`, `rtl8196e_start_xmit`, the Ethernet ISR and the UART paths run from I-MEM on the gateway, whose policies have little slack. An optional feature must cost nothing to a configuration that does not enable it: gate it at compile time (Kconfig + `IS_ENABLED()`), and check with the feature off that those functions disassemble to the same instructions (`objdump -d` without `-r`, addresses stripped; byte compares of MIPS o32 objects are meaningless because REL relocations keep their addend in the instruction).

## Build trees

Never edit `kernel/linux-<line>-rtl8196e/`: it is regenerated from the tarball, `patches-<line>/` and `files-<line>/`. All changes go to `patches-<line>/` or `files-<line>/`.
