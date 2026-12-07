// SOS Xtensa kernel HAL, native half: the ESP32's PLL clock keys' switch.
//
// `sos_clock_pll` moves the CPU from the 40 MHz crystal onto the BBPLL at
// 80, 160 or 240 MHz as ESP-IDF's `rtc_clk_init` and
// `rtc_clk_cpu_freq_set_config` do, and puts UART0's divisor right for the
// new APB clock before anything is printed. The Saw clock keys
// (`keys/clock-pll*`, `keys/clock-common`) call it and print what it left.
// `../ABI.md` §1c has the sequence, the source of each step and what the part
// has shown of it.
//
// "IDF/" below is ESP-IDF v5.4.1's components/ directory, and each citation is
// a file and its lines; the registers' names are the headers' own.
//
// C because the whole of it must run without one instruction fetched through
// the flash cache: the flash's clock is APB's, and APB changes under it. ESP-
// IDF runs these functions from IRAM for the same reason. The rules are the
// ones the S3's PSRAM command layer keeps (`hal/xtensa-esp32s3/kernel/
// mspi.c`):
//   1. every function is in `.text.iram`, so its code and its literal pool
//      (`.literal.iram`) are copied to IRAM with the vectors (`esp32.ld`);
//   2. no `const` data, no string, no switch dense enough for a jump table,
//      no division and no 64-bit arithmetic: a table or a library routine
//      would be read through the cache;
//   3. no call out of this file but the windowed-call stub, which is IRAM
//      too, and through it the mask ROM, whose code is in neither the flash
//      nor the cache. The delays spin on CCOUNT here instead of calling the
//      ROM's `ets_delay_us`: a delay is then the code's own, in the CPU
//      speed it passes, and needs no windowed call and no ROM variable.
//
// The runner holds the object to these rules, and every linked image's symbols
// to IRAM (`check_esp32_clock_iram`; the `clock_iram_*` cases run it on a
// fixture of each slip).
//
// The section is not kept: an image whose clock key writes nothing does not
// reference it, so the link drops it and the image is the bytes it would be
// without it.
//
// Built call0 with no FPU (`-windowed`, `-fp`, `-dfpaccel`), as the whole
// kernel is.

typedef unsigned int u32;

#define IRAM __attribute__((section(".text.iram")))

// The windowed-call stub (`hal/xtensa-common/kernel/trap.S`): it calls a mask
// ROM function, which is windowed code, from this call0 kernel.
extern u32 sos_windowed_call(u32 fn, u32 a, u32 b, u32 c, u32 d, u32 e, u32 f);

#define REG(addr) (*(volatile u32 *)(addr))

// ---- the registers --------------------------------------------------------

// RTC_CNTL, at 0x3ff48000 (IDF/soc/esp32/register/soc/reg_base.h:21): its
// OPTIONS0 at +0x00, CLK_CONF at +0x70 and RTC_CNTL_REG at +0x7c
// (rtc_cntl_reg.h:10, 863, 1057).
#define RTC_OPTIONS0            0x3FF48000u
#define RTC_CLK_CONF            0x3FF48070u
#define RTC_CNTL_REG            0x3FF4807Cu

// OPTIONS0's bits (rtc_cntl_reg.h:91, 139, 151, 163): BIAS_I2C_FORCE_PD
// [18], BBPLL_FORCE_PD [10], BBPLL_I2C_FORCE_PD [8], BB_I2C_FORCE_PD [6].
#define BIAS_I2C_FORCE_PD       (1u << 18)
#define BBPLL_POWER_DOWN        ((1u << 10) | (1u << 8) | (1u << 6))

// CLK_CONF's ANA_CLK_RTC_SEL [31:30], 0 the 150 kHz slow clock, and
// SOC_CLK_SEL [28:27], 0 the crystal and 1 the PLL (rtc_cntl_reg.h:866,
// 878-881).
#define RTC_SLOW_SEL_SHIFT      30
#define RTC_SLOW_SEL_MASK       0x3u
#define SOC_CLK_SEL_SHIFT       27
#define SOC_CLK_SEL_MASK        0x3u
#define SOC_CLK_SEL_XTAL        0u
#define SOC_CLK_SEL_PLL         1u

