/* User-mode payload: a read of the physical counter.
 *
 * One character through the System op shows the payload runs, then it reads
 * `CNTPCT_EL0`. The process holds no clock, and `CNTKCTL_EL1` leaves EL0 no
 * access to the counter, so the `mrs` traps (ESR class 0x18) and the kernel
 * reports it as `illegal-instruction`, the same name riscv32 gives a `time`
 * read. The line after it never runs.
 */

    .equ SYSTEM_HANDLE,     1       /* the boot handle, also arriving in x0 */
    .equ OP_DEBUG_PRINT,    0
    .equ OP_SHUTDOWN,       1

    .section .payload, "ax", @progbits
    .balign 4
    .globl _umode_payload
_umode_payload:
    mov     x8, #OP_DEBUG_PRINT
    mov     x0, #SYSTEM_HANDLE
    mov     x1, #67                 /* 'C' */
    svc     #0

    mrs     x2, cntpct_el0

    /* Unreachable: the read above traps. */
    mov     x8, #OP_DEBUG_PRINT
    mov     x0, #SYSTEM_HANDLE
    mov     x1, #33                 /* '!' */
    svc     #0

    /* A counter that was readable ends the run cleanly here, which the case
     * refuses: it expects the fault. */
    mov     x8, #OP_SHUTDOWN
    mov     x0, #SYSTEM_HANDLE
    mov     x1, #0
    svc     #0
1:
    b       1b
