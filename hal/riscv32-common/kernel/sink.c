// SOS riscv32 kernel HAL, native half, shared by every riscv32 board.
//
// It names CSRs, one instruction and two linker symbol pairs and nothing about
// a board, so both boards' build entries point at this one file. If a board
// ever needs a different leaf, it declares that leaf itself (the `extern` block
// in each board's `lib.saw` is already split by caller for that reason).
//
// Every line in this file is C for one of two reasons, and each function
// states its own:
//
//   1. an instruction with no Saw spelling: `wfi`, and every CSR access,
//      since a CSR number is an assembly-time immediate (`csrw pmpaddr3, x`
//      names the register in the instruction, so a computed index has to
//      become a switch);
//   2. a linker symbol's address, which Saw cannot name (`extern` declares only
//      functions, an extern function is not usable as a value, and `@export` on
//      a static emits a definition rather than a reference).
//
// The console write loop and the stop are Saw in the board's `lib.saw`, and all
// of the PMP region arithmetic (the config-word staging, the TOR pairing and
// the grant budget) is Saw in the shared `rv32core` module beside this file.
// This file programs the registers it is handed and decides nothing.
//
// The shared `trap.S` is the trap entry and the M -> U transition, each
// board's `boot.S` is its reset entry, and each board's linker script bounds
// the two symbol pairs below. `../user/syscall.c` is the process-side
// counterpart, shared the same way.

typedef unsigned int u32;

// ---- the appended payload -------------------------------------------------
//
// C because: a linker symbol's address (reason 2 above). The root image rides
// after the kernel in the same ELF, in the `.payload` section the board's own
// linker script bounds with `_payload_start` / `_payload_end`. An image with no
// payload gets an empty section and start == end.

extern unsigned char _payload_start[];
extern unsigned char _payload_end[];

u32 sos_payload_start(void) { return (u32)(unsigned long)_payload_start; }
u32 sos_payload_end(void)   { return (u32)(unsigned long)_payload_end; }

// The child images, in the `.childimg` section the linker script bounds with
// `_childimg_start` / `_childimg_end`: the one place in the kernel's RAM a
// region table row may lie.

extern unsigned char _childimg_start[];
extern unsigned char _childimg_end[];

u32 sos_childimg_start(void) { return (u32)(unsigned long)_childimg_start; }
u32 sos_childimg_end(void)   { return (u32)(unsigned long)_childimg_end; }

// ---- the boot region table ------------------------------------------------
//
// C because: a linker symbol's address (reason 2 above), the same reason and
// shape as the payload bounds. The build-emitted region table lands in the
// `.regions` section the board's own linker script bounds; an image built with
// no children gets an empty section and start == end, which the kernel reads
// as zero regions.
//
// The table's rows carry blob bases the linker resolved when it placed the
// generated stub, so no per-child symbol has to be nameable here.

extern unsigned char _region_table_start[];
extern unsigned char _region_table_end[];

u32 sos_region_table_start(void) { return (u32)(unsigned long)_region_table_start; }
u32 sos_region_table_end(void)   { return (u32)(unsigned long)_region_table_end; }

// ---- the kernel's own zeroed memory ---------------------------------------
//
// C because: a linker symbol's address, as above. `[_sos_slabs_start,
// _sos_slabs_end)` is the `.bss.sos_slab*` input sections, where the build
// links an image's slab areas; no other static of the kernel lies in it.

extern unsigned char _sos_slabs_start[];
extern unsigned char _sos_slabs_end[];

u32 sos_kernel_slabs_start(void) { return (u32)(unsigned long)_sos_slabs_start; }
u32 sos_kernel_slabs_end(void)   { return (u32)(unsigned long)_sos_slabs_end; }

// ---- the kernel stack -----------------------------------------------------
//
// C because: a linker symbol's address, and the stack pointer, which Saw has
// no spelling for. `[_stack_bottom, _stack_top)` is the stack the boot shim
// loads and every trap reloads. `sos_stack_pointer` is a leaf that reads `sp`
// as it stands inside it, so a caller learns an address below its own frame.

extern unsigned char _stack_bottom[];
extern unsigned char _stack_top[];

u32 sos_kernel_stack_bottom(void) { return (u32)(unsigned long)_stack_bottom; }
u32 sos_kernel_stack_top(void)    { return (u32)(unsigned long)_stack_top; }

u32 sos_stack_pointer(void) {
    u32 sp;
    __asm__ volatile("mv %0, sp" : "=r"(sp));
    return sp;
}

// ---- the entry stacks and the hart ------------------------------------------
//
// C because: linker symbols' addresses, and a CSR. `[_entry_stacks_bottom,
// _entry_stacks_top)` holds every core's entry stack, `ENTRY_STACK_SIZE` bytes
// each from core 0's up, which `trap.S` finds by `mhartid`.

extern unsigned char _entry_stacks_bottom[];
extern unsigned char _entry_stacks_top[];

u32 sos_entry_stacks_bottom(void) {
    return (u32)(unsigned long)_entry_stacks_bottom;
}
u32 sos_entry_stacks_top(void) {
    return (u32)(unsigned long)_entry_stacks_top;
}

