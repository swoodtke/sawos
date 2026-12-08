/* User-mode payload: what the periodic tick costs the code it interrupts.
 *
 * The loop reads CCOUNT back to back and keeps every gap between two reads
 * that is over GAP_MIN cycles: each is the time one trap took from the loop,
 * the tick's whole path (entry, handler, comparator re-arm, return) and the
 * cache fills it caused included. `rsr` of a special register needs no
 * privilege on this core, which has none to give (ABI.md §5): user mode runs
 * at ring 0.
 *
 * The first WARM gaps are dropped, so the caches hold the tick path. The next
 * N are stored in a table, with the CCOUNT and SYSTIMER spans they cover, and
 * the payload sorts the table and prints one line, every number in hex:
 *
 *   SOS tickcost: n=N min=.. med=.. p99=.. max=.. sum=.. span=.. wall=..
 *
 * `n` is the gaps kept (a gap is a tick the loop saw), `min` to `max` are the
 * sorted table's smallest, middle, 99th-percentile and largest gap in CPU
 * cycles, `sum` their total, `span` the CPU cycles from the first kept gap's
 * end to the last's, and `wall` the SYSTIMER's 16 MHz ticks over the same
 * stretch, so span / wall * 16 is the CPU's clock in MHz and sum / span is the
 * share of the CPU the ticks took. `n` ticks over `wall` shows a missed or
 * late tick: at a 1 ms period `wall` is about `n` * 16000.
 *
 * It touches memory (the table, in DRAM, which the Flat tier leaves open) and
 * the SYSTIMER (UNIT0, read by handshake) and stops the machine with a System
 * op, which ends the run through `exit_pass`.
 */

    .equ SYSTEM_HANDLE,     1
    .equ OP_DEBUG_PRINT,    0
    .equ OP_SHUTDOWN,       1
    .equ GAP_MIN,           64
    .equ WARM,              200
    .equ N,                 2000
    .equ SYSTIMER_OP,       0x60023004
    .equ UNIT0_UPDATE,      0x40000000

    /* Print the character \c. Clobbers a2, a3, a8. */
    .macro CH c
    movi    a8, OP_DEBUG_PRINT
    movi    a2, SYSTEM_HANDLE
    movi    a3, \c
    syscall
    .endm

    /* Read SYSTIMER's UNIT0 low word into \dst. Clobbers a2, a3, a8. */
    .macro SYSNOW dst
    l32r    a2, L_systimer
    l32r    a3, L_update
    s32i    a3, a2, 0
1:
    l32i    a8, a2, 0
    extui   a8, a8, 29, 1
    beqz    a8, 1b
    l32i    \dst, a2, 0x40
    .endm

    /* Print the word at \off of the results table, as eight hex digits. */
    .macro VALUE_AT_RESULT off
    l32r    a9, L_results
    l32i    a6, a9, \off
    call0   puthex
    .endm

    .section .bss, "aw", @nobits
    .balign 4
gaps:
    .space  4 * N
results:
    .space  4 * 4

    .section .payload, "ax"
    .balign 4
    .globl _umode_payload
_umode_payload:
    j       start
    /* The addresses the code needs, as literals `l32r` reads back. */
    .balign 4
L_gaps:     .word gaps
L_results:  .word results
L_med:      .word gaps + 4 * (N / 2)
L_p99:      .word gaps + 4 * (N * 99 / 100)
L_max:      .word gaps + 4 * (N - 1)
L_systimer: .word SYSTIMER_OP
L_update:   .word UNIT0_UPDATE
start:
    l32r    a9, L_gaps
    movi    a10, GAP_MIN
    movi    a11, WARM
    movi    a13, 0              /* sum of the kept gaps */
    movi    a7, 0               /* gaps seen */
    rsr     a4, ccount
