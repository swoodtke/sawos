// SOS arm64 kernel HAL, native half.
//
// Most of this file is C for one of two reasons, and each function states its
// own:
//
//   1. an instruction with no Saw spelling: `hlt` with pinned registers,
//      `msr`/`mrs`, `dsb`/`isb`/`tlbi`;
//   2. a linker symbol's address, which Saw cannot name (`extern` declares
//      only functions, an extern function is not usable as a value, and
//      `@export` on a static emits a definition rather than a reference).
//
// The exceptions say why where they stand: the two translation-control
// constants `boot.S` reads, and `sos_mmu_tables`, a sequencing shim.
//
// `boot.S` beside this file is the vectors and the privilege transitions;
// `lib.saw` is the Saw surface the kernel imports. `hal/arm64/user/` is the
// process-side counterpart.

typedef unsigned long u64;
typedef unsigned int  u32;

// ---- from lib.saw ---------------------------------------------------------
//
// Building the tables is arithmetic and 64-bit stores, so it is Saw. What is
// left here is the activation: system registers, barriers and a TLB flush.
// `sos_mair_value` comes across with the table because MAIR's bytes are the
// other half of the descriptor encoding `lib.saw` owns; checking them here
// catches a memory type added there without a matching edit in this file.

u64 sos_page_tables_build(void);
u64 sos_linmap_build(void);
u64 sos_mair_value(void);

// ---- the linear map, and the one arithmetic fact this file needs ------------
//
// The kernel links in the high half and loads at its physical addresses
// (`virt.ld` adds the offset to the VMA and takes it back off with `AT`). So
// every linker symbol's address here is a kernel address, and the places below
// that publish an address as data have to hand back the physical one.
//
// This mask is the complement of the offset `virt.ld` and `lib.saw` both spell,
// and must equal `virt.ld`'s exported `LINMAP_PHYS_MASK`. Nothing checks this
// copy: `linmap_offset_probe` in `lib.saw` checks only `lib.saw`'s offset
// against where the linker placed the kernel.
#define SOS_LINMAP_PHYS_MASK 0x0000007FFFFFFFFFUL

// ---- the two translation-control words boot.S installs ----------------------
//
// Defined here and read by `boot.S`, so each value is spelled once. The MMU has
// to be on before any compiled code can run at its link address, so the enable
// sequence is hand-written assembly, but the values it installs live here.
// `boot.S` loads both out of `.rodata` through a masked (physical) pointer,
// which works with the MMU off because `.rodata` is loaded at that address.
//
// MAIR is the one word this file cannot own: `lib.saw` builds it from the
// `MemoryType` cases the descriptors use, and a `const` initializer cannot call
// a function. So it is copied here and checked against the original in
// `sos_mmu_tables` below, on every boot.

const u64 sos_boot_mair = 0x000000000004FF00UL;

// T0SZ = T1SZ = 25: a 39-bit VA on both halves, level 1 first, 4 KiB granule.
// EPD1 is clear, so the high half is walked. A1 = 0, so TTBR0 defines the ASID.
// IPS = 0: a 32-bit output address, which covers this board's map.
const u64 sos_boot_tcr = 25UL                   // T0SZ
                       | (1UL << 8)             // IRGN0: walks write-back cacheable
                       | (1UL << 10)            // ORGN0: likewise
                       | (3UL << 12)            // SH0: inner shareable
                       | (0UL << 14)            // TG0: 4 KiB granule
                       | (25UL << 16)           // T1SZ
                       | (0UL << 22)            // A1: TTBR0 holds the ASID
                       | (0UL << 23)            // EPD1: walk the high half
                       | (1UL << 24)            // IRGN1
                       | (1UL << 26)            // ORGN1
                       | (3UL << 28)            // SH1
                       | (2UL << 30)            // TG1: 4 KiB granule
                       | (0UL << 32);           // IPS: 32-bit output

// ---- stopping the machine -------------------------------------------------
//
// C because: `hvc` with the PSCI function number pinned in x0, an instruction
// and a register assignment Saw cannot spell, and the status line is written
// the way the kernel's own panic path writes, straight to the console
// register.
//
// PSCI `SYSTEM_OFF` over the `hvc` conduit stops the machine under every
// accelerator (semihosting's `hlt` is an emulator service the hardware
// accelerators do not offer), but the emulator exits with status 0 whatever
// the guest meant, and the harness asserts on the status: `umode_bad_calls`
// encodes its whole verdict in the number, and a failing kernel must never
// read as a passing run. So the status travels on the console, as the last
// line before the power-off, and the harness reads it from there
// (`tools/sos_runner.py`, `EXIT_LINE`). The line is
//
//     <newline> SOS exit status <decimal> <newline>
//
// the first newline so it begins a line whatever the console left unfinished.
//
// Real hardware has no emulator to read it; a board build replaces this with
// a reset.

