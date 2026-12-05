/* SOS vectors and trap entry: Xtensa LX7, the half every board shares.
 *
 * Nothing in this file knows what board it is on. The kernel is call0: it
 * runs on one register window with PS.WOE = 0, and rotates the window only on
 * the trap path below and in `sos_windowed_call`, its one way into windowed
 * code. `ktrap` and every other compiled kernel function are ordinary call0
 * functions (arguments in a2..a7, result in a2, return address in a0, stack
 * in a1). A process may be call0 or windowed: the window exceptions a windowed
 * thread raises are handled at their vectors, in the thread's own context,
 * without entering the kernel. Section numbers below are those of the
 * ESP32-S3's `hal/xtensa-esp32s3/ABI.md`, where the core's facts are probed.
 *
 * What this file owns:
 *   1. The vector table. The six window vectors spill and fill a windowed
 *      thread's frames on its own stack. `syscall`, level-1 interrupts and
 *      faults taken in user mode arrive at the user vector, which is the
 *      trap entry, apart from the Alloca exception, which it handles in
 *      place. A double exception inside a window handler that a user thread
 *      raised is that thread's fault and enters the kernel as one. The kernel
 *      vector takes two things and stops the machine for anything else: the
 *      Alloca exception under `sos_windowed_call`, and the interrupt that ends
 *      the idle `waiti` (4. below). The NMI vector is the stop interrupt
 *      another core raises when it stops the machine (`stop_nmi`), which
 *      acknowledges and spins. Every other vector stops the machine
 *      through `kernel_fault`, which the board's `sink.c` defines. Most of
 *      them mean a kernel bug, but not all: a `break` executed in user mode
 *      reaches the debug vector (0x280) and stops the machine too. Compiled
 *      code traps with `ill`, never `break`, so only hand-written assembly
 *      gets there, and the Flat tier has no privilege to deny it; nor to deny
 *      `rsil`, with which a process raises its own INTLEVEL and turns the
 *      tick off for as long as it runs.
 *   2. The trap entry and the restore path. The restore path is the whole
 *      context switch and the first entry to user mode: `ktrap` returns the
 *      frame to resume and `sos_resume_frame` enters a frame `frame_init`
 *      built. Between the two, the kernel lock is taken and given back on
 *      the core's entry stack (below).
 *   3. `sos_windowed_call`, by which the kernel calls a windowed function
 *      (one in the mask ROM) before the loader runs.
 *   4. `sos_idle_wait`, the kernel's idle sleep: `waiti 0`, and the kernel
 *      vector's return from the interrupt that ends it.
 *   5. `sos_fp_save` and `sos_fp_load`, which move a thread's FP state
 *      between the FPU and its FP area at a switch, `sos_fp_enable` and
 *      `sos_fp_owner`. The save and the load are the only kernel code that
 *      executes an FP instruction.
 *
 * What a board gives it: the symbols `kernel_fault` (`sink.c`), `kmain`,
 * `ktrap`, `ktrap_retry`, `kidle`, `sos_kernel_enter`, `sos_kernel_leave`,
 * `sos_kernel_idle`, `sos_kernel_retry`, `sos_stop_acks` and
 * `sos_windowed_call_refused` (the kernel and `lib.saw`); and the linker
 * script's `_stack_top`, `_entry_stacks_bottom` and `ENTRY_STACK_SIZE`.
 * The script places `.text.vectors` first in the memory the vectors run
 * from, then the `.iram.text.*` sections (`../README.md` lists what it
 * must do).
 *
 * Two stacks (spec §9b). The kernel runs on the one full kernel stack, which
 * only the kernel lock's holder uses; each core has a small entry stack of its
 * own, found by its `PRID` number, on which it takes the lock, gives it back,
 * sleeps while it is idle and waits out a retry, and on which a kernel fault
 * is reported. So the lock is given back with nothing on the full stack, and
 * no core waits for another with frames on it. After the save:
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
 * The trap's frame stays in a12 across all of it: callee-saved in call0, and
 * free because the thread's a12 is already in the frame.
 *
 * `EXCSAVE1` holds the running thread's frame address while user mode runs.
 * The user vector swaps it with a1, so the frame is the save area at once and
 * the user's a1 waits in `EXCSAVE1` until it is stored. The kernel runs with
 * PS.UM = 0, PS.EXCM = 0, PS.WOE = 0 and PS.INTLEVEL = 15: no interrupt is
 * taken in it but at the idle `waiti`, no window exception is raised in it,
 * and a fault it takes arrives at the kernel vector (or at the double vector
 * before PS is rewritten), never at the user one, so the vector itself is the
 * mode witness.
 *
 * The window rules the handlers rely on (ABI.md §7d): physical register
 * `aN` is AR[(4 * WINDOWBASE + N) mod 64]; WINDOWSTART has a bit per pane of
 * four registers, set where a live frame begins; with PS.EXCM = 1 no window
 * exception is raised, whatever WINDOWBASE and WINDOWSTART hold.
 *
 * The frame layout (`F_*` below) is described once here and once in Saw, as
 * `lib.saw`'s `TrapFrame`, whose `static_assert` pins the size.
 *
 * Every `l32r` loads a literal from below it, so each section's literals are
 * declared at its head and the board's linker script lists `.literal*` and
 * `.text*` in one pattern, so a function follows its literals.
 */


    .equ F_PC,          0           /* EPC1: where the context resumes */
    .equ F_PS,          4
    .equ F_A0,          8           /* a0..a15 at 8 + 4*n */
    .equ F_A1,          12
    .equ F_A2,          16
    .equ F_A3,          20
    .equ F_A4,          24
    .equ F_A5,          28
    .equ F_A6,          32
    .equ F_A7,          36
    .equ F_A8,          40
    .equ F_A9,          44
    .equ F_A10,         48
    .equ F_A11,         52
    .equ F_A12,         56
    .equ F_A13,         60
    .equ F_A14,         64
    .equ F_A15,         68
    .equ F_SAR,         72
    .equ F_LBEG,        76
    .equ F_LEND,        80
    .equ F_LCOUNT,      84
    .equ F_EXCCAUSE,    88
    .equ F_EXCVADDR,    92
    .equ F_SCOMPARE1,   96
    .equ F_THREADPTR,   100
    .equ F_WINDOWBASE,  104
    .equ F_WINDOWSTART, 108
    /* The other 48 physical registers: word k is AR[(4 * WINDOWBASE + 16 + k)
     * mod 64], panes WINDOWBASE + 4 to + 15 in order. */
    .equ F_AR,          112
    /* The registers no coprocessor gates: BR, MAC16's ACCLO, ACCHI and
     * M0..M3, and MISC0..MISC3. */
    .equ F_BR,          304
    .equ F_ACCLO,       308
    .equ F_ACCHI,       312
    .equ F_M0,          316         /* M0..M3 at 316 + 4*n */
    .equ F_MISC0,       332         /* MISC0..MISC3 at 332 + 4*n */

    /* The kernel's PS: INTLEVEL = 15, EXCM = 0, UM = 0, WOE = 0. */
    .equ PS_KERNEL,     0x0F
    /* The same with EXCM = 1, which `rfe` clears to give PS_KERNEL. */
    .equ PS_KERNEL_EXCM, 0x1F

    .equ EXCCAUSE_ALLOCA, 5
    .equ PS_UM_BIT,     5
    .equ PS_OWB_SHIFT,  8
    .equ PS_OWB_BITS,   4
    .equ PS_WOE_SHIFT,  18

    /* One past the last window handler's slot, from VECBASE. */
    .equ WINDOW_VECTORS_END, 0x180

    /* `PRID`'s bit that tells the two cores apart: clear on the PRO CPU
     * (0xCDCD), set on the APP CPU (0xABAB). */
    .equ PRID_APP_BIT,  13

    /* a1 = the top of this core's entry stack: `_entry_stacks_bottom` plus
     * (core number + 1) stacks. Uses the scratch registers `t0` and `t1`, and
     * the section's `.Lestacks` and `.Lestack_size` literals. */
    .macro  ENTRY_STACK t0, t1
    rsr     \t0, prid
    extui   \t0, \t0, PRID_APP_BIT, 1
    addi    \t0, \t0, 1
    l32r    \t1, .Lestack_size
    mull    \t0, \t0, \t1
    l32r    a1, .Lestacks
    add     a1, a1, \t0
    .endm

    /* a4..a15 of the current window to or from 12 words of the frame's
     * register area, starting `off` bytes in. */
    .macro  SAVE12 off
    s32i    a4, a1, F_AR + \off + 0
    s32i    a5, a1, F_AR + \off + 4
    s32i    a6, a1, F_AR + \off + 8
    s32i    a7, a1, F_AR + \off + 12
    s32i    a8, a1, F_AR + \off + 16
    s32i    a9, a1, F_AR + \off + 20
    s32i    a10, a1, F_AR + \off + 24
    s32i    a11, a1, F_AR + \off + 28
    s32i    a12, a1, F_AR + \off + 32
    s32i    a13, a1, F_AR + \off + 36
    s32i    a14, a1, F_AR + \off + 40
    s32i    a15, a1, F_AR + \off + 44
    .endm
    .macro  LOAD12 off
    l32i    a4, a1, F_AR + \off + 0
    l32i    a5, a1, F_AR + \off + 4
    l32i    a6, a1, F_AR + \off + 8
    l32i    a7, a1, F_AR + \off + 12
    l32i    a8, a1, F_AR + \off + 16
    l32i    a9, a1, F_AR + \off + 20
    l32i    a10, a1, F_AR + \off + 24
    l32i    a11, a1, F_AR + \off + 28
    l32i    a12, a1, F_AR + \off + 32
    l32i    a13, a1, F_AR + \off + 36
    l32i    a14, a1, F_AR + \off + 40
    l32i    a15, a1, F_AR + \off + 44
    .endm

