# SO-103: networking on the ESP32-S3 (design, revision 3)

Scope: an architecture for networking in sawos (processes, what each holds,
the protocols between them), and what it takes to wrap Espressif's closed
radio libraries on the ESP32-S3, against the tree at sawos main `bd41ff18`
(sawlang pin 0.25.0, `b5b73b1a`). Nothing of Espressif's was executed or
linked into anything that runs; the libraries were inspected with tools only.

Conventions. `[read F:L]` cites a file and line read; `[ran ...]` a command
run, with its output in `.leadwork/SO-103/r3-evidence/`; UNVERIFIED marks a
claim that was neither. "Believed" marks an estimate with no measurement
behind it. Paths without a prefix are in the sawos tree. `$S` is the scratch
directory the commands ran in,
`/private/tmp/claude-501/-Users-shawn-Projects-sawos/34c0d76b-723c-482d-939f-716d368f6e5c/scratchpad/so103r3`;
its scripts and image descriptions are copied into `r3-evidence/scripts/`
and `r3-evidence/img/`. `$T` is the toolchain checkout,
`.toolchains/b5b73b1a4e810919fb163ffce51468d0f4707727`.

The library set this revision inspects is the one ESP-IDF v5.4.1 pins:

```
esp-idf          v5.4.1   4c2820d377d1375e787bcef612f0c32c1427d183
esp32-wifi-lib   (IDF's)  3b8d9c40491730667c835dcbb03e1c224ba19941
esp-phy-lib      (IDF's)  aa6bac1e0a83ea70fa3f03a72041efddaeb7b898
esp-coex-lib     (IDF's)  bd19cd56bc0831a33d1fcad338f32859f6fd7d45
esp32c3-bt-lib   (IDF's)  aaf54a5f7e122db70b4a7ff02d2617858d43f649
esp32-bt-lib     (IDF's)  921944f3363a9697872a0c7d04e776b4ae5257fc
mask ROM ELF     esp32s3_rev0_rom.elf (esp-rom-elfs 20241011, this machine)
```

The S3's BLE controller is `esp32c3-bt-lib`'s `esp32s3/` directory (IDF's
`components/bt/controller/lib_esp32c3_family`); `esp32-bt-lib` is the plain
ESP32's controller, inspected for that board only (§2.1). Each commit is
the submodule entry of IDF v5.4.1's tree [ran `git ls-tree HEAD` on the
submodule paths of a v5.4.1 checkout], and each library's `esp32s3/`
directory was fetched over HTTPS from Espressif's public repository at that
commit [ran `$S/scripts/fetchall.sh`]. The IDF glue cited below was fetched
from the `v5.4.1` tag [ran `$S/scripts/rawget.py`], into `$S/dl/idf541/`.

What this design depends on, as built: the priority scheduler of spec §7
(SO-148), SMP on the S3 (SO-170), windowed threads and FP state (SO-112,
SO-126, SO-179), the clock keys (SO-113, SO-132, SO-147), per-process limits
(SO-105), the PSRAM board (SO-102), the images and packaging of SO-95, the
UART driver (SO-165), the randomness source (SO-185) and Track A
(`drivers/netstack`, `netserve`, `svc-net`, `svc-virtio-net` and the
protocol packages).

---

## 1. Verdict

**Go.** Nothing in the libraries at v5.4.1 rules out wrapping them, and the
kernel provides what revision 2 made conditions of the plan. What is left
before the radio's board stages is board description, image layout and one
measurement on the part, not kernel mechanism.

### 1.1 The conditions, against the tree

```
condition                       state             what the radio gets
1 windowed processes            done              windowed C and Saw in one
                                                  process (§3)
2 priority scheduler, ceiling   done differently  8 levels, bands, preemption
                                                  on wake, a per-thread
                                                  section; exclusion on one
                                                  core only (rule 4.5)
3 clock and memory-SPI          done              pll160 and pll240 keys, APB
                                                  at 80 MHz on both (§4.5)
4 per-process numbers           mostly done       handles to 128, pools,
                                                  ceilings; grant budget
                                                  still 16 (enough for Wi-Fi
                                                  alone, not with BLE)
5 kernel SRAM                   done differently  the networking slab totals
                                                  link with 5.2 KiB left on
                                                  the R8 (§4.6.1)
6 process SRAM                  open, measured    102.5 KiB on the R8 beside
                                                  the box; Wi-Fi alone fits,
                                                  both radios need K8 (§4.6.2)
```

1. **Windowed processes: done.** The kernel has the window overflow and
   underflow handlers and the Alloca exception [read
   hal/xtensa-common/kernel/trap.S:241, :248, :255, :487], a 64-register
   frame and windowed thread start (SO-112), and windowed Saw processes run
   in the S3 smoke (SO-126; `windowed_process`, `windowed_alloca`,
   `windowed_saw_threads`, `windowed_spill_fault*`, `windowed_fill_fault*`
   [read tools/sos_runner.py:29081, :29103, :29143, :29249]). W0 is done:
   sawlang's freestanding suite has an `xtensa-windowed` row [read
   $T/CLAUDE.md:196, $T/tools/freestanding_runner.py:110]. FP and `BR` per
   thread are done (SO-179; spec §7's ESP32-S3 paragraph [read
   hal/xtensa-common/kernel/lib.saw:440]). Rule 3.1's two gates are met, so
   the radio may hold Saw (§3.3).
2. **The priority scheduler: done, with the ceiling done differently.**
   §4.3 has the detail. The radio gets eight system levels and a full band
   map, strict priority with preemption on wake, an inheritance lock, park
   and wake by thread ID with deadlines, and the latency record of
   requirement 4.2. The ceiling is the section word, which is per thread and
   defers preemption on its own core only. It meets requirement 4.1 only
   while every thread of the radio runs on one core, so rule 4.5 puts the
   radio on core 0 alone.
3. **The clock: done.** Every item of requirement 4.3 is met by the `pll160`
   and `pll240` keys and the flash keys (§4.5), and the clock was measured
   on the part (ABI.md §14h). The radio's images use `pll240`, which keeps
   APB at 80 MHz.
4. **Per-process numbers: mostly done.** A process's handle table grows by
   blocks of 16 to 128 handles [ran `sosimage slabs`: `handles=32
   handle_block=16 table_blocks=6`]; rights are capped by a declaration's
   `[ceilings]`; a pool is bound to a process by the image (`pools`,
   `heap-ram`); an image's `[limits]` raises each slab (SO-105, SO-120,
   SO-125). The grant-row budget is 16 on every Xtensa board [read
   hal/xtensa-common/kernel/lib.saw:136]. The radio needs 14 rows for Wi-Fi
   alone and 17 with BLE (§4.4), so Wi-Fi alone fits and BLE waits for the
   budget of 20 the owner ruled (K5).
5. **Kernel SRAM: done differently.** The S3's kernel stack is 16 KiB [read
   hal/xtensa-esp32s3/kernel/esp32s3.ld:125], and its measured peak is 2,336
   bytes. An image with the networking slab totals the owner ruled links
   with 5,360 bytes of kernel DRAM left on the S3 and 5,232 on the R8, at
   `pll240`, `qio80` and the default `hot` key [ran, §4.6.1]. Four levers
   remain unused (§4.6.1).
6. **Process SRAM: open, and measured.** On the R8, beside the box, the radio
   has 104,932 bytes (102.5 KiB) of internal SRAM if the console's UART
   driver is not in SRAM too, 73,876 if it is (§4.6.2). Wi-Fi alone at IDF's
   minimum rank, its frame buffers in PSRAM, fits the first and is marginal
   in the second. Wi-Fi and BLE together beside the box need root's region
   cut to its measured need (K8), which frees 64 KiB. A radio test image
   without the box has 125.2 KiB and needs neither.

### 1.2 The conditions left open

- **The ROM's reserved RAM** (0x3FCE_EE34 to 0x3FCF_0000) is inside the
  S3's process range [read hal/xtensa-esp32s3/kernel/lib.saw:202-203,
  hal/xtensa-esp32s3/board.toml:41], which the builder fills with regions
  and pools. Rule 2.1 holds as a requirement on K5.
- **The radio's flash.** A process slot is 128 KiB on both S3 boards [read
  hal/xtensa-esp32s3/board.toml:69; ran `sosimage build`, which placed each
  child at `slot=...+0x20000`], and a station's libraries alone are 0.37 MiB
  before `--gc-sections` (§2.1), its glue and supplicant believed to add 0.2
  to 0.3 MiB (§5.6). K7 sizes a slot from the link.
- **Interrupt delivery on the part is unmeasured.** The latency record
  exists; nothing has read it on silicon. An IPC round trip, four traps,
  costs about 100,000 cycles warm at 240 MHz on the part (SO-197's board
  table), so one trap and switch is believed to cost about 25,000 cycles,
  near 100 µs. IDF's handlers run within microseconds of the fire. Stage L0
  measures it before any radio traffic (§4.3, §7.3).
- **Process SRAM for both radios beside the box** (item 6 above): K8.

**The stacks:** TCP/IP in Saw is built through A6, with A5d's remainder and
A7 left (§6.1); the BLE host in Saw is not started (§6.2). **The first radio
belongs on the S3, on the R8 board.**

---

## 2. The radio libraries as they are

### 2.1 Files and sizes

The ESP32-S3 directories at IDF v5.4.1's pins: archive bytes, objects, and
the sum of allocatable sections over every member, from `llvm-readelf -S`,
before `--gc-sections` (an upper bound) [ran `$S/scripts/libscan.py dl/v541
an/v541 <IDF v5.4.1 components/esp_rom/esp32s3/ld>`;
`r3-evidence/an/tables.txt`]:

