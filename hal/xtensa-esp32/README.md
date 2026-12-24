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
kernel/clock.c     the PLL keys' switch, from IRAM
kernel/hot.txt     this HAL's part of the kernel's hot path
keys/clock-*       `e32clock`, the CPU clock key, and the timer's rates:
                   `rom`, `pll80`, `pll160`, `pll240`, and the harness keys
                   that cut the comparator's lead (`test-*`)
keys/clock-common  `e32clockkit`, what the keys that write share
keys/console-*     `e32console`, the console key
ABI.md             boot, flash, memory, console, interrupts, timer
```

## Running

```
make sos-smoke-esp32                       # every case tests/cases/ has for it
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
- **The clock.** 80 MHz on the BBPLL by default; a PLL key switches the CPU in
  `clock_init` through the BBPLL as ESP-IDF does, and prints a line before the
  banner. The `rom` key keeps the crystal (`ABI.md` §1c).
- **Entropy.** At a PLL key, the default among them, the kernel seeds through
  the SAR ADC and I2S0 window ESP-IDF's bootloader opens; at the crystal
  clock there is no source and the kernel boots unseeded (`ABI.md` §1d and
  §1e).
- **Memory.** 104 KiB for the kernel and 216 KiB for processes: root's 96,
  one child's 64 and the pool's 56 (`ABI.md` §3). The board's
  `[limits.default]` is four processes and four Waiters, the one value to
  raise for an image that needs more, within what the kernel range holds.
- **Devices.** UART0, the console, and timer group 1, which the kernel does
  not use and the stock root's probe takes whole.

## What is not here

The APP CPU (it is held in reset), a PSRAM, and a flash key: the header's mode
and speed set how the ROM reads the flash, and no kernel code switches it. The
default clock key is `pll80`; `rom` (the crystal), `pll160` and `pll240` are
chosen by an image's `[keys]` or by `--clock`; board stage E10 ran the PLL keys
on the part.

## First run on a board

The board stages below put this tree's images on an ESP32 DevKit with a
4 MiB flash, one stage at a time, and read what the part does where the
emulator cannot say: that the ROM loads the image, that the stub's flash map
holds, what each bus refuses, how the flash cache and the flash's clock
behave, and that the console loses no byte. `ABI.md` marks each claim a stage
settles as unverified until it has run. Each step reads the board or writes
one of our images to its flash and nothing else: **no command here writes an
eFuse, erases the chip or writes a flash status register**, and the only
write is `write-flash` of one of our images, which a later write of any other
firmware, or of the backup, replaces.

### Where the image goes

The ROM reads an esptool image from flash 0x1000. A board image is that image
and everything the windows read, as one file that begins at flash 0x1000:

- its first byte is 0xE9, the esptool header's magic, and its header names
  the chip (0), the flash mode (DIO), the flash's size and speed (4 MiB,
  40 MHz) and the entry address;
- the kernel's code, root's and each child's image and the read-only data
  follow at their flash offsets, which the link script fixes (`ABI.md` §2c):
  0x4_0000, 0x10_0000, 0x18_0000 and 0x20_0000. The stub maps flash 0 at the
  base of both windows, so the file's byte at offset `o - 0x1000` is flash
  offset `o`, at 0x400D_0000 + `o` and at 0x3F40_0000 + `o`;
- the gaps between them are 0xFF, as erased flash reads, and the file ends at
  the last byte placed, a little over 2 MiB.

So the file is written at **0x1000**, never at 0x0: an image that began at
flash 0 and was written at 0x1000 would put every window offset 0x1000 too
high. `--emit-flash` prints the file's size, its SHA-256 and the `write-flash`
line with the offset; check the first byte with `xxd -l 16 FILE`, which must
show `e9` first. Nothing below 0x1000 is written, so the flash's first 4 KiB
stays as it was.

### What you need

- An ESP32 DevKit with a USB-to-UART bridge, and its port: the kernel prints
  on UART0, which the bridge carries, at 115200 8N1. On macOS the port is
  `/dev/cu.*` or `/dev/tty.*`; list them before and after plugging the board
  in. `PORT` below stands for it.
- Python 3 with esptool, which brings pyserial along:

  ```
  python3 -m venv ~/sos-esptool
  ~/sos-esptool/bin/python -m pip install esptool
  source ~/sos-esptool/bin/activate
  ```

  The commands below are esptool 5's spelling (`write-flash`, `read-mem`,
  `read-flash`); esptool 4 spells them with underscores.
