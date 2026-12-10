// The adapter's RTOS objects over sawos primitives: park and wake for every
// wait, `sos.Lock` for the mutexes, the section for the state.
//
// A thread that must wait for an object joins that object's wait list, in
// order of FreeRTOS priority and then of arrival, leaves the section and
// parks on its wait word. A thread that changes the object wakes the first
// thread on the list, which has left it, and the woken thread tries again
// from the top: a wake is only a hint that the object may have changed. A
// wake made before the park is latched by the kernel and answers the next
// park at once, so none is lost between a waiter's check and its park, and a
// wake no one was waiting for (a waiter that timed out as the giver woke it)
// costs the next wait one more look. A thread that tries again after a wake
// or a timeout always takes what is there before it gives up, so a woken
// waiter that also timed out never leaves a wake it consumed unanswered.

#include <stddef.h>
#include <stdint.h>

#include "radio.h"
#include "rtos.h"
#include "sys.h"

// ---- Time -----------------------------------------------------------------

// The Monotonic clock in nanoseconds.
uint64_t radio_now_ns(void) {
    return (uint64_t)__saw_rt_clock_monotonic_nanos();
}

// Nanoseconds as microseconds, without a 64-bit division: the long division
// takes 16 bits at a time, so every step divides 32 bits.
static uint64_t div1000(uint64_t value) {
    uint64_t quotient = 0;
    uint32_t remainder = 0;
    for (int shift = 48; shift >= 0; shift = shift - 16) {
        uint32_t limb = (uint32_t)(value >> shift) & 0xffffu;
        uint32_t current = (remainder << 16) | limb;
        quotient = (quotient << 16) | (uint64_t)(current / 1000u);
        remainder = current % 1000u;
    }
    return quotient;
}

uint64_t radio_now_us(void) {
    return div1000(radio_now_ns());
}

uint64_t radio_ticks_ns(uint32_t ticks) {
    if (ticks == RADIO_BLOCKING) {
        return RADIO_FOREVER;
    }
    return (uint64_t)ticks * (uint64_t)(RADIO_TICK_MS * 1000000u);
}

uint64_t radio_ms_ns(uint32_t ms) {
    if (ms == RADIO_BLOCKING) {
        return RADIO_FOREVER;
    }
    return (uint64_t)ms * 1000000u;
}

// `now` plus `timeout_ns`, or `RADIO_FOREVER` when the sum passes it.
static uint64_t deadline_after(uint64_t now, uint64_t timeout_ns) {
    if (timeout_ns >= RADIO_FOREVER - now) {
        return RADIO_FOREVER;
    }
    return now + timeout_ns;
}

static void copy(void *to, const void *from, uint32_t n) {
    uint8_t *d = to;
    const uint8_t *s = from;
    for (uint32_t i = 0; i < n; i = i + 1) {
        d[i] = s[i];
    }
}

// ---- Threads and wait lists -----------------------------------------------

#define MAX_THREADS 24u

enum { SLOT_FREE = 0, SLOT_MADE = 1, SLOT_LIVE = 2 };

struct radio_waitq {
    struct radio_thread *head;
};

// The lock word comes first: `sos.Lock`'s word must be word-aligned, and it
// holds the holder's thread ID while the holder has it.
struct radio_mutex {
    uintptr_t word;
    struct radio_thread *owner;
    uint32_t depth;
    // The next mutex the owner holds.
    struct radio_mutex *held_next;
};

struct radio_thread {
    uint32_t state;
    // The kernel's ID, set before `state` is `SLOT_LIVE`.
    uint32_t id;
    uint32_t priority;
    // The list the thread waits on, and its place there.
    struct radio_waitq *queued;
    struct radio_thread *link;
    // Set by whoever lets a wait end that carries a result with it.
    uint32_t signalled;
    uint32_t result;
    // An event group wait's request.
    uint32_t want;
    uint32_t wait_all;
    uint32_t clear_on_exit;
    // Set by `radio_task_delete` from another thread.
    uint32_t cancel;
    void (*entry)(void *);
    void *param;
    struct radio_sem *own_sem;
    // The mutexes the thread holds, newest first.
    struct radio_mutex *held;
    // The stack the task runs on.
    uint8_t *stack;
    uint32_t stack_bytes;
    // The kind of thread it is counted as (`radio_obj`).
    uint32_t kind;
    // The band it was made at (0 for a thread the adapter did not make).
    uint32_t band;
    // What it is parked on, for the dump: the kind of object and its address,
    // both NULL when it is not.
    const char *wait_kind;
    const void *wait_object;
    // The adapter entry the thread is in and since when (the cycle count), how
    // deep it is in them, and the last it left and when.
    const char *where;
    uint32_t where_at;
    uint32_t where_depth;
    const char *left;
    uint32_t left_at;
    char name[16];
};

static struct radio_thread threads[MAX_THREADS];

// The stacks of tasks that have ended. A thread cannot free the stack it is
// still on, so the stack waits here with its thread's ID, and a task made
// later takes it once the kernel says that thread is gone: a wake of an ID
// answers `Revoked` only when no thread has it.
struct dead_stack {
    uint8_t *stack;
    uint32_t bytes;
    uint32_t id;
};

static struct dead_stack dead_stacks[MAX_THREADS];

static struct radio_thread *claim_slot(void) {
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        if (threads[i].state == SLOT_FREE) {
            // A record comes out as no thread has had it: nothing of the last
            // task (a delete's mark, its priority, its place in a list) stays.
            uint8_t *bytes = (uint8_t *)&threads[i];
            for (uint32_t j = 0; j < sizeof threads[i]; j = j + 1) {
                bytes[j] = 0;
            }
            threads[i].state = SLOT_MADE;
            return &threads[i];
        }
    }
    return NULL;
}

