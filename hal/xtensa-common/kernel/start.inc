/* The two halves of an Xtensa board's `_start` that are the core's: leaving
 * the ROM's register window, and entering the Saw kernel. A board's `boot.S`
 * includes this file by a path relative to itself and writes the middle, which
 * is the board's: its watchdogs, its copies of the vectors and `.data`.
 *
 *     _start:
 *         xt_start_windows
 *         ... the board's own reset work ...
 *     4:  xt_start_enter
 *
 * The macros name literals the board's `.text.start` section declares, in
 * its own `.literal` list. Each names a global symbol, so the literal is a
 * relocation and the macros do not depend on where the section is placed:
 *
 *     .Lbss_start   _bss_start     the linker script's zeroed range
 *     .Lbss_end     _bss_end
 *     .Lvecbase     _vector_base   the vector table, trap.S's
 *     .Lstack       _stack_top     the kernel stack's top
 *     .Lkmain       kmain          the kernel's entry
 *
 * `xt_start_enter` begins with the `.bss` loop and its local labels 5 to 7,
 * so the board's earlier loops may branch forward to a `4:` of its own that
 * stands just before the invocation.
 */

    /* The kernel's PS: INTLEVEL = 15, EXCM = 0, UM = 0, WOE = 0. */
    .equ PS_KERNEL,     0x0F

    /* The ROM arrives windowed (`callx8`, PS.WOE = 1). Turn window
     * exceptions off, then leave exactly one live window. Until PS is
     * written, an instruction naming a4 or above would raise an overflow if
     * the ROM's WINDOWSTART had a bit in the panes above its window, so this
     * names a2 alone, which no window check reads. Writing WINDOWBASE renames
     * every address register, so nothing is kept in one across it; nothing
     * needs to be, since this path never returns to the ROM.
     *
     * Then the FPU off, whatever the ROM left: no thread has used it yet, so
     * a thread's first FP instruction is the coprocessor-disabled trap that
     * gives it its own FP state (`xtcore`'s `fp_trap`). Clobbers a2 and a9. */
    .macro  xt_start_windows
    movi    a2, PS_KERNEL
    wsr     a2, ps
    rsync
    movi    a2, 1
    wsr     a2, windowstart
    movi    a2, 0
    wsr     a2, windowbase
    rsync

    movi    a9, 0
    wsr     a9, cpenable
    rsync
    .endm

    /* Zero `.bss`, the arena and the kernel stack, a word at a time, with no
     * preemption point: this runs before `kmain`, with every interrupt
     * masked. Then point VECBASE at the table, clear EXCSAVE1 and enter the
     * Saw kernel on the kernel stack. It does not return: the stop paths in
     * `lib.saw` halt. If it ever does, spin rather than run past the image.
     * The vectors and the trap path must be in place by the `isync`, which is
     * where the copied instructions are first fetched. */
    .macro  xt_start_enter
    l32r    a3, .Lbss_start
    l32r    a4, .Lbss_end
    movi    a5, 0
5:  bgeu    a3, a4, 6f
    s32i    a5, a3, 0
    addi    a3, a3, 4
    j       5b

6:  isync
    l32r    a9, .Lvecbase
    wsr     a9, vecbase
    movi    a9, 0
    wsr     a9, excsave1
    rsync

    l32r    a1, .Lstack
    l32r    a0, .Lkmain
    callx0  a0
7:  j       7b
    .endm
