/* Timed loads for the ESP32's flash probes (`cache_probe.saw`,
 * `flash_clock.saw`): word loads at a stride, each timed twice, with CCOUNT
 * and with TIMG0's counter.
 *
 * Two clocks, because a load timed this way reads the same few CCOUNT cycles
 * on the part whether it hits or fills a line. TIMG0 keeps counting
 * whatever the core does, so a fill shows in its delta. The probes print
 * both.
 *
 * `probe_timed_loads` runs from IRAM, so that fetching its own instructions
 * never touches the flash cache the loads are measuring. It makes `rounds`
 * passes over `count` addresses, `stride` bytes apart from `base`, and
 * records for each load two words in `probe_times` (`TIMES_MAX` words): the
 * CCOUNT cycles the load took, and the TIMG0 counts between a read of the
 * counter before the load and one after it. Entry `r * count + i` is load `i`
 * of pass `r`. The load is followed by `memw`, which waits for it, and its
 * result is used before the second CCOUNT read. TIMG0 is read as `lib.saw`
 * reads it: T0UPDATE's bit 31 latches the count and reads 1 until the latch
 * is done, then T0LO holds it. The counter must be running; the probes start
 * it by reading the HAL's clock before the first call. Each TIMG0 delta
 * includes the two latches' own cost, which a hit shows. Interrupts are
 * masked, as in every kernel at its entry, so nothing runs between two reads.
 *
 * `probe_time` and `probe_timg` read one load's two words back; they run from
 * flash like the rest of the kernel, after the sweep is done.
 *
 * Every literal names a global symbol or a constant: the assembler resolves a
 * reference to a local label in a named section as the section's start.
 */

    .equ TIMES_MAX,     2048
    .equ TIMG0_BASE,    0x3FF5F000
    .equ T0LO,          0x04
    .equ T0UPDATE,      0x0C

    .section .bss.probe, "aw", %nobits
    .balign 4
    .global probe_times
probe_times:
    .space  TIMES_MAX * 4

    .section .text.iram, "ax"
    .literal .Ltimes_iram, probe_times
    .literal .Ltimg_iram, TIMG0_BASE

/* Latch TIMG0's count and read it into `\dst`. Uses a9; a11 holds the base. */
    .macro TIMG_READ dst
    movi    a9, 1
    slli    a9, a9, 31
    s32i    a9, a11, T0UPDATE
1:  l32i    a9, a11, T0UPDATE
    bltz    a9, 1b
    l32i    \dst, a11, T0LO
    .endm

/* u32 probe_timed_loads(u32 base, u32 stride, u32 count, u32 rounds): returns
 * 0. a2 base, a3 stride, a4 count, a5 rounds; a6 the next entry, a7 the
 * address, a8 the loads left in a pass, a9 scratch, a10 the second TIMG0
 * read, a11 TIMG0's base; a12 the first TIMG0 read, a13 the first CCOUNT, a14
 * the loaded word, a15 the CCOUNT delta (a12 to a15 are callee-saved and
 * kept on the stack). */
    .balign 4
    .global probe_timed_loads
probe_timed_loads:
    addi    a1, a1, -16
    s32i    a12, a1, 0
    s32i    a13, a1, 4
    s32i    a14, a1, 8
    s32i    a15, a1, 12
    l32r    a6, .Ltimes_iram
    l32r    a11, .Ltimg_iram
    beqz    a4, 4f
3:  beqz    a5, 4f
    mov     a7, a2
    mov     a8, a4
2:  TIMG_READ a12
    rsr     a13, ccount
    l32i    a14, a7, 0
    memw
    or      a14, a14, a14
    rsr     a15, ccount
    sub     a15, a15, a13
    TIMG_READ a10
    sub     a10, a10, a12
    s32i    a15, a6, 0
    s32i    a10, a6, 4
    addi    a6, a6, 8
    add     a7, a7, a3
    addi    a8, a8, -1
    bnez    a8, 2b
    addi    a5, a5, -1
    j       3b
4:  l32i    a12, a1, 0
    l32i    a13, a1, 4
    l32i    a14, a1, 8
    l32i    a15, a1, 12
    addi    a1, a1, 16
    movi    a2, 0
    ret

    .section .text.probe, "ax"
    .literal .Ltimes, probe_times

/* u32 probe_time(u32 index): the CCOUNT cycles of load `index`. */
    .balign 4
    .global probe_time
probe_time:
    l32r    a3, .Ltimes
    addx8   a3, a2, a3
    l32i    a2, a3, 0
    ret

/* u32 probe_timg(u32 index): the TIMG0 counts of load `index`. */
    .balign 4
    .global probe_timg
probe_timg:
    l32r    a3, .Ltimes
    addx8   a3, a2, a3
    l32i    a2, a3, 4
    ret