/* ---- vectors and the trap path (IRAM) ------------------------------------ */

    .section .text.vectors, "ax"
    .literal .Lkstack, _stack_top
    .literal .Lestacks, _entry_stacks_bottom
    .literal .Lestack_size, ENTRY_STACK_SIZE
    .literal .Lktrap, ktrap
    .literal .Lktrap_retry, ktrap_retry
    .literal .Lkidle, kidle
    .literal .Lkenter, sos_kernel_enter
    .literal .Lkleave, sos_kernel_leave
    .literal .Lkidle_wait, sos_kernel_idle
    .literal .Lkretry, sos_kernel_retry
    .literal .Lfault, kernel_fault
    .literal .Lvecbase_lit, _vector_base
    .literal .Lidle_resume, sos_idle_resume
    .literal .Lidle_wakes, sos_idle_wakes
    .literal .Lstop_pcs, sos_stop_pcs
    .literal .Lstop_acks, sos_stop_acks

    /* VECBASE is the table's first byte. The ISA wants it 1 KiB aligned. */
    .align  1024
    .global _vector_base
_vector_base:

    /* The window handlers. Each runs with PS.EXCM = 1, WINDOWBASE rotated to
     * the frame k being spilled or filled, and PS.OWB the window to return
     * to; `rfwo` and `rfwu` return there and re-execute the instruction that
     * raised the exception. In frame k's numbering, n its call size in panes,
     * a(4n + 1) is its callee's stack pointer, and k's a0..a3 live in the 16
     * bytes below that (the base save area). A call8 or call12 frame's a4..
     * live in the 16 or 32 bytes below its caller's stack pointer less 16,
     * and that pointer is the word at k's own stack pointer less 12: the
     * caller is always spilled before k, so its base save area holds it.
     * They store and load through the thread's own registers only, so a bad
     * stack is a fault inside a handler, which the double vector below
     * reports as the thread's.
     *
     * Every vector has a label. The runner's FP check disassembles the
     * image, and the disassembler decodes from each label afresh, so each
     * vector is read from its own first byte rather than from wherever the
     * zero fill before it left the decoding. */
    .org    0x000
