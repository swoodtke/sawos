# arm64 kernel HAL — the seam

What the SOS kernel needs from its architecture, and nothing more. This
directory implements the same list `hal/riscv32/kernel/ABI.md` states, for
Profile B (spec §5b): kernel at EL1, processes at EL0, QEMU `virt` with
`-cpu neoverse-v1`, which has `FEAT_RNG`, the kernel's seed source, or under
a hardware accelerator (`-accel hvf -cpu host`), whose core has none and whose
seed is the device tree's. The same images run on both. The
kernel above it does not change, and
`tools/sos_runner.py` checks that by scanning `kernel/core/` for architecture
names and failing the run if it finds one.

The seam has two halves. The Saw half (`lib.saw`) is the module the kernel
imports as `hal`. The native half (`boot.S`, `sink.c`) is what Saw cannot
express: a vector table, an `eret`, a system-register write, a PSCI call, and
a linker symbol.

Almost everything is Saw: the PL011 write loop, the page-table construction,
the grant editing, and the kernel-fault report with its hex formatting. The
`sink.c` functions each state their reason in the table below: an instruction
with no Saw spelling, a linker symbol's address, or (`sos_mmu_tables`) a
sequencing shim between Saw and assembly.

This profile's timer is system registers, so reading its frequency and counter,
reading and writing its control, and setting its compare value are
instructions, one line each. Everything above them is Saw: the nanosecond
deadline arithmetic, the tick policy, and the interrupt controller's
distributor and redistributors, which are memory-mapped (its core interface is
system registers too, `sos_gic_*`).

A thread context is a frame the kernel owns, built by `frame_init` in Saw with
its `SPSR` among the words. The privilege transition is a single branch into
the trap entry's own restore path.

## The Saw surface (`lib.saw`)

Identical in name and meaning to the riscv32 HAL's. That table is not repeated
here, and neither is the interrupt half beside it (the timer, the controller,
and the one funnel above them). What follows is only what this profile does
differently, and why.

Four names in that table are answered differently here, which is why the
kernel reads a HAL number rather than a shared constant:

| Name | What it means here |
|---|---|
| `GRANT_ROW_BUDGET: UInt` | **A policy cap, not a hardware one.** There are no numbered regions to run out of — a grant is a walk of page descriptors — so what bounds a domain is the kernel's fixed-size grant record, whose length (`MAX_GRANT_ROWS`, here equal to it) this HAL states beside it. On Profile A the same name is the physical wall. The target's `Mapping` quota is clamped to its free rows, so a `map()` meeting either answers `QuotaExceeded` and the budget test behind it is a kernel stop; the difference is what a change that raises it would have to touch. |
| `map_target_ok(base, top) -> Bool` | **The 64 MiB grant window (`GRANT_PAGES`), asked rather than died in.** `prot_region` already enforces this bound by stopping the machine (`grant_outside_window`) — correct for root's image, placed at boot from HAL constants, where a memory map that outgrew the window is a kernel bug, and wrong for a range a process chose. The kernel asks the predicate first and answers with a status: `NoResource` for a map, whose address the kernel chose, and `BadImage` for a create whose destination, linked at `USER_IMAGE_BASE`, would reach past the window. The HAL's kernel-bug stop stays for the boot path. Page alignment of `base` is not required: the walk rounds down to the page it starts in, exactly as it does for a segment. |
| `map_source_ok(base, top) -> Bool` | **The other half of the question above.** `map_target_ok` asks about the range that indexes the level-3 table (the input, which must fit the grant window); this asks about the frames a descriptor's output address names (which must be RAM the linear map covers, `RAM_LEN`). On both riscv32 boards the two have the same body — where a user address is its physical address there is only one question — and that identity is the tier split visible in a single file. |
| `device_window_ok(base, len) -> Bool` | Whole pages, both ends, inside one of the two device windows (2 MiB blocks: the console's and the virtio-mmio transports') this board publishes a level-3 table for; a window that runs from one block into the next is refused. Profile A's rule differs in form (a naturally-aligned power of two, because a window there is one protection entry) and is identical in purpose, which is what makes the predicate per-HAL rather than a shared check with two branches. |

A second group is where this profile's answers are not the identity:
placement, expressed as one constant and two functions rather than as a tier
flag the kernel branches on. Only this profile has the constant.

| Name | What it means here |
|---|---|
| `USER_IMAGE_BASE: UInt` | `0x4020_0000`. **The one virtual base every user image on this board is linked at**, mirrored by `hal/arm64/user/user.ld`, the single user linker script. Root, a child and a grandchild all see their own image here, because each runs under its own table set and the whole low half belongs to whichever process is current. Root's physical base, `ROOT_LOAD_BASE`, is above the kernel's region and is not this number; root's `entry=` console row shows this one. Nothing at build time can compare it with the linker script (a Saw static's value is not a linker symbol); the loader's `check_segment` catches a disagreement with a named diagnostic. |
| `image_link_base(dest_base) -> UInt` | `USER_IMAGE_BASE`, whatever the frames are. `dest_base` is ignored here and is the answer on the MPU tier — the seam takes it so that an identity body has an argument to return and the kernel needs no tier conditional. |
| `map_place(cursor, pa, device) -> UInt` | `cursor` for RAM: the address is the kernel's answer, and `map` takes no VA hint on any tier. `pa` for a device row, which is a statement about this board rather than a limitation of the seam — MMIO lives in a level-3 window of its own indexed by the hardware address, and the addresses in it are the ones the board's region table publishes. A translating tier could place MMIO; this one does not. |