- Most boards enter the ROM's download mode by themselves when esptool
  connects. If esptool cannot connect, hold BOOT, press and release EN, then
  release BOOT, and run the command again.

### E0. Read-only: can the ROM boot a plain image?

Back up the whole flash first, and keep the file: it is the way back.

```
python3 -m esptool --chip esp32 --port PORT flash-id
python3 -m esptool --chip esp32 --port PORT read-flash 0x0 0x400000 \
    esp32-backup.bin
python3 -m esptool --chip esp32 --port PORT read-flash 0x1000 0x20 \
    esp32-header.bin
xxd esp32-header.bin
for a in 0x3ff5a000 0x3ff5a004 0x3ff5a008 0x3ff5a00c 0x3ff5a010 \
         0x3ff5a014 0x3ff5a018; do
    python3 -m esptool --chip esp32 --port PORT read-mem $a
done
```

`flash-id` names the chip revision, the flash's manufacturer and its size.
`read-flash 0x1000 0x20` shows the header of what is there now: byte 0, the
magic 0xE9; byte 2, the flash mode; byte 3, size and speed (0x20 is 4 MiB at
40 MHz). The words are eFuse block 0's seven read registers
(`EFUSE_BLK0_RDATA0` to `RDATA6`), read as memory: espefuse may not run on
every setup, and `read-mem` needs nothing else. By ESP-IDF's
`soc/esp32/register/soc/efuse_reg.h`, a plain image boots only if:

| word | bits | field | must read |
|---|---|---|---|
| RDATA0 | 26:20 | `FLASH_CRYPT_CNT` | 0 (an odd number of 1 bits is flash encryption on, and the ROM would read our image as ciphertext: stop here) |
| RDATA0 | 27 | `UART_DOWNLOAD_DIS` | 0 (esptool is connected, so it is) |
| RDATA6 | 4 | `ABS_DONE_0`, secure boot v1 | 0 (set, and the ROM accepts only signed images: stop here) |
| RDATA6 | 5 | `ABS_DONE_1`, secure boot v2 | 0 (the same) |
| RDATA6 | 6 | `JTAG_DISABLE` | for the record |

Send the output of every command above.

### Build the images (the machine with this tree)

```
SAWLANG_ROOT=/path/to/sawlang python3 tools/sos_runner.py --board esp32 \
    --emit-flash boot --clock rom --out .build/e1-boot.bin
```

and the same with each stage's case name. Each image is the smoke case's, linked
without the emulator's exit (its stops end in a quiet loop instead).
`--emit-flash` takes `--clock`, `--console`, `--prof` and `--hot` as the S3's
does, with the values this board has: `rom`, `pll80`, `pll160` or `pll240` for
`--clock` and `rom` for `--console`, `off`, `stamps` or `spurious` (the claim's
report, ABI.md §5d) for `--prof`, and for `--hot` the default (`all`), `none`,
`core` or groups joined by `-`. A clock key only moves the CPU in an image whose
kernel calls `clock_init`, as the shipping kernel (`boot`) and `console_burst`
do. It has no `--flash`: the header sets how the ROM reads the flash and no
kernel code changes it, so the runner refuses the option by name.

### Write and watch

```
python3 -m esptool --chip esp32 --port PORT write-flash 0x1000 FILE
python3 -m serial.tools.miniterm --raw --dtr 0 --rts 0 PORT 115200
```

esptool resets the board into the new image when it finishes; press EN to see
the boot from the start. `--dtr 0 --rts 0` keeps the auto-reset lines
released, which would otherwise hold the chip in reset. Ctrl-] quits. Copy
everything from the first `ets` line on.

