/* SOS boot: Xtensa LX7, ESP32-S3 board.
 *
 * The core's half, the vectors, the trap entry, the restore path, the window
 * handlers, the windowed-call stub and the FP save and load, is
 * `hal/xtensa-common/kernel/trap.S`, linked beside this file; its `_start`
 * halves are `xt_start_windows` and `xt_start_enter`
 * (`hal/xtensa-common/kernel/start.inc`). What this file owns is the S3's:
 *   1. The direct-boot entry. The mask ROM checks two magic words at flash
 *      offset 0x400, maps flash at both bus windows and `callx8`s flash offset
 *      0x408 (../ABI.md §2a); `esp32s3.ld` places `.magic` and `.entry` there.
 *   2. `_start`: leave the ROM's register window, clear `CPENABLE`, quiet
 *      the watchdogs, copy the vectors and the trap path into IRAM, copy
 *      `.data`, zero `.bss`, point `VECBASE` at the table and call the Saw
 *      `kmain`.
 *   3. `sos_clock_store`, the one store that moves the system clock, which
 *      runs from IRAM (`lib.saw`'s `clock_init`).
 *   4. `sos_pll_bringup`, which powers the BBPLL and sets it to 480 MHz
 *      without a fetch through the flash cache (the `pll80` clock key).
 *   5. `sos_flash_regions`, the flash switch's canary.
 *   6. `sos_core1_entry`, where core 1 enters the kernel from the ROM, and
 *      `sos_core1_count`, a board stage's entry for it.
 *
 * Every `l32r` loads a literal from below it, so each section's literals are
 * declared at its head and `esp32s3.ld` lists `.literal*` and `.text*` in one
 * pattern, so a function follows its literals.
 */

#include "../../xtensa-common/kernel/start.inc"


    /* The watchdog registers and their write-protect keys. ../ABI.md §2e
     * gives the source of each number. */
    .equ WDT_WKEY,              0x50D83AA1  /* RTC and TIMG watchdog key */
    .equ RTC_WDT_CONFIG0,       0x60008098
    .equ RTC_WDT_WPROTECT,      0x600080B0
    .equ SWD_CONF,              0x600080B4
    .equ SWD_WPROTECT,          0x600080B8
    .equ SWD_WKEY,              0x8F1D312A
    .equ SWD_AUTO_FEED_EN,      0x80000000  /* SWD_CONF bit 31 */
    .equ TIMG0_WDT_CONFIG0,     0x6001F048
    .equ TIMG0_WDT_WPROTECT,    0x6001F064

/* ---- the direct-boot protocol -------------------------------------------- */

    .section .magic, "a"
    .word   0xAEDB041D
    .word   0xAEDB041D

    .section .entry, "ax"
    .global _entry
_entry:
    j       _start

/* ---- reset path (flash, execute in place) -------------------------------- */

    .section .text.start, "ax"
    .literal .Liram_load, _iram_load
    .literal .Liram_start, _iram_start
    .literal .Liram_end, _iram_end
    .literal .Ldata_load, _data_load
    .literal .Ldata_start, _data_start
    .literal .Ldata_end, _data_end
    .literal .Lbss_start, _bss_start
    .literal .Lbss_end, _bss_end
    .literal .Lvecbase, _vector_base
    .literal .Lstack, _stack_top
    .literal .Lkmain, kmain
    .literal .Lwdt_key, WDT_WKEY
    .literal .Lrtc_wdt_wprotect, RTC_WDT_WPROTECT
    .literal .Lrtc_wdt_config0, RTC_WDT_CONFIG0
    .literal .Ltimg0_wdt_wprotect, TIMG0_WDT_WPROTECT
    .literal .Ltimg0_wdt_config0, TIMG0_WDT_CONFIG0
    .literal .Lswd_key, SWD_WKEY
    .literal .Lswd_wprotect, SWD_WPROTECT
    .literal .Lswd_conf, SWD_CONF
    .literal .Lswd_auto_feed, SWD_AUTO_FEED_EN
    .align  4
    .global _start
