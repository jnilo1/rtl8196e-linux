# Routed throughput under QEMU, on the clock of a cost model

`tests/qemu` checks that the Ethernet driver works. This bench estimates how
fast the kernel routes: NAT throughput and CPU use by GRO mode, software flow
offload, I-MEM policy and kind of traffic, without a router on the desk.
**It is meant to tell which way a change moves the throughput, and about how far. Trust a
forecast change of 3 % or more (5 % for UDP RX), not one below 1.5 %: see "Changes". On a
gateway's own traffic its UDP and one-stream TCP figures are 2 to 4 % RMS from the board;
no routed figure has been checked on a board.**

## How it works

- `cost.so`, a TCG plugin (`plugins/cost.c` of
  [rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu)), counts instructions, models the pipeline stalls, the L1
  caches, the I-MEM window, the write buffer and the SDRAM rows, and moves the guest
  clock by what the code costs.
- `patches-wire/` of the same repository gives the switch model ports of 100 Mbit/s and a peer on a
  socket. QEMU hands it each frame with its arrival time and waits for the
  answer, so the peer lives in the guest's time: the load of the host changes
  nothing, and the same run gives the same figures to the last digit.
- `wire.py` is that peer: hosts with ARP, UDP, TCP (window scale, timestamps,
  SACK, congestion window) and an iperf3 client. It checks every checksum.
