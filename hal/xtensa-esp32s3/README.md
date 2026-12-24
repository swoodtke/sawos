# hal/xtensa-esp32s3 — the Xtensa HAL and the ESP32-S3 board

SOS boots here, on the `Flat` protection tier. `make sos-smoke-esp32s3` runs
the board smoke against Espressif's QEMU (`-machine esp32s3`); it needs a
sawlang whose `sawc` targets `xtensa-esp-unknown-elf`, and the Espressif
toolchain under `~/.espressif` (that QEMU, and esp-clang with the `ld.lld`
beside it, which can link Xtensa). It is not part of `make sos-test`.

The part of the Xtensa HAL that is the core's, not the board's, is
`../xtensa-common/` (its README says what): the vector table, the trap entry
and the restore path (`trap.S`), the core's native leaves (`sink.c`), and the
trap frame, FP state, cause decoding, Flat protection seam and interrupt
matrix routing as the Saw module `xtcore`, which this directory's `lib.saw`
re-exports as `hal`, and the user side, the `syscall` stub and the process
linker script (`../xtensa-common/user/`). This directory is the ESP32-S3
board.

```
kernel/boot.S       the direct-boot entry, the reset path out of the ROM's
                    register window (the watchdogs, the copies, built round
                    `../xtensa-common/kernel/start.inc`'s two macros), the
                    clock store an image at a raised clock makes from IRAM,
                    the BBPLL's bring-up, the flash switch's canary and
                    timed regions in flash, and core 1's entry from the ROM
                    (ABI.md §21)
kernel/sink.c       `kernel_fault`, the console's fault report, and
                    `sos_icache_config`, which sets the instruction and data
                    caches' mode at boot from IRAM (ABI.md §14j) and opens
                    core 1's buses to them (§21a)
kernel/mspi.c       the memory-SPI command layer: the octal PSRAM's
                    bring-up, its pads and mode-register commands on SPI1
                    with the flash's chip select held off, SPI0's PSRAM side
                    and the cache's map (ABI.md §16, §17), the flash's
                    five reads, which require its chip select and never
                    write it (§18), and the switch of the cache's flash
                    reads to DIO or QIO (§18e), all in IRAM
kernel/lib.saw      the `hal` module: `xtcore` re-exported, the flash
                    windows, UART0, SYSTIMER, the matrix's base and its
                    timer's route, the memory map, the entropy source, the
                    clock, the second core's start, interrupts, stop and
                    hold (ABI.md §21), the stops `xtcore` reaches by
                    hook, the PSRAM bring-up's Saw half: its description,
                    the read-back test and its lines; a no-op `memory_init`,
                    which the `esp32s3-r8` board's facade
                    (`../xtensa-esp32s3-r8/`) answers with the bring-up; and
                    the flash reads' stop lines
kernel/esp32s3.ld   the flash layout across the two bus windows, with an image
                    slot for root and the image's slots for the other
                    processes (generated per image), IRAM for the vectors and,
                    as the image's `hot` key says, the hot path's groups
                    (generated per image), DRAM for the kernel's data
kernel/hot.txt      this HAL's part of the kernel functions an IPC round trip
                    runs (the copies, the FP helpers, the C leaves), under
                    the group names of the tree's kernel/hot.txt, which the
                    `hot` key links into IRAM as board.toml's `[hot]` says;
                    the ones no chosen group took are gathered at the head of
                    `.text`, held to the cache board.toml's `[cache.icache]`
                    states (ABI.md §14j)
keys/               an image's build keys, each a module mapped to one of
                    these directories: `s3clock` (`clock-rom`, the
                    runner's default, `clock-xtal40`, `clock-pll80`, a
                    product's default, `clock-pll160` and `clock-pll240`),
                    `s3flash` (`flash-rom`, the
                    default, `flash-dio80`, `flash-qio80`, `flash-dio40`
                    and `flash-qio40`), `s3stall` (`stall-off`, the
                    default, and `stall-on`), `s3console` (`console-rom`,
                    the default, `console-b921600`, `console-b2000000` and
                    `console-b3000000`), which board.toml's `[keys]`
                    lists with `xtprof` (`prof-off`, the default, and
                    `prof-stamps`, in `../xtensa-common/keys/`), and a
                    product's image chooses from in its own `[keys]`;
                    ABI.md §14d, §14i, §14j, §18d. `clock-common` is
                    `s3clockkit`, what the clock keys that write share,
                    `flash-common` is `s3flashkit`, what the flash keys
                    that switch share, and `console-common` is
                    `s3consolekit`, what the console keys that write share
dbias/              `s3dbias`, the LDO settings ESP-IDF chooses from the
                    eFuse's calibration: a package of plain Saw that the
                    clock keys' `s3clockkit` and a read-only probe compile
                    for the part
                    and the image builder's tests for the host; ABI.md §14b
ABI.md              every board fact, with the probe that produced it; §13 is
                    the process layout, §14 the system clock, §15 the board
                    probe, §16 the PSRAM's command layer, §17 the PSRAM
                    mapped, tested and published on the `esp32s3-r8` board,
                    §18 the flash's reads and the flash key's switch
```

**Read `ABI.md` before changing anything here.** It is the record of what
this emulator does, probe by probe; its §11 lists where silicon differs or
may differ, and marks what was probed on a board.

The things most likely to surprise someone arriving here:

