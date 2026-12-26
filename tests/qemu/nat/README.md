# Routed throughput under QEMU, on the clock of a cost model

`tests/qemu` checks that the Ethernet driver works. This bench estimates how
fast the kernel routes: NAT throughput and CPU use by GRO mode, software flow
offload, I-MEM policy and kind of traffic, without a router on the desk.
**It ranks configurations. On a gateway's own traffic its UDP figures are within
about 10 % of the board and its TCP TX is about a quarter too low; no routed
figure has been checked on a board.**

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
| D-cache line, random | 192 ns | measured: D-cache probe |
| D-cache line operation (DMA paths) | 14.5 ns, plus its instruction | measured: 1.6 us to flush a full-size frame before TX (95 lines, write-back included) |
| I-cache line, random / following the last one | 269 / 83 ns | fitted; the I-cache probe gave about 200 ns for a conflicting block |
| D-cache line following the last one | 132 ns | fitted |
| store miss / write-back of an evicted line | 33 / 88 ns | fitted, poorly determined |
| uncached access | 200 ns | assumed; few of them, little effect |

The last three groups were fitted on 2026-12-26 on UDP RX and TX of six released
gateway kernels (v3.10.0 to v4.9.2, 6.18 to 7.3), then frozen and compared with the
thirteen others. The board figures are the release benches of rtl8196e-gateway
(`PERFORMANCE.md`), three runs each, all with the same iperf3:

| 13 kernels not fitted | Mean error | RMS error | Worst | Correlation |
|---|---:|---:|---:|---:|
| UDP RX, 100 Mbit/s offered | +1 % | 4 % | 6.5 % | 0.91 |
| UDP RX, former costs | -22 % | 22 % | 31 % | 0.93 |
| UDP TX | -2 % | 3 % | 6 % | 0.84 |
| UDP TX, former costs | +2 % | 3 % | 8 % | 0.81 |

Predicted before the measurement: 6.18.70 (gateway v4.9.2) with both builds of
iperf3 3.18, on one board and one boot, 2026-12-26, means of four runs of 20 s:

| Case | Model | Board |
|---|---:|---:|
| UDP RX, iperf3 with `sync` | 47.9 Mbit/s | 47.1 |
| UDP RX, iperf3 without `sync` | 69.5 Mbit/s | 70.3 |
| UDP TX, iperf3 with `sync` | 33.7 Mbit/s | 34.9 |
| UDP TX, iperf3 without `sync` | 37.3 Mbit/s | 38.8 |

There too the loss of UDP RX was all at the socket (`RcvbufErrors`), none in the
driver, as in the model.

Other checks, none of them fitted, on 6.18.68 (gateway v4.9.1):

| Case | Model | Board |
|---|---:|---:|
| CPU at 60 Mbit/s TCP RX, 1 stream / 8 streams | 57 / 70 % | 58 / 67 % |
| TCP RX, 1 stream (wire limit) / 8 streams | 94.1 / 92.3 Mbit/s | 93.8 / 93.4 |
| UDP TX, 6.18.70 against 6.18.68 | -2.4 % | -1.9 % (-3.5 to -0.4) |
| UDP RX, 6.18.70 against 6.18.68 | -0.2 % | +1.2 % (-0.2 to +2.6) |
| **TCP TX, 1 stream / 8 streams** | **63 / 62 Mbit/s** | **87 / 75.5** |

**TCP TX is too low, and lower than with the former costs** (73 Mbit/s), whose
errors partly made up for each other. The bias is steady, 24 to 30 % on seven
kernels. The cause is not known. It is not the ACK rate: the bench host sends one
ACK for two segments, as `wire.py` does (measured 2026-12-26). It is not one of
the costs either: no set of them fits both TCP TX and the CPU use of TCP RX.

The former costs charged 146 ns for each D-cache line operation, nine times the
measured value. That cost had been fitted, before QEMU trapped `sync`, and hid
other errors. UDP RX paid most: it does over 200 of these operations per datagram
received, nearly all on lines the cache no longer holds. `--fit` now
leaves measured costs alone.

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

Computed with the former costs, not run again since.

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
