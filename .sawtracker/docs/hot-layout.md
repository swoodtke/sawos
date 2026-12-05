# SO-190: hot-path placement from a generic board layout

The design has three parts: Part A (why the S3's IPC numbers moved), the
issue's five points, and one implementation unit. Markers say what I read
(`file:line`, at main `5ef5ef71`, whose kernel, HAL, runtime and builder are
`3360940f`'s) or ran. The tools I wrote for Part A are in the scratchpad,
`/private/tmp/claude-501/-Users-shawn-Projects-sawos/34c0d76b-723c-482d-939f-716d368f6e5c/scratchpad/so190-tools/`,
and the images and ELFs are beside them in `.../scratchpad/so190/`.

## Part A: why the S3's numbers moved

**Finding.** The round trip runs the same instructions in both trees. What
changed is where the flash-resident part of the path sits in the 32 KiB,
8-way instruction cache. SO-185's randomness work grew the kernel's flash
`.text` by 8,828 bytes, in several places ahead of and among the hot
functions. That moved every flash-resident function on the path by an amount
that is not a multiple of the 4 KiB way, so a different set of cache sets now
holds more lines than it has ways. At `core` the merged image has three
overfull sets where the morning's had one. At `none` the morning's image had a
pile-up that the merged one does not. Neither number reflects anything about
the code itself: a uniform shift of the kernel's flash code moves the `core`
image's conflict misses anywhere between 0 and 82 per call.

### The trees and images (ran)

- **The morning's tree.** The `s3-ship-c2` branch is `2f662580`: SO-189.p2
  before its rebase, on base `f14efdaf`. I built it in a worktree of my own
  with `tools/sos_runner.py --board esp32s3 --emit-flash ipc_profile --clock
  pll240 --flash qio80 --prof stamps --hot VALUE`. Its images match the
  morning's to the byte:
  - `core` gives `8c5391b6…`, `c2-ipc-stamps-hot-core.bin`;
  - `none` gives `6b3e112c…`, `c1-ipc-stamps.bin`, since `none` was the
    default then;
  - `core-waiters` gives `5382ddb4…` and `all` gives `9d70afd5…`.

  The morning's README is `scratchpad/s3ship/README.txt`.
- **The merged tree.** Current main and `3360940f` build the same images:
  `core` is `1c372066…` and `none` is `96a80e59…`.
- **What merged between the two** that touches the kernel: SO-185 (`f52f2eec`
  to `9433c7b9`). `git diff s3-ship-c2 3360940f` on `hot-iram.txt`,
  `esp32s3.ld` and `keys/hot-*` changes comments only; the list itself is
  identical.
- **Which images the board ran.** The 113,139 and 144,558 cycles of the p2
  board check were measured on the s3ship2 pair, `a2b877eb…` (core) and
  `ab91837f…` (none), built for that check. They are a third link: their
  kernel bytes differ from the merged ones, while the children are identical
  (`cmp -l`). Their tree is p2 on `c20134a0`, without `9433c7b9`. The merged
  pair itself (`1c372066…`, `96a80e59…`) was measured in the pad run below,
  and the table carries those numbers.

### What is linked where (ran: `llvm-readelf`, `llvm-nm`)

**IRAM is unchanged.** At `core`, both trees place the same 92 symbols in
IRAM with the same sizes: 21,920 of 26,624 bytes. The `.iram` bytes differ
only where they hold flash addresses. The list has no stale entry:
- every `?` entry resolves as it should in both trees: `hal.fp_*`,
  `kcore.prof.stamp` and `sos_ccount_read` are in IRAM, and `s3hal.fp_*` is
  absent, as it must be on the plain S3 (`hot-iram.txt` header);
- the computed group sizes equal the listed KiB (section 1).

**`.text` grew from `0x1c2ee` to `0x1e56a` bytes.** The 19 new functions
(5,697 bytes) are `kcore.random.*`, `hal.entropy_*` and sosrt's chacha,
blake2s, drbg and wipe. Two existing functions grew:
- `kcore.dispatch.dispatch` by 1,289 bytes, to 24,966: `system_op_decoded`
  is inlined into it with its two new arms (`kernel/core/dispatch.saw:593`);
- `kmain` by 1,053 bytes: `random_init` is inlined.

**Flash functions moved by stepped amounts.** The shift grows in steps along
`.text`, none of them a multiple of 4 KiB:

| from | shift |
|---|---|
| `kmain` | +0xdc |
| `dispatch` | +0x544 |
| `fault_process` | +0xa4c |
| `region_table` | +0xdec |
| `boot_capacity` | +0x1138 |
| … | up to +0x227c |

### The cache model (ran)

QEMU models no cache, but it can say exactly what runs.
- **The trace.** I booted each image with `-accel tcg,one-insn-per-tb=on -d
  exec,nochain` and kept CPU 0's PCs (`trace.sh`).
- **The replay.** `icsim.py` replays the PCs through a 32 KiB, 8-way, LRU
  model with 32-byte lines (`ICACHE_*` in the S3 `lib.saw`, ABI.md §14j). It
  counts every line an instruction's bytes span in the flash window, plus the
  line each `l32r` reads there, since literals are read through the IBUS.
- **The calls.** They are cut at the client's `sos_prof_ccount` reads, as
  the client times them.

Every warm call is identical, so the medians below are exact for the model.

| image | instructions per call | flash lines per call | warm misses per call (LRU) | board warm median |
|---|---|---|---|---|
| morning `none` (`6b3e112c`) | 69,514 | 761 | **160** | 156,317 |
| merged `none` (`96a80e59`) | 69,523 | 769 | **127** | 139,712 |
| morning `core` (`8c5391b6`) | 69,514 | 521 | **5** | 99,406 |
| merged `core` (`1c372066`) | 69,523 | 531 | **17** | 99,806 |
| morning `core-waiters` | | | 7 | 95,308 |
| morning `all` | | | 0 | 94,849 |

- **The instructions are the same.** Nine more per call, in `dispatch`; the
  IRAM and flash split per call is the same too (`prof.py`).
- **The conflicts (`footprint.py`, call 10).**
  - Morning `core`: one set (101) holds 9 lines; 5 misses a call.
  - Merged `core`: sets 1, 3 and 4 each hold 9 lines; 17 misses a call. In
    each of them, seven kernel lines meet one line of the server and one of
    the client. The kernel lines are `exchange_settle`, `quota_room`,
    `mint_handle`, `msg_prefix`, `dispatch`, `waitable_attachment` and
    literals. The process lines are `memcpy`, `memset` and `own_block`.
  - At `none`: the morning image piles 9 to 14 lines into sets 86 to 114.
    The merged image spreads more evenly, with at most 11 lines in a set.
- **The magnitude** is clearest within one build, where only alignment
  differs (the pad run below). At `core` the pads give one cost, about 270
  cycles a miss: (99,806 − 95,165)/17 ≈ 273 and (116,896 − 95,165)/82 ≈ 265.
  Pairs across trees are not a clean per-miss measure, because `dispatch`'s
  nine extra instructions and other code differences sit beside the misses:
  morning `core` (5 misses) against merged `core` (17) is only 400 cycles.
  At `none` the ranking holds but the cost is uneven (about 26 cycles a miss
  for the first step, 720 for the second), so the miss count is a weaker
  predictor there. The data cache is not modelled at all, and the S3's real
  replacement policy may differ: FIFO, tree-PLRU and random give the same
  ranking (`policies.py`).

**Sensitivity (`shift.py`).** I shifted the merged kernel's flash code by k
lines, for every k from 0 to 127. At `core` the warm misses range from 0 to
82, median 25. At `none` they range from 62 to 154, median 115. Any kernel
change ahead of or among the hot functions re-rolls these numbers, so neither
the morning's 99,406 nor the merged 99,806 is "the" value of `core`.

**Two side findings, outside SO-190.**
- **Two processes' code collides.** Every process's code starts at its
  slot's base plus the image header, and the slots are 128 KiB-aligned. So
  the client's and the server's sosrt functions alias each other set for set:
  `memcpy` sits at `0x42180060` and at `0x421a0060`. Offsetting each slot's
  code start would fix it; that is the builder's process placement.
- **A third of the trip is byte loops.** `memcpy`, `memmove` and `memset` run
  22k of the 69.5k instructions a call, and `translate_user` another 10k
  (`prof.py`).

### Likeliest cause, and what settles it

The likeliest cause is cache-set aliasing of the flash-resident part of the
path, re-rolled by SO-185's growth of `.text`. Nothing in the list or the
key is wrong, and no `?` entry is silently skipped.

**To settle it on the board:** the merged tree's `ipc_profile` (pll240, qio80,
stamps), with only a pad at the head of `.text` (`. = . + PAD;` as the first
statement of `.text` in `esp32s3.ld`, `padbuild.sh`). A pad moves every
kernel flash function by the same amount and changes nothing else. I built
and traced all four images; each reaches `halt pass` in the emulator.

| image | hot | pad | model warm misses | board warm median | sha256 |
|---|---|---|---|---|---|
| `pad128-core.bin` | core | 128 B | 0 | 95,165 | `454ee493ead7309e9878843698dd495cb9e3f2b14ebcdd51c03d5699e82035da` |
| `pad3200-core.bin` | core | 3200 B | 82 | 116,896 | `3b095330b12784f0eff32a0a3178c7d8d5f187d59437a04ab4fc7026dd485af7` |
| `pad2016-none.bin` | none | 2016 B | 88 | 138,709 | `02dc1bf4d8b99ca18a8d99d5982c56c22bf9af43a72ff409ff10713b6f48d9c5` |
| `pad896-none.bin` | none | 896 B | 144 | 151,967 | `7b8b8d80480392f2bdcafbc67f9d358abbc57aa8d9d6a4d0611690dd73216d7b` |

The images are in `scratchpad/so190/`. The unpadded merged pair
(`new-core.bin`, 17 misses; `new-none.bin`, 127) completes each set of
three. **The prediction:** on the board, the warm medians order as the misses
do: `pad128-core` < `core` < `pad3200-core`, and `pad2016-none` < `none` <
`pad896-none`. A spread of tens of thousands of cycles between pads of one
image confirms aliasing. A flat result means the cause is elsewhere (the data
cache, or the miss cost), and the gather below would not be worth its patch.

**The board confirmed it** (the reviewer's run, the six captures on the
issue). Within each value the medians rank as the misses: `core` 95,165 /
99,806 / 116,896 for 0 / 17 / 82, and `none` 138,709 / 139,712 / 151,967 for
88 / 127 / 144. A shift of a few hundred bytes moved `core` by 21.7k cycles.

### What is in SO-190's scope

The fold-in is the **gather** (section 6): the list's functions that an image
does not place in IRAM are linked contiguously at the head of `.text`, so the
flash part of the path cannot scatter over the sets. It changes bytes, so it
is the unit's second patch, after the byte-identical refactor; the pad run
confirmed the aliasing it answers.

`gather.py` models it on the merged image. It keeps the other kernel code at
each of 128 possible offsets, because the gather's own length moves it.
- **At `core`:** 0 to 20 warm misses, median 5, where the image as linked
  ranges 0 to 82, median 25.
- **At `none`:** 18 to 74, median 46, against 62 to 154, median 115.

`dispatch` stays outside the gather. It is the one unlisted kernel function
the path runs in flash, and at 25 KB it cannot be gathered usefully. What
remains of the spread is `dispatch`'s position plus the process collision
above.

## 1. The list becomes arch-free

- **`kernel/hot.txt`** holds the shared entries, in named groups: today's
  file without the S3's entries. Its line format stays as it is:
  - a `# group: NAME` line starts a group;
  - every other line is a linker symbol, or `? ` and one;
  - **the KiB leaves the header:** the size depends on the arch.

  Today's groups stay: `core`, `waiters`, `delivery` and `pipes`. The shared
  entries are `ktrap`, every `kcore.*` and `Slab.[]` prologue entry, and
  `? kcore.prof.stamp`.
- **Each HAL adds a file** named by its `board.toml` (section 2), with the same
  group lines. It may name only groups the kernel list has; any other name is
  refused, naming the file and line. Its entries are the HAL's own code and
  the C leaves the HAL links:
  - for the S3, `memcpy`, `memmove`, `memset`, `saw hal.fp_active(…)`,
    `saw hal.fp_area(…)`, `sos_fp_enable` and `? sos_ccount_read`;
  - the vectors and the assembly trap path stay in the HAL script's own IRAM
    sections (`esp32s3.ld:161`); they are not listed.
- **The merge.** Within a group, the merged entries are sorted bytewise, and
  a name listed twice, in one file or across the two, is refused.
  - **This reproduces the S3 exactly.** Today's file is already sorted that
    way, group by group (I checked all four). Its one exception is
    `s3hal.fp_*`, which matches nothing on the plain S3.
  - **Placement order has no performance effect.** IRAM is not cached, and
    a function's place in IRAM moves no flash function. The rule therefore
    only has to be deterministic, and sorting needs no position syntax in the
    HAL file.
- **The R8 gets its own additions file**, listing `saw s3hal.fp_active(…)`
  and `saw s3hal.fp_area(…)`, since its kernel reaches the S3 HAL as
  `s3hal`. The `?` alternatives for the two names go away. The only `?`
  entries left are the two the stamps add, so the optional mark can no
  longer hide a stale HAL name.
- **Membership stays a list of per-function input sections**, as the issue
  says:
  - a `@section` tag would keep the function, and keep its definition even
    where every call is inlined, on every board;
  - it cannot reach std's generic accessors (the `Slab.[]` prologues) or the
    C runtime.
- **Each group's growth is computed, not written.** The builder sums the
  group's `.text.NAME` and `.literal.NAME` input sections in the objects it
  links: the kernel object and the profile's native units. It rounds each
  section to 4 bytes, and rounds the group's sum up to the region's `grain`.
  - **This equals today's KiB** on the merged `ipc_profile` kernel: core
    10,056 bytes gives 10 KiB, waiters 3,040 gives 3, delivery 7,424 gives
    8, pipes 5,712 gives 6.
  - **Rounding stays per group,** as today. Rounding the total instead would
    make `all` 26 KiB, not 27, and move DRAM.
  - The unit holds this to every image of the identity check (section 4),
    whose `HOT_IRAM_BYTES` must not change. A computed size that lands within
    a few bytes of a grain boundary is the one way identity could fail. If it
    does, the unit stops and asks.
- **The check stays as it is** (`hotiram.saw:200`). Every function of a
  chosen group but a `?` one is a symbol of the link, between its region's
  start and end symbols; the refusal names the first five, each with its
  group.

## 2. The board's layout in `board.toml`

One table, which also replaces `[keys.hot]`:

```toml
# The kernel's hot path: kernel/hot.txt's groups and this HAL's additions.
# An image's `hot` key names the groups linked into the regions below; the
# rest stay in the flash code (ABI.md §14j).
[hot]
list = "kernel/hot.txt"            # the HAL's additions, from `hal`
default = "core"                   # the key's value when an image states none

# The vectors' and trap path's IRAM, which the chosen groups grow. Its twin
# in DRAM is the kernel range's start, which moves up as much.
[hot.regions.iram]
groups = ["core", "waiters", "delivery", "pipes"]
base = 0x4037_8000
len = 0x4000                       # with no group chosen
limit = 0x403A_0000                # where the kernel range's twin ends
grain = 0x400                      # each group's growth rounds up to this
gives = "kernel"                   # the [ram.*] range whose start moves up
```

**The rules** (in `board.saw`, which states the format):
- **Regions.** Each group of the merged list is in exactly one region's
  `groups`. The regions' names are their file and symbol names (below).
- **Bounds.** `base + len + growth` must not pass `limit`.
- **`gives`.** It is optional. It names a kernel `[ram]` range: the region's
  growth comes out of that range's start, so the growth must also fit its
  `len`. The usage report's "DRAM left" is that range's end minus `_bss_end`;
  today it is the runner's hard-coded `0x3FC8C000 + 144 KiB`
  (`sos_runner.py:23655`). With no `gives`, growth costs no RAM: the ESP32.
- **No `[hot]`, no placement.** A board without the table places nothing,
  generates nothing and checks nothing: riscv32, riscv32-flat, arm64 and the
  C3, unchanged.

**What the builder generates,** for each region `R`:
- `hot_R.ld` assigns `HOT_R_BYTES`, with `R` in capitals;
- `hot_R_sections.ld` lists the chosen groups' input sections, one line per
  function as today (`hotiram.saw:191`), groups in list order and names
  sorted within each;
- the region's start and end symbols are `_R_start` and `_R_end`.

For the S3's `iram` these are exactly today's names: `hot_iram.ld`,
`HOT_IRAM_BYTES`, `hot_iram_sections.ld`, `_iram_start` and `_iram_end`.
`boot.S` already copies `_iram_start` to `_iram_end`.

**Held to the script.** `sosimage board` holds `base` and `len` to the
board's script, as it holds `[flash]` (`boardcheck.saw:218`, `script_agrees`).
The S3 script gains `HOT_IRAM_BASE = 0x40378000;` and `HOT_IRAM_LEN = 16K;`,
and its `MEMORY` line uses them. Absolute symbols change no image byte.

**Where the builder reads it.** Today the profile carries the list's path and
the module name (`profile.saw:22`). Instead, the profile names the board file
and, when an image states one, the key's value. The builder reads `[hot]` from
the board file at `link`, `build` and `flash`, so the layout has one source.
`sosimage board` already reads both, and holds the profile's board file to
the one it checks.

## 3. The keys

- **`hot` stays an image key** (`[keys] hot = "core-waiters"`), and
  `imagefile.saw`'s `[keys]` reader accepts it on a board with `[hot]`. Its
  values are derived, not listed:
  - `none`, `all`, or
  - group names joined by `-`, in list order, each at most once.

  Today's 16 values in `board.toml:168` are exactly that set for four groups.
  Any other value is refused, naming the groups, as `hot_chosen` does
  (`hotiram.saw:143`).
- **The `keys/hot-*` directories go away:** all 16 of them, the `s3hot`
  entries in both boards' `modules`, and `[keys.hot]`. Nothing imports
  `s3hot`: `grep -rn "import s3hot"` finds nothing, and each directory's
  `lib.saw` names nothing. Their only job was to give the module a directory
  per value. Dropping the module path changes no kernel byte, because an
  unimported module is never compiled; the identity check proves it.
- **The board names its default:** `[hot] default`, which must be a valid
  value. These stop carrying it:
  - the runner's `ESP32S3_DEFAULT_KEYS[7]` (`sos_runner.py:23439`);
  - the `s3hot=` mapping (`:23547`);
  - `product.py`, which uses that tuple.

  A case or an image that states no `hot` gets the board's. The runner names
  a build directory `-hot-VALUE` only when a value is stated.
- **The runner's Python twin of the list goes:** `_hot_iram_groups`,
  `_hot_iram_chosen`, `_hot_iram_pieces`, `_check_hot_iram` and
  `_hot_iram_use` (`:23559` to `:23666`).
  - The usage line ("IRAM 21920 of 26624 bytes, kernel DRAM … left") comes
    from the builder's `link` result.
  - The runner's own image path (`SOS_IMAGE_BUILDER=python`, `:20394`) gets
    the two pieces from a new `sosimage hot BOARD VALUE DIR`, which writes
    them. The format then has one reader, in Saw.

## 4. The S3 is proven unchanged

The unit's first patch must leave every S3 image byte-identical. Its patch
comment carries this proof:
- **ipc_profile** (pll240, qio80, stamps), at `none`, `core` and `all`: the
  board image's sha256 before and after (`--emit-flash`). Today these are
  `96a80e59…`, `1c372066…` and the `all` build's.
- **The template product's ESP32-S3 image** (`sosimage flash`, as the S3
  smoke's product phase builds it) at its default and with `[keys] hot =
  "none"` and `"all"`. This covers the builder's own `build` and `flash`
  paths.
- **One harness case and one stock-root case of the smoke** at the default.
- **The R8.**
  - `psram_stress` at `none`: byte-identical.
  - At `core` and `all`, the sorted merge moves `s3hal.fp_*` from after
    `memset` to after the `Slab.[]` prologues. That is IRAM order only. The
    proof is that every flash and DRAM symbol keeps its address and size,
    IRAM holds the same symbol set in the same total, and `HOT_IRAM_BYTES`
    is equal.
  - The owner ruled this reorder acceptable (rulings, item 1).
- **riscv32 and arm64:** one gate case's ELF each, unchanged. They have no
  `[hot]`.
- **The suites.** The S3 smoke, run by the server, passes with no expected
  line moved.

## 5. What a new board writes

1. **Two INCLUDEs per region in its linker script.**
   - `INCLUDE hot_R.ld` goes before `MEMORY`. `MEMORY` grows the region by
     `HOT_R_BYTES` and, if the region `gives`, moves the giving range's
     origin up by as much.
   - `INCLUDE hot_R_sections.ld` goes inside the region's output section,
     between `_R_start` and `_R_end`.
   - The script also states `HOT_R_BASE` and `HOT_R_LEN`.
2. **A `[hot]` table** in its `board.toml`: `list`, `default`, and a region
   table each.
3. **Its additions file:** the HAL's own functions on the path and the C
   leaves it links, under the kernel list's group names.

No builder code is written for the board.

**The plain ESP32 on paper.** It is an ESP32-D0WD-V3: 4 MB of flash in DIO
at 40 MHz, no PSRAM, booted by the ROM from flash 0x1000 with no IDF
bootloader (the issue's comments 2 and 3). The memory facts are from the
ESP32 TRM's memory chapter as I know it; the port confirms them.

- **IRAM.**
  - SRAM0 is 0x4007_0000 to 0x4009_FFFF on the instruction bus only.
  - Its first 64 KiB is the two CPUs' cache memory (PRO 0x4007_0000,
    APP 0x4007_8000). It is left alone, as the S3 leaves 0x4037_0000 alone.
  - The rest, 0x4008_0000 to 0x4009_FFFF (128 KiB), has no DRAM twin.
    Growth there gives up nothing, so the region states no `gives`.
- **DRAM.**
  - SRAM2 is 0x3FFA_E000 to 0x3FFD_FFFF, and SRAM1's data alias is
    0x3FFE_0000 to 0x3FFF_FFFF.
  - SRAM1's instruction alias (0x400A_0000 up, in reverse word order) is not
    used: the region's `limit` is SRAM0's end.
- **The ROM loads the region.** It copies the image header's RAM segments.
  The IRAM segment is the vectors, the trap path, the boot stub and the hot
  groups, linked `> IRAM` with no flash load image, so nothing like `boot.S`'s
  copy is needed. The layout states only the region's VMA; the script decides
  how it is loaded.
- **The flash-resident part** (IROM at 0x400D_0000 up, DROM at 0x3F40_0000
  up) is outside the segment list, at 64 KiB-aligned flash offsets the stub
  maps (comment 3). The gather of section 6 is the head of that `.text`, so
  its alignment in the cache is fixed by the 64 KiB page.
- **The cache's SRAM.** Each CPU's cache is 32 KiB, and as I recall the TRM
  it is two-way and shared by instructions and data. A web search did not
  confirm it, so the port checks. At two ways the aliasing of Part A is far
  likelier than at eight. The ESP32's line fill is also slower, DIO at
  40 MHz against the S3's QIO at 80 MHz, about four times the bus time. Both
  argue for more IRAM, which here costs no DRAM.

  ```toml
  [hot]
  list = "kernel/hot.txt"
  default = "all"

  [hot.regions.iram]
  groups = ["core", "waiters", "delivery", "pipes"]
  base = 0x4008_0000
  len = 0x4000                     # the port measures its vectors and stub
  limit = 0x400A_0000
  grain = 0x400
  ```
- **No SYSTIMER.** The warm path reads no timer. Outside `kcore`, the trace
  of the merged image's warm call runs only `hal.fp_active`, `hal.fp_area`,
  `sos_ccount_read` and `sos_fp_enable` besides the trap path (`prof.py`), and
  the stamps read CCOUNT, which the ESP32 has. So the ESP32's additions are its
  FP helpers, its FP enable, `? sos_ccount_read` and the C leaves. If the port
  takes `memcpy` and its kind from the ROM, they are not linked and not
  listed. A future tick group would list the port's own timer acknowledge
  (TIMG or CCOMPARE) under the same group name the S3 uses for its SYSTIMER
  one.

## 6. The gather (the fold-in from Part A)

The second patch adds one optional region kind: `[hot.regions.text]` with
`gather = true` and no `groups`.
- **What it does.** The builder writes `hot_text_sections.ld` with every
  listed function that no fast region took, in list order, and the script
  INCLUDEs it at the head of `.text`. On the S3 that is right after
  `.literal.start` and `.text.start` (`esp32s3.ld:178`).
- **The effect.** The flash-resident part of the path is then contiguous and
  in a fixed order. Code growth elsewhere moves it as a block, which keeps its
  lines spread one or two to a set.
- **Its check.** Each gathered function lies between `_hot_text_start` and
  `_hot_text_end`.
- **The model's estimate:** at `core`, a warm-miss range of 0 to 20 instead
  of 0 to 82; at `none`, 18 to 74 instead of 62 to 154 (Part A).
- **It is measured before it merges.** The patch's board images are
  `ipc_profile` at `none` and `core`, with and without the gather. Patch 1's
  identity proof does not apply to it.

## 7. The board's cache, declared

A board whose code runs from flash through a cache states the cache's shape,
so the builder can check the gather and report the hot path's spread. This
rides with the gather (patch 2): the same table, the same ELF check, the same
board run.

```toml
# The instruction cache in front of the flash windows (ABI.md §14j).
[cache.icache]
len = 0x8000                       # bytes
ways = 8
line = 32                          # bytes
shared = false                     # true: it also serves the data window
```

- **Optional.** A board without `[cache]` checks and reports nothing new:
  riscv32, riscv32-flat, arm64 and the C3, whose code runs from RAM.
- **What it covers.** The `[flash]` windows' code addresses: a function
  there is cached, one in a fast region is not.
- **A shared cache.** `shared = true` says the cache also serves the flash
  data window, as the plain ESP32's likely does (section 5). The builder
  cannot tell statically which data lines a call reads, so on such a board
  the report is labelled a code-only count: the data the path reads shares
  the same sets, and the real conflict is higher. The refusal still holds,
  since a block longer than `len` evicts its own lines on any cache.
- **Held to the HAL.** `sosimage board` compiles the HAL's numbers, as it
  does the console window (`boardcheck.saw:303`), and refuses a table that
  differs from them. On the S3 these are `ICACHE_BYTES`, `ICACHE_WAYS` and
  `ICACHE_LINE` (`lib.saw:2072`), which the HAL already hands the cache at
  boot, so the shape has one source. A HAL that states no such numbers
  cannot state the table. `len` must be `ways × line × sets` with a whole
  number of sets.
- **The refusal.** With `[cache]` and a gather region, the linked
  `_hot_text_end − _hot_text_start` must not exceed `len`: past that, the
  block evicts its own lines and the gather no longer holds. The message
  names both numbers and the groups that would move to a fast region.
- **The report.** After a link, the usage report prints, for the hot path's
  cached functions (whole extents, so an upper bound on what a call runs),
  the most lines that fall in any one set against `ways`. It is printed and
  never refused: whole extents overcount, and code outside the list (the
  dispatcher, the processes') shares the sets. It is the number that moved
  in Part A, now visible at build time.
- **Its tests.** The builder's: the table read and its refusals (a
  missing `shared`, a non-multiple `len`, a mismatch with the HAL's numbers,
  a table on a HAL without them), the block over `len`, and the report's
  count on a synthetic symbol table.
- **Later users.** Staggering each process's code start (a separate issue)
  reads `len / ways` from this table.

## The implementation unit

**SO-190 U1: the generic hot layout.** Sonnet, two patches.

- **p1, the refactor, byte-identical** (section 4). It is large but
  mechanical:
  - **`tools/sosimage`:**
    - `hotiram.saw` becomes regions, the merge of two lists, the derived
      values and the computed growth, which needs section sizes read from
      the objects;
    - `board.saw` reads and refuses `[hot]`;
    - `boardcheck.saw` holds `base` and `len` to the script;
    - `profile.saw` takes the board file and the value;
    - `imagefile.saw` reads the builder key;
    - `build.saw` handles `link`, `build` and `flash`, plus a new `hot`
      command;
    - tests: merge order, duplicates, unknown groups, values, layout
      refusals, growth, and the S3 and R8 files read clean.
  - **The S3 and R8:**
    - `kernel/hot.txt` (new);
    - `hal/xtensa-esp32s3/kernel/hot.txt` and the R8's;
    - both `board.toml`s;
    - delete the 16 `keys/hot-*` directories;
    - `esp32s3.ld`'s two new symbols and its header.
  - **Runner and product:** drop the Python twin, the `s3hot` mapping and
    the default tuple slot; `product.py` follows.
  - **Docs:**
    - ABI.md §14j;
    - the S3 `README.md`;
    - `board.saw`'s format header;
    - CLAUDE.md's repo-map lines for the S3 HAL and `kernel/`.
  - **Tests:** builder `blade test`, the S3 smoke's narrowed cases, and the
    identity table.
- **p2, the gather and the cache table** (sections 6 and 7); the pad run
  confirmed the aliasing the gather answers. It is small: one region kind,
  one INCLUDE, the `[cache]` table and its HAL check, the block's refusal,
  the report line, and their tests. It needs a board run of its four
  images.

## The owner's rulings

1. **The R8's core and all images: sorted.** The sorted merge keeps the plain
   S3 byte-identical and reorders two R8 functions within IRAM; no flash or
   DRAM symbol moves. No HAL-controlled order rule is added.
2. **The pad images** ran before the gather is built; they confirmed
   aliasing (Part A).
3. **Which images the board ran:** settled; see Part A's first section.
4. **The process code collision** gets an issue of its own, for later: it is
   outside SO-190.
