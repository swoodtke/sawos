# The plain ESP32 (the owner's DevKit V1): a port, the design (r2)

The board is an ESP32-D0WD-V3 rev 3.1: two Xtensa LX6 cores, a 40 MHz
crystal, 4 MiB of flash read in DIO at 40 MHz, and no PSRAM. It boots with no
ESP-IDF bootloader, as the owner ruled: the kernel image is its own boot
stage, written at flash 0x1000 (SO-190 comments 2 and 3).

The design answers the brief's six points in order, then lists the board
stages, the owner's rulings and the question left open.

**Markers.**
- **[read F:L]** is a file and its lines. Paths are from the sawos root at
  main `724c5198`, except for these prefixes:
  - `IDF/` is ESP-IDF v5.4.1;
  - `EQ/` is espressif/qemu tag `esp-develop-9.2.2-20250817`, the build
    installed here;
  - `SL/` is the sawlang checkout
    `.toolchains/b5b73b1a4e810919fb163ffce51468d0f4707727`;
  - `ROM` is `esp32_rev300_rom.elf` from esp-rom-elfs 20241011, cited by
    address or section.

  IDF and EQ are sparse clones in the scratchpad, under
  `/private/tmp/claude-501/-Users-shawn-Projects-sawos/34c0d76b-723c-482d-939f-716d368f6e5c/scratchpad/esp32port/`
  (`idf/`, `eq/`).
- **[ran P1]** is r1's boot probe, in that directory's `probe/`: `probe.S`,
  its link script, `mkimg.py` and `run.sh`, with the transcripts `run1.txt`
  and `probe0.txt`.
- **[ran P2]** is r2's probe, in that directory's `r2/`: `probe2.S`,
  `probe2.ld`, `mkimg2.py` and `run2.sh`, with the transcripts `p2.txt` and
  `p2b.txt` (built `-DNO_APP_MAP`).
- **[ran T3]** is r2's timer probe in `r2/`: `t3.S` and `t3g.S` with `t3.ld`,
  transcripts `t3t0.txt`, `t3t1.txt`, `t3lact.txt`, `t3g1.txt` and `t3m.txt`.
- Every probe was booted under `-machine esp32` through
  `.leadwork/locked.sh`.
- **UNVERIFIED** marks a claim nothing here settled. Each one names the board
  stage or probe that would settle it.

The board on the lead's Mac was not touched.

### What changed from r1

- **The IBUS map (t1).** P1 had mapped flash 0xD_0000 at 0x400D_0000; the
  port now maps flash 0 there, which P2 probes: both tables read back page
  for page, and one flash word reads the same through both windows.
- **`_start` (t2).** Each board keeps its own `_start`; the ESP32's carries
  no S3 watchdog block. The prologue and tail the two share are macros in
  `xtcore` (1b, 1h).
- **The timer (t3, t5, and a new finding).** On this emulator a TIMG alarm
  never raises its interrupt, armed as IDF arms it (T3). The tick and every
  deadline move to each core's own CCOMPARE0, CPU interrupt 6, and TIMG0
  timer 0 stays the clock, counting with no alarm (1e). This is also IDF's
  default tick on this chip. Core 1's tick is its own CCOMPARE0, and the
  unrouted sink stays 6, because an internal interrupt takes no matrix input
  (5).
- **Core 1's cache (t4).** The stub maps both MMU tables, opens both CPUs'
  buses and enables both caches, so `start_cores` needs no ROM call. P2
  starts core 1 under that map and runs it from IROM; without the APP map it
  faults (1b, 5).
- **`+dfpaccel` (t6).** Kernel and C are built with `-dfpaccel`, and the
  opcode check refuses the three DFP user registers. Nothing this tree builds
  can reach them (1a, 2c).
- **Smaller notes (t7):** the probes go into the tree in U2, the 0x4008_0000
  caveat is weakened, the matrix's reset value is corrected, the ROM's RAM
  and entry-point names are corrected, and the targeted tests use the
  runner's own form.
- **The owner's rulings** on r1's questions 1-4 are in, the lead runs the
  board stages, and the smoke's list is short (4b).
- **The kernel's DRAM range is sized from measurement:** 104 KiB, down from
  144, with an 8 KiB kernel stack. Processes get 216 KiB (1i).

---

## What the probes settled

### P1: the ROM's loader and the handover

P1 is a hand-written esptool image of RAM segments only: IRAM at
0x4008_0400 (and again at 0x4008_0000), and DRAM at 0x3FFB_0000. It is
written at flash 0x1000, beside one flash-resident function and one data
word. Booted under `-machine esp32`, the ROM printed this [ran P1,
`run1.txt`]:

```
rst:0x1 (POWERON_RESET),boot:0x12 (SPI_FAST_FLASH_BOOT)
mode:DIO, clock div:2
load:0x40080400,len:652
load:0x3ffb0000,len:588
entry 0x40080458
```

**P1's IROM map was flash 0xD_0000 at 0x400D_0000,** not flash 0: its call
was `cache_flash_mmu_set(0, 0, 0x400D_0000, 0xD_0000, 64, 51)` [read
`probe/probe.S:29,127-132`], `mkimg.py` wrote IBUS bytes at `LMA -
0x4000_0000` [read `probe/mkimg.py:21`], and entry 77 read back 0xD after
the map [ran P1, `run1.txt`, `mmu77_after`]. That is IDF's arrangement for
an app at flash 0xD_0000. P2 probes the layout the port builds on.

**The handover state** [ran P1, read after the stub's `entry a1, 64`]:

| register | value |
|---|---|
| PS | `0x00060320`: WOE, CALLINC 2 (a `callx8`), UM, INTLEVEL 0, as on the S3 [read hal/xtensa-esp32s3/ABI.md:182-200] |
| a1 | `0x3FFE_3E70`, the ROM's PRO stack, below `__stack` 0x3FFE_3F20 [ROM symbols] |
| VECBASE | `0x4000_0000`, the ROM's vectors |
| PRID | `0xCDCD` |
| ATOMCTL | `0x15` |
| INTENABLE | 0 |
| CPENABLE | 0 |
| TIMG0 `WDTCONFIG0` | `0x0004_C000`: bit 14, the flash-boot enable, is set |
| RTC `WDTCONFIG0` | 0 on the emulator |
| RTC `CLK_CONF` | `0x2000_0000`: `SOC_CLK_SEL` = 0, so the clock is the crystal |
| DPORT APPCPU reset | 1: the APP CPU is held in reset |
| DPORT APPCPU clock gate | 0 |
| DPORT APPCPU run-stall | 0 |
| `PRO_CACHE_CTRL` | `0x28`: the cache is on |
| `PRO_CACHE_CTRL1` | `0x6`: IRAM1 and IROM0 masked; IRAM0, DRAM1 and DROM0 open [read IDF/components/soc/esp32/register/soc/dport_reg.h:299-332] |
| MMU entries | all 0 (`mmu_init` memsets the table [ROM 0x4000_95A4]) |

**The emulator's clocks.**
- TIMG0 counted 2,620 against CCOUNT's 5,200 at divider 2. So APB equals the
  CPU's 40 MHz there, TIMG0 runs at 20 MHz, and CCOUNT runs at twice
  TIMG0's rate.
- `EQ/hw/misc/esp32_rtc_cntl.c:212-214` agrees: the reset clock is the
  crystal, `xtal_apb_freq` 40 MHz and `pll_apb_freq` 80 MHz.
- The sawlang suite's stub sets divider 2 and answers 40 MHz ("APB's 80 MHz
  halved") [read SL/tests/freestanding/hal/esp32/boot.S:35-36]. On this
  emulator, after this ROM, that timer counts at 20 MHz: **a finding for the
  sawlang lead.**

### P2: the port's map, both CPUs, and core 1

P2 runs in the ROM's frame and does what the stub does (1b) [ran P2,
`p2.txt`]:
- every entry of both MMU tables invalid (0x100), then
  `cache_flash_mmu_set` for DROM (`0x3F40_0000`, flash 0, 64 pages) and for
  IROM (`0x400D_0000`, **flash 0**, 51 pages), on CPU 0 and on CPU 1: all
  four answered 0;
- IRAM0 (bit 0) and DROM0 (bit 4) opened in `PRO_CACHE_CTRL1` and
  `APP_CACHE_CTRL1`, `Cache_Read_Enable(0)`, then `Cache_Flush(1)` and
  `Cache_Read_Enable(1)` with core 1 still held in reset;
- both tables read back: DROM entry e holds page e, IROM entry 77 + k holds
  page k, for every e < 64 and k < 51, on both tables (`pro_table_mismatches`
  and `app_table_mismatches` 0; entry 77 reads 0 and entry 127 reads 0x32);
- core 0 called a function at `0x4011_0004` (flash 0x4_0004) and read
  `0x600DC0DE`, read the DROM word at `0x3F60_0000` (`0xDA7A0001`), and
  read the word at flash 0x4_0000 as `0x600DC0DE` both through IBUS
  (`0x4011_0000`) and through DBUS (`0x3F44_0000`): one constant offset per
  window, the same bytes behind both;
- `APP_CACHE_CTRL` went from 0 to `0x28`, as the PRO cache reads after the
  ROM;
- core 1 was started as IDF starts it (5): boot address through
  `ets_set_appcpu_boot_addr` [ROM 0x4000_689C], clock gate on, run-stall
  off, reset pulsed.

Core 1, entered by the APP ROM's `callx`, recorded:

| | value |
|---|---|
| PS | `0x00060020`: WOE, CALLINC 2, UM, INTLEVEL 0 |
| a1 | `0x3FFE_7DA0`, inside the APP ROM's stack (to 0x3FFE_7E30 [ROM `__stack_app`]) |
| PRID | `0xABAB` |
| ATOMCTL | `0x15` |
| VECBASE | `0x4000_0000` |
| CPENABLE | 0 |
| the IROM call, the DROM word, the IBUS word | `0x600DC0DE`, `0xDA7A0001`, `0x600DC0DE` |

**Without the APP map** (`-DNO_APP_MAP`: the APP table left as the ROM left
it and its cache off), core 1's first IROM fetch is fatal: "Fatal exception
(0): IllegalInstruction, epc1=0x40110004", the APP table has 113 entries
off their pages, and core 1 never raises its flag [ran P2, `p2b.txt`]. So the
emulator models a per-core cache and map, as the reviewer read the IDF
sources (5).

**A toolchain hazard the probe met.** An `.literal` naming a local label in
the same section links to the section's start: esp-clang 20.1.1's integrated
assembler stores the offset in the section bytes but emits a RELA relocation
with addend 0, and `ld.lld` takes the addend [ran `r2/rel.S`, for both
`-mcpu=esp32` and `-mcpu=esp32s3`: `.rela.literal.probe` shows `.text.probe
+ 0` twice, the linked pool holds the same address twice]. P2 marks its call
targets `.global`. The S3's `boot.S` literals all name global symbols today
[read hal/xtensa-esp32s3/kernel/boot.S, its `.literal` lines]; U3's stub
must keep to that. **A finding for the sawlang lead.**

### T3: the emulator's TIMG alarm does not fire

Armed as IDF arms one (`LEVEL_INT_EN | ALARM_EN`, `AUTORELOAD` 0, divider
2, the alarm 512 counts ahead of a latched count, `INT_ENA` set), no TIMG
alarm raised `INT_RAW` [ran T3]:
- TIMG0 timer 0, timer 1 and LACT, and TIMG1 timer 0: `int_raw` 0 each time,
  with the alarm and config words reading back as written and the counter
  past the alarm by 33,000 counts or more (1.6 ms of its time);
- polled through MMIO for 0.95 s of counter time: still 0 (`t3m.txt`);
- in the same runs, CCOMPARE0 set 1,024 cycles ahead raised bit 6 of
  `INTERRUPT` (`interrupt_sr=0x40`).

P2's own timer section agrees: no level, no reload under `AUTORELOAD`, no
route of timer 1's source to the PRO CPU [ran P2, `p2.txt`, lines 20-29].

The source reads as if the alarm should fire [read
EQ/hw/timer/esp32_timg.c:343-372,436-487]; the cause was not found. Two
things in it matter whatever the cause:
- a config write re-evaluates the alarm, and an alarm write does not
  [read :166-205];
- an alarm at or behind the count when the config is written is dropped,
  never fired [read :473-479].

**The design therefore uses no TIMG alarm (1e).**

### IDF's order, and the ROM's entry points

IDF's bootloader runs `Cache_Read_Disable(0)`, `Cache_Flush(0)`, every MMU
entry invalid, then `cache_flash_mmu_set` for DROM and IROM on CPU 0 and on
CPU 1, opens the buses of both CPUs, and enables CPU 0's cache, leaving "the
Application" to do `Cache_Flush(1)` and `Cache_Read_Enable(1)` [read
IDF/components/bootloader_support/src/bootloader_utility.c:872-946]. Its IROM
map puts the app's flash offset, whatever it is, at 0x400D_0000 (`irom_addr`
is the partition's text, :911-918), so any page-aligned flash offset may be
mapped there.

The stub calls the ROM's own routines:
- `Cache_Read_Disable_rom` 0x4000_9AB8, `Cache_Flush_rom` 0x4000_9A14,
  `cache_flash_mmu_set_rom` 0x4000_95E0, `Cache_Read_Enable_rom`
  0x4000_9A84 [read IDF/components/esp_rom/esp32/ld/esp32.rom.ld:28-31];
  the ROM ELF names the same addresses without the suffix [ROM symbols];
- IDF's unsuffixed functions are inline wrappers that add
  `DPORT_STALL_OTHER_CPU` around the ROM call [read
  IDF/components/esp_rom/esp32/include/esp32/rom/cache.h:68-174]. The stub
  needs no stall: core 1 is held in reset while it runs.

---

## 1. The board's HAL

### 1a. The core is the S3's core for everything the kernel touches

`EQ/target/xtensa/core-esp32/core-isa.h` and `core-esp32s3/core-isa.h` agree
on everything the HAL depends on (the two files diffed here):
- every interrupt's level and type;
- every vector offset (user 0x340, kernel 0x300, double 0x3C0);
- windowed registers (64 ARs), loops, MAC16, booleans, THREADPTR, four MISC
  registers;
- S32C1I and ATOMCTL;
- the single-precision FPU;
- three CCOMPAREs (CPU interrupts 6, 15 and 16);
- one ring (`XCHAL_MMU_RINGS 1`, core-esp32/core-isa.h:648) and no MMU
  (:642).

clang's features for `-mcpu=esp32` and `-mcpu=esp32s3` differ by exactly
`+dfpaccel` (ESP32) and `+esp32s3` (the S3's PIE extension) [ran
`clang -###` for both].

**`+dfpaccel` brings state the S3's frame does not hold.** The ESP32 core
has three user registers the S3 lacks, `f64r_lo`, `f64r_hi` and `f64s` (UR
234-236), which is why `XCHAL_NCP_SA_SIZE` is 48 there against the S3's 36
[read IDF/components/xtensa/esp32/include/xtensa/config/tie.h:64,111-124;
.../esp32s3/.../tie.h:67]. The DFP-assist instructions that use them
(`f64addc`, `f64iter` and the rest [read
EQ/target/xtensa/core-esp32/xtensa-modules.inc.c, the opcode names]) are not
saved across a preemption by anything. They are kept out instead:
- **nothing this tree compiles can emit them.** esp-clang knows no DFP-assist
  mnemonic: `f64addc` is refused for both CPUs, and only `rur`/`wur` of the
  three registers assemble, for `esp32` alone [ran `r2/t.s` through clang].
  A `Float` operation lowers to a call of Saw's integer-only soft-float
  routines [read SL/std/builtins/float.saw:1-31; ran clang on `r2/dfp.c`:
  every double operation is a `callx8`];