The ROM's lines come first: `rst:0x1 (POWERON_RESET),boot:0x13
(SPI_FAST_FLASH_BOOT)` (the boot value follows the strapping pins), `mode:DIO,
clock div:2`, a `load:` line for each RAM segment (`load:0x40080000` the vectors
and the stub, `load:0x3ffb0000` the kernel's data) and `entry 0x4008...`; the
lengths and the entry address differ from image to image. An image that halts
leaves its last line the last line: the board does not reset until EN is
pressed, which repeats the same text. A `SOS-E32: kernel fault` line, `SOS-E32:
flash map failed`, or the ROM's first line again a few seconds in (a watchdog
reset) is a finding, and the full text is what to send.

### The stages

Each image is built at its case's own build keys: pass no `--clock`,
`--console`, `--prof` or `--hot` unless a stage says so (`timer_far` and
`timer_rates` are at the harness clock key `test-far`, which `--clock` would
replace; their PLL forms are cases of their own, `timer_far_pll80` and so on,
which E10 builds). A case that states no clock key is at `pll80`. Each stage
needs the one before it to have worked. Each writes with `write-flash 0x1000
FILE` and the transcripts below are what the emulator prints, which the part's
must match unless a stage says what it settles.

**E1. `boot` and `mmu_map`:** the ROM loads the segment at 0x4008_0000, the
stub maps the flash for both CPUs, both watchdogs stay quiet, and the banner
prints at 115200. E1 is built at the crystal, `--clock rom`, so a first run
on a part reads the loader and the map before anything switches the PLL (E10
switches it):

```
python3 tools/sos_runner.py --board esp32 --emit-flash boot --clock rom \
    --out .build/e1-boot.bin
```

Expected after the ROM's lines (at the crystal there is no entropy source, so
the kernel boots unseeded):

```
SOS M1: kernel up on xtensa (ESP32)
SOS: random unseeded: no source
SOS: bad root image: no root image appended (0x00000000)
SOS-E32: halt fail code=0x00000004
```

The kernel running at all shows the instruction window: its code executes in
place from it, and its strings are read through the data window. Leave the board
120 seconds with no reset: the ROM's flash boot enables both the TIMG0 and the
RTC watchdog (ESP-IDF's `bootloader_config_wdt`), and the stub turns both off,
so neither may reset it. Then `--emit-flash mmu_map --out .build/e1-mmu.bin`:

```
SOS mmu: begin
SOS mmu: PRO table holds both windows
SOS mmu: APP table holds both windows
SOS-E32: halt pass
```

**E2. `timer_tick`, `timer_far`, `umode_syscall`, `external_irq`:** CCOMPARE0's
tick through `waiti`, a deadline farther than the comparator's lead, the user
vector, and UART0's line through the interrupt matrix. Each ends `SOS-E32:
halt pass`:

- `timer_tick`: `SOS M2: timer bring-up on xtensa (ESP32)`, `SOS M2: timer
  armed`, `SOS M2: entering U-mode`, `SOS: console handover`, then four `SOS:
  timer tick 0x0000000N at 0x...` lines, N from 1 to 4.
- `timer_far`: `SOS far: begin`, then lines of numbers for a reader (the
  deadline in counts, the cycles the arming took, whether the deadline was due
  before the first wait, the early takes, the idle wakes, and the cycles and
  counts the wait took), and at the end `SOS far: early interrupts delivered
  nothing`. It is built at its own clock key, `test-far`, which caps the
  comparator's lead at 1,024 cycles and writes no register: never pass
  `--clock` to it. On the emulator it needs the instruction-counted clock the
  smoke gives it; on the part it runs on real time and passes (`ABI.md`
  section 7).
- `timer_rates`, the diagnostic for it, built at `test-far` too: the key's
  numbers, CCOUNT's and TIMG0's counts over a fixed spin of 20 million
  cycles and their ratio (`cycles per 1000 counts=2000` if the key's 2:1
  holds), then six attempts that arm a far deadline and poll INTERRUPT's bit 6,
  each printing the cycles the arming took and the cycles and counts to the
  bit. Before the attempts it times the pieces of the arming, each four times
  (the first with its flash code cold): a read of the clock, the T0UPDATE
  handshake with its polls, `ns_to_counts`' division, `lead_cycles` and one
  `arm`, each printed as CCOUNT cycles and TIMG0 counts. It ends `SOS-E32:
  halt pass`.
- `timer_arm_stamps`, built at `test-far` with `--prof stamps` (its own case
  key): the HAL's own `timer_set_deadline_ns`, six calls, each printing the
  CCOUNT cycles between the stages of the call (`counts`, `now`, `lead`,
  `arm`, `exit`, `total`) and the TIMG0 counts across it. It then checks that
  the warm call's `counts` stage is under 2,000 cycles and ends `SOS-E32:
  halt pass`. The first call's flash code is cold. `timer_counts` is its
  neighbour that needs no board: the HAL's rounding of a deadline to counts
  against the 64-bit division.
- `umode_syscall`: `SOS M1: entering U-mode`, `SOS: console handover`,
  `SOS-U`.
- `external_irq`: `SOS M2: interrupt controller bring-up on xtensa (ESP32)`,
  `SOS M2: raised external irq 0x00000022`, `SOS M2: entering U-mode`,
  `SOS: console handover`, `SOS: external irq 0x00000022`.

**E3. `root_server_boot`, `image_held`:** processes in place from their flash
slots, with their read-only data through the data window.

- `root_server_boot`: the banner, `SOS: root image ok`, `SOS: console
  handover`, `SOS root: hello from U-mode via a System op`, `SOS root: boot
  handle 1`, `SOS-E32: halt pass`.
- `image_held`: root launches a child twice from its slot: `SOS imageheld:
  launched from the image, its handle released`, `SOS-H`, `SOS: process
  exit: code=0x00000048`, `SOS imageheld: the child exited from its image`,
  the same again, `SOS imageheld: done`, `SOS-E32: halt pass`.

**E4. `bus_probe`:** which accesses each bus refuses, each step named before
it is made and the probe carrying on past a refusal.

```
python3 tools/sos_runner.py --board esp32 --emit-flash bus_probe \
    --out .build/e4-bus.bin
