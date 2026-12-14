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
keeps it and writes nothing (an image chooses it with `clock = "rom"`); it states the three numbers the timer is
derived from (`keys/clock-rom`): TIMG0's prescaler (2), the nanoseconds a
TIMG0 count is (50) and the CPU cycles a count is (2). On the emulator,
TIMG0 counts at half CCOUNT's rate after the ROM's divider of 2 (P1: 2,620
counts against 5,200 cycles). A key that moves the clock states its own
numbers and the timer's code does not change.

**The PLL keys.** `pll80`, `pll160` and `pll240` (`keys/clock-pll*`) put the
CPU on the BBPLL at 80, 160 and 240 MHz. APB is 80 MHz under all three, so
each states the same prescaler (4) and count length (50 ns), which keeps
TIMG0 at 20 MHz, and the CPU cycles a count takes at its own speed: 4, 8 and
12 (`CYCLES_PER_COUNT`, held to the other two numbers by a `static_assert`).
Each key's `clock_init` calls `pll_init` (`keys/clock-common`, the
`e32clockkit` module), which calls `sos_clock_pll` (`kernel/clock.c`),
measures the CPU against TIMG0 and prints the line below. The switch is C in
IRAM because the flash's clock is APB's, which changes under it: ESP-IDF runs
its own from IRAM for the same reason, and the runner holds `clock.c`'s object
to it (`check_esp32_clock_iram`). `pll80` is the default: an image that
states no `clock` key boots through the switch and prints its line.

Paths are ESP-IDF v5.4.1's, under `components/` (**IDF**): `rtc_clk.c` is
`esp_hw_support/port/esp32/rtc_clk.c`, `rtc_clk_init.c` and `rtc_time.c` are
beside it, `clk_tree_ll.h` is `hal/esp32/include/hal/clk_tree_ll.h`, and the
register headers are in `soc/esp32/register/soc/`. The order is
`rtc_clk_init`'s and `rtc_clk_cpu_freq_set_config`'s, from the crystal; each
step's registers and values, and where each is read:

1. UART0 drained: `STATUS` (0x3FF4_001C) `TXFIFO_CNT` [23:16] and
   `ST_UTX_OUT` [27:24] both 0 (`esp_rom_output_tx_wait_idle(0)`,
   `rtc_clk_init.c:100`; `uart_reg.h:546-579`). Bounded here.
2. The analog bus: `ANA_CONFIG` (0x6000_E044) bits [17:8] set, then bit 17,
   the BBPLL's, and bit 14, the APLL's, cleared (`rtc_clk_init.c:66-70`;
   `hal/esp32/include/hal/regi2c_ctrl_ll.h:18-30`; `soc/esp32/include/soc/
   regi2c_defs.h:12-18`). The APLL's bus is let on as IDF does; nothing here
   uses the APLL.
3. A CPU found on another source is put on the crystal first
   (`rtc_clk.c:472-479`, `363-376`): `SYSCON_SYSCLK_CONF` (0x3FF6_6000)
   `PRE_DIV_CNT` [9:0] 0, `SYSCON_XTAL_TICK_CONF` (+0x4) 39, `RTC_CNTL`
   `CLK_CONF` (0x3FF4_8070) `SOC_CLK_SEL` [28:27] 0, UART0 `CLKDIV`
   (0x3FF4_0014) for 40 MHz, `RTC_CNTL_REG` (0x3FF4_807C) `DIG_DBIAS_WAK`
   [13:11] 4 (1.10 V), the wait of step 5, and, if it was on the PLL,
   `OPTIONS0` (0x3FF4_8000) bits 6, 8 and 10 set (the BBPLL's power-down).
   This runs when a reset left the RTC block as it was, so that the CPU is on
   the PLL: a TG watchdog system reset leaves `SOC_CLK_SEL` at the PLL and
   resets DPORT's `CPUPERIOD_SEL` to 0 (`rtc_clk_init.c:35-50`). A power-on
   or EN reset resets the RTC block, `SOC_CLK_SEL` and `DIG_DBIAS_WAK` with
   it, and the CPU is on the crystal, as it is on the emulator, and this is
   skipped. No case or board stage found a CPU on the PLL.
4. The BBPLL powered (`rtc_clk_bbpll_enable`, `rtc_clk.c:335-339`;
   `clk_tree_ll.h:100-127`): `OPTIONS0` bit 18 (`BIAS_I2C_FORCE_PD`) cleared,
   then bits 6, 8 and 10; then its registers back at their reset values, each
   written whole through the ROM's `rom_i2c_writeReg(block, host, reg, data)`
   (0x4000_41A4, `esp_rom/esp32/ld/esp32.rom.ld:1172`) on block 0x66, host 4
   (`soc/esp32/include/soc/regi2c_bbpll.h:18-19`): reg 0 0x18, reg 1 0x20,
   reg 4 0x9A, reg 10 0x00, reg 12 0x00 (`clk_tree_ll.h:37-42`).
5. The wait for a slow-clock cycle (`rtc_clk_wait_for_slow_cycle`,
   `rtc_time.c:164-184`): TIMG0 `RTCCALICFG` (0x3FF5_F068) with `START` and
   `START_CYCLING` cleared, `RDY` cleared, `CLK_SEL` 0, `MAX` 0, `START` set,
   1 us, then polled for `RDY` with a 1 us delay (`timer_group_reg.h:356-383`).
   IDF polls without a bound; this polls 100,000 times and stops the boot with
   a line if no cycle comes.
6. The BBPLL configured (`rtc_clk_bbpll_configure`, `rtc_clk.c:341-356`;
   `clk_tree_ll.h:44-48, 443-536`), the CPU still on the crystal:
   `DIG_DBIAS_WAK` first, 4 for 320 MHz, and for 480 MHz 7 less
   `EFUSE_BLK0_RDATA5` (0x3FF5_A014) `RD_VOL_LEVEL_HP_INV` [23:22], with a
   3 us wait (`soc/rtc.h:72-79`, `efuse_reg.h:221, 262-269`; the build has no
   80 MHz flash, which would raise the 320 MHz value); then reg 11 and reg 9,
   0x43 and 0x84 for 320 MHz and 0xC3 and 0x74 for 480 MHz; reg 2 0x00; reg 3
   32 for 320 MHz and 28 for 480 MHz; reg 5 0xC6 (`bw` 3 << 6 | `dcur` 6); then
   80 us, or 160 us when the RTC slow clock is not the 150 kHz oscillator
   (`CLK_CONF` `ANA_CLK_RTC_SEL` [31:30] not 0; `rtc.h:59-60`).
7. The source moved (`rtc_clk_cpu_freq_to_pll_mhz`, `rtc_clk.c:395-407`;
   `clk_tree_ll.h:543-562, 591-607, 679-703`): DPORT `CPU_PER_CONF`
   (0x3FF0_003C) written whole, 0, 1 or 2 (`CPUPERIOD_SEL`, the CPU's 80, 160
   or 240 MHz from the BBPLL at 320, 320 or 480); `DIG_DBIAS_WAK` again;
   `SYSCON_PLL_TICK_CONF` (0x3FF6_6008) 79; `CLK_CONF` `SOC_CLK_SEL` 1.
8. UART0 `CLKDIV` for the 80 MHz APB, written at once after the source: the
   integer part 694 and the sixteenths 7 (`uart_ll.h:208-217`; 80 MHz times
   16 over 115200), so the console stays at 115200. The ROM's 40 MHz divisor is
   347 and 3. The console's source is APB at reset (`UART_TICK_REF_ALWAYS_ON`,
   `uart_reg.h:613-618`), which is what the ROM leaves. The console holds at
   115200 after each switch (section 7, E10).
