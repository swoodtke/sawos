// The adapter's RTOS objects over sawos primitives: tasks, semaphores, mutexes,
// queues, event groups, software timers, the critical section and the log
// ring. `adapter.c` wraps them as the three tables' entries; the tests drive
// both.
//
// Every wait takes a timeout in nanoseconds: 0 polls, `RADIO_FOREVER` waits
// without end, any other value is a duration. A blocking call makes its
// deadline once, from the Monotonic clock, and parks on the thread's wait word
// (`sos_rt_wait_until`), so a wake that is not its own (a latch left by an
// earlier give) re-checks and parks again until the same instant.
//
// All of the objects' state is guarded by the one critical section
// (`radio_cs_enter`), which excludes only threads on one core: the radio is
// granted core 0 alone, and every thread of it checks that at its start.
// Nothing here parks or exits inside the section.

#ifndef RADIO_RTOS_H
#define RADIO_RTOS_H

#include <stddef.h>
#include <stdint.h>

#include "memory.h"

#define RADIO_FOREVER UINT64_MAX

// The FreeRTOS tick the libraries' tick-counted timeouts are in: IDF's
// default `CONFIG_FREERTOS_HZ`. `OSI_FUNCS_TIME_BLOCKING` is the tick count
// (and the millisecond count of the BLE table) that means no timeout.
#define RADIO_TICK_HZ 100u
#define RADIO_TICK_MS (1000u / RADIO_TICK_HZ)
#define RADIO_BLOCKING 0xffffffffu

// `Priority` tags: the bands a task or the timer thread starts at.
#define RADIO_BAND_NORMAL 2u
#define RADIO_BAND_HIGH 3u
#define RADIO_BAND_RT0 4u
#define RADIO_BAND_RT1 5u
#define RADIO_BAND_RT3 7u

// FreeRTOS priority that `configMAX_PRIORITIES` is one past.
#define RADIO_MAX_PRIORITIES 25u

// A Wi-Fi task at or above this FreeRTOS priority runs at `High`, any other at
// `Normal`. IDF's own tasks of the radio sit at the top of its range (23 of
// 25); the true asks are in the log ring at each creation.
#define RADIO_WIFI_HIGH_PRIO 19u

// What a task is created for, which picks its band with its priority.
typedef enum {
    RADIO_OWNER_WIFI,
    RADIO_OWNER_BT,
    RADIO_OWNER_TIMER,
    // The watchdog, above every other thread the radio has.
    RADIO_OWNER_WATCHDOG,
} radio_owner;

// ---- The critical section (section.c) -------------------------------------

// Enter and leave the section the adapter's state and the libraries' critical
// sections share. Nothing in the adapter takes the section by any other name,
// so how the radio's threads exclude one another is these two functions and
// `radio_core_check`.
void radio_cs_enter(void);
void radio_cs_leave(void);

// The same enter, for a caller that stands in for another: `call_site` is the
// address the section's length is recorded under. The table entries that
// enter the section for a library (`_wifi_int_disable`, BLE's
// `_global_intr_disable`, the PHY's `phy_enter_critical`) pass their own
// return address, which is the library's call; `radio_cs_enter` passes its
// caller's.
void radio_cs_enter_at(void *call_site);

// The length of each outermost section, in the unit of the clock it is counted
// on (the core's cycles on the part, nanoseconds elsewhere): the longest kept
// per call site, in a table of 32.
//   `radio_section_key`      the call site a return address stands for (the
//                            Xtensa windowed ABI carries the window in its top
//                            bits), which is the key every query takes
//   `radio_section_longest`  the longest section entered at `call_site`
//                            (0 when none was)
//   `radio_section_count`    how many sections were entered at `call_site`
//   `radio_section_site`     the call site that held the `rank`th longest
//                            (0 the longest), 0 when fewer have a record
//   `radio_section_sites`    how many call sites hold a record
//   `radio_section_lost`     how many sections found the table full
//   `radio_section_reset`    forget every record
//   `radio_section_report`   log the `top` longest, longest first
//   `radio_section_set_clock` count on `source` instead (NULL restores the
//                            default): a test makes the lengths its own
uintptr_t radio_section_key(uintptr_t return_address);
uint32_t radio_section_longest(uintptr_t call_site);
uint32_t radio_section_count(uintptr_t call_site);
uintptr_t radio_section_site(uint32_t rank);
uint32_t radio_section_sites(void);
uint32_t radio_section_lost(void);
void radio_section_reset(void);
void radio_section_report(uint32_t top);
void radio_section_set_clock(uint32_t (*source)(void));