// RTC_CNTL_REG's DIG_DBIAS_WAK, [13:11] (rtc_cntl_reg.h:1104-1107), and the
// voltages IDF names by it (rtc_cntl_reg.h:1129, 1132): 1V10 is 4 and 1V25 is
// 7. IDF's choice of one for each speed is IDF/esp_hw_support/port/esp32/
// include/soc/rtc.h:72-79.
#define DIG_DBIAS_SHIFT         11
#define DIG_DBIAS_MASK          0x7u
#define DBIAS_1V10              4u
#define DBIAS_1V25              7u

// DPORT's CPU_PER_CONF, at 0x3ff00000 + 0x3c (dport_reg.h:154): CPUPERIOD_SEL
// is [1:0], and IDF writes the whole word (hal/esp32/include/hal/
// clk_tree_ll.h:591-607).
#define DPORT_CPU_PER_CONF      0x3FF0003Cu

// SYSCON, at 0x3ff66000 (reg_base.h:50): SYSCLK_CONF at +0x0 with PRE_DIV_CNT
// [9:0], and the two tick dividers at +0x4 and +0x8 (syscon_reg.h:10, 37, 42,
// 50).
#define SYSCON_SYSCLK_CONF      0x3FF66000u
#define SYSCON_XTAL_TICK_CONF   0x3FF66004u
#define SYSCON_PLL_TICK_CONF    0x3FF66008u
#define PRE_DIV_CNT_MASK        0x3FFu

// The analog bus's enables (IDF/soc/esp32/include/soc/regi2c_defs.h:12-18):
// bits [17:8] of ANA_CONFIG each hold one block's bus off, [17] is the
// BBPLL's and [14] the APLL's.
#define ANA_CONFIG              0x6000E044u
#define ANA_CONFIG_SHIFT        8
#define ANA_CONFIG_ALL          0x3FFu
#define ANA_CONFIG_BBPLL        (1u << 17)
#define ANA_CONFIG_APLL         (1u << 14)

// TIMG0's RTC calibration word, at +0x68 of 0x3ff5f000 (timer_group_reg.h:
// 356-383): START [31], MAX [30:16], RDY [15], CLK_SEL [14:13] and
// START_CYCLING [12].
#define TIMG0_RTCCALICFG        0x3FF5F068u
#define CALI_START              (1u << 31)
#define CALI_MAX_SHIFT          16
#define CALI_MAX_MASK           0x7FFFu
#define CALI_RDY                (1u << 15)
#define CALI_CLK_SEL_SHIFT      13
#define CALI_CLK_SEL_MASK       0x3u
#define CALI_START_CYCLING      (1u << 12)

// EFUSE_BLK0_RDATA5, whose RD_VOL_LEVEL_HP_INV [23:22] is the digital
// voltage level the part needs at 240 MHz, inverted: 0 is level 7 and 3 is
// level 4 (efuse_reg.h:221, 262-269; IDF/hal/esp32/include/hal/efuse_ll.h:
// 152-155).
#define EFUSE_BLK0_RDATA5       0x3FF5A014u
#define VOL_LEVEL_HP_INV_SHIFT  22
#define VOL_LEVEL_HP_INV_MASK   0x3u

// UART0, at 0x3ff40000: CLKDIV at +0x14 and STATUS at +0x1c with TXFIFO_CNT
// [23:16] and ST_UTX_OUT [27:24] (uart_reg.h:517, 546-579).
#define UART0_CLKDIV            0x3FF40014u
#define UART0_STATUS            0x3FF4001Cu
#define TXFIFO_CNT_SHIFT        16
#define TXFIFO_CNT_MASK         0xFFu
#define ST_UTX_OUT_SHIFT        24
#define ST_UTX_OUT_MASK         0xFu

// The mask ROM's analog-bus writer, `rom_i2c_writeReg(block, host, reg,
// data)` (IDF/esp_rom/esp32/ld/esp32.rom.ld:1172), which is what IDF's
// REGI2C_WRITE calls on this chip (IDF/esp_hw_support/include/esp_private/
// regi2c_ctrl.h:19-32, IDF/esp_rom/esp32/ld/esp32.rom.api.ld:61).
#define ROM_I2C_WRITE_REG       0x400041A4u

