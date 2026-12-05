ENTRY(_entry)
SECTIONS {
    .iram 0x40080400 : { *(.literal.probe) *(.text.probe) . = ALIGN(4); }
    .dram 0x3FFB0000 : { *(.rodata.probe) . = ALIGN(4); }
    .bss (NOLOAD) : { *(.bss.probe) }
    /DISCARD/ : { *(.xtensa.info) *(.comment) }
}
