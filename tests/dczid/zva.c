// The zero-block control of EL0, which a Saw program cannot name: the register
// that says whether `dc zva` is permitted and how long its block is, and the
// instruction itself.

#define PAGE 4096UL

// A page-aligned buffer, so a block of any length the register can name
// (at most 2 KiB) lies inside it.
static unsigned char buffer[2 * PAGE] __attribute__((aligned(4096)));

// `DCZID_EL0`: bit 4 is `DZP` (zeroing prohibited), bits 3:0 the block's
// length as a power of two in words.
unsigned long sos_dczid(void) {
    unsigned long value;
    __asm__ volatile("mrs %0, dczid_el0" : "=r"(value));
    return value;
}

// Fill the buffer with 0xA5, zero the block at its start with `dc zva`, and
// answer the bytes the instruction zeroed: the block's length when it zeroed
// exactly the block and left the byte after it alone, else 0. Call it only
// when `DZP` reads clear, since with it set the instruction traps.
unsigned long sos_dc_zva_block(void) {
    unsigned long block = 4UL << (sos_dczid() & 0xf);
    for (unsigned long i = 0; i < sizeof buffer; i++) {
        buffer[i] = 0xA5;
    }
    __asm__ volatile("dc zva, %0" : : "r"(buffer) : "memory");
    for (unsigned long i = 0; i < block; i++) {
        if (buffer[i] != 0) {
            return 0;
        }
    }
    return buffer[block] == 0xA5 ? block : 0;
}
