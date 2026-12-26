# RTL8196E architecture reference

What the RTL8196E and its RLX4181 core are, as far as this project knows, and
how it knows it. Use it to look a fact up before writing code against it.

Other files go further on their subject: [PORTING.md](PORTING.md) (what a new
kernel line must keep), [TOOLCHAIN_UPDATE.md](../toolchain/TOOLCHAIN_UPDATE.md),
"Lexra constraints", and the `DESIGN.md` of each driver.

**State of knowledge: 2026-12-26.** The sources disagree with each other in
several places. Those are listed in [Contradictions](#contradictions-between-sources);
what nobody has settled is in [Open points](#open-points).

## How to read the tags

| Tag | Meaning | Weight |
|---|---|---|
| **[board]** | measured on a Lidl gateway | the reference; one board, unless said otherwise |
| **[kernel]** | the port programs it this way and boards run it | true for the use made of it, not for the rest of the block |
| **[Realtek]** | RTL8196E-CG datasheet, Rev. 1.0, 2012 | a claim about this chip; wrong at least once |
| **[SDK]** | Realtek SDK 3.4.7.3, kernel or boot code | what the vendor's code does or names |
| **[Lexra]** | LX4380 data sheet, release 2.1, 2002 | a claim about a *sibling* core; see [Which core](#which-core) |
| **[QEMU]** | seen only in the model that `tests/qemu` runs ([rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu)) | says what the model does, nothing about silicon |
| **[inferred]** | deduced from the above, reasoning given | to be confirmed |

No measurement has been made on the Sengled board: what is said of it comes from
its devicetree.

## Overview

| | | |
|---|---|---|
| CPU | RLX4181, big-endian, MIPS I with extensions, single core, no FPU | [kernel] |
| CPU clock | 400 MHz nominal, set by a strap, 380 with some serial adapters connected; see [Clocks](#clocks-and-straps) | [board] |
| Peripheral (LX bus) clock | 200 MHz: feeds the UARTs and the timer divider | [kernel] |
| I-cache | 16 KiB, 2 ways, 16-byte lines | [board] |
| D-cache | 8 KiB, 2 ways, 16-byte lines, write-back, not coherent with DMA | [board], [kernel] |
| I-MEM / D-MEM | 16 KiB / 8 KiB on-chip SRAM | [Realtek], [kernel] |
| TLB | 32 entries, 4 KiB pages, 6-bit ASID | [board], [kernel] |
| DRAM | 16-bit SDR, DDR1 or DDR2 | [Realtek] |
| Flash | SPI NOR, up to 16 MiB | [Realtek] |
| Network | switch with five 10/100 PHYs, plus a CPU port | [Realtek], [kernel] |
| Other | 2 UARTs, 2 timers, watchdog, GPIO, PCIe x1 host, USB 2.0 | [Realtek] |

PCIe and USB have no driver here and no board of this repository uses them.

## CPU core

### Which core

- `PRId` reads `0x0000cd01` on the Lidl board [board]. The LX4380 data sheet
  gives that very value for the LX4380 [Lexra]. The QEMU model returns it too.
- Realtek calls the core RLX4181 and never mentions the LX4380 in the sources
  searched [SDK].
- The RLX4181 is **not** an unmodified LX4380. The data sheet turns
  `lwl`/`lwr`/`swl`/`swr` into no-ops and does not mention `ll`, `sc` or `sync`;
  the board executes the first four and `ll`/`sc` natively [board]. The COP3
  registers that place the on-chip memories are not in the data sheet either.

So `-march=lx4380` is a sound choice, and the LX4380 data sheet is the best
description available, but nothing it says is proven for this chip until a board
has shown it.

### Instructions

| Instructions | On the RLX4181 | |
|---|---|---|
| MIPS I integer set | native | [kernel] |
| `lwl` `lwr` `swl` `swr` | native, right values | [board] |
| `ll` `sc` | native; see below | [board] |
| `movn` `movz` | native, right values | [board] |
| `mad` `madu` `msub` `msubu` | native, right values | [board] |
| `div` `divu` | native: compiled code uses them everywhere and the kernel has no emulation | [kernel] |
| `sync` | **not implemented**: the kernel emulates it, about 1.2 µs each | [board] |
| `rdhwr $3, $29` (TLS) | emulated by a fast path, about 170 ns | [board] |
| `mul` `clz` `teq` | illegal | [board] |
| 64-bit integer, `ddiv` | none: a 32-bit core, hence `div_u64()` in kernel code | [kernel] |
| MIPS16 | announced by the datasheet, enabled in Kconfig, not probed | [Realtek] |

Consequences:

- The kernel is built with `cpu_has_llsc` 0 and disables interrupts for its
  atomics. `ll`/`sc` would also be enough there, on a single core; nobody has
  measured that they would be faster.
- **`ll`/`sc` protect against interrupts and other processes, and nothing else.**
  `ll` sets a flag, an exception or an `sc` clears it, and `sc` stores if it is
  set; `rfe` alone does not clear it. The address does not count, and nobody
  watches the word: `sc` succeeds after a store to the same word by the CPU, after
  a write to it by the DMA of the switch, and after an `ll` of another word
  [board]. The same holds cached and uncached. Never guard a word shared with DMA
  this way.
- Every `sync` in user space is a trap. The toolchain's musl and GCC
  leave it out of their atomics; a program built with a recipe older than that
  change still pays for it.
- The divider is iterative: `mflo` waits 19 cycles after `divu`, and 3 after
  `mult` [board].

### Pipeline

Seven stages, single issue [Lexra]. Branches are predicted taken [Lexra]. Cycles
lost, on top of the one each instruction takes [board]:

| Case | Cycles |
|---|---|
| branch not taken | 2 |
| `jr` | 2 |
| loaded register used two instructions after the load | 1 |
| load of the word just stored | 2 |

**A load has a delay slot**: the instruction right after a `lw` still reads the
old value of the register [board]. `ll` and `sc` do not have this delay [board].
The assembler fills the slot by itself, except under `.set noreorder`, where a
`nop` or an unrelated instruction is needed. QEMU does not model it, so assembly
that passes there may still be wrong.

The kernel's delay-loop calibration gives 390 to 395 BogoMIPS at 400 MHz, close to one
instruction per cycle for a taken two-instruction loop, which fits [board].

There is no CP0 `Count`/`Compare` and no performance counter. All timing goes
through the SoC timer.

### CP0 registers

Those the port or the manual gives a role to. R3000 layout unless noted.

| Register | Role | |
|---|---|---|
| `$0` Index, `$1` Random, `$2` EntryLo, `$10` EntryHi | R3000-style TLB | [kernel] |
| `$4` Context, `$8` BadVAddr, `$14` EPC | as on R3000 | [kernel] |
| `$6` Wired | reads 4 [board]; read-only, fixed by the hardware [Lexra]; see [TLB](#tlb) | [board], [Lexra] |
| `$12` Status, `$13` Cause | R3000 interrupt stack (`rfe`); Status bit 31 (CU3) opens COP3 | [board] |
| `$15` PRId | see above | [board] |
| `$16` Config | reads zero: no cache geometry to be had from it | [board] |
| `$20` CCTL | cache and on-chip memory commands | [kernel] |
| `lxc0 $0` ESTATUS, `$1` ECAUSE, `$2` INTVEC | the eight extra interrupt lines, via `mtlxc0`/`mflxc0` | [Lexra], [SDK] |

COP3 is not open in ordinary kernel context: Status there has CU3 clear, and an
`mfc3` traps (coprocessor unusable) [board]. Code that touches COP3 sets the bit
and restores it.

### Exceptions

| Vector | Address | |
|---|---|---|
| Reset | `0xbfc00000` | [kernel] |
| User TLB refill | `0x80000000` | [kernel] |
| Everything else | `0x80000080` | [kernel] |
| The last two with BEV = 1 | `0xbfc00100`, `0xbfc00180` | [Lexra] |
| LOPI lines | base in `INTVEC`, 8 bytes per line; the base keeps bits 31:6, so it is aligned on 64 bytes | [board] |

## Memory

### Address space

| Virtual | Physical | Use |
|---|---|---|
| `0x00000000`–`0x7fffffff` | by TLB | user |
| `0x80000000`–`0x9fffffff` (KSEG0) | `& 0x1fffffff` | cached, no TLB |
| `0xa0000000`–`0xbfffffff` (KSEG1) | `& 0x1fffffff` | uncached, no TLB |
| `0xc0000000`– (KSEG2) | by TLB | kernel mappings |
| from `0xff000000` | none | uncached, unmapped, reserved for the core [Lexra] |

Physical map, as the devicetree and the boot code use it [kernel]:

| Physical | Contents |
|---|---|
| `0x00000000` | DRAM |
| `0x18000000` | system controller, memory and SPI controllers, UARTs, interrupts, timers, GPIO |
| `0x18010000` | Ethernet CPU interface (DMA rings) |
| `0x1b000000` | switch tables (indirect access) |
| `0x1b800000` | switch core registers |
| `0x1fc00000` | boot flash |

The SDK gives the on-chip memories physical addresses of their own,
`0x00c00000` (I-MEM) and `0x00c04000` (D-MEM) [SDK]. Those addresses lie in DRAM.
The port never uses them that way: it maps the memories over DRAM ranges of its
choice.

### Caches

| | I-cache | D-cache | |
|---|---|---|---|
| Size | 16 KiB | 8 KiB | [Realtek] |
| Ways × way size | 2 × 8 KiB (512 sets) | 2 × 4 KiB (256 sets) | [board] |
| Line | 16 bytes | 16 bytes | [SDK]; fits the measurements |
| Line load, SDRAM row open | 146 ns | 135 ns | [board] |
| Line load that opens a row | about 62 ns more | about 62 ns more | [board] |
| Replacement | – | LRU or FIFO, not told apart | [board] |

Both geometries come from timing in KSEG0. The D-cache was measured by two
separate probes that agree. The line loads were timed from user space, on
2026-12-26; the conflict misses of the geometry probes, about 200 and 190 ns,
open a row each time and agree with them.

- Physically indexed and tagged [Lexra], so no aliasing to handle. The indexing
  of the I-cache was confirmed [board].
- **No snooping.** Every DMA path writes back and invalidates by hand
  (`ARCH_DMA_MINALIGN` is 16).
- **A store that misses does not allocate a line** [board]: the word goes to
  memory and the cache stays as it was. A copy therefore leaves its destination
  out of the cache.
- A store that hits stays in the line, and memory keeps the old value until a
  write-back [board].
- An uncached (KSEG1) load of a line that is dirty in the D-cache returns the new
  value, and writes the line back [board]. This is one probe, on one line: DMA
  code still writes back by hand.
- A read may overtake buffered writes, except in the same line, or when the
  read is uncached or an uncached write is pending [Lexra].

SDRAM behind the caches, on the Lidl board: rows of 1 KiB, one open in each of four
banks of 8 MiB; a write closes the row for the next read; about seven writes wait in
a buffer. An uncached load takes 121 ns, 188 in another row [board]. The full
list of costs is in [tests/qemu/nat/README.md](../tests/qemu/nat/README.md), "Costs".

Operations [kernel]:

| Scope | How |
|---|---|
| One D-cache line | `cache` op `0x11` invalidate, `0x15` write back and invalidate, `0x19` write back |
| Whole D-cache, whole I-cache | `CCTL` |
| One I-cache line | **does not exist**: any I-cache invalidation is total |

`CCTL` (CP0 `$20`) starts a command on a 0 to 1 transition: write the bit as 0,
then as 1.

| Bit | Command | |
|---|---|---|
| 0 | invalidate D-cache, **losing dirty lines** | [Lexra], [SDK] |
| 1 | invalidate I-cache | [Lexra], [SDK] |
| 3:2 | I-cache locking | [Lexra] |
| 4 / 5 | fill I-MEM and turn it on / turn it off | [Lexra], [board] |
| 6 | "I-MEM on" in the SDK; **does nothing** after bit 5 | [SDK], [board] |
| 7 | **does nothing**, alone or with bit 6: it leaves I-MEM, D-MEM and both caches as they were, and locks no I-cache line | [board] |
| 8 | write back D-cache | [Lexra], [kernel] |
| 9 | write back and invalidate D-cache | [Lexra], [kernel] |
| 10 / 11 | D-MEM on / off | [Lexra], [board] |

Bits 0, 8 and 9 must not be combined [Lexra].

### I-MEM and D-MEM

On-chip SRAM laid over a window of DRAM addresses. COP3 registers place the
window, by physical address:

| | Base, top | Alignment | Loading |
|---|---|---|---|
| I-MEM | `$0`, `$1` | 16 KiB | hardware: `CCTL` bit 4 copies the DRAM under the window |
| D-MEM | `$4`, `$5` | 8 KiB | software: see `imem.S` for the copy in stages |

`$2`, `$3`, `$6` and `$7` are for a second bank that this chip does not have
[SDK].

What each access reaches when its address is in the window [board]:

| Access | I-MEM window | D-MEM window |
|---|---|---|
| Fetch through KSEG0 | **I-MEM** | DRAM |
| Fetch through KSEG1 | DRAM | DRAM |
| Load or store through KSEG0 | DRAM | **D-MEM** |
| Load or store through KSEG1 | DRAM | **D-MEM** |

So uncached means "bypasses I-MEM" but not "bypasses D-MEM": a store through
KSEG1 into the D-MEM window never reaches DRAM.

Both windows [board]:

- The top register ends the window. Base and top keep no bit below 1 KiB, so a
  window ends on a multiple of 1 KiB.
- A new base takes effect at once, without a new `CCTL` edge. The on-chip content
  stays and is then seen at the new place.

I-MEM [board]:

- The copy is taken once, at the fill. Code written to DRAM later does not run
  until the next fill: code patched at run time must stay out of the window.
- A fill copies no more than the window: what lies above the top register keeps
  its former content.
- **A fill reads DRAM, not the D-cache.** Write the D-cache back first, as
  `imem.S` does, or it copies stale code.
- The fill starts on the 0 to 1 edge only; a bit held at 1 does nothing more.

D-MEM [board]:

- 8-, 16- and 32-bit accesses work. The DRAM just outside the window is untouched.
- Turning D-MEM off keeps its contents; the staged copy depends on that.
- Against data already in the D-cache it gains nothing up to 4 KiB, and about
  2.4 ns per read at 8 KiB, where the D-cache starts to thrash. No kernel object
  tried so far justified the placement.

Rules that follow:

- **Never put a DMA buffer or descriptor under either window.** The DMA of the switch
  reads and writes the DRAM behind it, never the on-chip memory [board], as on the
  LX4380 for D-MEM [Lexra]. The CPU and the switch would see two different copies.
- Keep the two windows apart. Where they overlap, fetches read I-MEM, loads and
  stores D-MEM, and a fill copies the DRAM behind D-MEM, not what D-MEM holds
  [board]. The overlap itself hangs nothing; a kernel that overlapped them once hung,
  for a reason not established.
- Align the base to the size of the memory. The register accepts a multiple of
  1 KiB, but the window then serves nothing [board]: tried 1 and 4 KiB off for I-MEM,
  4 KiB off for D-MEM.
- The contents after reset are undefined.

I-MEM placement is a firmware policy: [kernel/imem/README.md](../kernel/imem/README.md).

### TLB

- 32 entries: load latency is flat up to 27 pages and climbs from 28 [board].
- **4 wired entries**: `Wired` reads 4 [board], and `tlbwr` replaces the other 28,
  which is where the latency climbs. The LX4380 data sheet says the same [Lexra].
- EntryHi and EntryLo have the R3000 layout: 6-bit ASID at bits 11:6 [kernel].
- After a TLB write, wait 5 cycles before fetching and 3 before a load or store
  through the entry [Lexra].

A full flush must therefore start at `Wired`, not at R3000's fixed 8. The port
reads the register, which is right whatever its value.

## Interrupts

Two levels: the SoC controller (`0x18003000`) masks 32 sources and routes each to
one CPU line through a 4-bit field.

| Register | Offset | |
|---|---|---|
| GIMR, GISR | `0x00`, `0x04` | mask, status |
| IRR0–IRR3 | `0x08`–`0x14` | routing, 4 bits per source, source 0 in the low bits of IRR0 |

| Source | Bit | Line used by the port |
|---|---|---|
| Timer 0 | 8 | IP7 |
| UART1 | 13 | IP4 |
| Switch | 15 | IP3 |
| UART0 | 12 | IP2 |
| Timer 1 / USB OTG / GPIO / PCIe | 9 / 11 / 16 / 21 | not routed by the port |

The board reads IRR1 back as `0x30420007`, which is this routing [board]. The
order in which the port serves lines, IP7, IP4, IP3, IP2, is **software**:
`plat_irq_dispatch()`.

Routing values 8 to 15 select the LOPI lines, eight vectored interrupts outside
the R3000 Status/Cause pair [SDK]. Realtek's kernel uses them; this port does
not. Priority is IP15 highest to IP8 lowest, all above IP7–IP2 [board]. The LX4380
data sheet says the same, and puts IP1 and IP0 below too [Lexra]. `ESTATUS` masks
the lines in bits 23:16, `ECAUSE` shows them in the same bits: IP8 is bit 16
[board].

## Clocks and straps

`0x18000008` holds what the strap pins said at power-up. The kernel prints it as
the third word of its `BOOTSTRAP` line. Fields as Realtek's boot code names them
[SDK]:

| Bits | Field | Lidl, `0x00900218` |
|---|---|---|
| 2:0 | boot source | 0: SPI |
| 4:3 | DRAM type | 3: DDR1 |
| 12:10 | DRAM clock | 0: 156.25 MHz |
| 16:13 | CPU clock | 0: 400 MHz; 2 is 380 MHz, measured |
| 23 | "ever rebooted once" | 1; see [Watchdog](#timers-and-watchdog) |

The boot code's own CPU frequency table is for another chip of the family; the
values above are the datasheet's, except where measured.

**A serial adapter on the UART0 pins can start the CPU at 380 MHz instead of 400.**
The same Lidl gateway, powered on twice on 2026-12-26 [board]:

| | Strap | CPU field | CPU | BogoMIPS |
|---|---|---|---|---|
| adapter connected | `0x00104218` | 2 | 380.0 MHz, timed by a probe | 369.7 |
| adapter removed | `0x00100218` | 0 | 400 MHz, from the strap | 390.1 |

- One of the CPU clock strap pins is the UART0 transmit pin [Realtek]. The adapter
  probably pulls it up while the chip reads its straps [inferred].
- It is one power-on each way, on one board with one adapter. The older logs agree
  without proving it: 14 serial captures read 380 MHz on that gateway or on others of
  the same model. Of the maintainer's three at 400 MHz, two follow a change of clock
  made by the boot loader; the third is an excerpt from an unidentified board.
- Not every adapter does it: another user's serial capture reads 400 MHz.
- A watchdog reset or a reboot does not read the pins again: powered on without the
  adapter, the board kept 400 MHz through two reboots after the adapter was plugged
  back in [board]. So connect it once the board is on.
- The boot loader's "CPU: 400MHz" banner is a fixed text. Read the `BOOTSTRAP` line.

**Before a timing or a throughput test, power the board on without the adapter and
check that `BOOTSTRAP` reads `100218` or `900218`.** At 380 MHz the CPU is 5 % slower:
do not compare the figures with others taken at 400.
The register is not read-only: Realtek's boot code changes the CPU clock by
writing the field, under a bus lock and with the core asleep until a timer wakes it
[SDK], and that sequence has moved a Lidl gateway from 380 to 400 MHz [board]. A
plain write is not that sequence.

Other clocks:

| Clock | Value | |
|---|---|---|
| Reference | 25 MHz (40 MHz possible) | [kernel], [Realtek] |
| LX bus | 200 MHz | [kernel] |
| Timer and watchdog tick | 25 kHz = LX bus / 8000 | [kernel] |
| DRAM | 155.5 MHz, by the timing of the SPI controller; the strap says 156.25 | [board] |
| SPI flash | the **DRAM** clock / divider, not the LX bus | [Realtek], [board] |

## Peripherals

Offsets are from `0x18000000`; add `0xa0000000` for the KSEG1 address. The
drivers carry the bit definitions.

| Offset | Block | Driver |
|---|---|---|
| `0x0000` | chip id (`0x8196e001`), revision, straps, clock control (`0x10`) | `setup.c`, syscon |
| `0x0040`, `0x0044` | `PIN_MUX_SEL`, `PIN_MUX_SEL_2` | shared, through syscon |
| `0x1000` | memory controller | boot loader only |
| `0x1200` | SPI flash controller | `spi-rtl819x.c` |
| `0x2000`, `0x2100` | UART0, UART1 | `8250_rtl819x.c` for UART1 |
| `0x3000` | interrupt controller | `irq-rtl819x.c` |
| `0x3100` | timers | `timer-rtl819x.c` |
| `0x311c` | watchdog | `rtl819x_wdt.c` |
| `0x3500` | GPIO | `gpio-rtl819x.c` |
| `0x10000` | Ethernet CPU interface | `rtl8196e-eth` |

### UARTs

16550-compatible, 16-byte FIFOs, one register every 4 bytes, clocked at 200 MHz
[kernel]. Only UART1 has hardware flow control [Realtek].

### Timers and watchdog

- Two 28-bit counters, held in bits 31:4 of their registers. Timer 1 is the
  clocksource, Timer 0 the clock event [kernel].
- One divider serves both timers **and** the watchdog. At 25 kHz the clocksource
  resolution is **40 µs**, and the longest watchdog window is about 671 s
  (2^24 ticks).
- Watchdog control, `0x1800311c`: `0xa5` in the top byte stops it, any other
  value lets it run; bit 23 clears the count [Realtek], [kernel].
- A software reboot *is* a watchdog expiry [kernel].
- **Reset cause: do not trust bit 20 of `0x1800311c`.** The datasheet makes it
  the watchdog indicator; on the board it is clear after every watchdog reset
  seen. **Bit 23 of the strap register** is the one to read: clear after a
  power-on (two recorded, 2026-12-26), set after every watchdog reset [board].
  Realtek's boot code tests it to print "Reboot Result from Watchdog Timeout!". A
  software reboot sets it too, being a watchdog expiry. The watchdog driver
  reads it since v1.13; before, its "last reset" line always said power-on.

### GPIO and pin multiplexing

One 32-line bank, ports A to D of 8 bits, line *n* = bit *n*. The datasheet
exposes at most 16 of them on the package. A pad reaches the GPIO block only if
its field in `PIN_MUX_SEL` or `PIN_MUX_SEL_2` says so, and several drivers write
those registers: always a masked update through the syscon regmap. B2 to B6 are
shared with the port LEDs. See `drivers/gpio/DESIGN.md`.

### SPI flash

Polled, 4 bytes at a time in this port; no DMA. The divider is an even value from 2
to 16, of the DRAM clock: each step of 2 adds 411.5 ns to a read of 4 bytes, two more
periods for each of 32 bits at 155.5 MHz [board]. A read also costs about 130 ns
whatever the divider. The port divides by 6, 25.9 MHz. Up to `spi-rtl819x` v1.3 it
took the parent for 200 MHz and divided by 8, 19.4 MHz. The whole flash of a Lidl
gateway reads the same at both speeds [board].

### Ethernet

A switch with five PHY ports (0 to 4); the CPU is port 5, mask `0x20`.

| Window | Contents |
|---|---|
| `0x18010000` | CPU interface: control, ring bases, interrupt mask and status |
| `0x1b000000` | tables, by type: L2 (0), interfaces (4, 8 entries), VLAN (6, 16 entries) |
| `0x1b800000` | switch core: PHY access, port configuration and status, VLAN, queues |

DMA model [kernel]:

- Rings of 32-bit entries: a descriptor address, with bit 0 = owned by the
  switch and bit 1 = last entry of the ring. Up to six receive packet rings.
- Each entry points to a packet header (20 bytes), which points to a buffer
  descriptor (32 bytes), which points to the data. Big-endian bitfields.
- The switch ignores the segment bits of an address, so KSEG0 and KSEG1 pointers
  both work. The CPU side still has to manage its cache.

Interrupt status (`0x1801002c`):

| Bits | Meaning | |
|---|---|---|
| 8:3 | packet received, one bit per ring | [kernel] |
| 16 | buffer descriptors exhausted | [board] |
| 22:17 | packet headers exhausted, one bit per ring | [kernel]; bit 17, ring 0: [board] |
| 31 | link change | [kernel] |

The mask register (`0x18010028`) uses the same bits: bit 16 enables the buffer
runout, bit 11 does nothing for it. It keeps `0x807ffffe` of what is written
[board]. With neither headers nor buffers, only the header bit is raised [board].

The driver's recovery relies on bits 22:17 only.

## Boot

1. The core starts at `0xbfc00000`, in the SPI flash. An internal boot ROM exists
   and other straps select it [Realtek].
2. Stage 1 sets up the UART and the clocks, calibrates the DDR controller and
   copies stage 2 to DRAM.
3. Stage 2 finds the kernel in flash, or loads one over the network, and jumps
   to it.
4. The kernel fills I-MEM if a policy put code there, then starts.

A watchdog reset does not clear DRAM: the boot loader's "stay in download mode"
flag is a word left in high memory across the reset.

## Boards

| | Lidl Silvercrest gateway | Sengled Smart Hub G4 (E39-G8C) |
|---|---|---|
| Devicetree | `rtl8196e.dts` | `rtl8196e-sengled-e39-g8c.dts` |
| DRAM | 32 MiB | 64 MiB |
| Ethernet jack | port 4 | port 0 |
| Status LED | B3 | B4 |
| Reset button | B1 | B6 |
| Radio reset | B4 | B3 |
| Radio UART flow control | RTS/CTS | none |
| `PRId` | `0x0000cd01` | not read |

## Contradictions between sources

The board has settled all of these. They stay here as warnings for whoever reads the
source.

| Subject | The source says | The board says |
|---|---|---|
| `CCTL` bits 7:6 | SDK: bit 6 is I-MEM on. `lxregs.h` of the older ports: IROM on/off, or I-cache lock | they do nothing; bit 4 turns I-MEM on, bit 5 off |
| Buffer runout bit | one SDK header: status bit 11, and enable bit 11 | 16 for both, as the other SDK headers give for the status |
| Watchdog reset flag | datasheet: `0x1800311c` bit 20 | always clear; read strap bit 23 |
| DRAM clock on Lidl | the gateway's boot loader names its DDR timing value "193 MHz" | 155.5 MHz, as the strap says. The memory works with that value |

Mistakes found in this repository's own files are corrected there and not listed.

## Open points

| Point | What would settle it |
|---|---|
| Is the serial adapter the only cause of the starts at 380 MHz | more power-ons with and without it, on several boards and adapters, `BOOTSTRAP` line each time |
| Anything on the Sengled board | the same probes there |

Most of these need a test kernel or a bare-metal program, hence a board with a
serial console or someone beside it.

## Sources

- **Board**: instructions, TLB timing, `PRId`, reset cause and load delay
  (2026-12-24, user-space probes); I-cache geometry and
  CP0 `Config` (2026-08-08); D-MEM integrity and latency, D-cache geometry
  (2026-08-09); D-cache geometry again (2026-12-20); `Wired`, the I-MEM and D-MEM
  windows, what DMA sees of them and the D-cache on stores (2026-12-26, two
  bare-metal programs run from RAM); `ll`/`sc`, LOPI, runout bits, CPU and SPI
  clocks, straps (2026-12-26, a third one, `core-probe`); `CCTL` bit 7 (2026-12-26,
  `cctl-probe`); pipeline, cache and SDRAM costs (2026-12-26, user-space
  probes, `tests/qemu/nat/README.md`). The cache probes are
  `icache_probe.c` and `dcache_probe.c` in `arch/mips/realtek/`; the D-MEM probe
  was not carried over to this repository. The `Config` value was copied by hand
  from the session, not captured to a file.
- **Realtek**: *RTL8196E-CG Datasheet*, Rev. 1.0, 29 June 2012; SDK 3.4.7.3,
  Linux 3.10 tree (`arch/rlx`) and boot code.
- **Lexra**: *LX4380 Data Sheet*, release 2.1, February 2002; chapters 3
  (instructions, exceptions, LOPI), 4 (MAC and divider), 5 (MMU), 7 (local
  memories) and 8 (write buffer).

The Realtek and Lexra documents carry confidentiality notices. This file states
facts in its own words and does not reproduce them.
