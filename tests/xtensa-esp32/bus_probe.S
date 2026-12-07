/* Bus probe leaves for the ESP32: accesses that report a refusal instead of
 * stopping the machine, on Xtensa, call0.
 *
 * `bus_probe.saw` makes each access through one of the leaves below and
 * prints what it gave. A refused access raises an exception in kernel mode,
 * which the shipping table sends to `kernel_fault` and a halt. This file
 * brings a second vector table that only this probe's image links, and
 * `probe_install` points VECBASE at it for the probe's steps; the shipping
 * `boot.S` and `trap.S` are unchanged, so no other image has a path that
 * resumes after a kernel fault.
 *
 * The recovery, exactly:
 *   - Every access leaf first ARMs: it records its caller's return address
 *     (a0) and stack pointer (a1) in `probe_state` and sets `S_ARMED`. It
 *     then makes its one access and DISARMs, returning ACCESS_OK with what it
 *     read in `S_VALUE`.
 *   - A trap taken in kernel mode arrives at this table's kernel vector with
 *     PS.EXCM = 1. If `S_ARMED` is clear, nothing is resumed: the trap is
 *     reported through `kernel_fault` exactly as the shipping vector does.
 *     If it is set, the vector records EXCCAUSE and EXCVADDR, clears
 *     `S_ARMED`, restores a0 and a1 to the caller's, puts ACCESS_REFUSED in
 *     a2, writes the caller's return address into EPC1 and executes `rfe`.
 *   - `rfe` clears PS.EXCM and changes nothing else in PS, so the caller
 *     resumes with the PS it called with. To the caller the leaf returned
 *     ACCESS_REFUSED. Only a2..a11 differ from a normal return, and call0
 *     lets a callee clobber those; a12..a15 are never touched on either path.
 *     The trap arrives before the faulting instruction retires, so a refused
 *     store has stored nothing.
 *   - Nothing outlives the resume: the vector disarms before `rfe`, EXCM is
 *     clear again, and the next leaf arms afresh, so a second refusal is
 *     handled exactly like the first.
 *
 * The table must sit in IRAM, as the shipping one does: it goes in
 * `.text.vectors`, which `esp32.ld` places in the IRAM the ROM loads, and its
 * literals in `.literal.vectors` ahead of it. The leaves run in place from
 * flash like the rest of the kernel.
 */

    .equ ACCESS_OK,         0
    .equ ACCESS_REFUSED,    1

    /* `probe_state`, one word each. */
    .equ S_ARMED,           0       /* non-zero while a leaf's access runs */
    .equ S_A0,              4       /* the leaf's caller: return address */
    .equ S_A1,              8       /* the leaf's caller: stack pointer */
    .equ S_VALUE,           12      /* what the last allowed access gave */
    .equ S_CAUSE,           16      /* EXCCAUSE of the last refusal */
    .equ S_VADDR,           20      /* EXCVADDR of the last refusal */
    .equ S_VECBASE,         24      /* the table `probe_install` replaced */
    .equ S_BYTES,           28

    .section .bss.probe, "aw", %nobits
    .balign 4
    .global probe_state
probe_state:
    .space  S_BYTES

/* ---- the probe's vector table (IRAM) ------------------------------------ */

/* Every literal below names a global symbol: the assembler resolves a
 * reference to a local label in a named section as the section's start. */

/* Every vector has a label, as in `boot.S`: the runner's FP check
 * disassembles the image, and the disassembler decodes from each label
 * afresh rather than from wherever the zero fill before it left the
 * decoding. */

    .section .text.vectors, "ax"
    .literal .Lv_state, probe_state
    .literal .Lv_kstack, _stack_top
    .literal .Lv_fault, kernel_fault

    .align  1024
    .global probe_vector_base
probe_vector_base:
    .org    0x000
probe_vector_000:
    movi    a2, 0x000               /* WindowOverflow4 */
    j       probe_fatal
    .org    0x040
probe_vector_040:
    movi    a2, 0x040               /* WindowUnderflow4 */
    j       probe_fatal
    .org    0x080
probe_vector_080:
    movi    a2, 0x080               /* WindowOverflow8 */
    j       probe_fatal
    .org    0x0C0
probe_vector_0c0:
    movi    a2, 0x0C0               /* WindowUnderflow8 */
    j       probe_fatal
    .org    0x100
probe_vector_100:
    movi    a2, 0x100               /* WindowOverflow12 */
    j       probe_fatal
    .org    0x140
probe_vector_140:
    movi    a2, 0x140               /* WindowUnderflow12 */
    j       probe_fatal
    .org    0x180
probe_vector_180:
    movi    a2, 0x180               /* Level 2 */
    j       probe_fatal
    .org    0x1C0
probe_vector_1c0:
    movi    a2, 0x1C0               /* Level 3 */
    j       probe_fatal
    .org    0x200
probe_vector_200:
    movi    a2, 0x200               /* Level 4 */
    j       probe_fatal
    .org    0x240
