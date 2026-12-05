// SOS Xtensa kernel HAL, native half every board shares: call0.
//
// Each function states why it is C, for one of the two reasons spec §5c
// allows:
//
//   1. an instruction with no Saw spelling: every special-register access
//      (`rsr`/`wsr` name the register in the instruction) and `simcall`;
//   2. a linker symbol's address, which Saw cannot name.
//
// Nothing here names a board's device: the board's own `sink.c` holds the
// rest of its native leaves (its console's fault report, anything that must
// run from IRAM). The interrupt matrix and the timers are memory-mapped and
// driven from Saw; this file only places words in special registers and
// decides nothing. `trap.S` is the vectors and the trap entry.
//
// The linker script a board links this through defines `_payload_start`,
// `_payload_end`, `_region_table_start`, `_region_table_end`,
// `_sos_slabs_start`, `_sos_slabs_end`, `_stack_bottom`, `_stack_top`,
// `_entry_stacks_bottom` and `_entry_stacks_top`, and `_sos_semihosting`.
//
// Built call0 with no FPU (`-windowed`, `-fp`), as the whole kernel is, so
// nothing here may reach a libgcc or ROM helper: those are windowed.

#include "sink.h"

// ---- the appended payload -------------------------------------------------
//
// C because: a linker symbol's address (reason 2). The root image or a
// hand-assembled user payload rides in the `.payload` section the board's
// linker script bounds with `_payload_start` / `_payload_end`; an image with
// no payload gets an empty section and start == end.

extern unsigned char _payload_start[];
extern unsigned char _payload_end[];

u32 sos_payload_start(void) { return (u32)(unsigned long)_payload_start; }
u32 sos_payload_end(void)   { return (u32)(unsigned long)_payload_end; }

// ---- the boot region table ------------------------------------------------
//
// C because: a linker symbol's address (reason 2), the payload's shape. An
// image built with no children gets an empty `.regions` section, which the
// kernel reads as zero regions.

extern unsigned char _region_table_start[];
extern unsigned char _region_table_end[];

u32 sos_region_table_start(void) {
    return (u32)(unsigned long)_region_table_start;
}
u32 sos_region_table_end(void) {
    return (u32)(unsigned long)_region_table_end;
}

// ---- the kernel's own zeroed memory ---------------------------------------
//
// C because: a linker symbol's address (reason 2). `[_sos_slabs_start,
// _sos_slabs_end)` is the `.bss.sos_slab*` input sections, where the build
// links an image's slab areas; no other static of the kernel lies in it.

extern unsigned char _sos_slabs_start[];
extern unsigned char _sos_slabs_end[];

u32 sos_kernel_slabs_start(void) {
    return (u32)(unsigned long)_sos_slabs_start;
}
u32 sos_kernel_slabs_end(void) {
    return (u32)(unsigned long)_sos_slabs_end;
}

// ---- the kernel stack -----------------------------------------------------
//
// C because: a linker symbol's address (reason 2), and the stack pointer
// (reason 1). `[_stack_bottom, _stack_top)` is the stack the boot shim loads
// and every trap reloads. `sos_stack_pointer` is a leaf that reads `a1` as it
// stands inside it, so a caller learns an address below its own frame.

extern unsigned char _stack_bottom[];
extern unsigned char _stack_top[];

u32 sos_kernel_stack_bottom(void) {
    return (u32)(unsigned long)_stack_bottom;
}
u32 sos_kernel_stack_top(void) {
    return (u32)(unsigned long)_stack_top;
}

u32 sos_stack_pointer(void) {
    u32 sp;
    __asm__ volatile("mov %0, a1" : "=a"(sp));
    return sp;
}

// ---- the entry stacks and the core's number --------------------------------
//
// C because: linker symbols' addresses (reason 2), and a special register
// (reason 1). `[_entry_stacks_bottom, _entry_stacks_top)` holds every core's
// entry stack, `ENTRY_STACK_SIZE` bytes each from core 0's up, which `trap.S`
// finds by the core's number: `PRID` bit 13, clear on the PRO CPU (0xCDCD)
// and set on the APP CPU (0xABAB).

extern unsigned char _entry_stacks_bottom[];
extern unsigned char _entry_stacks_top[];

u32 sos_entry_stacks_bottom(void) {
    return (u32)(unsigned long)_entry_stacks_bottom;
}
u32 sos_entry_stacks_top(void) {
    return (u32)(unsigned long)_entry_stacks_top;
}

u32 sos_core_number(void) {
    u32 prid;
    __asm__ volatile("rsr %0, prid" : "=a"(prid));
    return (prid >> 13) & 1;
}

// ---- the core's interrupt registers ---------------------------------------
//
// C because: special registers (reason 1). INTENABLE gates each CPU interrupt
// at the core; INTERRUPT shows each one pending whether or not it is enabled
// (the S3's ABI.md §6b), which is what the idle poll and the trap-time claim
// read; INTCLEAR drops an edge-triggered or software interrupt's latch.
//
// None of these touches PS. The kernel runs at INTLEVEL 15 and user mode at
// 0, so an enabled interrupt is taken from user mode, or at the idle `waiti`
// (`trap.S`'s `sos_idle_wait`).

void sos_intenable_write(u32 mask) {
    __asm__ volatile("wsr %0, intenable\n rsync" :: "a"(mask) : "memory");
}

u32 sos_interrupt_read(void) {
    u32 v;
    __asm__ volatile("rsr %0, interrupt" : "=a"(v));
    return v;
}

void sos_intclear_write(u32 mask) {
    __asm__ volatile("wsr %0, intclear\n rsync" :: "a"(mask) : "memory");
}

// ---- the idle wake count --------------------------------------------------
//
// C because: a linker symbol (reason 2). `trap.S`'s kernel vector adds one to
// this core's word of `sos_idle_wakes` for each interrupt the idle `waiti`
// takes.

extern u32 sos_idle_wakes[2];

u32 sos_idle_wake_count(void) {
    return ((volatile u32 *)sos_idle_wakes)[sos_core_number()];
}

// ---- where a stopped core was ---------------------------------------------
//
// C because: a linker symbol (reason 2). `trap.S`'s stop interrupt writes
// the core's EPC7 into its word of `sos_stop_pcs` as it acknowledges a stop;
// 0 until then.

extern u32 sos_stop_pcs[2];

u32 sos_stop_pc(u32 core) {
    return ((volatile u32 *)sos_stop_pcs)[core & 1];
}

// ---- the cycle counter ----------------------------------------------------
//
// C because: a special register (reason 1). CCOUNT advances once per CPU
// cycle on a part; the emulator runs it at 40 MHz of host time whatever the
// clock registers say (the S3's ABI.md §6a). A board's `clock_init` measures
// the CPU's speed with it against its timer.

u32 sos_ccount_read(void) {
    u32 v;
    __asm__ volatile("rsr %0, ccount" : "=a"(v));
    return v;
}

// ---- stopping the emulator ------------------------------------------------
//
// C because: `simcall` is an instruction (reason 1); `sink.h` says how it
// ends the emulator and when it does not. The function is `sink.h`'s
// `sos_sim_exit_inline`, which a board's own C that stops the machine calls
// in place, as this does.

void sos_sim_exit(u32 status) {
    sos_sim_exit_inline(status);
}

// Whether this image is a board image, linked for the part: 1 when
// `_sos_semihosting` is 0, as a board image is linked, and 0 for an image
// linked for the emulator. The same linker constant read the same way, for
// what differs between the two machines beyond the stop (a board's `lib.saw`
// `board_image`).
u32 sos_board_image(void) {
    return (u32)(unsigned long)_sos_semihosting == 0;
}