- **The kernel is call0.** The ROM enters the image windowed (`callx8`);
  `_start` resets the register window and turns window exceptions off, and
  the kernel's own code after it is call0 (it reaches the windowed ROM only
  through a stub, ABI.md §7g). The compiler's objects are call0 with no FPU
  (the triple's default features), and so is every C file here
  (`-Xclang -target-feature -Xclang -windowed`, the same for `-fp`); the only
  FP instructions in the kernel are `trap.S`'s save and load of a thread's FP
  state, which the runner's disassembly of each image holds it to.
  No call0 libgcc, compiler-rt or ROM helper exists, so no call0 image may
  link one. A process, Saw or C, may be built windowed (ABI.md §7d).
- **There is no privilege.** PS.UM selects which vector a trap takes, not what
  code may do: user code can write every special register (ABI.md §5e). So the
  tier is `Flat`: `prot_isolated()` answers false and every `prot_*` call
  records nothing in hardware, while the kernel's checks on the syscall path
  hold as on every tier. The vector is the mode witness: user syscalls,
  interrupts and faults reach the user vector, and the kernel's own traps, with
  PS.UM = 0, reach the kernel or double vector and stop the machine through
  `kernel_fault`. Two things a process can do the tier cannot deny: a `break`
  in user mode reaches the debug vector and stops the machine the same way
  (`vector=0x00000280`; compiled code traps with `ill`, so only hand-written
  assembly gets there), and `rsil` raises the process's own INTLEVEL, which
  turns the tick off for as long as it runs.
- **What a switch carries, for whoever writes assembly here.** The trap
  frame holds a0..a15, PC, PS, `SAR`, `LBEG`/`LEND`/`LCOUNT`, `SCOMPARE1`,
  `THREADPTR`, the boolean registers (`BR`), MAC16's accumulator and
  registers (`ACCLO`, `ACCHI`, `M0..M3`) and `MISC0..3` (ABI.md §7c). The FP
  state (f0..f15, `FCR`, `FSR`) is in the thread's FP area after the frame,
  carried at a switch for a thread that has used the FPU: its first FP
  instruction traps and the kernel gives it its own state, zero at first. A
  process can write `CPENABLE` itself: one that clears it after its first use
  is given the coprocessor back at its next FP instruction, with its values,
  and one that sets it before its first use runs FP instructions on the last
  active thread's values and keeps none of its own.
- **Flash is two windows.** Code executes in place at 0x4200_0000 (IBUS);
  read-only data, the images and the region table are read at 0x3C00_0000
  (DBUS). `esp32s3.ld` lays the flash out in fixed parts: the kernel's
  fetched sections first, with the load images of `.data` and the vectors,
  then root's image slot and the other processes' slots (`board.toml`'s
  `[flash]`), then the kernel's read-only data.
  `boot.S` copies `.data` and the vectors out of flash through the data bus.
  Literal pools sit below their code (`l32r` reaches only backwards). The
  kernel reads every image through the data window; a part refuses a byte
  load in the instruction window, and the emulator does not (ABI.md §3c).
- **The watchdogs are switched off first.** `_start` turns off the RTC and
  TIMG0 watchdogs and sets the super watchdog to feed itself before it
  copies anything (ABI.md §2e has every register, key and source).
- **SRAM is one array twice on silicon.** IRAM and DRAM are separate on the
  emulator; on silicon IRAM 0x4037_8000 + n is DRAM 0x3FC8_8000 + n. The
  vectors, the kernel's data and the process regions are laid out so that no
  two are twins (`esp32s3.ld` has the map).
- **The caches are set at boot.** `clock_init` makes the instruction cache
  32 KiB, 8-way, with 32-byte lines, and the data cache 32 KiB, 8-way, 32-byte
  lines, as ESP-IDF's startup does, before anything else runs (ABI.md §14j).
  The instruction cache's second 16 KiB bank is SRAM at 0x4037_4000, which
  nothing is linked or placed in (ABI.md §3a).
- **Interrupts are level-1 and level-triggered.** SYSTIMER TARGET0 (matrix
  source 57) is CPU interrupt 1. A device line is given one of nine CPU
  interrupts when it is unmasked and keeps it while masked; an unmask that
  finds none unassigned takes one back from a masked line, so at most nine
  lines are unmasked at once, never a count of lines ever bound. The mask is
  INTENABLE, not the matrix: this emulator moves a CPU interrupt's level only
  when a source changes level, not when a route does (ABI.md §6c).
  The kernel runs at INTLEVEL 15 from `_start` on (ABI.md §7f has the probe
  and the stress run), so interrupts are taken from user mode, and in the
  kernel only at the idle sleep: `wait_for_irq()` executes `waiti 0`, the
  kernel vector returns from the interrupt that ends it without delivering
  it, and the idle loop's `irq_poll` then finds the line (ABI.md §6d).
- **The scheduler tick preempts processes here.** This emulator delivers the
  timer's level-1 interrupt to user mode, so the shipping kernel's tick takes
  the processor from a process that never traps; the smoke's `tick_spinner`
  shows it. Every other case's image carries the "no tick" boot flag, as on
  the gate.
- **The machine stops through semihosting.** `exit_pass`/`exit_fail` print the
  verdict line (`SOS-S3: halt pass` / `halt fail code=0x...`) and then
  `simcall` SYS_exit, so the harness asserts the exit status as well as the
  transcript. The emulator runs with `-semihosting`; without it the kernel
  halts after the line. A board image is linked so that it never executes
  `simcall` and halts in a quiet loop after the line (ABI.md §10).
- **Processes run from flash.** A process's code is used in place in its
  image's flash slot, at the instruction-window address it is linked for,
  and its read-only data in place at its data-window address; only its
  writable data, arena and stack are at DRAM addresses, copied or granted
  there (spec §5.6). Nothing translates, so root's writable data links at
  `ROOT_LOAD_BASE` (its region ends at the `s3root` module's
  `ROOT_REGION_TOP`: 96 KiB in the runner's images, root's measured need in
  an image the builder places) and a resident child's at the destination the
  region table names, each process linked for its own slot and region by the
  image builder through `../xtensa-common/user/user.ld`, as on riscv32; the
  region map is in `kernel/lib.saw` above `RAM_BASE`, and the flash layout in
  ABI.md §13. The build refuses an image not linked for its slot.

The smoke's cases are the ones of `tests/cases/xtensa/` for the `esp32s3` and
the gate's that `tests/cases/smoke.toml` names for it; `--case` narrows it. The
kernel-only ones are the gate's harness kernels of the same names on
hand-assembled payloads from `tests/xtensa/`, and `irq_takeback`, which drives
this HAL's CPU interrupt table directly, and images the loader must refuse
(`code_in_dram`, `code_not_in_place`, `writable_in_flash`, `grant_past_image`,
`rodata_in_ibus`, `code_in_dbus`, each a hand-assembled root image whose header
says why). The process ones are the gate's own cases, named there, and the
board's own: `irq_line_cycle` (more lines bound over a life than there are CPU
interrupts), `frame_hold` (every register of the trap frame held across ticks,
in `tests/frame-hold/`), `flash_region` (a region over flash is no destination
and no donation), `image_rows_held_flash` (the gate's `image_rows_held` over a
flash image), `slot_mismatch` (a root image linked for child 0's slot, which the
build refuses), `launch_all` (root and three processes from a hand-written
description, every address the image builder's) and `too_many_processes` (more
processes than slots, refused). Their packages carry a
`[sos.xtensa-esp-unknown-elf]` section naming `hal/xtensa-common/user/user.ld`
(or a script of their own that INCLUDEs it) and, as native sources,
`hal/xtensa-common/user/syscall.c` and `rt/common_c/support.c`, so the same
programs run on this board. Blade builds them with Espressif's clang and
`ld.lld` (`SOS_CLANG`, `SOS_LD`) and tags them with the image format's Xtensa
tag, which `arch_tag()` answers.

