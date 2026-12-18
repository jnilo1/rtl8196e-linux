# RTL8196E I-MEM: mechanism, build contract and tools

The RTL8196E has 16 KiB of on-chip instruction SRAM (I-MEM). Code fetched from
it runs at zero wait state, bypassing the I-cache; which functions deserve
those 16 KiB depends on what the firmware does with the SoC. This repository
therefore provides the mechanism, the build contract and the tools; each
firmware measures its own workload and ships its own selection, called a
**policy**. The kernel places nothing in I-MEM by itself: without a policy
the window is empty.

## Who does what

| | Platform (this repository) | Firmware |
|---|---|---|
| Window | `.iram` in the linker script, 16 KiB-aligned, filled at boot by `arch/mips/realtek/imem.S` (COP3 Instruction Window) when not empty; `CONFIG_RTL8196E_IMEM` | — |
| Build | `kernel/build_kernel.sh`: applies a policy, relinks, runs the safety gates; profiling and reference modes (below) | chooses the mode and passes its policy and layout |
| Formats | policy (`write_policy.py` writes it, `verify_policy.py` checks it), text layout (`text_layout.py`) | keeps one policy per exact point release, e.g. `policies/<version>.tsv`, and optional `layouts/<version>/` |
| Tools | `kernel/imem/*.py`, `exclude.tsv` (runtime-patched sections never eligible) | drives them from its own campaign scripts |
| Measurement | Optional [QEMU I-cache replay](../../tests/qemu/icache/README.md) on an empty-window trace | profiling captures on its hardware under its workload, benches, choice of the RX weight, promotion decision, throughput figures |
| Safety gates | refuse a build whose window holds a runtime-patch site, overflows 16 KiB, or does not reproduce the policy | none to add; a failed gate is not waived |

rtl8196e-gateway is the first firmware to run a full campaign; its procedure,
scripts and results are in its `3-Main-SoC-Realtek-RTL8196E/32-Kernel/scripts/imem/README.md`
and serve as a worked example.

## Offline placement check

The [QEMU kit](../../tests/qemu/icache/README.md) builds single- and dual-interface
references with `__iram == __iram_tail` (zero bytes occupied). Keep the
window support enabled so a separate firmware policy can use the same
kernel configuration. Record the single-interface workload once and replay
it against candidate link reports. This estimates the change in instruction
cache misses at fixed execution. Validate the ranking on the target board.

## Build contract

`kernel/build_kernel.sh` reads these variables (in addition to those listed by
`--help` for the kernel itself):

| Variable | Effect |
|---|---|
| `IMEM_POLICY_DIR=<d>` | apply `<d>/<exact version>.tsv` when it exists |
| `IMEM_POLICY=<file>` | apply this policy (overrides `IMEM_POLICY_DIR`) |
| `IMEM_POLICY_DISABLE=1` | ignore any policy (the window stays empty) |
| `TEXT_LAYOUT_ROOT=<d>` / `TEXT_LAYOUT_DIR=<d>` | text layout `<d>/<version>/` or `<d>`; applied only together with a policy |
| `TEXT_LAYOUT_DISABLE=1` | build the unpadded kernel even when a layout exists |
| `TEXT_LAYOUT_RECORD=1` | skip the layout guard, for the build `text_layout.py record` reads |
| `TEXT_PAD_ROOTS="<syms>"` | pad roots of a candidate layout not yet recorded |
| `IMEM_PROFILE=1` | profiling reference: `CONFIG_PROFILING`, `profile=4` appended to the command line, empty window; use with `BUILD_TAG=imem-profile` |
| `IMEM_EMPTY=1` | empty production-layout reference (no profiling option, no boot argument) |
| `IMEM_HOLE_ROOTS="<syms>"` | keep the local holes of a candidate relink alive (`-u`), set by the candidate build |
| `VMLINUX_LINK_MAP=1` | keep the link map (`vmlinux.unstripped.map`), needed by the selection and the layout tools |
| `BUILD_TAG=<s>` | separate build tree and localversion suffix, so references never overwrite the production tree |

