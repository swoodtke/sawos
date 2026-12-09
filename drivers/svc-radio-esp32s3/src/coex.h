// The coexistence functions the Wi-Fi table's `_coex_*` members call, and the
// seam they call the coexistence library (`libcoexist`) through.
//
// ESP-IDF v5.4.1's wrappers (components/esp_wifi/esp32s3/esp_adapter.c:
// 413-540) forward each member to the library's function of the same name when
// `CONFIG_SW_COEXIST_ENABLE` is set, and answer a constant when it is not. The
// radio links the Bluetooth controller beside Wi-Fi, so the software
// coexistence is on, and its power management (`CONFIG_ESP_COEX_POWER_
// MANAGEMENT`) is off, which makes the flexible period a constant of the
// wrapper's own.
//
// The library's functions are not named here: `radio_coex_install` is given
// them by the unit that links the library (`wifi.c`), so the units the tests
// link carry no library. With none installed every member answers what
// ESP-IDF's does when coexistence is off.

#ifndef RADIO_COEX_H
#define RADIO_COEX_H

#include <stdint.h>

struct radio_coex_lib {
    int (*init)(void);
    void (*deinit)(void);
    int (*enable)(void);
    void (*disable)(void);
    uint32_t (*status_get)(uint8_t bitmap);
    int (*wifi_request)(uint32_t event, uint32_t latency, uint32_t duration);
    int (*wifi_release)(uint32_t event);
    int (*wifi_channel_set)(uint8_t primary, uint8_t secondary);
    int (*event_duration_get)(uint32_t event, uint32_t *duration);
    int (*pti_get)(uint32_t event, uint8_t *pti);
    void (*schm_status_bit_clear)(uint32_t type, uint32_t status);
    void (*schm_status_bit_set)(uint32_t type, uint32_t status);
    int (*schm_interval_set)(uint32_t interval);
    uint32_t (*schm_interval_get)(void);
    uint8_t (*schm_curr_period_get)(void);
    void *(*schm_curr_phase_get)(void);
    int (*register_start_cb)(int (*callback)(void));
    int (*schm_process_restart)(void);
    int (*schm_register_cb)(int type, int (*callback)(int));
};

// `COEX_STATUS_GET_WIFI_BITMAP` (esp_coexist_internal.h:37): the bitmap the
// status member asks the library for.
#define RADIO_COEX_STATUS_WIFI 1u

// Install the library's functions (NULL: none, as at the start).
void radio_coex_install(const struct radio_coex_lib *lib);

int radio_wifi_coex_init(void);
void radio_wifi_coex_deinit(void);
int radio_wifi_coex_enable(void);
void radio_wifi_coex_disable(void);
uint32_t radio_wifi_coex_status_get(void);
int radio_wifi_coex_wifi_request(uint32_t event, uint32_t latency,
                                 uint32_t duration);
int radio_wifi_coex_wifi_release(uint32_t event);
int radio_wifi_coex_wifi_channel_set(uint8_t primary, uint8_t secondary);
int radio_wifi_coex_event_duration_get(uint32_t event, uint32_t *duration);
int radio_wifi_coex_pti_get(uint32_t event, uint8_t *pti);
void radio_wifi_coex_schm_status_bit_clear(uint32_t type, uint32_t status);
void radio_wifi_coex_schm_status_bit_set(uint32_t type, uint32_t status);
int radio_wifi_coex_schm_interval_set(uint32_t interval);
uint32_t radio_wifi_coex_schm_interval_get(void);
uint8_t radio_wifi_coex_schm_curr_period_get(void);
void *radio_wifi_coex_schm_curr_phase_get(void);
int radio_wifi_coex_register_start_cb(int (*callback)(void));
int radio_wifi_coex_schm_process_restart(void);
int radio_wifi_coex_schm_register_cb(int type, int (*callback)(int));
int radio_wifi_coex_schm_flexible_period_set(uint8_t period);
uint8_t radio_wifi_coex_schm_flexible_period_get(void);

// The coexistence adapter table's `_debug_matrix_init`: `ESP_ERR_NOT_SUPPORTED`
// (`CONFIG_ESP_COEX_GPIO_DEBUG` is off,
// components/esp_coex/esp32s3/esp_coex_adapter.c:226-233).
int radio_coex_debug_matrix_init(int event, int signal, int reverse);

#endif