`support.c` is still linked for the arena accessors. Its word-atomic routines
are not reached here: the compiler lowers word atomics to inline `s32c1i`, so
nothing references them and `--gc-sections` drops them.

## First run on a board

All six stages below run to their end on an ESP32-S3 rev v0.2 board whose
ROM is `esp32s3-20210327` and whose flash is 8 MiB by `flash-id`, from images
built with this tree's layout (`ABI.md` §13), one ROM banner and no reset in
each capture. So the part serves what the layout reads: the kernel's strings
at flash offset 0x20_0000 through the data window (`boot`, from its first
line), root's image slot at 0x10_0000 through both windows, with root's code
fetched and its literals loaded there in user mode and its string literals
read a byte at a time through the data window (`root_server_boot`), and a
child's code run in place from the child's slot at 0x18_0000
(`image_held`). A board image is a little over 2 MiB; `--emit-flash` prints
its size. What no stage shows on a part: that a process's own byte load in
the instruction window is refused as the kernel's is (`ABI.md` §11).

The rest is checked
on the emulator or read from Espressif's tools. `ABI.md` §11 lists, item by
item, what silicon does differently or may, what the board showed and what
was prepared. Each step reads the board or writes our image to its flash and
nothing else: no command here writes an eFuse, and the only write is
`write-flash` of our image, which a later flash of any other firmware
replaces.

### What you need

- An ESP32-S3 board with a USB-to-UART bridge port (on Espressif's
  DevKitC-1 boards, the port marked UART). The kernel prints on UART0, which
  that port carries. A board with only the chip's native USB port shows the
  ROM's banner there and nothing from the kernel (`ABI.md` §4a).
- Python 3 with esptool, which brings espefuse and pyserial along:

  ```
  python3 -m venv ~/sos-esptool
  ~/sos-esptool/bin/python -m pip install esptool
  source ~/sos-esptool/bin/activate
  ```

  The commands below are esptool 5's spelling (`write-flash`, `read-mem`);
  esptool 4 spells them with underscores (`write_flash`, `read_mem`).
- The serial device. On macOS, list `/dev/cu.*` before and after plugging the
  board in; the new entry is the port. `PORT` below stands for it. The name
  does not say which port it is: a bridge appears as `/dev/cu.usbserial-…`,
  `/dev/cu.SLAB_USBtoUART` or `/dev/cu.wchusbserial…`, but a CH34x-style
  bridge can appear as `/dev/cu.usbmodem…`, which is also how the chip's
  native USB port appears. To tell them apart, run step 1's `flash-id`: on
  the bridge, esptool resets the chip "via RTS pin" and reports no
  USB-Serial/JTAG mode. The USB vendor ID says it too
  (`system_profiler SPUSBDataType`): Espressif's own, 0x303a, is the native
  port, and any other is a bridge.

Most boards enter the ROM's download mode by themselves when esptool
connects. If esptool cannot connect, hold BOOT, press and release RST, then
release BOOT, and run the command again.

### 1. Can this chip direct-boot at all? (read-only)

```
python3 -m esptool --chip esp32s3 --port PORT flash-id
python3 -m espefuse --chip esp32s3 --port PORT summary \
    DIS_DIRECT_BOOT SECURE_BOOT_EN SPI_BOOT_CRYPT_CNT \
    DIS_DOWNLOAD_MODE UART_PRINT_CONTROL DIS_USB_SERIAL_JTAG
```

`flash-id` names the chip revision and the flash size; send its output.
`summary` prints each named eFuse with its value. Direct boot can work only
if:

| eFuse | must read | if not |
|---|---|---|
| `DIS_DIRECT_BOOT` | `False` | the ROM never runs a direct-boot image: stop here |
| `SECURE_BOOT_EN` | `False` | the ROM accepts only signed images: stop here |
| `SPI_BOOT_CRYPT_CNT` | `Disable` (0) | flash encryption is on and the ROM would read our image as ciphertext: stop here |
| `DIS_DOWNLOAD_MODE` | `False` | esptool cannot write the flash |
| `UART_PRINT_CONTROL` | `Enable` (0) | the ROM's banner may be missing; the kernel's lines are not affected |

