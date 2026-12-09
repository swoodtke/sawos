// The tables' RTOS, timer and critical-section entries, each a thin wrapper
// that gives a library's call its sawos object (`rtos.h`). The wrappers keep
// FreeRTOS's answers: 1 for pdTRUE and 0 for pdFALSE, the value a group or
// queue holds where FreeRTOS answers one, and a timeout in the unit the
// table's own members are in (ticks for Wi-Fi and coexistence, milliseconds
// for BLE).
//
// An entry a handler may call is the same call as the task's with the poll
// timeout: a handler of the radio is an ordinary thread here, so it blocks
// where a task would, and an entry that must not (`*_from_isr`) never does.
// None of them reports a higher-priority wake: a wake preempts the running
// thread at once when the woken one is above it, so the yield a handler would
// ask for has happened by the time the call returns.

#include <stddef.h>
#include <stdint.h>

#include "adapter.h"
#include "memory.h"
#include "radio.h"
#include "rtos.h"

// Clear the flag a `*_from_isr` entry reports a higher-priority wake in.
static void no_yield_needed(void *woken) {
    if (woken != NULL) {
        *(int32_t *)woken = 0;
    }
}

// ---- Critical sections ----------------------------------------------------

// An entry that enters the section for a library records the section's length
// under the library's call (`radio_cs_enter_at`, section.c).

// The spin lock the libraries pass to their critical sections is only a name
// for the section: the section is the exclusion, so the lock holds no state.
void *radio_wifi_spin_lock_create(void) {
    RADIO_ENTRY();
    return radio_alloc(8);
}

void radio_wifi_spin_lock_delete(void *lock) {
    RADIO_ENTRY();
    radio_free(lock);
}

uint32_t radio_wifi_wifi_int_disable(void *mux) {
    (void)mux;
    radio_cs_enter_at(__builtin_return_address(0));
    return 0;
}

void radio_wifi_wifi_int_restore(void *mux, uint32_t level) {
    (void)mux;
    (void)level;
    radio_cs_leave();
}

void radio_bt_global_intr_disable(void) {
    radio_cs_enter_at(__builtin_return_address(0));
}

void radio_bt_global_intr_restore(void) {
    radio_cs_leave();
}

uint32_t phy_enter_critical(void) {
    radio_cs_enter_at(__builtin_return_address(0));
    return 0;
}

void phy_exit_critical(uint32_t level) {
    (void)level;
    radio_cs_leave();
}

// ---- Yields ---------------------------------------------------------------

void radio_wifi_task_yield_from_isr(void) {
    RADIO_ENTRY();
}

void radio_coex_task_yield_from_isr(void) {
    RADIO_ENTRY();
}

void radio_bt_task_yield_from_isr(void) {
    RADIO_ENTRY();
}

void radio_bt_task_yield(void) {
    RADIO_ENTRY();
    radio_task_yield();
}

// ---- Semaphores -----------------------------------------------------------

void *radio_wifi_semphr_create(uint32_t max, uint32_t initial) {
    RADIO_ENTRY();
    return radio_sem_create(max, initial);
}

void radio_wifi_semphr_delete(void *sem) {
    RADIO_ENTRY();
    radio_sem_delete(sem);
}

int32_t radio_wifi_semphr_take(void *sem, uint32_t ticks) {
    RADIO_ENTRY();
    return radio_sem_take(sem, radio_ticks_ns(ticks));
}

int32_t radio_wifi_semphr_give(void *sem) {
    RADIO_ENTRY();
    return radio_sem_give(sem);
}

void *radio_wifi_wifi_thread_semphr_get(void) {
    RADIO_ENTRY();
    return radio_thread_sem();
}

void *radio_coex_semphr_create(uint32_t max, uint32_t initial) {
    RADIO_ENTRY();
    return radio_sem_create(max, initial);
}

void radio_coex_semphr_delete(void *sem) {
    RADIO_ENTRY();
    radio_sem_delete(sem);
}

int32_t radio_coex_semphr_take_from_isr(void *sem, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_sem_take(sem, 0);
}

int32_t radio_coex_semphr_give_from_isr(void *sem, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_sem_give(sem);
}

int32_t radio_coex_semphr_take(void *sem, uint32_t ticks) {
    RADIO_ENTRY();
    return radio_sem_take(sem, radio_ticks_ns(ticks));
}

int32_t radio_coex_semphr_give(void *sem) {
    RADIO_ENTRY();
    return radio_sem_give(sem);
}

void *radio_bt_semphr_create(uint32_t max, uint32_t initial) {
    RADIO_ENTRY();
    return radio_sem_create(max, initial);
}