9. The ROM's `g_ticks_per_us_pro` (0x3FFE_01E0, `esp32.rom.ld:1362`) set to
   the CPU's MHz, as `esp_rom_set_cpu_ticks_per_us` does for the PRO CPU
   (`esp_rom/patches/esp_rom_sys.c:95-107`; the APP CPU is held in reset), so
   the ROM's delays, which the line's BBPLL reads make, are right; a CPU put
   back on the crystal in step 3 sets 40. Then the wait of step 5 again, at the
   new speed.

Made by ESP-IDF and not here: the RTC word holding the APB frequency
(`rtc_clk_apb_freq_update`), which nothing here reads; CCOUNT's
rescale (`rtc_clk_init.c:123`), since the kernel's deadlines are CCOUNT
differences within one speed; the crystal's estimate, the slow and fast clock
sources and the 8 MHz oscillator (`rtc_clk_init.c:72-137`); and the APLL.

**The timer under a PLL key.** TIMG0's prescaler is 4, so its count is 20 MHz
and `NS_PER_COUNT` is 50 at every key; CCOUNT runs 4, 8 or 12 cycles to a count.
`MAX_LEAD_CYCLES` is 2^30 at every key, which is 13.4, 6.7 and 4.5 s, inside
CCOUNT's wrap (53.7, 26.8 and 17.9 s); `MIN_LEAD_CYCLES` is 256, and `arm`'s
loop doubles a lead that landed behind the counter, so a cache fill between its
two reads (a fill takes the flash's time, which is more CPU cycles the faster
the CPU) costs a second write and no more. The arming call
(`timer_set_deadline_ns`) takes about 500 CCOUNT cycles warm on the part
(section 7, E2); `timer_far`'s 4 ms deadline is 320,000, 640,000 and 960,000
cycles at the three speeds, so it stays far past the arming whether the arming
costs cycles or time (even `timer_rates`' whole arming span, 0.2 ms warm and
0.38 ms cold at 40 MHz, is at most 91,200 cycles at 240 MHz). The harness keys
`test-far-pll80`, `-pll160` and `-pll240` are the three keys with
`MAX_LEAD_CYCLES` cut to 512 counts, 25.6 us, as `test-far` does at the crystal.

**What else moves.** The flash's clock is APB's: SPI0's `CLOCK` divides it by
2 (E6, 0x0000_1001), so under a PLL key the flash runs at 40 MHz, the rate the
image's header names (`board.toml`'s `boot.speed`), where at the crystal it ran
at 20. Every image of E10 runs its code from the flash at each key. E6's fill
numbers are the crystal's; the cold arming gap of E10 is the fill cost under a
key. The watchdogs that count APB are off (section 1b).