#define PSCI_SYSTEM_OFF 0x84000008UL
#define SOS_LINMAP_OFFSET (~SOS_LINMAP_PHYS_MASK)
#define PL011_BASE 0x09000000UL
#define PL011_FR_TXFF 0x20u

static void exit_put(char c) {
    volatile u32 *uart = (volatile u32 *)(PL011_BASE | SOS_LINMAP_OFFSET);
    while (uart[0x18 / 4] & PL011_FR_TXFF) {
    }
    uart[0] = (u32)(unsigned char)c;
}

static void exit_text(const char *s) {
    while (*s) {
        exit_put(*s++);
    }
}

__attribute__((noreturn))
void sos_platform_exit(u64 code) {
    char digits[24];
    int n = 0;
    do {
        digits[n++] = (char)('0' + code % 10);
        code /= 10;
    } while (code != 0);
    exit_text("\nSOS exit status ");
    while (n > 0) {
        exit_put(digits[--n]);
    }
    exit_put('\n');
    register u64 x0 __asm__("x0") = PSCI_SYSTEM_OFF;
    __asm__ volatile("hvc #0" : "+r"(x0) :: "memory", "x1", "x2", "x3");
    for (;;) { __asm__ volatile("wfi"); }
}

// ---- the appended payload -------------------------------------------------
//
// C because: a linker symbol's address (reason 2 above). The root image rides
// after the kernel's own sections in the same ELF, in the `.payload` part of
// `.images` that virt.ld bounds with `_payload_start` / `_payload_end`. An
// image with no payload gets an empty part and start == end.

extern unsigned char _payload_start[];
extern unsigned char _payload_end[];

// Masked to physical: these bounds are granted to EL0 and read by the loader as
// an image base, both physical readings, while the symbol itself is a high link
// address. See the linear-map note at the top.
u64 sos_payload_start(void) { return (u64)_payload_start & SOS_LINMAP_PHYS_MASK; }
u64 sos_payload_end(void)   { return (u64)_payload_end   & SOS_LINMAP_PHYS_MASK; }

// The child images, in the `.childimg` part of `.images` virt.ld bounds with
// `_childimg_start` / `_childimg_end`: the one place in the kernel's RAM a
// region table row may lie. Physical, as the payload's bounds are.

extern unsigned char _childimg_start[];
extern unsigned char _childimg_end[];

u64 sos_childimg_start(void) { return (u64)_childimg_start & SOS_LINMAP_PHYS_MASK; }
u64 sos_childimg_end(void)   { return (u64)_childimg_end   & SOS_LINMAP_PHYS_MASK; }

// ---- the boot region table ------------------------------------------------
//
// C because: a linker symbol's address, the same reason and shape as the
// payload bounds. The build-emitted region table lands in the `.regions` part
// of `.images` virt.ld bounds; an image built with no children gets an empty
// part and start == end, which the kernel reads as zero regions.
//
// The table's rows carry blob bases the linker resolved when it placed the
// generated stub, so no per-child symbol has to be nameable here.

extern unsigned char _region_table_start[];
extern unsigned char _region_table_end[];

// Masked to physical for the reason the payload bounds are. The table's rows
// carry link addresses too (the linker resolves each blob row's base from the
// child section's own symbol); those are normalized in
// `kernel/core/process.saw`, at the one place a row is read, through the
// arch-free `hal.virt_to_phys`, which is idempotent on rows whose bases were
// literals.
u64 sos_region_table_start(void) { return (u64)_region_table_start & SOS_LINMAP_PHYS_MASK; }
u64 sos_region_table_end(void)   { return (u64)_region_table_end   & SOS_LINMAP_PHYS_MASK; }

// The whole `.images` section, `[_images_start, _images_end)`: the payload, the
// region table and the child images, page-aligned at both ends. The linear map
// holds exactly these pages read-only and never executable. Physical, as the
// parts' bounds are.

extern unsigned char _images_start[];
extern unsigned char _images_end[];

u64 sos_images_start(void) { return (u64)_images_start & SOS_LINMAP_PHYS_MASK; }
u64 sos_images_end(void)   { return (u64)_images_end   & SOS_LINMAP_PHYS_MASK; }