_start:
    xt_start_windows

    /* The watchdogs, before anything slow (../ABI.md §2e). On silicon the ROM
     * leaves the RTC watchdog and TIMG0's watchdog running after a flash boot,
     * and the super watchdog needs feeding; any of them resets the part
     * mid-boot. The RTC and TIMG0 watchdogs are switched off whole (config
     * word 0), the super watchdog is set to feed itself, and each register is
     * unlocked with its key for the one write and locked again after.
     *
     * No emulator case can hold these writes: with a key wrong, or the RTC
     * config address a word low, every case still passes, because the
     * emulator models TIMG0's config and not the RTC watchdog's or
     * `SWD_CONF`, and starts every watchdog off. A board is the only check. */
    movi    a5, 0
    l32r    a3, .Lwdt_key
    l32r    a2, .Lrtc_wdt_wprotect
    l32r    a4, .Lrtc_wdt_config0
    memw
    s32i    a3, a2, 0
    memw
    s32i    a5, a4, 0
    memw
    s32i    a5, a2, 0
    l32r    a2, .Ltimg0_wdt_wprotect
    l32r    a4, .Ltimg0_wdt_config0
    memw
    s32i    a3, a2, 0
    memw
    s32i    a5, a4, 0
    memw
    s32i    a5, a2, 0
    l32r    a3, .Lswd_key
    l32r    a2, .Lswd_wprotect
    l32r    a4, .Lswd_conf
    l32r    a7, .Lswd_auto_feed
    memw
    s32i    a3, a2, 0
    memw
    l32i    a6, a4, 0
    or      a6, a6, a7
    s32i    a6, a4, 0
    memw
    s32i    a5, a2, 0
    memw

    /* The vectors and the trap path: flash -> IRAM. The load addresses are
     * the data-bus aliases of their flash bytes (`esp32s3.ld`), so these are
     * ordinary data loads. */
    l32r    a2, .Liram_load
    l32r    a3, .Liram_start
    l32r    a4, .Liram_end
1:  bgeu    a3, a4, 2f
    l32i    a5, a2, 0
    s32i    a5, a3, 0
    addi    a2, a2, 4
    addi    a3, a3, 4
    j       1b

    /* .data: flash -> DRAM. It must land before anything reads a mutable
     * global. */
2:  l32r    a2, .Ldata_load
    l32r    a3, .Ldata_start
    l32r    a4, .Ldata_end
3:  bgeu    a3, a4, 4f
    l32i    a5, a2, 0
    s32i    a5, a3, 0
    addi    a2, a2, 4
    addi    a3, a3, 4
    j       3b

4:  xt_start_enter

/* ---- core 1's entry (IRAM) ----------------------------------------------- */

/* sos_core1_entry: where the APP CPU, core 1, enters the kernel. The ROM's
 * `main` on the APP CPU polls SYSTEM_CORE_1_CONTROL_1 (0x600C_0004) and
 * `callx8`s the address `lib.saw`'s `start_core` writes there (../ABI.md
 * §21), as the ROM `callx8`s core 0's flash entry, so the core arrives
 * windowed, on the ROM's stack, with the ROM's vectors.
 *
 * It records the state it arrived in first (`sos_core1_handover_state`, the
 * words `sink.c` reads back: PS, WINDOWBASE, WINDOWSTART, VECBASE,
 * INTENABLE, ATOMCTL, CPENABLE, MEMCTL, a1 and a0, then PRID last, which
 * says the core got here), through a2 and a3 alone, which no window check
 * reads. Then it leaves the ROM's window and clears CPENABLE as core 0's
 * `_start` does, turns the zero-overhead loop off, clears INTENABLE and
 * EXCSAVE1, points VECBASE at the kernel's table and clears the entry
 * word, so a core 1 the ROM restarts waits in the ROM's loop. It joins the
 * kernel on its own entry stack, the second: `sos_core_enter` sets its
 * interrupts, says it is up and takes the kernel lock; `kcore_secondary`
 * then runs on the kernel stack from its top and goes idle through the trap
 * path's answer handling, never returning. */
    .section .iram.text.core1, "ax"
    .literal .Lc1_handover, sos_core1_handover_state
    .literal .Lc1_entry_word, 0x600C0004
    .literal .Lc1_vecbase, _vector_base
    .literal .Lc1_estacks, _entry_stacks_bottom
    .literal .Lc1_estack_size, ENTRY_STACK_SIZE
    .literal .Lc1_enter, sos_core_enter
    .literal .Lc1_kstack, _stack_top
    .literal .Lc1_secondary, kcore_secondary
    .align  4
    .global sos_core1_entry
    .type   sos_core1_entry, @function