// The ROM's `g_ticks_per_us_pro` (IDF/esp_rom/esp32/ld/esp32.rom.ld:1362), the
// PRO CPU's CPU frequency in MHz, which the ROM's delays scale by.
#define ROM_TICKS_PER_US_PRO    0x3FFE01E0u

// The BBPLL's block and host on the analog bus, and the registers written
// (soc/esp32/include/soc/regi2c_bbpll.h:18-19, 21, 29, 57, 61, 65, 81, 149,
// 169, 193, 197).
#define I2C_BBPLL               0x66u
#define I2C_BBPLL_HOSTID        4u
#define BBPLL_IR_CAL_DELAY      0u
#define BBPLL_IR_CAL_EXT_CAP    1u
#define BBPLL_OC_LREF           2u
#define BBPLL_OC_DIV_7_0        3u
#define BBPLL_OC_ENB_FCAL       4u
#define BBPLL_OC_DCUR           5u
#define BBPLL_BBADC_DSMP        9u
#define BBPLL_OC_ENB_VCON       10u
#define BBPLL_ENDIV5            11u
#define BBPLL_BBADC_CAL_7_0     12u

// The BBPLL's reset configuration, which `clk_ll_bbpll_enable` writes
// (clk_tree_ll.h:37-42, 116-127), and its 320 and 480 MHz settings for the
// 40 MHz crystal, which `clk_ll_bbpll_set_config` writes (clk_tree_ll.h:
// 44-48, 443-536). Each register is written whole, as REGI2C_WRITE does.
// For the crystal LREF's word (lref 0, div10_8 0, div_ref 0) is 0 at either
// frequency, the divider's low byte is 32 for 320 MHz and 28 for 480 MHz, and
// the current word is bw 3 << 6 | dcur 6.
#define BBPLL_RESET_IR_CAL_DELAY    0x18u
#define BBPLL_RESET_IR_CAL_EXT_CAP  0x20u
#define BBPLL_RESET_OC_ENB_FCAL     0x9Au
#define BBPLL_RESET_OC_ENB_VCON     0x00u
#define BBPLL_RESET_BBADC_CAL_7_0   0x00u
#define BBPLL_ENDIV5_320M           0x43u
#define BBPLL_BBADC_DSMP_320M       0x84u
#define BBPLL_ENDIV5_480M           0xC3u
#define BBPLL_BBADC_DSMP_480M       0x74u
#define BBPLL_OC_LREF_40M           0x00u
#define BBPLL_OC_DIV_7_0_320M       32u
#define BBPLL_OC_DIV_7_0_480M       28u
#define BBPLL_OC_DCUR_40M           ((3u << 6) | 6u)

// IDF's delays, in microseconds (IDF/esp_hw_support/port/esp32/include/soc/
// rtc.h:58-60).
#define DELAY_PLL_DBIAS_RAISE_US    3u
#define DELAY_PLL_ENABLE_150K_US    80u
#define DELAY_PLL_ENABLE_32K_US     160u

// What the switch starts from: the crystal, 40 MHz, which is also what the
// ROM leaves APB at.
#define XTAL_MHZ                    40u

// Bounds this code puts on IDF's two unbounded waits, so that a part that
// never answers ends in a stop and not a hang. The UART drains 128 bytes at
// 115200 in 11 ms, and the bound is 2^24 polls of its status word, far past
// it. The wait for a slow-clock cycle polls with a 1 us delay, as IDF does,
// and one cycle of the 150 kHz clock is under 7 us.
#define DRAIN_POLLS                 (1u << 24)
#define SLOW_CYCLE_POLLS            100000u

// What a slow-cycle wait polls when a harness asks it to give no poll at all
// (`bad_wait`), so that it reports a cycle that never came.
#define NO_POLLS                    0u

// What `sos_clock_pll` answers: 0 for the switch made, or why it stopped.
#define CLOCK_OK                    0u
#define CLOCK_SLOW_CYCLE_TIMEOUT    1u
#define CLOCK_BAD_SPEED             2u

// ---- helpers --------------------------------------------------------------

