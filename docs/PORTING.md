# Porting the RTL8196E support to a new kernel line

What carries over from one kernel line to the next, what breaks, and how to debug a
port that does not boot. Distilled from the 5.10 → 6.18 port (April 2026); the
UART-specific findings of that port live with the driver, in
`kernel/files-6.18/drivers/tty/serial/8250/DESIGN.md`.

## How the port is split

- **`kernel/patches-<line>/`** touch mainline files: the `CONFIG_REALTEK` /
  `CONFIG_CPU_RLX4181` Kconfig entries, CPU probing, TLB and page-table
  selection, the zboot UART, the I-MEM window in the linker script.
- **`kernel/files-<line>/`** add files mainline does not have: `arch/mips/realtek/`,
  the drivers, the devicetrees. They change only with kernel API drift.

`kernel/lint_patches.sh` dry-runs a patch set against a pristine tree;
`kernel/scripts/extract_patches.sh` regenerates the patches from a working tree.

## What the 6.18 patch set relies on

Most of the arch support is mainline plumbing selected by Kconfig, not custom code.
Check that these still hold on the new line before rebasing anything:

- `CPU_RLX4181` selects `CPU_R3K_TLB`. With it, `arch/mips/kernel/Makefile`
  compiles **`cpu-r3k-probe.c`, not `cpu-probe.c`**: the `PRID_IMP_LX4380` case
  belongs in `cpu-r3k-probe.c`. Without it `__cpu_name` stays NULL, `BUG_ON` fires
  while the exception vector is still the boot ROM's (BEV=1), and the kernel loops
  silently right after the bootloader's "Now, booting the kernel...".
  Keep the probe case conditional on `CPU_RLX4181`, which also builds the
  Lexra cache backend. Full TLB flushes read CP0 Wired on RLX4181 and start
  at entry 8 on classic R3000.
- No `tlbex.c` patch: mainline defines `cpu_has_3kex` as `!cpu_has_4kex`, and
  `cpu-feature-overrides.h` sets `cpu_has_4kex` to 0, so RLX4181 takes
  `build_r3000_tlb_refill_handler()`.
- No `pgtable-32.h` patch: the mainline `CONFIG_CPU_R3K_TLB` guard selects the
  right swap-entry format.
- No `scripts/Makefile.lib` patch: mainline already uses the LZMA options the image
  needs (`--lzma1=lc=1,lp=2,pb=2,dict=8MiB`).
- `CONFIG_CPU_TX39XX` left mainline, so `#if R3000 || TX39XX` became `#if R3000`;
  the patches extend those sites to `|| defined(CONFIG_CPU_RLX4181)`.
- `arch-mips-boot-compressed-uart-16550.c`: a `CONFIG_REALTEK` case for the zboot
  UART. Dead code unless `DEBUG_ZBOOT` is set; kept so that early-boot output is a
  config change away.

## API drift seen from 5.10 to 6.18

The checklist for the drivers and the overlay; expect the same kinds of change on the
next line.

- Renames: `from_timer()` → `timer_container_of()`, `del_timer_sync()` →
  `timer_delete_sync()`, `spi_master_*` → `spi_controller_*`,
  `<asm/unaligned.h>` → `<linux/unaligned.h>`.
- Signatures: `platform_driver.remove` returns `void`; `gpio_chip.set` returns `int`;
  `set_termios` takes a `const struct ktermios *`; `netif_napi_add()` lost its weight;
  `of_get_mac_address(np, buf)` returns `int`; `ndev->dev_addr` is const, so use
  `eth_hw_addr_set()`.
- Moves: `irq_domain_add_legacy()` → `irq_domain_create_legacy(of_fwnode_handle(np), …)`;
  `local_flush_data_cache_page` is gone (use `flush_data_cache_page`);
  `fw_passed_dtb` is gone (the built-in DTB is found through `__dtb_start`, one passed
  by the loader through `fw_arg0`/`fw_arg1`);
  `spi_device.chip_select` is an array (`spi_get_chipselect(spi, 0)`).
- Config: `CONFIG_BASE_SMALL` is a bool (`y`/`n`), no longer `1`.
- Warnings: platform callbacks need their prototypes (`<asm/bootinfo.h>`,
  `<asm/time.h>`) or `static`; the 6.18 port reached a zero-warning build.

## Debugging a port that does not boot or does not probe

- **Is the file you instrument compiled at all?** Check the Makefile condition or
  `ar t` the `built-in.a` before adding markers to it. The 6.18 port lost a day
  instrumenting `cpu-probe.c`, which the config does not build.
- **Make the probe trustworthy before trusting it.** The console 8250 has
  `reg-shift = 2` on a big-endian CPU: an 8-bit register is accessed with
  `lbu`/`sb` at its own address (TX `0xb8002000`, LSR `0xb8002014`). A word access
  reads the register in the high byte and writes it to the wrong lane, so an
  assembly probe using `lw`/`sw` prints nothing and looks like a hang. A C probe
  through `volatile unsigned char *` gets this right.
- **"It works on the previous line" is evidence.** With the same bootloader and
  hardware, a theory that blames caches, MMIO layout or the bootloader handoff is
  suspect from the start; look at what changed in the kernel.
- **A probe that never prints usually never ran.** Read
  `/sys/devices/platform/soc/<node>/driver`: if another driver bound the node, nothing
  in ours executed. Give each node a single exact compatible; a generic fallback
  (`"ns16550a"`) let `of_serial` win on 6.18 and silently skipped the pin-mux setup.
- **Test a hardware hypothesis with `devmem` before rebuilding**, with physical
  addresses (subtract `0xA0000000` from a KSEG1 address).
- **Bisect the blame first.** Remove the work in progress from the tree and rebuild;
  if the fault stays, it is in the committed port.


## QEMU checks for a port

Run the [Ethernet suite](../tests/qemu/README.md) with `KERNEL` set to the
new line and a fresh `OUT` directory. Both reference kernels should have an
empty I-MEM window. Confirm direct boot with a supplied DTB and check the
built-in DTB fallback separately on hardware. Recreate the [I-cache trace](../tests/qemu/icache/README.md)
after a kernel or toolchain change. Policies and hardware results belong
to the consuming firmware.
