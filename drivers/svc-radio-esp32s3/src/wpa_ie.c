/*
 * wpa_supplicant - WPA/RSN IE parsing
 * Copyright (c) 2003-2008, Jouni Malinen <j@w1.fi>
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License version 2 as
 * published by the Free Software Foundation.
 *
 * Alternatively, this software may be distributed under the terms of BSD
 * license.
 *
 * See README and COPYING for more details.
 */

// The parsing the Wi-Fi library asks of the supplicant for each AP a scan
// finds (`wpa_funcs.wpa_parse_wpa_ie`), ported from ESP-IDF v5.4.1's
// wpa_supplicant (BSD licence option, above):
//   `wpa_parse_wpa_ie`        
// components/wpa_supplicant/src/rsn_supp/wpa_ie.c:33-45
// `wpa_parse_wpa_ie_rsnxe`   src/common/wpa_common.c:393-409
// `wpa_parse_wpa_ie_rsn`     src/common/wpa_common.c:419-557
// `wpa_parse_wpa_ie_wpa`     src/common/wpa_common.c:559-660 the selector
// tables        src/common/wpa_common.c:279-384
// `cipher_type_map_supp_to_public`  src/rsn_supp/wpa.c:88-120 the library's
// entry        esp_supplicant/src/esp_wpa_main.c:263-279 with the supplicant's
// build options as the default configuration of the S3 has them:
// `CONFIG_IEEE80211W`, `CONFIG_WPA3_SAE`, `CONFIG_OWE_STA` and `CONFIG_GMAC`
// on, `CONFIG_GCMP`, `CONFIG_SUITEB`, `CONFIG_SUITEB192`, `CONFIG_DPP` and
// `CONFIG_IEEE80211R` off (CMakeLists.txt:255-322). The debug prints are left
// out. What it does not do: the library parses the IE it finds; the
// supplicant's connection (the state machine, the key handling) is the next
// unit's.

#include <stddef.h>
#include <stdint.h>

#include "wpa_ie.h"

#define BIT(n) (1u << (n))

// src/common/defs.h:20-52.
#define WPA_CIPHER_NONE BIT(0)
#define WPA_CIPHER_WEP40 BIT(7)
#define WPA_CIPHER_WEP104 BIT(8)
#define WPA_CIPHER_TKIP BIT(1)
#define WPA_CIPHER_CCMP BIT(3)
#define WPA_CIPHER_AES_128_CMAC BIT(5)
#define WPA_CIPHER_SMS4 BIT(10)
#define WPA_CIPHER_GCMP BIT(11)
#define WPA_CIPHER_GCMP_256 BIT(12)
#define WPA_CIPHER_BIP_GMAC_128 BIT(13)
#define WPA_CIPHER_BIP_GMAC_256 BIT(14)

#define WPA_KEY_MGMT_IEEE8021X BIT(0)
#define WPA_KEY_MGMT_PSK BIT(1)
#define WPA_KEY_MGMT_WPA_NONE BIT(4)
#define WPA_KEY_MGMT_IEEE8021X_SHA256 BIT(7)
#define WPA_KEY_MGMT_PSK_SHA256 BIT(8)
#define WPA_KEY_MGMT_SAE BIT(10)
#define WPA_KEY_MGMT_OWE BIT(22)
#define WPA_KEY_MGMT_SAE_EXT_KEY BIT(26)

#define WPA_PROTO_WPA BIT(0)
#define WPA_PROTO_RSN BIT(1)

// src/common/wpa_common.h:17-103.
#define PMKID_LEN 16
#define WPA_SELECTOR_LEN 4
#define WPA_VERSION 1
#define RSN_SELECTOR_LEN 4
#define RSN_VERSION 1

#define RSN_SELECTOR(a, b, c, d) \
    (((uint32_t)(a) << 24) | ((uint32_t)(b) << 16) | ((uint32_t)(c) << 8) | \
     (uint32_t)(d))