- **the build turns the feature off:** `-dfpaccel` in the board's `cflags`
  and in the profile's sawc features. sawc accepts `--target-features
  -dfpaccel` with `--target-cpu esp32`, and the code is the same with and
  without it [ran sawc on `r2/d.saw` both ways: the disassemblies are
  identical, with no `rur` or `wur`];
- **the opcode check refuses the three registers by name** in the kernel and
  in every process image (2c). A hand-encoded DFP-assist opcode is outside
  what the check holds, as any other hand-made instruction is on the Flat
  tier (1j).

So the trap frame, the trap entry, the window handlers, the Alloca path, the
FP save and load, `sos_windowed_call`, the idle `waiti` and the masked-kernel
rule all hold unchanged [read hal/xtensa-esp32s3/kernel/boot.S:364-1113,
lib.saw:655-1060].

**The CPU interrupts.** The device table is the S3's,
`[2, 3, 4, 8, 9, 12, 13, 17, 18]` [read lib.saw:1702], plus 1, which the S3
keeps for its timer and the ESP32 does not (1e). All are level-1 external
interrupts [read EQ/target/xtensa/core-esp32/core-isa.h:477-490]. 5 stays
out, as on the S3, until a probe shows it driven. The timer is CPU
interrupt 6, CCOMPARE0, internal and level 1 [read core-isa.h:379,417,455].

### 1b. Boot

The ROM's esptool loader copies the header's RAM segments and enters the
entry with `callx8` [ran P1]. The kernel's `_entry`, in IRAM, runs in this
order:

1. **Windowed, in the ROM's frame.** `entry a1, 32`. Nothing in the image is
   flash-resident until step 3, so this code runs from the RAM the ROM
   loaded.
2. **The watchdogs off,** each unlocked with `0x50D83AA1`:
   - TIMG0's: `WDTWPROTECT` +0x64, `WDTCONFIG0` +0x48 = 0, at base
     0x3FF5_F000;
   - the RTC's: `WDTWPROTECT` 0x3FF4_80A4, `WDTCONFIG0` 0x3FF4_808C = 0
     [read IDF/components/soc/esp32/register/soc/timer_group_reg.h:236,348;
     rtc_cntl_reg.h:1615,1746].

   IDF says both flash-boot watchdogs "will have been automatically enabled"
   by this point [read IDF/components/bootloader_support/src/
   bootloader_init.c:66-67]. The emulator enables TIMG0's at reset
   [read EQ/hw/xtensa/esp32.c:455; ran P1], but not the RTC's. The ESP32
   has no super watchdog. That the RTC watchdog runs on the part is
   UNVERIFIED; stage E1's 120-second run settles it.
3. **The flash map, both CPUs, with the ROM's routines,** as P2 does it
   [ran P2]:
   1. `Cache_Read_Disable_rom(0)`, `Cache_Read_Disable_rom(1)`,
      `Cache_Flush_rom(0)`;
   2. all 256 entries of each table written 0x100 (invalid): the PRO table
      at 0x3FF1_0000, the APP table at 0x3FF1_2000;
   3. `cache_flash_mmu_set_rom(cpu, 0, 0x3F40_0000, 0, 64, 64)` and
      `cache_flash_mmu_set_rom(cpu, 0, 0x400D_0000, 0, 64, 51)` for cpu 0
      and 1: **flash 0 at each window's base**; each must answer 0, or the
      stub stops (below);
   4. IRAM0 (bit 0) and DROM0 (bit 4) cleared in `PRO_CACHE_CTRL1`
      (0x3FF0_0044) and `APP_CACHE_CTRL1` (0x3FF0_005C) [read
      dport_reg.h:266,494,305-332,533-560;
      IDF/components/hal/esp32/include/hal/cache_ll.h:101-166:
      0x400D_0000 is the IRAM0 bus, `SOC_IRAM0_CACHE_ADDRESS_LOW`,
      ext_mem_defs.h:16];
   5. `Cache_Read_Enable_rom(0)`, then `Cache_Flush_rom(1)` and
      `Cache_Read_Enable_rom(1)`, IDF's application step done here, with
      core 1 held in reset as it is when IDF does it [read
      IDF/components/esp_system/port/cpu_start.c:288-306].

   This needs no `sos_windowed_call`: it runs in the ROM's own windowed
   frame, on the ROM's stack, with the ROM's vectors. If a map call answers
   non-zero, the stub writes a fixed line on UART0 and spins: the kernel's
   console is not up yet.
4. **The ESP32's `_start`,** its own, not the S3's. The S3's `_start` turns
   off the S3's watchdogs at fixed S3 addresses right after CPENABLE [read
   hal/xtensa-esp32s3/kernel/boot.S:196-206,268-309]. On the ESP32
   0x6000_8000 is the AHB alias of RTC_CNTL [read
   EQ/include/hw/misc/esp32_reg.h:12,64; EQ/hw/xtensa/esp32.c:248-256], so
   those stores would land on `WDTCONFIG3` (+0x98) and on `STORE4`-`STORE6`
   (+0xB0, +0xB4, +0xB8), the ROM's XTAL frequency, APB frequency and
   entry-address words [read IDF/components/soc/esp32/register/soc/
   rtc_cntl_reg.h:1722,1784,1792,1800; IDF/components/esp_rom/esp32/
   include/esp32/rom/rtc.h:50-63]. The ESP32's `_start` is:
   - the shared prologue: PS = `0x0F`, one window, CPENABLE = 0;
   - **no watchdog block** (step 2 did the ESP32's) and **no copy of the
     vectors or of `.data`** (the ROM loaded both);
   - the shared tail: `.bss` zeroed, VECBASE set, `EXCSAVE1` = 0, `kmain`
     called on the kernel stack.

   The prologue and the tail are two assembler macros in `xtcore` (1h),
   which the S3's `_start` uses too, unchanged in its bytes.

The RAM segments are:
- IRAM from 0x4008_0000: the vectors (1 KiB-aligned), the trap path, the
  stub, `sos_windowed_call` and the hot groups;
- the kernel's `.data` in DRAM.

The ROM loaded IRAM at 0x4008_0000 itself on the emulator [ran P1,
`probe0.txt`]. IDF's own bootloader starts at 0x4008_0400 only so that
idf_monitor does not decode the ROM's "entry 0x40080xxx" line as an exception
vector [read IDF/components/bootloader/subproject/main/ld/esp32/
bootloader.ld:21-26], not because the ROM cannot load there. Stage E1
confirms the load on the part; if it fails, the table moves to 0x4008_0400,
which keeps its 1 KiB alignment.

**The clock.** The ROM leaves the crystal at 40 MHz, with APB equal to it
[ran P1]. The first port keeps it: an `e32clock` key with `rom` as its only
value. The PLL keys are a later unit (section 6, U7).
- The PLL bring-up is IDF's `rtc_clk_bbpll_configure`, an analog-bus write
  through `rom_i2c_writeReg` [ROM 0x4000_41A4], made through
  `sos_windowed_call` as the S3's clock keys do.
- The switch is `DPORT_CPU_PER_CONF` and `RTC_CNTL_CLK_CONF.SOC_CLK_SEL`
  [read EQ/include/hw/misc/esp32_dport.h:86-87;
  IDF/.../rtc_cntl_reg.h:863-881].
- Each PLL key also sets UART0's `CLKDIV` (+0x14), because the UART's clock is
  APB, TIMG0's divider, and the CCOUNT-to-count ratio (1e).
- The owner ruled that the default moves to `pll80` once U7 and U8 pass on
  the board.

### 1c. Trap entry and vectors

These are shared, unchanged (1a, 1h).

The differences are the board's alone:
- the vector table and trap path land in a ROM-loaded segment, not an IRAM
  copy;
- `kernel_fault`'s console leaf is the ESP32's UART0;
- `vec_fatal` and the semihosting stop are the S3's.

### 1d. The interrupt matrix

The matrix is in DPORT: the PRO map is at 0x3FF0_0104 + 4 × source and the
APP map at 0x3FF0_0218. Map registers hold 5 bits [read
EQ/include/hw/misc/esp32_dport.h:172-177; EQ/hw/xtensa/esp32_intc.c:21,
52-57]. On silicon they reset to 16 [read
IDF/components/soc/esp32/register/soc/dport_reg.h:1224-1225], on the
emulator to 6 [esp32_intc.c:21,79]; every source reads 6 after `intc_init`,
which writes them all.

The sources number 69 (0..68)
[read IDF/components/soc/esp32/include/soc/interrupts.h:17-88]:

| source | number |
|---|---|
| TG0 T0, T1, WDT, LACT level | 14, 15, 16, 17 |
| TG1 T0 level | 18 |
| GPIO | 22 |
| FROM_CPU 0..3 | 24..27 |
| UART0 | 34 |
| LEDC | 43 |
| CACHE_IA | 68 |

The emulator's matrix has the S3's semantics:
- a route moves a CPU interrupt's level only when its source changes
  [read esp32_intc.c:24-39];
- a source drives only an **external** CPU interrupt: the handler looks the
  route up in the core's external-interrupt list [read esp32_intc.c:31-36],
  which does not hold 6 [read core-esp32/core-isa.h:477-502].

So the S3's code runs with three constants changed: the base, the source
count and the console's source [read lib.saw:1679-1703]. **The timer takes no
source** (1e). The unrouted sink stays CPU interrupt 6, CCOMPARE0's line: an
internal interrupt takes no matrix input, so a parked route never reaches it,
even while it is the tick. IDF does the same on this chip: it parks a
disabled source on 6 [read IDF/components/esp_hw_support/intr_alloc.c:
848,907] while its default FreeRTOS tick runs on CCOMPARE0, interrupt 6
[read IDF/components/freertos/Kconfig:472-495]. The S3 comment that 6 "is
never enabled" [read lib.saw:1674-1676] is true there and not here; the
ESP32's comment says the line takes no matrix input.

`[lines] reserved = [14, 15, 16, 17]`: TIMG0's level sources. The kernel
owns TIMG0, whose counter is the clock (1e), so no device row may claim them.

### 1e. The timer: CCOMPARE0 for deadlines, TIMG0 for the clock

**The clock is TIMG0 timer 0's counter,** running with no alarm. It is at
base 0x3FF5_F000 [read IDF/.../timer_group_reg.h:16-118].
- **The config word** is written whole: `EN | INCREASE | DIVIDER`,
  `AUTORELOAD` 0, `LEVEL_INT_EN` 0, `ALARM_EN` 0. `T0CONFIG` resets with
  `AUTORELOAD` set [read timer_group_reg.h:28-33], which would reload the
  counter if an alarm ever fired, so the HAL clears it rather than relying
  on no alarm being enabled.
- **The read:** write `T0UPDATE` (+0x0C, bit 31), spin until bit 31 reads 0,
  then read `T0LO`/`T0HI` (+0x04, +0x08). The register is in another clock
  domain, and IDF waits for the latch [read
  IDF/components/hal/esp32/include/hal/timer_ll.h:189-196;
  timer_group_struct.h:89-97]. The emulator reads `T0UPDATE` as 0
  [read EQ/hw/timer/esp32_timg.c:63-150, no case for it], so the wait passes
  at once there. That the bit clears on the part is UNVERIFIED (stage E2);
  IDF's own wait is the evidence it does.
- **The rate is 20 MHz,** 50 ns a count: divider 2 at `rom` (40 MHz APB) and
  4 at a PLL key (80 MHz APB) [read EQ/hw/xtensa/esp32.c:224-246; ran P1].
  `timer_now_ns` is a multiply, like the S3's `NS_PER_UNIT` [read
  lib.saw:1125-1126]. 64 bits at 20 MHz do not wrap.

**The comparator is CCOMPARE0, CPU interrupt 6, on each core.** It is the
tick, every Timer object's deadline and every parked thread's, the earliest
of them, as the S3's TARGET0 is [read lib.saw:1096-1107]. Why not TIMG0's
alarm: on this emulator it never fires (T3), so the smoke could not run on
it. CCOMPARE0 fires there [ran T3, `interrupt_sr=0x40`], and it is IDF's
default tick on the part [read IDF/components/freertos/Kconfig:484-495;
FreeRTOS-Kernel/portable/xtensa/portasm.S:382-408].

How a deadline is armed, `timer_set_deadline_ns(at)`:
1. The deadline is kept in software as a TIMG0 count, `DEADLINE`, rounded up
   as the S3 rounds (`ns_to_units`, lib.saw:1227-1235).
2. The lead is `DEADLINE - now()` in counts, times `CYCLES_PER_UNIT`, the
   clock key's ratio of the CPU clock to TIMG0's rate (2 at `rom`; 4, 8 and
   12 at `pll80`, `pll160` and `pll240`). It is at least `MIN_LEAD` cycles
   and at most `MAX_LEAD`, 2^30 cycles (26.8 s at 40 MHz, 4.5 s at
   240 MHz), well inside CCOUNT's 32-bit wrap.
3. `CCOMPARE0 = CCOUNT + lead`, then CCOUNT is read again. If
   `CCOMPARE0 - CCOUNT`, as a signed 32-bit number, is 0 or less, the write
   landed behind the counter: CCOMPARE matches on equality, so that alarm
   would come a full wrap later. The lead doubles and the write repeats. This
   is IDF's own loop for its ESP32 timer [read
   IDF/components/esp_timer/src/esp_timer_impl_lac.c:147-175: the alarm is
   `MAX(timestamp, now + offset)`, re-checked after it is armed, and moved
   on if the counter has passed it].
4. Writing CCOMPARE0 clears CPU interrupt 6's pending bit [read
   EQ/target/xtensa/op_helper.c:60-73, which also schedules a write behind
   CCOUNT a full wrap ahead].

What counts as expiry, `timer_due()`: `TIMER_PROGRAMMED && now() >=
DEADLINE`, against TIMG0's counter, never the interrupt. So an early fire
(the lead capped at `MAX_LEAD`, or the cycle ratio off by its rounding)
delivers nothing; the HAL re-arms toward the same `DEADLINE`. A late fire is
bounded by the ratio's error.

**Every take of interrupt 6 re-arms CCOMPARE0,** due or not, because the
pending bit falls only on a CCOMPARE0 write. A taken interrupt that the
kernel does not deliver would otherwise trap again at once. This is the
seam's `timer_set_deadline_ns`, called with the current deadline.

`wait_for_irq` keeps the S3's guard [read lib.saw:1975-1999]: it returns
without `waiti` while `timer_due()` reads true. Here the guard is part of
what keeps a past deadline from being slept on, with step 3's loop; the S3's
comment that it only saves a round trip does not carry over.

That CCOUNT runs during `waiti` on the part is UNVERIFIED; IDF's tick on
CCOMPARE0 waking its `waiti` idle is the evidence (stage E2 settles it).

TIMG1 stays free for drivers, as on the S3 [read
hal/xtensa-esp32s3/board.toml:75-83].

### 1f. The console: UART0

UART0's registers are at 0x3FF4_0000 [read IDF/.../reg_base.h:13].
- **TX FIFO writes go through the AHB alias 0x6000_0000,** as IDF does for a
  silicon reason [read IDF/components/hal/esp32/include/hal/uart_ll.h:
  339-342; uart_reg.h:13-14].
- **Status is read at 0x3FF4_001C,** where `TXFIFO_CNT` is bits 23:16, 8
  bits wide [read uart_reg.h:546-578]. The S3's field is 10 bits wide
  [read lib.saw:440-442].
- The FIFO holds 128 bytes, as on the S3.

The emulator maps every peripheral at both addresses
[read EQ/hw/xtensa/esp32.c:248-257], so it cannot show the FIFO quirk.
Stage E9, a 4 KiB burst counted at the host, settles it.

The ROM leaves 115200 at the 40 MHz APB, so the console key is `rom` only
for now.

### 1g. FP and windowed state

These are the S3's (1a). The FP area, the lazy CPENABLE grant and the
`fp_owner` area are core facts.

The S3's own cases for them run once on this board as well, because the
core is a different design (LX6): `frame_hold`, the windowed spill and fill
faults, and `fp_owner`.

### 1h. Sharing: split the arch half out, as riscv32 did

**The recommendation is a split: `hal/xtensa-common/`, the module `xtcore`,
in the shape of `hal/riscv32-common/`** [read hal/riscv32-common/README.md].

Its contents:
- **`kernel/trap.S`:** today's boot.S from the vector table down
  [read boot.S:364-1131]. That is the window vectors, `trap_entry`,
  `sos_resume_frame`, the Alloca paths, the FP save, load, enable and owner,
  `sos_windowed_call`, `sos_idle_wait`, and the entry-stack selection by
  `PRID`.
- **`kernel/start.inc`:** two assembler macros, `xt_start_windows` (PS,
  WINDOWSTART, WINDOWBASE, CPENABLE: boot.S:244-266) and `xt_start_enter`
  (the `.bss` zero loop, `isync`, VECBASE, EXCSAVE1, the kernel stack and
  `callx0 kmain`: boot.S:338-360). Each board's `boot.S` includes it by a
  path relative to itself, which the preprocessor resolves whatever the
  build's include path. The literals the macros name stay in each board's
  `.literal` list, and every one names a global symbol (P2's hazard).
- **`kernel/lib.saw`:** the trap frame and `FRAME_BYTES`, `frame_init`,
  `resume_frame`, `fp_*`, the cause and syscall decoding, the Flat
  protection seam, the flat `map_*` and `phys_to_virt`, and `arch_tag`.
  It also takes the flash-window seams (`in_flash_window`, `same_bytes`,
  `segment_bus_ok_with`) as functions of the board's window constants, and
  the matrix routing (`intc_init`, `irq_*`), as functions over the board's
  base and source count with state sized to the larger board's (99).
- **`kernel/sink.c`:** the special-register leaves (INTENABLE, INTERRUPT,
  INTCLEAR, CCOUNT, and CCOMPARE0's write), the `simcall` exit and the
  linker-symbol accessors.
- **`user/syscall.c` and `user/user.ld`.**

The timer stays each board's: SYSTIMER on the S3, CCOMPARE0 and TIMG0 here,
with `timer_due` and `wait_for_irq` beside it.

The script becomes board-free: `FLASH_IBUS` and `FLASH_DBUS` come from the
builder's process script (`SOS_FLASH_IBUS`, `SOS_FLASH_DBUS`) instead of
being written in it [read hal/xtensa-esp32s3/user/user.ld:69-70;
tools/sosimage/src/layout.saw:250-269].

Each board keeps the rest:
- its `kernel/boot.S`: the reset path and its own `_start`, built from the
  two macros around its own middle (the S3's watchdogs and copies; the
  ESP32's stub);
- its `lib.saw` (the map, UART, timer, entropy, clock, memory init), which
  re-exports `xtcore` as `hal`;
- its linker script, `board.toml`, keys and `ABI.md`.

The S3's `prof-*` key moves to `xtensa-common/keys` as `xtprof`; nothing in
it is the S3's [read hal/xtensa-esp32s3/keys/prof-stamps/lib.saw].

Why not the alternatives:
- **A facade, as the R8 is,** fits a board that differs from its base in a
  few names [read hal/xtensa-esp32s3-r8/kernel/lib.saw:1-20]. Here nearly
  every S3 name below the trap frame is an S3 address.
- **A copy** would duplicate about 800 lines of the hardest assembly in the
  tree, and the two copies would drift.

**The split is proved byte-identical on the S3,** the way SO-190 p1 is: the
board image's SHA-256 at `none`, `core` and `all`, and one stock-root case.
`hal/xtensa-esp32s3/` keeps its name.

### 1i. The memory map

**IRAM is SRAM0's upper 128 KiB, 0x4008_0000 to 0x4009_FFFF.**
- It has no DRAM twin.
- Its lower 64 KiB is the two CPUs' cache memory, 0x4007_0000 for the PRO
  CPU and 0x4007_8000 for the APP CPU, and stays untouched
  [read IDF/components/soc/esp32/include/soc/soc.h:180-185].
- SRAM1's instruction alias, 0x400A_0000 up, is reversed and is DRAM
  0x3FFE_0000 up [soc.h:198-203], so IRAM ends at 0x400A_0000.
- The emulator models IRAM as 256 KiB with no alias
  [read EQ/hw/xtensa/esp32.c:68], so the link's limit is what holds the line
  there.
- IRAM takes word accesses only on the part. The emulator served P1 a byte
  load from IRAM. That the part faults it is UNVERIFIED (stage E4).

**DRAM is 0x3FFA_E000 to 0x3FFF_FFFF, 328 KiB** [read soc.h:174-175].

| range | use |
|---|---|
| 0x3FFA_E000 - 0x3FFA_FFFF | the ROM's data (`.data_*` and `.bss_*` sections from 0x3FFA_E000 to 0x3FFA_FF10 [ROM section headers]); left alone, since the ROM's loader is running while the kernel's `.data` lands |
| 0x3FFB_0000 - 0x3FFC_9FFF | the kernel's range, **104 KiB**: `.data` (ROM-loaded), `.bss` (the slab areas first), the arena, the kernel stack and the entry stacks |
| 0x3FFC_A000 - 0x3FFF_FFFF | the processes' range, **216 KiB** |

**The kernel range is sized from the S3's measured kernels,** not copied
from its 144 KiB. On the S3 the hot growth also comes out of that range; here
it does not, since IRAM has no DRAM twin (2a). The lead measured the S3's
ELFs in `scratchpad/base/`; the numbers below are re-read from them
[ran `llvm-nm -S` and `llvm-readelf -S` on `r8-psram-none.elf` and
`ipc-core.elf`]:

| part | bytes | from |
|---|---|---|
| `.data` and `.bss` statics at the compiled floors | 51,984 | a shipping kernel (`r8-psram-none`): `.data` 0x7500 + `.bss` 0xDA10, less the three spans below; the sized statics sum to 51,936 |
| the arena | 16,384 | `ARENA_SIZE` [read esp32s3.ld:113] |
| the kernel stack | **8,192** (S3: 16,384) | below |
| the entry stacks | 1,024 a core | `ENTRY_STACK_SIZE` [read esp32s3.ld:116-123] |
| the `stamps` profile | 13,178 | `kcore.prof.AT` 10,240, `WHICH` 2,560 and four small arrays, present in `ipc-core` and not in `r8-psram-none` |
| `[limits.default]`'s slab areas | about 3,700 | below |

The largest statics are fixed by the compiled floors, not by
`[limits.default]`: `kcore.stats.STATS_STORAGE` 16,384,
`kcore.objects.EXCHANGES` 13,880, `pslot.PROCESS_RECORDS` 6,008,
`pslot.PROCESSES` 4,700 and `threads.THREAD_FRAMES` 4,608.

**What scales with `[limits.default]`** is the slab areas
(`.bss.sos_slab<kind>`), which the builder links at the start of `.bss`
[read esp32s3.ld:251-260]. `ipc-core`, built at the S3's default of eight
processes and eight Waiters, carries five areas (its `_sos_slab*_start`
symbols): Waiters +4, 80 bytes; Attachments +20, 480; Mappings +24, 480;
Processes +5, 7,744 (1,549 a body); ProcessRecords +20, 9,920 (496 a
record, four a body); 18,704 in all [read the runner's `board_areas`,
tools/sos_runner.py:1795-1799]. So **each process above the floor of 3 costs
about 3.6 KiB** of kernel range: a body, four records, four Mappings.

The ESP32's `[limits.default]` is **processes 4, Waiters 4**: one body over
the floor and Waiters at theirs, about 3,700 bytes (U4 plans it exactly
with `sosimage defaults`).

**The kernel stack is 8 KiB.** The S3's peaks against 16 KiB, on QEMU, are
1,616 to 2,368 bytes, the deepest `pipe_pingpong` [read
.sawtracker/issues/SO-165.md:432-433; SO-170.md:69-76, which also gives
arm64's 3,312 as the deepest of any profile]. 8 KiB is 3.4 times the Xtensa
peak. The ESP32 runs the same kernel on the same call0 ABI, so its peak
should match; the smoke's `stack_peak_*` cases print it, and the overflow
stop holds the size (UNVERIFIED until U4's run; SO-170's `check_peak` turns
an overflow into a kernel-bug stop). The SMP design's entry stacks, 1 KiB a
core, are separate from it [read .leadwork/smp/design-r9.md §2.6].

**The totals:**

| build | bytes | KiB |
|---|---|---|
| shipping, `[limits.default]`, one core | 81,277 | 79.4 |
| with `stamps` | 94,455 | 92.2 |
| with `stamps` and a second entry stack (SMP) | 95,479 | 93.2 |
| **the range** | **106,496** | **104** |

The margin is 10.8 KiB at the largest build, about a tenth of the range, for
the ESP32 HAL's statics (its matrix table is 69 entries against 99, and it
has no PSRAM or flash-switch records, so likely smaller) and kernel growth.
A hand-written image that raises its limits past what fits is refused by the
builder's slab-region check, as on the S3.

**The processes' range, 216 KiB** (r1: 176):

| region | base | length |
|---|---|---|
| root | 0x3FFC_A000 | 96 KiB (0x1_8000), the S3's root region [read tools/sos_runner.py:1769] |
| child 0 | 0x3FFE_2000 | 64 KiB (0x1_0000) |
| the pool | 0x3FFF_2000 | 56 KiB (0xE000), to `RAM_TOP` 0x4000_0000 |

U4 measures the smoke's children against 64 KiB; one that needs more takes it
from the pool.

**The ROM's own RAM lies inside the processes' range,** as it does on the
S3 [read esp32s3.ld:86-91] [ROM section headers]:
- the PRO ROM's data and bss at 0x3FFE_0000 - 0x3FFE_1320, then its stack
  to 0x3FFE_3F20;
- the APP ROM's at 0x3FFE_3F20 - 0x3FFE_5230, then its stack to
  0x3FFE_7E30.

The stub runs on the PRO ROM's stack and leaves it at `_start`. Core 1 runs
on the APP ROM's stack only until its boot address (P2 recorded a1 there),
so `start_cores` precedes the loader, as the SMP design orders it (5). The
S3's rule that no ROM call follows the loader (`sos_windowed_call_close`,
the `rom_call_refused` case [read boot.S:1101-1113]) keeps the ROM out of it
after that.

**RTC FAST (8 KiB) and RTC SLOW (8 KiB)** stay unused for now. **The cache's
own 64 KiB** is SRAM0's lower quarter, above; it is never linked into.

### 1j. Protection: Flat, as on the S3

The core has one ring and no MMU (1a). As on the S3, PS.UM chooses the
vector, and user code can write every special register [read
hal/xtensa-esp32s3/README.md:98-109].

The ESP32 also has a DPORT PID controller and an SRAM MPU. They could
conceivably give memory protection by PID. But they are DPORT registers,
and a process can store to DPORT, so they protect nothing unless the MPU
also guards DPORT. That is UNVERIFIED, and it is not designed here.

The tier is `flat`, and the flat cases' exclusions are the S3's.

### 1k. Entropy

The RNG register is 0x3FF7_5144, with its AHB alias at 0x6003_5144
[read IDF/components/soc/esp32/include/soc/wdev_reg.h:20;
EQ/include/hw/misc/esp32_rng.h:15].

Its non-radio feed is the SAR ADC through I2S0, and IDF's comment says "I2S
requires the PLL to be running" [read IDF/components/bootloader_support/src/
bootloader_random_esp32.c:31-35].

At the `rom` clock there is no feed, so the first port's `entropy_init`
answers `false`, as the C3's does [read
hal/riscv32-esp32c3/kernel/lib.saw:816-836]: the boot is unseeded and
`random_api` waits for added entropy. The I2S window comes with the PLL
keys (U8).

The emulator answers host randomness and leaves the analog and I2S blocks
unimplemented [read EQ/hw/xtensa/esp32.c:519,527], so it shows the plumbing
and nothing more. This is the S3's §20 situation [read ABI.md:6384-6447].

---

## 2. The build

### 2a. `board.toml` (`hal/xtensa-esp32/`)

```toml
format = 1

