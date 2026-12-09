// The scan's results as lines (scan.h).

#include <stddef.h>
#include <stdint.h>

#include "format.h"
#include "scan.h"

// `WIFI_AUTH_*` in order (esp_wifi_types_generic.h:81-100). The enum's
// `WIFI_AUTH_ENTERPRISE` and `WIFI_AUTH_WPA2_ENTERPRISE` are one value, 5.
static const char *const auth_names[] = {
    "OPEN",
    "WEP",
    "WPA_PSK",
    "WPA2_PSK",
    "WPA_WPA2_PSK",
    "WPA2_ENTERPRISE",
    "WPA3_PSK",
    "WPA2_WPA3_PSK",
    "WAPI_PSK",
    "OWE",
    "WPA3_ENT_192",
    "WPA3_EXT_PSK",
    "WPA3_EXT_PSK_MIXED_MODE",
    "DPP",
    "WPA3_ENTERPRISE",
    "WPA2_WPA3_ENTERPRISE",
};

const char *radio_scan_auth_name(uint32_t authmode) {
    if (authmode >= sizeof auth_names / sizeof auth_names[0]) {
        return "UNKNOWN";
    }
    return auth_names[authmode];
}

uint32_t radio_scan_escape_ssid(char *out, uint32_t cap, const uint8_t *ssid,
                                uint32_t max) {
    static const char hex[] = "0123456789abcdef";
    uint32_t length = 0;
    for (uint32_t i = 0; i < max && ssid[i] != 0; i = i + 1) {
        uint8_t byte = ssid[i];
        char piece[4];
        uint32_t n;
        if (byte >= 0x20 && byte <= 0x7e) {
            piece[0] = (char)byte;
            n = 1;
        } else {
            piece[0] = '\\';
            piece[1] = 'x';
            piece[2] = hex[byte >> 4];
            piece[3] = hex[byte & 0xf];
            n = 4;
        }
        for (uint32_t k = 0; k < n; k = k + 1) {
            if (cap != 0 && length < cap - 1) {
                out[length] = piece[k];
            }
            length = length + 1;
        }
    }
    if (cap != 0) {
        out[length < cap ? length : cap - 1] = '\0';
    }
    return length;
}

uint32_t radio_scan_format(char *out, uint32_t cap,
                           const struct radio_ap_record *record) {
    // The escaped SSID is at most four characters a byte.
    char ssid[4 * RADIO_SSID_FIELD + 1];
    radio_scan_escape_ssid(ssid, sizeof ssid, record->ssid, RADIO_SSID_FIELD);
    int n = radio_snprintf(
        out, cap,
        "radio: B4 network: ssid=\"%s\" channel=%u rssi=%d auth=%s "
        "bssid=%02x:%02x:%02x:%02x:%02x:%02x",
        ssid, (uint32_t)record->primary, (int32_t)record->rssi,
        radio_scan_auth_name(record->authmode), (uint32_t)record->bssid[0],
        (uint32_t)record->bssid[1], (uint32_t)record->bssid[2],
        (uint32_t)record->bssid[3], (uint32_t)record->bssid[4],
        (uint32_t)record->bssid[5]);
    if (cap != 0 && (uint32_t)n >= cap) {
        return cap - 1;
    }
    return (uint32_t)n;
}