```

The steps print `SOS probe: NAME at ADDR` and then `SOS probe: ok VALUE` or
`SOS probe: refused cause=0x... vaddr=0x...`. The part (`ABI.md` section 7)
refuses, with cause 3, byte and halfword loads and stores to IRAM (0x4009_F000
+ 1 or 2), halfword and byte loads of the instruction window (0x4011_0000),
and word and byte stores to the data window (0x3F70_0000); it allows word
accesses to IRAM, a word load of the instruction window, loads of every width
from the data window (0x3F60_0000), and every width and an unaligned word
load in DRAM. The emulator allows every access to IRAM and the instruction
window and refuses a store to the data window with cause 0xf. The transcript
ends `SOS probe: done`, `SOS-E32: halt pass`; a `SOS-E32: kernel fault` line
in the middle is a trap outside an armed access.

**E5. `cache_probe`:** the flash cache's line length and ways, by loads of
the data window, each timed with CCOUNT and with TIMG0's counter (a data
load timed this way reads the same CCOUNT cycles for a fill as for a hit on
this part).

```
python3 tools/sos_runner.py --board esp32 --emit-flash cache_probe \
    --out .build/e5-cache.bin
```

It prints `PRO_CACHE_CTRL` and `PRO_CACHE_CTRL1` as the stub leaves them,
the cycles and TIMG0 counts a hit and a line fill cost, the first sixteen
loads of a cold sweep raw (`cycles/counts`), the byte offsets of the slow loads,
`line bytes=`, one row of second-pass misses for each stride from 1 KiB to 32
KiB over counts 1 to 9, and `ways=` and `way size bytes=`. The part read 5
cycles for a hit and for a fill alike, and 19 counts against 176; 32-byte lines,
2 ways of 16 KiB. A replacement policy that is not least-recently-used shows as
partial rows. The emulator has no cache: every load reads as a hit and the rows
are zeros.

**E6. `flash_clock`:** what the ROM left SPI0 at, and a line fill timed.

```
python3 tools/sos_runner.py --board esp32 --emit-flash flash_clock \
    --out .build/e6-fclock.bin
```

It prints APB's rate and a CPU cycle's length under the `rom` clock key, each
of SPI0's and SPI1's `CTRL`, `CTRL2`, `CLOCK`, `USER`, `USER1` and `USER2`
words with `CLOCK` decoded into the flash's clock, the cycles and
nanoseconds of one cold line against a hit, and of a cold stretch of 4096
bytes read word by word, each in CCOUNT cycles and in TIMG0 counts. The
part's SPI0 `CLOCK` reads 0x0000_1001: the ROM's `clock div:2` at a 40 MHz APB,
20 MHz. The emulator models neither the cache nor SPI0's clock register.

**E7. `ipc_profile`** at `--hot none`, `core` and `all`: what IRAM buys an IPC
round trip, as the cycle counts of each stage of 37 calls. A data load's
fill adds no CCOUNT cycles on this part (E5), so these cycle counts leave out
the stalls of data read through the cache; TIMG0 counts include them.

```
for h in none core all; do
    python3 tools/sos_runner.py --board esp32 --emit-flash ipc_profile \
        --hot $h --out .build/e7-ipc-$h.bin
