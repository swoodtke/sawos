// The radio's interrupt lines: what the libraries register for each, the mask
// `_ints_off` sets, and what an interrupt thread does with a fire.
//
// An interrupt thread (`drivers/radiothread`) parks on a Waiter that holds its
// group's Interrupts. A fire masks the line in the kernel; the thread claims
// it (`radio_intr_claim`). If `_ints_off` has the line off, the thread holds
// the fire without acking it (the kernel has no mask op, so the line stays
// masked until the thread acks) and goes on serving its group's other line;
// `_ints_on` tells the thread, which then runs the handler the libraries
// registered (`radio_intr_run`) and acks.
//
// What each library registers, from ESP-IDF v5.4.1:
//   Wi-Fi (components/esp_wifi/esp32s3/esp_adapter.c, `set_intr_wrapper`,
//     `set_isr_wrapper`, `esp_cpu_intr_enable` and `_disable`): `_set_intr`
//     routes a matrix source to a CPU interrupt number, `_set_isr` registers
//     `xt_set_interrupt_handler(n, f, arg)`, and `_ints_on` and `_ints_off`
//     enable and disable the CPU interrupts a mask names. The numbers are
//     CPU interrupts, so a line's handler is the one registered under the
//     number its source was routed to.
//   BLE (components/bt/controller/esp32c3/bt.c, the table the S3 controller
//     shares: `interrupt_alloc_wrapper`, `interrupt_enable_wrapper`):
//     `_interrupt_alloc(cpu, source, handler, arg, &handle)` is
//     `esp_intr_alloc` with the flags the wrapper fixes (`LEVEL3` and `IRAM`,
//     never `ESP_INTR_FLAG_INTRDISABLED`), so the interrupt is enabled, and
//     the handle is what `_interrupt_enable` and `_interrupt_disable` take.
//     `esp_intr_free` disables the interrupt before it frees it
//     (`intr_alloc.c`), so a free here masks the line first.
//   `_is_from_isr` (esp_adapter.c:193-195) and the coexistence `_is_in_isr`
//     (esp32s3/esp_coex_adapter.c:147-150) are `!xPortCanYield()`, which is
//     false in a handler and also inside a critical section, since entering
//     one raises the interrupt level: here, whether the caller is an interrupt
//     thread or is inside the radio's section. The BLE `_is_in_isr`
//     (bt.c:700-702) is `xPortInIsrContext()`: an interrupt thread only.
//
// A line starts off: a Wi-Fi line is on once `_ints_on` names its number, a BLE
// line once it is allocated. A fire that comes before is claimed and held, as
// one that arrives while `_ints_off` has the line off.
//
// How the libraries' assumptions hold is the levels' (`process.toml`'s
// `bands`): the interrupt threads run above every task, so a handler runs to
// completion before any task and a task a handler wakes runs after it returns;
// the BT thread is above the Wi-Fi one, so a BT fire preempts a Wi-Fi handler.
//
// A line's flags are words one thread writes and the other reads, on one
// core. A handler and its argument are two words that must be read as a pair,
// so the registrations write the pair inside the radio's section and a thread
// reads it there before it calls the handler: the section keeps an interrupt
// thread from running between the stores.

#include <stddef.h>
#include <stdint.h>

#include "intr.h"
#include "memory.h"
#include "radio.h"
#include "rtos.h"
#include "sys.h"

struct line {
    const char *name;
    uint32_t source;
    uint32_t group;
    // The CPU interrupt number a source was routed to (Wi-Fi), or -1.
    int32_t number;
    // BLE's handler, registered with the allocation.
    void (*handler)(void *);
    void *argument;
    volatile uint32_t off;
    volatile uint32_t bound;
    volatile uint32_t claimed;
    volatile uint32_t ran;
    uint32_t fires;
    uint32_t worst;
    // The storm guard: the window's start and its fires, the lines held for
    // a storm, the last storm's fires and handler, and whether the first fire
    // has been told.
    uint64_t window_at;
    uint32_t window_fires;
    uint32_t storms;
    uint32_t storm_fires;
    uintptr_t storm_handler;
    uint32_t first_told;
};

static struct line lines[RADIO_LINES] = {
    {"mac", RADIO_SOURCE_WIFI_MAC, RADIO_GROUP_WIFI, -1, NULL, NULL, 1, 0, 0, 0, 0, 0},
    {"pwr", RADIO_SOURCE_WIFI_PWR, RADIO_GROUP_WIFI, -1, NULL, NULL, 1, 0, 0, 0, 0, 0},
    {"bb", RADIO_SOURCE_BT_BB, RADIO_GROUP_BT, -1, NULL, NULL, 1, 0, 0, 0, 0, 0},
    {"ble", RADIO_SOURCE_RWBLE, RADIO_GROUP_BT, -1, NULL, NULL, 1, 0, 0, 0, 0, 0},
};

