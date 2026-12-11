// The radio adapter's RTOS objects, timers, critical sections and log ring,
// driven the way the libraries drive them: through the entries of the three
// adapter tables, each called by the signature the library calls it by.
//
// Every group prints `SOS radiortos: GROUP: ok`, or each check it failed and
// the number. No check reads the clock for more than "at least this long": a
// wait that must time out asserts the time it waited was at least its
// timeout, which a stalled host can only raise. Every ordering is made by
// what the other side has done (a flag, a count, a semaphore, a deadline's
// order), never by how long anything took, and the image arms no tick, so a
// thread runs until it waits, yields or ends, and a woken thread above the
// running one runs before the waker's call returns.
//
// Main runs at `Normal`. A Wi-Fi task at priority 23 runs at `High` and a BLE
// task at `Rt1`, both above main; a Wi-Fi task at priority 5 runs at `Normal`
// and starts when main yields, which returns once everything runnable at that
// level has run until it waited or ended.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "../../drivers/svc-radio-esp32s3/src/tables.c"
#include "../../drivers/svc-radio-esp32s3/src/intr.h"
#include "../../drivers/svc-radio-esp32s3/src/memory.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/scan.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"

// ---- Reporting ------------------------------------------------------------

static uint32_t length(const char *s) {
    uint32_t n = 0;
    while (s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

static void out(const char *s) {
    sos_rt_write(s, length(s));
}

static void out_number(uint32_t v) {
    char digits[10];
    uint32_t n = 0;
    do {
        digits[n] = (char)('0' + v % 10);
        n = n + 1;
        v = v / 10;
    } while (v != 0);
    char text[10];
    for (uint32_t i = 0; i < n; i = i + 1) {
        text[i] = digits[n - 1 - i];
    }
    sos_rt_write(text, n);
}

static uint32_t failed;

static void check(const char *what, int holds) {
    if (!holds) {
        failed = failed + 1;
        out("SOS radiortos: FAIL ");
        out(what);
        out("\n");
    }
}

// End a group: its line says ok, or how many checks of it failed.
static void group(const char *name) {
    out("SOS radiortos: ");
    out(name);
    if (failed == 0) {
        out(": ok\n");
    } else {
        out(": ");
        out_number(failed);
        out(" failed\n");
    }
}

static uint32_t total_failed;

static uint32_t traps_seen;

static void end_group(const char *name) {
    // A group that made a kernel call inside a section says which, and what
    // the last one was.
    if (radio_section_traps() != traps_seen) {
        traps_seen = radio_section_traps();
        out("SOS radiortos: kernel call inside a section in ");
        out(name);
        out(": ");
        out(radio_section_trap_last());
        out("\n");
    }
    group(name);
    total_failed = total_failed + failed;
    failed = 0;
}

// ---- The tables, called by the libraries' signatures ----------------------

#define MS 1000000ull

typedef void (*task_entry_t)(void *);

#define WIFI_FN(ret, name, member, params, args) \
    static ret name params { \
        return ((ret(*) params)g_wifi_osi_funcs.member) args; \
    }
#define WIFI_VOID(name, member, params, args) \
    static void name params { \
        ((void (*) params)g_wifi_osi_funcs.member) args; \
    }
#define COEX_FN(ret, name, member, params, args) \
    static ret name params { \
        return ((ret(*) params)g_coex_adapter_funcs.member) args; \
    }
#define COEX_VOID(name, member, params, args) \
    static void name params { \
        ((void (*) params)g_coex_adapter_funcs.member) args; \
    }
#define BT_FN(ret, name, member, params, args) \
    static ret name params { \
        return ((ret(*) params)g_bt_osi_funcs.member) args; \
    }
#define BT_VOID(name, member, params, args) \
    static void name params { \
        ((void (*) params)g_bt_osi_funcs.member) args; \
    }

WIFI_FN(void *, w_spin_create, _spin_lock_create, (void), ())
WIFI_VOID(w_spin_delete, _spin_lock_delete, (void *l), (l))
WIFI_FN(uint32_t, w_int_disable, _wifi_int_disable, (void *m), (m))
WIFI_VOID(w_int_restore, _wifi_int_restore, (void *m, uint32_t t), (m, t))
WIFI_VOID(w_yield_isr, _task_yield_from_isr, (void), ())
WIFI_FN(void *, w_sem_create, _semphr_create, (uint32_t m, uint32_t i), (m, i))
WIFI_VOID(w_sem_delete, _semphr_delete, (void *s), (s))
WIFI_FN(int32_t, w_sem_take, _semphr_take, (void *s, uint32_t t), (s, t))
WIFI_FN(int32_t, w_sem_give, _semphr_give, (void *s), (s))
WIFI_FN(void *, w_thread_sem, _wifi_thread_semphr_get, (void), ())
WIFI_FN(void *, w_mutex_create, _mutex_create, (void), ())
WIFI_FN(void *, w_rmutex_create, _recursive_mutex_create, (void), ())
WIFI_VOID(w_mutex_delete, _mutex_delete, (void *m), (m))
WIFI_FN(int32_t, w_mutex_lock, _mutex_lock, (void *m), (m))
WIFI_FN(int32_t, w_mutex_unlock, _mutex_unlock, (void *m), (m))
WIFI_FN(void *, w_queue_create, _queue_create, (uint32_t l, uint32_t i),
        (l, i))
WIFI_VOID(w_queue_delete, _queue_delete, (void *q), (q))
WIFI_FN(int32_t, w_queue_send, _queue_send, (void *q, void *i, uint32_t t),
        (q, i, t))
WIFI_FN(int32_t, w_queue_send_isr, _queue_send_from_isr,
        (void *q, void *i, void *w), (q, i, w))
WIFI_FN(int32_t, w_queue_send_back, _queue_send_to_back,
        (void *q, void *i, uint32_t t), (q, i, t))
WIFI_FN(int32_t, w_queue_send_front, _queue_send_to_front,
        (void *q, void *i, uint32_t t), (q, i, t))
WIFI_FN(int32_t, w_queue_recv, _queue_recv, (void *q, void *i, uint32_t t),
        (q, i, t))
WIFI_FN(uint32_t, w_queue_waiting, _queue_msg_waiting, (void *q), (q))
WIFI_FN(void *, w_group_create, _event_group_create, (void), ())
WIFI_VOID(w_group_delete, _event_group_delete, (void *g), (g))
WIFI_FN(uint32_t, w_group_set, _event_group_set_bits, (void *g, uint32_t b),
        (g, b))
WIFI_FN(uint32_t, w_group_clear, _event_group_clear_bits,
        (void *g, uint32_t b), (g, b))
WIFI_FN(uint32_t, w_group_wait, _event_group_wait_bits,
        (void *g, uint32_t b, int c, int a, uint32_t t), (g, b, c, a, t))
WIFI_FN(int32_t, w_task_create_pinned, _task_create_pinned_to_core,
        (void *f, const char *n, uint32_t s, void *p, uint32_t pr, void *h,
         uint32_t c),
        (f, n, s, p, pr, h, c))
WIFI_FN(int32_t, w_task_create, _task_create,
        (void *f, const char *n, uint32_t s, void *p, uint32_t pr, void *h),
        (f, n, s, p, pr, h))
WIFI_VOID(w_task_delete, _task_delete, (void *t), (t))
WIFI_VOID(w_task_delay, _task_delay, (uint32_t t), (t))
WIFI_FN(int32_t, w_ms_to_tick, _task_ms_to_tick, (uint32_t ms), (ms))
WIFI_FN(void *, w_current_task, _task_get_current_task, (void), ())
WIFI_FN(int32_t, w_max_priority, _task_get_max_priority, (void), ())
WIFI_VOID(w_timer_arm, _timer_arm, (void *t, uint32_t ms, uint32_t r),
          (t, ms, r))
WIFI_VOID(w_timer_disarm, _timer_disarm, (void *t), (t))
WIFI_VOID(w_timer_done, _timer_done, (void *t), (t))
WIFI_VOID(w_timer_setfn, _timer_setfn, (void *t, void *f, void *a),
          (t, f, a))
WIFI_VOID(w_timer_arm_us, _timer_arm_us, (void *t, uint32_t us, uint32_t r),
          (t, us, r))
WIFI_FN(int64_t, w_time, _esp_timer_get_time, (void), ())
WIFI_FN(void *, w_create_queue, _wifi_create_queue, (int32_t l, int32_t i),
        (l, i))
WIFI_VOID(w_delete_queue, _wifi_delete_queue, (void *q), (q))

COEX_VOID(c_yield_isr, _task_yield_from_isr, (void), ())
COEX_FN(void *, c_sem_create, _semphr_create, (uint32_t m, uint32_t i), (m, i))
COEX_VOID(c_sem_delete, _semphr_delete, (void *s), (s))
COEX_FN(int32_t, c_sem_take_isr, _semphr_take_from_isr, (void *s, void *w),
        (s, w))
COEX_FN(int32_t, c_sem_give_isr, _semphr_give_from_isr, (void *s, void *w),
        (s, w))
COEX_FN(int32_t, c_sem_take, _semphr_take, (void *s, uint32_t t), (s, t))
COEX_FN(int32_t, c_sem_give, _semphr_give, (void *s), (s))
COEX_FN(int64_t, c_time, _esp_timer_get_time, (void), ())
COEX_VOID(c_timer_disarm, _timer_disarm, (void *t), (t))
COEX_VOID(c_timer_done, _timer_done, (void *t), (t))
COEX_VOID(c_timer_setfn, _timer_setfn, (void *t, void *f, void *a), (t, f, a))
COEX_VOID(c_timer_arm_us, _timer_arm_us, (void *t, uint32_t us, uint32_t r),
          (t, us, r))

BT_VOID(b_intr_disable, _global_intr_disable, (void), ())
BT_VOID(b_intr_restore, _global_intr_restore, (void), ())
BT_VOID(b_yield, _task_yield, (void), ())
BT_VOID(b_yield_isr, _task_yield_from_isr, (void), ())
BT_FN(void *, b_sem_create, _semphr_create, (uint32_t m, uint32_t i), (m, i))
BT_VOID(b_sem_delete, _semphr_delete, (void *s), (s))
BT_FN(int32_t, b_sem_take_isr, _semphr_take_from_isr, (void *s, void *w),
      (s, w))
BT_FN(int32_t, b_sem_give_isr, _semphr_give_from_isr, (void *s, void *w),
      (s, w))
BT_FN(int32_t, b_sem_take, _semphr_take, (void *s, uint32_t ms), (s, ms))
BT_FN(int32_t, b_sem_give, _semphr_give, (void *s), (s))
BT_FN(void *, b_mutex_create, _mutex_create, (void), ())
BT_VOID(b_mutex_delete, _mutex_delete, (void *m), (m))
BT_FN(int32_t, b_mutex_lock, _mutex_lock, (void *m), (m))
BT_FN(int32_t, b_mutex_unlock, _mutex_unlock, (void *m), (m))
BT_FN(void *, b_queue_create, _queue_create, (uint32_t l, uint32_t i), (l, i))
BT_VOID(b_queue_delete, _queue_delete, (void *q), (q))
BT_FN(int32_t, b_queue_send, _queue_send, (void *q, void *i, uint32_t ms),
      (q, i, ms))
BT_FN(int32_t, b_queue_send_isr, _queue_send_from_isr,
      (void *q, void *i, void *w), (q, i, w))
BT_FN(int32_t, b_queue_recv, _queue_recv, (void *q, void *i, uint32_t ms),
      (q, i, ms))
BT_FN(int32_t, b_queue_recv_isr, _queue_recv_from_isr,
      (void *q, void *i, void *w), (q, i, w))
BT_FN(int32_t, b_task_create, _task_create,
      (void *f, const char *n, uint32_t s, void *p, uint32_t pr, void *h,
       uint32_t c),
      (f, n, s, p, pr, h, c))
BT_VOID(b_task_delete, _task_delete, (void *t), (t))

WIFI_VOID(w_set_intr, _set_intr,
          (int32_t c, uint32_t s, uint32_t n, int32_t p), (c, s, n, p))
WIFI_VOID(w_clear_intr, _clear_intr, (uint32_t s, uint32_t n), (s, n))
WIFI_VOID(w_set_isr, _set_isr, (int32_t n, void *f, void *a), (n, f, a))
WIFI_VOID(w_ints_on, _ints_on, (uint32_t m), (m))
WIFI_VOID(w_ints_off, _ints_off, (uint32_t m), (m))
WIFI_FN(int32_t, w_is_from_isr, _is_from_isr, (void), ())
COEX_FN(int32_t, c_is_in_isr, _is_in_isr, (void), ())
BT_FN(int32_t, b_is_in_isr, _is_in_isr, (void), ())
BT_FN(int32_t, b_int_alloc, _interrupt_alloc,
      (int32_t c, int32_t s, void *h, void *a, void **r), (c, s, h, a, r))
BT_FN(int32_t, b_int_free, _interrupt_free, (void *h), (h))
BT_FN(int32_t, b_int_enable, _interrupt_enable, (void *h), (h))
BT_FN(int32_t, b_int_disable, _interrupt_disable, (void *h), (h))

// ---- Helpers --------------------------------------------------------------

#define FOREVER RADIO_BLOCKING
#define TICK_NS (RADIO_TICK_MS * MS)

// Give the processor up until `condition` holds. A thread above main that is
// ready has already run; the yield lets every runnable thread at main's own
// level run until it waits or ends.
#define YIELD_UNTIL(condition) \
    while (!(condition)) { \
        radio_task_yield(); \
    }

// A task: `entry(arg)` at a FreeRTOS priority (23 is `High`, 5 `Normal`).
static void *make_task(task_entry_t entry, const char *name, uint32_t priority,
                       void *arg) {
    void *handle = NULL;
    if (!w_task_create_pinned((void *)entry, name, 2048, arg, priority,
                              &handle, 0)) {
        return NULL;
    }
    return handle;
}

static int contains(const char *text, const char *needle) {
    for (uint32_t i = 0; text[i] != '\0'; i = i + 1) {
        uint32_t j = 0;
        while (needle[j] != '\0' && text[i + j] == needle[j]) {
            j = j + 1;
        }
        if (needle[j] == '\0') {
            return 1;
        }
    }
    return 0;
}

static int same(const char *a, const char *b) {
    uint32_t i = 0;
    while (a[i] != '\0' && a[i] == b[i]) {
        i = i + 1;
    }
    return a[i] == b[i];
}

// The ring's contents as a string, emptying it.
static char ring_text[2560];

static void take_ring(void) {
    uint32_t n = 0;
    for (;;) {
        uint32_t got = radio_log_read(ring_text + n,
                                      (uint32_t)sizeof ring_text - 1 - n);
        if (got == 0) {
            break;
        }
        n = n + got;
    }
    ring_text[n] = '\0';
}

// ---- Semaphores -----------------------------------------------------------

static void *gate;
static volatile uint32_t high_ready;
static volatile uint32_t high_took;

static void high_task(void *arg) {
    (void)arg;
    high_ready = 1;
    if (w_sem_take(gate, FOREVER)) {
        high_took = 1;
    }
}

static volatile uint32_t order_ready[2];
static volatile uint32_t order_n;
static volatile char order_seen[4];
static void *order_gate;

static void order_task(void *arg) {
    uint32_t id = (uint32_t)(uintptr_t)arg;
    order_ready[id] = 1;
    if (w_sem_take(order_gate, FOREVER)) {
        order_seen[order_n] = (char)('A' + id);
        order_n = order_n + 1;
    }
}

static void semaphores(void) {
    void *s = w_sem_create(1, 0);
    check("sem: created", s != NULL);
    check("sem: a poll of an empty one is refused", w_sem_take(s, 0) == 0);
    check("sem: give", w_sem_give(s) == 1);
    check("sem: a give at its maximum is refused", w_sem_give(s) == 0);
    check("sem: take", w_sem_take(s, 0) == 1);
    check("sem: taken, it is empty", w_sem_take(s, 0) == 0);
    w_sem_delete(s);

    void *counting = w_sem_create(3, 2);
    check("sem: counting takes its two", w_sem_take(counting, 0) == 1 &&
                                             w_sem_take(counting, 0) == 1);
    check("sem: counting, a third is refused", w_sem_take(counting, 0) == 0);
    check("sem: counting gives its three",
          w_sem_give(counting) == 1 && w_sem_give(counting) == 1 &&
              w_sem_give(counting) == 1);
    check("sem: counting, a fourth give is refused",
          w_sem_give(counting) == 0);
    w_sem_delete(counting);

    void *clamped = w_sem_create(1, 5);
    check("sem: an initial count above the maximum is the maximum",
          w_sem_take(clamped, 0) == 1 && w_sem_take(clamped, 0) == 0);
    w_sem_delete(clamped);

    // A timeout waits at least its length, and refuses.
    void *timed = w_sem_create(1, 0);
    uint64_t t0 = radio_now_ns();
    int32_t taken = w_sem_take(timed, 2);
    uint64_t waited = radio_now_ns() - t0;
    check("sem: a timeout is refused", taken == 0);
    check("sem: a timeout waits its ticks", waited >= 2 * TICK_NS);
    check("sem: a timed take that is met returns at once",
          w_sem_give(timed) == 1 && w_sem_take(timed, 2) == 1);
    w_sem_delete(timed);

    // A give wakes a waiter above the giver before the give returns.
    gate = w_sem_create(1, 0);
    high_ready = 0;
    high_took = 0;
    make_task(high_task, "high", 23, NULL);
    check("sem: a High task runs before its creator", high_ready == 1);
    check("sem: it waits", high_took == 0);
    w_sem_give(gate);
    check("sem: the give woke it before returning", high_took == 1);
    check("sem: it took the token", w_sem_take(gate, 0) == 0);
    w_sem_delete(gate);

    // The highest priority takes the first token, whoever came first.
    order_gate = w_sem_create(2, 0);
    order_n = 0;
    make_task(order_task, "order_a", 5, (void *)0);
    YIELD_UNTIL(order_ready[0]);
    make_task(order_task, "order_b", 20, (void *)1);
    check("sem: the second, higher waiter is waiting", order_ready[1] == 1);
    w_sem_give(order_gate);
    check("sem: the higher waiter took the first token",
          order_n == 1 && order_seen[0] == 'B');
    w_sem_give(order_gate);
    YIELD_UNTIL(order_n == 2);
    check("sem: the lower waiter took the second", order_seen[1] == 'A');
    w_sem_delete(order_gate);

    // The coexistence and BLE tables' entries, and the handler forms.
    void *c = c_sem_create(2, 0);
    int32_t woken = 7;
    check("coex sem: a handler's take of an empty one is refused",
          c_sem_take_isr(c, &woken) == 0 && woken == 0);
    woken = 7;
    check("coex sem: a handler's give", c_sem_give_isr(c, &woken) == 1 &&
                                            woken == 0);
    check("coex sem: take", c_sem_take(c, 0) == 1);
    check("coex sem: give and take",
          c_sem_give(c) == 1 && c_sem_take_isr(c, NULL) == 1);
    t0 = radio_now_ns();
    check("coex sem: a timeout is refused", c_sem_take(c, 1) == 0);
    check("coex sem: it waited its tick", radio_now_ns() - t0 >= TICK_NS);
    c_sem_delete(c);

    void *b = b_sem_create(1, 0);
    check("bt sem: a handler's take of an empty one is refused",
          b_sem_take_isr(b, NULL) == 0);
    check("bt sem: a handler's give", b_sem_give_isr(b, &woken) == 1 &&
                                          woken == 0);
    check("bt sem: a give at its maximum is refused", b_sem_give(b) == 0);
    check("bt sem: take", b_sem_take(b, 0) == 1);
    t0 = radio_now_ns();
    check("bt sem: a timeout in milliseconds is refused",
          b_sem_take(b, 30) == 0);
    check("bt sem: it waited its milliseconds", radio_now_ns() - t0 >= 30 * MS);
    b_sem_delete(b);

    // The yields change nothing a caller can see, and never block.
    w_yield_isr();
    c_yield_isr();
    b_yield_isr();
    b_yield();
    end_group("semaphores");
}

// ---- Mutexes --------------------------------------------------------------

static void *mutex;
static void *mutex_go;
static volatile uint32_t mutex_held;
static volatile uint32_t mutex_ended;

static void mutex_task(void *arg) {
    (void)arg;
    w_mutex_lock(mutex);
    mutex_held = 1;
    w_sem_take(mutex_go, FOREVER);
    w_mutex_unlock(mutex);
    mutex_ended = 1;
}

static void mutexes(void) {
    mutex = w_mutex_create();
    check("mutex: created", mutex != NULL);
    check("mutex: lock", w_mutex_lock(mutex) == 1);
    check("mutex: it is recursive", w_mutex_lock(mutex) == 1);
    check("mutex: unlock", w_mutex_unlock(mutex) == 1);
    check("mutex: still held after one unlock of two",
          radio_mutex_lock((struct radio_mutex *)mutex, 0) == 1 &&
              radio_mutex_unlock((struct radio_mutex *)mutex) == 1);
    check("mutex: the last unlock", w_mutex_unlock(mutex) == 1);
    check("mutex: an unlock of a mutex not held is refused",
          w_mutex_unlock(mutex) == 0);
    w_mutex_delete(mutex);

    mutex = w_rmutex_create();
    mutex_go = w_sem_create(1, 0);
    mutex_held = 0;
    mutex_ended = 0;
    make_task(mutex_task, "mutex", 5, NULL);
    YIELD_UNTIL(mutex_held);
    check("mutex: another thread's unlock is refused",
          w_mutex_unlock(mutex) == 0);
    check("mutex: a poll of a held mutex is refused",
          radio_mutex_lock((struct radio_mutex *)mutex, 0) == 0);
    uint64_t t0 = radio_now_ns();
    int taken = radio_mutex_lock((struct radio_mutex *)mutex, 20 * MS);
    uint64_t waited = radio_now_ns() - t0;
    check("mutex: a timeout is refused", taken == 0);
    check("mutex: it waited its time", waited >= 20 * MS);
    check("mutex: the refused wait left the holder as it was",
          mutex_ended == 0);
    // A timed wait of another kind that ends by its deadline leaves nothing
    // behind: the lock wait that follows has no deadline of its own.
    void *idle = w_sem_create(1, 0);
    check("mutex: a timed take of a semaphore ends", w_sem_take(idle, 1) == 0);
    w_sem_delete(idle);
    // The holder ends once main waits for the lock: the hand-off goes to main.
    w_sem_give(mutex_go);
    check("mutex: a lock without a timeout waits for the holder",
          w_mutex_lock(mutex) == 1);
    check("mutex: the holder had ended its hold", mutex_ended == 1);
    check("mutex: main holds it", w_mutex_unlock(mutex) == 1);
    w_mutex_delete(mutex);
    w_sem_delete(mutex_go);

    void *b = b_mutex_create();
    check("bt mutex: lock, lock again, unlock twice",
          b_mutex_lock(b) == 1 && b_mutex_lock(b) == 1 &&
              b_mutex_unlock(b) == 1 && b_mutex_unlock(b) == 1);
    check("bt mutex: a third unlock is refused", b_mutex_unlock(b) == 0);
    b_mutex_delete(b);
    end_group("mutexes");
}

// ---- Queues ---------------------------------------------------------------

static void *queue;
static volatile uint32_t received_ready;
static volatile uint32_t received;
static volatile uint32_t sender_ready;
static volatile uint32_t sender_sent;

static void receiver_task(void *arg) {
    (void)arg;
    uint32_t item = 0;
    received_ready = 1;
    if (w_queue_recv(queue, &item, FOREVER)) {
        received = item;
    }
}

static void sender_task(void *arg) {
    uint32_t item = 33;
    (void)arg;
    sender_ready = 1;
    if (w_queue_send(queue, &item, FOREVER)) {
        sender_sent = 1;
    }
}

static void queues(void) {
    queue = w_queue_create(2, 4);
    check("queue: created", queue != NULL);
    uint32_t a = 11;
    uint32_t b = 22;
    uint32_t c = 33;
    uint32_t got = 0;
    check("queue: two sends", w_queue_send(queue, &a, 0) == 1 &&
                                  w_queue_send(queue, &b, 0) == 1);
    check("queue: a send to a full one is refused",
          w_queue_send(queue, &c, 0) == 0);
    check("queue: it counts its two", w_queue_waiting(queue) == 2);
    check("queue: first in, first out",
          w_queue_recv(queue, &got, 0) == 1 && got == 11);
    check("queue: then the second",
          w_queue_recv(queue, &got, 0) == 1 && got == 22);
    check("queue: a receive from an empty one is refused",
          w_queue_recv(queue, &got, 0) == 0);
    check("queue: it is empty", w_queue_waiting(queue) == 0);

    // The front takes a send ahead of what is queued, and the ring wraps.
    check("queue: send to the back and to the front",
          w_queue_send_back(queue, &a, 0) == 1 &&
              w_queue_send_front(queue, &b, 0) == 1);
    check("queue: the front comes out first",
          w_queue_recv(queue, &got, 0) == 1 && got == 22 &&
              w_queue_recv(queue, &got, 0) == 1 && got == 11);
    uint32_t wrapped_ok = 1;
    for (uint32_t i = 0; i < 7; i = i + 1) {
        uint32_t item = 100 + i;
        got = 0;
        wrapped_ok = wrapped_ok && w_queue_send(queue, &item, 0) == 1 &&
                     w_queue_recv(queue, &got, 0) == 1 && got == item;
    }
    check("queue: its ring wraps", wrapped_ok);

    // A timed receive waits at least its time.
    uint64_t t0 = radio_now_ns();
    int32_t taken = w_queue_recv(queue, &got, 2);
    uint64_t waited = radio_now_ns() - t0;
    check("queue: a timeout is refused", taken == 0);
    check("queue: it waited its ticks", waited >= 2 * TICK_NS);
    w_queue_send(queue, &a, 0);
    w_queue_send(queue, &b, 0);
    t0 = radio_now_ns();
    taken = w_queue_send(queue, &c, 2);
    waited = radio_now_ns() - t0;
    check("queue: a timed send to a full one is refused", taken == 0);
    check("queue: it waited its ticks too", waited >= 2 * TICK_NS);
    w_queue_recv(queue, &got, 0);
    w_queue_recv(queue, &got, 0);

    // The handler forms never wait.
    int32_t woken = 7;
    w_queue_send(queue, &a, 0);
    w_queue_send(queue, &b, 0);
    check("queue: a handler's send to a full one is refused",
          w_queue_send_isr(queue, &c, &woken) == 0 && woken == 0);
    w_queue_recv(queue, &got, 0);
    w_queue_recv(queue, &got, 0);

    // A receiver waits for a send, and a sender for a receive.
    received_ready = 0;
    received = 0;
    make_task(receiver_task, "receiver", 5, NULL);
    YIELD_UNTIL(received_ready);
    check("queue: a waiting receiver has nothing", received == 0);
    uint32_t sent = 77;
    check("queue: send to a waiting receiver",
          w_queue_send(queue, &sent, 0) == 1);
    YIELD_UNTIL(received != 0);
    check("queue: the receiver got the item", received == 77);
    check("queue: it left the queue empty", w_queue_waiting(queue) == 0);

    w_queue_send(queue, &a, 0);
    w_queue_send(queue, &b, 0);
    sender_ready = 0;
    sender_sent = 0;
    make_task(sender_task, "sender", 5, NULL);
    YIELD_UNTIL(sender_ready);
    check("queue: a waiting sender has not sent", sender_sent == 0);
    check("queue: a receive from a full one", w_queue_recv(queue, &got, 0) == 1
                                                 && got == 11);
    YIELD_UNTIL(sender_sent);
    check("queue: the sender's item took the room",
          w_queue_waiting(queue) == 2 && w_queue_recv(queue, &got, 0) == 1 &&
              got == 22 && w_queue_recv(queue, &got, 0) == 1 && got == 33);
    w_queue_delete(queue);
    w_queue_delete(NULL);
    w_delete_queue(NULL);
    b_queue_delete(NULL);
    check("queue: deleting no queue does nothing", 1);

    // Items of other sizes, and the wrapper the Wi-Fi library keeps its queues
    // in.
    void *wrapper = w_create_queue(3, 8);
    check("queue: the Wi-Fi wrapper", wrapper != NULL &&
                                          ((void **)wrapper)[0] != NULL);
    uint64_t pair[2] = {0x1111222233334444ull, 0x5555666677778888ull};
    uint64_t pair_out[2] = {0, 0};
    uint64_t wide = 0x0123456789abcdefull;
    uint64_t wide_out = 0;
    check("queue: eight-byte items",
          w_queue_send(((void **)wrapper)[0], &wide, 0) == 1 &&
              w_queue_recv(((void **)wrapper)[0], &wide_out, 0) == 1 &&
              wide_out == wide);
    w_delete_queue(wrapper);
    void *two = w_queue_create(1, 16);
    check("queue: sixteen-byte items",
          w_queue_send(two, pair, 0) == 1 &&
              w_queue_recv(two, pair_out, 0) == 1 && pair_out[0] == pair[0] &&
              pair_out[1] == pair[1]);
    w_queue_delete(two);

    // BLE's forms count milliseconds.
    void *bq = b_queue_create(1, 4);
    t0 = radio_now_ns();
    check("bt queue: a receive timeout in milliseconds is refused",
          b_queue_recv(bq, &got, 30) == 0);
    check("bt queue: it waited its milliseconds",
          radio_now_ns() - t0 >= 30 * MS);
    check("bt queue: send and receive",
          b_queue_send(bq, &a, 0) == 1 && b_queue_recv(bq, &got, 0) == 1 &&
              got == 11);
    check("bt queue: a handler's send",
          b_queue_send_isr(bq, &b, &woken) == 1 && woken == 0);
    check("bt queue: a handler's send to a full one is refused",
          b_queue_send_isr(bq, &c, &woken) == 0);
    woken = 7;
    check("bt queue: a handler's receive",
          b_queue_recv_isr(bq, &got, &woken) == 1 && got == 22 && woken == 0);
    check("bt queue: a handler's receive from an empty one is refused",
          b_queue_recv_isr(bq, &got, NULL) == 0);
    b_queue_delete(bq);
    end_group("queues");
}

// ---- Event groups ---------------------------------------------------------

static void *group_h;
static volatile uint32_t waiter_ready;
static volatile uint32_t waiter_result;

static void group_waiter(void *arg) {
    (void)arg;
    waiter_ready = 1;
    waiter_result = w_group_wait(group_h, 0x5, 1, 1, FOREVER);
}

static void event_groups(void) {
    void *g = w_group_create();
    check("group: created", g != NULL);
    check("group: set answers the bits", w_group_set(g, 0x3) == 0x3);
    check("group: clear answers the bits before", w_group_clear(g, 0x1) == 0x3);
    check("group: what clear left", w_group_clear(g, 0) == 0x2);
    check("group: a wait for a bit that is set",
          w_group_wait(g, 0x2, 0, 1, 0) == 0x2);
    check("group: a wait for all of two with one set answers what is set",
          w_group_wait(g, 0x6, 0, 1, 0) == 0x2);
    check("group: a wait for any of two", w_group_wait(g, 0x6, 0, 0, 0) == 0x2);
    check("group: a wait that clears on exit",
          w_group_wait(g, 0x2, 1, 1, 0) == 0x2 && w_group_clear(g, 0) == 0);
    check("group: only the low 24 bits are bits",
          w_group_set(g, 0xff000001u) == 0x1);
    w_group_clear(g, 0xffffffffu);
    uint64_t t0 = radio_now_ns();
    w_group_set(g, 0x2);
    uint32_t seen = w_group_wait(g, 0x4, 0, 1, 2);
    uint64_t waited = radio_now_ns() - t0;
    check("group: a timeout answers what is set", seen == 0x2);
    check("group: it waited its ticks", waited >= 2 * TICK_NS);
    w_group_delete(g);

    // A waiter for all of two bits is released by the second, and clears.
    group_h = w_group_create();
    waiter_ready = 0;
    waiter_result = 0;
    make_task(group_waiter, "group", 5, NULL);
    YIELD_UNTIL(waiter_ready);
    w_group_set(group_h, 0x1);
    radio_task_yield();
    check("group: one of two bits does not release a wait for both",
          waiter_result == 0);
    check("group: the set left its bit", w_group_clear(group_h, 0) == 0x1);
    w_group_set(group_h, 0x4);
    YIELD_UNTIL(waiter_result != 0);
    check("group: the wait is answered with both bits", waiter_result == 0x5);
    check("group: it cleared them on exit", w_group_clear(group_h, 0) == 0);
    w_group_delete(group_h);
    end_group("event groups");
}

// ---- Tasks ----------------------------------------------------------------

static void *task_handle_seen;
static void *task_sem_seen;
static volatile uint32_t task_ran;
static volatile uint32_t task_after_delete;

static void identity_task(void *arg) {
    task_handle_seen = w_current_task();
    task_sem_seen = w_thread_sem();
    task_ran = (uint32_t)(uintptr_t)arg;
}

static void deleting_task(void *arg) {
    (void)arg;
    task_ran = task_ran + 1;
    w_task_delete(NULL);
    task_after_delete = 1;
}

static void *cancel_gate;
static volatile uint32_t cancel_ready;
static volatile uint32_t cancel_took;

static void cancel_task(void *arg) {
    (void)arg;
    cancel_ready = 1;
    if (w_sem_take(cancel_gate, FOREVER)) {
        cancel_took = 1;
    }
}

static volatile uint32_t released;
static volatile uint32_t idle_started;
static volatile uint32_t idle_ended;

static void idle_task(void *arg) {
    (void)arg;
    idle_started = idle_started + 1;
    while (!released) {
        radio_task_yield();
    }
    idle_ended = idle_ended + 1;
}

static void *victim_queue;
static volatile uint32_t victim_ready;

static void victim_task(void *arg) {
    uint32_t item = 0;
    (void)arg;
    victim_ready = 1;
    w_queue_recv(victim_queue, &item, FOREVER);
}

static void *lost_gate;
static volatile uint32_t lost_ready[2];
static volatile uint32_t lost_took[2];

static void lost_task(void *arg) {
    uint32_t id = (uint32_t)(uintptr_t)arg;
    lost_ready[id] = 1;
    if (w_sem_take(lost_gate, FOREVER)) {
        lost_took[id] = 1;
    }
}

static void *held_mutex;
static void *held_go;
static volatile uint32_t held_ready;

static void held_task(void *arg) {
    (void)arg;
    w_mutex_lock(held_mutex);
    held_ready = 1;
    w_sem_take(held_go, FOREVER);
}

static void *adopt_gate;
static volatile uint32_t adopt_ready;
static volatile uint32_t adopt_took;

// A thread the adapter did not start, which it meets at its first wait.
static uintptr_t adopt_main(uintptr_t arg) {
    (void)arg;
    adopt_ready = 1;
    if (w_sem_take(adopt_gate, FOREVER)) {
        adopt_took = 1;
    }
    return 0;
}

static volatile uint32_t delayed_ticks;
static volatile uint64_t delayed_ns;

static void delay_task(void *arg) {
    (void)arg;
    uint64_t t0 = radio_now_ns();
    w_task_delay(delayed_ticks);
    delayed_ns = radio_now_ns() - t0;
}

static void tasks(void) {
    take_ring();
    check("task: the largest priority", w_max_priority() == 25);
    check("task: milliseconds to ticks", w_ms_to_tick(100) == 10 &&
                                             w_ms_to_tick(9) == 0);
    void *self = w_current_task();
    check("task: the caller is a task", self != NULL &&
                                            w_current_task() == self);
    void *main_sem = w_thread_sem();
    check("task: a thread's own semaphore is one", main_sem != NULL &&
                                                       w_thread_sem() ==
                                                           main_sem);
    check("task: the thread semaphore starts empty and gives once",
          w_sem_take(main_sem, 0) == 0 && w_sem_give(main_sem) == 1 &&
              w_sem_take(main_sem, 0) == 1);

    // A task is told its own handle, has its own semaphore, and is logged.
    task_ran = 0;
    void *handle = NULL;
    check("task: created",
          w_task_create_pinned((void *)identity_task, "identity", 2048,
                               (void *)5, 5, &handle, 1) == 1);
    check("task: a Normal task waits for main to yield", task_ran == 0);
    YIELD_UNTIL(task_ran);
    check("task: it ran with its argument", task_ran == 5);
    check("task: it saw its own handle", task_handle_seen == handle);
    check("task: its semaphore is not main's", task_sem_seen != NULL &&
                                                   task_sem_seen != main_sem);
    task_ran = 0;
    check("task: created without a core",
          w_task_create((void *)identity_task, "identity2", 2048, (void *)6,
                        23, &handle) == 1);
    check("task: a High task ran before its creator's call returned",
          task_ran == 6);
    int bt_ran_before = task_ran;
    check("task: a BLE task is created",
          b_task_create((void *)identity_task, "bt", 2048, (void *)7, 23,
                        &handle, 0) == 1);
    check("task: a BLE task ran before its creator's call returned",
          task_ran == 7 && bt_ran_before == 6);
    take_ring();
    check("task: its priority, stack, core and band are logged",
          contains(ring_text,
                   "radio: task identity priority 5 stack 2048 core 1 band 2")
              && contains(ring_text, "task identity2 priority 23 stack 2048 "
                                     "core 2147483647 band 3") &&
              contains(ring_text,
                       "task bt priority 23 stack 2048 core 0 band 5"));

    // A task that deletes itself ends there, and its record comes back: far
    // more tasks than records are made one after another.
    task_ran = 0;
    task_after_delete = 0;
    uint32_t made = 0;
    for (uint32_t i = 0; i < 40; i = i + 1) {
        if (make_task(deleting_task, "deleting", 5, NULL) == NULL) {
            break;
        }
        YIELD_UNTIL(task_ran == i + 1);
        made = made + 1;
    }
    check("task: records come back as tasks end", made == 40);
    check("task: nothing ran past a task's own delete",
          task_after_delete == 0);
    take_ring();

    // Another task's delete takes effect at its next wait.
    cancel_gate = w_sem_create(1, 0);
    cancel_ready = 0;
    cancel_took = 0;
    void *victim = make_task(cancel_task, "cancel", 5, NULL);
    YIELD_UNTIL(cancel_ready);
    w_task_delete(victim);
    check("task: a give after the delete is taken by no one",
          w_sem_give(cancel_gate) == 1);
    radio_task_yield();
    check("task: the deleted task left its wait without the token",
          w_sem_take(cancel_gate, 0) == 1 && cancel_took == 0);
    w_sem_delete(cancel_gate);

    // A task deleted while it waits leaves the list it waits on inside the
    // call, so what it waited on can be deleted at once.
    victim_queue = w_queue_create(1, 4);
    victim_ready = 0;
    void *victim_handle = make_task(victim_task, "victim", 5, NULL);
    YIELD_UNTIL(victim_ready);
    check("delete: the victim waits on its queue",
          radio_queue_blocked(victim_queue) == 1);
    w_task_delete(victim_handle);
    check("delete: it left the queue's list inside the call",
          radio_queue_blocked(victim_queue) == 0);
    w_queue_delete(victim_queue);
    void *replacement = w_queue_create(1, 4);
    radio_task_yield();
    uint32_t probe = 5;
    uint32_t probed = 0;
    check("delete: the queue made after it is whole once the victim has run",
          radio_queue_blocked(replacement) == 0 &&
              w_queue_send(replacement, &probe, 0) == 1 &&
              w_queue_recv(replacement, &probed, 0) == 1 && probed == 5);
    w_queue_delete(replacement);

    // A give is not spent on a waiter that was deleted: it reaches the next.
    lost_gate = w_sem_create(1, 0);
    lost_ready[0] = 0;
    lost_ready[1] = 0;
    lost_took[0] = 0;
    lost_took[1] = 0;
    void *lost_first = make_task(lost_task, "lost0", 5, (void *)0);
    YIELD_UNTIL(lost_ready[0]);
    make_task(lost_task, "lost1", 5, (void *)1);
    YIELD_UNTIL(lost_ready[1]);
    w_task_delete(lost_first);
    w_sem_give(lost_gate);
    YIELD_UNTIL(lost_took[1]);
    check("delete: a give went to the waiter that was left",
          lost_took[0] == 0);
    w_sem_delete(lost_gate);

    // A task deleted while it holds a mutex gives it back.
    held_mutex = w_mutex_create();
    held_go = w_sem_create(1, 0);
    held_ready = 0;
    void *holder = make_task(held_task, "holder", 5, NULL);
    YIELD_UNTIL(held_ready);
    check("delete: the mutex is held", radio_mutex_lock(
              (struct radio_mutex *)held_mutex, 0) == 0);
    w_task_delete(holder);
    radio_task_yield();
    check("delete: the deleted holder gave the mutex back",
          radio_mutex_lock((struct radio_mutex *)held_mutex, 0) == 1);
    w_mutex_unlock(held_mutex);
    w_mutex_delete(held_mutex);
    w_sem_delete(held_go);

    // A thread that takes the record of a deleted task starts clean: the
    // mark of the delete does not end it at its first wait.
    cancel_gate = w_sem_create(1, 0);
    cancel_ready = 0;
    void *marked = make_task(cancel_task, "marked", 5, NULL);
    YIELD_UNTIL(cancel_ready);
    w_task_delete(marked);
    radio_task_yield();
    adopt_gate = w_sem_create(1, 0);
    adopt_ready = 0;
    adopt_took = 0;
    uint8_t *adopt_stack = radio_alloc(2048 + 128);
    check("delete: a thread of another kind is made",
          radio_thread_spawn((uintptr_t)adopt_main, 0,
                             (uintptr_t)adopt_stack + 2048 + 128,
                             RADIO_BAND_NORMAL) == 0);
    YIELD_UNTIL(adopt_ready);
    w_sem_give(adopt_gate);
    YIELD_UNTIL(adopt_took);
    check("delete: it took what it waited for", adopt_took == 1);
    w_sem_delete(adopt_gate);
    w_sem_delete(cancel_gate);

    // A stack whose thread is still running is not taken for a new task.
    cancel_gate = w_sem_create(1, 0);
    cancel_ready = 0;
    cancel_took = 0;
    void *parked = make_task(cancel_task, "parked", 5, NULL);
    YIELD_UNTIL(cancel_ready);
    uint8_t *loose = radio_alloc(4096);
    radio_stack_retire(loose, 4096, radio_thread_id(parked));
    task_ran = 0;
    void *fresh = make_task(identity_task, "fresh", 5, (void *)9);
    check("stack: one whose thread runs is not taken",
          fresh != NULL && radio_thread_stack(fresh) != loose);
    YIELD_UNTIL(task_ran == 9);
    w_sem_give(cancel_gate);
    YIELD_UNTIL(cancel_took);
    w_sem_delete(cancel_gate);

    // The records are 24, and a task past them is refused. Each asks for
    // 1024 bytes of stack, which the runtime's own thread start does not fit
    // in: the adapter gives it the least it needs, and says so.
    take_ring();
    released = 0;
    idle_started = 0;
    idle_ended = 0;
    uint32_t created = 0;
    uint32_t refused = 0;
    for (uint32_t i = 0; i < 40; i = i + 1) {
        void *h = NULL;
        if (radio_task_create(RADIO_OWNER_WIFI, idle_task, "idle", 1024, NULL,
                              5, &h, 0)) {
            created = created + 1;
        } else {
            refused = 1;
            break;
        }
    }
    check("task: creation is refused when the records are used", refused == 1);
    void *untouched = (void *)0x1;
    check("task: a refused creation answers -1 and leaves the handle",
          w_task_create_pinned((void *)idle_task, "idle", 1024, NULL, 5,
                               &untouched, 0) == -1 &&
              untouched == (void *)0x1);
    check("task: a good number were made first", created >= 12);
    take_ring();
    check("task: the refusal says what ran out",
          contains(ring_text, "task idle refused: no record left"));
    check("task: a stack below the least a thread starts on is raised, and "
          "the log says so",
          contains(ring_text, "task idle priority 5 stack 1024 core 0 band 2, "
                              "stack raised to 2304"));
    YIELD_UNTIL(idle_started == created);
    released = 1;
    YIELD_UNTIL(idle_ended == created);
    check("task: they ended, and the records are free again",
          make_task(identity_task, "identity3", 5, (void *)8) != NULL);
    YIELD_UNTIL(task_ran == 8);
    take_ring();

    // A stack at or past the least is made as asked, and not said to be raised.
    void *wide = NULL;
    check("task: a stack past the least is made",
          radio_task_create(RADIO_OWNER_WIFI, identity_task, "wide", 4096,
                            (void *)7, 5, &wide, 0) == 1);
    YIELD_UNTIL(task_ran == 7);
    take_ring();
    check("task: and is not said to be raised",
          contains(ring_text, "task wide priority 5 stack 4096 core 0 band 2") &&
              !contains(ring_text, "stack raised"));

    // A delay waits at least its ticks, and none yields.
    delayed_ticks = 3;
    delayed_ns = 0;
    make_task(delay_task, "delay", 5, NULL);
    YIELD_UNTIL(delayed_ns != 0);
    check("task: a delay waits its ticks", delayed_ns >= 3 * TICK_NS);
    w_task_delay(0);
    end_group("tasks");
}

// ---- Software timers ------------------------------------------------------

static uintptr_t timer_a[5];
static uintptr_t timer_b[5];
static uintptr_t timer_c[5];
static uintptr_t timer_d[5];
static uintptr_t timer_x[5];

static void *tsem;
static void *barrier;
static volatile uint32_t fires_a;
static volatile uint32_t fires_b;
static volatile uint32_t fires_c;
static volatile uintptr_t fired_arg;
static volatile struct radio_thread *fired_on;

static void fire_a(void *arg) {
    fires_a = fires_a + 1;
    fired_arg = (uintptr_t)arg;
    fired_on = radio_self();
    w_sem_give(tsem);
}

static void fire_b(void *arg) {
    (void)arg;
    fires_b = fires_b + 1;
}

static void fire_c(void *arg) {
    (void)arg;
    fires_c = fires_c + 1;
}

static volatile uint32_t sequence;
static volatile uint32_t sequence_early;
static volatile uint32_t sequence_late;

static void fire_early(void *arg) {
    (void)arg;
    sequence = sequence + 1;
    sequence_early = sequence;
}

static void fire_late(void *arg) {
    (void)arg;
    sequence = sequence + 1;
    sequence_late = sequence;
    w_sem_give(barrier);
}

static void fire_barrier(void *arg) {
    (void)arg;
    w_sem_give(barrier);
}

// Wait for the barrier timer, which is armed after the timers that must have
// fired or been cancelled and for later than any of them: the timer thread
// runs the timers that are due in order of their deadlines, so by the time
// the barrier's callback runs, every earlier timer has run or never will.
static void wait_barrier(uint32_t ms) {
    w_timer_setfn(timer_d, (void *)fire_barrier, NULL);
    w_timer_arm(timer_d, ms, 0);
    w_sem_take(barrier, FOREVER);
}

static void timers(void) {
    tsem = w_sem_create(64, 0);
    barrier = w_sem_create(64, 0);
    fires_a = 0;
    fires_b = 0;
    fires_c = 0;

    // A one-shot fires on the timer thread with its argument, after at least
    // its delay.
    w_timer_setfn(timer_a, (void *)fire_a, (void *)0x1234);
    // The arm and the read of the count share one section, which the timer
    // thread cannot enter, so no delay of the host lets it fire between.
    void *arm_mux = w_spin_create();
    uint32_t arm_level = w_int_disable(arm_mux);
    uint64_t t0 = radio_now_ns();
    w_timer_arm(timer_a, 20, 0);
    uint32_t fires_at_arm = fires_a;
    w_int_restore(arm_mux, arm_level);
    check("timer: it has not fired as it is armed", fires_at_arm == 0);
    w_sem_take(tsem, FOREVER);
    uint64_t waited = radio_now_ns() - t0;
    check("timer: it fired once", fires_a == 1);
    check("timer: after at least its delay", waited >= 20 * MS);
    check("timer: with its argument", fired_arg == 0x1234);
    check("timer: on a thread of its own",
          fired_on != NULL && fired_on != (volatile struct radio_thread *)
                                              radio_self());

    // A microsecond delay, through the same record.
    t0 = radio_now_ns();
    w_timer_arm_us(timer_a, 20000, 0);
    w_sem_take(tsem, FOREVER);
    check("timer: a delay in microseconds", fires_a == 2 &&
                                                radio_now_ns() - t0 >=
                                                    20 * MS);

    // A periodic timer fires again at its period; a disarm stops it, and
    // nothing fires after.
    t0 = radio_now_ns();
    w_timer_arm(timer_a, 10, 1);
    w_sem_take(tsem, FOREVER);
    w_sem_take(tsem, FOREVER);
    w_sem_take(tsem, FOREVER);
    check("timer: three periods take at least three periods",
          radio_now_ns() - t0 >= 30 * MS);
    void *mux = w_spin_create();
    uint32_t level = w_int_disable(mux);
    w_timer_disarm(timer_a);
    uint32_t stopped_at = fires_a;
    w_int_restore(mux, level);
    wait_barrier(40);
    check("timer: nothing fired after the disarm", fires_a == stopped_at);
    check("timer: it fired at least its three", stopped_at >= 5);
    while (w_sem_take(tsem, 0)) {
    }
    w_sem_take(barrier, 0);

    // A timer disarmed in the same section that armed it, with the timer
    // thread unable to run in between, never fires; one armed beside it does.
    w_timer_setfn(timer_b, (void *)fire_b, NULL);
    w_timer_setfn(timer_c, (void *)fire_c, NULL);
    level = w_int_disable(mux);
    w_timer_arm(timer_b, 1, 0);
    w_timer_arm(timer_c, 1, 0);
    w_timer_disarm(timer_b);
    w_int_restore(mux, level);
    wait_barrier(30);
    check("timer: a cancelled one-shot never fires", fires_b == 0);
    check("timer: one armed beside it did", fires_c == 1);

    // Timers that are all due at once run in order of their deadlines: two
    // are armed in a section that is held past both, so the timer thread
    // meets them together.
    w_timer_done(timer_b);
    w_timer_done(timer_c);
    w_timer_setfn(timer_b, (void *)fire_early, NULL);
    w_timer_setfn(timer_c, (void *)fire_late, NULL);
    sequence = 0;
    t0 = radio_now_ns();
    level = w_int_disable(mux);
    w_timer_arm(timer_c, 2, 0);
    w_timer_arm(timer_b, 1, 0);
    while (radio_now_ns() - t0 < 3 * MS) {
    }
    w_int_restore(mux, level);
    w_sem_take(barrier, FOREVER);
    check("timer: due together, the earlier deadline runs first",
          sequence_early == 1 && sequence_late == 2);
    w_timer_done(timer_b);
    w_timer_done(timer_c);
    w_timer_setfn(timer_b, (void *)fire_b, NULL);
    w_timer_setfn(timer_c, (void *)fire_c, NULL);

    // A second function does not replace the first.
    w_timer_setfn(timer_c, (void *)fire_b, NULL);
    w_timer_arm(timer_c, 1, 0);
    wait_barrier(20);
    check("timer: the first function stays", fires_c == 2 && fires_b == 0);

    // Arming again replaces the schedule.
    w_timer_arm(timer_c, 100000, 0);
    w_timer_arm(timer_c, 5, 0);
    wait_barrier(30);
    check("timer: a rearm replaces the earlier arm", fires_c == 3);

    // A timer armed for earlier than the one the timer thread is parked for
    // wakes it.
    w_timer_arm(timer_b, 100000, 0);
    w_timer_arm(timer_a, 10, 0);
    w_sem_take(tsem, FOREVER);
    check("timer: an earlier arm woke the thread parked for a later one",
          fires_b == 0);
    w_timer_disarm(timer_b);

    // No function is refused, and a timer armed with none does not stall the
    // thread that serves the rest.
    take_ring();
    w_timer_setfn(timer_x, NULL, NULL);
    w_timer_arm(timer_x, 1, 0);
    wait_barrier(20);
    take_ring();
    check("timer: a NULL function is refused, and the timer has none",
          contains(ring_text, "set with no function") &&
              contains(ring_text, "armed with no function"));

    // Done drops the record: a timer armed after it has no function.
    take_ring();
    w_timer_done(timer_c);
    w_timer_arm(timer_c, 1, 0);
    wait_barrier(20);
    check("timer: a timer armed after its done does not fire", fires_c == 3);
    take_ring();
    check("timer: and says so", contains(ring_text, "armed with no function"));

    // The coexistence table's timers.
    void *cmux = w_spin_create();
    c_timer_setfn(timer_b, (void *)fire_b, NULL);
    uint32_t before = fires_b;
    c_timer_arm_us(timer_b, 20000, 0);
    wait_barrier(60);
    check("coex timer: fires", fires_b == before + 1);
    level = w_int_disable(cmux);
    c_timer_arm_us(timer_b, 1, 0);
    c_timer_disarm(timer_b);
    w_int_restore(cmux, level);
    wait_barrier(30);
    check("coex timer: a disarmed one does not", fires_b == before + 1);
    c_timer_done(timer_b);
    w_timer_done(timer_a);
    w_timer_done(timer_d);
    w_spin_delete(cmux);
    w_spin_delete(mux);

    // The time is the clock's, in microseconds.
    int64_t us_before = w_time();
    uint64_t ns_between = radio_now_ns();
    int64_t us_after = c_time();
    uint64_t ns_after = radio_now_ns();
    check("time: it never goes back", us_after >= us_before);
    check("time: it is the clock in microseconds",
          (uint64_t)us_before * 1000 <= ns_between &&
              (uint64_t)us_after * 1000 + 999 >= ns_between &&
              (uint64_t)us_after * 1000 <= ns_after);
    w_sem_delete(tsem);
    w_sem_delete(barrier);
    end_group("timers");
}

// ---- Critical sections ----------------------------------------------------

static void *section_gate;
static volatile uint32_t section_passes;
static volatile uint32_t section_stop;

static void section_task(void *arg) {
    (void)arg;
    for (;;) {
        if (w_sem_take(section_gate, FOREVER)) {
            section_passes = section_passes + 1;
        }
        if (section_stop) {
            return;
        }
    }
}

static void sections(void) {
    section_gate = w_sem_create(8, 0);
    section_passes = 0;
    section_stop = 0;
    make_task(section_task, "section", 23, NULL);

    // Outside a section a give runs the High waiter at once; inside one it
    // waits for the last leave.
    w_sem_give(section_gate);
    check("section: outside one, the woken task ran", section_passes == 1);
    void *mux = w_spin_create();
    check("section: the spin lock is a handle", mux != NULL);
    uint32_t level = w_int_disable(mux);
    check("section: a Wi-Fi disable answers a level", level == 0);
    w_sem_give(section_gate);
    check("section: inside it, the woken task has not run",
          section_passes == 1);
    w_int_restore(mux, level);
    check("section: its restore let it run", section_passes == 2);

    level = w_int_disable(mux);
    uint32_t inner = w_int_disable(mux);
    w_sem_give(section_gate);
    w_int_restore(mux, inner);
    check("section: they nest: one restore of two leaves it held",
          section_passes == 2);
    w_int_restore(mux, level);
    check("section: the last restore leaves it", section_passes == 3);

    b_intr_disable();
    w_sem_give(section_gate);
    check("bt section: held", section_passes == 3);
    b_intr_restore();
    check("bt section: left", section_passes == 4);

    uint32_t phy = phy_enter_critical();
    w_sem_give(section_gate);
    check("phy section: held", section_passes == 4);
    phy_exit_critical(phy);
    check("phy section: left", section_passes == 5);

    // The kinds nest in one another.
    level = w_int_disable(mux);
    b_intr_disable();
    phy = phy_enter_critical();
    w_sem_give(section_gate);
    phy_exit_critical(phy);
    b_intr_restore();
    check("section: three kinds nest, and hold until all are left",
          section_passes == 5);
    w_int_restore(mux, level);
    check("section: and leave with the last", section_passes == 6);

    section_stop = 1;
    w_sem_give(section_gate);
    w_spin_delete(mux);
    w_sem_delete(section_gate);
    end_group("critical sections");
}

// ---- The length of each critical section -----------------------------------

// The count the recorder reads, in the test's hands.
static uint32_t fake_count;

static uint32_t fake_clock(void) {
    return fake_count;
}

// A section of `length` counts entered as the call site `site`.
static void section_at(uintptr_t site, uint32_t length) {
    radio_cs_enter_at((void *)site);
    fake_count = fake_count + length;
    radio_cs_leave();
}

// A library's critical section, entered through the Wi-Fi table's
// `_wifi_int_disable` from this function and left after `length` counts:
// the section is recorded under the address of the call here.
static __attribute__((noinline)) void library_section(void *mux,
                                                      uint32_t length) {
    uint32_t level = w_int_disable(mux);
    fake_count = fake_count + length;
    w_int_restore(mux, level);
}

// A section the recorder is asked about by the address of a function in the
// test, the way `library_section` is: the site lies a call's length into it.
static int site_in(uintptr_t site, void (*function)(void *, uint32_t)) {
    uintptr_t at = (uintptr_t)function;
    return site >= at && site < at + 256;
}

static __attribute__((noinline)) void library_probe(void *mux) {
    library_section(mux, 77);
}

// The same for the BLE controller's global disable and the PHY's critical
// section, which the libraries call directly: each is recorded under the call
// in the function that made it.
static __attribute__((noinline)) void bt_library_section(uint32_t length) {
    radio_bt_global_intr_disable();
    fake_count = fake_count + length;
    radio_bt_global_intr_restore();
}

static __attribute__((noinline)) void phy_library_section(uint32_t length) {
    uint32_t level = phy_enter_critical();
    fake_count = fake_count + length;
    phy_exit_critical(level);
}

static int site_within(uintptr_t site, void (*function)(uint32_t)) {
    uintptr_t at = (uintptr_t)function;
    return site >= at && site < at + 256;
}

// The number after "longest " on the report's line that begins `line`, or
// 0xffffffff when there is none.
static uint32_t longest_in(const char *text, const char *line) {
    for (uint32_t i = 0; text[i] != '\0'; i = i + 1) {
        uint32_t j = 0;
        while (line[j] != '\0' && text[i + j] == line[j]) {
            j = j + 1;
        }
        if (line[j] != '\0') {
            continue;
        }
        const char *at = text + i + j;
        const char *word = " longest ";
        while (*at != '\0' && *at != '\n') {
            uint32_t k = 0;
            while (word[k] != '\0' && at[k] == word[k]) {
                k = k + 1;
            }
            if (word[k] == '\0') {
                uint32_t value = 0;
                for (const char *d = at + k; *d >= '0' && *d <= '9';
                     d = d + 1) {
                    value = value * 10 + (uint32_t)(*d - '0');
                }
                return value;
            }
            at = at + 1;
        }
    }
    return 0xffffffffu;
}

static void section_lengths(void) {
    radio_section_set_clock(fake_clock);
    radio_section_reset();
    check("section lengths: nothing recorded", radio_section_sites() == 0 &&
          radio_section_longest(radio_section_key(0x1000)) == 0);

    // The longest of each call site is kept, whatever the order.
    fake_count = 100;
    section_at(0x1000, 5);
    section_at(0x1000, 9);
    section_at(0x1000, 3);
    section_at(0x2000, 4);
    check("section lengths: the longest of a site is kept",
          radio_section_longest(radio_section_key(0x1000)) == 9);
    check("section lengths: a site's length is its own",
          radio_section_longest(radio_section_key(0x2000)) == 4);
    check("section lengths: each section of a site is counted",
          radio_section_count(radio_section_key(0x1000)) == 3 &&
          radio_section_count(radio_section_key(0x2000)) == 1);
    check("section lengths: two sites", radio_section_sites() == 2);
    check("section lengths: a site never entered has none",
          radio_section_longest(radio_section_key(0x3000)) == 0);

    // A section inside another is part of it: one length, the outer's, under
    // the outer's site.
    radio_cs_enter_at((void *)0x4000);
    fake_count = fake_count + 10;
    radio_cs_enter_at((void *)0x5000);
    fake_count = fake_count + 20;
    radio_cs_leave();
    fake_count = fake_count + 30;
    radio_cs_leave();
    check("section lengths: a nested section is the outer's length",
          radio_section_longest(radio_section_key(0x4000)) == 60);
    check("section lengths: and has none of its own",
          radio_section_longest(radio_section_key(0x5000)) == 0 && radio_section_sites() == 3);

    // The count wraps, as the core's cycle count does, and a length is still
    // the difference.
    fake_count = 0xfffffff0u;
    section_at(0x6000, 0x20);
    check("section lengths: a wrapped count gives the difference",
          radio_section_longest(radio_section_key(0x6000)) == 0x20);

    // The report lists the longest first, a line each, and the ring takes
    // them whole.
    take_ring();
    uint32_t known = radio_section_sites();
    radio_section_report(2);
    take_ring();
    char counted[48] = "radio: sections: ";
    uint32_t used = length(counted);
    uint32_t digits = 1;
    for (uint32_t v = known; v >= 10; v = v / 10) {
        digits = digits + 1;
    }
    for (uint32_t i = digits, v = known; i > 0; i = i - 1, v = v / 10) {
        counted[used + i - 1] = (char)('0' + v % 10);
    }
    counted[used + digits] = '\0';
    check("section lengths: the report counts the sites",
          known >= 4 && contains(ring_text, counted) &&
          contains(ring_text, " call sites"));
    check("section lengths: the longest is first",
          longest_in(ring_text, "radio: section 1: ") == 60 &&
          contains(ring_text, "in 1 sections\n"));
    check("section lengths: the next is second",
          longest_in(ring_text, "radio: section 2: ") == 32);
    check("section lengths: only the top two", !contains(ring_text,
          "radio: section 3:"));
    check("section lengths: nothing was lost, and the report does not say so",
          radio_section_lost() == 0 &&
          !contains(ring_text, " past the table"));

    // A site a library's call makes is the library's call, not the entry's:
    // the address in the function that called the table's entry.
    radio_section_reset();
    fake_count = 0;
    void *mux = w_spin_create();
    library_probe(mux);
    w_spin_delete(mux);
    uintptr_t site = radio_section_site(0);
    check("section lengths: the library's call is in the function that called "
          "the table's entry",
          site_in(site, (void (*)(void *, uint32_t))w_int_disable) ||
          site_in(site, library_section));
    check("section lengths: and not in the entry's own code",
          !(site >= (uintptr_t)radio_wifi_wifi_int_disable &&
            site < (uintptr_t)radio_wifi_wifi_int_disable + 64));
    check("section lengths: with the length the library held it",
          radio_section_longest(site) == 77);

    // The BLE controller's global disable and the PHY's critical section are
    // the library's call too, each in the function that called it.
    radio_section_reset();
    fake_count = 0;
    bt_library_section(31);
    phy_library_section(41);
    check("section lengths: the BLE's call and the PHY's are two sites",
          radio_section_sites() == 2);
    check("section lengths: the PHY's section is in the function that "
          "entered it, with the length it was held",
          site_within(radio_section_site(0), phy_library_section) &&
          radio_section_longest(radio_section_site(0)) == 41);
    check("section lengths: and the BLE's likewise",
          site_within(radio_section_site(1), bt_library_section) &&
          radio_section_longest(radio_section_site(1)) == 31);

    // Sites of equal length rank in table order, whatever the order they were
    // recorded in, and a rank beyond the sites there are has none and ends
    // the report: the ring's own sections are sites too, each of length 0,
    // so there are a few more sites than the two, and far fewer than the
    // report is asked for. The two addresses are in adjacent slots.
    radio_section_reset();
    fake_count = 0;
    section_at(0x2002, 7);
    section_at(0x2000, 7);
    check("section lengths: equal lengths rank in table order",
          radio_section_site(0) == radio_section_key(0x2000) &&
          radio_section_site(1) == radio_section_key(0x2002));
    check("section lengths: a rank past the sites has none",
          radio_section_site(2) == 0 && radio_section_site(31) == 0);
    take_ring();
    radio_section_report(12);
    take_ring();
    check("section lengths: the report ends at the last site",
          contains(ring_text, "radio: section 2: ") &&
          !contains(ring_text, "site 0x0 "));

    // A reset forgets every site, the lengths the sites had, and what was
    // lost.
    radio_section_reset();
    section_at(0x3000, 50);
    radio_section_reset();
    check("section lengths: a reset forgets the sites",
          radio_section_sites() == 0 &&
          radio_section_longest(radio_section_key(0x3000)) == 0 &&
          radio_section_count(radio_section_key(0x3000)) == 0);
    section_at(0x3000, 5);
    check("section lengths: a site recorded after one starts over",
          radio_section_longest(radio_section_key(0x3000)) == 5 &&
          radio_section_count(radio_section_key(0x3000)) == 1 &&
          radio_section_sites() == 1);

    // The table is bounded: a site that finds it full is counted and its
    // length kept apart.
    radio_section_reset();
    for (uintptr_t s = 0; s < 40; s = s + 1) {
        section_at(0x10000 + 2 * s, (uint32_t)(s + 1));
    }
    check("section lengths: the table holds 32 sites",
          radio_section_sites() == 32);
    check("section lengths: the rest are counted",
          radio_section_lost() == 8);
    take_ring();
    radio_section_report(3);
    take_ring();
    check("section lengths: the report says what was lost, and the longest",
          contains(ring_text, " past the table, the longest 40 "));

    // A reset forgets what was lost, the longest of it included.
    radio_section_reset();
    for (uintptr_t s = 0; s < 40; s = s + 1) {
        section_at(0x10000 + 2 * s, 1);
    }
    take_ring();
    radio_section_report(1);
    take_ring();
    check("section lengths: a reset forgets the longest lost",
          radio_section_lost() >= 8 &&
          contains(ring_text, " past the table, the longest 1 "));
    radio_section_reset();
    check("section lengths: and the count of them", radio_section_lost() == 0);
    take_ring();
    radio_section_report(1);
    take_ring();
    check("section lengths: and the report does not say it",
          !contains(ring_text, " past the table"));

    // On the real clock a section held for a time is at least that long: a
    // stalled host can only raise it.
    radio_section_set_clock(NULL);
    radio_section_reset();
    uint64_t begin = radio_now_ns();
    radio_cs_enter_at((void *)0x7000);
    while (radio_now_ns() - begin < 2 * MS) {
    }
    radio_cs_leave();
    check("section lengths: the default clock counts the time held",
          radio_section_longest(radio_section_key(0x7000)) != 0);
    radio_section_reset();
    end_group("section lengths");
}

// ---- The log ring ---------------------------------------------------------

static void ring(void) {
    take_ring();
    check("ring: empty", radio_log_pending() == 0 && radio_log_dropped() == 0);
    check("ring: a line", radio_log_write("radio: one", 10) == 1);
    check("ring: a newline is added", radio_log_pending() == 11);
    check("ring: a line that has its newline gets no second",
          radio_log_write("radio: two\n", 11) == 1 &&
              radio_log_pending() == 22);
    take_ring();
    check("ring: read gives the lines in order",
          same(ring_text, "radio: one\nradio: two\n"));
    check("ring: and empties it", radio_log_pending() == 0);

    // The formats.
    radio_logf("a %s %u %d %x %%", "b", 7u, -5, 255u);
    take_ring();
    check("ring: formats", same(ring_text, "a b 7 -5 ff %\n"));

    // A line that does not fit is dropped whole and counted; the count is
    // written, as a line of its own, ahead of the next line that fits.
    static const char fat[] =
        "radio: a line of one hundred bytes, padded out to its length "
        "with letters that mean nothing at all......";
    uint32_t fat_len = length(fat);
    uint32_t written = 0;
    while (radio_log_write(fat, fat_len)) {
        written = written + 1;
    }
    check("ring: it takes a good many lines before it is full", written >= 10);
    check("ring: the line that did not fit was counted",
          radio_log_dropped() == 1);
    radio_log_write(fat, fat_len);
    radio_log_write(fat, fat_len);
    check("ring: so were the next two", radio_log_dropped() == 3);
    uint32_t held = radio_log_pending();
    check("ring: a dropped line left the ring as it was",
          held == written * (fat_len + 1));
    take_ring();
    check("ring: the lines that fit came out whole", contains(ring_text, fat));
    check("ring: a write after the ring has room",
          radio_log_write("radio: after", 12) == 1);
    check("ring: the drops are cleared", radio_log_dropped() == 0);
    take_ring();
    check("ring: the count comes ahead of the line that fits",
          same(ring_text, "radio: log lines dropped: 3\nradio: after\n"));

    // A line longer than the ring can never be written.
    static char huge[3000];
    for (uint32_t i = 0; i < sizeof huge - 1; i = i + 1) {
        huge[i] = 'x';
    }
    huge[sizeof huge - 1] = '\0';
    check("ring: a line longer than the ring is dropped",
          radio_log_write(huge, length(huge)) == 0 &&
              radio_log_dropped() == 1);
    radio_log_write("radio: next", 11);
    take_ring();
    check("ring: and counted", same(ring_text,
                                    "radio: log lines dropped: 1\n"
                                    "radio: next\n"));

    // A write inside a section is legal and lands once the section is left.
    radio_cs_enter();
    radio_cs_enter();
    check("ring: inside a section", radio_log_write("radio: in", 9) == 1);
    radio_cs_leave();
    radio_cs_leave();
    check("ring: it is there", radio_log_pending() == 10);

    // The console gets what is waiting, in order.
    take_ring();
    static const char line_one[] =
        "SOS radiortos: ring: line one, drained to the console";
    static const char line_two[] = "SOS radiortos: ring: line two";
    radio_log_write(line_one, length(line_one));
    radio_log_write(line_two, length(line_two));
    radio_log_drain();
    check("ring: draining leaves it empty", radio_log_pending() == 0);
    end_group("log ring");
}


// ---- The interrupt lines ----------------------------------------------------
//
// The image binds four lines and starts the two interrupt threads over them
// (`main.saw`), and `radio_intr_test_round` runs one round's checks. The lines
// fire from software: UART0's transmit-empty interrupt, which asserts as soon
// as it is enabled, and the goldfish RTC's alarm, set a moment ahead. A
// handler quiets its device, so the line falls before it is acked. The other
// lines of a round are bound to devices that never raise one.
//
// A level line that is still asserted when the interrupt controller's claim is
// completed is pending again, and is delivered once the line is unmasked, so a
// handler can run once after the device has been quieted. A device here is
// armed by the software that raises it, and a handler that finds it not armed
// has been a spurious one: it quiets the device and returns, and is counted
// apart. Every wait is on a count a handler keeps or the adapter does, never
// on how long a fire takes.

static volatile uintptr_t uart_base;
static volatile uintptr_t second_base;
static volatile uintptr_t system_base;

static volatile uint32_t uart_armed, rtc_armed, spurious;

#if defined(__XTENSA__)

// The ESP32-S3: UART0's transmit-empty interrupt (its enable word, bit 1,
// asserts the line while the FIFO is below its threshold, as it is when empty)
// and timer group 1's timer 0, a level interrupt, armed a few ticks ahead.
// The timer is set up as ESP-IDF's GPTimer does (`tests/irq-latency` says each
// step): it counts the crystal's 40 MHz over a divider of two, so a tick is
// 50 ns.
#define LINE_UART 27u
#define LINE_SECOND 53u
#define TG_CONFIG 0x00u
#define TG_LO 0x04u
#define TG_UPDATE 0x0cu
#define TG_ALARM_LO 0x10u
#define TG_ALARM_HI 0x14u
#define TG_LOAD_LO 0x18u
#define TG_LOAD_HI 0x1cu
#define TG_LOAD 0x20u
#define TG_WDT_CONFIG0 0x48u
#define TG_INT_ENA 0x70u
#define TG_INT_ST 0x78u
#define TG_INT_CLR 0x7cu
#define TG_REGCLK 0xfcu
#define CFG_USE_XTAL 0x00000200u
#define CFG_ALARM_EN 0x00000400u
#define CFG_DIVCNT_RST 0x00001000u
#define CFG_DIVIDER_MASK 0x1fffe000u
#define CFG_DIVIDER_2 0x00004000u
#define CFG_AUTORELOAD 0x20000000u
#define CFG_INCREASE 0x40000000u
#define CFG_EN 0x80000000u
#define ALARM_AHEAD 6000u

static volatile uint32_t *timer_reg(uint32_t offset) {
    return (volatile uint32_t *)(second_base + offset);
}

static void timer_config(uint32_t clear, uint32_t set) {
    *timer_reg(TG_CONFIG) = (*timer_reg(TG_CONFIG) & ~clear) | set;
}

static uint32_t timer_ticks(void) {
    *timer_reg(TG_UPDATE) = 1;
    while (*timer_reg(TG_UPDATE) != 0) {
    }
    return *timer_reg(TG_LO);
}

static void timer_init(void) {
    volatile uint32_t *clock = (volatile uint32_t *)(system_base + 0x018u);
    volatile uint32_t *reset = (volatile uint32_t *)(system_base + 0x020u);
    *clock = *clock | 0x8000u;
    *reset = *reset | 0x8000u;
    *reset = *reset & ~0x8000u;
    *timer_reg(TG_WDT_CONFIG0) = *timer_reg(TG_WDT_CONFIG0) & ~0x4000u;
    *timer_reg(TG_REGCLK) = *timer_reg(TG_REGCLK) | 0x80000000u;
    timer_config(CFG_EN | CFG_AUTORELOAD | CFG_ALARM_EN, 0);
    timer_config(0, CFG_USE_XTAL);
    timer_config(CFG_DIVIDER_MASK, CFG_DIVIDER_2);
    timer_config(0, CFG_DIVCNT_RST);
    *timer_reg(TG_LOAD_LO) = 0;
    *timer_reg(TG_LOAD_HI) = 0;
    *timer_reg(TG_LOAD) = 1;
    timer_config(0, CFG_INCREASE);
    *timer_reg(TG_INT_CLR) = 1;
    *timer_reg(TG_INT_ENA) = *timer_reg(TG_INT_ENA) | 1u;
    timer_config(0, CFG_EN);
}

static void fire_uart(void) {
    uart_armed = 1;
    *(volatile uint32_t *)(uart_base + 0x0cu) = 2;
}

static void fire_uart_stubborn(void) {
    *(volatile uint32_t *)(uart_base + 0x0cu) = 0;
    *(volatile uint32_t *)(uart_base + 0x0cu) = 2;
}

static void quiet_uart(void) {
    *(volatile uint32_t *)(uart_base + 0x0cu) = 0;
}

static void fire_rtc(void) {
    rtc_armed = 1;
    timer_config(CFG_ALARM_EN, 0);
    uint32_t at = timer_ticks() + ALARM_AHEAD;
    *timer_reg(TG_ALARM_HI) = 0;
    *timer_reg(TG_ALARM_LO) = at;
    (void)timer_ticks();
    timer_config(0, CFG_ALARM_EN);
}

static void quiet_rtc(void) {
    timer_config(CFG_ALARM_EN, 0);
    *timer_reg(TG_INT_CLR) = 1;
    while ((*timer_reg(TG_INT_ST) & 1u) != 0) {
    }
}

#else

// The riscv32 `virt` board: UART0's transmit-empty interrupt, the second
// register of the NS16550, and the goldfish RTC's alarm (`TIME_LOW`,
// `TIME_HIGH`, `ALARM_LOW`, `ALARM_HIGH`, `IRQ_ENABLED`, `CLEAR_ALARM`,
// `ALARM_STATUS`, `CLEAR_INTERRUPT`), set 50 microseconds past the clock, in
// nanoseconds.
#define LINE_UART 10u
#define LINE_SECOND 11u

static void timer_init(void) {
}

static void fire_uart(void) {
    uart_armed = 1;
    ((volatile uint8_t *)uart_base)[1] = 2;
}

static void fire_uart_stubborn(void) {
    ((volatile uint8_t *)uart_base)[1] = 0;
    ((volatile uint8_t *)uart_base)[1] = 2;
}

static void quiet_uart(void) {
    ((volatile uint8_t *)uart_base)[1] = 0;
}

static void fire_rtc(void) {
    volatile uint32_t *rtc = (volatile uint32_t *)second_base;
    rtc_armed = 1;
    uint32_t low = rtc[0];
    uint32_t high = rtc[1];
    uint64_t alarm = (((uint64_t)high << 32) | low) + 50000u;
    rtc[4] = 1;
    rtc[3] = (uint32_t)(alarm >> 32);
    rtc[2] = (uint32_t)alarm;
}

static void quiet_rtc(void) {
    volatile uint32_t *rtc = (volatile uint32_t *)second_base;
    rtc[5] = 1;
    rtc[7] = 1;
    rtc[4] = 0;
}

#endif

// The lines of the two devices, for `main.saw` to bind.
uint32_t radio_intr_test_line(uint32_t which) {
    return which == 0 ? LINE_UART : LINE_SECOND;
}

// The windows `main.saw` mapped: UART0's, the second device's, and on the S3
// SYSTEM's (0 on the riscv32 board).
void radio_intr_test_windows(uintptr_t uart, uintptr_t second,
                             uintptr_t system) {
    uart_base = uart;
    second_base = second;
    system_base = system;
    timer_init();
}

// Quiet the device and say whether this run answers a fire that was raised.
static int uart_answers(void) {
    quiet_uart();
    if (!uart_armed) {
        spurious = spurious + 1;
        return 0;
    }
    uart_armed = 0;
    return 1;
}

static int rtc_answers(void) {
    quiet_rtc();
    if (!rtc_armed) {
        spurious = spurious + 1;
        return 0;
    }
    rtc_armed = 0;
    return 1;
}

// What the handlers saw and did, in order, one letter each.
static char trace[16];
static volatile uint32_t trace_length;

static void note(char letter) {
    if (trace_length < sizeof trace - 1) {
        trace[trace_length] = letter;
        trace_length = trace_length + 1;
        trace[trace_length] = '\0';
    }
}

static int trace_is(const char *expected) {
    uint32_t i = 0;
    for (; expected[i] != '\0'; i = i + 1) {
        if (i >= trace_length || trace[i] != expected[i]) {
            return 0;
        }
    }
    return i == trace_length;
}

#define WAIT_FOR(condition) YIELD_UNTIL(condition)

// Whether each `_is_in_isr` answered true inside a handler.
static volatile int seen_wifi, seen_coex, seen_bt;
static volatile uint32_t uart_hits, rtc_hits;

// What a round's logging sink took, and a handler that never quiets its
// source.
#define guard_text ring_text
static uint32_t guard_text_length;
static volatile uint32_t storm_runs;

static void guard_sink(const char *bytes, uintptr_t len) {
    for (uintptr_t i = 0; i < len && guard_text_length < sizeof ring_text - 1;
         i = i + 1) {
        guard_text[guard_text_length] = bytes[i];
        guard_text_length = guard_text_length + 1;
    }
    guard_text[guard_text_length] = '\0';
}

// It leaves the source asserted: the emulated UART raises its line again when
// its enable is written, as a device that was never quieted does.
static void storm_handler(void *argument) {
    (void)argument;
    storm_runs = storm_runs + 1;
    fire_uart_stubborn();
}

static void uart_handler(void *argument) {
    if (!uart_answers()) {
        return;
    }
    seen_wifi = w_is_from_isr();
    seen_coex = c_is_in_isr();
    seen_bt = b_is_in_isr();
    uart_hits = uart_hits + 1;
    note((char)(uintptr_t)argument);
}

static void rtc_handler(void *argument) {
    if (!rtc_answers()) {
        return;
    }
    rtc_hits = rtc_hits + 1;
    note((char)(uintptr_t)argument);
}

// Assumption 2: a handler runs to completion before any task. A BLE task, the
// highest a task is (`Rt1`), spins, yielding at its own level, with the UART's
// interrupt raised; the handler yields in the middle of itself, and the task
// must not have run between its two reads.
static volatile uint32_t spin_count, spin_begin, spin_end, spin_target;

static void spinning_task(void *argument) {
    (void)argument;
    fire_uart();
    while (uart_hits < spin_target) {
        spin_count = spin_count + 1;
        radio_task_yield();
    }
    w_task_delete(NULL);
}

static void completing_handler(void *argument) {
    (void)argument;
    if (!uart_answers()) {
        return;
    }
    spin_begin = spin_count;
    radio_task_yield();
    spin_end = spin_count;
    uart_hits = uart_hits + 1;
}

// Assumption 4: a task a handler wakes runs after the handler returns. The
// task is a BLE task, above main and every other task, and waits on a
// semaphore the handler gives.
static void *wake_sem;

static void waiting_task(void *argument) {
    (void)argument;
    w_sem_take(wake_sem, FOREVER);
    note('T');
}

static void waking_handler(void *argument) {
    (void)argument;
    if (!uart_answers()) {
        return;
    }
    note('H');
    w_sem_give(wake_sem);
    note('h');
}

// Assumption 3: a BT handler preempts a Wi-Fi handler. The Wi-Fi handler
// raises the BT line and waits, spinning, for the BT handler to have run; a
// BT thread that does not outrank it never gets to.
static volatile int bt_done;
static int unrelated;

static void wifi_order_handler(void *argument) {
    (void)argument;
    if (!uart_answers()) {
        return;
    }
    note('W');
    fire_rtc();
    while (!bt_done) {
    }
    note('w');
    uart_hits = uart_hits + 1;
}

static void bt_order_handler(void *argument) {
    (void)argument;
    if (!rtc_answers()) {
        return;
    }
    note('B');
    bt_done = 1;
    note('b');
}

static void begin_round(void) {
    radio_intr_reset();
    trace_length = 0;
    trace[0] = '\0';
    uart_hits = rtc_hits = 0;
    uart_armed = rtc_armed = 0;
    seen_wifi = seen_coex = seen_bt = 0;
}

static void lines_bound(void) {
    check("lines: the four lines are bound", radio_intr_bound() == 4);
    check("lines: they are named", radio_intr_name(RADIO_LINE_MAC)[0] == 'm' &&
                                       radio_intr_name(RADIO_LINE_PWR)[0] == 'p' &&
                                       radio_intr_name(RADIO_LINE_BB)[0] == 'b' &&
                                       radio_intr_name(RADIO_LINE_BLE)[1] == 'l');
}

// The fires the kernel measured are the fires the threads claimed, line by
// line: a thread reads each line's record as it takes the fire.
static void measured(void) {
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        check("lines: every fire taken was measured",
              radio_intr_fires(slot) == radio_intr_claimed(slot));
        check("lines: and the worst of them is kept",
              radio_intr_claimed(slot) == 0 || radio_intr_worst_ns(slot) > 0);
    }
}

// Give the threads a few turns, so a handler that would run anyway has.
static void settle(void) {
    for (int i = 0; i < 4; i = i + 1) {
        radio_task_yield();
    }
}

// Wi-Fi's lines: `mac` on UART0 and `pwr` on the RTC.
static void round_wifi(void) {
    begin_round();
    lines_bound();
    // A line starts off, and a fire before its number is on, or before any
    // handler is registered, is held and not a stop.
    w_set_intr(0, RADIO_SOURCE_WIFI_MAC, 5, 1);
    guard_text_length = 0;
    radio_log_set_sink(guard_sink);
    fire_uart();
    WAIT_FOR(radio_intr_claimed(RADIO_LINE_MAC) == 1);
    settle();
    radio_log_set_sink(NULL);
    check("first fire: the line says it came up, written out by its thread",
          contains(guard_text, "radio: first fire on mac"));
    check("start: a fire with no handler and no `_ints_on` is held",
          radio_intr_ran(RADIO_LINE_MAC) == 0 && uart_hits == 0);
    w_set_isr(5, (void *)uart_handler, (void *)(uintptr_t)'M');
    w_set_intr(0, RADIO_SOURCE_WIFI_PWR, 6, 1);
    w_set_isr(6, (void *)rtc_handler, (void *)(uintptr_t)'P');
    settle();
    check("start: a handler set does not turn the line on", uart_hits == 0);
    w_ints_on((1u << 5) | (1u << 6));
    w_clear_intr(RADIO_SOURCE_WIFI_MAC, 5);
    check("isr: a source of no line and a number past 31 are refused, and "
          "counted",
          radio_intr_refused() == 0 &&
              (w_set_intr(0, 7, 5, 1), radio_intr_refused() == 1) &&
              (w_set_intr(0, RADIO_SOURCE_WIFI_MAC, 32, 1),
               radio_intr_refused() == 2) &&
              (w_set_isr(32, (void *)uart_handler, NULL),
               radio_intr_refused() == 3));

    check("isr: main is not in a handler",
          !w_is_from_isr() && !c_is_in_isr() && !b_is_in_isr());
    WAIT_FOR(uart_hits == 1);
    check("isr: the held fire runs once its number is on, with the handler's "
          "argument",
          trace_is("M"));
    // The history the dump prints: the routes, handlers and masks as the
    // libraries made them, and each line's state.
    guard_text_length = 0;
    radio_log_set_sink(guard_sink);
    radio_intr_dump();
    radio_log_set_sink(NULL);
    check("history: the routes, handlers and masks are told in order",
          contains(guard_text, "set_intr cpu 0 source 0 number 5 priority 1") &&
              contains(guard_text, "set_isr number 5 handler ") &&
              contains(guard_text, "ints_on mask 60") &&
              radio_intr_history_count() >= 5);
    check("history: and each line's state, its number and its handler",
          contains(guard_text, "radio: line mac: source 0 number 5, on, a "
                               "handler is registered, handler ") &&
              contains(guard_text, "radio: line pwr: source 2 number 6, on, a "
                                   "handler is registered") &&
              contains(guard_text, "radio: line bb: source 5 number -1, held "
                                   "(off), no handler registered"));
    check("isr: it is in a handler for all three tables",
          seen_wifi && seen_coex && seen_bt);
    check("isr: and main is not, after it", !w_is_from_isr());
    // Inside the radio's critical section a task is where `!xPortCanYield()`
    // is true: Wi-Fi's and coexistence's entries say so, BLE's does not.
    uint32_t level = w_int_disable(NULL);
    check("isr: in a critical section Wi-Fi's and coexistence's answer true",
          w_is_from_isr() && c_is_in_isr());
    check("isr: and BLE's, `xPortInIsrContext`, answers false", !b_is_in_isr());
    w_int_restore(NULL, level);
    check("isr: after the section all three answer false",
          !w_is_from_isr() && !c_is_in_isr() && !b_is_in_isr());
    fire_rtc();
    WAIT_FOR(rtc_hits == 1);
    check("isr: `pwr` runs its own handler", trace_is("MP"));
    settle();

    // `_ints_off` holds a handler: the thread has the fire and does not run
    // it, and the other line of its group is served meanwhile.
    w_ints_off(1u << 5);
    w_ints_off(1u << 20);
    uint32_t claimed = radio_intr_claimed(RADIO_LINE_MAC);
    fire_uart();
    WAIT_FOR(radio_intr_claimed(RADIO_LINE_MAC) > claimed);
    settle();
    check("ints_off: a fire of a line that is off is claimed and not run",
          uart_hits == 1 && trace_is("MP"));
    fire_rtc();
    WAIT_FOR(rtc_hits == 2);
    check("ints_off: the group's other line is served while it is held",
          uart_hits == 1 && trace_is("MPP"));
    w_ints_on(1u << 5);
    WAIT_FOR(uart_hits == 2);
    check("ints_on: the held handler runs once its line is on",
          trace_is("MPPM"));
    settle();

    // Assumption 2.
    w_set_isr(5, (void *)completing_handler, NULL);
    uart_hits = 0;
    spin_target = 1;
    void *task = NULL;
    check("handler: the spinning BLE task is created",
          b_task_create((void *)spinning_task, "spinner", 2048, NULL, 23, &task,
                        0) == 1);
    WAIT_FOR(uart_hits == 1);
    check("handler: a task did not run between a handler's start and end",
          spin_end == spin_begin);
    settle();

    // Assumption 4.
    w_set_isr(5, (void *)waking_handler, NULL);
    trace_length = 0;
    wake_sem = w_sem_create(1, 0);
    check("handler: the waiting BLE task is created",
          b_task_create((void *)waiting_task, "waiter", 2048, NULL, 23, &task,
                        0) == 1);
    fire_uart();
    WAIT_FOR(trace_length == 3);
    check("handler: a task it wakes runs after it returns", trace_is("HhT"));
    settle();
    w_sem_delete(wake_sem);

    // A storm: a handler that does not quiet its source. The line fires again
    // as soon as it is acknowledged, and its thread, above everything but BT's,
    // would run for ever; the guard holds the line, and main runs again. The
    // window is a second so that a host that fires slowly still counts.
    radio_intr_set_storm(40, 1000000000ull);
    w_set_isr(5, (void *)storm_handler, NULL);
    storm_runs = 0;
    guard_text_length = 0;
    radio_log_set_sink(guard_sink);
    fire_uart_stubborn();
    WAIT_FOR(radio_intr_storms(RADIO_LINE_MAC) == 1);
    radio_log_set_sink(NULL);
    check("storm: a line that fires and fires is held after the guard's number",
          radio_intr_off(RADIO_LINE_MAC) != 0 && storm_runs >= 10 &&
              storm_runs <= 40);
    check("storm: and the fires and the handler are kept",
          radio_intr_storm_fires(RADIO_LINE_MAC) == 41 &&
              radio_intr_storm_handler(RADIO_LINE_MAC) ==
                  (uintptr_t)storm_handler);
    check("storm: the thread says so, written out",
          contains(guard_text, "radio: storm on mac: 41 fires in "));
    check("first fire: told once for a line, not at every fire",
          !contains(guard_text, "radio: first fire on"));
    check("storm: the other line of the group is not held",
          radio_intr_storms(RADIO_LINE_PWR) == 0);
    quiet_uart();
    settle();
    uint32_t runs = storm_runs;
    radio_log_set_sink(NULL);
    check("storm: main ran again, and the held line runs no more",
          storm_runs == runs);
    radio_intr_set_storm(0, 0);
    measured();
}

// Assumption 3: `mac` on UART0 and BT's `bb` on the RTC.
static void round_order(void) {
    begin_round();
    bt_done = 0;
    lines_bound();
    w_set_intr(0, RADIO_SOURCE_WIFI_MAC, 5, 1);
    w_set_isr(5, (void *)wifi_order_handler, NULL);
    w_ints_on(1u << 5);
    void *handle = NULL;
    check("bt: the baseband's interrupt is allocated",
          b_int_alloc(0, RADIO_SOURCE_BT_BB, (void *)bt_order_handler, NULL,
                      &handle) == 0 && handle != NULL);
    fire_uart();
    WAIT_FOR(uart_hits == 1);
    check("order: BT's handler ran inside Wi-Fi's, and ended first",
          trace_is("WBbw"));
    settle();
    measured();
}

// BT's lines: `bb` on UART0 and `ble` on the RTC, through the BLE table.
static void round_bt(void) {
    begin_round();
    lines_bound();
    void *bb = NULL;
    void *ble = NULL;
    check("bt: an allocation names a source of the radio",
          b_int_alloc(0, 3, (void *)uart_handler, NULL, &bb) != 0);
    check("bt: Wi-Fi's source is not BLE's",
          b_int_alloc(0, RADIO_SOURCE_WIFI_MAC, (void *)uart_handler, NULL,
                      &bb) != 0);
    check("bt: `bb` is allocated",
          b_int_alloc(0, RADIO_SOURCE_BT_BB, (void *)uart_handler,
                      (void *)(uintptr_t)'b', &bb) == 0 && bb != NULL);
    check("bt: `ble` is allocated",
          b_int_alloc(0, RADIO_SOURCE_RWBLE, (void *)rtc_handler,
                      (void *)(uintptr_t)'l', &ble) == 0 && ble != NULL);
    fire_uart();
    WAIT_FOR(uart_hits == 1);
    check("bt: an allocated interrupt is on, and runs its handler",
          trace_is("b") && seen_bt);
    settle();
    check("bt: disable is answered", b_int_disable(bb) == 0);
    uint32_t claimed = radio_intr_claimed(RADIO_LINE_BB);
    fire_uart();
    WAIT_FOR(radio_intr_claimed(RADIO_LINE_BB) > claimed);
    settle();
    check("bt: a disabled interrupt's fire is held", uart_hits == 1);
    fire_rtc();
    WAIT_FOR(rtc_hits == 1);
    check("bt: the other line is served meanwhile", uart_hits == 1);
    check("bt: enable is answered", b_int_enable(bb) == 0);
    WAIT_FOR(uart_hits == 2);
    check("bt: the held handler runs once enabled", trace_is("blb"));
    settle();
    // Free disables first: a fire after a free is held and not a stop, and a
    // new allocation, which leaves the interrupt on, runs it.
    check("bt: free is answered", b_int_free(bb) == 0);
    check("bt: free forgets the handler", !radio_intr_handler_set(RADIO_LINE_BB));
    uint32_t hits = uart_hits;
    claimed = radio_intr_claimed(RADIO_LINE_BB);
    fire_uart();
    WAIT_FOR(radio_intr_claimed(RADIO_LINE_BB) > claimed);
    settle();
    check("bt: a fire after a free is held", uart_hits == hits);
    check("bt: alloc with no handler is refused",
          b_int_alloc(0, RADIO_SOURCE_BT_BB, NULL, NULL, &bb) != 0);
    settle();
    check("bt: and leaves the line as it was", uart_hits == hits);
    check("bt: alloc again",
          b_int_alloc(0, RADIO_SOURCE_BT_BB, (void *)uart_handler,
                      (void *)(uintptr_t)'c', &bb) == 0);
    WAIT_FOR(uart_hits == hits + 1);
    check("bt: alloc leaves the interrupt on and runs the held fire",
          trace_is("blbc"));
    settle();
    // Disable, fire, free, alloc, enable: the fire held across the free runs
    // at the allocation, and the enable that follows is harmless.
    check("bt: disable again", b_int_disable(bb) == 0);
    claimed = radio_intr_claimed(RADIO_LINE_BB);
    hits = uart_hits;
    fire_uart();
    WAIT_FOR(radio_intr_claimed(RADIO_LINE_BB) > claimed);
    settle();
    check("bt: the fire is held", uart_hits == hits);
    check("bt: free the disabled line", b_int_free(bb) == 0);
    settle();
    check("bt: it is still held", uart_hits == hits);
    check("bt: alloc once more",
          b_int_alloc(0, RADIO_SOURCE_BT_BB, (void *)uart_handler,
                      (void *)(uintptr_t)'d', &bb) == 0);
    WAIT_FOR(uart_hits == hits + 1);
    check("bt: the held fire runs at the allocation", trace_is("blbcd"));
    check("bt: an enable after it is answered", b_int_enable(bb) == 0);
    settle();
    check("bt: a handle that is no line's is refused",
          b_int_enable(&unrelated) != 0 && b_int_disable(NULL) != 0 &&
              b_int_free(&unrelated) != 0);
    check("bt: free is answered", b_int_free(bb) == 0 &&
                                      b_int_free(ble) == 0);
    measured();
}

// A check of `main.saw`'s that failed, by number.
void radio_intr_test_fail(uintptr_t what) {
    static const char *const names[] = {
        "lines: an interrupt thread that serves has an ID",
        "lines: a thread that is finished is no interrupt thread",
    };
    check(names[what], 0);
    total_failed = total_failed + failed;
    failed = 0;
}

int32_t radio_intr_test_round(uint32_t round) {
    failed = 0;
    switch (round) {
    case 0:
        round_wifi();
        end_group("interrupt lines: Wi-Fi");
        break;
    case 1:
        round_order();
        end_group("interrupt lines: BT over Wi-Fi");
        break;
    default:
        round_bt();
        end_group("interrupt lines: BLE");
        break;
    }
    return total_failed == 0 ? 0 : 1;
}

// ---- The Wi-Fi event queue ------------------------------------------------

WIFI_FN(int32_t, w_event_post, _event_post,
        (const char *b, int32_t id, void *d, size_t n, uint32_t t),
        (b, id, d, n, t))

static const char wifi_base[] = "WIFI_EVENT";
static volatile uint32_t poster_done;

static void poster_task(void *arg) {
    (void)arg;
    // Another thread's post, which the main thread's wait is parked for.
    uint8_t data[2] = {7, 9};
    w_event_post(wifi_base, RADIO_WIFI_EVENT_STA_START, data, sizeof data, 0);
    poster_done = 1;
}

static void wifi_events(void) {
    radio_event_init();
    struct radio_event e;
    check("events: none at the start", radio_event_pending() == 0 &&
                                           !radio_event_take(&e));

    // A post is copied: its id, its size and its data.
    uint8_t data[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    check("events: a post is answered ESP_OK",
          w_event_post(wifi_base, RADIO_WIFI_EVENT_SCAN_DONE, data,
                       sizeof data, 0xffffffffu) == RADIO_ESP_OK);
    data[0] = 99;
    check("events: and queued", radio_event_pending() == 1 &&
                                    radio_event_posted() == 1);
    check("events: take gives it", radio_event_take(&e) == 1);
    check("events: its id", e.id == RADIO_WIFI_EVENT_SCAN_DONE && e.wifi == 1);
    check("events: its size", e.size == 8 && e.kept == 8);
    check("events: its data, as it was when the library posted it",
          e.data[0] == 1 && e.data[7] == 8);
    check("events: its name", same(radio_event_name(&e),
                                   "WIFI_EVENT_SCAN_DONE"));
    check("events: and nothing is left", radio_event_pending() == 0);

    // The base is a string compared by its text: a copy of it is the base.
    char copy[sizeof wifi_base];
    for (uint32_t i = 0; i < sizeof wifi_base; i = i + 1) {
        copy[i] = wifi_base[i];
    }
    w_event_post(copy, RADIO_WIFI_EVENT_STA_STOP, NULL, 0, 0);
    radio_event_take(&e);
    check("events: a base is told by its text", e.wifi == 1 &&
              same(radio_event_name(&e), "WIFI_EVENT_STA_STOP"));
    w_event_post("IP_EVENT", 1, NULL, 0, 0);
    radio_event_take(&e);
    check("events: another base is not a Wi-Fi event",
          e.wifi == 0 && same(radio_event_name(&e), "OTHER_EVENT"));
    w_event_post("WIFI_EVENTS", 1, NULL, 0, 0);
    radio_event_take(&e);
    check("events: a base that begins with the name is another",
          e.wifi == 0);
    w_event_post(NULL, 1, NULL, 0, 0);
    radio_event_take(&e);
    check("events: and a null base", e.wifi == 0);
    w_event_post(wifi_base, RADIO_WIFI_EVENT_MAX, NULL, 0, 0);
    radio_event_take(&e);
    check("events: an id past the last is named ?",
          same(radio_event_name(&e), "?"));
    w_event_post(wifi_base, -1, NULL, 0, 0);
    radio_event_take(&e);
    check("events: and so is a negative one", same(radio_event_name(&e), "?"));
    w_event_post(wifi_base, RADIO_WIFI_EVENT_MAX - 1, NULL, 0, 0);
    radio_event_take(&e);
    check("events: the last id has its name",
          same(radio_event_name(&e), "WIFI_EVENT_AP_WRONG_PASSWORD"));
    w_event_post(wifi_base, 0, NULL, 0, 0);
    radio_event_take(&e);
    check("events: and the first", same(radio_event_name(&e),
                                        "WIFI_EVENT_WIFI_READY"));

    // The data is cut at a record and the cut is counted; data that is not
    // there is no data.
    uint8_t big[100];
    for (uint32_t i = 0; i < sizeof big; i = i + 1) {
        big[i] = (uint8_t)(i + 1);
    }
    uint32_t cut = radio_event_truncated();
    w_event_post(wifi_base, 5, big, sizeof big, 0);
    radio_event_take(&e);
    check("events: a post of more data than a record holds is cut",
          e.size == 100 && e.kept == RADIO_EVENT_DATA &&
              e.data[RADIO_EVENT_DATA - 1] == RADIO_EVENT_DATA);
    check("events: and the cut is counted", radio_event_truncated() == cut + 1);
    w_event_post(wifi_base, 5, big, RADIO_EVENT_DATA, 0);
    radio_event_take(&e);
    check("events: data that fits is not counted as cut",
          e.kept == RADIO_EVENT_DATA && radio_event_truncated() == cut + 1);
    w_event_post(wifi_base, 5, NULL, 12, 0);
    radio_event_take(&e);
    check("events: a size with no data keeps none", e.size == 12 &&
                                                     e.kept == 0);

    // A full queue loses the post, answers the timeout code a post that is
    // told not to wait gets, and counts it; the events in it are whole.
    uint32_t base_posted = radio_event_posted();
    uint32_t base_dropped = radio_event_dropped();
    int32_t last = 0;
    for (uint32_t i = 0; i < RADIO_EVENT_QUEUE; i = i + 1) {
        uint8_t one = (uint8_t)(50 + i);
        last = w_event_post(wifi_base, (int32_t)i, &one, 1, 0);
    }
    check("events: the queue holds its length", last == RADIO_ESP_OK &&
              radio_event_pending() == RADIO_EVENT_QUEUE);
    check("events: a post to a full queue answers ESP_ERR_TIMEOUT",
          w_event_post(wifi_base, 40, NULL, 0, 0) == RADIO_ESP_ERR_TIMEOUT);
    check("events: and does not wait, whatever it is told",
          w_event_post(wifi_base, 41, NULL, 0, 0xffffffffu) ==
              RADIO_ESP_ERR_TIMEOUT);
    check("events: the lost posts are counted",
          radio_event_dropped() == base_dropped + 2 &&
              radio_event_posted() == base_posted + RADIO_EVENT_QUEUE);
    check("events: the full queue is as it was",
          radio_event_pending() == RADIO_EVENT_QUEUE);
    uint32_t in_order = 1;
    for (uint32_t i = 0; i < RADIO_EVENT_QUEUE; i = i + 1) {
        if (!radio_event_take(&e) || e.id != (int32_t)i ||
            e.data[0] != (uint8_t)(50 + i)) {
            in_order = 0;
        }
    }
    check("events: drained, they come in the order they were posted",
          in_order == 1 && radio_event_pending() == 0);
    // The queue wraps: a drained queue takes its length again, past the end of
    // its storage.
    for (uint32_t round = 0; round < 3; round = round + 1) {
        for (uint32_t i = 0; i < RADIO_EVENT_QUEUE - 3; i = i + 1) {
            w_event_post(wifi_base, (int32_t)(round * 10 + i), NULL, 0, 0);
        }
        uint32_t seen_in_order = 1;
        for (uint32_t i = 0; i < RADIO_EVENT_QUEUE - 3; i = i + 1) {
            if (!radio_event_take(&e) || e.id != (int32_t)(round * 10 + i)) {
                seen_in_order = 0;
            }
        }
        check("events: the queue wraps", seen_in_order == 1);
    }

    // The report says what was lost.
    take_ring();
    radio_event_report();
    take_ring();
    check("events: the report counts the posts, the losses and the cuts",
          contains(ring_text, "radio: events: posted ") &&
              contains(ring_text, ", dropped 2, truncated 1"));

    // A post is legal inside a section: it is queued and not parked.
    radio_cs_enter();
    int32_t inside = w_event_post(wifi_base, 3, NULL, 0, 0);
    radio_cs_leave();
    check("events: a post inside a section", inside == RADIO_ESP_OK &&
                                              radio_event_pending() == 1);
    radio_event_take(&e);

    // A log line for an event: its name, id, size and the head of its data.
    uint8_t tag[3] = {0xab, 0x01, 0xff};
    w_event_post(wifi_base, RADIO_WIFI_EVENT_SCAN_DONE, tag, sizeof tag, 0);
    radio_event_take(&e);
    take_ring();
    radio_event_log(&e);
    take_ring();
    check("events: a line names the event",
          same(ring_text, "radio: event WIFI_EVENT_SCAN_DONE id=1 size=3 "
                          "data=ab01ff\n"));

    // A wait that finds one returns at once; one that finds none and has no
    // time polls; one with time waits at least as long as it was given.
    w_event_post(wifi_base, 9, NULL, 0, 0);
    check("events: a wait that finds an event takes it",
          radio_event_wait(&e, 0) == 1 && e.id == 9);
    check("events: a poll that finds none answers 0",
          radio_event_wait(&e, 0) == 0);
    uint64_t before = radio_now_ns();
    check("events: a wait with time and no event answers 0",
          radio_event_wait(&e, 2 * MS) == 0);
    check("events: and has waited at least its time",
          radio_now_ns() - before >= 2 * MS);

    // A wait is parked and another thread's post wakes it.
    poster_done = 0;
    make_task(poster_task, "poster", 5, NULL);
    check("events: a wait is woken by another thread's post",
          radio_event_wait(&e, RADIO_FOREVER) == 1 &&
              e.id == RADIO_WIFI_EVENT_STA_START && e.kept == 2 &&
              e.data[1] == 9);
    YIELD_UNTIL(poster_done == 1);
    end_group("wifi events");
}

// ---- The scan's lines ------------------------------------------------------

static struct radio_ap_record make_record(const char *ssid, uint8_t channel,
                                          int8_t rssi, uint32_t auth) {
    struct radio_ap_record r;
    uint8_t *raw = (uint8_t *)&r;
    for (uint32_t i = 0; i < sizeof r; i = i + 1) {
        raw[i] = 0;
    }
    for (uint32_t i = 0; ssid[i] != '\0' && i < 32; i = i + 1) {
        r.ssid[i] = (uint8_t)ssid[i];
    }
    r.primary = channel;
    r.rssi = rssi;
    r.authmode = auth;
    r.bssid[0] = 0x0a;
    r.bssid[1] = 0x1b;
    r.bssid[2] = 0x2c;
    r.bssid[3] = 0x3d;
    r.bssid[4] = 0x4e;
    r.bssid[5] = 0x5f;
    return r;
}

static void scan_lines(void) {
    check("scan: the authentication modes have their names",
          same(radio_scan_auth_name(0), "OPEN") &&
              same(radio_scan_auth_name(1), "WEP") &&
              same(radio_scan_auth_name(2), "WPA_PSK") &&
              same(radio_scan_auth_name(3), "WPA2_PSK") &&
              same(radio_scan_auth_name(4), "WPA_WPA2_PSK") &&
              same(radio_scan_auth_name(5), "WPA2_ENTERPRISE") &&
              same(radio_scan_auth_name(6), "WPA3_PSK") &&
              same(radio_scan_auth_name(7), "WPA2_WPA3_PSK") &&
              same(radio_scan_auth_name(8), "WAPI_PSK") &&
              same(radio_scan_auth_name(9), "OWE") &&
              same(radio_scan_auth_name(10), "WPA3_ENT_192") &&
              same(radio_scan_auth_name(13), "DPP") &&
              same(radio_scan_auth_name(15), "WPA2_WPA3_ENTERPRISE"));
    check("scan: a mode the library has not been given is UNKNOWN",
          same(radio_scan_auth_name(16), "UNKNOWN") &&
              same(radio_scan_auth_name(0xffffffffu), "UNKNOWN"));

    char out_text[200];
    const uint8_t plain[] = "Cafe Wi-Fi 5";
    check("scan: a printable SSID is as it is",
          radio_scan_escape_ssid(out_text, sizeof out_text, plain, 33) == 12 &&
              same(out_text, "Cafe Wi-Fi 5"));
    const uint8_t quoted[] = "a\"b\\c";
    radio_scan_escape_ssid(out_text, sizeof out_text, quoted, 33);
    check("scan: a quote and a backslash are printable ASCII",
          same(out_text, "a\"b\\c"));
    const uint8_t edges[] = {0x20, 0x7e, 0x1f, 0x7f, 0x80, 0xff, 0x00, 'z'};
    check("scan: a byte outside 0x20 to 0x7e is \\xNN",
          radio_scan_escape_ssid(out_text, sizeof out_text, edges, 33) == 18 &&
              same(out_text, " ~\\x1f\\x7f\\x80\\xff"));
    const uint8_t utf8[] = {'c', 'a', 'f', 0xc3, 0xa9, 0};
    radio_scan_escape_ssid(out_text, sizeof out_text, utf8, 33);
    check("scan: UTF-8 is escaped byte by byte", same(out_text, "caf\\xc3\\xa9"));
    const uint8_t newline[] = {'a', '\n', '\r', '\t', 'b', 0};
    radio_scan_escape_ssid(out_text, sizeof out_text, newline, 33);
    check("scan: a control character cannot make a line of its own",
          same(out_text, "a\\x0a\\x0d\\x09b"));
    const uint8_t empty[] = {0};
    check("scan: an empty SSID is empty",
          radio_scan_escape_ssid(out_text, sizeof out_text, empty, 33) == 0 &&
              out_text[0] == '\0');
    uint8_t full[33];
    for (uint32_t i = 0; i < 32; i = i + 1) {
        full[i] = 'A';
    }
    full[32] = 0;
    check("scan: an SSID of the longest length",
          radio_scan_escape_ssid(out_text, sizeof out_text, full, 33) == 32);
    uint8_t unterminated[8] = {'a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'};
    check("scan: a field with no end is read to its length only",
          radio_scan_escape_ssid(out_text, sizeof out_text, unterminated, 8) ==
              8);
    char small[6];
    check("scan: a small buffer is cut, and the answer is the whole length",
          radio_scan_escape_ssid(small, sizeof small, edges, 33) == 18 &&
              same(small, " ~\\x1"));
    check("scan: a buffer of nothing is not written",
          radio_scan_escape_ssid(NULL, 0, edges, 33) == 18);

    struct radio_ap_record cafe = make_record("Cafe", 6, -57, 3);
    uint32_t n = radio_scan_format(out_text, sizeof out_text, &cafe);
    check("scan: a network's line",
          same(out_text, "radio: B4 network: ssid=\"Cafe\" channel=6 rssi=-57 "
                         "auth=WPA2_PSK bssid=0a:1b:2c:3d:4e:5f") &&
              n == length(out_text));
    struct radio_ap_record hidden = make_record("", 11, -91, 0);
    radio_scan_format(out_text, sizeof out_text, &hidden);
    check("scan: a hidden network has an empty name",
          same(out_text, "radio: B4 network: ssid=\"\" channel=11 rssi=-91 "
                         "auth=OPEN bssid=0a:1b:2c:3d:4e:5f"));
    struct radio_ap_record odd = make_record("a\x01z", 1, 5, 99);
    radio_scan_format(out_text, sizeof out_text, &odd);
    check("scan: an escaped name, a signal above 0 and an unknown mode",
          same(out_text, "radio: B4 network: ssid=\"a\\x01z\" channel=1 "
                         "rssi=5 auth=UNKNOWN bssid=0a:1b:2c:3d:4e:5f"));
    cafe.bssid[0] = 0x00;
    cafe.bssid[5] = 0x07;
    radio_scan_format(out_text, sizeof out_text, &cafe);
    check("scan: an address octet is two digits",
          contains(out_text, "bssid=00:1b:2c:3d:4e:07"));
    char cut[30];
    check("scan: a line that does not fit is cut",
          radio_scan_format(cut, sizeof cut, &cafe) == 29 &&
              same(cut, "radio: B4 network: ssid=\"Cafe"));
    end_group("scan lines");
}

// ---- The rest of the Wi-Fi table and the libraries' hooks -------------------

WIFI_FN(int32_t, w_env_is_chip, _env_is_chip, (void), ())
WIFI_VOID(w_dport_start, _dport_access_stall_other_cpu_start_wrap, (void), ())
WIFI_VOID(w_dport_end, _dport_access_stall_other_cpu_end_wrap, (void), ())
WIFI_VOID(w_apb_request, _wifi_apb80m_request, (void), ())
WIFI_VOID(w_apb_release, _wifi_apb80m_release, (void), ())
WIFI_FN(int32_t, w_get_time, _get_time, (void *t), (t))
WIFI_FN(uint32_t, w_slowclk, _slowclk_cal_get, (void), ())
WIFI_FN(uint32_t, w_log_timestamp, _log_timestamp, (void), ())

extern int net80211_printf(const char *format, ...);
extern int pp_printf(const char *format, ...);
extern int coexist_printf(const char *format, ...);
extern int add_mic_ie_bip(void *p);
extern void ieee80211_free_beacon_eb(void);
extern int ieee80211_pwrsave(void *p1, void *p2);
extern int ieee80211_set_tim(void *p, int arg);
extern int ieee80211_is_bufferable_mmpdu(void *p);
extern void cnx_node_leave(void *p, uint8_t arg);

static uint32_t slow_regs[2];

static uint32_t slow_reader(uintptr_t address) {
    return address == 0x600C002Cu ? slow_regs[0]
           : address == 0x60008054u ? slow_regs[1]
                                    : 0xdeadbeefu;
}

static void log_writev_through_table(uint32_t level, const char *tag,
                                     const char *format, ...) {
    va_list args;
    va_start(args, format);
    void (*writev)(uint32_t, const char *, const char *, va_list) =
        (void (*)(uint32_t, const char *, const char *, va_list))
            g_wifi_osi_funcs._log_writev;
    writev(level, tag, format, args);
    va_end(args);
}

static void wifi_entries(void) {
    check("entries: the chip is a chip", w_env_is_chip() != 0);
    w_dport_start();
    w_dport_end();
    w_apb_request();
    w_apb_release();
    check("entries: the stall and the APB requests do nothing", 1);

    // `os_get_time`: seconds and microseconds from the Monotonic clock.
    struct {
        int64_t sec;
        int32_t usec;
    } t1 = {-1, -1}, t2 = {-1, -1};
    uint64_t lo = radio_now_us();
    check("entries: the time is answered 0", w_get_time(&t1) == 0);
    uint64_t hi = radio_now_us();
    uint64_t composed = (uint64_t)t1.sec * 1000000u + (uint64_t)t1.usec;
    check("entries: and is the clock's microseconds", composed >= lo &&
                                                      composed <= hi);
    check("entries: in seconds and microseconds",
          t1.sec >= 0 && t1.usec >= 0 && t1.usec < 1000000);
    uint64_t start = radio_now_ns();
    while (radio_now_ns() - start < 3 * MS) {
    }
    w_get_time(&t2);
    check("entries: a later time is not an earlier one",
          t2.sec > t1.sec || (t2.sec == t1.sec && t2.usec > t1.usec));
    uint32_t stamp1 = w_log_timestamp();
    uint32_t spin = (uint32_t)(radio_now_ns() / 1000000ull);
    while ((uint32_t)(radio_now_ns() / 1000000ull) == spin) {
    }
    check("entries: the log's timestamp counts milliseconds, forward",
          w_log_timestamp() > stamp1);

    // The slow clock: the crystal's, the register's or the nominal one, a
    // 19-bit period cut to the 12 bits the libraries keep.
    radio_slowclk_set_reader(slow_reader);
    slow_regs[0] = 1u << 26;
    slow_regs[1] = 0x400000u;
    check("entries: the slow clock on the crystal is a microsecond a tick",
          w_slowclk() == 4096u);
    slow_regs[0] = 0;
    check("entries: the slow clock is the calibration, in 12 bits",
          w_slowclk() == (0x400000u >> 7));
    slow_regs[0] = 0xfbffffffu;
    check("entries: only bit 26 chooses the crystal",
          w_slowclk() == (0x400000u >> 7));
    slow_regs[1] = 0;
    check("entries: an uncalibrated clock is the RC oscillator's period",
          w_slowclk() == 30117u);
    radio_slowclk_set_reader(NULL);

    // The log: the library's own line, whole.
    take_ring();
    log_writev_through_table(3, "wifi", "I (%u) %s: mode %d\n", 7u, "wifi", -3);
    take_ring();
    check("entries: the log's line is the library's, newline cut",
          same(ring_text, "I (7) wifi: mode -3\n"));
    log_writev_through_table(3, "wifi",
                             "\033[0;32mI (%u) %s: up\033[0m\n", 8u, "wifi");
    take_ring();
    check("entries: and a colour code is not part of it",
          same(ring_text, "I (8) wifi: up\n"));
    log_writev_through_table(3, "wifi", "\n");
    take_ring();
    check("entries: a log of nothing is no line", ring_text[0] == '\0');
    log_writev_through_table(3, "wifi", "%c%c", 'o', 'k');
    take_ring();
    check("entries: a character", same(ring_text, "ok\n"));
    // `_log_write` is variadic: called through its table with the arguments
    // the library gives it.
    ((void (*)(uint32_t, const char *, const char *, ...))
         g_wifi_osi_funcs._log_write)(3, "wifi", "I (%u) %s: v%d\n", 9u, "wifi",
                                      12);
    take_ring();
    check("entries: the variadic entry takes the library's arguments",
          same(ring_text, "I (9) wifi: v12\n"));

    // The print hooks: `tag: text`, cut as ESP-IDF cuts it.
    take_ring();
    net80211_printf("scan %d done\n", 4);
    pp_printf("rx %s", "ok  \r\n");
    coexist_printf("coex %u\n", 9u);
    take_ring();
    check("entries: the libraries' print hooks name themselves",
          same(ring_text, "net80211: scan 4 done\npp: rx ok\ncoexist: coex 9\n"));
    check("entries: and answer the length formatted",
          net80211_printf("%s\n", "abc") == 4);
    take_ring();
    net80211_printf("\n");
    net80211_printf("x");
    take_ring();
    check("entries: a text with nothing or one character is not logged",
          ring_text[0] == '\0');

    // The hooks the library expects its host to define: no-ops, as ESP-IDF's.
    check("entries: the libraries' hooks answer what ESP-IDF's do",
          add_mic_ie_bip(NULL) == 0 && ieee80211_pwrsave(NULL, NULL) == 0 &&
              ieee80211_set_tim(NULL, 1) == 0 &&
              ieee80211_is_bufferable_mmpdu(NULL) == 0);
    ieee80211_free_beacon_eb();
    cnx_node_leave(NULL, 0);
    end_group("wifi entries");
}

// ---- Coexistence ------------------------------------------------------------

WIFI_FN(int32_t, w_coex_init, _coex_init, (void), ())
WIFI_VOID(w_coex_deinit, _coex_deinit, (void), ())
WIFI_FN(int32_t, w_coex_enable, _coex_enable, (void), ())
WIFI_VOID(w_coex_disable, _coex_disable, (void), ())
WIFI_FN(uint32_t, w_coex_status, _coex_status_get, (void), ())
WIFI_FN(int32_t, w_coex_request, _coex_wifi_request,
        (uint32_t e, uint32_t l, uint32_t d), (e, l, d))
WIFI_FN(int32_t, w_coex_release, _coex_wifi_release, (uint32_t e), (e))
WIFI_FN(int32_t, w_coex_channel, _coex_wifi_channel_set,
        (uint8_t p, uint8_t s), (p, s))
WIFI_FN(int32_t, w_coex_duration, _coex_event_duration_get,
        (uint32_t e, uint32_t *d), (e, d))
WIFI_FN(int32_t, w_coex_pti, _coex_pti_get, (uint32_t e, uint8_t *p), (e, p))
WIFI_VOID(w_coex_bit_clear, _coex_schm_status_bit_clear,
          (uint32_t t, uint32_t s), (t, s))
WIFI_VOID(w_coex_bit_set, _coex_schm_status_bit_set, (uint32_t t, uint32_t s),
          (t, s))
WIFI_FN(int32_t, w_coex_interval_set, _coex_schm_interval_set, (uint32_t i),
        (i))
WIFI_FN(uint32_t, w_coex_interval_get, _coex_schm_interval_get, (void), ())
WIFI_FN(uint8_t, w_coex_period, _coex_schm_curr_period_get, (void), ())
WIFI_FN(void *, w_coex_phase, _coex_schm_curr_phase_get, (void), ())
WIFI_FN(int32_t, w_coex_start_cb, _coex_register_start_cb,
        (int (*cb)(void)), (cb))
WIFI_FN(int32_t, w_coex_restart, _coex_schm_process_restart, (void), ())
WIFI_FN(int32_t, w_coex_register_cb, _coex_schm_register_cb,
        (int t, int (*cb)(int)), (t, cb))
WIFI_FN(int32_t, w_coex_flex_set, _coex_schm_flexible_period_set, (uint8_t p),
        (p))
WIFI_FN(uint8_t, w_coex_flex_get, _coex_schm_flexible_period_get, (void), ())
COEX_FN(int32_t, c_debug_matrix, _debug_matrix_init, (int e, int s, int r),
        (e, s, r))

// What the stand-in library saw: the last call's name and arguments.
static const char *coex_called;
static uint32_t coex_args[3];

static int fake_init(void) {
    coex_called = "init";
    return 11;
}
static void fake_deinit(void) {
    coex_called = "deinit";
}
static int fake_enable(void) {
    coex_called = "enable";
    return 12;
}
static void fake_disable(void) {
    coex_called = "disable";
}
static uint32_t fake_status(uint8_t bitmap) {
    coex_called = "status";
    coex_args[0] = bitmap;
    return 0x55;
}
static int fake_request(uint32_t e, uint32_t l, uint32_t d) {
    coex_called = "request";
    coex_args[0] = e;
    coex_args[1] = l;
    coex_args[2] = d;
    return 13;
}
static int fake_release(uint32_t e) {
    coex_called = "release";
    coex_args[0] = e;
    return 14;
}
static int fake_channel(uint8_t p, uint8_t s) {
    coex_called = "channel";
    coex_args[0] = p;
    coex_args[1] = s;
    return 15;
}
static int fake_duration(uint32_t e, uint32_t *d) {
    coex_called = "duration";
    coex_args[0] = e;
    *d = 77;
    return 16;
}
static int fake_pti(uint32_t e, uint8_t *p) {
    coex_called = "pti";
    coex_args[0] = e;
    *p = 5;
    return 17;
}
static void fake_bit_clear(uint32_t t, uint32_t s) {
    coex_called = "bit_clear";
    coex_args[0] = t;
    coex_args[1] = s;
}
static void fake_bit_set(uint32_t t, uint32_t s) {
    coex_called = "bit_set";
    coex_args[0] = t;
    coex_args[1] = s;
}
static int fake_interval_set(uint32_t i) {
    coex_called = "interval_set";
    coex_args[0] = i;
    return 18;
}
static uint32_t fake_interval_get(void) {
    coex_called = "interval_get";
    return 19;
}
static uint8_t fake_period(void) {
    coex_called = "period";
    return 20;
}
static void *fake_phase(void) {
    coex_called = "phase";
    return (void *)0x1234;
}
static int fake_start_cb(int (*cb)(void)) {
    coex_called = "start_cb";
    coex_args[0] = (uint32_t)(uintptr_t)cb;
    return 21;
}
static int fake_restart(void) {
    coex_called = "restart";
    return 22;
}
static int fake_register_cb(int type, int (*cb)(int)) {
    coex_called = "register_cb";
    coex_args[0] = (uint32_t)type;
    coex_args[1] = (uint32_t)(uintptr_t)cb;
    return 23;
}
static int a_start_callback(void) {
    return 0;
}
static int a_callback(int x) {
    return x;
}

static void coexistence(void) {
    // No library installed: what ESP-IDF's wrappers answer when coexistence
    // is off.
    radio_coex_install(NULL);
    uint32_t duration = 5;
    uint8_t pti = 5;
    check("coex: with no library every member answers its wrapper's default",
          w_coex_init() == 0 && w_coex_enable() == 0 && w_coex_status() == 0 &&
              w_coex_request(1, 2, 3) == 0 && w_coex_release(1) == 0 &&
              w_coex_channel(6, 0) == 0 && w_coex_duration(1, &duration) == 0 &&
              w_coex_pti(1, &pti) == 0 && w_coex_interval_set(3) == 0 &&
              w_coex_interval_get() == 0 && w_coex_period() == 0 &&
              w_coex_phase() == NULL && w_coex_start_cb(a_start_callback) == 0 &&
              w_coex_restart() == 0 &&
              w_coex_register_cb(1, a_callback) == 0);
    w_coex_deinit();
    w_coex_disable();
    w_coex_bit_set(1, 2);
    w_coex_bit_clear(1, 2);
    check("coex: and an argument is left as it was",
          duration == 5 && pti == 5);

    static const struct radio_coex_lib fakes = {
        .init = fake_init,
        .deinit = fake_deinit,
        .enable = fake_enable,
        .disable = fake_disable,
        .status_get = fake_status,
        .wifi_request = fake_request,
        .wifi_release = fake_release,
        .wifi_channel_set = fake_channel,
        .event_duration_get = fake_duration,
        .pti_get = fake_pti,
        .schm_status_bit_clear = fake_bit_clear,
        .schm_status_bit_set = fake_bit_set,
        .schm_interval_set = fake_interval_set,
        .schm_interval_get = fake_interval_get,
        .schm_curr_period_get = fake_period,
        .schm_curr_phase_get = fake_phase,
        .register_start_cb = fake_start_cb,
        .schm_process_restart = fake_restart,
        .schm_register_cb = fake_register_cb,
    };
    radio_coex_install(&fakes);
    coex_called = "";
    check("coex: init is the library's init", w_coex_init() == 11 &&
              same(coex_called, "init"));
    check("coex: enable is the library's enable", w_coex_enable() == 12 &&
              same(coex_called, "enable"));
    w_coex_deinit();
    check("coex: deinit", same(coex_called, "deinit"));
    w_coex_disable();
    check("coex: disable", same(coex_called, "disable"));
    check("coex: status asks for the Wi-Fi's bitmap",
          w_coex_status() == 0x55 && same(coex_called, "status") &&
              coex_args[0] == 1);
    check("coex: a request's three words", w_coex_request(4, 5, 6) == 13 &&
              same(coex_called, "request") && coex_args[0] == 4 &&
              coex_args[1] == 5 && coex_args[2] == 6);
    check("coex: a release", w_coex_release(9) == 14 && coex_args[0] == 9);
    check("coex: the channel's two", w_coex_channel(11, 2) == 15 &&
              coex_args[0] == 11 && coex_args[1] == 2);
    check("coex: the duration is written through",
          w_coex_duration(8, &duration) == 16 && duration == 77 &&
              coex_args[0] == 8);
    check("coex: and the PTI", w_coex_pti(7, &pti) == 17 && pti == 5 &&
                                   coex_args[0] == 7);
    w_coex_bit_clear(3, 4);
    check("coex: a status bit cleared", same(coex_called, "bit_clear") &&
              coex_args[0] == 3 && coex_args[1] == 4);
    w_coex_bit_set(5, 6);
    check("coex: and set", same(coex_called, "bit_set") && coex_args[0] == 5 &&
                               coex_args[1] == 6);
    check("coex: the interval", w_coex_interval_set(90) == 18 &&
              coex_args[0] == 90 && w_coex_interval_get() == 19);
    check("coex: the period and the phase", w_coex_period() == 20 &&
              w_coex_phase() == (void *)0x1234);
    check("coex: the start callback is passed on",
          w_coex_start_cb(a_start_callback) == 21 &&
              coex_args[0] == (uint32_t)(uintptr_t)a_start_callback);
    check("coex: the scheme's restart", w_coex_restart() == 22);
    check("coex: a callback of a type", w_coex_register_cb(2, a_callback) == 23 &&
              coex_args[0] == 2 &&
              coex_args[1] == (uint32_t)(uintptr_t)a_callback);

    // The flexible period is the wrapper's own, whatever the library is: the
    // power management it belongs to is off.
    coex_called = "";
    check("coex: the flexible period is set to nothing and read as 1",
          w_coex_flex_set(7) == 0 && w_coex_flex_get() == 1 &&
              same(coex_called, ""));
    check("coex: the debug matrix is not supported",
          c_debug_matrix(1, 2, 0) == 0x106);
    radio_coex_install(NULL);
    check("coex: a library taken away is gone", w_coex_init() == 0);
    end_group("coexistence");
}

// ---- The kernel objects the adapter counts ---------------------------------

// A task that parks on a semaphore until it is given one: the tasks of the
// higher bands cannot be waited for by yielding, a yield reaching no lower
// level.
static struct radio_sem *obj_sem;

static void obj_task(void *arg) {
    (void)arg;
    idle_started = idle_started + 1;
    radio_sem_take(obj_sem, RADIO_FOREVER);
    idle_ended = idle_ended + 1;
}

static void objects(void) {
    obj_sem = radio_sem_create(8, 0);
    radio_obj_reset();
    check("objects: none at the start", radio_obj_threads_now() == 0 &&
                                         radio_obj_threads_peak() == 0);
    released = 0;
    idle_started = 0;
    idle_ended = 0;
    void *h = NULL;
    int made = radio_task_create(RADIO_OWNER_WIFI, obj_task, "o1", 2304, NULL,
                                 5, &h, 0);
    made += radio_task_create(RADIO_OWNER_WIFI, obj_task, "o2", 2304, NULL, 5,
                              &h, 0);
    made += radio_task_create(RADIO_OWNER_BT, obj_task, "o3", 2304, NULL, 5,
                              &h, 0);
    made += radio_task_create(RADIO_OWNER_TIMER, obj_task, "o4", 2304, NULL, 5,
                              &h, 0);
    check("objects: the four tasks are made", made == 4);
    if (made != 4) {
        end_group("kernel objects");
        return;
    }
    check("objects: each task is counted under its owner",
          radio_obj_now(RADIO_OBJ_WIFI) == 2 &&
              radio_obj_now(RADIO_OBJ_BT) == 1 &&
              radio_obj_now(RADIO_OBJ_TIMER) == 1 &&
              radio_obj_now(RADIO_OBJ_INTR) == 0);
    check("objects: the threads are their sum, and that is the peak",
          radio_obj_threads_now() == 4 && radio_obj_threads_peak() == 4);
    YIELD_UNTIL(idle_started == 4);
    check("objects: running does not change them",
          radio_obj_threads_now() == 4);
    for (uint32_t i = 0; i < 4; i = i + 1) {
        radio_sem_give(obj_sem);
    }
    YIELD_UNTIL(idle_ended == 4 && radio_obj_threads_now() == 0);
    check("objects: a task that ended is no longer counted",
          radio_obj_now(RADIO_OBJ_WIFI) == 0 && radio_obj_now(RADIO_OBJ_BT) == 0 &&
              radio_obj_now(RADIO_OBJ_TIMER) == 0);
    check("objects: and the peak of each is held",
          radio_obj_peak(RADIO_OBJ_WIFI) == 2 &&
              radio_obj_peak(RADIO_OBJ_BT) == 1 &&
              radio_obj_peak(RADIO_OBJ_TIMER) == 1 &&
              radio_obj_threads_peak() == 4);
    released = 0;
    idle_started = 0;
    idle_ended = 0;
    radio_task_create(RADIO_OWNER_WIFI, obj_task, "o5", 2304, NULL, 5, &h, 0);
    YIELD_UNTIL(idle_started == 1);
    check("objects: a later task counts from where the others left it",
          radio_obj_now(RADIO_OBJ_WIFI) == 1 && radio_obj_threads_now() == 1 &&
              radio_obj_peak(RADIO_OBJ_WIFI) == 2);
    radio_sem_give(obj_sem);
    YIELD_UNTIL(idle_ended == 1 && radio_obj_threads_now() == 0);

    // An interrupt thread counts itself, a Waiter and an Event.
    radio_intr_begin(RADIO_GROUP_WIFI);
    check("objects: an interrupt thread holds a Waiter and an Event",
          radio_obj_now(RADIO_OBJ_INTR) == 1 &&
              radio_obj_now(RADIO_OBJ_WAITER) == 1 &&
              radio_obj_now(RADIO_OBJ_EVENT) == 1 &&
              radio_obj_threads_now() == 1);
    radio_intr_unbind(RADIO_GROUP_WIFI);
    check("objects: and gives them back when it is unbound",
          radio_obj_now(RADIO_OBJ_INTR) == 0 &&
              radio_obj_now(RADIO_OBJ_WAITER) == 0 &&
              radio_obj_now(RADIO_OBJ_EVENT) == 0 &&
              radio_obj_peak(RADIO_OBJ_WAITER) == 1 &&
              radio_obj_threads_now() == 0);
    radio_intr_unbind(RADIO_GROUP_WIFI);
    check("objects: a second unbind gives nothing twice",
          radio_obj_now(RADIO_OBJ_WAITER) == 0 && radio_obj_threads_now() == 0);
    radio_obj_sub(RADIO_OBJ_WIFI);
    check("objects: a count does not go below none",
          radio_obj_now(RADIO_OBJ_WIFI) == 0 && radio_obj_threads_now() == 0);

    take_ring();
    radio_obj_report("B4");
    take_ring();
    check("objects: the report",
          same(ring_text, "radio: B4 objects: threads now 0 peak 4 (wifi 2, "
                          "bt 1, timer 1, intr 1); waiters now 0 peak 1; "
                          "events now 0 peak 1\n"));
    radio_obj_reset();
    end_group("kernel objects");
}

// ---- The guards -------------------------------------------------------------

static uint32_t guard_clock;

static uint32_t guard_clock_now(void) {
    return guard_clock;
}

#if defined(__XTENSA__)
#define COUNTS_PER_MS 240000u
#else
#define COUNTS_PER_MS 1000000u
#endif

// Another thread's dump of a thread that is in a table entry, and one that has
// left it.
static void *where_sem;
static volatile uint32_t where_dumped;

static void where_task(void *arg) {
    (void)arg;
    radio_trace_ignore_self();
    radio_rtos_dump();
    where_dumped = 1;
    radio_sem_give(where_sem);
}

// A send whose item is taken, then preempted by the receiver for longer than
// the send's timeout, still answers success: the item was queued before the
// preemption, and the deadline is read only by a wait.
static void *late_queue;

static void late_receiver(void *arg) {
    (void)arg;
    uint32_t item = 0;
    radio_queue_recv(late_queue, &item, RADIO_FOREVER);
    // Longer than the sender's 10 ms timeout, at the level that keeps it from
    // running: only the clock ends it.
    uint64_t start = radio_now_ns();
    while (radio_now_ns() - start < 40 * MS) {
    }
}

// ---- The list of dead stacks ----------------------------------------------

// A stack is listed while its thread is still on it, and handed to a new task
// only once the thread is gone. An entry read before that is asked of the
// kernel is claimed afterwards only if it still holds the same thread's stack:
// a stack taken and listed again by another thread, while the call was away, is
// not the one the call found gone. The hook stands for that other thread.
static volatile uint32_t ended_id;
static volatile uint32_t ended_at;

static void ended_task(void *arg) {
    (void)arg;
    ended_id = (uint32_t)sos_rt_thread_id();
    ended_at = 1;
}

static void relist_as_main(void) {
    radio_stack_relist_as((uint32_t)sos_rt_thread_id());
}

static void dead_stack_group(void) {
    ended_at = 0;
    void *handle = make_task(ended_task, "ended", 5, NULL);
    check("dead stacks: a short task is made", handle != NULL);
    YIELD_UNTIL(ended_at);
    // Its thread is gone when the kernel says so: its stack is then listed.
    while (sos_thread_wake(ended_id) != SOS_STATUS_REVOKED) {
        radio_task_yield();
    }
    uint32_t have = 0;
    radio_stack_set_probe_hook(relist_as_main);
    uint8_t *taken = radio_stack_take(16, &have);
    radio_stack_set_probe_hook(NULL);
    check("dead stacks: an entry listed again for another thread while the "
          "call was away is not handed out", taken == NULL);
    // The entry is as the other thread left it; give it its own id back and
    // the stack is the call's.
    radio_stack_relist_as(ended_id);
    taken = radio_stack_take(16, &have);
    check("dead stacks: with the thread that is gone it is", taken != NULL &&
                                                          have >= 16);
    radio_free(taken);

    // The list full of threads that are gone: a stack to be listed makes room
    // by freeing one. With every entry listed again meanwhile, none is freed.
    uint8_t *mine[40];
    uint32_t listed = 0;
    int full = 0;
    for (uint32_t k = 0; k < 40 && !full; k = k + 1) {
        mine[k] = radio_malloc_internal(16);
        radio_stack_retire(mine[k], 16, ended_id);
        listed = k + 1;
        for (uint32_t j = 0; j < k; j = j + 1) {
            full = full || !radio_stack_is_listed(mine[j]);
        }
    }
    check("dead stacks: the list filled", full);
    uint8_t *extra = radio_malloc_internal(16);
    radio_stack_set_probe_hook(relist_as_main);
    radio_stack_retire(extra, 16, ended_id);
    radio_stack_set_probe_hook(NULL);
    check("dead stacks: no entry listed again meanwhile is freed to make room",
          !radio_stack_is_listed(extra));
    // The list is emptied: every entry is a thread that is gone again, and a
    // take that nothing fits frees them all.
    radio_stack_relist_as(ended_id);
    uint32_t big = 0;
    (void)radio_stack_take(0x7fffffffu, &big);
    check("dead stacks: and the list is emptied", !radio_stack_is_listed(extra));
    radio_free(extra);
    (void)listed;
    end_group("dead stacks");
}

// The adapter's sections cover its state and nothing that calls the kernel
// (sys.h notes each such call that is made inside one). Every group before
// this one ran with the count watched: none made a call. A call made inside a
// section is counted, with its name, and a wake asked for inside one runs after
// its last leave.
static uint32_t traps_baseline;

// What `radio_section_defer` is asked to call: counts, and whether a call was
// made inside a section.
static uint32_t defer_calls;
static uint32_t defer_other_calls;
static uint32_t defer_inside;

static void defer_probe(void) {
    defer_calls = defer_calls + 1;
    if (radio_in_section()) {
        defer_inside = defer_inside + 1;
    }
}

static void defer_other(void) {
    defer_other_calls = defer_other_calls + 1;
    if (radio_in_section()) {
        defer_inside = defer_inside + 1;
    }
}

static void traps_group(void) {
    check("every group before this one made no kernel call inside a section",
          radio_section_traps() == 0);
    uint32_t before = radio_section_traps();
    radio_cs_enter();
    radio_section_wake((uintptr_t)sos_rt_thread_id());
    check("a wake asked for inside a section is not made inside it",
          radio_section_traps() == before);
    sos_thread_wake((uintptr_t)sos_rt_thread_id());
    check("a kernel call made inside a section is counted",
          radio_section_traps() == before + 1);
    check("and named", same(radio_section_trap_last(), "sos_thread_wake"));
    radio_cs_leave();
    sos_thread_wake((uintptr_t)sos_rt_thread_id());
    check("a call outside a section is not counted",
          radio_section_traps() == before + 1);
    // A call asked for inside a section is made after its last leave, once.
    defer_calls = 0;
    defer_inside = 0;
    radio_section_defer(defer_probe);
    check("a deferred call asked for outside a section is made at once",
          defer_calls == 1 && defer_inside == 0);
    radio_cs_enter();
    radio_cs_enter();
    radio_section_defer(defer_probe);
    radio_section_defer(defer_probe);
    radio_section_defer(defer_other);
    check("a deferred call asked for inside a section is not made inside it",
          defer_calls == 1 && defer_other_calls == 0);
    radio_cs_leave();
    check("nor at the leave of a section inside another",
          defer_calls == 1 && defer_other_calls == 0);
    radio_cs_leave();
    check("it is made at the last leave, once however often it was asked for",
          defer_calls == 2 && defer_other_calls == 1);
    check("outside every section", defer_inside == 0);
    radio_cs_enter();
    radio_cs_leave();
    check("and a later section does not make it again",
          defer_calls == 2 && defer_other_calls == 1);
    check("the section made no kernel call asking for it",
          radio_section_traps() == before + 1);
    // The wake that was deferred set this thread's latch; a wakeable park
    // answers it at once, which the later groups' threads would otherwise find.
    sos_rt_wait_until(UINT64_MAX);
    (void)sos_park();
    sos_rt_wait_clear();
    traps_baseline = radio_section_traps();
    end_group("section traps");
}

static void where_group(void) {
    late_queue = radio_queue_create(1, 4);
    uint32_t item = 7;
    make_task(late_receiver, "late", 23, NULL);
    // The receiver (High) runs at once and parks on the empty queue.
    int sent = radio_queue_send(late_queue, &item, 0, 10 * MS);
    check("queue: a send preempted by its receiver past its timeout still "
          "succeeds", sent == 1);
    radio_queue_delete(late_queue);
    radio_self_name("main");
    where_sem = w_sem_create(1, 0);
    (void)w_sem_create(1, 0);
    guard_text_length = 0;
    radio_log_set_sink(guard_sink);
    radio_rtos_dump();
    radio_log_set_sink(NULL);
    check("where: a thread that has left an entry says which and how long ago",
          contains(guard_text, "radio: thread main id ") &&
              contains(guard_text, "not in the adapter (last left "
                                  "radio_wifi_semphr_create "));
    where_dumped = 0;
    guard_text_length = 0;
    radio_log_set_sink(guard_sink);
    make_task(where_task, "where", 5, NULL);
    w_sem_take(where_sem, 0xffffffffu);
    radio_log_set_sink(NULL);
    check("where: the other thread's dump was made while this one waited",
          where_dumped == 1);
    check("where: and says this thread is in the table's take, with what it "
          "waits on",
          contains(guard_text, "radio: thread main id ") &&
              contains(guard_text, ": in radio_wifi_semphr_take for ") &&
              contains(guard_text, "radio:   parked on semaphore ") &&
              contains(guard_text, "radio: thread where id "));
    radio_sem_delete(where_sem);
    end_group("where");
}

static void guards(void) {
    check("watchdog: the watchdog is at Rt3, above every other owner",
          radio_band(RADIO_OWNER_WATCHDOG, 22) == RADIO_BAND_RT3 &&
              RADIO_BAND_RT3 == 7u &&
              radio_band(RADIO_OWNER_TIMER, 22) == RADIO_BAND_RT0 &&
              radio_band(RADIO_OWNER_BT, 22) == RADIO_BAND_RT1);
    take_ring();
    radio_section_set_clock(guard_clock_now);
    guard_clock = 1000;
    check("section: outside a section nothing is held",
          radio_section_held_check(50) == 0);
    radio_cs_enter();
    guard_clock = 1000 + 40 * COUNTS_PER_MS;
    check("section: one held less than the limit is not told",
          radio_section_held_check(50) == 0);
    guard_clock = 1000 + 60 * COUNTS_PER_MS;
    check("section: one held more is", radio_section_held_check(50) == 1);
    take_ring();
    check("section: and said, with its length, thread and site",
          contains(ring_text, "radio: section held 60 ms by thread ") &&
              contains(ring_text, " at site "));
    check("section: once for each section",
          radio_section_held_check(50) == 1 && radio_log_pending() == 0);
    radio_cs_leave();
    check("section: and not when it is left", radio_section_held_check(50) == 0);
    radio_cs_enter();
    guard_clock = guard_clock + 70 * COUNTS_PER_MS;
    check("section: the next section is told again",
          radio_section_held_check(50) == 1 && radio_log_pending() != 0);
    radio_cs_leave();
    radio_section_set_clock(NULL);
    radio_section_reset();
    take_ring();
    end_group("guards");
}

int32_t radio_rtos_test(void) {
    // Before any round has reset them, the lines are as the process starts.
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        check("lines: a line starts off", radio_intr_off(slot) != 0);
    }
    end_group("interrupt lines: start");
    semaphores();
    mutexes();
    queues();
    event_groups();
    tasks();
    timers();
    sections();
    section_lengths();
    ring();
    wifi_events();
    scan_lines();
    wifi_entries();
    coexistence();
    objects();
    where_group();
    guards();
    dead_stack_group();
    traps_group();
    return total_failed == 0 ? 0 : 1;
}

// The last line of the run, after the interrupt rounds.
int32_t radio_rtos_finish(void) {
    check("no kernel call was made inside a section, in any group or round",
          radio_section_traps() == traps_baseline);
    end_group("sections held no kernel call");
    out("SOS radiortos: done\n");
    return total_failed == 0 ? 0 : 1;
}