**The line.** The key prints one line before the banner, on the emulator
`SOS-E32: clock pll80 clk_conf=0x20000000->0x28000000 cpu_per=0x00000000->
0x00000000 options0=0x00000000->0x00000000 dig_dbias=0x00000000->0x00000000
clkdiv=0x00b000e1->0x007002b6 bbpll lref=0x00 div=0x00 dcur=0x00 lock=0x00
cal=0x00 cycles_per_1000_counts=4000` (with its lines joined). The words are
`RTC_CNTL`'s `CLK_CONF`, DPORT's `CPU_PER_CONF`, `OPTIONS0`, `DIG_DBIAS_WAK`
and UART0's `CLKDIV`, each before and after. `bbpll` reads back regs 2, 3, 5,
6 and 7 through the ROM's `rom_i2c_readReg` (0x4000_4148,
`esp32.rom.ld:1170`): the reference and divider words, the current word, the
lock bits (`OR_LOCK1` bit 0 and `OR_LOCK2` bit 1 of reg 6) and the calibration
(`OR_CAL_CAP` [3:0], `OR_CAL_UDF` [4], `OR_CAL_OVF` [5] and `OR_CAL_END` [6]
of reg 7; `regi2c_bbpll.h:101-123`). `cycles_per_1000_counts` is CCOUNT's
advance over 1,000 counts of TIMG0 after the switch, measured over 20,000
counts with each end the best of 16 readings of the counter bracketed by
CCOUNT (so a pause between the reads is left out), and is the key's
`CYCLES_PER_COUNT` times 1000: 4000, 8000 and 12000.

The boot stops, with a line `SOS-E32: clock KEY not taken: WHY ...` and the
clock words, in two cases: the RTC slow clock gave no cycle (step 5), or the
measured ratio is outside a quarter of the key's. The ESP32 has no PLL-lock
check in IDF (`rtc_clk_bbpll_configure` waits a fixed time), so none is made
here; the lock and calibration bits are printed. The part reads `lock=0x01`
and `cal=0x00` at every key with the PLL running (E10): `OR_CAL_END` is not a
done flag a key could wait on, and `OR_LOCK1` is set. The emulator models no
analog bus and reads zeros.

What the emulator models of it (read `hw/xtensa/esp32.c:224-246`, `hw/misc/
esp32_rtc_cntl.c:59, 127`, `hw/misc/esp32_dport.c:77, 155`,
`hw/timer/esp32_timg.c:328-341` of its tag `esp-develop-9.2.2-20250817`):
`SOC_CLK_SEL` and `CPUPERIOD_SEL` set APB to 80 MHz and the CPU to 1, 2 or 3
times it, and TIMG0 counts at APB over its prescaler; the wait's `RDY` is
set at the write. It does not model `RTC_CNTL_REG` (it reads 0), `OPTIONS0`'s
power-down bits, or the analog bus (`esp32.analog` is an unimplemented
device), so the line's `dig_dbias`, `options0` and `bbpll` words are zeros
there, and its UART gives the console no speed (the baud it computes
assumes a 40 MHz APB, `esp32_uart.c:161`). The emulator's own ROM leaves
UART0's divisor at 0x00B0_00E1, so `clkdiv` before is the emulator's.

### 1d. Entropy

The part's random register is `WDEV_RND_REG`, 0x3FF7_5144, read through its AHB
alias 0x6003_5144, the address ESP-IDF reads it by (read IDF/components/soc/
esp32/include/soc/wdev_reg.h:20). Its non-radio feed is the SAR ADC through
I2S0, which needs the BBPLL running (read IDF/components/bootloader_support/
src/bootloader_random_esp32.c:31-35: "I2S requires the PLL to be running").
The kernel's `entropy_init` follows the clock key:

- at the `rom` clock key there is no feed. It answers `false` and writes
  nothing, so the kernel boots unseeded (`SOS: random unseeded: no source`)
  and `random_api` waits for added entropy. The key says which case it is
  with `PLL_RUNNING`, which every clock key states and `entropy_init`
  reads.
- at `pll80`, `pll160` and `pll240` it opens the window of §1e, answers
  `true`, and the boot's seed is read through it. `entropy_boot_done` closes
  the window.

The emulator answers host randomness at the register whatever is written and
models none of the feed, so it shows the plumbing and nothing more: the
sequence's stores, the seed's path and two boots drawing differently.

### 1e. The window

ESP-IDF's `bootloader_random_enable` and `bootloader_random_disable`
(IDF/components/bootloader_support/src/bootloader_random_esp32.c, v5.4.1, the
`BOOTLOADER_BUILD` branches: plain DPORT stores, as this kernel has no driver
layer to count users) are `entropy_window_open` and `entropy_window_close` in
`kernel/lib.saw`. Every write reads the word first (`SET_PERI_REG_BITS` and
`SET_PERI_REG_MASK` do), so each leaves its register's other bits as the ROM
left them. They are plain stores: there is no analog-bus write on this part,
so no call into the mask ROM, no `sos_windowed_call` and no IRAM code. The
whole window runs from the kernel's flash code, which APB's constant 80 MHz
keeps valid under every PLL key; `check_esp32_clock_iram` has nothing of it to
hold, and the clock switch it does hold finishes before `entropy_init` runs.