collect:
    rsr     a5, ccount
    sub     a6, a5, a4
    mov     a4, a5
    bltu    a6, a10, collect
    addi    a7, a7, 1
    bltu    a7, a11, collect    /* still warming up */
    bne     a7, a11, keep
    /* The last warm-up gap: the window starts where it ended. */
    mov     a12, a5
    SYSNOW  a14
    j       collect
keep:
    s32i    a6, a9, 0
    addi    a9, a9, 4
    add     a13, a13, a6
    movi    a2, (WARM + N) / 2
    add     a2, a2, a2
    bne     a7, a2, collect
    /* The last kept gap: the window ends where it ended. */
    sub     a12, a5, a12
    SYSNOW  a15
    sub     a15, a15, a14
    l32r    a9, L_results
    s32i    a12, a9, 0          /* span */
    s32i    a15, a9, 4          /* wall */
    s32i    a13, a9, 8          /* sum */

    /* Insertion sort of the table, ascending. */
    l32r    a9, L_gaps
    movi    a10, 1
    movi    a14, N
outer:
    bgeu    a10, a14, sorted
    addx4   a8, a10, a9
    l32i    a5, a8, 0           /* the key */
    mov     a6, a10
inner:
    beqz    a6, place
    addx4   a8, a6, a9
    addi    a8, a8, -4
    l32i    a15, a8, 0
    bgeu    a5, a15, place
    s32i    a15, a8, 4
    addi    a6, a6, -1
    j       inner
place:
    addx4   a8, a6, a9
    s32i    a5, a8, 0
    addi    a10, a10, 1
    j       outer
sorted:
    l32r    a9, L_results
    l32r    a10, L_gaps
    l32i    a2, a10, 0
    s32i    a2, a9, 12          /* min, parked */

    CH      'S'
    CH      'O'
    CH      'S'
    CH      ' '
    CH      't'
    CH      'i'
    CH      'c'
    CH      'k'
    CH      'c'
    CH      'o'
    CH      's'
    CH      't'
    CH      ':'
    CH      ' '
    CH      'n'
    CH      '='
    movi    a6, N
    call0   puthex
    CH      ' '
    CH      'm'
    CH      'i'
    CH      'n'
    CH      '='
    VALUE_AT_RESULT 12
    CH      ' '
    CH      'm'
    CH      'e'
    CH      'd'
    CH      '='
    l32r    a10, L_med
    l32i    a6, a10, 0
    call0   puthex
    CH      ' '
    CH      'p'
    CH      '9'
    CH      '9'
    CH      '='
    l32r    a10, L_p99
    l32i    a6, a10, 0
    call0   puthex
    CH      ' '
    CH      'm'
    CH      'a'
    CH      'x'
    CH      '='
    l32r    a10, L_max
    l32i    a6, a10, 0
    call0   puthex
    CH      ' '
    CH      's'
    CH      'u'
    CH      'm'
    CH      '='
    VALUE_AT_RESULT 8
    CH      ' '
    CH      's'
    CH      'p'
    CH      'a'
    CH      'n'
    CH      '='
    VALUE_AT_RESULT 0
    CH      ' '
    CH      'w'
    CH      'a'
    CH      'l'
    CH      'l'
    CH      '='
    VALUE_AT_RESULT 4
    CH      '\n'

    movi    a8, OP_SHUTDOWN
    movi    a2, SYSTEM_HANDLE
    movi    a3, 0
    syscall
2:
    j       2b

    /* Print a6 as eight hex digits. Clobbers a2, a3, a7, a8, a11, a12. */
puthex:
    movi    a7, 28
1:
    ssr     a7
    srl     a11, a6
    extui   a11, a11, 0, 4
    movi    a12, 10
    bltu    a11, a12, 3f
    addi    a11, a11, 'a' - 10 - '0'
3:
    addi    a11, a11, '0'
    movi    a8, OP_DEBUG_PRINT
    movi    a2, SYSTEM_HANDLE
    mov     a3, a11
    syscall
    addi    a7, a7, -4
    bgez    a7, 1b
    ret