// Wi-Fi's handlers, by CPU interrupt number.
#define CPU_INTERRUPTS 32u

struct isr {
    void (*handler)(void *);
    void *argument;
};

static struct isr isrs[CPU_INTERRUPTS];

// Registrations the adapter refused.
static uint32_t refused;

// What the libraries did to the lines, the last `RADIO_INTR_HISTORY`.
struct history {
    uint32_t at;
    const char *what;
    uint32_t a, b, c, d;
};

static struct history history[RADIO_INTR_HISTORY];
static uint32_t history_written;

static void note_history(const char *what, uint32_t a, uint32_t b, uint32_t c,
                         uint32_t d) {
    radio_cs_enter();
    struct history *h = &history[history_written % RADIO_INTR_HISTORY];
    h->at = radio_cycles();
    h->what = what;
    h->a = a;
    h->b = b;
    h->c = c;
    h->d = d;
    history_written = history_written + 1;
    radio_cs_leave();
}

uint32_t radio_intr_history_count(void) {
    return history_written < RADIO_INTR_HISTORY ? history_written
                                                 : RADIO_INTR_HISTORY;
}

// The interrupt threads' IDs, 0 for none.
static volatile uint32_t thread_ids[2];

// Tell a group's thread that a line it held has come on (`radiothread`'s
// export); a group with no thread has nothing to tell.
extern void radio_intr_poke(uintptr_t group);

static void wake_group(uint32_t group) {
    radio_intr_poke(group);
}

static struct line *by_source(uint32_t source) {
    for (uint32_t i = 0; i < RADIO_LINES; i = i + 1) {
        if (lines[i].source == source) {
            return &lines[i];
        }
    }
    return NULL;
}

// ---- What an interrupt thread calls ---------------------------------------

void radio_intr_bind(uintptr_t slot) {
    if (slot >= RADIO_LINES) {
        radio_stop("radio_intr_bind: no such line");
    }
    lines[slot].bound = 1;
}

uintptr_t radio_intr_thread_id(uintptr_t group) {
    return thread_ids[group];
}

// The thread of a group ended with an error: the group's lines go unserved, so
// the radio stops, naming the group.
void radio_intr_thread_failed(uintptr_t group) {
    radio_stop(group == RADIO_GROUP_WIFI
                   ? "radio: the Wi-Fi interrupt thread failed"
                   : "radio: the BT interrupt thread failed");
}

void radio_intr_unbind(uintptr_t group) {
    for (uint32_t i = 0; i < RADIO_LINES; i = i + 1) {
        if (lines[i].group == group) {
            lines[i].bound = 0;
        }
    }
    if (thread_ids[group] != 0) {
        radio_obj_sub(RADIO_OBJ_INTR);
        radio_obj_sub(RADIO_OBJ_WAITER);
        radio_obj_sub(RADIO_OBJ_EVENT);
    }
    thread_ids[group] = 0;
}

// The stack a group's thread runs its handlers on, from the process's arena,
// made once: a handler of the libraries runs on it, and so does the adapter's
// own code a handler calls. The top of the stack, or 0 when the arena has no
// room.
#define INTR_STACK_BYTES 4096u

uintptr_t radio_intr_stack_top(uintptr_t group) {
    static uint8_t *stacks[2];
    if (group >= 2) {
        return 0;
    }
    if (stacks[group] == NULL) {
        stacks[group] = radio_alloc(INTR_STACK_BYTES);
    }
    return stacks[group] == NULL ? 0
                                 : (uintptr_t)stacks[group] + INTR_STACK_BYTES;
}

void radio_intr_begin(uintptr_t group) {
    radio_core_check();
    // The thread is known to the adapter from its first call, as every thread
    // that calls it is.
    (void)radio_self();
    thread_ids[group] = (uint32_t)sos_rt_thread_id();
    radio_self_name(group == RADIO_GROUP_WIFI ? "intr_wifi" : "intr_bt");
    // The group's thread holds a Waiter and an Event of its own.
    radio_obj_add(RADIO_OBJ_INTR);
    radio_obj_add(RADIO_OBJ_WAITER);
    radio_obj_add(RADIO_OBJ_EVENT);
}

