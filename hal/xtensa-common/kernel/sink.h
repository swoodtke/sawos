// What the shared `sink.c` and a board's own C both use: the word type, and
// the stop of the machine, which a board's fault report makes in place.

#ifndef SOS_XTENSA_SINK_H
#define SOS_XTENSA_SINK_H

typedef unsigned int u32;

// The linker constant that says whether `simcall` may be executed: 1 in an
// image linked for the emulator, which answers it, and 0 in a board image,
// which has no debugger to. It is read as an address, so it is weak: the
// compiler cannot assume its address is non-zero.
extern unsigned char _sos_semihosting[] __attribute__((weak));

// Stop the emulator with `status`: semihosting reads its call number and
// argument from fixed registers, and under QEMU's `-semihosting`, SYS_exit
// (a2 = 1) ends the emulator with the status in a3. Without it QEMU logs the
// call and returns, so every caller follows this with a halt of its own.
//
// A board has no debugger to answer `simcall`, and what the instruction does
// there is not established, so a board image never executes it: the image is
// linked with `_sos_semihosting` at 0 and this returns at once, leaving the
// caller's halt.
static inline void sos_sim_exit_inline(u32 status) {
    if ((u32)(unsigned long)_sos_semihosting == 0) {
        return;
    }
    register u32 a2 __asm__("a2") = 1;
    register u32 a3 __asm__("a3") = status;
    __asm__ volatile("simcall" : "+a"(a2) : "a"(a3) : "memory");
}

#endif
