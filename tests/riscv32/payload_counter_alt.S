/* U-mode payload: a read of the cycle counter.
 *
 * One character through the System op shows the payload runs, then it reads
 * the counter with `rdcycle`. The process holds no clock, and `mcounteren`
 * leaves U-mode no access to the counters, so the read is an illegal
 * instruction (mcause 2). The line after it never runs.
 */

    .equ SYSTEM_HANDLE,     1       /* the boot handle, also arriving in a0 */
    .equ OP_DEBUG_PRINT,    0
    .equ OP_SHUTDOWN,       1

    .section .payload, "ax", @progbits
    .balign 4
    .globl _umode_payload
_umode_payload:
    li      a7, OP_DEBUG_PRINT
    li      a0, SYSTEM_HANDLE
    li      a1, 'C'
    ecall

    rdcycle a2

    /* Unreachable: the read above traps. */
    li      a7, OP_DEBUG_PRINT
    li      a0, SYSTEM_HANDLE
    li      a1, '!'
    ecall

    /* A counter that was readable ends the run cleanly here, which the case
     * refuses: it expects the fault. */
    li      a7, OP_SHUTDOWN
    li      a0, SYSTEM_HANDLE
    li      a1, 0
    ecall
1:
    j       1b
