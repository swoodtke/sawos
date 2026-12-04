// The cycle counter, for the IPC profile's two programs.
//
// C because: `rsr` names the special register in the instruction, which Saw
// cannot spell. CCOUNT advances once per CPU cycle on a part, and a program
// may read it from user mode on this core (hal/xtensa-esp32s3/ABI.md §5e).

typedef unsigned int u32;

u32 sos_prof_ccount(void) {
    u32 v;
    __asm__ volatile("rsr %0, ccount" : "=a"(v));
    return v;
}
