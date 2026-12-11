// The Wi-Fi library's event queue (events.h).
//
// `_event_post` is ESP-IDF v5.4.1's `esp_event_post_wrapper`
// (components/esp_wifi/esp32s3/esp_adapter.c:350-357), whose post goes to
// `esp_event_post`. The radio's own queue replaces the event loop: a record
// copies the id and the data, a full queue loses the post and counts it.
//
// The queue's state is guarded by the radio's section, which a post may
// already be inside; a post gives the drain's semaphore, which makes no trap
// and does not park (a give is legal in a section, as the libraries' own are).
// A scan-done, connected or disconnected event also calls the hook
// `radio_event_set_notify` set, outside the section, after the event is
// queued.

#include <stddef.h>
#include <stdint.h>

#include "events.h"
#include "format.h"
#include "rtos.h"

// `WIFI_EVENT_*` in id order (esp_wifi_types_generic.h:964-1026).
static const char *const names[RADIO_WIFI_EVENT_MAX] = {
    "WIFI_EVENT_WIFI_READY",
    "WIFI_EVENT_SCAN_DONE",
    "WIFI_EVENT_STA_START",
    "WIFI_EVENT_STA_STOP",
    "WIFI_EVENT_STA_CONNECTED",
    "WIFI_EVENT_STA_DISCONNECTED",
    "WIFI_EVENT_STA_AUTHMODE_CHANGE",
    "WIFI_EVENT_STA_WPS_ER_SUCCESS",
    "WIFI_EVENT_STA_WPS_ER_FAILED",
    "WIFI_EVENT_STA_WPS_ER_TIMEOUT",
    "WIFI_EVENT_STA_WPS_ER_PIN",
    "WIFI_EVENT_STA_WPS_ER_PBC_OVERLAP",
    "WIFI_EVENT_AP_START",
    "WIFI_EVENT_AP_STOP",
    "WIFI_EVENT_AP_STACONNECTED",
    "WIFI_EVENT_AP_STADISCONNECTED",
    "WIFI_EVENT_AP_PROBEREQRECVED",
    "WIFI_EVENT_FTM_REPORT",
    "WIFI_EVENT_STA_BSS_RSSI_LOW",
    "WIFI_EVENT_ACTION_TX_STATUS",
    "WIFI_EVENT_ROC_DONE",
    "WIFI_EVENT_STA_BEACON_TIMEOUT",
    "WIFI_EVENT_CONNECTIONLESS_MODULE_WAKE_INTERVAL_START",
    "WIFI_EVENT_AP_WPS_RG_SUCCESS",
    "WIFI_EVENT_AP_WPS_RG_FAILED",
    "WIFI_EVENT_AP_WPS_RG_TIMEOUT",
    "WIFI_EVENT_AP_WPS_RG_PIN",
    "WIFI_EVENT_AP_WPS_RG_PBC_OVERLAP",
    "WIFI_EVENT_ITWT_SETUP",
    "WIFI_EVENT_ITWT_TEARDOWN",
    "WIFI_EVENT_ITWT_PROBE",
    "WIFI_EVENT_ITWT_SUSPEND",
    "WIFI_EVENT_TWT_WAKEUP",
    "WIFI_EVENT_BTWT_SETUP",
    "WIFI_EVENT_BTWT_TEARDOWN",
    "WIFI_EVENT_NAN_STARTED",
    "WIFI_EVENT_NAN_STOPPED",
    "WIFI_EVENT_NAN_SVC_MATCH",
    "WIFI_EVENT_NAN_REPLIED",
    "WIFI_EVENT_NAN_RECEIVE",
    "WIFI_EVENT_NDP_INDICATION",
    "WIFI_EVENT_NDP_CONFIRM",
    "WIFI_EVENT_NDP_TERMINATED",
    "WIFI_EVENT_HOME_CHANNEL_CHANGE",
    "WIFI_EVENT_STA_NEIGHBOR_REP",
    "WIFI_EVENT_AP_WRONG_PASSWORD",
};

