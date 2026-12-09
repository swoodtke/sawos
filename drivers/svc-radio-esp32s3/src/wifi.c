/*
 * SPDX-FileCopyrightText: 2015-2024 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */

// Wi-Fi up as a station, a scan and Wi-Fi down, over the libraries (wifi.h).
//
// `radio_wifi_up` is ESP-IDF v5.4.1's `esp_wifi_init`
// (components/esp_wifi/src/wifi_init.c:319-427) as far as a station's scan
// reaches, with the start-up the application leaves to the system
// (components/esp_system/startup_funcs.c:132-138 registers the coexistence
// adapter and pre-initializes it), then `esp_wifi_set_country`,
// `esp_wifi_set_mode` and `esp_wifi_start` as an application calls them:
//
//   esp_coex_adapter_register, coex_pre_init   startup_funcs.c:134-136
//   esp_wifi_set_sleep_min_active_time          wifi_init.c:339-340
//   esp_wifi_set_keep_alive_time                :342-343
//   esp_wifi_set_sleep_wait_broadcast_data_time :345-346
//   coex_init                                   :418-420 (the software
//                                               coexistence is on)
//   esp_wifi_internal_set_log_level(INFO)       :421, :84-110
//   esp_wifi_power_domain_on                    :422-424 (clock.c)
//   esp_wifi_init_internal                      :432
//   esp_phy_modem_init                          :437-439: nothing, the S3's
//                                               modem retention keeps a copy
//                                               of the PHY's registers for
//                                               light sleep
// (phy_init.c:433-449) esp_supplicant_init                         :470-474:
//                                               the supplicant's own, built
//                                               in (supplicant/), which
//                                               registers its callbacks with
//                                               the library; the crypto table
//                                               in the configuration is the
//                                               supplicant's
//
// What is left out, and why: `esp_wifi_psram_check` (:285-315) is for ESP-IDF's
// own PSRAM, and the radio's frames heap is the adapter's; the power-management
// and light-sleep registrations (:335-337, :347-410) need `CONFIG_PM_ENABLE`
// and `CONFIG_FREERTOS_USE_TICKLESS_IDLE`, which are off; the beacon monitor
// needs `CONFIG_ESP_WIFI_SLP_BEACON_LOST_OPT` (off), and `adc2_cal_include`
// and `esp_wifi_config_info` do nothing a scan reads.
//
// `radio_wifi_down` is `esp_wifi_stop` then `esp_wifi_deinit`
// (wifi_init.c:162-241, :251-257): the receive callbacks cleared, the library
// deinitialized, the power domain given back.

#include <stddef.h>
#include <stdint.h>

#include "adapter.h"
#include "coex.h"
#include "events.h"
#include "memory.h"
#include "phy.h"
#include "platform.h"
#include "radio.h"
#include "rtos.h"
#include "scan.h"
#include "watchdog.h"
#include "wifi.h"

// ---- The libraries' entry points ------------------------------------------

// libnet80211.
extern int esp_wifi_init_internal(const void *config);
extern int esp_wifi_deinit_internal(void);
extern int esp_wifi_set_mode(int mode);
extern int esp_wifi_start(void);
extern int esp_wifi_stop(void);
extern int esp_wifi_set_country(const void *country);
extern int esp_wifi_scan_start(const void *config, int block);
extern int esp_wifi_scan_get_ap_num(uint16_t *number);
extern int esp_wifi_scan_get_ap_records(uint16_t *number, void *records);
extern int esp_wifi_set_sleep_min_active_time(uint32_t time);
extern int esp_wifi_set_keep_alive_time(uint32_t time);
extern int esp_wifi_set_sleep_wait_broadcast_data_time(uint32_t time);
extern int esp_wifi_internal_set_log_level(int level);
extern int esp_wifi_internal_reg_rxcb(int interface, void *callback);
extern uint8_t esp_wifi_get_user_init_flag_internal(void);
extern int esp_wifi_connect_internal(void);

// The supplicant (esp_wpa_main.c, crypto_ops.c).
// `esp_supplicant_init` and the table's parse made safe to call on any
// station's element (supplicant/parse_guard.c).
extern int radio_supplicant_init(void);
extern int esp_supplicant_deinit(void);

// libcoexist.
extern int esp_coex_adapter_register(void *functions);
extern int coex_pre_init(void);
extern int coex_init(void);
extern void coex_deinit(void);
extern int coex_enable(void);
extern void coex_disable(void);
extern uint32_t coex_status_get(uint8_t bitmap);
extern int coex_wifi_request(uint32_t event, uint32_t latency,
                             uint32_t duration);
