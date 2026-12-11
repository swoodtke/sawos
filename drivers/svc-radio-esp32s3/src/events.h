// The Wi-Fi library's events, as the adapter takes them: a bounded queue the
// library's `_event_post` appends to and the radio's main thread drains.
//
// ESP-IDF's `esp_event_post` (components/esp_event/esp_event.c) copies the
// event's data and hands it to the event loop's task; the radio has no event
// loop, so the table's entry copies the id and the data into a ring of
// `RADIO_EVENT_QUEUE` records and never waits, whatever `ticks_to_wait` says:
// the post is legal inside a section, from a task or from an interrupt thread.
// A post that finds the queue full is counted (`radio_event_dropped`) and
// answers `ESP_ERR_TIMEOUT`, the code the loop's full queue gives a post that
// is told not to wait, and the report says how many were lost. Data past
// `RADIO_EVENT_DATA` bytes is cut and counted (`radio_event_truncated`).

#ifndef RADIO_EVENTS_H
#define RADIO_EVENTS_H

#include <stddef.h>
#include <stdint.h>

#define RADIO_EVENT_QUEUE 16u
#define RADIO_EVENT_DATA 64u

// `ESP_OK` and `ESP_ERR_TIMEOUT` (esp_err.h).
#define RADIO_ESP_OK 0
#define RADIO_ESP_ERR_TIMEOUT 0x107

// `wifi_event_t` (esp_wifi_types_generic.h:964-1026): the ids the radio names.
#define RADIO_WIFI_EVENT_SCAN_DONE 1
#define RADIO_WIFI_EVENT_STA_START 2
#define RADIO_WIFI_EVENT_STA_STOP 3
#define RADIO_WIFI_EVENT_STA_CONNECTED 4
#define RADIO_WIFI_EVENT_STA_DISCONNECTED 5
#define RADIO_WIFI_EVENT_STA_AUTHMODE_CHANGE 6
#define RADIO_WIFI_EVENT_MAX 46

struct radio_event {
    // The library's base string was "WIFI_EVENT": the id is a `wifi_event_t`.
    uint32_t wifi;
    int32_t id;
    // The bytes of data the library gave, and the first `kept` of them.
    uint32_t size;
    uint32_t kept;
    uint8_t data[RADIO_EVENT_DATA];
};

// Forget every event and count, and make the semaphore `radio_event_wait`
// parks on (once). A drain that never waits needs no init.
void radio_event_init(void);

// Wi-Fi's `_event_post(base, id, data, size, ticks)`.
int32_t radio_wifi_event_post(const char *base, int32_t id, void *data,
                              size_t size, uint32_t ticks);

// Have `notify` called, on the posting thread and outside the queue's section,
// after each `WIFI_EVENT_SCAN_DONE`, `WIFI_EVENT_STA_CONNECTED` and
// `WIFI_EVENT_STA_DISCONNECTED` is queued (NULL for none). The radio's serving
// loop parks on a kernel object, not on the drain's semaphore, and this is how
// a scan's end and a join's outcome reach it.
void radio_event_set_notify(void (*notify)(void));

// Take the oldest event: 1 and `*out` written, or 0 when none is waiting.
int radio_event_take(struct radio_event *out);

// The same, parked until one is posted or `timeout_ns` has passed (0 polls,
// `RADIO_FOREVER` waits without end). A thread that may park only.
int radio_event_wait(struct radio_event *out, uint64_t timeout_ns);

// The `i`th event waiting, oldest first, left in the queue: 1, or 0 when there
// are not that many.
int radio_event_peek(uint32_t i, struct radio_event *out);

// The events waiting, posted since `radio_event_init`, dropped for want of
// room, and posted with more data than a record holds.
uint32_t radio_event_pending(void);
uint32_t radio_event_posted(void);
uint32_t radio_event_dropped(void);
uint32_t radio_event_truncated(void);

// A name for the log: `WIFI_EVENT_SCAN_DONE` for a Wi-Fi event, `?` for an id
// the library has not been given, and `OTHER_EVENT` for another base.
const char *radio_event_name(const struct radio_event *event);

// `WIFI_EVENT_SCAN_DONE`'s data, `wifi_event_sta_scan_done_t`: a word of
// status (0 is success), the number of results and the scan's number
// (esp_wifi_types_generic.h:1036-1040). 1 and the two written when `event` is
// a Wi-Fi scan-done event that kept those five bytes, else 0.
int radio_event_scan_done(const struct radio_event *event, uint32_t *status,
                          uint32_t *number);

// `WIFI_EVENT_STA_CONNECTED`'s data, `wifi_event_sta_connected_t`: the SSID
// and its length, the BSSID and the channel (esp_wifi_types_generic.h:
// 1052-1060). 1 and the BSSID (6 bytes) and the channel written when `event`
// is a Wi-Fi connected event that kept its data through the channel, else 0.
int radio_event_sta_connected(const struct radio_event *event, uint8_t *bssid,
                              uint8_t *channel);

// `WIFI_EVENT_STA_DISCONNECTED`'s data, `wifi_event_sta_disconnected_t`
// (esp_wifi_types_generic.h:1063-1069): 1 and the reason code written when
// `event` is a Wi-Fi disconnected event that kept its data through the reason,
// else 0.
int radio_event_sta_disconnected(const struct radio_event *event,
                                 uint32_t *reason);

// Write one line for `event`: its name, id, size and, up to eight bytes, its
// data in hex. The data of the events that name a network (connected,
// disconnected and the authentication mode's change, which begin with the
// SSID) is left out: a line never carries a network's name or address.
void radio_event_log(const struct radio_event *event);

// Log the counts: `radio: events: posted N, dropped N, truncated N`.
void radio_event_report(void);

#endif
