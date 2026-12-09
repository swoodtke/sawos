// The supplicant's callback table the Wi-Fi library calls through
// (`struct wpa_funcs`, components/wpa_supplicant/esp_supplicant/src/
// esp_wifi_driver.h:85-123, ESP-IDF v5.4.1), with what a station that only
// scans needs of each member. `esp_supplicant_init` (esp_wpa_main.c:451-503)
// fills it from the supplicant; the supplicant is not part of the radio yet, so
// each member is here either the least a scan and a start and stop need, or a
// stub that stops the radio naming the member, so a call nobody expected names
// itself.

#ifndef RADIO_WPA_H
#define RADIO_WPA_H

#include <stdint.h>

// The members, in the order of the struct.
#define RADIO_WPA_FUNCS 26u

enum {
    RADIO_WPA_STA_INIT, RADIO_WPA_STA_DEINIT, RADIO_WPA_STA_CONNECT,
    RADIO_WPA_STA_CONNECTED_CB, RADIO_WPA_STA_DISCONNECTED_CB,
    RADIO_WPA_STA_RX_EAPOL, RADIO_WPA_STA_IN_4WAY_HANDSHAKE, RADIO_WPA_AP_INIT,
    RADIO_WPA_AP_DEINIT, RADIO_WPA_AP_JOIN, RADIO_WPA_AP_REMOVE,
    RADIO_WPA_AP_GET_WPA_IE, RADIO_WPA_AP_RX_EAPOL,
    RADIO_WPA_AP_GET_PEER_SPP_MSG, RADIO_WPA_CONFIG_PARSE_STRING,
    RADIO_WPA_PARSE_WPA_IE, RADIO_WPA_CONFIG_BSS, RADIO_WPA_MICHAEL_MIC_FAILURE,
    RADIO_WPA3_BUILD_SAE_MSG, RADIO_WPA3_PARSE_SAE_MSG,
    RADIO_WPA3_HOSTAP_HANDLE_AUTH, RADIO_WPA_STA_RX_MGMT, RADIO_WPA_CONFIG_DONE,
    RADIO_OWE_BUILD_DHIE, RADIO_OWE_PROCESS_ASSOC_RESP,
    RADIO_WPA_STA_CLEAR_CURR_PMKSA,
};

// The table's contents: 26 words, each a function but `wpa_config_bss`, which
// ESP-IDF leaves NULL (esp_wpa_main.c:481).
extern void *radio_wpa_funcs[RADIO_WPA_FUNCS];

// The table the library is given: a copy of `radio_wpa_funcs` in a block of
// the internal arena, as `esp_supplicant_init` makes its own with `os_zalloc`
// (esp_wpa_main.c:457). The library owns it from its registration and frees it
// when it unregisters it (`esp_wifi_unregister_wpa_cb_internal`), so it is a
// block the adapter allocated and not the static the contents are written in.
// NULL when the arena has no room.
void **radio_wpa_table_make(void);

// The members that do something, by the signature the library calls them with.
typedef int (*radio_wpa_bool_fn)(void);
typedef int (*radio_wpa_rx_mgmt_fn)(uint8_t type, uint8_t *frame, uint32_t len,
                                    uint8_t *sender, int8_t rssi,
                                    uint8_t channel, uint64_t tsf);

#endif