struct radio_thread *radio_self(void) {
    uint32_t id = (uint32_t)sos_rt_thread_id();
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        if (threads[i].state == SLOT_LIVE && threads[i].id == id) {
            return &threads[i];
        }
    }
    // A thread the adapter did not start: the process's main thread, or one
    // of an image's own.
    radio_core_check();
    radio_cs_enter();
    struct radio_thread *self = claim_slot();
    if (self == NULL) {
        radio_stop("radio threads: no record left");
    }
    self->id = id;
    self->state = SLOT_LIVE;
    // The first thread the adapter meets that it did not start is the main one.
    static int main_known;
    static const char main_name[] = "main";
    static const char other_name[] = "thread";
    const char *name = main_known ? other_name : main_name;
    main_known = 1;
    for (uint32_t i = 0; name[i] != '\0'; i = i + 1) {
        self->name[i] = name[i];
    }
    radio_cs_leave();
    return self;
}

static struct radio_thread *self_fast(void);

const char *radio_current_entry(void) {
    struct radio_thread *t = self_fast();
    return t->where != NULL ? t->where : "no entry";
}

void radio_self_wait(const char *kind, const void *object) {
    struct radio_thread *self = radio_self();
    self->wait_kind = kind;
    self->wait_object = object;
}

void radio_self_name(const char *name) {
    struct radio_thread *self = radio_self();
    radio_cs_enter();
    uint32_t i = 0;
    for (; name[i] != '\0' && i < sizeof self->name - 1; i = i + 1) {
        self->name[i] = name[i];
    }
    self->name[i] = '\0';
    radio_cs_leave();
}

uint32_t radio_cycles(void) {
#if defined(__XTENSA__)
    uint32_t count;
    __asm__ volatile("rsr.ccount %0" : "=a"(count));
    return count;
#else
    return (uint32_t)__saw_rt_clock_monotonic_nanos();
#endif
}

// A thread's record without the scan of every record, for the marks that every
// entry makes: the records the last threads to call were found at, by ID.
static struct {
    uint32_t id;
    struct radio_thread *thread;
} recent[8];

static struct radio_thread *self_fast(void) {
    uint32_t id = (uint32_t)sos_rt_thread_id();
    struct radio_thread *t = recent[id & 7].thread;
    if (t != NULL && recent[id & 7].id == id && t->id == id &&
        t->state == SLOT_LIVE) {
        return t;
    }
    t = radio_self();
    recent[id & 7].id = id;
    recent[id & 7].thread = t;
    return t;
}

struct radio_mark radio_mark_enter(const char *name) {
    struct radio_thread *t = self_fast();
    if (t->where_depth == 0) {
        t->where = name;
        t->where_at = radio_cycles();
    }
    t->where_depth = t->where_depth + 1;
    struct radio_mark mark = {t};
    return mark;
}

void radio_mark_leave(struct radio_mark *mark) {
    struct radio_thread *t = mark->thread;
    t->where_depth = t->where_depth - 1;
    if (t->where_depth == 0) {
        t->left = t->where;
        t->left_at = radio_cycles();
        t->where = NULL;
    }
}

void radio_wait_begin(const char *what) {
    struct radio_thread *t = self_fast();
    t->where = what;
    t->where_at = radio_cycles();
    t->where_depth = 1;
}

void radio_wait_end(void) {
    struct radio_thread *t = self_fast();
    t->left = t->where;
    t->left_at = radio_cycles();
    t->where = NULL;
    t->where_depth = 0;
}

uint32_t radio_thread_priority(const struct radio_thread *task) {
    return task->priority;
}

// Put `thread` on `queue` behind every thread of its priority or above.
static void waitq_add(struct radio_waitq *queue, struct radio_thread *thread) {
    struct radio_thread **at = &queue->head;
    while (*at != NULL && (*at)->priority >= thread->priority) {
        at = &(*at)->link;
    }
    thread->link = *at;
    *at = thread;
    thread->queued = queue;
}

static void waitq_remove(struct radio_thread *thread) {
    if (thread->queued == NULL) {
        return;
    }
    struct radio_thread **at = &thread->queued->head;
    while (*at != NULL && *at != thread) {
        at = &(*at)->link;
    }
    if (*at != NULL) {
        *at = thread->link;
    }
    thread->queued = NULL;
    thread->link = NULL;
}

static struct radio_thread *waitq_pop(struct radio_waitq *queue) {
    struct radio_thread *first = queue->head;
    if (first != NULL) {
        queue->head = first->link;
        first->queued = NULL;
        first->link = NULL;
    }
    return first;
}

static void wake(struct radio_thread *thread) {
    if (thread->state == SLOT_LIVE) {
        radio_section_wake(thread->id);
    }
}

static void wake_first(struct radio_waitq *queue) {
    struct radio_thread *first = waitq_pop(queue);
    if (first != NULL) {
        wake(first);
    }
}

// End the calling task: its record and its own semaphore go back, and its
// stack, which it is on, goes to the list of stacks a later task may take.
static void task_finish(struct radio_thread *self) __attribute__((noreturn));