probe_vector_240:
    movi    a2, 0x240               /* Level 5 */
    j       probe_fatal
    .org    0x280
probe_vector_280:
    movi    a2, 0x280               /* Debug */
    j       probe_fatal
    .org    0x2C0
probe_vector_2c0:
    movi    a2, 0x2C0               /* NMI */
    j       probe_fatal
    .org    0x300
probe_vector_300:
    j       probe_kernel_exception  /* Kernel: a trap taken with PS.UM = 0 */
    .org    0x340
probe_vector_340:
    movi    a2, 0x340               /* User: the probe runs no user code */
    j       probe_fatal
    .org    0x3C0
probe_vector_3c0:
    movi    a2, 0x3C0               /* Double: a trap taken with PS.EXCM = 1 */
    j       probe_fatal
    .org    0x400

/* A trap in kernel mode. Resumed only when a leaf is armed; see the header. */
probe_kernel_exception:
    l32r    a2, .Lv_state
    l32i    a3, a2, S_ARMED
    beqz    a3, 1f
    rsr     a3, exccause
    s32i    a3, a2, S_CAUSE
    rsr     a3, excvaddr
    s32i    a3, a2, S_VADDR
    movi    a3, 0
    s32i    a3, a2, S_ARMED
    memw
    l32i    a0, a2, S_A0
    l32i    a1, a2, S_A1
    wsr     a0, epc1
    rsync
    movi    a2, ACCESS_REFUSED
    rfe
1:  movi    a2, 0x300
    /* Fall through. */

/* Any other trap: report it and stop, as `boot.S`'s `vec_fatal` does. */
probe_fatal:
    rsr     a3, exccause
    rsr     a4, epc1
    rsr     a5, excvaddr
    rsr     a6, depc
    l32r    a1, .Lv_kstack
    l32r    a0, .Lv_fault
    callx0  a0
1:  j       1b

/* ---- the leaves (flash) -------------------------------------------------- */

    .section .text.probe, "ax"
    .literal .Lstate, probe_state
    .literal .Lvectors, probe_vector_base

/* Record the caller and mark the access as one to resume. Uses a8, a9. */
    .macro ARM
    l32r    a8, .Lstate
    s32i    a0, a8, S_A0
    s32i    a1, a8, S_A1
    movi    a9, 1
    s32i    a9, a8, S_ARMED
    memw
    .endm

/* The access was allowed: keep `\value` and return ACCESS_OK. a8 still holds
 * `probe_state` from ARM. */
    .macro DONE value
    s32i    \value, a8, S_VALUE
    movi    a9, 0
    s32i    a9, a8, S_ARMED
    memw
    movi    a2, ACCESS_OK
    ret
    .endm

/* void probe_install(void): point VECBASE at this file's table. */
    .balign 4
    .global probe_install
probe_install:
    l32r    a8, .Lstate
    rsr     a9, vecbase
    s32i    a9, a8, S_VECBASE
    l32r    a9, .Lvectors
    wsr     a9, vecbase
    rsync
    ret

/* void probe_remove(void): give VECBASE back to the table it replaced. */
    .balign 4
    .global probe_remove
probe_remove:
    l32r    a8, .Lstate
    l32i    a9, a8, S_VECBASE
    wsr     a9, vecbase
    rsync
    ret

/* u32 probe_load8(u32 addr), probe_load16, probe_load32: one load. */
    .balign 4
    .global probe_load8
probe_load8:
    ARM
    l8ui    a3, a2, 0
    DONE    a3

    .balign 4
    .global probe_load16
probe_load16:
    ARM
    l16ui   a3, a2, 0
    DONE    a3

    .balign 4
    .global probe_load32
probe_load32:
    ARM
    l32i    a3, a2, 0
    DONE    a3

/* u32 probe_store8(u32 addr, u32 v), probe_store16, probe_store32: one
 * store, then `memw` so the store has left the core before the leaf reports
 * it allowed. */
    .balign 4
    .global probe_store8
probe_store8:
    ARM
    s8i     a3, a2, 0
    memw
    DONE    a3

    .balign 4
    .global probe_store16
probe_store16:
    ARM
    s16i    a3, a2, 0
    memw
    DONE    a3

    .balign 4
    .global probe_store32
probe_store32:
    ARM
    s32i    a3, a2, 0
    memw
    DONE    a3

/* What the last allowed access gave, and what the last refusal was. */
    .balign 4
    .global probe_value
probe_value:
    l32r    a8, .Lstate
    l32i    a2, a8, S_VALUE
    ret

    .balign 4
    .global probe_cause
probe_cause:
    l32r    a8, .Lstate
    l32i    a2, a8, S_CAUSE
    ret

    .balign 4
    .global probe_vaddr
probe_vaddr:
    l32r    a8, .Lstate
    l32i    a2, a8, S_VADDR
    ret

/* The PS the probe checks after each refusal. */
    .balign 4
    .global probe_ps
probe_ps:
    rsr     a2, ps
    ret