void radio_bt_semphr_delete(void *sem) {
    RADIO_ENTRY();
    radio_sem_delete(sem);
}

int32_t radio_bt_semphr_take_from_isr(void *sem, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_sem_take(sem, 0);
}

int32_t radio_bt_semphr_give_from_isr(void *sem, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_sem_give(sem);
}

int32_t radio_bt_semphr_take(void *sem, uint32_t ms) {
    RADIO_ENTRY();
    return radio_sem_take(sem, radio_ms_ns(ms));
}

int32_t radio_bt_semphr_give(void *sem) {
    RADIO_ENTRY();
    return radio_sem_give(sem);
}

// ---- Mutexes --------------------------------------------------------------

// Both of Wi-Fi's creators make the recursive mutex the libraries lock with.
void *radio_wifi_mutex_create(void) {
    RADIO_ENTRY();
    return radio_mutex_create();
}

void *radio_wifi_recursive_mutex_create(void) {
    RADIO_ENTRY();
    return radio_mutex_create();
}

void radio_wifi_mutex_delete(void *mutex) {
    RADIO_ENTRY();
    radio_mutex_delete(mutex);
}

int32_t radio_wifi_mutex_lock(void *mutex) {
    RADIO_ENTRY();
    return radio_mutex_lock(mutex, RADIO_FOREVER);
}

int32_t radio_wifi_mutex_unlock(void *mutex) {
    RADIO_ENTRY();
    return radio_mutex_unlock(mutex);
}

void *radio_bt_mutex_create(void) {
    RADIO_ENTRY();
    return radio_mutex_create();
}

void radio_bt_mutex_delete(void *mutex) {
    RADIO_ENTRY();
    radio_mutex_delete(mutex);
}

int32_t radio_bt_mutex_lock(void *mutex) {
    RADIO_ENTRY();
    return radio_mutex_lock(mutex, RADIO_FOREVER);
}

int32_t radio_bt_mutex_unlock(void *mutex) {
    RADIO_ENTRY();
    return radio_mutex_unlock(mutex);
}

// ---- Queues ---------------------------------------------------------------

// IDF's `_queue_create` makes the queue's whole buffer in PSRAM when it can
// (esp_adapter.c:258-274); the queue `_wifi_create_queue` makes, and the BLE
// controller's, are internal (components/esp_wifi/esp32s3/esp_adapter.c:
// 112-151, components/bt/controller/esp32c3/bt.c:637-649).
void *radio_wifi_queue_create(uint32_t length, uint32_t item_size) {
    RADIO_ENTRY();
    return radio_queue_create_frames(length, item_size);
}

void radio_wifi_queue_delete(void *queue) {
    RADIO_ENTRY();
    radio_queue_delete(queue);
}

int32_t radio_wifi_queue_send(void *queue, void *item, uint32_t ticks) {
    RADIO_ENTRY();
    return radio_queue_send(queue, item, 0, radio_ticks_ns(ticks));
}

int32_t radio_wifi_queue_send_from_isr(void *queue, void *item, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_queue_send(queue, item, 0, 0);
}

int32_t radio_wifi_queue_send_to_back(void *queue, void *item,
                                      uint32_t ticks) {
    RADIO_ENTRY();
    return radio_queue_send(queue, item, 0, radio_ticks_ns(ticks));
}

int32_t radio_wifi_queue_send_to_front(void *queue, void *item,
                                       uint32_t ticks) {
    RADIO_ENTRY();
    return radio_queue_send(queue, item, 1, radio_ticks_ns(ticks));
}

int32_t radio_wifi_queue_recv(void *queue, void *item, uint32_t ticks) {
    RADIO_ENTRY();
    return radio_queue_recv(queue, item, radio_ticks_ns(ticks));
}

uint32_t radio_wifi_queue_msg_waiting(void *queue) {
    RADIO_ENTRY();
    return radio_queue_waiting(queue);
}

// What the libraries get from `_wifi_create_queue`: a record whose first word
// is the queue, as IDF's `wifi_static_queue_t`, with its storage word unused.
struct wifi_queue {
    void *handle;
    void *storage;
};

void *radio_wifi_wifi_create_queue(int32_t length, int32_t item_size) {
    RADIO_ENTRY();
    struct wifi_queue *wrapper = radio_alloc(sizeof *wrapper);
    if (wrapper == NULL) {
        return NULL;
    }
    wrapper->handle = radio_queue_create((uint32_t)length,
                                         (uint32_t)item_size);
    if (wrapper->handle == NULL) {
        radio_free(wrapper);
        return NULL;
    }
    return wrapper;
}