#define WPA_AUTH_KEY_MGMT_NONE RSN_SELECTOR(0x00, 0x50, 0xf2, 0)
#define WPA_AUTH_KEY_MGMT_UNSPEC_802_1X RSN_SELECTOR(0x00, 0x50, 0xf2, 1)
#define WPA_AUTH_KEY_MGMT_PSK_OVER_802_1X RSN_SELECTOR(0x00, 0x50, 0xf2, 2)
#define WPA_CIPHER_SUITE_NONE RSN_SELECTOR(0x00, 0x50, 0xf2, 0)
#define WPA_CIPHER_SUITE_WEP40 RSN_SELECTOR(0x00, 0x50, 0xf2, 1)
#define WPA_CIPHER_SUITE_TKIP RSN_SELECTOR(0x00, 0x50, 0xf2, 2)
#define WPA_CIPHER_SUITE_CCMP RSN_SELECTOR(0x00, 0x50, 0xf2, 4)
#define WPA_CIPHER_SUITE_WEP104 RSN_SELECTOR(0x00, 0x50, 0xf2, 5)

#define RSN_AUTH_KEY_MGMT_UNSPEC_802_1X RSN_SELECTOR(0x00, 0x0f, 0xac, 1)
#define RSN_AUTH_KEY_MGMT_PSK_OVER_802_1X RSN_SELECTOR(0x00, 0x0f, 0xac, 2)
#define RSN_AUTH_KEY_MGMT_802_1X_SHA256 RSN_SELECTOR(0x00, 0x0f, 0xac, 5)
#define RSN_AUTH_KEY_MGMT_PSK_SHA256 RSN_SELECTOR(0x00, 0x0f, 0xac, 6)
#define RSN_AUTH_KEY_MGMT_SAE RSN_SELECTOR(0x00, 0x0f, 0xac, 8)
#define RSN_AUTH_KEY_MGMT_OWE RSN_SELECTOR(0x00, 0x0f, 0xac, 18)
#define RSN_AUTH_KEY_MGMT_SAE_EXT_KEY RSN_SELECTOR(0x00, 0x0f, 0xac, 24)

#define RSN_CIPHER_SUITE_NONE RSN_SELECTOR(0x00, 0x0f, 0xac, 0)
#define RSN_CIPHER_SUITE_WEP40 RSN_SELECTOR(0x00, 0x0f, 0xac, 1)
#define RSN_CIPHER_SUITE_TKIP RSN_SELECTOR(0x00, 0x0f, 0xac, 2)
#define RSN_CIPHER_SUITE_CCMP RSN_SELECTOR(0x00, 0x0f, 0xac, 4)
#define RSN_CIPHER_SUITE_WEP104 RSN_SELECTOR(0x00, 0x0f, 0xac, 5)
#define RSN_CIPHER_SUITE_AES_128_CMAC RSN_SELECTOR(0x00, 0x0f, 0xac, 6)
#define RSN_CIPHER_SUITE_BIP_GMAC_128 RSN_SELECTOR(0x00, 0x0f, 0xac, 11)
#define RSN_CIPHER_SUITE_BIP_GMAC_256 RSN_SELECTOR(0x00, 0x0f, 0xac, 12)

#define WPA_OUI_TYPE RSN_SELECTOR(0x00, 0x50, 0xf2, 1)

// src/common/ieee802_11_defs.h:213-264.
#define WLAN_EID_RSN 48
#define WLAN_EID_WAPI 68
#define WLAN_EID_VENDOR_SPECIFIC 221
#define WLAN_EID_RSNX 244
#define WLAN_RSNX_CAPAB_SAE_H2E 5

#define WPA_GET_BE32(a) \
    (((uint32_t)(a)[0] << 24) | ((uint32_t)(a)[1] << 16) | \
     ((uint32_t)(a)[2] << 8) | (uint32_t)(a)[3])
#define WPA_GET_LE16(a) ((uint16_t)(((a)[1] << 8) | (a)[0]))
#define RSN_SELECTOR_GET(a) WPA_GET_BE32((const uint8_t *)(a))

