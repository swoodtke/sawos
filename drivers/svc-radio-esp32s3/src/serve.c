// The radio served to a network manager (serve.h): the C half of the loop in
// `main.saw`.
//
// The stages are `scanrun.c`'s, under board stage B4's name:
//    7  Wi-Fi started as a station
//    8  serving `wlanproto` (the loop in `main.saw`)
//    9  Wi-Fi stopped
//   10  the arenas' high-water marks and the longest sections
//   11  the interrupt lines' latency records
//   12  the frames heap
//   13  the PHY disabled
//
// The serving thread takes the events: `radio_serve_poll` drains the queue
// when a scan's end or a join's outcome signals it. Nothing here prints a
// network's name or address, or a key; a scan's line is a count and a join's
// are its channel and its reason code.

#include <stddef.h>
#include <stdint.h>

#include "adapter.h"
#include "bringup.h"
#include "events.h"
#include "memory.h"
#include "phy.h"
#include "radio.h"
#include "rtos.h"
#include "scan.h"
#include "serve.h"
#include "watchdog.h"
#include "wifi.h"

#define BOARD "B4"

// How long Wi-Fi's start and stop events may take, and how often the wait for
// them writes the libraries' lines out.
#define EVENT_WAIT_DEFAULT_NS 10000000000ull
#define LOOK_NS 100000000ull

static uint64_t event_wait_ns = EVENT_WAIT_DEFAULT_NS;

void radio_serve_set_wait(uint64_t ns) {
    event_wait_ns = ns != 0 ? ns : EVENT_WAIT_DEFAULT_NS;
}

// The events the stages wait for, counted by the thread that drains.
static uint32_t sta_start;
static uint32_t sta_stop;
static uint32_t scan_done;
static uint32_t scan_status;
static uint32_t scan_number;
static uint32_t dropped_told;
static uint32_t differ;
static int up;

// The scan's list, packed as the accessors give it.
struct net {
    uint8_t bssid[6];
    uint8_t channel;
    int8_t rssi;
    uint8_t authmode;
    uint8_t ssid_length;
    uint8_t ssid[32];
};

_Static_assert(sizeof(struct net) == RADIO_SERVE_NET_BYTES,
               "a listed network is RADIO_SERVE_NET_BYTES bytes");

static struct net nets[RADIO_SCAN_MAX];
static uint32_t found;
static uint32_t listed;

// The join's outcomes, in the order the library posted them, until the serving
// thread takes them (`radio_serve_link_event`): a ring of `LINK_QUEUE`. One
// thread drains and one takes, never at once, so it needs no section. A full
// ring loses the newest and says so.
#define LINK_QUEUE 8u

struct link_event {
    uint8_t kind;
    uint8_t bssid[6];
    uint8_t channel;
    uint8_t reason;
};

static struct link_event link_ring[LINK_QUEUE];
static uint32_t link_head;
static uint32_t link_tail;

static void link_push(const struct link_event *event) {
    if (link_head - link_tail == LINK_QUEUE) {
        radio_logf("radio: wlan: a join's event was lost, the ring is full");
        return;
    }
    link_ring[link_head % LINK_QUEUE] = *event;
    link_head = link_head + 1;
}

static void note(const struct radio_event *event) {
    if (!event->wifi) {
        return;
    }
    if (event->id == RADIO_WIFI_EVENT_STA_START) {
        sta_start = sta_start + 1;
    } else if (event->id == RADIO_WIFI_EVENT_STA_STOP) {
        sta_stop = sta_stop + 1;
    } else if (event->id == RADIO_WIFI_EVENT_SCAN_DONE) {
        scan_done = scan_done + 1;
        radio_event_scan_done(event, &scan_status, &scan_number);
    } else if (event->id == RADIO_WIFI_EVENT_STA_CONNECTED) {
        struct link_event joined = {.kind = RADIO_LINK_CONNECTED};
        if (radio_event_sta_connected(event, joined.bssid, &joined.channel)) {
            radio_logf("radio: wlan connected channel %u",
                       (uint32_t)joined.channel);
            link_push(&joined);
        }
    } else if (event->id == RADIO_WIFI_EVENT_STA_DISCONNECTED) {
        struct link_event left = {.kind = RADIO_LINK_DISCONNECTED};
        uint32_t reason;
        if (radio_event_sta_disconnected(event, &reason)) {
            // The wire's reason is a byte; the library's codes are 1 to 212.
            left.reason = (uint8_t)reason;
            radio_logf("radio: wlan disconnected reason %u", reason);
            link_push(&left);
        }
    }
}