extern int coex_wifi_release(uint32_t event);
extern int coex_wifi_channel_set(uint8_t primary, uint8_t secondary);
extern int coex_event_duration_get(uint32_t event, uint32_t *duration);
extern int coex_pti_get(uint32_t event, uint8_t *pti);
extern void coex_schm_status_bit_clear(uint32_t type, uint32_t status);
extern void coex_schm_status_bit_set(uint32_t type, uint32_t status);
extern int coex_schm_interval_set(uint32_t interval);
extern uint32_t coex_schm_interval_get(void);
extern uint8_t coex_schm_curr_period_get(void);
extern void *coex_schm_curr_phase_get(void);
extern int coex_register_start_cb(int (*callback)(void));
extern int coex_schm_process_restart(void);
extern int coex_schm_register_callback(int type, void *callback);

// The tables, in tables.c.
struct wifi_osi_funcs;
struct coex_adapter_funcs;
extern struct wifi_osi_funcs g_wifi_osi_funcs;
extern struct coex_adapter_funcs g_coex_adapter_funcs;

// ---- The configuration ----------------------------------------------------

// `wpa_crypto_funcs_t` (components/esp_wifi/include/esp_wifi_crypto_types.h:
// 395-407): its size and version, and nine functions (`hmac_sha256_vector`,
// `pbkdf2_sha1`, `aes_128_encrypt`, `aes_128_decrypt`, `omac1_aes_128`,
// `ccmp_decrypt`, `ccmp_encrypt`, `aes_gmac`, `sha256_vector`), which the
// supplicant fills (`crypto_ops.c:36-48`): `g_wifi_default_wpa_crypto_funcs`.
struct radio_wpa_crypto_funcs {
    uint32_t size;
    uint32_t version;
    void *functions[9];
};

// The supplicant's table (crypto_ops.c), what `WIFI_INIT_CONFIG_DEFAULT` puts
// in the configuration.
extern const struct radio_wpa_crypto_funcs g_wifi_default_wpa_crypto_funcs;

// The library checks `size` against its own `sizeof(wpa_crypto_funcs_t)`.
#define RADIO_CRYPTO_SIZE 44u
_Static_assert(sizeof(struct radio_wpa_crypto_funcs) == RADIO_CRYPTO_SIZE,
               "wpa_crypto_funcs_t is 44 bytes on the S3");

// `ESP_WIFI_CRYPTO_VERSION` (esp_wifi_crypto_types.h:24).
#define RADIO_CRYPTO_VERSION 1u

// `WIFI_INIT_CONFIG_MAGIC` (esp_wifi.h:288).
#define RADIO_INIT_MAGIC 0x1F2F3F4F

struct radio_wifi_init_config {
    void *osi_funcs;
    struct radio_wpa_crypto_funcs wpa_crypto_funcs;
    int static_rx_buf_num;
    int dynamic_rx_buf_num;
    int tx_buf_type;
    int static_tx_buf_num;
    int dynamic_tx_buf_num;
    int rx_mgmt_buf_type;
    int rx_mgmt_buf_num;
    int cache_tx_buf_num;
    int csi_enable;
    int ampdu_rx_enable;
    int ampdu_tx_enable;
    int amsdu_tx_enable;
    int nvs_enable;
    int nano_enable;
    int rx_ba_win;
    int wifi_task_core_id;
    int beacon_max_len;
    int mgmt_sbuf_num;
    uint64_t feature_caps;
    uint8_t sta_disconnected_pm;
    int espnow_max_encrypt_num;
    int tx_hetb_queue_num;
    uint8_t dump_hesigb_enable;
    int magic;
};

_Static_assert(offsetof(struct radio_wifi_init_config, static_rx_buf_num) == 48,
               "wifi_init_config_t's static_rx_buf_num is at 48");
_Static_assert(offsetof(struct radio_wifi_init_config, feature_caps) == 120,
               "wifi_init_config_t's feature_caps is at 120");
_Static_assert(offsetof(struct radio_wifi_init_config, magic) == 144,
               "wifi_init_config_t's magic is at 144");
_Static_assert(sizeof(struct radio_wifi_init_config) == 152,
               "wifi_init_config_t is 152 bytes on the S3");

