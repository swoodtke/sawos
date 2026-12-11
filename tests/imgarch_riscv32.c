// The architecture tag a root-written image carries (`imgformat`'s
// `SosimgArch`): riscv32's. One file per architecture, for the reason
// `tests/poolbase_riscv32.c` gives: a program cannot name the tag any other
// way.
unsigned long sos_test_image_arch(void) { return 1; }
