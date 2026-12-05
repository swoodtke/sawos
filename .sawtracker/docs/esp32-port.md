# The plain ESP32 (the owner's DevKit V1): a port, the design

The board is an ESP32-D0WD-V3 rev 3.1: two Xtensa LX6 cores, a 40 MHz
crystal, 4 MiB of flash read in DIO at 40 MHz, and no PSRAM. It boots with no
ESP-IDF bootloader, as the owner ruled: the kernel image is its own boot
stage, written at flash 0x1000 (SO-190 comments 2 and 3).

The design answers the brief's six points in order, then lists the board
stages and the owner's questions.

**Markers.**
- **[read F:L]** is a file and its lines. Paths are from the sawos root at
  main `ff7878d9`, except for these prefixes:
  - `IDF/` is ESP-IDF v5.4.1;
  - `EQ/` is espressif/qemu tag `esp-develop-9.2.2-20250817`, the build
    installed here;
  - `SL/` is the sawlang checkout
    `.toolchains/b5b73b1a4e810919fb163ffce51468d0f4707727`;
  - `ROM` is `esp32_rev300_rom.elf` from esp-rom-elfs 20241011, cited by
    address.

  IDF and EQ are sparse clones in the scratchpad, under
  `/private/tmp/claude-501/-Users-shawn-Projects-sawos/34c0d76b-723c-482d-939f-716d368f6e5c/scratchpad/esp32port/`
  (`idf/`, `eq/`).
- **[ran P1]** is the boot probe in that directory's `probe/`: `probe.S`, its
  link script, `mkimg.py` and `run.sh`, with the transcripts in `run1.txt`
  and `probe0.txt`. It was booted under the emulator through
  `.leadwork/locked.sh`.
- **UNVERIFIED** marks a claim nothing here settled. Each one names the board
  stage or probe that would settle it.

The board on the lead's Mac was not touched.

---

## What the probe settled

P1 is a hand-written esptool image of RAM segments only: IRAM at
0x4008_0400 (and again at 0x4008_0000), and DRAM at 0x3FFB_0000. It is
written at flash 0x1000, beside one flash-resident function at IROM
0x400D_0000 and one data word at DROM 0x3F60_0000. Booted under
`-machine esp32`, the ROM printed this [ran P1, `run1.txt`]:

```
rst:0x1 (POWERON_RESET),boot:0x12 (SPI_FAST_FLASH_BOOT)
mode:DIO, clock div:2
load:0x40080400,len:652
load:0x3ffb0000,len:588
entry 0x40080458
```

The probe then:
- recorded the handover state;
- turned off TIMG0's and the RTC's watchdogs;
- mapped the flash through the PRO CPU's cache with the ROM's own routines,
  in IDF's order;
- called the IROM function, which returned `0x600dc0de`;
- read the DROM word (`0xda7a0001`), and a byte of it;
- read a byte of its own IRAM, which returned `0x36` with no fault;
- timed TIMG0 against CCOUNT;
- exited through `simcall`.

The IDF order is `Cache_Read_Disable(0)`, `Cache_Flush(0)`, every PRO MMU
entry invalid, `cache_flash_mmu_set(0, 0, 0x3F40_0000, 0, 64, 64)`,
`cache_flash_mmu_set(0, 0, 0x400D_0000, 0xD_0000, 64, 51)`, the IRAM0 and
DROM0 bus masks cleared, then `Cache_Read_Enable(0)`
[read IDF/components/bootloader_support/src/bootloader_utility.c:872-946].
Both map calls answered 0.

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
| `PRO_CACHE_CTRL1` | `0x6`: the IRAM0 and DROM0 buses open |
| MMU entries | all 0 (`mmu_init` memsets the table [ROM 0x4000_95A4]) |

**The emulator's clocks.**
- TIMG0 counted 2,620 against CCOUNT's 5,200 at divider 2. So APB equals the
  CPU's 40 MHz there, and TIMG0 runs at 20 MHz.
