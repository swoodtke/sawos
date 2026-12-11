// The architecture tag a root-written image carries (`imgformat`'s
// `SosimgArch`): arm64's. See `tests/imgarch_riscv32.c`.
unsigned long sos_test_image_arch(void) { return 2; }
