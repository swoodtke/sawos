/* The shared script, then the writable segment lengthened to the stack
 * grant's bottom, as the riscv32 sibling says: a stack that runs past it
 * writes memory the process owns.
 */
INCLUDE ../../hal/arm64/user/user.ld

SECTIONS {
    .stackpad (NOLOAD) : {
        . = 0x40200000 + SOS_REGION_LEN - SOS_STACK_LEN;
    } > IMAGE
}
