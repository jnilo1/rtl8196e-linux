# QEMU tests for rtl8196e-eth

Functional regression tests of the Ethernet driver without hardware, on a QEMU model of the RTL8196E, and a check of that model's D-MEM. QEMU boots the platform's `vmlinux` directly, with a devicetree and a small BusyBox initramfs. There is no flash image and no bootloader, so no vendor firmware is involved. The switch ports are QEMU network backends (slirp). Each one is a cable in one jack, and every cable is captured to a pcap.

```bash
tests/qemu/build_qemu.sh    # QEMU v11.1.4 (commit checked) + qemu/*.patch -> tests/qemu/qemu-src/build/qemu-system-mips
tests/qemu/build.sh         # kernels, DTBs, initramfs and dmem.elf -> tests/qemu/out/ (Linux host, Lexra toolchain)
tests/qemu/run_tests.py     # all tests; exit code 0 when they pass, 1 otherwise
tests/qemu/run_tests.py n302r-wan --logs /tmp/logs   # one test, keeping its console log and captures
```

`build.sh` needs a Linux host with the toolchain and the packages of the top-level README, "Host requirements". The kernels are built by `kernel/build_kernel.sh` (`BOARD=lidl`, tree `linux-<line>-qemu-{on,off}-rtl8196e` under `BUILD_ROOT`). It uses the reference configuration plus `kernel.config` (`CONFIG_BLK_DEV_INITRD=y`), and `CONFIG_RTL8196E_ETH_MULTI_IFACE` is on in one kernel and off in the other. BusyBox 1.37.0 is fetched and checked against its SHA-256. `build_qemu.sh` and `run_tests.py` run on Linux and macOS. QEMU needs `ninja`, `pkg-config`, glib and libslirp (Debian: `ninja-build pkg-config libglib2.0-dev libslirp-dev python3-venv`; macOS with Homebrew: `ninja pkg-config glib libslirp`). `run_tests.py` needs Python 3.8 or later and nothing outside its standard library.

## I-MEM and cache studies

The [D-cache kit](dcache/README.md) counts data-cache misses by kernel symbol, to weigh a D-MEM placement. It is exploratory and stands apart from the tests below.

The [routed-throughput bench](nat/README.md) estimates how fast a kernel routes, on the clock of a cost model. It uses a QEMU patch of its own and stands apart too.

Both test kernels start with zero bytes in I-MEM, even when the calling
shell exports a firmware policy. The names `on` and `off` refer only to
the second Ethernet interface. Build a separate candidate tree and use the
[optional cache plugin and fixed-trace replay](icache/README.md) to test
placement. Ethernet tests run independently of this instrumentation.

## Tests

| Test | Kernel and DT | Cables | Checks |
|---|---|---|---|
| `n302r-lan-p1` … `n302r-lan-p4` | option on, `n302r.dtb` (eth0 = ports 1–4, VLAN 1; eth1 = port 0, VLAN 2) | LAN in port N | carrier on eth0, none on eth1; the guest pings the host (192.168.1.2); the host reaches the guest's TCP port 23; no WAN address on the LAN cable |
| `n302r-wan` | option on, `n302r.dtb` | LAN in port 4, WAN in port 0 | carrier on eth1; eth1 (10.0.2.15) pings slirp's 10.0.2.2 and eth0 still pings the host; PVIDs read back 2 on port 0 and 1 on ports 1–5 (`PVCR0..2`); the WAN capture carries no eth0 frame and no LAN address, and the LAN capture no eth1 frame and no WAN address |
| `single` | option off, `lidl.dtb` (eth0 = port 4) | LAN in port 4 | carrier on eth0, no eth1; ping and TCP as above |
| `dmem` | none: `dmem.elf` alone ([dmem/dmem.S](dmem/dmem.S)) | none | the SDRAM → D-MEM copy sequence of `imem.S` on a scratch area: loads and stores in the window reach D-MEM, the SDRAM behind the window and the 8 KiB after it keep their content, D-MEM keeps its content while off and follows the window |

A full run boots the kernel six times and takes about 20 seconds on an Apple M-series host; `dmem` boots no kernel. `n302r.dtb` comes from `dts/rtl8196e-totolink-n302r-plus.dts`, the TOTOLINK N302R Plus board. It is carried here until that board is added to `files-<line>/arch/mips/boot/dts/realtek/`, and then `build.sh` should build it from there.

## How the kernel gets the devicetree

