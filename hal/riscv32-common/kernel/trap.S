/* SOS riscv32 trap entry and M -> U transition, shared by every riscv32 board.
 *
 * Nothing here is board-specific: the mode witness, the 32-word frame save and
 * restore, and the privilege select an `mret` needs. The frame is described
 * once in Saw (`rv32core`'s `TrapFrame`) and once here, in the stores below.
 *
 * Each board's `boot.S` owns `_start` (the reset entry; on an XIP part it
 * copies `.data` first) and `kernel_fault` (reporting a kernel-mode trap writes
 * a board-specific device); each board's linker script reserves the kernel
 * stack. This file's contract
 * with the board and the Saw side, which assembly cannot declare:
 *
 *   IN:  `_stack_top`   the board's kernel stack, reserved inside `.bss` by
 *                       its linker script
 *        `_entry_stacks_bottom`, `ENTRY_STACK_SIZE`
 *                       the board's entry stacks, one per hart from hart 0's
 *                       up, reserved by its linker script
 *        `kernel_fault` the board's kernel-mode-trap reporter, `.globl`
 *        `ktrap`, `kidle`, `ktrap_retry`
 *                       the Saw handlers (kcore): each returns the frame to
 *                       resume, or a sentinel (below)
 *        `sos_kernel_enter`, `sos_kernel_leave`, `sos_kernel_idle`,
 *        `sos_kernel_retry`
 *                       kcore's halves that run on the entry stack: the
 *                       kernel lock's take and give, and the waits made
 *                       without it
 *   OUT: `trap_entry`      installed in `mtvec` by the board's `_start`
 *        `sos_resume_frame` called from Saw (`rv32core.resume_frame`)
 *
 * `mscratch` is the mode witness: it holds 0 while the kernel runs and the
 * running thread's frame address while U-mode runs. `trap_entry` swaps it with
 * sp on entry, so a single `bnez` separates the two worlds:
 *
 *   nonzero -> the trap came from U-mode. sp now points at the trap frame;
 *              save the user context, run `ktrap`, restore, `mret` back.
 *   zero    -> the trap came from the kernel itself, i.e. a kernel bug. There
 *              is no context worth saving: fail the run through the board's
 *              `kernel_fault` (never hang).
 *
 * Trap frame layout (32 words, 128 bytes): word `i` holds register `x<i>`,
 * and word 0, the slot x0 would occupy and which never needs saving, holds
 * `mepc`. A register's offset is its number times four.
 *
 * The frame is a thread's context. The kernel owns the storage (one slot per
 * thread) and `ktrap` returns the frame to resume, so this file reserves no
 * frame and the restore path is the whole context switch. Re-arming `mscratch`
 * from the resumed sp makes the next trap save into the thread that is
 * actually running.
 *
 * Two stacks (spec §9b). The kernel runs on the one full kernel stack, which
 * only the kernel lock's holder uses; each hart has a small entry stack of its
 * own, found by `mhartid`, on which it takes the lock, gives it back, sleeps
 * while it is idle and waits out a retry. So the lock is given back with
 * nothing on the full stack, and no hart waits for another with frames on it.
 * After the save:
 *
 *   1. on the entry stack, `sos_kernel_enter` takes the lock;
 *   2. on the full stack from its top, `ktrap` runs and answers;
 *   3. on the entry stack again, the answer decides: a frame is resumed
 *      through `sos_kernel_leave`, which gives the lock back; `IDLE` (0)
 *      sleeps in `sos_kernel_idle`, which gives the lock back for the sleep
 *      and takes it again, and then asks `kidle` on the full stack; `RETRY` (1)
 *      waits in `sos_kernel_retry` the same way and makes the trap's syscall
 *      again through `ktrap_retry`. Either answer comes back to 3.
 *
 * The trap's frame stays in s0 across all of it: a callee-saved register,
 * free because the user's s0 is already in the frame.
 *
 * This file, each board's `boot.S`, and the CSR/PMP helpers in `sink.c` are
 * the riscv32 half of the HAL; `ktrap` and everything above it is
 * architecture-neutral.
 */
    .equ MSTATUS_MPP,   0x1800      /* bits 12:11 — previous privilege mode */
    .equ MSTATUS_MPIE,  0x80        /* bit 7 — previous interrupt enable */

