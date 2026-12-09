/* One function holding a read of a register of the ESP32's DFP assist, whose
 * state no trap saves. The child's `_start` calls it so that the link keeps
 * it. */

    .text
    .align  4
    .global sos_isa_mutant
    .type   sos_isa_mutant, @function
sos_isa_mutant:
    rur     a2, f64r_lo
    ret
    .size   sos_isa_mutant, . - sos_isa_mutant