The same two direct-boot bits can be read without espefuse, as words:
`python3 -m esptool --chip esp32s3 --port PORT read-mem 0x6000703c` must
print a value with bit 1 clear (`DIS_DIRECT_BOOT`), and `read-mem 0x60007038`
a value with bit 20 clear (`SECURE_BOOT_EN`). `ABI.md` §2a and §11 give the
sources.

### 2. Build the images (the machine with this tree)

```
SAWLANG_ROOT=/path/to/sawlang python3 tools/sos_runner.py --board esp32s3 \
    --emit-flash boot --out .build/sos-boot.bin
```

and the same with `umode_syscall`, `timer_tick`, `bus_probe` and
`root_server_boot` for the later stages. `.build/` is the tree's build
directory, which git ignores. Each is the smoke case's image, linked without
the emulator's exit (it halts in place instead) and trimmed after its last
byte, which is the kernel's read-only data at flash offset 0x20_0000, after
the image slots: a little over 2 MiB, the gaps 0xFF, as erased flash
reads (`ABI.md` §13). The runner checks the direct-boot magic at flash offset
0x400, that byte 0 is not an esptool header, and that each process image is
linked for the slot it sits in, and prints the image's SHA-256.

### 3. Write the image

```
python3 -m esptool --chip esp32s3 --port PORT write-flash 0x0 \
    .build/sos-boot.bin
```

The offset is 0x0: the ROM finds the magic at 0x400 and enters at 0x408.
esptool resets the board into the new image when it finishes.

### 4. Watch the console

```
python3 -m serial.tools.miniterm --raw --dtr 0 --rts 0 PORT 115200
```