The `cursor` it is handed is `kcore.process.free_user_va`'s answer: first fit at
or above the target's own region top, over the rows that target already has.
That policy is the kernel's and is stated there, not here — this seam only says
whether the board uses it.

One more pair is shared by all HALs and does something only on this profile:

| Name | What it means here |
|---|---|
| `phys_to_virt(pa) -> UInt` | `pa \| LINMAP_OFFSET`. **A physical address as the kernel must spell it to dereference it.** The kernel runs in the high half under TTBR1 over a linear map of RAM and MMIO, so a stored physical address — a sosimg record, a region-table row, a grant's bounds, an MMIO base, a translation table — is not an address the kernel can load through. Both riscv32 HALs answer the identity and fold the call away entirely. |
| `virt_to_phys(va) -> UInt` | `va & LINMAP_PHYS_MASK`, the inverse, for the three places a kernel address has to become hardware's or data's: the table pool's base (a TTBR and every table descriptor hold physical), the payload and region-table linker bounds, and a region row the linker resolved. Idempotent on an already-physical address, which is what lets one call normalize the region table's mixed-provenance rows. |

The discipline above them is the kernel's, not this file's, and it keeps
`kernel/core` arch-free: addresses-as-data stay physical everywhere, and only
the moment of kernel dereference converts. `LINMAP_OFFSET` is
`0xFFFF_FF80_0000_0000` (`2^64 - 2^39`, matching `TCR_EL1.T1SZ` = `T0SZ` = 25),
and `static_assert`s hold this board's RAM and MMIO under it so the pair
stays a pure OR/AND.

The poll-and-place, the panic path's write loop and the exit-status promotion
are `sosrt`'s, once, for both profiles. What stays here is the device, and the
PL011's polarity is the reason this is a trait rather than a shared function:
readiness is FR bit 5 clear (transmit FIFO not full), the opposite sense to the
16550's LSR bit 5 set, and `put` stores a `UInt32` to DR rather than a byte to
THR.

## Cores

`CORES` is 2, the emulator's `-smp 2`, and `ENTRY_STACKS` in `virt.ld` agrees.
The Saw surface is the riscv32 HAL's, and these are the differences:

- `start_core(core)` is PSCI `CPU_ON` (see `_secondary_start` below). It also
  enables core 0's reschedule interrupt. `core_init()` runs on the released
  core: its redistributor and CPU interface, and its own reschedule interrupt,
  whose enable and priority are banked per core.
- The reschedule interrupt is software-generated interrupt 1 (`SGI_IPI`),
  raised through `ICC_SGI1R_EL1` by `ipi_send(core)`, and `irq_claim` answers it
  as `IRQ_IPI` on every core; the acknowledge value is the line alone, so the
  completion gives back `SGI_IPI`. Device lines stay core 0's (their
  `GICD_IROUTER` names it); the timer's line is a per-core private one.
- The timer is each core's own system registers, so `timer_set_deadline_ns`,
  which carries the schedule on core 0's comparator, cannot reach it from core
  1. Core 1 records the deadline and raises core 0's reschedule interrupt, and
  core 0 programs its comparator when it claims it. A deadline core 0 programs
  itself first drops an unapplied request, which is older than it.
  `tick_set_deadline_ns`
  programs the calling core's own.
- Every TLB invalidation after boot is the inner-shareable form: `tlbi
  aside1is` for an edit to a process's tables and for its teardown (the one
  place its address-space number, the process body's index, is released for
  reuse), `tlbi vmalle1is` for `prot_commit`, each between `dsb ishst` and
  `dsb ish; isb`. `prot_switch` is a `TTBR0_EL1` write and flushes nothing.