[board]
name = "esp32"
triple = "xtensa-esp-unknown-elf"
cpu = "esp32"                   # new key: sawc --target-cpu, held to cflags
tier = "flat"
hal = "hal/xtensa-esp32"
placement = "in-place"
modules = ["xtcore=../xtensa-common/kernel",
           "e32clock=keys/clock-*", "xtprof=../xtensa-common/keys/prof-*",
           "e32console=keys/console-*"]
cflags = ["-mcpu=esp32", "-Xclang", "-target-feature", "-Xclang", "-windowed",
          "-Xclang", "-target-feature", "-Xclang", "-fp",
          "-Xclang", "-target-feature", "-Xclang", "-dfpaccel",
          "-fintegrated-as", "-ffreestanding", "-fno-builtin",
          "-ffunction-sections", "-fdata-sections"]

[emulator]
program = "qemu-system-xtensa"
args = ["-machine", "esp32", "-nographic", "-semihosting"]

[ram.kernel]
use = "kernel"
speed = "fast"
base = 0x3FFB_0000
len = 0x1_A000                  # 104 KiB (1i)

[ram.sram]
use = "process"
speed = "fast"
base = 0x3FFC_A000
len = 0x3_6000                  # 216 KiB
atomics = true                  # s32c1i on SRAM, ATOMCTL 0x15 (P1, P2)

