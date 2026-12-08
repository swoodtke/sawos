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
    radio_cs_leave();
    return self;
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
        sos_thread_wake(thread->id);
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
    if (self->stack != NULL) {
        radio_stack_retire(self->stack, self->stack_bytes, self->id);
        self->stack = NULL;
    }
    self->state = SLOT_FREE;
    radio_cs_leave();
    sos_rt_thread_exit(0);
}

// A stack of at least `bytes` whose task has ended, or NULL; `*have` is its
// length.
static uint8_t *take_dead_stack(uint32_t bytes, uint32_t *have) {
    uint8_t *stack = NULL;
    radio_cs_enter();
    for (uint32_t i = 0; i < MAX_THREADS && stack == NULL; i = i + 1) {
        if (dead_stacks[i].stack == NULL ||
            sos_thread_wake(dead_stacks[i].id) != SOS_STATUS_REVOKED) {
            continue;
        }
        // The thread is gone. A stack that fits is the caller's; one that
        // does not goes back to the heap.
        if (dead_stacks[i].bytes >= bytes) {
            stack = dead_stacks[i].stack;
            *have = dead_stacks[i].bytes;
        } else {
            radio_free(dead_stacks[i].stack);
        }
        dead_stacks[i].stack = NULL;
    }
    radio_cs_leave();
    return stack;
}

void radio_stack_retire(uint8_t *stack, uint32_t bytes, uint32_t id) {
    radio_cs_enter();
    for (uint32_t pass = 0; pass < 2; pass = pass + 1) {
        for (uint32_t i = 0; i < MAX_THREADS; i = i + 1) {
            // The second pass makes room: an entry whose thread is gone goes
            // back to the heap.
            if (pass == 1 && dead_stacks[i].stack != NULL &&
                sos_thread_wake(dead_stacks[i].id) == SOS_STATUS_REVOKED) {
                radio_free(dead_stacks[i].stack);
                dead_stacks[i].stack = NULL;
            }
            if (dead_stacks[i].stack == NULL) {
                dead_stacks[i].stack = stack;
                dead_stacks[i].bytes = bytes;
                dead_stacks[i].id = id;
                radio_cs_leave();
                return;
            }
        }
    }
    radio_cs_leave();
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
        radio_cs_leave();
        timed_out = park(deadline);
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
    default:
        return priority >= RADIO_WIFI_HIGH_PRIO ? RADIO_BAND_HIGH
                                                : RADIO_BAND_NORMAL;
    }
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
    task->stack = stack;
    task->stack_bytes = have;
    uint32_t i = 0;
    for (; name != NULL && name[i] != '\0' && i < sizeof task->name - 1;
         i = i + 1) {
        task->name[i] = name[i];
    }
    task->name[i] = '\0';
    uint32_t band = radio_band(owner, priority);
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
    return wait_for(&sem->waiting, sem_try, sem, NULL, timeout_ns);
}

int radio_sem_give(struct radio_sem *sem) {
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
        do {
            status = sos_lock_take((uintptr_t)&mutex->word);
        } while (status == SOS_STATUS_WOKEN);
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
    return wait_for(&queue->senders, queue_send_try, queue, &request,
                    timeout_ns);
}

int radio_queue_recv(struct radio_queue *queue, void *item,
                     uint64_t timeout_ns) {
    struct queue_request request = {item, 0};
    return wait_for(&queue->receivers, queue_recv_try, queue, &request,
                    timeout_ns);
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
    self->want = bits & RADIO_EVENT_BITS;
    self->wait_all = wait_for_all != 0;
    self->clear_on_exit = clear_on_exit != 0;
    self->signalled = 0;
    if (wait_for(&group->waiting, evgroup_try, group, NULL, timeout_ns)) {
        return self->result;
    }
    return radio_evgroup_clear(group, 0);
}