void radio_wifi_wifi_delete_queue(void *queue) {
    RADIO_ENTRY();
    struct wifi_queue *wrapper = queue;
    if (wrapper == NULL) {
        return;
    }
    radio_queue_delete(wrapper->handle);
    radio_free(wrapper);
}

void *radio_bt_queue_create(uint32_t length, uint32_t item_size) {
    RADIO_ENTRY();
    return radio_queue_create(length, item_size);
}

void radio_bt_queue_delete(void *queue) {
    RADIO_ENTRY();
    radio_queue_delete(queue);
}

int32_t radio_bt_queue_send(void *queue, void *item, uint32_t ms) {
    RADIO_ENTRY();
    return radio_queue_send(queue, item, 0, radio_ms_ns(ms));
}

int32_t radio_bt_queue_send_from_isr(void *queue, void *item, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_queue_send(queue, item, 0, 0);
}

int32_t radio_bt_queue_recv(void *queue, void *item, uint32_t ms) {
    RADIO_ENTRY();
    return radio_queue_recv(queue, item, radio_ms_ns(ms));
}

int32_t radio_bt_queue_recv_from_isr(void *queue, void *item, void *woken) {
    RADIO_ENTRY();
    no_yield_needed(woken);
    return radio_queue_recv(queue, item, 0);
}

// ---- Event groups ---------------------------------------------------------

void *radio_wifi_event_group_create(void) {
    RADIO_ENTRY();
    return radio_evgroup_create();
}

void radio_wifi_event_group_delete(void *group) {
    RADIO_ENTRY();
    radio_evgroup_delete(group);
}

uint32_t radio_wifi_event_group_set_bits(void *group, uint32_t bits) {
    RADIO_ENTRY();
    return radio_evgroup_set(group, bits);
}

uint32_t radio_wifi_event_group_clear_bits(void *group, uint32_t bits) {
    RADIO_ENTRY();
    return radio_evgroup_clear(group, bits);
}

uint32_t radio_wifi_event_group_wait_bits(void *group, uint32_t bits,
                                          int clear_on_exit, int wait_for_all,
                                          uint32_t ticks) {
    RADIO_ENTRY();
    return radio_evgroup_wait(group, bits, clear_on_exit, wait_for_all,
                              radio_ticks_ns(ticks));
}

// ---- Tasks ----------------------------------------------------------------

// FreeRTOS answers pdPASS, 1, for a task made and
// `errCOULD_NOT_ALLOCATE_REQUIRED_MEMORY`, -1, for one that is not.
static int32_t made(int created) {
    return created ? 1 : -1;
}

int32_t radio_wifi_task_create_pinned_to_core(void *entry, const char *name,
                                              uint32_t stack_bytes,
                                              void *param, uint32_t priority,
                                              void *handle, uint32_t core) {
    RADIO_ENTRY();
    return made(radio_task_create(RADIO_OWNER_WIFI, (void (*)(void *))entry,
                                  name, stack_bytes, param, priority, handle,
                                  core));
}

// `tskNO_AFFINITY`.
#define NO_AFFINITY 0x7fffffffu

int32_t radio_wifi_task_create(void *entry, const char *name,
                               uint32_t stack_bytes, void *param,
                               uint32_t priority, void *handle) {
    RADIO_ENTRY();
    return made(radio_task_create(RADIO_OWNER_WIFI, (void (*)(void *))entry,
                                  name, stack_bytes, param, priority, handle,
                                  NO_AFFINITY));
}

void radio_wifi_task_delete(void *task) {
    RADIO_ENTRY();
    radio_task_delete(task);
}

void radio_wifi_task_delay(uint32_t ticks) {
    RADIO_ENTRY();
    radio_task_delay(ticks);
}

int32_t radio_wifi_task_ms_to_tick(uint32_t ms) {
    RADIO_ENTRY();
    return (int32_t)(ms / RADIO_TICK_MS);
}

void *radio_wifi_task_get_current_task(void) {
    RADIO_ENTRY();
    return radio_self();
}

int32_t radio_wifi_task_get_max_priority(void) {
    RADIO_ENTRY();
    return RADIO_MAX_PRIORITIES;
}

int32_t radio_bt_task_create(void *entry, const char *name,
                             uint32_t stack_bytes, void *param,
                             uint32_t priority, void *handle, uint32_t core) {
    RADIO_ENTRY();
    return made(radio_task_create(RADIO_OWNER_BT, (void (*)(void *))entry, name,
                                  stack_bytes, param, priority, handle, core));
}

