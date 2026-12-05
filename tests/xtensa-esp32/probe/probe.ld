ENTRY(_entry)
SECTIONS {
    .iram 0x40080400 : { *(.literal.probe) *(.text.probe) . = ALIGN(4); }
    .dram 0x3FFB0000 : { *(.rodata.probe) . = ALIGN(4); }
    .bss (NOLOAD) : { *(.bss.probe) }
    .flashtext 0x400D0000 : { *(.flash.literal) *(.flash.text.literal) *(.flash.text) . = ALIGN(4); }
    .flashdata 0x3F600000 : AT(0x40200000) { *(.drom.data) }
    /DISCARD/ : { *(.xtensa.info) *(.comment) }
}
