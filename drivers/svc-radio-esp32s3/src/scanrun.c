// The radio's scan (board stage B4): the PHY brought up as board stage B3 does,
// Wi-Fi started as a station, one scan, the networks it found, Wi-Fi stopped
// and what the run measured. Every line is written to the console as it is
// made (`radio_say`), so a stop or a hang leaves the line of the step it was
// in; a step that fails says so, stops Wi-Fi as far as it started and ends the
// run with a code.
//
// The stages after the PHY's (bringup.h):
//    7  Wi-Fi started as a station
//    8  the scan
//    9  Wi-Fi stopped
//   10  the arenas' high-water marks and the longest sections
//   11  the interrupt lines' latency records
//   12  the frames heap
//   13  the PHY disabled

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
#include "wifi.h"
#include "watchdog.h"

#define BOARD "B4"

// What the libraries have posted since the run began: the events the stages
// wait for.
struct seen {
    uint32_t sta_start;
    uint32_t sta_stop;
    uint32_t scan_done;
    uint32_t scan_status;
    uint32_t scan_number;
};

static struct seen seen;
static uint32_t dropped_told;

// The time a wait for the station's start or stop and one for the scan have,
// and how often a wait looks at the ring: the libraries' own lines are written
// out between looks. A test shortens the waits (`radio_scan_set_waits`).
static uint64_t start_wait_ns = 10000000000ull;
static uint64_t scan_wait_ns = 30000000000ull;
#define LOOK_NS 100000000ull

void radio_scan_set_waits(uint64_t start_ns, uint64_t scan_ns) {
    start_wait_ns = start_ns != 0 ? start_ns : 10000000000ull;
    scan_wait_ns = scan_ns != 0 ? scan_ns : 30000000000ull;
}

// Note what an event means to a stage.
static void note(const struct radio_event *event) {
    if (!event->wifi) {
        return;
    }
    if (event->id == RADIO_WIFI_EVENT_STA_START) {
        seen.sta_start = seen.sta_start + 1;
    } else if (event->id == RADIO_WIFI_EVENT_STA_STOP) {
        seen.sta_stop = seen.sta_stop + 1;
    } else if (event->id == RADIO_WIFI_EVENT_SCAN_DONE) {
        seen.scan_done = seen.scan_done + 1;
        radio_event_scan_done(event, &seen.scan_status, &seen.scan_number);
    }
}

