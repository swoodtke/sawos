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
    RADIO_ENTRY();
    radio_trace("phy_enable", 0, 0);
    esp_phy_enable(PHY_MODEM_WIFI);
    phy_wifi_enable_set(1);
}

void radio_wifi_phy_disable(void) {
    RADIO_ENTRY();
    radio_trace("phy_disable", 0, 0);
    phy_wifi_enable_set(0);
    esp_phy_disable(PHY_MODEM_WIFI);
}

int32_t radio_wifi_phy_update_country_info(const char *country) {
    RADIO_ENTRY();
    (void)country;
    return 0;
}

void radio_wifi_wifi_reset_mac(void) {
    RADIO_ENTRY();
    radio_wifi_reset_mac_registers();
}

void radio_wifi_wifi_clock_enable(void) {
    RADIO_ENTRY();
    wifi_module_enable();
}

void radio_wifi_wifi_clock_disable(void) {
    RADIO_ENTRY();
    wifi_module_disable();
}

void radio_wifi_wifi_rtc_enable_iso(void) {
    RADIO_ENTRY();
}

void radio_wifi_wifi_rtc_disable_iso(void) {
    RADIO_ENTRY();
}

// ---- The PHY library's log ------------------------------------------------

// The text goes through `radio_lib_printf` (wifi_entries.c), which formats it
// as components/esp_phy/src/lib_printf.c:25-41 does.

int phy_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_lib_printf("phy", format, args);
    va_end(args);
    return n;
}

int rtc_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_lib_printf("rtc", format, args);
    va_end(args);
    return n;
}
