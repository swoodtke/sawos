// The table entries `adapter.c` implements, each by the name `tables.c` gives
// its member (`radio_wifi_*`, `radio_coex_*`, `radio_bt_*`), with the
// signature the libraries call it by. `tables.c` stores them as `radio_fn`,
// the one pointer type its members share; the tests call them back through
// their own types.

#ifndef RADIO_ADAPTER_H
#define RADIO_ADAPTER_H

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

// ---- Wi-Fi: wifi_osi_funcs_t ----------------------------------------------

void *radio_wifi_spin_lock_create(void);
void radio_wifi_spin_lock_delete(void *lock);
uint32_t radio_wifi_wifi_int_disable(void *mux);
void radio_wifi_wifi_int_restore(void *mux, uint32_t level);
void radio_wifi_task_yield_from_isr(void);
void *radio_wifi_semphr_create(uint32_t max, uint32_t initial);
void radio_wifi_semphr_delete(void *sem);
int32_t radio_wifi_semphr_take(void *sem, uint32_t ticks);
int32_t radio_wifi_semphr_give(void *sem);
void *radio_wifi_wifi_thread_semphr_get(void);
void *radio_wifi_mutex_create(void);
void *radio_wifi_recursive_mutex_create(void);
void radio_wifi_mutex_delete(void *mutex);
int32_t radio_wifi_mutex_lock(void *mutex);
int32_t radio_wifi_mutex_unlock(void *mutex);
void *radio_wifi_queue_create(uint32_t length, uint32_t item_size);
void radio_wifi_queue_delete(void *queue);
int32_t radio_wifi_queue_send(void *queue, void *item, uint32_t ticks);
int32_t radio_wifi_queue_send_from_isr(void *queue, void *item, void *woken);
int32_t radio_wifi_queue_send_to_back(void *queue, void *item, uint32_t ticks);
int32_t radio_wifi_queue_send_to_front(void *queue, void *item,
                                       uint32_t ticks);
int32_t radio_wifi_queue_recv(void *queue, void *item, uint32_t ticks);
uint32_t radio_wifi_queue_msg_waiting(void *queue);
void *radio_wifi_event_group_create(void);
void radio_wifi_event_group_delete(void *group);
uint32_t radio_wifi_event_group_set_bits(void *group, uint32_t bits);
uint32_t radio_wifi_event_group_clear_bits(void *group, uint32_t bits);
uint32_t radio_wifi_event_group_wait_bits(void *group, uint32_t bits,
                                          int clear_on_exit, int wait_for_all,
                                          uint32_t ticks);
int32_t radio_wifi_task_create_pinned_to_core(void *entry, const char *name,
                                              uint32_t stack_bytes,
                                              void *param, uint32_t priority,
                                              void *handle, uint32_t core);
int32_t radio_wifi_task_create(void *entry, const char *name,
                               uint32_t stack_bytes, void *param,
                               uint32_t priority, void *handle);
void radio_wifi_task_delete(void *task);
void radio_wifi_task_delay(uint32_t ticks);
int32_t radio_wifi_task_ms_to_tick(uint32_t ms);
void *radio_wifi_task_get_current_task(void);
int32_t radio_wifi_task_get_max_priority(void);
void radio_wifi_timer_arm(void *timer, uint32_t ms, uint32_t repeat);
void radio_wifi_timer_disarm(void *timer);
void radio_wifi_timer_done(void *timer);
void radio_wifi_timer_setfn(void *timer, void *callback, void *arg);
void radio_wifi_timer_arm_us(void *timer, uint32_t us, uint32_t repeat);
int64_t radio_wifi_esp_timer_get_time(void);
void *radio_wifi_wifi_create_queue(int32_t length, int32_t item_size);
void radio_wifi_wifi_delete_queue(void *queue);

// Memory (`memory.h` says which arena each takes). The NVS, random and MAC
// entries are `platform.h`'s.
void *radio_wifi_malloc(size_t size);
void radio_wifi_free(void *block);
uint32_t radio_wifi_get_free_heap_size(void);
void *radio_wifi_malloc_internal(size_t size);
void *radio_wifi_realloc_internal(void *block, size_t size);
void *radio_wifi_calloc_internal(size_t count, size_t size);
void *radio_wifi_zalloc_internal(size_t size);
void *radio_wifi_wifi_malloc(size_t size);
void *radio_wifi_wifi_realloc(void *block, size_t size);
void *radio_wifi_wifi_calloc(size_t count, size_t size);
void *radio_wifi_wifi_zalloc(size_t size);

