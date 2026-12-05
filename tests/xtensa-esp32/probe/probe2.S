/* ESP32 boot probe P2: what review r1 asked of P1.
 *
 * - The map: flash 0 at 0x400D_0000 (IBUS) and at 0x3F40_0000 (DBUS), in both
 *   CPUs' MMU tables, both CPUs' buses opened and both caches enabled by this
 *   stub; every entry read back and compared with its page.
 * - Same bytes through both windows: the word at flash 0x4_0000 read through
 *   IBUS and DBUS.
 * - TIMG0: ALARM_EN without LEVEL_INT_EN, with it, an alarm behind the
 *   counter, AUTORELOAD left on, the T0UPDATE read-back; timer 1's level on
 *   matrix source 15, seen at the PRO CPU's INTERRUPT register.
 * - Core 1 started (DPORT clock gate, run-stall, reset pulse, boot address),
 *   runs from IRAM, calls the IROM function and reads DROM.
 *
 * Built with -DNO_APP_MAP, the APP table is left unmapped and its cache off.
 * Windowed throughout: it runs in the ROM's call frame. */

    .equ UART0,   0x3FF40000
    .equ TIMG0,   0x3FF5F000
    .equ RTCC,    0x3FF48000
    .equ DPORT,   0x3FF00000
    .equ MMU_PRO, 0x3FF10000
    .equ MMU_APP, 0x3FF12000
    .equ WDT_KEY, 0x50D83AA1
    .equ T_RUN,   0xC0004000    /* EN | INCREASE | DIVIDER 2, AUTORELOAD 0 */
    .equ T_RUN_AR, 0xE0004000   /* the same with AUTORELOAD */
    .equ ALARM_EN, 0x400
    .equ LEVEL_EN, 0x800
    .equ UPDATE,  0x80000000

    .macro MARK ch
    l32r    a15, .Luart
    movi    a14, \ch
    s32i    a14, a15, 0
    memw
    .endm

    .macro REC off, reg
    l32r    a15, .Lsave
    s32i    \reg, a15, \off * 4
    .endm

    .section .text.probe, "ax"
    .literal .Lsave, save
    .literal .Ltimg0, TIMG0
    .literal .Lrtcc, RTCC
    .literal .Ldport, DPORT
    .literal .Lmmu_pro, MMU_PRO
    .literal .Lmmu_app, MMU_APP
    .literal .Lkey, WDT_KEY
    .literal .Lrd_dis, 0x40009ab8   /* Cache_Read_Disable_rom */
    .literal .Lflush, 0x40009a14    /* Cache_Flush_rom */
    .literal .Lrd_en, 0x40009a84    /* Cache_Read_Enable_rom */
    .literal .Lmmu_set, 0x400095e0  /* cache_flash_mmu_set_rom */
    .literal .Lboot_addr, 0x4000689c /* ets_set_appcpu_boot_addr */
    .literal .Ldrom_v, 0x3F400000
    .literal .Lirom_v, 0x400D0000
    .literal .Lflash_fn, flash_fn
    .literal .Ldrom_data, drom_word
    .literal .Ldbus_alias, 0x3F440000
    .literal .Libus_word, 0x40110000
    .literal .Lt_run, T_RUN
    .literal .Lt_run_ar, T_RUN_AR
    .literal .Lupdate, UPDATE
    .literal .Lnames, names
    .literal .Lput, put_line
    .literal .Luart, UART0
    .literal .Lbanner, banner
    .literal .Lt0_now, t0_now
    .literal .Lt1_now, t1_now
    .literal .Lwait_t0, wait_t0
    .literal .Lcore1, core1_entry
    .literal .Lc1_spin, 20000000
    .literal .Lraw_spin, 2000000

    .align 4
    .global _entry
_entry:
    entry   a1, 64

    /* The watchdogs off: TIMG0's, then the RTC's. */
    l32r    a4, .Ltimg0
    l32r    a5, .Lrtcc
    l32r    a3, .Lkey
    s32i    a3, a4, 0x64
    movi    a3, 0
    s32i    a3, a4, 0x48
    s32i    a3, a4, 0x64
    l32r    a3, .Lkey
    s32i    a3, a5, 0xA4
    movi    a3, 0
    s32i    a3, a5, 0x8C
    s32i    a3, a5, 0xA4
    memw

    l32r    a6, .Ldport
    l32i    a3, a6, 0x58
    REC     10, a3
    l32i    a3, a6, 0x5C
    REC     11, a3

    MARK    'A'
    /* The map, both CPUs: caches off and flushed, every entry invalid, then
     * DROM 64 pages and IROM 51 pages, flash 0 up in each. */
    movi    a10, 0
    l32r    a8, .Lrd_dis
    callx8  a8
    movi    a10, 1
    l32r    a8, .Lrd_dis
    callx8  a8
    movi    a10, 0
    l32r    a8, .Lflush
    callx8  a8
    l32r    a3, .Lmmu_pro
    movi    a4, 256
    movi    a5, 0x100
