# SO-103: networking on the ESP32-S3 (design, revision 6)

Scope: an architecture for networking in sawos (processes, what each holds,
the protocols between them), and what it takes to wrap Espressif's closed
radio libraries on the ESP32-S3, against the tree at sawos main `7bbacc2f`
(sawlang pin 0.25.0, `b5b73b1a`). Nothing of Espressif's was executed or
linked into anything that runs; the libraries were inspected with tools only.

The line numbers below are main `7bbacc2f`'s, which holds SO-199 (the core
and the running thread resolved once per trap). The RAM figures of §4.6 were
measured at `bd41ff18`, before it. sawlang 0.26.0 (fast 64-bit division,
SL-1232) is about to be tagged and sawos's pin follows it; nothing here
depends on that change, and R1 links at whatever pin main holds then.

Conventions. `[read F:L]` cites a file and line read; `[ran ...]` a command
run, with its output in `.leadwork/SO-103/r3-evidence/` or `r4-evidence/`;
UNVERIFIED marks a claim that was neither. "Believed" marks an estimate with
no measurement behind it. Paths without a prefix are in the sawos tree. `$S`
is the scratch directory revision 3's commands ran in,
`/private/tmp/claude-501/-Users-shawn-Projects-sawos/34c0d76b-723c-482d-939f-716d368f6e5c/scratchpad/so103r3`,
and `$S4` revision 4's, the same path ending `so103r4`; their scripts, image
descriptions and probes are copied into the two evidence directories. `$T`
is the toolchain checkout,
`.toolchains/b5b73b1a4e810919fb163ffce51468d0f4707727`.

**The owner's rulings on revision 3:** the libraries, glue and ROM scripts
are pinned at ESP-IDF v5.4.1 as one set; the S3 moves to the lead's machine
before R3's first board run; and if L0's worst delivery at 240 MHz is over
about 200 µs, the S3's trap path is worked on before R4.

The pinned library set:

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
from the `v5.4.1` tag [ran `$S/scripts/rawget.py`], into `$S/dl/idf541/`;
IDF's `components/esp_rom` is read from a v5.4.1 checkout (`idf541` below
means either).

What this design depends on, as built: the priority scheduler of spec §7
(SO-148), SMP on the S3 (SO-170, SO-199), windowed threads and FP state
(SO-112, SO-126, SO-179), the clock keys (SO-113, SO-132, SO-147), per-process
limits (SO-105), the PSRAM board (SO-102), the images and packaging of SO-95,
the UART driver (SO-165), the randomness source (SO-185) and Track A
(`drivers/netstack`, `netserve`, `svc-net`, `svc-virtio-net` and the
protocol packages).

---

## 1. Verdict

**Go.** Nothing in the libraries at v5.4.1 rules out wrapping them, and the
kernel provides what the radio needs from a scheduler, a clock and per-process
limits. What is left before the radio's board stages is board description,
image layout, two HAL items, one placement decision for the owner (§4.3.2)
and one measurement on the part.

### 1.1 The conditions, against the tree

```
condition                       state             what the radio gets
1 windowed processes            done              windowed C and Saw in one
                                                  process (§3)
2 priority scheduler, ceiling   done differently  8 levels, bands, preemption
                                                  on wake, a per-thread
                                                  section; exclusion on one
                                                  core (rule 4.5); a section
                                                  can be stretched by other
                                                  processes (§4.3.2)
3 clock and memory-SPI          done; the ROM's   pll160 and pll240, APB at
                                delay rate is K9  80 MHz on both (§4.5)
4 per-process numbers           mostly done       handles to 128, pools,
                                                  ceilings; grant budget 16
                                                  (Wi-Fi alone fits, BLE not)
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
   `windowed_saw_threads`, `windowed_spill_fault*`, `windowed_fill_fault*`).
   sawlang's freestanding suite has an `xtensa-windowed` row [read
   $T/CLAUDE.md:196, $T/tools/freestanding_runner.py:110]. FP and `BR` per
   thread are done (SO-179). Rule 3.1's two gates are met (§3.3).
2. **The priority scheduler: done, with the ceiling done differently.**
   §4.3 states requirement 4.1 and holds the scheduler as built to it. The
   radio gets eight levels and a full band map, strict priority with
   preemption on wake, an inheritance lock, park and wake by thread ID with
   deadlines, and the latency record. The ceiling is the section, per thread
   and on its own core: with every radio thread on core 0 (rule 4.5) no
   radio thread runs while another holds a section, and a radio thread woken
   above another process's running thread pulls the holder ahead of that
   thread (probed, §4.3.2). The section's own length while no radio thread
   waits on it is bounded by the radio's band map, which the owner ruled
   (§4.3.2, fix 4): every band a radio thread holds a section in sits above
   every other process's levels, so no other process's thread preempts a
   holder.
3. **The clock: done, with one item open.** Requirement 4.3's items are met
   by the `pll160` and `pll240` keys and the flash keys (§4.5), measured on
   the part (ABI.md §14h), but the switch leaves the ROM's delay rate at the
   boot clock, which the ROM's own PHY code reads (K9, §4.5).
4. **Per-process numbers: mostly done.** Handle blocks reach 128 handles
   [ran `sosimage slabs`: `handles=32 handle_block=16 table_blocks=6`];
   `[ceilings]`, `pools` and `heap-ram` exist (SO-105, SO-120, SO-125). The
   grant-row budget is 16 on every Xtensa board [read
   hal/xtensa-common/kernel/lib.saw:136]: the radio needs 14 rows for Wi-Fi
   and 17 with BLE (§4.4), so BLE waits for the 20 the owner ruled (K5).
5. **Kernel SRAM: done differently.** The kernel stack is 16 KiB [read
   hal/xtensa-esp32s3/kernel/esp32s3.ld:125] against a measured peak of
   2,336 bytes, and an image with the owner's networking slab totals links
   with 5,360 bytes left on the S3 and 5,232 on the R8 (§4.6.1).
6. **Process SRAM: open, and measured** (§4.6.2).

### 1.2 What is left open

- **The ROM's reserved RAM** (0x3FCE_EE34 to 0x3FCF_0000) is inside the
  S3's process range [read hal/xtensa-esp32s3/kernel/lib.saw:202-203,
  hal/xtensa-esp32s3/board.toml:41], which the builder fills with regions
  and pools (rule 2.1, K5).
- **The radio's flash:** a child slot is 128 KiB and a board has four
  [read hal/xtensa-esp32s3/board.toml:69, hal/xtensa-esp32s3-r8/board.toml:90,
  tools/sosimage/src/layout.saw:240], while the radio's code is several times
  a slot and a box with networking has six children or more (K7, §5.6).
- **The ROM's delay rate and its prints:** the ROM's radio code times its
  waits by a variable the clock switch leaves at the boot rate, and prints
  straight to UART0 (K9, §4.7).
- **A section stretched by other processes** (§4.3.2): ruled, fix 4, the
  radio's band map above every other process (K10).
- **Interrupt delivery on the part is unmeasured.** The latency record
  exists; nothing has read it on silicon. An IPC round trip, four traps, cost
  about 100,000 cycles warm at 240 MHz before SO-199 (SO-197's board table),
  so one trap and switch is believed to cost near 25,000 cycles, about
  100 µs. L0 measures it; by the owner's ruling, a worst delivery over about
  200 µs puts the trap path before R4.
- **Process SRAM for both radios beside the box:** K8.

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

### 2.4 Undefined symbols, and what the ROM scripts do with them

**Which ROM scripts.** For the S3, IDF v5.4.1 links `esp32s3.rom.ld` and
`esp32s3.rom.api.ld` always; `esp32s3.rom.bt_funcs.ld` when
`CONFIG_BT_CTRL_RUN_IN_FLASH_ONLY` is off, its default; `libgcc` when
`CONFIG_COMPILER_FLOAT_LIB_FROM_GCCLIB` is set (the Xtensa choice; its Kconfig
is outside the checkout read, so UNVERIFIED); `version` and `newlib` by the S3's
ROM capabilities `ESP_ROM_HAS_VERSION` and `ESP_ROM_HAS_NEWLIB` [read idf541
components/esp_rom/CMakeLists.txt:100-109, :125-126, :277-279;
components/esp_rom/esp32s3/Kconfig.soc_caps.in:70, :106]. The seven
`esp32s3.rom.ble_*.ld` scripts are linked only when
`CONFIG_BT_CTRL_RUN_IN_FLASH_ONLY` is on, each when a controller feature is off
[read the same CMakeLists.txt, :228-252], and they are knock-outs: each points a
disabled feature's handlers at the dummy 0x4000_0000 (`esp32s3.rom.ble_50.ld`
holds 46 such lines) [ran `grep -c "= 0x40000000"` on each]. **The radio links
the default set and no `ble_*.ld`:** one would send a live controller function
to 0x4000_0000.

Union of undefined minus union of defined over each set, each name looked up
in that default set and classified by the script it is in and its address
[ran `$S/scripts/libscan.py`; `r3-evidence/an/v541/undef-*.txt`; the
script-kind counts below are `$S4/scripts/romkinds.py`'s, which reads
assignments outside comments and tells `PROVIDE` from plain,
`r4-evidence/romkinds.txt`]:

```
set                     total  ROM fn  ROM RAM  ROM ro  libc  libgcc  other
Wi-Fi (core, net80211,
  pp, phy, coexist)       122     11       60       3     12      14     22