// The kernel's slab region, `[_sos_slabs_start, _sos_slabs_end)`: the
// `.bss.sos_slab*` input sections, where the build links an image's slab
// areas, and no other static. Masked to physical as the table's bounds are;
// the kernel compares an area's base after `hal.virt_to_phys`.

extern unsigned char _sos_slabs_start[];
extern unsigned char _sos_slabs_end[];

u64 sos_kernel_slabs_start(void) { return (u64)_sos_slabs_start & SOS_LINMAP_PHYS_MASK; }
u64 sos_kernel_slabs_end(void)   { return (u64)_sos_slabs_end   & SOS_LINMAP_PHYS_MASK; }

// The kernel stack, `[_stack_bottom, _stack_top)`, as the high addresses the
// stack pointer holds (not masked to physical: the kernel reads and writes the
// stack through them). `sos_stack_pointer` is a leaf that reads `sp` as it
// stands inside it, so a caller learns an address below its own frame.

extern unsigned char _stack_bottom[];
extern unsigned char _stack_top[];

u64 sos_kernel_stack_bottom(void) { return (u64)_stack_bottom; }
u64 sos_kernel_stack_top(void)    { return (u64)_stack_top; }

// Call the code at `addr` and return when it does. The kernel never runs
// anything it did not link; this leaf is how a harness kernel branches to an
// address the linear map is supposed to refuse.
void sos_call_address(u64 addr) { ((void (*)(void))addr)(); }

u64 sos_stack_pointer(void) {
    u64 sp;
    __asm__ volatile("mov %0, sp" : "=r"(sp));
    return sp;
}

// The entry stacks, `[_entry_stacks_bottom, _entry_stacks_top)`, one per core
// from core 0's up, as the high addresses the stack pointer holds, and this
// core's number, which `boot.S` finds its entry stack by: `MPIDR_EL1`'s first
// affinity field. `virt` numbers its cores from 0 in that field, so it is also
// the target a PSCI `CPU_ON` names a core by.

extern unsigned char _entry_stacks_bottom[];
extern unsigned char _entry_stacks_top[];

u64 sos_entry_stacks_bottom(void) { return (u64)_entry_stacks_bottom; }
u64 sos_entry_stacks_top(void)    { return (u64)_entry_stacks_top; }

u64 sos_core_number(void) {
    u64 mpidr;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    return mpidr & 0xFF;
}

// ---- starting another core --------------------------------------------------
//
// C because: `hvc` is an instruction with its arguments pinned in x0-x3
// (reason 1), and the entry label's address is a linker symbol's (reason 2).
//
// On `-M virt` without `virtualization=on` or `secure=on` the machine has no
// EL2 and no EL3, the kernel runs at EL1, and QEMU implements PSCI itself over
// the `hvc` conduit (the device tree's `/psci` node says `method = "hvc"` and
// `cpu_on = <0xc4000003>`). Every core but 0 starts powered off; `CPU_ON`
// releases one at the physical address it is given, at EL1 with the MMU off
// and its first argument register holding the context word.

#define PSCI_CPU_ON_64 0xC4000003UL

extern unsigned char _secondary_start[];

// Where a released core begins: `boot.S`'s `_secondary_start`, as a physical
// address, because it runs with translation off.
u64 sos_secondary_entry(void) { return (u64)_secondary_start & SOS_LINMAP_PHYS_MASK; }

// PSCI `CPU_ON` for the core whose `MPIDR_EL1` affinity is `target`, entering
// at the physical address `entry` with `context` in x0. Answers PSCI's status:
// 0 for success, a negative number for a refusal.
long sos_psci_cpu_on(u64 target, u64 entry, u64 context) {
    register u64 x0 __asm__("x0") = PSCI_CPU_ON_64;
    register u64 x1 __asm__("x1") = target;
    register u64 x2 __asm__("x2") = entry;
    register u64 x3 __asm__("x3") = context;
    __asm__ volatile("hvc #0" : "+r"(x0) : "r"(x1), "r"(x2), "r"(x3) : "memory");
    return (long)x0;
}

// ---- the real translation tables -------------------------------------------
//
// `boot.S` brings the machine up on a two-descriptor boot table, jumps into the
// high half, and calls this. The tables below are therefore built with
// translation already on, and every descriptor address goes out through
// `lib.saw`'s `phys_to_virt` on the way to memory. `boot.S` then installs what
// this hands back.
//
// C because: this is a sequencing shim between two Saw builders and one
// assembly caller. It is here rather than in `lib.saw` because the MAIR
// cross-check below reads a C `const` that `boot.S` also reads.