static void drain(void) {
    struct radio_event event;
    while (radio_event_take(&event)) {
        radio_event_log(&event);
        note(&event);
    }
    uint32_t lost = radio_event_dropped();
    if (lost != dropped_told) {
        dropped_told = lost;
        radio_logf("radio: event queue was full: %u events lost so far", lost);
    }
    radio_log_drain();
}

// Wait until `*count` is non-zero or `timeout_ns` has passed: 1 when it is.
static int wait_for(const uint32_t *count, uint64_t timeout_ns) {
    uint64_t end = radio_now_ns() + timeout_ns;
    for (;;) {
        drain();
        // The wait has a limit of its own, so it is not a stall.
        radio_progress("waiting for an event");
        if (*count != 0) {
            return 1;
        }
        uint64_t now = radio_now_ns();
        if (now >= end) {
            return 0;
        }
        struct radio_event event;
        uint64_t left = end - now;
        if (radio_event_wait(&event, left < LOOK_NS ? left : LOOK_NS)) {
            radio_event_log(&event);
            note(&event);
        }
    }
}

// The scan's end and a join's outcome reach the serving thread through Saw's
// event.
static void notify(void) {
    radio_serve_signal();
}

int radio_serve_begin(void) {
    differ = radio_bringup_begin(BOARD, "wlan");
    radio_event_init();
    sta_start = 0;
    sta_stop = 0;
    scan_done = 0;
    dropped_told = 0;
    found = 0;
    listed = 0;
    link_head = 0;
    link_tail = 0;
    up = 0;

    radio_watchdog_start();
    radio_stage(BOARD, 7, "Wi-Fi started as a station");
    int code = radio_wifi_up();
    if (code != 0) {
        radio_say("radio: B4: Wi-Fi did not start: 0x%x", (uint32_t)code);
        return 2;
    }
    up = 1;
    if (!wait_for(&sta_start, event_wait_ns)) {
        radio_say("radio: B4: no station start event in %u ms",
                  (uint32_t)(event_wait_ns / 1000000ull));
        return 3;
    }
    radio_say("radio: B4: the station started");
    // The loop waits for a manager for as long as there is one, which the
    // report would read as a stall.
    radio_watchdog_stop();
    radio_event_set_notify(notify);
    radio_stage(BOARD, 8, "serving wlanproto");
    return 0;
}

int radio_serve_scan_start(void) {
    scan_done = 0;
    return radio_wifi_scan_start();
}

int radio_serve_connect(const uint8_t *ssid, uint32_t ssid_len, uint32_t auth,
                       uint8_t *key, uint32_t key_len) {
    return radio_wifi_connect(ssid, ssid_len, auth, key, key_len);
}

int radio_serve_disconnect(void) {
    return radio_wifi_disconnect();
}

int radio_serve_rssi(int32_t *rssi) {
    int8_t dbm = 0;
    int code = radio_wifi_sta_rssi(&dbm);
    if (code == 0) {
        *rssi = dbm;
    }
    return code;
}

uint32_t radio_serve_link_event(uint8_t *out) {
    if (link_head == link_tail) {
        return 0;
    }
    const struct link_event *event = &link_ring[link_tail % LINK_QUEUE];
    out[0] = event->kind;
    for (uint32_t i = 0; i < 6; i = i + 1) {
        out[1 + i] = event->bssid[i];
    }
    out[7] = event->channel;
    out[8] = event->reason;
    link_tail = link_tail + 1;
    return 1;
}

