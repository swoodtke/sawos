/* User-mode payload: a read of the performance monitor control register `PMCR_EL0`.
 *
 * One character through the System op shows the payload runs, then it reads
 * the register with `mrs`. `PMUSERENR_EL0.EN` is clear, which leaves EL0 no
 * access to the performance monitors, so the `mrs` traps (ESR class 0x18) and the kernel reports it as
 * `illegal-instruction`. The line after it never runs.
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

    mrs     x2, pmcr_el0

    /* Unreachable: the read above traps. */
    mov     x8, #OP_DEBUG_PRINT
    mov     x0, #SYSTEM_HANDLE
    mov     x1, #33                 /* '!' */
    svc     #0

    /* A register that was readable ends the run cleanly here, which the case
     * refuses: it expects the fault. */
    mov     x8, #OP_SHUTDOWN
    mov     x0, #SYSTEM_HANDLE
    mov     x1, #0
    svc     #0
1:
    b       1b
