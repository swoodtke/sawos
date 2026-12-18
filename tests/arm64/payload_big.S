/* A payload that is three megabytes of zeros after its first word.
 *
 * It rides `.payload` like every raw payload, so the images section grows past
 * the 2 MiB block the kernel's own code leaves executable. Nothing runs it:
 * the case that uses it only reads how the linear map holds its pages.
 */

    .section .payload, "ax", @progbits
    .balign 4
    .globl _umode_payload
_umode_payload:
    .fill 0x300000, 1, 0
