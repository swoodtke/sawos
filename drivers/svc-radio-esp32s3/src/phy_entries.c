/*
 * SPDX-FileCopyrightText: 2015-2024 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */

// The Wi-Fi table's entries for the PHY, the modem's clock and reset, and the
// PHY library's print hooks.
//
// The entries are ESP-IDF v5.4.1's wrappers in components/esp_wifi/esp32s3/
// esp_adapter.c, over the ported code (phy.c, clock.c):
//   `_phy_enable`/`_phy_disable`      :614-624 (`esp_phy_enable_wrapper`)
//   `_phy_update_country_info`        :681 (`esp_phy_update_country_info`,
//                                     which with one init data for every
//                                     country has nothing to do:
//                                     components/esp_phy/src/phy_init.c:1141,
//                                     :1171)
//   `_wifi_reset_mac`                 :378-381 (`periph_module_reset`)
//   `_wifi_clock_enable`/`_disable`   :397-405
//   `_wifi_rtc_enable_iso`/`_disable_iso`  :383-395: with `CONFIG_MAC_BB_PD`
//                                     off they do nothing
//
// The print hooks are components/esp_phy/src/lib_printf.c:23-62.

#include <stddef.h>
#include <stdint.h>

#include "adapter.h"
#include "format.h"
#include "phy.h"
#include "rtos.h"

void radio_wifi_phy_enable(void) {
    esp_phy_enable(PHY_MODEM_WIFI);
    phy_wifi_enable_set(1);
}

void radio_wifi_phy_disable(void) {
    phy_wifi_enable_set(0);
    esp_phy_disable(PHY_MODEM_WIFI);
}

int32_t radio_wifi_phy_update_country_info(const char *country) {
    (void)country;
    return 0;
}

void radio_wifi_wifi_reset_mac(void) {
    radio_wifi_reset_mac_registers();
}

void radio_wifi_wifi_clock_enable(void) {
    wifi_module_enable();
}

void radio_wifi_wifi_clock_disable(void) {
    wifi_module_disable();
}

void radio_wifi_wifi_rtc_enable_iso(void) {
}

void radio_wifi_wifi_rtc_disable_iso(void) {
}

// ---- The PHY library's log ------------------------------------------------

// The library's text, formatted into the 79 characters ESP-IDF gives it
// (`VPRINTF_STACK_BUFFER_SIZE` less one), cut of its trailing newlines,
// carriage returns and spaces, and logged behind `tag` when something other
// than a single character is left (lib_printf.c:25-41, which tests the index
// of the last character, not the length). The ring is drained when it is half
// full and the caller is not in a section, so a long calibration's log is not
// lost to a ring that never gets a turn.
static int lib_printf(const char *tag, const char *format, va_list args) {
    char text[80];
    int len = radio_vsnprintf(text, sizeof text - 1, format, args);
    text[sizeof text - 1] = '\0';
    int kept = len < (int)sizeof text - 1 ? len : (int)sizeof text - 2;
    int i;
    for (i = kept - 1; i >= 0; i = i - 1) {
        if (text[i] != '\n' && text[i] != '\r' && text[i] != ' ') {
            break;
        }
        text[i] = '\0';
    }
    if (i > 0) {
        char line[96];
        int n = radio_snprintf(line, sizeof line, "%s: %s", tag, text);
        radio_log_write(line, (uint32_t)n);
        if (radio_log_pending() > 1024u && !radio_in_section()) {
            radio_log_drain();
        }
    }
    return len;
}

int phy_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = lib_printf("phy", format, args);
    va_end(args);
    return n;
}

int rtc_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = lib_printf("rtc", format, args);
    va_end(args);
    return n;
}