- `EQ/hw/misc/esp32_rtc_cntl.c:212-214` agrees: the reset clock is the
  crystal, `xtal_apb_freq` 40 MHz and `pll_apb_freq` 80 MHz.
- The sawlang suite's stub sets divider 2 and answers 40 MHz ("APB's 80 MHz
  halved") [read SL/tests/freestanding/hal/esp32/boot.S:35-36]. On this
  emulator, after this ROM, that timer counts at 20 MHz: **a finding for the
  sawlang lead.**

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

The differences are FP extras, bus and debug options, and the local-memory
counts, none of which the kernel touches.

clang's features for `-mcpu=esp32` and `-mcpu=esp32s3` differ by exactly
`+dfpaccel` (ESP32) and `+esp32s3` (the S3's PIE extension) [ran
`clang -###` for both].

So the trap frame, the trap entry, the window handlers, the Alloca path, the
FP save and load, `sos_windowed_call`, the idle `waiti` and the masked-kernel
rule all hold unchanged [read hal/xtensa-esp32s3/kernel/boot.S:364-1113,
lib.saw:655-1060]. So does the S3's CPU-interrupt table for devices,
`[2, 3, 4, 8, 9, 12, 13, 17, 18]` with 1 for the timer [read lib.saw:1702],
because it comes from the core's level table, not from the matrix.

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
3. **The flash map, with the ROM's routines,** as P1 does: the IROM window,
   51 pages, and the DROM window, 64 pages (section 3). This is the ruled
   stub. It needs no `sos_windowed_call`, because it runs in the ROM's own
   windowed frame, on the ROM's stack, with the ROM's vectors. P1 shows this
   works on the emulator.
4. **The S3's `_start` from its first line,** as it stands
   [read boot.S:244-362]:
   - PS = `0x0F`, one window, CPENABLE = 0;
   - **no copy of the vectors or of `.data`,** because the ROM loaded both
     (the S3 copies them out of flash at boot.S:316-337);
   - `.bss` zeroed, VECBASE set, `kmain` called on the kernel stack.

The RAM segments are:
- IRAM from 0x4008_0000: the vectors (1 KiB-aligned), the trap path, the
  stub, `sos_windowed_call` and the hot groups;
- the kernel's `.data` in DRAM.

The ROM loaded IRAM at 0x4008_0000 itself on the emulator [ran P1,
`probe0.txt`]. On the part, IDF's own bootloader is loaded at 0x4008_0400
(`iram_seg` [read IDF/components/bootloader/subproject/main/ld/esp32/
bootloader.ld:26]). That the ROM writes 0x4008_0000..0x4008_03FF on the part
is UNVERIFIED (stage E1). If it does not, the table moves to 0x4008_0400,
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
- Each PLL key must also rewrite UART0's `CLKDIV` (+0x14), because the
  UART's clock is APB, and TIMG0's divider (1e).

### 1c. Trap entry and vectors

These are shared, unchanged (1a, 1h).

The differences are the board's alone:
- the vector table and trap path land in a ROM-loaded segment, not an IRAM
  copy;
- `kernel_fault`'s console leaf is the ESP32's UART0;
- `vec_fatal` and the semihosting stop are the S3's.

### 1d. The interrupt matrix

The matrix is in DPORT: the PRO map is at 0x3FF0_0104 + 4 × source and the
APP map at 0x3FF0_0218. Map registers hold 5 bits, and unrouted reads 6
[read EQ/include/hw/misc/esp32_dport.h:172-177; EQ/hw/xtensa/
esp32_intc.c:21,52-57].

The sources number 69 (0..68)
[read IDF/components/soc/esp32/include/soc/interrupts.h:17-88]:

| source | number |
|---|---|
| TG0 T0 level | 14 |
| TG1 T0 level | 18 |
| GPIO | 22 |
| FROM_CPU 0..3 | 24..27 |
| UART0 | 34 |
| LEDC | 43 |
| CACHE_IA | 68 |

