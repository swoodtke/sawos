/* The radio's linker script: the mask ROM's six default scripts and the
 * process script every Xtensa process is linked through.
 *
 * The ROM scripts assign the ROM's functions and the words of RAM it keeps,
 * the names the libraries call by. Each is INCLUDEd from the package's
 * directory, through the tree's `.espressif` link. A plain assignment takes
 * the symbol over any object's, so the ROM's copy of a function the archives
 * also define is the one that runs; a `PROVIDE` gives way to an object's
 * definition. `ets_delay_us` is the one name the archives leave undefined
 * that a `PROVIDE` resolves. No `esp32s3.rom.ble_*.ld` is linked: those
 * scripts point features the build turns off at address 0x4000_0000.
 * `tools/radiolink.py` holds the link to that.
 *
 * The process's own script, `user.ld`, follows. Its fragments
 * (`process.toml`'s `[fragments]`) bring the libraries' RAM-code, wlog strings
 * and `.dram1` data into its three output sections.
 */
INCLUDE "../../.espressif/esp-idf/components/esp_rom/esp32s3/ld/esp32s3.rom.ld"
INCLUDE "../../.espressif/esp-idf/components/esp_rom/esp32s3/ld/esp32s3.rom.api.ld"
INCLUDE "../../.espressif/esp-idf/components/esp_rom/esp32s3/ld/esp32s3.rom.bt_funcs.ld"
INCLUDE "../../.espressif/esp-idf/components/esp_rom/esp32s3/ld/esp32s3.rom.libgcc.ld"
INCLUDE "../../.espressif/esp-idf/components/esp_rom/esp32s3/ld/esp32s3.rom.newlib.ld"
INCLUDE "../../.espressif/esp-idf/components/esp_rom/esp32s3/ld/esp32s3.rom.version.ld"
INCLUDE "../../hal/xtensa-common/user/user.ld"