BLE (btdm_app, btbb,
  phy, coexist)           149      9       80      42      8       6      4
both                      240     14      134      45     12      14     21
```

"libc" is a name in the ROM's `newlib` script or a C library name the
libraries call (`free`, `puts`, `sprintf`); "libgcc" a name in its `libgcc`
script. Of Wi-Fi's 122, the default scripts resolve 97 (96 by plain
assignment, one, `ets_delay_us`, by `PROVIDE`); 25 are the adapter's and the
glue's to define: `free`, `puts`, `sprintf`, `WIFI_EVENT`, the five
`*_printf` hooks, `phy_enter_critical`, `phy_exit_critical`, `hexstr2bin`,
and fourteen mesh hooks a station never reaches. Of BLE's 149 the scripts
resolve 143; `puts`, `sprintf`, `coexist_printf`, `phy_printf` and the two
PHY critical-section hooks are left.

1. **The adapter tables, reached through fixed ROM RAM.** The libraries load
   table pointers from words the ROM reserves: `g_osi_funcs_p`
   (0x3FCE_F940), `g_coa_funcs_p` (0x3FCE_F824) and the rest of the 134 ROM
   RAM names, between 0x3FCE_F820 and 0x3FCE_FFA8. The tables are IDF source
   at v5.4.1, and each follows its struct, not its initializer:
   - **Wi-Fi:** `wifi_osi_funcs_t` at `ESP_WIFI_OS_ADAPTER_VERSION` 8 has,
     for the S3, 119 members: `_version`, 117 function pointers once the
     ESP32/S2-only block (2) and the C6-family block (2) drop out, and
     `_magic` [read idf541 components/esp_wifi/include/esp_private/
     wifi_os_adapter.h:20, the struct's `#if` blocks]. IDF's S3 initializer
     names 118 and never sets `_coex_condition_set`, which stays NULL [read
     idf541 components/esp_wifi/esp32s3/esp_adapter.c:626-745];
   - **coexistence:** `coex_adapter_funcs_t` at `COEX_ADAPTER_VERSION` 2, 18
     members for the S3 (the ESP32-only and C2-only members dropped),
     initializer 18 [read idf541 components/esp_coex/include/private/
     esp_coexist_adapter.h:16-52];
   - **BT:** `osi_funcs_t` at `OSI_VERSION` 0x00010009, 60 members, no
     conditional ones, initializer 60 [read idf541
     components/bt/controller/esp32c3/bt.c:121-122, :161].
2. **ROM code called directly:** 11 functions for Wi-Fi
   (`phy_get_romfuncs`, `rom_phy_param_addr`, `esp_pp_rom_version_get`,
   `ets_backup_dma_copy`, `roundup2`, ...) and 9 for BLE (`ets_printf`,
   `gpio_matrix_out`, `bt_rf_coex_get_dft_cfg`, ...), and `ets_delay_us`
   through `esp32s3.rom.ld`'s `PROVIDE` (0x4000_0600, the ROM's call stub).
3. **ROM copies of library functions.** The default scripts assign, by plain
   assignment, 174 names the Wi-Fi set's archives also define, all in
   `esp32s3.rom.ld` (`ppEnqueueRxq = 0x40005598`, `lmacRxDone =
   0x400053ac`, ...), and 884 the BLE set's define (834 in
   `esp32s3.rom.bt_funcs.ld`, 50 in `esp32s3.rom.ld`). No archive defines a
   name the default scripts `PROVIDE`. `esp32s3.rom.ld` also holds 53
   assignments to library names inside comments (`/* ppRxPkt = 0x40005658;
   */` and the like), which IDF keeps for reference; those functions run
   from the library. A plain assignment takes the symbol in `ld.lld` and in
   GNU ld alike, so the ROM's copy is the one that runs; R1's check 2 holds
   the link to that, and holds `PROVIDE`s apart (§10.4).
4. **The C library and libgcc:** the ROM's `newlib` and `libgcc` scripts
   supply the string functions and the helpers; the adapter supplies `free`,
   `puts` and `sprintf`.
5. **IDF glue the libraries name:** `WIFI_EVENT`, the `*_printf` hooks,
   `phy_enter_critical`, `phy_exit_critical`, `hexstr2bin`, and the mesh
   hooks.
6. **Glue they need and do not name:** PHY bring-up (`phy_init.c`), the PHY
   init data, Wi-Fi init (`wifi_init.c`), the modem clock and reset code, the
   eFuse MAC read, timers, the event loop, NVS, and for WPA2 the supplicant
   (`components/wpa_supplicant`) with its crypto. The library also exports
   `esp_wifi_internal_osi_funcs_md5_check` and its crypto and type twins,
   which compare the adapter's headers with the library's by digest; whether
   v5.4.1's glue calls them is UNVERIFIED (`wifi_init.c` does not), and R2
   reads it.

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
  the radio needs K5 first. Three ROM words in the range are written from
  outside the ROM's radio code: the delay rate `s_ticks_per_us` (K9, §4.5)
  and the print hooks `_putc1` and `_putc2` (the radio, §4.7).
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