sos_core1_entry:
    l32r    a2, .Lc1_handover
    rsr     a3, ps
    s32i    a3, a2, 0
    rsr     a3, windowbase
    s32i    a3, a2, 4
    rsr     a3, windowstart
    s32i    a3, a2, 8
    rsr     a3, vecbase
    s32i    a3, a2, 12
    rsr     a3, intenable
    s32i    a3, a2, 16
    rsr     a3, atomctl
    s32i    a3, a2, 20
    rsr     a3, cpenable
    s32i    a3, a2, 24
    rsr     a3, memctl
    s32i    a3, a2, 28
    s32i    a1, a2, 32
    s32i    a0, a2, 36
    rsr     a3, prid
    memw
    s32i    a3, a2, 40
    memw

    xt_start_windows
    movi    a2, 0
    wsr     a2, lcount
    wsr     a2, intenable
    wsr     a2, excsave1
    l32r    a2, .Lc1_vecbase
    wsr     a2, vecbase
    rsync
    l32r    a3, .Lc1_entry_word
    movi    a2, 0
    memw
    s32i    a2, a3, 0
    memw
    isync

    l32r    a1, .Lc1_estacks
    l32r    a2, .Lc1_estack_size
    add     a1, a1, a2
    add     a1, a1, a2              /* core 1's entry stack's top */
    l32r    a0, .Lc1_enter
    callx0  a0
    l32r    a1, .Lc1_kstack
    l32r    a0, .Lc1_secondary
    callx0  a0
1:  j       1b
    .size   sos_core1_entry, . - sos_core1_entry

    .section .bss.sos_core1_handover_state, "aw", @nobits
    .align  4
    .global sos_core1_handover_state
sos_core1_handover_state:
    .space  44

/* sos_core1_count: an entry for core 1 that a board stage gives it instead
 * of `sos_core1_entry` (`lib.saw`'s `release_core1`): it adds one to
 * `sos_core1_count_word` forever, from IRAM, through a2 and a3 alone, and
 * so shows whether core 1 runs. Its section is not kept: only the stage's
 * kernel references it. */
    .section .iram.text.core1_count, "ax"
    .literal .Lc1_count_word, sos_core1_count_word
    .align  4
    .global sos_core1_count
    .type   sos_core1_count, @function
sos_core1_count:
    l32r    a2, .Lc1_count_word
1:  l32i    a3, a2, 0
    addi    a3, a3, 1
    s32i    a3, a2, 0
    memw
    j       1b
    .size   sos_core1_count, . - sos_core1_count

    .section .bss.sos_core1_count_word, "aw", @nobits
    .align  4
    .global sos_core1_count_word
sos_core1_count_word:
    .space  4

/* ---- the clock store (IRAM) ---------------------------------------------- */

/* void sos_clock_store(u32 addr, u32 value)
 *
 * Store `value` at the clock register `addr`, read it back so the store has
 * reached the register, and return. It runs from IRAM, so no instruction is
 * fetched through the flash cache while the system clock, and with it the
 * memory-SPI clock, moves; the caller resumes from flash at the new clock.
 *
 * Its section is not kept: `esp32s3.ld` places it in IRAM behind the trap
 * path, and an image whose clock key writes nothing does not reference it, so
 * the link drops it and the image is the bytes it would be without it. */
    .section .iram.text.clock, "ax"
    .align  4
    .global sos_clock_store
sos_clock_store:
    memw
    s32i    a3, a2, 0
    memw
    l32i    a3, a2, 0
    memw
    ret

/* ---- the BBPLL's bring-up (IRAM) ----------------------------------------- */