```
archive              bytes   objs   alloc    text  rodata  data+bss  RAM-code*
wifi libcore          4760     1      402     306      59       37        0
wifi libnet80211   1356580    51   230203  180144   34116     8938     7005
wifi libpp          705122    30    96466   53071    6705     4384    32306
wifi libmesh        972968    15   223496  179705   39635     4156        0
wifi libespnow       55966     2    10725    8878    1775       72        0
wifi libsmartconfig 189142     8    42903   36699    5507      697        0
wifi libwapi         52538     3    10873    8058    2807        8        0
phy  libphy         251910    22    51149   42218    2750      736     5445
phy  libbtbb         19818     1     4470    4016     153        0      301
phy  librftest      256014     7    54895   45798    8848      249        0
phy  libbttestmode  229164     8    45619   41613    3602      404        0
phy  librfate        23238     1     6123    5221     901        1        0
coex libcoexist     105576    10     9216    6111     481     1889      735
bt   libbtdm_app   1501864    98   268967  231818   13261     1420    22468
bt   libbtdm_app_flash
                   1675828    98   259786  243210   14714     1435      427
```

`*` RAM-code is every section IDF's linker fragments may place in IRAM:
`.iram1`, `.wifi0iram`, `.wifirxiram`, `.wifislprxiram`, `.wifislpiram`,
`.wifiorslpiram`, `.wifiextrairam`, `.coexiram`. "data+bss" is `.data`,
`.bss` and `.dram1`; text includes `.literal`, rodata every `.rodata*`.

A station links `libcore`, `libnet80211`, `libpp`, `libphy` and
`libcoexist`: 387,436 bytes allocatable before `--gc-sections`, 15,984 of
them data and bss. BLE adds `libbtdm_app` (or its `_flash` variant) and
`libbtbb`: 273,437 more, 1,420 of them data and bss. Mesh, ESP-NOW,
smartconfig, WAPI, RF test, BT test mode and `librfate` are optional. Every
repository is Apache-2.0 (each one's `LICENSE`).

The plain ESP32's controller, `esp32-bt-lib`'s `esp32/libbtdm_app.a`, is
827,878 bytes in 71 objects, every one `ABI=0`, with 678 `entry` and no
`ret`, `ret.n`, `call0` or `callx0` [ran `xtensa-esp-elf-objdump -d` and
`xtensa-esp-elf-readelf -p .xtensa.info` on each member]. It is windowed as
the S3's is; nothing below plans it.

### 2.2 The calling convention: windowed

1. **The ELF says so.** All 355 objects of the fifteen archives above carry
   `.xtensa.info` reading `ABI=0`, the windowed ABI.
2. **The code says so** (GNU `objdump -d`, xtensa-esp-elf 15.2.0):

   ```
   library        entry  retw/retw.n  ret/ret.n  call0/callx0  call4..callx12
   libnet80211     1148      1600         0           0             4626
   libpp            876      1058         0           0             1742
   libphy           282       302         0           0             1086
   libcoexist        93       217         0           0              150
   libcore            4         6         0           0               10
   libbtdm_app     1485      1914         0           0             6613
   libbtbb           26        26         0           0               23
   ```

3. **Every other integrator is windowed** (esp-radio under Rust's windowed
   target, NuttX, IDF's FreeRTOS port), and Espressif ships one archive set
   per chip.

### 2.3 What else the code uses

- **No privileged or interrupt-control instruction** in any archive but
  `libwapi`'s `wsr.lbeg`/`wsr.lend` and one `isync`: no `rsil`, `waiti`,
  `rfe`, `s32c1i` or `ee.*` anywhere. Every mask and critical section goes
  through the adapter tables.
- **Zero-overhead loops** in the libraries; the kernel's frame carries
  `LBEG`, `LEND` and `LCOUNT` (ABI.md §7c).
- **Floating point:** 121 FP instructions in `libpp`, 53 in `libmesh`, 2 in
  `librftest`; **boolean-register** instructions in `libpp` (6) and
  `libmesh` (8).
- **`movsp`** in `libpp`, `librftest` and `libbttestmode` (4 each): the
  Alloca exception, which the kernel handles [read
  hal/xtensa-common/kernel/trap.S:487].
- No MAC16 instruction.

### 2.4 Undefined symbols, grouped by who supplies them

Union of undefined minus union of defined over each set, each name looked up
in IDF v5.4.1's ROM scripts (`components/esp_rom/esp32s3/ld/*.ld`) and
classified by the script it is in and its address [ran `libscan.py`; the
lists are `r3-evidence/an/v541/undef-*.txt`]:

```
set                     total  ROM fn  ROM RAM  ROM rodata  libc  libgcc  other
Wi-Fi (core, net80211,
  pp, phy, coexist)       122     11       60         3      12      14     22
BLE (btdm_app, btbb,
  phy, coexist)           149      9       80        42       8       6      4
both                      240     14      134        45      12      14     21
```

"libc" is a name in a ROM `newlib` script or a C library name the libraries
call (`free`, `puts`, `sprintf`, the string functions); "libgcc" a name in
the ROM's `libgcc` script or a libgcc helper.

1. **The adapter tables, reached through fixed ROM RAM.** The libraries load
   table pointers from words the ROM reserves: `g_osi_funcs_p`
   (0x3FCE_F940), `g_coa_funcs_p` (0x3FCE_F824) and the rest of the 134 ROM
   RAM names, between 0x3FCE_F820 and 0x3FCE_FFA8. The tables are IDF source
   at v5.4.1: `wifi_osi_funcs_t` at `ESP_WIFI_OS_ADAPTER_VERSION` 8, 118
   initialisers [read $S/dl/idf541/components/esp_wifi/include/esp_private/
   wifi_os_adapter.h:20; esp_wifi/esp32s3/esp_adapter.c]; the coexistence
   adapter at `COEX_ADAPTER_VERSION` 2, 18 [read
   esp_coex/include/private/esp_coexist_adapter.h:16]; the BT controller's
   `osi_funcs_t` at `OSI_VERSION` 0x00010009, 60 [read
   bt/controller/esp32c3/bt.c:121-122]. A table's version is its library's:
   the adapter is written for one IDF release and that release's libraries.
2. **ROM code called directly:** 11 functions for Wi-Fi
   (`phy_get_romfuncs`, `rom_phy_param_addr`, `ets_delay_us`,
   `esp_pp_rom_version_get`, `ets_backup_dma_copy`, `roundup2`, ...) and 9
   for BLE (`ets_printf`, `gpio_matrix_out`, `bt_rf_coex_get_dft_cfg`, ...).
3. **ROM copies of library functions.** The ROM scripts assign addresses to
   names the archives also define: 227 in the Wi-Fi set, all in
   `esp32s3.rom.ld` and as plain assignments, not `PROVIDE` (for example
   `ppEnqueueRxq = 0x40005598`, `lmacRxDone = 0x400053ac`); 983 in the BLE
   set, 809 of them in `esp32s3.rom.bt_funcs.ld` and the rest in the
   `esp32s3.rom.ble_*.ld` scripts and `esp32s3.rom.ld` [read
   `r3-evidence/an/v541/romcopies-*.txt`]. IDF links these scripts, so the
   ROM's copy is the one that runs. Whether `ld.lld` resolves each as GNU ld
   does is R1's check (§10.4).
4. **The C library and libgcc:** string functions, `free`, `puts`,
   `sprintf`, and libgcc's float and 64-bit helpers. The ROM's `newlib` and
   `libgcc` scripts supply most; the adapter supplies `free` and the print
   family.
5. **IDF glue the libraries name** (Wi-Fi's 22 "other"): `WIFI_EVENT`, the
   `*_printf` hooks, `phy_enter_critical` and `phy_exit_critical`,
   `hexstr2bin`, and fifteen mesh hooks a station never reaches.
6. **Glue they need and do not name:** PHY bring-up (`phy_init.c`), the PHY
   init data, Wi-Fi init (`wifi_init.c`), the modem clock and reset code, the
   eFuse MAC read, timers, the event loop, NVS, and for WPA2 the supplicant
   (`components/wpa_supplicant`) with its crypto.

### 2.5 Sections that must live somewhere particular

- **The ROM's RAM.** The ROM's Wi-Fi, PHY, coexistence and BT code keeps
  state in DRAM it reserves: `_bss_start_interface_rom_coexist` at
  0x3FCE_F820, `_bss_start_interface_rom_net80211` at 0x3FCE_F838,
  `_bss_start_interface_bluetooth` at 0x3FCE_FA14 [ran `llvm-nm
  esp32s3_rev0_rom.elf`], up to 0x3FCF_0000; IDF keeps the range from the
  ROM layout's `dram0_rtos_reserved_start`, 0x3FCE_EE34, for the
  application's life. **Rule 2.1:** on every S3 board and in every image,
  0x3FCE_EE34 to 0x3FCF_0000 (4,556 bytes) is outside every process range
  and every pool. On the Flat tier the radio reaches it by absolute address,
  as the libraries do, with no grant; a protected tier would grant it to the
  one process that names it. The S3's process range runs to `RAM_TOP`,
  0x3FCF_0000 [read hal/xtensa-esp32s3/kernel/lib.saw:203], and the builder
  may place a region or a pool over the ROM's range, so an image that runs
  the radio needs K5 first.
- **IRAM is a speed choice.** IDF's default scheme sends the `.wifi*iram`
  sections to flash text (`esp_wifi/linker.lf`); sawos never writes flash at
  run time, and no library names a cache or SPI-flash ROM function. **Rule
  2.2:** the radio's code, its RAM-code sections included, runs in place from
  flash like every process's. A station's RAM-code is 45,491 bytes before
  `--gc-sections`, all of it in the slot.
- **DMA-reachable data is internal SRAM:** the adapter's `*_internal`
  allocations and the static RX buffers. The `_wifi_malloc` family takes
  PSRAM when IDF's `CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP` is set [read
  $S/dl/idf541/components/esp_wifi/esp32s3/esp_adapter.c:68-104], which is
  what puts the dynamic frame buffers in PSRAM (§4.6.2).
- **Interrupt sources:** `WIFI_MAC` 0, `WIFI_PWR` 2, `BT_BB` 5, `RWBLE` 8
  [read IDF v5.4.1 components/soc/esp32s3/include/soc/interrupts.h:18-26].

### 2.6 eFuses and non-volatile storage

**eFuses: reads only, as far as a binary can show.** A scan of every
word-aligned word of every PROGBITS section [ran `$S/scripts/mmio.py`;
`r3-evidence/an/mmio-v541.txt`] finds four eFuse addresses in `libphy`
(0x6000_7044, 0x6000_7048, 0x6000_7050, 0x6000_715C) and two in `libpp`
(0x6000_7044, 0x6000_7048): the MAC and system-data read registers. No
write, command or programming register occurs. Every word in the SPI flash
controllers' pages (0x6000_2000 to 0x6000_3FFF) is off a word boundary, so
none is a register address. A computed address or a call through a pointer
is not excluded by a literal scan.

**Non-volatile storage: none needed.** The libraries reach NVS only through
`_nvs_*` table entries, and `nvs_enable = 0` keeps the Wi-Fi configuration
out of it. With `CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE` off,
`phy_init.c` does a full calibration and touches no NVS [read
$S/dl/idf541/components/esp_phy/src/phy_init.c:874]. **Rule 2.3:** the
radio's `_nvs_*` entries keep values in RAM, never flash, and print a line on
the first write.

### 2.7 What the libraries touch directly

Peripheral pages whose addresses occur as literal words (occurrences; a
count of 1 may be a coincidental constant) [`mmio-v541.txt`]:

```
libpp        0x6003_3000 (226)  0x6003_4000 (42)  0x6003_5000 (161)  Wi-Fi MAC
libnet80211  0x6003_5000 (30)
libphy       0x6000_6000 FE (126)  0x6001_C000 NRX/BB (96)
             0x6000_E000 analog I2C (64)  0x6000_8000 RTC_CNTL (13)
             0x6001_D000 BB (9)  0x6002_6000 APB_CTRL (7)  eFuse reads (4)
             0x600C_0000 SYSTEM (1)
libbtbb      0x6001_1000 BT (40)  0x6001_C000 (19)  0x6003_5000 (12)
             0x6000_E000 (4)
libbtdm_app  0x6003_1000 (199)  0x6001_1000 BT (29)  0x6004_2000 (14)
             0x600C_0000 SYSTEM (2)
libcoexist   0x6003_5000 (9)  0x6003_3000 (2)
```

The addresses are absolute in the code, so the radio's windows sit at their
physical addresses on any tier, and the libraries' own writes to RTC_CNTL,
APB_CTRL and SYSTEM reach those blocks directly.

---

## 3. The calling convention

### 3.1 The radio process is one windowed program

Everything linked into the radio is compiled windowed: the archives, the
adapter in C, the syscall stub, `sosrt`'s C support, and Saw. A package
states it in its manifest, `[sos.xtensa-esp-unknown-elf] target-features =
"+windowed"`, as each windowed test package of the S3 smoke does [read
tests/xtensa-windowed-child/Saw.toml:17]. The kernel stays call0 and runs
windowed threads beside call0 ones (ABI.md §7d): the window handlers, the
Alloca exception, a 64-register frame inside the 512-byte slot, windowed
thread start, and a double exception in a window handler charged to the
process. Every S3 switch saves the 64 registers; SO-115 (open) would make
that lazy.

Thunks between call0 and windowed code, call0 builds from Espressif (the
owner ruled that nothing is asked of Espressif), converting the objects, and
an all-C radio with Saw behind a pipe are rejected (§11.1).

### 3.2 The rest of the thread state

**FP and `BR`.** A thread's f0..f15, `FCR` and `FSR` live after its frame,
loaded on its first FP instruction (EXCCAUSE 32) and saved at a switch while
active; `BR` is in the trap frame (spec §7). `libpp`'s FP code needs nothing
more. **Word atomics:** the libraries use none.

### 3.3 Windowed Saw in the radio

**Rule 3.1:** the radio may hold windowed Saw. Its serve loop, the protocol
servers and the glue that is not IDF source are Saw; the adapter tables and
IDF's glue are C.

---

## 4. What the libraries need from an operating system

### 4.1 The adapter, group by group

The radio implements the three tables in C, compiled windowed, over sawos
objects:

```
group (table entries)           sawos realisation
tasks: create, delete, delay,   a thread per task, its stack from the
  yield, current, max prio      process's internal arena; its band from the
                                requested FreeRTOS priority (§4.3)
semaphores, queues, event       process-local objects; a blocked thread
  groups, thread sem            parks with PARK_OP and is woken by
                                THREAD_WAKE_OP with its ID (§4.2)
mutexes                         sos.Lock, the inheritance lock
timeouts on any of the above    the thread's wait word: a deadline on the
                                Monotonic clock, answered TimedOut
software timers (setfn, arm,    a deadline list; the timer thread parks to
  arm_us, disarm, done)         the earliest and runs the callbacks
time                            the Clock, microseconds
memory: malloc, *_internal,     two arenas: the process's region (internal,
  wifi_malloc, free heap        DMA-capable) and a PSRAM pool (§4.4)
critical sections               the section, under rule 4.5 (§4.3)
interrupts: set_intr, set_isr,  root binds the lines and gives the
  ints_on/off, is_from_isr,     Interrupts; interrupt threads run the
  BT interrupt_alloc/enable     registered handlers (§4.3)
event post (WIFI_EVENT ...)     a queue the serve thread drains into
                                protocol notifications (§5)
random                          SystemOp random fill (the `random` right)
read_mac                        eFuse RD_MAC_SPI_SYS_0/1 reads
logging                         a small vsnprintf; out through debug_print
storage: nvs_*                  RAM only (rule 2.3)
phy enable, clocks, reset MAC   IDF's esp_phy and modem-clock code, ported
coex hooks; BT sleep hooks      IDF's coex adapter; BT modem sleep off
IPC to the other core           unused: one core, IDF's UNICORE paths
```

### 4.2 Userspace RTOS objects

The libraries never block in a kernel sense; they call `_semphr_take` and
friends, and the adapter decides what blocking means. A semaphore or a queue
is a process-local object with a list of waiting thread IDs. A take that must
wait records the caller and parks (`sos_park`), its wait word holding the
timeout's deadline, or `UInt64.max` for none; a give wakes the first waiter
with `sos_thread_wake(id)`. A wake made before the park is latched and
answers the next wakeable park at once, so no give is lost between a
waiter's check and its park [read kernel/abi/src/ops.saw:209-230; spec §7,
"Deadlines and wakes: the wait word"; kernel/sysapi/src/floor.saw:581,
:591]. These ops take no handle, so a task holds no Event and no Waiter.
FreeRTOS's mutexes inherit priority, and `sos.Lock` does too (spec §7,
"Inheritance inside a process: the lock").