_WindowOverflow4:
    s32e    a0, a5, -16
    s32e    a1, a5, -12
    s32e    a2, a5, -8
    s32e    a3, a5, -4
    rfwo
    .org    0x040
_WindowUnderflow4:
    l32e    a0, a5, -16
    l32e    a1, a5, -12
    l32e    a2, a5, -8
    l32e    a3, a5, -4
    rfwu
    .org    0x080
_WindowOverflow8:
    s32e    a0, a9, -16
    l32e    a0, a1, -12             /* a0 = the caller's stack pointer */
    s32e    a1, a9, -12
    s32e    a2, a9, -8
    s32e    a3, a9, -4
    s32e    a4, a0, -32
    s32e    a5, a0, -28
    s32e    a6, a0, -24
    s32e    a7, a0, -20
    rfwo
    .org    0x0C0
_WindowUnderflow8:
    l32e    a1, a9, -12             /* k's stack pointer first: the caller's */
    l32e    a0, a9, -16             /* is found through it */
    l32e    a7, a1, -12
    l32e    a2, a9, -8
    l32e    a3, a9, -4
    l32e    a4, a7, -32
    l32e    a5, a7, -28
    l32e    a6, a7, -24
    l32e    a7, a7, -20             /* the carrier last */
    rfwu
    .org    0x100
_WindowOverflow12:
    s32e    a0, a13, -16
    l32e    a0, a1, -12
    s32e    a1, a13, -12
    s32e    a2, a13, -8
    s32e    a3, a13, -4
    s32e    a4, a0, -48
    s32e    a5, a0, -44
    s32e    a6, a0, -40
    s32e    a7, a0, -36
    s32e    a8, a0, -32
    s32e    a9, a0, -28
    s32e    a10, a0, -24
    s32e    a11, a0, -20
    rfwo
    .org    0x140
_WindowUnderflow12:
    l32e    a1, a13, -12
    l32e    a0, a13, -16
    l32e    a11, a1, -12
    l32e    a2, a13, -8
    l32e    a3, a13, -4
    l32e    a4, a11, -48
    l32e    a5, a11, -44
    l32e    a6, a11, -40
    l32e    a7, a11, -36
    l32e    a8, a11, -32
    l32e    a9, a11, -28
    l32e    a10, a11, -24
    l32e    a11, a11, -20
    rfwu
    .org    0x180
_Level2Vector:
    movi    a2, 0x180               /* Level 2 */
    j       vec_fatal
    .org    0x1C0
_Level3Vector:
    movi    a2, 0x1C0               /* Level 3 */
    j       vec_fatal
    .org    0x200
_Level4Vector:
    movi    a2, 0x200               /* Level 4 */
    j       vec_fatal
    .org    0x240
_Level5Vector:
    movi    a2, 0x240               /* Level 5 */
    j       vec_fatal
    .org    0x280
_DebugVector:
    movi    a2, 0x280               /* Debug */
    j       vec_fatal
    .org    0x2C0
_NMIVector:
    j       stop_nmi                /* NMI: another core stops this one */
    .org    0x300
_KernelExceptionVector:
    wsr     a0, excsave1            /* Kernel: a trap taken with PS.UM = 0 */
    rsr     a0, exccause
    bnei    a0, EXCCAUSE_ALLOCA, 1f
    j       kernel_alloca
1:  j       kernel_idle_wake
    .org    0x340
_UserExceptionVector:
    xsr     a1, excsave1            /* User: a1 = frame, EXCSAVE1 = user a1 */
    s32i    a0, a1, F_A0
    rsr     a0, exccause
    bnei    a0, EXCCAUSE_ALLOCA, 1f
    j       user_alloca
1:  j       trap_entry
    .org    0x3C0
_DoubleExceptionVector:
    rsr     a0, depc                /* Double: a trap taken with PS.EXCM = 1 */
    j       double_entry
    .org    0x400

/* A trap the kernel took: report it and stop. There is no context worth
 * saving, and the registers that say what happened are read before anything
 * can disturb them. `kernel_fault(vector, exccause, epc1, excvaddr, depc)`
 * never returns. It runs on this core's entry stack from its top, which no
 * other core uses, whether or not the core held the kernel stack. */
