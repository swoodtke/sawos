# Design: a source of randomness for SOS

Revision 2, Dec 3. A design only: nothing here is built until the owner and
the reviewer have read it. The owner's ruling (Nov 29) is that SOS provides a
randomness generator; this says which, where, how it is granted, and what
moves to it. The owner's rulings of Dec 3 are folded into §0 and the sections
they settle.

Markers. **[read F:L]** is taken from that file and those lines. Paths are
from the sawos root at `2f5db7ea` (main). `IDF/` is ESP-IDF tag v5.4.1;
`TRM` is the ESP32-S3 Technical Reference Manual, version 1.8, by its printed
page; `EQEMU/` is Espressif's QEMU fork, branch `esp-develop`; `ZK` is the
RISC-V ISA manual's `src/unpriv/zk.adoc` on `main` as fetched Dec 3; `LINUX`
is Linux v6.12's `drivers/char/random.c`; `RFC6056`, `RFC7693` and `RFC8439`
are the RFC Editor's text files; `$SAWLANG` is the pinned toolchain, sawlang
v0.24.7, `.toolchains/c7ee1e68...`. **[probed]** is something run under
`.leadwork/locked.sh`, and §1.5 says how. **UNVERIFIED** is neither.

The TRM marks are revision 1's reading of version 1.8; the copy fetched for
this revision could not be rendered here, and none of those marks is relied
on for a number a unit builds. Every other source was fetched into the
scratchpad's `rng/` (`idf/`, `trm/`, `qemusrc/`, `riscvspec/`, `rfc/`,
`linux/`); the probes of this revision and their output are in `rng2/probe/`.

## 0. The decisions, in one place

1. **The generator is the kernel's** (§2): one ChaCha20 generator with fast
   key erasure over a BLAKE2s entropy pool (owner, Dec 3). Its code is four
   modules of `sosrt` (`rt/common`), `sosrt.chacha`, `sosrt.blake2s`,
   `sosrt.drbg` and `sosrt.wipe`, hosted-tested where the runtime's heap
   already is; the kernel holds one `Drbg`.
2. **The kernel reads the board's source itself where the source is a
   register or an instruction** (§2.2), and the S3's one boot-time ADC
   window, which the spec's §6 is amended to say (§7, spec text): Zkr's
   `seed` CSR on riscv32 `virt` and the flat profile, arm64's `RNDRRS` on
   `virt`, `RNG_DATA_REG` on the ESP32-S3. A source that needs a transport
   (virtio-rng) would be a userspace driver feeding the pool, and none is
   built (§2.3).
3. **It is seeded before root's first instruction** by the shipping kernel
   on every gate board and on the S3. A harness kernel entry in `tests/`
   that does not call `random_init` is not seeded (§3.3), and the unseeded
   case is built on that.
4. **The gate machines' CPU models change** (§1.2, §1.3): riscv32 and the
   flat profile run `-cpu rv32,zkr=on`, and arm64 moves from `cortex-a53`,
   which has no `FEAT_RNG`, to `neoverse-v1` (owner, Dec 3).
5. **A board whose source fails at boot runs unseeded, with one console
   line, and draws answer `Unseeded`; nothing stops** (owner, Dec 3). It
   holds on every board: a riscv32 CPU without Zkr takes the seed read's
   illegal-instruction trap behind a vector of the probe's own, not
   `kernel_fault` [probed, P11]; arm64 reads `ID_AA64ISAR0_EL1` before it
   reads `RNDRRS` [probed, P12]; the C3 never executes the CSR (§1.4).
6. **On the S3 the HAL turns the entropy sources on** (§1.1): the RNG's
   clock gate; `RTC_CNTL_DIG_CLK8M_EN`, claimed by the kernel for the whole
   run; and the SAR ADC for the boot's seed only, ESP-IDF's bootloader
   sequence through the ROM's analog-bus routine (owner, Dec 3).
7. **A draw before the pool holds `SEED_BITS` (256) credited bits answers
   `SosStatus.Unseeded` and writes nothing** (§3.5). It is a retryable
   status: every draw also mixes one sample of the source, so a draw on a
   live source makes progress.
8. **The API is two System ops** (§4): `SystemOp.RandomFill(address, len)`
   on `SystemRight.Random`, up to `RANDOM_FILL_MAX` (256) bytes a call, and
   `SystemOp.EntropyAdd(address, len, credit)` on `SystemRight.EntropyAdd`.
9. **`random` is a System right every process gets by default, and is
   withholdable like any other** (owner, Dec 3; §4.3). Withholding it denies
   the kernel's generator on every board and hardware randomness only on
   riscv32's isolated tier (§4.3 says what each board lets a process read).
10. **`entropy-add` is root's**: no declaration or image may name it, and
    only a hand-written launcher gives it (§4.3). When a feeder is built its
    grant becomes an image's, as `console` is.
11. **No std seam exists** in sawlang v0.24.7's runtime ABI; the `sos`
    wrappers are the API, and a seam is requested of the sawlang lead
    (§4.5).
12. **`netsecret` is dropped and the network server draws its secret**
    (owner, Dec 3; §5): `svc-net` draws 32 bytes at start, retrying on
    `Unseeded`; half keys the TCP ISNs and half the server's draws (the DHCP
    xid, the DNS ids and the DNS source ports, which already come from
    those draws).
13. **Tests assert no random value** (§6): two boots of one image draw
    differently (the runner compares, nothing is expected), the unseeded
    and refusal paths run on a kernel entry that never samples, so every
    count is exact by construction, and the crypto is pinned by its RFCs'
    vectors, hosted.
14. **On the Flat tier any process can read and write the generator's
    state** (§3.7): on the flat profile and the S3 a fill's promises hold
    against remote parties only. That is the tier's disclaimer, stated.
15. **Every temporary that held key material is wiped with volatile stores**
    (§3.6): the ChaCha state and blocks, the extraction's seed and next key,
    the kernel's fill buffer and the `sos` wrapper's buffer.

## 1. The sources, per board

### 1.1 ESP32-S3: `RNG_DATA_REG`

**What the part has.** One read-only register, `RNG_DATA_REG` at
0x6003_507C, "Random number data" [read TRM p.921, §25.5; IDF/components/
soc/esp32s3/include/soc/wdev_reg.h:20]. The TRM calls it a true random number
generator fed by thermal noise and clock mismatch [read TRM p.920, §25.3]:

- **The SAR ADC or the high-speed ADC**, whenever either is enabled, feeds
  bit streams in through an XOR [read TRM p.920]. The high-speed ADC is
  "enabled automatically when the Wi-Fi or Bluetooth modules is enabled"
  [read TRM p.921, §25.4].
- **RC_FAST_CLK**, "when ... enabled for the digital core", is sampled as a
  further bit seed through metastability; "to ensure maximum entropy, it's
  recommended to always enable an ADC source as well" [read TRM p.920]. It
  is enabled for the digital core by `RTC_CNTL_DIG_CLK8M_EN` in
  `RTC_CNTL_CLK_CONF_REG` [read TRM p.921]. The TRM gives the clock as
  20 MHz; ESP-IDF gives 17.5 MHz ± 7% at the default `CK8M_DFREQ` [read
  IDF/components/soc/esp32s3/include/soc/clk_tree_defs.h:38-39].
- **The rates.** With SAR ADC noise, 2 bits per RC_FAST cycle; with the
  high-speed ADC, 2 bits per APB cycle [read TRM p.921, §25.3].
- **With none of the three enabled, "pseudo-random numbers will be
  returned"** [read TRM p.921, §25.4].

**When it is a true source, by ESP-IDF's stricter reading.** IDF guarantees
true random numbers only while the RF subsystem runs, while the SAR ADC
source is on (`bootloader_random_enable` until `bootloader_random_disable`),
or while its second-stage bootloader runs, which calls the pair around
itself; otherwise "the output of the RNG should be considered as
pseudo-random only" [read IDF/docs/en/api-reference/system/random.rst:11-21].
It calls the RC_FAST source "always enabled in ESP-IDF", enough to pass
Dieharder alone, but not guaranteed [read random.rst:60]. What keeps it
enabled in an IDF application is the bootloader: `bootloader_random_enable`
sets `DIG_CLK8M_EN` [read IDF/components/bootloader_support/src/
bootloader_random_esp32s3.c:23] and `bootloader_random_disable` leaves it set
[read bootloader_random_esp32s3.c:78-102]. The application's `esp_clk_init`
powers the oscillator (`rtc_clk_8m_enable` clears `RTC_CNTL_ENB_CK8M`) and
enables the RNG's peripheral clock, and does not touch `DIG_CLK8M_EN` [read
IDF/components/esp_system/port/soc/esp32s3/clk.c:77-83, 335-336;
IDF/components/hal/esp32s3/include/hal/clk_tree_ll.h:137-141].

**What sawos has today.** The S3 boots by the ROM's direct boot, not IDF's
bootloader [read hal/xtensa-esp32s3/ABI.md:139-199], so nothing has called
`bootloader_random_enable`, and the radio does not run. Of the three sources:

- `RTC_CNTL_DIG_CLK8M_EN` is bit 10 of 0x6000_8074 (`DR_REG_RTCCNTL_BASE`
  0x6000_8000 + 0x74) and **resets to 0** [read IDF/components/soc/esp32s3/
  register/soc/rtc_cntl_reg.h:1295, 1355-1358; reg_base.h:14]. The
  oscillator's own power is `RTC_CNTL_ENB_CK8M` (bit 6, reset 0, which is
  "not disabled") and `RTC_CNTL_CK8M_FORCE_PD` (bit 25, reset 0) in the same
  word [read rtc_cntl_reg.h:1326-1328, 1379-1382]. Whether the ROM changes
  any of the three on the way to a direct boot is UNVERIFIED (B1, §6.4).
- The SAR ADC is off, and its analog bus is held off: the HAL's clock
  bring-up and the ROM's own analog-bus reads leave `ANA_CONFIG_REG`
  holding every analog block's bus off, "the SAR ADC's (bit 18,
  `I2C_SAR_M`) among them" [read hal/xtensa-esp32s3/ABI.md:2865-2868].
- The RNG's clock gate, `SYSTEM_WIFI_CLK_RNG_EN`, is bit 15 of
  `SYSCON_WIFI_CLK_EN_REG` (0x6002_6014), whose reset value 0xFFFC_E030 has
  it set [read IDF/components/soc/esp32s3/register/soc/syscon_reg.h:145-146,
  192; reg_base.h:40].

So on a board today the register reads, by the TRM, **pseudo-random if the
ROM leaves `DIG_CLK8M_EN` clear, and RC_FAST-sourced if it sets it**. B1's
print of the bit before the HAL's first write settles which (§6.4).

**What the HAL does.** At boot, in `entropy_init`, before the seed:

1. Set `SYSTEM_WIFI_CLK_RNG_EN`, as IDF's bootloader does whatever the reset
   value [read bootloader_random_esp32s3.c:19].