- The per-core words are `CURRENT_SET` (the set each core's `TTBR0_EL1`
  holds), `EL0_FP_ON` (each core's `CPACR_EL1`) and the reschedule
  interrupt's acknowledge value.

## The native half

| Symbol | Where | Contract | Why not Saw |
|---|---|---|---|
| `_start` (entered as `_start_phys`) | boot.S | Reset entry, and the whole relocation window. At its physical address, MMU off: a masked stack, `CPACR_EL1.FPEN` (0b01: EL1 only), `.bss` zerofill, and a two-descriptor boot table installed in TTBR0 and TTBR1 at once — one page serving as both the identity map and a coarse linear map, because a kernel address and its physical twin share a level-1 index. Then MMU on, branch high, set the real stack and `VBAR_EL1`, call `sos_core_harden` (below), build the real tables (`sos_mmu_tables`, `sos_page_tables_build`), install TTBR1 from the identity map, install TTBR0 = set 0, `kmain`. Never returns. `ENTRY` names `_start_phys` (`_start - LINMAP_OFFSET`) because QEMU sets the reset PC from `e_entry` with the MMU off. | Instructions: `msr`, and — the reason the window exists at all — a high-linked kernel cannot call compiled code until the MMU is on and TTBR1 is walked. |
| `sos_core_harden` / `sos_el1_harden` | lib.saw / sink.c | Run by every core on a stack (`_start` after `VBAR_EL1`, a released core before `sos_core_enter`) before it can enter user mode: `CNTKCTL_EL1` = 0 (EL0 reads neither counter nor timer, nor `CNTFRQ_EL0`), `PMUSERENR_EL0` = 0, `MDSCR_EL1` = `TDCC` (EL0 reaches no debug communications channel), `SCTLR_EL1.SPAN` clear (every exception entry sets PSTATE.PAN) and PSTATE.PAN set for the code before the first entry. An EL0 read of a counter is a trapped `mrs` (class 0x18), which `cause_tag` names `illegal-instruction`. With PAN set the kernel faults on a user mapping reached by its user address; it reaches user memory through its linear map only. PAN is written by its system-register encoding, so no assembler feature is needed. PAN and `PMUSERENR_EL0` are written only where the core implements them (`ID_AA64MMFR1_EL1.PAN`, `ID_AA64DFR0_EL1.PMUVer`): on a core without PAN (an ARMv8.0 core such as the Cortex-A53) the kernel runs without it, and on one without a PMU, EL0 has no PMU access to close. | `msr` names a system register at assembly time; the values are Saw's. |
| `_vectors` | boot.S | The 16-entry EL1 vector table. Two entries are a user trap: "lower EL, AArch64, synchronous" and "lower EL, AArch64, IRQ". Every other entry is a kernel bug (an interrupt among them, see "Interrupts are masked in the kernel" below) and lands on `kernel_fault_entry`. | A vector table is placement + branches at fixed 0x80 strides. |
| `user_trap_entry` | boot.S | Saves the running thread's 34-doubleword frame, takes the kernel lock on the core's entry stack (`sos_kernel_enter`), switches `SP_EL1` to the kernel stack from its top, calls `ktrap(frame, ESR, FAR)`, and on the entry stack again resumes the frame `ktrap` returns through `sos_kernel_leave`, which gives the lock back — the frame need not be the one it was called with, and that is the context switch. For the idle sentinel it sleeps in `sos_kernel_idle` and asks `kidle`; for the retry sentinel it waits in `sos_kernel_retry` and calls `ktrap_retry(frame)`; each answer is handled the same way. | Register saves, the stack switches and `eret`. |
| `user_irq_entry` | boot.S | The same frame, then `ktrap(frame, IRQ_CAUSE, 0)`, then the same handling of the answer — the save is a macro and the rest is shared code, so the two entries cannot drift. | Register saves and `eret`. |
| `kernel_fault_entry` | boot.S | Reads `ESR`/`ELR`/`FAR` and calls the Saw `sos_kernel_fault` with them. | `mrs` names a register at assembly time. The report is Saw. |
| `sos_fp_save(area)` / `sos_fp_load(area)` | boot.S | Store V0-V31, `FPCR` and `FPSR` to a thread's FP area, and load them back (the area layout is in "Thread contexts"). The only kernel code that executes FP/SIMD instructions: the runner's disassembly check allows them in these two symbols and nowhere else. They clobber V0-V31 and x1/x2. | `stp q`, `mrs`/`msr fpcr`. |
| `sos_fp_enable(on)` | boot.S | Set `CPACR_EL1.FPEN` to 0b11 (`on` nonzero: EL0 may use FP/SIMD) or 0b01 (EL0 traps), with an `isb`. | `msr` names a system register at assembly time. |
| `sos_resume_frame(frame)` | boot.S | Enter EL0 in a saved context, behind `resume_frame`. One branch into the handling of `ktrap`'s answer above, because the frame already holds the `SPSR` that selects EL0t; `frame` may be 0, the idle sentinel. | The `eret` the restore path owns. |
| `sos_platform_exit(code)` | sink.c | Write `SOS exit status <code>` on its own console line, then stop the machine through PSCI `SYSTEM_OFF`. The emulator's own exit status is 0, so the harness reads the status from that line (`_console_exit`). | `hvc` with the function number pinned in x0. |
| `sos_gic_enable(floor)` / `sos_gic_acknowledge()` / `sos_gic_end(line)` / `sos_gic_send(value)` / `sos_core_affinity()` | sink.c | The core's interface to the controller: select the system-register interface, set the priority floor and open Group 1; acknowledge the winning line (`ICC_IAR1_EL1`); end it (`ICC_EOIR1_EL1`); raise a software-generated line (`ICC_SGI1R_EL1`); and the core's affinity in `GICR_TYPER`'s encoding, which `core_init` holds the core's redistributor to. | `mrs`/`msr` name a system register at assembly time, spelled by encoding so no target feature is needed. |
| `sos_mmu_tables()` | sink.c | Build the kernel linear map and hand back its level-1 physical base, for `boot.S` to install in TTBR1. Checks `sos_boot_mair` against `lib.saw`s `sos_mair_value()` first and stops the machine (68) on drift. Called from the high half, so the tables below it are built with translation already on. `boot.S` enables the MMU, not this function. | A sequencing shim between two Saw builders and one assembly caller. |
| `sos_prot_commit()` | sink.c | Publish the staged grant set. It serves only the legacy harness kernels in `tests/` that program the protection surface directly; the kernel's own switch is `sos_ttbr0_write`. | `dsb`/`isb` barriers and a `tlbi`. The descriptors are Saw. |
| `sos_ttbr0_write(value)` | sink.c | **The process switch**: install a persistent per-process table set. `value` is the set's level-1 base with the ASID already in bits 63:48 — one word, assembled in Saw. | `msr` names a system register at assembly time; the `dsb ishst`/`isb` around it are barriers. |
| `sos_tlbi_asid(asid)` | sink.c | Drop every cached translation carrying this ASID — the maintenance behind a grant install, a revocation, and a domain clear. Shifts the argument into bits 63:48 itself. | `tlbi` is a maintenance instruction and the fences are barriers. |
| `sos_timer_freq()` / `sos_timer_ctl_read()` / `sos_timer_ctl_write(v)` / `sos_timer_count()` / `sos_timer_set_compare(v)` | sink.c | The core's virtual timer: its frequency, its control register (enabled / masked / fired), the free-running 64-bit counter, and the 64-bit absolute deadline it is compared against. | `mrs`/`msr` name a system register at assembly time. One instruction each; the nanosecond arithmetic, the tick policy and the deadline composition are Saw. |
| `sos_payload_start()` / `sos_payload_end()` | sink.c | Bounds of the appended payload, **masked to physical**: the symbol is a high link address, but these bounds are granted to EL0 and read as an image base, which are both physical readings. | A linker symbol's address, which Saw cannot name. |
| `sos_images_start()` / `sos_images_end()` | sink.c | Bounds of `.images`, the section holding the payload, the region table and the child images, **masked to physical**; page-aligned at both ends. The linear map's level 3 tables hold exactly these pages. | A linker symbol's address, which Saw cannot name. |
| `sos_region_table_start()` / `sos_region_table_end()` | sink.c | Bounds of the `.regions` section — the boot region table. The table's blob rows carry bases the linker resolved when it placed the generated stub, so no per-child symbol has to be nameable here. | Same reason. |
| `sos_kernel_slabs_start()` / `sos_kernel_slabs_end()` | sink.c | `_sos_slabs_start` and `_sos_slabs_end`, **masked to physical**: the kernel's slab region, where an image's slab areas must lie, compared with an area's base after `hal.virt_to_phys`. | Same reason. |
| `sos_kernel_stack_bottom()` / `sos_kernel_stack_top()` / `sos_stack_pointer()` | sink.c | `_stack_bottom` and `_stack_top`, the kernel stack's bounds (high addresses, **not** masked: the kernel reads and writes the stack through them), and `sp` as it stands inside the call. `kcore.stackdepth` paints the stack below the caller's frame at boot and reads the deepest use back (`hal.kernel_stack_bottom`, `kernel_stack_top`, `stack_pointer`). | A linker symbol's address, and a register Saw cannot name. |
| `sos_call_address(addr)` | sink.c | Calls the code at `addr` and returns when it does; a harness kernel's way to branch to an address the linear map should refuse (`hal.call_address`). | An indirect call through a raw address, which Saw cannot make. |
| `sos_entry_stacks_bottom()` / `sos_entry_stacks_top()` / `sos_core_number()` | sink.c | `_entry_stacks_bottom` and `_entry_stacks_top`, the entry stacks' bounds (high addresses, one `ENTRY_STACK_SIZE` stack per core from core 0's up), and `MPIDR_EL1`'s first affinity field, by which `boot.S` finds a core's own entry stack too (`hal.entry_stacks_bottom`, `entry_stacks_top`, `core_id`). | Linker symbols' addresses, and a register Saw cannot name. |
| `_secondary_start` | boot.S | The entry of every core but 0, which PSCI `CPU_ON` releases (`start_core`) at this label's physical address, at EL1 with the MMU off and the core's number in x0. It sets FP access, MAIR and TCR as core 0 did, brings the MMU up on the boot table, branches high, installs the vectors and the TTBR1 and TTBR0 bases core 0 stored in `_secondary_ttbrs`, and enters the kernel on its own entry stack (`sos_core_enter`, then `kcore_secondary` on the kernel stack). Its invalidations are local: the TLB holds nothing but what this sequence put there. | The relocation window again, and `msr`. |
| `sos_secondary_entry()` / `sos_psci_cpu_on(target, entry, context)` | sink.c | `_secondary_start` masked to physical, and PSCI `CPU_ON` (function 0xC4000003) over the `hvc` conduit, which is what the device tree's `/psci` node names on `-M virt` with no `virtualization` or `secure` (the kernel runs at EL1, there is no EL2 or EL3, and QEMU answers the call itself). Answers PSCI's status. `start_core` stops the machine on a refusal. | `hvc` is an instruction with its arguments pinned, and a label's address is a linker symbol's. |
| `sos_wait_for_irq()` | sink.c | Park the core until an interrupt is pending, behind `wait_for_irq`. | `wfi` is an instruction. |
| `sos_thread_register_read()` / `sos_thread_register_write(v)` | sink.c | The user thread register, `TPIDR_EL0`, which a switch saves into the outgoing thread's area and loads from the incoming thread's ("Thread contexts"). | `mrs`/`msr` name a system register at assembly time. |
| `virt.ld` | — | Links the image at `0x4000_0000 + LINMAP_OFFSET` and loads it at 0x4000_0000 (one VMA cursor, a per-section `AT(ADDR(.x) - LINMAP_OFFSET)`), puts the kernel's code and data and `.bss` in one segment and `.images` (the payload, the region table, the child images; page-aligned at both ends) after it in another, and exports `LINMAP_PHYS_MASK` as an absolute symbol for `boot.S`. Asserts `_bss_end` and `_images_end` below `ROOT_LOAD_BASE`, and `_bss_start` inside the one RAM block the linear map leaves executable. | Not a program. |