A build with a policy:

1. builds with an empty window;
2. `apply_local_holes.py` renames each selected input section to
   `.iram.sel.NNNN`, in policy order, and leaves an equal-size hole at its
   place in `.text`, so the rest of the text keeps its addresses;
3. relinks;
4. `verify_policy.py` checks that the linked window reproduces the policy
   (entries, order, occupation ≤ 15872 bytes);
5. with a layout, `text_layout.py verify` checks the recorded addresses;
6. `scan_dynamic_code.py --gate-window` refuses any runtime-patch site
   (`__jump_table`, `__mcount_loc`, static calls, alternatives) in the window:
   I-MEM is a copy taken once at boot, a later patch would only reach SDRAM.

Any failure stops the build. A build tree that held one policy, or none, must be
rebuilt with `clean` to take another; the build refuses to mix them.

## Policy format

A text file, one line per selected input section:

```text
# RTL8196E production I-MEM policy v1
# Linux 6.18.66; 89 sections; selected occupation 15868/15872 bytes.
# Selected from empty-window profiles captured on 6.18.66 (2 TX, 2 RX),
# objective TX + 0.1 x RX coverage; bootstrap median byte retention 96.0% (200 replicates).
arch/mips/mm/c-lexra.o	.text.rlx_flush_dcache_fast
kernel/softirq.o	.text.__local_bh_enable_ip
...
```

- `object<TAB>section`, the object path relative to the build tree and the
  input section name (`-ffunction-sections`);
- lines starting with `#` are comments; the four header lines are what
  `write_policy.py` records;
- the order is the link order inside the window;
- a policy holds for one exact point release, toolchain and kernel
  configuration: the section names and sizes it lists are those of that build.
  A policy carried to another release may still verify, yet place other code.

## Tools

| Tool | Input | Output |
|---|---|---|
| `profile_decode.py` | one `/proc/profile` capture under load, the idle captures, the reference symbols | per-function net work samples (JSON) |
| `select_profile.py` | decoded TX and RX profiles, the profiling reference build and its link map | selection manifest: every eligible section, the exact knapsack selection for the budget, bootstrap retention |
| `weight_curve.py` | a manifest, optionally the incumbent policy | TX and RX coverage over a grid of RX weights, and the two weights worth benching |
| `write_policy.py` | a manifest | the policy file |
| `apply_local_holes.py` | a manifest or a policy, the build tree | the moved sections and their holes (used by the build) |
| `check_local_holes.py` | manifest, empty reference build, candidate build | invariants report: sizes, holes, code identity, occupation |
| `verify_policy.py` | a policy and the linked build | pass or fail (used by the build) |
| `scan_dynamic_code.py` | a build | runtime-patch sites, and the window gate |
| `text_layout.py` | builds | `record`, `verify`, `diff` of a text layout |
| `propose_text_pads.py` | two production builds, a link map, profiles | a layout proposal (`proposal.json`, `pads.patch`) |
| `confirm_results.py` | a paired confirmation run | the pre-registered verdict |

## Method

What a campaign for a new kernel release does, whatever scripts drive it:

1. **Profiling reference.** Build with `IMEM_PROFILE=1 BUILD_TAG=imem-profile
   VMLINUX_LINK_MAP=1`. The window is empty, so every function runs from SDRAM
   and the timer-tick PC sampler (which only covers `[_stext, _etext]`) sees it.
2. **Captures.** On that image: idle, then the firmware's workloads (the
   gateway uses two idle, two TCP TX and two TCP RX captures of 180 s), with
   every unrelated process stopped. `/proc/profile` is reset before each
   capture and read after it, with nothing else run on the target meanwhile.
3. **Selection.** `profile_decode.py` per capture, then `select_profile.py`:
   an exact knapsack over the eligible sections for the 15872-byte budget,
   maximising TX samples plus an RX weight times RX samples (RX rescaled to
   the TX total). `exclude.tsv` and the runtime-patch scan define
   eligibility. Over 200 bootstrap resamples of the captures, the median
   share of selected bytes that stays selected must reach 80 %, or the
   profiles are too noisy to ship.