static void task_finish(struct radio_thread *self) {
    if (self->own_sem != NULL) {
        radio_sem_delete(self->own_sem);
        self->own_sem = NULL;
    }
    // What the thread holds it gives back: a mutex left held would answer
    // every later take `Revoked`.
    while (self->held != NULL) {
        struct radio_mutex *held = self->held;
        self->held = held->held_next;
        held->owner = NULL;
        held->depth = 0;
        sos_lock_give((uintptr_t)&held->word);
    }
    radio_cs_enter();
    waitq_remove(self);
    uint8_t *stack = self->stack;
    if (stack != NULL) {
        self->stack = NULL;
        radio_obj_sub((radio_obj)self->kind);
    }
    radio_cs_leave();
    // The stack is listed while this thread is on it: whether a listed
    // thread is gone is asked of the kernel, which the section does not hold.
    if (stack != NULL) {
        radio_stack_retire(stack, self->stack_bytes, self->id);
    }
    radio_cs_enter();
    self->state = SLOT_FREE;
    radio_cs_leave();
    sos_rt_thread_exit(0);
}

// A stack of at least `bytes` whose task has ended, or NULL; `*have` is its
// length.
// A hook the tests call between a probe of a thread and the re-check of the
// entry it was read from: it stands for the thread that runs in that window.
static void (*probe_hook)(void);

void radio_stack_set_probe_hook(void (*hook)(void)) {
    probe_hook = hook;
}

// Give every listed entry `id`, as a stack listed again by another thread
// would hold it (the tests').
void radio_stack_relist_as(uint32_t id) {
    radio_cs_enter();
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        dead_stacks[i].id = id;
    }
    radio_cs_leave();
}

// Whether `stack` is in the list (the tests').
int radio_stack_is_listed(const uint8_t *stack) {
    radio_cs_enter();
    int found = 0;
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        found = found || (stack != NULL && dead_stacks[i].stack == stack);
    }
    radio_cs_leave();
    return found;
}

uint8_t *radio_stack_take(uint32_t bytes, uint32_t *have);

static uint8_t *take_dead_stack(uint32_t bytes, uint32_t *have) {
    return radio_stack_take(bytes, have);
}

uint8_t *radio_stack_take(uint32_t bytes, uint32_t *have) {
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        // The list is read in a section and the thread asked after outside
        // it: whether a thread is gone is a call into the kernel.
        radio_cs_enter();
        uint8_t *stack = dead_stacks[i].stack;
        uint32_t id = dead_stacks[i].id;
        radio_cs_leave();
        if (stack == NULL || sos_thread_wake(id) != SOS_STATUS_REVOKED) {
            continue;
        }
        if (probe_hook != NULL) {
            probe_hook();
        }
        // The thread is gone: the entry is this call's if it still holds the
        // stack for that thread. The id is compared as well as the stack,
        // for the stack may have been taken and listed again, by a thread
        // that is not gone, while this call was away; an id carries a
        // generation, so that entry's differs. A stack that fits is the
        // caller's; one that does not goes back to the heap.
        radio_cs_enter();
        uint32_t bytes_held = dead_stacks[i].bytes;
        int mine = dead_stacks[i].stack == stack && dead_stacks[i].id == id;
        if (mine) {
            dead_stacks[i].stack = NULL;
        }
        radio_cs_leave();
        if (!mine) {
            continue;
        }
        if (bytes_held >= bytes) {
            *have = bytes_held;
            return stack;
        }
        radio_free(stack);
    }
    return NULL;
}

// Put `stack` in a free entry of the list, if there is one.
static int stack_listed(uint8_t *stack, uint32_t bytes, uint32_t id) {
    radio_cs_enter();
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        if (dead_stacks[i].stack == NULL) {
            dead_stacks[i].stack = stack;
            dead_stacks[i].bytes = bytes;
            dead_stacks[i].id = id;
            radio_cs_leave();
            return 1;
        }
    }
    radio_cs_leave();
    return 0;
}

void radio_stack_retire(uint8_t *stack, uint32_t bytes, uint32_t id) {
    if (stack_listed(stack, bytes, id)) {
        return;
    }
    // Make room: an entry whose thread is gone goes back to the heap. Which
    // threads are gone is asked outside any section (the caller holds none),
    // and an entry is claimed only if it still holds the stack of the same
    // thread: the id is compared as well as the stack.
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        radio_cs_enter();
        uint8_t *held = dead_stacks[i].stack;
        uint32_t held_id = dead_stacks[i].id;
        radio_cs_leave();
        if (held == NULL || sos_thread_wake(held_id) != SOS_STATUS_REVOKED) {
            continue;
        }
        if (probe_hook != NULL) {
            probe_hook();
        }
        radio_cs_enter();
        int mine = dead_stacks[i].stack == held &&
                   dead_stacks[i].id == held_id;
        if (mine) {
            dead_stacks[i].stack = NULL;
        }
        radio_cs_leave();
        if (mine) {
            radio_free(held);
        }
        if (stack_listed(stack, bytes, id)) {
            return;
        }
    }
    // Every entry is a thread still running: this stack is the one thing the
    // adapter cannot give back.
    radio_logf("radio: a stack of %u bytes is leaked: the list is full",
               bytes);
}

static void check_cancel(struct radio_thread *self) {
    if (self->cancel != 0) {
        task_finish(self);
    }
}

// Park until the wait word's deadline or a wake; whether it was the deadline.
static int park(uint64_t deadline) {
    sos_rt_wait_until(deadline);
    uintptr_t status = sos_park();
    sos_rt_wait_clear();
    return status == SOS_STATUS_TIMED_OUT;
}

// What the try functions below wait for, named for the dump.
static int sem_try(void *object, struct radio_thread *self, void *request);
static int queue_send_try(void *object, struct radio_thread *self,
                          void *request);
