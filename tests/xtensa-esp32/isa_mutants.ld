/* The ISA mutants' one function, linked alone where the kernel's code is. */
ENTRY(sos_isa_mutant)
SECTIONS {
    .text 0x40080000 : { *(.literal .literal.* .text .text.*) }
    /DISCARD/ : { *(.xtensa.info) *(.comment) }
}