**Rule 3.1:** no Saw is compiled windowed for the radio until (i) sawlang's
freestanding suite runs a windowed Xtensa row and (ii) the S3 smoke runs
windowed Saw processes. Both hold (§1.1 item 1), so the radio may hold Saw:
its serve loop, the protocol servers and the glue that is not IDF source are
Saw, and the adapter tables and IDF's glue are C.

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
logging, ROM prints             a ring in the radio's region; the serve
                                thread drains it to the console (below)
storage: nvs_*                  RAM only (rule 2.3)
phy enable, clocks, reset MAC   IDF's esp_phy and modem-clock code, ported
coex hooks; BT sleep hooks      IDF's coex adapter; BT modem sleep off
IPC to the other core           unused: one core, IDF's UNICORE paths
```

**Logging.** In an image whose console is the UART driver, the driver holds
the console claim, and while it does `DebugPrint` answers `Claimed` to every
caller [read spec.md:5775, spec.md:2514]: the debug print reaches nothing.
So every log line, the libraries' `*_printf` hooks and the ROM's own prints
(§4.7) included, is appended to a ring in the radio's region, which costs
no trap and never parks, so it is legal inside a section. The serve thread,
which takes no section while it drains, writes the ring to the console
through the runtime's print: to the console driver's `uartproto` when the
image has one, through the debug print when the kernel owns the console. A
full ring drops lines and counts them, and the count is printed with the
next line that fits.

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
at v5.4.1 [read idf541 components/freertos/FreeRTOS-Kernel/portable/xtensa/
port.c]):

1. a critical section masks every interrupt at or below level 3 and every
   task switch (`portENTER_CRITICAL` raises `INTLEVEL` to
   `XCHAL_EXCM_LEVEL`, 3 on this core), so it runs for its own instructions'
   length;
2. a handler runs to completion before any task;
3. BT's handlers (level 3) preempt Wi-Fi's (level 1);
4. a task woken from a handler runs when the handler returns, if its
   priority is higher;
5. tasks are ordered by priority;
6. `_ints_off(mask)` disables one CPU interrupt and does not stop tasks.

**Requirement 4.1, what the scheduler must give the radio:**

1. levels inside one process: the radio's interrupt threads above its tasks,
   BT's above Wi-Fi's, the tasks ordered as their FreeRTOS priorities;
2. strict priority with preemption on wake, round-robin only within a level;
3. a ceiling for critical sections: while one radio thread holds one, no
   other radio thread runs, and no thread of another process lengthens it
   beyond what the libraries' own code takes;
4. `_ints_off(mask)` per line;
5. a stated holder for each object (who waits on what);
6. each line's delivery latency measurable on the part.

**Requirement 4.2:** a per-line latency record, read at the board stages
(L0, B3, B4); nothing about the libraries' deadlines is concluded before it
is read.

#### 4.3.1 What the kernel gives, as built

- **Levels** (requirement 4.1 item 1): eight system levels, a ready list per
  level on each core and a one-byte ready bitmap [read
  kernel/core/threads.saw:434-436, :933; spec §7, "A ready list per
  level"]. A declaration's `bands = "full"` maps band `b` to level `b`. The
  radio's six levels take Normal to Rt3:

  ```
  level  band    radio thread              beside it in the box image today
    7    Rt3     BT interrupt thread
    6    Rt2     Wi-Fi interrupt thread
    5    Rt1     BT controller task        root's console watchdog
    4    Rt0     timer thread              the UART driver's serve thread
    3    High    Wi-Fi task
    2    Normal  serve thread              root's main thread, svc-net,
                                           applications
  ```

  Root's watchdog is started at `Rt1` with no core named [read
  root/src/main.saw:1369], so on its starter's, core 0; the UART driver's
  serving thread runs at `Rt0` [read
  drivers/svc-uart-esp32s3/process.toml:7]; and an image that places
  nothing runs every process on core 0 [read spec.md:5061-5065].
- **Strict priority with preemption on wake** (item 2): every wake goes
  through `ready_push`, which compares the woken thread's level with the
  running thread of its core and asks for a switch at that core's next
  user-return boundary [read kernel/core/threads.saw:565-591]. A preempted
  thread goes to the head of its level.
- **The section** (item 3, in part; spec §7, "The section word" to "What a
  section forbids" [read spec.md:4564-4605, kernel/core/sched.saw:469-606]):
  each thread registers a pair of words, a depth it writes and a pending flag
  the kernel writes. Where the scheduler would start a sibling on the
  holder's core, in `pick_next` as the holder leaves the processor
  (`section_keeps`, :547) or in `take_next` as a sibling is taken off the
  lists (`section_displaces`, :591), it runs the holder instead and sets the
  flag; the holder's leave yields if the flag is set. Entering and leaving
  cost two stores and a load. The adapter enters it in `_wifi_int_disable`,
  BT's `_global_intr_disable`, the coexistence lock and
  `phy_enter_critical` (`sos_section_enter`, [read
  kernel/sysapi/src/floor.saw:878]).
- **Rule 4.5:** the radio's process is granted core 0 alone, and the adapter
  reads `sos_core()` [read kernel/sysapi/src/floor.saw:439] at each thread's
  start and stops the radio if it is not 0. The section acts on its holder's
  core alone, so it keeps radio threads apart only with all of them on one
  core; core 0 is the one that takes every device line and serves every
  Timer [read spec.md:5059].
- **What a section forbids:** a thread that parks or exits inside its own
  section faults its process (`SectionHeld`). The adapter's logging inside a
  section is the ring append of §4.1, which never traps.
- **`_ints_off(mask)`** (item 4): a flag per line in the adapter; the
  interrupt thread waits for `_ints_on` before running the handler. The
  kernel has no mask op [read spec.md:5622]; a fired line stays masked
  until its thread acks it.
- **Interrupt objects** [read spec.md:5578-5630]: mask on fire, ack to
  rearm, at most one fire outstanding. The S3 HAL routes each unmasked line
  to one of nine level-1 CPU interrupts [read
  hal/xtensa-common/kernel/lib.saw:730]; the radio's four lines, the UART's,
  GPIO's and LEDC's make seven.
- **Who holds what** (item 5): the BT interrupt thread holds the Interrupts
  for `BT_BB` (5) and `RWBLE` (8) on its Waiter; the Wi-Fi interrupt thread
  `WIFI_MAC` (0) and `WIFI_PWR` (2) on its own; the serve thread the
  outlets on a third, with its wait word armed so that a library event wakes
  it with `THREAD_WAKE_OP`. The timer thread and the tasks hold nothing but
  their IDs.
- **Latency** (item 6, requirement 4.2): built. The kernel stamps each fire's
  claim and the first return to user mode of the thread it is delivered to;
  `InterruptOp.Latency` answers the count and the worst interval since the
  last read [read kernel/core/irq.saw:311-337, kernel/core/sched.saw:206,
  kernel/core/dispatch.saw:3121-3166].

#### 4.3.2 Another process's thread and a held section

Under rule 4.5 the section keeps the radio's threads apart. What it does with
another process's threads on core 0 decides requirement 4.1 item 3's second
half. Two cases.

**A radio thread waits on the holder.** Say the Wi-Fi task (3) holds a
section, the UART driver's serve thread (4) preempts it, and a Wi-Fi line
fires. The fire wakes the Wi-Fi interrupt thread (6), which is above the
running UART thread, so `ready_push` asks for a switch; `pick_next` requeues
the UART thread, `take_next` pops the interrupt thread, and
`section_displaces` finds the holder ready inside its section and runs it in
the interrupt thread's place [read kernel/core/sched.saw:591-606,
kernel/core/threads.saw:800-818]. The holder then keeps the processor while
its sibling is the highest ready thread (`section_keeps`, :547-562), whatever
else wakes below that sibling's level; it leaves, yields, and the handler
runs. So the handler waits for the delivery, the rest of the holder's section
and any thread of another process at or above the handler's own level, and
not for the UART's service. **Probed:** a `between` round added to the
`section` case in a scratch copy of main has a child holder at level 1, root's
thread M at 2 woken by the holder's signal, and the child's H at 3 woken by
M; M then spins until H has run. The case passes on riscv32 and on the S3
emulator, with the holder's line after M's first and before H's and M's last
[ran `locked.sh python3 tools/sos_runner.py --case section --arch riscv32`
and `--board esp32s3 --case section` in `$S4/tree`; the round is
`r4-evidence/section-between.diff`, the transcripts
`r4-evidence/run-section-*.log`]. Had the holder stayed behind M, M would
have spun for good. The interrupt path differs from the probe only in where
the wake starts; both go through `ready_push` (the existing `irq` round
holds a fire's wake to the same rules).

**No radio thread waits.** A thread of another process above the holder's
level preempts it, and at a slice's end a thread of another process at the
holder's own level takes its turn (spec.md:4586-4596). The section then lasts
its own instructions plus whatever those threads run on core 0, where under
IDF it lasts its own instructions. That matters if a library or the PHY
glue times a hardware sequence inside a critical section, or counts on a
task-level critical section ending before a deadline its own interrupt
does not watch. Whether any does is UNVERIFIED; nothing in the binaries says.
In the box image today, the UART driver (4) and root's watchdog (5) are
above the Wi-Fi task (3) and the timer thread (4) on core 0, and svc-net and
root's main thread share the serve thread's level (2).

**The fixes, priced:**

1. **Give the radio core 0** (no kernel change). Every other process's
   threads run on core 1, so no thread of another process runs above or
   beside a radio thread on core 0. Needs:
   - an image-level core placement for a process (`[[process]] cores` and
     `core`), since a declaration names cores for every board the package
     runs on and the plain ESP32 has one: the builder carries it into the
     plan, which already has the children's `cores` and `core` [read
     tools/sosimage/src/plan.saw:1275-1282]; small (S, builder);
   - root's watchdog started on the last core of root's set rather than its
     starter's (root, S);
   - root's main thread stays on core 0, as spec §12 has it, at level 2; it
     is parked but for the launch and the end, and is named as the one
     exception.
   Costs: the UART driver's, GPIO driver's and every other device's line is
   still taken on core 0 and its thread woken on core 1 by the reschedule
   interrupt, one cross-core signal and one more trap per interrupt
   (believed near 100 µs at 240 MHz each way; the UART's 128-byte FIFO holds
   11 ms at 115200 and 0.64 ms at 2 Mbaud, so no byte is lost); each such
   trap on core 0 still delays the radio by its own length. The watchdog's
   kill comes the same second. svc-net's and the applications' work moves off
   the radio's core, which helps the radio more than it costs them. BLE's
   connection events then wait only for the radio's own sections and the
   kernel.
2. **Make the section a real ceiling** (a kernel change). While a thread is
   inside a section registered as a ceiling, the scheduler ranks it at its
   process's cap, the highest level its map grants, in three places: the
   wake compare in `ready_push`, the requeue in `pick_next`, and the slice's
   end. Opt-in per registration (a flag in `SECTION_WORD_OP`), so that the
   runtime's heap windows in every program do not all run at their caps.
   Scope: about four bullets of spec §7 rewritten ("The section holds back no
   other process" becomes "... below its cap"), `sched.saw` and
   `threads.saw`, cases on riscv32, arm64 and the S3, and the interplay with
   the inheritance lock's raised levels; size M, with a design note first,
   since it changes SO-148's ruled semantics. Cost per decision: one load of
   the running holder's depth, which `section_keeps` already reads. Costs to
   others: on the radio's core, every process below level 7 (the UART at 4,
   the watchdog at 5) waits for each radio section, a few hundred
   instructions under IDF and here also any trap the holder makes. Abuse: a
   process that never leaves a ceiling section starves every other process
   below its cap on that core, which a thread of its own at its top band
   could already do, so it grants no new authority, but "a section held for
   good starves only its own process" stops being true.
3. **Measure and name a bound** (no change). L0 runs the `between` round's
   shape on the part with an interrupt in place of M's signal, and B3 and B4
   have the adapter record each critical section's length per call site
   (CCOUNT at enter and leave, the maximum printed with the arena marks).
   The bound the design would accept: a handler's delivery is the kernel's
   delivery plus the holder's remaining section (shown above); a section's
   own length is what B4 prints, with no other process's work in it only
   under fix 1, 2 or 4.
4. **Rank the radio above every other process with its band map** (no
   kernel change; the owner's proposal). A section is stretched only by a
   thread of another process above or beside the holder's level, so a band
   map (spec §7) that puts every band a radio thread holds a section in
   above every other process's levels leaves none. The radio keeps its
   eight bands and R2a's assignment of them (a Wi-Fi task at `Normal` or
   `High`, the timer thread at `Rt0`, a BLE task at `Rt1`, the interrupt
   threads at `Rt2` and `Rt3`); its map is

   ```
   band     Background  Low  Normal  High  Rt0  Rt1  Rt2  Rt3
   level         0       1     4      5     5    5    6    7
   ```

   with `bands-alone-above = 3`. The two interrupt threads keep separate
   levels, so a BT fire preempts a running Wi-Fi handler (assumption 3), and
   both are above every task (assumptions 2 and 4). Every other process
   stays at level 3 or below, so an image clamps a full-map child (the
   console UART driver's serving thread, `Rt0`) to 3; root's watchdog
   (`Rt1`, 5) is the exception and ties with the radio's `High`, `Rt0` and
   `Rt1` threads: a wake at the running level never preempts, so the
   watchdog runs only at a slice's end, for its check. Costs: the radio's
   `High` tasks, its timer thread and its BLE tasks share level 5 and take
   turns rather than order strictly
   (IDF puts them at 22 to 23 of 25, close already, and B4 shows it if it
   matters); the radio's long work (WPA2 key derivation, PHY calibration)
   holds core 0 for its length, while the other processes run on core 1.
   Device lines are taken on core 0 alone, and a thread woken there that may
   run on core 1 is rescheduled to it [read
   hal/xtensa-esp32s3/kernel/lib.saw:1238-1261; `s3_core_irq` holds a thread
   on core 1 taking UART0's fires], so the box image grants the other
   processes core 1 as well (K10). Needs, all in the builder: a declaration
   that states an explicit band map (today `bands` is `"simple"` or
   `"full"`), carried into the plan for root's existing `BandMap`; and a
   refusal of an image in which another process reaches the radio's lowest
   section-holding level, with a case that goes red without it.

**Ruled (revision 5): fix 4 with fix 3.** Fixes 1 and 2 are not taken. The
`between` round joins the gate (K10).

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
`ESP_PM_APB_FREQ_MAX` [read idf541 components/esp_wifi/src/
wifi_init.c:434], and the S3's `soc_caps.h` does not define
`SOC_MODEM_APB_CLOCK_IS_INDEPENDENT`. APB is 80 MHz with the CPU on the PLL.

**Requirement 4.3, the clock switch:** (1) made once, at boot, before
`hal.memory_init()`; (2) the console's clock moved to the crystal first;
(3) the memory-SPI dividers set for the new clock; (4) the switch made as
IDF makes it; (5) from IRAM; (6) the clock stated and checked; (7) nothing
afterwards changes it, and whatever the ROM's code reads of it is right.
Against the keys as built:

1. `kmain` calls `hal.clock_init()` first and `hal.memory_init()` after the
   banner, and no clock change follows [read kernel/main.saw:28-43]. Met.
2. Each writing key moves UART0's clock to the crystal when it is not there
   (ABI.md §14d's table). Met.
3. The clock key sets the PSRAM's divider on the R8, and a flash key other
   than `rom` needs a clock key on the PLL; the kernel's compile refuses an
   image built otherwise (ABI.md §18d). Met.
4. The BBPLL through the ROM's windowed analog routines, the LDOs from the
   eFuse calibration for 240 MHz (`s3dbias`), the store sequence from IRAM
   (ABI.md §14b to §14d). Met at 160 and 240 MHz.
5. `sos_clock_store` and the PLL bring-up run from IRAM. Met.
6. The clock is an image's build key; the kernel prints the clock words and
   the measured MHz and refuses LDO settings outside IDF's range
   (`pll240_refused`). The radio's images state `pll240`. Met.
7. **Not met for the ROM.** The ROM times its delays by `s_ticks_per_us`
   (0x3FCE_F758, inside rule 2.1's range): `ets_delay_us` (0x4004_1A68)
   reads it and spins on CCOUNT, and `ets_update_cpu_frequency`
   (0x4004_1A84) writes it [ran `xtensa-esp-elf-objdump -d` of
   `esp32s3_rev0_rom.elf`, `r4-evidence/rom-delay.txt`]. The S3's keys never
   write it (ABI.md §14b, the X1 and Q6 rows: "no: the ROM delay loop's
   variable"), so after the switch it still holds the boot rate. Sixteen
   calls inside the ROM reach `ets_delay_us` directly, among them the PHY's
   `rom_pll_vol_cal`, `rom_write_chan_freq`, `rom_iq_est_enable` and
   `_disable`, `rom_pkdet_vol_start`, `rom_phy_pwdet_always_en`,
   `rom_phy_dis_hw_set_freq`, `rom_pbus_force_mode` (2),
   `r_cali_phase_match_p` (2), `hal_mac_deinit` (2) and `ic_mac_deinit` (2):
   at 240 MHz each of their waits is short by the ratio of 240 to the boot
   rate. A definition the radio links cannot reach a call inside the ROM.
   **K9:** the S3's clock keys write the ROM's ticks per microsecond as part
   of the switch, as IDF's `esp_rom_set_cpu_ticks_per_us` does and as the
   plain ESP32's `clock.c` does for its ROM [read
   hal/xtensa-esp32/kernel/clock.c:141-143, :270-283]; the kernel's own ROM
   calls after the switch (the PSRAM's bring-up among them) then time right
   too. The radio checks `ets_get_cpu_frequency()` against 240 at its start
   and stops on a difference, and links no `ets_delay_us` of its own: the
   libraries reach the ROM's through `esp32s3.rom.ld`'s `PROVIDE`.

**Requirement 4.4, measured on the part before the clock is trusted:** done
for the clock (ABI.md §14h) and for the PSRAM at each key (ABI.md §16,
§17).

### 4.6 RAM

#### 4.6.1 Kernel SRAM, measured

Built at `bd41ff18` with the networking image's keys, `pll240` and `qio80`, the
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

### 4.7 What the ROM's radio code does on its own

The ROM's Wi-Fi, PHY and BT code runs in the radio's threads, but two things
it does reach past the radio:

- **Its delays** read the ROM's delay rate (§4.5 item 7, K9).
- **Its prints.** `ets_printf` (0x4004_423C) is called directly from ROM
  radio code: `r_rwble_isr` 6 times, `rom_pll_vol_cal` 3, `r_cali_phase_match_p`
  3, `r_vhci_send_to_host` 2, a run of `r_lld_*` functions,
  `rom_txpwr_cal_track` and others [ran the same disassembly;
  `r4-evidence/rom-prints.txt`]. It writes through the ROM's `_putc1`
  (0x3FCE_F754) and `_putc2` (0x3FCE_F750), inside rule 2.1's range, whose
  default writes UART0's FIFO directly: the console's device, which the console
  driver owns. `ets_printf` is a plain ROM assignment, so the radio cannot
  replace it. **The radio installs its own output first:** before its first
  library call it calls `ets_install_putc1` (0x4000_05DC) with an adapter
  function that appends to the log ring of §4.1, and `ets_install_putc2` with
  none. Nothing else in sawos calls `ets_printf`, so the words are the radio's
  to set. Until they are set, and if the radio dies before setting them, a ROM
  print reaches UART0 (§5.7).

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
pool's memory record, three `serve` records, `ram = "fast"`, the band map
of §4.3.2's fix 4, `cores = [0]`, the quotas and `[ceilings]` of §4.4, and its
build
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
cores = [0, 1]              # K10: the image grants every process but the
                            # radio both cores (§4.3.2, fix 4)
```

