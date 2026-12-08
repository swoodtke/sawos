// Where the RAM pool's frames are on each Xtensa board: the physical address
// a pin of the pool's first allocation answers. It mirrors
// `tools/sos_runner.py`'s `pool_base` for each board, and
// `tests/poolbase_riscv32.c` says why a test carries such a number in C. The
// two boards share this file, as `tests/poolbase_xtensa.c` says.

extern char SOS_FLASH_DBUS[];

unsigned long sos_test_pool_frames(void) {
    return (unsigned long)SOS_FLASH_DBUS == 0x3F400000UL ? 0x3FFF2000UL
                                                         : 0x3FCDEE30UL;
}