// src/common/wpa_common.h:246-282.
struct wpa_ie_hdr {
    uint8_t elem_id;
    uint8_t len;
    uint8_t oui[4];
    uint8_t version[2];
} __attribute__((packed));

struct rsn_ie_hdr {
    uint8_t elem_id;
    uint8_t len;
    uint8_t version[2];
} __attribute__((packed));

// The public cipher types (esp_wifi_types_generic.h:256-270).
#define WIFI_CIPHER_TYPE_NONE 0
#define WIFI_CIPHER_TYPE_WEP40 1
#define WIFI_CIPHER_TYPE_WEP104 2
#define WIFI_CIPHER_TYPE_TKIP 3
#define WIFI_CIPHER_TYPE_CCMP 4
#define WIFI_CIPHER_TYPE_TKIP_CCMP 5
#define WIFI_CIPHER_TYPE_AES_CMAC128 6
#define WIFI_CIPHER_TYPE_SMS4 7
#define WIFI_CIPHER_TYPE_GCMP 8
#define WIFI_CIPHER_TYPE_GCMP256 9
#define WIFI_CIPHER_TYPE_UNKNOWN 12

// `esp_wifi_get_config_sae_pwe_h2e_internal(WIFI_IF_STA)`: which SAE
// password-element method the station is configured for: 1 means hash-to-
// element is required. The station of a scan has no configuration, so it is 0
// (`WPA3_SAE_PWE_UNSPECIFIED`); a test sets it.
static uint8_t sae_pwe;

void radio_wpa_set_sae_pwe(uint8_t value) {
    sae_pwe = value;
}

static uint8_t sae_pwe_h2e(void) {
    return sae_pwe;
}

static int rsn_selector_to_bitfield(const uint8_t *s) {
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_NONE)
        return WPA_CIPHER_NONE;
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_WEP40)
        return WPA_CIPHER_WEP40;
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_TKIP)
        return WPA_CIPHER_TKIP;
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_CCMP)
        return WPA_CIPHER_CCMP;
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_WEP104)
        return WPA_CIPHER_WEP104;
    // `CONFIG_IEEE80211W`.
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_AES_128_CMAC)
        return WPA_CIPHER_AES_128_CMAC;
    // `CONFIG_GMAC`.
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_BIP_GMAC_128)
        return WPA_CIPHER_BIP_GMAC_128;
    if (RSN_SELECTOR_GET(s) == RSN_CIPHER_SUITE_BIP_GMAC_256)
        return WPA_CIPHER_BIP_GMAC_256;
    return 0;
}

static int rsn_key_mgmt_to_bitfield(const uint8_t *s) {
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_UNSPEC_802_1X)
        return WPA_KEY_MGMT_IEEE8021X;
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_PSK_OVER_802_1X)
        return WPA_KEY_MGMT_PSK;
    // `CONFIG_IEEE80211W`, `CONFIG_WPA3_SAE`.
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_SAE)
        return WPA_KEY_MGMT_SAE;
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_802_1X_SHA256)
        return WPA_KEY_MGMT_IEEE8021X_SHA256;
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_PSK_SHA256)
        return WPA_KEY_MGMT_PSK_SHA256;
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_SAE_EXT_KEY)
        return WPA_KEY_MGMT_SAE_EXT_KEY;
    // `CONFIG_OWE_STA`.
    if (RSN_SELECTOR_GET(s) == RSN_AUTH_KEY_MGMT_OWE)
        return WPA_KEY_MGMT_OWE;
    return 0;
}

static int wpa_selector_to_bitfield(const uint8_t *s) {
    if (RSN_SELECTOR_GET(s) == WPA_CIPHER_SUITE_NONE)
        return WPA_CIPHER_NONE;
    if (RSN_SELECTOR_GET(s) == WPA_CIPHER_SUITE_WEP40)
        return WPA_CIPHER_WEP40;
    if (RSN_SELECTOR_GET(s) == WPA_CIPHER_SUITE_TKIP)
        return WPA_CIPHER_TKIP;
    if (RSN_SELECTOR_GET(s) == WPA_CIPHER_SUITE_CCMP)
        return WPA_CIPHER_CCMP;
    if (RSN_SELECTOR_GET(s) == WPA_CIPHER_SUITE_WEP104)
        return WPA_CIPHER_WEP104;
    return 0;
}

