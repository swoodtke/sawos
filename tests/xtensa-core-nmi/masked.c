// The ESP32-S3's masked spin, for the `s3_core_nmi` case: a thread raises its
// own INTLEVEL to 15 (the core has no privilege to deny `rsil`, ABI.md §5e),
// which masks every interrupt it could take, says so in `*flag`, and spins
// for good. Only a non-maskable interrupt takes its core from it after that.
// C for the one instruction Saw has no spelling for.

typedef unsigned int u32;

void sos_spin_masked(volatile u32 *flag) {
    u32 old;
    __asm__ volatile("rsil %0, 15" : "=a"(old) : : "memory");
    __asm__ volatile("memw" : : : "memory");
    *flag = 1;
    __asm__ volatile("memw" : : : "memory");
    for (;;) {
    }
}
