// Software timers: the libraries' `ETSTimer`s, kept by address.
//
// The libraries own a timer's memory and give the adapter its address at every
// call, so the adapter keeps a record per address: the function and argument
// `setfn` was given, and the deadline and period of the arm. One thread, made
// by the first `setfn`, serves them all: it takes the armed timer with the
// earliest deadline that has passed, runs its callback outside the section,
// and otherwise parks on its wait word at the earliest deadline. A caller that
// arms a timer earlier than the instant the thread parks for wakes it, and a
// wake that comes before the park is latched, so the arm is not lost. A
// periodic timer's next deadline is its last one plus its period, or, when
// that has already passed, a period from now: a stall costs the fires it
// missed, not a burst of them.

#include <stddef.h>
#include <stdint.h>

#include "radio.h"
#include "rtos.h"
#include "sys.h"

struct radio_timer {
    struct radio_timer *next;
    void *handle;
    void (*callback)(void *);
    void *arg;
    uint64_t deadline;
    uint64_t period;
    uint32_t armed;
};

static struct radio_timer *timers;

// The instant the timer thread has parked for, `RADIO_FOREVER` when it parks
// with nothing armed, and 0 while it is running and will look at the list
// again before it parks.
static uint64_t parked_until;

// The timer thread's record, which it publishes as it starts, and whether
// `setfn` has made the thread.
static struct radio_thread *serving;
static uint32_t started;

#define TIMER_STACK 6144u
// A timer thread's FreeRTOS priority, for the log only: its band is the
// owner's.
#define TIMER_PRIORITY 22u

static struct radio_timer *find(void *handle) {
    struct radio_timer *timer = timers;
    while (timer != NULL && timer->handle != handle) {
        timer = timer->next;
    }
    return timer;
}

static void serve(void *unused) {
    (void)unused;
    serving = radio_self();
    for (;;) {
        uint64_t now = radio_now_ns();
        void (*callback)(void *) = NULL;
        void *arg = NULL;
        radio_cs_enter();
        struct radio_timer *due = NULL;
        uint64_t next = RADIO_FOREVER;
        for (struct radio_timer *t = timers; t != NULL; t = t->next) {
            if (!t->armed) {
                continue;
            }
            if (t->deadline <= now) {
                if (due == NULL || t->deadline < due->deadline) {
                    due = t;
                }
            } else if (t->deadline < next) {
                next = t->deadline;
            }
        }
        if (due != NULL) {
            callback = due->callback;
            arg = due->arg;
            if (due->period != 0) {
                due->deadline = due->deadline + due->period;
                if (due->deadline <= now) {
                    due->deadline = now + due->period;
                }
            } else {
                due->armed = 0;
            }
            parked_until = 0;
        } else {
            parked_until = next;
        }
        radio_cs_leave();
        if (callback != NULL) {
            callback(arg);
            continue;
        }
        radio_self_wait("the timer list", NULL);
        sos_rt_wait_until(next);
        sos_park();
        sos_rt_wait_clear();
        radio_self_wait(NULL, NULL);
    }
}

// Make the timer thread, once.
static void ensure_serving(void) {
    if (__atomic_exchange_n(&started, 1, __ATOMIC_ACQ_REL) != 0) {
        return;
    }
    if (!radio_task_create(RADIO_OWNER_TIMER, serve, "radio_timer",
                           TIMER_STACK, NULL, TIMER_PRIORITY, NULL, 0)) {
        radio_stop("timer thread");
    }
}

void radio_timer_setfn(void *handle, void (*callback)(void *), void *arg) {
    if (callback == NULL) {
        radio_logf("radio: timer %x set with no function",
                   (uint32_t)(uintptr_t)handle);
        return;
    }
    ensure_serving();
    radio_cs_enter();
    struct radio_timer *timer = find(handle);
    if (timer != NULL) {
        // The first function stays, as the libraries' own timers keep it.
        radio_cs_leave();
        return;
    }
    timer = radio_alloc(sizeof *timer);
    if (timer == NULL) {
        radio_cs_leave();
        radio_stop("timer record");
    }
    timer->handle = handle;
    timer->next = timers;
    timers = timer;
    timer->callback = callback;
    timer->arg = arg;
    radio_cs_leave();
}

void radio_timer_arm_ns(void *handle, uint64_t delay_ns, int repeat) {
    uint64_t now = radio_now_ns();
    radio_cs_enter();
    struct radio_timer *timer = find(handle);
    if (timer == NULL) {
        radio_cs_leave();
        radio_logf("radio: timer %x armed with no function",
                   (uint32_t)(uintptr_t)handle);
        return;
    }
    timer->deadline = delay_ns >= RADIO_FOREVER - now ? RADIO_FOREVER - 1
                                                      : now + delay_ns;
    timer->period = repeat && delay_ns != 0 ? delay_ns : 0;
    timer->armed = 1;
    if (parked_until != 0 && timer->deadline < parked_until &&
        serving != NULL) {
        radio_task_wake(serving);
    }
    radio_cs_leave();
}

void radio_timer_disarm(void *handle) {
    radio_cs_enter();
    struct radio_timer *timer = find(handle);
    if (timer != NULL) {
        timer->armed = 0;
    }
    radio_cs_leave();
}

void radio_timer_done(void *handle) {
    radio_cs_enter();
    struct radio_timer **at = &timers;
    while (*at != NULL && (*at)->handle != handle) {
        at = &(*at)->next;
    }
    struct radio_timer *timer = *at;
    if (timer != NULL) {
        *at = timer->next;
    }
    radio_cs_leave();
    radio_free(timer);
}

uint32_t radio_timer_armed(void) {
    radio_cs_enter();
    uint32_t count = 0;
    for (struct radio_timer *t = timers; t != NULL; t = t->next) {
        count = count + t->armed;
    }
    radio_cs_leave();
    return count;
}
