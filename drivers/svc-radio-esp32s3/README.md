# svc-radio-esp32s3

The ESP32-S3's radio as far as a station's scan. Espressif's Wi-Fi, PHY,
coexistence and BLE archives, and ESP-IDF's WPA supplicant, are linked,
windowed, into one process behind adapter tables, against the mask ROM's
linker scripts. The tables' RTOS
objects, software timers, critical sections, memory, RAM store, random numbers,
MAC addresses, the ROM's character output, the PHY's enable, clock and
reset, and the interrupt entries are the adapter's own; every other member is
a stub. The process runs the
PHY's bring-up (`src/bringup.c`, below) and nothing else of the libraries; the
rest of them is held by the link and by the checks in `tools/radiolink.py`, and
the adapter's part is run by programs of its own (below).

## Where the libraries come from

Not from the tree. `espressif.pin`, at the tree's root, names each file by
repository, commit, path and SHA-256, and `tools/espressif.py` fetches it into
a cache (or reads a directory `SAWOS_ESPRESSIF_ROOT` names) and refuses a file
whose digest differs. The runner links `.espressif` at the tree's root when a
radio case runs, and this package reaches the archives and the ROM scripts
through it: `Saw.toml` names the archives, `radio.ld` the scripts. The link
names a second directory, made from the pinned one, that holds every pinned
file with the archives folded.

The archives are GCC-built, and the linker is `ld.lld`. A GCC-built
`R_XTENSA_32` relocation keeps its offset in the word it relocates and leaves
the RELA addend short of it. GNU ld's Xtensa backend adds the word
(`bfd/elf32-xtensa.c`: the howto is `partial_inplace` with a source mask of
0xffffffff, and `elf_xtensa_relocate_section` moves the word into the addend
and zeroes it before it relocates), and Espressif's `ld.lld` does not
(`lld/ELF/Arch/Xtensa.cpp` writes the symbol's address plus the addend and
reads nothing from the word). Linked as they are, each such word lands at
its section symbol's start: every pointer into a merged string section
named that section's first string, and a literal into code or data was short
by its offset. `espressif.fold_archive` makes GNU ld's first step once, ahead
of the link: it adds each `R_XTENSA_32` word to its addend and zeroes the
word, in place, so an archive keeps its length, its members' offsets and its
symbol table. `R_XTENSA_32` is the one relocation type of these archives whose
in-place word is data (the others are the instruction's own bytes, or an
alignment hint).

The pin also holds the supplicant: the units of ESP-IDF's
`components/wpa_supplicant` the radio and `tests/radio-supp` compile and every
ESP-IDF header they read (see "The supplicant", below). They are source, and the
link reads them through `.espressif` as it reads the archives.

The pin holds the seven archives a station and the BLE controller link
(`libcore`, `libnet80211`, `libpp`, `libphy`, `libcoexist`, `libbtbb`,
`libbtdm_app`), the six ROM scripts ESP-IDF links by default for the S3
(`esp32s3.rom.ld`, `.api.ld`, `.bt_funcs.ld`, `.libgcc.ld`, `.newlib.ld`,
`.version.ld`) and the three headers the adapter tables follow.

## What is in the package

- `Saw.toml`: windowed throughout (`target-features = "+windowed"`, which
  reaches the Saw module graph, the C units and the syscall stub alike), the
  archives, and the C units.
- `supplicant/`: what stands between ESP-IDF's supplicant and the radio
  ("The supplicant", below): `include/` (the `sdkconfig.h` and the headers of
  the system the supplicant is built against), `os_port.c` and
  `supp_stubs.c`.
- `radio.ld`: INCLUDEs the six ROM scripts, then the process script
  (`hal/xtensa-common/user/user.ld`). No `esp32s3.rom.ble_*.ld` is linked:
  those scripts are knock-outs, pointing a disabled feature's handlers at
  address 0x4000_0000.
- `process.toml`: the declaration: its band map and `bands-alone-above` (below,
  "The interrupt lines"), its four interrupt lines, its internal arena
  (`arena`), its frames heap (`[heap.frames]`), the build input `radioconfig`,
  and its
  `[fragments]`: the input-section
  patterns for what the process script's three rules do not name. The
  libraries put code in `.iram1` and the `.wifi*iram` families, strings in
  `.rodata_wlog_*` and data in `.dram1`; the radio runs all of it in place
  from flash, so each goes in the output section of its kind (`text`,
  `rodata`, `data`). The builder writes them where the script INCLUDEs them
  (`hal/xtensa-common/README.md`); without them the linker makes an output
  section of each name.
- `provide_overrides.txt`: the names a ROM script `PROVIDE`s that this process
  may define anyway. Empty: a `PROVIDE` gives way to any object's definition,
  so a definition of one would silently replace the ROM's function.
- `src/main.saw`: holds the build's `radioconfig` to what the libraries can be
  given (a `static_assert` for each key), records it with the adapter, and
  runs the bring-up (`radio_bringup`). It imports `radiothread`
  (`drivers/radiothread/`), which exports what the adapter's C takes from
  Saw's typed layer: starting a thread with the runtime's thread block, the
  frames heap, and a word from the kernel's generator.
- `config/canada.saw`: the Canadian `radioconfig`, and every key it has.
- `src/entries.c`: `radio_link_entries` installs the ROM's character output,
  then calls each entry point a station and the controller reach, with
  arguments nothing reads, and passes the adapter tables where ESP-IDF passes
  them (and the country `radioconfig` gave, to `esp_wifi_set_country`). The
  link keeps the libraries by what this calls, and `tools/radiolink.py` reads
  the names from it. Nothing calls it: `radio_link_keep`, which `main` calls,
  makes the call behind a word nothing sets, so the linker keeps the unit and
  the libraries it names.