// Kernel calls (traps, waits, console writes) made while a section was open,
// counted over the run, and the last one's name (sys.h notes each). The
// adapter's sections cover its own state and nothing that calls the kernel, so
// a run of the adapter's operations leaves the count at 0.
uint32_t radio_section_traps(void);
const char *radio_section_trap_last(void);

// Wake the thread `id`, after the last leave when a section is open: a wake
// is a trap and the section covers state. A thread is woken once for a
// section.
void radio_section_wake(uintptr_t id);

// Make the call `call`, after the last leave when a section is open: it is a
// call into the kernel and the section covers state. A call is made once for
// a section, however often it was asked for; the adapter holds four.
void radio_section_defer(void (*call)(void));

// `probe` returns a count of the interrupt fires so far: each long section
// is kept with how many came while it was open. `radio_section_long_count` is
// how many sections were over the length a long one is (a quarter of a
// millisecond).
void radio_section_set_fires(uint32_t (*probe)(void));
uint32_t radio_section_long_count(void);

// Whether the section now open has been open for more than `limit_ms`, as an
// interrupt thread asks at each fire. It says so, once for each section:
// `radio: section held N ms by thread T at site S`. A section that holds the
// core keeps the asking thread from running at all, so this is for a section
// the holder left, or a clock the test moves.
int radio_section_held_check(uint32_t limit_ms);

// Whether the calling thread is inside a section: a call that would park must
// not be made there.
int radio_in_section(void);

// Stop the radio if the calling thread is not on core 0.
void radio_core_check(void);

// ---- The trace and the dump (rtos.c) --------------------------------------

// Write down one call of the adapter's: its name, the object it was on and a
// value (a timeout or an answer), and the thread. The last `RADIO_TRACE`
// are kept, oldest first when read. It takes the section and nothing else, so
// it is legal where the ring's append is. A call that may block writes down
// its entry before it blocks and its answer after.
#define RADIO_TRACE 64u
void radio_trace(const char *what, uintptr_t object, uint32_t value);
// How many are held (at most `RADIO_TRACE`) and the `i`th, oldest first.
uint32_t radio_trace_count(void);
uint32_t radio_trace_get(uint32_t i, const char **what, uintptr_t *object,
                         uint32_t *value, uint32_t *thread);
void radio_trace_reset(void);

// Where each thread is, for the dump: the adapter's table entries mark their
// entry and leave (`RADIO_ENTRY` in a function's first line), and the waits
// that are not an object's (an interrupt thread's Waiter) mark theirs. A thread
// that is in none is running library code. `radio_cycles` is the clock the
// marks are in: the core's cycle count, nanoseconds elsewhere.
struct radio_thread;
struct radio_mark {
    struct radio_thread *thread;
};
uint32_t radio_cycles(void);
// The cycle counts in a millisecond: the core's at the image's 240 MHz,
// nanoseconds elsewhere.
#if defined(__XTENSA__)
#define RADIO_COUNTS_PER_MS 240000u
#else
#define RADIO_COUNTS_PER_MS 1000000u
#endif
struct radio_mark radio_mark_enter(const char *name);
void radio_mark_leave(struct radio_mark *mark);
#define RADIO_ENTRY()                                                         \
    struct radio_mark radio_mark_ __attribute__((cleanup(radio_mark_leave))) = \
        radio_mark_enter(__func__)
// The same for a wait that is not an entry of the adapter's.
void radio_wait_begin(const char *what);
void radio_wait_end(void);

// Leave the calling thread's own calls out of the trace (the watchdog's).
void radio_trace_ignore_self(void);

// Name the calling thread for the dump (the adapter's own tasks are named
// when they are made).
void radio_self_name(const char *name);

// The table entry the calling thread is in (`RADIO_ENTRY`), or `no entry`.
const char *radio_current_entry(void);

// Say what the calling thread is parked on, for the dump: a kind and an object
// (NULL, NULL when it is parked on nothing of the adapter's). The timer thread
// says it is parked on the timer list.
void radio_self_wait(const char *kind, const void *object);

// Log, as lines of the ring, every thread the adapter knows: its name, ID and
// band, and what it is parked on (the kind of object and its address, its
// counts and how many wait on it, the timer list, or running when it is not
// parked). It takes the section for each read and parks nowhere, so another
// thread's stall can be reported from a thread that is not stalled.
void radio_rtos_dump(void);