The emulator's matrix has the S3's semantics:
- a route moves a CPU interrupt's level only when its source changes
  [read esp32_intc.c:14-29];
- every source resets to 6 [:68].

So the S3's code runs as it is with four constants changed: the base, the
source count, the timer's source and the console's source
[read lib.saw:1679-1703]. The kernel's tick is TIMG0 T0 on CPU interrupt 1,
and `[lines] reserved = [14]`.

### 1e. The timer: TIMG0 timer 0

The timer is TIMG0 timer 0, at base 0x3FF5_F000 [read
IDF/.../timer_group_reg.h:16-118,530,608].
- **The counter:** 64 bits, read by writing `T0UPDATE` (+0x0C) and then
  reading `T0LO`/`T0HI`, which cannot tear.
- **The alarm:** `T0ALARMLO`/`HI` (+0x10/+0x14), armed by `T0_ALARM_EN`
  (bit 10 of `T0CONFIG`).
- **The interrupt:** `INT_ENA` +0x98, `INT_CLR` +0xA4, and the level line is
  source 14.
- **The clock is APB,** which follows the CPU clock on this part: the crystal
  gives 40 MHz and the PLL gives 80 MHz [read EQ/hw/xtensa/esp32.c:224-246].
  The rate is therefore fixed at **20 MHz,** 50 ns a count: divider 2 at
  `rom` (40 MHz APB) and 4 at a PLL key (80 MHz APB). `timer_now_ns` is then
  a multiply, like the S3's `NS_PER_UNIT` [read lib.saw:1125-1126].
- TIMG1 stays free for drivers, as on the S3 [read
  hal/xtensa-esp32s3/board.toml:75-83].

UNVERIFIED on the part:
- that the alarm re-arms only through `ALARM_EN`;
- that `INT_RAW` holds the level until cleared.

Stage E2 settles both. The emulator clears the alarm on fire and holds the
level until `INT_CLR` [read EQ/hw/timer/esp32_timg.c:340-380].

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
- **`kernel/lib.saw`:** the trap frame and `FRAME_BYTES`, `frame_init`,
  `resume_frame`, `fp_*`, the cause and syscall decoding, the Flat
  protection seam, the flat `map_*` and `phys_to_virt`, and `arch_tag`.
  It also takes the flash-window seams (`in_flash_window`, `same_bytes`,
  `segment_bus_ok_with`) as functions of the board's window constants, and
  the matrix routing (`intc_init`, `irq_*`), as functions over the board's
  base and source count with state sized to the larger board's (99).
- **`kernel/sink.c`:** the special-register leaves (INTENABLE, INTERRUPT,
  INTCLEAR, CCOUNT), the `simcall` exit and the linker-symbol accessors.
- **`user/syscall.c` and `user/user.ld`.**

The script becomes board-free: `FLASH_IBUS` and `FLASH_DBUS` come from the
builder's process script (`SOS_FLASH_IBUS`, `SOS_FLASH_DBUS`) instead of
being written in it [read hal/xtensa-esp32s3/user/user.ld:69-70;
tools/sosimage/src/layout.saw:250-269].

Each board keeps the rest:
- its `kernel/boot.S` (the reset path);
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
| 0x3FFA_E000 - 0x3FFA_FFFF | the ROM's data (0x3FFA_E000 - 0x3FFA_E6E0 is live when the ROM is called [ROM section headers; read IDF/components/heap/port/esp32/memory_layout.c:154]); left alone |
| 0x3FFB_0000 - 0x3FFD_3FFF | the kernel's range, 144 KiB: `.data` (ROM-loaded) then `.bss`, the arena, the kernel stack and the entry stacks |
| 0x3FFD_4000 - 0x3FFF_FFFF | the processes' range, 176 KiB: root, the child regions and the pool |

- **The kernel range is the S3's size** [read board.toml:32-36]. Here it is
  not shared with hot IRAM. The S3's ipc_profile kernel takes `.data`
  0x7500 and `.bss` 0x1_5330, about 114 KiB [ran `llvm-readelf` on a
  `core` ELF in scratch].
