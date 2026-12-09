/*
 * SPDX-License-Identifier: Apache-2.0
 */

// The supplicant's parse of an information element, as the Wi-Fi library calls
// it for each access point a scan finds: the element is a beacon's or a probe
// response's, which any station in range sends, so a parse must not read past
// what it is given.
//
// ESP-IDF v5.4.1's `wpa_funcs.wpa_parse_wpa_ie` is `wpa_parse_wpa_ie_wrapper`
// (esp_supplicant/src/esp_wpa_main.c:263-279), over `wpa_parse_wpa_ie`
// (src/rsn_supp/wpa_ie.c:33-45). Three things in them read what the element
// does not hold, or hand back what was never written:
//
//   - `wpa_parse_wpa_ie` reads `wpa_ie[0]` for the WAPI element when
//     `wpa_ie_len` is 0 (wpa_ie.c:40), and the element can be NULL;
//   - `wpa_parse_wpa_ie_rsnxe` tests `rsnxe_ie_len < 1` and then reads
//     `rsnxe_ie[2]` (src/common/wpa_common.c:400-404), so an RSNXE of one or
//     two bytes is read past its end, and the byte read decides the answer
//     when the station requires SAE's hash-to-element;
//   - for the WAPI element `wpa_parse_wpa_ie` answers 0 and writes nothing, and
//     the wrapper copies its uninitialized `wpa_ie_data` into the library's;
//     on a refusal the caller's data is left as it was. The guard answers the
//     WAPI element itself and clears what it parses into, so what it hands
//     back never depends on the stack.
//
// The supplicant's own calls of the parsers are on elements it holds already
// (the handshake's and the library's association record: wpa_common.c:158 and
// :1060, rsn_supp/wpa.c:2867), not on the table's. The library does not name
// the parsers.
//
// `radio_wpa_parse_wpa_ie` is the table's member in place of the wrapper. It
// clears the caller's data, refuses what the parse would read past, answers 0
// with the data cleared for the WAPI element, and otherwise answers what
// ESP-IDF's wrapper does with the number of PMKIDs written as well, which the
// wrapper omits.

#include <stddef.h>
#include <stdint.h>

#include "utils/common.h"
#include "common/ieee802_11_defs.h"
#include "common/wpa_common.h"
#include "esp_wifi_driver.h"
#include "rsn_supp/wpa.h"
#include "rsn_supp/wpa_ie.h"

extern struct wpa_funcs *wpa_cb;
int esp_supplicant_init(void);

int radio_wpa_parse_wpa_ie(const u8 *wpa_ie, size_t wpa_ie_len,
                           wifi_wpa_ie_t *data) {
    memset(data, 0, sizeof *data);
    if (wpa_ie == NULL || wpa_ie_len == 0) {
        return -1;
    }
    if (wpa_ie[0] == WLAN_EID_WAPI) {
        return 0;
    }
    // The RSNXE's capabilities are the third byte: the element's header and
    // one octet of them.
    if (wpa_ie[0] == WLAN_EID_RSNX && wpa_ie_len < 3) {
        return -1;
    }
    struct wpa_ie_data ie = {0};
    int ret = wpa_parse_wpa_ie(wpa_ie, wpa_ie_len, &ie);
    data->proto = ie.proto;
    data->pairwise_cipher = cipher_type_map_supp_to_public(ie.pairwise_cipher);
    data->group_cipher = cipher_type_map_supp_to_public(ie.group_cipher);
    data->key_mgmt = ie.key_mgmt;
    data->capabilities = ie.capabilities;
    data->num_pmkid = ie.num_pmkid;
    data->pmkid = ie.pmkid;
    data->mgmt_group_cipher = cipher_type_map_supp_to_public(ie.mgmt_group_cipher);
    data->rsnxe_capa = ie.rsnxe_capa;
    return ret;
}

// ESP-IDF's `esp_supplicant_init`, then the table's parse replaced. The library
// holds the table by its address, so the member it calls is the new one.
int radio_supplicant_init(void) {
    int code = esp_supplicant_init();
    if (code == 0) {
        wpa_cb->wpa_parse_wpa_ie = radio_wpa_parse_wpa_ie;
    }
    return code;
}
