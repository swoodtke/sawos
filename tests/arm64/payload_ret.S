/* A payload whose first instruction is a `ret`.
 *
 * Nothing runs it as user code. A harness kernel branches to it from EL1 to
 * see whether the page is executable: a `ret` comes straight back, so only a
 * page the CPU refuses to fetch from stops the run.
 */

    .section .payload, "ax", @progbits
    .balign 4
    .globl _umode_payload
_umode_payload:
    ret
