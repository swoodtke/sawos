# hal/xtensa-common — the shared Xtensa HAL

Nothing in this directory knows what board it is on. It is the half of an
Xtensa kernel HAL that is true of the core: the vector table, the trap entry
and the restore path, the window handlers, the trap frame, a thread's FP
state, the cause and syscall decoding, the Flat protection seam and the
routing of the interrupt matrix. It is compiled into each Xtensa board's
kernel (`hal/xtensa-esp32s3`, the `hal/xtensa-esp32s3-r8` facade over it, and
`hal/xtensa-esp32`).

```
kernel/lib.saw     the `xtcore` module: the trap frame and FRAME_BYTES,
                   frame_init/resume_frame, the FP state (fp_trap,
                   fp_switch_in/out), the cause and syscall decoding, the
                   Flat protection seam (every prot_* but prot_update),
                   the placement of a machine that does not translate, the
                   flash-window rules over a board's windows, the matrix's
                   routing over a board's base and last source, the accessors
                   for the linker symbols and special registers, and the
                   profile key's PROF_STAMPS and PROF_SAMPLER
kernel/trap.S      the vector table, trap_entry, sos_resume_frame, the
                   Alloca paths, the idle wait, sos_windowed_call, and the FP
                   save, load, enable and owner
kernel/start.inc   `xt_start_windows` and `xt_start_enter`, the two halves of
                   a board's `_start` that are the core's
kernel/sink.c      the special-register and linker-symbol leaves
kernel/sink.h      the word type, and the stop of the machine, which a
                   board's own C inlines
keys/prof-*        `xtprof`, the profile key
user/syscall.c     the `syscall` stub every root and child links
user/user.ld       every process: code and read-only data in place in its
                   flash slot, writable data in its DRAM region
```

## The seam

`kernel/core` imports the module named **`hal`**, and the runner maps
`hal=<board>/kernel` per build. This directory is a second module, `xtcore`,
added as one more `--module-path` on every Xtensa build; each board's `hal`
module `public import`s from it and re-exports what `kcore` consumes, so
`kcore` sees one flat `hal`. A board's `lib.saw` opens with two import lines
and they mean different things:

```saw
public import xtcore.{ arch_tag, cause_tag, ... }   // re-exported as `hal`
import xtcore.{ matrix_reset, same_bytes_in, ... }  // the board's own
```

The first is the seam; the second is what the board needs and `kcore` does
not. The R8 facade imports from the S3's `hal` (as `s3hal`), which re-exports
`xtcore`'s names, so the facade names no `xtcore` module of its own.

## What a board gives it

`xtcore` sits below the board in the module order and names no board
constant, so what it needs from the board arrives in one of three ways.

**As arguments.** The flash windows (`same_bytes_in`, `segment_bus_ok_in`:
where the instruction and data windows begin, how much of each is flash, the
RAM and PSRAM ranges) and the interrupt matrix (`matrix_reset`,
`matrix_route`, `matrix_unmask`, `matrix_pending_line`: its base, its last
source, the CPU interrupt the timer owns). The board's `same_bytes`,
`segment_bus_ok_with`, `intc_init`, `irq_unmask`, `irq_claim` and `irq_poll`
are thin answers over them. `prot_update` stays with the board for the same
reason: its assertion asks `same_bytes`, which is the board's windows.

**As exported hooks.** What a stop prints is the board's console, which is
above `xtcore`: `sos_fp_not_held(pc)` (an active thread's state is not in the
FPU) and `sos_matrix_exhausted(line)` (no CPU interrupt is free for a line),
both `-> Never`. `trap.S` calls `sos_windowed_call_refused` the same way.

**As symbols and a linker script.** `trap.S` needs `kernel_fault` (the board's
`sink.c`: it names the board's console), `kmain`, the kernel lock's entry
points `sos_kernel_enter`, `sos_kernel_leave`, `sos_kernel_idle` and
`sos_kernel_retry`, `ktrap`, `ktrap_retry` and `kidle`, and the kernel's stop
acknowledgement word `sos_stop_acks`, which the NMI vector sets a bit of; and
from the
script `_stack_top`, `_entry_stacks_bottom` and `ENTRY_STACK_SIZE`, which the
script defines. `sink.c` needs the script's `_payload_start`/`_end`,
`_region_table_start`/`_end`, `_sos_slabs_start`/`_end`, `_stack_bottom`,
`_stack_top`, `_entry_stacks_bottom`/`_top` and `_sos_semihosting`.

What the script must do with `trap.o`'s sections: `.text.vectors` first in the
memory the vectors run from (`KEEP`, with `.literal.vectors` ahead of it, the
table aligned to 1 KiB inside it), then the `.iram.text.*` sections, which
hold `sos_windowed_call`. Every other section (`.text.sos_fp_*`,
`.text.sos_windowed_call_close`, the `.bss.*` words) is placed by the
script's ordinary `.text` and `.bss` patterns. The board's native units are
linked with `trap.o` before `boot.o`, so the `.iram.text.*` sections the
board adds follow `sos_windowed_call`.

## Which side does a declaration belong on?

Ask what would change if the board changed. A number or a routine that would
be the same on any Xtensa LX7 core with the windowed option and the FP
coprocessor belongs here; anything that names a device, an address map or a
register of the SoC belongs to the board. Worked cases:

- `kernel_fault` is the board's (it prints on the board's UART) while
  `sos_sim_exit`, the `simcall`, is shared (it is the core's semihosting
  instruction); a board's own C that stops the machine calls `sink.h`'s
  `sos_sim_exit_inline` and so executes the same instructions.
- The device table `DEVICE_CPU_INTS` is shared (the level-1 interrupts the
  core wires) while the timer's CPU interrupt is the board's: it is an
  argument, and the table leaves out the one the S3's timer holds.
- `boot.S` splits: `_start`, the watchdogs and the copies belong to the
  board, `xt_start_windows` and `xt_start_enter` to this directory.

## The `extern` block is split by caller

An `extern "C"` declaration carries no visibility and cannot be re-exported,
so each module declares the leaves it calls. `trap.S` and `sink.c` define all
of them, and the link's `--gc-sections` drops the ones a board does not reach.

## Two cores

Every per-core thing here is indexed by `core_id`, `PRID` bit 13, for the
two cores that bit tells apart: the entry stack (`trap.S`'s `ENTRY_STACK`),
INTENABLE's copy, the FPU's owner record, the idle wake count and the stop's
record of where a core was. A device line's enable is core 0's whichever
core changes it: a board routes every device line to core 0, and a change
made on another core is left for core 0 to write (`device_ints_stale`,
`intenable_sync`), which the board tells it to do. The NMI vector is the stop
interrupt (`stop_nmi`): a board routes its cores' stop sources to CPU
interrupt 14. The S3's `ABI.md` §21 has the board's half.

## The user side

The `syscall` stub and the process linker script are this directory's
`user/`, one copy for every Xtensa board. The script names no address and no
board: the builder's process script (`sosimage package`) assigns the
process's slot and region and, from the board's `[flash]` windows,
`SOS_FLASH_IBUS` and `SOS_FLASH_DBUS`, and then INCLUDEs it. A package's
manifest names it as `../../hal/xtensa-common/user/user.ld`.

Its three output sections each INCLUDE a fragment file, `text.ld`, `rodata.ld`
and `data.ld` in `.build/sos-fragments/` of the package's directory (the linker
runs there), which the builder writes for every process: the lines of the
declaration's `[fragments]`, or nothing. A package that links a prebuilt
library whose sections the three rules do not name puts their patterns there
rather than leave the linker to make orphan sections.
