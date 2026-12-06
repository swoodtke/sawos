// Where the RAM pool is on each Xtensa board: the one number a map test's
// config carries. `tests/poolbase_riscv32.c` says why this is C and why a
// program knows it at all.
//
// It mirrors `tools/sos_runner.py`'s `pool_base` / `pool_len` for each board
// and the pool row the board's `lib.saw` lays out above the child region. The
// two boards share this file, and the process's link script tells them apart:
// `SOS_FLASH_DBUS` is where flash offset 0 is in the data window, which the
// image builder writes into every script (`hal/xtensa-esp32/ABI.md` §2).

extern char SOS_FLASH_DBUS[];

#define ESP32_FLASH_DBUS 0x3F400000UL

static int on_esp32(void) {
    return (unsigned long)SOS_FLASH_DBUS == ESP32_FLASH_DBUS;
}

unsigned long sos_test_pool_base(void) {
    return on_esp32() ? 0x3FFF2000UL : 0x3FCE0000UL;
}

unsigned long sos_test_pool_len(void) {
    return on_esp32() ? 0x0000E000UL : 0x00010000UL;
}