ESP-IDF's bootloader opens the window after `bootloader_clock_configure` has
put the CPU on the PLL at 80 MHz (read IDF/components/bootloader_support/src/
esp32/bootloader_esp32.c:205 and 240; `CPU_CLK_FREQ_MHZ_BTLD`, IDF/components/
soc/esp32/include/soc/soc.h:160). `clock_init` has done the same by the time
`random_init` runs.

**Opening**, `entropy_window_open`. The first column is the line of
`bootloader_random_esp32.c`. Register addresses are the base plus the offset
of the header named (IDF/components/soc/esp32/register/soc/: `reg_base.h`
gives DPORT 0x3FF0_0000, RTC_CNTL 0x3FF4_8000, SENS 0x3FF4_8800, I2S0
0x3FF4_F000, SYSCON 0x3FF6_6000):

| IDF line | write | register (header line) |
|---|---|---|
| 26 | `DPORT_WIFI_CLK_EN_REG` set `DPORT_WIFI_CLK_RNG_EN`, bit 15 | 0x3FF0_00CC (dport_reg.h:1031, 1062) |
| 37 | `RTC_CNTL_TEST_MUX_REG` `DTEST_RTC` [31:30] = 2 | 0x3FF4_80A8 (rtc_cntl_reg.h:1754-1760) |
| 38 | `RTC_CNTL_TEST_MUX_REG` set `ENT_RTC`, bit 29 | rtc_cntl_reg.h:1763 |
| 39 | `SENS_SAR_START_FORCE_REG` set `SENS_SAR2_EN_TEST`, bit 4 | 0x3FF4_882C (sens_reg.h:203, 255) |
| 42 | `DPORT_PERIP_CLK_EN_REG` set `DPORT_I2S0_CLK_EN`, bit 4 | 0x3FF0_00C0 (dport_reg.h:934, 965) |
| 46 | `SENS_SAR_START_FORCE_REG` clear `SENS_ULP_CP_FORCE_START_TOP`, bit 8 | sens_reg.h:243 |
| 47 | `SENS_SAR_START_FORCE_REG` clear `SENS_ULP_CP_START_TOP`, bit 9 | sens_reg.h:237 |
| 53-56 | `SYSCON_SARADC_SAR2_PATT_TAB1..4_REG` = 0xADAD_ADAD | 0x3FF6_602C, 30, 34, 38 (syscon_reg.h:233, 241, 249, 257) |
| 57 | `SENS_SAR_MEAS_WAIT2_REG` `SENS_FORCE_XPD_SAR` [19:18] = 3 | 0x3FF4_880C (sens_reg.h:78, 87-90) |
| 58 | `SENS_SAR_READ_CTRL_REG` set `SENS_SAR1_DIG_FORCE`, bit 27 | 0x3FF4_8800 (sens_reg.h:11, 20) |
| 59 | `SENS_SAR_READ_CTRL2_REG` set `SENS_SAR2_DIG_FORCE`, bit 28 | 0x3FF4_8890 (sens_reg.h:762, 772) |
| 61 | `SYSCON_SARADC_CTRL_REG` set `SYSCON_SARADC_SAR2_MUX`, bit 2 | 0x3FF6_6010 (syscon_reg.h:66, 132) |
| 62 | `SYSCON_SARADC_CTRL_REG` `SAR_CLK_DIV` [14:7] = 4 | syscon_reg.h:107-110 |
| 63 | `SYSCON_SARADC_FSM_REG` `RSTB_WAIT` [7:0] = 8 | 0x3FF6_6018 (syscon_reg.h:175, 196-199) |
| 64 | `SYSCON_SARADC_FSM_REG` `START_WAIT` [23:16] = 10 | syscon_reg.h:184-187 |
| 65 | `SYSCON_SARADC_CTRL_REG` `WORK_MODE` [4:3] = 0 | syscon_reg.h:125-128 |
| 66 | `SYSCON_SARADC_CTRL_REG` set `SAR_SEL`, bit 5 | syscon_reg.h:119 |
| 67 | `SYSCON_SARADC_CTRL_REG` clear `DATA_SAR_SEL`, bit 25 | syscon_reg.h:77 |
| 68 | `I2S_SAMPLE_RATE_CONF_REG(0)` `RX_BCK_DIV_NUM` [11:6] = 20 | 0x3FF4_F0B0 (i2s_reg.h:1372, 1387-1390) |
| 69 | `SYSCON_SARADC_CTRL_REG` set `DATA_TO_I2S`, bit 26 | syscon_reg.h:70 |
| 71 | `I2S_CONF2_REG(0)` clear `I2S_CAMERA_EN`, bit 0 | 0x3FF4_F0A8 (i2s_reg.h:1290, 1335) |
| 72 | `I2S_CONF2_REG(0)` set `I2S_LCD_EN`, bit 5 | i2s_reg.h:1305 |
| 73 | `I2S_CONF2_REG(0)` set `I2S_DATA_ENABLE`, bit 4 | i2s_reg.h:1311 |
| 74 | `I2S_CONF2_REG(0)` set `I2S_DATA_ENABLE_TEST_EN`, bit 3 | i2s_reg.h:1317 |
| 75 | `I2S_CONF_REG(0)` set `I2S_RX_START`, bit 5 | 0x3FF4_F008 (i2s_reg.h:14, 95) |

The test pattern 0xAD per byte is channel 10 (`en_test`), 12 bits, 3 dB
(lines 49-52). Line 26 is the RNG's clock gate, which ESP-IDF's non-bootloader
build writes through `periph_module_enable`; the bootloader build used here
writes it directly.

