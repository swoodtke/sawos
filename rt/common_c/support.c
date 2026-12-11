// SOS common runtime support: the two things Saw cannot supply itself.
//
// 1. The arena's extent. Saw cannot take a linker symbol's address, so the
//    two accessors at the foot of this file read the arena bounds that the
//    linker scripts define.
//
// 2. The 32-bit word atomics. The language assigns the atomic routines to the
//    environment on a target whose word compare-and-swap is no instruction
//    (riscv32 without the A extension, the ESP32-C3). Elsewhere the compiler
//    inlines atomic instructions, nothing references these, and
//    `--gc-sections` drops them.
//
// Both sides link this file (the kernel through `_build_shared`, every process
// image through its manifest's `[sos.<triple>] native`).

typedef unsigned int   u32;
typedef unsigned long  usize;   // matches platform `Int` (ilp32 and LP64)

// ---- word atomics ---------------------------------------------------------
//
// Plain read-modify-write, for a target whose word compare-and-swap is no
// instruction. It is correct only while nothing else can touch the same word
// between the read and the write: no involuntary switch, no interrupt
// handler and no other core. Nothing here enforces that. In the kernel the
// kernel lock and interrupts masked in it hold it, on a board of one core;
// in a user process whose threads share a refcount it holds only while
// nothing preempts them. An armed scheduler tick, an interrupt handler
// touching a refcount, or a second core each invalidates every function
// below, and they must be replaced together. No board with a second core
// uses them: every target that has one inlines its atomic instructions.
//
// The _4 family is what a 32-bit target needs; a 64-bit target that lowered
// atomics to libcalls would add _8 beside it.

u32 __atomic_load_4(const volatile void *ptr, int memorder) {
    (void)memorder;
    return *(const volatile u32 *)ptr;
}

void __atomic_store_4(volatile void *ptr, u32 val, int memorder) {
    (void)memorder;
    *(volatile u32 *)ptr = val;
}

u32 __atomic_fetch_add_4(volatile void *ptr, u32 val, int memorder) {
    (void)memorder;
    volatile u32 *p = (volatile u32 *)ptr;
    u32 old = *p;
    *p = old + val;
    return old;
}

u32 __atomic_fetch_sub_4(volatile void *ptr, u32 val, int memorder) {
    (void)memorder;
    volatile u32 *p = (volatile u32 *)ptr;
    u32 old = *p;
    *p = old - val;
    return old;
}

// On failure the current value goes to `*expected`, as the libcall contract
// requires. The sized libcall takes no `weak` argument and both orders are
// ignored, like `memorder` above.
_Bool __atomic_compare_exchange_4(volatile void *ptr, void *expected,
                                  u32 desired, int success_order,
                                  int failure_order) {
    (void)success_order;
    (void)failure_order;
    volatile u32 *p = (volatile u32 *)ptr;
    u32 *e = (u32 *)expected;
    u32 old = *p;
    if (old == *e) {
        *p = desired;
        return 1;
    }
    *e = old;
    return 0;
}

// ---- the arena's extent ---------------------------------------------------
//
// `sosrt`'s arena is a linker region, so a package can choose its size
// without conditional compilation, which this toolchain does not have. Each
// linker script reserves `[_arena_start, _arena_end)` inside `.bss` under a
// `PROVIDE`d `ARENA_SIZE`; the two functions below read that extent back.
//
// `extern unsigned char sym[]` is the idiom for a linker symbol: an array's
// name is its address, so nothing here dereferences storage that does not
// exist. The size is the difference of two real addresses rather than an
// absolute `ARENA_SIZE` symbol, matching what `sink.c` does for `.payload`.

extern unsigned char _arena_start[];
extern unsigned char _arena_end[];

usize sos_arena_base(void) { return (usize)_arena_start; }

usize sos_arena_size(void) { return (usize)(_arena_end - _arena_start); }

// ---- memcpy, memset, memmove ------------------------------------------------
//
// The compiler calls these to copy and zero values (a record handed through a
// frame, an array initialised). The language's own definitions are weak and
// copy a byte at a time; these are the environment's, which win at the link,
// and move a word at a time when the addresses allow it. A word access on
// a target that traps an unaligned one is made only when every address it
// touches is aligned, so a byte-aligned buffer takes the byte loop. Each is
// built without the builtin forms so a loop here is never rewritten into a
// call of the routine it implements.

typedef u32 __attribute__((may_alias)) word_t;

#define SOS_NO_BUILTIN __attribute__((no_builtin))

SOS_NO_BUILTIN void *memcpy(void *dst, const void *src, usize n) {
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    // Both addresses misaligned the same way: bytes up to the first aligned
    // address, then words.
    if ((((usize)d ^ (usize)s) & (sizeof(word_t) - 1)) == 0) {
        while (n != 0 && (((usize)d) & (sizeof(word_t) - 1)) != 0) {
            *d++ = *s++;
            n--;
        }
    }
    if ((((usize)d | (usize)s) & (sizeof(word_t) - 1)) == 0) {
        while (n >= 4 * sizeof(word_t)) {
            word_t a = ((const word_t *)s)[0];
            word_t b = ((const word_t *)s)[1];
            word_t c = ((const word_t *)s)[2];
            word_t e = ((const word_t *)s)[3];
            ((word_t *)d)[0] = a;
            ((word_t *)d)[1] = b;
            ((word_t *)d)[2] = c;
            ((word_t *)d)[3] = e;
            d += 4 * sizeof(word_t);
            s += 4 * sizeof(word_t);
            n -= 4 * sizeof(word_t);
        }
        while (n >= sizeof(word_t)) {
            *(word_t *)d = *(const word_t *)s;
            d += sizeof(word_t);
            s += sizeof(word_t);
            n -= sizeof(word_t);
        }
    }
    while (n != 0) {
        *d++ = *s++;
        n--;
    }
    return dst;
}

SOS_NO_BUILTIN void *memset(void *dst, int c, usize n) {
    unsigned char *d = (unsigned char *)dst;
    unsigned char byte = (unsigned char)c;
    if ((((usize)d) & (sizeof(word_t) - 1)) == 0) {
        word_t w = byte;
        w |= w << 8;
        w |= w << 16;
        while (n >= 4 * sizeof(word_t)) {
            ((word_t *)d)[0] = w;
            ((word_t *)d)[1] = w;
            ((word_t *)d)[2] = w;
            ((word_t *)d)[3] = w;
            d += 4 * sizeof(word_t);
            n -= 4 * sizeof(word_t);
        }
        while (n >= sizeof(word_t)) {
            *(word_t *)d = w;
            d += sizeof(word_t);
            n -= sizeof(word_t);
        }
    }
    while (n != 0) {
        *d++ = byte;
        n--;
    }
    return dst;
}

SOS_NO_BUILTIN void *memmove(void *dst, const void *src, usize n) {
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    if ((usize)d <= (usize)s || (usize)d >= (usize)s + n) {
        return memcpy(dst, src, n);
    }
    // Overlapping with the destination above the source: copy downward.
    d += n;
    s += n;
    if ((((usize)d | (usize)s) & (sizeof(word_t) - 1)) == 0) {
        while (n >= sizeof(word_t)) {
            d -= sizeof(word_t);
            s -= sizeof(word_t);
            *(word_t *)d = *(const word_t *)s;
            n -= sizeof(word_t);
        }
    }
    while (n != 0) {
        *--d = *--s;
        n--;
    }
    return dst;
}