// The values are the Kconfig defaults for the S3 (components/esp_wifi/
// Kconfig:25-475) with `CONFIG_SPIRAM` off, the macros of esp_wifi.h:130-327
// applied to them:
//   static RX buffers 10 and dynamic RX buffers 32 (the brief's IDF defaults),
//   TX buffers dynamic (type 1) with 32 of them and no static ones, and no
//   cache TX buffers (`CONFIG_ESP_WIFI_CACHE_TX_BUFFER_NUM` needs SPIRAM),
//   management RX buffers static (type 0), 5 of them,
//   AMPDU RX and TX on, the RX block-ack window 6, AMSDU TX, CSI and the nano
//   format off, the Wi-Fi task on core 0, the soft-AP's beacon 752 bytes,
//   32 management short buffers,
//   `feature_caps`: none, as the supplicant is built (WPA3-SAE, GMAC and
//   enterprise, the bits `WIFI_FEATURE_CAPS` sets for them, are off with
//   their options),
//   the station's power management when disconnected on, 7 ESP-NOW encrypted
//   peers, and 1 TX HE TB queue (`CONFIG_ESP_WIFI_TX_HETB_QUEUE_NUM` needs
//   `SOC_WIFI_HE_SUPPORT`).
// `nvs_enable` is 0, the radio's own (design rule 2.3: the Wi-Fi library keeps
// its configuration out of NVS; ESP-IDF's default is 1), and the crypto table
// is the supplicant's, copied in by `radio_wifi_up`.
const struct radio_wifi_init_config radio_wifi_init_config = {
    .osi_funcs = &g_wifi_osi_funcs,
    .wpa_crypto_funcs = {RADIO_CRYPTO_SIZE,
                         RADIO_CRYPTO_VERSION,
                         {0}},
    .static_rx_buf_num = 10,
    .dynamic_rx_buf_num = 32,
    .tx_buf_type = 1,
    .static_tx_buf_num = 0,
    .dynamic_tx_buf_num = 32,
    .rx_mgmt_buf_type = 0,
    .rx_mgmt_buf_num = 5,
    .cache_tx_buf_num = 0,
    .csi_enable = 0,
    .ampdu_rx_enable = 1,
    .ampdu_tx_enable = 1,
    .amsdu_tx_enable = 0,
    .nvs_enable = RADIO_NVS_ENABLE,
    .nano_enable = 0,
    .rx_ba_win = 6,
    .wifi_task_core_id = 0,
    .beacon_max_len = 752,
    .mgmt_sbuf_num = 32,
    .feature_caps = 0,
    .sta_disconnected_pm = 1,
    .espnow_max_encrypt_num = 7,
    .tx_hetb_queue_num = 1,
    .dump_hesigb_enable = 0,
    .magic = RADIO_INIT_MAGIC,
};

// ---- The coexistence library, for the seam --------------------------------

static int coex_schm_register_cb(int type, int (*callback)(int)) {
    return coex_schm_register_callback(type, (void *)callback);
}

static const struct radio_coex_lib coex_lib = {
    .init = coex_init,
    .deinit = coex_deinit,
    .enable = coex_enable,
    .disable = coex_disable,
    .status_get = coex_status_get,
    .wifi_request = coex_wifi_request,
    .wifi_release = coex_wifi_release,
    .wifi_channel_set = coex_wifi_channel_set,
    .event_duration_get = coex_event_duration_get,
    .pti_get = coex_pti_get,
    .schm_status_bit_clear = coex_schm_status_bit_clear,
    .schm_status_bit_set = coex_schm_status_bit_set,
    .schm_interval_set = coex_schm_interval_set,
    .schm_interval_get = coex_schm_interval_get,
    .schm_curr_period_get = coex_schm_curr_period_get,
    .schm_curr_phase_get = coex_schm_curr_phase_get,
    .register_start_cb = coex_register_start_cb,
    .schm_process_restart = coex_schm_process_restart,
    .schm_register_cb = coex_schm_register_cb,
};

// ---- Up, a scan, down -----------------------------------------------------

// `CONFIG_ESP_WIFI_SLP_DEFAULT_MIN_ACTIVE_TIME`, `_MAX_ACTIVE_TIME` and
// `_WAIT_BROADCAST_DATA_TIME` (Kconfig:349-371), in the microseconds the
// calls take (wifi_init.c:339-346).
#define SLEEP_MIN_ACTIVE_US (50u * 1000u)
#define KEEP_ALIVE_US (10u * 1000u * 1000u)
#define WAIT_BROADCAST_US (15u * 1000u)

// `WIFI_LOG_INFO` (components/esp_wifi/include/esp_private/wifi.h:46-52): the
// level `CONFIG_LOG_MAXIMUM_LEVEL` 3 gives (wifi_init.c:84-110).
#define WIFI_LOG_INFO 3

// `WIFI_IF_STA` and `WIFI_IF_AP`.
#define WIFI_IF_STA 0
#define WIFI_IF_AP 1

// The call is noted, and written out, before it is made: one that never
// returns is the console's last line (`radio_calling`).
#define step(call, expr) step_done(call, (radio_calling(call), (expr)))