`sos_rt_write` (check-free by construction so the panic path cannot re-enter
it), `sos_rt_abort`, `sos_kernel_fault` with its `report_str`/`report_hex`,
`prot_reset` / `prot_region` and the whole page-table build are Saw in
`lib.saw`. `sos_mmu_tables` calls the Saw `sos_linmap_build` and compares
`sos_mair_value`; `boot.S` calls the Saw `sos_page_tables_build` directly.

## Required of the kernel

- `kmain()` — the Saw entry `_start` calls.
- `ktrap(frame, cause, tval) -> UInt` — the Saw handler `user_trap_entry`
  calls. `cause` is `ESR_EL1`, `tval` is `FAR_EL1`. It returns the frame to
  resume: the same one for an ordinary return, another thread's for a switch.
  The trap entry does not know which happened and must not care. It may
  answer a sentinel instead: 0 when the core has nothing to run, 1 when the
  syscall waits for another core.
- `kidle() -> UInt`, `ktrap_retry(frame) -> UInt` — the Saw handlers the
  trap entry calls on the kernel stack, under the kernel lock, for `ktrap`'s
  two sentinels: `kidle` after the idle sleep, `ktrap_retry` with the frame
  whose syscall waited for another core. Each answers as `ktrap` does.
- `sos_kernel_enter()`, `sos_kernel_leave(frame) -> frame`,
  `sos_kernel_idle()`, `sos_kernel_retry()` — `kcore`'s halves of the trap
  entry that run on the core's entry stack: the kernel lock's take after the
  save, its give before the restore, and the two waits made without it (spec
  §9b).