// ---- The PHY, the modem's clock and reset (phy_entries.c) -----------------

void radio_wifi_phy_enable(void);
void radio_wifi_phy_disable(void);
int32_t radio_wifi_phy_update_country_info(const char *country);
void radio_wifi_wifi_reset_mac(void);
void radio_wifi_wifi_clock_enable(void);
void radio_wifi_wifi_clock_disable(void);
void radio_wifi_wifi_rtc_enable_iso(void);
void radio_wifi_wifi_rtc_disable_iso(void);

// ---- The rest of the Wi-Fi table (wifi_entries.c) -------------------------

int32_t radio_wifi_env_is_chip(void);
void radio_wifi_dport_access_stall_other_cpu_start_wrap(void);
void radio_wifi_dport_access_stall_other_cpu_end_wrap(void);
void radio_wifi_wifi_apb80m_request(void);
void radio_wifi_wifi_apb80m_release(void);
int32_t radio_wifi_get_time(void *time);
uint32_t radio_wifi_slowclk_cal_get(void);
void radio_wifi_log_write(uint32_t level, const char *tag, const char *format,
                          ...);
void radio_wifi_log_writev(uint32_t level, const char *tag, const char *format,
                           va_list args);
uint32_t radio_wifi_log_timestamp(void);

// The registers the slow clock's calibration is read through: a test replaces
// the reader (NULL restores the device's).
void radio_slowclk_set_reader(uint32_t (*read)(uintptr_t address));

// The libraries' print hooks' common body: `text` formatted into 79
// characters, its trailing newlines and spaces cut, and logged behind `tag`.
int radio_lib_printf(const char *tag, const char *format, va_list args);

// ---- Coexistence: coex_adapter_funcs_t ------------------------------------

void radio_coex_task_yield_from_isr(void);
void *radio_coex_semphr_create(uint32_t max, uint32_t initial);
void radio_coex_semphr_delete(void *sem);
int32_t radio_coex_semphr_take_from_isr(void *sem, void *woken);
int32_t radio_coex_semphr_give_from_isr(void *sem, void *woken);
int32_t radio_coex_semphr_take(void *sem, uint32_t ticks);
int32_t radio_coex_semphr_give(void *sem);
int64_t radio_coex_esp_timer_get_time(void);
void *radio_coex_malloc_internal(size_t size);
void radio_coex_free(void *block);
void radio_coex_timer_disarm(void *timer);
void radio_coex_timer_done(void *timer);
void radio_coex_timer_setfn(void *timer, void *callback, void *arg);
void radio_coex_timer_arm_us(void *timer, uint32_t us, uint32_t repeat);

// ---- BLE: osi_funcs_t (its timeouts are milliseconds) ---------------------

void radio_bt_global_intr_disable(void);
void radio_bt_global_intr_restore(void);
void radio_bt_task_yield(void);
void radio_bt_task_yield_from_isr(void);
void *radio_bt_semphr_create(uint32_t max, uint32_t initial);
void radio_bt_semphr_delete(void *sem);
int32_t radio_bt_semphr_take_from_isr(void *sem, void *woken);
int32_t radio_bt_semphr_give_from_isr(void *sem, void *woken);
int32_t radio_bt_semphr_take(void *sem, uint32_t ms);
int32_t radio_bt_semphr_give(void *sem);
void *radio_bt_mutex_create(void);
void radio_bt_mutex_delete(void *mutex);
int32_t radio_bt_mutex_lock(void *mutex);
int32_t radio_bt_mutex_unlock(void *mutex);
void *radio_bt_queue_create(uint32_t length, uint32_t item_size);
void radio_bt_queue_delete(void *queue);
int32_t radio_bt_queue_send(void *queue, void *item, uint32_t ms);
int32_t radio_bt_queue_send_from_isr(void *queue, void *item, void *woken);
int32_t radio_bt_queue_recv(void *queue, void *item, uint32_t ms);
int32_t radio_bt_queue_recv_from_isr(void *queue, void *item, void *woken);
int32_t radio_bt_task_create(void *entry, const char *name,
                             uint32_t stack_bytes, void *param,
                             uint32_t priority, void *handle, uint32_t core);
void radio_bt_task_delete(void *task);
void *radio_bt_malloc(size_t size);
void *radio_bt_malloc_internal(size_t size);
void radio_bt_free(void *block);

// ---- The PHY's critical section (library names) ---------------------------

uint32_t phy_enter_critical(void);
void phy_exit_critical(uint32_t level);

#endif