// ---- The kernel objects the adapter makes (rtos.c) -----------------------

// What the adapter has made through the kernel and not given back, by kind,
// with the most there has been of each: its own counts, to size the
// declaration's quota from. The threads are those of tasks (by owner) and of
// the interrupt threads, which `intr.c` counts with the Waiter and Event each
// holds; the main thread is the process's and not counted. The adapter makes
// no Timer (its timers are a list) and its locks are words, not kernel
// objects.
typedef enum {
    RADIO_OBJ_WIFI,
    RADIO_OBJ_BT,
    RADIO_OBJ_TIMER,
    RADIO_OBJ_INTR,
    RADIO_OBJ_WAITER,
    RADIO_OBJ_EVENT,
    RADIO_OBJ_KINDS,
} radio_obj;

void radio_obj_add(radio_obj kind);
void radio_obj_sub(radio_obj kind);
uint32_t radio_obj_now(radio_obj kind);
uint32_t radio_obj_peak(radio_obj kind);
// The threads of the four owners together, and the most they have been at once.
uint32_t radio_obj_threads_now(void);
uint32_t radio_obj_threads_peak(void);
// Forget every count.
void radio_obj_reset(void);
// Log the counts: `radio: BOARD objects: threads now N peak N (wifi N, bt N,
// timer N, intr N); waiters now N peak N; events now N peak N`, where each of
// the four is its own peak.
void radio_obj_report(const char *board);

// ---- Time (rtos.c) --------------------------------------------------------

uint64_t radio_now_ns(void);
uint64_t radio_now_us(void);

// A tick count or a millisecond count as a timeout in nanoseconds;
// `RADIO_BLOCKING` is `RADIO_FOREVER`.
uint64_t radio_ticks_ns(uint32_t ticks);
uint64_t radio_ms_ns(uint32_t ms);


// ---- The log ring (ring.c) ------------------------------------------------

// Append one line, whole or not at all, a newline added when `text` lacks
// one. Nothing here traps or parks, so it is legal inside a section. A line
// that does not fit is dropped and counted; the count is written, as a line
// of its own, ahead of the next line that fits. Returns 1 when `text` was
// appended.
uint32_t radio_log_write(const char *text, uint32_t len);

// Format a line (`%s`, `%u`, `%d`, `%x`, `%%`) and append it.
void radio_logf(const char *format, ...);

// Move up to `cap` bytes out of the ring, oldest first; the number moved.
uint32_t radio_log_read(char *out, uint32_t cap);

// The bytes waiting, and the lines dropped since the ring last took one.
uint32_t radio_log_pending(void);
uint32_t radio_log_dropped(void);

// Write everything waiting to the runtime's console. A thread that may park
// calls this outside a section: the console's writer takes a lock.
void radio_log_drain(void);

// Write what a drain takes to `write` instead of the console (NULL restores
// it): a test reads the transcript a run made.
void radio_log_set_sink(void (*write)(const char *bytes, uintptr_t len));

// ---- Tasks ----------------------------------------------------------------

struct radio_thread;

// The calling thread's record, made on its first call. A thread the adapter
// did not start is registered by it, and stops the radio off core 0.
struct radio_thread *radio_self(void);

// Make a task: a thread of the process, its stack from the process's arena,
// started at the band `owner` and `priority` choose. `*handle` (when not NULL)
// is written before the thread can run. Returns 1, or 0 when the process has
// no thread, stack or record left. `core` is logged and otherwise ignored: the
// task starts on the creator's core, which the radio holds to core 0.
int radio_task_create(radio_owner owner, void (*entry)(void *),
                      const char *name, uint32_t stack_bytes, void *param,
                      uint32_t priority, void **handle, uint32_t core);

// End `task`: the caller itself when it is NULL or the caller's own record,
// which does not return. Another task leaves the list it waits on inside this
// call, so what it waited on may be deleted at once, and exits at its next
// wait of the adapter's, giving back the mutexes it holds. A task parked on a
// mutex exits once it has the mutex.
void radio_task_delete(struct radio_thread *task);

// Wake `task` from whatever park it is in: a task that is not parked has the
// wake latched, and its next wait looks again.
void radio_task_wake(struct radio_thread *task);

// Park for a number of ticks (0 yields), and give the processor up.
void radio_task_delay(uint32_t ticks);
void radio_task_yield(void);