- `nat.py` boots a router (bridge with `eth0`, `eth1` masqueraded, the rules
  OpenWrt's fw4 writes) and measures one second per case.
- `calibrate.py` boots a firmware's own kernel and iperf3, and compares with
  what the board gave.

`build.sh` builds that variant in a tree of its own, `out/qemu-src/`, from the
revision of `../qemu.pin`: the CI image and the regression tests use the standard
one. They pass on both, with `wire=` unset.

## Use

Needs what `../README.md` lists, plus a C++17 compiler and zlib headers, and `mksquashfs` for the
calibration.

```bash
tests/qemu/build.sh
IMEM_POLICY=/path/to/policy.tsv tests/qemu/nat/build.sh   # without it: empty window
tests/qemu/nat/nat.py                                     # 54 cases x 4 passes, 160 s on 16 threads
tests/qemu/nat/nat.py --cases tcp1-down --confs on/0,off/1
tests/qemu/nat/calibrate.py VMLINUX DTB IPERF3
```

## Calibration

Use the iperf3 the board ran, not another build of the same version: one built
before toolchain `47102b79` contains `sync`, which the core traps. It runs about
20 of them per UDP datagram received and 16 per datagram sent, at 1.2 us or more
each. On the same kernel a board gives 47 Mbit/s of UDP RX with it and 70 without.

### Passes

Where the guest's pages land in the caches and the SDRAM moves the figures, as on a board
from one boot to the next. The same run always gives the same figures, but two kernels
never get the same layout, so a single run compares luck as much as code.

`nat.py` and `calibrate.py` run each case four times (`--passes`) and print the mean and
the standard deviation of one pass. Pass *i* makes a device register *i* ns dearer: that
changes no speed by itself, but the guest then gets its memory in another order. The
standard deviation of one pass is 1.6 % for TCP TX, 0.7 % for UDP TX and 2.8 % for UDP RX;
four passes halve it. A pass that carries no traffic counts as a failure, not as 0.

### Changes

Does a forecast change go the way of the board, and as far? First between any two of the
nineteen kernels below, within the 6.18 and the 7.x line:

| | Changes forecast | Same direction on the board | Size, model / board, changes of 5 to 10 % and over 10 % |
|---|---|---:|---:|
| TCP TX | 3 % or more | 42 of 42 | 5.0 / 6.8 and 17.5 / 19.0 % |
| | 1.5 to 3 % | 15 of 19 | |
| UDP TX | 1.5 % or more | 68 of 69 | 5.9 / 7.1 and 9.5 / 12.8 % |
| UDP RX | 5 % or more | 54 of 57 | 6.6 / 7.4 and 20.5 / 22.1 % |
| | under 5 % | 16 of 24 | |

The pairs share kernels, so they are not that many independent checks.

Then against eight A/B tests done on the board from August to December 2026, 12 passes
each: I-MEM policies, text padding, cache line size, DMA alignment, 6.18.68 to 6.18.70.
No cost was changed after seeing them; a few of their images are among the nineteen
kernels. All 22 comparisons that have a figure from the board:

| Change forecast | Same direction on the board |
|---|---:|
| 3 % or more | 6 of 6 |
| 1.5 to 3 % | 5 of 6 |
| under 1.5 % | 3 of 10 |

| Some of them | Model | Board |
|---|---:|---:|
| 7.3.9, new I-MEM policy, TCP TX | +5.5 % | +5.7 % |
| 6.18.51, text padding, TCP TX | +2.5 % | +2.2 % |
| 6.18.41, copy routines in I-MEM, TCP TX | +4.1 % | +2.0 % |
| 6.18.68 to 6.18.70, UDP TX (11 passes of 12, one had no traffic) | -3.7 % | -1.9 % |
| 6.18.68, `ARCH_DMA_MINALIGN` 128 to 16, UDP TX: a false alarm | -1.6 % | +0.2 % |

So the direction of a change of 3 % or more can be trusted (5 % for UDP RX, which also
moves by 2 to 4 % from boot to boot on the board); its size can be off by a factor of two.
More passes do not help below that: what is left is the error of the model. TCP RX
cannot be judged: every board since v4.2.0 is at the limit of the wire.

### Costs

In `costs.json`, in picoseconds. No cost is fitted on throughput. Those marked
"measured" come from user-space probes on a Lidl gateway, 2026-12-26; the time of the
probe's own loop is taken out.

| Key | Event | Cost | From |
|---|---|---:|---|
| `insn` | instruction, cached load or store included | 2.5 ns | 400 MHz; measured |
| `iline` / `dline` | I-cache / D-cache line loaded, SDRAM row open | 146 / 135 ns | measured |
| `tail` | next load from the line just loaded | 8 ns | measured |
| `row` / `wrow` | read / write that opens another row, on top | 62 / 78 ns | measured |
| `store` | word stored on a miss, bus time | 14.7 ns | measured |
| `overlap` | part of the last write a line load does not wait for | 45 ns | derived from the probes that mix loads and stores |
| `wback` | dirty line evicted, bus time | 53 ns | measured: about 50 ns seen with the row open, 11 otherwise |
| `ram` | uncached load, row open | 118 ns | measured: 121 ns, 188 in another row |
| `cop` | D-cache line operation (DMA paths) | 14.5 ns, plus its instruction | measured: 1.6 us to flush a full-size frame before TX (95 lines, write-back included) |
| `dmain` | byte received, bus time | 4 ns | measured on stores: 6 us per full-size frame |
| `dmaout` | byte sent, bus time | 1.5 ns | assumed: no effect seen at 14 Mbit/s, 0 to 3.4 us per frame |
| `io` | device register | 200 ns | assumed; few of them, little effect |

Also measured, and written in the plugin:

- Both caches are 2-way LRU with lines of 16 bytes; the I-cache is indexed by the
  physical address. A line load blocks the CPU. The order of the lines and the word asked first do not matter.
- The D-cache is write-back; a store that misses does not load the line. So a copy
  leaves its destination out of the cache, and nearly every line the DMA paths
  flush is already gone.
- The SDRAM has rows of 1 KiB and four banks of 8 MiB, each with its open row. A write
  closes it for the next read. About seven writes wait in a buffer.
- Stalls, in cycles: 1 for a load used two instructions later, 2 for a branch not
  taken, for `jr` and for a load of the word just stored, 3 from `mult` to `mflo`, 19
  from `divu` to `mflo`.

### Against the board

Nineteen kernels of released gateways (v3.10.0 to v4.9.2, 6.18 to 7.3) against the
release benches (rtl8196e-gateway, `PERFORMANCE.md`), three runs of UDP and eleven
of TCP each, all with the same iperf3. The model is the mean of four passes.

| 19 kernels | Mean error | RMS error | Worst | Correlation | RMS with the costs fitted before |
|---|---:|---:|---:|---:|---:|
| TCP TX | +2.0 % | 2.5 % | 6.4 % | 0.98 | 3.8 % |
| UDP TX | +0.2 % | 2.0 % | 5.4 % | 0.89 | 2.6 % |
| UDP RX, 100 Mbit/s offered | +1.7 % | 4.1 % | 7.6 % | 0.94 | 3.8 % |

"Before" is the model of the morning of 2026-12-26, with two I-cache costs fitted on UDP
of six of these kernels. The new one fits none, but its structure was worked out with
these figures in sight: they are not a blind test. The CPU clock of the board, 400 or
380 MHz, was not recorded before v4.9.1; in the model 380 MHz costs 1 % of TCP TX.

6.18.70 (gateway v4.9.2) with both builds of iperf3 3.18, one board, one boot,
2026-12-26, means of four runs of 20 s:

| Case | Model | Board |
|---|---:|---:|
| UDP RX, iperf3 with `sync` | 48.5 Mbit/s | 47.1 |
| UDP RX, iperf3 without `sync` | 67.2 Mbit/s | 70.3 |
| UDP TX, iperf3 with `sync` | 34.3 Mbit/s | 34.9 |
| UDP TX, iperf3 without `sync` | 38.0 Mbit/s | 38.8 |
| TCP TX, iperf3 with `sync` | 87.4 Mbit/s | 87.4 |

There too the loss of UDP RX was all at the socket (`RcvbufErrors`), none
in the driver, as in the model.

Other checks, none of them fitted, on 6.18.68 (gateway v4.9.1):

| Case | Model | Board |
|---|---:|---:|
| CPU at 60 Mbit/s TCP RX, 1 stream / 8 streams | 56 / 69 % | 58 / 67 % |
| TCP RX, 1 stream (wire limit) / 8 streams | 94.1 / 89.2 Mbit/s | 93.8 / 93.4 |
| TCP TX, 8 streams | 71.5 Mbit/s | 75.5 |

**TCP TX depends on the receive window of the peer.** `wire.py` announced 64 KiB; the
guest then sent 11 segments per GSO block, where a board facing a Linux host sends
33 to 35, and paid three times the per-block work: 66 Mbit/s instead of 84, for 87
on the board. It now announces 256 KiB (3 MiB changes nothing more). The peer's ACK
rate, one for two segments, is that of the bench host (measured). Eight streams
stay 5 % low both ways; the cause is not known. The model before gave 93.3 for RX.

Known gap: the board spends 30.7 us per TCP segment in `__raw_copy_from_user`, the model
less. The same loop run from user space on the board costs what the model says, so
the rest is not explained.

Before 2026-12-26 a D-cache line operation cost 146 ns, nine times the measured
value. It had been fitted before QEMU trapped `sync`, and hid other errors. UDP RX
paid most: over 200 of these operations per datagram received.

UDP RX under overload amplifies errors: every datagram offered costs CPU time,
read or dropped, and the program only gets what is left. On the board too it moves
more than the other cases, 47 to 49 Mbit/s from one boot to the next.

The burst of eight segments per flow in `wire.py` was chosen with the same
eight-stream figures, so those are not an independent check. With eight
streams the model also sends about twice the ACKs the board does.

## Results, 2026-12-26

Linux 6.18.71 with driver 2.27, 6.18.68 I-MEM policy of the N302R port less
`tcp_update_pacing_rate` (it did not fit in this configuration). Useful Mbit/s, mean of
four passes and standard deviation of one; the CPU is at 95 % or more except where noted.

| Traffic | GRO on (default) | GRO off | GRO list | offload, GRO on | offload, GRO off | offload, GRO list |
|---|---:|---:|---:|---:|---:|---:|
| TCP, WAN to LAN | 23.5 ±0.9 | 23.2 ±2.7 (85 %) | 26.7 ±0.2 | 49.9 ±3.6 | **94.1 (85 %)** | 65.3 ±7.1 (92 %) |
| TCP, LAN to WAN | 25.3 ±1.5 (92 %) | 21.1 ±1.5 | 27.6 ±7.2 (83 %) | 52.0 ±4.0 | **94.1 (93 %)** | 61.8 ±12.3 (85 %) |
| TCP, 8 flows, WAN to LAN | 23.3 ±0.8 | 25.7 ±0.8 | 27.0 ±0.8 | 50.4 ±0.4 | **93.9 ±0.2 (88 %)** | 64.3 ±1.1 |
| TCP, 8 flows, LAN to WAN | 27.5 ±0.8 | 22.4 ±1.3 | 31.0 ±0.4 | 50.0 ±0.9 | **78.0 ±1.6** | 64.6 ±1.0 |
| TCP, both ways, total | 22.9 ±4.2 | 22.3 ±1.1 | 23.4 ±3.3 | 55.4 ±1.0 | **101.1 ±2.6** | 75.7 ±0.8 |
| UDP 1400 bytes, WAN to LAN | 53.8 | 55.3 | 53.6 | 95.5 (56 %) | 95.5 (56 %) | 95.5 (56 %) |
| UDP 1400 bytes, LAN to WAN | 31.6 | 32.1 | 31.5 | 95.5 (76 %) | **95.5 (70 %)** | 95.5 (75 %) |
| UDP 64 bytes, WAN to LAN, packets/s | 5,008 | 5,144 | 4,992 | 17,438 | **19,383** | 17,328 |
| UDP 64 bytes, LAN to WAN, packets/s | 2,893 | 2,949 | 2,891 | 12,840 | **13,892** | 12,820 |

- Flow offload with GRO off is first in every row, or level with the others: 3.7 to
  4 times the default for one TCP flow, on the wire limit.
- One TCP flow that loses segments moves a lot from pass to pass: when they are lost
  decides how long the flow takes to recover.
- Without offload, `GRO list` is first or level for TCP, and GRO off is behind the
  default LAN to WAN.
- With the policy's code fetched through the I-cache instead (`--no-imem`),
  offload with GRO off falls to 72.3 ±6.1 Mbit/s WAN to LAN and 67.2 ±5.8 LAN to WAN for
  one TCP flow, and offload with GRO on to 40.6 ±3.4 and 41.5 ±3.8.

## Limits

- The bits the switch reports for checksums are always "good", and DMA is
  coherent: a missing cache flush does not show here.
- When the RX ring is full the frame is lost; the real switch has buffers and
  may send pause frames. The depth of an egress port (eight frames) is a guess.
- No Wi-Fi, no PPPoE, no other process on the router.
