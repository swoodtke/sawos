# The ESP32 board: what the HAL stands on

The contract between `hal/xtensa-esp32` and the machine: what the mask ROM
hands over, how flash is mapped, where memory is, and how the console, the
interrupt matrix and the timer are driven. Each fact says where it comes
from. **Ran P1, P2, T3** are the boot probes of `tests/xtensa-esp32/probe/`
(its README says what each settled), booted under Espressif's `-machine
esp32`; **read** names an ESP-IDF v5.4.1 source or the emulator's, **ROM** the
mask ROM's ELF symbols. **Unverified** marks a claim only the part can settle.
The core's own facts (the trap frame, the window handlers, the FP save) are
`hal/xtensa-esp32s3/ABI.md`'s, which the shared `hal/xtensa-common` carries
unchanged; the two cores agree on everything the HAL depends on except
`+dfpaccel`, below.

The board is an ESP32-D0WD-V3: two Xtensa LX6 cores, a 40 MHz crystal, 4 MiB
of flash read in DIO, no PSRAM. It boots with no second-stage bootloader: the
kernel image is its own boot stage, at flash 0x1000. The kernel runs on the
PRO CPU alone (`CORES = 1`); the APP CPU stays in reset.

## 1. Boot

### 1a. The ROM's loader and the hand-over (P1)

The mask ROM reads an esptool image from flash 0x1000, copies each RAM
segment its header names to the address it is linked at, and calls the
header's entry with `callx8`. The image is RAM segments only: its code and
data are the kernel's `.iram` and `.data` (`esp32.ld`), and everything else
the kernel is lives in flash behind the map of section 2. The ROM loads IRAM
at 0x4008_0000 itself (P1, linked at 0x4008_0000 and at 0x4008_0400).

What the ROM leaves at the entry (P1):

| state | value |
|---|---|
| PS | `0x00060320`: WOE, CALLINC 2, UM, INTLEVEL 0 |
| a1 | the ROM's PRO stack, below 0x3FFE_3F20 |
| VECBASE | 0x4000_0000, the ROM's vectors |
| PRID | 0xCDCD |
| ATOMCTL | 0x15 |
| INTENABLE, CPENABLE | 0 |
| TIMG0 `WDTCONFIG0` | 0x0004_C000: the flash-boot enable is set |
| RTC `CLK_CONF` | `SOC_CLK_SEL` 0: the crystal |
| APP CPU | held in reset |
| cache | on, with IRAM1 and IROM0 masked; every MMU entry 0 |

### 1b. The stub

`boot.S`'s `_entry` is the header's entry and runs in the ROM's call frame, on
the ROM's stack, from IRAM (so it fetches nothing from a flash window, and
reads no byte of IRAM: IRAM takes word accesses only on the part, and its one
string is in `.data`). In order:

1. **The watchdogs off,** each unlocked with `0x50D83AA1` for the one write:
   TIMG0's (`WDTWPROTECT` +0x64, `WDTCONFIG0` +0x48, base 0x3FF5_F000) and
   the RTC's (+0xA4, +0x8C, base 0x3FF4_8000). The ESP32 has no super
   watchdog. The board ran 120 seconds after the stub with no watchdog
   reset (section 7, E1). Both are live when the stub runs: the ROM's flash
   boot enables them (ESP-IDF's `bootloader_config_wdt`, and
   `RTC_CNTL_WDT_FLASHBOOT_MOD_EN` in `rtc_cntl_reg.h`, reset value 1). The
   emulator enables TIMG0's at reset and not the RTC's (read `esp32.c`,
   `esp32_rtc_cntl.c`).
2. **The map** (section 2), then `_start`.
3. **`_start`** is the core's: PS = 0x0F, one window, CPENABLE 0
   (`xt_start_windows`); `.bss`, the arena and the stacks zeroed, VECBASE set
   to the table, EXCSAVE1 cleared and `kmain` called on the kernel stack
   (`xt_start_enter`). The S3's watchdog block is not here: at the S3's
   fixed addresses the ESP32's RTC block holds the ROM's clock-frequency
   words, and a store there would corrupt them. Nothing is copied: the ROM
   loaded the vectors and `.data`.

A map call that answers non-zero stops the boot: the stub writes
`SOS-E32: flash map failed` on UART0 (the FIFO's room polled, since the ROM's
banner may still be draining) and spins with the watchdogs off.

Every literal the stub and the trap path load names a global symbol.
esp-clang's integrated assembler resolves a literal that names a local label
of a named section to the section's start, with no error.

### 1c. The clock

The ROM leaves the CPU and APB on the 40 MHz crystal. The clock key `rom`
keeps it and writes nothing; it states the three numbers the timer is
derived from (`keys/clock-rom`): TIMG0's prescaler (2), the nanoseconds a
TIMG0 count is (50) and the CPU cycles a count is (2). On the emulator,
TIMG0 counts at half CCOUNT's rate after the ROM's divider of 2 (P1: 2,620
counts against 5,200 cycles). A key that moves the clock states its own
numbers and the timer's code does not change.

### 1d. Entropy

The part's random register is 0x3FF7_5144 (0x6003_5144 through the AHB
alias). Its non-radio feed is the SAR ADC through I2S0, which needs the PLL;
at the `rom` clock there is none. `entropy_init` answers `false`, so the
kernel boots unseeded and `random_api` waits for added entropy. The
emulator answers host randomness and models none of the feed, so it shows
the plumbing only.

## 2. Flash

### 2a. The windows

Flash offset 0 is at the base of each window, for both CPUs:

| window | base | pages of 64 KiB |
|---|---|---|
| IBUS, instructions | 0x400D_0000 | 51 (MMU entries 77 to 127) |
| DBUS, data | 0x3F40_0000 | 64 (MMU entries 0 to 63) |

Below 0x400D_0000 the instruction address space is the ROM's and the SRAM's,
which is why the instruction window has 51 pages. One flash offset `o` is at
0x400D_0000 + `o` and at 0x3F40_0000 + `o`: one constant offset per window,
the same bytes behind both (P2 read the word at flash 0x4_0000 through both).
The loader's rules (`same_bytes`, `segment_bus_ok`, `check_in_place`) hold
because of it.

### 2b. The map (P2)

The stub maps with the ROM's own routines, as P2 does, in the ROM's frame
with the ROM's vectors (so it needs no `sos_windowed_call`):

1. `Cache_Read_Disable(0)`, `Cache_Read_Disable(1)`, `Cache_Flush(0)`.
2. All 256 entries of each CPU's MMU table written 0x100, invalid: the PRO
   table at 0x3FF1_0000, the APP table at 0x3FF1_2000.
3. `cache_flash_mmu_set(cpu, 0, vaddr, 0, 64, pages)` for `vaddr` the data
   window's base with 64 pages and the instruction window's with 51, for CPU
   0 and CPU 1: flash 0 at each base. Each answers 0.
4. IRAM0 (bit 0) and DROM0 (bit 4) cleared in `PRO_CACHE_CTRL1`
   (0x3FF0_0044) and `APP_CACHE_CTRL1` (0x3FF0_005C): the buses open.
5. `Cache_Read_Enable(0)`, then `Cache_Flush(1)` and `Cache_Read_Enable(1)`
   with CPU 1 still held in reset.

ROM entry points (`esp32.rom.ld`): `Cache_Read_Disable` 0x4000_9AB8,
`Cache_Flush` 0x4000_9A14, `cache_flash_mmu_set` 0x4000_95E0,
`Cache_Read_Enable` 0x4000_9A84.

P2 read both tables back page for page (data entry e holds page e; instruction
entry 77 + k holds page k), ran a function from IROM and read DROM on core 0,
and started core 1 under this map, which then ran the same IROM code. Without
the APP table and cache (P2 built `-DNO_APP_MAP`) core 1's first fetch from
IROM is an illegal-instruction exception: each core has a map and a cache of
its own. This kernel does not start core 1, but it maps both so that doing so
needs no ROM call.

The `mmu_map` case reads entries 0 to 127 of both tables back, the ones the two
windows span: entry e holds page e below 64, entry 77 + k holds page k for the
instruction window's 51, and every other entry holds 0x100. The boot reaching
`kmain` and running from the instruction window is the evidence for the rest.

### 2c. The image

The esptool image is written at flash 0x1000 by the image builder
(`tools/sosimage`), the header's chip 0, flash mode DIO and 4 MiB at 40 MHz
(`board.toml`'s `boot`); `clock div:2` printed by the ROM at the crystal's
40 MHz APB is 20 MHz on the SPI: SPI0's `CLOCK` reads 0x0000_1001 on the
part (section 7, E6). Its segments
are `.iram` at 0x4008_0000 and `.data` at 0x3FFB_0000. Every other part of
the link is flash, at the window address of its own bytes:

| flash | window address | what |
|---|---|---|
| 0x01000 | | the esptool image |
| 0x40000 | IBUS 0x4011_0000 | `.text`, the kernel's code (`KTEXT_FLASH`) |
| 0x100000 | DBUS 0x3F50_0000 | root's image slot |
| 0x180000 | DBUS 0x3F58_0000 | the child slots, 128 KiB each |
| 0x200000 | DBUS 0x3F60_0000 | `.drom`, read-only data and the region table |

`KTEXT_FLASH` is 64 KiB-aligned and leaves room for the esptool image; the
builder refuses an image whose esptool image reaches it. A process's code
runs in place at its slot's instruction-window address and its read-only data
is read in place at the data-window one.

One cache serves instructions and data on each core (read `soc_caps.h`), so a
process's rodata reads and the kernel's reads of images evict code lines; its
geometry and line fill are unverified (nothing in the emulator models them).
A data load timed by `timed_loads.S` reads the same CCOUNT cycles whether it
hits or fills a line on the part, so the probes time with TIMG0 beside it
(section 7, E5).

## 3. Memory

### 3a. IRAM

IRAM is SRAM0's upper 128 KiB, 0x4008_0000 to 0x4009_FFFF. It has no DRAM
twin. Its lower 64 KiB, 0x4007_0000 up, is the two CPUs' cache memory and is
never linked into. The emulator models 256 KiB with no alias, so the link's
`IRAM_LIMIT` is what holds the line at 0x400A_0000. IRAM holds the vectors
(1 KiB-aligned), the stub, `sos_windowed_call` and the kernel functions of the
`hot` groups an image names (`board.toml`'s `[hot]`), growing from the
vectors; the table's region is 0x4008_0000 up.

### 3b. DRAM

DRAM is 0x3FFA_E000 to 0x3FFF_FFFF.

| range | use |
|---|---|
| 0x3FFA_E000 - 0x3FFA_FFFF | the ROM's data; left alone |
| 0x3FFB_0000 - 0x3FFC_9FFF | the kernel's range, 104 KiB: `.data` (ROM-loaded), `.bss` (the slab areas first), the arena, the kernel stack (8 KiB) and the entry stack |
| 0x3FFC_A000 - 0x3FFF_FFFF | the processes' range, 216 KiB |

The kernel stack is 8 KiB. The smoke's `stack_peak_*` cases paint it, print the
peak they reach and stop with a kernel-bug report if a path reaches its far
end; the deepest path is `pipe_pingpong`'s, and the peak is a fraction of the
stack.

The `[limits.default]` in `board.toml` is the one value to change to give an
image more processes and Waiters than the board's default: each process above
the floor costs a body, four process records and four Mappings of the kernel's
`.bss`, taken from this range, and the builder's slab-region check refuses an
image whose areas do not fit.

### 3c. The processes' range

| region | base | length |
|---|---|---|
| root | 0x3FFC_A000 | 96 KiB, the top 16 KiB its stack |
| child 0 | 0x3FFE_2000 | 64 KiB |
| the pool | 0x3FFF_2000 | 56 KiB, to `RAM_TOP` 0x4000_0000 |

The ROM's own RAM lies inside it: the PRO ROM's data and bss at 0x3FFE_0000 to
0x3FFE_1320 and its stack to 0x3FFE_3F20, the APP ROM's at 0x3FFE_3F20 to
0x3FFE_5230 and its stack to 0x3FFE_7E30. The stub leaves the ROM's stack at
`_start`, and nothing calls the ROM after the loader begins (the kernel's
`sos_windowed_call` refuses after it).

RTC FAST and RTC SLOW (8 KiB each) are unused.

### 3d. Protection

The core has one ring and no MMU: PS.UM selects a vector, not a permission,
and user code can write every special register. The tier is `Flat`, the S3's,
and the flat cases' exclusions are the S3's. The part's DPORT PID controller
and SRAM MPU are not used: a process can store to DPORT, so they protect
nothing unless the MPU also guards DPORT, which is unverified.

### 3e. `+dfpaccel`

The ESP32's core has three user registers the S3's lacks, `f64r_lo`, `f64r_hi`
and `f64s`, the double-precision assist's, which the trap frame does not
hold and nothing saves across a preemption. They are kept out instead. Nothing
this tree compiles emits them: a `Float` operation is a call of Saw's
integer-only soft-float routines, and the kernel's and C's build turns the
feature off (`-dfpaccel` in `board.toml`'s `cflags` and in the profile's
`features`). The runner holds the linked kernel and every process image to it
by disassembly: no `rur` or `wur` of the three registers on either board, and
on the ESP32 no PIE (`ee.*`) instruction, which its core lacks. A
hand-encoded DFP-assist opcode is outside what the check holds, as any other
hand-made instruction is on the Flat tier. Processes are built for the
triple's default CPU, the S3's, until Blade takes a CPU on its command line;
the check is what holds their code to this core.

## 4. The console: UART0

UART0's registers are at 0x3FF4_0000. The kernel writes its FIFO through the
AHB alias, 0x6000_0000, as ESP-IDF does for a silicon reason, and reads the
status at 0x3FF4_001C: `TXFIFO_CNT` is bits 23:16, eight bits wide (the S3's
field is ten). The FIFO holds 128 bytes, so a byte is written while the count
is below 128, and the fault report bounds its poll (`sink.c`). The ROM leaves
115200 on the 40 MHz APB, which the `rom` console key keeps.

The emulator maps every peripheral at both addresses, so it cannot show the
FIFO quirk: the part lost no byte of a 4 KiB burst through the alias
(section 7, E9).

## 5. Interrupts

### 5a. The matrix

The PRO CPU's map registers are in DPORT at 0x3FF0_0104 + 4 x source, five
bits each; the APP CPU's at 0x3FF0_0218. The sources number 69 (0 to 68). The
ones the kernel names:

| source | number |
|---|---|
| TIMG0 T0, T1, WDT, LACT level | 14, 15, 16, 17 |
| TIMG1 T0 level | 18 |
| GPIO | 22 |
| UART0 | 34 |
| LEDC | 43 |

The map registers reset to 16 on silicon and to 6 on the emulator; the kernel
writes every one at boot (`intc_init`), to CPU interrupt 6. The emulator's
matrix moves a CPU interrupt's level only when a source routed to it
changes, as the S3's does, and a source drives only an external CPU
interrupt; 6 is not one.

`[lines] reserved` is TIMG0's four level sources: the kernel owns the group,
whose counter is the clock, and `irq_line_valid` refuses them.

### 5b. The CPU interrupts

The device table is `xtcore`'s, `[2, 3, 4, 8, 9, 12, 13, 17, 18]`, all level-1
external interrupts of this core (the same for both cores). CPU interrupt 1
is also level-1 external here, since the ESP32's timer is not on it, and is
left unused for now; 5 stays out until a probe shows it driven. The timer is
CPU interrupt 6, CCOMPARE0, internal and level 1 (section 6). Unrouted
sources park on 6 as well: an internal interrupt takes no matrix input, so a
parked route never reaches it, even while it is the tick. ESP-IDF does the
same.

The kernel runs at INTLEVEL 15, so an enabled interrupt reaches it only at
the idle `waiti`, at the kernel vector, which counts it and returns.

### 5c. The second core

The APP CPU's matrix, DPORT's read errata (a DPORT read on one core can
corrupt an APB read on the other, which ESP-IDF avoids with an APB pre-read)
and its interrupts are not exercised: one core runs, and the kernel lock
serializes every kernel read of DPORT. A kernel that runs the second core
must read DPORT as ESP-IDF does or prove no unlocked path reads it.

## 6. The timer

### 6a. The clock: TIMG0 timer 0

The clock is TIMG0 timer 0 (base 0x3FF5_F000), counting with no alarm. The
config word is written whole, `EN | INCREASE | prescaler << 13`, with
AUTORELOAD, both interrupt enables and ALARM_EN 0: the reset value has
AUTORELOAD set, which would reload the counter if an alarm ever fired. A read
writes `T0UPDATE` (+0x0C, bit 31), waits for bit 31 to read 0 and reads
`T0LO` (+0x04) and `T0HI` (+0x08), the register being in another clock
domain. The emulator reads `T0UPDATE` as 0, so the wait passes at once there;
that the bit clears on the part is unverified (ESP-IDF's own wait is the
evidence). The count is 64 bits at the key's rate, 20 MHz at `rom`, which does
not wrap. The counter starts in `clock_init`, or at the first read of a kernel
entry that does not call it.

### 6b. No TIMG alarm (T3)

Armed as ESP-IDF arms one (`LEVEL_INT_EN | ALARM_EN`, no autoreload, the alarm
just ahead of a latched count, `INT_ENA` set), no TIMG alarm raised `INT_RAW`
under the emulator: timer 0, timer 1 and LACT of group 0 and timer 0 of group
1 each read 0, with the alarm and config words reading back as written and the
counter past the alarm. In the same runs CCOMPARE0 set 1,024 cycles ahead
raised bit 6 of `INTERRUPT`. So the tick and every deadline are CCOMPARE0's,
as they are ESP-IDF's default tick on the part, and TIMG0 is only the clock.

### 6c. The deadline

The seam is absolute: one comparator serves the scheduler tick, the Timer
objects and the deadlines of parked threads, and the kernel programs the
earliest. The deadline is kept as a TIMG0 count, rounded up. The lead is the
counts left times the CPU cycles a count is, no more than 2^30 cycles (26.8 s
at 40 MHz), no fewer than a few hundred, and `CCOMPARE0 = CCOUNT + lead`.
CCOMPARE0 matches on equality, so a write that lands behind CCOUNT would fire
a full wrap later: CCOUNT is read again after the write, and while the
difference is not positive ahead the lead doubles and the write repeats (ESP-
IDF's loop for its own timer).

Expiry is the clock reaching the deadline (`timer_due`), never the interrupt,
so an early fire (the lead capped, or the cycle ratio off by its rounding)
delivers nothing and the deadline is armed again. A late fire is bounded by the
ratio's error.

### 6d. Taking the interrupt

A write to CCOMPARE0 is the one thing that drops CPU interrupt 6's pending
bit. So every take of the interrupt that does not deliver writes it again
toward the same deadline: `irq_claim` at the user vector, and `wait_for_irq`
after an idle wake. A delivered tick is followed by the kernel's next
`timer_set_deadline_ns`, which writes it.

`wait_for_irq` does not sleep while the deadline has passed, so a past
deadline is not slept on, with the arm loop above.

That CCOUNT runs during `waiti` on the part is unverified; ESP-IDF's tick on
CCOMPARE0 waking its idle `waiti` is the evidence. `timer_tick` took its four
ticks on the part (section 7, E2).

TIMG1 stays free for drivers.

## 7. What the part showed

The board stages of `README.md` ("First run on a board"), each run on an
ESP32-D0WD-V3 DevKit with 4 MiB of flash from the image `--emit-flash` built;
the text of a stage is what the emulator prints unless a line says otherwise.

**E1, `boot` and `mmu_map`.** The ROM loads the image's segment at 0x4008_0000
and the kernel's data at 0x3FFB_0000 and enters at the header's entry; the
banner prints at 115200. `mmu_map` reads both CPUs' tables back as the stub
wrote them. The part stayed up 120 seconds with no reset, so neither
watchdog reset it.

**E2, `timer_tick`, `umode_syscall`, `external_irq`, `timer_rates`.** Each
ends `halt pass`: CCOMPARE0's four ticks, the user vector's syscall, UART0's
line (source 34) through the matrix, and the rates. Over a spin of 20 million
CCOUNT cycles TIMG0 counted 9,999,853: 2000 cycles per 1000 counts, the key's
`CYCLES_PER_COUNT` of 2, and CCOUNT runs at 40 MHz at `rom`. Armed far ahead,
CCOMPARE0 raised bit 6 about 9,260 cycles (4,640 counts) after the arming
call began, none timing out. The arming call itself, `timer_set_deadline_ns`,
took 15,058 CCOUNT cycles the first time and 8,100 to 8,160 each time after:
about 0.2 ms warm and 0.38 ms cold at 40 MHz. Timed alone and warm, the
call's parts are small: one `timer_now_ns` 135 cycles (its T0UPDATE handshake
57, one poll), `ns_to_counts` 33, `lead_cycles` 38 and `arm` 71; where the rest
of the call's cycles go is not settled. A deadline nearer than the arming
takes is due before the first wait, so `timer_far` sets its deadline 4
milliseconds ahead. On the part it passes: 94 early interrupts, each
delivering nothing, before the clock reached the deadline.

**E3, `root_server_boot`, `image_held`.** Processes run in place from their
slots, with their read-only data read through the data window.

**E4, `bus_probe`.** What each bus accepts, from the part:

| memory | allowed | refused, `EXCCAUSE` 3 |
|---|---|---|
| IRAM | word load and store | byte and halfword loads and stores |
| IROM (instruction window) | word load | halfword and byte loads |
| DROM (data window) | word, halfword and byte loads | word and byte stores |
| DRAM | every width, and an unaligned word load | |

The emulator allows every access to IRAM and IROM and refuses a store to the
data window with cause 0xF.

**E5, `cache_probe`.** `PRO_CACHE_CTRL` reads 0x28 and `PRO_CACHE_CTRL1` 0x8EE
after the stub opens IRAM0 and DROM0. A cold load took 5 CCOUNT cycles and 19
TIMG0 counts as a hit and 5 cycles and 176 counts as a fill: **a data load timed
this way reads no more CCOUNT cycles for a fill than for a hit**, and TIMG0
shows the fill. Whether CCOUNT counts the stall of an instruction fetch is not
settled: arming a deadline (E2) takes about 7,000 cycles more cold than warm,
which fetch fills would explain. The slow loads of a cold sweep fell at byte
offsets 0, 32, ... 224: the cache's lines are 32 bytes. The ways rows give 2
ways of 16 KiB, a way size of 16384 bytes.

**E6, `flash_clock`.** SPI0's and SPI1's `CLOCK` read 0x0000_1001: no divider
before the count, `CLKCNT_N` 1, so APB over 2, 20 MHz at the 40 MHz APB the
`rom` key has. `CTRL` reads 0x00A0_2000 and 0x00A0_A000, `CTRL2` 0x11. One
line fill took 176 TIMG0 counts and a cold stretch of 4096 bytes, read a word
at a time, 39,104. Each delta carries the latches' own cost, a hit's 19
counts: less that, a line fill is about 157 counts (7.9 microseconds) and the
stretch about 19,650 (0.98 ms), about 0.24 microseconds a byte read in
order.

**E9, `console_burst`.** 128 numbered lines of 32 bytes, 4096 bytes between
`begin` and `done`, none lost.