// The thread's wait on its Waiter, marked for the dump: a thread in it is
// parked on its lines and its stop event, which is where an idle one belongs.
void radio_intr_wait_begin(uintptr_t group) {
    radio_wait_begin(group == RADIO_GROUP_WIFI
                         ? "the Wi-Fi interrupt thread's Waiter wait"
                         : "the BT interrupt thread's Waiter wait");
}

void radio_intr_wait_end(void) {
    radio_wait_end();
}

void radio_intr_note(uintptr_t slot, uintptr_t fires, uintptr_t worst_ns) {
    struct line *l = &lines[slot];
    l->fires = l->fires + (uint32_t)fires;
    if ((uint32_t)worst_ns > l->worst) {
        l->worst = (uint32_t)worst_ns;
    }
}

// The handler a library registered for `l`, or NULL.
static void (*handler_of(const struct line *l, void **argument))(void *) {
    if (l->handler != NULL) {
        *argument = l->argument;
        return l->handler;
    }
    if (l->number >= 0 && (uint32_t)l->number < CPU_INTERRUPTS) {
        *argument = isrs[l->number].argument;
        return isrs[l->number].handler;
    }
    return NULL;
}

// A line that fires more than `storm_fires` times in `storm_window_ns` is
// held, as `_ints_off` holds one: the kernel keeps it masked until the
// libraries turn it on, and the threads below the interrupt thread run again.
// A fire costs the trap path about a hundred microseconds, so more than a
// hundred in ten milliseconds cannot happen; the default is well above any
// rate the libraries' lines have.
static uint32_t storm_fires = RADIO_STORM_FIRES;
static uint64_t storm_window_ns = RADIO_STORM_WINDOW_NS;

void radio_intr_set_storm(uint32_t fires, uint64_t window_ns) {
    storm_fires = fires != 0 ? fires : RADIO_STORM_FIRES;
    storm_window_ns = window_ns != 0 ? window_ns : RADIO_STORM_WINDOW_NS;
}

uintptr_t radio_intr_claim(uintptr_t slot) {
    struct line *l = &lines[slot];
    l->claimed = l->claimed + 1;
    // The first fire of a line is written out at once: it says the line came
    // up, whatever the main thread is doing.
    if (!l->first_told) {
        l->first_told = 1;
        radio_logf("radio: first fire on %s", l->name);
        radio_log_drain();
    }
    radio_section_held_check(RADIO_SECTION_LIMIT_MS);
    uint64_t now = radio_now_ns();
    if (now - l->window_at >= storm_window_ns) {
        l->window_at = now;
        l->window_fires = 0;
    }
    l->window_fires = l->window_fires + 1;
    if (l->off == 0 && l->window_fires > storm_fires) {
        void *argument = NULL;
        void (*handler)(void *) = handler_of(l, &argument);
        l->storms = l->storms + 1;
        l->storm_fires = l->window_fires;
        l->storm_handler = (uintptr_t)handler;
        l->off = 1;
        radio_logf("radio: storm on %s: %u fires in %u us, handler %x",
                   l->name, l->window_fires,
                   (uint32_t)(now - l->window_at) / 1000u,
                   (uint32_t)(uintptr_t)handler);
        radio_log_drain();
        return 0;
    }
    return l->off == 0;
}

uint32_t radio_intr_storms(uint32_t slot) {
    return lines[slot].storms;
}

uint32_t radio_intr_storm_fires(uint32_t slot) {
    return lines[slot].storm_fires;
}

uintptr_t radio_intr_storm_handler(uint32_t slot) {
    return lines[slot].storm_handler;
}

uintptr_t radio_intr_off(uintptr_t slot) {
    return lines[slot].off != 0;
}

void radio_intr_run(uintptr_t slot) {
    struct line *l = &lines[slot];
    void *argument = NULL;
    radio_cs_enter();
    void (*handler)(void *) = handler_of(l, &argument);
    radio_cs_leave();
    if (handler == NULL) {
        radio_stop("radio: an interrupt fired with no handler registered");
    }
    handler(argument);
    l->ran = l->ran + 1;
}

// ---- Wi-Fi ----------------------------------------------------------------