uint32_t radio_serve_poll(void) {
    drain();
    if (scan_done == 0) {
        return 0;
    }
    scan_done = 0;
    return 1;
}

int radio_serve_collect(void) {
    found = 0;
    listed = 0;
    radio_say("radio: B4: scan ended, status %u, %u results announced",
              scan_status, scan_number);
    struct radio_ap_record *records =
        radio_malloc_internal(RADIO_SCAN_MAX * sizeof(struct radio_ap_record));
    if (records == NULL) {
        radio_say("radio: B4: no memory for %u scan records", RADIO_SCAN_MAX);
        return 2;
    }
    uint32_t total = 0;
    uint32_t written = 0;
    int code = radio_wifi_scan_results(records, RADIO_SCAN_MAX, &total, &written);
    if (code != 0) {
        radio_say("radio: B4: the scan's results were refused: 0x%x",
                  (uint32_t)code);
        radio_free(records);
        return code;
    }
    for (uint32_t i = 0; i < written; i = i + 1) {
        const struct radio_ap_record *r = &records[i];
        struct net *n = &nets[i];
        for (uint32_t k = 0; k < 6; k = k + 1) {
            n->bssid[k] = r->bssid[k];
        }
        n->channel = r->primary;
        n->rssi = r->rssi;
        n->authmode = r->authmode > 255u ? 255u : (uint8_t)r->authmode;
        uint32_t length = 0;
        while (length < sizeof n->ssid && r->ssid[length] != 0) {
            n->ssid[length] = r->ssid[length];
            length = length + 1;
        }
        n->ssid_length = (uint8_t)length;
        for (uint32_t k = length; k < sizeof n->ssid; k = k + 1) {
            n->ssid[k] = 0;
        }
    }
    radio_free(records);
    found = total;
    listed = written;
    if (written < total) {
        radio_say("radio: B4: %u networks were not listed", total - written);
    }
    radio_say("radio: B4 scan done: %u networks", total);
    return 0;
}

uint32_t radio_serve_found(void) {
    return found;
}

uint32_t radio_serve_listed(void) {
    return listed;
}

uint32_t radio_serve_net(uint32_t index, uint8_t *out) {
    if (index >= listed) {
        return 1;
    }
    const uint8_t *from = (const uint8_t *)&nets[index];
    for (uint32_t i = 0; i < RADIO_SERVE_NET_BYTES; i = i + 1) {
        out[i] = from[i];
    }
    return 0;
}

int radio_serve_end(int served) {
    radio_event_set_notify(NULL);
    radio_watchdog_start();
    int result = served;
    radio_stage(BOARD, 9, "Wi-Fi stopped");
    if (up != 0) {
        int down = radio_wifi_down();
        if (down != 0) {
            radio_say("radio: B4: Wi-Fi did not stop: 0x%x", (uint32_t)down);
            result = result == 0 ? 5 : result;
        }
        if (down == 0 && !wait_for(&sta_stop, event_wait_ns)) {
            radio_say("radio: B4: no station stop event");
        }
    }
    drain();
    radio_event_report();
    radio_log_drain();

    uint32_t next = radio_bringup_report(BOARD, 10);
    radio_scan_report_frames();
    radio_stage(BOARD, next + 1, "the PHY disabled");
    // The PHY's modem flag is a flag, not a count (phy.c): Wi-Fi's stop
    // cleared it and closed the PHY unless it never started.
    if (phy_get_modem_flag() != 0) {
        radio_wifi_phy_disable();
    } else {
        radio_say("radio: phy was closed by Wi-Fi's stop");
    }
    radio_guard_report();
    radio_say("radio: B4: done, %u rom words differ, result %u", differ,
              (uint32_t)result);
    radio_watchdog_stop();
    radio_log_finish();
    return result != 0 ? result : (differ == 0 ? 0 : 1);
}