2. Set `RTC_CNTL_DIG_CLK8M_EN`, and leave it set for the run: RC_FAST becomes
   a continuous source for the fills' samples [read
   bootloader_random_esp32s3.c:23]. **The kernel owns the bit**: no driver
   may clear it, and the S3 HAL's `ABI.md` says so beside the register. In
   IDF, drivers that clock from RC_FAST share it through a reference count
   whose last release clears it [read IDF/components/esp_hw_support/
   clk_ctrl_os.c:38-77]; a sawos driver written after IDF's would turn the
   fills' source off, and the repetition test (§3.3) would not see it, since
   the register goes on answering pseudo-random words. A driver that needs
   RC_FAST for the digital core sets the bit and never clears it.
3. Turn the SAR ADC's digital controller on to read an internal reference,
   IDF's `bootloader_random_enable` [read bootloader_random_esp32s3.c:25-74],
   take the boot's seed, then turn it off with `bootloader_random_disable`'s
   sequence [read bootloader_random_esp32s3.c:78-96]. That is 26 register
   writes on the way in and 5 on the way out, and **eight analog-bus
   writes**, four in each [read bootloader_random_esp32s3.c:71-74, 81-84].
   The eight go through the ROM's `rom_i2c_writeReg_Mask`, which is IDF's
   `REGI2C_WRITE_MASK` on this chip and which the HAL already reaches as
   `analog_write_mask` through `sos_windowed_call` [read hal/xtensa-esp32s3/
   ABI.md:2726-2734; keys/clock-common/lib.saw:307-333]. That door is open
   only before the loader [read ABI.md:1621-1629; kernel/lib.saw:1063-1070],
   and `random_init` runs before `load_root_and_enter`, so it fits. The
   kernel touches the ADC only before root exists.

**The SAR's bus hold needs no write of the HAL's.** `rom_i2c_writeReg_Mask`
reads the register first, and that read stores to `ANA_CONFIG_REG` the
complement of the block's read mask, every analog block's bus held off but
the block's own; `rom_get_i2c_hostid` sets `ANA_CONFIG2_REG` to `(word &
0xFFFE_000F) | 0x0001_FF40` on every call [read ABI.md:2735-2747]. IDF's
application releases the SAR's bus itself before it uses the block
(`regi2c_ctrl_ll_i2c_saradc_enable` clears `I2C_SAR_M` and sets
`ANA_SAR_CFG2_M`, bit 16 of `ANA_CONFIG2`) [read IDF/components/hal/esp32s3/
include/hal/regi2c_ctrl_ll.h:37-41; IDF/components/soc/esp32s3/include/soc/
regi2c_defs.h:23, 26]; its bootloader does neither, relying on the ROM's
stores. The design does what the bootloader does. That the ROM's read mask
for the SAR's block (0x69) is bit 18 is UNVERIFIED: the emulator runs the
ROM's code, so the S3 unit reads `ANA_CONFIG_REG` after the first masked
write on the emulator and records the word in `ABI.md`, and B1 reads it on
the part.

**What the window leaves.** The disable sequence clears
`SYSTEM_APB_SARADC_CLK_EN` and sets `SYSTEM_APB_SARADC_RST` (bit 28 of
`PERIP_CLK_EN0` and of `PERIP_RST_EN0`), both away from their reset values,
1 and 0 [read bootloader_random_esp32s3.c:93-96; IDF/components/soc/esp32s3/
register/soc/system_reg.h:105, 124-126, 367, 386-388]. So after boot the SAR
ADC's digital part is gated and held in reset, and its power is forced off.
A later ADC or temperature-sensor driver must ungate it and release the
reset in those shared words, as the LEDC's enable already does for its own
bit [read hal/xtensa-esp32s3/ABI.md:1916-1918]. The S3 unit records this in
the HAL's `ABI.md`. IDF says the same of its own sequence: the disable must
run before the ADC is used [read random.rst:37-41].

Once the radio exists (networking's R-track), the high-speed ADC feeds the
register as well, and nothing here changes: the fills' samples draw on a
better source.

**The read rate and the credit.** IDF's `esp_random` reads one 32-bit word
per 1,778 APB cycles, about 22 µs at 80 MHz, "the maximum we have tested so
far on S3", XOR-folding every read in the gap [read IDF/components/
esp_hw_support/hw_random.c:27-29, 46-88]. Its bootloader, which builds the
branch without the LP timer on the S3 (the S3's `soc_caps.h` defines no
`SOC_LP_TIMER_SUPPORTED`), reads one word per 80 × 23 CPU cycles and takes
four bytes from it, and estimates "1 bit of entropy per 40 APB cycles" with
the ADC on [read IDF/components/bootloader_support/src/
bootloader_random.c:37-39, 64-80], which is about 23 bits a paced word. The
design keeps IDF's tested pacing: `S3_SAMPLE_GAP_NS`, 23 µs between credited
reads, measured on SYSTIMER (`timer_now_ns`), folding every read in the gap.
It credits, by its own choice and well below IDF's estimate:

| state | credit per paced word | the boot's seed |
|---|---|---|
| SAR ADC on (boot only) | 4 bits | 64 words, about 1.5 ms |
| RC_FAST only (the fills, and the boot before the SAR unit lands) | 1 bit | 256 words, about 5.9 ms |

Both are margins, not measurements, and nothing in this design measures a
rate (§6.4 says why B2 cannot). Q1 asks whether they stand.

**What the emulator shows.** Espressif's QEMU maps `misc.esp32s3.rng` at
0x6003_507C [read hal/xtensa-esp32s3/ABI.md:358], and every read answers
`qemu_guest_getrandom_nofail` [read EQEMU/hw/misc/esp32s3_rng.c:21-26]: host
randomness on every read, whatever the clocks and the ADC say. Two reads of
the paused machine gave 0x7AF6_CEDD and 0x03E2_506A [probed, P8]. The SAR
ADC's block (0x6004_0000) and SENS (0x6000_8800) are not among the
emulator's devices, so they read 0 and drop writes [read hal/xtensa-esp32s3/
ABI.md:338-371]; that the ROM's analog-bus routine returns on the emulator
for the SAR's block, as it does for the BBPLL's, is UNVERIFIED, and the SAR
unit's first S3 smoke boot answers it. **So the emulator shows the plumbing
and nothing about entropy**: not whether the HAL's writes enable anything,
not the pseudo-random state, not the pacing's worth. Only a board shows
those (§6.4).

### 1.2 riscv32 `virt` and the flat profile: Zkr's `seed` CSR

**What QEMU offers.** Three host-entropy paths reach a `virt` guest, each fed
by `qemu_guest_getrandom`:

- **The device tree's `/chosen/rng-seed`**, 32 bytes, different on every
  boot [probed, P1]. With `-bios none`, the reset vector at 0x1000 loads
  `a1` from 0x1020, which held 0x87E0_0000 [probed, P7], inside process RAM
  (`RAM_TOP` 0x8800_0000 [read hal/riscv32/kernel/lib.saw:348]).
- **Zkr's `seed` CSR** (0x015), with `-cpu rv32,zkr=on`. In M-mode it needs
  no grant; outside M-mode an access "will raise an illegal-instruction
  exception ... unless access is explicitly granted" through `mseccfg`'s
  `useed` and `sseed` [read ZK:3605-3608, 3788-3806]. It is read with
  `csrrw rd, seed, x0` [read ZK:3590-3591]. Status `ES16` (bits 31:30 = 10)
  carries 16 bits; `BIST` and `WAIT` carry none, their entropy bits are 0,
  and they are not errors; `DEAD` is unrecoverable [read ZK:3573-3580,
  3610-3667].
- **`virtio-rng-device`** on the virtio-mmio bus [probed, P2].

**The choice: Zkr.** It is an instruction, so the source is a CSR read with
no parsing and no device. It is continuous, so the fills have a source. Its
credit is the specification's: an ES16 source must yield 128 bits of full
entropy from every 16 ES16 words through a vetted conditioner [read
ZK:3711-3716], so **8 bits per ES16 word**, and the boot's seed is 32 words.

The device tree is the runner-up and is rejected: it is boot-only, so the
fills have no source; it needs an FDT walker in the kernel; and its 32 bytes
lie in RAM that a pool of root's covers, so the kernel would have to wipe
them before root could read them. virtio-rng needs a transport (§2.3).

**A CPU without Zkr runs unseeded, with no trap reaching `kernel_fault`.**
The kernel's trap vector sends a trap taken in M-mode to `kernel_fault`,
which stops the machine [read hal/riscv32/kernel/boot.S:58-77]. So the first
read is a probe that installs a vector of its own for that one instruction:

```
sos_seed_read:              # a0 = the seed word, a1 = 1 if it trapped
    csrr  t0, mtvec
    la    t1, seed_trap     # 4-byte aligned: mtvec's low bits are its mode
    csrw  mtvec, t1
    li    a1, 0
    csrrw a0, seed, x0      # 4 bytes, never compressed
    csrw  mtvec, t0
    ret
seed_trap:                  # the only trap the one instruction can take
    csrr  t2, mepc
    addi  t2, t2, 4
    csrw  mepc, t2
    li    a0, 0
    li    a1, 1
    mret