// A boot-time bug stop distinct from anything `lib.saw`, the kernel or root
// chooses: `sos_boot_mair` has drifted from `sos_mair_value()` in `lib.saw`, so
// the attributes the MMU came up under are not the ones the descriptors mean.
// `lib.saw`'s neighbouring codes are 66 and 67.
#define SOS_ABORT_MAIR_DRIFT 68

// Build the kernel's linear map and hand back its level-1 physical base, for
// `boot.S` to install in TTBR1_EL1 from the identity map.
u64 sos_mmu_tables(void) {
    if (sos_boot_mair != sos_mair_value()) {
        sos_platform_exit(SOS_ABORT_MAIR_DRIFT);
    }
    return sos_linmap_build();
}

// ---- publishing a staged grant set ----------------------------------------
//
// C because: `dsb`/`isb` are barriers and `tlbi` is TLB maintenance. The
// descriptor writes are `lib.saw`'s; what is needed after them is ordering and
// a flush. The table walks are cacheable and inner-shareable, so no cache
// maintenance is required on this machine.
//
// Every invalidation after boot is the inner-shareable form (`vmalle1is`,
// `aside1is`), bracketed by `dsb ishst` before and `dsb ish; isb` after, so it
// reaches every core's TLB: the tables are shared, and a mapping changed on one
// core must stop translating on the others. `boot.S`'s own invalidations are a
// core's first, on a TLB nothing else has filled, and stay local.

void sos_prot_commit(void) {
    __asm__ volatile("dsb ishst; tlbi vmalle1is; dsb ish; isb" ::: "memory");
}

// ---- switching a persistent domain ----------------------------------------
//
// C because: reason 1 (`msr` names a system register and `tlbi` is a
// maintenance instruction, both at assembly time). The table pool, the ASID
// choice and every descriptor are `lib.saw`'s.
//
// `sos_ttbr0_write` is the whole of a process switch on this profile: the
// table base and the ASID arrive as one word, already assembled. The `dsb
// ishst` orders any descriptor stores the caller just made ahead of the switch;
// the `isb` makes the new base visible to the instructions after it.

void sos_ttbr0_write(u64 value) {
    __asm__ volatile("dsb ishst; msr ttbr0_el1, %0; isb" :: "r"(value) : "memory");
}

// Drop every cached translation carrying this ASID. `aside1is` is the
// inner-shareable by-ASID form; the argument goes in bits 63:48, matching the
// TTBR0 layout the caller already built.
//
// The trailing `dsb ish; isb` completes the invalidation before the next
// access; a revocation that had not completed would not revoke.

void sos_tlbi_asid(u64 asid) {
    __asm__ volatile("dsb ishst; tlbi aside1is, %0; dsb ish; isb"
                     :: "r"(asid << 48) : "memory");
}

// ---- the core's virtual timer ---------------------------------------------
//
// C because: `mrs`/`msr` name a system register at assembly time (reason 1).
// This timer is system registers, so there is no way to reach it from Saw. One
// instruction each; the period arithmetic, the tick policy and the interrupt
// controller are `lib.saw`'s.
//
// The virtual timer and its counter, not the physical ones: a hardware
// accelerator runs them on the host's own timer, where an access to either
// physical register traps to the emulator (a counter read costs hundreds of
// times what it does natively, and the kernel reads it on every
// clock call). The machine has no hypervisor, so the virtual counter is the
// physical one less an offset of zero, and nothing differs for the kernel
// under the emulated core.
//
// `sos_timer_count` and `sos_timer_set_compare` are the absolute pair: the
// counter is free-running and 64 bits wide, and the compare register is a
// 64-bit deadline on the same scale, so writing a deadline in the future lowers
// the line for a fire already taken. Don't use the down-counter
// (`cntv_tval_el0`): it is 32 bits signed, so it cannot express a deadline
// more than ~34 seconds out at this machine's counter rate.

u64 sos_timer_freq(void) { u64 v; __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v)); return v; }
u64 sos_timer_ctl_read(void) { u64 v; __asm__ volatile("mrs %0, cntv_ctl_el0" : "=r"(v)); return v; }
void sos_timer_ctl_write(u64 v) { __asm__ volatile("msr cntv_ctl_el0, %0" :: "r"(v)); }
u64 sos_timer_count(void) { u64 v; __asm__ volatile("mrs %0, cntvct_el0" : "=r"(v)); return v; }
void sos_timer_set_compare(u64 v) { __asm__ volatile("msr cntv_cval_el0, %0" :: "r"(v)); }