then press the board's RST button to see the boot from the start. `--dtr 0
--rts 0` keeps the auto-reset lines released, which on most boards would
otherwise hold the chip in reset or in download mode. Ctrl-] quits. Copy
everything from the first `ESP-ROM:` line on.

### The order to go in

Each stage needs the one before it to have worked. Send the console text of
each.

1. **`boot`**: the kernel alone, no process. It prints its banner, finds no
   root image and halts. Halted means the last line stays the last line: the
   board does not reset and prints nothing more until RST is pressed, which
   repeats the same text. Expected, after the ROM's lines:

   ```
   SOS M1: kernel up on xtensa (ESP32-S3)
   SOS: bad root image: no root image appended (0x00000000)
   SOS-S3: halt fail code=0x00000004
   ```

   The ROM's lines come first: `ESP-ROM:esp32s3-…`, a `Build:` line and an
   `rst:0x1 (POWERON),boot:0x… (SPI_FAST_FLASH_BOOT)` line (or
   `SPI_FLASH_BOOT`), possibly with more ROM lines after it.
2. **`umode_syscall`**: the first entry to user mode, a hand-written payload
   that prints through system calls and asks to stop:

   ```
   SOS M1: entering U-mode
   SOS: console handover
   SOS-U
   SOS-S3: halt pass
   ```
3. **`timer_tick`**: the timer interrupt taken from user mode. At least two
   tick lines, each at an address in the instruction window (0x42…) that
   moves with the code:

   ```
   SOS M2: timer bring-up on xtensa (ESP32-S3)
   SOS M2: timer armed
   SOS M2: entering U-mode
   SOS: console handover
   SOS: timer tick 0x00000001 at <code address>
   SOS: timer tick 0x00000002 at <code address>
   ...
   SOS-S3: halt pass
   ```

   On a part the last line comes some forty seconds after the ticks: the
   payload spins a fixed count of instructions, the kernel leaves the CPU at
   the ROM's 20 MHz (ABI.md §14a), and the tick takes a third of it. Capture
   for 90 seconds before calling the stage stuck. The stage is the gate's
   `timer_tick` kernel, which never calls `clock_init`, so an image of it is
   the same bytes at every clock key and the keys cannot shorten it; that is
   what keeps it the plain ROM-clock stage. `tick_cost` below, which does
   call `clock_init`, is the one to run at a PLL key.
4. **`bus_probe`**: the memory accesses the emulator forgives and a part may
   refuse, one at a time. Each step prints its name and address before the
   access, then `ok` and what it read, or a refusal, and the probe carries on
   to the next step:

   ```
   SOS probe: byte load, process IRAM at 0x403a0021
   SOS probe: refused cause=0x00000003 vaddr=0x403a0021
   ```

   `cause` is the EXCCAUSE the access raised (`kernel/lib.saw`'s `TrapCause`
   names them: 2 `InstructionFetchError` and 20 `InstFetchProhibited`, an
   instruction fetch from an address that cannot execute; 3
   `LoadStoreError`, a width or bus the address does not take; 9 an
   unaligned access; `ABI.md` §5c has the ones seen) and `vaddr` the
   EXCVADDR, the address refused. A refusal is an answer, not a failure: the
   step that made it is named on the line before. The alias steps end in
   `shared` or `not shared`: whether a word stored through a process
   address's DRAM name is read back through its IRAM name, and the reverse.
   The user-mode step comes last because a refusal there ends the run: the
   program it runs prints `SOS-U` and the byte it read back, then the probe's
   last line, and stops the machine.

   The rev v0.2 board (ROM `esp32s3-20210327`) printed this after the ROM's
   lines, byte for byte the same on two boots, where `F` is a flash address
   that moves with the code (0x4201b740 in that image) and `R` the region
   table's (0x3c01ea80):

   ```
   SOS probe: bus probe on xtensa (ESP32-S3)
   SOS probe: word store and load, process IRAM at 0x403a0000
   SOS probe: ok 0x5a5aa5a5
   SOS probe: word store and load, process IRAM at 0x403dee30
   SOS probe: ok 0x5a5aa5a5
   SOS probe: alias, stored at 0x403a0000 then 0x3fcb0000, read at 0x403a0000
   SOS probe: ok 0xc3d2e1f0
   SOS probe: shared
   SOS probe: alias, stored at 0x3fceee30 then 0x403dee30, read at 0x3fceee30
   SOS probe: ok 0xc3d2e1f0
   SOS probe: shared
   SOS probe: word store and load, DRAM at 0x3fcb0000
   SOS probe: ok 0x5a5aa5a5
   SOS probe: halfword store and load, DRAM at 0x3fcb0002
   SOS probe: ok 0x0000c33c
   SOS probe: byte store and load, DRAM at 0x3fcb0003
   SOS probe: ok 0x00000096
   SOS probe: word store and load, DRAM at 0x3fceee30
   SOS probe: ok 0x5a5aa5a5
   SOS probe: halfword store and load, DRAM at 0x3fceee32
   SOS probe: ok 0x0000c33c
   SOS probe: byte store and load, DRAM at 0x3fceee33
   SOS probe: ok 0x00000096
   SOS probe: word store and load, DRAM at 0x3fcb0004
   SOS probe: ok 0x5a5aa5a5
   SOS probe: unaligned word load, DRAM at 0x3fcb0001
   SOS probe: ok 0xa5963ca5
   SOS probe: ATOMCTL 0x00000015
   SOS probe: word store, then s32c1i swapping it, DRAM at 0x3fcb0010
   SOS probe: ok 0x00000005
   SOS probe: word load after s32c1i, DRAM at 0x3fcb0010
   SOS probe: ok 0x00000007
   SOS probe: word store and load, process IRAM at 0x403a0020
   SOS probe: ok 0x5a5aa5a5
   SOS probe: byte load, process IRAM at 0x403a0021
   SOS probe: refused cause=0x00000003 vaddr=0x403a0021
   SOS probe: halfword load, process IRAM at 0x403a0022
   SOS probe: refused cause=0x00000003 vaddr=0x403a0022
   SOS probe: byte store, word loaded back, process IRAM at 0x403a0021
   SOS probe: refused cause=0x00000003 vaddr=0x403a0021
   SOS probe: halfword store, word loaded back, process IRAM at 0x403a0022
   SOS probe: refused cause=0x00000003 vaddr=0x403a0022
   SOS probe: payload copied by words, process IRAM at 0x403a0100
   SOS probe: ok 0x802ac222
   SOS probe: call, process IRAM at 0x403a0100
   SOS probe: ok 0x0000102a
   SOS probe: payload copied by words, DRAM at 0x3fcb0100
   SOS probe: ok 0x802ac222
   SOS probe: call, DRAM at 0x3fcb0100
   SOS probe: refused cause=0x00000002 vaddr=0x3fcb0100
   SOS probe: word load, instruction window at F
   SOS probe: ok 0x802ac222
   SOS probe: byte load, instruction window at F + 1
   SOS probe: refused cause=0x00000003 vaddr=F + 1
   SOS probe: word load, data window at R
   SOS probe: ok 0x4e475253
   SOS probe: byte load, data window at R + 1
   SOS probe: ok 0x00000052
   SOS probe: user literal, word store and load, process IRAM at 0x403a0108
   SOS probe: ok 0x3fcb0400
   SOS probe: entering user mode at 0x403a010c, byte access at 0x3fcb0400
   SOS probe: every line after the console handover is from user mode
   SOS: console handover
   SOS-U K
   SOS probe: done
   SOS-S3: halt pass
   ```

   A `payload copied` step's `ok` is the copy's first word, loaded back, and
   a `call` step's is what the copied routine returned. The emulator prints
   the same lines but for the part's six refusals, which it answers `ok`
   (`0x000000a5`, `0x00005a5a`, `0x5a5a96a5`, `0xc33c96a5`, `0x0000102a`,
   `0x000000c2`), and its alias steps, which read back `ok 0x0f1e2d3c` and
   end `not shared`; the smoke's `bus_probe` case asserts that text.

   Another revision of the chip, or another ROM, may answer differently. The
   addresses stay the same, so compare line by line: a step that answers
   `ok` here and is refused there, or the reverse, names the access that
   differs, and `cause` says how (`ABI.md` §3c has this part's table and
   §11 what each answer means for the process layout). A different answer
   in the user-mode step, at the DRAM names or in the flash-window loads
   matters most: the process layout runs a process's code and reads its
   read-only data in place in flash and keeps its writable memory at DRAM
   addresses (`ABI.md` §13), and rests on them.
5. **`root_server_boot`**: the first real process, its code run in place
   from root's flash slot, its read-only data read there through the data
   window, its writable data, arena and stack in DRAM. Expected, after the
   ROM's lines:

   ```
   SOS M1: kernel up on xtensa (ESP32-S3)
   SOS: root image ok segments=0x00000003 entry=<code address> prio=0x01010100
   SOS: console handover
   SOS root: hello from U-mode via a System op
   SOS root: boot handle 1
   SOS-S3: halt pass
   ```

   `<code address>` is in root's slot in the instruction window (0x421…) and
   moves with root's code. The two `SOS root:` lines are root's own, each
   handed to the kernel a byte per system call: the first is a string literal
   root reads a byte at a time through the data window, in user mode, and
   the second is formatted on root's stack in DRAM. A kernel fault line instead
   names the access the part refused (the table below).
6. **`image_held`**: a child, from the child's flash slot. Root launches a
   hand-assembled child whose code runs in place there, from an image it
   allocates off the blob's pool, and allocates from that pool again to show
   the image's bytes are held while the child runs and come back after it dies
   (`tests/image-held/src/main.saw` has the steps).
   Expected, after the ROM's lines:

   ```
   SOS M1: kernel up on xtensa (ESP32-S3)
   SOS: root image ok segments=0x00000003 entry=<code address> prio=0x01010100
   SOS: boot regions=0x00000002
   SOS: console handover
   SOS imageheld: launched from the image, its handle released
   SOS imageheld: the next allocation is filler: the bytes are held
   SOS-H
   SOS: process exit: code=0x00000048 process=0x00000001
   SOS: process teardown handles=0x00000002 threads=0x00000001 events=0x00000000 waiters=0x00000000 interrupts=0x00000000 timers=0x00000000 process=0x00000001
   SOS imageheld: the child exited from its image
   SOS imageheld: after the teardown the next allocation is the image
   SOS-H
   SOS: process exit: code=0x00000048 process=0x00000002
   SOS: process teardown handles=0x00000002 threads=0x00000001 events=0x00000000 waiters=0x00000000 interrupts=0x00000000 timers=0x00000000 process=0x00000002
   SOS imageheld: done
   SOS-S3: halt pass
   ```

   The `SOS-H` lines are the child's: a fetch from the child's slot in user
   mode. It makes no byte load and loads no literal, so what this stage adds
   to `root_server_boot` is the second slot's flash page and a second
   process's code in place.

7. **`tick_cost`**: what one tick costs the code it interrupts, at the keys
   the image is built with (`--emit-flash tick_cost --clock KEY --flash KEY`,
   and `--hot VALUE`). The case's kernel calls `clock_init`, and runs with
   the `diag` stall key (`keys/stall-diag`, ABI.md §14), so the stop's lines
   follow. A user loop reads CCOUNT back to back and keeps each gap one trap
   makes; after 200 warm-up gaps it keeps 2000, sorts them and prints:

   ```
   SOS tickcost: n=000007d0 min=<h> med=<h> p99=<h> max=<h> sum=<h> span=<h> wall=<h>
   D1 f=<n> t=<ms> b=<ticks>
   ...
   SOS-S3: halt pass
   ```

   Every number is hex and printed, none asserted; the sort and the
   printing run under the tick too, so the stage ends some seconds after the
   ticks at the ROM's clock. Read it as:
   - `min`, `med`, `p99`, `max`: CPU cycles one tick takes from the loop's
     side, the trap's whole path and its cache fills. A `med` far above
     `min` is the tick path's code and data refilled on every tick.
   - `sum / span`: the share of the CPU the ticks take (`sum` the kept gaps,
     `span` the CPU cycles they cover). A fixed-count spin such as
     `timer_tick`'s takes its CPU time divided by one minus this.
   - `span / wall * 16`: the CPU's clock in MHz (`wall` is SYSTIMER's 16 MHz
     ticks over the same stretch), 20 at the ROM's clock and the key's at a
     PLL key.
   - `n * 16000 / wall`: near 1 for one tick a millisecond; below 1 means
     late ticks, above 1 gaps that were not ticks.
   - `D1`'s `b=` is the kernel's tick count, which also counts the ticks
     taken while the payload sorted and printed, so it is at least n plus
     the warm-up.

8. **`tick_stages`**: where one tick's cycles go
   (`--emit-flash tick_stages --clock KEY --flash KEY`, and `--hot VALUE`). It
   is stage 7's kernel and payload built with the `stamps` profile key and the
   kernel's tick stamps turned on (`kcore.prof`, ABI.md §14j), so the clean
   stop prints a table of the stages of a tick, and `tick_cost`'s line stays
   the whole gap one tick makes in the loop. Before the tick is armed the
   kernel times a few calls (`SOS tickbench:`), CCOUNT cycles with the cost of
   reading CCOUNT (`empty`) to take off:

   ```
   SOS tickbench: <item> min=<n> med=<n>
   SOS tickbench: check n=<n> differ=<n>
   SOS tickcost: n=000007d0 min=<h> med=<h> ...
   SOS tickstages: ticks=<n> skipped=<n> stamps=<n> odd=<n>
   SOS tickstages: stage: min med max (cycles since the previous stamp)
   SOS tickstages: <k> <stamp>: <min> <med> <max>
   SOS tickstages: total: <min> <med> <max>
   D1 f=<n> t=<ms> b=<ticks>
   ...
   SOS-S3: halt pass
   ```

   Every number but `tickcost`'s is decimal. Read it as:
   - each `tickstages` row is the cycles from the previous stamp to the one
     it names (`TickStamp`'s comments in `kernel/core/prof.saw` say where each
     stamp sits). A row holds one stamp's own cost, which `Cal2`'s row is, so
     the work between two stamps is the row less `Cal2`. `total` runs from
     the first stamp to the last, the trap path's asm outside it. The two
     lines measure different ticks: `total` the recorded ones, each carrying
     its stamps, and `tickcost` the later ones, whose sites only test the
     flag. So the asm's cost is `tickcost`'s `med` less `total`'s with the
     stamps taken out, `total - (stamps - 1) * Cal2`, and it still holds the
     sites' flag tests. An image built with stamps costs more per tick even
     with recording off, so the stages' shares carry over to a default
     kernel and their absolute figures don't.
   - the ticks are the kernel's, one thread and the slabs at their floors:
     the four scans over the Timer and thread slabs (`ExpT`, `ExpP`,
     `ScanT`, `ScanP`) grow with the slabs' capacities.
   - `tickbench` items are minimums and medians of 64 calls after a warm-up:
     `timer_now_ns` and `timer_set_deadline_ns` are the HAL's own;
     `div_by_125` (and `_wide`, on values of 63 bits) and `ns_to_units` are
     the 64-bit division the comparator's conversion makes and the conversion
     as the HAL writes it; `ns_to_units_recip` and `ns_to_units_limbs` are
     conversions without the 64-bit division (a reciprocal's high product,
     and base-2^16 division by the core's 32-bit divide), and `check` says
     how many of their answers differed from the division's.
   - under the emulator the case runs on the instruction-counted clock, where
     CCOUNT counts 1.28 to an instruction (§14j), so a row is instructions
     and the cache's stalls are not in it. The row `Armed` is the exception:
     the emulator's model of SYSTIMER advances the virtual clock when a
     comparator is programmed a short way ahead, so its median is the
     emulator's and its minimum is the instructions.

### Interrupt latency, the inversion shape, and the windowed and FP cases

One command builds every image of this stage, each at its own keys, with a
`SHA256SUMS` file beside them:

```
SAWLANG_ROOT=/path/to/sawlang python3 tools/sos_runner.py --board esp32s3 \
    --emit-set l0 --out-dir DIR
