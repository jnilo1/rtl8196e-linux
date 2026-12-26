# Test an I-MEM policy on one recorded instruction stream

The platform starts with **zero bytes in I-MEM**. Both Ethernet test kernels
are empty-window references. The CPU still has 16 KiB of instruction SRAM.
A firmware may supply an ordered selection of up to 15,872 bytes through
the [I-MEM build contract](../../../kernel/imem/README.md).

The optional TCG plugin, from [rtl8196e-qemu](https://github.com/jnilo1/rtl8196e-qemu),
measures instruction fetches on a single vCPU.
Offline replay compares the same boot, user activity and kernel execution
with and without a linked policy. The result is a change in **modeled kernel
I-cache misses**. Hardware determines throughput and release suitability.

## Build and check the empty reference

Run from the repository root on Linux. Follow the [QEMU prerequisites](../README.md).
The plugin and replay tool also need a C compiler, a C++17 compiler and
zlib development headers (Debian packages `build-essential zlib1g-dev`).
Use the same QEMU source tree for the emulator and the plugin. The
instructions below use the default paths and the first kernel line.

```bash
export PATH="$PWD/x-tools/mips-lexra-linux-musl/bin:$PATH"
export KERNEL=6.18
kit=tests/qemu
export OUT="$PWD/$kit/out"
"$kit/build_qemu.sh"
"$kit/build.sh"
"$kit/run_tests.py"
"$kit/icache/build.sh"
"$kit/icache/test_replay.py"

work=$(mktemp -d)
"$kit/icache/capture.py" "$work/reference" --trace
"$kit/icache/replay.py" "$work/reference"
```

With a toolchain elsewhere, put its bin directory on PATH. The capture
uses `mips-lexra-linux-musl-nm` by default. Override with `--nm` or
`CROSS_COMPILE`. For another checkout use `QEMU_SRC` at build time
and `QEMU` for the path to the executable at run time.

The first replay must report `misses_saved: 0`. It replays the boot first
to warm the cache. It checks the kernel and user fetch, miss and instruction
totals and the I-MEM instruction count in both intervals against the live
plugin. A mismatch stops the comparison.

## Build and compare a candidate

Set `policy` to an absolute path outside the platform checkout. The policy
must match the precise kernel line, test configuration and toolchain used
above. The following optional **smoke test** creates a single section in
the temporary directory. It exercises the interval marker itself and has
no value as a performance policy.

```bash
policy="$work/smoke.tsv"
printf '# RTL8196E production I-MEM policy v1\nfs/proc/version.o\t.text.version_proc_show\n' > "$policy"
```

For a real candidate, replace `policy` with the firmware's file. Use a
fresh build directory for each policy. Keep the CPU configuration,
board, compiler and link order fixed. Disable text padding.

```bash
test -s "$policy" || exit 1
BOARD=lidl BUILD_TAG=trial BUILD_ROOT="$work/build" \
  KCONFIG_FILE="$OUT/kernel-off.config" IMEM_POLICY="$policy" \
  TEXT_LAYOUT_DISABLE=1 kernel/build_kernel.sh vmlinux
candidate="$work/build/linux-$KERNEL-trial-rtl8196e"
"$kit/icache/replay.py" "$work/reference" --candidate "$candidate"
"$kit/icache/capture.py" "$work/live" --kernel "$candidate/vmlinux"
```

The last command boots the candidate for a separate functional check.
A new live run can execute a different workload. Compare policies using
the saved reference stream. The smoke policy should move some instructions
from `k_insn` to `i_insn`. The exact miss count can vary between captures.

The offline tool checks the reference ELF digest, the candidate's
`.imem-policy-report.json`, alignment, hole addresses, I-MEM bounds and
all named text symbol locations. It rejects layouts that change those
locations beyond the requested moves. It cannot prove code equivalence
from symbol positions. Use the platform's structural checks and rebuild
the reference if sources or configuration change.

## Workload and model limits

- The default workload is a single ping to the isolated slirp peer. Use
  `--command '...'` for another guest shell command. The stock initramfs
  contains only [these applets](../busybox.applets). A firmware can supply
  a compatible initramfs with its workload in a separate OUT directory.
  The serial ready marker and shell protocol must match [init](../init).
- The guest reads `/proc/version` before and after the command. Do not read
  it inside the workload. The plugin closes an interval on entry to
  `version_proc_show`. Boot and measurement share cache state. For transfers
  of unequal size normalize misses by bytes received, separately by direction.
- The model uses 512 sets, two ways, 16-byte lines and LRU. A new translation
  block starts a fetch. Contiguous executed instructions share a fetch within
  a line until an interval or I-MEM boundary. Addresses from `__iram` through
  `__iram_tail` (exclusive) bypass the model. The live plugin also accepts
  `evict=fifo` or `evict=rand`. Fixed-trace replay requires LRU and empty I-MEM.
- QEMU supplies host RAM pointers as proxies for physical lines. The plugin
  checks kernel set indices and records opaque line tokens preserving those
  indices. Keep traces private. They contain guest PCs and execution order.
  `fetch.0.gz` and `fetch.1.gz` contain completed intervals. A trailing
  `fetch.part` belongs to the stopped VM and is ignored.
- CPU execution speed, D-cache, DMA, hardware refill cost and timing feedback
  are outside this model. User fetches still compete for cache lines.
  A change in placement may affect interrupt and packet batching on hardware.
  Retain independent hardware measurements, including RX and retransmissions.