[ram.default]
process = "sram"
pool = "sram"

[flash]
chip = "esp32"
base = 0x0
len = 0x40_0000
boot = { format = "esptool", at = 0x1000, chip-id = 0 }   # new
ibus = { base = 0x400D_0000, len = 0x33_0000 }   # 51 pages, flash 0 up (P2)
dbus = { base = 0x3F40_0000, len = 0x40_0000 }   # 64 pages, flash 0 up (P2)
root-slot = { base = 0x10_0000, len = 0x8_0000 }
slots = { base = 0x18_0000, len = 0x8_0000, count = 4 }

[devices.UART0]
type = "esp32-uart"
base = 0x3FF4_0000
len = 0x1000
line = 34
kernel = true

[lines]
reserved = [14, 15, 16, 17]     # TIMG0's sources: the kernel's clock block

[limits.default]                # planned by `sosimage defaults` (U4)
processes = 4
waiters = 4

[hot]                           # SO-190's table
list = "kernel/hot.txt"
default = "all"

[hot.regions.iram]
groups = ["core", "waiters", "delivery", "pipes"]
base = 0x4008_0000
len = 0x4000                    # the vectors, the trap path and the stub
limit = 0x400A_0000
grain = 0x400                   # no `gives`: no DRAM twin

[keys.clock]
module = "e32clock"
values = ["rom"]                # pll80, pll160, pll240 with U7

[keys.console]
module = "e32console"
values = ["rom"]

[keys.prof]
module = "xtprof"
values = ["off", "stamps"]