/* u32 sos_pll_bringup(void)
 *
 * Power the BBPLL and set it to 480 MHz from the 40 MHz crystal, as ESP-IDF
 * v5.4.1 does before it moves the CPU onto the PLL: `rtc_clk_bbpll_enable`
 * and `rtc_clk_bbpll_configure(40, 480)` (esp_hw_support/port/esp32s3/
 * rtc_clk.c), with the analog bus enabled as `rtc_clk_init` does
 * (rtc_clk_init.c), though after P1 where ESP-IDF makes it before; both
 * precede the bus's first use. Each step's register and value, and the source
 * each is read from, are in ../ABI.md §14b (P1 to P7, R3). The CPU stays on
 * its clock; the caller makes the switch. Answers PLL_CAL_DONE, or
 * PLL_CAL_TIMEOUT when the BBPLL has not reported its calibration done within
 * PLL_CAL_BOUND cycles, after which nothing may switch to it.
 *
 * It runs from IRAM and calls only the mask ROM, through the stub, which is
 * IRAM too, so nothing is fetched through the flash cache while the PLL
 * moves: whether the memory-SPI core clock is drawn from the PLL while the
 * CPU is on the crystal is not in the sources, and ESP-IDF keeps the code
 * that powers the BBPLL down and up again in IRAM "because disabling BBPLL
 * may influence the cache" (esp_system/port/soc/esp32s3/clk.c,
 * `recalib_bbpll`). Its data is the kernel stack and the ROM's phy table,
 * neither in flash.
 *
 * Every register written is volatile: a power cycle restores it (ABI.md
 * §14d says what an EN-pin reset has been seen to restore). The one RTC
 * register is RTC_CNTL_OPTIONS0, whose three power-down bits it clears.
 *
 * Its section is not kept, as the clock store's is not. */
    .equ RTC_CNTL_OPTIONS0,     0x60008000
    /* BB_I2C_FORCE_PD [6], BBPLL_I2C_FORCE_PD [8], BBPLL_FORCE_PD [10]. */
    .equ BBPLL_FORCE_PD_BITS,   0x540
    .equ I2C_MST_ANA_CONF0,     0x6000E040
    .equ BBPLL_STOP_FORCE_HIGH, 0x4         /* [2] */
    .equ BBPLL_STOP_FORCE_LOW,  0x8         /* [3] */
    .equ BBPLL_CAL_DONE_BIT,    24
    /* ANA_CONFIG [17:8], each bit holding one analog block's bus off;
     * [17] is the BBPLL's. The ROM's register read stores the whole word
     * (ABI.md §14b). */
    .equ ANA_CONFIG,            0x6000E044
    .equ ANA_CONFIG_ALL,        0x3FF
    .equ ANA_CONFIG_SHIFT,      8
    .equ ANA_CONFIG_BBPLL_BIT,  17
    /* SYSTEM_CPU_PER_CONF: PLL_FREQ_SEL [2], 1 for 480 MHz. */
    .equ CPU_PER_CONF,          0x600C0010
    .equ PLL_FREQ_SEL_480,      0x4
    /* The ROM's analog-bus writers (esp32s3.rom.ld), windowed:
     * rom_i2c_writeReg(block, host, reg, data) and
     * rom_i2c_writeReg_Mask(block, host, reg, msb, lsb, data). */
    .equ ROM_I2C_WRITE,         0x40005D60
    .equ ROM_I2C_WRITE_MASK,    0x40005D6C
    /* The BBPLL's block on the analog bus, its host, and its registers
     * (soc/esp32s3/include/soc/regi2c_bbpll.h). */
    .equ I2C_BBPLL,             0x66
    .equ I2C_BBPLL_HOSTID,      1
    .equ BBPLL_OC_REF_DIV,      2
    .equ BBPLL_OC_DIV_7_0,      3
    .equ BBPLL_MODE_HF,         4
    .equ BBPLL_OC_DR,           5           /* OC_DR1 [2:0], OC_DR3 [6:4] */
    .equ BBPLL_OC_DCUR,         6
    .equ BBPLL_OC_VCO_DBIAS,    9           /* [1:0] */
    /* How long to wait for the calibration: ESP-IDF waits without a bound.
     * The CPU is on the crystal, at 40 MHz or less, so this is at least
     * 100 ms. */
    .equ PLL_CAL_BOUND,         4000000
    /* ESP-IDF's `esp_rom_delay_us(10)` after the calibration: at 40 MHz or
     * less, 400 cycles are at least 10 us. */
    .equ PLL_SETTLE_CYCLES,     400
    .equ PLL_CAL_DONE,          0
    .equ PLL_CAL_TIMEOUT,       1

    /* Clear, or set, the bits of register `reg` that `mask` holds. */
    .macro  REG_CLEAR reg, mask
    memw
    l32i    a9, \reg, 0
    or      a9, a9, \mask
    xor     a9, a9, \mask
    memw
    s32i    a9, \reg, 0
    memw
    .endm
    .macro  REG_SET reg, mask
    memw
    l32i    a9, \reg, 0
    or      a9, a9, \mask
    memw
    s32i    a9, \reg, 0
    memw
    .endm

    /* One BBPLL register through the ROM, whole or a field of it. */
    .macro  BBPLL_WRITE reg, value
    l32r    a2, .Lpll_rom_write
    movi    a3, I2C_BBPLL
    movi    a4, I2C_BBPLL_HOSTID
    movi    a5, \reg
    movi    a6, \value
    l32r    a0, .Lpll_windowed_call
    callx0  a0
    .endm
    .macro  BBPLL_WRITE_MASK reg, msb, lsb, value
    l32r    a2, .Lpll_rom_write_mask
    movi    a3, I2C_BBPLL
    movi    a4, I2C_BBPLL_HOSTID
    movi    a5, \reg
    movi    a6, \msb
    movi    a7, \lsb
    movi    a8, \value
    s32i    a8, a1, 0               /* the seventh argument word */
    l32r    a0, .Lpll_windowed_call
    callx0  a0
    .endm

    .section .iram.text.pll_bringup, "ax"
    .literal .Lpll_options0, RTC_CNTL_OPTIONS0
    .literal .Lpll_ana_config, ANA_CONFIG
    .literal .Lpll_ana_conf0, I2C_MST_ANA_CONF0
    .literal .Lpll_cpu_per_conf, CPU_PER_CONF
    .literal .Lpll_rom_write, ROM_I2C_WRITE
    .literal .Lpll_rom_write_mask, ROM_I2C_WRITE_MASK
    .literal .Lpll_windowed_call, sos_windowed_call
    .literal .Lpll_cal_bound, PLL_CAL_BOUND
    .align  4
    .global sos_pll_bringup
    .type   sos_pll_bringup, @function
