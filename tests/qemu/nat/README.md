# Routed throughput under QEMU, on the clock of a cost model

`tests/qemu` checks that the Ethernet driver works. This bench estimates how
fast the kernel routes: NAT throughput and CPU use by GRO mode, software flow
offload, I-MEM policy and kind of traffic, without a router on the desk.
**It ranks configurations. On a gateway's own traffic, its UDP and one-stream TCP
figures are within about 7 % of the board; no routed figure has been checked on a
board.**

## How it works

- `cost.c`, a TCG plugin, counts instructions, models the L1 caches and the
  I-MEM window, and moves the guest clock by what the code costs.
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
tests/qemu/nat/calibrate.py VMLINUX DTB IPERF3            # --fit to fit costs.json again
```

## Calibration

Use the iperf3 the board ran, not another build of the same version: one built
before toolchain `47102b79` contains `sync`, which the core traps. It runs about
20 of them per UDP datagram received and 16 per datagram sent, at 1.2 us or more
each. On the same kernel a board gives 47 Mbit/s of UDP RX with it and 70 without.

Costs, in `costs.json` (picoseconds):

| Event | Cost | From |
|---|---:|---|
| instruction | 2.5 ns | 400 MHz |
| cached load or store, on top | 3.7 ns | measured: the board's spare-CPU loop, 34 ns for 8 instructions |
| D-cache line loaded, random / following the last one | 195 / 135 ns | measured 2026-12-26: 209 and 145 ns with the loop |
| store that misses, following the last one / elsewhere | 8.2 / 69 ns a word | measured 2026-12-26: 15 ns a word and 85 ns with the loop |
| write-back of an evicted line | 40 ns | measured 2026-12-26, 30 to 65 from one run to the next |
| D-cache line operation (DMA paths) | 14.5 ns, plus its instruction | measured: 1.6 us to flush a full-size frame before TX (95 lines, write-back included) |
| I-cache line, random / following the last one | 269 / 83 ns | fitted; the I-cache probe gave about 200 ns for a conflicting block |
| uncached access | 200 ns | assumed; few of them, little effect |

A store that misses does not load the line (measured: a load of the line just
stored to costs a whole miss, 209 ns). So a copy leaves its destination out of
the cache, and nearly every line the DMA paths flush is already gone.

The I-cache costs were fitted on 2026-12-26 on UDP RX and TX of six released gateway
kernels (v3.10.0 to v4.9.2, 6.18 to 7.3); `--fit` moves no other. The other costs
come from the board, not from these figures. The thirteen other kernels, against
the release benches of rtl8196e-gateway (`PERFORMANCE.md`), three runs each, all
with the same iperf3:

| 13 kernels not fitted | Mean error | RMS error | Worst | Correlation |
|---|---:|---:|---:|---:|
| UDP RX, 100 Mbit/s offered | 0 % | 4 % | 7 % | 0.92 |
| UDP TX | 0 % | 3 % | 7 % | 0.77 |
| TCP TX | -3 % | 3.5 % | 4.5 % | 0.97 |
| UDP RX, costs before 2026-12-26 | -22 % | 22 % | 31 % | 0.93 |
| UDP TX, costs before 2026-12-26 | +2 % | 3 % | 8 % | 0.81 |

6.18.70 (gateway v4.9.2) with both builds of iperf3 3.18, one board, one boot,
2026-12-26, means of four runs of 20 s:

| Case | Model | Board |
|---|---:|---:|
| UDP RX, iperf3 with `sync` | 47.2 Mbit/s | 47.1 |
| UDP RX, iperf3 without `sync` | 68.4 Mbit/s | 70.3 |
| UDP TX, iperf3 with `sync` | 34.4 Mbit/s | 34.9 |
| UDP TX, iperf3 without `sync` | 38.5 Mbit/s | 38.8 |

An earlier set of costs had predicted these four within 4 % before they were
measured. There too the loss of UDP RX was all at the socket (`RcvbufErrors`), none
in the driver, as in the model.

Other checks, none of them fitted, on 6.18.68 (gateway v4.9.1):

| Case | Model | Board |
|---|---:|---:|
| CPU at 60 Mbit/s TCP RX, 1 stream / 8 streams | 57 / 70 % | 58 / 67 % |
| TCP RX, 1 stream (wire limit) / 8 streams | 94.4 / 93.3 Mbit/s | 93.8 / 93.4 |
| TCP TX, 8 streams | 68 Mbit/s | 75.5 |

**TCP TX depends on the receive window of the peer.** `wire.py` announced 64 KiB; the
guest then sent 11 segments per GSO block, where a board facing a Linux host sends
33 to 35, and paid three times the per-block work: 66 Mbit/s instead of 84, for 87
on the board. It now announces 256 KiB (3 MiB changes nothing more). The peer's ACK
rate, one for two segments, is that of the bench host (measured). Eight streams
stay 10 % low; the cause is not known.

The time per function agrees too. A 250 Hz profile of the board (`profile=4`,
I-MEM policy in place) and the model, in us per TCP segment sent:

| | Model | Board |
|---|---:|---:|
| copy from user / copy with checksum | 25.7 / 26.4 | 30.7 / 26.8 |
| `tcp_ack` / `tcp_gso_segment` / `skb_segment` | 1.8 / 2.1 / 1.7 | 1.8 / 2.2 / 1.7 |
| `rtl8196e_ring_tx_submit` / `_reclaim` / `start_xmit` | 1.7 / 1.9 / 1.1 | 2.1 / 1.9 / 1.2 |
| whole segment | 138 | 133 |

The timer cannot sample code that runs with interrupts off: compare the others only.

Before 2026-12-26 a D-cache line operation cost 146 ns, nine times the measured
value. It had been fitted before QEMU trapped `sync`, and hid other errors. UDP RX
paid most: over 200 of these operations per datagram received.

UDP RX under overload amplifies errors: every datagram offered costs CPU time,
read or dropped, and the program only gets what is left. On the board too it moves
more than the other cases, 47 to 49 Mbit/s from one boot to the next.

The burst of eight segments per flow in `wire.py` was chosen with the same
eight-stream figures, so those are not an independent check. With eight
streams the model also sends about twice the ACKs the board does.

The same images give the same figures, but another guest image moves them: its
files land on other pages, hence on other cache sets. Eight page layouts of one
image spread UDP RX by 0.5 % and UDP TX by 2 %; up to 5 % was seen between two
builds. Do not read anything into a difference of that size.

## Results, 2026-12-22

Computed with the former costs and a 64 KiB TCP window, not run again since.

Linux 6.18.70 with driver 2.27, 6.18.68 I-MEM policy of the N302R port less
`tcp_update_pacing_rate` (it did not fit in this configuration). Useful Mbit/s; the CPU is at
100 % except where noted.

| Traffic | GRO on (default) | GRO off | GRO list | offload, GRO on | offload, GRO off | offload, GRO list |
|---|---:|---:|---:|---:|---:|---:|
| TCP, WAN to LAN | 23.1 | 24.6 | 26.6 | 48.3 | **69.4** | 58.5 |
| TCP, LAN to WAN | 26.1 | 22.0 | 29.4 | 48.7 | **67.3** | 59.1 |
| TCP, 8 flows, WAN to LAN | 24.9 | 24.4 | 28.7 | 47.4 | **69.9** | 56.4 |
| TCP, 8 flows, LAN to WAN | 28.6 | 23.1 | 30.7 | 45.9 | **68.1** | 57.2 |
| TCP, both ways, total | 24.4 | 24.0 | 28.7 | 50.0 | **72.0** | 61.9 |
| UDP 1400 bytes, WAN to LAN | 47.8 | 48.8 | 47.8 | 95.5 (88 % CPU) | **95.5 (85 %)** | 95.5 (89 %) |
| UDP 1400 bytes, LAN to WAN | 32.8 | 33.5 | 33.2 | 93.8 | **95.5 (99 %)** | 93.2 |
| UDP 64 bytes, WAN to LAN, packets/s | 4,810 | 4,940 | 4,815 | 12,479 | **13,444** | 12,371 |
| UDP 64 bytes, LAN to WAN, packets/s | 3,192 | 3,247 | 3,187 | 10,592 | **11,264** | 10,541 |

- Flow offload with GRO off is first in every row, by CPU use where the wire is
  the limit: 2.6 to 3.0 times the default for one TCP flow.
- Without flow offload, GRO off gains 6 % WAN to LAN and loses 16 % LAN to WAN
  for one TCP flow: the two settings go together.
- With the policy's code fetched through the I-cache instead (`--no-imem`),
  one TCP flow loses 11 to 19 %.
- Another set of costs (random line 200 ns, following line 90 ns, cache
  operation 120 ns) moves the figures by 3 to 16 % and keeps offload with GRO
  off first.

## Limits

- The bits the switch reports for checksums are always "good", and DMA is
  coherent: a missing cache flush does not show here.
- When the RX ring is full the frame is lost; the real switch has buffers and
  may send pause frames. The depth of an egress port (eight frames) is a guess.
- No Wi-Fi, no PPPoE, no other process on the router.
