# RX checksum characterisation

The RTL8196E switch sets two bits in the descriptor of each received frame, `CSUM_IP_OK` and `CSUM_TCPUDP_OK`. This directory holds what is needed to find out on a real board when they can be trusted: a frame generator for the host and a TCP sink for the board. The kernel side is `CONFIG_RTL8196E_ETH_CSUM_OBSERVE` (`rtl8196e_csum_obs.c` in the driver directory, default off): it checksums every received frame in software, before GRO, and compares. It leaves the RX checksum policy alone.

QEMU cannot answer the question, because its model always sets both bits. It is still useful as a self-test: there, `check` must report false positives. `--iface udp:LOCAL:REMOTE` talks to a QEMU `dgram` netdev without any privilege.

## Requirements

- A board running a kernel with `CONFIG_RTL8196E_ETH_CSUM_OBSERVE=y`.
- Python 3.9 or later on the host, and `CAP_NET_RAW`. No packages.
- An unused IPv4 address of the LAN for `--src`. The tool sends an ARP probe first and refuses an address that answers. It uses its own MAC address (`02:43:53:00:00:01`), so the host's TCP stack does not interfere, and puts the interface in promiscuous mode while it runs.
- An isolated LAN, or at least one where a burst of corrupted unicast frames to the board harms nobody.

## Use

```bash
mips-lexra-linux-musl-gcc -static -Os -o csum_sink csum_sink.c     # copy it to the board
A="--iface eth0 --src 192.168.1.77 --dst 192.168.1.88"

ssh root@192.168.1.88 'echo 1 > /proc/rtl8196e_csum_obs'            # clear
./csum_test.py corpus $A --out run --repeat 3 --shuffle
ssh root@192.168.1.88 'cat /proc/rtl8196e_csum_obs' > run/corpus.txt
./csum_test.py check run/corpus.txt --manifest run/manifest.json

./csum_test.py flood $A --mbps 90 --seconds 60                      # clear before, dump and check after

ssh root@192.168.1.88 './csum_sink 7777' &
./csum_test.py session $A --seconds 60
```

`corpus` sends one frame per case: IP and TCP checksums varied independently over segment types, lengths and options, special values of the field, damaged payload, header and pseudo-header, trailing bytes, malformed headers, and UDP, fragments, VLAN, SNAP and IPv6 as controls. `flood` sends the same cases with varying payloads in random order at a chosen rate. `session` keeps one TCP connection open and sends a corrupted segment at the expected sequence number before each valid one. The sink checks every byte.

`check` prints, for each class of frame and each software result, how often the switch reported each combination of the two bits. Its exit code is 1 when a plain TCP or UDP frame with a wrong checksum had both bits set, and 2 when the software result differs from what the manifest says was sent.

## Enabling the TCP option on a board

`CONFIG_RTL8196E_ETH_RX_CSUM_TCP` accepts the bits for unfragmented IPv4 TCP. Before enabling it on a board that was not characterised, run `corpus`, `flood` and `session` there with the observation kernel, then `session` again on a kernel with the option.