- `sos_console_stop()` — `kcore`'s end of a console claim for a stop (spec
  §9a): with a claim standing it calls `console_reclaim`, which masks the
  PL011's line (SPI 1, INTID 33) and puts nothing else back, since the
  board's driver leaves no register the polled write depends on
  (`user/ABI.md`, the console claim), and writes what the kernel held back;
  with none it does nothing. `exit_pass`, `exit_fail`, `sos_rt_abort`,
  `sos_kernel_fault` and `grant_outside_window` call it before they write or
  stop.

## Thread contexts

Identical in name and meaning to the riscv32 HAL's three rows — `FRAME_BYTES`,
`frame_init`, `resume_frame` — and that table is not repeated here. Two things
are this profile's:

- **`SP_EL1` is the "current thread" pointer.** Between traps it points at the
  top of the running thread's frame, so the entry's `sub sp, sp, #FRAME_SIZE`
  lands on that frame with nothing to look up, and the return's matching `add`
  leaves it pointing at whatever frame was resumed. That is the whole of the
  switch, and it is the same trick RISC-V plays with `mscratch`. The kernel's
  own stack is a separate reservation the entry switches to once the frame is
  written, because everything past that point is Saw and needs a stack the
  frame is not sitting on.
- **The `SPSR` is a word of the frame**, not a value the transition writes. A
  thread carries the processor state it resumes in, which is what lets one
  restore path serve the first entry and every switch after it.

There is no `enter_user` on either profile: a context built in assembly and
entered once has no storage a second thread could have.

## What is arm64-specific here, and why

- **A device window is an attribute, not a place.** On Profile A a page is
  uncached because of where it is; here it is device memory because its
  descriptor says so, so a window mapped Normal would be cached, speculatively
  read and merged — a register block under that is not slow, it is wrong.
  `prot_device` writes `Device-nGnRE` (the ordinary driver attribute:
  non-Gathering, non-Reordering, early write acknowledgement permitted) and
  both no-execute bits; the kernel's own MMIO keeps the stricter `nGnRnE`. The
  access-size half cannot be expressed in a descriptor and belongs to the
  driver: device memory permits no unaligned and no multi-register access, so a
  driver reads and writes each register at its own width and never copies a
  block. **The attribute is carried by an object kind**: only an `IoMemory`
  reaches `prot_device`, and `IoMemory` has no op that could install anything
  else, so "a device region cannot produce a cacheable mapping" is a property
  of the type, not a flag the loader honours. On this profile that is the
  difference between a correctness guarantee and a convention.