static int queue_recv_try(void *object, struct radio_thread *self,
                          void *request);
static int evgroup_try(void *object, struct radio_thread *self, void *request);

static const char *wait_kind_of(int (*try)(void *, struct radio_thread *,
                                          void *)) {
    if (try == sem_try) {
        return "semaphore";
    }
    if (try == queue_send_try) {
        return "queue send";
    }
    if (try == queue_recv_try) {
        return "queue receive";
    }
    if (try == evgroup_try) {
        return "event group";
    }
    return "object";
}

// One try at what the caller waits for, made inside the section: true when it
// has it. It may set `self->signalled` and `self->result` for a giver that
// wants to answer a waiter itself.
typedef int (*try_fn)(void *object, struct radio_thread *self, void *request);

// The wait: try, and while that fails join `queue` and park, until the try
// succeeds or `timeout_ns` is over. A poll (0) tries once.
static int wait_for(struct radio_waitq *queue, try_fn try, void *object,
                    void *request, uint64_t timeout_ns) {
    struct radio_thread *self = radio_self();
    uint64_t deadline = RADIO_FOREVER;
    if (timeout_ns != 0 && timeout_ns != RADIO_FOREVER) {
        deadline = deadline_after(radio_now_ns(), timeout_ns);
    }
    int timed_out = 0;
    for (;;) {
        radio_cs_enter();
        if (try(object, self, request)) {
            waitq_remove(self);
            radio_cs_leave();
            return 1;
        }
        if (timeout_ns == 0 || timed_out) {
            waitq_remove(self);
            radio_cs_leave();
            return 0;
        }
        if (self->queued == NULL) {
            waitq_add(queue, self);
        }
        self->wait_kind = wait_kind_of(try);
        self->wait_object = object;
        radio_cs_leave();
        timed_out = park(deadline);
        self->wait_kind = NULL;
        self->wait_object = NULL;
        check_cancel(self);
    }
}

// ---- Tasks ----------------------------------------------------------------

uint32_t radio_band(radio_owner owner, uint32_t priority) {
    switch (owner) {
    case RADIO_OWNER_BT:
        return RADIO_BAND_RT1;
    case RADIO_OWNER_TIMER:
        return RADIO_BAND_RT0;
    case RADIO_OWNER_WATCHDOG:
        return RADIO_BAND_RT3;
    default:
        return priority >= RADIO_WIFI_HIGH_PRIO ? RADIO_BAND_HIGH
                                                : RADIO_BAND_NORMAL;
    }
}

// ---- The kernel objects made ----------------------------------------------

static uint32_t obj_now[RADIO_OBJ_KINDS];
static uint32_t obj_peak[RADIO_OBJ_KINDS];
static uint32_t threads_now;
static uint32_t threads_peak;

static int is_thread(radio_obj kind) {
    return kind <= RADIO_OBJ_INTR;
}

void radio_obj_add(radio_obj kind) {
    radio_cs_enter();
    obj_now[kind] = obj_now[kind] + 1;
    if (obj_now[kind] > obj_peak[kind]) {
        obj_peak[kind] = obj_now[kind];
    }
    if (is_thread(kind)) {
        threads_now = threads_now + 1;
        if (threads_now > threads_peak) {
            threads_peak = threads_now;
        }
    }
    radio_cs_leave();
}

void radio_obj_sub(radio_obj kind) {
    radio_cs_enter();
    if (obj_now[kind] != 0) {
        obj_now[kind] = obj_now[kind] - 1;
        if (is_thread(kind)) {
            threads_now = threads_now - 1;
        }
    }
    radio_cs_leave();
}

uint32_t radio_obj_now(radio_obj kind) {
    return obj_now[kind];
}

uint32_t radio_obj_peak(radio_obj kind) {
    return obj_peak[kind];
}

uint32_t radio_obj_threads_now(void) {
    return threads_now;
}

uint32_t radio_obj_threads_peak(void) {
    return threads_peak;
}

void radio_obj_reset(void) {
    radio_cs_enter();
    for (uint32_t i = 0; i < RADIO_OBJ_KINDS; i = i + 1) {
        obj_now[i] = 0;
        obj_peak[i] = 0;
    }
    threads_now = 0;
    threads_peak = 0;
    radio_cs_leave();
}

void radio_obj_report(const char *board) {
    radio_logf("radio: %s objects: threads now %u peak %u (wifi %u, bt %u, "
               "timer %u, intr %u); waiters now %u peak %u; events now %u "
               "peak %u",
               board, threads_now, threads_peak, obj_peak[RADIO_OBJ_WIFI],
               obj_peak[RADIO_OBJ_BT], obj_peak[RADIO_OBJ_TIMER],
               obj_peak[RADIO_OBJ_INTR], obj_now[RADIO_OBJ_WAITER],
               obj_peak[RADIO_OBJ_WAITER], obj_now[RADIO_OBJ_EVENT],
               obj_peak[RADIO_OBJ_EVENT]);
}

// Every task begins here, on its own thread.
static uintptr_t task_main(uintptr_t argument) {
    struct radio_thread *self = (struct radio_thread *)argument;
    radio_core_check();
    self->id = (uint32_t)sos_rt_thread_id();
    self->state = SLOT_LIVE;
    check_cancel(self);
    self->entry(self->param);
    // FreeRTOS tasks end by deleting themselves; one that returns is ended.
    task_finish(self);
}

// The room the thread's start record takes at the top of its stack.
#define STACK_SLACK 128u