- **The ROM's own RAM lies inside the processes' range,** as it does on the
  S3 [read esp32s3.ld:86-91]: the PRO ROM data at 0x3FFE_0000 - 0x3FFE_0440
  and its stack below 0x3FFE_3F20 [ROM symbols]. Nothing touches that range
  before a process is loaded, the stub leaves the ROM's stack at `_start`,
  and the S3's rule that no ROM call follows the loader
  (`sos_windowed_call_close`, the `rom_call_refused` case [read
  boot.S:1101-1113]) keeps the ROM out of it.
- **The split of 176 KiB** proposed: root 64 KiB, one child 64 KiB, the pool
  48 KiB. The S3's fixtures assume 96 KiB regions [read
  tools/sos_runner.py:1763-1771]. U3 measures the smoke's cases against
  64 KiB. If one needs more, the kernel range gives up the difference: its
  `[limits.default]` is planned against the shipping kernel anyway.
- **RTC FAST (8 KiB) and RTC SLOW (8 KiB)** stay unused for now.

**The cache's own 64 KiB** is SRAM0's lower quarter, above; it is never
linked into.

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
          "-fintegrated-as", "-ffreestanding", "-fno-builtin",
          "-ffunction-sections", "-fdata-sections"]

[emulator]
program = "qemu-system-xtensa"
args = ["-machine", "esp32", "-nographic", "-semihosting"]

[ram.kernel]
use = "kernel"
speed = "fast"
base = 0x3FFB_0000
len = 0x2_4000                  # 144 KiB

[ram.sram]
use = "process"
speed = "fast"
base = 0x3FFD_4000
len = 0x2_C000                  # 176 KiB
atomics = true                  # s32c1i on SRAM, ATOMCTL 0x15 (probe P1)

[ram.default]
process = "sram"
pool = "sram"

[flash]
chip = "esp32"
base = 0x0
len = 0x40_0000
boot = { format = "esptool", at = 0x1000, chip-id = 0 }   # new
ibus = { base = 0x400D_0000, len = 0x33_0000 }   # 51 pages, flash 0 up
dbus = { base = 0x3F40_0000, len = 0x40_0000 }   # 64 pages, flash 0 up
root-slot = { base = 0x10_0000, len = 0x8_0000 }
slots = { base = 0x18_0000, len = 0x8_0000, count = 4 }

[devices.UART0]
type = "esp32-uart"
base = 0x3FF4_0000
len = 0x1000
line = 34
kernel = true

[lines]
reserved = [14]                 # TIMG0 T0's level source, the tick

