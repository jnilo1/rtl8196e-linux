# RTL8196E options

Every kernel option this port adds, on both kernel lines, and the run-time
settings of its drivers. The Kconfig help holds the detail of an option; the
documents of each driver explain the design. Mainline options are not listed.

"Reference" is the value in `kernel/configs/reference-<line>.config`, the same
on both lines. A firmware keeps its own configuration and decides for itself.

## Required

`kernel/configs/rtl8196e.config` holds these four. Merge it over any base
configuration (README.md, "Building").

| Option | Role |
|---|---|
| `CONFIG_REALTEK` | The Realtek RLX platform |
| `CONFIG_SOC_RTL8196E` | The SoC; selects the interrupt controller, the timer and GPIO support |
| `CONFIG_CPU_RLX4181` | The Lexra core |
| `CONFIG_CPU_BIG_ENDIAN` | Mainline option; the port is big-endian |

The RTL8196E platform only offers the RLX4181 CPU and big-endian byte order.

Selected by those, never set by hand: `CONFIG_SYS_HAS_CPU_RLX4181`,
`CONFIG_RTL819X_INTC` (interrupt controller), `CONFIG_CLKSRC_RTL819X` (timer).

The fragment is enough to compile, not to get a useful system: it leaves out the
board and most drivers below.

## Board

One devicetree is built into the kernel. `kernel/build_kernel.sh` sets the
option from `BOARD`; a firmware with its own build sets it itself.

| Option | `BOARD` | Board |
|---|---|---|
| `CONFIG_DTB_RTK_NONE` | none | Kconfig default: no built-in devicetree |
| `CONFIG_DTB_RTL8196E_GEN` | `lidl` (default) | Lidl Silvercrest gateway |
| `CONFIG_DTB_RTL8196E_SENGLED_E39_G8C` | `sengled-e39-g8c` | Sengled Smart Hub G4 |

## Drivers

Paths are under `kernel/files-<line>/drivers/`.

| Option | Default | Reference | Role | Documents |
|---|:--:|:--:|---|---|
| `CONFIG_RTL8196E_ETH` | n | y | Ethernet switch | `net/ethernet/rtl8196e-eth/` |
| `CONFIG_SERIAL_8250_RTL819X` | n | y | UARTs, with the SoC's hardware flow control | `tty/serial/8250/` |
| `CONFIG_RTL8196E_UART_BRIDGE` | n | y | In-kernel UART to TCP bridge for a radio; needs `=y`, not a module | `net/rtl8196e-uart-bridge/` |
| `CONFIG_SPI_RTL819X` | n | y | SPI controller (boot flash) | `spi/` |
| `CONFIG_GPIO_RTL819X` | y | y | GPIO bank | `gpio/` |
| `CONFIG_LEDS_GPIO_PWM` | n | y | GPIO LEDs with software brightness | `leds/` |
| `CONFIG_RTL819X_WDT` | n | y | Hardware watchdog | `watchdog/` |

## Behaviour

| Option | Default | Reference | Enable it when |
|---|:--:|:--:|---|
| `CONFIG_RTL819X_TC0_DNT` | y | y | Keep it, unless you are studying the timer; see below |
| `CONFIG_RTL8196E_IMEM` | y | y | Keep it: reserves the 16 KiB I-MEM window. The window stays empty until the firmware supplies a policy (`kernel/imem/README.md`) |
| `CONFIG_RTL8196E_ETH_MULTI_IFACE` | n | n | The board has a separate WAN jack (`interface@1`). It adds work to every packet |
| `CONFIG_RTL8196E_ETH_RX_CSUM_TCP` | n | n | The device itself receives a lot of TCP, and its board has been characterised with `tests/csum`. It saves CPU time but drops the check of the path from the switch to memory |

**`CONFIG_RTL819X_TC0_DNT`.** Timer 0 stays enabled and only its reload value
changes, which avoids a suspected failure of the enable edge. Every image
shipped since v4.0.0 uses `y`; no shipped image uses the other path. The default
was `n` up to v1.4.1, so check a configuration made from the fragment before
then. See `drivers/clocksource/AUDIT.md`, "TC0 operating modes".

## Diagnostics

All default to `n` and are off in the reference. Leave them out of production.

| Option | Interface | Purpose |
|---|---|---|
| `CONFIG_RTL8196E_ICACHE_PROBE` | `/proc/rtl8196e_icache_probe` | Measures the I-cache geometry; runs when the file is read |
| `CONFIG_RTL8196E_DCACHE_PROBE` | `/proc/rtl8196e_dcache_probe` | Same for the D-cache |
| `CONFIG_RTL8196E_ETH_CSUM_OBSERVE` | `/proc/rtl8196e_csum_obs` | Compares the switch's checksum bits with software (`tests/csum`); slows reception, about 130 KiB of RAM |

## Run-time settings

Parameters are in `/sys/module/<module>/parameters/`, and can be set at boot
with `<module>.<name>=<value>`.

| Where | Name | Default | Role |
|---|---|:--:|---|
| `rtl8196e_eth` | `rtl8196e_rx_stall_thresh` | 32 | Full RX polls without a delivered packet before a switch reset; 0 disables |
| `rtl8196e_eth` | `link_poll_ms` | 0 | Link polling interval, read at probe; 0 disables |
| `rtl8196e_eth` | `rtl8196e_cpu_port_mask` | 0x20 | CPU port mask of the switch; leave it alone |
| `/sys/class/net/eth0/` | `led_mode` | `bright` | LAN LED: `bright`, `dim`, `off` |
| `/sys/class/net/eth0/` | `kick_threshold` | 4 | TX frames grouped per hardware kick, 1 to 64 |
| `ethtool -K eth0` | `rx` | on | `off` checks every received checksum in software |
| `8250_rtl819x` | `phantom_log` | N | Log the recovered spurious RX timeouts; `phantom_count` counts them |
| `rtl819x_wdt` | `nowayout` | `CONFIG_WATCHDOG_NOWAYOUT` | The watchdog cannot be stopped once started; boot time only |
| `rtl8196e_uart_bridge` | `enable`, `tty`, `baud`, `port`, `bind_addr`, `flow_control`, ... | disarmed | See `net/rtl8196e-uart-bridge/README.md` |

The SPI controller also exposes flash wear counters: `nor_erase_total`,
`nor_program_bytes` and `nor_erases` (`spi/DESIGN.md`).

The settings of the build itself (`KERNEL`, `BOARD`, `KCONFIG_FILE`,
`IMEM_POLICY_DIR`, ...) are listed by `kernel/build_kernel.sh --help`.
