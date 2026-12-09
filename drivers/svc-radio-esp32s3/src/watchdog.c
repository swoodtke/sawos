// The radio's stall report (watchdog.h).

#include <stddef.h>
#include <stdint.h>

#include "bringup.h"
#include "events.h"
#include "intr.h"
#include "rtos.h"
#include "sys.h"
#include "watchdog.h"

// Which stage and which call the run is in, and when either last changed.
static const char *volatile at_stage;
static const char *volatile at_call;
static volatile uint64_t changed_ns;
static volatile uint32_t stop;
static volatile uint32_t running;
static volatile uint32_t dumps;
static uint64_t limit_ns = RADIO_WATCHDOG_NS;
static void (*end_run)(void);

void radio_progress(const char *what) {
    at_stage = what;
    at_call = NULL;
    changed_ns = radio_now_ns();
}

void radio_calling(const char *call) {
    at_call = call;
    changed_ns = radio_now_ns();
    radio_logf("radio: calling %s", call);
    radio_log_drain();
}

void radio_watchdog_set(uint64_t limit, void (*end)(void)) {
    limit_ns = limit != 0 ? limit : RADIO_WATCHDOG_NS;
    end_run = end;
}

uint32_t radio_watchdog_dumps(void) {
    return dumps;
}

void radio_watchdog_dump(const char *why) {
    dumps = dumps + 1;
    radio_logf("radio: STALL: %s", why);
    radio_logf("radio: stage: %s", at_stage != NULL ? at_stage : "none");
    radio_logf("radio: the call in progress: %s",
               at_call != NULL ? at_call : "none");
    radio_rtos_dump();
    radio_intr_dump();
    radio_logf("radio: interrupt lines bound: %u", radio_intr_bound());
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        if (radio_intr_is_bound(slot)) {
            radio_logf("radio: interrupt line %s: %u fires, worst %u ns, "
                       "claimed %u, ran %u",
                       radio_intr_name(slot), radio_intr_fires(slot),
                       radio_intr_worst_ns(slot), radio_intr_claimed(slot),
                       radio_intr_ran(slot));
        }
    }
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        if (radio_intr_storms(slot) != 0) {
            radio_logf("radio: storm on %s: %u held, last %u fires in the "
                       "window, handler %x",
                       radio_intr_name(slot), radio_intr_storms(slot),
                       radio_intr_storm_fires(slot),
                       (uint32_t)radio_intr_storm_handler(slot));
        }
    }
    radio_logf("radio: events: %u waiting, %u posted, %u dropped, %u "
               "truncated",
               radio_event_pending(), radio_event_posted(),
               radio_event_dropped(), radio_event_truncated());
    for (uint32_t i = 0;; i = i + 1) {
        struct radio_event event;
        if (!radio_event_peek(i, &event)) {
            break;
        }
        radio_logf("radio: waiting event %u:", i);
        radio_event_log(&event);
    }
    radio_log_drain();
    uint32_t count = radio_trace_count();
    radio_logf("radio: the last %u calls of the adapter, oldest first", count);
    for (uint32_t i = 0; i < count; i = i + 1) {
        const char *what;
        uintptr_t object;
        uint32_t value;
        uint32_t thread;
        if (radio_trace_get(i, &what, &object, &value, &thread)) {
            radio_logf("radio: trace %u: thread %u %s object %x value %x", i,
                       thread, what, (uint32_t)object, value);
        }
        // The ring holds 2 KiB: a line is written out as soon as a few are
        // made, so none is lost to a dump longer than it.
        if (i % 8 == 7) {
            radio_log_drain();
        }
    }
    radio_log_drain();
}

// What ends a stalled run when no test says otherwise: the reports a run ends
// with, the console written out, and the process ended, which the image's
// `on-exit` turns into the machine's halt.
static void end_process(void) {
    radio_say("radio: the run is ended by the watchdog");
    uint32_t next = radio_bringup_report("B4", 10);
    (void)next;
    radio_log_finish();
    radio_process_exit(6);
}

static void watchdog_task(void *arg) {
    (void)arg;
    radio_self_name("radio_watchdog");
    radio_trace_ignore_self();
    while (!stop) {
        // A tenth of a second at a time, on the tick.
        radio_task_delay(10);
        uint64_t now = radio_now_ns();
        if (changed_ns != 0 && now > changed_ns && now - changed_ns >= limit_ns &&
            dumps == 0) {
            radio_watchdog_dump("nothing has moved");
            if (end_run != NULL) {
                end_run();
                // A test's end lets the run go on: the clock starts again.
                changed_ns = radio_now_ns();
            } else {
                end_process();
            }
        }
    }
    running = 0;
}

void radio_watchdog_start(void) {
    stop = 0;
    dumps = 0;
    if (__atomic_exchange_n(&running, 1, __ATOMIC_ACQ_REL) != 0) {
        return;
    }
    radio_progress("the watchdog starts");
    void *handle = NULL;
    if (!radio_task_create(RADIO_OWNER_WATCHDOG, watchdog_task, "radio_watchdog",
                           4096, NULL, 22, &handle, 0)) {
        running = 0;
    }
}

void radio_watchdog_stop(void) {
    stop = 1;
}
