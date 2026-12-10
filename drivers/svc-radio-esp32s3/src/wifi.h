// Wi-Fi up as a station, a scan and Wi-Fi down: the glue between an
// application and the libraries, ported from ESP-IDF v5.4.1 as far as the scan
// reaches (`wifi.c` says which function each step is).

#ifndef RADIO_WIFI_H
#define RADIO_WIFI_H

#include <stdint.h>

// `WIFI_MODE_STA` (esp_wifi_types_generic.h:21-28).
#define RADIO_WIFI_MODE_STA 1

// How many networks a scan prints: a scan that finds more says how many it
// left out.
#define RADIO_SCAN_MAX 40u

// `wifi_init_config_t` as `WIFI_INIT_CONFIG_DEFAULT` builds it for the S3 at
// ESP-IDF v5.4.1 (components/esp_wifi/include/esp_wifi.h:96-124, :300-327):
// each field is the Kconfig default of the S3 with Wi-Fi and the Bluetooth
// controller, and the radio's own where `wifi.c` says so.
struct radio_wifi_init_config;
extern const struct radio_wifi_init_config radio_wifi_init_config;

// `esp_wifi_init`'s steps that the radio keeps (wifi.c), then
// `esp_wifi_set_country` with the build's country, `esp_wifi_set_mode(STA)`
// and `esp_wifi_start`. Each step writes a line to the log ring naming the
// call and its answer. 0, or the first answer that was not `ESP_OK` (the
// libraries' own codes; the line says which call).
int radio_wifi_up(void);

// `esp_wifi_scan_start` with the default configuration, not blocking: 0, or
// the library's code.
int radio_wifi_scan_start(void);

// `esp_wifi_scan_get_ap_num` and `esp_wifi_scan_get_ap_records` for at most
// `capacity` records into `records` (`struct radio_ap_record`, scan.h): how
// many networks the scan found in `*found`, how many records it wrote in
// `*written`. 0, or the library's code.
struct radio_ap_record;
int radio_wifi_scan_results(struct radio_ap_record *records, uint32_t capacity,
                            uint32_t *found, uint32_t *written);

// `esp_wifi_stop` and `esp_wifi_deinit`'s steps: 0, or the first code.
int radio_wifi_down(void);

// The radio's scan, board stage B4 (`scanrun.c`): the PHY brought up as stage
// B3 does, Wi-Fi started as a station, one scan with its networks printed,
// Wi-Fi stopped, and what the run measured. 0 when every step ran and no ROM
// word differed, else a code that says which step failed.
int radio_scan_run(void);

// Stage 12 of a run: how much of each heap the libraries and the adapter took,
// and whether a frame buffer came from the frames heap (`scanrun.c`; the served
// run, `serve.c`, ends with it too).
void radio_scan_report_frames(void);

// How long the scan's waits are, in nanoseconds: for the station's start and
// stop events and for the scan's done event (0 keeps a default). A test of the
// scan with a library that never answers shortens them.
void radio_scan_set_waits(uint64_t start_ns, uint64_t scan_ns);

#endif
