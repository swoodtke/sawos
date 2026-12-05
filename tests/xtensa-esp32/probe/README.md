# ESP32 boot probes

Hand-written images that boot under Espressif's `-machine esp32` and print what
the mask ROM and the emulator do, before any ESP32 kernel exists to rely on.
They are not cases of the suite: nothing runs them in a gate, and they
need Espressif's toolchain in `~/.espressif/tools` (esp-clang with its
`ld.lld`, and `qemu-xtensa`).

```
tests/xtensa-esp32/probe/run.sh all        # every probe below
tests/xtensa-esp32/probe/run.sh p2 t3m     # some of them
```

Each run builds in `.build/xtensa-esp32-probe/` (`OUT` moves it), boots under
the suite lock for at most 30 seconds, and writes the console to
`NAME.txt`. The `.txt` files here are reference transcripts. Counts of
cycles and polls differ from run to run, and a probe's lines do not.

Every probe is an esptool image of RAM segments at flash 0x1000, written by
its `mkimg*.py`, with the flash-resident parts of the ELF beside it. A probe
is windowed Xtensa that runs in the ROM's own call frame and prints
`name=0xVALUE` lines on UART0. Every literal and every table entry names a
global symbol: esp-clang 20.1.1's assembler resolves a reference to a local
label in a named section as the start of that section, so a probe that
names a local label reads or calls the wrong address, and nothing says so.

## P1: the ROM's loader and the hand-over

`probe.S` with `probe.ld` (IRAM at 0x4008_0400) and `probe0.ld` (IRAM at
0x4008_0000); `mkimg.py`. Transcripts `run1.txt` and `probe0.txt`.

Settled:
- The ROM loads an esptool image's RAM segments, whether the IRAM segment
  starts at 0x4008_0000 or 0x4008_0400, and enters the image's entry address
  with `callx8`.
- The registers at entry: `PS`, the stack, `VECBASE`, `ATOMCTL`, the
  watchdogs' state, the APP CPU held in reset, the cache on with IRAM1 and
  IROM0 masked, and every MMU entry empty.
- With the ROM's own routines (`Cache_Read_Disable`, `Cache_Flush`,
  `cache_flash_mmu_set`, `Cache_Read_Enable`) a stub maps flash: a function in
  IROM runs and a word in DROM reads. This probe maps flash 0xD_0000 at
  0x400D_0000, which is not the layout the port uses (P2's is).
- On the emulator TIMG0 counts at half of CCOUNT's rate after the ROM's
  divider of 2.

## P2: the port's flash map, both CPUs, and core 1

`probe2.S`, `probe2.ld`, `mkimg2.py`. Transcripts `p2.txt` and `p2b.txt`
(built `-DNO_APP_MAP`).

`mkimg2.py` is the layout the builder's esptool writer follows: a segment
linked in the IBUS window (0x400D_0000 up) is written at its address minus
0x400D_0000, one in the DBUS window (0x3F40_0000 up) at its address minus
0x3F40_0000, and any other segment goes in the esptool image.

Settled:
- Flash 0 maps at the base of both windows, in both CPUs' MMU tables: every
  entry reads back page for page, and one flash word reads the same through
  IBUS and through DBUS.
- A stub that opens both CPUs' buses and enables both caches lets core 1,
  started as ESP-IDF starts it, run IROM code and read DROM.
- Without the APP CPU's map and cache (`p2b`), core 1's first fetch from IROM
  is an illegal-instruction exception: the emulator models a cache and a map
  for each core.
- The probe's timer section agrees with T3: no TIMG alarm, level or
  reload, raises its status.

## T3: no TIMG alarm fires, and CCOMPARE0 does

`t3.S`, `t3.ld`, built with `mkimg.py`. Transcripts:
- `t3t0.txt`: TIMG0 timer 0 (`-DTB=0`), with a poll short enough to end soon
  after the alarm;
- `t3t1.txt`: timer 1 (`-DTB=0x24`);
- `t3lact.txt`: the group's LACT timer (`-DLACT`);
- `t3g1.txt`: TIMG1 timer 0 (`-DTIMGBASE=0x3FF60000`);
- `t3m.txt`: timer 0 polled through the device on every pass, for about
  half a second of counter time.

Settled: armed as ESP-IDF arms one (level and alarm enabled, no autoreload,
the alarm just ahead of a latched count), no timer of either group raises
`INT_RAW`, though the alarm and config words read back as written and the
counter passes the alarm. In the same runs a CCOMPARE0 set 1,024 cycles ahead
sets bit 6 of `INTERRUPT`. The port's tick and deadlines are therefore
CCOMPARE0's, and TIMG0 is the clock. `interrupt_sr` in the short polls
depends on how soon the poll ends; `t3m.txt` is the one that holds the
CCOMPARE0 result whatever the host's speed.

## probe2.elf

`probe2.elf` is `run.sh p2`'s ELF, stripped. The image builder's tests write
the image `mkimg2.py` writes from it and the builder's esptool writer's
(`tools/sosimage/tests/flash_esptool.saw`) and compare them byte for byte.