static struct radio_event queue[RADIO_EVENT_QUEUE];
static uint32_t head;
static uint32_t tail;
static uint32_t posted;
static uint32_t dropped;
static uint32_t truncated;
static struct radio_sem *wake;
static void (*notify_hook)(void);

void radio_event_set_notify(void (*notify)(void)) {
    radio_cs_enter();
    notify_hook = notify;
    radio_cs_leave();
}

void radio_event_init(void) {
    radio_cs_enter();
    head = 0;
    tail = 0;
    posted = 0;
    dropped = 0;
    truncated = 0;
    radio_cs_leave();
    if (wake == NULL) {
        wake = radio_sem_create(1, 0);
    }
}

static int is_wifi_base(const char *base) {
    static const char want[] = "WIFI_EVENT";
    if (base == NULL) {
        return 0;
    }
    for (uint32_t i = 0; i < sizeof want; i = i + 1) {
        if (base[i] != want[i]) {
            return 0;
        }
        if (want[i] == '\0') {
            break;
        }
    }
    return 1;
}

int32_t radio_wifi_event_post(const char *base, int32_t id, void *data,
                              size_t size, uint32_t ticks) {
    RADIO_ENTRY();
    (void)ticks;
    radio_trace("event_post", (uintptr_t)id, (uint32_t)size);
    radio_cs_enter();
    if (head - tail == RADIO_EVENT_QUEUE) {
        dropped = dropped + 1;
        radio_cs_leave();
        return RADIO_ESP_ERR_TIMEOUT;
    }
    struct radio_event *event = &queue[head % RADIO_EVENT_QUEUE];
    event->wifi = (uint32_t)is_wifi_base(base);
    event->id = id;
    event->size = (uint32_t)size;
    uint32_t kept = data == NULL ? 0 : (uint32_t)size;
    if (kept > RADIO_EVENT_DATA) {
        kept = RADIO_EVENT_DATA;
        truncated = truncated + 1;
    }
    event->kept = kept;
    for (uint32_t i = 0; i < kept; i = i + 1) {
        event->data[i] = ((const uint8_t *)data)[i];
    }
    head = head + 1;
    posted = posted + 1;
    struct radio_sem *sem = wake;
    int notifies = event->wifi && (id == RADIO_WIFI_EVENT_SCAN_DONE ||
                                   id == RADIO_WIFI_EVENT_STA_CONNECTED ||
                                   id == RADIO_WIFI_EVENT_STA_DISCONNECTED);
    void (*notify)(void) = notifies ? notify_hook : NULL;
    radio_cs_leave();
    if (sem != NULL) {
        radio_sem_give(sem);
    }
    if (notify != NULL) {
        notify();
    }
    return RADIO_ESP_OK;
}

int radio_event_take(struct radio_event *out) {
    radio_cs_enter();
    if (head == tail) {
        radio_cs_leave();
        return 0;
    }
    *out = queue[tail % RADIO_EVENT_QUEUE];
    tail = tail + 1;
    radio_cs_leave();
    return 1;
}

int radio_event_peek(uint32_t i, struct radio_event *out) {
    radio_cs_enter();
    if (i >= head - tail) {
        radio_cs_leave();
        return 0;
    }
    *out = queue[(tail + i) % RADIO_EVENT_QUEUE];
    radio_cs_leave();
    return 1;
}

int radio_event_wait(struct radio_event *out, uint64_t timeout_ns) {
    uint64_t deadline = timeout_ns == RADIO_FOREVER
                            ? RADIO_FOREVER
                            : radio_now_ns() + timeout_ns;
    for (;;) {
        if (radio_event_take(out)) {
            return 1;
        }
        uint64_t left = RADIO_FOREVER;
        if (deadline != RADIO_FOREVER) {
            uint64_t now = radio_now_ns();
            if (now >= deadline) {
                return 0;
            }
            left = deadline - now;
        }
        if (wake == NULL) {
            // No semaphore: a wait that cannot park is a poll.
            return 0;
        }
        radio_sem_take(wake, left);
    }
}