vec_fatal:
    rsr     a3, exccause
    rsr     a4, epc1
    rsr     a5, excvaddr
    rsr     a6, depc
    ENTRY_STACK a7, a8
    l32r    a0, .Lfault
    callx0  a0
1:  j       1b

/* The stop interrupt: the NMI, CPU interrupt 14, which another core raises
 * when it stops the machine (the board's `stop_core`). It is taken wherever
 * this core is, in user mode or in the kernel at INTLEVEL 15, with or without
 * the kernel lock, and never returns, so every register is free and no stack
 * is used: this core records where it was (EPC7, in its word of
 * `sos_stop_pcs`), sets its bit in the kernel's acknowledgement word
 * (`sos_stop_acks`, `kcore.cpu`'s) by compare-and-swap, as the kernel's own
 * acknowledgement does, and spins. The stopping core holds it there.
 *
 * It names a0..a3 alone: a thread running windowed code arrives with PS.WOE
 * set, and only those four raise no window exception. */
stop_nmi:
    rsr     a2, prid
    extui   a2, a2, PRID_APP_BIT, 1
    l32r    a0, .Lstop_pcs
    addx4   a0, a2, a0
    rsr     a3, epc7
    s32i    a3, a0, 0
    movi    a3, 1
    ssl     a2
    sll     a2, a3                  /* this core's bit */
    l32r    a0, .Lstop_acks
1:  l32i    a3, a0, 0
    wsr     a3, scompare1
    or      a1, a3, a2
    s32c1i  a1, a0, 0
    bne     a1, a3, 1b
    memw
2:  j       2b

/* The double exception, DEPC in a0. Neither path resumes the context the
 * exception interrupted, so a0 and a2 are free, and none of its registers is
 * parked in a special register a later thread could read. A fault a window
 * handler took for a user thread (DEPC in the six window vectors, PS.UM = 1)
 * is that thread's own bad access to its stack: it goes through the user
 * vector as an ordinary user trap, with EXCCAUSE and EXCVADDR the access's
 * and EPC1 still the user instruction whose window exception it was, since a
 * double exception leaves EPC1 alone, and the kernel ends the thread's
 * process. EXCSAVE1 is a frame only while user context runs, which
 * PS.UM = 1 vouches for. Every other double exception is the kernel's and
 * stops the machine. */
double_entry:
    l32r    a2, .Lvecbase_lit
    sub     a0, a0, a2
    movi    a2, WINDOW_VECTORS_END
    bgeu    a0, a2, 1f
    rsr     a0, ps
    bbci    a0, PS_UM_BIT, 1f
    j       _UserExceptionVector
1:  movi    a2, 0x3C0
    j       vec_fatal

/* The interrupt that ends the idle `waiti`, or a kernel fault. The kernel
 * takes an interrupt only at `sos_idle_wait`'s `waiti 0`, which returns to
 * `sos_idle_resume`, so EPC1 at that address is that interrupt and nothing
 * else: the instruction there is a `ret` in IRAM, which raises no exception,
 * and the kernel runs at INTLEVEL 15 everywhere else. Any other trap here,
 * an interrupt included, stops the machine.
 *
 * The wake is counted and returns to `sos_idle_resume` at INTLEVEL 15
 * without delivering anything: every CPU interrupt the kernel enables is
 * level-triggered, so the line stays pending, masked, and the idle poll that
 * follows the wait finds it. a0 is back from EXCSAVE1; a8 is a scratch
 * register of the call0 leaf the interrupt arrived in. */
kernel_idle_wake:
    rsr     a0, epc1
    l32r    a8, .Lidle_resume
    bne     a0, a8, 1f
    rsr     a0, prid
    extui   a0, a0, PRID_APP_BIT, 1
    l32r    a8, .Lidle_wakes
    addx4   a8, a0, a8
    l32i    a0, a8, 0
    addi    a0, a0, 1
    s32i    a0, a8, 0
    movi    a0, PS_KERNEL_EXCM
    wsr     a0, ps
    rsync
    rsr     a0, excsave1
    rfe
1:  movi    a2, 0x300
    j       vec_fatal

/* void sos_idle_wait(void): sleep until an enabled interrupt is pending.
 *
 * `waiti 0` drops INTLEVEL to 0 and sleeps until an interrupt it will take
 * (ABI.md §6d), or takes one pending already at once. Every interrupt the
 * kernel enables is level 1, so it arrives at the kernel vector with EPC1
 * here, at `sos_idle_resume`, and `kernel_idle_wake` returns to it with
 * INTLEVEL 15 again. A call0 leaf that may lose a8.
 *
 * `sos_idle_wakes` counts the interrupts the wait has taken, a word per
 * core. */
    .align  4
    .global sos_idle_wait
    .type   sos_idle_wait, @function
sos_idle_wait:
    waiti   0
    .global sos_idle_resume
sos_idle_resume:
    ret

/* The Alloca exception in the kernel, which only windowed code reached
 * through `sos_windowed_call` raises. The faulting window's a0 is in
 * EXCSAVE1, which the kernel holds nothing in: the trap entry has stored the
 * user's a1 it carried, and every resume writes it again. */
