/* A payload that is twenty-eight megabytes of zeros after its first word.
 *
 * It rides `.payload` like every raw payload, so the images section grows past
 * root's region and the kernel's link refuses it. The case that uses it never
 * boots.
 */

    .section .payload, "ax", @progbits
    .balign 4
    .globl _umode_payload
_umode_payload:
    .fill 0x1C00000, 1, 0