u32 sos_hart_id(void) {
    u32 id;
    __asm__ volatile("csrr %0, mhartid" : "=r"(id));
    return id;
}

// ---- PMP register access --------------------------------------------------
//
// C because: the CSR number is an assembly-time immediate (reason 1 above),
// which is why an indexed write is a switch rather than a loop.
//
// What a region means (the TOR pair, the config bits, which entries the board
// budget spends, what a sosimg permission mask becomes) is `rv32core`'s. These
// two functions place words in registers.

// The switch covers all sixteen entries the part implements, so the budget
// above it is `rv32core`'s decision alone.
void sos_pmpaddr_write(u32 i, u32 v) {
    switch (i) {
    case 0:  __asm__ volatile("csrw pmpaddr0, %0"  :: "r"(v)); break;
    case 1:  __asm__ volatile("csrw pmpaddr1, %0"  :: "r"(v)); break;
    case 2:  __asm__ volatile("csrw pmpaddr2, %0"  :: "r"(v)); break;
    case 3:  __asm__ volatile("csrw pmpaddr3, %0"  :: "r"(v)); break;
    case 4:  __asm__ volatile("csrw pmpaddr4, %0"  :: "r"(v)); break;
    case 5:  __asm__ volatile("csrw pmpaddr5, %0"  :: "r"(v)); break;
    case 6:  __asm__ volatile("csrw pmpaddr6, %0"  :: "r"(v)); break;
    case 7:  __asm__ volatile("csrw pmpaddr7, %0"  :: "r"(v)); break;
    case 8:  __asm__ volatile("csrw pmpaddr8, %0"  :: "r"(v)); break;
    case 9:  __asm__ volatile("csrw pmpaddr9, %0"  :: "r"(v)); break;
    case 10: __asm__ volatile("csrw pmpaddr10, %0" :: "r"(v)); break;
    case 11: __asm__ volatile("csrw pmpaddr11, %0" :: "r"(v)); break;
    case 12: __asm__ volatile("csrw pmpaddr12, %0" :: "r"(v)); break;
    case 13: __asm__ volatile("csrw pmpaddr13, %0" :: "r"(v)); break;
    case 14: __asm__ volatile("csrw pmpaddr14, %0" :: "r"(v)); break;
    case 15: __asm__ volatile("csrw pmpaddr15, %0" :: "r"(v)); break;
    default: break;
    }
}

// The four config registers covering entries 0-3, 4-7, 8-11 and 12-15, written
// together so a partially programmed region set is never live. On RV32 each
// holds four entries' config bytes; RV64 packs eight per register and numbers
// them evenly, so this file is per-profile.
void sos_pmpcfg_write(u32 w0, u32 w1, u32 w2, u32 w3) {
    __asm__ volatile("csrw pmpcfg0, %0" :: "r"(w0) : "memory");
    __asm__ volatile("csrw pmpcfg1, %0" :: "r"(w1) : "memory");
    __asm__ volatile("csrw pmpcfg2, %0" :: "r"(w2) : "memory");
    __asm__ volatile("csrw pmpcfg3, %0" :: "r"(w3) : "memory");
}

// ---- which interrupt classes may reach this hart --------------------------
//
// C because: the CSR number is an assembly-time immediate (reason 1 above).
// Which classes, and the shadow the mask is staged in, are the board's, so
// this leaf is declared in each board's own `extern` block rather than in
// `rv32core`'s.
//
// This does not write the global interrupt enable (mstatus.MIE). SOS never sets
// it: a machine interrupt reaches a lower privilege mode unconditionally and
// reaches M-mode only through that bit, so leaving it clear means interrupts
// are taken from user mode only.

void sos_mie_write(u32 mask) { __asm__ volatile("csrw mie, %0" :: "r"(mask) : "memory"); }

// `mcounteren` is the set of counters (`cycle`, `time`, `instret`, the event
// counters) a lower privilege mode may read; a clear bit makes the read an
// illegal instruction. On a hart with supervisor mode (`misa` bit 18) U-mode
// needs `scounteren`'s bit as well, so the two are written together. Neither
// reset value is promised, so each hart writes them at boot.
void sos_counteren_write(u32 m_mask, u32 s_mask) {
    u32 misa;
    __asm__ volatile("csrw mcounteren, %0" :: "r"(m_mask) : "memory");
    __asm__ volatile("csrr %0, misa" : "=r"(misa));
    if (misa & (1u << 18))
        __asm__ volatile("csrw scounteren, %0" :: "r"(s_mask) : "memory");
}

// ---- parking the core while the kernel idles ------------------------------
//
// C because: `wfi` is an instruction (reason 1 above).
//
// It wakes on a pending interrupt of a locally enabled class regardless of the
// global enable, which is what the idle path needs: SOS never sets that bit, so
// the interrupt is never taken here. The core resumes at the next instruction
// and the board's `irq_poll` asks the controller what arrived. A spurious wake
// costs one poll.
//
// Not every board calls it. The virt board's `wait_for_irq` does. The
// ESP32-C3's is deliberately empty (its emulator's interrupt matrix never
// raises `mip`, so `wfi` would sleep forever), so that board declares no
// `extern` for this leaf and `--gc-sections` drops it.

void sos_wait_for_irq(void) { __asm__ volatile("wfi"); }