void radio_wifi_set_intr(int32_t cpu, uint32_t source, uint32_t number,
                         int32_t priority) {
    RADIO_ENTRY();
    (void)cpu;
    (void)priority;
    struct line *l = by_source(source);
    if (l == NULL || number >= CPU_INTERRUPTS) {
        // A source the radio has no line for, or a number the CPU lacks: the
        // route is not made, nothing is bound to serve it, and the log says
        // so. A handler for the source would never run.
        radio_logf("radio: interrupt source %u routed to number %u is refused",
                   source, number);
        refused = refused + 1;
        return;
    }
    l->number = (int32_t)number;
    note_history("set_intr", (uint32_t)cpu, source, number, (uint32_t)priority);
}

void radio_wifi_clear_intr(uint32_t source, uint32_t number) {
    RADIO_ENTRY();
    // IDF's own is empty: the route stays until it is set again.
    (void)source;
    (void)number;
}

void radio_wifi_set_isr(int32_t number, void *handler, void *argument) {
    RADIO_ENTRY();
    if (number < 0 || (uint32_t)number >= CPU_INTERRUPTS) {
        radio_logf("radio: a handler for interrupt number %d is refused",
                   number);
        refused = refused + 1;
        return;
    }
    radio_cs_enter();
    isrs[number].handler = (void (*)(void *))handler;
    isrs[number].argument = argument;
    radio_cs_leave();
    note_history("set_isr", (uint32_t)number, (uint32_t)(uintptr_t)handler,
                 (uint32_t)(uintptr_t)argument, 0);
}

// The lines a mask of CPU interrupt numbers names.
static void set_mask(uint32_t mask, uint32_t off) {
    for (uint32_t i = 0; i < RADIO_LINES; i = i + 1) {
        struct line *l = &lines[i];
        if (l->group == RADIO_GROUP_WIFI && l->number >= 0 &&
            (mask & (1u << (uint32_t)l->number)) != 0) {
            l->off = off;
        }
    }
    if (!off) {
        wake_group(RADIO_GROUP_WIFI);
    }
}

void radio_wifi_ints_on(uint32_t mask) {
    RADIO_ENTRY();
    radio_trace("ints_on", 0, mask);
    note_history("ints_on", mask, 0, 0, 0);
    set_mask(mask, 0);
}

void radio_wifi_ints_off(uint32_t mask) {
    RADIO_ENTRY();
    radio_trace("ints_off", 0, mask);
    note_history("ints_off", mask, 0, 0, 0);
    set_mask(mask, 1);
}

static int in_handler(void) {
    uint32_t id = (uint32_t)sos_rt_thread_id();
    return id != 0 && (id == thread_ids[0] || id == thread_ids[1]);
}

// `!xPortCanYield()`: in a handler, or in a critical section of a task.
int32_t radio_wifi_is_from_isr(void) {
    return in_handler() || radio_in_section();
}

int32_t radio_coex_is_in_isr(void) {
    return in_handler() || radio_in_section();
}

int32_t radio_bt_is_in_isr(void) {
    return in_handler();
}

// ---- BLE ------------------------------------------------------------------

int32_t radio_bt_interrupt_alloc(int32_t cpu, int32_t source, void *handler,
                                 void *argument, void **handle) {
    RADIO_ENTRY();
    (void)cpu;
    struct line *l = by_source((uint32_t)source);
    if (l == NULL || l->group != RADIO_GROUP_BT || handler == NULL) {
        return -1;
    }
    radio_cs_enter();
    l->handler = (void (*)(void *))handler;
    l->argument = argument;
    l->off = 0;
    radio_cs_leave();
    note_history("bt_alloc", (uint32_t)source, (uint32_t)(uintptr_t)handler,
                 (uint32_t)(uintptr_t)argument, 0);
    // A fire the line held while it was off runs now.
    wake_group(RADIO_GROUP_BT);
    if (handle != NULL) {
        *handle = l;
    }
    return 0;
}

static struct line *of_handle(void *handle) {
    uintptr_t at = (uintptr_t)handle;
    if (at < (uintptr_t)&lines[0] ||
        at >= (uintptr_t)&lines[RADIO_LINES]) {
        return NULL;
    }
    return (struct line *)handle;
}

int32_t radio_bt_interrupt_free(void *handle) {
    RADIO_ENTRY();
    struct line *l = of_handle(handle);
    if (l == NULL) {
        return -1;
    }
    // The interrupt is disabled before it is freed, so a fire after the free
    // is held, not run with no handler.
    l->off = 1;
    radio_cs_enter();
    l->handler = NULL;
    l->argument = NULL;
    radio_cs_leave();
    return 0;
}

int32_t radio_bt_interrupt_enable(void *handle) {
    RADIO_ENTRY();
    struct line *l = of_handle(handle);
    if (l == NULL) {
        return -1;
    }
    l->off = 0;
    note_history("bt_enable", l->source, 0, 0, 0);
    wake_group(RADIO_GROUP_BT);
    return 0;
}

