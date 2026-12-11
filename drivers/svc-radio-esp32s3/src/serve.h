// The radio served to a network manager (`radiostage` 5): the PHY and Wi-Fi
// are brought up as board stage B4 does, and the radio then answers
// `wlanproto` on its connection (`src/main.saw`, over `drivers/wlanserve`).
// This file is the C half: what the serving thread asks of the libraries and
// the events it takes back. No SSID or BSSID is written to the console.

#ifndef RADIO_SERVE_H
#define RADIO_SERVE_H

#include <stdint.h>

// Bring the radio up as stage B4 does to the station's start (stages 1 to 7),
// with the stall report watching, then stop the report and have the scan's end
// signalled (`radio_serve_signal`). 0 when Wi-Fi is up and serving may begin,
// else a code that says which step failed; `radio_serve_end` is still called.
int radio_serve_begin(void);

// How long Wi-Fi's start and stop events may take, in nanoseconds (0 keeps the
// default). A test of a library that never posts them shortens it.
void radio_serve_set_wait(uint64_t ns);

// `esp_wifi_scan_start` with the default configuration, not blocking: 0, or
// the library's code. The scan's end is a `WIFI_EVENT_SCAN_DONE`.
int radio_serve_scan_start(void);

// Drain the event queue, logging each event by name, and answer 1 when a scan's
// end was among them (once per scan), else 0. A join's outcomes among them are
// kept for `radio_serve_link_event`.
uint32_t radio_serve_poll(void);

// Join a network (`radio_wifi_connect`, wifi.c): the SSID, `auth` as
// `wlanproto`'s `WlanAuth` (0 Open, 2 Wpa2Psk) and the key, which this call
// wipes from `key` and everywhere else it was copied to, whatever the answer.
// 0 when the library took the join, else its code. The outcome is a link event.
int radio_serve_connect(const uint8_t *ssid, uint32_t ssid_len, uint32_t auth,
                        uint8_t *key, uint32_t key_len);

// Leave the network or give up the join: 0, or the library's code.
int radio_serve_disconnect(void);

// The joined network's signal strength in dBm into `*rssi`: 0, or the
// library's code when there is none.
int radio_serve_rssi(int32_t *rssi);

// The oldest join outcome the drain kept, as `RADIO_LINK_EVENT_BYTES` bytes at
// `out`:
//   0      1 for connected (`RADIO_LINK_CONNECTED`), 2 for disconnected
//   1..6   BSSID (connected)
//   7      channel (connected)
//   8      the library's reason code (disconnected)
// 1 for an event written, 0 when there is none.
#define RADIO_LINK_CONNECTED 1u
#define RADIO_LINK_DISCONNECTED 2u
#define RADIO_LINK_EVENT_BYTES 9u
uint32_t radio_serve_link_event(uint8_t *out);

// Read the scan that ended: `esp_wifi_scan_get_ap_records`, into a list the
// accessors below read, and print the count as one line (`radio: B4 scan done:
// N networks`, never a name or an address). 0, or the library's code; on a
// refusal the list is empty and `radio_serve_found` is 0.
int radio_serve_collect(void);

// How many networks the scan found, and how many of them are listed (at most
// `RADIO_SCAN_MAX`).
uint32_t radio_serve_found(void);
uint32_t radio_serve_listed(void);

// A listed network as `RADIO_SERVE_NET_BYTES` bytes at `out`:
//   0..5   BSSID
//   6      primary channel
//   7      RSSI, a signed byte
//   8      `wifi_auth_mode_t`'s value (255 for one past a byte)
//   9      SSID length, at most 32
//   10..41 SSID, zero past its length
// 0 for a network written, 1 for an index past the list.
#define RADIO_SERVE_NET_BYTES 42u
uint32_t radio_serve_net(uint32_t index, uint8_t *out);

// End the run: Wi-Fi stopped, the memory and line reports, the PHY disabled,
// the last lines written. `served` is the serving loop's answer (0 for a
// clean end). The radio's exit code: 0, or what failed.
int radio_serve_end(int served);

// Saw's `radio_serve_signal` (`src/main.saw`): signal the serving thread's
// event that a scan has ended. Defined by the radio's `main`, called through
// the notify hook.
extern void radio_serve_signal(void);

#endif