static IRAM u32 ccount(void) {
    u32 value;
    __asm__ volatile("rsr %0, ccount" : "=a"(value));
    return value;
}

// Spin `us` microseconds on a CPU that runs at `mhz`, by CCOUNT, which counts
// the CPU's cycles.
static IRAM void delay_us(u32 us, u32 mhz) {
    u32 start = ccount();
    u32 cycles = us * mhz;
    while ((ccount() - start) < cycles) {
    }
}

static IRAM void set_field(u32 addr, u32 mask, u32 shift, u32 value) {
    REG(addr) = (REG(addr) & ~(mask << shift)) | ((value & mask) << shift);
}

static IRAM void i2c_write(u32 reg, u32 data) {
    sos_windowed_call(ROM_I2C_WRITE_REG, I2C_BBPLL, I2C_BBPLL_HOSTID, reg,
                      data, 0, 0);
}

// `rtc_clk_wait_for_slow_cycle` (IDF/esp_hw_support/port/esp32/rtc_time.c:
// 164-184): ask TIMG0's calibration for zero slow-clock cycles, which it
// answers on the nearest cycle of the RTC's slow clock, so that a write to an
// RTC register is known to have crossed into that domain. Answers whether the
// cycle came within `max_polls` polls.
static IRAM u32 wait_slow_cycle(u32 mhz, u32 max_polls) {
    REG(TIMG0_RTCCALICFG) &= ~(CALI_START_CYCLING | CALI_START);
    REG(TIMG0_RTCCALICFG) &= ~CALI_RDY;
    set_field(TIMG0_RTCCALICFG, CALI_CLK_SEL_MASK, CALI_CLK_SEL_SHIFT, 0);
    set_field(TIMG0_RTCCALICFG, CALI_MAX_MASK, CALI_MAX_SHIFT, 0);
    REG(TIMG0_RTCCALICFG) |= CALI_START;
    delay_us(1, mhz);
    for (u32 polls = 0; polls < max_polls; polls++) {
        if ((REG(TIMG0_RTCCALICFG) & CALI_RDY) != 0) {
            return CLOCK_OK;
        }
        delay_us(1, mhz);
    }
    return CLOCK_SLOW_CYCLE_TIMEOUT;
}

// `esp_rom_output_tx_wait_idle(0)`, as `rtc_clk_init` calls it before the
// switch (rtc_clk_init.c:100): the transmit FIFO empty and the transmitter
// idle, so no byte is half sent when the divisor changes. The bound makes a
// UART that never drains cost its polls and no more.
static IRAM void uart_drain(void) {
    for (u32 polls = 0; polls < DRAIN_POLLS; polls++) {
        u32 status = REG(UART0_STATUS);
        u32 fifo = (status >> TXFIFO_CNT_SHIFT) & TXFIFO_CNT_MASK;
        u32 out = (status >> ST_UTX_OUT_SHIFT) & ST_UTX_OUT_MASK;
        if (fifo == 0 && out == 0) {
            return;
        }
    }
}

// `rtc_clk_cpu_freq_to_xtal(40, 1)` (rtc_clk.c:363-376), for a CPU found on
// another source: the divider from the crystal to APB at 1 (PRE_DIV_CNT 0,
// clk_tree_ll.h:635-639), the reference tick for a 40 MHz APB
// (clk_tree_ll.h:679-703), the source (clk_tree_ll.h:543-562) and the voltage
// for the crystal. `clkdiv` is UART0's divisor for the 40 MHz APB the console
// is then on. The ROM's ticks per microsecond are set as IDF's
// `esp_rom_set_cpu_ticks_per_us` does (IDF/esp_rom/patches/esp_rom_sys.c:
// 95-107, the PRO CPU's word only: the APP CPU is held in reset), so the
// ROM's own delays, which the BBPLL's reads after the switch make, are right.
// The RTC's stored APB frequency (`rtc_clk_apb_freq_update`) is a word only
// the ROM's boot code reads, and is not written.
static IRAM void cpu_to_xtal(u32 clkdiv) {
    REG(ROM_TICKS_PER_US_PRO) = XTAL_MHZ;
    set_field(SYSCON_SYSCLK_CONF, PRE_DIV_CNT_MASK, 0, 0);
    REG(SYSCON_XTAL_TICK_CONF) = XTAL_MHZ - 1;
    set_field(RTC_CLK_CONF, SOC_CLK_SEL_MASK, SOC_CLK_SEL_SHIFT,
              SOC_CLK_SEL_XTAL);
    REG(UART0_CLKDIV) = clkdiv;
    set_field(RTC_CNTL_REG, DIG_DBIAS_MASK, DIG_DBIAS_SHIFT, DBIAS_1V10);
}