- `src/tables.c`: the Wi-Fi, coexistence and BLE adapter tables, each laid out
  by its ESP-IDF struct for the S3 with its size asserted. A member is an
  entry of `adapter.c` or a stub (`RADIO_STUB`) that writes its name to the
  log ring and stops the process, and every entry is named for its member
  (`radio_wifi_semphr_take` for the Wi-Fi table's `_semphr_take`). The
  exceptions are the eight members ESP-IDF's initializers leave NULL: Wi-Fi's
  `_coex_condition_set`; the coexistence table's `_env_is_chip` and
  `_xtal_freq_get`; and the BLE table's `_interrupt_handler_set_rsv`,
  `_cause_sw_intr_to_core`, `_btdm_sleep_exit_phase1`,
  `_btdm_sleep_exit_phase2` and `_coex_core_ble_conn_dyn_prio_get`. A library
  may test a member for NULL, and a stub would make it present and fatal.
- `src/stubs.c`: a stub for every name the archives reference that no ROM
  script resolves and no unit of the adapter defines.
- `src/stop.c`: `radio_stop`, which every stub ends in: a line in the log
  ring, then an illegal instruction.
- The adapter, below: `adapter.c` and `adapter.h`, `rtos.c`, `timers.c`,
  `section.c`, `ring.c`, `memory.c`, `nvs.c`, `random.c`, `mac.c`, `rom.c` and
  `country.c`, with `rtos.h`, `memory.h`, `platform.h` and `sys.h`.
- The interrupt lines, below: `intr.c` and `intr.h`, with the interrupt
  threads in `drivers/radiothread`.
- The served radio, below: `serve.c` and `serve.h`, with the serving thread in
  `src/main.saw` over `drivers/wlanserve`.
- The frames, below: `net.c` and `net.h`, with the `netdevproto` serving in
  `src/main.saw` over `drivers/netdevserve`.
- The PHY's bring-up, below: `phy.c`, `clock.c`, `phy_init_data.c`,
  `phy_entries.c`, `format.c`, `bringup.c`, with `phy.h`, `format.h` and
  `bringup.h`. `phy_none.c` is the same entries as stubs, for the test programs
  that link the adapter without the PHY.

## The adapter

The adapter implements the tables' entries over the runtime's C seams
(`sys.h`): park and wake on the thread's wait word, `sos.Lock`, the section,
and the Monotonic clock. `rtos.h` is its interface, which `adapter.c` wraps as
the tables' entries and the tests call directly.

- **Waiting.** A semaphore, queue, event group or mutex that a thread must
  wait for takes it from its wait list in order of FreeRTOS priority and then
  of arrival, parks on its wait word (the deadline of its timeout, or none),
  and is woken by whoever changes the object. A wake is a hint: the woken
  thread tries again from the top, and before it gives up a wait that timed
  out tries once more, so a wake is never spent on a thread that then leaves.
  A wake made before the park is latched by the kernel, so none is lost
  between a waiter's check and its park. A timeout is a duration in
  nanoseconds; 0 polls and `RADIO_FOREVER` waits without end.
- **Ticks.** The libraries' tick counts are IDF's default 100 Hz
  (`RADIO_TICK_HZ`); `OSI_FUNCS_TIME_BLOCKING` (`0xffffffff`) is no timeout,
  in the ticks of the Wi-Fi and coexistence tables and the milliseconds of
  the BLE table.
- **Mutexes** are `sos.Lock`, so the holder runs at the level of the threads
  waiting for it, made recursive by an owner and a depth. An unlock by a thread
  that does not hold it fails.
- **Tasks** are threads of the process (`radiothread`): the stack comes from
  the internal arena, at least `RADIO_STACK_MIN` bytes whatever the library
  asks (the runtime's own thread start, measured, uses about 1900 bytes on
  riscv32 and 2000 on the windowed target, and a thread given less runs off its
  stack into another task's; the log says when a stack was raised), and the
  band from the owner and the FreeRTOS priority
  (`radio_band`): a Wi-Fi task at priority 19 or more runs at `High` and any
  other at `Normal`, the timer thread at `Rt0` and a BLE task at `Rt1`. Each
  creation logs the task's name, priority, stack, core and band, which is where
  the libraries' true asks are read. A task ends by returning or by
  `task_delete(NULL)`. `task_delete` of another task finishes inside the call
  as far as the adapter's objects go: the victim leaves the wait list it is on
  in the section, so what it waited on may be deleted at once. The kernel has
  no way to stop a thread that is running, so the victim itself exits at its
  next wait of the adapter's, giving back the mutexes it holds; a victim parked
  on a mutex exits once it has it. A task that fails to be made answers -1, as
  FreeRTOS does, and leaves the handle as it was. A record is zeroed as it is
  claimed, so nothing of the task that had it, nor a mark of its delete,
  reaches the next thread. The ended task's stack goes to a list and a later
  task takes it once the kernel says the thread is gone; a stack too small for
  the next task, whose thread is gone, goes back to the heap. A stack that
  finds the list full of running threads is leaked, and the ring says so. The
  adapter has 24 records, the main thread's and the timer thread's among them;
  a task past them is refused, and the log says `no record left`.
- **Software timers** are the libraries' `ETSTimer`s, kept by address
  (`timers.c`). One thread serves them: it runs the callback of the armed timer
  with the earliest deadline that has passed, outside the section, and parks
  on the earliest deadline otherwise. A caller that arms a timer for earlier
  than the thread is parked for wakes it. A timer keeps the function of its
  first `setfn` until `done`, and a NULL function is refused. A periodic
  timer's next deadline is its last plus its period, or a period from now if
  that has passed.
- **Critical sections** (`section.c`) are the thread's section: a thread inside
  it is not preempted for a sibling, and a sibling woken above it runs at the
  last leave. `_wifi_int_disable`, BLE's `_global_intr_disable` and the PHY's
  `phy_enter_critical` all enter it, and the adapter's own state is guarded by
  it. It excludes threads of other cores not at all, so it keeps the radio's
  threads apart only on one core, and the radio is granted core 0 alone: each
  thread checks its core when the adapter first sees it (`radio_core_check`)
  and stops the radio on any other. The two functions of the section and that
  check are the one place the radio's exclusion is decided. A thread that
  parks or exits inside a section ends the process, so nothing the adapter
  runs inside one waits.
  **Each outermost section's length is recorded**: the core's cycle count at
  the enter and at the leave (the Monotonic clock's nanoseconds on a target
  with no cycle count), and the longest kept per call site, in a table of 32.
  A call site is the address a section was entered from: the table entries that
  enter it for a library (`_wifi_int_disable`, BLE's `_global_intr_disable`,
  `phy_enter_critical`) pass their own return address, which is the library's
  call, with the window the Xtensa windowed ABI carries in its top two bits
  put back (`radio_section_key`); any other enter is recorded under its
  caller. A section inside another is part of it. The recorder is always on:
  an outermost enter reads the count once and its leave reads it again and
  updates one slot, a few instructions beside the two calls into the
  kernel's section, so no build input or key turns it off; a section that finds
  the table full is counted, and its length kept apart.
  `radio_section_report` logs the longest few, which the bring-up prints at its
  stage 7 with the arenas' marks; the address names a function in the radio's
  ELF (`llvm-addr2line -f -e svc-radio-esp32s3.elf ADDRESS`).
  **A section covers the adapter's state and no call into the kernel.** A
  section defers a sibling's preemption and nothing else: a trap, a wait or a
  console write made inside one is time every sibling above it waits through.
  The calls that do those (`sys.h`) are noted when made inside a section
  (`radio_section_traps`, with the last one's name), a wake asked for inside
  one runs after its last leave (`radio_section_wake`), and `radio_rtos` and
  `radio_phy` hold the count at 0 across every group. A section's length is
  wall time: it also holds whatever ran on the core in its place (the kernel's
  interrupt and tick work, another process's thread), which the adapter
  cannot see. So each section over a quarter of a millisecond is kept with
  its call site, the traps it made, the interrupt fires that came while it
  was open, its thread and the table entry it was in (`radio: long section:`
  lines after the longest sites, stage 10).
- **The log ring** (`ring.c`) holds the lines the radio prints: with a console
  driver in the image the kernel's debug print answers `Claimed`, so a line
  would reach nothing. An append is a whole line or nothing, makes no trap and
  never parks, so it is legal inside a section; a line that does not fit is
  dropped and counted, and the count goes in as a line of its own ahead of the
  next line that fits. `radio_log_drain` writes what is waiting to the
  runtime's console (the console driver's, when the image has one) and is for
  a thread that may park.
- **Memory** (`memory.c`, `memory.h`) is two arenas. The *internal* arena is
  the process's own heap, the runtime's arena in its region, which is
  DMA-capable; the declaration sizes it (`arena`, 80 KiB). The *frames* arena
  is the heap over the pool the declaration gives as `[heap.frames]` (slot 1,
  40 KiB, the design's IDF-minimum rank of frame buffers), which the image
  places in PSRAM with `heap-ram = { frames = "psram" }`. A heap over a pool
  grows in place, one `Memory` extended and one `Mapping` row grown whatever
  its size, so the frames heap costs the process one grant row, one `Memory`
  and four handles (the pool, the `Memory`, the `Mapping` and the `Process`
  sibling the runtime maps through) for its whole life: the declaration's
  `[quota]` holds `memories = 1` and `mappings = 1`, and a heap that wanted a
  second row would end `Spent` against them, which the memory test reads. The
  runtime's default heap is not declared, so the global allocator is the
  arena; the frames heap is a named one.
  Which entry takes which arena follows ESP-IDF v5.4.1: `malloc`, the
  `*_internal` family, the coexistence and BLE tables' allocations and the
  adapter's own objects are internal only (`esp_wifi/esp32s3/esp_adapter.c:
  412-426`, `esp_coex/esp32s3/esp_coex_adapter.c:46-56, :127-130`,
  `bt/controller/esp32c3/bt.c:705-712`); `_wifi_malloc`, `_wifi_realloc`,
  `_wifi_calloc`, `_wifi_zalloc` and the Wi-Fi table's `_queue_create` take
  the frames heap first and the arena when it refuses
  (`esp_adapter.c:71-110, :258-274`, where PSRAM is preferred under
  `CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP`); the queue `_wifi_create_queue`
  makes, and the BLE controller's, are internal (`esp_adapter.c:112-151`,
  `bt.c:637-649`). Every block has a 16-byte header below its payload that
  names its arena and its size, so `free` (the libraries' own, by C name too)
  needs no hint, a `realloc` knows what to copy and one arena's block never
  reaches the other: a block that is not the adapter's, or one freed twice,
  stops the radio with the cause in the ring. Payloads are 8-aligned, the
  heap's own granule (IDF's heaps promise 4); a 16 would make the heap split a
  gap off the front of about half the blocks. Each arena counts the bytes its
  heap spent on live blocks, read from the heap's own block header (so the
  radio's header, the heap's word and its rounding are in it, and the peak is
  what the arena really held), the most that has been, its live blocks, the
  allocations it refused (the frames heap's, when the arena then served) and the
  calls that answered NULL, and `radio_mem_report` prints them, with the frames
  heap's size and why it last refused to grow: the high-water marks that
  replace the design's believed figures, for the board stages to read. A
  failed allocation answers NULL as IDF's does, is counted, and is told to the
  ring the first time each arena fails. `_get_free_heap_size` answers the
  internal arena's size less its live bytes, an upper bound only by the heap's
  own front tables, which are not counted.
- **NVS** (`nvs.c`) is RAM: a store of 4 namespaces, 32 keys and blobs up to
  2 KiB, never flash, answering the codes ESP-IDF's NVS gives
  (`nvs_flash/src/nvs_api.cpp`, `nvs_handle_simple.cpp`, `nvs_page.cpp`;
  `nvs.h:29-56`; a read finds an item by key and type, so a key too long, an
  unstored empty key or a key stored as another type is `NOT_FOUND`), and the
  full store's for a limit of its own. The radio's initialization is to carry
  `nvs_enable = 0` (`RADIO_NVS_ENABLE`), which keeps the Wi-Fi configuration
  out of it; its configuration struct is not laid out yet (it holds the
  supplicant's function table, R5a's), so today `entries.c`'s `wifi_config`
  holds a zero by zero-fill and the macro reaches only a log line. A library
  that opens a namespace is served and told, the first open and the first write
  each printing a line.
- **Random** (`random.c`) is the kernel's generator, one word at a time
  (`SystemOp.RandomFill`, the `random` right, through
  `radio_system_random_u32`). ESP-IDF's `esp_random` cannot fail, the
  generator can. Every entry waits out an `Unseeded` generator a tick at a
  time (told once), so a number that was not random is never answered; a wait
  parks, so inside a critical section (the libraries may draw after
  `_wifi_int_disable`, `_global_intr_disable` or `phy_enter_critical`) the radio
  stops instead, with a line that names the unseeded draw. Any other refusal is
  `_get_random`'s -1, with what it had drawn cleared and the first told to the
  ring, and stops the radio for `_random`, `_rand` and the BLE controller's
  `_rand`, which cannot say so.
- **The MAC** (`mac.c`) is the eFuse block's `RD_MAC_SPI_SYS_0` and `_1`
  (`soc/esp32s3/register/soc/efuse_reg.h:675-691`, at 0x6000_7044 and
  0x6000_7048): octets 0 and 1 are bits 15:8 and 7:0 of the second word and
  octets 2 to 5 the first word's bytes from the top, the order IDF's
  `MAC_FACTORY` field reads them in (`efuse/esp32s3/esp_efuse_table.c:695-700`,
  `efuse/src/esp_efuse_utility.c:38-110`). The soft AP's address is the base
  plus 1 in the last octet, Bluetooth's plus 2 and Ethernet's plus 3, with no
  carry (`esp_hw_support/mac_addr.c:14-19, :363-407`, the S3's default of four
  universal addresses), and the base address and the base and factory types
  (5 and 6) answer the base itself; the other types are not supported. The
  declaration names the eFuse block as a window record (`esp32s3-efuse`, tag
  2) that the stock-root plan grants; `main` maps it and hands the mapping's
  base to the adapter (`radio_efuse_set_base`), which reads the six octets once
  while the mapping is held and keeps them: a later `_read_mac`, on any
  thread, answers from the copy, so the mapping is dropped when `run` ends and
  nothing points into it. The address is the
  same physical one on the Flat tier, which would allow a direct read, so the
  record is what the plan, the quota (`mappings`) and the board's row hold the
  radio to; `radio_efuse_window` holds the record, both boards' `EFUSE` rows,
  the address the adapter reads and the tag `main` takes to agree.
- **The ROM's prints** (`rom.c`). `ets_printf` writes through the ROM's
  `_putc1` word, whose default is UART0's FIFO, the console driver's device.
  Before its first library call (`radio_link_entries`' first act) the radio
  installs `radio_rom_putc` through `ets_install_putc1` and none through
  `ets_install_putc2`, so a ROM print lands in the log ring, a line at a time
  behind `rom: `, and never on UART0.
- **The country** (`country.c`, `config/canada.saw`): `radioconfig` holds the
  country code (`CA`), the first channel and channel count (1 and 11) and the
  policy (manual), which `main` records and `esp_wifi_set_country` is given as
  the `wifi_country_t` it expects, so nothing of the country is left at a
  library default. The declaration gives the input no default: an image that
  states none is refused by the builder, and a file that breaks one of
  `main.saw`'s checks, or lacks a key, fails the build naming it.
- **Credentials** (`config/stub.saw`): the build input `wificred` has the stub
  for its default (`CONFIGURED = false`, `ssid()` and `passphrase()` empty,
  the names `sosimage.envinput` writes), and
  `[build] env = { wificred = "wifi" }` lets an image say `env` to have the
  builder write it from `SAWOS_WIFI_SSID`
  and `SAWOS_WIFI_PASSPHRASE`. The radio's `main` says `radio: credentials
  configured` or `radio: credentials stub` first, never a value
  (`radiothread.say_credentials`), and reads the values nowhere else: the
  network the station joins is the manager's (`tests/wlan-manager` declares its
  own `wificred`), which sends it over `wlanproto`.
  `radio_cred_*` boot `tests/radio-cred`, which makes the same call, from a
  file and from the environment with made-up values; `radio_cred_env_build`
  and `radio_cred_stub_build` build the radio itself both ways and read what
  the build wrote for the values: only the input's own module (0600) may hold
  them, not the builder's lines, the compiler's cache, any other file or the
  linked ELF.
- **Stopping.** `radio_stop` writes its line to the ring and then ends the
  process; the serve path installs a hook (`radio_set_stop_hook`) that writes
  the ring to the console first, since the ring dies with the process.
- **What is not here.** The coexistence entries, the log
  entries (`_log_write` and the libraries' `coexist_printf`, `net80211_printf`
  and `pp_printf` hooks, which still stop the process), `_get_time` and
  `_slowclk_cal_get` are stubs.

The adapter is run by `tests/radio-rtos`, which includes `tables.c`, calls each
implemented RTOS entry through its table by the signature the libraries use, and
runs on riscv32 in the gate (`radio_rtos`) and windowed in the ESP32-S3 smoke
(`radio_rtos_windowed`); by `tests/radio-rtos-core`, a thread of the adapter on
core 1 (`radio_rtos_core`), which stops the radio; and by `tests/radio-memory`,
a child of the stock root with the radio's two arenas that drives the memory,
NVS, random, MAC, ROM putc and country entries the same way (`radio_memory` on
riscv32, `radio_memory_windowed` on the R8 with the pool in PSRAM) and, in the
`radio_memory_*` cases a scenario each, ends the radio on purpose: a free of a
pointer that is no block, a block freed twice, a reallocation of a pointer that
is no block, the country asked before it was set, a random number from a
generator that refuses. The ROM's character output is driven by a stand-in for
`ets_printf` that calls the installed `_putc1`. None reads the clock for more
than "at least this long".

## The interrupt lines

Four lines, of two devices, are the radio's: the Wi-Fi MAC's `mac` and `pwr`
(matrix sources 0 and 2) and the BT baseband's and the BLE controller's
(sources 5 and 8). The declaration names each as a `line` record by the board's
row and line name (`WIFI_MAC`'s `mac` and `pwr`, `BT_BB`, `BLE_CORE`), so the
stock root binds them and gives the radio the four Interrupts as boot records.

Two threads hold them (`IntrGroup` in `drivers/radiothread`): Wi-Fi's, at
`Rt2`, holds `mac` and `pwr` on a Waiter of its own, and BT's, at `Rt3`, the
other two on theirs. Each Waiter also holds an Event, which ends the thread and
tells it a held line has come on (a poke that cannot be made stops the radio);
the declaration's quota gives the radio the two Waiters and two Events. A
thread's stack is 4 KiB from the arena. A thread that ends with an error stops
the radio at once, naming its group. For each fire a thread reads the line's
`InterruptOp.Latency` record, claims the fire (`radio_intr_claim`), runs the
handler the libraries registered (`radio_intr_run`) and acks. The records
accumulate in the adapter, and board stage B3's eighth stage prints `radio:
interrupt lines bound: N` and a line for each, `radio: interrupt line NAME: N
fires, worst N ns`.

**What the libraries register** (ESP-IDF v5.4.1):

- Wi-Fi (`components/esp_wifi/esp32s3/esp_adapter.c`): `_set_intr(cpu, source,
  number, priority)` routes a source to a CPU interrupt number,
  `_set_isr(number, handler, arg)` is `xt_set_interrupt_handler`,
  `_ints_on(mask)` and `_ints_off(mask)` are `esp_cpu_intr_enable` and
  `_disable` on a mask of numbers, and `_is_from_isr` is `!xPortCanYield()`. A
  line's handler is the one registered under the number its source was routed
  to. A source with no line and a number past 31 are refused (a log line and
  `radio_intr_refused`).
- BLE (`components/bt/controller/esp32c3/bt.c`, whose table the S3 controller
  shares): `_interrupt_alloc(cpu, source, handler, arg, &handle)` is
  `esp_intr_alloc` with the flags the wrapper fixes (`LEVEL3`, `IRAM`, never
  `ESP_INTR_FLAG_INTRDISABLED`), so the interrupt is on once allocated, and the
  allocation tells the thread, which runs a fire it held. `_interrupt_free`
  disables the line before it forgets the handler (as `esp_intr_free` does), so
  a fire after a free is held, not a stop. An allocation with no handler or for
  a source that is not BLE's is refused.
- `_is_from_isr` (`esp_adapter.c:193-195`) and coexistence's `_is_in_isr`
  (`esp32s3/esp_coex_adapter.c:147-150`) are `!xPortCanYield()`: false in a
  handler and also inside a critical section of a task, which raises the
  interrupt level. Here both answer true on an interrupt thread and inside the
  radio's section (`radio_in_section`). BLE's `_is_in_isr` (`bt.c:700-702`) is
  `xPortInIsrContext()` and answers true on an interrupt thread alone.
- A handler and its argument are written, and read by the thread before it
  calls the handler, inside the radio's section, so a fire cannot run the new
  handler with the old argument.

**`_ints_off`.** A flag per line. A fire of a line that is off is claimed and
held: the thread detaches the Interrupt from its Waiter (a fired line is ready
until it is acked) and does not ack it, so the kernel keeps it masked, and goes
on serving its group's other line. `_ints_on` (and BLE's enable) clears the flag
and tells the thread, which runs the handler, acks and attaches the line again.
A line starts off: a Wi-Fi line is on once `_ints_on` names its number, a BLE
line once it is allocated, and a fire before is held, not a stop.

**What the libraries assume, and how each holds** (design §4.3):

- *A handler runs to completion before any task* (2). The interrupt threads
  are at levels 6 and 7, above every task (at most 5), and a thread is
  preempted only by a higher level, so no task runs in a handler, not even where
  the handler yields (a yield reaches no lower level).
- *BT's handlers preempt Wi-Fi's* (3). BT's thread is at level 7 and Wi-Fi's at
  6, so a BT fire that arrives in a Wi-Fi handler preempts it on the wake and
  returns first.
- *A task a handler wakes runs when the handler returns* (4). The woken task is
  below the handler's thread, so it runs once the thread has acked and parked.

**The bands.** The declaration's map and `bands-alone-above = 3` put the radio's
bands from `Normal` up above every other child of an image that runs it:

```
band     Background  Low  Normal  High  Rt0  Rt1  Rt2  Rt3
level         0       1     4       5    5    5    6    7
```

`Normal` carries the Wi-Fi tasks of FreeRTOS priority below 19 and `High` the
rest, `Rt0` the timer thread, `Rt1` the BLE tasks, `Rt2` and `Rt3` the interrupt
threads. `High`, `Rt0` and `Rt1` share level 5, so those three take turns and
are not ordered by FreeRTOS priority. Root is not a child and is exempt: its
watchdog runs at `Rt1`, level 5, and ties with them, which is accepted. The
builder refuses an image in which another process's map reaches above level 3
(`sosimage.plan.check_alone_above`), so a full-map neighbour is given a `bands`
in the image that stops there, as `tests/images/radio_band_clamped_s3.toml`
does; the refused image is `tests/images/refused/radio_band_alone_s3.toml`. A
client's `Normal` may not be above its server's, so the radio cannot be a client
of a console server at a lower level: the radio test image has no console
driver.

**Tests.** `tests/radio-rtos`'s `radio_rtos` case (and `radio_rtos_windowed` on
the S3) raises real lines from software and runs three rounds through the
adapter's tables: Wi-Fi's two lines, with `_ints_off` and `_ints_on`,
`_is_from_isr` in and out of a handler, a spinning BLE task that must not run
in a handler, and a BLE task a handler wakes; BT's handler inside Wi-Fi's; and
BLE's allocate, disable, enable and free, a fire after a free, and a fire held
across a free and a new allocation. The lines are UART0's transmit-empty
interrupt and the goldfish RTC's alarm on riscv32, and UART0's and timer group
1's on the S3. A level line still asserted when the interrupt controller's claim
is completed is pending again, so a handler can run a second time once its
device is quiet; the tests' handlers answer only a fire they were armed for.
The stops each have a case: `radio_intr_nohandler` (`tests/radio-intr-stop`), a
fire with no handler registered; `radio_intr_thread_fails`
(`tests/radio-intr-fail`), a thread whose Waiter is freed; and `radio_intr_core`
(`tests/radio-intr-core`), a thread on core 1. The radio's own band map is held
by `tools/sosimage/tests/radio_band_map.saw`, which reads this directory's
`process.toml`.

**Latency and the flash key.** An interrupt waits for the adapter's critical
section (`section.c`) when a thread holds it, and for the kernel's own path to
the interrupt thread. The radio runs in place from flash and its working set is
far larger than the instruction cache, so how the cache refills decides both.
At the flash key `rom` (hal/xtensa-esp32s3/ABI.md §18d) a 32-byte line is read
with `03h` on one line at 20 MHz: thousands of cycles for each miss. B4's
scan at that key had adapter sections of 190k to 530k cycles (0.8 to 2.2 ms at
240 MHz) with no kernel call and no radio interrupt fire inside them, code of a
few dozen instructions each, and the MAC line's worst delivery was 1.35 to 2.4
ms. At `qio80` (`EBh`, four lines, 80 MHz) the same image's longest sections
are about 27k cycles, none is over 60000, and the MAC line's worst delivery is
about 172 us, under the 200 us bar; the PHY's first enable also takes 46 ms
instead of 73 to 79. The tick and the sampler made no difference to the long
sections, and the long ones are not code of the adapter's own: a section that
holds only a kernel interrupt is still the longest at `qio80`, because the
kernel's interrupt path (`service_irq`, `deliver_line`, `on_external_irq`) is
not in a hot group and runs from flash, cold.

So the declaration allows only the 80 MHz flash keys and the 40 MHz ones
(`[build] keys`, which the builder holds an image to), and every radio test
image states `flash = "qio80"`. A flash key but `rom` needs a clock key on the
PLL, so the radio cannot run at the ROM's clock.

## The PHY's bring-up

`radio_bringup` (`bringup.c`) is what `main` runs: the radio test image of board
stage B3. Each step is a line before it, written to the console at once, so a
stop or a hang leaves the line of the step it was in:

1. the ROM's delay rate: the word the ROM's `ets_delay_us` reads
   (`s_ticks_per_us`, 0x3FCE_F758, which the S3's clock keys write) and
   `ets_get_cpu_frequency()`; either not `RADIO_ROM_TICKS_PER_US` (240, the
   image's `pll240`) stops the radio, since the ROM's delays time the PHY's
   calibration;
2. the base MAC, from the eFuse words (`mac.c`);
3. four words of the ROM's reserved RAM against the values the ROM's own image
   has (`bringup.c` says where each comes from: `esp32s3_rev0_rom.elf`, the
   symbols `coexist_rom_version`, `net80211_rom_version`, `pp_rom_version`
   and `rom_phyFuns`), each line saying `same` or `DIFFERS`;
4. the PHY enabled with a full calibration (`radio_wifi_phy_enable`, the Wi-Fi
   table's `_phy_enable`: `esp_phy_enable` and the receive on), with the
   ported code's own lines before the clock, before the calibration, before
   the call into the library's calibration and after it;
5. the PHY's version;
6. the same four words, after the PHY ran;
7. the arenas' high-water marks (`radio_mem_report`) and the longest sections;
8. the interrupt lines' latency records: how many lines the interrupt threads
   hold and, for each, its fires and worst delivery (the program that runs the
   bring-up without threads, `tests/radio-phy`, binds none);
9. the PHY disabled.

It answers 1 and `main` exits 1 when a ROM word differs. The kernel's own
report of the stack's peak, which the shipping kernel does not print, comes
from the harness kernel `tests/stack_peak.saw`, which the image's case and
`--emit-flash` build it with (`SOSIMAGE_KERNEL`, `sosimage.product`).

The ported code is ESP-IDF v5.4.1's, each file naming its source and each
piece its line, with the options an ESP32-S3 application has by default but
for the calibration's storage (`phy.c`'s header lists every one and what is not
ported):

- `phy.c`: `esp_phy_enable` and `esp_phy_disable` (components/esp_phy/src/
  phy_init.c:288-392), `esp_phy_load_cal_and_init` (:823-923: the version, the
  combo module, the compiled-in init data, USB's PLL workaround, one full
  `register_chipv7_phy`, the calibration data freed), and the modem flag and PLL
  tracking of phy_common.c (:50-137), the tracking's timer being the adapter's
  software timer.
- `phy_init_data.c`: the init data table (components/esp_phy/esp32s3/
  phy_init_data.c) at the default transmit power of 20 dBm.
- `clock.c`: the Wi-Fi and Bluetooth modem's clock bits, counted, and the Wi-Fi
  MAC's reset (components/esp_hw_support/periph_ctrl.c:84-145 over
  components/hal/esp32s3/include/hal/clk_gate_ll.h:267-299), against the
  SYSCON block's Wi-Fi clock and reset registers (0x6002_6014 and 0x6002_6018).
  The S3 has no independent modem clock, so `modem_clock.c` is not part of it.
- `phy_entries.c`: the Wi-Fi table's `_phy_enable`, `_phy_disable`,
  `_phy_update_country_info`, `_wifi_reset_mac`, `_wifi_clock_enable`,
  `_wifi_clock_disable` and the two isolation entries
  (components/esp_wifi/esp32s3/esp_adapter.c:378-405, :614-624), and the
  library's print hooks `phy_printf` and `rtc_printf` (components/esp_phy/src/
  lib_printf.c:23-62), which write behind `phy: ` and `rtc: ` to the ring.
- `format.c`: the `snprintf` the print hooks and the library's own `sprintf`
  (its version string, and the Wi-Fi library's NVS key names) need, since the
  ROM's C library has none. It has the conversions the libraries' formats and
  the bring-up's own use (`%d` `%u` `%x` `%X` `%s`, a width, the `0` flag and
  the `l` modifier) and no others: a format with another ends the output at
  that conversion, since the arguments after it can no longer be told apart.

Calibration data is not stored (rule 2.3): the data lives for the one
calibration and is freed, and nothing opens the RAM store for it. The ported
files keep ESP-IDF's Apache-2.0 header. They are source in the tree and not
pinned: `espressif.pin` pins what is Espressif's binary or a script.

`tests/radio-phy` runs the formatted output, the clock, the print hooks, the
bring-up and the ported enable and disable on the gate (`radio_phy`) and
windowed (`radio_phy_windowed`), with the PHY library and the ROM stood in for
by functions of the test that write down what they were asked; its scenarios
end the radio on a ROM delay rate that is not 240, in the ROM's word and
`ets_get_cpu_frequency` (`radio_phy_rate`), in the word alone
(`radio_phy_rate_word`) and in the frequency alone (`radio_phy_rate_freq`),
report a ROM word that is not the ROM's (`radio_phy_word`), and enable the PHY
with no memory for its lock or its calibration data (`radio_phy_nolock`,
`radio_phy_nocal`), and write into the memory the bring-up guards
(`radio_phy_guard`). The PLL tracking is held on a clock the test sets, the
critical sections' lengths by `tests/radio-rtos`'s section group.

The radio test images leave 4 KiB of unused memory just below the radio's
region, a pool nothing uses (`unused = true` in the image's `[[pool]]`, placed
before the processes), and the radio arms a guard over exactly that gap: a
block that changed (a `radio: GUARD:` line, with the stage it was seen before
and the block's first words) is a write into memory nothing is meant to write,
and the last guard line counts them. It sees no more than the gap: a write
that lands in root's, another process's or the kernel's memory is one it
cannot tell from theirs, and the allocator's range check and the fault report
name those. `radio_phy_gap` writes into the gap through the radio's own
arming. An image with no gap guards whatever lies below the radio's region.

## The radio test image

`tests/images/radio_bringup_s3.toml` is root and the radio on the R8 at
`pll240`, with the frames heap in the PSRAM. The console is the kernel's debug
print: the UART driver, built into the same image, ends with a fault on the R8
at its console claim, which no case of this tree runs. `radio_bringup` builds
it, boots it, and holds the console to the bring-up's lines up to the
calibration. The emulator has no radio: the
calibration reaches the ROM's `rom_pkdet_vol_start`, which polls the analog
I2C master's status (0x6000_E050, bits 26:24 to read 7), a register the
emulator does not model, and never returns, so the case `hangs`: it must end
at the emulator's timeout, with the transcript ending on the line the radio
prints just before it calls the library's calibration, and none of the lines of
a run that stopped or faulted (`expect_absent`). `--emit-flash radio_bringup
--out FILE` writes the board image.

`radio_bringup_rom` runs the same image at the ROM's clock, which the radio's
first stage refuses: the radio ends before it calibrates, so root's end path
runs, which the emulator never reaches in `radio_bringup`. Both cases hold
that no `radio: GUARD:` line is printed.

The eFuse words the case gives the emulator make the MAC `52:54:00:12:34:56`.

## The supplicant

ESP-IDF v5.4.1's `components/wpa_supplicant`, the station side, built as the
radio's own C: windowed, at the board's C flags, from the files `espressif.pin`
names (the sources and their headers, read through `.espressif`; none is in the
tree). `Saw.toml` lists the units under `c-sources`, and gives the compiler
the include directories and the macros ESP-IDF's build gives the component
(`components/wpa_supplicant/CMakeLists.txt`), less the ones for the features
that are off. `esp_supplicant_init` is ESP-IDF's own: it fills a `wpa_funcs`
table with the supplicant's members and registers it with the library
(`esp_wifi_register_wpa_cb_internal`), and `radio_wifi_up` calls it where
`esp_wifi_init` does; `radio_wifi_down` calls `esp_supplicant_deinit`. The
crypto table the library is given (`wpa_crypto_funcs`) is the supplicant's
(`g_wifi_default_wpa_crypto_funcs`).

**What is built.** A WPA2-PSK station, with the supplicant's own crypto
(`src/crypto`, ESP-IDF's `CONFIG_ESP_WIFI_MBEDTLS_CRYPTO` off) and no mbedTLS.
The Kconfig names, which `supplicant/include/sdkconfig.h` lists, are off:
`ESP_WIFI_MBEDTLS_CRYPTO`, `ESP_WIFI_ENABLE_WPA3_SAE`, `ESP_WIFI_ENABLE_SAE_PK`,
`ESP_WIFI_SOFTAP_SAE_SUPPORT`, `ESP_WIFI_ENABLE_WPA3_OWE_STA`,
`ESP_WIFI_ENTERPRISE_SUPPORT`, `ESP_WIFI_SOFTAP_SUPPORT`,
`ESP_WIFI_WPS_SOFTAP_REGISTRAR`, `ESP_WIFI_11KV_SUPPORT` (and with it RRM, WNM
and MBO), `ESP_WIFI_11R_SUPPORT`, `ESP_WIFI_ENABLE_ROAMING_APP`,
`ESP_WIFI_DPP_SUPPORT`, `ESP_WIFI_GCMP_SUPPORT`, `ESP_WIFI_GMAC_SUPPORT`,
`ESP_WIFI_SUITE_B_192`, `ESP_WIFI_WAPI_PSK`, `ESP_WIFI_TESTING_OPTIONS`,
`ESP_WIFI_DEBUG_PRINT` and `ESP_WIFI_SCAN_CACHE`. IDF's CMake builds the EAP,
WPS, SAE and soft-AP units whatever the options say, and the linker drops what
nothing reaches; here the units a station does not reach are not compiled. The
units are `Saw.toml`'s `c-sources` under `.espressif/`. A unit the link would
drop whole is left out too, as `esp_owe.c`, `esp_wpa3.c`, `aes-ctr.c`,
`crypto_internal.c`, `md5.c`, `md5-internal.c`, `aes-wrap.c`, `wpabuf.c` and
`ieee802_11_common.c` are (the tests compile the last five, for the HMAC-MD5,
key wrap and parse vectors, so the pin holds them); `wpa_debug.c` is compiled
though it keeps no code, because code the link drops (`pmksa_cache_list`)
names its `wpa_snprintf_hex` and the link without `--gc-sections` refuses an
undefined name. What the supplicant is built at is Blade's native level, `-O2`
for every package's C (no per-package setting). With
`ESP_WIFI_DEBUG_PRINT` off the supplicant's `wpa_printf` and hex dumps are
empty, so nothing of a passphrase, a key or a neighbour's frame can reach the
log from it.

The library's `feature_caps` is 0, as `WIFI_FEATURE_CAPS` is for these options
(`wifi.c`). The `wpa_funcs` members of the soft-AP, SAE, OWE and WPS are NULL
where ESP-IDF leaves them NULL with the options off.

**The system the supplicant is built against** is `supplicant/include/`: the
C library's declarations the units use (`string.h`, `stdlib.h`, `stdio.h`,
`time.h`, `assert.h`, `sys/types.h`, `machine/endian.h`; the definitions are the
mask ROM's through the scripts, or `os_port.c`'s), and the few headers of
FreeRTOS, the event loop, the network interface, logging and the ROM's
`ets_sys.h` that ESP-IDF's headers include for types the supplicant does not
use or only names. A header of ESP-IDF's that a quoted include reaches next to
the file that includes it is the pinned one.

**The OS port** (`supplicant/os_port.c`). ESP-IDF's `port/os_xtensa.c` and the C
library the supplicant calls, over the adapter:

| entry | is |
|---|---|
| `malloc`, `calloc`, `realloc` (`os_malloc`, `os_zalloc`, `os_realloc`) | the internal arena (`memory.h`); `free` is `adapter.c`'s |
| `os_get_time` | the monotonic clock `radio_now_us`, as seconds and microseconds |
| `os_random`, `os_get_random` | the kernel's generator (`platform.h`) |
| `os_sleep` | the calling thread parked, in whole ticks rounded up |
| `snprintf`, `vsnprintf` | `format.c`'s |
| `__assert_func` | `radio_stop` with the expression |

`os_mutex_*`, `os_semphr_*`, `os_queue_*`, `os_task_*` and the timer calls of
`os.h` go through `wifi_funcs`, which is the Wi-Fi adapter table (`tables.c`).

**The table's parse** (`supplicant/parse_guard.c`). The library calls the
supplicant's `wpa_parse_wpa_ie` for the element of each access point a scan
finds, which any station in range sends. ESP-IDF's wrapper and parse read
`wpa_ie[0]` at length 0, read `rsnxe_ie[2]` of an RSNXE shorter than three
bytes, and copy an uninitialized result for the WAPI element; the pinned files
cannot change, so `radio_supplicant_init` calls `esp_supplicant_init` and puts
`radio_wpa_parse_wpa_ie` in the registered table in place of the wrapper. It
clears the caller's data, refuses what the parse would read past, answers 0 for
the WAPI element, and otherwise does what the wrapper does, with the number of
PMKIDs written as well. The library does not name the parsers; the supplicant's
other calls of them (`wpa_common.c`, `rsn_supp/wpa.c`) are on the handshake's
and the association record's elements, not the table's. The `guard` group of
`radio_supp` holds each refusal, and its mutant, which runs ESP-IDF's parse
with no guard, fails four of them.

**What is a stub** (`supplicant/supp_stubs.c`): `gmtime`, `mktime` and
`wpa_receive` stop the radio with their names. `wps_get_wps_sm_cb` is not a
stop: ESP-IDF's answers the WPS callbacks while a WPS session runs and NULL
otherwise, the station's disconnect handler asks for them at every disconnect,
and WPS is not built, so it answers NULL.

**Tests.** `tests/radio-supp` (`radio_supp` on riscv32 in the gate,
`radio_supp_windowed` windowed in the ESP32-S3 smoke) runs the units against
known-answer vectors: PBKDF2-SHA1 from a passphrase and an SSID to the PMK
(IEEE 802.11 Annex J), the PRF-SHA1 test cases, the PTK `wpa_pmk_to_ptk`
derives over that PMK, AES key wrap and unwrap (RFC 3394 section 4, three key
sizes), HMAC-SHA-1 and HMAC-MD5 (RFC 2202), the EAPOL-Key MIC in both key
descriptor versions, the parse of a WPA2-PSK and a WPA element, and the OS
port's entries. `supp_test.c` says where each expected answer comes from. Each
`radio_supp_mutant_*` case builds the program with one byte of one group's
expected answer wrong and requires that group, and no other, to report failed.
The tests need the pinned files, so those cases link `.espressif` before they
build.

## What the link does to the libraries' addends

The archives are built by GCC, whose Xtensa objects keep the offset of a
reference to a section symbol in the relocated word and zero in the
relocation's addend. `ld.lld` ignores the word, so every such reference is to
the start of its section: each string of an object's `.rodata.str1.1`, each
local label of a function section (a switch's jump table), each constant of a
`.rodata`. The bring-up shows it: the PHY's version is a `sprintf` of four
strings, and the line it prints is the last of them alone, because all four
pointers, the format among them, are the first string of its section.
`tools/radiolink.py` does not check for it.

## The configuration

`radioconfig` is a build input that the declaration names and gives no default.
`radio_config_*` (S3 smoke) build the package with a file that breaks each check
in `src/main.saw`, one at a time, and require the build's refusal to say which
(`tests/radio-config/`); `radio_config_missing` builds an image that gives none
and requires the builder's refusal.

## The checks

`radio_link` (S3) and `radio_link_r8` (the R8 board, the region in its PSRAM)
build the package through the image builder at scratch addresses and run
`radiolink.check`, which prints a line for each:

1. Nothing undefined. The check links the objects Blade built again, with the
   same script, and requires the ELF to be Blade's byte for byte; it links
   them a third time without `--gc-sections`, which sees names only dead code
   references. The floor: the ELF must hold every function `entries.c` calls
   and seven library-internal ones (`radiolink.FLOOR`), at addresses in the
   image's code, so the check cannot pass with the libraries cut away.
2. The ROM scripts, by kind. The scripts linked are exactly the six pinned
   ones, and no symbol sits at 0x4000_0000. Each plain assignment outside a
   comment holds in the ELF wherever the ELF holds the name (the ROM's copy
   of a function the archives also define is the one that runs), and the two
   adapter-table words are at their ROM addresses. A `PROVIDE`d name the ELF
   holds has the script's value unless `provide_overrides.txt` lists it.
3. Windowed throughout. Each archive member reads `ABI=0` in `.xtensa.info`;
   Espressif's clang writes none, so every object LLVM built is held by its
   disassembly: each function begins with `entry`, and no `ret`, `ret.n`,
   `call0` or `callx0` occurs.
4. Sections. The ELF's allocated sections are exactly `.text`, `.rodata`,
   `.data` and `.bss`; from the link's map, every RAM-code input is in
   `.text`, every wlog string in `.rodata` and every `.dram1` in `.data`.
5. Sizes, printed: the image's, and the bytes of the supplicant's units the
   link kept, from the map.
6. The pin: every file matches `espressif.pin`; the directory the link reads
   holds each as `espressif.derive` makes it (the archives folded, every
   other file as it is); every archive and ROM script linked is a file of it.
7. The tables: the eight NULL members are NULL in the linked tables, every
   other function member holds the address of the entry its name gives
   (`radio_wifi_semphr_take`, say), and the report lists, per table, which
   entries are the adapter's and how many are stubs.
8. The in-place words. From the pinned archives, not the folded ones, and
   the link's map: for each member the link kept, each `R_XTENSA_32`
   relocation in an allocated section is held to the word GNU ld would put
   there (the symbol, plus the addend, plus the word the object kept in
   place), whatever the link was given. A symbol is its address in the ELF, a
   local one or a section's its section's address from the map, and a
   merged string or constant, which the linker places by content, is held by
   the bytes the word points at. The report counts the words held and the
   relocations in sections the link dropped.

Each refusal of the checks has a case that must be refused with that
refusal's own text (`radio_link_mutant_*` in the runner, over the fixtures in
`tests/radio-link/`); the name of each says its slip: a stub left out for a
name live code calls, or one only dead code names; entries that call nothing;
a floor name outside the code; a script dropped, edited or unreadable; a
symbol at 0x4000_0000; a table word moved; a call0 object, an archive member
without `ABI=0`, a function with no `entry`; an orphan section, fragments empty
or misplaced; an archive changed, copied from outside the directory the link
reads, or a pin unreadable; the archives not folded (check 6), and folded by a
fold that skips one archive, which check 6 holds the files to and check 8
refuses; a NULL table member that is not, or missing; a table member, an
entry's or a stub's, that holds another address.

## Wi-Fi as a station, the scan and the stall report

`radiostage` (a build input, `config/bringup.saw` by default) picks what
`main` runs: board stage B3 (`bringup.c`, the PHY's bring-up), B4 (below) or
the radio served to a manager (`config/served.saw`, "Served to a manager"
below). B4
(`scanrun.c`, which brings the PHY up the same way, then runs `wifi.c`: the
system's coexistence registration and ESP-IDF's `esp_wifi_init` steps as far as
a station's scan reaches, `esp_wifi_set_country`, `_set_mode`, `_start`, one
`esp_wifi_scan_start(NULL, 0)` and its results, then stop and deinit). Each
call is written to the console before it is made (`radio_calling`), and its
answer after. The Wi-Fi table's event post is a bounded queue (`events.c`) the
main thread drains, logging each event by name; a post to a full queue is lost,
counted and reported. `scan.c` prints the networks, escaping an SSID's bytes
outside printable ASCII as `\xNN`.

The adapter counts the kernel objects it makes (`radio_obj_*`) and prints them
at the stage that reports the arenas. The declaration's `[quota]` is provisional
and generous until the board's peaks trim it.

**The stall report** (`watchdog.c`). The log ring is written out by the main
thread, so a library call that never returns leaves what the other threads
logged unseen. A thread of the radio's own watches the stage and the call in
progress; when neither has moved for `RADIO_WATCHDOG_NS` it writes the ring out,
dumps every thread (name, band, what it is parked on, with that object's counts
and waiters), the interrupt lines, the event queue and the last
`RADIO_TRACE` calls of the adapter (`radio_trace`), and ends the process.
`tests/radio-phy/wifi_test.c` holds it with a start that blocks.

**Reading a fault.** The kernel prints `SOS: fault KIND cause=0x.. epc=0x..
tval=0x..`, and the sampler (`prof = "sampler"`) `pc=0x..` once a second. The
radio's ELF is the image build's `radio/svc-radio-esp32s3.elf`: `llvm-nm -n
ELF` gives the function at or below the pc (the offset after it is the pc less
its address), and `llvm-objdump -d --start-address=FUNCTION
--stop-address=PC+16 ELF` the instructions; a `tval` of a small number is a
null pointer and the offset into what it was meant to point at. Use the ELF of
the image that ran: another build's addresses differ.
The allocator stops with `radio: a block of N bytes at 0x.., returned to
ENTRY, is outside the internal arena`, and the guard's `GUARD` lines say which
guarded block each changed word points into.

## Served to a manager

With `radiostage` 5 (`config/served.saw`) the radio brings up the PHY and Wi-Fi
as B4 does (stages 1 to 7, `serve.c`, still under B4's name), and then serves
`wlanproto` on its `wlan` connection (`process.toml`, a `serve` record) until
every client is gone, and stops Wi-Fi as B4 does (stages 9 to 13). B4 itself,
which scans once and prints the networks with their names, is unchanged and is
`config/scan.saw`; the default stage is still B3. The served stages never print
a network's name or address: the radio's line is `radio: B4 scan done: N
networks`, a count.

Every decision is `drivers/wlanserve`'s `Core`, tested on the host:

- `Scan` is `Ok` when the library took the scan, `Busy` while one runs, when the
  library refused it, or when the queue has no room for a result and the
  scan's end;
- each network the scan found is a `ScanResult` event, then `ScanDone` carries
  how many there were;
- `WaitEvent` is answered from the queue, held when it is empty (one at a time,
  a second is `Busy`) and answered by the next event;
- `Connect` is `Unsupported` for an auth the station does not join, `Busy`
  while a scan runs or the station is joining or joined, with no room for the
  join's two events, or when the library refused the join, and otherwise `Ok`
  (the station is `Joining`); the library's word is a `Connected` event (the
  station is `Joined`) or a `Disconnected` one with a reason (it is idle);
- `Disconnect` is always `Ok`: a joining or joined station is told to leave, is
  idle at once and queues `Disconnected(Requested)`, and owes one report: the
  library's own `STA_DISCONNECTED` for that leave (reason `ASSOC_LEAVE`, 8) is
  the core's `departed`, which uses the debt up and queues nothing, even when
  the client's next `Connect` was answered before the drain brought it. Any
  other reason is `left` and is never taken for it. The library may not
  post a report for a leave made mid-join; that changes no outcome, since it
  posts its events in order from one task, so a report owed for a leave before
  a join comes before that join's `STA_CONNECTED`, and the core's `joined`
  clears any debt still owed. A join and a scan never overlap: `Scan`
  is `Busy` while joining or joined;
- `Status` is `Joining` or `Joined` while the station is, naming the SSID of
  the `Connect` and, once joined, the BSSID and channel of `Connected` and the
  RSSI the library reads at the request; otherwise `Scanning` while a scan runs
  and `Idle`, naming no network.

The queue is 48 events, which holds the 40 networks the radio lists
(`RADIO_SCAN_MAX`) and the end. A result is queued only while two places are
free, so the last is the `ScanDone`'s and a scan never loses its end; a result
past that is dropped and counted. `wlanproto` has no field for the loss:
`ScanDone` carries the number the library found, so a client that received
fewer `ScanResult`s than that number knows the rest were lost, between the
library and the radio's list (more than `RADIO_SCAN_MAX`) or in the queue.

The serving thread (`src/main.saw`) runs at `Normal`, with the main thread
parked in its join. Its Waiter has the connection's outlet, the held
`WaitEvent` (so a client that gives it up is seen) and an Event the scan's end
signals: the event queue's `WIFI_EVENT_SCAN_DONE`, `WIFI_EVENT_STA_CONNECTED`
and `WIFI_EVENT_STA_DISCONNECTED` posts call a hook
(`radio_event_set_notify`) on the posting thread, outside the queue's
section, which signals it. The thread then drains the queue
(`radio_serve_poll`); if a scan ended it reads the library's records
(`radio_serve_collect`, which lists at most `RADIO_SCAN_MAX`) and gives each to
the core, then the end; and each join outcome the drain kept
(`radio_serve_link_event`, a ring of eight) goes to the core as `joined` (the
BSSID and channel from `wifi_event_sta_connected_t`) or `left` (the reason code
of `wifi_event_sta_disconnected_t`, mapped to a `DisconnectReason` by
`wlanserve.reason_from_code`). An event posted to a full queue is lost, as in
B4, and a lost `SCAN_DONE` would leave a scan unfinished; nothing in a scan or
a join posts enough events to fill it.

**Joining** (`radio_wifi_connect`, `wifi.c`). `Connect` is
`esp_wifi_set_config(WIFI_IF_STA, ...)` and then `esp_wifi_connect`
(`esp_wifi_connect_internal`, as `esp_wifi_connect`, which the supplicant's
reconnect also names, already is). The station configuration is
`wifi_sta_config_t` as ESP-IDF v5.4.1 lays it out
(`components/esp_wifi/include/esp_wifi_types_generic.h:533-565`, held by static
asserts on its offsets): the SSID and the key as given (a 64-digit key is the
library's pre-shared form), the weakest authentication mode WPA2-PSK
(`threshold.authmode`, :357-362; `WIFI_AUTH_OPEN` for an `Open` join) and
Protected Management Frames advertised capable and not required (`pmf_cfg`,
:483-486), which are the values of ESP-IDF's station example
(`examples/wifi/getting_started/station`), and every other field zero: a fast
scan sorted by signal, no BSSID or channel pinned, no SAE. The library's NVS is
off (`nvs_enable` 0), so the configuration is not stored. The 4-way handshake
runs in the supplicant (`supplicant/`); a stub it reaches stops the radio by
its name. `esp_wifi_disconnect` (`wifi_init.c`) is `Disconnect`'s
`esp_wifi_disconnect_internal`, and the RSSI of `Status` is
`esp_wifi_sta_get_ap_info`.

**What reaches a log line.** The radio's own lines are `radio: wlan connect`,
`radio: wlan connected channel C`, `radio: wlan disconnected reason N` and the
library calls' names with their answers (`radio: wifi: esp_wifi_set_config ->
0`): never an SSID, a BSSID or a key. The event queue's line for the three
events that begin with the SSID (`STA_CONNECTED`, `STA_DISCONNECTED`,
`STA_AUTHMODE_CHANGE`) leaves their data out (`data=`). The key crosses the
connection once (`wlanproto`): the manager wipes the body it sent it in, the
radio's `radio_wifi_connect` wipes its configuration and the buffer the key
was copied to in `main.saw` (`radio_join`) as soon as the library has the
configuration, whatever the answer, and the supplicant's debug output is off
(`supplicant/`). The copies that remain are the ones the protocol's module
doc lists, among them the `Frame` and the `WlanRequest` the serving thread
decodes; the serving thread zeroes the `Frame` and the decoded request
(`Frame.wipe`, `wipe_request`) once a request is served. The Wi-Fi library's
own lines are another matter: a line whose format names a network or prints
an address is logged as its format and `(arguments withheld)`. The rule is
`src/logfilter.h`: the words `ssid` and `bssid` in any case, `connected with`,
and six hex conversions in a row (`%02x:%02x:%02x:%02x:%02x:%02x`, `MACSTR`'s
expansion, in any spelling of the separator up to four characters). The link
check (`tools/radiolink.py`, check 9) compiles that header for the host and
runs every format the pinned archives hold that prints an address through it,
so the rule it holds them to is the code the radio runs, and an archive that
adds one the rule misses fails the gate. The library may name a network in a
line that matches none of these, so a capture of a join is read before it is
shared.

The stall report watches the bring-up and Wi-Fi's start and stop, and is stopped
while the radio serves: a radio that waits for a manager is not stalled. A scan
the library never finishes leaves the manager's `WaitEvent` held.

`tests/wlan-manager` is a client that scans and prints counts (`wlan: scan
done: N networks`, `wlan: channel C: M`) and then joins the network its build
input `wificred` names, if the build had one: `Connect`, a `WaitEvent` for
`Connected` or `Disconnected`, `wlan: connected, channel C, rssi R` (the
channel and RSSI of `Status`), `Disconnect` and a `WaitEvent` for
`Disconnected(Requested)`. With the stub it says `wlan: no credentials, scan
only`. It never prints a name, an address or the key, and waits on the radio's
events alone. The manager declares `wificred`
(`tests/wlan-manager/process.toml`, `env = { wificred = "wifi" }`); the radio
declares it too, since its first line (`radio: credentials stub` or
`configured`) reads whether the build had one, and an image gives the radio's
the stub. `tests/images/radio_wlan_s3.toml` is the image: the radio first, the
manager clamped below the radio's bands, as the declaration requires. Root
starts the manager only once the radio lets it run, and ending the manager ends
the machine. The case `radio_wlan` runs it under the emulator, which has no
radio, to the PHY's calibration, as `radio_scan` does; it holds that the radio
took its connection. The serving is held by `tests/radio-phy`'s `wifi serve`
group (the C half over stand-ins for the libraries) and `drivers/wlanserve`'s
tests. `--emit-flash radio_wlan --out FILE` writes the board image.
`tests/images/radio_wlan_join_s3.toml` is the same image with the manager's
`wificred` set to `env`, so a build whose environment holds `SAWOS_WIFI_SSID`
and `SAWOS_WIFI_PASSPHRASE` has the manager join that network, and the case
`radio_wlan_join` (which builds it with neither, as the gate does) holds that it
links and runs as far as `radio_wlan` does. `tests/radio-phy`'s `wifi serve`
group holds the join's C half: the configuration the library is given, the key
wiped, the events and their lines, and the library lines that are withheld.

## Frames for a network stack

The served radio is also a network driver. Its `netdev` connection
(`process.toml`, tag 8) is `netdevproto`: a stack (`svc-net`) attaches, the
radio cuts it a ring, and the station's frames cross in the ring's slots by
copy. The image binds the stack's client to it (`clients = { netdev =
"radio.netdev" }`); an image that binds none leaves the connection to end at the
start, which the serving thread sees and goes on without. Every decision is
`drivers/netdevserve`'s `Core`, tested on the host over a fake ring: which
request gets which status (`netdevproto`'s own order), the one held `WaitEvent`,
the events (the link, frames received, slots sent) and a reply that did not
land, the counts, and what is copied into a slot and out of one. The process is
the rest: the connection, the ring's memory, and the two places the Wi-Fi
library is reached.

**The ring.** `Attach` takes a share of the heap `ring` (`[heap.ring]`, slot 2,
the pool the image places with `heap-ram = { ring = ... }`), maps it, lays it
out (`Endpoint.server_laid_out`) and sends the client a sibling of its `Memory`
that carries `Map`, `MapWrite` and `Transfer` and nothing else. A pool that
cannot give the share, a row or a handle the quota has no room for is the status
`NoMemory`, and the client may ask again. The ring is not pinned, as
`svc-openeth`'s is: nothing addresses it but the processor, since the library
copies a frame in each direction and the radio copies it in and out of the ring.

**Receive.** The radio registers `radio_net_rx_cb` as the station's receive
callback (`esp_wifi_internal_reg_rxcb(WIFI_IF_STA, cb)`, ESP-IDF v5.4.1
`components/esp_wifi/include/esp_private/wifi.h:235`, the type `wifi_rxcb_t` at
:221: `esp_err_t (*)(void *buffer, uint16_t len, void *eb)`). The library calls
it on its own thread for each frame, and the callback copies the first `len`
bytes of `buffer` into the next free `ToClient` slot (`Core.receive`, through
the Saw export `radio_net_rx`), frees the library's buffer with
`esp_wifi_internal_free_rx_buffer(eb)` (:118, "free the rx buffer which allocated
by wifi driver") whatever became of the frame, and returns `ESP_OK`. A frame
that finds the link down, no client, no free slot, or a length that is no Ethernet
frame of the MTU (14 to 1514 bytes) is dropped and counted in `rx_dropped`; the
buffer is freed all the same.

The copy is under the radio's section and the callback makes no call into the
kernel, since it runs where one is not allowed: the library may hold a critical
section of its own across it, and a call into the kernel is time every thread the
section holds back waits through. The doorbell to the serving thread, which is
one, is asked for after the callback is done (`radio_section_defer`, which makes
the call at once outside a section and after the last leave inside one, once
for any number of frames), and signals an event of the serving thread's Waiter
(`radio_net_signal`). The serving thread then answers the stack's held
`WaitEvent`: `RxReady` names the slots.

**Transmit.** The serving thread takes each frame the stack published out of the
`ToServer` slot into a buffer of its own, in the section (`Core.take_tx`: the ring
is the stack's and may change at any moment, so what the library reads is a
copy), releases the slot, and hands the copy to the library outside the section:
`esp_wifi_internal_tx(WIFI_IF_STA, buffer, len)` (`wifi.h:142`, whose comment says
it "makes a copy of the input buffer and then forwards the buffer copy to WiFi
driver", so the buffer is the radio's again as it returns). A refusal is the
library's code, counted in `tx_errors` and told once in the log ring, never a
frame. A frame of a length that is no Ethernet frame of the MTU, or one sent
with the link down, is dropped, counted in `tx_errors` and its slot released;
the stack is told which slots are free (`TxDone`).

**The link** is the station's: up when the library reports `STA_CONNECTED` and down
on `STA_DISCONNECTED` (the same link events the manager's `Connected` and
`Disconnected` come from), told to the stack as `LinkUp` and `LinkDown`. The first
`WaitEvent` of a stack that attaches answers the link as it is, so a stack that
attached before the join waits on `LinkDown`, and the event that brings it up is
the manager's join, not a time. A stack that waits for its first `LinkUp` starts
its interface then, and DHCP runs over the radio.

**The ring's end.** The stack's end gone, or a ring value of its that fails a
check (`pktring`'s: an index past its count, out of order, a length past the
slot), ends the connection: the core lets the ring go under the section before
it is unmapped, the server end leaves the Waiter so every claim answers
`PeerClosed`, and the radio goes on serving `wlanproto`. A ring fault is counted
once, in `ring_faults`.

**The lines.** `radio: net: rx=N rx_dropped=N tx=N tx_errors=N ring_faults=N
abandoned=N refused=N` at the end of the serving, when a stack attached, and
`radio: net: client gone` or `radio: net: connection ended: a ring value failed a
check` when it ends. The radio prints no frame's bytes or addresses, and the
manager and the stack's application print what they say below.

`tests/images/radio_net_s3.toml` is the image: the served radio with a manager
that joins and stays joined (its build input `wlanstay`, `config/stay.saw`,
which waits on the radio's events until the machine ends and joins again if the
station is lost, never on a timer), `svc-net` over the `netdev` connection (DHCP
by default, once the radio reports the link), and the application `web_head` of
`tests/sock-client`, which prints `net: up, address A, gateway G, dns D` (the
interface's lease: a private network's addresses), `net: resolved example.com:
A`, `net: connected to port 80`, sends `HEAD / HTTP/1.0` and prints `net: http:
` and the first line of the reply, closes, and ends, which ends the machine.
Every process but the radio is clamped to level 3 or below, as the declaration
requires. The case `radio_net` builds it, with no credentials as the gate does,
and runs it under the emulator, which has no radio, to the PHY's calibration as
`radio_wlan` does, holding that the radio took both connections; the rest is the
board's. `--emit-flash radio_net --out FILE`, with `SAWOS_WIFI_SSID` and
`SAWOS_WIFI_PASSPHRASE` set, writes the board image.

The frames are held by `drivers/netdevserve`'s tests (the requests and their
statuses, the events, the frames in each direction and every way one is dropped,
the ring faults, the client's end), by `tests/radio-phy`'s `wifi net` group (the C
half over stand-ins for the libraries: the callback's buffer freed once, the
doorbell outside every section, the transmit call's interface and length, the
refusals) and by `tests/radio-rtos`'s section checks of `radio_section_defer`.

**The stack's DNS server.** `svc-net`'s default is DHCP's address and DHCP's DNS
server, which `radio_net` uses. Its `netconfig` may also be `Setup.DhcpDns`:
the address from DHCP, and the DNS server the setup names whatever the lease
says (`netserve.Setup`), for a network whose own resolver cannot be used.
`net_svc_dns_pinned` holds it on the gate: the peer's lease names 10.0.2.3 and
the stack and the application say 10.0.2.2, and `netserve`'s hosted test holds
that the setup names its server before any lease. `svc-net` tells what it read of each DNS answer (`SOS svcnet: dns: N
bytes, flags F, rcode R, questions .., answers .., authority .., additional ..`
and what the parser made of it): a header's numbers, no name and no address,
so they stay in every build. The application resolves `one.one.one.one`, not
`example.com`: some resolvers answer the names RFC 2606 reserves for
documentation as nonexistent. Its probe (a query for that name put to 1.1.1.1
directly) and its fallback run only when the
stack's own resolve fails, and say so.

**Board stage B6** (R8 board, `radio_net`, `pll240`, `qio80`; the network's
name and addresses are not recorded): the station joined and stayed joined
(`wlan: connected`, `wlan: staying joined`), the stack took a lease and its
DNS server over the radio by DHCP (`net: up, address ..., gateway ..., dns ...`,
private addresses), a TCP connection to a public web server's port 80 was made
and `HEAD /` was answered with a status line; the radio's counts at the end of
the connection were `rx=10 rx_dropped=0 tx=12 tx_errors=0 ring_faults=0`
(a fetch from 1.1.1.1 gave `HTTP/1.1 301 Moved Permanently` with `rx=9 tx=11`).
The first rounds' `example.com` failed because the network's resolver answers
that name `rcode 3` (it treats the reserved documentation names as
nonexistent) while answering the same query to 1.1.1.1 with two records; the
application's name is `one.one.one.one` since.