done
```

Each prints `SOS ipcprof: calls=37`, the table of stages, `SOS prof:
trips=36` and the stamp table, and ends `SOS-E32: halt pass`. The numbers are
the part's and nothing asserts them.

**E8. The entropy source** (verified on the part with the default clock key).
At the `rom` clock key this board has no hardware source (its feed needs the
PLL), and at a PLL key the kernel opens ESP-IDF's SAR ADC and I2S0 window for
the boot's seed (`ABI.md` §1d and §1e). Six images, each written and captured
as E1's:

```
for spec in "random_api pll80" "random_api rom" "entropy_probe pll80" \
            "entropy_probe rom" "random_boots_differ pll80" \
            "random_unseeded_rom rom"; do
    set -- $spec
    python3 tools/sos_runner.py --board esp32 --emit-flash $1 --clock $2 \
        --out .build/e8-$1-$2.bin
done
```

- `random_api` at `pll80` and at `rom`: the clock line of E10 first at
  `pll80`, then `SOS randomapi:` lines and `SOS-E32: halt pass`, the same at
  both. The kernel is a harness that never reads the source, so the stage shows
  that the API behaves on the part at each key, as it does on the emulator.
- `entropy_probe` at `pll80` is the window raw: `SOS entropy: init=1`, the
  five words found before the first write (`wifi_clk_en`, `perip_clk_en`,
  `perip_rst_en`, `test_mux`, `saradc_ctrl`), sixteen `sample N: credit=4
  fresh=1 word=0x...` lines, `paced=1`, `window open i2s0_clk=1`, `window
  closed i2s0_clk=0`, `closed: credit=0 fresh=0`, `clock words unchanged=1` and
  `halt pass`. What the part must show:
  - `paced=1`, `i2s0_clk=1` then `0` and `clock words unchanged=1`: a `0`
    where a `1` is wanted, or the reverse, is a finding (the emulator keeps
    none of the window's registers and prints `0` for both clock gates);
  - the sixteen words are the register's, and are different from one another
    and from the emulator's. The ESP32's register reads the pseudo-random
    generator whether or not the window is open, so the words alone do not
    show that the window feeds it; they must at least not repeat or stick, a
    run of equal words is a finding. The words found first say what the ROM
    left: `perip_clk_en` with bit 4 clear and `perip_rst_en` with bit 4 clear
    mean I2S0 was neither clocked nor in reset.
- `entropy_probe` at `rom`: `init=0`, the same five words, `no window: words
  unchanged=1`, `clock words unchanged=1` and `halt pass`; no sample.
- `random_boots_differ` at `pll80`, the default key: the shipping kernel's boot,
  seeded through the window: the clock line, the banner, no `SOS: random
  unseeded` line, a `draw:` line of 32 hex digits, `SOS randomdraw: done`. Press
  EN and capture again: the `draw:` line must differ from the first boot's. A
  line `SOS: random unseeded: ...` would say the seed failed.
- `random_unseeded_rom`: the banner, `SOS: random unseeded: no source` and
  `SOS randomdraw: the fill answered 15`.

The seed takes about 4 ms (64 words at the 64 us pace), which no line shows.
Whether 4 bits a word is a fair credit cannot be settled on a conditioned
register; a run of `entropy_probe` that prints the same word twice in a row
would say the window is not feeding the register.

**E9. `console_burst`:** that the AHB FIFO alias loses no byte.

```
python3 tools/sos_runner.py --board esp32 --emit-flash console_burst \
    --out .build/e9-burst.bin
```

The image prints `SOS burst: begin`, 128 lines `SOS burst: NNN
0123456789abcdef` of 32 bytes each, and `SOS burst: done bytes=4096`. Write it,
start this capture, then press EN:

```
python3 - PORT <<'PY'
import sys, serial
s = serial.Serial()
s.port, s.baudrate, s.timeout = sys.argv[1], 115200, 30
s.dtr = s.rts = False
s.open()
buf = b""
while b"SOS burst: done" not in buf:
    chunk = s.read(s.in_waiting or 1)
    if not chunk:
        break
    buf += chunk
