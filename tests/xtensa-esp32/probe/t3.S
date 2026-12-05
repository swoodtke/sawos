/* One TIMG timer alone under the emulator: arm LEVEL|ALARM 400 counts ahead,
 * read back the alarm and config, poll INT_RAW (bounded), print what was seen.
 * -DTB=OFFSET picks the timer within its group (0 timer 0, 0x24 timer 1),
 * -DLACT the group's LACT timer, -DTIMGBASE the group (TIMG1 is 0x3FF60000)
 * and -DALU_SPIN a poll that does not read the device on every pass. */
    .equ UART0, 0x3FF40000
#ifndef TIMGBASE
#define TIMGBASE 0x3FF5F000
#endif
    .equ TIMG0, TIMGBASE
    .equ RTCC,  0x3FF48000
    .equ WDT_KEY, 0x50D83AA1
#ifndef TB
#define TB 0
#endif
#ifdef LACT
#define CFG 0x70
#define LO 0x78
#define UPD 0x80
#define ALO 0x84
#define AHI 0x88
#else
#define CFG (TB + 0x00)
#define LO (TB + 0x04)
#define UPD (TB + 0x0C)
#define ALO (TB + 0x10)
#define AHI (TB + 0x14)
#endif
    .macro REC off, reg
    l32r    a15, .Lsave
    s32i    \reg, a15, \off * 4
    .endm
    .section .text.probe, "ax"
    .literal .Lsave, save
    .literal .Ltimg0, TIMG0
    .literal .Lrtcc, RTCC
    .literal .Lkey, WDT_KEY
    .literal .Lrun, 0xC0004C00
    .literal .Lupd, 0x80000000
    .literal .Lspin, 3000000
    .literal .Lnames, names
    .literal .Lput, put_line
    .literal .Luart, UART0
    .literal .Lbanner, banner
    .align 4
    .global _entry, save
_entry:
    entry   a1, 64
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
    movi    a3, 0xC0
    slli    a3, a3, 24          /* EN | INCREASE, divider 0 -> 65536? no: */
    l32r    a3, .Lrun
    movi    a6, -3073           /* ~(ALARM|LEVEL) */
    and     a3, a3, a6
    s32i    a3, a4, CFG
    movi    a3, 15
    s32i    a3, a4, 0x98
    s32i    a3, a4, 0xA4
    memw
    l32r    a3, .Lupd
    s32i    a3, a4, UPD
    memw
    l32i    a5, a4, LO
    REC     0, a5
    addmi   a5, a5, 0x200       /* 512 counts ahead */
    s32i    a5, a4, ALO
    movi    a3, 0
    s32i    a3, a4, AHI
    memw
    l32r    a3, .Lrun
    s32i    a3, a4, CFG
    memw
    l32i    a3, a4, ALO
    REC     1, a3
    l32i    a3, a4, CFG
    REC     2, a3
    rsr     a3, ccount
    addmi   a3, a3, 0x400
    wsr     a3, ccompare0
    rsync
    l32r    a6, .Lspin
    mov     a7, a6
#ifdef ALU_SPIN
1:  addi    a6, a6, -1
    bnez    a6, 1b
    l32i    a3, a4, 0x9C
#else
1:  l32i    a3, a4, 0x9C
    bnez    a3, 2f
    addi    a6, a6, -1
    bnez    a6, 1b
#endif
2:  REC     3, a3
    sub     a7, a7, a6
    REC     4, a7
    l32r    a3, .Lupd
    s32i    a3, a4, UPD
    memw
    l32i    a5, a4, LO
    REC     5, a5
    rsr     a3, interrupt
    REC     6, a3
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
    .global banner, names, m0, m1, m2, m3, m4, m5, m6
banner: .asciz "t3"
m0: .asciz "count_at_arm"
m1: .asciz "alarmlo_readback"
m2: .asciz "config_readback"
m3: .asciz "int_raw"
m4: .asciz "polls"
m5: .asciz "count_after"
m6: .asciz "interrupt_sr"
    .align 4
names: .word m0, m1, m2, m3, m4, m5, m6, 0
    .section .bss.probe, "aw", @nobits
    .align 4
save: .space 64
