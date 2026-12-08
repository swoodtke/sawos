# svc-radio-esp32s3

The ESP32-S3's radio as far as its link and its RTOS. Espressif's Wi-Fi, PHY,
coexistence and BLE archives are linked, windowed, into one process behind
adapter tables, against the mask ROM's linker scripts. The tables' RTOS
objects, software timers and critical sections are the adapter's own; every
other member is a stub. Nothing runs the libraries; what the package settles
is that the link holds, and what the checks in `tools/radiolink.py` hold it
to, and the adapter's part is run by programs of its own (below).

## Where the libraries come from

Not from the tree. `espressif.pin`, at the tree's root, names each file by
repository, commit, path and SHA-256, and `tools/espressif.py` fetches it into
a cache (or reads a directory `SAWOS_ESPRESSIF_ROOT` names) and refuses a file
whose digest differs. The runner links `.espressif` at the tree's root to that
directory when a radio case runs, and this package reaches the archives and
the ROM scripts through it: `Saw.toml` names the archives, `radio.ld` the
scripts.

The pin holds the seven archives a station and the BLE controller link
(`libcore`, `libnet80211`, `libpp`, `libphy`, `libcoexist`, `libbtbb`,
`libbtdm_app`), the six ROM scripts ESP-IDF links by default for the S3
(`esp32s3.rom.ld`, `.api.ld`, `.bt_funcs.ld`, `.libgcc.ld`, `.newlib.ld`,
`.version.ld`) and the three headers the adapter tables follow.

## What is in the package

- `Saw.toml`: windowed throughout (`target-features = "+windowed"`, which
  reaches the Saw module graph, the C units and the syscall stub alike), the
  archives, and the C units.
- `radio.ld`: INCLUDEs the six ROM scripts, then the process script
  (`hal/xtensa-common/user/user.ld`). No `esp32s3.rom.ble_*.ld` is linked:
  those scripts are knock-outs, pointing a disabled feature's handlers at
  address 0x4000_0000.
- `process.toml`: the declaration, and its `[fragments]`: the input-section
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
- `src/main.saw`: calls `radio_link_entries` once, and imports `radiothread`
  (`drivers/radiothread/`), which exports the one call the adapter's C makes
  of Saw: starting a thread with the runtime's thread block.
- `src/entries.c`: `radio_link_entries` calls each entry point a station and
  the controller reach, with arguments nothing reads, and passes the adapter
  tables where ESP-IDF passes them. The link keeps the libraries by what this
  calls, and `tools/radiolink.py` reads the names from it.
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
  `section.c`, `ring.c`, with `rtos.h` and `sys.h`.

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
  the runtime's arena, and the band from the owner and the FreeRTOS priority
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
- **The log ring** (`ring.c`) holds the lines the radio prints: with a console
  driver in the image the kernel's debug print answers `Claimed`, so a line
  would reach nothing. An append is a whole line or nothing, makes no trap and
  never parks, so it is legal inside a section; a line that does not fit is
  dropped and counted, and the count goes in as a line of its own ahead of the
  next line that fits. `radio_log_drain` writes what is waiting to the
  runtime's console (the console driver's, when the image has one) and is for
  a thread that may park.
- **What is not here.** Memory, NVS, random, the MAC and the ROM's putc are
  stubs, and so are the interrupt entries and the PHY, clock and coexistence
  entries. Allocation goes through the runtime's arena (`radio_alloc`).

The adapter is run by `tests/radio-rtos`, which includes `tables.c`, calls each
implemented entry through its table by the signature the libraries use, and
runs on riscv32 in the gate (`radio_rtos`) and windowed in the ESP32-S3 smoke
(`radio_rtos_windowed`); and by `tests/radio-rtos-core`, a thread of the
adapter on core 1 (`radio_rtos_core`), which stops the radio. Neither reads the
clock for more than "at least this long".

## Built without `-Oz`

The runner builds every other package with `-Oz` on the end of `SAWC`. This
package's Saw is built without it: Blade checks each `[native.<triple>]`
table by running `sawc tools --target`, which that `-Oz` makes fail. Its C
units are compiled by Blade at `-O2` either way.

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
5. Sizes, printed.
6. The pin: every file matches `espressif.pin`, and every archive and ROM
   script linked is one of them.
7. The tables: the eight NULL members are NULL in the linked tables, every
   other function member holds the address of the entry its name gives
   (`radio_wifi_semphr_take`, say), and the report lists, per table, which
   entries are the adapter's and how many are stubs.

Each refusal of the checks has a case that must be refused with that
refusal's own text (`radio_link_mutant_*` in the runner, over the fixtures in
`tests/radio-link/`); the name of each says its slip: a stub left out for a
name live code calls, or one only dead code names; entries that call nothing;
a floor name outside the code; a script dropped, edited or unreadable; a
symbol at 0x4000_0000; a table word moved; a call0 object, an archive member
without `ABI=0`, a function with no `entry`; an orphan section, fragments empty
or misplaced; an archive changed, copied from outside the pinned directory, or
a pin unreadable; a NULL table member that is not, or missing; a table member,
an entry's or a stub's, that holds another address.
