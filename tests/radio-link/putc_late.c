// An entries unit that makes a library call before it installs the ROM's
// character output: a ROM print from that call reaches UART0.
// `radio_link_mutant_putc_late` reads only the order of the calls below, as it
// reads `entries.c`'s; the check must refuse it.

void radio_link_entries(void) {
    esp_wifi_init_internal(0);
    radio_rom_putc_install(0, 0);
}
