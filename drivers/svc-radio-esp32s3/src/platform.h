// The adapter's access to the board and the kernel beyond its RTOS objects
// and memory: the Wi-Fi table's RAM store, the generator, the MAC address,
// the mask ROM's character output, and the regulatory configuration the
// libraries are given.

#ifndef RADIO_PLATFORM_H
#define RADIO_PLATFORM_H

#include <stddef.h>
#include <stdint.h>

// ---- NVS (nvs.c) ----------------------------------------------------------

// The `nvs_enable` the radio's initialization is to carry (design rule 2.3):
// the Wi-Fi library keeps its configuration out of NVS. The initialization's
// configuration struct is not laid out yet (it holds the supplicant's function
// table), so the field is set with R5a's, from this macro; today the zero in
// `entries.c`'s `wifi_config` is zero-fill, and the macro reaches only the
// line the first open prints. The `_nvs_*` entries serve a library that asks,
// from RAM, and say so in the log.
#define RADIO_NVS_ENABLE 0

// The RAM store's limits. A call past one answers the code the flash store
// gives for a full partition (`ESP_ERR_NVS_NOT_ENOUGH_SPACE`), or, for a blob
// past `RADIO_NVS_BLOB_MAX`, `ESP_ERR_NVS_VALUE_TOO_LONG`.
#define RADIO_NVS_NAMESPACES 4u
#define RADIO_NVS_HANDLES 8u
#define RADIO_NVS_ENTRIES 32u
#define RADIO_NVS_BLOB_MAX 2048u

// ---- The generator (random.c) ---------------------------------------------

// Fill `buf` with `len` bytes from the kernel's generator
// (`SystemOp.RandomFill` through `radio_system_random_u32`): 0, or the
// `SosStatus` tag the draw was refused with, with the bytes already drawn
// cleared. The first refusal is told to the log ring; every refusal is
// counted (`radio_random_failures`).
uintptr_t radio_random_fill(void *buf, size_t len);
uint32_t radio_random_failures(void);

// The word source `radio_random_fill` draws from, `radio_system_random_u32`
// until a test replaces it; NULL restores it.
void radio_random_set_source(uintptr_t (*source)(uint32_t *out));

// ---- The MAC address (mac.c) ----------------------------------------------

// The eFuse block's read registers `RD_MAC_SPI_SYS_0` and `_1` hold the base
// MAC. `radio_efuse_set_base` reads them through `base` (the block's mapping,
// or in a test a block of RAM) once, and keeps the six octets: a later read
// does not touch the mapping, which may be gone. NULL forgets them, and
// `radio_mac_base` then stops the radio.
#define RADIO_EFUSE_BASE 0x60007000u
void radio_efuse_set_base(const volatile uint32_t *base);

// The base MAC in the order the address is written (octet 0 first).
void radio_mac_base(uint8_t mac[6]);

// ---- The mask ROM's character output (rom.c) ------------------------------

typedef void (*radio_rom_putc_fn)(char);
typedef void (*radio_rom_install_fn)(radio_rom_putc_fn);

// What `ets_printf` calls for each character, once installed: the ROM's own
// text, line by line, into the log ring.
void radio_rom_putc(char c);

// Install `radio_rom_putc` through the ROM's `ets_install_putc1` and no
// output through `ets_install_putc2` (a NULL function), the two functions
// being the ROM's, passed by the caller. It is the radio's first act: until
// the words are set a ROM print reaches UART0.
void radio_rom_putc_install(radio_rom_install_fn install_putc1,
                            radio_rom_install_fn install_putc2);

// ---- The regulatory configuration (country.c) -----------------------------

// `wifi_country_t` as ESP-IDF v5.4.1 lays it out for the S3, which has no
// 5 GHz channel mask (components/esp_wifi/include/esp_wifi_types_generic.h:
// 61-73): the country code, the first channel and the channel count, the
// maximum transmit power (which `esp_wifi_set_country` ignores) and the policy.
struct radio_country {
    char cc[3];
    uint8_t schan;
    uint8_t nchan;
    int8_t max_tx_power;
    uint32_t policy;
};

_Static_assert(sizeof(struct radio_country) == 12,
               "wifi_country_t is 12 bytes on the S3");
_Static_assert(offsetof(struct radio_country, policy) == 8,
               "wifi_country_t's policy is at 8");

// `wifi_country_policy_t`: `WIFI_COUNTRY_POLICY_AUTO` and `_MANUAL`.
#define RADIO_COUNTRY_AUTO 0u
#define RADIO_COUNTRY_MANUAL 1u

// Record the build's `radioconfig`: the two letters of the country code, the
// first channel, the channel count and the policy. It is called once, from
// `main`, before anything of the radio starts.
void radio_country_set(uint32_t first, uint32_t second, uint32_t schan,
                       uint32_t nchan, uint32_t policy);

// What `esp_wifi_set_country` is given. A radio whose configuration was never
// recorded stops: nothing is left at a library default.
const struct radio_country *radio_country_get(void);

// ---- Entries (the tables' own signatures) ---------------------------------

int radio_wifi_nvs_open(const char *name, unsigned int mode,
                        uint32_t *out_handle);
void radio_wifi_nvs_close(uint32_t handle);
int radio_wifi_nvs_commit(uint32_t handle);
int radio_wifi_nvs_set_i8(uint32_t handle, const char *key, int8_t value);
int radio_wifi_nvs_get_i8(uint32_t handle, const char *key, int8_t *out);
int radio_wifi_nvs_set_u8(uint32_t handle, const char *key, uint8_t value);
int radio_wifi_nvs_get_u8(uint32_t handle, const char *key, uint8_t *out);
int radio_wifi_nvs_set_u16(uint32_t handle, const char *key, uint16_t value);
int radio_wifi_nvs_get_u16(uint32_t handle, const char *key, uint16_t *out);
int radio_wifi_nvs_set_blob(uint32_t handle, const char *key,
                            const void *value, size_t length);
int radio_wifi_nvs_get_blob(uint32_t handle, const char *key, void *out,
                            size_t *length);
int radio_wifi_nvs_erase_key(uint32_t handle, const char *key);

int radio_wifi_get_random(uint8_t *buf, size_t len);
unsigned long radio_wifi_random(void);
uint32_t radio_wifi_rand(void);
int radio_bt_rand(void);
void radio_bt_srand(unsigned int seed);

int radio_wifi_read_mac(uint8_t *mac, unsigned int type);
int radio_bt_read_efuse_mac(uint8_t *mac);

#endif