sos_pll_bringup:
    addi    a1, a1, -32
    s32i    a0, a1, 16
    s32i    a12, a1, 20
    s32i    a13, a1, 24

    /* P1, `clk_ll_bbpll_enable`: the BBPLL and its analog bus powered. */
    l32r    a12, .Lpll_options0
    movi    a10, BBPLL_FORCE_PD_BITS
    REG_CLEAR a12, a10

    /* R3, `regi2c_ctrl_ll_i2c_reset` then `regi2c_ctrl_ll_i2c_bbpll_enable`
     * (hal/esp32s3/include/hal/regi2c_ctrl_ll.h): the buses of the blocks
     * in [17:8] held off, then the BBPLL's let on. ESP-IDF makes these
     * before P1. */
    l32r    a12, .Lpll_ana_config
    movi    a10, ANA_CONFIG_ALL
    slli    a10, a10, ANA_CONFIG_SHIFT
    REG_SET a12, a10
    movi    a10, 1
    slli    a10, a10, ANA_CONFIG_BBPLL_BIT
    REG_CLEAR a12, a10

    /* P2, `clk_ll_bbpll_set_freq_mhz(480)`. */
    l32r    a12, .Lpll_cpu_per_conf
    movi    a10, PLL_FREQ_SEL_480
    REG_SET a12, a10

    /* P3, `regi2c_ctrl_ll_bbpll_calibration_start`. */
    l32r    a12, .Lpll_ana_conf0
    movi    a10, BBPLL_STOP_FORCE_HIGH
    REG_CLEAR a12, a10
    movi    a10, BBPLL_STOP_FORCE_LOW
    REG_SET a12, a10

    /* P4, `clk_ll_bbpll_set_config(480, 40)`, in its order: MODE_HF 0x6B;
     * OC_REF_DIV (DCHGP 5 << 4) | DIV_REF 0; OC_DIV_7_0 8; OC_DR1 0; OC_DR3
     * 0; OC_DCUR (DLREF_SEL 1 << 6) | (DHREF_SEL 3 << 4) | DCUR 3;
     * OC_VCO_DBIAS 3. */
    BBPLL_WRITE BBPLL_MODE_HF, 0x6B
    BBPLL_WRITE BBPLL_OC_REF_DIV, 0x50
    BBPLL_WRITE BBPLL_OC_DIV_7_0, 8
    BBPLL_WRITE_MASK BBPLL_OC_DR, 2, 0, 0
    BBPLL_WRITE_MASK BBPLL_OC_DR, 6, 4, 0
    BBPLL_WRITE BBPLL_OC_DCUR, 0x73
    BBPLL_WRITE_MASK BBPLL_OC_VCO_DBIAS, 1, 0, 3

    /* P5, `regi2c_ctrl_ll_bbpll_calibration_is_done`, polled. */
    l32r    a12, .Lpll_ana_conf0
    rsr     a13, ccount