```

Interrupts are masked at boot, so the illegal-instruction exception is the
only trap the instruction can raise. P11 ran exactly this on `-cpu rv32`: the
read trapped, the probe's vector caught it four times, the kernel's vector
was back afterwards, and the program went on; on `-cpu rv32,zkr=on` it read
`ES16` words, new on each boot [probed, P11]. `entropy_init` calls it once;
a trap means no source, and later samples read the CSR directly only when
the probe found one.

**Where it lives.** The probe and the read are true of any RV32 M-mode part
(the CSR answers or the instruction traps), so they go in `rv32core`, the
probe in `trap.S` beside `trap_entry` and its Saw declaration in
`kernel/lib.saw`, as README's placement rule asks [read hal/riscv32-common/
README.md, "Which side does a declaration belong on?"]. The choice to use
them is the board's: `hal/riscv32` (and the flat facade, which re-exports
the virt board) implements `entropy_*` with them, and `hal/riscv32-esp32c3`
implements `entropy_*` as no source and never calls them, so the C3 never
executes the CSR; the link's `--gc-sections` drops the unreached leaf.

**U-mode cannot read it.** The kernel never writes `mseccfg`, and from
U-mode with `mseccfg` untouched the read raised the illegal-instruction
exception (mcause 2) on `zkr=on` [probed, P11]. That matters to §4.3.

**The cost.** `qemu_args` gains `-cpu rv32,zkr=on` for riscv32 and the flat
profile [read tools/sos_runner.py:1311, 1481]. P10 ran both profiles whole
on that CPU and every case passed [probed, P10]; it ran at main `869ba1e0`
on sawlang v0.24.6, and main has moved since, so the gate unit's acceptance
is the whole gate again.

**The flat profile** is the same machine and the virt board's source; it
differs only in that a process can read and write the kernel's memory
(§3.7).

### 1.3 arm64 `virt`: `RNDRRS`

**`FEAT_RNG` is not on the suite's CPU.** `ID_AA64ISAR0_EL1` bits 63:60
(`RNDR`) read 0 on `cortex-a53` (0x0000_0000_0001_1120) and on `cortex-a76`,
and 1 on `neoverse-v1` (0x1011_1111_1021_2120) and on `max` [probed, P4,
P12]. On `neoverse-v1`, `RNDRRS` (`S3_3_C2_C4_1`) read at EL1 answered a new
value on each of two reads and each of two boots, with NZCV clear, which is
success; on `cortex-a53` the same instruction is undefined (ESR_EL1 EC 0 at
the `mrs`) [probed, P12].

**The device tree does not reach this kernel.** QEMU places a DTB at the base
of RAM for an ELF kernel only when the ELF leaves room there [probed, P6].
The arm64 kernel is linked at 0x4000_0000 and must end by 0x4020_0000 [read
hal/arm64/kernel/virt.ld:112-117, 224-243], and the DTB QEMU loads is 1 MiB
[probed, P6]. Moving the kernel up 1 MiB would halve its room.

**The choice: `RNDRRS`, on `-cpu neoverse-v1`.** `entropy_init` reads
`ID_AA64ISAR0_EL1.RNDR`; only when it is nonzero does any sample read
`RNDRRS`, which reseeds before it answers, rather than `RNDR`. A read with Z
set in NZCV is a failure that credits nothing and is not a repetition
(§3.3). The design credits 32 bits of each 64-bit success, a margin of its
own, since the Arm ARM leaves the source's rate to the implementation
(UNVERIFIED: the Arm ARM's text was not read here). On a CPU without
`FEAT_RNG` the check finds no source and the kernel runs unseeded with no
trap. The leaves are two `mrs` in the HAL's `sink.c`, spelled by encoding
(`S3_0_C0_C6_0`, `S3_3_C2_C4_1`) so the C needs no `+rng` target feature.

**EL0 can read it.** At EL0 on `neoverse-v1`, with nothing configured, `RNDR`
and `RNDRRS` both answered with NZCV clear and no trap; the `svc` after them
was the first exception [probed, P12]. That matters to §4.3.

**`neoverse-v1` is a different CPU under the whole arm64 profile.** It is
named rather than `max`, whose features grow with QEMU. It brings SVE, PAuth,
BTI, `FEAT_PAN` and others the kernel does not enable. P9 ran the gate's
whole arm64 profile on it, with nothing changed but the CPU, and every case
passed [probed, P9]; like P10 it ran at `869ba1e0`, and the gate unit
re-runs the whole gate.

### 1.4 The C3

No image builds for the C3 [read CLAUDE.md, Testing: "Nothing builds for it
now"], so nothing is built for it here. Its RNG is the same family, at
`WDEV_RND_REG` 0x6002_60B0 [read IDF/components/soc/esp32c3/include/soc/
wdev_reg.h:20], and its HAL would take the S3's shape when the C3 builds
again. Until then its `entropy_init` answers no source, so a C3 boot prints
the unseeded line, and it never executes Zkr's CSR, which the C3 (`rv32imc`)
does not have. The C6, which the owner expects later, reads its RNG a byte
at a time against the LP timer [read IDF/components/esp_hw_support/
hw_random.c:30-35, 71-79]; its port would bring its own HAL source.

### 1.5 The probes

P1 to P10 ran for revision 1 under `.leadwork/locked.sh`, on Homebrew QEMU
11.1.3 and Espressif's QEMU 9.2.2 (`esp_develop_9.2.2_20250817`), with
hand-assembled one-segment ELFs and QEMU's monitor; P9 and P10 ran the
runner (`SAWLANG_ROOT` at v0.24.6, main `869ba1e0`) through a `$PATH` shim
that swapped the CPU. Their scripts and raw output are no longer in the
scratchpad; the table keeps what they showed.

P11 to P13 ran for this revision, under `.leadwork/locked.sh` where they
boot QEMU, on QEMU 11.1.3. Each program is assembled with Homebrew's
`clang-23` and linked with `ld.lld`; the sources, scripts and output are in
`rng2/probe/` (`seed.S` and `run_p11.sh`, `rndr.S` and `run_p12.sh`,
`wipe.saw`).

| probe | what it ran | what it showed |
|---|---|---|
| P1 | `-M virt,dumpdtb=` twice per machine | `/chosen/rng-seed`, 32 bytes, new each boot; arm64 adds `kaslr-seed` |
| P2 | `-device help` | `virtio-rng-device` on both |
| P3 | `csrrw a0, seed, x0` (0x0150_1573) in M-mode on `rv32`, then `rv32,zkr=on`, then with `-seed 7` | traps without Zkr; ES16 words, new each boot; `-seed` repeats them |
| P4 | `mrs x0, ID_AA64ISAR0_EL1` on four CPUs | `RNDR` field 0 on a53 and a76, 1 on neoverse-v1 and max |
| P5 | `mrs x1, RNDR` on neoverse-v1, two boots | two values, NZCV clear |
| P6 | an ELF at 0x4000_0000 and one at 0x4020_0000, paused, `xp 0x40000000` | the DTB lands at RAM's base only when the ELF leaves it free |
| P7 | the riscv32 reset vector, paused | `a1` = 0x87E0_0000 |
| P8 | `xp 0x6003507c` twice on `-machine esp32s3`, paused | two different words |
| P9 | the arm64 profile, `cortex-a53` swapped for `neoverse-v1` | every case passed |
| P10 | the riscv32 and flat profiles with `-cpu rv32,zkr=on` added | every case passed, riscv32's product phase included |
| P11 | `seed.S` on `-M virt -bios none`: §1.2's probe four times in M-mode, a check that `mtvec` is the program's own again, then one `csrrw a0, seed, x0` from U-mode (PMP entry 0 granting all, `mseccfg` untouched); on `-cpu rv32` once and `rv32,zkr=on` twice | `rv32`: four reads trapped and were caught (`a1` = 1), `mtvec` restored; `zkr=on`: ES16 words, all different, e.g. 0x8000_71EA, 0x8000_FEA0 on one boot and 0x8000_6A67, 0x8000_90E1 on the next; U-mode: illegal instruction, mcause 2, on both CPUs |
| P12 | `rndr.S` on `-M virt,gic-version=2 -semihosting`: `ID_AA64ISAR0_EL1`, `RNDRRS` twice at EL1, then `eret` to EL0, `RNDR` and `RNDRRS` there, then `svc 0`; on `neoverse-v1` twice and `cortex-a53` once | neoverse-v1: ISAR0 0x1011_1111_1021_2120; four EL1 values, all different, NZCV 0; at EL0 both reads succeeded (NZCV 0) and ESR_EL1 was 0x5600_0000, the `svc`; a53: ISAR0 0x0000_0000_0001_1120, and `RNDRRS` was undefined (ESR_EL1 0x0200_0000 at the `mrs`) |
| P13 | `wipe.saw`: a 32-byte stack key wiped through `UnsafeMemory<UInt32, Device>` views and, in a second function, through `Normal` views; `sawc build --freestanding --target riscv32-unknown-none-elf -O2`, the object disassembled, and the IR emitted with `--emit-ll` | the IR's Device writes are `store volatile`; at -O2 the Device wipe kept all eight stores and the Normal wipe lost one |

**What the emulators can show**, then: that the kernel reads its source,
seeds, refuses before it is seeded, survives a CPU without the source, and
that two boots differ. **What they cannot**: any source's entropy, since
every one of them is the host's `getrandom`; the S3's enabling writes and
its pseudo-random state; the cost of a draw on a part. QEMU's `-seed N`
makes the riscv32 seed CSR repeat [probed, P3], and the device tree's
`rng-seed` too (the reviewer's probe of Dec 3). It makes a boot's draws
repeat, not the run: an ISN's clock term, and the order and timing of draws,
follow the host's clock and scheduling. The two-boot case fails closed under
it, since equal draws are red (§6.2).

## 2. Where the generator lives

### 2.1 Three placements, priced

**(a) Userspace: a driver serving a protocol** (`svc-rng` and an
`rngproto`, as `uartproto` and `netdevproto` are served).

- A connection per client, and on the S3 a connection is about 3.5 KiB of
  kernel SRAM [read .leadwork/networking.md:905-906].
- A call per draw, or per seed of a client-side generator.
- Nothing before the driver runs: root, the loader, and every process
  started before it. Each user needs an ordering with the driver, and the
  stock root a rule to start it first.
- On the S3 the device is one 4-byte register, so a whole process would
  serve one load.

**(b) The kernel, reading its sources.** The generator in `kcore`, and a HAL
seam per board.

- Crypto in the kernel: ChaCha20 and BLAKE2s, a few hundred lines of Saw
  (UNVERIFIED count), in `sosrt`, which every kernel already compiles
  against.
- Device code in the kernel: an instruction on riscv32 and arm64; on the S3
  a register, two clock bits, and the SAR ADC's boot window, bring-up of the
  kind `clock_init` and the PSRAM's `memory_init` already do at boot [read
  kernel/main.saw:28-43].
- Seeded before root's first instruction; one trap per 256 bytes; no
  connection; no ordering.

**(c) Split: a kernel generator seeded only by a userspace driver** through
an op.

- No device code in the kernel.
- The generator is unseeded until the driver has run, which is (a)'s ordering
  problem moved into every early caller.

### 2.2 The placement: (b), with (c)'s door

The microkernel's habit is that drivers live in userspace, and the spec's §6
says the kernel "knows objects, handles, rights, threads, memory words, and
nothing else" [read spec.md:4303-4309]. The clock is the precedent for what
the kernel reads itself: a machine-wide fact with no interrupt, no queue and
no state the device keeps for a client, granted as a capability [read
spec.md:1836-1868]. The sources of §1 are that kind of thing, and the S3's
SAR window is boot bring-up of the kind `clock_init` does. So **the rule:
the kernel reads a source that is a register or an instruction, and may
bring it up at boot; a source that needs a transport is a userspace driver
that feeds the pool** through `SystemOp.EntropyAdd` (§4.2). §6's sentence is
amended to name the generator and its sources (§7, spec text).

What it buys: root and the loader can draw, every process can draw at its
first instruction, and a draw costs one trap.

**Why `sosrt` holds the crypto.** `sosrt` is arch-free and role-free, compiled
into the kernel and every process build, and hosted-tested already
(`rt/common/tests/`, in `HOSTED_TESTS`) [read CLAUDE.md, repo map and
Testing; rt/common/Saw.toml]. A package of its own would be one more module
path in each of the runner's kernel builds and in the builder's list of the
modules every kernel compiles against [read tools/sos_runner.py:20881-20883,
23056-23058; tools/sosimage/src/boardcheck.saw:57-62], for code with no
dependency of its own. Its modules follow `sosrt.heap`'s shape [read
rt/common/tests/heap.saw:11].

### 2.3 What is not built

- **A virtio-rng driver.** No gate board needs one once §1.2 and §1.3 hold.
  `drivers/virtio` already carries the transport and split queues behind
  `Registers` and `Dma` [read drivers/virtio/src/lib.saw:1-21], so the day a
  board needs one it is a small process feeding `EntropyAdd`.
- **A userspace generator per process** (`arc4random`'s shape). SOS has no
  fork, so a process-local generator seeded once from the kernel would be
  safe, and it would save the trap on a hot path. No user draws often
  enough to need it (§5); the radio's adapter may (§5).
- **A waitable "seeded" event.** With every board seeded at boot,
  `Unseeded` is a failure or a slow source, not a phase.

## 3. The generator

### 3.1 The construction

- **The pool** is a BLAKE2s-256 hash state (RFC 7693). Every input is hashed
  in, and the pool counts the bits credited since its last extraction.
- **The generator** is a 32-byte ChaCha20 key (RFC 8439) used with **fast key
  erasure**: each fill computes ChaCha20 blocks under the key with a zero
  nonce and counters 0, 1, ...; the first 32 bytes of block 0 replace the
  stored key before anything is copied out, and the output is the rest of
  block 0 and the blocks after it. The key changes on every fill, so a
  counter and nonce that restart at zero never repeat a keystream.

The fill is Linux's since 5.18 [read LINUX:315-331, 392]. **The schedule is
the design's own**, closer to Fortuna's than to Linux's: Linux credits bits
only until it is ready, reseeds on a timer after that (60 s, sooner early in
the boot), and replaces the key with the extraction's output [read
LINUX:208, 235-248, 254-299, 722]. Here every extraction needs `SEED_BITS`
of fresh credit and keeps the old key in (§3.4), so a reseed never weakens
the key, and an attacker who saw the state once loses it only when enough
new entropy has arrived. The first reseed comes no sooner than
`RESEED_INTERVAL_NS` after the boot's seed.

**Why these.** Both run on 32-bit words with additions, rotations and XORs:
constant-time without tables, and suited to riscv32 and the S3's LX7, neither
of which has an AES or SHA instruction. An SP 800-90A DRBG would matter only
for a certification, and FIPS 140-3 would also need a validated entropy
source, which none of these boards has.

### 3.2 State

`sosrt.drbg.Drbg`, one in the kernel's `.bss` as an `unsafe static var`. The
all-zero value is the fresh, unseeded generator, so the static costs no
image bytes; its first input starts the BLAKE2s state.

```
pool       BLAKE2s state: h[8], t[2], buffer[64], buffered, started
credit     bits credited since the last extraction, held at 2 * SEED_BITS
key        [UInt8; 32]
seeded     Bool
reseeded   the Monotonic time of the last extraction, ns
last       the last Fresh sample's test word, and whether there is one
run        how many Fresh samples in a row had that test word
failed     Bool: the source failed its repetition test this boot
dead       Bool: the source said it is dead (Zkr's DEAD), or there is none
```

About 190 bytes. The constants:

| name | where | value | what |
|---|---|---|---|
| `SEED_BITS` | `sosrt.drbg` | 256 | the credit an extraction needs, the first and every later one |
| `RESEED_INTERVAL_NS` | `sosrt.drbg` | 60 s | the least time between extractions after the first |
| `RANDOM_FILL_MAX` | `sosabi` | 256 | bytes per fill (below) |
| `ENTROPY_ADD_MAX` | `sosabi` | 256 | bytes per add |
| `BOOT_SAMPLE_LIMIT` | `kcore.random` | 4,096 | samples the boot's seed may take |
| `S3_SAMPLE_GAP_NS` | the S3 HAL | 23,000 | the pacing between credited S3 reads |

**Why 256 bytes a fill.** Three limits meet there. The bytes are made in a
buffer on the kernel stack (16 KiB on the S3 [read hal/xtensa-esp32s3/
kernel/esp32s3.ld:97]), which with the ChaCha state is about 400 bytes of
the fill's frame. A fill runs with interrupts masked, five ChaCha20 blocks
at 256 bytes. And 256 is `getentropy`'s bound, so a std seam (§4.5) maps one
call to one. B3 (§6.4) measures the masked time; a 256-byte fill at the
slowest clock key taking more than a tenth of the default tick
(`TICK_PERIOD_US`, 10 ms [read kernel/core/threads.saw:456]) would lower the
bound.

### 3.3 Seeding

`kcore.random_init()`, which the shipping `kmain` calls after
`hal.memory_init()` and before `hal.intc_init()` [read kernel/main.saw:31-54].
It must precede `load_root_and_enter`, whose first read of the payload
closes the S3's ROM door (§1.1); nothing else orders it. Interrupts are
masked throughout, as at every step of boot.

1. `hal.entropy_init()`: the board's source brought up for the boot (the S3's
   three steps of §1.1; Zkr's probe on riscv32 `virt`; the ID check on
   arm64), answering whether there is a source. No source: print the line
   (step 4) and return; no sample is ever taken.
2. Until the generator is seeded, the source is dead or failed, or
   `BOOT_SAMPLE_LIMIT` samples have been taken: `hal.entropy_sample(wait:
   true)` and `Drbg.mix` of it. With `wait` the S3's sample waits out the
   gap, folding meanwhile, as IDF's loops do [read hw_random.c:81-84], so on
   a live S3 every boot sample is credited. A Zkr `WAIT` or `BIST` and a
   failed `RNDRRS` are `Pending` and count only against the limit.
3. `hal.entropy_boot_done()`: the S3 turns the SAR ADC off.
4. Unseeded: print one line, `SOS: random unseeded: REASON`, where REASON is
   `no source`, `the source is dead`, `the source failed its repetition
   test` or `too few samples`, and go on. A seeded boot prints nothing.

The kernel remembers whether the source is up (`entropy_init` found one and
it has not died or failed). **Only then does a fill take a sample**; so a
kernel that never ran `random_init`, as every harness entry in `tests/` is,
never samples and is never seeded by the HAL.

**The HAL seam**, on every HAL and re-exported by every facade (the flat
profile's and the S3-R8's included), with the sample type in `sosrt.drbg`:

```saw
public enum SampleState: UInt8 {
    case Fresh = 0,
    case Pending = 1,
    case Dead = 2,
}

/// One sample of the board's entropy source.
///
/// `word` is hashed into the pool; `test` is what the repetition test
/// compares, the source's own output before any folding; `credit` is the
/// bits of entropy the board claims for a `Fresh` sample and is 0
/// otherwise. A `Pending` sample carries no entropy now (Zkr's WAIT or
/// BIST, a failed RNDRRS, an S3 read inside the gap); a `Dead` one says the
/// source has failed for good.
public struct Sample {
    word: UInt64,
    test: UInt64,
    credit: UInt8,
    state: SampleState,
}
```

```saw
public func entropy_init() unsafe -> Bool
public func entropy_sample(wait: Bool) unsafe -> Sample
public func entropy_boot_done() unsafe
```

- riscv32 `virt` and flat: §1.2's probe; ES16 is `Fresh` crediting 8 with
  `word` = `test` = the low 16 bits; `BIST` and `WAIT` are `Pending`;
  `DEAD` is `Dead`. `wait` changes nothing.
- arm64: `RNDRRS` when the ID check found `FEAT_RNG`; success is `Fresh`
  crediting 32; Z set is `Pending`. `wait` changes nothing.
- S3: §1.1's folded read. `word` is the fold, `test` the last single read.
  Credited 4 bits while the SAR window is open and 1 after; a read sooner
  than `S3_SAMPLE_GAP_NS` after the last credited one is `Pending` (its
  fold is still mixed) unless `wait`, which waits out the gap.
- C3: `entropy_init` answers no source; the other two are never called.

**The repetition test** is SP 800-90B's repetition count test, in
`Drbg.mix`, run on `Fresh` samples only. A sample whose `test` equals the
last one's extends the run and credits 0; a run reaching the cutoff
`C = 1 + ⌈20 / H⌉`, with `H` the sample's credit, fails the source until the
next boot. That is 4 for Zkr (H = 8), 2 for arm64 (H = 32), 6 for the S3
with the SAR on (H = 4) and 21 with RC_FAST alone (H = 1). `last` starts
empty, so the first `Fresh` sample is never a repeat; `Pending` and `Dead`
samples neither extend nor break a run. A failed source's samples are still
hashed in, credited 0. It catches a stuck register or a dead bus; it cannot
tell a pseudo-random register from a true one, which is why the S3's
enabling is checked on the board (§6.4). **`EntropyAdd` is not a sample**:
its credit counts whatever the source's state, so a board whose source
failed can still be seeded by a feeder.

**Costs at boot.** riscv32: 32 CSR reads. arm64: 8 `RNDRRS`. S3: 64 paced
words with the SAR on, about 1.5 ms; 256 with RC_FAST alone, about 5.9 ms.
No gate case's transcript changes: a boot that seeds prints nothing.

### 3.4 Extraction and reseeding

An **extraction** finalizes the pool to a 32-byte `seed`, then:

- `key = BLAKE2s(key: seed, message: "crng" || key)`: the old key is kept in,
  so nothing the generator had is lost;
- the pool restarts as BLAKE2s keyed with `BLAKE2s(key: seed, message:
  "pool")`, so what the pool had carries into the next;
- `credit = 0`, `reseeded = now`;
- `seed` and both derived keys are wiped (§3.6).

**When.** After every mix and every add: the first extraction as soon as the
credit reaches `SEED_BITS`, at boot or at whatever later call brings it
there; a later one when the credit is at least `SEED_BITS` and the time is at
least `RESEED_INTERVAL_NS` after the last. The kernel has no thread of its
own, so **every fill takes one sample** when the source is up and mixes it
with the clock's reading, credited 0; on a board with a continuous source
that is what fills the pool for the next reseed. So a fill costs one sample
read and, at most once a minute, an extraction.

**What reseeding is for.** One extraction of 256 credited bits is enough for
every draw of a boot; a reseed limits what a compromise of the state reveals
of later draws. Fast key erasure is what keeps a compromise from revealing
earlier ones.

### 3.5 Before the pool is seeded

**A fill answers `SosStatus.Unseeded`, writes nothing, and still mixes its
sample** (ruling 5). The alternatives were a park until the credit arrives,
which needs a wait queue and something to wake it, and bytes flagged weak,
which a caller can use without reading the flag. A status is what CLAUDE.md
asks of a transient condition, and it is a retryable one: every fill mixes a
sample, so on a live source a retry brings the credit up.

**One status serves a dead source and a slow one.** A caller does the same
thing about both: it waits and retries, or gives up its own work. What tells
them apart is the operator's to read, and the boot's line says it. On every
board this design names, the shipping kernel is seeded before root runs, so
`Unseeded` reaches a caller only from a failed, missing or slow source, or
from a kernel that never ran `random_init`.

**Who is affected.** Only a program that draws; on the box today that is
`svc-net`, so an unseeded box has no network until a retry succeeds, and on
a dead source never (§5).

### 3.6 What a fill returns and promises

`RandomFill(address, len)` writes `len` bytes and answers `Ok` with `len` in
the value register, or answers `Unseeded` and writes nothing. Its bytes:

- come from a generator whose pool was credited at least `SEED_BITS` this
  boot by the board's source or by `EntropyAdd`, and are not predictable by
  anyone who does not hold the kernel's state;
- do not repeat across boots, given a source that does not;
- are **backtracking-resistant on the isolated tiers**: the key that made
  them is overwritten before they are copied out, and every temporary that
  held key material is wiped, so a later read of the kernel's memory does
  not reveal them;
- are **not promised prediction-resistant** between extractions: someone who
  reads the state can compute every fill until the next one.

**What is wiped.** The ChaCha input state and working state, every output
block, the extraction's `seed` and the two keys derived from it, the
kernel's fill buffer after the copy out, the add's buffer after hashing,
and the `sos` wrapper's buffer (§4.4), as Linux zeroes `first_block`, the
ChaCha state, `seed`, `next_key` and `block` [read LINUX:330, 425, 485-487,
707, 718-719]. **The wipe is `wipe(address, bytes)` in `sosrt.wipe`**,
which writes zero words through `UnsafeMemory<UInt32, Device>` views: a
Device view's
write is volatile, so the compiler emits every store even into memory it
can see is dead; at -O2 a Device wipe of a stack key kept all eight stores
where a `Normal` one lost one [probed, P13]. What the compiler spilled to
the stack outside these buffers is not wiped, as in Linux.

### 3.7 What the Flat tier does to it

On `Flat` "a process can read and write any address, the kernel's memory
... included" [read spec.md:4163-4171]. So on the flat profile and the S3 a
process can read the key and compute every other process's draws, can
re-read it after any reseed, so reseeds do not bound its reach, and can
write the key or `seeded`. **On Flat a fill's promises hold against remote
parties only.** The tier disclaims exactly this, and the design does not try
to hide the state from a process that can write the kernel. The radio's
Wi-Fi key on the S3 is in the same position [read .leadwork/
networking.md:1327-1328].

### 3.8 More than one core

The generator is one state in kernel memory, touched only inside a System op
or at boot. Masking interrupts does not serialise a second core; under the
SMP design's one big kernel lock it is safe as it stands [read .leadwork/smp/
design.md:15, 36]. Splitting the lock means the generator takes an
`IntrSpinLock` of its own, or each core keeps a key of its own derived from
the shared one, as Linux's per-CPU generators are.

## 4. The API and its authority

### 4.1 `SystemOp.RandomFill`

`SystemOp.RandomFill(address, len)` is op 13, after `ConsoleRelease` [read
kernel/abi/src/ops.saw:368-382], on `SystemRight.Random`, bit 19, after
`Console` at bit 18 [read kernel/abi/src/rights.saw:172-186].

**Its answers, in the order they are decided** (the faults ruling: a caller
error faults, a condition the caller could not have known is a status [read
spec.md:3755-3782]):

1. A word naming nothing is the `BadHandle` fault; a handle without
   `SystemRight.Random` is `AccessDenied`.
2. `len` above `RANDOM_FILL_MAX` is the `BadArg` fault: the bound is
   published in `sosabi`, so a caller could have checked it.
3. When `len` is above 0, the buffer: `address` not word-aligned is the
   `BadAlign` fault and bytes outside the caller's writable memory
   `BadBuffer`, through `copy_out_check` [read kernel/core/
   process.saw:962-968].
4. The sample is mixed (when the source is up), then `Unseeded` if the pool
   has never been seeded, with nothing written. A fill of 0 bytes answers
   this too, so it is the seededness probe.
5. `Ok`, `len` in the value register. The bytes are made in a buffer on the
   kernel's stack, copied out through `copy_out`, and the buffer wiped.

A 256-byte fill is under the copy doors' bound for a move without a
preemption point (`PREEMPT_STRIDE`, 4,096 bytes) [read kernel/core/
mem.saw:40-45; kernel/core/preempt.saw:38].

### 4.2 `SystemOp.EntropyAdd`

`SystemOp.EntropyAdd(address, len, credit)` is op 14, on
`SystemRight.EntropyAdd`, bit 20: hash `len` bytes from the caller into the
pool, credited `credit` bits.

1. `BadHandle`, then `AccessDenied`.
2. `len` above `ENTROPY_ADD_MAX`, or `credit` above `8 * len`, is the
   `BadArg` fault.
3. When `len` is above 0, the buffer, through `copy_in_check` (`BadAlign`,
   `BadBuffer`) [read kernel/core/process.saw:1054-1060].
4. `Ok`. A `len` of 0 (so a `credit` of 0) changes nothing. If the credit
   brings the pool to an extraction (§3.4), it runs inside the call.

**What the right trusts.** Hashing cannot remove entropy already in the pool,
and since an extraction hashes the old key in, a feeder can never make the
key known to anyone who did not already know it. What a feeder can do is
claim credit it does not have: on an unseeded kernel that seeds it on
nothing, and on a seeded one it lets a reseed through on little entropy,
which weakens only the recovery from a compromise someone has already made.
So the right is root's (§4.3), and a launcher gives it to a process it
trusts as it trusts the board's source.

### 4.3 Who holds them

- `root_system_rights()` carries both [read kernel/abi/src/
  rights.saw:1085-1120].
- **`random` is in the launch convention's default.** Today a process whose
  record names no System rights gets `debug`, `process-self`, `clock-get` and
  `transfer`, or the last three in an image that names a console [read
  spec.md:6407-6445; tools/sosimage/src/declaration.saw:350-362]; `random`
  joins both lists, and those five, with `console`, are the rights a
  declaration may name. A draw reads nothing another process owns and gives
  the caller nothing it could act on another with, and the generator does
  not deplete, so one process's draws starve no other's.
- **It is a right because every gate is a right named for its op**: there is
  no ambient facility in the ABI [read spec.md:3797-3804]. It is not an
  object: an object would be one machine-wide instance carrying no state a
  holder could tell apart from another's, the handle onto a singleton that
  System already is.
- **What withholding it denies, per board.** The kernel's generator,
  everywhere. Hardware randomness only on riscv32's isolated tier, where
  U-mode cannot read `seed` while the kernel leaves `mseccfg` clear
  [probed, P11]. On arm64 a process reads `RNDR` and `RNDRRS` at EL0
  [probed, P12], and the kernel at EL1 cannot stop it (the trap is EL3's,
  `SCR_EL3.TRNDR` with `FEAT_RNG_TRAP`: recalled, UNVERIFIED). On the flat
  profile a process can read the kernel's state, and on the S3 it can also
  read `RNG_DATA_REG` (§3.7).
- **It is not the clock's substitution.** A virtual clock replaces the
  Clock with no change to the child [read spec.md:1862-1866]; a child
  without `random` that draws takes the `AccessDenied` fault. A process that
  must replay exactly takes its seed explicitly, as sawlang's Raft
  simulation design asks ("explicitly seeded, reproducible, no implicit
  entropy read") [read $SAWLANG/designs/214-raft-simulation-dogfood.md:
  107-112], and withholding `random` is how a launcher makes sure it draws
  nothing else, on riscv32's isolated tier in full and elsewhere from the
  kernel's generator.
- **`entropy-add` is no declaration's and no image's to name.** A
  declaration is the package's own `process.toml`, so a package could grant
  itself the right in every image that included it; the builder refuses
  `entropy-add` by name in any declaration and in any image's `[system]`, as
  it refuses every right outside the convention's [read spec.md:6436-6445].
  So only a hand-written launcher gives it. When a feeder exists, its grant
  becomes an image's, as `console`'s is: the image names the process, and
  the builder refuses the right anywhere else.

### 4.4 `sos` wrappers

```saw
extension System {
    /// Fills `into` with random bytes, one call per RANDOM_FILL_MAX bytes,
    /// through an aligned buffer on this call's stack, wiped before it
    /// returns, so `into` may be any slice. `Unseeded` when the kernel's
    /// generator has no seed yet; `into` is then unchanged from the chunk
    /// that was refused on. Requires `SystemRight.Random`.
    public func random_fill(&self, into: &var [UInt8]) -> Result<Void, SosStatus>
    public func random_u32(&self) -> Result<UInt32, SosStatus>
    public func random_u64(&self) -> Result<UInt64, SosStatus>
    /// Hashes `bytes` into the kernel's pool, credited `credit_bits`, through
    /// an aligned copy on this call's stack, wiped before it returns.
    /// Requires `SystemRight.EntropyAdd`. More than ENTROPY_ADD_MAX bytes,
    /// or more than eight bits a byte, is a caller's bug and ends the
    /// process.
    public func entropy_add(&self, bytes: &[UInt8],
                            credit_bits: UInt) -> Result<Void, SosStatus>
}
```

`SosStatus.Unseeded` is 15, after `Claimed` [read kernel/abi/src/
status.saw:168-183], described as "the kernel has no random seed yet". The C
surface gains `sos_system_random_fill(handle, ptr, len)` and
`sos_system_entropy_add(handle, ptr, len, credit)` beside
`sos_system_console_claim` [read kernel/sysapi/src/floor.saw:276-277]. A
program written with `main` reaches the wrappers through
`sosmain.context().system()` [read rt/main/src/lib.saw:309-345].

### 4.5 A std seam

There is none. sawlang v0.24.7's runtime ABI names no randomness or entropy
seam [read $SAWLANG/runtime/ABI.md, searched for `random`, `entropy` and
`getentropy`], and std has no random module ($SAWLANG/std/, by its file
list). So the `sos` wrappers are the API.

The seam to request of the sawlang lead, when a portable program needs one:
`__saw_rt_random_fill(buf: i8*, len: word) -> word (0/-tag)`, behind a std
`random.fill`, implemented on a hosted target by `getentropy` and on SOS
beside the runtime seams the `sos` package already supplies, such as
`__saw_rt_clock_monotonic_nanos` [read kernel/sysapi/src/exec.saw:529],
through the System handle the runtime holds, with `Unseeded` mapping to the
tag a "not now, try again" answers with. Nothing here waits on it.

## 5. The users, moved

**What is there.** The stack has no randomness of its own and takes a key:

- `isn.saw` is RFC 6528's `M + F`, with F a SipHash-2-4 of the four-tuple
  under "the caller's" key [read drivers/netstack/src/isn.saw:1-7, 116];
  `Stack.tcp_secret` gives it, and until then no TCP opens
  (`OpenError.NoSecret`) [read drivers/netstack/src/lib.saw:832-846].
- The DHCP client wants its first xid "unpredictable (random, from a source
  the network cannot see)" [read drivers/netstack/src/dhcp.saw:69-73].
- `netserve` draws the DHCP xid, each DNS query's id and each DNS query's
  source port (up to `PORT_DRAWS` draws, then the next free port) as
  `SipHash(key, count)` from a count of zero [read drivers/netserve/src/
  server.saw:136-137, 907, 1053-1068, 1441, 1455-1470]. The key is 16 bytes,
  and the same key is the stack's ISN key [read server.saw:763-777, 796]. It
  comes from the `netsecret` build input every image names [read
  drivers/svc-net/process.toml:56-62; drivers/svc-net/src/main.saw:93, 779];
  the gate's is in the tree [read tests/images/svcnet/secret.saw:1-7].
- The hazard is stated where it lives: the xid, ids, ports and ISNs repeat
  from one boot to the next [read drivers/svc-net/src/main.saw:72-81;
  drivers/netstack/src/lib.saw:23-31], as SO-184's review found [read
  .sawtracker/issues/SO-184.md:243-252].
- Ephemeral ports are searched upward from 49152, in the same order each
  boot [read drivers/netstack/src/udp.saw:29-30, 203-213;
  drivers/netstack/src/tcpconn.saw:1906-1915].

**What moves.**

1. **`svc-net` draws a 32-byte secret at its start**, through
   `system.random_fill`, before it makes the server; its System record gains
   `random` [read drivers/svc-net/process.toml:12-16]. **On `Unseeded` it
   waits and retries**: it prints one line the first time, `svc-net:
   waiting for the kernel's random seed`, and retries every
   `SEED_RETRY_MS` (100) on a one-shot Timer of its own, without end. Each
   retry mixes one sample in the kernel, so a slow source seeds; on a dead
   one the network never comes up, and the kernel's boot line has said why.
2. **`netserve.Server.init` takes the secret**, `&[UInt8; SECRET_BYTES]`
   (32): bytes 0 to 15 key the stack's ISNs through `tcp_secret`, as the
   whole key does now, and bytes 16 to 31 key the server's draws. Two keys
   because the ISN's F and the draw are two uses of one function on inputs
   of the same length (a four-tuple is 12 bytes, and so is a draw's tag).
   The draws are unchanged otherwise: SipHash is a PRF, so under a key new
   each boot its outputs are unpredictable and differ between boots.
3. **`netsecret` is dropped**: the input in `svc-net`'s `process.toml`, the
   `import netsecret`, `tests/images/svcnet/secret.saw`, and the input in
   every image that names it (18 in `tests/images/` today, by a search).
4. **The docs**: the hazard sections of `svc-net` and `netstack` are
   replaced by where the secret comes from; `isn.saw`'s "the stack has no
   randomness of its own" stays true.

**Ephemeral ports** (a unit of their own, U8, Q2). RFC 6056 asks that they
be hard to guess. UDP's `bind(0)` takes Algorithm 1, a drawn port for each
search start [read RFC6056 §3.3.1]. TCP takes Algorithm 4, the double hash
Linux uses: an offset F of (local address, remote address, remote port) under
one key, plus a per-bucket counter indexed by G of the same under another,
each bucket starting from a draw [read RFC6056 §3.3.4 and its comparison,
§3.3.6]. Algorithm 3 alone would give successive connections to one remote
sequential ports. The stack needs a key of its own for this: `Stack.ports`
takes 32 bytes (F's key and G's), and `svc-net`'s secret grows to 64.

**The radio's adapter** (networking's R2b) has a `random` entry, planned as
a direct read of `WDEV_RND_REG` [read .leadwork/networking.md:394]. It
becomes `system.random_fill`, so the radio's libraries draw from the
conditioned generator, and the WPA2 supplicant's nonces (networking §6.3)
take the same path. How often it draws is unmeasured; if it draws per frame,
each draw is a trap, and the adapter keeps a generator of its own seeded
from one fill (§2.3). R2b's brief decides, from a measurement.

## 6. Tests

**No test asserts a random value's content.** A case may assert a property a
correct generator has with overwhelming probability (two fills of 256 bytes
differ; a fill changes a buffer of a known pattern), and the runner may
compare two boots' values with each other. A printed draw is kept out of
every expected text. No test asserts a duration, and the generator's
reseed interval is longer than any case runs, so no case meets a reseed.

### 6.1 Hosted, in `rt/common/tests/` (`blade test`, already in `HOSTED_TESTS`)

The crypto as functions of fixed inputs. A known-answer test of a
deterministic function on a fixed input is not a random value.

| test | red when |
|---|---|
| ChaCha20's block function on RFC 8439 §2.3.2's key, nonce and counter [read RFC8439:523-646] | any word of the block differs |
| ChaCha20's keystream on §2.4.2's plaintext [read RFC8439:647-754] | the ciphertext differs |
| Appendix A.1's test vectors #1 and #2: zero key, zero nonce, counters 0 and 1, the generator's exact use [read RFC8439:1636-1690] | a block differs |
| BLAKE2s-256 of "abc" [read RFC7693:807-872] | the digest differs |
| RFC 7693 Appendix E's `blake2s_selftest`: keyed and unkeyed, digests of 16, 20, 28 and 32 bytes over 0, 3, 64, 65, 255 and 1,024 bytes, hashed to one 32-byte result [read RFC7693:1523-1570] | the result differs (the block boundaries are where a buffering bug shows) |
| a `Drbg` answers `Unseeded` until `SEED_BITS` are credited: refused at 255, served at 256 | it serves early, or refuses at the threshold |
| a fill replaces the key before it writes; two fills differ; one state copied and filled twice gives the same bytes | the key survives a fill, or the output is not a function of the state |
| no extraction before `RESEED_INTERVAL_NS`; one after it with the credit; none after it without | the schedule is off |
| an extraction keeps the old key in: two `Drbg`s with one pool history and different keys stay different | the old key is dropped |
| the repetition test at H = 8: three equal `Fresh` samples do not fail the source, a fourth does; the cutoff at H = 32 is 2, at H = 4 is 6, at H = 1 is 21 | the cutoff is off by one or ignores the credit |
| a repeat credits 0; `Pending` samples between two equal `Fresh` ones neither break nor extend the run; the first `Fresh` sample is never a repeat | `Pending` counts, or `last` starts at a value |
| after a failure, `Fresh` samples credit 0 and an add's credit still counts | a failed source is credited, or blocks a feeder |
| a `Dead` sample ends crediting; the credit is held at `2 * SEED_BITS` | it overflows or wraps |
| `wipe` leaves every byte of a buffer zero | a byte survives |

**Mutants**, each a one-line change run against `blade test`: a rotation
constant in ChaCha's quarter-round or BLAKE2s's G; a round dropped; the
rekey dropped; the old key left out of an extraction; `>` for `>=` at the
seed threshold; the run not reset by a new value; `Pending` counted in the
run; the cutoff fixed at 4; the cap removed. Each must turn a row red.

### 6.2 The gate (riscv32, arm64, riscv32-flat) and the S3 smoke

- **`random_api`**, on `tests/random_unseeded.saw`, a harness kernel entry
  that is the shipping `kmain` without `random_init`, the way
  `tests/threads_fast_tick.saw` is a kernel entry with one change [read
  tests/threads_fast_tick.saw:1-31]. It never samples, so every credit is
  root's own and every count is exact. A hand-written root:
  1. fills 32 bytes over a buffer of 0xA5 (`Unseeded`, the buffer
     unchanged) and 0 bytes (`Unseeded`);
  2. adds 32 bytes crediting 128 (`Ok`), fills (`Unseeded`), adds 32 more
     crediting 128 (`Ok`);
  3. fills 256 bytes over 0xA5 (`Ok`, changed) and again (`Ok`, the two
     differ), then 0 and 1 byte (`Ok`);
  4. starts `tests/random-child` once per row below, with the row's number
     in its boot set and a System sibling masked as the row says, and prints
     each death's status.

  | row | System mask | the child | death |
  |---|---|---|---|
  | 1 | without `Random` | fills 32 | `AccessDenied` |
  | 2 | with `Random` | fills `RANDOM_FILL_MAX + 1` | `BadArg` |
  | 3 | with `Random` | fills 32 at an unaligned address | `BadAlign` |
  | 4 | with `Random` | fills 32 into its read-only data | `BadBuffer` |
  | 5 | without `Random` | fills `RANDOM_FILL_MAX + 1` at an unaligned address | `AccessDenied` (the right before the bound) |
  | 6 | with `Random` | fills `RANDOM_FILL_MAX + 1` at an unaligned address | `BadArg` (the bound before the buffer) |
  | 7 | without `EntropyAdd` | adds 32 crediting 8 | `AccessDenied` |
  | 8 | with `EntropyAdd` | adds `ENTROPY_ADD_MAX + 1` | `BadArg` |
  | 9 | with `EntropyAdd` | adds 4 bytes crediting 33 | `BadArg` |
  | 10 | with `EntropyAdd` | adds 32 from an unaligned address | `BadAlign` |
  | 11 | with `EntropyAdd` | adds 32 from an address outside its memory | `BadBuffer` |
  | 12 | with `EntropyAdd` | adds 0 bytes crediting 0, prints, exits 0 | exit 0 |

  Expected: root's lines in order, with `changed=1` and `differs=1` in step
  3, and the twelve deaths. On the flat profile every row runs: each is a
  syscall-path check, which the tier keeps [read spec.md:4170-4173].
  **Mutants:** the threshold at 128 (step 2's fill answers `Ok`); a refused
  fill writing its bytes (step 1's buffer changes); the zero-length fill
  answering `Ok` before the seeded check; each right check dropped (rows 1
  and 7 live); each bound dropped (rows 2, 8, 9); the buffer check skipped
  (rows 3, 4, 10, 11); the right and the bound swapped (row 5 dies of
  `BadArg`); the copy-out skipped with `Ok` (`changed=0`); fast key erasure
  dropped in `sosrt.drbg` (`differs=0`).
- **`random_boots_differ`**, on the shipping kernel. The runner boots the
  image twice, each a fresh emulator with no `-seed`; root prints `draw: `
  and 32 hex digits of one fill. Two new case keys, `boots = 2` and `differ
  = "draw: "`, make the runner take the line starting with the prefix out
  of each boot's transcript before it holds the rest to `expect_out`, and
  fail the case unless each boot printed exactly one and the two differ. The
  draw comes from the boot's key alone: the fills' samples feed the pool,
  which is not extracted again within a case. **Mutants:** the HAL's sample
  a constant (the repetition test fails the source, the kernel prints its
  unseeded line, the fill answers `Unseeded`, no `draw:` line); `Drbg.mix`
  hashing zeros in place of the sample's word (both boots draw the same);
  the runner's comparison inverted. Under `-seed` the draws match and the
  case is red, which is its guard against a fixed seed.
- **`random_no_source`**, riscv32 only: the shipping kernel on `-cpu rv32`,
  whose root fills once. A new case key, `cpu`, replaces the value after the
  profile's `-cpu` for that case alone. Expected: the kernel's `SOS: random
  unseeded: no source` line and root's `Unseeded`. It is ruling 5 on the
  board where the source is a trap. **Mutant:** the probe's own vector
  removed (the boot stops in `kernel_fault` with mcause 2).

On the S3 smoke `random_api` and `random_boots_differ` run on the emulator's
host-random register, so they show the ops, the seam and the S3 HAL's boot
path not hanging (§1.1), and no more. `random_no_source` is riscv32's
alone.

### 6.3 The network

- **`net_svc_ids_differ`** (riscv32, arm64, flat): two boots of
  `net_svc_udp`'s image with the peer logging each DHCP xid and each DNS
  (id, port) on an `ids: ` line of its own. A third key, `differ_peer =
  "ids: "`, takes those lines out of each boot's peer log before it is held
  to `expect_peer`, and fails the case unless each boot logged at least one
  and the two boots' sets differ. It is the review's probe [read
  .sawtracker/issues/SO-184.md:243-248] made a case, red on today's
  behaviour. **Mutants:** `svc-net` filling its secret with a constant; the
  draw key taken from the ISN half.
- **Hosted, in `netserve`:** a server made with a fixed secret keys the
  stack's ISNs with bytes 0 to 15 and its draws with 16 to 31 (a test
  changing only the second half moves the xid and not an ISN). It asserts
  where a draw goes, never what it is.
- **Hosted, in `netstack`, with U8:** with fixed keys, UDP's `bind(0)`
  starts its search at the drawn port; two TCP connections to different
  remotes start from different offsets; two to the same remote take the
  bucket's next port. **Mutants:** the draw dropped (sequential ports); G's
  counter not advanced; F keyed with G's key.

### 6.4 What the board stage checks

Each stage is a board image written with `write-flash 0x0` under the
standing grant, the console captured; nothing writes flash at run time.

- **B1, the boot's seed on a part.** A stock root and a client that prints
  its first draw (32 hex digits), the boot seed's time and repetition run,
  and, reading the registers directly (the S3 is `Flat`),
  `RTC_CNTL_DIG_CLK8M_EN`, `RTC_CNTL_ENB_CK8M`, `RTC_CNTL_CK8M_FORCE_PD`,
  `ANA_CONFIG_REG`, and the SAR ADC's power and clock bits; the kernel also
  prints the `CLK_CONF` word as it found it before its own write. Reset
  twice from the bridge, and power-cycle once (the owner's hand, or the
  reviewer's on the owner's word). Expected: three different draws;
  `DIG_CLK8M_EN=1`; the SAR powered down, gated and in reset after boot; no
  repeats. The before-write word answers whether the ROM's direct boot
  leaves RC_FAST on (§1.1), and `ANA_CONFIG` the SAR block's read mask.
- **B2, the raw source.** A board-only kernel entry, since only the kernel
  can open the SAR window before the ROM's door closes (§1.1), that writes
  16 KiB of raw `RNG_DATA_REG` words, paced and unfolded, in each of four
  states: everything off (`DIG_CLK8M_EN` clear, SAR off), RC_FAST only, SAR
  on, and SAR on unpaced. Two resets each, captured. A host script, recorded
  and never asserted, compares each state's two resets: **does a state
  repeat after a reset?** That is all it can say. The register is a
  conditioned output, which passes statistical tests even when only
  pseudo-random, and min-entropy is estimated on raw noise samples (SP
  800-90B; recalled), so no capture of it can measure a rate or choose
  between §1.1's credits. A state that repeats after a reset has no
  entropy, whatever its statistics; that is the finding B2 can make.
- **B3, the cost.** CCOUNT around `RandomFill` of 32 and of 256 bytes, around
  the boot's seed, and around an extraction, at the `rom` and `pll240` clock
  keys. Recorded, never asserted: it says how long a fill masks interrupts,
  and §3.2 says what result would lower `RANDOM_FILL_MAX`.

## 7. Units

In order. Every implementer is Sonnet, so each unit is written to be built
from its own text and the files it names. Sizes: S is days, M a week or two.
"Acceptance" is the run the unit must pass under `.leadwork/locked.sh`
before review; "must not change" lists what a reviewer refuses in the diff.

| unit | what | size | needs |
|---|---|---|---|
| U1 | the gate's CPUs | S | |
| U2 | `sosrt`'s crypto and the generator, hosted | M | |
| U3 | the kernel's generator and the two ops, with no source | M | U2 |
| U4 | the sources and the boot's seed: riscv32, arm64, the S3's RC_FAST | M | U1, U3 |
| U5 | the S3's SAR window | M | U4 |
| U6 | the builder and root: `random` by default, `entropy-add` refused | S | U3 |
| U7 | the network server's secret; `netsecret` dropped | M | U4, U6 |
| U8 | RFC 6056 ephemeral ports in `netstack` | S | U7; Q2 |
| B | B1 to B3 on the part | | U5 |

U1 and U2 can run together; U5 and U6 can run together; at most two at
once. The std seam (§4.5) is a request to the sawlang lead, not a unit
here.

### U1: the gate's CPUs

- **Files:** `tools/sos_runner.py` (`ARCHES`: riscv32's `qemu_args` at line
  1311 and riscv32-flat's at 1481 gain `"-cpu", "rv32,zkr=on"`; arm64's at
  1382 changes `cortex-a53` to `neoverse-v1`, and its comment at 1377 says
  why: `FEAT_RNG`); `spec.md` §5b (4032-4050: the two QEMU command lines);
  `hal/riscv32/kernel/ABI.md` and `hal/arm64/kernel/ABI.md` (the CPU each
  board runs on, and that the kernel needs Zkr or `FEAT_RNG` to seed).
- **Tests:** none new.
- **Acceptance:** the whole `make sos-test` (three profiles and the product
  phase) passes. A case that fails only on the new CPU is a finding to
  report, not to fix in this unit.
- **Must not change:** any case, kernel, HAL or runtime source.

### U2: `sosrt`'s crypto and the generator

- **Files:** new `rt/common/src/chacha.saw` (`sosrt.chacha`: the RFC 8439
  block function and a keystream, 32-byte key, 12-byte nonce, 32-bit
  counter); `rt/common/src/blake2s.saw` (`sosrt.blake2s`: RFC 7693 BLAKE2s,
  digests of 1 to 32 bytes, keys of 0 to 32, incremental update and
  finalize); `rt/common/src/drbg.saw` (`sosrt.drbg`: `Sample`,
  `SampleState`, `Drbg` with `mix(&var self, sample: &Sample, now_ns:
  UInt64)`, `add(&var self, bytes: &[UInt8], credit_bits: UInt, now_ns:
  UInt64)`, `fill(&var self, into: &var [UInt8], now_ns: UInt64) ->
  Result<Void, DrbgError>` with `DrbgError.Unseeded`, `seeded()`,
  `source_failed()`, `source_dead()`; `SEED_BITS`, `RESEED_INTERVAL_NS`;
  §3.2 to §3.4's behaviour exactly, with every temporary wiped); and
  `rt/common/src/wipe.saw` (`sosrt.wipe(address: UInt, bytes: UInt)`:
  zero words through `UnsafeMemory<UInt32, Device>`, then any tail bytes
  through `UnsafeMemory<UInt8, Device>`). The all-zero `Drbg` must be the
  fresh one (a zero static). New tests `rt/common/tests/chacha.saw`,
  `blake2s.saw`, `drbg.saw`, `wipe.saw`, in `rt/common/tests/heap.saw`'s
  style. CLAUDE.md's repo map line for `rt/common/` names the generator.
- **Tests and mutants:** §6.1's rows and mutants, every one. The vectors are
  copied from the RFCs' text, cited by section in a comment.
- **Acceptance:** `blade test` in `rt/common`, and the mutants each red;
  `make sos-test` is not needed (nothing builds against the new modules
  yet), but the kernel must still compile on one profile (`--case
  thread_basics --arch riscv32`).
- **Must not change:** `rt/common/src/lib.saw` and `heap.saw`; any seam.
  No module imports `std` beyond what `sosrt` already does; it compiles
  freestanding.

### U3: the kernel's generator and the two ops, with no source

- **Files:** `kernel/abi/src/ops.saw` (`SystemOp.RandomFill = 13`,
  `EntropyAdd = 14`, their docs; `RANDOM_FILL_MAX`, `ENTROPY_ADD_MAX` beside
  `PIPE_BODY_BYTES`); `kernel/abi/src/rights.saw` (`SystemRight.Random = 1
  << 19`, `EntropyAdd = 1 << 20`, their docs, both in
  `root_system_rights()`); `kernel/abi/src/status.saw` (`SosStatus.Unseeded
  = 15` and its `describe`); new `kernel/core/random.saw` (`kcore.random`:
  the `Drbg` static, the source-up flag, `random_init` per §3.3,
  `random_fill` and `entropy_add` per §4.1 and §4.2, the boot line);
  `kernel/core/lib.saw` (export `random_init`); `kernel/core/dispatch.saw`
  (two `case`s, shaped as `ClockGet`'s and `ConsoleClaim`'s at 490-497 and
  566-581); every HAL's `kernel/lib.saw` (`entropy_init` answering `false`,
  and `entropy_sample` and `entropy_boot_done` that are never reached:
  `hal/riscv32`, `hal/riscv32-flat`, `hal/riscv32-esp32c3`, `hal/arm64`,
  `hal/xtensa-esp32s3`, `hal/xtensa-esp32s3-r8`); `kernel/sysapi/src/
  system.saw` and `floor.saw` (§4.4's wrappers and C exports, the wrapper
  buffers wiped with `sosrt.wipe`); new `tests/random_unseeded.saw`, new
  root and child packages `tests/random-api` and `tests/random-child` (with
  a `[sos.xtensa-esp-unknown-elf]` section each), and the case
  `random_api` in `tools/sos_runner.py`, in the S3 smoke's list too; the
  stack-peak list (`tools/sos_runner.py:19388`) gains `random_api`. Spec:
  §2.8's table and a paragraph on the generator (§3.6's promises,
  `Unseeded`, the Flat disclaimer of §3.7, `EntropyAdd`'s trust of §4.2);
  §5.7's status list (`Unseeded` (15)).
- **Not in this unit:** `kmain` does not call `random_init`; no HAL reads a
  source. So no shipping boot changes.
- **Tests and mutants:** §6.2's `random_api`, its rows and mutants.
- **Acceptance:** `--case random_api` on the three gate profiles and on the
  S3 smoke; then the whole `make sos-test` and `make sos-smoke-esp32s3`.
- **Must not change:** `kernel/main.saw`; any existing op, right or status
  number; the copy doors in `kernel/core/process.saw`.

### U4: the sources and the boot's seed

- **Files:** `hal/riscv32-common/kernel/trap.S` (§1.2's `sos_seed_read`,
  aligned as shown) and `kernel/lib.saw` (its `extern "C"` declaration and
  a Saw reader returning the word and whether it trapped);
  `hal/riscv32/kernel/lib.saw` (the virt board's `entropy_*` per §3.3);
  `hal/riscv32-flat/kernel/lib.saw` (re-export); `hal/riscv32-esp32c3/
  kernel/lib.saw` (no source; it must not call the probe);
  `hal/arm64/kernel/sink.c` (two leaves, `ID_AA64ISAR0_EL1` and `RNDRRS`
  answering the value and NZCV.Z, by encoding) and `lib.saw`;
  `hal/xtensa-esp32s3/kernel/lib.saw` (steps 1 and 2 of §1.1, the paced,
  folded read crediting 1, `wait` waiting out the gap on `timer_now_ns`)
  and `hal/xtensa-esp32s3-r8/kernel/lib.saw` (re-export);
  `kernel/main.saw` (`random_init()` after `memory_init`, with a comment
  saying it precedes the loader); `tools/sos_runner.py` (the `boots` and
  `differ` keys in `_check`'s caller [read tools/sos_runner.py:21632], and
  the `cpu` key in `_run_qemu` [read tools/sos_runner.py:21218-21252], each
  with a docstring; the cases
  `random_boots_differ` on the gate and the S3 smoke and `random_no_source`
  on riscv32); a root package `tests/random-draw`. Board facts:
  `hal/riscv32-common/README.md` (the probe, and why it is shared while the
  choice is the board's), `hal/riscv32/kernel/ABI.md`,
  `hal/arm64/kernel/ABI.md`, and `hal/xtensa-esp32s3/ABI.md` (the RNG
  section: the register, the gate bit, `DIG_CLK8M_EN` and that the kernel
  owns it, the pacing and the credit). Spec: §6's sentence (§7, spec text);
  §5b.
- **Tests and mutants:** §6.2's `random_boots_differ` and
  `random_no_source`, with their mutants; the probe's mutant.
- **Acceptance:** the new cases on every profile they name; then the whole
  `make sos-test` and `make sos-smoke-esp32s3`. A shipping boot prints
  nothing new on any gate profile or the S3 smoke: a case that now sees a
  `SOS: random` line is a red the unit fixes in the HAL, not in the case.
- **Must not change:** `sosrt.drbg`'s behaviour (a bug found there is a
  report, fixed in U2's files with U2's tests); `trap_entry` and
  `kernel_fault`; any case's expectation.

### U5: the S3's SAR window

- **Files:** `hal/xtensa-esp32s3/kernel/lib.saw` (§1.1's step 3: the 26
  writes and four analog-bus writes in, then the 5 writes and four out, in
  IDF's order [read bootloader_random_esp32s3.c:25-96], the analog writes
  through `analog_write_mask` [read keys/clock-common/lib.saw:326-333] or a
  leaf of the same shape; crediting 4 while the window is open;
  `entropy_boot_done` closing it); `hal/xtensa-esp32s3/ABI.md` (each word
  with its IDF source, as §14's tables do; that the window ends with the SAR
  ADC gated and in reset and what a later ADC driver must do; the
  `ANA_CONFIG` word read on the emulator after the first masked write); a
  board-only kernel entry for B2 and B1's image under
  `.leadwork/rng/board/` (not in the gate).
- **Tests:** the S3 smoke's three random cases still pass (the emulator
  drops the SAR's writes); a smoke line, printed and not asserted, of the
  `ANA_CONFIG` word.
- **Acceptance:** `make sos-smoke-esp32s3`; the B1 image builds.
- **Must not change:** the clock keys; `sos_windowed_call`; the ROM door's
  close.

### U6: the builder and root

- **Files:** `tools/sosimage/src/declaration.saw` (`random` in `child_rights`
  and `console_rights` at 350-362, the refusal texts at 380-392 naming it,
  and `entropy-add` refused by name in any declaration and any `[system]`);
  `tools/sosimage/src/plan.saw` (`right_word`, 186-195); `root/bootplan/
  src/lib.saw` (`RightName.Random`, 186-198); `root/src/main.saw` (its bit,
  near 432); the builder's tests under `tools/sosimage/tests/` (a record
  naming `random`, a default holding it, `entropy-add` refused in each
  place). Spec §12's launch convention [read spec.md:6407-6445].
- **Tests and mutants:** the builder's new rows; mutants: `random` left out
  of the default; `entropy-add` admitted in a declaration.
- **Acceptance:** `blade test` in `tools/sosimage`; the whole `make
  sos-test` (every description in the tree is read clean, and the product
  phase).
- **Must not change:** any right's bit; `console`'s rules.

### U7: the network server's secret

- **Files:** `drivers/svc-net/src/main.saw` (draw 32 bytes in `start`
  before the server, the retry of §5 with its line and a one-shot Timer;
  the hazard section at 72-81 replaced); `drivers/svc-net/process.toml`
  (`random` in the System record; `netsecret` out of `[build]` and its
  comment); `drivers/netserve/src/server.saw` (`Server.init` takes
  `&[UInt8; SECRET_BYTES]`, the halves of §5; the `draw` docs);
  `drivers/netstack/src/lib.saw` (the hazard section at 23-31); every image
  in `tests/images/` naming `netsecret`; `tests/images/svcnet/secret.saw`
  deleted; `tools/netpeer/src/peer.saw` (the `ids: ` lines);
  `tools/sos_runner.py` (`differ_peer`; the case `net_svc_ids_differ`; any
  `inputs` naming `netsecret`); `templates/product` and `tests/product` if a
  search finds the input there. `netserve`'s hosted tests for §6.3.
- **Tests and mutants:** §6.3's first two items.
- **Acceptance:** the `net_` cases on the three gate profiles, `blade test`
  in `drivers/netserve` and `tools/netpeer`, then the whole `make
  sos-test`.
- **Must not change:** `netstack`'s ISN function; the peer's existing log
  lines.

### U8: ephemeral ports

- **Files:** `drivers/netstack/src/udp.saw`, `tcpconn.saw`, `lib.saw`
  (`Stack.ports`), `drivers/netserve/src/server.saw` and `svc-net` (the
  secret to 64 bytes), with §6.3's hosted rows.
- **Acceptance:** `blade test` in `drivers/netstack` and `drivers/netserve`,
  the `net_` cases on the gate.
- **Must not change:** the DNS port draw in `netserve`.

**Spec text**, by the unit that writes it:

- §2.8 (U3): the two ops and two rights in the System table; a paragraph on
  the generator: what a fill promises (§3.6), `Unseeded`, the Flat
  disclaimer (§3.7), `EntropyAdd`'s trust (§4.2) and that the right is
  root's.
- §5.7 (U3): `Unseeded` (15), a status because the caller cannot see the
  source.
- §6 (U4): "The kernel knows objects, handles, rights, threads, memory
  words, and nothing else" gains its exception: the random generator and
  the board's entropy source, which the kernel reads where it is a register
  or an instruction and brings up at boot where that is all it needs (the
  S3's SAR window); a source behind a transport is a driver that feeds
  `EntropyAdd`.
- §5b (U1, U4): riscv32 and flat run `zkr=on`, arm64 `neoverse-v1`; the
  S3's row names its RNG and the sources the HAL turns on.
- §12 (U6): `random` among the defaults; `entropy-add` no declaration's or
  image's.
- §11 (U4): a per-process generator and a virtio-rng driver, not built; the
  S3's credits are margins no board measurement has checked.

## 8. Questions for the owner

1. **The S3's credits.** 4 bits a paced word with the SAR ADC on, 1 with
   RC_FAST alone (§1.1), against IDF's own estimate of about 23 with the
   ADC on. No board stage can measure them (§6.4, B2). Do they stand as
   margins?
2. **Ephemeral ports (U8).** RFC 6056's port selection is the stack's
   matter more than the generator's. Is it in this epic, or networking's?

## 9. The review threads

| thread | what changed, and where, or why nothing did |
|---|---|
| t1 | Ruling 5 holds on riscv32: the first seed read runs behind a vector of the probe's own, so a CPU without Zkr runs unseeded [probed, P11] (§1.2). The probe is `rv32core`'s; the board chooses, and the C3's `entropy_init` answers no source without executing the CSR (§1.2, §1.4). A `random_no_source` case holds it (§6.2). |
| t2 | The test runs on `Fresh` samples only; `Pending` neither extends nor breaks a run; `last` starts empty; the cutoff is `1 + ⌈20/H⌉` from the sample's credit; a failed source still lets `EntropyAdd` credit (§3.3; hosted rows, §6.1). The unseeded case runs on a kernel that never samples, so its counts are exact (§6.2). |
| t3 | Eight analog-bus writes (§1.1, U5). The bootloader's rate is a word per 80 × 23 cycles, with IDF's 1-bit-per-40-APB-cycles estimate cited (§1.1). The `I2C_SAR_M` release is dropped: the ROM's read stores the bus word itself, as in IDF's bootloader; the S3 unit records the word on the emulator, and B1 on the part (§1.1). |
| t4 | `esp_clk_init` powers the oscillator only; `DIG_CLK8M_EN` is the bootloader's (§1.1). The kernel owns the bit and no driver clears it (§1.1, U4's `ABI.md`). B1 prints `ENB_CK8M` and `CK8M_FORCE_PD` (§6.4). The window leaves the SAR gated and in reset, recorded for a later ADC driver (§1.1, U5). |
| t5 | "Today" is conditional on B1: pseudo-random if the ROM leaves `DIG_CLK8M_EN` clear, RC_FAST-sourced if it sets it (§1.1). |
| t6 | The boot's sample waits out the gap (`wait: true`), as IDF's loops do, so a live S3 never runs out; the limit counts samples, 4,096 (§3.3). The RC_FAST-only branch's credit and time are in §1.1's table: 256 words, about 5.9 ms. |
| t7 | `svc-net` retries on `Unseeded` and does not give up (§5). One status serves a dead and a slow source because the caller's action is the same; the boot line tells the operator (§3.5). §3.5 says the program that draws is the network. |
| t8 | The substitution claim is dropped (§4.3). It stays a right because every gate is a right named for its op; an object would be a handle on a singleton (§4.3). What withholding denies is stated per board: riscv32's isolated tier in full [probed, P11], arm64 not hardware randomness [probed, P12], Flat not the state (§4.3). |
| t9 | `entropy-add` is refused in any declaration and any image's `[system]`; only a hand-written launcher gives it, and a feeder's grant will be an image's (§4.3, U6). The seeded-pool case and the old-key bound are in §4.2. |
| t10 | Every temporary is wiped, listed against Linux's (§3.6); the wipe is volatile Device-view stores [probed, P13]; the wrapper's buffer is per call and wiped (§4.4). |
| t11 | `-seed` repeats a boot's draws, not the run, and the device tree's seed too (§1.5). The two-boot case fails closed under it, and that is the guard (§6.2). Q6's reproduction argument went with the ruling. |
| t12 | U7 needs U6 (§7). Harness kernels are not seeded, and the unseeded case is built on that (§0.3, §3.3). The units are re-cut so no shipping boot prints a new line between them: U3 adds the API without calling `random_init`, and U4 gives every board that boots a source in the same unit, the S3's RC_FAST included (§7). |
| t13 | The spec's §6 sentence is amended, naming the S3's boot window (§2.2, §7 spec text). |
| t14 | Flat lets a process write the state too; on Flat the promises hold against remote parties only (§0.14, §3.7). |
| t15 | B2 says only whether a state repeats after a reset, and runs as a kernel entry (§6.4); the credits are Q1. TCP takes RFC 6056's Algorithm 4, with its keys named (§5, U8). The schedule is presented as the design's own, first reseed no sooner than 60 s (§3.1). `EntropyAdd`'s bound, buffer faults and zero length, and the refusal order, are cases; a zero-length fill answers `Unseeded` when unseeded; the add wrapper copies aligned (§4.1, §4.2, §4.4, §6.2). RFC 8439 A.1 #1 and #2 are added; the keyed BLAKE2s vectors are RFC 7693 Appendix E's self-test (§6.1). SMP is §3.8. The 256-byte bound's reasons and B3's threshold are in §3.2. The radio's draw rate is R2b's to measure (§5). The C3 address is read, RC_FAST's frequency is IDF's, P12 probes `RNDRRS`, the SYSTIMER ordering reason is gone (§3.3), and FIPS's entropy-source requirement is noted (§3.1). |
