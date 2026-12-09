// The Wi-Fi table's coexistence members (coex.h): each forwards to the
// library's function of its name through the installed seam, and answers what
// ESP-IDF's wrapper answers when there is none.

#include <stddef.h>
#include <stdint.h>

#include "rtos.h"

#include "coex.h"

static struct radio_coex_lib lib;

void radio_coex_install(const struct radio_coex_lib *functions) {
    RADIO_ENTRY();
    if (functions == NULL) {
        lib = (struct radio_coex_lib){0};
    } else {
        lib = *functions;
    }
}

int radio_wifi_coex_init(void) {
    RADIO_ENTRY();
    return lib.init != NULL ? lib.init() : 0;
}

void radio_wifi_coex_deinit(void) {
    RADIO_ENTRY();
    if (lib.deinit != NULL) {
        lib.deinit();
    }
}

int radio_wifi_coex_enable(void) {
    RADIO_ENTRY();
    return lib.enable != NULL ? lib.enable() : 0;
}

void radio_wifi_coex_disable(void) {
    RADIO_ENTRY();
    if (lib.disable != NULL) {
        lib.disable();
    }
}

uint32_t radio_wifi_coex_status_get(void) {
    RADIO_ENTRY();
    return lib.status_get != NULL ? lib.status_get(RADIO_COEX_STATUS_WIFI) : 0;
}

int radio_wifi_coex_wifi_request(uint32_t event, uint32_t latency,
                                 uint32_t duration) {
    RADIO_ENTRY();
    return lib.wifi_request != NULL
               ? lib.wifi_request(event, latency, duration)
               : 0;
}

int radio_wifi_coex_wifi_release(uint32_t event) {
    RADIO_ENTRY();
    return lib.wifi_release != NULL ? lib.wifi_release(event) : 0;
}

int radio_wifi_coex_wifi_channel_set(uint8_t primary, uint8_t secondary) {
    RADIO_ENTRY();
    return lib.wifi_channel_set != NULL
               ? lib.wifi_channel_set(primary, secondary)
               : 0;
}

int radio_wifi_coex_event_duration_get(uint32_t event, uint32_t *duration) {
    RADIO_ENTRY();
    return lib.event_duration_get != NULL
               ? lib.event_duration_get(event, duration)
               : 0;
}

int radio_wifi_coex_pti_get(uint32_t event, uint8_t *pti) {
    RADIO_ENTRY();
    return lib.pti_get != NULL ? lib.pti_get(event, pti) : 0;
}

void radio_wifi_coex_schm_status_bit_clear(uint32_t type, uint32_t status) {
    RADIO_ENTRY();
    if (lib.schm_status_bit_clear != NULL) {
        lib.schm_status_bit_clear(type, status);
    }
}

void radio_wifi_coex_schm_status_bit_set(uint32_t type, uint32_t status) {
    RADIO_ENTRY();
    if (lib.schm_status_bit_set != NULL) {
        lib.schm_status_bit_set(type, status);
    }
}

int radio_wifi_coex_schm_interval_set(uint32_t interval) {
    RADIO_ENTRY();
    return lib.schm_interval_set != NULL ? lib.schm_interval_set(interval) : 0;
}

uint32_t radio_wifi_coex_schm_interval_get(void) {
    RADIO_ENTRY();
    return lib.schm_interval_get != NULL ? lib.schm_interval_get() : 0;
}

uint8_t radio_wifi_coex_schm_curr_period_get(void) {
    RADIO_ENTRY();
    return lib.schm_curr_period_get != NULL ? lib.schm_curr_period_get() : 0;
}

void *radio_wifi_coex_schm_curr_phase_get(void) {
    RADIO_ENTRY();
    return lib.schm_curr_phase_get != NULL ? lib.schm_curr_phase_get() : NULL;
}

int radio_wifi_coex_register_start_cb(int (*callback)(void)) {
    RADIO_ENTRY();
    return lib.register_start_cb != NULL ? lib.register_start_cb(callback) : 0;
}

int radio_wifi_coex_schm_process_restart(void) {
    RADIO_ENTRY();
    return lib.schm_process_restart != NULL ? lib.schm_process_restart() : 0;
}

int radio_wifi_coex_schm_register_cb(int type, int (*callback)(int)) {
    RADIO_ENTRY();
    return lib.schm_register_cb != NULL ? lib.schm_register_cb(type, callback)
                                        : 0;
}

// `CONFIG_ESP_COEX_POWER_MANAGEMENT` is off: the wrapper's own answers
// (esp_adapter.c:527-541), the library's flexible period never asked.
int radio_wifi_coex_schm_flexible_period_set(uint8_t period) {
    RADIO_ENTRY();
    (void)period;
    return 0;
}

uint8_t radio_wifi_coex_schm_flexible_period_get(void) {
    RADIO_ENTRY();
    return 1;
}

// `ESP_ERR_NOT_SUPPORTED` (esp_err.h:0x106).
int radio_coex_debug_matrix_init(int event, int signal, int reverse) {
    RADIO_ENTRY();
    (void)event;
    (void)signal;
    (void)reverse;
    return 0x106;
}