uint32_t radio_event_pending(void) {
    radio_cs_enter();
    uint32_t n = head - tail;
    radio_cs_leave();
    return n;
}

uint32_t radio_event_posted(void) {
    radio_cs_enter();
    uint32_t n = posted;
    radio_cs_leave();
    return n;
}

uint32_t radio_event_dropped(void) {
    radio_cs_enter();
    uint32_t n = dropped;
    radio_cs_leave();
    return n;
}

uint32_t radio_event_truncated(void) {
    radio_cs_enter();
    uint32_t n = truncated;
    radio_cs_leave();
    return n;
}

const char *radio_event_name(const struct radio_event *event) {
    if (!event->wifi) {
        return "OTHER_EVENT";
    }
    if (event->id < 0 || event->id >= (int32_t)RADIO_WIFI_EVENT_MAX) {
        return "?";
    }
    return names[event->id];
}

int radio_event_scan_done(const struct radio_event *event, uint32_t *status,
                          uint32_t *number) {
    if (!event->wifi || event->id != RADIO_WIFI_EVENT_SCAN_DONE ||
        event->kept < 5) {
        return 0;
    }
    *status = (uint32_t)event->data[0] | ((uint32_t)event->data[1] << 8) |
              ((uint32_t)event->data[2] << 16) |
              ((uint32_t)event->data[3] << 24);
    *number = event->data[4];
    return 1;
}

// The events whose data begins with a network's name.
static int names_a_network(const struct radio_event *event) {
    return event->wifi && (event->id == RADIO_WIFI_EVENT_STA_CONNECTED ||
                           event->id == RADIO_WIFI_EVENT_STA_DISCONNECTED ||
                           event->id == RADIO_WIFI_EVENT_STA_AUTHMODE_CHANGE);
}

// `wifi_event_sta_connected_t` and `wifi_event_sta_disconnected_t` begin with
// the SSID (32 bytes) and its length; the BSSID follows, then the channel or
// the reason (esp_wifi_types_generic.h:1052-1069).
#define EVENT_BSSID_AT 33u
#define EVENT_CHANNEL_AT 39u
#define EVENT_REASON_AT 39u

int radio_event_sta_connected(const struct radio_event *event, uint8_t *bssid,
                              uint8_t *channel) {
    if (!event->wifi || event->id != RADIO_WIFI_EVENT_STA_CONNECTED ||
        event->kept <= EVENT_CHANNEL_AT) {
        return 0;
    }
    for (uint32_t i = 0; i < 6; i = i + 1) {
        bssid[i] = event->data[EVENT_BSSID_AT + i];
    }
    *channel = event->data[EVENT_CHANNEL_AT];
    return 1;
}

int radio_event_sta_disconnected(const struct radio_event *event,
                                 uint32_t *reason) {
    if (!event->wifi || event->id != RADIO_WIFI_EVENT_STA_DISCONNECTED ||
        event->kept <= EVENT_REASON_AT) {
        return 0;
    }
    *reason = event->data[EVENT_REASON_AT];
    return 1;
}

void radio_event_log(const struct radio_event *event) {
    char hex[24];
    uint32_t shown = names_a_network(event) ? 0u
                     : (event->kept < 8u ? event->kept : 8u);
    uint32_t n = 0;
    for (uint32_t i = 0; i < shown; i = i + 1) {
        n = n + (uint32_t)radio_snprintf(hex + n, sizeof hex - n, "%02x",
                                         (uint32_t)event->data[i]);
    }
    hex[n] = '\0';
    char line[120];
    int len = radio_snprintf(line, sizeof line,
                             "radio: event %s id=%d size=%u data=%s",
                             radio_event_name(event), event->id, event->size,
                             hex);
    if (len >= (int)sizeof line) {
        len = (int)sizeof line - 1;
    }
    radio_log_write(line, (uint32_t)len);
}

void radio_event_report(void) {
    radio_logf("radio: events: posted %u, dropped %u, truncated %u",
               radio_event_posted(), radio_event_dropped(),
               radio_event_truncated());
}