```

`L0_IMAGES` in `tools/sos_runner.py` is the list. Write each image as
step 3 does (`write-flash 0x0 DIR/NAME.bin`) and capture it as step 4 does.
Every image halts in place after its last line, `SOS-S3: halt pass`. Nothing
in any of them asserts a time: the emulator runs the same programs to the same
lines with its own numbers.

**`irq_latency`**, built at `pll240` and `qio80` (`tests/irq-latency`,
`tests/irq-latency-spin`). The line is timer group 1's timer 0, a level
interrupt on matrix source 53, ESP-IDF v5.4.1's `ETS_TG1_T0_LEVEL_INTR_SOURCE`
(arming the alarm with sources 49 to 55 bound on the emulator fires 53 alone).
The program sets `TIMG_REGCLK_REG` (+0xFC) bit 31, `TIMG_CLK_EN`, so the
group's registers answer. Its counter runs from the crystal (40 MHz) through a
divider of two, so a tick is 50 ns at any CPU clock, and the alarm is a point
on a clock the CPU does not drive. A thread L of root's at `Rt2` is bound to the
line. A thread S of a child process spins at `Rt0` on a word it shares with
root and makes no call while it spins. The group is brought up in the order
ESP-IDF's GPTimer takes (each step cites its file and line in
`tests/irq-latency/src/main.saw`). The first line holds the counter to the
kernel's clock, which is SYSTIMER's and is proven on the part:

```
SOS irqlat: line 53 bound; the counter reads A then B: N ticks in T ns, R per ms against 20000 expected: counter ok
```

`R` must be within 10% of 20000, and then the line ends `counter ok`; any
other rate ends `counter WRONG rate`, and no `ns` below it means anything.
(The emulator prints a rate near 20000 when its host is idle; it is not
asserted, since both clocks follow host time.)

*What one fire measures.* `ticks` runs from the counter reaching the alarm to
the counter L reads once it has run in user mode after its wait returned: the
line's assertion, the trap, the kernel's claim and delivery, the wake, the
switch from S to L and the return from the wait. `ns` is `ticks` times 50, and
is as coarse as one tick. `kernel_ns` is `Interrupt.latency`'s record for that
fire, read after each one so that it is that fire's alone: the kernel's claim
to the first return to user mode of the thread the fire was delivered to. It
leaves out the hardware's part and L's own reads, so it is the smaller of the
two. `record_fires` is the record's count and is 1 on every line.

*The two rounds.* Each makes up to 64 attempts and stops at 16 fires that
found S spinning and the counter at or past the alarm (`measured=1`). A fire
that came before S had begun to spin (the first of a round, usually) prints
`measured=0` and is left out of the figures. A fire that finds the counter
short of the alarm is not that alarm's (the line still asserted after the
ack, or raised early): it is counted in `behind`, waited past with the alarm
still armed, and never folded into a zero; a nonzero `behind` on the part says
the group raises the line when it should not.

- `free`: L wakes S, arms the alarm 300 us ahead and parks, so the fire
  arrives at L with S the running thread and nothing of root's ready.
- `held`: H, a thread of root's at `High`, enters its section and wakes S,
  which preempts it (the section holds back no other process), and S spins.
  The fire readies L, a sibling of H, and the scheduler runs H in L's place
  until H leaves (`section_displaces`, spec section 7). H does 2000 turns of a
  loop, then leaves, and L runs. `displaced=1` on a fire says H had finished
  its loop's work when L ran, which is the section holding L back; the round's
  `displaced=` count is 16 of 16 on the emulator, and a lower count on the
  part would mean the section did not hold. The `held section` lines give
  each of H's loops: `total` from its enter to its leave, which includes the
  wait for the fire and S's spin, and `after` from the return of its signal
  (that is, from when H got the processor back after S and L's wake) to its
  leave: H's own remainder.

Expected, after the ROM's lines, with the numbers the machine's (16 `fire`
lines of each round, one more for each fire left out):

```
SOS M1: kernel up on xtensa (ESP32-S3)
SOS: root image ok segments=0x... entry=<code address> prio=0x...
SOS: boot regions=0x00000004
SOS: console handover
SOS irqlat: line 53 bound; the counter reads A then B: ... counter ok
SOS irqlat: attempt 0 armed alarm=... now=... config=... ena=1
SOS irqlat: attempt 0 past now=... raw=1 st=1 config=...
SOS irqlat: attempt 0 woke now=... raw=1 st=1
SOS irqlat: attempt 0 cleared raw=0 st=0
... (the same for attempts 1 and 2)
SOS irqlat: free fire 0 ticks=... ns=... kernel_ns=... record_fires=1 measured=0 behind=0 displaced=0
...
SOS irqlat: free attempts=17 valid=16 invalid=1 behind=0 displaced=0
SOS irqlat: free ticks min=... median=... worst=...
SOS irqlat: free ns min=... median=... worst=...
SOS irqlat: free kernel_ns min=... median=... worst=...
SOS irqlat: held fire 0 ticks=... measured=1 behind=0 displaced=1
...
SOS irqlat: held attempts=16 valid=16 invalid=0 behind=0 displaced=16
SOS irqlat: held ticks min=... median=... worst=...
SOS irqlat: held ns min=... median=... worst=...
SOS irqlat: held kernel_ns min=... median=... worst=...
SOS irqlat: held section 0 total_ticks=... total_ns=... after_ticks=... after_ns=...
...
SOS irqlat: spinner ended status=196617
SOS irqlat: stale latches=...
SOS irqlat: reads out of order=...
SOS irqlat: done
SOS-S3: halt pass
```

The `attempt` lines trace the `free` round's first three attempts: the alarm
as armed, the group's raw and masked interrupt once the counter is 100 us
past it, and the status as L wakes and after its clear. `stale latches` counts
the counter reads that came back equal to the one before and were latched
again (`ticks_now`); a count near the number of reads means the latch is not
taking at all. `reads out of order` counts the pairs of counter reads that
came back with the later below the earlier, which a loaded host can cause
under the emulator; such a pair is recorded as 0 rather than stopping the
program.

Send the whole capture. Read it as the figures the radio's decision rests on:
the `free` worst `ns` is the delivery of a line to a thread above a spinning
process, the `held` worst adds H's remainder, and a worst over about 200 us at
240 MHz puts the trap path's work before the Wi-Fi scan. The first fire of a
round may stand far above the rest; the median and the worst of the rest are
the figures. Run it at least twice.

**The windowed and floating-point cases** (`windowed_process`,
`windowed_alloca`, `windowed_saw_threads`, `windowed_saw_fault`,
`windowed_spill_fault12`, `windowed_fill_fault12`, `s3_fp_threads`,
`s3_fp_leak`, `s3_fp_cpenable_cleared`) are built at the ROM's keys, so a
first run of them on the part is not mixed with a clock switch. No windowed or
floating-point case has run on the part before. Each is the emulator's case
for the hardware path named, and its expected text is the case's `expect_out`
in `tools/sos_runner.py`, ending in `SOS-S3: halt pass`; a kernel fault line
where the case expects none names what the part did differently.

- `windowed_process`: a windowed C root (`ABI.md` section 7d): window overflow
  and underflow at each call size 40 frames deep, a system call from 30 frames
  deep, `movsp` under a call8 caller, and two threads preempted by the tick
  mid-chain and between a call and its callee's `entry`.
- `windowed_alloca`: the Alloca exception in a first frame and under call4,
  call8 and call12 callers.
- `windowed_saw_threads`: windowed Saw, a chain of 100 frames with a system
  call from its bottom and two threads 64 frames down crossing by tick.
- `windowed_saw_fault`: a load fault taken 64 frames down in a windowed child,
  ended as that process's own while its call0 root goes on.
- `windowed_spill_fault12`, `windowed_fill_fault12`: a window spill and a fill
  to an address that takes no store or load, through the call12 handlers,
  which move the window furthest. The call4 and call8 handlers have the same
  shape and are left to the emulator.
- `s3_fp_threads`: the first-use trap and each thread's own FP state across
  tick switches.
- `s3_fp_leak`: a second process's first FP use sees zeros, not the first's
  registers.
- `s3_fp_cpenable_cleared`: a thread that clears CPENABLE itself runs on with
  its own values.

### If you see X, it means Y

| you see | it means |
|---|---|
| nothing at all, not even `ESP-ROM:` | the wrong port (try the other `/dev/cu.*`), the wrong baud (it is 115200), the monitor holding the chip in reset (keep `--dtr 0 --rts 0`), or a board whose UART0 is not on this USB port. Press RST with the monitor open. |
| `ESP-ROM:` and the `rst:` line, then nothing | the ROM did not enter the image, or the image stopped before its first line. Check step 1, then confirm the flash holds the image: `python3 -m esptool --chip esp32s3 --port PORT verify-flash 0x0 .build/sos-boot.bin`. |
| the banner over and over, the `rst:` line naming `TG0WDT_SYS_RST`, `RTCWDT_RTC_RST`, `RTCWDT_SYS_RST`, `SUPER_WDT_RST` or another `…WDT…` reset | a watchdog reset the chip: the disable in `_start` did not take. Send the `rst:` line. |
| `invalid header: 0xffffffff` | the ROM looked for an esptool image instead of direct-booting: one of step 1's eFuses forbids direct boot. |
| `invalid header:` with another value | the flash at 0x0 holds something other than our image; write it again at 0x0. |
| `Direct boot returned` | the kernel's entry returned to the ROM: a kernel bug. Send everything. |
| `boot:0x… (DOWNLOAD(USB/UART0))` or `waiting for download` | the chip is in download mode: release BOOT and press RST. |
| `SOS-S3: kernel fault vector=… exccause=… epc1=… excvaddr=…` | the kernel trapped. Send the line exactly; `exccause=0x00000003` is an access width or bus the address does not take, and `excvaddr` is the address (in 0x42… the instruction window, which takes no byte load). |
| a `kernel fault` line cut short | the fault printer gave up waiting for room in the UART's FIFO (`sink.c`'s `kernel_fault`). No emulator case can show that wait, since the emulator's FIFO is never full, and nothing in the runner checks the printer's code; a board run is its evidence, and on the rev v0.2 board a fault line arrived whole. |
| garbage characters | a baud mismatch: the monitor is not at 115200, or this part's UART clock differs from what the ROM's divisor assumes. Run the monitor without `--raw` and with `--encoding hexlify`, and send the bytes. |