kernel_alloca:
    rsr     a0, windowbase
    rotw    -1
    mov     a3, a4                  /* the faulting window's WINDOWBASE */
    rsr     a4, excsave1            /* and its a0 */
    j       alloca_fill

/* The Alloca exception from user mode: `movsp` found every pane of its
 * caller's frame spilled. a1 is the frame and the user's a0 is in it. The
 * frame's WINDOWBASE word, which the next trap rewrites, carries the
 * faulting window's WINDOWBASE across the rotation, and a0 the frame's
 * address; the user's a1 goes back where it was. */
user_alloca:
    rsr     a0, windowbase
    s32i    a0, a1, F_WINDOWBASE
    mov     a0, a1
    xsr     a1, excsave1            /* a1 = user a1, EXCSAVE1 = frame */
    rotw    -1
    l32i    a3, a4, F_WINDOWBASE
    l32i    a4, a4, F_A0            /* the faulting window's a0 back */
    /* Fall through. */

/* Fill the caller's frame as a window underflow would, then retry the
 * `movsp`, which finds its caller live. Entered rotated one pane back from
 * the faulting window, with that window's registers intact as a4.. and its
 * WINDOWBASE in a3: the pane rotated to is the caller's, which is spilled,
 * so a0..a3 are dead and free. PS.OWB is set to the faulting window, the
 * window rotated to the caller's base by its call size, read from the top
 * bits of the faulting window's a0 (now a4), and the underflow handler for
 * that size returns through `rfwu` to the `movsp`. A size of 0 is read as
 * call4. */
alloca_fill:
    rsr     a2, ps
    extui   a1, a2, PS_OWB_SHIFT, PS_OWB_BITS
    slli    a1, a1, PS_OWB_SHIFT
    xor     a2, a2, a1              /* PS.OWB cleared */
    slli    a3, a3, PS_OWB_SHIFT
    or      a2, a2, a3
    wsr     a2, ps
    rsync
    bbsi    a4, 31, 1f
    j       _WindowUnderflow4
1:  rotw    -1                      /* the faulting window's a0 is a8 now */
    bbsi    a8, 30, 2f
    j       _WindowUnderflow8
2:  rotw    -1
    j       _WindowUnderflow12

/* A syscall, a level-1 interrupt or a fault, from user mode. a1 is the
 * running thread's frame and the user's a0 is in it, except from the double
 * path, whose thread is never resumed. PS.EXCM is 1 for the whole save, so no
 * window exception is raised whatever window state the thread left. */
trap_entry:
    s32i    a2, a1, F_A2
    s32i    a3, a1, F_A3
    s32i    a4, a1, F_A4
    s32i    a5, a1, F_A5
    s32i    a6, a1, F_A6
    s32i    a7, a1, F_A7
    s32i    a8, a1, F_A8
    s32i    a9, a1, F_A9
    s32i    a10, a1, F_A10
    s32i    a11, a1, F_A11
    s32i    a12, a1, F_A12
    s32i    a13, a1, F_A13
    s32i    a14, a1, F_A14
    s32i    a15, a1, F_A15
    rsr     a2, excsave1
    s32i    a2, a1, F_A1
    rsr     a2, epc1
    s32i    a2, a1, F_PC
    rsr     a2, ps
    s32i    a2, a1, F_PS
    rsr     a2, sar
    s32i    a2, a1, F_SAR
    rsr     a2, lbeg
    s32i    a2, a1, F_LBEG
    rsr     a2, lend
    s32i    a2, a1, F_LEND
    rsr     a2, lcount
    s32i    a2, a1, F_LCOUNT
    rsr     a2, exccause
    s32i    a2, a1, F_EXCCAUSE
    rsr     a2, excvaddr
    s32i    a2, a1, F_EXCVADDR
    rsr     a2, scompare1
    s32i    a2, a1, F_SCOMPARE1
    rur     a2, threadptr
    s32i    a2, a1, F_THREADPTR
    rsr     a2, windowbase
    s32i    a2, a1, F_WINDOWBASE
    rsr     a2, windowstart
    s32i    a2, a1, F_WINDOWSTART
    rsr     a2, br
    s32i    a2, a1, F_BR
    rsr     a2, acclo
    s32i    a2, a1, F_ACCLO
    rsr     a2, acchi
    s32i    a2, a1, F_ACCHI
    rsr     a2, m0
    s32i    a2, a1, F_M0
    rsr     a2, m1
    s32i    a2, a1, F_M0 + 4
    rsr     a2, m2
    s32i    a2, a1, F_M0 + 8
    rsr     a2, m3
    s32i    a2, a1, F_M0 + 12
    rsr     a2, misc0
    s32i    a2, a1, F_MISC0
    rsr     a2, misc1
    s32i    a2, a1, F_MISC0 + 4
    rsr     a2, misc2
    s32i    a2, a1, F_MISC0 + 8
    rsr     a2, misc3
    s32i    a2, a1, F_MISC0 + 12

    /* The zero-overhead loop is address-triggered: with LCOUNT non-zero,
     * kernel code reaching the user's LEND address (shared code in a flat
     * image) would branch to the user's LBEG. */
    movi    a2, 0
    wsr     a2, lcount

    /* The other 48 physical registers, panes WINDOWBASE + 4 to + 15, three
     * panes at a time. `rotw 3` makes a12..a15 the new a0..a3, so the frame's
     * address, copied into a13 (already saved), is a1 again after it. */
    mov     a13, a1
    rotw    3
    SAVE12  0
    mov     a13, a1
    rotw    3
    SAVE12  48
    mov     a13, a1
    rotw    3
    SAVE12  96
    mov     a13, a1
    rotw    3
    SAVE12  144

    /* Become the kernel, on this window (WINDOWBASE + 12) with the thread's
     * WINDOWSTART left in place: with PS.WOE = 0 neither is read. The context
     * is saved, so EXCM can drop: a fault from here on arrives at the kernel
     * vector with its own EPC1, PS.WOE = 0 keeps every window exception off,
     * and INTLEVEL 15 keeps every interrupt pending until user mode runs
     * again. */
    movi    a2, PS_KERNEL
    wsr     a2, ps
    rsync

    /* Take the kernel lock on the entry stack, then ktrap(frame, cause,
     * faulting address) on the kernel stack from its top. It answers in a2:
     * the frame to resume, this one or another thread's, or a sentinel. */
    mov     a12, a1
    ENTRY_STACK a2, a3
    l32r    a0, .Lkenter
    callx0  a0
    l32r    a1, .Lkstack
    mov     a2, a12
    l32i    a3, a12, F_EXCCAUSE
    l32i    a4, a12, F_EXCVADDR
    l32r    a0, .Lktrap
    callx0  a0
    /* Fall through: the answer in a2. */