// `rtc_clk_bbpll_enable` (rtc_clk.c:335-339), which is `clk_ll_i2c_pu` and
// `clk_ll_bbpll_enable` (clk_tree_ll.h:100-103, 116-127): the bias bus and the
// BBPLL powered, then the BBPLL's registers back at their reset values.
static IRAM void bbpll_enable(void) {
    REG(RTC_OPTIONS0) &= ~BIAS_I2C_FORCE_PD;
    REG(RTC_OPTIONS0) &= ~BBPLL_POWER_DOWN;
    i2c_write(BBPLL_IR_CAL_DELAY, BBPLL_RESET_IR_CAL_DELAY);
    i2c_write(BBPLL_IR_CAL_EXT_CAP, BBPLL_RESET_IR_CAL_EXT_CAP);
    i2c_write(BBPLL_OC_ENB_FCAL, BBPLL_RESET_OC_ENB_FCAL);
    i2c_write(BBPLL_OC_ENB_VCON, BBPLL_RESET_OC_ENB_VCON);
    i2c_write(BBPLL_BBADC_CAL_7_0, BBPLL_RESET_BBADC_CAL_7_0);
}

// `rtc_clk_bbpll_configure(40, pll_mhz)` (rtc_clk.c:341-356): the digital
// voltage first (1V10 for 320 MHz, `dbias_480` and a 3 us wait for 480 MHz),
// then the BBPLL's settings for the crystal, then the wait for the PLL to come
// up: 80 us when the RTC's slow clock is the 150 kHz oscillator and 160 us
// otherwise. The CPU is on the crystal throughout.
static IRAM void bbpll_configure(u32 pll_mhz, u32 dbias_480) {
    if (pll_mhz == 320) {
        set_field(RTC_CNTL_REG, DIG_DBIAS_MASK, DIG_DBIAS_SHIFT, DBIAS_1V10);
        i2c_write(BBPLL_ENDIV5, BBPLL_ENDIV5_320M);
        i2c_write(BBPLL_BBADC_DSMP, BBPLL_BBADC_DSMP_320M);
    } else {
        set_field(RTC_CNTL_REG, DIG_DBIAS_MASK, DIG_DBIAS_SHIFT, dbias_480);
        delay_us(DELAY_PLL_DBIAS_RAISE_US, XTAL_MHZ);
        i2c_write(BBPLL_ENDIV5, BBPLL_ENDIV5_480M);
        i2c_write(BBPLL_BBADC_DSMP, BBPLL_BBADC_DSMP_480M);
    }
    i2c_write(BBPLL_OC_LREF, BBPLL_OC_LREF_40M);
    i2c_write(BBPLL_OC_DIV_7_0,
              pll_mhz == 320 ? BBPLL_OC_DIV_7_0_320M : BBPLL_OC_DIV_7_0_480M);
    i2c_write(BBPLL_OC_DCUR, BBPLL_OC_DCUR_40M);
    u32 slow = (REG(RTC_CLK_CONF) >> RTC_SLOW_SEL_SHIFT) & RTC_SLOW_SEL_MASK;
    delay_us(slow == 0 ? DELAY_PLL_ENABLE_150K_US : DELAY_PLL_ENABLE_32K_US,
             XTAL_MHZ);
}

// ---- the switch -----------------------------------------------------------