**Closing**, `entropy_window_close`, `bootloader_random_disable`:

| IDF line | write |
|---|---|
| 82 | `I2S_CONF_REG(0)` clear `I2S_RX_START` |
| 83 | set `I2S_RX_RESET`, bit 1 (i2s_reg.h:119) |
| 84 | clear `I2S_RX_RESET` |
| 85-88 | `I2S_CONF2_REG(0)` clear `I2S_CAMERA_EN`, `I2S_LCD_EN`, `I2S_DATA_ENABLE_TEST_EN`, `I2S_DATA_ENABLE`, in that order |
| 92 | `DPORT_PERIP_CLK_EN_REG` clear `DPORT_I2S0_CLK_EN` |
| 98 | `SENS_SAR_READ_CTRL_REG` clear `SENS_SAR1_DIG_FORCE` |
| 99 | `SENS_SAR_READ_CTRL2_REG` clear `SENS_SAR2_DIG_FORCE` |
| 102 | `SENS_SAR_START_FORCE_REG` clear `SENS_SAR2_EN_TEST` |
| 103-104 | `SYSCON_SARADC_CTRL_REG` clear `SAR2_MUX`, `SAR_SEL` and `DATA_TO_I2S` in one store |
| 105 | `SENS_SAR_MEAS_WAIT2_REG` `SENS_FORCE_XPD_SAR` = 0 |
| 107 | `SYSCON_SARADC_FSM_REG` `START_WAIT` = 8 |
| 111 | `DPORT_PERIP_RST_EN_REG` (0x3FF0_00C4, dport_reg.h:970) set `DPORT_I2S0_RST`, bit 4 (dport_reg.h:1000) |
| 112 | the same bit cleared |
| 118 | `RTC_CNTL_TEST_MUX_REG` clear `ENT_RTC` |
| 119 | `RTC_CNTL_TEST_MUX_REG` `DTEST_RTC` = 0 |

**What the window leaves.** I2S0 stopped, reset and its clock gated; the SAR
ADC out of test mode and its power under FSM control (`FORCE_XPD_SAR` 0, as
ESP-IDF restores it); the RNG's clock gate set. A later I2S or ADC driver must
set `DPORT_I2S0_CLK_EN` itself and must not rely on any word the window set;
ESP-IDF says the same (IDF/components/bootloader_support/include/
bootloader_random.h:38-39: the disable must run before the RF subsystem, the
ADC or I2S is initialised). After the window
closes the register is the part's pseudo-random generator alone, so
`entropy_sample` answers `Pending` at no credit: the words are hashed into the
pool and credit nothing, and the generator is not reseeded until a caller adds
entropy.

**The window leaves the clocks alone.** APB's rate is `SYSCON_SYSCLK_CONF`
(+0x00) and the two tick dividers (+0x04, +0x08), the CPU's is `DPORT`'s
`CPU_PER_CONF` and `RTC_CNTL_CLK_CONF`, TIMG0's rate is its own `T0CONFIG`
prescaler and the console's is UART0's `CLKDIV`. No line above writes any
of them: the SYSCON words it writes begin at +0x10, the DPORT words are the
three gates and reset named, and the read-modify-write on each leaves every
other bit of its word as found, so UART0's and TIMG0's gates (bits 2 and 13 of
`PERIP_CLK_EN`) are not touched. The `entropy_probe_pll80` case reads the
seven words of those registers before `entropy_init` and after
`entropy_boot_done` and prints `clock words unchanged=1` only if none moved;
its mutant, a window that stores to UART0's divisor, is red.

**Pacing and credit.** A sample folds (XORs) every read taken, and is
credited 4 bits at most once per `E32_SAMPLE_GAP_NS`, 64,000 ns, on TIMG0
(`timer_now_ns`), while the window is open. The pace is ESP-IDF's tested rate
for this part's bootloader fill: one word each `RNG_CPU_WAIT_CYCLE_NUM` = 80
* 32 * 2 CPU cycles (read IDF/components/bootloader_support/src/
bootloader_random.c:35, "extra factor of 2 is precautionary"). The bootloader
runs the CPU at 80 MHz (`CPU_CLK_FREQ_MHZ_BTLD`), so the count is 64 us. The
comment at the read (bootloader_random.c:66-67) puts the source at one bit of
entropy per 40 APB cycles, which it equates to 80 CPU cycles, a 160 MHz CPU;
read at 80 MHz the same count is twice as long, and this kernel takes that
slower reading, 64 us. The pace is a time and not a cycle count, since the
source accrues per APB cycle and APB is 80 MHz under every PLL key. The
credit, 4 bits a paced word, is a margin of this design, the S3's
(`hal/xtensa-esp32s3/ABI.md` §20), and not a measurement: nothing can measure
a rate from a conditioned register, and only the part shows whether the writes
enable a source. A read sooner than the gap after the last credited one is
`Pending`, its fold still mixed; with `wait` the sample reads on, folding,
until the gap has passed, so every sample of the boot's seed is credited. The
seed takes 64 words at 4 bits (256 bits), about 4 ms. `esp_random`'s 16 APB
cycles (hw_random.c:43) is the radio's rate, with WiFi or Bluetooth running,
and is not this source's.