[keys.flash]                    # a builder key, as `hot` is: no module
values = ["dio40"]              # the header's mode and speed bytes
```

**What is new in the format** (`tools/sosimage/src/board.saw`, `boardcheck`):
- **`[board] cpu`:** held to `sawc tools --target-cpu`'s `cpu` line
  [ran `sawc tools ... --target-cpu esp32`, which prints `cpu esp32`] and to
  the `-mcpu=` in `cflags`.
- **`[flash] boot`:** the S3 states
  `boot = { format = "direct", magic-at = 0x400 }`, which moves the magic
  out of the runner [read tools/sos_runner.py:23594-23595;
  tools/sosimage/src/profile.saw:41-43]. With `esptool`, `at` is where the
  image is written and `chip-id` is the header's.
- **Two window lengths:** `ibus` and `dbus` each keep their own `len`, and
  the profile's single `window_bytes` [read profile.saw:73-80] becomes the
  two lengths. Each window's `base` is the address of flash 0, on both
  boards.

**The flash key** sets the esptool header's mode byte (DIO = 2) and its
size and speed byte (0x20: 4 MiB, 40 MHz). The ROM reads both and sets SPI0
from them, printing `mode:DIO, clock div:2` [ran P1]. No kernel code
switches modes, which is unlike the S3's `s3flash` [read ABI.md:5710-5876].
QIO needs the part's QE bit, which is the owner's word.

**Two UNVERIFIED claims about the flash.**
- "clock div:2" at the crystal's 40 MHz APB is likely 20 MHz SPI, not 40.
  That would make the ruled 40 MHz a PLL key's speed. Stage E6 reads SPI0's
  clock register and times a miss.
- That this part (manufacturer 0x5E) runs at 80 MHz is also unverified.

### 2b. The link script (`hal/xtensa-esp32/kernel/esp32.ld`)

The S3's `esp32s3.ld` with the boot changes [read esp32s3.ld:131-242]:
- **No `.magic` or `.entry`.** `ENTRY(_entry)` is in IRAM, and the header's
  entry is `e_entry`.
- **`.iram > IRAM`** with no `AT> FLASH`, between `_iram_start` and
  `_iram_end`. It INCLUDEs `hot_iram.ld` and `hot_iram_sections.ld`, the two
  pieces SO-190 §5 names; the region gives nothing.
- **`.data > DRAM`** with no `AT`.
- **`.text` at `FLASH_IBUS + KTEXT_FLASH`,** with `FLASH_IBUS = 0x400D_0000`
  (flash 0) and `KTEXT_FLASH = 0x4_0000`, so the kernel's text starts at
  0x4011_0000, P2's function's address. This is 64 KiB-aligned (the
  gather's fixed point, SO-190 §6), and it leaves 252 KiB for the esptool
  image. The S3's `core` image puts 21.9 KiB in IRAM and 29 KiB in `.data`
  [ran `llvm-readelf`].
- **The slots, `.drom` and the region table** as on the S3, at offsets
  0x10_0000, 0x18_0000 and 0x20_0000. The windows are 0x400D_0000 (IBUS)
  and 0x3F40_0000 (DBUS), each flash offset 0 up, which P2 shows.
- **`KERNEL_STACK_SIZE = 8K`, `ARENA_SIZE` 16K, `ENTRY_STACKS = 1`** (1i).
- **The ASSERTs** gain one: the IRAM and DRAM segments stay inside the
  `[hot]` region and the kernel range.

### 2c. `--target-cpu esp32` and `-mcpu=esp32`

**The kernel.** The profile gains `target_cpu`, which `sosimage kernel`
passes as `--target-cpu esp32`, and its `features` are `-dfpaccel` (sawc's
`--target-features` [read tools/sosimage/src/build.saw:71;
profile.saw:30]). The `cflags` carry `-mcpu=esp32` and `-dfpaccel` (2a).
`sosimage board` holds the CPU and the two features together.

**Processes.** A process package names one `[sos.xtensa-esp-unknown-elf]`
table for the triple, with its linker script, native units and any
`target-cpu` [read tests/child-bye/Saw.toml:28-30;
SL/blade/src/sosimg.saw:163-173]. Blade takes the CPU from the manifest
alone [read SL/blade/src/builder.saw:967-1015,1134-1136].

So one package cannot be built for both Xtensa boards with different CPUs.
`sosimage package` already overrides the linker script from the command
line [read tools/sosimage/src/package.saw:279-289].

- **Ruled by the owner:** the lead files with sawlang for Blade's `build` to
  take `--target-cpu` (and `--target-features`), overriding the manifest's
  and checked the same way; `sosimage package` then passes the board's `cpu`
  and `-dfpaccel`.
- **Until it lands,** ESP32 processes build for the triple's default CPU,
  `esp32s3`. The two feature sets differ only in `+esp32s3` (the PIE SIMD
  extension, reached through intrinsics) and `+dfpaccel`, which `esp32s3`
  lacks: the assembler refuses `rur.f64r_lo` there [ran `r2/t.s`].

**The opcode check** (U3) holds the kernel and every ESP32 process image to
the ESP32's ISA by disassembly:
- no PIE opcode (`ee.*`);
- no `rur` or `wur` naming `f64r_lo`, `f64r_hi` or `f64s`.

The S3's runner already holds its kernel to an opcode rule, with a scan that
follows only reachable instructions [read tools/sos_runner.py:20735-20765];
the ESP32 check extends it. That the compiler emits no S3-only instruction
for plain code is UNVERIFIED until the check runs over the smoke's images.

### 2d. The flash image

`sosimage flash` and `link` write a 4 MiB image [read
tools/sosimage/src/flash.saw:242-301]. With `boot.format = "esptool"`:
- **A segment whose LMA lies in the IBUS window** is written at
  `LMA - ibus.base`, and one in the DBUS window at `LMA - dbus.base`, as on
  the S3: with the stub's map (1b), that is where the CPU fetches it [ran P2,
  whose `mkimg2.py` writes the same way].
- **Any other segment** must lie in the `[hot]` IRAM region or in the kernel
  `[ram]` range; anything else is refused. Each one becomes an esptool
  segment.
- **The header** follows the sawlang runner's format [read
  SL/tools/freestanding_runner.py:2052-2111]: magic 0xE9, the count, the
  flash key's mode and size-speed, `e_entry`, WP 0xEE, `chip-id` 0, the
  revision range 0..0xFFFF, and no appended hash. The segments, 4-byte
  padded, follow, then padding to 16 bytes ending in the XOR checksum
  seeded 0xEF. It is written at `boot.at`.
- **Its refusals:**
  - more than 16 segments;
  - an entry outside the IRAM segment;
  - an esptool image that reaches `KTEXT_FLASH`;
  - byte 0x1000 not 0xE9 after writing;
  - any byte below 0x1000 written.
- **`check_in_place`** is unchanged [read flash.saw:315-402].
- **The board image** is the flash from 0x1000 to the last byte placed,
  written with `write-flash 0x1000`. `flash`'s three lines name that offset.

---

## 3. Processes in place from flash

The S3's model carries over unchanged.
- A process's code runs in place at its slot's IBUS address and its rodata
  at the slot's DBUS address. Its writable data, arena and stack are in DRAM
  [read hal/xtensa-esp32s3/README.md:166-175; kernel/lib.saw:262-302].
- The loader, `same_bytes`, `segment_bus_ok` and `check_in_place` hold
  unchanged, because the stub maps the flash linearly in both windows: flash
  offset `o` is at 0x400D_0000 + `o` and at 0x3F40_0000 + `o`, one constant
  offset per window, as the ROM's map is on the S3. P2 read one flash word
  through both and got the same bytes.

**The MMU and its 64 KiB pages.**
- The PRO CPU's table is at 0x3FF1_0000, and the APP CPU's at 0x3FF1_2000.
  Entries 0..63 are DROM0 (0x3F40_0000 up), entries 64..127 are IRAM0 and
  IROM0 (0x4000_0000 up), and an entry is a page number, 0x100 meaning
  invalid [ROM 0x4000_95E0 `cache_flash_mmu_set`; read
  IDF/components/soc/esp32/include/soc/ext_mem_defs.h:16-29,45-59; ran P2].
- Below 0x400D_0000, ROM and SRAM shadow the IROM0 window, which leaves 51
  pages of code, 3.19 MiB: entries 77..127, holding flash pages 0..50. The
  layout ends at about 0x21_0000, page 33.
- Both CPUs' tables hold the same map (1b), each read through its own cache.
- Every page is mapped once, at boot, and nothing maps at run time. Because
  the tier is Flat, no per-process map is needed, so the page size constrains
  nothing: slots are 128 KiB and 512 KiB, and the gather's anchor is
  64 KiB-aligned.

**What it costs** (the reasons the `[hot]` default is `all`):
1. **One cache serves instructions and data on each core**
   [read IDF/components/soc/esp32/include/soc/soc_caps.h:154-155]. A
   process's rodata reads, and the kernel's reads of images and of its own
   `.drom`, evict code lines. The S3 has 32 KiB for each.
2. **A slower line fill.** DIO moves 2 bits a clock against QIO's 4, at
   40 MHz (or 20, 2a) against 80. That is 4 to 8 times the S3's QIO-80 bus
   time per line. The line length is UNVERIFIED (32 bytes likely).
3. **The cache's geometry is UNVERIFIED.**
   - A search did not settle it, and neither did SO-190's.
   - The emulator models no cache timing, only a page copy made at enable or
     flush [read EQ/hw/misc/esp32_dport.c:238-302], so only stage E5 can
     measure it.
   - If the cache is two-way, Part A's set conflicts are far likelier than
     on the S3's eight ways. SO-190's `[cache.icache]` table gets `shared =
     true`, and `ways` and `line` from E5.
4. **IRAM is free.** Unlike the S3, hot IRAM costs no DRAM, and about 80 KiB
   of IRAM remains after `all`.
   - Copying a process's hot code into IRAM ("copied" placement for code) is
     a later design: spec §5.6 allows it.
   - It needs IRAM writes by the loader, which must be word stores.
5. **A flash writer, later,** must disable both cores' caches. This is
   nothing new against the S3.

The emulator's windows serve byte reads anywhere and refuse writes
(`rom_device`, [read EQ/hw/misc/esp32_dport.c:336-341,355-359]). So the
part's refusal of a byte load in IROM is UNVERIFIED, as it is on the S3
(stage E4).

---

## 4. The test path

### 4a. The emulator boots it

The emulator models the ESP32 parts the port needs:
- the real ROM's esptool loader (`esp32-v3-rom.bin` and the APP CPU's
  `-rom-app.bin` [read EQ/hw/xtensa/esp32.c:878-905]);
- the cache and MMU for DROM0 and IRAM0, 4 MiB each, per CPU [read
  EQ/include/hw/misc/esp32_dport.h:46-51; ran P2, both CPUs];
- TIMG's counters and MWDT;
- CCOMPARE, per core [ran T3];
- UART0-2;
- the matrix's two maps;
- the four cross-CPU interrupts [esp32.c:376-382];
- two CPUs by default [esp32.c:930-931], core 1 started through DPORT and
  the APP ROM [ran P2];
- the RTC software stall (magic 0x86 [esp32_rtc_cntl.c:156]) and
  `SW_APPCPU_RST`;
- the RNG;
- semihosting.

P1 and P2 booted, mapped, executed from IROM on both cores and exited 0.

It does not model:
- TIMG alarms, which never fired in T3;
- the cache's timing or geometry;
- IRAM's word-only rule;
- the SRAM1 alias;
- the flash's mode and speed;
- the RTC watchdog's flash-boot enable;
- DPORT's two-core read errata [read IDF/components/soc/esp32/include/soc/
  dport_access.h:19-44];
- the UART FIFO's DPORT quirk;
- the analog, I2S and IO MUX blocks, which are unimplemented [esp32.c:
  519-533].

### 4b. The smoke: `make sos-smoke-esp32`

The S3's `_esp32s3_smoke` becomes the Xtensa smoke over a board entry
(`ESP32S3_ARCH`, the R8, and `ESP32_ARCH`). The boot path differs by the
flash image only [read tools/sos_runner.py:24027-24180,23823-23860].
`_s3_boots` becomes per board [:1474-1480], and the cases follow CLAUDE.md's
smoke rules. `make sos-smoke-esp32` is `python3 tools/sos_runner.py --board
esp32`, as the S3's target is [read Makefile:43-45]; the narrowed form adds
`--case`.

**`E32_SMOKE`, short, as the owner ruled:** one gate case through each
hardware-specific path, and nothing the S3's list already covers on the same
code unless the ESP32's address or mechanism differs.

| path | cases |
|---|---|
| boot, trap entry, the syscall gate | `root_server_boot`, `trap_fault`, `umode_syscall` |
| the timer (CCOMPARE0 and TIMG0, new on this board) | `timer_tick`, `timer_masked_in_kernel`, `preempt_tick`, `thread_preempt`, `timer_oneshot` |
| interrupts and the console | `external_irq`, `interrupt_give`, `console_held` |
| a syscall on each object kind | `thread_basics`, `pipe_pingpong`, `process_lifecycle`, `map_into_child`, `iomemory_carve` |
| IPC | `pipe_taken` |
| faults | `death_fault`, `grow_faults`, `thread_entry_not_exec` |
| create and kill | `kill_churn` |
| the stack peak (8 KiB here) | `stack_peak_pipe_pingpong`, `stack_peak_kill_churn` |
| images, limits, the runtime | `image_held`, `board_limits`, `stock_root`, `random_api` |

**The board's own cases, which always boot:**
- the S3's harness cases that are not about the S3's clock, PSRAM or flash
  switch, on this board's payloads: `boot`, `excsave_fault`,
  `kernel_irq_fault`, `kernel_irq_stray_waiti`, `idle_wake`,
  `irq_takeback`, `rom_call`, `rom_call_refused`, `rom_spill_fault`,
  `stack_scan`, `fp_owner`;
- the loader's in-place refusals: `code_in_dram`, `code_not_in_place`,
  `writable_in_flash`, `grant_past_image`, `rodata_in_ibus`, `code_in_dbus`,
  `slot_mismatch`, `too_many_processes`, `flash_region`,
  `image_rows_held_flash`;
- the core's state cases: `frame_hold`, `windowed_spill_fault4`,
  `windowed_fill_fault4`;
- new with this board:
  - `esptool_refused`: the builder's refusals in 2d, as build errors;
  - `iram_full`: `hot = all` lands in IRAM and the check holds it;
  - `mmu_map`: the boot's map, read back from **both** tables: entry e holds
    page e for e < 64, entry 77 + k holds page k for k < 51, and every other
    entry below 128 holds 0x100;
  - `timer_far`: a harness kernel built with a small `MAX_LEAD` arms a
    deadline several leads ahead. It asserts that the kernel took an early
    interrupt 6 without delivering it (a count the HAL keeps) and that the
    delivery, when it comes, finds the clock at or past the deadline. Both
    hold by construction, whatever the host's speed;
  - `timer_behind`: a deadline already past at the arm is delivered, which
    holds only through 1e's step 3 or the idle guard.

Every other case is built and linked, not booted.

**Gating** (ruled): `make sos-smoke-esp32` joins `.sawtracker/tests.json`
after U4, beside `sos-smoke-esp32s3`.

**The product phase** follows with U9: the template's `esp32` image,
`test` and `flash`, as the S3 smoke ends.

### 4c. Board stages

The board is on the lead's Mac, so **the lead runs every stage** and posts
the transcripts. Each stage after E0 writes the board image at 0x1000, which
replaces the AT firmware; the owner has a 4 MB backup, and restoring it is
`write-flash 0x0` of that file. The owner ruled that the lead may write at
0x1000 for E1-E9, on the S3's terms: no erase, no eFuse.

| stage | image | settles |
|---|---|---|
| E0 | none, read-only: `read-mem` of the eFuse words (flash encryption count, secure boot, JTAG and download disables) and `read-flash 0x1000 0x20` | that the ROM will boot a plain image; the shipped header's mode and speed bytes |
| E1 | `boot` | the ROM loads 0x4008_0000; the stub's map on both tables (`mmu_map`); the watchdogs stay quiet 120 s; the RTC watchdog was live (the stub prints the word it found); the banner at 115200 |
| E2 | `timer_tick`, `timer_far`, `umode_syscall`, `external_irq` | CCOMPARE0's tick through `waiti`; TIMG0's `T0UPDATE` clears; CCOUNT runs at twice TIMG0's rate at `rom`; the user vector; UART0's line (source 34) through the matrix |
| E3 | `root_server_boot`, `image_held` | processes in place from slots; rodata and images through DROM |
| E4 | `bus_probe` (ESP32 version) | IRAM byte loads fault (cause 3); IROM byte loads fault; DROM refuses stores |
| E5 | `cache_probe` (new) | the cache's ways and line length, by strided DROM loads timed with CCOUNT |
| E6 | `flash_clock` (new) | SPI0's clock register at `rom`, and one line miss timed, so the flash's real speed |
| E7 | `ipc_profile` at `hot` none, core, all | what IRAM buys here, as SO-189's runs did on the S3 |
| E8 | `random_api` (U8) | the I2S/SAR feed under the PLL |
| E9 | `console_burst` (new) | the AHB FIFO alias loses no byte |

T3's image may also run at E2, for information: whether TIMG alarms fire on
the part. The design does not depend on the answer.

---

## 5. The second core

The SMP design applies whole: one lock, one full kernel stack and an entry
stack per core (found by `PRID`), per-core lists, ticks and idle, the IPI,
and the NMI stop [read .leadwork/smp/design-r9.md §0-§6]. The ESP32 takes
the S3's place in its U3, with these differences from it:

| | S3 (U3) | ESP32 |
|---|---|---|
| start | the ROM's `main` polls 0x600C_0004 [r9 §7] | DPORT: `APPCPU_CTRL_B` clock gate set, `CTRL_C` run-stall cleared, `CTRL_A` reset pulsed, and the boot address set by `ets_set_appcpu_boot_addr` [ROM 0x4000_689C, one store] [read IDF/components/esp_system/port/cpu_start.c:293-322]; core 1 enters it by a `callx` from the APP ROM [ran P2] |
| state at boot | core 1 runs ROM code | core 1 is held in reset, gated [ran P1]; after the start, PS `0x00060020`, a1 in the APP ROM's stack, PRID `0xABAB`, ATOMCTL `0x15` on the emulator [ran P2] |
| cache | one cache shared by both cores, a bus each | **a cache and an MMU table per core** [soc_caps.h:155]. The stub maps the APP table, opens `APP_CACHE_CTRL1`'s buses and runs `Cache_Flush(1)` and `Cache_Read_Enable(1)` at boot (1b), so `start_cores` makes no ROM call. Core 1 runs from IROM under it, and faults without it [ran P2, `p2.txt`, `p2b.txt`] |
| ROM RAM | — | the APP ROM's data and stack, 0x3FFE_3F20 - 0x3FFE_7E30 [ROM section headers], inside the processes' range, so `start_cores` must precede the loader, as r9 §7 already orders it |
| IPIs | sources 79-82, `0x600C_0030 + 4n` | sources 24-27, DPORT `CPU_INTR_FROM_CPU_n` at 0x3FF0_00DC + 4n [read EQ/include/hw/misc/esp32_dport.h:133-136] |
| core 1's tick | SYSTIMER TARGET1 | **core 1's own CCOMPARE0**, CPU interrupt 6, the same HAL code as core 0's (1e): no matrix route, no TIMG timer 1, and TIMG1 stays free. The unrouted sink stays 6 on both cores, since an internal interrupt takes no matrix input (1d). Each core's CCOUNT is its own; only the lead is relative to it, and expiry is read on the shared clock |
| the clock | SYSTIMER UNIT0, one counter | TIMG0 timer 0, one counter. Its read is a latch and two loads, so two cores reading at once could tear a value; the kernel lock serializes every read, and a reader outside the lock would need a retry |
| hold | RTC stall (a no-op on its emulator) and `SW_APPCPU_RST` | the same registers (`SW_CPU_STALL` C1 and `OPTIONS0` C0, magic 0x86; `SW_APPCPU_RST` bit 4 [read IDF/.../rtc_cntl_reg.h:173-189,1768]), and the emulator models the stall [esp32_rtc_cntl.c:148-162], so the hold is testable here |
| DPORT errata | none | a DPORT read on one core can corrupt an APB read on the other; IDF reads DPORT through an APB pre-read [read dport_access.h:19-44]. DPORT is 0x3FF0_0000 - 0x3FF1_3FFC [read reg_base.h:12; soc.h:32], so the matrix scan and `mmu_map` read it, and TIMG0 and UART0 are APB. The lock serializes the kernel's reads, but a core spinning or in user mode may touch either. U3's ESP32 version needs IDF's pre-read in the DPORT leaf, or a proof that no unlocked path reads DPORT. UNVERIFIED on what triggers it |
| S3 quirks | `SOC_APPCPU_HAS_CLOCK_GATING_BUG` | not this part [read cpu_start.c:638] |

What carries from U3 unchanged:
- the entry by `PRID`;
- core 1's handover (PS `0x0F`, one window, VECBASE, `MISC0`);
- the NMI vector's acknowledgement and spin;
- the stop sequence's shape;
- `CORES = 2`;
- the cases.

The lock's `s32c1i` on SRAM is the same core. ATOMCTL reads `0x15` on both
cores on the emulator [ran P1, P2]; on the part core 1's is UNVERIFIED, so
core 1's entry writes it.

---

## 6. Units

All are Sonnet units. The order follows dependency. SO-190 U1 p1 (the
generic `[hot]`) merges first. Every targeted test is run as the S3 units
run theirs: `python3 tools/sos_runner.py --board esp32s3 --case …` for the
S3, and `--board esp32 --case …` for this board once U3 adds it.

| unit | size | what | targeted tests |
|---|---|---|---|
| U0 | M | **The Xtensa split** (1h): `hal/xtensa-common/` `xtcore` (trap.S, `start.inc`'s two macros, lib.saw's arch half and the matrix routing, sink.c's leaves, `xtprof`); the S3's lib.saw re-exports it and its `_start` uses the macros; the R8 follows. Byte-identical. | builder `blade test`; `--board esp32s3 --case boot,trap_fault,umode_syscall,timer_tick,frame_hold,fp_owner,stock_root`; the R8's `psram_stress`; a SHA-256 table of the ipc_profile board image at `none`, `core` and `all` and of the template product's image |
| U1 | S | **The user side:** `xtensa-common/user/{user.ld,syscall.c}`, windows from the process script (`SOS_FLASH_IBUS`, `SOS_FLASH_DBUS`), and the manifest sweep of every `[sos.xtensa-esp-unknown-elf]` path. Byte-identical. | builder `blade test`; `--board esp32s3 --case image_held,launch_all,root_server_boot`; the same SHA table |
| U2 | M | **The probes in the tree, then the builder.** First `tests/xtensa-esp32/probe/`: P1's `probe.S`, `probe.ld`, `mkimg.py`; P2's `probe2.S`, `probe2.ld`, `mkimg2.py`; T3's `t3.S`; their run script and transcripts, with a README saying what each settled. Then `[board] cpu`, `[flash] boot` (direct and esptool), the two window lengths, the profile's `target_cpu` and `features`, the esptool writer and its refusals (2d), and `flash`'s offset line. The S3 is unchanged. | builder `blade test` (a synthetic ELF through the writer: header bytes, checksum, each refusal; P2's image reproduced byte for byte from its ELF); `--board esp32s3 --case boot` and the SHA table |
| U3 | L | **The ESP32 HAL and smoke, part 1:** `hal/xtensa-esp32/`: boot.S (the stub of 1b, both tables and both caches, its stop line on a failed map; its `_start` from the macros; literals naming global symbols only), esp32.ld (8 KiB stack), lib.saw (map, UART0, matrix constants, flash windows, `entropy_init` false, clock `rom`, and 1e's timer: TIMG0's counter as the clock, CCOMPARE0 with the arm loop, the re-arm on every take, `timer_due`, the idle guard); board.toml; hot.txt additions; ABI.md §1-§6 from P1, P2, T3 and this design; README. Runner `ESP32_ARCH` (`features` `-dfpaccel`), `_xtensa_smoke` over boards, `make sos-smoke-esp32`; the opcode check (2c) | `--board esp32 --case boot,trap_fault,umode_syscall,timer_tick,external_irq,root_server_boot,image_held`; `--board esp32s3 --case boot` (the smoke function is shared) |
| U4 | M | **The ESP32 smoke, part 2:** `E32_SMOKE` (4b), the board's own cases and their payloads in `tests/xtensa-esp32/` (`mmu_map`, `timer_far` and `timer_behind` among them), the region sizes measured against 1i's split, `[limits.default]` planned, the stack peaks read against 8 KiB | `--board esp32 --case` each new case, then each `E32_SMOKE` row once |
| U5 | S | **The board-stage images** (4c): `--board esp32 --emit-flash`, the README's "First run" for this board (E0-E9 commands, `write-flash 0x1000`, restore), and the `bus_probe`, `cache_probe`, `flash_clock` and `console_burst` images | `--board esp32 --case bus_probe,cache_probe,flash_clock,console_burst` under the emulator (each runs to its halt line) |
| U6 | S | **The CPU override** (2c), once the sawlang feature lands: `sosimage package` passes `--target-cpu esp32` and `-dfpaccel`, and the opcode check stays as a guard | builder `blade test`; `--board esp32 --case launch_all,stock_root` |
| U7 | M | **The PLL clock keys:** `pll80`, `pll160`, `pll240` (BBPLL through `rom_i2c_writeReg`, `CPU_PER_CONF`, `SOC_CLK_SEL`, DIG_DBIAS for 240), UART0's `CLKDIV`, TIMG0's divider and `CYCLES_PER_UNIT` per key | `--board esp32 --case boot_pll80,boot_pll160,boot_pll240,timer_tick,timer_far` at each key |
| U8 | S | **Entropy:** the I2S0/SAR window (IDF's `bootloader_random_enable` order) under a PLL key, credit as the S3's §20, and `false` at `rom` | `--board esp32 --case random_api` at `pll80` and at `rom` |
| U9 | S | **The product phase:** the template's `esp32` image (`test`, `flash`'s lines) | `--board esp32 --case product` |

**When it gates:** after U4 (ruled).

**Board stages** (the lead runs them): E0 any time, since it is read-only.
E1-E4 after U5. E5-E7 before SO-190 p2's `[cache]` table states the ESP32.
E8 after U8. The default clock moves to `pll80` after U7 and U8 pass on the
board (ruled).

---

## The owner's rulings and the open question

**Ruled** (r1's questions 1-4, all accepted):
1. The lead may write the board's flash at 0x1000 for E1-E9, on the S3's
   terms (no erase, no eFuse). The lead runs the stages, since the board is
   on the lead's Mac.
2. The default clock moves to `pll80` once U7 and U8 pass on the board.
3. `make sos-smoke-esp32` gates after U4, with a short list (4b).
4. The lead files the Blade CPU override with sawlang (2c).

**Open: the default limits** (r1's question 5, restated with the measured
sizes). The kernel's range is 104 KiB, down from 144, and processes get
216 KiB: root 96, one child 64, the pool 56 (1i). That holds a
`[limits.default]` of **4 processes and 4 Waiters** with a 10.8 KiB margin
at the largest build (`stamps` and two cores). Each further process in the
default costs about 3.6 KiB of kernel range, so 104 KiB holds up to 6 with a
small margin. The S3's 8 would need about 108 KiB with no margin left, the
difference taken from the pool. Are 4 acceptable as the board's default, a
hand-written image raising its own within what fits?

**For the sawlang lead** (findings, not questions): the freestanding esp32
stub's timer runs at 20 MHz, not 40 (P1); this emulator's TIMG alarms do not
fire (T3); and the integrated assembler's literal relocations to local labels
lose their offset (P2's `rel.S`).