/* sp = the top of this hart's entry stack: `_entry_stacks_bottom` plus
 * (`mhartid` + 1) stacks. Clobbers t0 and t1. */
    .macro ENTRY_STACK
    csrr    t0, mhartid
    addi    t0, t0, 1
    lui     t1, %hi(ENTRY_STACK_SIZE)
    addi    t1, t1, %lo(ENTRY_STACK_SIZE)
    mul     t0, t0, t1
    la      sp, _entry_stacks_bottom
    add     sp, sp, t0
    .endm

/* ---- trap entry ---------------------------------------------------------- */

    .section .text.trap, "ax", @progbits
    .globl trap_entry
    .balign 4
trap_entry:
    /* sp <-> mscratch. sp now holds the mode witness; mscratch holds the sp
     * the trapped context was using. */
    csrrw   sp, mscratch, sp
    bnez    sp, .Lfrom_user

    /* Kernel-mode trap: undo the swap so sp is the kernel stack again, then
     * fail. A kernel fault never hangs. */
    csrrw   sp, mscratch, sp
    j       kernel_fault

.Lfrom_user:
    sw      x1,   1*4(sp)
    sw      x3,   3*4(sp)
    sw      x4,   4*4(sp)
    sw      x5,   5*4(sp)
    sw      x6,   6*4(sp)
    sw      x7,   7*4(sp)
    sw      x8,   8*4(sp)
    sw      x9,   9*4(sp)
    sw      x10, 10*4(sp)
    sw      x11, 11*4(sp)
    sw      x12, 12*4(sp)
    sw      x13, 13*4(sp)
    sw      x14, 14*4(sp)
    sw      x15, 15*4(sp)
    sw      x16, 16*4(sp)
    sw      x17, 17*4(sp)
    sw      x18, 18*4(sp)
    sw      x19, 19*4(sp)
    sw      x20, 20*4(sp)
    sw      x21, 21*4(sp)
    sw      x22, 22*4(sp)
    sw      x23, 23*4(sp)
    sw      x24, 24*4(sp)
    sw      x25, 25*4(sp)
    sw      x26, 26*4(sp)
    sw      x27, 27*4(sp)
    sw      x28, 28*4(sp)
    sw      x29, 29*4(sp)
    sw      x30, 30*4(sp)
    sw      x31, 31*4(sp)

    /* The user sp is parked in mscratch by the entry swap. Save it, then clear
     * the witness: from here on we are the kernel. */
    csrr    t0, mscratch
    sw      t0,   2*4(sp)
    csrw    mscratch, zero

    csrr    t0, mepc
    sw      t0,   0*4(sp)

    /* Take the kernel lock on this hart's entry stack, then run the handler on
     * the kernel stack from its top. The frame address goes in a0 and the
     * answer comes back in a0: the frame to resume, which is either this one
     * or another thread's, or a sentinel. */
    mv      s0, sp
    csrr    s1, mcause
    csrr    s2, mtval
    ENTRY_STACK
    call    sos_kernel_enter
    la      sp, _stack_top
    mv      a0, s0
    mv      a1, s1
    mv      a2, s2
    call    ktrap

    /* The answer in a0, on the entry stack: a frame to resume, or the idle
     * or retry sentinel. */