4. **Weight.** `weight_curve.py` shows how coverage moves with the RX weight
   and names two weights to bench; no more are benched (each costs a paired
   session, and the best of many noisy candidates overstates its gain).
5. **Candidates.** For each weight: `write_policy.py`, then a production build
   with that policy (`IMEM_POLICY=`), plus `check_local_holes.py` against the
   `IMEM_EMPTY=1` reference build of the same tree.
6. **Validation.** On the firmware's hardware, paired against the previous
   release's shipped image or policy. Coverage does not predict throughput:
   only the paired bench decides. Profiles taken with an empty window are
   used to discover candidates, never to validate them.
7. **Promotion.** The winning policy is kept by the firmware under its exact
   version; every production build of that version applies it.

## Text placement (link-level pads)

Between two point releases the text of the SDRAM-resident hot path shears: a
few dozen upstream size changes ahead of `net/` in link order move every hot
function by a different amount, so their I-cache colours (address modulo
8 KiB on this 2-way, 512-set, 16-byte-line cache) all change at once. On
rtl8196e-gateway, 6.18.45 → 6.18.51 lost 2.1 Mbit/s TX to that alone, with
identical hot code and an identical I-MEM policy.

A **text layout** compensates it without touching any function: never-executed
pad objects (`pad_*.S`, one `.space` in `.text.__text_pad_NNNN`, global symbol,
kept alive by `-u`) inserted in `obj-y` order ahead of chosen objects so that
each zone of hot functions lands either on the previous release's colours or
exactly on its own. A firmware keeps its layouts under
`layouts/<KERNEL_VERSION>/` and passes them with `TEXT_LAYOUT_ROOT`; a version
without one builds unpadded. A layout holds:

- `pads.patch` — the pad objects and their Makefile insertions; applied by
  `build_kernel.sh` after `patches-<line>/` to **production builds only**
  (it follows the I-MEM policy: profiling and empty-window builds have
  another layout and are never padded); roots derived from the patch;
- `tracked.tsv` — the hot functions whose colours the layout is about, with
  the intended reference (the previous release's colour restored, or the
  new one kept);
- `layout.json` — recorded by `text_layout.py record` from the accepted build:
  toolchain strings, sha256 of the built `.config` and of `pads.patch`, every
  pad's address and size, every tracked function's address, a sha256 of the
  whole address-ordered text sequence (aliases grouped, pads excluded), and
  the proof that nothing references a pad.

Every production build then runs `text_layout.py verify` after the I-MEM
relink and **fails** on any drift of those facts — the guard is the build's,
not CI's: a drift means the benchmarked layout is not the one being shipped.
A tree prepared with or without a layout must be rebuilt with `clean` to switch.

Proposing a layout for a new release is `propose_text_pads.py` — a proposal,
never an acceptance: it compares the two production `vmlinux`, reads the link
map for object ownership, classifies each zone by its TX/RX sample ratio
(default: restore the old colours when TX/RX ≥ 2, keep the new ones
otherwise — recolouring `csum_partial`, GRO and `eth_type_trans` buys TX with
RX), and writes `proposal.json` + a candidate `pads.patch`. Then: clean build
with the patch under `patches-<line>/zz-*.patch` and `TEXT_PAD_ROOTS`,
`text_layout.py record` (which refuses references into pads), colour check,
and the firmware's paired bench against the unpadded build.
Intra-object shears (upstream code changed between two hot functions of one
file) are reported and cannot be padded; leave them.

Known knobs: `--delta-rule weighted|first` (which delta an object with two
takes), `--group-by delta|object`, `--tx-rx-ratio`, `--min-share`.

## Structural equivalence

Structural equivalence is decided by the tools, not by visual review. The
local-hole invariant checker verifies selected section sizes, preserved holes,
code identity and linked I-MEM occupation against the exact reference map. The
dynamic-code scanner independently rejects any runtime patch site in the I-MEM
window. A failed check reopens the campaign; it cannot be waived.