### 4.3 Interrupt handlers and critical sections

**What the libraries assume** (IDF's port and vectors, the same in substance
at v5.4.1 [read $S/dl/idf541/components/freertos/FreeRTOS-Kernel/portable/
xtensa/port.c]):

1. a critical section masks every interrupt at or below level 3 and every
   task switch (`portENTER_CRITICAL` raises `INTLEVEL` to
   `XCHAL_EXCM_LEVEL`, 3 on this core);
2. a handler runs to completion before any task;
3. BT's handlers (level 3) preempt Wi-Fi's (level 1);
4. a task woken from a handler runs when the handler returns, if its
   priority is higher;
5. tasks are ordered by priority;
6. `_ints_off(mask)` disables one CPU interrupt and does not stop tasks.

**What the kernel gives, as built.**

- **Levels.** Eight system levels, a ready list per level on each core and a
  one-byte ready bitmap [read kernel/core/threads.saw:426-428, :925; spec
  §7, "A ready list per level"]. A process names bands, mapped to levels by
  its band map; a declaration's `bands = "full"` maps band `b` to level `b`
  (spec §7, "A band map per process"). The radio's six levels take Normal to
  Rt3:

  ```
  level  band    radio thread              beside it
    7    Rt3     BT interrupt thread
    6    Rt2     Wi-Fi interrupt thread
    5    Rt1     BT controller task        root's console watchdog (spec §12)
    4    Rt0     timer thread              the UART driver's serve thread
    3    High    Wi-Fi task
    2    Normal  serve thread              svc-net, other full servers
  ```

  Threads of other processes at the same level take turns with the radio's
  on the tick; none is above the radio's interrupt threads.
- **Strict priority with preemption on wake.** Every wake goes through
  `ready_push`, which compares the woken thread's level with the running
  thread of the core it runs on and asks for a switch at that core's next
  user-return boundary [read kernel/core/threads.saw:557-583]. A thread
  preempted by a higher one goes to the head of its level. Points 2 to 5
  follow: an interrupt thread is above every task of the radio, so its
  handler runs to completion before any task; the BT thread preempts the
  Wi-Fi thread; a task a handler wakes runs when the handler's thread waits
  again.