**`entropy_found()`** answers the five words `entropy_init` found before its
first write: `DPORT_WIFI_CLK_EN`, `DPORT_PERIP_CLK_EN`, `DPORT_PERIP_RST_EN`,
`RTC_CNTL_TEST_MUX` and `SYSCON_SARADC_CTRL`, read at every clock key
including `rom`. The shipping kernel prints none; board stage E8 prints them.
They say what the ROM's direct boot leaves: whether I2S0 is clocked or held in
reset and whether the SAR's test mux is off. The kernel credits what it
writes, whatever they were.

**What the emulator shows.** The emulator reads each of the window's registers
as 0 and keeps nothing written, so a store is `value` over a 0 read. The
runner holds the run's device stores to the two sequences above, in order, with
the source line of each beside it in the runner (`E32_WINDOW_OPEN_STORES`,
`E32_WINDOW_CLOSE_STORES`), and at `rom` holds the kernel to no store to any
of those addresses. `RNG_DATA_REG` answers host randomness, so two boots draw
differently (`random_boots_differ_pll80`) whatever the window did. It shows
nothing of whether the writes enable a source, whether 4 bits a word is a fair
credit, or whether the part's register is pseudo-random with the window
absent. Board stage E8 asks the part.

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
| 0x180000 | DBUS 0x3F58_0000 | the child slots, each its image's length in 64 KiB pages |
| 0x200000 | DBUS 0x3F60_0000 | `.drom`, read-only data and the region table |

`KTEXT_FLASH` is 64 KiB-aligned and leaves room for the esptool image; the
builder refuses an image whose esptool image reaches it. A process's code
runs in place at its slot's instruction-window address and its read-only data
is read in place at the data-window one. The slots divide `board.toml`'s
`[flash] slots` range (0x18_0000 for 512 KiB) in the image's child order, each
as long as its image rounded up to `page`, the flash MMU's 64 KiB; the board
has no instruction cache the builder staggers for. An image whose slots do not
fit the range is refused, naming the children, their sizes and the range
(`tools/sosimage/src/layout.saw`).

One cache serves instructions and data on each core (read `soc_caps.h`), so a
process's rodata reads and the kernel's reads of images evict code lines; its
geometry and line fill are the part's (section 7, E5, E6); nothing in the
emulator models them.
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
hand-made instruction is on the Flat tier. Processes are built for this
core too: the image builder gives Blade the profile's `--target-cpu esp32` and
`--target-features -dfpaccel`, which replace the manifest's CPU and follow the
manifest's own features (a windowed package keeps `+windowed`), and refuses a
manifest whose own `target-cpu` is another; the runner shows the CPU reached
the compiler from the IR Blade leaves beside each process image. The
disassembly check stays as the guard on the code.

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

Source 0 (`ETS_WIFI_MAC_INTR_SOURCE`) is a line like any other: `irq_line_valid`
takes it, and the claim and the poll answer it when it fires. "No line" is
`IRQ_NONE`, `xtcore`'s 0xFF, above every source (this matrix has 69), which
the harness kernels print as `0x000000ff`; `irq_line_zero` holds the
validity.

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

### 5d. The report of a claim that finds no line