[limits.default]                # planned by `sosimage defaults` (U3)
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
  two lengths.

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
- **`.text` at `FLASH_IBUS + KTEXT_FLASH`,** with `KTEXT_FLASH = 0x4_0000`.
  This is 64 KiB-aligned (the gather's fixed point, SO-190 §6), and it
  leaves 252 KiB for the esptool image. The S3's `core` image puts 21.9 KiB
  in IRAM and 29 KiB in `.data` [ran `llvm-readelf`].
- **The slots, `.drom` and the region table** as on the S3, at offsets
  0x10_0000, 0x18_0000 and 0x20_0000. The windows are 0x400D_0000 (IBUS)
  and 0x3F40_0000 (DBUS), each flash offset 0 up.
- **The ASSERTs** gain one: the IRAM and DRAM segments stay inside the
  `[hot]` region and the kernel range.

### 2c. `--target-cpu esp32` and `-mcpu=esp32`

**The kernel.** The profile gains `target_cpu`, which `sosimage kernel`
passes as `--target-cpu esp32`. The `cflags` carry `-mcpu=esp32`.
`sosimage board` holds the two together.

**Processes.** A process package names one `[sos.xtensa-esp-unknown-elf]`
table for the triple, with its linker script, native units and any
`target-cpu` [read tests/child-bye/Saw.toml:28-30;
SL/blade/src/sosimg.saw:163-173]. Blade takes the CPU from the manifest
alone [read SL/blade/src/builder.saw:967-1015,1134-1136].

So one package cannot be built for both Xtensa boards with different CPUs.
`sosimage package` already overrides the linker script from the command
line [read tools/sosimage/src/package.saw:279-289].

- **Recommended:** a sawlang request, filed by the lead. Blade's `build`
  takes `--target-cpu`, overriding the manifest's and checked the same way,
  and `sosimage package` passes the board's `cpu`.
- **Until it lands,** ESP32 processes build for the triple's default CPU,
  `esp32s3`. The two feature sets differ only in `+esp32s3` (the PIE SIMD
  extension, reached through intrinsics) and `+dfpaccel`. U3 holds every
  ESP32 process image to the ESP32's ISA by disassembly: no PIE opcode
  (`ee.*`). The S3's runner already holds its kernel to an opcode rule
  [read tools/sos_runner.py:20738]. That the compiler emits no S3-only
  instruction for plain code is UNVERIFIED until the check runs over the
  smoke's images.

### 2d. The flash image

`sosimage flash` and `link` write a 4 MiB image [read
tools/sosimage/src/flash.saw:242-301]. With `boot.format = "esptool"`:
- **A segment whose LMA lies in the IBUS window** is written at
  `LMA - ibus.base`, as on the S3.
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
  offset `o` is at 0x400D_0000 + `o` and at 0x3F40_0000 + `o`. That is one
  constant offset per window, as the ROM's map is on the S3.

**The MMU and its 64 KiB pages.**
- The PRO CPU's table is at 0x3FF1_0000, and the APP CPU's at 0x3FF1_2000.
  Entries 0..63 are DROM0 (0x3F40_0000 up), entries 64..127 are IRAM0 and
  IROM0 (0x4000_0000 up), and an entry is a page number, 0x100 meaning
  invalid [ROM 0x4000_95E0 `cache_flash_mmu_set`; read
  IDF/components/soc/esp32/include/soc/ext_mem_defs.h:16-29,45-59].
- Below 0x400D_0000, ROM and SRAM shadow the IROM0 window, which leaves 51
  pages of code, 3.19 MiB. The layout ends at about 0x21_0000.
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
  EQ/include/hw/misc/esp32_dport.h:46-51];
- TIMG with its alarm and MWDT;
- UART0-2;
- the matrix's two maps;
- the four cross-CPU interrupts [esp32.c:376-382];
- two CPUs by default [esp32.c:930-931];
- the RTC software stall (magic 0x86 [esp32_rtc_cntl.c:156]) and
  `SW_APPCPU_RST`;
- the RNG;
- semihosting.

P1 booted, mapped, executed from IROM and exited 0.

It does not model:
- the cache's timing or geometry;
- IRAM's word-only rule;
- the SRAM1 alias;
- the flash's mode and speed;
- the RTC watchdog's flash-boot enable;
- DPORT's two-core read errata [read IDF/components/soc/esp32/include/soc/
  dport_access.h:19-43];
- the UART FIFO's DPORT quirk;
- the analog, I2S and IO MUX blocks, which are unimplemented [esp32.c:
  519-533].

### 4b. The smoke: `make sos-smoke-esp32`

The S3's `_esp32s3_smoke` becomes the Xtensa smoke over a board entry
(`ESP32S3_ARCH`, the R8, and `ESP32_ARCH`). The boot path differs by the
flash image only [read tools/sos_runner.py:24027-24180,23823-23860].
`_s3_boots` becomes per board [:1474-1480], and the cases follow CLAUDE.md's
smoke rules.

**`E32_SMOKE`, the gate cases that boot:**