QEMU starts the CPU at the ELF entry with the UHI convention: `a0 = -2` and `a1` = the devicetree's KSEG0 address. `-append` replaces `/chosen/bootargs`, and `-initrd` sets `/chosen/linux,initrd-start` and `-end`. `plat_mem_setup()` takes a devicetree passed this way over the built-in one. The Realtek bootloader passes none, so a board boots as before.

## The model

The patches in `qemu/` add the Lexra RLX4181 CPU (`-cpu rlx4181`) and the `rtl8196e` machine to QEMU v11.1.4. `0001` to `0005` come from [openwrt-totolink-n302r](https://github.com/leon-wbr/openwrt-totolink-n302r) (`emu/qemu/` at commit `c95e689f6422c61cdcc29e53988d0a19bebdb228`, where `0005` is the second of two patches numbered `0004`); `0006` (direct boot), `0007` (D-MEM) and `0008` (a register description for the Lexra CPUs, so that a plugin can read the general registers) and `0009` (no `sync`, `sc` fails after an exception, PRId and TLB replacement, as measured on a Lidl gateway) were written for this repository. In that repository the model also boots a real N302R flash through the stock bootloader. Its `docs/emulator.md` describes every modelled block. The patches are vendored here, not fetched from there, so that a commit of this repository pins the exact model its tests ran on and the review covers the code that runs. They are GPL-2.0-or-later, as QEMU is.

What the tests rely on:

- **CPU side of the switch.** Packet-header and mbuf descriptor rings with OWN/WRAP, TX on `CPUICR.TXFD`, `CPUIIMR`/`CPUIISR` on interrupt source 15, `EXCLUDE_CRC`.
- **Ports.** `-M rtl8196e,lanport=N` puts the `-nic` cable in port N, and `pN=ID` puts `-netdev ID` in port N. A cabled port has link at 100/full in `PSRP` and on its PHY, and the other ports have no link.
- **What reaches the CPU.** Broadcast and multicast, unicast to a MAC in a valid NETIF entry, unicast with a toCPU entry in the L2 table, or everything when `FFCR` traps unknown unicast.
- **Received frames.** Each one arrives with `ph_portlist` = its cable's port and that port's PVID from `PVCR`.
- **D-MEM.** 8 KiB of data RAM laid over physical memory where the COP3 data window (`DW base`) sits, on from a 0 → 1 edge of `CCTL` bit 10 to one of bit 11. Off keeps the content, and D-MEM is addressed by the offset in the window. Only the CPU sees it: the switch's DMA reads the SDRAM behind the window. The platform keeps `.dram` empty, so no kernel here turns the window on; `dmem` is what exercises it.

What it does not model, and so what these tests cannot catch:

- **No L2 or VLAN switching between ports.** A frame the CPU sends reaches every cable whose port is in its `ph_portlist`, and an ASIC lookup (`PKTHDR_HWLOOKUP`) reaches the `lanport` cable only. The VLAN and L2 tables are stored, not obeyed. The tests check the driver's port choice and the PVIDs it programs, not the ASIC's forwarding between LAN jacks.
- **Checksums and CRC.** The RX checksum-OK bits are always set, and the CRC is never checked.
- **PHYs.** MDIO answers at once, from five generic MII PHYs.
- **DMA coherency.** Descriptors and buffers remain coherent in the emulator. The optional instruction-cache plugin cannot detect missing DMA flushes or invalidations.
- **I-MEM.** The machine stores the COP3 instruction-window registers and executes code from SDRAM. The plugin accounts for instruction fetches in the linked I-MEM interval without changing guest timing.
- **D-MEM, where the model differs from the chip or was a guess.** The model moves the window at once when `DW base` is written while it is on, takes the window as 8 KiB whatever `DW top` says (a mismatch is logged under `-d guest_errors`), serves instruction fetches in the window from D-MEM, and applies the window to KSEG1 accesses. A board measured on 2026-12-26 agrees on the moved base and on KSEG1; it differs on the other two: the top register ends the window, and fetches read the SDRAM (`docs/ARCHITECTURE.md`, "I-MEM and D-MEM"). `dmem` depends on none of it. D-MEM costs and saves nothing in the emulator: the test says the sequence is correct, not that a placement is worth it.
- **Host timing.** TCG throughput and timer delivery depend on the host. A fixed trace keeps the execution stream constant when comparing placements. It cannot reproduce timing feedback such as a change in NAPI batching.
- **No PCIe, Wi-Fi or UART1.** The Lidl EFR32 bridge has nothing to talk to.