- **The ceiling is the section** (spec §7, "The section word", "Preemption
  deferral, never mutual exclusion" [read spec.md:4564-4596,
  kernel/core/sched.saw:471-606]). Each thread registers one pair of words,
  a depth it writes and a pending flag the kernel writes, with
  `SECTION_WORD_OP` (no handle, no right). While a thread's depth is nonzero,
  where the scheduler would start a sibling in its place on its core it runs
  that thread instead and sets the flag; the thread clears its depth and, if
  the flag is set, yields. Entering and leaving cost two stores and a load,
  and one trap on leaving when a sibling was held back. A thread of another
  process above the holder still preempts it, and the holder, back at the
  head of its level, runs in place of whichever sibling is picked next on its
  core. The adapter enters the section in `_wifi_int_disable`, BT's
  `_global_intr_disable`, the coexistence lock and `phy_enter_critical`
  (`sos_section_enter` and `sos_section_leave` [read
  kernel/sysapi/src/floor.saw:878]).

  The section acts on its holder's core alone: a sibling running on another
  core runs on. So it gives point 1 only while every thread of the radio
  runs on one core. **Rule 4.5:** the radio's process is granted core 0
  alone (its declaration's `cores = [0]`, through `ProcessOp.Cores`), and
  the adapter reads `sos_core()` [read kernel/sysapi/src/floor.saw:439] at
  each thread's start and stops the radio if it is not 0. Core 0 takes every
  device line and serves every Timer [read spec.md:5059], so the radio's
  interrupts never cross cores.
- **What a section forbids.** A thread that parks or exits inside its own
  section faults its process (`FaultReason.SectionHeld`); IDF forbids
  blocking in a critical section too. The adapter's logging inside a section
  goes through `debug_print`, never through the runtime's output lock, which
  parks when contended.
- **`_ints_off(mask)`** is a flag per line in the adapter: an interrupt
  thread whose line is off waits for `_ints_on` before running the handler.
  The kernel has no mask op [read spec.md:5622]; a fired line stays masked
  until its thread acks it, so nothing is lost.
- **Interrupt objects** [read spec.md:5578-5630]: mask on fire, ack to
  rearm, at most one fire outstanding, an ack with no fire outstanding a
  fault, the line in the wait's record. The S3 HAL routes each unmasked line
  to one of nine level-1 CPU interrupts [read
  hal/xtensa-common/kernel/lib.saw:730]; the radio's four lines, the UART's,
  GPIO's and LEDC's make seven.
- **Who holds what.** The BT interrupt thread holds the Interrupts for
  `BT_BB` (5) and `RWBLE` (8) on its Waiter; the Wi-Fi interrupt thread
  holds `WIFI_MAC` (0) and `WIFI_PWR` (2) on its own; the serve thread holds
  the outlets on a third, waiting with its wait word armed so that a library
  event wakes it with `THREAD_WAKE_OP`. The timer thread and the tasks hold
  nothing but their thread IDs.
- **Latency** (requirement 4.2): built. The kernel stamps each fire's claim
  with SYSTIMER and the first return to user mode of the thread it is
  delivered to; `InterruptOp.Latency` answers the count and the worst
  interval since the last read [read kernel/core/irq.saw:311-337,
  kernel/core/sched.saw:205, kernel/core/dispatch.saw:3118-3165;
  spec.md:5609]. A line reaches its handler after a trap, the delivery
  funnel and a switch, plus at most a `PREEMPT_STRIDE` of a long kernel copy.

**Requirement 4.2, as stages.** Nothing about the radio's deadlines is
concluded before stage L0 reads the record on the part, without the radio,
and stage B4 reads it under the radio (§7.3).

### 4.4 The radio process's own numbers

For one process serving Wi-Fi and BLE on the R8, with a Wi-Fi-only image
beside it.

**Boot set:**

```
record                                      both    Wi-Fi only
system                                        1        1
windows: WIFI_MAC, RF_FE, WIFI_BB, ANA_I2C,
  EFUSE, RTC_CNTL, APB_CTRL, SYSTEM           8        8
windows: BT_BB, BLE_CORE                      2        -
lines: WIFI_MAC (0), WIFI_PWR (2)             2        2
lines: BT_BB (5), RWBLE (8)                   2        -
memory: its PSRAM pool                        1        1
serve: netdev, wlan                           2        2
serve: hci                                    1        -
total                                        19       14
```

The ROM's range needs no record on the Flat tier (rule 2.1).

**Handles held, steady and peak:**

```
what                                        both    Wi-Fi only
the boot set                                  19       14
its Process handle (ProcessSelf)               1        1
Mappings: windows                             10        8
Mappings: pool allocation                      1        1
Mappings: rings (netdev; hci)                  2        1
Threads (Wi-Fi ISR, BT ISR, timer, Wi-Fi
  task, BT task; main not counted)             5        3
Waiters (two interrupt threads, serve)         3        2
Clock (the wait words' deadlines)              1        1
PipeRequests held (each WaitEvent; a call)     4        3
steady                                        46       34
transient (a ring's Memory before release;
  a request taken and not yet answered)       +2       +2
peak                                          48       36
```

Each task the libraries create beyond the two assumed adds a thread handle;
R1 and R2 log the true count. Both columns are past 32, which handle blocks
cover.

**Its declaration's quotas:**

```
quota                 both   Wi-Fi only   how derived
handles                 64       48       peak, rounded up
mappings                13       10       windows + pool + rings
threads                  6        4       main, 2 or 1 ISR, timer, tasks
events                   0        0       parks and wakes instead
waiters                  3        2       interrupt threads, serve
timers                   0        0       the timer thread parks to a deadline
pipes                    0        0       it creates none; root wires them
memories                 1        1       the PSRAM pool allocation
iomemories               0        0       it carves nothing
```

**Grant rows: 17 (both) or 14 (Wi-Fi only):** its mappings plus
`IMAGE_GRANT_ROWS` (4) [read kernel/core/limits.saw:683]. The budget is 16
on the Xtensa boards [read hal/xtensa-common/kernel/lib.saw:136]: Wi-Fi alone
fits; BLE needs the budget of 20 the owner ruled for the R8 (K5). A heap the
image puts over a pool adds a row for each window it maps as it grows
(SO-142); R2b counts them.

**Rights, per kind** (the declaration's `[ceilings]` cap them): System
`clock-get`, `process-self`, `debug`, `random`; Process (self) thread and
waiter creation, map, exit; Thread start; IoMemory map; Interrupt wait and
ack; Pool allocate and map; Clock read; Waiter attach and wait; PipeOutlet
take and wait; PipeRequest reply and wait; Mapping unmap and base. None of
`Transfer`, `Kill`, `Give`, `PipeCreate`, `Physical` or `Carve`.

**Kernel SRAM the radio accounts for**, from the unit sizes the kernel
object reports [ran `sosimage slabs .build/esp32s3/sos/kernels/
kernel-main.o`: a thread 632 bytes with its frame, a Waiter 20, an Interrupt
56, a Memory 72, an IoMemory 20, a Mapping slot 20, an attachment 24, a pipe
3,484, a handle block of 16 handles 516, a body 1,540, a process record
504]: threads 6 x 632, Waiters 3 x 20, Interrupts 4 x 56, IoMemories 10 x
20, Mappings 13 x 20, two handle blocks, and the three pipe connections it
serves, 10,452: 16,020 bytes (15.6 KiB) with BLE, 10,524 (10.3 KiB)
without. §4.6.1 measures an image's whole.

### 4.5 Clocks, the PLL and the memory-SPI bus

**Why the clock is on the PLL.** IDF creates Wi-Fi's power lock as
`ESP_PM_APB_FREQ_MAX` [read $S/dl/idf541/components/esp_wifi/src/
wifi_init.c:434], and the S3's `soc_caps.h` does not define
`SOC_MODEM_APB_CLOCK_IS_INDEPENDENT`. APB is 80 MHz with the CPU on the PLL.

**Requirement 4.3, against the clock keys as built.**

1. **Once, at boot, before `hal.memory_init()`:** `kmain` calls
   `hal.clock_init()` first and `hal.memory_init()` after the banner, and no
   clock change follows [read kernel/main.saw:28-43]. Met.
2. **The console first:** each writing key moves UART0's clock to the
   crystal when it is not there (ABI.md §14d's table). Met.
3. **The memory-SPI dividers:** the clock key also sets the PSRAM's divider
   on the R8, and a flash key other than `rom` needs a clock key on the PLL;
   the kernel's compile refuses an image built otherwise [read
   hal/xtensa-esp32s3/board.toml, the `[keys]` comment; ABI.md §18d]. Met.
4. **The switch as IDF makes it:** the BBPLL through the ROM's windowed
   analog routines, the LDOs from the eFuse calibration for 240 MHz
   (`s3dbias`), the store sequence from IRAM (ABI.md §14b to §14d). Met at
   160 and 240 MHz.
5. **From IRAM:** `sos_clock_store` and the PLL bring-up run from IRAM. Met.
6. **The clock stated and checked:** the clock is an image's build key
   (`[keys] clock`), not a board fact; the kernel prints the clock words and
   the measured MHz, and refuses LDO settings outside IDF's range
   (`pll240_refused`). The radio's images state `pll240`.
7. **Afterwards:** the radio never changes the CPU clock. The kernel's
   switch does not update `ets_delay_us`'s ROM state, so the radio links its
   own SYSTIMER-based `ets_delay_us` ahead of the ROM's (R2b).

**Requirement 4.4 (measured on the part):** done for the clock (ABI.md
§14h) and for the PSRAM at each key (ABI.md §16, §17).

### 4.6 RAM

#### 4.6.1 Kernel SRAM, measured

Built at main with the networking image's keys, `pll240` and `qio80`, the
default `hot` key `core`, and two cores. Each board was built twice from a
description in scratch with the stock root and four children (the console's
UART driver, the GPIO driver, the PWM driver, a GPIO client): once at the
board's `[limits.default]` and once with the slab totals the owner ruled for
networking images, plus handle blocks for the radio and root:

```toml
[limits]
processes = 8
threads = 16
events = 16
waiters = 16
interrupts = 8
pipes = 8
iomemories = 16
memories = 24
handle-blocks = 4
```

The commands, from the worktree [ran `SAWLANG_ROOT=$T locked.sh python3
tools/sos_runner.py --board esp32s3 --case stack_peak_kill_churn,
stack_peak_pipe_pingpong,stack_peak_tick_spinner,stack_peak_kill_churn_r8,
stock_heap_psram,stock_root`, which builds the builder and leaves each
board's profile JSON in `.build/BOARD/sos/`; then, for each image,
`locked.sh bash $S/scripts/buildimg.sh BOARD $S/img/IMAGE.toml $S/out/OUT`,
which runs `tools/sosimage/.build/host/sosimage build
.build/BOARD/sos/sosimage.profile.json TREE TREE IMAGE OUT` with the
runner's `SAWC`, `SOS_CLANG` and `SOS_LD`; then `llvm-readelf -S --wide` and
`llvm-nm -S --size-sort` on `OUT/IMAGE.elf`; the images are
`r3-evidence/img/ram_*.toml` and the section tables
`r3-evidence/an/kernel-*.txt`]:

```
kernel DRAM, bytes                    S3 default  S3 net  R8 default  R8 net
range: 0x3FC8_C000 + HOT_IRAM_BYTES
  (0x3000) to 0x3FCB_0000               135,168  135,168    135,168  135,168
.data                                    30,280   30,280     30,280   30,280
alignment before .bss                         8      440          8      440
.bss: slab region                        18,832   41,920     18,832   41,920
.bss: other statics                      22,352   22,352     22,480   22,480
.bss: sosrt arena (ARENA_SIZE)           16,384   16,384     16,384   16,384
.bss: kernel stack                       16,384   16,384     16,384   16,384
.bss: entry stacks, 2 cores x 1 KiB       2,048    2,048      2,048    2,048
left                                     28,880    5,360     28,752    5,232
```

The builder prints the same figure as `hot iram used=23904 window=28672
dram_left=N`. The largest statics: `kcore.objects.EXCHANGES`, 13,880 bytes
of `.data` (the pipe slab's floor); `kcore.pslot.PROCESS_RECORDS`, 6,104;
`kcore.pslot.PROCESSES`, 4,676; and in `.bss` `kcore.stats.STATS_STORAGE`,
16,384, and `kcore.threads.THREAD_FRAMES`, 4,608.

**Stacks, measured** [ran, the same smoke run;
`r3-evidence/run1-stack-peak.log`]: the kernel stack, which only the kernel
lock's holder uses, peaks at 2,336 of 16,384 bytes
(`stack_peak_pipe_pingpong`) and 2,192 (`stack_peak_kill_churn`,
`stack_peak_tick_spinner`, `stack_peak_kill_churn_r8`); core 0's entry stack
at 96 of 1,024; core 1's at 0, because these cases place nothing on core 1.
These cases are built at their own clock key, `rom`; the depth at `pll240`
and core 1's entry stack under load are UNVERIFIED.

**So the networking slab totals fit** on both boards with about 5.2 KiB
left, and the grant budget's raise to 20 costs 80 bytes in each of eight
bodies, 640. **Levers, none needed now:**

- the `sosrt` arena, 16 KiB, which nothing in the kernel allocates from at
  run time [read hal/xtensa-esp32s3/kernel/esp32s3.ld:113-124];
- the kernel stack, 16 KiB against a 2.3 KiB peak;
- `STATS_STORAGE`, sized for `PROT_DOMAIN_SLOTS` (256) rows and a 4 KiB
  alignment slack [read kernel/core/stats.saw:85-125,
  hal/xtensa-common/kernel/lib.saw:143], where the S3's grain is 4 bytes and
  an image has eight bodies;
- the hot path's 12 KiB of DRAM, which `hot = none` gives back at a cost in
  IPC time (SO-188's table).

#### 4.6.2 Process SRAM, measured

The S3's process range is 0x3FCB_0000 to 0x3FCF_0000, 262,144 bytes; rule
2.1 takes 4,556 of them. Root's region is the HAL's, fixed at 96 KiB [read
hal/xtensa-esp32s3/kernel/lib.saw:281-285]. Every region holds its process's
writable segments and arena and a 16 KiB stack at its top (the generated
scripts' `SOS_STACK_LEN = 0x4000`). From the same builds' placement lines and
`llvm-readelf -l`:

```
process                      writable   stack    region   declaration
root (stock)                   11,376   16,384    98,304   the HAL's region
svc-uart-esp32s3 (console)     14,672   16,384    31,056   ram = "fast"
svc-gpio-esp32s3                5,200   16,384    21,584   ram = "fast"
svc-pwm-esp32s3                 5,216   16,384    21,600   -
svc-net                       its arena alone is 0x24000, 147,456 bytes
                              [read drivers/svc-net/process.toml:7]
```

What the radio has in internal SRAM:

```
                                     R8, box,      R8, box,     R8, radio
                                     console in    console in   test image
                                     PSRAM         SRAM         (no box)
process range                          262,144       262,144      262,144
rule 2.1                                -4,556        -4,556       -4,556
root                                   -98,304       -98,304      -98,304
GPIO driver (fast)                     -21,584       -21,584            -
controller, pinned (r2's figure)       -32,768       -32,768            -
console UART driver (fast)                   -       -31,056      -31,056
left for the radio                     104,932        73,876      128,228
                                     (102.5 KiB)   (72.1 KiB)  (125.2 KiB)
```

The box's controller is not in this tree, and its 32 KiB is revision 2's
figure, UNVERIFIED. PWM, the stack and the applications go to PSRAM;
svc-net's arena leaves PSRAM its only place. The console driver declares
`ram = "fast"`, so an image puts it in SRAM unless its declaration changes.

What the radio needs internally, with the dynamic frame buffers in its PSRAM
pool:

```
item                                   Wi-Fi only      both     basis
library .data+.bss+.dram1                15.6 KiB    17.0 KiB   measured*
glue and adapter static data              3-5         4-7       believed
static RX DMA buffers (IDF min: 3)        4.8         4.8       docs
BLE controller heap                        -          15-30     believed
PHY state, cal data, supplicant,
  scan results, node tables              15-25        18-30     believed
main stack (the region's)                 16          16        builder
task and ISR thread stacks               10-14        16-22     believed
adapter objects, queues                   3-5         5-8       believed
total                                    ~68-86      ~97-135
```

`*` §2.1's section sums at v5.4.1, before `--gc-sections`.

So: **Wi-Fi alone at IDF's minimum rank fits** the R8 beside the box with
the console driver in PSRAM, and is marginal with it in SRAM. **Both radios
beside the box fit only with K8**, which sets root's region to its need:
root's image writes 11,376 bytes and has a 16 KiB stack, so a 32 KiB region
frees 64 KiB. SO-155 (a stack length per process, open) frees up to 12 KiB
more from each small process. **A radio test image** (root, the console
driver, the radio, the rest in PSRAM) has 125.2 KiB and needs neither.
**Rule 4.4:** the adapter keeps a high-water mark per arena and prints it at
every board stage, replacing the believed rows before any limit is sized on
them. That the Wi-Fi MAC's DMA reaches PSRAM is what IDF's option implies,
UNVERIFIED on the part; B4 shows it, and if it does not, the dynamic buffers
return to SRAM (about 19 KiB) and only Wi-Fi alone fits.

**On the plain S3** (no PSRAM) the box alone leaves 52,276 bytes, the frame
buffers must be internal, and svc-net's arena cannot be placed: there is no
networking image on that board.

---

## 5. The architecture

### 5.1 The processes

```
                         applications (Saw)
                      sockproto |      | gattproto
                 +--------------+      +-------------+
                 |                                    |
           svc-net (Saw)                        svc-ble (Saw)
     IPv4/ARP/ICMP/UDP/TCP/DHCP/DNS           L2CAP/ATT/GATT/GAP
                 | netdevproto                        | hciproto
                 |  + pktring                         |  + pktring
       +---------+----------------+                   |
       |                          |                   |
 svc-virtio-net (Saw)   svc-radio-esp32s3 (windowed: C adapter and
  riscv32/arm64 virt     Espressif's libraries, Saw serve loop) -+
 svc-openeth (Saw)          also serves wlanproto to a manager
  S3 emulator only
```

1. **`svc-radio-esp32s3`** (`drivers/`), one process for Wi-Fi, BLE, the PHY
   and coexistence, which share the radio, its calibration and one set of
   ROM tables. It holds what §4.4 lists, on core 0 alone (rule 4.5).
2. **`svc-net`** (built): the stack as a client of `netdevproto`, serving
   `sockproto` [read drivers/svc-net/process.toml]. It builds for riscv32
   and arm64; A7b adds the S3.
3. **`svc-ble`**, the BLE host in Saw: a client of `hciproto`, serving
   `gattproto`. Not built.
4. **A network manager** (root or a small process): the only holder of
   `wlanproto`. Not built.
5. **Applications**, clients of `sockproto` and `gattproto`.
6. **`svc-virtio-net`** (built) and **`svc-openeth`** (A7a): drivers serving
   `netdevproto` on the emulators.

### 5.2 Protocol packages

`pktring`, `netdevproto`, `wlanproto`, `hciproto` and `sockproto` are built
in `drivers/` with hosted tests (SO-149, SO-160). The driver lays out the
ring and gives it to the client in the reply to `Attach` [read
drivers/netdevproto/src/lib.saw:4-7]; messages carry doorbells and slot
numbers. `gattproto` is not built.

**Rule 5.2: a shared ring is input.** The receiving side reads each field it
acts on from shared memory once, checks it and uses only the copy.
`pktring`'s accessors make a second read impossible by accident, and its
hosted tests hold an index past the count, a length past the slot and a
field changed between reads.

### 5.3 Moving buffers, and how many copies

Receive over Wi-Fi: the MAC DMAs into a library buffer; the RX callback
(`esp_wifi_internal_reg_rxcb`) hands it to the radio, which copies it into a
`ToClient` slot and frees the library buffer (copy 1); the stack copies what
it parses and the payload into the application's ring (copy 2). Transmit:
the stack builds the frame in a `ToServer` slot (copy 1);
`esp_wifi_internal_tx(slot, len)` copies it into a library DMA buffer (copy
2, inside the library).

### 5.4 Flow control and failure

1. **Back-pressure is slot exhaustion.** A full TX ring makes the stack hold
   (TCP) or drop (UDP, counted); a full RX ring makes the server drop and
   count.
2. **A slow client** stops receiving, alone.
3. **A dead client** is peer-closed; the server drops its ring.
4. **A dead server** answers every claim `PeerClosed`; the stack marks the
   interface down and closes its TCP connections.
5. **Rule 5.1: a dead radio leaves hardware live.** The kernel masks its
   lines at teardown, but the MAC may still DMA into what was its arena.
   The radio's death ends the image with a console line, as the owner ruled,
   until a restart unit exists; a restart would reset the Wi-Fi and BT
   blocks before any of the dead process's memory is reused.

### 5.5 The board and the image

In the formats as built (`tools/sosimage/src/board.saw`, `imagefile.saw`,
`declaration.saw`). **The board** (K5) gains, on both S3 boards:

```toml
[ram.sram]
use = "process"
speed = "fast"
base = 0x3FCB_0000
len = 0x3_EE34              # ends where the ROM's radio RAM starts

[ram.rom_radio]             # new kind: the builder never places into it
use = "rom"
speed = "fast"
base = 0x3FCE_EE34
len = 0x11CC

[devices.WIFI_MAC]
type = "esp32s3-wifi-mac"
base = 0x6003_3000
len = 0x3000                # ? pages 0x6003_3000 to 0x6003_5FFF seen
lines = { mac = 0, pwr = 2 }   # new: a device with two lines

# and, in the same shape:
#   RF_FE     0x6000_5000, 0x2000 (FE2 and FE)
#   WIFI_BB   0x6001_C000, 0x2000 (NRX and BB)
#   ANA_I2C   0x6000_E000, 0x1000
#   BT_BB     0x6001_1000, 0x1000, line 5
#   BLE_CORE  0x6003_1000, 0x1000 ?, line 8 (the 0x6004_2000 page is
#             unexplained)
#   EFUSE     0x6000_7000, 0x1000
#   RTC_CNTL  0x6000_8000, 0x1000
#   APB_CTRL  0x6002_6000, 0x1000
```

and, on the R8, the grant-row budget of 20, a HAL number
(`GRANT_ROW_BUDGET`) that every Xtensa board takes from `xtcore` today.
`RAM_TOP` in the S3 HAL moves to 0x3FCE_EE34 with the range, since the
builder holds every process range to it. A device bound to several
processes is already allowed, and the builder prints its holders [read
tools/sosimage/src/imagefile.saw:932-960], so EFUSE, RTC_CNTL, APB_CTRL
and SYSTEM need no `shared` key. The two-line device should take the shape
SO-171's device objects settle on, if that design lands first.

**The radio's declaration** names each window type, the four lines, its
pool's memory record, three `serve` records, `ram = "fast"`, `bands =
"full"`, `cores = [0]`, the quotas and `[ceilings]` of §4.4, and its build
inputs, `radioconfig` and `wificred` (§5.8). **The image**, sketched:

```toml
[image]
name = "box-net"
board = "esp32s3-r8"
tick = true
console = "console.uart"

[keys]
clock = "pll240"
flash = "qio80"

[limits]                    # §4.6.1's block

[[pool]]
name = "radio_frames"
len = 0xA000                # 40 KiB: IDF's minimum rank and BLE's buffers
ram = "psram"

[[process]]
name = "radio"
package = "sawos:drivers/svc-radio-esp32s3"
pools = { frames = "radio_frames" }
inputs = { radioconfig = "config/radio.saw", wificred = "env" }

[[process]]
name = "net"
package = "sawos:drivers/svc-net"
ram = "psram"
clients = { netdev = "radio.netdev" }
```

### 5.6 What this asks of other work

1. **K5** (boards): rule 2.1's range and `use = "rom"`, the radio's device
   rows, a device with two lines, the R8's grant budget of 20.
2. **K7** (builder): a slot sized from the linked process. The radio's code
   and read-only data are 0.37 MiB of library for a station and 0.63 MiB
   with BLE before `--gc-sections` (§2.1), plus glue and the supplicant,
   believed 0.2 to 0.3 MiB, against 128 KiB slots. The images built for
   §4.6.1 end their flash at about 2.03 MiB [ran: `flash used=476525
   end=2127248`], so a radio slot of up to 1.25 MiB keeps an image inside the
   boards' described 4 MiB.
3. **K8** (HAL and builder): root's region from root's need (§4.6.2).
4. **SO-155** (open): a stack length per process, for every small process's
   SRAM.
5. **The archives and ROM scripts** reach the build through a pin and a
   cache (§10.4). Blade links a package's prebuilt archives into an image
   (`[native.<triple>] archives`) [read
   $T/blade/src/linkinputs.saw:143-171], and the builder's process script
   INCLUDEs the package's own linker script [read
   tools/sosimage/src/package.saw:3-6], which INCLUDEs the ROM scripts.

### 5.7 What a fault in the radio can reach

**On the Flat tier, everything:** the S3 core has no privilege (ABI.md §5e).
A fault or a hostile path in the libraries can corrupt the kernel and every
process, reprogram clocks and the interrupt matrix, drive the eFuse and flash
controllers, DMA where the MAC's DMA reaches, and transmit. The syscall-path
checks still hold, and a crash is reported with the radio named. With memory
protection (the S3's PMS, unprobed) CPU accesses would be confined to the
radio's rows; DMA would not be.

### 5.8 Wi-Fi credentials and the country

As the owner ruled, credentials come from the environment at build time:

- **Names:** `SAWOS_WIFI_SSID` and `SAWOS_WIFI_PASSPHRASE`.
- **Route:** the radio declares the build input `wificred`, whose default is
  a stub (`config/stub.saw`: an empty SSID and `configured = false`). An
  image that states `wificred = "env"` has the builder write the module from
  the two variables into the process's build directory, the route a driver's
  pin table takes, and nowhere else: not to a log, a report, a description
  file, the builder's printed lines, or anything committed or uploaded. The
  builder prints `radio: input wificred from the environment` or `radio:
  input wificred is the stub (SAWOS_WIFI_SSID not set)`, never a value.
- **The console says which:** the radio's first line reads `radio:
  credentials configured` or `radio: credentials stub`.
- **The gate always builds stubs:** the runner removes both variables from
  every builder environment.
- **Where an image is built:** the credentials are in the image's flash, so
  an image built with them is built on the machine that writes it to the
  part. Sending it to another machine is an upload (§10.6).

The regulatory country is set explicitly to Canada: `radioconfig` holds
`country = "CA"`, channels 1 to 11 and the manual policy, passed to
`esp_wifi_set_country` before the radio starts; nothing is left at a library
default.

---

## 6. The stacks

### 6.1 TCP/IP: built in Saw, and its remainder

`drivers/netstack` holds Ethernet, ARP (strict learning, SO-154), IPv4,
ICMP, UDP, a DHCP client and a DNS stub (SO-180), and TCP: the state machine
with every transition of RFC 9293's diagram (SO-181), data transfer,
retransmission and RTO (SO-182), and congestion control with fast retransmit
and NewReno recovery (SO-183). `drivers/netserve` and `drivers/svc-net`
serve it as `sockproto` (SO-184). It is gated on riscv32 and arm64 against
`tools/netpeer`.

**A5d's remainder**, as the module states it [read
drivers/netstack/src/tcpconn.saw:140-141]:

- **an out-of-order queue:** a segment past RCV.NXT is dropped
  (`OutOfOrder` [read drivers/netstack/src/tcp.saw:139]) and recovered by
  the peer's retransmission;
- **a zero-window probe:** a window that stays closed is not probed;
- **keepalives:** none;
- **FIN-WAIT-2's and TIME-WAIT's fuller handling.** TIME-WAIT exists:
  `TIME_WAIT_MS` is twice `MSL_MS`, and a new connection takes the slot of
  the connection longest in TIME-WAIT when none is free [read
  drivers/netstack/src/tcpconn.saw:38-44, :198]. FIN-WAIT-2 has no timeout
  of its own;
- **the host's TCP as a peer:** the net cases run against `tools/netpeer`
  only; `-netdev user` with `hostfwd`, the real-world oracle, is not wired
  [ran `grep -n hostfwd tools/sos_runner.py`: no match].

**A7, the S3 emulator's Ethernet**, needs all of:

1. `svc-net` built for the S3: a `[sos.xtensa-esp-unknown-elf]` section in
   its manifest, and an image that places it in PSRAM because of its arena
   [read drivers/svc-net/process.toml:7], so on the R8;
2. a driver, `svc-openeth`, over the emulator's `open_eth` at 0x600C_D000
   (ABI.md §3, NOT SILICON), its descriptors and buffers in pinned SRAM
   (`MemoryOp.Pin`, SO-162), serving `netdevproto`;
3. a board row for the device on both S3 boards, its comment saying it is
   the emulator's alone, and its interrupt source, which a probe finds
   (UNVERIFIED);
4. the runner's net path for the S3: the peer, QEMU paused until the netdev
   connects, and Espressif QEMU's NIC option for `open_eth`;
   `_run_net_qemu` serves the `virt` machines only;
5. cases on the R8 in the S3 smoke: `net_ping`, `net_dhcp`, `net_svc_udp`,
   `net_svc_tcp`.

### 6.2 The BLE host

Not started. The plan stands: a Saw host over `hciproto`, advertising from
raw HCI first, then a GATT peripheral, then pairing with P-256 and AES done
by the controller; NimBLE the fallback.

### 6.3 WPA2: the supplicant

R5 is three units: R5a builds IDF's supplicant windowed with its internal
crypto (no mbedTLS) and its OS port over the adapter, and links it; R5b
prunes what a station does not link, measured by size; R5c associates on the
board. The unconditional source list was 94 files and 67,802 lines at IDF
v6.1; at v5.4.1 the count is UNVERIFIED.

---

## 7. What can be tested where

### 7.1 What the emulators have

- The suite's `virt` machines take virtio-net, and the runner drives
  `tools/netpeer` beside QEMU, the guest paused until the netdev connects.
- Espressif's QEMU for the S3 models `open_eth` (A7) and no Wi-Fi.

### 7.2 How the radio is gated without a radio

1. **The adapter without the radio** (R2a to R2c): its C built for riscv32
   in the main gate and windowed for the S3 smoke, under a program that
   drives every table entry the way the libraries do: handler-context calls
   from an interrupt thread, a timeout on every blocking call, timer races,
   nested sections.
2. **The radio links** (R1): build-only, every check of §10.4. Nothing
   executes Espressif's code in the gate.
3. **Windowed processes** in the S3 smoke (built).

### 7.3 What is left to the board, in stages

Each stage is one image written with `write-flash 0x0` on the owner's word,
with no eFuse write and no erase, the console captured; no stage writes flash
at run time.

```
B0  read-only probe: CPU clock, memory-SPI, MAC      done (SO-109)
B1  the clock raised, its measurements               done (ABI.md §14h)
B2  windowed and FP cases on silicon                 UNVERIFIED: no record of a
                                                     windowed case run on the
                                                     part; folded into L0
L0  interrupt latency without the radio: a GPIO loopback or TIMG1 alarm line
    bound to a thread at Rt2 while another process runs at Rt0, at pll240,
    `InterruptOp.Latency` printed; the windowed and FP cases.
B3  PHY bring-up with full calibration (R3): PHY version, MAC, arena
    high-water marks, a ROM data word against the ROM ELF's initial value,
    the kernel stack's peak, each line's latency record.
B4  Wi-Fi scan (R4): SSIDs, channels, RSSI; latency under the radio;
    whether frame buffers in PSRAM work.
B5  association, WPA2-PSK (R5c), with credentials.
B6  DHCP, ping and UDP over Wi-Fi through svc-net (R6).
B7  BLE advertising from raw HCI.
B8  a GATT connection from a phone.
B9  Wi-Fi and BLE together.
```

---

## 8. Other boards

**The ESP32-C6:** RISC-V libraries with the same adapter tables, a subset of
`rv32imac`; it needs a board HAL, its clock, its own ROM range and PMP. **The
plain ESP32:** its BT controller is windowed too (§2.1), and the owner's
DevKit has no PSRAM, so a networking image there meets the plain S3's
problem (§4.6.2). **The first radio belongs on the S3, on the R8 board.**

---

## 9. An attack on this design

### 9.1 Regulatory and certification

The libraries enforce channel and power limits from tables IDF supplies (the
PHY init data and the regulatory domain tables), which the radio links
unchanged, with the country set to `CA` (§5.8). The S3's BLE controller is a
qualified design. Not checked: the module's grant conditions on host software
and the SIG's listing rules for a host of our own.

### 9.2 Security

- The radio is network-facing and, on the Flat tier, the most privileged
  code in the system.
- The Wi-Fi key lives in the radio and the supplicant; on the Flat tier any
  process can read it. It is in the image's flash too, so an image with real
  credentials is a secret (§5.8).
- A shared ring is attack surface; rule 5.2 is the defence on a protected
  board.

### 9.3 Assumptions that would sink the plan if false

1. **Deferred handlers meet the libraries' deadlines.** One trap and switch
   is believed to cost about 100 µs at 240 MHz on the part (§1.2). L0
   measures it without the radio, B4 with it. If not: the S3's trap path
   first (SO-199 and what its profile shows), then an upcall path.
2. **The libraries tolerate the section in place of masking, on one core**
   (rule 4.5), and the task order the bands give. R2 logs the requested
   priorities; B4 runs under them.
3. **`ld.lld` resolves the ROM scripts' assignments as GNU ld does.** If
   not: GNU ld for this package. R1.
4. **The ROM's reserved RAM is intact after direct boot.** B3.
5. **No library path writes eFuse or flash.** A literal scan and the ROM's
   call graph only.
6. **One core suffices** (IDF's UNICORE paths).
7. **The internal SRAM table holds** (§4.6.2): rule 4.4.
8. **The Wi-Fi MAC's DMA reaches PSRAM:** B4.
9. **The adapter's tables match the libraries:** the adapter is written from
   IDF v5.4.1's sources for v5.4.1's archives (§2.4 item 1).

---

## 10. Order of work

Sizes: S (one brief, days), M (one brief, a week or two), L (split before
briefing).

### 10.1 Track A: the stack's remainder

```
A5d M  TCP: out-of-order queue, zero-window probe, keepalive, FIN-WAIT-2's
       timeout; cases against the host's TCP (-netdev user, hostfwd).
A7a M  svc-openeth on the S3 emulator: the board row, the interrupt probe,
       the runner's S3 net path, net_ping on the R8.
A7b S  svc-net for the S3 (manifest, PSRAM placement) and its UDP, TCP and
       DHCP cases on the R8.
```

A7 does not block the radio; R6 needs A7b's build of `svc-net`.

### 10.2 Track K: what the radio still needs from the HAL and the builder

```
K5  M  the S3 boards for radio images: rule 2.1 (`use = "rom"`, sram and
       RAM_TOP to 0x3FCE_EE34), the radio's device rows, a device with two
       lines, the R8's grant budget of 20; with SO-171's device shape if it
       is settled, or a format that shape can absorb.
K7  M  a process slot sized from its linked image, so the radio's slot can
       be 1 to 1.25 MiB while the other slots stay as they are.
K8  S  root's region from root's need on the S3 boards (HAL and builder);
       needed for both radios beside the box, not for the radio's stages.
L0  S  interrupt latency on the part (§7.3), with the windowed and FP cases.
```

### 10.3 Track R: the radio

```
unit   size  needs                 board  what
R1     M     -                     none   the link (§10.4)
R2a    M     R1                    none   adapter: RTOS objects over park,
                                          wake, the wait word, sos.Lock;
                                          software timers (riscv32 gate,
                                          then windowed in the S3 smoke)
R2b    M     R1                    none   adapter: memory (two arenas,
                                          high-water marks), logging, NVS in
                                          RAM, random, MAC, ets_delay_us,
                                          radioconfig
R2c    M     R2a, K5               none   interrupt threads at Rt2 and Rt3,
                                          the section, _ints_off,
                                          _is_from_isr, rule 4.5
R3     M     R2a, R2b, K5, K7      B3     PHY bring-up and calibration on
                                          the part
R4     M     R2c, R3, L0           B4     Wi-Fi scan; wlanproto's Scan
R5a    M-L   R2a, R2b              none   the supplicant built windowed with
                                          internal crypto; links
R5b    M     R5a                   none   pruned to a station; its size
R5k    S     -                     none   wificred from the environment in
                                          the builder (§5.8)
R5c    M     R4, R5b, R5k          B5     association, WPA2-PSK
R6     M     R5c (or R4 on an      B6     netdevproto served by the radio;
             open AP), A7b                DHCP and ping over Wi-Fi through
                                          svc-net
```

**Track B (BLE)** after R4: B-1 (M) controller init, `hciproto` and
advertising (B7), with the R8's grant budget from K5; B-2 (L) the Saw host;
B-3 (L) pairing; B-4 (M) coexistence (B9).

### 10.4 R1, ready to brief: the link

**Goal.** The radio package links, windowed, against IDF v5.4.1's archives
and ROM scripts, with every adapter entry a stub; the link has no undefined
symbol, the ROM's copies resolve to the ROM, and its sizes after
`--gc-sections` are known. Build-only: nothing runs it.

**Where the archives live (decided): a pin and a cache, as the toolchain.**

- **`espressif.pin`** at the tree's root names the IDF tag and commit, each
  library repository's commit (the table at the head of this design), and
  for every file used its path in its repository and its SHA-256: the seven
  archives a station and BLE link (`libcore`, `libnet80211`, `libpp`,
  `libphy`, `libcoexist`, `libbtbb`, `libbtdm_app`, 3,945,630 bytes) and
  IDF's `components/esp_rom/esp32s3/ld/esp32s3.rom*.ld` that the link
  includes.
- **`tools/espressif.py`** (Python, as `tools/toolchain.py` is, since it
  fetches over HTTPS) fetches each file by commit into
  `~/.cache/sawos-espressif/<idf-commit>/` (`SAWOS_ESPRESSIF_CACHE` moves
  it), checks every SHA-256 and refuses a mismatch by name.
  `SAWOS_ESPRESSIF_ROOT=/dir` names a directory instead, for offline work,
  checked the same way.
- **The runner links `.espressif`** at the tree's root to that directory, as
  it links `.sawlang`, and `.gitignore` gains it. A product reaches it
  through its `.sawos` link's tree.
- **The builder sees them through the package.** The radio's manifest names
  the archives under `[native.xtensa-esp-unknown-elf] archives =
  ["../../.espressif/..."]`, which Blade expands against the package and
  passes to `ld.lld` after the Saw object [read
  $T/blade/src/linkinputs.saw:143-171]; its `linker-script`, which the
  builder's process script INCLUDEs, INCLUDEs `user.ld` and the ROM scripts
  through the same link.

Committing the archives instead would put about 4 MB of binary into a
sawtracker patch, a text diff, at every library release; the gate already
fetches its toolchain by pin.

**Inputs.**

- the pin and the fetch above;
- `drivers/svc-radio-esp32s3/`: `Saw.toml` (`[sos.xtensa-esp-unknown-elf]`
  with `target-features = "+windowed"` and its own `linker-script`,
  `radio.ld`; `[native.xtensa-esp-unknown-elf]` with the archives and the C
  sources), a minimal `process.toml`, and three C sources:
  - `entries.c` references the entry points a station and the BLE
    controller reach (`esp_wifi_init_internal`, `esp_wifi_set_mode`,
    `esp_wifi_start`, `esp_wifi_scan_start`, `esp_wifi_connect`,
    `esp_wifi_internal_reg_rxcb`, `esp_wifi_internal_tx`,
    `esp_wifi_set_country`, the PHY's `register_chipv7_phy` and calibration
    entries, `coex_init`, `btdm_controller_init`,
    `API_vhci_host_send_packet`; R1 confirms each name with `llvm-nm`), so
    `--gc-sections` keeps what a station and a controller use;
  - `tables.c` holds the three tables at v5.4.1's versions (Wi-Fi 8, 118
    entries; coexistence 2, 18; BT 0x00010009, 60), every entry a stub;
  - `stubs.c` holds a stub for every other undefined name of §2.4's lists;
    each stub prints its name through `debug_print` and stops the process;
- `radio.ld`: INCLUDEs `user.ld`, then `esp32s3.rom.ld`, `.api.ld`,
  `.libgcc.ld`, `.newlib.ld`, `.version.ld`, `.bt_funcs.ld` and the
  `ble_*.ld` scripts IDF includes for its default controller configuration
  (R1 records which), and maps every RAM-code section into `.text` (rule
  2.2).

**Outputs.**

- the radio's ELF, linked by `sosimage package` from a process description
  the runner writes with a 2 MiB slot and a 256 KiB region at scratch
  addresses, so no board changes (K7 is not needed to link);
- a report the check prints: the pin, the undefined symbols (none), the ROM
  assignments checked and any that differ, the sizes after `--gc-sections`
  (flash: `.text` and `.rodata`; RAM: `.data` and `.bss`), and each input
  object's `.xtensa.info` ABI.

**Its checks, exact:**

1. **Zero undefined symbols:** the link fails on any (`ld.lld`'s default
   for an executable, and the check passes `--no-undefined` as well), and
   `llvm-nm -u` on the ELF prints nothing.
2. **The ROM's assignments:** for every name the linked ROM scripts assign,
   the ELF's symbol, where present, has the script's value. In particular
   each name the archives define and a script assigns (227 in the Wi-Fi
   set, 983 in the BLE set, §2.4 item 3) resolves to the ROM's address, and
   `g_osi_funcs_p` is 0x3FCE_F940 and `g_coa_funcs_p` 0x3FCE_F824. Once, in
   R1's investigation and not in the gate, the same objects are linked with
   GNU `xtensa-esp-elf-ld` and the two symbol tables compared; any
   difference is reported.
3. **Windowed throughout:** every object linked (the archives' members, the
   C objects, the Saw object, the syscall stub) reads `ABI=0` in
   `.xtensa.info`, read from the inputs, since the link discards the
   section.
4. **Rule 2.2:** the ELF has no allocated section at an IRAM or DRAM code
   address; the libraries' RAM-code sections are inside `.text`.
5. **Sizes after `--gc-sections`:** printed for the record (flash and RAM),
   and held only to the slot and region the description gives; no exact
   size is asserted.
6. **The pin:** every archive's and script's SHA-256 matches
   `espressif.pin`.

**Targeted tests.** The new check as a build-only case of the S3 smoke on
both boards (`--board esp32s3 --case radio_link`, and its R8 variant);
`blade test` in `tools/sosimage` if the builder changes; `windowed_process`
and `windowed_saw_threads`, to show the windowed builds unchanged. Nothing
boots the radio.

**What R1 leaves to later units:** the task count and priorities the
libraries ask for (R2 logs them), the glue's own size (R2b, R5), the slot
(K7).

### 10.5 Dependencies, in order

A5d, A7a, A7b, K5, K7, K8, L0, R1 and R5k can start now, two at a time.
R2a and R2b follow R1; R2c follows R2a and K5; R3 waits for R2a, R2b, K5
and K7; R4 for R2c, R3 and L0; R5c for R4, R5b and R5k; R6 for R5c and
A7b. BLE follows R4.

### 10.6 Board time

The S3 is on the reviewer's machine, the plain ESP32 on the lead's.

- **One-shot stages, fine where the S3 is:** L0, one or two runs.
- **Stages that need fast flash-and-capture rounds:** R3 (B3), the PHY's
  bring-up, where each round changes the glue; R4 (B4), interrupts and
  timing under the radio; R5c (B5) and R6 (B6); B-1 to B-4 (B7 to B9).
- **Stages whose image is a secret:** R5c onward carry real credentials
  (§5.8), so their images are built on the machine that writes them.

So the S3 is worth moving to the lead's machine before R3's first board run,
and must be on the machine that builds the images by R5c. Until R3, nothing
in the plan needs it there.

### 10.7 What three months delivers

**Would:** A5d and A7 on the emulators; K5, K7, L0 and R1 (the radio links,
its size known); R2a to R2c gated; R3's PHY calibration and R4's scan on the
part; R5a and R5b linked. **Would not:** association, unless R5c's board
rounds land; BLE; both radios beside the box (K8 and the controller's
measured size first).

---

## 11. Alternatives, questions, and what was checked

### 11.1 Alternatives rejected

1. Thunks between call0 and windowed code; converting the libraries to
   call0; call0 builds from Espressif (the owner ruled nothing is asked of
   Espressif); an all-C radio with Saw behind a pipe.
2. Running the libraries' handlers in kernel mode.
3. A lock alone in place of levels and a ceiling.
4. A cooperative scheduler inside one thread for the libraries' tasks.
5. Separate processes for Wi-Fi and BLE (shared PHY, coexistence, ROM).
6. Persisting calibration to NVS (flash writes the limits forbid).
7. A broker for the shared clock and reset registers: the libraries write
   them by absolute address.
8. A pipe connection per socket: 3,484 bytes of kernel SRAM each.
9. The radio's threads on both cores: the section is not exclusion across
   cores, and every device line arrives on core 0.
10. The archives committed into the tree (§10.4).
11. lwIP or NimBLE as the plan (kept as fallbacks); the C6 first.

### 11.2 Questions for the owner

1. **The library release.** This design inspects the set IDF v5.4.1 pins,
   which is older than the set IDF v6.1 pins (`libnet80211` 1,356,580 bytes
   against 1,455,290; the Wi-Fi adapter table at version 8 against 9; the
   BT one at 0x00010009 against 0x0001000B). May the radio pin v5.4.1's
   libraries, glue and ROM scripts as one set? Recommended: yes. The HAL's
   clock and PSRAM sequences follow v5.4.1, and the set can move later as
   one pin change together with the adapter's table versions.
2. **When to move the S3.** Recommended: to the lead's machine before R3's
   first board run (§10.6), with the plain ESP32 off it for that stretch;
   earlier only if L0 needs more than two rounds.
3. **If L0's latency is long.** If a line's worst delivery at 240 MHz under
   load is above about 200 µs, is the S3's trap path (SO-199 and what its
   profile then shows) worked on before R4? Recommended: yes; the threshold
   is set when L0's numbers are read.

### 11.3 What was checked, how

**Run:** the fetches; `libscan.py` over both library sets (sections, ABI,
instruction counts, undefined groups, ROM copies); `mmio.py` (peripheral
words); the plain ESP32 controller's ABI and returns; `llvm-nm` on the ROM
ELF; the S3 smoke's stack-peak cases; `sosimage build` of four images and
`sosimage slabs`; `llvm-readelf` and `llvm-nm` on the kernels and the
processes.

**Read:** the kernel's scheduler, interrupt and section code and spec §7 and
§9; the S3 HAL, its board files, linker script and ABI.md; the builder's
board, image, declaration and package code; Blade's native link inputs;
`drivers/netstack`, and `svc-net`'s and the drivers' declarations; IDF
v5.4.1's adapter, coexistence, BT controller, Wi-Fi init, PHY init and
FreeRTOS port sources; the tracker's issues and the scheduler design.

**Not checked:**

- deferred handlers against the libraries' deadlines: L0, B4;
- `ld.lld` against GNU ld on the ROM scripts, and the sizes after
  `--gc-sections`: R1;
- the ROM's reserved RAM after direct boot: B3;
- the believed RAM rows, the box's controller's size, the MAC's DMA into
  PSRAM: rule 4.4, B4;
- the kernel stack's depth at `pll240`, and core 1's entry stack under load;
- windowed and FP cases on silicon: L0;
- the radio blocks' extents (WIFI_MAC, BLE_CORE, the 0x6004_2000 page): K5;
- `open_eth`'s interrupt source: A7a;
- the supplicant's size at v5.4.1: R5a;
- what the libraries do at run time: nothing of Espressif's was executed.
