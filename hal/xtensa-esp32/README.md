# hal/xtensa-esp32 — the ESP32 board HAL

The plain ESP32 (two LX6 cores, a 40 MHz crystal, 4 MiB of flash, no PSRAM) as
an SOS board: the call0 kernel on the `Flat` protection tier, on the PRO CPU
alone, booted from an esptool image with no second-stage bootloader. The core's
half, the vectors, the trap path, the trap frame, the FP state, the interrupt
matrix's routing, is `hal/xtensa-common`'s (`xtcore`); this directory is what is
the ESP32's. `ABI.md` is the contract with the machine and the probe or source
each fact comes from.

```
board.toml         the board's description, the file an image is built against
kernel/boot.S      the ROM's entry: watchdogs off, the flash mapped for both
                   CPUs, then the core's `_start`
kernel/esp32.ld    the link script: IRAM, DRAM, flash windows
kernel/lib.saw     the `hal` module: memory map, UART0, the interrupt matrix's
                   base and sources, the TIMG0 clock and CCOMPARE0 deadlines
kernel/sink.c      the fault report on UART0, CCOMPARE0's register
kernel/hot.txt     this HAL's part of the kernel's hot path
keys/clock-*       `e32clock`, the CPU clock key, and the timer's rates
keys/console-*     `e32console`, the console key
ABI.md             boot, flash, memory, console, interrupts, timer
```

## Running

```
make sos-smoke-esp32                       # E32_SMOKE
python3 tools/sos_runner.py --board esp32 --case boot,timer_tick
```

The smoke is `tools/sos_runner.py`'s `_xtensa_smoke`, the S3's machinery with
this board's profile and cases: it needs the same Espressif toolchain (QEMU
with the `esp32` machine, esp-clang and its `ld.lld`) and the image builder
writes the esptool image (`tools/sosimage`). Its cases are the S3's harness
kernels and gate cases, in this board's words, and none asserts a
host-time-dependent value. The emulator's flash is `-drive
file=IMAGE,if=mtd`; the image starts at flash 0 with erased flash up to
0x1000, then the esptool image.

## What differs from the S3

- **Boot.** The ROM loads RAM segments and calls the entry; there is no direct
  boot. The stub maps flash itself, for both CPUs, with the ROM's cache
  routines.
- **The timer.** TIMG0's counter is the clock and CCOMPARE0 (CPU interrupt 6)
  is the tick and every deadline: no TIMG alarm fires under the emulator.
- **IRAM.** It has no DRAM twin, so the hot path costs the kernel no DRAM, and
  takes word accesses only.
- **The instruction set.** The core has the double-precision assist's three
  user registers, which nothing saves, so the build turns the feature off and
  the runner holds every kernel and process image to it (`ABI.md` §3e).
- **Entropy.** None at the crystal clock: the kernel boots unseeded.
- **Memory.** 104 KiB for the kernel and 216 KiB for processes: root's 96,
  one child's 64 and the pool's 56 (`ABI.md` §3). The board's
  `[limits.default]` is four processes and four Waiters, the one value to
  raise for an image that needs more, within what the kernel range holds.
- **Devices.** UART0, the console, and timer group 1, which the kernel does
  not use and the stock root's probe takes whole.

## What is not here

The APP CPU (it is held in reset), the PLL clock keys, a PSRAM, and a flash
key: the header's mode and speed set how the ROM reads the flash, and no kernel
code switches it.
