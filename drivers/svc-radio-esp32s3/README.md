# svc-radio-esp32s3

The ESP32-S3's radio as far as its link. Espressif's Wi-Fi, PHY, coexistence
and BLE archives are linked, windowed, into one process behind adapter tables
whose every member is a stub, against the mask ROM's linker scripts. Nothing
runs it; what the package settles is that the link holds, and what the checks
in `tools/radiolink.py` hold it to.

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
  archives, and the three C units.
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
- `src/main.saw`: calls `radio_link_entries` once.
- `src/entries.c`: `radio_link_entries` calls each entry point a station and
  the controller reach, with arguments nothing reads, and passes the adapter
  tables where ESP-IDF passes them. The link keeps the libraries by what this
  calls, and `tools/radiolink.py` reads the names from it.
- `src/tables.c`: the Wi-Fi, coexistence and BLE adapter tables, each laid out
  by its ESP-IDF struct for the S3 with its size asserted. Every function
  member is a stub but the eight ESP-IDF's initializers leave NULL: Wi-Fi's
  `_coex_condition_set`; the coexistence table's `_env_is_chip` and
  `_xtal_freq_get`; and the BLE table's `_interrupt_handler_set_rsv`,
  `_cause_sw_intr_to_core`, `_btdm_sleep_exit_phase1`,
  `_btdm_sleep_exit_phase2` and `_coex_core_ble_conn_dyn_prio_get`. A library
  may test a member for NULL, and a stub would make it present and fatal.
- `src/stubs.c`: a stub for every name the archives reference that no ROM
  script resolves, and the log ring they write. Each writes its name to the
  ring and stops the process with an illegal instruction.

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
7. The tables: the eight NULL members are NULL in the linked tables.

Each refusal of the checks has a case that must be refused with that
refusal's own text (`radio_link_mutant_*` in the runner, over the fixtures in
`tests/radio-link/`); the name of each says its slip: a stub left out for a
name live code calls, or one only dead code names; entries that call nothing;
a floor name outside the code; a script dropped, edited or unreadable; a
symbol at 0x4000_0000; a table word moved; a call0 object, an archive member
without `ABI=0`, a function with no `entry`; an orphan section, fragments empty
or misplaced; an archive changed, copied from outside the pinned directory, or
a pin unreadable; a NULL table member that is not, or missing.