1:  memw
    l32i    a9, a12, 0
    bbsi    a9, BBPLL_CAL_DONE_BIT, 2f
    rsr     a9, ccount
    sub     a9, a9, a13
    l32r    a10, .Lpll_cal_bound
    bltu    a9, a10, 1b
    movi    a13, PLL_CAL_TIMEOUT
    j       4f

    /* P6, the settling delay. */
2:  rsr     a13, ccount
3:  rsr     a9, ccount
    sub     a9, a9, a13
    movi    a10, PLL_SETTLE_CYCLES
    bltu    a9, a10, 3b
    movi    a13, PLL_CAL_DONE

    /* P7, `regi2c_ctrl_ll_bbpll_calibration_stop`, made on either path so
     * the analog master is left as ESP-IDF leaves it. */
4:  movi    a10, BBPLL_STOP_FORCE_LOW
    REG_CLEAR a12, a10
    movi    a10, BBPLL_STOP_FORCE_HIGH
    REG_SET a12, a10

    mov     a2, a13
    l32i    a0, a1, 16
    l32i    a12, a1, 20
    l32i    a13, a1, 24
    addi    a1, a1, 32
    ret

/* ---- the flash switch's canary and timed regions (flash) ----------------- */

/* u32 sos_flash_regions(void)
 *
 * The data-bus address of the flash switch's block (../ABI.md §18e): 64
 * bytes of canary, then two regions of 4 KiB that `mspi.c`'s
 * `sos_flash_switch` times reading before and after its stores. The block
 * starts on a 64-byte boundary and its length is a multiple of 64, so no
 * line of the data cache holds a byte of it and a byte of anything else, and
 * nothing but the switch reads it: before the switch, no line of it has
 * been read. The canary's bytes are the switch's formula (`canary_byte`):
 * 0x55 0xAA, 0x00 0xFF, 0x0F 0xF0, 0x33 0xCC, each data line low then high
 * from one byte to the next, then each byte its own offset.
 *
 * Neither section is kept: only a flash key's module references the
 * function, so an image built at the `rom` flash key drops both and is the
 * bytes it would be without them. */
    .section .rodata.sos_flash_regions, "a"
    .balign 64
sos_flash_regions_block:
    .byte   0x55, 0xAA, 0x00, 0xFF, 0x0F, 0xF0, 0x33, 0xCC
    .byte   8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21
    .byte   22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35
    .byte   36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49
    .byte   50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63
    .fill   4096, 1, 0xA5
    .fill   4096, 1, 0x5A

    .section .text.sos_flash_regions, "ax"
    .literal .Lsos_flash_regions, sos_flash_regions_block
    .align  4
    .global sos_flash_regions
    .type   sos_flash_regions, @function
sos_flash_regions:
    l32r    a2, .Lsos_flash_regions
    ret