static int wpa_key_mgmt_to_bitfield(const uint8_t *s) {
    if (RSN_SELECTOR_GET(s) == WPA_AUTH_KEY_MGMT_UNSPEC_802_1X)
        return WPA_KEY_MGMT_IEEE8021X;
    if (RSN_SELECTOR_GET(s) == WPA_AUTH_KEY_MGMT_PSK_OVER_802_1X)
        return WPA_KEY_MGMT_PSK;
    if (RSN_SELECTOR_GET(s) == WPA_AUTH_KEY_MGMT_NONE)
        return WPA_KEY_MGMT_WPA_NONE;
    return 0;
}

static int wpa_cipher_valid_mgmt_group(int cipher) {
    return cipher == WPA_CIPHER_AES_128_CMAC ||
           cipher == WPA_CIPHER_BIP_GMAC_128 ||
           cipher == WPA_CIPHER_BIP_GMAC_256;
}

static void clear(struct radio_wpa_ie_data *data) {
    uint8_t *bytes = (uint8_t *)data;
    for (uint32_t i = 0; i < sizeof *data; i = i + 1) {
        bytes[i] = 0;
    }
}

static int parse_rsnxe(const uint8_t *rsnxe_ie, size_t rsnxe_ie_len,
                       struct radio_wpa_ie_data *data) {
    uint8_t rsnxe_capa = 0;
    uint8_t pwe = sae_pwe_h2e();
    clear(data);
    // The capability byte is the third: the element's id and length come
    // first. ESP-IDF's parse (wpa_common.c:393-409) asks for one byte and
    // reads the third whatever the length, past a one-byte or an empty
    // element a beacon may carry; this one refuses anything shorter.
    if (rsnxe_ie_len < 3) {
        return -1;
    }
    rsnxe_capa = rsnxe_ie[2];
    if (pwe == 1 && !(rsnxe_capa & BIT(WLAN_RSNX_CAPAB_SAE_H2E))) {
        return -1;
    }
    data->rsnxe_capa = rsnxe_capa;
    return 0;
}

