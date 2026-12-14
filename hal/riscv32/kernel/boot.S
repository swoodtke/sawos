/* SOS boot shim, QEMU `virt` board profile, M-mode.
 *
 * Board half only. The trap entry, the 32-word frame save and restore, and
 * `sos_resume_frame` are shared by every riscv32 board and live in
 * `../../riscv32-common/kernel/trap.S`. This file owns what a board owns:
 *
 *   1. `_start`, the reset entry. QEMU (`-M virt -bios none -kernel sos.elf`)
 *      resets every hart into M-mode and jumps each to the ELF entry at RAM
 *      base 0x8000_0000, where `.text.boot` (this file) is placed first by
 *      virt.ld. Hart 0 sets up the stack, installs `trap_entry`, zeroes .bss,
 *      and calls the Saw `kmain`. Every other hart parks until hart 0
 *      releases it (`.Lsecondary`).
 *   2. `kernel_fault`: reporting a kernel-mode trap writes a device, and this
 *      board has a sifive_test finisher to fail through.
 *
 * The kernel stack is reserved by `virt.ld`. `trap.S` states the contract
 * between the two halves: it takes `kernel_fault` from here and `_stack_top`
 * from `virt.ld`, and gives back `trap_entry` and `sos_resume_frame`.
 *
 * This file, `trap.S`, and the CSR/PMP helpers in the shared `sink.c` are the
 * riscv32 half of the HAL; `ktrap` and everything above it is
 * architecture-neutral.
 */
    .equ SIFIVE_TEST,   0x00100000
    .equ FINISHER_FAIL, 0x3333

    .equ MIP_MSIP,      0x8         /* mip/mie bit 3: software interrupt */

    .section .text.boot, "ax", @progbits
    .globl _start
_start:
    csrr    t0, mhartid
    bnez    t0, .Lsecondary

    /* Stack: the reservation in .bss made by virt.ld, top-aligned. */
    la      sp, _stack_top

    /* We are the kernel: mode witness clear. */
    csrw    mscratch, zero

    /* Install the machine trap vector (direct mode: mtvec low bits = 0). */
    la      t0, trap_entry
    csrw    mtvec, t0

    /* Zero .bss [_bss_start, _bss_end) a word at a time. No preemption point:
     * this runs before kmain and before any interrupt can be delivered. */
    la      t0, _bss_start
    la      t1, _bss_end
1:
    bgeu    t0, t1, 2f
    sw      zero, 0(t0)
    addi    t0, t0, 4
    j       1b
2:
    /* No counter readable from U-mode (`core_harden` in lib.saw). */
    call    sos_core_harden

    /* Enter the Saw kernel. It exits via the SiFive finisher and does not
     * return; if it does, hang rather than execute past the image. */
    call    kmain
hang:
    wfi
    j       hang

/* ---- the other harts ----------------------------------------------------- */

/* A hart other than 0 waits, touching no memory, for hart 0 to release it by
 * raising its software interrupt (`hal.start_core`): `wfi` with that one
 * class enabled and the global enable clear wakes on it without taking it.
 * A hart with no entry stack, one past the board's cores (`ENTRY_STACKS`),
 * is never released and sleeps for good with every class disabled.
 *
 * Released, it installs the trap vector, clears the mode witness, and enters
 * the kernel on its own entry stack: `sos_core_enter` sets up its interrupt
 * sources, says it is up and takes the kernel lock; `kcore_secondary` then
 * runs on the kernel stack from its top and goes idle through the trap
 * path's answer handling, never returning. */
.Lsecondary:
    lui     t1, %hi(ENTRY_STACKS)
    addi    t1, t1, %lo(ENTRY_STACKS)
    bltu    t0, t1, 1f
    csrw    mie, zero
2:
    wfi
    j       2b
1:
    li      t1, MIP_MSIP
    csrw    mie, t1
3:
    wfi
    csrr    t1, mip
    andi    t1, t1, MIP_MSIP
    beqz    t1, 3b

    csrw    mscratch, zero
    la      t1, trap_entry
    csrw    mtvec, t1

    addi    t0, t0, 1
    lui     t1, %hi(ENTRY_STACK_SIZE)
    addi    t1, t1, %lo(ENTRY_STACK_SIZE)
    mul     t0, t0, t1
    la      sp, _entry_stacks_bottom
    add     sp, sp, t0
    call    sos_core_harden
    call    sos_core_enter
    la      sp, _stack_top
    call    kcore_secondary
4:
    wfi
    j       4b

/* ---- the kernel-mode trap reporter --------------------------------------- */

/* A trap the kernel took: write FINISHER_FAIL with mcause in the code bits, so
 * the emulator exits non-zero carrying the fault cause.
 *
 * `trap.S` jumps here when the mode witness says the trap came from the kernel
 * itself, with `sp` the kernel stack again. It is board code (a device write),
 * so the shared half takes it as a symbol.
 *
 * It is a stop, so it first ends a console claim through `kcore`'s
 * `sos_console_stop` (spec §9a), which with no claim returns at once; mcause
 * is read after it, from the CSR, which the call leaves as it was. */
    .section .text.fault, "ax", @progbits
    .globl kernel_fault
kernel_fault:
    call    sos_console_stop
    csrr    t0, mcause
    slli    t0, t0, 16
    li      t1, FINISHER_FAIL
    or      t0, t0, t1
    li      t2, SIFIVE_TEST
    sw      t0, 0(t2)
3:
    wfi
    j       3b