// One step: the call's name and its answer on the ring. A step that did not
// answer `ESP_OK` is the caller's to stop at.
static int step_done(const char *call, int answer) {
    radio_logf("radio: wifi: %s -> %x", call, (uint32_t)answer);
    radio_log_drain();
    return answer;
}

int radio_wifi_up(void) {
    // What the system's start-up leaves on for the modem: without it the MAC
    // never reports ready (`hal_init` polls it).
    radio_wifi_clock_init();
    radio_event_init();
    radio_coex_install(&coex_lib);
    int code;
    // The system's start-up, which esp_wifi_init finds done.
    if ((code = step("esp_coex_adapter_register",
                     esp_coex_adapter_register(&g_coex_adapter_funcs))) != 0) {
        return code;
    }
    if ((code = step("coex_pre_init", coex_pre_init())) != 0) {
        return code;
    }
    // esp_wifi_init.
    esp_wifi_set_sleep_min_active_time(SLEEP_MIN_ACTIVE_US);
    esp_wifi_set_keep_alive_time(KEEP_ALIVE_US);
    esp_wifi_set_sleep_wait_broadcast_data_time(WAIT_BROADCAST_US);
    if ((code = step("coex_init", coex_init())) != 0) {
        return code;
    }
    esp_wifi_internal_set_log_level(WIFI_LOG_INFO);
    esp_wifi_power_domain_on();
    radio_logf("radio: wifi: esp_wifi_power_domain_on");
    // `WIFI_INIT_CONFIG_DEFAULT` builds its configuration in a local, with
    // the supplicant's crypto table copied in.
    struct radio_wifi_init_config config = radio_wifi_init_config;
    config.wpa_crypto_funcs = g_wifi_default_wpa_crypto_funcs;
    if ((code = step("esp_wifi_init_internal",
                     esp_wifi_init_internal(&config))) != 0) {
        return code;
    }
    if ((code = step("esp_supplicant_init", radio_supplicant_init())) != 0) {
        return code;
    }
    // The application's calls.
    if ((code = step("esp_wifi_set_country",
                     esp_wifi_set_country(radio_country_get()))) != 0) {
        return code;
    }
    if ((code = step("esp_wifi_set_mode",
                     esp_wifi_set_mode(RADIO_WIFI_MODE_STA))) != 0) {
        return code;
    }
    return step("esp_wifi_start", esp_wifi_start());
}

// `esp_wifi_connect` (components/esp_wifi/src/wifi_init.c:482-491, without the
// roaming application, which is off): the supplicant's reconnect after a
// disconnect (esp_common.c) and an association both name it.
int esp_wifi_connect(void) {
    return esp_wifi_connect_internal();
}

int radio_wifi_scan_start(void) {
    // A NULL configuration is the default: every channel the country allows,
    // an active scan, hidden networks not shown
    // (components/esp_wifi/include/esp_wifi.h, `esp_wifi_scan_start`).
    return step("esp_wifi_scan_start", esp_wifi_scan_start(NULL, 0));
}

int radio_wifi_scan_results(struct radio_ap_record *records, uint32_t capacity,
                            uint32_t *found, uint32_t *written) {
    uint16_t number = 0;
    int code = step("esp_wifi_scan_get_ap_num", esp_wifi_scan_get_ap_num(&number));
    *found = number;
    *written = 0;
    if (code != 0) {
        return code;
    }
    // The library frees what it holds of the scan when its records are read,
    // whatever the count asked for.
    uint16_t count = number < capacity ? number : (uint16_t)capacity;
    code = step("esp_wifi_scan_get_ap_records",
                esp_wifi_scan_get_ap_records(&count, records));
    if (code == 0) {
        *written = count;
    }
    return code;
}

int radio_wifi_down(void) {
    int code = step("esp_wifi_stop", esp_wifi_stop());
    if (code != 0) {
        return code;
    }
    if (esp_wifi_get_user_init_flag_internal() != 0) {
        radio_logf("radio: wifi: not stopped");
        return 0x3003;
    }
    // esp_supplicant_deinit, which unregisters the supplicant's callbacks,
    // then wifi_deinit_internal: the receive callbacks cleared, the library
    // deinitialized, and the power domain given back.
    esp_supplicant_deinit();
    esp_wifi_internal_reg_rxcb(WIFI_IF_STA, NULL);
    esp_wifi_internal_reg_rxcb(WIFI_IF_AP, NULL);
    code = step("esp_wifi_deinit_internal", esp_wifi_deinit_internal());
    if (code != 0) {
        return code;
    }
    esp_wifi_power_domain_off();
    radio_logf("radio: wifi: esp_wifi_power_domain_off");
    return 0;
}