void radio_bt_task_delete(void *task) {
    RADIO_ENTRY();
    radio_task_delete(task);
}

// ---- Timers ---------------------------------------------------------------

// A library passes a `bool` as a word whose low byte is the value.
static int is_set(uint32_t flag) {
    return (flag & 0xffu) != 0;
}

void radio_wifi_timer_arm(void *timer, uint32_t ms, uint32_t repeat) {
    RADIO_ENTRY();
    radio_timer_arm_ns(timer, radio_ms_ns(ms), is_set(repeat));
}

void radio_wifi_timer_disarm(void *timer) {
    RADIO_ENTRY();
    radio_timer_disarm(timer);
}

void radio_wifi_timer_done(void *timer) {
    RADIO_ENTRY();
    radio_timer_done(timer);
}

void radio_wifi_timer_setfn(void *timer, void *callback, void *arg) {
    RADIO_ENTRY();
    radio_timer_setfn(timer, (void (*)(void *))callback, arg);
}

void radio_wifi_timer_arm_us(void *timer, uint32_t us, uint32_t repeat) {
    RADIO_ENTRY();
    radio_timer_arm_ns(timer, (uint64_t)us * 1000u, is_set(repeat));
}

void radio_coex_timer_disarm(void *timer) {
    RADIO_ENTRY();
    radio_timer_disarm(timer);
}

void radio_coex_timer_done(void *timer) {
    RADIO_ENTRY();
    radio_timer_done(timer);
}

void radio_coex_timer_setfn(void *timer, void *callback, void *arg) {
    RADIO_ENTRY();
    radio_timer_setfn(timer, (void (*)(void *))callback, arg);
}

void radio_coex_timer_arm_us(void *timer, uint32_t us, uint32_t repeat) {
    RADIO_ENTRY();
    radio_timer_arm_ns(timer, (uint64_t)us * 1000u, is_set(repeat));
}

// ---- Memory ---------------------------------------------------------------

// Which arena each entry takes, and why, is `memory.h`'s.

void *radio_wifi_malloc(size_t size) {
    RADIO_ENTRY();
    return radio_malloc_internal(size);
}

void radio_wifi_free(void *block) {
    RADIO_ENTRY();
    radio_free(block);
}

// `esp_get_free_internal_heap_size`.
uint32_t radio_wifi_get_free_heap_size(void) {
    RADIO_ENTRY();
    return radio_mem_free_internal();
}

void *radio_wifi_malloc_internal(size_t size) {
    RADIO_ENTRY();
    return radio_malloc_internal(size);
}

void *radio_wifi_realloc_internal(void *block, size_t size) {
    RADIO_ENTRY();
    return radio_realloc_internal(block, size);
}

void *radio_wifi_calloc_internal(size_t count, size_t size) {
    RADIO_ENTRY();
    return radio_calloc_internal(count, size);
}

void *radio_wifi_zalloc_internal(size_t size) {
    RADIO_ENTRY();
    return radio_calloc_internal(1, size);
}

void *radio_wifi_wifi_malloc(size_t size) {
    RADIO_ENTRY();
    return radio_malloc_frames(size);
}

void *radio_wifi_wifi_realloc(void *block, size_t size) {
    RADIO_ENTRY();
    return radio_realloc_frames(block, size);
}

void *radio_wifi_wifi_calloc(size_t count, size_t size) {
    RADIO_ENTRY();
    return radio_calloc_frames(count, size);
}

void *radio_wifi_wifi_zalloc(size_t size) {
    RADIO_ENTRY();
    return radio_calloc_frames(1, size);
}

void *radio_coex_malloc_internal(size_t size) {
    RADIO_ENTRY();
    return radio_malloc_internal(size);
}

void radio_coex_free(void *block) {
    RADIO_ENTRY();
    radio_free(block);
}

void *radio_bt_malloc(size_t size) {
    RADIO_ENTRY();
    return radio_malloc_internal(size);
}

void *radio_bt_malloc_internal(size_t size) {
    RADIO_ENTRY();
    return radio_malloc_internal(size);
}

void radio_bt_free(void *block) {
    RADIO_ENTRY();
    radio_free(block);
}

// The libraries reference `free` by its C library name.
void free(void *block) {
    radio_free(block);
}

// ---- Time -----------------------------------------------------------------

int64_t radio_wifi_esp_timer_get_time(void) {
    RADIO_ENTRY();
    return (int64_t)radio_now_us();
}

int64_t radio_coex_esp_timer_get_time(void) {
    RADIO_ENTRY();
    return (int64_t)radio_now_us();
}
