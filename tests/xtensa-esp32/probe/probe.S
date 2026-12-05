/* ESP32 boot probe: an esptool image of RAM segments only, entered by the
 * ROM's loader. It records the handover state, quiets the two watchdogs, maps
 * the flash through the PRO CPU's cache with the ROM's own routines (as
 * ESP-IDF's bootloader does), runs a function from IROM and reads a word from
 * DROM, times TIMG0 against CCOUNT, prints every word and exits through
 * semihosting. Windowed throughout: it runs in the ROM's call frame. */

    .equ UART0,   0x3FF40000
    .equ TIMG0,   0x3FF5F000
    .equ RTCC,    0x3FF48000
    .equ DPORT,   0x3FF00000
    .equ MMU_PRO, 0x3FF10000
    .equ WDT_KEY, 0x50D83AA1
    .equ T0_RUN,  0xC0004000    /* EN | INCREASE | DIVIDER 2 */

    .section .text.probe, "ax"
    .literal .Lsave, save
    .literal .Ltimg0, TIMG0
    .literal .Lrtcc, RTCC
    .literal .Ldport, DPORT
    .literal .Lmmu, MMU_PRO
    .literal .Lkey, WDT_KEY
    .literal .Lrd_dis, 0x40009ab8   /* Cache_Read_Disable */
    .literal .Lflush, 0x40009a14    /* Cache_Flush */
    .literal .Lrd_en, 0x40009a84    /* Cache_Read_Enable */
    .literal .Lmmu_set, 0x400095e0  /* cache_flash_mmu_set */
    .literal .Ldrom_v, 0x3F400000
    .literal .Lirom_v, 0x400D0000
    .literal .Lirom_p, 0x000D0000
    .literal .Lflash_fn, flash_fn
    .literal .Ldrom_data, drom_word
    .literal .Liram_byte, _entry
    .literal .Lt0run, T0_RUN
    .literal .Lspin, 200000
    .literal .Lnames, names
    .literal .Lput, put_line
    .literal .Luart, UART0
    .literal .Lbanner, banner

    .align 4
    .global _entry, banner, drom_word, flash_fn, names, put_line, save
_entry:
    entry   a1, 64
    l32r    a2, .Lsave
    rsr     a3, ps
    s32i    a3, a2, 0
    rsr     a3, windowbase
    s32i    a3, a2, 4
    rsr     a3, windowstart
    s32i    a3, a2, 8
    s32i    a1, a2, 12
    rsr     a3, vecbase
    s32i    a3, a2, 16
    rsr     a3, prid
    s32i    a3, a2, 20
    rsr     a3, atomctl
    s32i    a3, a2, 24
    rsr     a3, intenable
    s32i    a3, a2, 28
    rsr     a3, cpenable
    s32i    a3, a2, 32
    l32r    a4, .Ltimg0
    l32i    a3, a4, 0x48
    s32i    a3, a2, 36
    l32r    a5, .Lrtcc
    l32i    a3, a5, 0x8C
    s32i    a3, a2, 40
    l32i    a3, a5, 0x70
    s32i    a3, a2, 44
    l32r    a6, .Ldport
    l32i    a3, a6, 0x2C
    s32i    a3, a2, 48
    l32i    a3, a6, 0x30
    s32i    a3, a2, 52
    l32i    a3, a6, 0x34
    s32i    a3, a2, 56
    l32i    a3, a6, 0x3C
    s32i    a3, a2, 60
    l32i    a3, a6, 0x40
    s32i    a3, a2, 64
    l32i    a3, a6, 0x44
    s32i    a3, a2, 68
    l32r    a7, .Lmmu
    l32i    a3, a7, 0
    s32i    a3, a2, 72
    l32i    a3, a7, 308             /* entry 77: 0x400D_0000 */
    s32i    a3, a2, 76

    /* The watchdogs off: TIMG0's, then the RTC's. */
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

    /* The map, in ESP-IDF's order. */
    movi    a10, 0
    l32r    a8, .Lrd_dis
    callx8  a8
    movi    a10, 0
    l32r    a8, .Lflush
    callx8  a8
    l32r    a3, .Lmmu
    movi    a4, 256
    movi    a5, 0x100