static int parse_rsn(const uint8_t *rsn_ie, size_t rsn_ie_len,
                     struct radio_wpa_ie_data *data) {
    const struct rsn_ie_hdr *hdr;
    const uint8_t *pos;
    int left;
    int i, count;

    clear(data);
    data->proto = WPA_PROTO_RSN;
    data->pairwise_cipher = WPA_CIPHER_CCMP;
    data->group_cipher = WPA_CIPHER_CCMP;
    data->key_mgmt = WPA_KEY_MGMT_IEEE8021X;
    data->capabilities = 0;
    data->pmkid = NULL;
    data->num_pmkid = 0;
    data->mgmt_group_cipher = WPA_CIPHER_AES_128_CMAC;

    if (rsn_ie_len == 0) {
        /* No RSN IE - fail silently */
        return -1;
    }
    if (rsn_ie_len < sizeof(struct rsn_ie_hdr)) {
        return -1;
    }

    hdr = (const struct rsn_ie_hdr *)rsn_ie;

    if (hdr->elem_id != WLAN_EID_RSN || hdr->len != rsn_ie_len - 2 ||
        WPA_GET_LE16(hdr->version) != RSN_VERSION) {
        return -2;
    }

    pos = (const uint8_t *)(hdr + 1);
    left = (int)(rsn_ie_len - sizeof(*hdr));

    if (left >= RSN_SELECTOR_LEN) {
        data->group_cipher = rsn_selector_to_bitfield(pos);
        pos += RSN_SELECTOR_LEN;
        left -= RSN_SELECTOR_LEN;
    } else if (left > 0) {
        return -3;
    }

    if (left >= 2) {
        data->pairwise_cipher = 0;
        count = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
        if (count == 0 || left < count * RSN_SELECTOR_LEN) {
            return -4;
        }
        for (i = 0; i < count; i++) {
            data->pairwise_cipher |= rsn_selector_to_bitfield(pos);
            pos += RSN_SELECTOR_LEN;
            left -= RSN_SELECTOR_LEN;
        }
    } else if (left == 1) {
        return -5;
    }

    if (left >= 2) {
        data->key_mgmt = 0;
        count = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
        if (count == 0 || left < count * RSN_SELECTOR_LEN) {
            return -6;
        }
        for (i = 0; i < count; i++) {
            data->key_mgmt |= rsn_key_mgmt_to_bitfield(pos);
            pos += RSN_SELECTOR_LEN;
            left -= RSN_SELECTOR_LEN;
        }
    } else if (left == 1) {
        return -7;
    }

    if (left >= 2) {
        data->capabilities = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
    }

    if (left >= 2) {
        uint16_t num_pmkid = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
        if (num_pmkid > (unsigned int)left / PMKID_LEN) {
            data->num_pmkid = 0;
            return -9;
        } else {
            data->num_pmkid = num_pmkid;
            data->pmkid = pos;
            pos += data->num_pmkid * PMKID_LEN;
            left -= (int)(data->num_pmkid * PMKID_LEN);
        }
    }

    if (left >= 4) {
        data->mgmt_group_cipher = rsn_selector_to_bitfield(pos);
        if (!wpa_cipher_valid_mgmt_group(data->mgmt_group_cipher)) {
            return -10;
        }
        pos += RSN_SELECTOR_LEN;
        left -= RSN_SELECTOR_LEN;
    }

    /* Trailing bytes are ignored. */
    return 0;
}

static int parse_wpa(const uint8_t *wpa_ie, size_t wpa_ie_len,
                     struct radio_wpa_ie_data *data) {
    const struct wpa_ie_hdr *hdr;
    const uint8_t *pos;
    int left;
    int i, count;

    clear(data);
    data->proto = WPA_PROTO_WPA;
    data->pairwise_cipher = WPA_CIPHER_TKIP;
    data->group_cipher = WPA_CIPHER_TKIP;
    data->key_mgmt = WPA_KEY_MGMT_IEEE8021X;
    data->capabilities = 0;
    data->pmkid = NULL;
    data->num_pmkid = 0;
    data->mgmt_group_cipher = 0;

    if (wpa_ie_len == 0) {
        /* No WPA IE - fail silently */
        return -1;
    }
    if (wpa_ie_len < sizeof(struct wpa_ie_hdr)) {
        return -1;
    }

    hdr = (const struct wpa_ie_hdr *)wpa_ie;

    if (hdr->elem_id != WLAN_EID_VENDOR_SPECIFIC || hdr->len != wpa_ie_len - 2 ||
        RSN_SELECTOR_GET(hdr->oui) != WPA_OUI_TYPE ||
        WPA_GET_LE16(hdr->version) != WPA_VERSION) {
        return -2;
    }

    pos = (const uint8_t *)(hdr + 1);
    left = (int)(wpa_ie_len - sizeof(*hdr));

    if (left >= WPA_SELECTOR_LEN) {
        data->group_cipher = wpa_selector_to_bitfield(pos);
        pos += WPA_SELECTOR_LEN;
        left -= WPA_SELECTOR_LEN;
    } else if (left > 0) {
        return -3;
    }

    if (left >= 2) {
        data->pairwise_cipher = 0;
        count = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
        if (count == 0 || left < count * WPA_SELECTOR_LEN) {
            return -4;
        }
        for (i = 0; i < count; i++) {
            data->pairwise_cipher |= wpa_selector_to_bitfield(pos);
            pos += WPA_SELECTOR_LEN;
            left -= WPA_SELECTOR_LEN;
        }
    } else if (left == 1) {
        return -5;
    }

    if (left >= 2) {
        data->key_mgmt = 0;
        count = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
        if (count == 0 || left < count * WPA_SELECTOR_LEN) {
            return -6;
        }
        for (i = 0; i < count; i++) {
            data->key_mgmt |= wpa_key_mgmt_to_bitfield(pos);
            pos += WPA_SELECTOR_LEN;
            left -= WPA_SELECTOR_LEN;
        }
    } else if (left == 1) {
        return -7;
    }

    if (left >= 2) {
        data->capabilities = WPA_GET_LE16(pos);
        pos += 2;
        left -= 2;
    }

    /* Trailing bytes are ignored. */
    return 0;
}