// ---- the per-core registers that close EL0's side doors -------------------
//
// C because: `mrs`/`msr` name a system register at assembly time (reason 1).
// `lib.saw`'s `core_harden` gives the values and each core calls it once, from
// `boot.S`, before it can enter user mode.
//
// `CNTKCTL_EL1` holds the EL0 enables of the physical and virtual counters and
// timers and of the event stream; `PMUSERENR_EL0` those of the performance
// monitors; `MDSCR_EL1` the debug enables, and its `TDCC` bit, which when set
// traps EL0's access to the debug communications channel. Each is
// architecturally unknown at reset, and each, open, lets a process read the
// machine's time, or reach a channel, with no right to it.
//
// The performance monitors and PAN are optional, and on a core without one
// its register is undefined: an access is an exception, at boot a kernel
// fault. So each is written only where the core's ID registers say it is
// there. `ID_AA64DFR0_EL1.PMUVer` (bits 11:8) is 0 with no PMU and 0xF with
// an implementation-defined one, whose EL0 access this register does not
// govern; with no PMU, EL0 has no PMU access to close.
// `ID_AA64MMFR1_EL1.PAN` (bits 23:20) is 0 on a core without PAN (an ARMv8.0
// core such as a Cortex-A53), whose `SCTLR_EL1` bit 23 is RES1 and is left so.
//
// `pan` nonzero makes the kernel's own accesses stop at user mappings where
// the core has PAN. `SCTLR_EL1.SPAN` (bit 23) clear makes every exception
// entry set PSTATE.PAN, and the write to PAN itself (`S3_0_C4_C2_3`, bit 22)
// sets it for the code that runs before the first entry from EL0. The
// register form is spelled by encoding, so this file needs no `+pan` target
// feature.

#define PMUVER(dfr0) (((dfr0) >> 8) & 0xF)
#define PMUVER_NONE 0x0
#define PMUVER_IMPDEF 0xF
#define MMFR1_PAN(mmfr1) (((mmfr1) >> 20) & 0xF)

void sos_el1_harden(u64 cntkctl, u64 pmuserenr, u64 mdscr, u64 pan) {
    u64 dfr0, mmfr1;
    __asm__ volatile("mrs %0, id_aa64dfr0_el1" : "=r"(dfr0));
    __asm__ volatile("mrs %0, id_aa64mmfr1_el1" : "=r"(mmfr1));
    __asm__ volatile("msr cntkctl_el1, %0" :: "r"(cntkctl) : "memory");
    if (PMUVER(dfr0) != PMUVER_NONE && PMUVER(dfr0) != PMUVER_IMPDEF) {
        __asm__ volatile("msr pmuserenr_el0, %0" :: "r"(pmuserenr) : "memory");
    }
    __asm__ volatile("msr mdscr_el1, %0\n\tisb" :: "r"(mdscr) : "memory");
    if (pan && MMFR1_PAN(mmfr1) != 0) {
        u64 sctlr;
        __asm__ volatile("mrs %0, sctlr_el1" : "=r"(sctlr));
        sctlr &= ~(1UL << 23);
        __asm__ volatile("msr sctlr_el1, %0\n\tisb" :: "r"(sctlr) : "memory");
        __asm__ volatile("msr S3_0_C4_C2_3, %0\n\tisb" :: "r"(1UL << 22) : "memory");
    }
}

// ---- the core's interface to the interrupt controller ---------------------
//
// C because: `mrs`/`msr` name a system register at assembly time (reason 1);
// each is spelled by encoding (`S3_op1_Cn_Cm_op2`), so this file needs no
// target feature for the GIC. The controller's memory-mapped halves, which
// line is enabled and where it is routed, are `lib.saw`'s.
//
// `ICC_SRE_EL1` (S3_0_C12_C12_5) selects the system-register interface, which
// the kernel does for itself, there being no exception level above it here;
// `ICC_PMR_EL1` (S3_0_C4_C6_0) is the priority floor and
// `ICC_IGRPEN1_EL1` (S3_0_C12_C12_7) opens Group 1 delivery to this core.