// Move the CPU onto the BBPLL at `mhz` (80, 160 or 240) and UART0's divisor to
// `clkdiv_pll` as it moves. `clkdiv_xtal` is the divisor for the crystal's
// APB, which a CPU found on another source is put back on first. Answers
// `CLOCK_OK`, or why it stopped, after which the state of the clock is the
// caller's to report. `bad_wait` is 0 for the switch, and for a harness 1, 2 or
// 3 to give the first, second or third wait for a slow cycle (the CPU found
// off the crystal, after the BBPLL's power-up, and after the source moves) no
// polls, so that the stop on each is made.
//
// The order is `rtc_clk_init`'s and `rtc_clk_cpu_freq_set_config`'s
// (rtc_clk.c:469-493), from the crystal, with the UART drained before
// anything moves:
//   1. `regi2c_ctrl_ll_i2c_reset`, `regi2c_ctrl_ll_i2c_bbpll_enable` and
//      `regi2c_ctrl_ll_i2c_apll_enable` (rtc_clk_init.c:66-70; IDF/hal/esp32/
//      include/hal/regi2c_ctrl_ll.h:18-30): every analog block's bus held
//      off, then the BBPLL's and the APLL's let on;
//   2. a CPU found on any source but the crystal is moved to it, the wait
//      for a slow cycle after, and a PLL it was on powered down (rtc_clk.c:
//      472-479);
//   3. the BBPLL enabled and configured (rtc_clk.c:485-488);
//   4. `rtc_clk_cpu_freq_to_pll_mhz` (rtc_clk.c:395-407): CPUPERIOD_SEL, the
//      voltage, the PLL's tick divider for an 80 MHz APB and the source; then
//      the console's divisor, and the wait for a slow cycle.
IRAM u32 sos_clock_pll(u32 mhz, u32 clkdiv_xtal, u32 clkdiv_pll,
                       u32 bad_wait) {
    u32 sel;
    u32 pll_mhz;
    u32 dbias;
    if (mhz == 80) {
        sel = 0;
        pll_mhz = 320;
        dbias = DBIAS_1V10;
    } else if (mhz == 160) {
        sel = 1;
        pll_mhz = 320;
        dbias = DBIAS_1V10;
    } else if (mhz == 240) {
        sel = 2;
        pll_mhz = 480;
        dbias = DBIAS_1V25
                - ((REG(EFUSE_BLK0_RDATA5) >> VOL_LEVEL_HP_INV_SHIFT)
                   & VOL_LEVEL_HP_INV_MASK);
    } else {
        return CLOCK_BAD_SPEED;
    }

    uart_drain();

    REG(ANA_CONFIG) |= ANA_CONFIG_ALL << ANA_CONFIG_SHIFT;
    REG(ANA_CONFIG) &= ~(ANA_CONFIG_BBPLL | ANA_CONFIG_APLL);

    u32 source = (REG(RTC_CLK_CONF) >> SOC_CLK_SEL_SHIFT) & SOC_CLK_SEL_MASK;
    if (source != SOC_CLK_SEL_XTAL) {
        cpu_to_xtal(clkdiv_xtal);
        u32 waited = wait_slow_cycle(
            XTAL_MHZ, bad_wait == 1 ? NO_POLLS : SLOW_CYCLE_POLLS);
        if (waited != CLOCK_OK) {
            return waited;
        }
        if (source == SOC_CLK_SEL_PLL) {
            REG(RTC_OPTIONS0) |= BBPLL_POWER_DOWN;
        }
    }

    bbpll_enable();
    u32 waited = wait_slow_cycle(
        XTAL_MHZ, bad_wait == 2 ? NO_POLLS : SLOW_CYCLE_POLLS);
    if (waited != CLOCK_OK) {
        return waited;
    }
    bbpll_configure(pll_mhz, dbias);

    REG(DPORT_CPU_PER_CONF) = sel;
    set_field(RTC_CNTL_REG, DIG_DBIAS_MASK, DIG_DBIAS_SHIFT, dbias);
    REG(SYSCON_PLL_TICK_CONF) = 80 - 1;
    set_field(RTC_CLK_CONF, SOC_CLK_SEL_MASK, SOC_CLK_SEL_SHIFT,
              SOC_CLK_SEL_PLL);
    REG(UART0_CLKDIV) = clkdiv_pll;
    REG(ROM_TICKS_PER_US_PRO) = mhz;
    return wait_slow_cycle(mhz,
                           bad_wait == 3 ? NO_POLLS : SLOW_CYCLE_POLLS);
}