An interrupt taken that `irq_claim` cannot name as the timer or a routed
device line is the kernel's "SOS: spurious interrupt" (the first only). The
`spurious` profile key (`--prof spurious`, `xtprof`'s third value) builds the
image against the facade `hal/xtensa-esp32-spurious/`, which is this HAL under
the name `e32hal` with one claim of its own: the board's, and the first time
it answers `IRQ_NONE`, one line written straight to the console's FIFO:

```
SOS-E32: spurious claim: INTERRUPT=0x.. INTENABLE=0x.. PS.INTLEVEL=0x..
  CCOMPARE0=0x.. CCOUNT=0x.. early=N early_takes=N
  int N level=L type=T srcs S[ raw=0x.. st=0x.. ena=0x..] ...
  uart0[ raw=0x.. st=0x.. ena=0x..]
```

(one line; wrapped here). INTERRUPT is read before the claim, so it shows the
bits as the vector found them; every interrupt the kernel enables enters at
the one level-1 vector, so it is INTERRUPT that says which was taken. For
each set bit, `int` gives its number, level and type from the core's
configuration (`L` level-triggered, `E` edge, `T` timer, `S` software, `P`
profiling, `N` non-maskable), and `srcs` each matrix source whose map register
holds that number, with UART0's or TIMG0's raw, status and enable words after
its number. CPU interrupt 6, which unrouted sources park on, lists none. A
`uart0[...]` follows whatever is routed. `early=1` says this very claim took
an early timer interrupt (`early_take`); the claim answers `IRQ_TIMER` for it
(section 6d), so a report that says it is a bug of this HAL's. `early_takes`
counts them since boot.

What each reading says: a bit in INTERRUPT with INTENABLE clear, or with no
source after `srcs`, is a CPU interrupt left raised that the kernel does not
own (the ROM's, or an edge latch); a bit 6 with `early=0` is a comparator
match nothing programmed; UART0's `raw` with
the TX-done or TX-FIFO-empty bit up (bits 14 and 1) and a `st` of 0 is the
console raising an interrupt nothing enabled; a source with its `st` set and
`ena` clear is a level the kernel masked and that was not cleared at the
device.

The facade is mapped for that key alone: every other image's `hal` is the
board's, byte for byte. `spurious_claim` raises a software interrupt nothing
is routed to and claims twice; `spurious_quiet` is the same kernel at the
default key.

## 6. The timer

### 6a. The clock: TIMG0 timer 0

The clock is TIMG0 timer 0 (base 0x3FF5_F000), counting with no alarm. The
config word is written whole, `EN | INCREASE | prescaler << 13`, with
AUTORELOAD, both interrupt enables and ALARM_EN 0: the reset value has
AUTORELOAD set, which would reload the counter if an alarm ever fired. A read
writes `T0UPDATE` (+0x0C, bit 31), waits for bit 31 to read 0 and reads `T0LO`
(+0x04) and `T0HI` (+0x08), the register being in another clock domain. The
emulator reads `T0UPDATE` as 0, so the wait passes at once there; the bit clears
on the part: the handshake takes one poll (section 7, E2). The count is 64 bits
at the key's rate, 20 MHz at every key (a prescaler of 2 at `rom`'s 40 MHz APB,
4 at a PLL key's 80 MHz), which does not wrap. The counter starts in
`clock_init` (a PLL key starts it itself, to measure the CPU against it, with
the same word), or at the first read of a kernel entry that does not call it.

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

`irq_claim` answers `IRQ_TIMER` for an early take as it does for a due one.
The comparator's interrupt is the timer's, and the kernel's timer service
asks the clock for what is due (nothing, for an early one) and programs the
next deadline, as the S3's does for any take of its comparator. Answering
`IRQ_NONE` for it was counted and reported by the kernel as a spurious
interrupt.

CCOMPARE0 is written before CPU interrupt 6 is enabled (`intc_init`). CCOMPARE0
and CCOUNT both start at 0, so the part latches a match at reset, and its
pending bit stays until CCOMPARE0 is written. CCOMPARE1 and 2 (CPU interrupts
15 and 16) latch the same match and are never enabled, so they are left.

`wait_for_irq` does not sleep while the deadline has passed, so a past
deadline is not slept on, with the arm loop above.

CCOUNT runs during `waiti` on the part: `timer_tick` took its four ticks
there (section 7, E2).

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

**E2, `timer_tick`, `umode_syscall`, `external_irq`, `timer_rates`.** Each ends
`halt pass`: CCOMPARE0's four ticks, the user vector's syscall, UART0's line
(source 34) through the matrix, and the rates. Over a spin of 20 million CCOUNT
cycles TIMG0 counted 9,999,853: 2000 cycles per 1000 counts, the key's
`CYCLES_PER_COUNT` of 2, and CCOUNT runs at 40 MHz at `rom`. Armed far ahead,
CCOMPARE0 raised bit 6 about 9,260 cycles (4,640 counts) after the arming call
began, none timing out. `timer_rates`' arming span, the call with the test's own
arithmetic around it, took 15,058 CCOUNT cycles the first time and 8,100 to
8,160 each time after: about 0.2 ms warm and 0.38 ms cold at 40 MHz. Of the
warm span, about 4,100 cycles were `timer_set_deadline_ns` itself
(`timer_arm_stamps` on the part, below) and about 4,000 the test's arithmetic,
which stays. Timed alone and warm, the call's parts
are small: one `timer_now_ns` 135 cycles (its T0UPDATE handshake 57, one poll),
`lead_cycles` 38 and `arm` 71, a few hundred cycles together. `ns_to_counts`
timed 33 there, but that copy's input was a constant the compiler folded.

The rest of the warm call is the 64-bit division in `ns_to_counts`: the
deadline in nanoseconds over `NS_PER_COUNT`. The compiler cannot fold it for a
variable deadline, and it becomes `__udivdi3`, which the runtime does a word at
a time over the core's 32-bit divide (a divisor under 65,536 in 16-bit digits).
A helper that divides one bit at a time, 64 shift-and-subtract steps of about
forty instructions, costs the `counts` stage about 3,830 of the call's 4,115
warm cycles on the part, at `rom` and at `pll80` alike (instructions cost the
same at every clock key, E10). No wait on the bus or the latch is in the
stage. The HAL's own functions stamped behind the `stamps` profile key
(`timer_arm_stamps`, which reads CCOUNT at each stage of
`timer_set_deadline_ns` and TIMG0's count outside them) show the stages: on
the emulator's instruction-counted clock `counts` 93 of a 277 total, `now` 55,
`lead` 13, `arm` 100. On the part, warm calls (1 to 5) measure `counts` 139 and
a total of 426; a long division written out in 16-bit digits over the same
divide measured 207 to 212 and 496 to 501, so the helper is used. The first
call, cold, fetches the helper's code from flash: `counts` 4,866 with the
helper, 2,100 with the written-out division; that is paid once, and the warm
figure is what each tick pays. `timer_counts` holds its rounding to the 64-bit
division's over the rule's edges and pseudo-random times. The rounding's sum
adds the count's length less one, so a deadline of exactly `UInt64.max - 49` ns,
which the saturating guard passes, no longer overflows it. A deadline nearer
than the arming takes is due before the first wait, so `timer_far` sets its
deadline 4 milliseconds ahead. On the part it passes: 94 early interrupts, each
delivering nothing, before the clock reached the deadline.

**E3, `root_server_boot`, `image_held`.** Processes run in place from their
slots, with their read-only data read through the data window.

**E11, `root_server_boot` and `random_api` at `--prof spurious`.** Each
image handed the console to a process and printed `SOS: spurious interrupt`
once, right after `SOS: console handover`; the emulator never did. Two boots of
each printed the report (section 5d), `root_server_boot`'s being:

```
SOS-E32: spurious claim: INTERRUPT=0x00018040 INTENABLE=0x00000040
PS.INTLEVEL=0x0000000f CCOMPARE0=0x401bc4bf CCOUNT=0x0020315b early=1
early_takes=1 int 6 level=1 type=T int 15 level=3 type=T srcs int 16 level=5
type=T srcs uart0[ raw=0x00007002 st=0x00000000 ena=0x00000001]
```

(one line). Bit 6 only is enabled and was taken early, so it is the reset-time
match: CCOMPARE0 and CCOUNT both start at 0, and the pending bit survived
until the first unmask. CCOMPARE1 and 2 (bits 15 and 16) show the same latch,
never enabled. UART0's `raw` has bits 1, 12, 13 and 14 up with `st` 0, nothing
the kernel enabled, so the console was not the source. The claim answered
`IRQ_NONE` for the early take (CCOMPARE0 is CCOUNT + 2^30 less the arming's
cycles, the as-far-off arming), which the kernel reports once. Both causes are
fixed (section 6d); the emulator latches no match at reset, so
`timer_init_armed` holds the write and the board run holds the bit.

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
shows the fill. **CCOUNT does count the stall of an instruction fetch's fill:**
the arming call (E2) takes about 7,000 cycles more cold than warm at the
crystal, and at the PLL keys 6.3k, 13.2k and 19.8k more, a gap that grows with
the clock and is the same 80 us at each (E10). The slow loads of a cold sweep
fell at byte offsets 0, 32, ... 224: the cache's lines are 32 bytes. The ways
rows give 2 ways of 16 KiB, a way size of 16384 bytes.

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

**E10, the PLL keys** (`boot`, `timer_tick_pllN`, `timer_rates_pllN`,
`timer_far_pllN` and `console_burst` at `pll80`, `pll160` and `pll240`). Every
image runs to its halt line at every key. The key's line, from `boot`:

    clk_conf=0x00003210->0x08003210 options0=0x1c492000->0x1c492000
    clkdiv=0x0030015b->0x007002b6 bbpll lref=0x00 dcur=0xc6 lock=0x01 cal=0x00

at all three, with `cpu_per` 0 to 0, 1 and 2, `dig_dbias` 4 to 4, 4 and 7 (this
part's `VOL_LEVEL_HP_INV` is 0, so level 7), `div` 0x20, 0x20 and 0x1c, and
`cycles_per_1000_counts` 3999, 8000 and 12000 at `pll80`, `pll160` and
`pll240`. The sequence of section 1c runs as
written, and the console is at 115200 after each switch: `console_burst` prints
128 of 128 lines and `done bytes=4096` at every key.

`timer_rates`: over a spin of 20 million CCOUNT cycles, 3999, 8000 and 12000
cycles per 1000 counts, the keys' 4, 8 and 12. The arming call, attempt 0
(cold) and attempt 1 (warm): 14,455 and 8,163 cycles at `pll80`, 21,332 and
8,145 at `pll160`, 27,935 and 8,180 at `pll240`. Warm, one `timer_now_ns` takes
135, 147 and 156 cycles and `arm` 71, 71 and 69. The warm arming cost is the
same at every clock, so it is CPU work and not a wait; the cold-minus-warm gap
is 6,292, 13,187 and 19,755 cycles, 79, 82 and 82 microseconds, so it is the
flash's time to fill the lines the call fetches, and CCOUNT counts it (E5). At
the crystal the gap was about 6,900 cycles, 170 microseconds, with the flash at
20 MHz (E2).

`timer_far`: the arming took 10,391, 16,620 and 23,898 cycles, with 121, 133
and 138 early takes, the deadline never due before the first wait, and the
clock at or past it at delivery. `timer_tick` took its four ticks at every key.

What holds each part of the switch. The `clock_stop_*` cases make each stop
under the emulator, each by a harness key (`keys/clock-test-bad-ratio`,
`-bad-speed`, `-slow-found`, `-slow-bbpll`, `-slow-final`): a count stated as 8
cycles at 80 MHz, a speed of 120 MHz, and no polls of the first, second or
third wait for a slow-clock cycle. The `clock_iram_*` cases hold
`check_esp32_clock_iram` to a fixture of each slip, the linked image's
symbols, the switch's and the windowed-call stub's, included. **The 240 MHz
voltage is held by the board run alone:** `dig_dbias` reads 4 to 7 on the
DevKit (this part's `VOL_LEVEL_HP_INV` is 0), and the emulator's `RTC_CNTL_REG`
reads zero, so no case holds the value `sos_clock_pll` writes there.

## Counters from a process

The ESP32 run the Flat tier (spec §5b.1), which claims no protection from a
process. `CCOUNT` is readable from a process, and nothing is done to stop it:
the clock capability (spec §2.6) is a promise of the isolated tiers only, and
this board makes no such promise.