int32_t radio_bt_interrupt_disable(void *handle) {
    RADIO_ENTRY();
    struct line *l = of_handle(handle);
    if (l == NULL) {
        return -1;
    }
    l->off = 1;
    note_history("bt_disable", l->source, 0, 0, 0);
    return 0;
}

// ---- Reports --------------------------------------------------------------

void radio_intr_dump(void) {
    uint32_t now = radio_cycles();
    uint32_t count = radio_intr_history_count();
    radio_logf("radio: interrupt setup, the last %u of %u, oldest first", count,
               history_written);
    uint32_t first = history_written - count;
    for (uint32_t i = 0; i < count; i = i + 1) {
        const struct history *h = &history[(first + i) % RADIO_INTR_HISTORY];
        uint32_t ago = (now - h->at) / RADIO_COUNTS_PER_MS;
        if (h->what[0] == 's' && h->what[4] == 'i' && h->what[5] == 'n') {
            radio_logf("radio: %u ms ago: set_intr cpu %u source %u number %u "
                       "priority %u", ago, h->a, h->b, h->c, h->d);
        } else if (h->what[0] == 's') {
            radio_logf("radio: %u ms ago: set_isr number %u handler %x arg %x",
                       ago, h->a, h->b, h->c);
        } else if (h->what[0] == 'i') {
            radio_logf("radio: %u ms ago: %s mask %x", ago, h->what, h->a);
        } else {
            radio_logf("radio: %u ms ago: %s source %u handler %x", ago,
                       h->what, h->a, h->b);
        }
        if (i % 8 == 7) {
            radio_log_drain();
        }
    }
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        const struct line *l = &lines[slot];
        void *argument = NULL;
        void (*handler)(void *) = handler_of(l, &argument);
        radio_logf("radio: line %s: source %u number %d, %s, %s, handler %x, "
                   "bound %u, claimed %u, ran %u, fires %u, storms %u",
                   l->name, l->source, l->number, l->off ? "held (off)" : "on",
                   handler != NULL ? "a handler is registered"
                                   : "no handler registered",
                   (uint32_t)(uintptr_t)handler, l->bound, l->claimed, l->ran,
                   l->fires, l->storms);
    }
    radio_log_drain();
}

uint32_t radio_intr_bound(void) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < RADIO_LINES; i = i + 1) {
        n = n + (lines[i].bound != 0);
    }
    return n;
}

const char *radio_intr_name(uint32_t slot) {
    return lines[slot].name;
}

int radio_intr_is_bound(uint32_t slot) {
    return lines[slot].bound != 0;
}

uint32_t radio_intr_fires(uint32_t slot) {
    return lines[slot].fires;
}

// Every line's fires so far, which each long section is kept with the change
// of (`radio_section_set_fires`).
uint32_t radio_intr_fires_total(void) {
    uint32_t total = 0;
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        total = total + lines[slot].fires;
    }
    return total;
}

uint32_t radio_intr_worst_ns(uint32_t slot) {
    return lines[slot].worst;
}

int radio_intr_handler_set(uint32_t slot) {
    return lines[slot].handler != NULL;
}

uint32_t radio_intr_refused(void) {
    return refused;
}

uint32_t radio_intr_claimed(uint32_t slot) {
    return lines[slot].claimed;
}

uint32_t radio_intr_ran(uint32_t slot) {
    return lines[slot].ran;
}

void radio_intr_reset(void) {
    refused = 0;
    for (uint32_t i = 0; i < RADIO_LINES; i = i + 1) {
        struct line *l = &lines[i];
        l->number = -1;
        l->handler = NULL;
        l->argument = NULL;
        l->off = 1;
        l->claimed = 0;
        l->ran = 0;
        l->fires = 0;
        l->worst = 0;
        l->window_at = 0;
        l->window_fires = 0;
        l->storms = 0;
        l->storm_fires = 0;
        l->storm_handler = 0;
        l->first_told = 0;
    }
    radio_intr_set_storm(0, 0);
    history_written = 0;
    for (uint32_t n = 0; n < CPU_INTERRUPTS; n = n + 1) {
        isrs[n].handler = NULL;
        isrs[n].argument = NULL;
    }
}

// The thread of a group could not be told a held line came on: the line would
// stay unrun, so the radio stops.
void radio_intr_poke_failed(void) {
    radio_stop("radio_intr_poke");
}
