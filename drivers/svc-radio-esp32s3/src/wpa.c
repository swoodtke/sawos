/*
 * SPDX-FileCopyrightText: 2019-2024 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */

// The supplicant's callback table, as a station that only scans needs it
// (wpa.h). ESP-IDF v5.4.1's table is filled in `esp_supplicant_init`
// (components/wpa_supplicant/esp_supplicant/src/esp_wpa_main.c:451-503), by
// `esp_supplicant_common_init` (esp_common.c:271-302) and by the WPA3 and OWE
// registrations (esp_wpa3.c:393-394, :726, esp_owe.c:35-36). Everything below
// says what ESP-IDF's does and what ours leaves to the supplicant's unit.

#include <stddef.h>
#include <stdint.h>

#include "radio.h"
#include "memory.h"
#include "wpa.h"
#include "wpa_ie.h"

// `wpa_attach` (esp_wpa_main.c:136-145): starts the supplicant's state
// (`wpa_sm_init`), registers the EAPOL transmit-done callback and sets the
// scan's information elements. A scan has no connection to keep: true.
static int wpa_sta_init(void) {
    return 1;
}

// `wpa_deattach` (esp_wpa_main.c:193-211): frees what `wpa_attach` made.
static int wpa_sta_deinit(void) {
    return 1;
}

// `wpa_sta_in_4way_handshake` (esp_wpa_main.c): whether the state machine is
// in the four-way handshake, which a station that never connected is not.
static int wpa_sta_in_4way_handshake(void) {
    return 0;
}

// `wpa_config_done` (esp_wpa_main.c:258-261) re-sets the scan's information
// elements; `wpa_sta_clear_curr_pmksa` drops the cached key of the network
// the station was on, of which there is none.
static void wpa_config_done(void) {
}

static void wpa_sta_clear_curr_pmksa(void) {
}

// `ieee80211_handle_rx_frm` (esp_common.c:206-241): for a beacon or a probe
// response, which a scan receives, it is the default case when neither 802.11k,
// v nor r is built (`CONFIG_IEEE80211KV` and `_R` are off in the default
// configuration), which answers -1; an association or reassociation response
// is the connection's (`wpa_sm_notify_assoc`), which a scan does not make, so
// it stops the radio. The 802.11 management subtypes are association
// response 1, reassociation response 3.
static int wpa_sta_rx_mgmt(uint8_t type, uint8_t *frame, uint32_t len,
                           uint8_t *sender, int8_t rssi, uint8_t channel,
                           uint64_t tsf) {
    (void)frame;
    (void)len;
    (void)sender;
    (void)rssi;
    (void)channel;
    (void)tsf;
    if (type == 1 || type == 3) {
        radio_stop("wpa_sta_rx_mgmt: an association response");
    }
    return -1;
}

// Every member a scan is not expected to call stops the radio with its name.
RADIO_STUB(wpa_sta_connect)
RADIO_STUB(wpa_sta_connected_cb)
RADIO_STUB(wpa_sta_disconnected_cb)
RADIO_STUB(wpa_sta_rx_eapol)
RADIO_STUB(wpa_ap_init)
RADIO_STUB(wpa_ap_deinit)
RADIO_STUB(wpa_ap_join)
RADIO_STUB(wpa_ap_remove)
RADIO_STUB(wpa_ap_get_wpa_ie)
RADIO_STUB(wpa_ap_rx_eapol)
RADIO_STUB(wpa_ap_get_peer_spp_msg)
RADIO_STUB(wpa_config_parse_string)
RADIO_STUB(wpa_michael_mic_failure)
RADIO_STUB(wpa3_build_sae_msg)
RADIO_STUB(wpa3_parse_sae_msg)
RADIO_STUB(wpa3_hostap_handle_auth)
RADIO_STUB(owe_build_dhie)
RADIO_STUB(owe_process_assoc_resp)

#define F(f) ((void *)(f))

// `wpa_config_bss` is NULL in ESP-IDF (esp_wpa_main.c:481,
// `NULL;//wpa_config_bss`).
void *radio_wpa_funcs[RADIO_WPA_FUNCS] = {
    [RADIO_WPA_STA_INIT] = F(wpa_sta_init),
    [RADIO_WPA_STA_DEINIT] = F(wpa_sta_deinit),
    [RADIO_WPA_STA_CONNECT] = F(wpa_sta_connect),
    [RADIO_WPA_STA_CONNECTED_CB] = F(wpa_sta_connected_cb),
    [RADIO_WPA_STA_DISCONNECTED_CB] = F(wpa_sta_disconnected_cb),
    [RADIO_WPA_STA_RX_EAPOL] = F(wpa_sta_rx_eapol),
    [RADIO_WPA_STA_IN_4WAY_HANDSHAKE] = F(wpa_sta_in_4way_handshake),
    [RADIO_WPA_AP_INIT] = F(wpa_ap_init),
    [RADIO_WPA_AP_DEINIT] = F(wpa_ap_deinit),
    [RADIO_WPA_AP_JOIN] = F(wpa_ap_join),
    [RADIO_WPA_AP_REMOVE] = F(wpa_ap_remove),
    [RADIO_WPA_AP_GET_WPA_IE] = F(wpa_ap_get_wpa_ie),
    [RADIO_WPA_AP_RX_EAPOL] = F(wpa_ap_rx_eapol),
    [RADIO_WPA_AP_GET_PEER_SPP_MSG] = F(wpa_ap_get_peer_spp_msg),
    [RADIO_WPA_CONFIG_PARSE_STRING] = F(wpa_config_parse_string),
    [RADIO_WPA_PARSE_WPA_IE] = F(radio_wpa_parse_wpa_ie_wrapper),
    [RADIO_WPA_CONFIG_BSS] = NULL,
    [RADIO_WPA_MICHAEL_MIC_FAILURE] = F(wpa_michael_mic_failure),
    [RADIO_WPA3_BUILD_SAE_MSG] = F(wpa3_build_sae_msg),
    [RADIO_WPA3_PARSE_SAE_MSG] = F(wpa3_parse_sae_msg),
    [RADIO_WPA3_HOSTAP_HANDLE_AUTH] = F(wpa3_hostap_handle_auth),
    [RADIO_WPA_STA_RX_MGMT] = F(wpa_sta_rx_mgmt),
    [RADIO_WPA_CONFIG_DONE] = F(wpa_config_done),
    [RADIO_OWE_BUILD_DHIE] = F(owe_build_dhie),
    [RADIO_OWE_PROCESS_ASSOC_RESP] = F(owe_process_assoc_resp),
    [RADIO_WPA_STA_CLEAR_CURR_PMKSA] = F(wpa_sta_clear_curr_pmksa),
};

void **radio_wpa_table_make(void) {
    void **table = radio_calloc_internal(RADIO_WPA_FUNCS, sizeof(void *));
    if (table == NULL) {
        return NULL;
    }
    for (uint32_t i = 0; i < RADIO_WPA_FUNCS; i = i + 1) {
        table[i] = radio_wpa_funcs[i];
    }
    return table;
}
