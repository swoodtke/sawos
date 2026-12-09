/* The shared script, then the writable segment lengthened to the stack
 * grant's bottom: a stack that runs past it writes memory the process owns,
 * as it does in an image whose region is sized to its need, and not into the
 * gap a test image's fixed region leaves, where the hardware stops it first.
 * The padding is `NOLOAD`, so it costs the image nothing.
 */
INCLUDE ../../hal/riscv32/user/user.ld

SECTIONS {
    .stackpad (NOLOAD) : {
        . = SOS_REGION_BASE + SOS_REGION_LEN - SOS_STACK_LEN;
    } > REGION
}