1:  s32i    a5, a3, 0
    addi    a3, a3, 4
    addi    a4, a4, -1
    bnez    a4, 1b
#ifndef NO_APP_MAP
    l32r    a3, .Lmmu_app
    movi    a4, 256
1:  s32i    a5, a3, 0
    addi    a3, a3, 4
    addi    a4, a4, -1
    bnez    a4, 1b
#endif
    memw

    MARK    'B'
    movi    a10, 0
    movi    a11, 0
    l32r    a12, .Ldrom_v
    movi    a13, 0
    movi    a14, 64
    movi    a15, 64
    l32r    a8, .Lmmu_set
    callx8  a8
    REC     0, a10
    movi    a10, 0
    movi    a11, 0
    l32r    a12, .Lirom_v
    movi    a13, 0
    movi    a14, 64
    movi    a15, 51
    l32r    a8, .Lmmu_set
    callx8  a8
    REC     2, a10
#ifndef NO_APP_MAP
    movi    a10, 1
    movi    a11, 0
    l32r    a12, .Ldrom_v
    movi    a13, 0
    movi    a14, 64
    movi    a15, 64
    l32r    a8, .Lmmu_set
    callx8  a8
    REC     1, a10
    movi    a10, 1
    movi    a11, 0
    l32r    a12, .Lirom_v
    movi    a13, 0
    movi    a14, 64
    movi    a15, 51
    l32r    a8, .Lmmu_set
    callx8  a8
    REC     3, a10
#endif

    MARK    'C'
    /* Open IRAM0 (bit 0, 0x400D_0000 up) and DROM0 (bit 4) on both. */
    l32r    a6, .Ldport
    movi    a4, -18
    l32i    a3, a6, 0x44
    and     a3, a3, a4
    s32i    a3, a6, 0x44
#ifndef NO_APP_MAP
    l32i    a3, a6, 0x5C
    and     a3, a3, a4
    s32i    a3, a6, 0x5C
#endif
    memw
    movi    a10, 0
    l32r    a8, .Lrd_en
    callx8  a8
#ifndef NO_APP_MAP
    movi    a10, 1
    l32r    a8, .Lflush
    callx8  a8
    movi    a10, 1
    l32r    a8, .Lrd_en
    callx8  a8
#endif
    MARK    'D'
    l32r    a6, .Ldport
    l32i    a3, a6, 0x58
    REC     12, a3
    l32i    a3, a6, 0x5C
    REC     13, a3
    l32i    a3, a6, 0x44
    REC     14, a3

    /* Read both tables back: DROM entry e holds page e, IROM entry 77 + k
     * holds page k. a7 counts the PRO table's mismatches, a2 the APP's. */
    movi    a7, 0
    movi    a2, 0
    l32r    a3, .Lmmu_pro
    l32r    a4, .Lmmu_app
    movi    a5, 0
2:  l32i    a6, a3, 0
    beq     a6, a5, 3f
    addi    a7, a7, 1
3:  l32i    a6, a4, 0
    beq     a6, a5, 4f
    addi    a2, a2, 1
4:  addi    a3, a3, 4
    addi    a4, a4, 4
    addi    a5, a5, 1
    movi    a6, 64
    bltu    a5, a6, 2b
    l32r    a3, .Lmmu_pro
    l32r    a4, .Lmmu_app
    addi    a3, a3, 308
    addi    a4, a4, 308
    movi    a5, 0
5:  l32i    a6, a3, 0
    beq     a6, a5, 6f
    addi    a7, a7, 1
6:  l32i    a6, a4, 0
    beq     a6, a5, 7f
    addi    a2, a2, 1