### 5.6 What this asks of other work

1. **K5** (boards): rule 2.1's range and `use = "rom"`, the radio's device
   rows, a device with two lines, the R8's grant budget of 20.
2. **K7** (builder and boards): the child slots follow the image, in count
   and length. A board states a slot range, and the builder divides it among
   the image's children, each slot sized from its linked image (rounded to
   the flash MMU's page and staggered as today), refusing an image whose
   slots do not fit the range. The count is the image's: a box with
   networking has the console, GPIO, PWM, the controller, the radio and
   svc-net at least, six children against today's four
   [read hal/xtensa-esp32s3/board.toml:68-69, tools/sosimage/src/
   layout.saw:240]. The radio's code and read-only data are 0.37 MiB of
   library for a station and 0.63 MiB with BLE before `--gc-sections`
   (§2.1), plus glue and the supplicant, believed 0.2 to 0.3 MiB. The
   images built for §4.6.1 end their flash at about 2.03 MiB [ran: `flash
   used=476525 end=2127248`]; whether the box with networking fits the
   boards' described 4 MiB is the builder's to compute once K7 measures
   each slot, and the R8 part's own flash size is to be read, not assumed
   (an N8R8 module is 8 MiB by its name, UNVERIFIED on the owner's part).
3. **K8** (HAL and builder): root's region from root's need (§4.6.2).
4. **K9** (HAL): the S3's clock keys write the ROM's delay rate (§4.5).
5. **K10** (builder, cases): a declaration states an explicit band map,
   carried into the plan; the builder refuses an image in which another
   process reaches the radio's lowest section-holding level; an image grants
   a process cores; the `between` round joins the `section` case
   (§4.3.2, fix 4).
6. **SO-155** (open): a stack length per process.
7. **The archives and ROM scripts** reach the build through a pin and a
   cache (§10.4). Blade links a package's prebuilt archives into an image
   (`[native.<triple>] archives`) [read $T/blade/src/linkinputs.saw:143-171].
   The sections the libraries use that `user.ld` does not name reach the
   image through a hook in `user.ld` (§10.4, check 4).

### 5.7 What a fault in the radio can reach

**On the Flat tier, everything:** the S3 core has no privilege (ABI.md §5e).
A fault or a hostile path in the libraries can corrupt the kernel and every
process, reprogram clocks and the interrupt matrix, drive the eFuse and flash
controllers, DMA where the MAC's DMA reaches, and transmit. The syscall-path
checks still hold, and a crash is reported with the radio named. **The
console's device is in the radio's reach by design too:** the ROM's radio
code prints to UART0 through the ROM's `_putc1` until the radio installs its
own (§4.7), so a radio that dies before that, or a fault that clears the
word, puts ROM text among the console driver's bytes. With memory protection
(the S3's PMS, unprobed) CPU accesses would be confined to the radio's rows;
DMA would not be, and neither would the ROM's own writes made in the radio's
threads.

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
B2  windowed and FP cases on silicon                 no record of a windowed
                                                     case run on the part;
                                                     folded into L0
L0  without the radio, at pll240: (a) a GPIO loopback or TIMG1 alarm line
    bound to a thread at Rt2 while another process runs at Rt0,
    `InterruptOp.Latency` printed; (b) the `between` shape with that line's
    fire in place of M's signal: a holder at High inside its section, a
    thread of another process at Rt0 spinning, the line's thread at Rt2;
    its latency printed against (a)'s; (c) the windowed and FP cases. By the
    owner's ruling, a worst delivery over about 200 µs puts the trap path
    before R4.
B3  PHY bring-up with full calibration (R3): PHY version, MAC, arena
    high-water marks, the longest section per call site, a ROM data word
    against the ROM ELF's initial value, the ROM's delay rate read back, the
    kernel stack's peak, each line's latency record.
B4  Wi-Fi scan (R4): SSIDs, channels, RSSI; latency and section lengths under
    the radio; whether frame buffers in PSRAM work.
B5  association, WPA2-PSK (R5c), with credentials.
B6  DHCP, ping and UDP over Wi-Fi through svc-net (R6).
B7  BLE advertising from raw HCI.
B8  a GATT connection from a phone.
B9  Wi-Fi and BLE together.
```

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
   measures it without the radio, B4 with it; over about 200 µs the trap path
   comes first (the owner's ruling), then an upcall path.
2. **The libraries tolerate the section in place of masking**, on one core
   (rule 4.5), with the section's length either free of other processes'
   work (fix 4 of §4.3.2) and measured (fix 3).
3. **The task order the bands give suits the libraries.** R2 logs the
   requested priorities; B4 runs under them.
4. **`ld.lld` resolves the ROM scripts as GNU ld does.** R1 compares once.
5. **The ROM's reserved RAM is intact after direct boot**, and the ROM's
   words in it the radio and K9 write (`s_ticks_per_us`, `_putc1`,
   `_putc2`) are the only ones anything but the ROM's radio code writes. B3.
6. **No library path writes eFuse or flash.** A literal scan and the ROM's
   call graph only.
7. **One core suffices** (IDF's UNICORE paths).
8. **The internal SRAM table holds** (§4.6.2): rule 4.4.
9. **The Wi-Fi MAC's DMA reaches PSRAM:** B4.
10. **The adapter's tables match the libraries:** each table follows
    v5.4.1's struct for the S3 (§2.4 item 1).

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
       DHCP cases on the R8; after A7a, whose net path it runs on.
```

A7 does not block the radio; R6 needs A7b's build of `svc-net`.

### 10.2 Track K: what the radio still needs from the HAL and the builder

```
K5  M  the S3 boards for radio images: rule 2.1 (`use = "rom"`, sram and
       RAM_TOP to 0x3FCE_EE34), the radio's device rows, a device with two
       lines, the R8's grant budget of 20; with SO-171's device shape if it
       is settled, or a format that shape can absorb.
K7  M  child slots that follow the image, in count and length, within the
       board's slot range (§5.6 item 2).
K8  S  root's region from root's need on the S3 boards (HAL and builder);
       needed for both radios beside the box, not for the radio's stages.
K9  S  the S3's clock keys write the ROM's ticks per microsecond at the
       switch (§4.5 item 7); ABI.md §14b's X1 and Q6 rows follow.
K10 S  the radio's band map (§4.3.2, fix 4): an explicit band map in a
       declaration, carried into the plan; the builder's refusal of an image
       in which another process reaches the radio's lowest section-holding
       level; an image's cores for a process; and the `between` round in
       the `section` case on every profile.
L0  S  interrupt latency and the inversion shape on the part (§7.3), with
       the windowed and FP cases.
```

### 10.3 Track R: the radio

```
unit   size  needs                   board  what
R1     M     -                       none   the link (§10.4)
R2a    M     R1                      none   adapter: RTOS objects over park,
                                            wake, the wait word, sos.Lock;
                                            software timers; the section in
                                            the critical sections, rule 4.5;
                                            the log ring (riscv32 gate, then
                                            windowed in the S3 smoke)
R2b    M     R1                      none   adapter: memory (two arenas,
                                            high-water marks), NVS in RAM,
                                            random, MAC, the ROM's putc
                                            (§4.7), radioconfig
R2c    M     R2a, K5                 none   interrupt threads at Rt2 and
                                            Rt3, _ints_off, _is_from_isr
R3     M     R2a, R2b, K5, K7, K9    B3     PHY bring-up and calibration on
                                            the part
R4     M     R2c, R3, L0 (and the    B4     Wi-Fi scan; wlanproto's Scan
             trap path if L0 says)
R5a    M-L   R2a, R2b                none   the supplicant built windowed
                                            with internal crypto; links
R5b    M     R5a                     none   pruned to a station; its size
R5k    S     -                       none   wificred from the environment in
                                            the builder (§5.8)
R5c    M     R4, R5b, R5k            B5     association, WPA2-PSK
R6     M     R5c (or R4 on an open   B6     netdevproto served by the radio;
             AP), A7b                       DHCP and ping over Wi-Fi through
                                            svc-net
```

**Track B (BLE)** after R4: B-1 (M) controller init, `hciproto` and
advertising (B7), with the R8's grant budget from K5; B-2 (L) the Saw host;
B-3 (L) pairing; B-4 (M) coexistence (B9).

### 10.4 R1, ready to brief: the link

**Goal.** The radio package links, windowed, against IDF v5.4.1's archives
and ROM scripts, with every adapter entry a stub; nothing live is left
undefined, the ROM's copies resolve to the ROM, and its sizes after
`--gc-sections` are known. Build-only: nothing runs it.

**Where the archives live: a pin and a cache, as the toolchain.**

- **`espressif.pin`** at the tree's root names the IDF tag and commit, each
  library repository's commit (the table at the head of this design), and
  for every file used its path in its repository and its SHA-256: the seven
  archives a station and BLE link (`libcore`, `libnet80211`, `libpp`,
  `libphy`, `libcoexist`, `libbtbb`, `libbtdm_app`, 3,945,630 bytes), the
  six default ROM scripts (`esp32s3.rom.ld`, `.api.ld`, `.bt_funcs.ld`,
  `.libgcc.ld`, `.newlib.ld`, `.version.ld`, from IDF's
  `components/esp_rom/esp32s3/ld/`), and the three adapter headers the
  tables are written against (`wifi_os_adapter.h`,
  `esp_coexist_adapter.h`, and `bt.c`'s `osi_funcs_t`).
- **`tools/espressif.py`** (Python, as `tools/toolchain.py` is, since it
  fetches over HTTPS) fetches each file by commit into
  `~/.cache/sawos-espressif/<idf-commit>/` (`SAWOS_ESPRESSIF_CACHE` moves
  it), checks every SHA-256 and refuses a mismatch by name;
  `SAWOS_ESPRESSIF_ROOT=/dir` names a directory instead, checked the same
  way.
- **The runner links `.espressif`** at the tree's root to that directory, as
  it links `.sawlang`, and `.gitignore` gains it.
- **The builder sees them through the package:** the manifest names the
  archives under `[native.xtensa-esp-unknown-elf] archives =
  ["../../.espressif/..."]`, which Blade passes to `ld.lld` after the Saw
  object [read $T/blade/src/linkinputs.saw:143-171]; the package's
  linker script INCLUDEs `user.ld` and the six ROM scripts through the same
  link.

Committing the archives instead would put about 4 MB of binary into a
sawtracker patch at every library release; the gate already fetches its
toolchain by pin.

**`user.ld`'s hook.** The libraries put code, literals and data in sections
`user.ld`'s three rules do not name: `.iram1` and `.iram1.N` (180 sections)
with as many literal pools, the `.wifi0iram`, `.wifirxiram`,
`.wifislprxiram`, `.wifislpiram`, `.wifiorslpiram`, `.wifiextrairam` and
`.coexiram` families with their literals, `.rodata_wlog_*` (1,063 sections)
and `.dram1.N` [ran `llvm-readelf -S` over the archives,
`r4-evidence/sections.txt`; read hal/xtensa-common/user/user.ld]. `ld.lld`
would place them as orphans, which breaks the image's three segments.
Neither naming `.text` again in the package's script nor `INSERT AFTER .text`
fixes it [ran in `$S4/probe`, `r4-evidence/ld-probes.txt`]:

- `INCLUDE`ing a `user.ld` stand-in and then `SECTIONS { .text : {
  *(.iram1 .iram1.*) } }` gives two output sections named `.text`;
- `INSERT AFTER .text` links, but `user.ld` places `.rodata` at the flash
  offset right behind `.text` by formula, so the inserted code lands on the
  flash bytes `.rodata`'s data-bus address names, with no error;
- an `INCLUDE` inside the `.text` rule's braces puts the RAM-code in the one
  `.text`, beside its literals.

So `user.ld`'s `.text`, `.rodata` and `.data` rules each gain an `INCLUDE` of
a fragment the builder writes for every process (empty unless its
declaration names one), and the radio's fragments are `*(.iram1 .iram1.*
.wifi0iram .wifi0iram.* .wifirxiram.* .wifislprxiram.* .wifislpiram.*
.wifiorslpiram.* .wifiextrairam.* .coexiram.*)`, `*(.rodata_wlog_*)` and
`*(.dram1 .dram1.*)`. The `.N.literal` sections are matched by `.iram1.*`
and the like, and an input-section list keeps input order, so each literal
pool stays ahead of its function within `l32r`'s reach.

**Inputs.**

- the pin and the fetch above, and `user.ld`'s hook;
- `drivers/svc-radio-esp32s3/`: `Saw.toml` (`[sos.xtensa-esp-unknown-elf]`
  with `target-features = "+windowed"` and its own linker script;
  `[native.xtensa-esp-unknown-elf]` with the archives and the C sources), a
  `process.toml` naming the three fragments, a Saw `main` that calls
  `radio_link_entries()` once, and three C sources:
  - `entries.c`: `radio_link_entries()` calls the entry points a station and
    the BLE controller reach, each with arguments the stubs never let it
    use: `esp_wifi_init_internal`, `esp_wifi_set_mode`, `esp_wifi_start`,
    `esp_wifi_scan_start`, `esp_wifi_connect_internal`,
    `esp_wifi_internal_reg_rxcb`, `esp_wifi_internal_tx`,
    `esp_wifi_set_country`, `register_chipv7_phy`, `phy_wakeup_init`,
    `coex_pre_init`, `coex_init`, `coex_enable`, `btdm_osi_funcs_register`,
    `btdm_controller_init`, `btdm_controller_enable`,
    `API_vhci_host_register_callback`, `API_vhci_host_send_packet` (each
    defined in the v5.4.1 archives [ran `llvm-nm -g` over them;
    `esp_wifi_connect` is IDF glue and is not]);
  - `tables.c`: the three tables, each laid out by its v5.4.1 struct for the
    S3, with a compile-time size check (Wi-Fi 119 members, coexistence 18,
    BT 60); every function member a stub except the Wi-Fi table's
    `_coex_condition_set`, which stays NULL as IDF leaves it;
  - `stubs.c`: a stub for every other name of §2.4's lists that no script
    resolves; each stub writes its name to the log ring and stops the
    process. It defines no name a ROM script `PROVIDE`s.

**Outputs.**

- the radio's ELF, linked by `sosimage package` from a process description
  the runner writes with a 2 MiB slot and a 256 KiB region at scratch
  addresses, so no board changes (K7 is not needed to link);
- a report the check prints: the pin, the scripts linked, undefined names
  (none), the floor's names found, the ROM assignments checked and any that
  differ, the PROVIDE overrides (none), the sections and their sizes, and
  each input object's convention.

**Its checks, exact:**

1. **Nothing undefined, with a floor.**
   - The Blade link fails on any undefined symbol that survives
     `--gc-sections`, `ld.lld`'s default for an executable.
   - **The floor:** `llvm-nm` on the ELF finds every entry point
     `entries.c` names and each of `wDev_ProcessFiq`, `ppTask`, `pp_post`,
     `lmacProcessTxComplete`, `ieee80211_ioctl`, `bt_bb_v2_init_cmplx` and
     `r_llc_init`, so the check cannot pass with the libraries cut away.
     Under `--gc-sections` a name referenced only from dead code is not
     reported [ran in `$S4/probe`: a `dead` function calling an undefined
     `missing` links with `--gc-sections` and fails without it].
   - **A second link without `--gc-sections`**, made by the check itself with
     `ld.lld` on the objects Blade produced and the same script, also leaves
     nothing undefined, so `stubs.c` covers every name the pulled archive
     members reference.
2. **The ROM scripts, by kind.**
   - The linked scripts are exactly the six default ones; a `ble_*.ld` in
     the script fails the check, and no defined symbol of the ELF has the
     value 0x4000_0000.
   - **Plain assignments:** every name a linked script assigns plainly,
     outside comments, has the script's value in the ELF wherever the ELF
     holds it; in particular the 174 (Wi-Fi) and 884 (BLE) names the
     archives also define resolve to the ROM, and `g_osi_funcs_p` is
     0x3FCE_F940 and `g_coa_funcs_p` 0x3FCE_F824.
   - **`PROVIDE`s:** the names a linked script `PROVIDE`s that an input object
     defines equal a list the package names (`provide_overrides`), empty for
     the radio; every other `PROVIDE`d name the ELF holds has the script's
     value (`ets_delay_us` 0x4000_0600).
   - Once, in R1's investigation and not in the gate, the same objects are
     linked with GNU `xtensa-esp-elf-ld` and the two symbol tables compared.
3. **Windowed throughout, read two ways.** The archives' members, which GCC
   built, read `ABI=0` in `.xtensa.info`. Espressif's clang writes no
   `.xtensa.info` [ran in `$S4/probe`: a C file built windowed and built
   with `-windowed`, neither object has the section; the disassembly tells
   them apart, `entry` and `retw.n` against `ret.n` and `callx0`], so every
   object LLVM built (the C sources, the Saw object, the syscall stub,
   `sosrt`'s support) is held by its disassembly: every function begins with
   `entry`, and no `ret`, `ret.n`, `call0` or `callx0` occurs.
4. **Sections:** the ELF's allocated sections are exactly `.text`,
   `.rodata`, `.data` and `.bss` (no orphan, no second `.text`); the
   libraries' RAM-code is inside `.text`, `.rodata_wlog_*` inside `.rodata`,
   `.dram1` inside `.data` (rule 2.2).
5. **Sizes after `--gc-sections`:** printed for the record (flash and RAM),
   and held only to the slot and region the description gives.
6. **The pin:** every archive's, script's and header's SHA-256 matches
   `espressif.pin`.

**Targeted tests.** The new check as a build-only case of the S3 smoke on
both boards (`--board esp32s3 --case radio_link`, and its R8 variant);
`blade test` in `tools/sosimage` for the hook and the declaration key;
`windowed_process`, `windowed_saw_threads`, `thread_basics` and
`stock_root` on the S3 and the plain ESP32, whose processes all link through
the Xtensa `user.ld`, to show the empty fragments change nothing. Nothing
boots the radio.

**What R1 leaves to later units:** the task count and priorities the
libraries ask for (R2 logs them), the glue's own size (R2b, R5), whether the
glue calls the library's digest checks (R2), the slot (K7).

### 10.5 Dependencies, in order

Now, two at a time: A5d, A7a, K5, K7, K8, K9, K10, L0, R1
and R5k. Then: A7b after A7a; R2a and R2b after R1; R2c after R2a and K5;
R5a after R2a and R2b, R5b after R5a; R3 after R2a, R2b, K5, K7 and K9; R4
after R2c, R3 and L0, and after the trap path if L0's worst delivery is over
about 200 µs; R5c after R4, R5b and R5k; R6 after R5c and A7b. BLE follows
R4.

### 10.6 Board time

The S3 moves from the reviewer's machine to the lead's before R3's first
board run (the owner's ruling), displacing the plain ESP32 for that stretch.

- **One-shot stages, fine where the S3 is now:** L0, one or two runs.
- **Stages that need fast flash-and-capture rounds:** R3 (B3), R4 (B4), R5c
  (B5) and R6 (B6); B-1 to B-4 (B7 to B9).
- **Stages whose image is a secret:** R5c onward carry real credentials
  (§5.8), so their images are built on the machine that writes them, which
  after the move is the lead's.

### 10.7 What three months delivers

**Would:** A5d and A7 on the emulators; K5, K7, K9, K10, L0 and R1 (the radio
links, its size known); R2a to R2c gated; R3's PHY calibration and R4's scan
on the part; R5a and R5b linked. **Would not:** association, unless R5c's
board rounds land; BLE; both radios beside the box (K8 and the controller's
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
11. The radio's own `ets_delay_us`: it cannot reach the ROM's internal calls
    (§4.5 item 7).
12. A radio copy of `user.ld`: two scripts to keep in step, where a hook keeps
    one (§10.4).
13. lwIP or NimBLE as the plan (kept as fallbacks); the C6 first.

### 11.2 The owner's rulings

**Ruled on revision 3:**

- **The library release:** v5.4.1's libraries, glue and ROM scripts, pinned
  as one set.
- **The board:** the S3 moves to the lead's machine before R3's first board
  run.
- **The trap path:** worked on before R4 if L0's worst delivery at 240 MHz
  is over about 200 µs.

**Ruled on revision 5:**

- **A held section and other processes (§4.3.2):** fix 4, the radio's band
  map above every other process's levels, with fix 3's measurements; root's
  watchdog ties with the radio's `Normal` tasks. Fixes 1 (the radio alone on
  core 0) and 2 (a kernel ceiling) are not taken. R2c and R4 depend on K10.

### 11.3 What was checked, how

**Run, for revision 3:** the fetches; `libscan.py` over both library sets;
`mmio.py`; the plain ESP32 controller's ABI and returns; `llvm-nm` on the
ROM ELF; the S3 smoke's stack-peak cases; `sosimage build` of four images
and `sosimage slabs`; `llvm-readelf` and `llvm-nm` on the kernels and the
processes.

**Run, for revision 4** (`r4-evidence/`): `romkinds.py` (the default ROM
scripts, plain against `PROVIDE`, outside comments); the section names of
the seven archives; the ROM ELF's disassembly for `ets_delay_us`'s and
`ets_printf`'s callers and `s_ticks_per_us`; esp-clang objects built
windowed and call0 (no `.xtensa.info`); `ld.lld` probes of a second `.text`,
`INSERT AFTER`, an `INCLUDE` inside `.text`, and an undefined name in dead
code under `--gc-sections`; the `between` round on riscv32 and the S3
emulator from a scratch copy of main.

**Read:** the kernel's scheduler, interrupt and section code and spec §7,
§9 and §9a; root's watchdog start; the S3 HAL, its board files, linker
scripts and ABI.md; the plain ESP32's `clock.c`; the builder's board, image,
declaration, layout, plan and package code; Blade's native link inputs;
`drivers/netstack` and the drivers' declarations; IDF v5.4.1's `esp_rom`
CMake rules and ROM scripts, the three adapter headers and initializers,
Wi-Fi init, PHY init and the FreeRTOS port; the tracker's issues and the
scheduler design.

**Not checked:**

- deferred handlers against the libraries' deadlines, and whether any
  library times a hardware sequence inside a critical section: L0, B3, B4;
- `ld.lld` against GNU ld on the ROM scripts, and the sizes after
  `--gc-sections`: R1;
- whether v5.4.1's glue calls the library's digest checks: R2;
- the ROM's reserved RAM after direct boot: B3;
- the believed RAM rows, the box's controller's size, the MAC's DMA into
  PSRAM: rule 4.4, B4;
- the kernel stack's depth at `pll240`, and core 1's entry stack under load;
- windowed and FP cases on silicon: L0;
- the radio blocks' extents (WIFI_MAC, BLE_CORE, the 0x6004_2000 page): K5;
- the R8 part's flash size;
- `open_eth`'s interrupt source: A7a;
- the supplicant's size at v5.4.1: R5a;
- what the libraries do at run time: nothing of Espressif's was executed.