1:  s32i    a5, a3, 0
    addi    a3, a3, 4
    addi    a4, a4, -1
    bnez    a4, 1b
    movi    a10, 0
    movi    a11, 0
    l32r    a12, .Ldrom_v
    movi    a13, 0
    movi    a14, 64
    movi    a15, 64
    l32r    a8, .Lmmu_set
    callx8  a8
    s32i    a10, a2, 80
    movi    a10, 0
    movi    a11, 0
    l32r    a12, .Lirom_v
    l32r    a13, .Lirom_p
    movi    a14, 64
    movi    a15, 51
    l32r    a8, .Lmmu_set
    callx8  a8
    s32i    a10, a2, 84
    l32r    a6, .Ldport
    l32i    a3, a6, 0x44
    movi    a4, -18                 /* ~(MASK_DROM0 | MASK_IRAM0) */
    and     a3, a3, a4
    s32i    a3, a6, 0x44
    memw
    movi    a10, 0
    l32r    a8, .Lrd_en
    callx8  a8

    /* Run from IROM, read DROM, read a byte of IRAM. */
    l32r    a8, .Lflash_fn
    callx8  a8
    s32i    a10, a2, 88
    l32r    a3, .Ldrom_data
    l32i    a4, a3, 0
    s32i    a4, a2, 92
    l8ui    a4, a3, 1
    s32i    a4, a2, 96
    l32r    a3, .Liram_byte
    l8ui    a4, a3, 0
    s32i    a4, a2, 100

    /* TIMG0's timer 0 against CCOUNT over one spin. */
    l32r    a4, .Ltimg0
    l32r    a3, .Lt0run
    s32i    a3, a4, 0
    movi    a3, 1
    s32i    a3, a4, 0x0C
    memw
    l32i    a5, a4, 0x04
    rsr     a6, ccount
    l32r    a3, .Lspin
2:  addi    a3, a3, -1
    bnez    a3, 2b
    movi    a3, 1
    s32i    a3, a4, 0x0C
    memw
    l32i    a7, a4, 0x04
    rsr     a3, ccount
    sub     a7, a7, a5
    s32i    a7, a2, 104
    sub     a3, a3, a6
    s32i    a3, a2, 108
    l32r    a6, .Ldport
    l32i    a3, a6, 0x40
    s32i    a3, a2, 112
    l32i    a3, a6, 0x44
    s32i    a3, a2, 116
    l32r    a7, .Lmmu
    l32i    a3, a7, 0
    s32i    a3, a2, 120
    l32i    a3, a7, 308
    s32i    a3, a2, 124
    l32r    a5, .Lrtcc
    l32i    a3, a5, 0x8C
    s32i    a3, a2, 128
    l32i    a3, a5, 0x34
    s32i    a3, a2, 132

    /* Print. */
    l32r    a10, .Lbanner
    movi    a11, 0
    l32r    a8, .Lput
    callx8  a8
    l32r    a2, .Lsave
    l32r    a4, .Lnames
3:  l32i    a10, a4, 0
    beqz    a10, 4f
    l32i    a11, a2, 0
    l32r    a8, .Lput
    callx8  a8
    addi    a4, a4, 4
    addi    a2, a2, 4
    j       3b
4:  movi    a2, 1
    movi    a3, 0
    simcall
5:  j       5b

/* put_line(name, value): "name=0x%08x\n" on UART0. */
    .align 4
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
banner: .asciz "esp32probe"
    .global n0, n1, n2, n3, n4, n5, n6, n7, n8, n9, n10, n11, n12, n13, n14, n15, n16, n17, n18, n19, n20, n21, n22, n23, n24, n25, n26, n27, n28, n29, n30, n31, n32, n33
n0:  .asciz "ps"
n1:  .asciz "windowbase"
n2:  .asciz "windowstart"
n3:  .asciz "a1"
n4:  .asciz "vecbase"
n5:  .asciz "prid"
n6:  .asciz "atomctl"
n7:  .asciz "intenable"
n8:  .asciz "cpenable"
n9:  .asciz "timg0_wdtconfig0"
n10: .asciz "rtc_wdtconfig0"
n11: .asciz "rtc_clk_conf"
n12: .asciz "appcpu_ctrl_a_reset"
n13: .asciz "appcpu_ctrl_b_clkgate"
n14: .asciz "appcpu_ctrl_c_runstall"
n15: .asciz "cpu_per_conf"
n16: .asciz "pro_cache_ctrl"
n17: .asciz "pro_cache_ctrl1"
n18: .asciz "mmu0"
n19: .asciz "mmu77"
n20: .asciz "mmu_set_drom_rc"
n21: .asciz "mmu_set_irom_rc"
n22: .asciz "flash_fn"
n23: .asciz "drom_word"
n24: .asciz "drom_byte1"
n25: .asciz "iram_byte0"
n26: .asciz "timg0_delta"
n27: .asciz "ccount_delta"
n28: .asciz "pro_cache_ctrl_after"
n29: .asciz "pro_cache_ctrl1_after"
n30: .asciz "mmu0_after"
n31: .asciz "mmu77_after"
n32: .asciz "rtc_wdtconfig0_after"
n33: .asciz "rtc_reset_state"
    .align 4
names:
    .word n0, n1, n2, n3, n4, n5, n6, n7, n8, n9, n10, n11, n12, n13, n14
    .word n15, n16, n17, n18, n19, n20, n21, n22, n23, n24, n25, n26, n27
    .word n28, n29, n30, n31, n32, n33, 0

    .section .bss.probe, "aw", @nobits
    .align 4
save: .space 256

    .section .flash.text, "ax"
    .literal .Lmagic, 0x600DC0DE
    .align 4
flash_fn:
    entry   a1, 32
    l32r    a2, .Lmagic
    retw

    .section .drom.data, "a"
    .align 4
drom_word: .word 0xDA7A0001
