// The supplicant's parse of a WPA or RSN information element, which the Wi-Fi
// library asks for through `wpa_funcs.wpa_parse_wpa_ie` (wpa_ie.c).

#ifndef RADIO_WPA_IE_H
#define RADIO_WPA_IE_H

#include <stddef.h>
#include <stdint.h>

// `struct wpa_ie_data` (components/wpa_supplicant/src/rsn_supp/wpa_ie.h): what
// a parse finds, the ciphers and key management as the supplicant's bit sets.
struct radio_wpa_ie_data {
    int proto;
    int pairwise_cipher;
    int group_cipher;
    int key_mgmt;
    int capabilities;
    size_t num_pmkid;
    const uint8_t *pmkid;
    int mgmt_group_cipher;
    uint8_t rsnxe_capa;
};

// `wifi_wpa_ie_t` (esp_supplicant/src/esp_wifi_driver.h:109-119): what the
// library is given, the ciphers as the public `wifi_cipher_type_t`.
struct radio_wifi_wpa_ie {
    int proto;
    int pairwise_cipher;
    int group_cipher;
    int key_mgmt;
    int capabilities;
    size_t num_pmkid;
    const uint8_t *pmkid;
    int mgmt_group_cipher;
    uint8_t rsnxe_capa;
};

// `wpa_parse_wpa_ie`: 0 on success and the parse in `*data`; -1 for no IE or
// one too short, -2 for a malformed or unknown-version one, and -3 to -10 for
// each count or length that does not hold (wpa_ie.c). An IE that begins with
// the WAPI element is 0 and `*data` is left as it was. A length of 0 reads
// nothing, whatever `wpa_ie` is.
int radio_wpa_parse_wpa_ie(const uint8_t *wpa_ie, size_t wpa_ie_len,
                           struct radio_wpa_ie_data *data);

// The library's entry (`wpa_parse_wpa_ie_wrapper`).
int radio_wpa_parse_wpa_ie_wrapper(const uint8_t *wpa_ie, size_t wpa_ie_len,
                                   struct radio_wifi_wpa_ie *data);

// The SAE password-element setting a station is configured with, which an
// RSNXE parse reads: 1 requires hash-to-element. 0 is the default.
void radio_wpa_set_sae_pwe(uint8_t value);

#endif