void sos_gic_enable(u64 floor) {
    u64 sre;
    __asm__ volatile("mrs %0, S3_0_C12_C12_5" : "=r"(sre));
    __asm__ volatile("msr S3_0_C12_C12_5, %0\n\tisb" :: "r"(sre | 1) : "memory");
    __asm__ volatile("msr S3_0_C4_C6_0, %0\n\tisb" :: "r"(floor) : "memory");
    __asm__ volatile("msr S3_0_C12_C12_7, %0\n\tisb" :: "r"(1UL) : "memory");
}

// `ICC_IAR1_EL1` (S3_0_C12_C12_0): reading it picks the highest-priority
// pending Group 1 line, marks it active and answers its number. The barrier
// after it is the architecture's: the read is a device access that what acts
// on its answer must follow.
u64 sos_gic_acknowledge(void) {
    u64 v;
    __asm__ volatile("mrs %0, S3_0_C12_C12_0\n\tdsb sy" : "=r"(v) :: "memory");
    return v & 0xFFFFFF;
}

// `ICC_EOIR1_EL1` (S3_0_C12_C12_1): priority drop and deactivation in one.
void sos_gic_end(u64 line) {
    __asm__ volatile("msr S3_0_C12_C12_1, %0\n\tisb" :: "r"(line) : "memory");
}

// `ICC_SGI1R_EL1` (S3_0_C12_C11_5): raise a software-generated line. The `dsb
// ishst` orders the stores that made the reason (a word another core reads
// when it takes the line) ahead of the trigger.
void sos_gic_send(u64 value) {
    __asm__ volatile("dsb ishst\n\tmsr S3_0_C12_C11_5, %0\n\tisb"
                     :: "r"(value) : "memory");
}

// This core's affinity as `GICR_TYPER` holds it: affinity levels 2 to 0 of
// `MPIDR_EL1` in bits 23:0 and level 3, which `MPIDR_EL1` holds apart, in
// bits 31:24.
u64 sos_core_affinity(void) {
    u64 mpidr;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    return (mpidr & 0xFFFFFF) | ((mpidr >> 8) & 0xFF000000);
}

// ---- parking the core while the kernel idles ------------------------------
//
// C because: `wfi` is an instruction (reason 1).
//
// It wakes on a pending physical interrupt regardless of the exception level's
// mask, which is what the idle path needs: the kernel masks interrupts at EL1
// throughout, so the interrupt is never taken here. The core resumes at the
// next instruction and `irq_poll` in lib.saw asks the controller what arrived.
// A spurious wake costs one poll.

void sos_wait_for_irq(void) { __asm__ volatile("wfi"); }

// ---- the user thread register ---------------------------------------------
//
// C because: `mrs`/`msr` name a system register at assembly time (reason 1).
//
// `TPIDR_EL0` is EL0's to use and the kernel never reads it for itself: a
// switch moves it between the processor and the threads' save areas
// (`fp_switch_out` and `fp_switch_in` in lib.saw), so each thread has its own.

u64 sos_thread_register_read(void) {
    u64 v;
    __asm__ volatile("mrs %0, tpidr_el0" : "=r"(v));
    return v;
}

void sos_thread_register_write(u64 v) {
    __asm__ volatile("msr tpidr_el0, %0" :: "r"(v));
}

// ---- the entropy source ---------------------------------------------------
//
// C because: `mrs` names a system register at assembly time (reason 1). Both
// registers are spelled by encoding (`S3_op1_Cn_Cm_op2`), so this file needs no
// `+rng` target feature, and a CPU without `FEAT_RNG` assembles the same code.
//
// `ID_AA64ISAR0_EL1`'s bits 63:60 say whether `RNDRRS` exists; reading it
// is always defined, and reading `RNDRRS` on a CPU without the feature is not
// (it is an undefined instruction), so lib.saw reads this first.

u64 sos_id_aa64isar0(void) {
    u64 v;
    __asm__ volatile("mrs %0, S3_0_C0_C6_0" : "=r"(v));
    return v;
}

// `RNDRRS` reseeds the generator before it answers. It reports failure through
// NZCV.Z, with the value 0, and both come from the one asm statement so nothing
// can move between the read and the flag. Answers 1 and stores the value at
// `out` on success, 0 and stores nothing on failure.
u64 sos_rndrrs(u64 *out) {
    u64 v, flags;
    __asm__ volatile("mrs %0, S3_3_C2_C4_1\n\tmrs %1, nzcv"
                     : "=r"(v), "=r"(flags) :: "cc");
    if (flags & (1ull << 30)) {
        return 0;
    }
    *out = v;
    return 1;
}