// What a task's stack must hold before its own code is what runs: the
// runtime's thread start (the start record, `enter_thread_block`'s
// registrations and the frames above them) and the first calls of an entry.
// A thread given less runs off the bottom of its stack into whatever the heap
// put below it, which is another task's. The start alone reached 1900 bytes
// on riscv32 and 2000 on the windowed target, measured by filling a stack and
// reading how far it was written; this is that, and room for the entry's
// first calls. It is a stack's size as the libraries ask it, the slack added.
#define RADIO_STACK_MIN 2304u

int radio_task_create(radio_owner owner, void (*entry)(void *),
                      const char *name, uint32_t stack_bytes, void *param,
                      uint32_t priority, void **handle, uint32_t core) {
    uint32_t asked = stack_bytes;
    radio_trace("task_create", (uintptr_t)entry, priority);
    if (stack_bytes < RADIO_STACK_MIN) {
        stack_bytes = RADIO_STACK_MIN;
    }
    uint32_t have = stack_bytes + STACK_SLACK;
    uint8_t *stack = take_dead_stack(have, &have);
    if (stack == NULL) {
        stack = radio_alloc(have);
    }
    if (stack == NULL) {
        return 0;
    }
    radio_cs_enter();
    struct radio_thread *task = claim_slot();
    radio_cs_leave();
    if (task == NULL) {
        radio_logf("radio: task %s refused: no record left", name);
        radio_free(stack);
        return 0;
    }
    task->priority = priority;
    task->entry = entry;
    task->param = param;
    task->cancel = 0;
    task->signalled = 0;
    task->kind = owner == RADIO_OWNER_BT ? RADIO_OBJ_BT
                 : owner == RADIO_OWNER_TIMER || owner == RADIO_OWNER_WATCHDOG
                     ? RADIO_OBJ_TIMER
                     : RADIO_OBJ_WIFI;
    radio_obj_add((radio_obj)task->kind);
    task->stack = stack;
    task->stack_bytes = have;
    uint32_t i = 0;
    for (; name != NULL && name[i] != '\0' && i < sizeof task->name - 1;
         i = i + 1) {
        task->name[i] = name[i];
    }
    task->name[i] = '\0';
    uint32_t band = radio_band(owner, priority);
    task->band = band;
    if (asked < stack_bytes) {
        radio_logf("radio: task %s priority %u stack %u core %u band %u, "
                   "stack raised to %u",
                   task->name, priority, asked, core, band, stack_bytes);
    } else {
        radio_logf("radio: task %s priority %u stack %u core %u band %u",
                   task->name, priority, asked, core, band);
    }
    void *before = handle != NULL ? *handle : NULL;
    if (handle != NULL) {
        *handle = task;
    }
    uintptr_t status = radio_thread_spawn(
        (uintptr_t)task_main, (uintptr_t)task,
        (uintptr_t)stack + have, band);
    if (status != 0) {
        radio_logf("radio: task %s refused: status %u", task->name,
                   (uint32_t)status);
        radio_cs_enter();
        task->stack = NULL;
        task->state = SLOT_FREE;
        radio_cs_leave();
        radio_obj_sub((radio_obj)task->kind);
        radio_free(stack);
        if (handle != NULL) {
            *handle = before;
        }
        return 0;
    }
    return 1;
}

void radio_task_delete(struct radio_thread *task) {
    struct radio_thread *self = radio_self();
    if (task == NULL || task == self) {
        task_finish(self);
    }
    // The victim leaves the list it waits on here, inside the section, so
    // nothing it is queued on can be freed from under its unlink: the object
    // may be deleted the moment this returns, before the victim runs.
    radio_cs_enter();
    waitq_remove(task);
    task->cancel = 1;
    wake(task);
    radio_cs_leave();
}

uint32_t radio_thread_id(const struct radio_thread *task) {
    return task->id;
}

const uint8_t *radio_thread_stack(const struct radio_thread *task) {
    return task->stack;
}

void radio_task_wake(struct radio_thread *task) {
    wake(task);
}

void radio_task_delay(uint32_t ticks) {
    radio_trace("task_delay", 0, ticks);
    if (ticks == 0) {
        radio_task_yield();
        return;
    }
    struct radio_thread *self = radio_self();
    uint64_t deadline = deadline_after(radio_now_ns(), radio_ticks_ns(ticks));
    while (!park(deadline)) {
        check_cancel(self);
    }
    check_cancel(self);
}

void radio_task_yield(void) {
    sos_rt_yield();
}

// ---- Semaphores -----------------------------------------------------------

struct radio_sem {
    uint32_t count;
    uint32_t max;
    struct radio_waitq waiting;
};

struct radio_sem *radio_sem_create(uint32_t max, uint32_t initial) {
    struct radio_sem *sem = radio_alloc(sizeof *sem);
    if (sem != NULL) {
        sem->max = max;
        sem->count = initial < max ? initial : max;
    }
    return sem;
}

void radio_sem_delete(struct radio_sem *sem) {
    radio_free(sem);
}

static int sem_try(void *object, struct radio_thread *self, void *request) {
    struct radio_sem *sem = object;
    (void)self;
    (void)request;
    if (sem->count == 0) {
        return 0;
    }
    sem->count = sem->count - 1;
    return 1;
}

int radio_sem_take(struct radio_sem *sem, uint64_t timeout_ns) {
    radio_trace("sem_take", (uintptr_t)sem, (uint32_t)timeout_ns);
    int got = wait_for(&sem->waiting, sem_try, sem, NULL, timeout_ns);
    radio_trace("sem_take returns", (uintptr_t)sem, (uint32_t)got);
    return got;
}