7:  addi    a3, a3, 4
    addi    a4, a4, 4
    addi    a5, a5, 1
    movi    a6, 51
    bltu    a5, a6, 5b
    REC     4, a7
    REC     5, a2
    l32r    a3, .Lmmu_pro
    l32r    a4, .Lmmu_app
    l32i    a5, a3, 308
    REC     6, a5
    l32i    a5, a4, 308
    REC     7, a5
    l32i    a5, a3, 508
    REC     8, a5
    l32i    a5, a4, 508
    REC     9, a5

    MARK    'E'
    /* Core 0 runs from IROM and reads DROM; the same flash word through
     * both windows. */
    l32r    a8, .Lflash_fn
    callx8  a8
    REC     15, a10
    l32r    a3, .Ldrom_data
    l32i    a4, a3, 0
    REC     16, a4
    l32r    a3, .Libus_word
    l32i    a4, a3, 0
    REC     17, a4
    l32r    a3, .Ldbus_alias
    l32i    a4, a3, 0
    REC     18, a4

    MARK    'F'
    /* ---- TIMG0 ---- a4 is TIMG0 throughout. */
    l32r    a4, .Ltimg0
    l32r    a3, .Lt_run
    s32i    a3, a4, 0
    l32r    a3, .Lupdate
    s32i    a3, a4, 0x0C
    memw
    l32i    a3, a4, 0x0C
    REC     19, a3
    movi    a3, 3
    s32i    a3, a4, 0x98            /* INT_ENA: T0 and T1 */
    s32i    a3, a4, 0xA4            /* INT_CLR */
    memw

    /* (a) ALARM_EN alone, 20 us ahead; wait 1 ms past it. */
    l32r    a8, .Lt0_now
    callx8  a8
    addi    a5, a10, 400
    s32i    a5, a4, 0x10
    movi    a3, 0
    s32i    a3, a4, 0x14
    l32r    a3, .Lt_run
    movi    a6, ALARM_EN
    or      a3, a3, a6
    s32i    a3, a4, 0
    memw
    addmi   a10, a5, 0x4E00         /* alarm + 19968 counts, about 1 ms */
    l32r    a8, .Lwait_t0
    callx8  a8
    l32i    a3, a4, 0x9C
    REC     20, a3
    movi    a3, 3
    s32i    a3, a4, 0xA4
    memw

    MARK    'G'
    /* (b) LEVEL_INT_EN | ALARM_EN, 20 us ahead. */
    l32r    a8, .Lt0_now
    callx8  a8
    addi    a5, a10, 400
    s32i    a5, a4, 0x10
    l32r    a3, .Lt_run
    movi    a6, ALARM_EN | LEVEL_EN
    or      a3, a3, a6
    s32i    a3, a4, 0
    memw
    addmi   a10, a5, 0x4E00
    l32r    a8, .Lwait_t0
    callx8  a8
    l32i    a3, a4, 0x9C
    REC     21, a3
    l32i    a3, a4, 0
    REC     22, a3
    movi    a3, 3
    s32i    a3, a4, 0xA4
    memw

    MARK    'H'
    /* (c) LEVEL_INT_EN | ALARM_EN, 10 counts behind the counter. */
    l32r    a8, .Lt0_now
    callx8  a8
    addi    a5, a10, -10
    s32i    a5, a4, 0x10
    l32r    a3, .Lt_run
    movi    a6, ALARM_EN | LEVEL_EN
    or      a3, a3, a6
    s32i    a3, a4, 0
    memw
    addmi   a10, a5, 0x4E00
    l32r    a8, .Lwait_t0
    callx8  a8
    l32i    a3, a4, 0x9C
    REC     23, a3
    movi    a3, 3
    s32i    a3, a4, 0xA4
    memw

    MARK    'I'
    /* (d) AUTORELOAD on (its reset value), load 0, alarm 20 us ahead: poll
     * INT_RAW, then read the counter. */
    movi    a3, 0
    s32i    a3, a4, 0x18
    s32i    a3, a4, 0x1C
    l32r    a8, .Lt0_now
    callx8  a8
    addi    a5, a10, 400
    s32i    a5, a4, 0x10
    REC     25, a5
    l32r    a3, .Lt_run_ar
    movi    a6, ALARM_EN | LEVEL_EN
    or      a3, a3, a6
    s32i    a3, a4, 0
    memw
    l32r    a6, .Lraw_spin
8:  l32i    a3, a4, 0x9C
    bbsi    a3, 0, 9f
    addi    a6, a6, -1
    bnez    a6, 8b
