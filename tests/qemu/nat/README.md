# Routed throughput under QEMU, on the clock of a cost model

`tests/qemu` checks that the Ethernet driver works. This bench estimates how
fast the kernel routes: NAT throughput and CPU use by GRO mode, software flow
offload, I-MEM policy and kind of traffic, without a router on the desk.
**It ranks configurations. On a gateway's own traffic, its UDP and one-stream TCP
figures are within about 7 % of the board, 2 to 4 % RMS; no routed figure has been
checked on a board.**

## How it works

- `cost.c`, a TCG plugin, counts instructions, models the pipeline stalls, the L1
  caches, the I-MEM window, the write buffer and the SDRAM rows, and moves the guest
  clock by what the code costs.
- `patches/0001` gives the switch model ports of 100 Mbit/s and a peer on a
  socket. QEMU hands it each frame with its arrival time and waits for the
  answer, so the peer lives in the guest's time: the load of the host changes
  nothing, and two runs give the same figures to the last digit.
- `wire.py` is that peer: hosts with ARP, UDP, TCP (window scale, timestamps,
  SACK, congestion window) and an iperf3 client. It checks every checksum.
- `nat.py` boots a router (bridge with `eth0`, `eth1` masqueraded, the rules
  OpenWrt's fw4 writes) and measures one second per case.
- `calibrate.py` boots a firmware's own kernel and iperf3, and compares with
  what the board gave.

The patch stays out of `../qemu/`: the CI image and the regression tests use
the same QEMU as before. With the patch applied and `wire=` unset, those tests
pass unchanged on 6.18 and 7.3.

## Use

Needs what `../README.md` lists, plus GLib headers, and `mksquashfs` for the
calibration.

```bash
tests/qemu/build_qemu.sh && tests/qemu/build.sh
IMEM_POLICY=/path/to/policy.tsv tests/qemu/nat/build.sh   # without it: empty window
tests/qemu/nat/nat.py                                     # 54 runs, 40 s on 16 threads
tests/qemu/nat/nat.py --cases tcp1-down --confs on/0,off/1
tests/qemu/nat/calibrate.py VMLINUX DTB IPERF3
```

## Calibration

Use the iperf3 the board ran, not another build of the same version: one built
before toolchain `47102b79` contains `sync`, which the core traps. It runs about
20 of them per UDP datagram received and 16 per datagram sent, at 1.2 us or more
each. On the same kernel a board gives 47 Mbit/s of UDP RX with it and 70 without.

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

Also measured, and written in `cost.c`:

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
release benches (rtl8196e-gateway, `PERFORMANCE.md`), three runs each, all with
the same iperf3. The model is the mean of three page layouts.

| 19 kernels | Mean error | RMS error | Worst | Correlation | RMS with the costs fitted before |
|---|---:|---:|---:|---:|---:|
| TCP TX | +1.7 % | 2.6 % | 5.4 % | 0.96 | 3.8 % |
| UDP TX | +0.3 % | 1.9 % | 5.2 % | 0.90 | 2.6 % |
| UDP RX, 100 Mbit/s offered | +1.4 % | 4.2 % | 7.0 % | 0.94 | 3.8 % |

"Before" is the model of the morning of 2026-12-26, with two I-cache costs fitted on UDP
of six of these kernels. The new one fits none, but its structure was worked out with
these figures in sight: they are not a blind test.

6.18.70 (gateway v4.9.2) with both builds of iperf3 3.18, one board, one boot,
2026-12-26, means of four runs of 20 s:

| Case | Model | Board |
|---|---:|---:|
| UDP RX, iperf3 with `sync` | 48.6 Mbit/s | 47.1 |
| UDP RX, iperf3 without `sync` | 67.0 Mbit/s | 70.3 |
| UDP TX, iperf3 with `sync` | 34.3 Mbit/s | 34.9 |
| UDP TX, iperf3 without `sync` | 38.2 Mbit/s | 38.8 |
| TCP TX, iperf3 with `sync` | 88.2 Mbit/s | 87.4 |

There too the loss of UDP RX was all at the socket (`RcvbufErrors`), none
in the driver, as in the model.

Other checks, none of them fitted, on 6.18.68 (gateway v4.9.1):

| Case | Model | Board |
|---|---:|---:|
| CPU at 60 Mbit/s TCP RX, 1 stream / 8 streams | 58 / 70 % | 58 / 67 % |
| TCP RX, 1 stream (wire limit) / 8 streams | 94.3 / 86.7 Mbit/s | 93.8 / 93.4 |
| TCP TX, 8 streams | 70 Mbit/s | 75.5 |

**TCP TX depends on the receive window of the peer.** `wire.py` announced 64 KiB; the
guest then sent 11 segments per GSO block, where a board facing a Linux host sends
33 to 35, and paid three times the per-block work: 66 Mbit/s instead of 84, for 87
on the board. It now announces 256 KiB (3 MiB changes nothing more). The peer's ACK
rate, one for two segments, is that of the bench host (measured). Eight streams
stay 7 % low both ways; the cause is not known. The model before gave 93.3 for RX.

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

The same images give the same figures, but the page layout moves them: a page of a
program lands on one half of the I-cache or the other. One kernel gave 46.2 to 49.9
Mbit/s of UDP RX over eight layouts; most hardly move. Do not read anything into a
difference of that size, on one layout, for the board or the model.

## Results, 2026-12-26

Linux 6.18.71 with driver 2.27, 6.18.68 I-MEM policy of the N302R port less
`tcp_update_pacing_rate` (it did not fit in this configuration). Useful Mbit/s; the
CPU is at 98 % or more except where noted. `*`: the guest dropped segments and TCP sent
more than 20 again.

| Traffic | GRO on (default) | GRO off | GRO list | offload, GRO on | offload, GRO off | offload, GRO list |
|---|---:|---:|---:|---:|---:|---:|
| TCP, WAN to LAN | 22.8 | 20.6* (78 %) | 27.0 | 52.7 | **94.1 (84 %)** | 69.2 |
| TCP, LAN to WAN | 26.0 | 18.9* (89 %) | 28.1* (85 %) | 54.1* | **94.1 (95 %)** | 56.1* (78 %) |
| TCP, 8 flows, WAN to LAN | 23.5* | 26.8* | 26.9* | 50.6* | **94.1 (91 %)** | 63.4* |
| TCP, 8 flows, LAN to WAN | 28.3* | 21.5* | 31.2* | 50.1* | **76.8*** | 63.6* |
| TCP, both ways, total | 26.7* | 22.4* | 23.6* | 55.5 | **99.8** | 76.8* |
| UDP 1400 bytes, WAN to LAN | 53.9 | 55.3 | 53.7 | 95.5 (56 %) | 95.5 (56 %) | 95.5 (57 %) |
| UDP 1400 bytes, LAN to WAN | 31.6 | 32.2 | 31.5 | 95.5 (76 %) | **95.5 (70 %)** | 95.5 (76 %) |
| UDP 64 bytes, WAN to LAN, packets/s | 5,012 | 5,152 | 4,994 | 17,385 | **19,344** | 17,327 |
| UDP 64 bytes, LAN to WAN, packets/s | 2,894 | 2,955 | 2,894 | 12,837 | **13,829** | 12,876 |

- Flow offload with GRO off is first in every row, or level with the others: 3.6 to
  4.1 times the default for one TCP flow, on the wire limit.
- Without flow offload, the three GRO modes are too close to rank for TCP. A case that
  loses segments depends on when they are lost: with the model before, GRO off gave 21.9
  and 23.1 for one flow, not 20.6 and 18.9.
- That model, on the same images, also put offload with GRO off first or level
  wherever it gave a figure.
- With the policy's code fetched through the I-cache instead (`--no-imem`),
  offload with GRO off falls to 74.7 Mbit/s WAN to LAN and 60.1 LAN to WAN for one
  TCP flow, and offload with GRO on to 42.2 and 44.9.

## Limits

- The bits the switch reports for checksums are always "good", and DMA is
  coherent: a missing cache flush does not show here.
- When the RX ring is full the frame is lost; the real switch has buffers and
  may send pause frames. The depth of an egress port (eight frames) is a guess.
- No Wi-Fi, no PPPoE, no other process on the router.