- **No region budget.** Profile A's budget is a hardware wall (numbered PMP
  regions); here a domain is a page-table walk and there is nothing to widen.
  What bounds a domain instead is the kernel's grant record (`GRANT_ROW_BUDGET`
  above) and the grant window, and neither is hardware. The two profiles'
  row budgets mean different things, and a change that raises one has a
  different argument to make than a change that raises the other.
- **Granting one page needs page-granular tables.** A block is not a grant
  unit, and handing EL0 a 1 GiB or 2 MiB block holding the console would hand
  over every peripheral beside it. So the device space a process sees is a
  level-2 table whose two live entries are level-3 tables, one over the
  console's 2 MiB block and one over the virtio-mmio transports' block, which
  is the minimum that makes a single register page grantable. The page-table
  pool is described under the translation layout below.
- **No mode witness.** RISC-V needs `mscratch` (0 in the kernel, the running
  thread's frame in user mode) to tell a syscall from a kernel bug. Here the
  hardware picks a different vector per source EL, so the question is answered
  by which of sixteen entries ran. `SP_EL1` still carries the running thread's
  frame (above), but for scheduling rather than for mode.
- **`svc` traps with `ELR_EL1` already past the instruction**, so
  `syscall_return` advances nothing. Doing what Profile A does here would skip
  the instruction after a syscall — which is why "how far to resume" is a HAL
  decision rather than a kernel one.
- **The kernel executes no FP/SIMD instruction, and a thread's FP/SIMD state
  is per thread and lazily enabled.** The freestanding profile implies
  `-neon,-fp-armv8` on aarch64, so the Saw half emits none; the kernel's C
  (`sink.c`, `rt/common_c/support.c`) is built with `-mgeneral-regs-only`; and
  the runner disassembles every arm64 kernel image and fails on an FP/SIMD
  instruction outside `sos_fp_save` and `sos_fp_load`. A trap therefore never
  disturbs V0-V31, `FPCR` or `FPSR`: a syscall, fault or interrupt that resumes
  the same thread needs no FP save, and `save_user_frame` holds x0-x30 and
  three system registers.
  - `CPACR_EL1.FPEN` is 0b01: EL1 may use FP/SIMD (the save and load routines
    do) and EL0 traps. A thread's first FP/SIMD instruction is a synchronous
    trap of class 7; `ktrap` offers every trap to `fp_trap` first. It marks the
    thread active, **loads the thread's own area into V0-V31, `FPCR` and
    `FPSR`**, enables EL0 access and resumes at the same instruction. Enabling
    always loads: the registers hold the last active thread's values, possibly
    another process's, and a bare enable would hand them to this thread. The
    area is zero until the thread's first switch-out, so a first use reads
    zeros.
  - Each thread's save area follows its trap frame in the same slot: V0-V31
    (offset 0, 16 bytes each), `FPCR` (512), `FPSR` (520), an active word (528)
    and the thread's `TPIDR_EL0` (536); `FP_AREA_BYTES` in `lib.saw` is the
    size and `FRAME_BYTES` covers frame and area together. It stays out of
    the 272-byte trap frame because a frame is saved on every trap and an area
    only at a switch, for threads that use it. `frame_init` zeroes both, so a
    new thread is inactive.
  - At a switch `kcore.sched.pick_next` calls `fp_switch_out` (save the
    outgoing thread if it is active) and `run_thread` calls `fp_switch_in`
    (load the incoming thread and leave EL0 access on if it is active, else
    turn EL0 access off). The save runs before the idle wait and before an
    exited thread's deferred free, so a freed slot is never written, and a
    thread that never uses FP/SIMD costs one compare per switch beside the
    thread register's word, which every switch saves and loads. Exit and
    invalidation need nothing: the area dies with the slot.
  - The thread register, `TPIDR_EL0`, is every thread's own, FP/SIMD or not:
    the kernel never uses it, `fp_switch_out` stores the outgoing thread's
    into its area at 536 and `fp_switch_in` loads the incoming thread's, as
    `resume_frame` does at the first entry to user mode. A new thread's is
    zero, and no thread reads a value another thread, or another process,
    wrote. The runtime keeps a thread's lock-owner identity there.
- **PSCI for shutdown, the status on the console.** PSCI `SYSTEM_OFF` over the
  HVC conduit stops `-M virt` under every accelerator, which semihosting's
  `hlt` does not (a hardware accelerator offers no such service), but it always
  exits the emulator with status 0, and this harness asserts on exit status —
  one case encodes its entire verdict in the number. So the kernel's last
  console line is `SOS exit status N`, preceded by a newline, and the harness
  takes the status from it and the line out of the transcript. A run with no
  such line is a failure, not the emulator's 0.
- **Translation tables instead of PMP.** The pool is the static
  `PAGE_TABLES` in `lib.saw`, one region rounded up to a page at run time (a
  Saw static has no alignment attribute), laid out as:
  - `PROT_DOMAIN_SLOTS` per-process table sets, one per process body, each
    `PT_SET_DESCRIPTORS` long: level 1, level 2 over RAM, the level-3
    tables (`GRANT_PAGES` pages, the 64 MiB grant window: 32 tables),
    a device level 2 and two device level 3s, one per device window. Within a
    set the tables sit at `LEVEL2_OFFSET`, `LEVEL3_OFFSET`,
    `DEVICE_LEVEL2_OFFSET` and `DEVICE_LEVEL3_OFFSET`, the device level 3s one
    table apart in the order of `DEVICE_WINDOW_BASES`. A set is what
    `TTBR0_EL1` selects, with the body index as the ASID.
  - the kernel's linear map, `LINMAP_DESCRIPTORS` long and built once: a
    level 1, a level 2 over the device gigabyte, a level 2 over RAM's
    gigabyte and `LINMAP_IMAGE_TABLES` level 3 tables, one for each block the
    images section touches. `TTBR1_EL1` points at it.
  - one table (512 descriptors) of alignment slack, which covers the
    round-up of the base to a page whatever the number of sets. Adding a table
    to a set, or to the linear map, means re-checking the slack.

  Per-process set (`TTBR0_EL1`, user addresses only):

  | Level | Covers | State |
  |---|---|---|
  | 1 `[0]` | 0x0000_0000, the device space | table -> device level 2 |
  | 1 `[1]` | 0x4000_0000, 1 GiB of RAM | table -> level 2 |
  | 1 rest | everything else in the low half | INVALID — which is what makes `UNMAPPED_PROBE` fault |
  | device 2 | the block holding the console and the block of the virtio-mmio transports (`DEVICE_WINDOW_BASES`) | a table -> device level 3 each; every other entry INVALID |
  | device 3 | 512 pages of a device block, one table per block | reset: INVALID (`DESC_ABSENT`). Granted: `Device-nGnRE`, EL0 RW, never executable |
  | 2 | the first 64 MiB of RAM | tables -> level 3: the grant window; every other entry INVALID |
  | 3 | 16384 pages | reset: INVALID (`DESC_ABSENT`). Granted: EL0 RO or RW, `PXN` always |

  Kernel linear map (`TTBR1_EL1`, global, EL1 only):

  | Level | Covers | State |
  |---|---|---|
  | 1 `[0]` | the device gigabyte | table -> level 2 of 2 MiB blocks, EL1 RW, nGnRnE, never executable |
  | 1 `[1]` | RAM's gigabyte | table -> level 2 of 2 MiB blocks over `RAM_LEN`, Normal inner-shareable, EL1 RW, `UXN`; `PXN` on every block except the one holding the kernel's own code and data (`KERNEL_IMAGE_BLOCK`); a block the images section touches is a level 3 table, whose pages of that section are EL1 read-only, `PXN` and `UXN` |

  EL0 default-deny is the same property PMP gives for free: a page EL0 was
  never granted is absent from its set, so an access is a translation fault,
  and the kernel is reachable from itself whichever set is live because the
  low half owes it nothing. The kernel image block staying EL1-RWX is the
  arm64 spelling of Profile A's unconstrained M-mode, not a claim about kernel
  W^X — neither profile has that. The window covers the kernel image as well
  as the root region because harness cases grant a payload that executes in
  place inside it.

  A grant installs exactly what the image asked for, and `PXN` on top: the
  kernel must not execute user memory even by accident, which is a guarantee
  Profile A cannot make.
- **Table walks are cacheable and inner-shareable**, so a descriptor written
  with the MMU on is visible to the walker without cache maintenance and
  `prot_commit` only has to order and flush the TLB. The same property lets the
  per-process edits (`prot_update` / `prot_clear`) get away with a `dsb ishst`
  and one `tlbi aside1is`: they write descriptors in another process's set with
  the MMU on, and nothing has to reach memory beyond ordering the stores ahead
  of the invalidation. The page-table pool is `.bss`, which `boot.S` zeroes with
  the MMU off, and the boot table (`_boot_l1`) is written with it off too; a
  real board would want a data-cache clean first; QEMU does not model caches,
  and a board port is where that stops being free.
- **The interrupt controller is v3, and it is pinned.** `tools/sos_runner.py`
  passes `gic-version=3` rather than taking the machine's default: this HAL
  programs a v3 distributor, one redistributor per core and the `ICC_*` system
  registers, and a newer emulator changing its default would swap the hardware
  under a kernel with no way to say so. v3 is the one controller a hardware
  accelerator offers. The machine runs with affinity routing and every line in
  Group 1. Each core's redistributor is the one its own affinity names
  (`GICR_TYPER` is read as one doubleword, the one access the accelerator's
  controller answers), and a mismatch stops the boot (70).
- **The timer is a controller line here** (a per-core one, `TIMER_IRQ`), which
  is the seam difference a reader trips over: Profile A's timer is a core-local
  comparator with an interrupt class of its own and never reaches its
  controller, so its `IRQ_TIMER` is a stand-in number and its `irq_complete`
  does nothing for the timer. Here every tick goes round the ordinary
  claim/complete cycle, which is also why this profile exercises that cycle
  without the selftest line and Profile A does not.
- **One compare register, three customers.** The scheduler tick, the Timer
  objects and the deadlines of parked threads share `cntv_cval_el0`, and the
  sharing is the kernel's arithmetic, not this HAL's: the seam is
  `timer_now_ns()` + `timer_set_deadline_ns(at)` — a counter read and an
  absolute deadline — and `kernel/core/` programs the earliest deadline it
  owes anybody. What this machine does with such a
  deadline: converts nanoseconds to counter units at `cntfrq_el0`, rounding up
  so a deadline never fires early; writes `cntv_cval_el0` before enabling, so a
  stale compare value cannot assert in the gap; then enables `cntv_ctl_el0` and
  unmasks the timer's line (`TIMER_IRQ`) at the distributor, both idempotently.
  The kernel's "never" deadline (`UInt64.max`) saturates to a counter value this
  machine never reaches. The compare register is used rather than
  `cntv_tval_el0` because `cntv_tval_el0` is 32 bits signed and cannot express a
  deadline as far out as a Timer object can ask for.
- **The virtual timer, not the physical one.** Under a hardware accelerator the
  virtual timer and counter run on the host's own, and every access to a
  physical timer register or to the physical counter traps to the emulator, at
  about a microsecond each against a few nanoseconds; the kernel reads the
  counter on every clock call and writes the compare and control registers on
  every deadline. The machine has no hypervisor, so the virtual counter is the
  physical one and the virtual timer's line is private interrupt 27.
- **Interrupts are masked in the kernel, and a stray one hits a vector.** The
  kernel runs with interrupts masked at its own exception level throughout —
  the hardware masks on every exception entry, and the boot path never unmasks
  — and the user-mode return is where they come back on: `SPSR_EL0T` leaves
  the I bit clear, and a returning trap restores the user's own saved state.
  Should an interrupt arrive at kernel level anyway, the four current-EL
  vectors send it to `kernel_fault_entry`: a diagnosed stop, never a silent
  reentry.
- **The interrupt entry passes a cause the syndrome register cannot hold.** An
  interrupt has its own vector and no syndrome, but the kernel's handler takes
  one cause word for every trap, so `user_irq_entry` passes `1 << 32` — this
  architecture's syndrome is 32 bits, so no fault or syscall can look like it.
  `boot.S`'s `IRQ_CAUSE_HI` and `lib.saw`'s `IRQ_CAUSE` are one description and
  must move together, exactly as the frame size is.
- **`irq_raise_selftest_line` raises a software-generated line**, because this
  controller has a register for exactly that. Profile A has none and has to
  make a real device interrupt instead — the same seam, answered by what each
  board can do.

## The entropy source: `RNDRRS`, or the device tree's seed

A CPU without `FEAT_RNG` has the second source, the machine's device tree. The
emulator loads one for a kernel that is an ELF file at the machine's first
address (read-only memory, so nothing the kernel does overwrites it), and its
`/chosen/rng-seed` is 32 bytes drawn from the host's generator for each boot.
`entropy_init` walks the tree's structure block (`dtb_load_seed`: it checks the
magic, every block's bounds and each token, and stops at the first it does not
know) and, when it finds the property, hands the seed out as four `Fresh`
samples crediting 64 bits each, which is the 256 the generator's first
extraction needs, and `Pending` after. A tree with no such property leaves the
boot unseeded, as a CPU with neither source is. An emulator's own `-seed`
makes this repeat as it does the instruction, which the runner refuses.

`entropy_*` in `lib.saw` read `RNDRRS` (`S3_3_C2_C4_1`), which reseeds before it
answers, through two leaves in `sink.c` spelled by encoding so the C needs no
`+rng` feature. `entropy_init` reads `ID_AA64ISAR0_EL1.RNDR` (bits 63:60,
`S3_0_C0_C6_0`) first and answers a source only when it is nonzero: on a CPU
without `FEAT_RNG` the instruction is undefined, so it is never executed. A
read with NZCV.Z set is a failure and a `Pending` sample; a success is `Fresh`
and credits 32 of its 64 bits, a margin of the design since the Arm ARM leaves
the rate to the implementation. The boot's seed is 8 successes. EL0 can read
`RNDRRS` too; nothing here traps it.

The QEMU machine runs `-cpu neoverse-v1`, which has `FEAT_RNG`; the case that
boots without it (`random_boots_differ_no_rng`) runs `-cpu cortex-a53`, and
boots seeded from the tree. No machine this runs on boots with neither, so the
unseeded boot is the riscv32 profiles' alone (`random_no_source`). QEMU's
`-seed` makes both sources repeat, which the runner refuses.