uint32_t radio_thread_priority(const struct radio_thread *task);
uint32_t radio_thread_id(const struct radio_thread *task);

// The stack `task` runs on.
const uint8_t *radio_thread_stack(const struct radio_thread *task);

// Hand back the stack of a thread that has ended or is ending, `id` being the
// thread's: a task made later takes it once the kernel says no thread has
// `id`, and not before. A stack that finds the list full of live threads is
// leaked, and the ring says so.
void radio_stack_retire(uint8_t *stack, uint32_t bytes, uint32_t id);

// The tests' seams on the list of dead stacks: a stack of at least `bytes`
// from it, the hook called between a thread's probe and the re-check of its
// entry, every entry given an id as another thread's relisting would, and
// whether a stack is listed.
uint8_t *radio_stack_take(uint32_t bytes, uint32_t *have);
void radio_stack_set_probe_hook(void (*hook)(void));
void radio_stack_relist_as(uint32_t id);
int radio_stack_is_listed(const uint8_t *stack);

// The calling thread's own binary semaphore, made on first use.
struct radio_sem *radio_thread_sem(void);

// The band `owner` and `priority` start a task at.
uint32_t radio_band(radio_owner owner, uint32_t priority);

// ---- Semaphores, mutexes, queues, event groups ----------------------------

struct radio_sem;
struct radio_mutex;
struct radio_queue;
struct radio_evgroup;

struct radio_sem *radio_sem_create(uint32_t max, uint32_t initial);
void radio_sem_delete(struct radio_sem *sem);
int radio_sem_take(struct radio_sem *sem, uint64_t timeout_ns);
int radio_sem_give(struct radio_sem *sem);
uint32_t radio_sem_count(struct radio_sem *sem);
// The threads parked on `sem`, which a thread that waits on another's park
// reads instead of the clock.
uint32_t radio_sem_waiting(struct radio_sem *sem);

// A recursive mutex over `sos.Lock`: the holder is raised to the level of the
// threads waiting for it. Unlocking a mutex the caller does not hold fails.
struct radio_mutex *radio_mutex_create(void);
void radio_mutex_delete(struct radio_mutex *mutex);
int radio_mutex_lock(struct radio_mutex *mutex, uint64_t timeout_ns);
int radio_mutex_unlock(struct radio_mutex *mutex);

struct radio_queue *radio_queue_create(uint32_t length, uint32_t item_size);
// The same, its record and storage in the frames heap when it has room (IDF's
// Wi-Fi `_queue_create`, `memory.h`).
struct radio_queue *radio_queue_create_frames(uint32_t length,
                                              uint32_t item_size);
// A NULL queue is no queue, and deleting it does nothing.
void radio_queue_delete(struct radio_queue *queue);
int radio_queue_send(struct radio_queue *queue, const void *item,
                     int front, uint64_t timeout_ns);
int radio_queue_recv(struct radio_queue *queue, void *item,
                     uint64_t timeout_ns);
uint32_t radio_queue_waiting(struct radio_queue *queue);

// The threads waiting on `queue` to send or receive.
uint32_t radio_queue_blocked(struct radio_queue *queue);

// FreeRTOS's event group: 24 usable bits.
#define RADIO_EVENT_BITS 0x00ffffffu

struct radio_evgroup *radio_evgroup_create(void);
void radio_evgroup_delete(struct radio_evgroup *group);
uint32_t radio_evgroup_set(struct radio_evgroup *group, uint32_t bits);
uint32_t radio_evgroup_clear(struct radio_evgroup *group, uint32_t bits);
uint32_t radio_evgroup_wait(struct radio_evgroup *group, uint32_t bits,
                            int clear_on_exit, int wait_for_all,
                            uint64_t timeout_ns);

// ---- Software timers (timers.c) -------------------------------------------

// The libraries' `ETSTimer`, by the address they hold it at: `setfn` makes the
// timer's record, `arm` and `arm_us` set it running (`repeat` rearms it at its
// own period), `disarm` stops it and `done` drops the record. A callback runs
// on the timer thread, which `setfn` starts, outside the section.
// A timer keeps the function of its first `setfn` until `done`; a NULL function
// is refused.
void radio_timer_setfn(void *timer, void (*callback)(void *), void *arg);
void radio_timer_arm_ns(void *timer, uint64_t delay_ns, int repeat);
void radio_timer_disarm(void *timer);
void radio_timer_done(void *timer);

// Timers that are armed now.
uint32_t radio_timer_armed(void);

#endif
