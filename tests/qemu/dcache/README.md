# Count D-cache misses on the QEMU guest

An exploratory TCG plugin: it models the RLX4181 data cache and reports which
kernel data misses under a workload, to judge whether a **D-MEM** placement
could pay before trying one on hardware. The platform still places nothing in
D-MEM and has no `.dram` selection mechanism; this kit only measures.

Read the [QEMU kit](../README.md) first. The plugin needs the QEMU built by
`build_qemu.sh`: a stock QEMU does not let a plugin read the general registers of
this CPU, without which `cache` and `CCTL` cannot be followed. The plugin itself and
its self-test are in [rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu)
(`plugins/dcache.c`, `selftest/test_dcache.py`); `capture.py` here runs it on a kernel.

```bash
export PATH="$PWD/x-tools/mips-lexra-linux-musl/bin:$PATH"
kit=tests/qemu
"$kit/build_qemu.sh"
"$kit/build.sh"
"$kit/icache/build.sh"            # the plugins, out/dcache.so among them

work=$(mktemp -d)
for ways in 1 2 4; do "$kit/dcache/capture.py" "$work/ways-$ways" --ways $ways; done
```

## What is known of the cache, and what is assumed

| | Value | Source |
|---|---|---|
| Size | 8 KiB | RTL8196E datasheet; `c-lexra.c` |
| Line | 16 bytes | `c-lexra.c`, `cpu-feature-overrides.h` |
| Write policy | write-back | `c-lexra.c` |
| Associativity | 2 ways of 4 KiB | measured: `dcache_probe.c` on a Lidl board, 2026-12-20; `ways=2` is the default, `1` and `4` stay selectable |
| Replacement | LRU | consistent with the board (LRU or FIFO: a cyclic walk cannot tell them apart) |
| Store miss | goes to memory, loads no line | measured on a Lidl board, 2026-12-26 |
| Indexing | physical | assumed |

The probe read the associativity on a board as `icache_probe.c` did for the
I-cache: a conflict step at three lines for strides of 4, 8 and 16 KiB, at
five for 2 KiB, and a partial step at ten for 1 KiB, matching 2 ways of 4 KiB
with LRU or FIFO replacement. A conflict miss cost about 192 ns per load. The
probe reads KSEG0 and only loads, so it says nothing of the indexing mode.

Invalidations are followed from the instructions the kernel runs:
`cache 0x15, off(base)` drops one line, and a 0 → 1 edge of `CCTL` bit 0 or
bit 9 empties the cache. KSEG1 and device accesses do not touch the cache.

## What `capture.py` reports

The interval of the workload, between two reads of `/proc/version`:

- `counts`: loads, stores and misses by kernel and by user code (`k_miss`, `u_miss`:
  lines loaded; `k_smiss`, `u_smiss`: stores that missed), accesses in
  the window, uncached accesses, invalidations.
- `kseg0_lines`: where the accesses to cached KSEG0 lines fall. *Static
  data* is the image's `.data` and `.bss`, by symbol. *Outside the image* is
  everything allocated at run time (socket buffers, slab, page cache) and the
  init memory freed after boot: D-MEM cannot hold it.
- `best_8k_of_static_data`: the static objects that miss most per byte, up
  to 8 KiB, with the misses and the accesses they carry.
- the 15 static symbols with the most misses.

The raw plugin output (`out=` file, format in the header of the plugin) holds
more than this report reads. Every miss that loads a line gets one class:

- **first** — the line was never touched before;
- **inval** — the line was dropped by `cache 0x15` or a CCTL flush since its
  last access;
- **capacity** — a fully associative LRU cache of the same 8 KiB would miss
  too;
- **conflict** — only the set mapping causes it.

The classes are counted per data line (`D`), per instruction (`P`, with the
`$sp`-based accesses apart) and per set (`S`). Payload passes after a DMA
invalidate show up as `inval`. A working set larger than the cache shows up
as `capacity`. Only `conflict` is what a different placement or colouring
could remove.

`--window LO:HI` gives the plugin a candidate placement: accesses to that
KSEG0 range bypass the cache and are counted as `w_load` and `w_store`. The
window is a what-if of the plugin. The guest does not turn D-MEM on and the
kernel's data does not move, so only a range that is contiguous in today's
image can be tried this way.

## Limits

- **Misses, not throughput.** On the I-MEM side the avoided misses followed
  the measured throughput; nothing shows yet that the same holds for data.
- **The window has a cost the emulator does not see.** On hardware an access
  through the data window was slower than a D-cache hit: ring metadata that
  was already cache-resident lost 4 % of UDP TX once moved to D-MEM (see
  `imem.S`). Weigh the misses a placement avoids against the accesses it
  sends through the window; both are reported.
- **`best_8k_of_static_data` is a first-order bound.** It leaves the rest of
  the cache as it was (the lines it frees would change other evictions) and
  takes whole objects where they lie.
- **Live runs differ.** Two captures do not execute the same instruction
  stream, so counts move by a few percent from run to run, and a difference
  between two values of `ways` includes that noise. There is no fixed-trace
  replay for data as there is for instruction fetches.
- **The stock workload is one ping** from a BusyBox shell. It says little
  about a loaded gateway: pass `--command`, or a firmware's initramfs and
  workload in another OUT directory, as for the [I-cache kit](../icache/README.md).
- CPU execution speed, the write-back cost of an eviction, DMA and timing
  feedback are outside the model.