/* void sos_resume_frame(u32 frame) -- never returns.
 *
 * The answer `ktrap` and its siblings give, in a2, on the entry stack: a
 * frame to resume, or the idle or retry sentinel. Saw enters here for the
 * first entry to user mode, and for a resume made from inside the kernel
 * with frames still on the full stack (after a death, the kernel resumes
 * whoever runs next), so the answer it is given may be the idle sentinel
 * too. */
    .global sos_resume_frame
sos_resume_frame:
    ENTRY_STACK a3, a4
    bnez    a2, 1f
    /* Nothing to run: sleep without the lock, then ask again under it. */
    l32r    a0, .Lkidle_wait
    callx0  a0
    l32r    a1, .Lkstack
    l32r    a0, .Lkidle
    callx0  a0
    j       sos_resume_frame
1:  bnei    a2, 1, 2f
    /* The syscall waits for another core: wait without the lock, then make
     * it again from the frame. */
    l32r    a0, .Lkretry
    callx0  a0
    l32r    a1, .Lkstack
    mov     a2, a12
    l32r    a0, .Lktrap_retry
    callx0  a0
    j       sos_resume_frame
2:  l32r    a0, .Lkleave
    callx0  a0

/* Restore the context in the frame in a2 and `rfe` into it. The frame's PS
 * carries
 * EXCM = 1 (a saved PS always does, and `frame_init` builds one that does),
 * so writing it keeps interrupts masked and window exceptions off until
 * `rfe`, which clears EXCM and resumes at the frame's PC with its UM,
 * INTLEVEL and window fields. Every one of the 64 physical registers is
 * loaded from the frame, so nothing of the kernel's or another thread's
 * stays readable. Re-arming EXCSAVE1 with the frame makes the next trap save
 * into the thread that is actually running. */
    mov     a1, a2
    l32i    a2, a1, F_SAR
    wsr     a2, sar
    l32i    a2, a1, F_BR
    wsr     a2, br
    l32i    a2, a1, F_ACCLO
    wsr     a2, acclo
    l32i    a2, a1, F_ACCHI
    wsr     a2, acchi
    l32i    a2, a1, F_M0
    wsr     a2, m0
    l32i    a2, a1, F_M0 + 4
    wsr     a2, m1
    l32i    a2, a1, F_M0 + 8
    wsr     a2, m2
    l32i    a2, a1, F_M0 + 12
    wsr     a2, m3
    l32i    a2, a1, F_MISC0
    wsr     a2, misc0
    l32i    a2, a1, F_MISC0 + 4
    wsr     a2, misc1
    l32i    a2, a1, F_MISC0 + 8
    wsr     a2, misc2
    l32i    a2, a1, F_MISC0 + 12
    wsr     a2, misc3
    l32i    a2, a1, F_LBEG
    wsr     a2, lbeg
    l32i    a2, a1, F_LEND
    wsr     a2, lend
    l32i    a2, a1, F_SCOMPARE1
    wsr     a2, scompare1
    l32i    a2, a1, F_THREADPTR
    wur     a2, threadptr
    l32i    a2, a1, F_PC
    wsr     a2, epc1
    l32i    a2, a1, F_PS
    wsr     a2, ps
    isync
    /* LCOUNT once the frame's PS and its EXCM are in place: the loop-back
     * at LEND is taken only with EXCM clear, so from here to `rfe` a live
     * count cannot send this code to the user's LBEG, which the entry's own
     * zeroing guards against on the way in. */
    l32i    a2, a1, F_LCOUNT
    wsr     a2, lcount
    isync
    l32i    a2, a1, F_WINDOWSTART
    wsr     a2, windowstart
    /* To the frame's WINDOWBASE + 12, the window whose a4..a15 are its top
     * three panes; WINDOWBASE is four bits wide, so the write keeps the sum
     * mod 16. Writing WINDOWBASE renames every register, so the frame's
     * address rides across it in EXCSAVE1, where it stays. */
    wsr     a1, excsave1
    l32i    a2, a1, F_WINDOWBASE
    addi    a2, a2, 12
    wsr     a2, windowbase
    rsync
    rsr     a1, excsave1
    /* Top down, three panes at a time: after each `rotw -3` the frame's
     * address is a13 of the group about to be loaded, so it moves to a1 first,
     * a register of the next group down or of the frame's own window. */
    LOAD12  144
    rotw    -3
    mov     a1, a13
    LOAD12  96
    rotw    -3
    mov     a1, a13
    LOAD12  48
    rotw    -3
    mov     a1, a13
    LOAD12  0
    rotw    -3
    mov     a1, a13
    /* The frame's own window. */
    l32i    a0, a1, F_A0
    l32i    a2, a1, F_A2
    l32i    a3, a1, F_A3
    l32i    a4, a1, F_A4
    l32i    a5, a1, F_A5
    l32i    a6, a1, F_A6
    l32i    a7, a1, F_A7
    l32i    a8, a1, F_A8
    l32i    a9, a1, F_A9
    l32i    a10, a1, F_A10
    l32i    a11, a1, F_A11
    l32i    a12, a1, F_A12
    l32i    a13, a1, F_A13
    l32i    a14, a1, F_A14
    l32i    a15, a1, F_A15
    l32i    a1, a1, F_A1            /* user a1 last: it retires the frame */
    rfe