// Drain the queue: log each event by name and note it. The events the library
// posts are the main thread's to take, so a wait for one is a loop of drains
// that also writes the libraries' lines out.
static void drain(void) {
    struct radio_event event;
    while (radio_event_take(&event)) {
        radio_event_log(&event);
        note(&event);
    }
    uint32_t lost = radio_event_dropped();
    if (lost != dropped_told) {
        dropped_told = lost;
        radio_logf("radio: event queue was full: %u events lost so far",
                   lost);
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

static void print_network(const struct radio_ap_record *record) {
    char line[256];
    uint32_t n = radio_scan_format(line, sizeof line, record);
    radio_log_write(line, n);
    radio_log_drain();
}

// Stage 8: the scan and its networks. 0, or a code.
static int scan(void) {
    radio_stage(BOARD, 8, "the scan");
    seen.scan_done = 0;
    uint64_t begin = radio_now_us();
    int code = radio_wifi_scan_start();
    if (code != 0) {
        radio_say("radio: B4: the scan did not start: 0x%x", (uint32_t)code);
        return code;
    }
    if (!wait_for(&seen.scan_done, scan_wait_ns)) {
        radio_say("radio: B4: no scan done event in %u ms",
                  (uint32_t)(scan_wait_ns / 1000000ull));
        return 1;
    }
    radio_say("radio: B4: scan took %u us, status %u, %u results announced",
              (uint32_t)(radio_now_us() - begin), seen.scan_status,
              seen.scan_number);
    struct radio_ap_record *records =
        radio_malloc_internal(RADIO_SCAN_MAX * sizeof(struct radio_ap_record));
    if (records == NULL) {
        radio_say("radio: B4: no memory for %u scan records", RADIO_SCAN_MAX);
        return 2;
    }
    uint32_t found;
    uint32_t written;
    code = radio_wifi_scan_results(records, RADIO_SCAN_MAX, &found, &written);
    if (code != 0) {
        radio_say("radio: B4: the scan's results were refused: 0x%x",
                  (uint32_t)code);
        radio_free(records);
        return code;
    }
    for (uint32_t i = 0; i < written; i = i + 1) {
        print_network(&records[i]);
    }
    radio_free(records);
    if (written < found) {
        radio_say("radio: B4: %u networks were not listed", found - written);
    }
    radio_say("radio: B4 scan done: %u networks", found);
    return 0;
}

// Stage 12: how much of each heap the libraries and the adapter took, and
// whether a frame buffer came from the frames heap (`RADIO_BUFFER_SIZE`).
void radio_scan_report_frames(void) {
    radio_stage(BOARD, 12, "the frames heap");
    struct radio_arena_stats internal;
    struct radio_arena_stats frames;
    radio_mem_stats(RADIO_ARENA_INTERNAL, &internal);
    radio_mem_stats(RADIO_ARENA_FRAMES, &frames);
    radio_say("radio: B4 heap internal: %u blocks, %u bytes taken; %u blocks "
              "of %u bytes or more, %u bytes",
              internal.taken, internal.taken_bytes, internal.buffers,
              RADIO_BUFFER_SIZE, internal.buffer_bytes);
    radio_say("radio: B4 heap frames: %u blocks, %u bytes taken; %u blocks "
              "of %u bytes or more, %u bytes",
              frames.taken, frames.taken_bytes, frames.buffers,
              RADIO_BUFFER_SIZE, frames.buffer_bytes);
    radio_say("radio: B4 dma from psram: %s",
              frames.buffers != 0 ? "yes" : "no");
}

int radio_scan_run(void) {
    uint32_t differ = radio_bringup_begin(BOARD, "scan");
    radio_event_init();
    seen = (struct seen){0};
    dropped_told = 0;

    radio_watchdog_start();
    radio_stage(BOARD, 7, "Wi-Fi started as a station");
    int result = 0;
    int up = radio_wifi_up();
    if (up != 0) {
        radio_say("radio: B4: Wi-Fi did not start: 0x%x", (uint32_t)up);
        result = 2;
    } else if (!wait_for(&seen.sta_start, start_wait_ns)) {
        radio_say("radio: B4: no station start event in %u ms",
                  (uint32_t)(start_wait_ns / 1000000ull));
        result = 3;
    } else {
        radio_say("radio: B4: the station started");
        struct radio_arena_stats internal;
        radio_mem_stats(RADIO_ARENA_INTERNAL, &internal);
        radio_say("radio: B4: the internal arena's blocks so far are from %x "
                  "to %x, %u bytes in %u blocks",
                  (uint32_t)internal.lowest, (uint32_t)internal.highest,
                  internal.used, internal.blocks);
        result = scan() == 0 ? 0 : 4;
    }

    radio_stage(BOARD, 9, "Wi-Fi stopped");
    if (up == 0) {
        int down = radio_wifi_down();
        if (down != 0) {
            radio_say("radio: B4: Wi-Fi did not stop: 0x%x", (uint32_t)down);
            result = result == 0 ? 5 : result;
        }
        if (down == 0 && !wait_for(&seen.sta_stop, start_wait_ns)) {
            radio_say("radio: B4: no station stop event");
        }
    }
    drain();
    radio_event_report();
    radio_log_drain();

    uint32_t next = radio_bringup_report(BOARD, 10);
    radio_scan_report_frames();
    radio_stage(BOARD, next + 1, "the PHY disabled");
    // The PHY's modem flag is a flag, not a count (phy.c): Wi-Fi's start set
    // it again over the one stage 4 set, and Wi-Fi's stop cleared it and
    // closed the PHY. A second close would take the common clock away twice.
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