| path | cases |
|---|---|
| boot, trap entry, the syscall gate | `root_server_boot`, `trap_fault`, `umode_syscall` |
| timer and preemption | `timer_tick`, `timer_masked_in_kernel`, `preempt_tick`, `timer_oneshot`, `thread_preempt`, `tick_spinner`, `levels` |
| interrupts and the console | `external_irq`, `interrupt_give`, `console_held`, `console_fault`, `console_service`, `console_print`, `console_panic` |
| a syscall on each object kind | `thread_basics`, `pipe_pingpong`, `lock_word`, `lock_owner`, `process_lifecycle`, `pool_ops`, `memory_extend`, `map_into_child`, `iomemory_carve`, `deadline_waiter` |
| IPC | `pipe_taken` |
| faults | `death_fault`, `grow_faults`, `thread_entry_not_exec`, `copy_from_code_refused` |
| create and kill | `kill_churn`, `kill_runnable`, `death_record` |
| stack peak | `stack_peak_kill_churn`, `stack_peak_pipe_pingpong`, `stack_peak_tick_spinner` |
| images, limits, the runtime | `image_held`, `data_init`, `image_limits`, `board_limits`, `main_start`, `start_print`, `heap_grow`, `section`, `thread_run`, `stock_root`, `launch_all`, `random_api` |

This is `S3_SMOKE` [read tools/sos_runner.py:1371-1404]: the S3's
hardware-specific paths are this board's too, at other addresses.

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
  - `mmu_map`: the boot's map, read back from the PRO table, shows 51 IROM
    and 64 DROM entries.

Every other case is built and linked, not booted.

**Gating** (owner question 3). Recommended: yes, as `make sos-smoke-esp32`
in `.sawtracker/tests.json` once U3 is green. The ESP32 is a second Xtensa
chip, a kernel change can break its boot or matrix alone, and the gate's
machine already has the emulator. Its cost is one more profile's links and
about 80 boots.

**The product phase** follows with U9: the template's `esp32` image,
`test` and `flash`, as the S3 smoke ends.

### 4c. Board stages

Each stage writes the board image at 0x1000, which replaces the AT firmware.
The owner has a 4 MB backup, and restoring it is `write-flash 0x0` of that
file.

**Writing needs the owner's word** (question 1). Nothing writes eFuses.

| stage | image | settles |
|---|---|---|
| E0 | none, read-only: `read-mem` of the eFuse words (flash encryption count, secure boot, JTAG and download disables) and `read-flash 0x1000 0x20` | that the ROM will boot a plain image; the shipped header's mode and speed bytes |
| E1 | `boot` | the ROM loads 0x4008_0000; the stub's map works; the watchdogs stay quiet 120 s; the RTC watchdog was live (the stub prints the word it found); the banner at 115200 |
| E2 | `timer_tick`, `umode_syscall`, `external_irq` | TIMG0's alarm and level line through DPORT's matrix; the user vector; UART0's line (source 34) |
| E3 | `root_server_boot`, `image_held` | processes in place from slots; rodata and images through DROM |
| E4 | `bus_probe` (ESP32 version) | IRAM byte loads fault (cause 3); IROM byte loads fault; DROM refuses stores |
| E5 | `cache_probe` (new) | the cache's ways and line length, by strided DROM loads timed with CCOUNT |
| E6 | `flash_clock` (new) | SPI0's clock register at `rom`, and one line miss timed, so the flash's real speed |
| E7 | `ipc_profile` at `hot` none, core, all | what IRAM buys here, as SO-189's runs did on the S3 |
| E8 | `random_api` (U8) | the I2S/SAR feed under the PLL |
| E9 | `console_burst` (new) | the AHB FIFO alias loses no byte |

---

## 5. The second core

The SMP design applies whole: one lock, one full kernel stack and an entry
stack per core (found by `PRID`), per-core lists, ticks and idle, the IPI,
and the NMI stop [read .leadwork/smp/design-r9.md §0-§6]. The ESP32 takes
the S3's place in U3, with these differences from it:

| | S3 (U3) | ESP32 |
|---|---|---|
| start | the ROM's `main` polls 0x600C_0004 [r9 §7] | DPORT: `APPCPU_CTRL_B` clock gate set, `CTRL_C` run-stall cleared, `CTRL_A` reset pulsed, and the boot address written to 0x3FF0_0038 (`ets_set_appcpu_boot_addr` is one store there [ROM 0x4000_689C]) [read IDF/components/esp_system/port/cpu_start.c:289-322] |
| state at boot | core 1 runs ROM code | core 1 is held in reset, gated [ran P1] |
| cache | one cache shared by both cores, a bus each | **a cache and an MMU table per core** [soc_caps.h:155]: core 1 maps its own table at 0x3FF1_2000 and calls `Cache_Flush(1)` and `Cache_Read_Enable(1)` (cpu_start.c:289-290) |
| ROM RAM | — | the APP ROM path uses 0x3FFE_3F20 - 0x3FFE_7E30 (its data and stack [ROM symbols]), inside the processes' range, so `start_cores` must precede the loader, as r9 §7 already orders it |
| IPIs | sources 79-82, `0x600C_0030 + 4n` | sources 24-27, DPORT `CPU_INTR_FROM_CPU_n` at 0x3FF0_00DC + 4n [read EQ/include/hw/misc/esp32_dport.h:133-136] |
| core 1's tick | SYSTIMER TARGET1 | no SYSTIMER: TIMG1 T0 (source 18), routed in the APP map, or core 1's own CCOMPARE0 (CPU interrupt 6, no matrix) |
| hold | RTC stall (a no-op on its emulator) and `SW_APPCPU_RST` | the same registers (`SW_CPU_STALL` C1 and `OPTIONS0` C0, magic 0x86; `SW_APPCPU_RST` bit 4 [read IDF/.../rtc_cntl_reg.h:173-189,1768]), and the emulator models the stall [esp32_rtc_cntl.c:148-162], so the hold is testable here |
| DPORT errata | none | two cores reading DPORT registers at once can corrupt a read [dport_access.h:19-43]. The matrix's scan (`source_of`) is DPORT reads. The lock serializes the kernel's reads, but a core spinning or in user mode may touch DPORT. U3's ESP32 version needs IDF's pre-read workaround in the matrix leaf, or a proof that no unlocked path reads DPORT. UNVERIFIED on what triggers it |
| S3 quirks | `SOC_APPCPU_HAS_CLOCK_GATING_BUG` | not this part [read cpu_start.c:638] |

What carries from U3 unchanged:
- the entry by `PRID`;
- core 1's handover (PS `0x0F`, one window, VECBASE, `MISC0`);
- the NMI vector's acknowledgement and spin;
- the stop sequence's shape;
- `CORES = 2`;
- the cases.

The lock's `s32c1i` on SRAM is the same core; ATOMCTL reads 0x15 on core 0
[ran P1]. Core 1's ATOMCTL after the APP ROM is UNVERIFIED, so core 1's
entry writes it.

---

## 6. Units

All are Sonnet units. The order follows dependency. SO-190 U1 p1 (the
generic `[hot]`) merges first.