/* ---- a thread's FP state ------------------------------------------------ */

/* The FPU is coprocessor 0. A thread's FP state is f0..f15, FCR and FSR, and
 * it lives in the thread's FP area, after its trap frame (`lib.saw`'s
 * `FP_AREA_BYTES` and the offsets below). These run at a switch and at a
 * thread's first-use trap, called from `lib.saw`; the trap entry and the
 * restore path save and restore none of it.
 *
 * The save and the load set CPENABLE bit 0 before their first FP instruction
 * rather than trust what the register holds: a process can write CPENABLE
 * itself, and these run in the kernel, whose FP instructions trap under the
 * same bit. Both leave it set. The load records the area it loaded in
 * this core's word of `sos_fp_owner_area`, which only it writes: what this
 * core's FPU holds, whatever CPENABLE says (`lib.saw`'s `fp_trap` reads it
 * through `sos_fp_owner`). Each core has an FPU of its own, and a thread is
 * switched in and out on its own core only.
 * All four are call0 leaves; each clobbers a3, and the load and
 * `sos_fp_enable` a4 too. f0..f15 hold a thread's state, never the
 * kernel's. */
    .equ FP_FCR,        64          /* after f0..f15, at 4 * n */
    .equ FP_FSR,        68

    .macro SAVEF n
    ssi     f\n, a2, 4 * \n
    .endm
    .macro LOADF n
    lsi     f\n, a2, 4 * \n
    .endm

/* void sos_fp_save(u32 area) */
    .section .text.sos_fp_save, "ax"
    .align  4
    .global sos_fp_save
    .type   sos_fp_save, @function
sos_fp_save:
    movi    a3, 1
    wsr     a3, cpenable
    rsync
    .irp n, 0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15
    SAVEF   \n
    .endr
    rur     a3, fcr
    s32i    a3, a2, FP_FCR
    rur     a3, fsr
    s32i    a3, a2, FP_FSR
    ret
    .size   sos_fp_save, . - sos_fp_save

/* void sos_fp_load(u32 area) */
    .section .text.sos_fp_load, "ax"
    .literal .Lfp_owner_area, sos_fp_owner_area
    .align  4
    .global sos_fp_load
    .type   sos_fp_load, @function
sos_fp_load:
    movi    a3, 1
    wsr     a3, cpenable
    rsync
    .irp n, 0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15
    LOADF   \n
    .endr
    l32i    a3, a2, FP_FCR
    wur     a3, fcr
    l32i    a3, a2, FP_FSR
    wur     a3, fsr
    l32r    a4, .Lfp_owner_area
    rsr     a3, prid
    extui   a3, a3, PRID_APP_BIT, 1
    addx4   a4, a3, a4
    s32i    a2, a4, 0
    ret
    .size   sos_fp_load, . - sos_fp_load

/* void sos_fp_enable(u32 on): CPENABLE bit 0 set if `on` is nonzero, clear
 * otherwise, and every other bit clear. The other coprocessors are never
 * enabled, so their instructions are faults. */
    .section .text.sos_fp_enable, "ax"
    .align  4
    .global sos_fp_enable
    .type   sos_fp_enable, @function
sos_fp_enable:
    movi    a3, 1
    movi    a4, 0
    moveqz  a3, a4, a2
    wsr     a3, cpenable
    rsync
    ret
    .size   sos_fp_enable, . - sos_fp_enable

/* u32 sos_fp_owner(void): the area `sos_fp_load` last loaded, 0 before the
 * first load. */
    .section .text.sos_fp_owner, "ax"
    .literal .Lfp_owner_read, sos_fp_owner_area
    .align  4
    .global sos_fp_owner
    .type   sos_fp_owner, @function
sos_fp_owner:
    l32r    a2, .Lfp_owner_read
    rsr     a3, prid
    extui   a3, a3, PRID_APP_BIT, 1
    addx4   a2, a3, a2
    l32i    a2, a2, 0
    ret
    .size   sos_fp_owner, . - sos_fp_owner

    .section .bss.sos_fp_owner_area, "aw", @nobits
    .align  4
sos_fp_owner_area:
    .space  8

/* ---- calling a windowed function from the kernel ------------------------- */

