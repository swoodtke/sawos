// The fixture `check_esp32_clock_iram` is held to (tools/sos_runner.py, the
// `clock_iram_*` cases): `hal/xtensa-esp32/kernel/clock.c` with one slip added
// per mutant, each of which can be fetched through the flash cache while the
// switch moves APB. `MUT_NONE` adds nothing and must pass.
//
//   MUT_TABLE   a table in read-only data, which the cache serves from flash;
//   MUT_HELPER  a call to a function that is not the windowed-call stub;
//   MUT_NOIRAM  a function in an ordinary text section, which is flash code.
//
// The cases that link an image (`clock_mutants.ld`) put the switch and the
// windowed-call stub where they say. `STUB_ONLY` compiles the stub alone, in
// the section the stub's own is in, so the link has one to place.

#ifdef STUB_ONLY

typedef unsigned int u32;

__attribute__((section(".iram.text.stub")))
u32 sos_windowed_call(u32 fn, u32 a, u32 b, u32 c, u32 d, u32 e, u32 f) {
    return fn + a + b + c + d + e + f;
}

#else

#include "../../hal/xtensa-esp32/kernel/clock.c"

#ifdef MUT_TABLE
static const u32 slips[8] = {7, 91, 13, 1000, 5, 77, 2, 31};

IRAM u32 sos_clock_mutant(u32 i) {
    return slips[i & 7];
}
#endif

#ifdef MUT_HELPER
extern u32 sos_clock_outside(u32 i);

IRAM u32 sos_clock_mutant(u32 i) {
    return sos_clock_outside(i);
}
#endif

#ifdef MUT_NOIRAM
u32 sos_clock_mutant(u32 i) {
    return i + REG(UART0_STATUS);
}
#endif

#endif