9:  REC     24, a3
    l32r    a8, .Lt0_now
    callx8  a8
    REC     26, a10
    l32r    a3, .Lt_run
    s32i    a3, a4, 0
    movi    a3, 3
    s32i    a3, a4, 0xA4
    memw

    MARK    'J'
    /* (e) Timer 1 on matrix source 15, routed to the PRO CPU's interrupt 2
     * (INTENABLE stays 0, so nothing is taken). */
    l32r    a6, .Ldport
    movi    a3, 2
    s32i    a3, a6, 0x104 + 15 * 4
    memw
    l32r    a3, .Lt_run
    s32i    a3, a4, 0x24
    l32r    a8, .Lt1_now
    callx8  a8
    addi    a5, a10, 400
    s32i    a5, a4, 0x34
    movi    a3, 0
    s32i    a3, a4, 0x38
    l32r    a3, .Lt_run
    movi    a6, ALARM_EN | LEVEL_EN
    or      a3, a3, a6
    s32i    a3, a4, 0x24
    memw
    l32r    a6, .Lraw_spin
10: l32i    a3, a4, 0x9C
    bbsi    a3, 1, 11f
    addi    a6, a6, -1
    bnez    a6, 10b
11: REC     27, a3
    rsr     a3, interrupt
    REC     28, a3
    movi    a3, 2
    s32i    a3, a4, 0xA4
    memw
    l32i    a3, a4, 0x9C
    rsr     a3, interrupt
    REC     29, a3
    l32r    a6, .Ldport
    movi    a3, 16
    s32i    a3, a6, 0x104 + 15 * 4
    memw

    MARK    'K'
    /* ---- core 1 ---- */
    l32r    a10, .Lcore1
    l32r    a8, .Lboot_addr
    callx8  a8
    l32r    a6, .Ldport
    movi    a3, 1
    s32i    a3, a6, 0x30            /* APPCPU_CTRL_B: clock on */
    movi    a3, 0
    s32i    a3, a6, 0x34            /* APPCPU_CTRL_C: run-stall off */
    movi    a3, 1
    s32i    a3, a6, 0x2C            /* APPCPU_CTRL_A: reset ... */
    memw
    movi    a3, 0
    s32i    a3, a6, 0x2C            /* ... released */
    memw
    l32r    a6, .Lc1_spin
    l32r    a15, .Lsave
12: memw
    l32i    a3, a15, 30 * 4
    bnez    a3, 13f
    addi    a6, a6, -1
    bnez    a6, 12b
13:

    MARK    'L'
    /* Print. */
    l32r    a10, .Lbanner
    movi    a11, 0
    l32r    a8, .Lput
    callx8  a8
    l32r    a2, .Lsave
    l32r    a4, .Lnames
14: l32i    a10, a4, 0
    beqz    a10, 15f
    l32i    a11, a2, 0
    l32r    a8, .Lput
    callx8  a8
    addi    a4, a4, 4
    addi    a2, a2, 4
    j       14b
15: movi    a2, 1
    movi    a3, 0
    simcall
16: j       16b

/* t0_now() -> TIMG0 T0's low word, latched and waited for. */
    .align 4
    .global t0_now
t0_now:
    entry   a1, 32
    l32r    a4, .Ltimg0
    l32r    a3, .Lupdate
    s32i    a3, a4, 0x0C
    memw
1:  l32i    a5, a4, 0x0C
    bbsi    a5, 31, 1b
    l32i    a2, a4, 0x04
    retw

/* t1_now() -> TIMG0 T1's low word. */
    .align 4
    .global t1_now
t1_now:
    entry   a1, 32
    l32r    a4, .Ltimg0
    l32r    a3, .Lupdate
    s32i    a3, a4, 0x30
    memw
1:  l32i    a5, a4, 0x30
    bbsi    a5, 31, 1b
    l32i    a2, a4, 0x28
    retw

/* wait_t0(target): until T0's low word has passed target (signed). */
    .align 4
    .global wait_t0
wait_t0:
    entry   a1, 32
    mov     a6, a2
1:  l32r    a8, .Lt0_now
    callx8  a8
    sub     a7, a10, a6
    bltz    a7, 1b
    retw

/* core1_entry: the APP ROM's call. Records its state, runs from IROM, reads
 * DROM, then raises the flag core 0 polls. */
    .align 4
    .global core1_entry
core1_entry:
    entry   a1, 32
    rsr     a3, ps
    REC     31, a3
    REC     32, a1
    rsr     a3, prid
    REC     33, a3
    rsr     a3, atomctl
    REC     34, a3
    rsr     a3, vecbase
    REC     35, a3
    rsr     a3, cpenable
    REC     36, a3
    l32r    a8, .Lflash_fn
    callx8  a8
    REC     37, a10
    l32r    a3, .Ldrom_data
    l32i    a4, a3, 0
    REC     38, a4
    l32r    a3, .Libus_word
    l32i    a4, a3, 0
    REC     39, a4
    l32r    a6, .Ldport
    l32i    a3, a6, 0x58
    REC     40, a3
    movi    a3, 1
    memw
    REC     30, a3
    memw
