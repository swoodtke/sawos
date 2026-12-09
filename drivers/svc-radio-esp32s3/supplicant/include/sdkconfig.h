/*
 * The Kconfig values the supplicant reads, for ESP-IDF v5.4.1 on the ESP32-S3
 * as the radio builds it: a station that joins a WPA2-PSK network.
 *
 * ESP-IDF generates this file from the project's Kconfig; here it is written
 * by hand, and holds only what a unit of the supplicant (or a header it
 * includes) tests, each at the value the radio chooses. A name that is not
 * defined is a Kconfig option that is off, which `#if` reads as 0 and
 * `#ifdef` as absent, as in a generated file. The options the radio turns off
 * are listed in the README of the package ("The supplicant").
 */

#ifndef RADIO_SDKCONFIG_H
#define RADIO_SDKCONFIG_H

#define CONFIG_IDF_TARGET "esp32s3"
#define CONFIG_IDF_TARGET_ESP32S3 1

// The S3's Wi-Fi capabilities (components/soc/esp32s3/include/soc/
// Kconfig.soc_caps.in).
#define CONFIG_SOC_WIFI_SUPPORTED 1
#define CONFIG_SOC_WIFI_GCMP_SUPPORT 1
#define CONFIG_SOC_WIFI_WAPI_SUPPORT 1
#define CONFIG_SOC_WIFI_MESH_SUPPORT 1

#define CONFIG_ESP_WIFI_ENABLED 1

// Off, each by its Kconfig name (components/esp_wifi/Kconfig), with `y`
// being IDF's default where it has one:
//   ESP_WIFI_MBEDTLS_CRYPTO (y)       the supplicant's own src/crypto is
//                                     used and no mbedTLS
//   ESP_WIFI_ENABLE_WPA3_SAE (y)      WPA3-SAE (needs the mbedTLS crypto)
//   ESP_WIFI_ENABLE_SAE_PK (y)        SAE public keys
//   ESP_WIFI_SOFTAP_SAE_SUPPORT (y)   SAE in the soft-AP
//   ESP_WIFI_ENABLE_WPA3_OWE_STA (y)  OWE (needs the mbedTLS crypto)
//   ESP_WIFI_ENTERPRISE_SUPPORT (y)   EAP
//   ESP_WIFI_SOFTAP_SUPPORT (y)       the soft-AP
//   ESP_WIFI_WPS_SOFTAP_REGISTRAR     WPS registrar
//   ESP_WIFI_11KV_SUPPORT, _RRM_, _WNM_, _MBO_  802.11k, v and MBO
//   ESP_WIFI_11R_SUPPORT              802.11r
//   ESP_WIFI_ENABLE_ROAMING_APP (y)   the roaming application
//   ESP_WIFI_DPP_SUPPORT              DPP
//   ESP_WIFI_GCMP_SUPPORT, _GMAC_SUPPORT, _SUITE_B_192  GCMP, GMAC, Suite B
//   ESP_WIFI_WAPI_PSK                 WAPI
//   ESP_WIFI_TESTING_OPTIONS          the supplicant's test hooks
//   ESP_WIFI_DEBUG_PRINT              the supplicant's debug output: its
//                                     `wpa_printf` and hex dumps are empty,
//                                     so nothing of a passphrase or a key can
//                                     reach the log
//   ESP_WIFI_SCAN_CACHE               the supplicant's scan cache

#endif
