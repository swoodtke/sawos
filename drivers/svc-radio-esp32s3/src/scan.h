// The scan's results as the radio prints them: the Wi-Fi library's AP record
// laid out for the S3, the names of its authentication modes and the line a
// network is printed as. None of it calls a library, so the gate runs it.

#ifndef RADIO_SCAN_H
#define RADIO_SCAN_H

#include <stddef.h>
#include <stdint.h>

#include "platform.h"

// `wifi_ap_record_t` as ESP-IDF v5.4.1 lays it out for the S3
// (components/esp_wifi/include/esp_wifi_types_generic.h:307-336): the enums are
// words, the bit field a word, and the country, the HE record (a bit field
// byte and a byte) and the bandwidth follow it.
struct radio_ap_record {
    uint8_t bssid[6];
    uint8_t ssid[33];
    uint8_t primary;
    uint32_t second;
    int8_t rssi;
    uint32_t authmode;
    uint32_t pairwise_cipher;
    uint32_t group_cipher;
    uint32_t ant;
    uint32_t flags;
    struct radio_country country;
    uint8_t he_ap[2];
    uint32_t bandwidth;
    uint8_t vht_ch_freq1;
    uint8_t vht_ch_freq2;
};

_Static_assert(offsetof(struct radio_ap_record, ssid) == 6,
               "wifi_ap_record_t's ssid is at 6");
_Static_assert(offsetof(struct radio_ap_record, primary) == 39,
               "wifi_ap_record_t's primary is at 39");
_Static_assert(offsetof(struct radio_ap_record, rssi) == 44,
               "wifi_ap_record_t's rssi is at 44");
_Static_assert(offsetof(struct radio_ap_record, authmode) == 48,
               "wifi_ap_record_t's authmode is at 48");
_Static_assert(offsetof(struct radio_ap_record, flags) == 64,
               "wifi_ap_record_t's bit field is at 64");
_Static_assert(offsetof(struct radio_ap_record, country) == 68,
               "wifi_ap_record_t's country is at 68");
_Static_assert(offsetof(struct radio_ap_record, bandwidth) == 84,
               "wifi_ap_record_t's bandwidth is at 84");
_Static_assert(sizeof(struct radio_ap_record) == 92,
               "wifi_ap_record_t is 92 bytes on the S3");

// The length of an SSID's field in a record, with its terminating byte.
#define RADIO_SSID_FIELD 33u

// `wifi_auth_mode_t`'s name without its `WIFI_AUTH_` (esp_wifi_types_generic.
// h:81-100), or `UNKNOWN` for a value the library has not been given.
const char *radio_scan_auth_name(uint32_t authmode);

// Write the SSID in `ssid` (up to its first 0 byte, or `max` bytes) to `out`,
// at most `cap - 1` characters and a 0, as ASCII: a byte outside 0x20 to 0x7e
// is `\xNN`, with its two digits in lower case. Answers the length the whole
// escape has, as `snprintf` does.
uint32_t radio_scan_escape_ssid(char *out, uint32_t cap, const uint8_t *ssid,
                                uint32_t max);

// Write a network's line, without a newline and into at most `cap - 1`
// characters:
//   radio: B4 network: ssid="NAME" channel=N rssi=-N auth=NAME bssid=xx:..
// Answers the length written (a line that does not fit is cut).
uint32_t radio_scan_format(char *out, uint32_t cap,
                           const struct radio_ap_record *record);

#endif