1:  j       1b

/* put_line(name, value): "name=0x%08x\n" on UART0. */
    .align 4
    .global put_line
put_line:
    entry   a1, 32
    l32r    a4, .Luart
1:  l8ui    a5, a2, 0
    beqz    a5, 2f
    s32i    a5, a4, 0
    addi    a2, a2, 1
    j       1b
2:  movi    a5, 0x3D
    s32i    a5, a4, 0
    movi    a5, 0x30
    s32i    a5, a4, 0
    movi    a5, 0x78
    s32i    a5, a4, 0
    movi    a6, 28
3:  ssr     a6
    srl     a5, a3
    movi    a7, 15
    and     a5, a5, a7
    movi    a7, 10
    bltu    a5, a7, 4f
    addi    a5, a5, 39
4:  addi    a5, a5, 48
    s32i    a5, a4, 0
    addi    a6, a6, -4
    bgez    a6, 3b
    movi    a5, 10
    s32i    a5, a4, 0
    retw

    .section .rodata.probe, "a"
    .global banner
banner: .asciz "esp32probe2"
    .global n0
n0:  .asciz "mmu_rc_drom_pro"
    .global n1
n1:  .asciz "mmu_rc_drom_app"
    .global n2
n2:  .asciz "mmu_rc_irom_pro"
    .global n3
n3:  .asciz "mmu_rc_irom_app"
    .global n4
n4:  .asciz "pro_table_mismatches"
    .global n5
n5:  .asciz "app_table_mismatches"
    .global n6
n6:  .asciz "pro_entry77"
    .global n7
n7:  .asciz "app_entry77"
    .global n8
n8:  .asciz "pro_entry127"
    .global n9
n9:  .asciz "app_entry127"
    .global n10
n10: .asciz "app_cache_ctrl_before"
    .global n11
n11: .asciz "app_cache_ctrl1_before"
    .global n12
n12: .asciz "app_cache_ctrl_after"
    .global n13
n13: .asciz "app_cache_ctrl1_after"
    .global n14
n14: .asciz "pro_cache_ctrl1_after"
    .global n15
n15: .asciz "c0_flash_fn"
    .global n16
n16: .asciz "c0_drom_word"
    .global n17
n17: .asciz "c0_ibus_word_0x40110000"
    .global n18
n18: .asciz "c0_dbus_word_0x3f440000"
    .global n19
n19: .asciz "t0update_readback"
    .global n20
n20: .asciz "alarm_en_only_int_raw"
    .global n21
n21: .asciz "level_int_raw"
    .global n22
n22: .asciz "level_config_after_fire"
    .global n23
n23: .asciz "behind_int_raw"
    .global n24
n24: .asciz "autoreload_int_raw"
    .global n25
n25: .asciz "autoreload_alarm"
    .global n26
n26: .asciz "autoreload_count_after"
    .global n27
n27: .asciz "t1_int_raw"
    .global n28
n28: .asciz "t1_cpu_interrupt_reg"
    .global n29
n29: .asciz "t1_cpu_interrupt_after_clr"
    .global n30
n30: .asciz "c1_done"
    .global n31
n31: .asciz "c1_ps"
    .global n32
n32: .asciz "c1_a1"
    .global n33
n33: .asciz "c1_prid"
    .global n34
n34: .asciz "c1_atomctl"
    .global n35
n35: .asciz "c1_vecbase"
    .global n36
n36: .asciz "c1_cpenable"
    .global n37
n37: .asciz "c1_flash_fn"
    .global n38
n38: .asciz "c1_drom_word"
    .global n39
n39: .asciz "c1_ibus_word_0x40110000"
    .global n40
n40: .asciz "c1_app_cache_ctrl"
    .align 4
    .global names
names:
    .word n0, n1, n2, n3, n4, n5, n6, n7, n8, n9, n10, n11, n12, n13, n14
    .word n15, n16, n17, n18, n19, n20, n21, n22, n23, n24, n25, n26, n27
    .word n28, n29, n30, n31, n32, n33, n34, n35, n36, n37, n38, n39, n40, 0

    .section .bss.probe, "aw", @nobits
    .align 4
    .global save
save: .space 256

    .section .flash.text, "ax"
    .literal .Lmagic, 0x600DC0DE
    .align 4
    .global flash_fn
flash_fn:
    entry   a1, 32
    l32r    a2, .Lmagic
    retw

    .section .drom.data, "a"
    .align 4
    .global drom_word
drom_word: .word 0xDA7A0001