int radio_sem_give(struct radio_sem *sem) {
    radio_trace("sem_give", (uintptr_t)sem, 0);
    radio_cs_enter();
    if (sem->count >= sem->max) {
        radio_cs_leave();
        return 0;
    }
    sem->count = sem->count + 1;
    wake_first(&sem->waiting);
    radio_cs_leave();
    return 1;
}

uint32_t radio_sem_count(struct radio_sem *sem) {
    radio_cs_enter();
    uint32_t count = sem->count;
    radio_cs_leave();
    return count;
}

uint32_t radio_sem_waiting(struct radio_sem *sem) {
    radio_cs_enter();
    uint32_t waiting = 0;
    for (struct radio_thread *t = sem->waiting.head; t != NULL; t = t->link) {
        waiting = waiting + 1;
    }
    radio_cs_leave();
    return waiting;
}

struct radio_sem *radio_thread_sem(void) {
    struct radio_thread *self = radio_self();
    if (self->own_sem == NULL) {
        self->own_sem = radio_sem_create(1, 0);
    }
    return self->own_sem;
}

// ---- Mutexes --------------------------------------------------------------

struct radio_mutex *radio_mutex_create(void) {
    return radio_alloc(sizeof(struct radio_mutex));
}

// Take `mutex` off the list of what `owner` holds.
static void held_remove(struct radio_thread *owner,
                        struct radio_mutex *mutex) {
    struct radio_mutex **at = &owner->held;
    while (*at != NULL && *at != mutex) {
        at = &(*at)->held_next;
    }
    if (*at != NULL) {
        *at = mutex->held_next;
    }
}

void radio_mutex_delete(struct radio_mutex *mutex) {
    if (mutex == NULL) {
        return;
    }
    radio_cs_enter();
    if (mutex->owner != NULL) {
        held_remove(mutex->owner, mutex);
    }
    radio_cs_leave();
    radio_free(mutex);
}

