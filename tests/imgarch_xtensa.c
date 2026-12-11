// The architecture tag a root-written image carries (`imgformat`'s
// `SosimgArch`): Xtensa's, on every Xtensa board. See
// `tests/imgarch_riscv32.c`.
unsigned long sos_test_image_arch(void) { return 3; }