int radio_wpa_parse_wpa_ie(const uint8_t *wpa_ie, size_t wpa_ie_len,
                           struct radio_wpa_ie_data *data) {
    if (wpa_ie_len >= 1 && wpa_ie[0] == WLAN_EID_RSN) {
        return parse_rsn(wpa_ie, wpa_ie_len, data);
    } else if (wpa_ie_len >= 1 && wpa_ie[0] == WLAN_EID_RSNX) {
        return parse_rsnxe(wpa_ie, wpa_ie_len, data);
    } else if (wpa_ie_len >= 1 && wpa_ie[0] == WLAN_EID_WAPI) {
        return 0;
    }
    return parse_wpa(wpa_ie, wpa_ie_len, data);
}

static int cipher_to_public(unsigned cipher) {
    switch (cipher) {
    case WPA_CIPHER_NONE:
        return WIFI_CIPHER_TYPE_NONE;
    case WPA_CIPHER_WEP40:
        return WIFI_CIPHER_TYPE_WEP40;
    case WPA_CIPHER_WEP104:
        return WIFI_CIPHER_TYPE_WEP104;
    case WPA_CIPHER_TKIP:
        return WIFI_CIPHER_TYPE_TKIP;
    case WPA_CIPHER_CCMP:
        return WIFI_CIPHER_TYPE_CCMP;
    case WPA_CIPHER_CCMP | WPA_CIPHER_TKIP:
        return WIFI_CIPHER_TYPE_TKIP_CCMP;
    case WPA_CIPHER_AES_128_CMAC:
        return WIFI_CIPHER_TYPE_AES_CMAC128;
    case WPA_CIPHER_SMS4:
        return WIFI_CIPHER_TYPE_SMS4;
    case WPA_CIPHER_GCMP:
        return WIFI_CIPHER_TYPE_GCMP;
    case WPA_CIPHER_GCMP_256:
        return WIFI_CIPHER_TYPE_GCMP256;
    default:
        return WIFI_CIPHER_TYPE_UNKNOWN;
    }
}

// The entry the library calls through the table: ESP-IDF's wrapper copies the
// parse into the library's `wifi_wpa_ie_t`, the ciphers mapped to the public
// types. ESP-IDF leaves its `ie` unwritten when the IE is a WAPI one, and
// copies it all the same; here it is zero.
int radio_wpa_parse_wpa_ie_wrapper(const uint8_t *wpa_ie, size_t wpa_ie_len,
                                   struct radio_wifi_wpa_ie *data) {
    struct radio_wpa_ie_data ie;
    clear(&ie);
    int ret = radio_wpa_parse_wpa_ie(wpa_ie, wpa_ie_len, &ie);
    data->proto = ie.proto;
    data->pairwise_cipher = cipher_to_public((unsigned)ie.pairwise_cipher);
    data->group_cipher = cipher_to_public((unsigned)ie.group_cipher);
    data->key_mgmt = ie.key_mgmt;
    data->capabilities = ie.capabilities;
    data->num_pmkid = ie.num_pmkid;
    data->pmkid = ie.pmkid;
    data->mgmt_group_cipher = cipher_to_public((unsigned)ie.mgmt_group_cipher);
    data->rsnxe_capa = ie.rsnxe_capa;
    return ret;
}