head = b"SOS burst: begin\n"
body = buf[buf.index(head) + len(head):buf.index(b"SOS burst: done")]
want = b"".join(b"SOS burst: %03d 0123456789abcdef\n" % i for i in range(128))
print(len(body), "bytes between begin and done; want 4096")
print("every line intact:", body == want)
PY
```

Both lines must read as wanted. A short count or a skipped number is a byte
the alias lost.

**E10. The PLL clock keys:** that the
BBPLL comes up, the CPU runs at the key's speed with the console still at
115200, TIMG0 counts 20 MHz at its prescaler of 4, and the timer's cases hold
at the key's ratio of CCOUNT to TIMG0's counter (`ABI.md` §1c has the sequence
each key makes, the registers and where each is read). A key's image prints
the key's line before the banner and then runs as its case does. Run
`pll80` first, and each key only once the one before it has worked: the first
line after the ROM's shows whether the switch and the console's divisor are
right at all. A capture that stops after the ROM's lines (a hang in the
switch), or whose console is garbled from the line on (the divisor is wrong for
the APB the part has), is the finding: send it as it is, and write
`--emit-flash boot --clock rom` to go back to the crystal.

```
for k in pll80 pll160 pll240; do
    python3 tools/sos_runner.py --board esp32 --emit-flash boot --clock $k \
        --out .build/e10-boot-$k.bin
    python3 tools/sos_runner.py --board esp32 --emit-flash timer_tick_$k \
        --out .build/e10-tick-$k.bin
    python3 tools/sos_runner.py --board esp32 --emit-flash timer_rates_$k \
        --out .build/e10-rates-$k.bin
    python3 tools/sos_runner.py --board esp32 --emit-flash timer_far_$k \
        --out .build/e10-far-$k.bin
    python3 tools/sos_runner.py --board esp32 --emit-flash console_burst \
        --clock $k --out .build/e10-burst-$k.bin
done
```

For each key, write each image in turn and read its capture:

- `boot`: after the ROM's lines, the key's line, then the E1 banner and stop.
  The line is `SOS-E32: clock pll80 clk_conf=A->B cpu_per=C->D options0=E->F
  dig_dbias=G->H clkdiv=I->J bbpll lref=0x00 div=0x20 dcur=0xc6 lock=0x..
  cal=0x.. cycles_per_1000_counts=4000` on one line. On the part, at every
  key, `A` is 0x00003210 and `B` 0x08003210 (`SOC_CLK_SEL` 1); `D` is 0, 1 or 2;
  `options0` reads 0x1c492000 before and after; `dig_dbias` is 4 to 4 at `pll80`
  and `pll160` and 4 to 7 at `pll240` (this part's `VOL_LEVEL_HP_INV` is 0);
  `clkdiv` is 0x0030015b to 0x007002b6; `bbpll` reads `div=0x20` at `pll80` and
  `pll160` and `div=0x1c` at `pll240`, `dcur=0xc6`, `lock=0x01` and `cal=0x00`;
  `cycles_per_1000_counts` is 3999, 8000 and 12000 (the emulator prints zeros
  for the registers it does not model and 4000, 8000 and 12000). A line `not
  taken` instead says why the boot stopped.
- `timer_tick_pllN`: the key's line, then E2's `timer_tick` lines: `SOS M2:
  timer bring-up on xtensa (ESP32)`, `timer armed`, `entering U-mode`, the
  handover, four ticks, `SOS-E32: halt pass`.
- `timer_rates_pllN`: the key's line, then E2's `timer_rates` lines at the
  key. `cycles per 1000 counts` is the key's 4000, 8000 or 12000, and `key
  divider=4 ns per count=50 cycles per count=` 4, 8 or 12, `max lead=` 2048,
  4096 or 6144. The arming span's cycles (E2: about 4,500 warm at 40 MHz, about
  500 of them the kernel's call) and
  the cycles from the write to the pending bit are the part's, to be read
  against the key's rate.
- `timer_far_pllN`: the key's line, then `SOS far: begin`, the lines of
  numbers (the deadline is 80,000 counts, 4 ms, whatever the key; `first
  lead cycles` is 2048, 4096 or 6144) and `SOS far: early interrupts delivered
  nothing`, `halt pass`. The arming call must stay far inside the 4 ms: it is
  `arming took cycles=` against 320,000, 640,000 or 960,000.
- `console_burst`: as E9 at the key's console, with the capture script of E9
  at 115200. Both lines must read as wanted: the divisor of the 80 MHz APB
  carries the burst without loss.

### Restoring the flash

```
python3 -m esptool --chip esp32 --port PORT write-flash 0x0 esp32-backup.bin
```

writes the 4 MiB that E0 read back whole, from flash 0. It replaces whatever
any stage wrote, our images' gaps included, and returns the board to what it
shipped with.
