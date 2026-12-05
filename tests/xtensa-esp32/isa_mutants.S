/* One function holding the opcode a mutant case names, for the runner's ISA
 * checks to refuse (the ESP32 smoke's `isa_*` cases). Built with exactly one
 * of the MUT_* names defined, or none for the clean fixture, and linked alone
 * by `isa_mutants.ld`:
 *
 *   MUT_DFP_READ   `rur` of a register of the ESP32's DFP assist, whose state
 *                  no trap saves (built for the ESP32, whose core has it)
 *   MUT_DFP_WRITE  `wur` of another
 *   MUT_PIE        a PIE instruction, which the S3's core has and the ESP32's
 *                  lacks (built for the S3, whose assembler takes it)
 */

    .text
    .align  4
    .global sos_isa_mutant
    .type   sos_isa_mutant, @function
sos_isa_mutant:
#if defined(MUT_DFP_READ)
    rur     a2, f64r_lo
#elif defined(MUT_DFP_WRITE)
    wur     a2, f64s
#elif defined(MUT_PIE)
    ee.zero.q q0
#else
    nop
#endif
    ret
    .size   sos_isa_mutant, . - sos_isa_mutant