int radio_mutex_lock(struct radio_mutex *mutex, uint64_t timeout_ns) {
    struct radio_thread *self = radio_self();
    radio_trace("mutex_lock", (uintptr_t)mutex, (uint32_t)timeout_ns);
    if (mutex->owner == self) {
        mutex->depth = mutex->depth + 1;
        return 1;
    }
    uintptr_t free_word = 0;
    if (!__atomic_compare_exchange_n(&mutex->word, &free_word,
                                     (uintptr_t)self->id, 0,
                                     __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) {
        if (timeout_ns == 0) {
            return 0;
        }
        int timed = timeout_ns != RADIO_FOREVER;
        if (timed) {
            sos_rt_wait_until(deadline_after(radio_now_ns(), timeout_ns));
        }
        uintptr_t status;
        self->wait_kind = "mutex";
        self->wait_object = mutex;
        do {
            status = sos_lock_take((uintptr_t)&mutex->word);
        } while (status == SOS_STATUS_WOKEN);
        self->wait_kind = NULL;
        self->wait_object = NULL;
        if (timed) {
            sos_rt_wait_clear();
        }
        if (status != SOS_STATUS_OK) {
            return 0;
        }
    }
    mutex->owner = self;
    mutex->depth = 1;
    mutex->held_next = self->held;
    self->held = mutex;
    return 1;
}

int radio_mutex_unlock(struct radio_mutex *mutex) {
    struct radio_thread *self = radio_self();
    radio_trace("mutex_unlock", (uintptr_t)mutex, 0);
    if (mutex->owner != self) {
        return 0;
    }
    mutex->depth = mutex->depth - 1;
    if (mutex->depth == 0) {
        held_remove(self, mutex);
        mutex->owner = NULL;
        sos_lock_give((uintptr_t)&mutex->word);
    }
    return 1;
}

// ---- Queues ---------------------------------------------------------------

struct radio_queue {
    uint32_t length;
    uint32_t item_size;
    uint32_t count;
    uint32_t first;
    uint8_t *storage;
    struct radio_waitq receivers;
    struct radio_waitq senders;
};

struct queue_request {
    void *item;
    int front;
};

// A queue's record and its storage, both from `alloc` (zeroed memory): a
// record and a storage that are in different arenas still free alike.
static struct radio_queue *queue_make(uint32_t length, uint32_t item_size,
                                      void *(*alloc)(uintptr_t)) {
    if (length == 0) {
        return NULL;
    }
    uintptr_t bytes = 0;
    if (!radio_product_fits(length, item_size, &bytes)) {
        return NULL;
    }
    struct radio_queue *queue = alloc(sizeof *queue);
    if (queue == NULL) {
        return NULL;
    }
    if (item_size != 0) {
        queue->storage = alloc(bytes);
        if (queue->storage == NULL) {
            radio_free(queue);
            return NULL;
        }
    }
    queue->length = length;
    queue->item_size = item_size;
    return queue;
}

struct radio_queue *radio_queue_create(uint32_t length, uint32_t item_size) {
    return queue_make(length, item_size, radio_alloc);
}

static void *alloc_frames_first(uintptr_t size) {
    return radio_calloc_frames(1, size);
}

struct radio_queue *radio_queue_create_frames(uint32_t length,
                                              uint32_t item_size) {
    return queue_make(length, item_size, alloc_frames_first);
}

void radio_queue_delete(struct radio_queue *queue) {
    if (queue == NULL) {
        return;
    }
    radio_free(queue->storage);
    radio_free(queue);
}

static uint8_t *queue_slot(struct radio_queue *queue, uint32_t index) {
    return queue->storage + (uintptr_t)(index % queue->length) *
                                queue->item_size;
}

static int queue_send_try(void *object, struct radio_thread *self,
                          void *request) {
    struct radio_queue *queue = object;
    struct queue_request *send = request;
    (void)self;
    if (queue->count == queue->length) {
        return 0;
    }
    if (send->front) {
        queue->first = (queue->first + queue->length - 1) % queue->length;
        copy(queue_slot(queue, queue->first), send->item, queue->item_size);
    } else {
        copy(queue_slot(queue, queue->first + queue->count), send->item,
             queue->item_size);
    }
    queue->count = queue->count + 1;
    wake_first(&queue->receivers);
    return 1;
}

static int queue_recv_try(void *object, struct radio_thread *self,
                          void *request) {
    struct radio_queue *queue = object;
    struct queue_request *recv = request;
    (void)self;
    if (queue->count == 0) {
        return 0;
    }
    copy(recv->item, queue_slot(queue, queue->first), queue->item_size);
    queue->first = (queue->first + 1) % queue->length;
    queue->count = queue->count - 1;
    wake_first(&queue->senders);
    return 1;
}

int radio_queue_send(struct radio_queue *queue, const void *item, int front,
                     uint64_t timeout_ns) {
    struct queue_request request = {(void *)item, front};
    radio_trace("queue_send", (uintptr_t)queue, (uint32_t)timeout_ns);
    int sent = wait_for(&queue->senders, queue_send_try, queue, &request,
                        timeout_ns);
    radio_trace("queue_send returns", (uintptr_t)queue, (uint32_t)sent);
    return sent;
}

int radio_queue_recv(struct radio_queue *queue, void *item,
                     uint64_t timeout_ns) {
    struct queue_request request = {item, 0};
    radio_trace("queue_recv", (uintptr_t)queue, (uint32_t)timeout_ns);
    int got = wait_for(&queue->receivers, queue_recv_try, queue, &request,
                       timeout_ns);
    radio_trace("queue_recv returns", (uintptr_t)queue, (uint32_t)got);
    return got;
}

uint32_t radio_queue_blocked(struct radio_queue *queue) {
    uint32_t count = 0;
    radio_cs_enter();
    for (struct radio_thread *t = queue->receivers.head; t != NULL;
         t = t->link) {
        count = count + 1;
    }
    for (struct radio_thread *t = queue->senders.head; t != NULL;
         t = t->link) {
        count = count + 1;
    }
    radio_cs_leave();
    return count;
}

uint32_t radio_queue_waiting(struct radio_queue *queue) {
    radio_cs_enter();
    uint32_t count = queue->count;
    radio_cs_leave();
    return count;
}

// ---- Event groups ---------------------------------------------------------

struct radio_evgroup {
    uint32_t bits;
    struct radio_waitq waiting;
};

struct radio_evgroup *radio_evgroup_create(void) {
    return radio_alloc(sizeof(struct radio_evgroup));
}

void radio_evgroup_delete(struct radio_evgroup *group) {
    radio_free(group);
}

static int bits_met(uint32_t bits, uint32_t want, uint32_t all) {
    return all ? (bits & want) == want : (bits & want) != 0;
}

// A wait ends when its condition holds as the wait begins, or when a set that
// satisfied it answered it (`signalled`, with the bits it saw in `result`).
static int evgroup_try(void *object, struct radio_thread *self, void *request) {
    struct radio_evgroup *group = object;
    (void)request;
    if (self->signalled) {
        self->signalled = 0;
        return 1;
    }
    if (!bits_met(group->bits, self->want, self->wait_all)) {
        return 0;
    }
    self->result = group->bits;
    if (self->clear_on_exit) {
        group->bits = group->bits & ~self->want;
    }
    return 1;
}

uint32_t radio_evgroup_set(struct radio_evgroup *group, uint32_t bits) {
    radio_trace("evgroup_set", (uintptr_t)group, bits);
    radio_cs_enter();
    group->bits = group->bits | (bits & RADIO_EVENT_BITS);
    // Every waiter this satisfies is released with the bits as the set left
    // them, and the bits the releasing waiters clear on exit are cleared once
    // all have been looked at.
    uint32_t clear = 0;
    struct radio_thread **at = &group->waiting.head;
    while (*at != NULL) {
        struct radio_thread *waiter = *at;
        if (bits_met(group->bits, waiter->want, waiter->wait_all)) {
            *at = waiter->link;
            waiter->queued = NULL;
            waiter->link = NULL;
            waiter->signalled = 1;
            waiter->result = group->bits;
            if (waiter->clear_on_exit) {
                clear = clear | waiter->want;
            }
            wake(waiter);
        } else {
            at = &waiter->link;
        }
    }
    group->bits = group->bits & ~clear;
    uint32_t now = group->bits;
    radio_cs_leave();
    return now;
}

uint32_t radio_evgroup_clear(struct radio_evgroup *group, uint32_t bits) {
    radio_cs_enter();
    uint32_t before = group->bits;
    group->bits = group->bits & ~(bits & RADIO_EVENT_BITS);
    radio_cs_leave();
    return before;
}

uint32_t radio_evgroup_wait(struct radio_evgroup *group, uint32_t bits,
                            int clear_on_exit, int wait_for_all,
                            uint64_t timeout_ns) {
    struct radio_thread *self = radio_self();
    radio_trace("evgroup_wait", (uintptr_t)group, bits);
    self->want = bits & RADIO_EVENT_BITS;
    self->wait_all = wait_for_all != 0;
    self->clear_on_exit = clear_on_exit != 0;
    self->signalled = 0;
    if (wait_for(&group->waiting, evgroup_try, group, NULL, timeout_ns)) {
        return self->result;
    }
    return radio_evgroup_clear(group, 0);
}

// ---- The trace --------------------------------------------------------------

struct trace_entry {
    const char *what;
    uintptr_t object;
    uint32_t value;
    uint32_t thread;
};

static struct trace_entry trace_ring[RADIO_TRACE];
static uint32_t trace_written;

static volatile uint32_t trace_ignored_id;

void radio_trace_ignore_self(void) {
    trace_ignored_id = (uint32_t)sos_rt_thread_id();
}

void radio_trace(const char *what, uintptr_t object, uint32_t value) {
    uint32_t id = (uint32_t)sos_rt_thread_id();
    if (id == trace_ignored_id) {
        return;
    }
    radio_cs_enter();
    struct trace_entry *e = &trace_ring[trace_written % RADIO_TRACE];
    e->what = what;
    e->object = object;
    e->value = value;
    e->thread = id;
    trace_written = trace_written + 1;
    radio_cs_leave();
}

uint32_t radio_trace_count(void) {
    return trace_written < RADIO_TRACE ? trace_written : RADIO_TRACE;
}

uint32_t radio_trace_get(uint32_t i, const char **what, uintptr_t *object,
                         uint32_t *value, uint32_t *thread) {
    uint32_t count = radio_trace_count();
    if (i >= count) {
        return 0;
    }
    radio_cs_enter();
    uint32_t first = trace_written - count;
    const struct trace_entry *e = &trace_ring[(first + i) % RADIO_TRACE];
    *what = e->what;
    *object = e->object;
    *value = e->value;
    *thread = e->thread;
    radio_cs_leave();
    return 1;
}

void radio_trace_reset(void) {
    radio_cs_enter();
    trace_written = 0;
    radio_cs_leave();
}

// ---- The dump ---------------------------------------------------------------

static uint32_t waiters_on(const struct radio_waitq *queue) {
    uint32_t n = 0;
    for (const struct radio_thread *t = queue->head; t != NULL; t = t->link) {
        n = n + 1;
    }
    return n;
}

// One line for what `thread` is parked on. The thread's fields are read with
// no section held, a diagnostic's reading of a thread that may be running: the
// object it names may have been deleted since, and its words are then whatever
// the heap holds. The dump is for a stalled run, where the threads are parked.
static void dump_wait(const struct radio_thread *thread) {
    const char *kind = thread->wait_kind;
    const void *object = thread->wait_object;
    if (kind == NULL) {
        return;
    }
    if (kind[0] == 's' && kind[1] == 'e') {
        const struct radio_sem *sem = object;
        radio_logf("radio:   parked on %s %x: count %u of %u, %u waiting", kind,
                   (uint32_t)(uintptr_t)object, sem->count, sem->max,
                   waiters_on(&sem->waiting));
    } else if (kind[0] == 'q') {
        const struct radio_queue *queue = object;
        radio_logf("radio:   parked on %s %x: %u of %u items of %u bytes, %u "
                   "waiting to receive, %u to send",
                   kind, (uint32_t)(uintptr_t)object, queue->count,
                   queue->length, queue->item_size,
                   waiters_on(&queue->receivers), waiters_on(&queue->senders));
    } else if (kind[0] == 'e') {
        const struct radio_evgroup *group = object;
        radio_logf("radio:   parked on %s %x: bits %x, %u waiting", kind,
                   (uint32_t)(uintptr_t)object, group->bits,
                   waiters_on(&group->waiting));
    } else if (kind[0] == 'm') {
        const struct radio_mutex *mutex = object;
        radio_logf("radio:   parked on %s %x: held by %s, depth %u", kind,
                   (uint32_t)(uintptr_t)object,
                   mutex->owner != NULL ? mutex->owner->name : "nobody",
                   mutex->depth);
    } else {
        radio_logf("radio:   parked on %s %x", kind,
                   (uint32_t)(uintptr_t)object);
    }
}

// The clock's counts in a millisecond (section.c's): the core's cycles at the
// image's 240 MHz, nanoseconds elsewhere.
#if defined(__XTENSA__)
#define DUMP_COUNTS_PER_MS 240000u
#else
#define DUMP_COUNTS_PER_MS 1000000u
#endif

void radio_rtos_dump(void) {
    radio_logf("radio: dump: threads");
    uint32_t now = radio_cycles();
    for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
        const struct radio_thread *t = &threads[i];
        if (t->state != SLOT_LIVE) {
            continue;
        }
        if (t->where != NULL) {
            radio_logf("radio: thread %s id %u band %u priority %u: in %s for "
                       "%u ms",
                       t->name, t->id, t->band, t->priority, t->where,
                       (now - t->where_at) / DUMP_COUNTS_PER_MS);
        } else if (t->left != NULL) {
            radio_logf("radio: thread %s id %u band %u priority %u: not in "
                       "the adapter (last left %s %u ms ago)",
                       t->name, t->id, t->band, t->priority, t->left,
                       (now - t->left_at) / DUMP_COUNTS_PER_MS);
        } else {
            radio_logf("radio: thread %s id %u band %u priority %u: not in "
                       "the adapter (never entered it)",
                       t->name, t->id, t->band, t->priority);
        }
        dump_wait(t);
        radio_log_drain();
    }
}