| unit | size | what | targeted tests |
|---|---|---|---|
| U0 | M | **The Xtensa split** (1h): `hal/xtensa-common/` `xtcore` (trap.S, lib.saw's arch half and the matrix routing, sink.c's leaves, `xtprof`); the S3's lib.saw re-exports it; the R8 follows. Byte-identical. | builder `blade test`; S3 smoke `--case boot,trap_fault,umode_syscall,timer_tick,frame_hold,fp_owner,stock_root`; the R8's `psram_stress`; a SHA-256 table of the ipc_profile board image at `none`, `core` and `all` and of the template product's image |
| U1 | S | **The user side:** `xtensa-common/user/{user.ld,syscall.c}`, windows from the process script (`SOS_FLASH_IBUS`, `SOS_FLASH_DBUS`), and the manifest sweep of every `[sos.xtensa-esp-unknown-elf]` path. Byte-identical. | builder `blade test`; S3 smoke `--case image_held,launch_all,root_server_boot`; the same SHA table |
| U2 | M | **The builder:** `[board] cpu`, `[flash] boot` (direct and esptool), the two window lengths, the profile's `target_cpu`, the esptool writer and its refusals (2d), and `flash`'s offset line. The S3 is unchanged. | builder `blade test` (a synthetic ELF through the writer: header bytes, checksum, each refusal; P1's image reproduced byte for byte); S3 smoke `--case boot` and the SHA table |
| U3 | L | **The ESP32 HAL and smoke, part 1:** `hal/xtensa-esp32/` (boot.S stub and `_start`, esp32.ld, lib.saw: map, UART0, TIMG0, matrix constants, flash windows, `entropy_init` false, clock `rom`; board.toml; hot.txt additions; ABI.md §1-§6 from P1 and this design; README); runner `ESP32_ARCH`, `_xtensa_smoke` over boards, `make sos-smoke-esp32`; the PIE-opcode check (2c) | `make sos-smoke-esp32 --case boot,trap_fault,umode_syscall,timer_tick,external_irq,root_server_boot,image_held`; S3 smoke `--case boot` (the smoke function is shared) |
| U4 | M | **The ESP32 smoke, part 2:** `E32_SMOKE`, the board's own cases (4b) and their payloads in `tests/xtensa-esp32/`, the region sizes measured (1i), `[limits.default]` planned | `make sos-smoke-esp32` narrowed to each new case, then the list once |
| U5 | S | **The board-stage images** (4c): `--board esp32 --emit-flash`, the README's "First run" for this board (E0-E9 commands, `write-flash 0x1000`, restore), and the `bus_probe`, `cache_probe`, `flash_clock` and `console_burst` images | `--case bus_probe,cache_probe,flash_clock,console_burst` under the emulator (each runs to its halt line) |
| U6 | S | **The CPU override** (2c), once the sawlang feature lands: `sosimage package` passes `--target-cpu`, and the opcode check stays as a guard | builder `blade test`; `make sos-smoke-esp32 --case launch_all,stock_root` |
| U7 | M | **The PLL clock keys:** `pll80`, `pll160`, `pll240` (BBPLL through `rom_i2c_writeReg`, `CPU_PER_CONF`, `SOC_CLK_SEL`, DIG_DBIAS for 240), UART0's `CLKDIV` and TIMG0's divider per key | `--case boot_pll80,boot_pll160,boot_pll240,timer_tick` at each key |
| U8 | S | **Entropy:** the I2S0/SAR window (IDF's `bootloader_random_enable` order) under a PLL key, credit as the S3's §20, and `false` at `rom` | `--case random_api` at `pll80` and at `rom` |
| U9 | S | **The product phase:** the template's `esp32` image (`test`, `flash`'s lines) | `--case product` on the ESP32 smoke |

**When it gates:** after U4, by the owner's ruling (question 3).

**Board stages:** E0 can run any time, since it is read-only. E1-E4 after
U5. E5-E7 before SO-190 p2's `[cache]` table states the ESP32. E8 after U8.

---

## The owner's questions

1. **Writing the board's flash.** Stages E1-E9 replace the AT firmware from
   0x1000 up, and the 4 MB backup restores it. May the reviewer write at
   0x1000 for them, under the S3's terms (no erase, no eFuse)?
2. **The default clock.** `rom` keeps the crystal: the flash at likely
   20 MHz (E6) and no entropy feed. `pll80` doubles both buses and enables
   the RNG feed. Should the default move to `pll80` once U7 and U8 pass on
   the board?
3. **Gating.** Should `make sos-smoke-esp32` join the gate after U4?
4. **The CPU override in Blade** (2c): may the lead file it with sawlang?
   Until it lands, ESP32 processes are compiled for `esp32s3` and held by
   the opcode check.
5. **Process RAM is 176 KiB, against the S3's 256.** Is root 64 KiB, one
   child 64 KiB and the pool 48 KiB acceptable? The alternative is to
   shrink the kernel's 144 KiB.