.Lanswer:
    ENTRY_STACK
    beqz    a0, .Lidle
    li      t0, 1
    beq     a0, t0, .Lretry
    call    sos_kernel_leave

    /* Resume whatever context a0 names. `ktrap` may have advanced mepc past an
     * `ecall` and written syscall results into a0/a1 of that frame. The frame
     * need not be the one we came in on; mscratch below is re-armed with
     * whatever we resume. */
    mv      sp, a0
    lw      t0,   0*4(sp)
    csrw    mepc, t0
    /* Going back to U-mode: re-arm the witness. */
    csrw    mscratch, sp

    lw      x1,   1*4(sp)
    lw      x3,   3*4(sp)
    lw      x4,   4*4(sp)
    lw      x5,   5*4(sp)
    lw      x6,   6*4(sp)
    lw      x7,   7*4(sp)
    lw      x8,   8*4(sp)
    lw      x9,   9*4(sp)
    lw      x10, 10*4(sp)
    lw      x11, 11*4(sp)
    lw      x12, 12*4(sp)
    lw      x13, 13*4(sp)
    lw      x14, 14*4(sp)
    lw      x15, 15*4(sp)
    lw      x16, 16*4(sp)
    lw      x17, 17*4(sp)
    lw      x18, 18*4(sp)
    lw      x19, 19*4(sp)
    lw      x20, 20*4(sp)
    lw      x21, 21*4(sp)
    lw      x22, 22*4(sp)
    lw      x23, 23*4(sp)
    lw      x24, 24*4(sp)
    lw      x25, 25*4(sp)
    lw      x26, 26*4(sp)
    lw      x27, 27*4(sp)
    lw      x28, 28*4(sp)
    lw      x29, 29*4(sp)
    lw      x30, 30*4(sp)
    lw      x31, 31*4(sp)
    lw      x2,   2*4(sp)           /* user sp last: it retires the frame ptr */
    mret

    /* Nothing to run: sleep without the lock, then ask again under it. */
.Lidle:
    call    sos_kernel_idle
    la      sp, _stack_top
    call    kidle
    j       .Lanswer

    /* The syscall waits for another hart: wait without the lock, then make it
     * again from the frame. */
.Lretry:
    call    sos_kernel_retry
    la      sp, _stack_top
    mv      a0, s0
    call    ktrap_retry
    j       .Lanswer

/* ---- M -> U transition --------------------------------------------------- */

/* void sos_resume_frame(u32 frame_addr) — never returns.
 *
 * Enter user mode in the context `frame_addr` holds: the first entry, and a
 * resume made from inside the kernel with frames still on the full stack
 * (after a death, the kernel resumes whoever runs next). Every other entry is
 * `ktrap` returning a frame to the path above, so this branches into that path
 * rather than copying it, and the answer it is given may be the idle sentinel
 * too. The frame's contents are built by `frame_init` in Saw; this only
 * selects the mode.
 *
 * MPP = 0 selects U-mode as the `mret` target. MPIE = 0 leaves the global
 * interrupt enable clear: this hart delivers a machine interrupt to a lower
 * privilege mode regardless of that bit, so clearing it means interrupts are
 * taken from user mode only.
 *
 * A trap return does not repeat this: the hardware sets MPP to the mode it
 * trapped from, which is U for every trap that reaches the path above. */
    .section .text.enter, "ax", @progbits
    .globl sos_resume_frame
sos_resume_frame:
    li      t1, MSTATUS_MPP
    csrc    mstatus, t1
    li      t1, MSTATUS_MPIE
    csrc    mstatus, t1
    j       .Lanswer

/* ---- the entropy CSR's probe ----------------------------------------------
 *
 * Zkr's `seed` CSR, read behind a trap vector of its own. A trap taken in
 * M-mode goes to `kernel_fault` through `trap_entry`, which stops the machine,
 * so a CPU without Zkr must not meet the instruction under that vector.
 * `mtvec` is swapped for `seed_trap` around the one read, which, if the
 * instruction traps, steps over it and answers 1 in a1.
 *
 * Answers a0 = the CSR's word (0 if it trapped), a1 = 1 if it trapped, so a
 * caller declaring a 64-bit result gets the word in its low half and the flag
 * in its high half. Interrupts are masked while the kernel boots, so the
 * illegal-instruction exception is the only trap the instruction can raise.
 *
 * The section is its own so a board that never calls it loses it to
 * `--gc-sections`, as the C3 does. `csrrw a0, seed, x0` is 4 bytes, never
 * compressed, so `mepc + 4` is the next instruction. */
    .section .text.seed, "ax", @progbits
    .globl sos_seed_read
    .balign 4
sos_seed_read:
    csrr    t0, mtvec
    la      t1, .Lseed_trap
    csrw    mtvec, t1
    li      a1, 0
    csrrw   a0, seed, x0
    csrw    mtvec, t0
    ret
    .balign 4                   /* mtvec's low two bits are its mode, and the */
.Lseed_trap:                    /* code before may end on 2 bytes (rv32imac) */
    csrr    t2, mepc
    addi    t2, t2, 4
    csrw    mepc, t2
    li      a0, 0
    li      a1, 1
    mret