/* u32 sos_windowed_call(u32 fn, u32 a, u32 b, u32 c, u32 d, u32 e, u32 f)
 *
 * A call0 function that calls the windowed function `fn` with six arguments
 * and returns its result: how the call0 kernel reaches a function in the
 * mask ROM. The six are every argument register a `callx8` passes; `f` is
 * the call0 caller's seventh argument word, on its stack. A callee reads
 * only the arguments it takes, so a caller may pass fewer. It sits in IRAM,
 * so a caller that must not fetch through the flash cache while it runs (a
 * board's PLL bring-up) can call it. It is refused once the loader has begun
 * (`sos_windowed_call_close`): the ROM's functions read tables in the ROM's
 * RAM, which a process may be given, so after that the call stops the
 * machine through `sos_windowed_call_refused` (the board's `lib.saw`) before
 * `fn` runs.
 *
 * The kernel runs with PS.WOE = 0 and whatever WINDOWSTART the last trap
 * left. For the call this frame is the only live window (WINDOWSTART = 1 <<
 * WINDOWBASE), so the callee's first reference spills no frame that does not
 * exist, and PS.WOE = 1 with EXCM = 0, so `entry` is legal; INTLEVEL stays
 * 15, so no interrupt is taken. Both are put back as they were afterwards.
 * `callx8` makes the callee's window this frame's a8..a23, so a12..a15,
 * which call0 keeps, are saved here; a0..a7 are this frame's own, which the
 * windowed callee keeps, its return address among them. The 48 registers
 * outside the kernel's window are the callee's to clobber, and the next
 * resume reloads all 64.
 *
 * This frame is a call8 window to the callee, so it can be spilled and
 * filled like any other if the callee nests deep enough: the word at a1 - 12,
 * in the 16 bytes below this frame that the windowed ABI keeps for its
 * caller's spill, is the stack-pointer slot its own spill reads to find its
 * extra save area, and names this frame's top, so that area is bytes 32..47
 * of its 64. A fault in
 * such a spill or fill is the kernel's (the double vector's PS.UM test); an
 * Alloca exception under it is handled at the kernel vector.
 *
 * `retw` takes the top two bits of its return address from its own PC, so
 * this function must sit where those bits are 01, as IRAM does.
 *
 * Its section is not kept: the board's linker script places it in IRAM behind
 * the trap path, and an image that never calls the ROM leaves it out. */
    .section .iram.text.windowed_call, "ax"
    .literal .Lwindowed_call_closed, sos_windowed_call_closed
    .literal .Lwindowed_call_refused, sos_windowed_call_refused
    .align  4
    .global sos_windowed_call
    .type   sos_windowed_call, @function
sos_windowed_call:
    l32r    a8, .Lwindowed_call_closed
    l32i    a8, a8, 0
    bnez    a8, 1f
    l32i    a9, a1, 0               /* f */
    addi    a1, a1, -64
    s32i    a12, a1, 4
    s32i    a13, a1, 8
    s32i    a14, a1, 12
    s32i    a15, a1, 16
    rsr     a8, ps
    s32i    a8, a1, 20
    rsr     a8, windowstart
    s32i    a8, a1, 24
    addi    a8, a1, 64
    addi    a10, a1, -16
    s32i    a8, a10, 4
    rsr     a8, windowbase
    ssl     a8
    movi    a10, 1
    sll     a10, a10
    wsr     a10, windowstart
    movi    a10, 1
    slli    a10, a10, PS_WOE_SHIFT
    addi    a10, a10, PS_KERNEL
    wsr     a10, ps
    rsync
    mov     a10, a3
    mov     a11, a4
    mov     a12, a5
    mov     a13, a6
    mov     a14, a7
    mov     a15, a9
    callx8  a2
    mov     a2, a10
    l32i    a7, a1, 20
    wsr     a7, ps
    rsync
    l32i    a7, a1, 24
    wsr     a7, windowstart
    rsync
    l32i    a12, a1, 4
    l32i    a13, a1, 8
    l32i    a14, a1, 12
    l32i    a15, a1, 16
    addi    a1, a1, 64
    ret
1:  l32r    a0, .Lwindowed_call_refused
    callx0  a0                      /* sos_windowed_call_refused(fn): stops */

/* void sos_windowed_call_close(void): from here on `sos_windowed_call`
 * refuses. `lib.saw`'s `payload_start`, the loader's first read of the root
 * image, calls it. Any non-zero word closes the stub; the word's own address
 * is one. */
    .section .text.sos_windowed_call_close, "ax"
    .literal .Lwindowed_call_closed2, sos_windowed_call_closed
    .align  4
    .global sos_windowed_call_close
    .type   sos_windowed_call_close, @function
sos_windowed_call_close:
    l32r    a2, .Lwindowed_call_closed2
    s32i    a2, a2, 0
    ret

    .section .bss.sos_windowed_call_closed, "aw", @nobits
    .align  4
sos_windowed_call_closed:
    .space  4

    .section .bss.sos_idle_wakes, "aw", @nobits
    .align  4
    .global sos_idle_wakes
sos_idle_wakes:
    .space  8

/* Where each core was when the stop interrupt took it (`stop_nmi`): its EPC7,
 * 0 until then. */
    .section .bss.sos_stop_pcs, "aw", @nobits
    .align  4
    .global sos_stop_pcs
sos_stop_pcs:
    .space  8

