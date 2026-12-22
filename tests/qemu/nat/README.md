# Routed throughput under QEMU, on the clock of a cost model

`tests/qemu` checks that the Ethernet driver works. This bench estimates how
fast the kernel routes: NAT throughput and CPU use by GRO mode, software flow
offload, I-MEM policy and kind of traffic, without a router on the desk.
**It ranks configurations. Its absolute figures carry an error of about 15 %
where a board could check them, and no routed figure has been checked on a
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
- `trace.py` records the same traffic to select an I-MEM policy (below).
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

Costs, in `costs.json` (picoseconds):

| Event | Cost | From |
|---|---:|---|
| instruction | 2.5 ns | 400 MHz |
| cached load or store, on top | 3.7 ns | the board's spare-CPU loop, 34 ns for 8 instructions |
| cache line, random | 254 ns | fitted (a D-cache probe on the board gave 192 ns) |
| cache line following the last one | 72 ns | fitted |
| D-cache line operation (DMA paths) | 146 ns | fitted |
| store miss, write-back | 0 | the fit gives them nothing |
| uncached access | 200 ns | assumed; few of them, little effect |

Three costs fitted on eight figures of the Lidl gateway (6.18.68, driver 2.26,
its I-MEM policy, `board-lidl-6.18.68.json`):

| Case | Model | Board | Error |
|---|---:|---:|---:|
| TCP TX, 1 stream | 72.8 Mbit/s | 85.8 | -15 % |
| TCP TX, 8 streams | 72.1 Mbit/s | 75.5 | -5 % |
| UDP RX, 100 Mbit/s offered | 49.2 Mbit/s | 47.9 | +3 % |
| UDP TX | 39.3 Mbit/s | 35.4 | +11 % |
| CPU at 60 Mbit/s TCP RX, 1 stream | 54.7 % | 58.1 % | -6 % |
| the same, TCP checksum bits trusted | 48.6 % | 49.2 % | -1 % |
| CPU at 60 Mbit/s TCP RX, 8 streams | 67.7 % | 67.1 % | +1 % |
| the same, TCP checksum bits trusted | 65.1 % | 63.3 % | +3 % |

Not fitted:

| Case | Model | Board |
|---|---:|---:|
| TCP RX, 1 stream (wire limit) | 93.8 Mbit/s | 93.4 |
| TCP RX, 8 streams | 90.5 Mbit/s | 93.4 |
| 7.3.9: TCP TX / UDP RX / UDP TX / TCP RX | 72.8 / 51.0 / 40.3 / 93.2 | 88.7 / 47.9 / 35.7 / 93.6 |
| TCP TX gained by the I-MEM policy | +16 % | about +16 % (gateway v4.0.0 to v4.2.0, which changed more than that) |

The burst of eight segments per flow in `wire.py` was chosen with the same
eight-stream figures, so those are not an independent check. With eight
streams the model also sends about twice the ACKs the board does.

The same images give the same figures, but another guest image moves them by up
to 5 %: its files land on other pages, hence on other cache sets. Do not read
anything into a difference of that size between two builds.

## Results, 2026-12-22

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

## Selecting an I-MEM policy on routed traffic

A policy selected on TCP that ends on the device does not hold the routing
code. `trace.py` records the instruction fetches of the bench's traffic in the
format of `../icache`, on a kernel whose I-MEM window is empty; the gateway's
`search_replay.py` (`scripts/imem/` of its kernel directory) then picks the
sections that avoid the most I-cache misses.

```bash
# REF: the target's exact configuration, built with IMEM_POLICY_DISABLE=1
# IMEM_EMPTY=1 VMLINUX_LINK_MAP=1; KIT gets icache.so and icache-replay.
# QEMU_SRC: the source tree of this bench's patched QEMU.
QEMU_SRC=/path/to/patched/qemu-src OUT=KIT tests/qemu/icache/build.sh
tests/qemu/nat/trace.py --vmlinux REF/vmlinux --nm ${CROSS_COMPILE}nm --icache KIT --out CAP \
    tcp1-down:off/1:TX tcp1-up:off/1:TX tcp8-down:off/1:TX tcp1-down:on/0:RX tcp1-up:on/0:RX
search_replay.py --platform . --build REF --kit KIT --cross ${CROSS_COMPILE} --out NEW --rx-weight 0.1 \
    --tx CAP/tcp1-down-off-1 --tx CAP/tcp1-up-off-1 --tx CAP/tcp8-down-off-1 \
    --rx CAP/tcp1-down-on-0 --rx CAP/tcp1-up-on-0
```

`TX` and `RX` only name two groups of captures here: weight 1 (offload, GRO
off) and the weight given to the search (default settings). The policy is
`NEW/candidate.tsv`.

First result, 2026-12-22: Linux 6.18.70 in this bench's configuration with
`CONFIG_SLUB_TINY=y`. Mbit/s divided by the CPU use, to compare past the limit
of the wire; "N302R" is that port's 6.18.68 policy, all 82 sections.

| Traffic | Settings | Empty window | N302R | Selected here |
|---|---|---:|---:|---:|
| TCP, WAN to LAN | offload, GRO off | 57.7 | 67.2 | **98.5** |
| TCP, LAN to WAN | offload, GRO off | 56.2 | 65.5 | **94.9** |
| TCP, 8 flows, WAN to LAN | offload, GRO off | 59.3 | 69.3 | **93.1** |
| TCP, 8 flows, LAN to WAN | offload, GRO off | 56.4 | 67.2 | **88.5** |
| TCP, WAN to LAN | offload, GRO on | 36.4 | 44.6 | **50.7** |
| TCP, WAN to LAN | default | 19.3 | 22.8 | **25.0** |

The first one is ahead in the 27 cases tried (nine kinds of traffic, three settings), most
of which were not in the captures. Of its 111 sections, 28 are in the N302R's
policy. With weight 0 the offload figures are about the same, but the default
settings lose up to 9 % to the N302R's policy.

A firmware's own kernel, without an initramfs, boots from flash: `nat.py` and
`trace.py` take its devicetree and the label of the partition to put the guest
in (`--dtb FILE --rootfs firmware`; needs `fdtget` and `mksquashfs`). The same
selection on the kernel of the N302R port (its commit 8100312, 6.18.68, built
with its own compiler and checks; there "GRO on" means GRO list, OpenWrt's
default):

| Traffic | Settings | Its policy | Selected here |
|---|---|---:|---:|
| TCP, WAN to LAN | offload, GRO off | 65.0 | **101.7** |
| TCP, LAN to WAN | offload, GRO off | 64.3 | **99.8** |
| TCP, 8 flows, WAN to LAN | offload, GRO off | 67.6 | **91.6** |
| TCP, WAN to LAN | offload, GRO on | 57.6 | **68.6** |
| TCP, WAN to LAN | no offload, GRO on | 26.7 | **31.2** |

Such a policy belongs to one kernel and one configuration: with
`CONFIG_SLUB_TINY` off, the build refused this one for a function that no
longer exists. Select it again on the target's own kernel, and confirm it on a
board: the gain above comes from the model only.

## Limits

- The bits the switch reports for checksums are always "good", and DMA is
  coherent: a missing cache flush does not show here.
- When the RX ring is full the frame is lost; the real switch has buffers and
  may send pause frames. The depth of an egress port (eight frames) is a guess.
- No Wi-Fi, no PPPoE, no other process on the router.
