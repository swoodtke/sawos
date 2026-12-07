/* The link of `clock_mutants.c`'s objects for `check_esp32_clock_iram`'s image
 * clause: the switch (`CLOCK_AT`) and the windowed-call stub (`STUB_AT`), each
 * put where the case says, which the runner defines with `--defsym`. Each is
 * a segment of its own, so either address may be the higher. */

PHDRS {
    clock PT_LOAD;
    stub PT_LOAD;
}

SECTIONS {
    .clock CLOCK_AT : {
        *(.literal.iram)
        *(.text.iram)
    } :clock
    .stub STUB_AT : {
        *(.iram.text.stub)
    } :stub
}
