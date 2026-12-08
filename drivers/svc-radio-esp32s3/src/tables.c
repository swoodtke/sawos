// The adapter tables the libraries read through the ROM's fixed words, laid
// out by IDF v5.4.1's structs for the ESP32-S3 and each member a stub that
// records its name and stops the process (`stubs.c`). Nothing here runs: the
// package is built to be linked, and the units that give the tables their
// bodies replace the stubs one by one.
//
// A member's type is written as one function-pointer type: the libraries read
// the table by offset, and the stubs never let a call use its arguments. Each
// struct follows its header, not the initializer IDF's adapter writes, so a
// member that initializer leaves out is still a slot here (the coexistence
// table's `_env_is_chip` and `_xtal_freq_get`); `espressif.pin` names the
// headers. A member IDF leaves NULL is NULL here too, since a library may test
// it, and a stub would turn absent into present and fatal: eight in all, one
// of the Wi-Fi table, two of the coexistence table and five of the BLE one
// (`osi_funcs_ro`, which IDF copies and never changes). The sizes are
// asserted below: each table's members are its function pointers and its
// version and magic words.

#include <stddef.h>
#include <stdint.h>

#include "radio.h"

typedef void (*radio_fn)(void);

// wifi_osi_funcs_t, ESP_WIFI_OS_ADAPTER_VERSION 8
// components/esp_wifi/include/esp_private/wifi_os_adapter.h
struct wifi_osi_funcs {
    uint32_t _version;
    radio_fn _env_is_chip;
    radio_fn _set_intr;
    radio_fn _clear_intr;
    radio_fn _set_isr;
    radio_fn _ints_on;
    radio_fn _ints_off;
    radio_fn _is_from_isr;
    radio_fn _spin_lock_create;
    radio_fn _spin_lock_delete;
    radio_fn _wifi_int_disable;
    radio_fn _wifi_int_restore;
    radio_fn _task_yield_from_isr;
    radio_fn _semphr_create;
    radio_fn _semphr_delete;
    radio_fn _semphr_take;
    radio_fn _semphr_give;
    radio_fn _wifi_thread_semphr_get;
    radio_fn _mutex_create;
    radio_fn _recursive_mutex_create;
    radio_fn _mutex_delete;
    radio_fn _mutex_lock;
    radio_fn _mutex_unlock;
    radio_fn _queue_create;
    radio_fn _queue_delete;
    radio_fn _queue_send;
    radio_fn _queue_send_from_isr;
    radio_fn _queue_send_to_back;
    radio_fn _queue_send_to_front;
    radio_fn _queue_recv;
    radio_fn _queue_msg_waiting;
    radio_fn _event_group_create;
    radio_fn _event_group_delete;
    radio_fn _event_group_set_bits;
    radio_fn _event_group_clear_bits;
    radio_fn _event_group_wait_bits;
    radio_fn _task_create_pinned_to_core;
    radio_fn _task_create;
    radio_fn _task_delete;
    radio_fn _task_delay;
    radio_fn _task_ms_to_tick;
    radio_fn _task_get_current_task;
    radio_fn _task_get_max_priority;
    radio_fn _malloc;
    radio_fn _free;
    radio_fn _event_post;
    radio_fn _get_free_heap_size;
    radio_fn _rand;
    radio_fn _dport_access_stall_other_cpu_start_wrap;
    radio_fn _dport_access_stall_other_cpu_end_wrap;
    radio_fn _wifi_apb80m_request;
    radio_fn _wifi_apb80m_release;
    radio_fn _phy_disable;
    radio_fn _phy_enable;
    radio_fn _phy_update_country_info;
    radio_fn _read_mac;
    radio_fn _timer_arm;
    radio_fn _timer_disarm;
    radio_fn _timer_done;
    radio_fn _timer_setfn;
    radio_fn _timer_arm_us;
    radio_fn _wifi_reset_mac;
    radio_fn _wifi_clock_enable;
    radio_fn _wifi_clock_disable;
    radio_fn _wifi_rtc_enable_iso;
    radio_fn _wifi_rtc_disable_iso;
    radio_fn _esp_timer_get_time;
    radio_fn _nvs_set_i8;
    radio_fn _nvs_get_i8;
    radio_fn _nvs_set_u8;
    radio_fn _nvs_get_u8;
    radio_fn _nvs_set_u16;
    radio_fn _nvs_get_u16;
    radio_fn _nvs_open;
    radio_fn _nvs_close;
    radio_fn _nvs_commit;
    radio_fn _nvs_set_blob;
    radio_fn _nvs_get_blob;
    radio_fn _nvs_erase_key;
    radio_fn _get_random;
    radio_fn _get_time;
    radio_fn _random;
    radio_fn _slowclk_cal_get;
    radio_fn _log_write;
    radio_fn _log_writev;
    radio_fn _log_timestamp;
    radio_fn _malloc_internal;
    radio_fn _realloc_internal;
    radio_fn _calloc_internal;
    radio_fn _zalloc_internal;
    radio_fn _wifi_malloc;
    radio_fn _wifi_realloc;
    radio_fn _wifi_calloc;
    radio_fn _wifi_zalloc;
    radio_fn _wifi_create_queue;
    radio_fn _wifi_delete_queue;
    radio_fn _coex_init;
    radio_fn _coex_deinit;
    radio_fn _coex_enable;
    radio_fn _coex_disable;
    radio_fn _coex_status_get;
    radio_fn _coex_condition_set;
    radio_fn _coex_wifi_request;
    radio_fn _coex_wifi_release;
    radio_fn _coex_wifi_channel_set;
    radio_fn _coex_event_duration_get;
    radio_fn _coex_pti_get;
    radio_fn _coex_schm_status_bit_clear;
    radio_fn _coex_schm_status_bit_set;
    radio_fn _coex_schm_interval_set;
    radio_fn _coex_schm_interval_get;
    radio_fn _coex_schm_curr_period_get;
    radio_fn _coex_schm_curr_phase_get;
    radio_fn _coex_schm_process_restart;
    radio_fn _coex_schm_register_cb;
    radio_fn _coex_register_start_cb;
    radio_fn _coex_schm_flexible_period_set;
    radio_fn _coex_schm_flexible_period_get;
    uint32_t _magic;
};
_Static_assert(sizeof(struct wifi_osi_funcs) == 119 * 4,
               "wifi_osi_funcs_t has 119 members");

// coex_adapter_funcs_t, COEX_ADAPTER_VERSION 2
// components/esp_coex/include/private/esp_coexist_adapter.h
struct coex_adapter_funcs {
    uint32_t _version;
    radio_fn _task_yield_from_isr;
    radio_fn _semphr_create;
    radio_fn _semphr_delete;
    radio_fn _semphr_take_from_isr;
    radio_fn _semphr_give_from_isr;
    radio_fn _semphr_take;
    radio_fn _semphr_give;
    radio_fn _is_in_isr;
    radio_fn _malloc_internal;
    radio_fn _free;
    radio_fn _esp_timer_get_time;
    radio_fn _env_is_chip;
    radio_fn _timer_disarm;
    radio_fn _timer_done;
    radio_fn _timer_setfn;
    radio_fn _timer_arm_us;
    radio_fn _debug_matrix_init;
    radio_fn _xtal_freq_get;
    uint32_t _magic;
};
_Static_assert(sizeof(struct coex_adapter_funcs) == 20 * 4,
               "coex_adapter_funcs_t has 20 members");

// struct osi_funcs_t, OSI_VERSION 0x00010009
// components/bt/controller/esp32c3/bt.c
struct bt_osi_funcs {
    uint32_t _magic;
    uint32_t _version;
    radio_fn _interrupt_alloc;
    radio_fn _interrupt_free;
    radio_fn _interrupt_handler_set_rsv;
    radio_fn _global_intr_disable;
    radio_fn _global_intr_restore;
    radio_fn _task_yield;
    radio_fn _task_yield_from_isr;
    radio_fn _semphr_create;
    radio_fn _semphr_delete;
    radio_fn _semphr_take_from_isr;
    radio_fn _semphr_give_from_isr;
    radio_fn _semphr_take;
    radio_fn _semphr_give;
    radio_fn _mutex_create;
    radio_fn _mutex_delete;
    radio_fn _mutex_lock;
    radio_fn _mutex_unlock;
    radio_fn _queue_create;
    radio_fn _queue_delete;
    radio_fn _queue_send;
    radio_fn _queue_send_from_isr;
    radio_fn _queue_recv;
    radio_fn _queue_recv_from_isr;
    radio_fn _task_create;
    radio_fn _task_delete;
    radio_fn _is_in_isr;
    radio_fn _cause_sw_intr_to_core;
    radio_fn _malloc;
    radio_fn _malloc_internal;
    radio_fn _free;
    radio_fn _read_efuse_mac;
    radio_fn _srand;
    radio_fn _rand;
    radio_fn _btdm_lpcycles_2_hus;
    radio_fn _btdm_hus_2_lpcycles;
    radio_fn _btdm_sleep_check_duration;
    radio_fn _btdm_sleep_enter_phase1;
    radio_fn _btdm_sleep_enter_phase2;
    radio_fn _btdm_sleep_exit_phase1;
    radio_fn _btdm_sleep_exit_phase2;
    radio_fn _btdm_sleep_exit_phase3;
    radio_fn _coex_wifi_sleep_set;
    radio_fn _coex_core_ble_conn_dyn_prio_get;
    radio_fn _coex_schm_register_btdm_callback;
    radio_fn _coex_schm_status_bit_set;
    radio_fn _coex_schm_status_bit_clear;
    radio_fn _coex_schm_interval_get;
    radio_fn _coex_schm_curr_period_get;
    radio_fn _coex_schm_curr_phase_get;
    radio_fn _interrupt_enable;
    radio_fn _interrupt_disable;
    radio_fn _esp_hw_power_down;
    radio_fn _esp_hw_power_up;
    radio_fn _ets_backup_dma_copy;
    radio_fn _ets_delay_us;
    radio_fn _btdm_rom_table_ready;
    radio_fn _coex_bt_wakeup_request;
    radio_fn _coex_bt_wakeup_request_end;
};
_Static_assert(sizeof(struct bt_osi_funcs) == 60 * 4,
               "osi_funcs_t has 60 members");

// The Wi-Fi table. IDF's initializer never sets `_coex_condition_set`, so it
// stays NULL here as it does there.
RADIO_STUB(radio_wifi_env_is_chip)
RADIO_STUB(radio_wifi_set_intr)
RADIO_STUB(radio_wifi_clear_intr)
RADIO_STUB(radio_wifi_set_isr)
RADIO_STUB(radio_wifi_ints_on)
RADIO_STUB(radio_wifi_ints_off)
RADIO_STUB(radio_wifi_is_from_isr)
RADIO_STUB(radio_wifi_spin_lock_create)
RADIO_STUB(radio_wifi_spin_lock_delete)
RADIO_STUB(radio_wifi_wifi_int_disable)
RADIO_STUB(radio_wifi_wifi_int_restore)
RADIO_STUB(radio_wifi_task_yield_from_isr)
RADIO_STUB(radio_wifi_semphr_create)
RADIO_STUB(radio_wifi_semphr_delete)
RADIO_STUB(radio_wifi_semphr_take)
RADIO_STUB(radio_wifi_semphr_give)
RADIO_STUB(radio_wifi_wifi_thread_semphr_get)
RADIO_STUB(radio_wifi_mutex_create)
RADIO_STUB(radio_wifi_recursive_mutex_create)
RADIO_STUB(radio_wifi_mutex_delete)
RADIO_STUB(radio_wifi_mutex_lock)
RADIO_STUB(radio_wifi_mutex_unlock)
RADIO_STUB(radio_wifi_queue_create)
RADIO_STUB(radio_wifi_queue_delete)
RADIO_STUB(radio_wifi_queue_send)
RADIO_STUB(radio_wifi_queue_send_from_isr)
RADIO_STUB(radio_wifi_queue_send_to_back)
RADIO_STUB(radio_wifi_queue_send_to_front)
RADIO_STUB(radio_wifi_queue_recv)
RADIO_STUB(radio_wifi_queue_msg_waiting)
RADIO_STUB(radio_wifi_event_group_create)
RADIO_STUB(radio_wifi_event_group_delete)
RADIO_STUB(radio_wifi_event_group_set_bits)
RADIO_STUB(radio_wifi_event_group_clear_bits)
RADIO_STUB(radio_wifi_event_group_wait_bits)
RADIO_STUB(radio_wifi_task_create_pinned_to_core)
RADIO_STUB(radio_wifi_task_create)
RADIO_STUB(radio_wifi_task_delete)
RADIO_STUB(radio_wifi_task_delay)
RADIO_STUB(radio_wifi_task_ms_to_tick)
RADIO_STUB(radio_wifi_task_get_current_task)
RADIO_STUB(radio_wifi_task_get_max_priority)
RADIO_STUB(radio_wifi_malloc)
RADIO_STUB(radio_wifi_free)
RADIO_STUB(radio_wifi_event_post)
RADIO_STUB(radio_wifi_get_free_heap_size)
RADIO_STUB(radio_wifi_rand)
RADIO_STUB(radio_wifi_dport_access_stall_other_cpu_start_wrap)
RADIO_STUB(radio_wifi_dport_access_stall_other_cpu_end_wrap)
RADIO_STUB(radio_wifi_wifi_apb80m_request)
RADIO_STUB(radio_wifi_wifi_apb80m_release)
RADIO_STUB(radio_wifi_phy_disable)
RADIO_STUB(radio_wifi_phy_enable)
RADIO_STUB(radio_wifi_phy_update_country_info)
RADIO_STUB(radio_wifi_read_mac)
RADIO_STUB(radio_wifi_timer_arm)
RADIO_STUB(radio_wifi_timer_disarm)
RADIO_STUB(radio_wifi_timer_done)
RADIO_STUB(radio_wifi_timer_setfn)
RADIO_STUB(radio_wifi_timer_arm_us)
RADIO_STUB(radio_wifi_wifi_reset_mac)
RADIO_STUB(radio_wifi_wifi_clock_enable)
RADIO_STUB(radio_wifi_wifi_clock_disable)
RADIO_STUB(radio_wifi_wifi_rtc_enable_iso)
RADIO_STUB(radio_wifi_wifi_rtc_disable_iso)
RADIO_STUB(radio_wifi_esp_timer_get_time)
RADIO_STUB(radio_wifi_nvs_set_i8)
RADIO_STUB(radio_wifi_nvs_get_i8)
RADIO_STUB(radio_wifi_nvs_set_u8)
RADIO_STUB(radio_wifi_nvs_get_u8)
RADIO_STUB(radio_wifi_nvs_set_u16)
RADIO_STUB(radio_wifi_nvs_get_u16)
RADIO_STUB(radio_wifi_nvs_open)
RADIO_STUB(radio_wifi_nvs_close)
RADIO_STUB(radio_wifi_nvs_commit)
RADIO_STUB(radio_wifi_nvs_set_blob)
RADIO_STUB(radio_wifi_nvs_get_blob)
RADIO_STUB(radio_wifi_nvs_erase_key)
RADIO_STUB(radio_wifi_get_random)
RADIO_STUB(radio_wifi_get_time)
RADIO_STUB(radio_wifi_random)
RADIO_STUB(radio_wifi_slowclk_cal_get)
RADIO_STUB(radio_wifi_log_write)
RADIO_STUB(radio_wifi_log_writev)
RADIO_STUB(radio_wifi_log_timestamp)
RADIO_STUB(radio_wifi_malloc_internal)
RADIO_STUB(radio_wifi_realloc_internal)
RADIO_STUB(radio_wifi_calloc_internal)
RADIO_STUB(radio_wifi_zalloc_internal)
RADIO_STUB(radio_wifi_wifi_malloc)
RADIO_STUB(radio_wifi_wifi_realloc)
RADIO_STUB(radio_wifi_wifi_calloc)
RADIO_STUB(radio_wifi_wifi_zalloc)
RADIO_STUB(radio_wifi_wifi_create_queue)
RADIO_STUB(radio_wifi_wifi_delete_queue)
RADIO_STUB(radio_wifi_coex_init)
RADIO_STUB(radio_wifi_coex_deinit)
RADIO_STUB(radio_wifi_coex_enable)
RADIO_STUB(radio_wifi_coex_disable)
RADIO_STUB(radio_wifi_coex_status_get)
RADIO_STUB(radio_wifi_coex_wifi_request)
RADIO_STUB(radio_wifi_coex_wifi_release)
RADIO_STUB(radio_wifi_coex_wifi_channel_set)
RADIO_STUB(radio_wifi_coex_event_duration_get)
RADIO_STUB(radio_wifi_coex_pti_get)
RADIO_STUB(radio_wifi_coex_schm_status_bit_clear)
RADIO_STUB(radio_wifi_coex_schm_status_bit_set)
RADIO_STUB(radio_wifi_coex_schm_interval_set)
RADIO_STUB(radio_wifi_coex_schm_interval_get)
RADIO_STUB(radio_wifi_coex_schm_curr_period_get)
RADIO_STUB(radio_wifi_coex_schm_curr_phase_get)
RADIO_STUB(radio_wifi_coex_schm_process_restart)
RADIO_STUB(radio_wifi_coex_schm_register_cb)
RADIO_STUB(radio_wifi_coex_register_start_cb)
RADIO_STUB(radio_wifi_coex_schm_flexible_period_set)
RADIO_STUB(radio_wifi_coex_schm_flexible_period_get)

struct wifi_osi_funcs g_wifi_osi_funcs = {
    ._version = 8,
    ._env_is_chip = radio_wifi_env_is_chip,
    ._set_intr = radio_wifi_set_intr,
    ._clear_intr = radio_wifi_clear_intr,
    ._set_isr = radio_wifi_set_isr,
    ._ints_on = radio_wifi_ints_on,
    ._ints_off = radio_wifi_ints_off,
    ._is_from_isr = radio_wifi_is_from_isr,
    ._spin_lock_create = radio_wifi_spin_lock_create,
    ._spin_lock_delete = radio_wifi_spin_lock_delete,
    ._wifi_int_disable = radio_wifi_wifi_int_disable,
    ._wifi_int_restore = radio_wifi_wifi_int_restore,
    ._task_yield_from_isr = radio_wifi_task_yield_from_isr,
    ._semphr_create = radio_wifi_semphr_create,
    ._semphr_delete = radio_wifi_semphr_delete,
    ._semphr_take = radio_wifi_semphr_take,
    ._semphr_give = radio_wifi_semphr_give,
    ._wifi_thread_semphr_get = radio_wifi_wifi_thread_semphr_get,
    ._mutex_create = radio_wifi_mutex_create,
    ._recursive_mutex_create = radio_wifi_recursive_mutex_create,
    ._mutex_delete = radio_wifi_mutex_delete,
    ._mutex_lock = radio_wifi_mutex_lock,
    ._mutex_unlock = radio_wifi_mutex_unlock,
    ._queue_create = radio_wifi_queue_create,
    ._queue_delete = radio_wifi_queue_delete,
    ._queue_send = radio_wifi_queue_send,
    ._queue_send_from_isr = radio_wifi_queue_send_from_isr,
    ._queue_send_to_back = radio_wifi_queue_send_to_back,
    ._queue_send_to_front = radio_wifi_queue_send_to_front,
    ._queue_recv = radio_wifi_queue_recv,
    ._queue_msg_waiting = radio_wifi_queue_msg_waiting,
    ._event_group_create = radio_wifi_event_group_create,
    ._event_group_delete = radio_wifi_event_group_delete,
    ._event_group_set_bits = radio_wifi_event_group_set_bits,
    ._event_group_clear_bits = radio_wifi_event_group_clear_bits,
    ._event_group_wait_bits = radio_wifi_event_group_wait_bits,
    ._task_create_pinned_to_core = radio_wifi_task_create_pinned_to_core,
    ._task_create = radio_wifi_task_create,
    ._task_delete = radio_wifi_task_delete,
    ._task_delay = radio_wifi_task_delay,
    ._task_ms_to_tick = radio_wifi_task_ms_to_tick,
    ._task_get_current_task = radio_wifi_task_get_current_task,
    ._task_get_max_priority = radio_wifi_task_get_max_priority,
    ._malloc = radio_wifi_malloc,
    ._free = radio_wifi_free,
    ._event_post = radio_wifi_event_post,
    ._get_free_heap_size = radio_wifi_get_free_heap_size,
    ._rand = radio_wifi_rand,
    ._dport_access_stall_other_cpu_start_wrap =
        radio_wifi_dport_access_stall_other_cpu_start_wrap,
    ._dport_access_stall_other_cpu_end_wrap =
        radio_wifi_dport_access_stall_other_cpu_end_wrap,
    ._wifi_apb80m_request = radio_wifi_wifi_apb80m_request,
    ._wifi_apb80m_release = radio_wifi_wifi_apb80m_release,
    ._phy_disable = radio_wifi_phy_disable,
    ._phy_enable = radio_wifi_phy_enable,
    ._phy_update_country_info = radio_wifi_phy_update_country_info,
    ._read_mac = radio_wifi_read_mac,
    ._timer_arm = radio_wifi_timer_arm,
    ._timer_disarm = radio_wifi_timer_disarm,
    ._timer_done = radio_wifi_timer_done,
    ._timer_setfn = radio_wifi_timer_setfn,
    ._timer_arm_us = radio_wifi_timer_arm_us,
    ._wifi_reset_mac = radio_wifi_wifi_reset_mac,
    ._wifi_clock_enable = radio_wifi_wifi_clock_enable,
    ._wifi_clock_disable = radio_wifi_wifi_clock_disable,
    ._wifi_rtc_enable_iso = radio_wifi_wifi_rtc_enable_iso,
    ._wifi_rtc_disable_iso = radio_wifi_wifi_rtc_disable_iso,
    ._esp_timer_get_time = radio_wifi_esp_timer_get_time,
    ._nvs_set_i8 = radio_wifi_nvs_set_i8,
    ._nvs_get_i8 = radio_wifi_nvs_get_i8,
    ._nvs_set_u8 = radio_wifi_nvs_set_u8,
    ._nvs_get_u8 = radio_wifi_nvs_get_u8,
    ._nvs_set_u16 = radio_wifi_nvs_set_u16,
    ._nvs_get_u16 = radio_wifi_nvs_get_u16,
    ._nvs_open = radio_wifi_nvs_open,
    ._nvs_close = radio_wifi_nvs_close,
    ._nvs_commit = radio_wifi_nvs_commit,
    ._nvs_set_blob = radio_wifi_nvs_set_blob,
    ._nvs_get_blob = radio_wifi_nvs_get_blob,
    ._nvs_erase_key = radio_wifi_nvs_erase_key,
    ._get_random = radio_wifi_get_random,
    ._get_time = radio_wifi_get_time,
    ._random = radio_wifi_random,
    ._slowclk_cal_get = radio_wifi_slowclk_cal_get,
    ._log_write = radio_wifi_log_write,
    ._log_writev = radio_wifi_log_writev,
    ._log_timestamp = radio_wifi_log_timestamp,
    ._malloc_internal = radio_wifi_malloc_internal,
    ._realloc_internal = radio_wifi_realloc_internal,
    ._calloc_internal = radio_wifi_calloc_internal,
    ._zalloc_internal = radio_wifi_zalloc_internal,
    ._wifi_malloc = radio_wifi_wifi_malloc,
    ._wifi_realloc = radio_wifi_wifi_realloc,
    ._wifi_calloc = radio_wifi_wifi_calloc,
    ._wifi_zalloc = radio_wifi_wifi_zalloc,
    ._wifi_create_queue = radio_wifi_wifi_create_queue,
    ._wifi_delete_queue = radio_wifi_wifi_delete_queue,
    ._coex_init = radio_wifi_coex_init,
    ._coex_deinit = radio_wifi_coex_deinit,
    ._coex_enable = radio_wifi_coex_enable,
    ._coex_disable = radio_wifi_coex_disable,
    ._coex_status_get = radio_wifi_coex_status_get,
    ._coex_condition_set = NULL,
    ._coex_wifi_request = radio_wifi_coex_wifi_request,
    ._coex_wifi_release = radio_wifi_coex_wifi_release,
    ._coex_wifi_channel_set = radio_wifi_coex_wifi_channel_set,
    ._coex_event_duration_get = radio_wifi_coex_event_duration_get,
    ._coex_pti_get = radio_wifi_coex_pti_get,
    ._coex_schm_status_bit_clear = radio_wifi_coex_schm_status_bit_clear,
    ._coex_schm_status_bit_set = radio_wifi_coex_schm_status_bit_set,
    ._coex_schm_interval_set = radio_wifi_coex_schm_interval_set,
    ._coex_schm_interval_get = radio_wifi_coex_schm_interval_get,
    ._coex_schm_curr_period_get = radio_wifi_coex_schm_curr_period_get,
    ._coex_schm_curr_phase_get = radio_wifi_coex_schm_curr_phase_get,
    ._coex_schm_process_restart = radio_wifi_coex_schm_process_restart,
    ._coex_schm_register_cb = radio_wifi_coex_schm_register_cb,
    ._coex_register_start_cb = radio_wifi_coex_register_start_cb,
    ._coex_schm_flexible_period_set = radio_wifi_coex_schm_flexible_period_set,
    ._coex_schm_flexible_period_get = radio_wifi_coex_schm_flexible_period_get,
    ._magic = 0xDEADBEAF,
};

// The coexistence table. IDF's S3 initializer leaves `_env_is_chip` and
// `_xtal_freq_get` unset, so they stay NULL here.
RADIO_STUB(radio_coex_task_yield_from_isr)
RADIO_STUB(radio_coex_semphr_create)
RADIO_STUB(radio_coex_semphr_delete)
RADIO_STUB(radio_coex_semphr_take_from_isr)
RADIO_STUB(radio_coex_semphr_give_from_isr)
RADIO_STUB(radio_coex_semphr_take)
RADIO_STUB(radio_coex_semphr_give)
RADIO_STUB(radio_coex_is_in_isr)
RADIO_STUB(radio_coex_malloc_internal)
RADIO_STUB(radio_coex_free)
RADIO_STUB(radio_coex_esp_timer_get_time)
RADIO_STUB(radio_coex_timer_disarm)
RADIO_STUB(radio_coex_timer_done)
RADIO_STUB(radio_coex_timer_setfn)
RADIO_STUB(radio_coex_timer_arm_us)
RADIO_STUB(radio_coex_debug_matrix_init)

struct coex_adapter_funcs g_coex_adapter_funcs = {
    ._version = 2,
    ._task_yield_from_isr = radio_coex_task_yield_from_isr,
    ._semphr_create = radio_coex_semphr_create,
    ._semphr_delete = radio_coex_semphr_delete,
    ._semphr_take_from_isr = radio_coex_semphr_take_from_isr,
    ._semphr_give_from_isr = radio_coex_semphr_give_from_isr,
    ._semphr_take = radio_coex_semphr_take,
    ._semphr_give = radio_coex_semphr_give,
    ._is_in_isr = radio_coex_is_in_isr,
    ._malloc_internal = radio_coex_malloc_internal,
    ._free = radio_coex_free,
    ._esp_timer_get_time = radio_coex_esp_timer_get_time,
    ._env_is_chip = NULL,
    ._timer_disarm = radio_coex_timer_disarm,
    ._timer_done = radio_coex_timer_done,
    ._timer_setfn = radio_coex_timer_setfn,
    ._timer_arm_us = radio_coex_timer_arm_us,
    ._debug_matrix_init = radio_coex_debug_matrix_init,
    ._xtal_freq_get = NULL,
    ._magic = 0xDEADBEAF,
};

// The BLE controller's table. IDF's `osi_funcs_ro` sets five members to
// NULL: `_interrupt_handler_set_rsv`, `_cause_sw_intr_to_core`,
// `_btdm_sleep_exit_phase1`, `_btdm_sleep_exit_phase2` and
// `_coex_core_ble_conn_dyn_prio_get`.
RADIO_STUB(radio_bt_interrupt_alloc)
RADIO_STUB(radio_bt_interrupt_free)
RADIO_STUB(radio_bt_global_intr_disable)
RADIO_STUB(radio_bt_global_intr_restore)
RADIO_STUB(radio_bt_task_yield)
RADIO_STUB(radio_bt_task_yield_from_isr)
RADIO_STUB(radio_bt_semphr_create)
RADIO_STUB(radio_bt_semphr_delete)
RADIO_STUB(radio_bt_semphr_take_from_isr)
RADIO_STUB(radio_bt_semphr_give_from_isr)
RADIO_STUB(radio_bt_semphr_take)
RADIO_STUB(radio_bt_semphr_give)
RADIO_STUB(radio_bt_mutex_create)
RADIO_STUB(radio_bt_mutex_delete)
RADIO_STUB(radio_bt_mutex_lock)
RADIO_STUB(radio_bt_mutex_unlock)
RADIO_STUB(radio_bt_queue_create)
RADIO_STUB(radio_bt_queue_delete)
RADIO_STUB(radio_bt_queue_send)
RADIO_STUB(radio_bt_queue_send_from_isr)
RADIO_STUB(radio_bt_queue_recv)
RADIO_STUB(radio_bt_queue_recv_from_isr)
RADIO_STUB(radio_bt_task_create)
RADIO_STUB(radio_bt_task_delete)
RADIO_STUB(radio_bt_is_in_isr)
RADIO_STUB(radio_bt_malloc)
RADIO_STUB(radio_bt_malloc_internal)
RADIO_STUB(radio_bt_free)
RADIO_STUB(radio_bt_read_efuse_mac)
RADIO_STUB(radio_bt_srand)
RADIO_STUB(radio_bt_rand)
RADIO_STUB(radio_bt_btdm_lpcycles_2_hus)
RADIO_STUB(radio_bt_btdm_hus_2_lpcycles)
RADIO_STUB(radio_bt_btdm_sleep_check_duration)
RADIO_STUB(radio_bt_btdm_sleep_enter_phase1)
RADIO_STUB(radio_bt_btdm_sleep_enter_phase2)
RADIO_STUB(radio_bt_btdm_sleep_exit_phase3)
RADIO_STUB(radio_bt_coex_wifi_sleep_set)
RADIO_STUB(radio_bt_coex_schm_register_btdm_callback)
RADIO_STUB(radio_bt_coex_schm_status_bit_set)
RADIO_STUB(radio_bt_coex_schm_status_bit_clear)
RADIO_STUB(radio_bt_coex_schm_interval_get)
RADIO_STUB(radio_bt_coex_schm_curr_period_get)
RADIO_STUB(radio_bt_coex_schm_curr_phase_get)
RADIO_STUB(radio_bt_interrupt_enable)
RADIO_STUB(radio_bt_interrupt_disable)
RADIO_STUB(radio_bt_esp_hw_power_down)
RADIO_STUB(radio_bt_esp_hw_power_up)
RADIO_STUB(radio_bt_ets_backup_dma_copy)
RADIO_STUB(radio_bt_ets_delay_us)
RADIO_STUB(radio_bt_btdm_rom_table_ready)
RADIO_STUB(radio_bt_coex_bt_wakeup_request)
RADIO_STUB(radio_bt_coex_bt_wakeup_request_end)

struct bt_osi_funcs g_bt_osi_funcs = {
    ._magic = 0xFADEBEAD,
    ._version = 0x00010009,
    ._interrupt_alloc = radio_bt_interrupt_alloc,
    ._interrupt_free = radio_bt_interrupt_free,
    ._interrupt_handler_set_rsv = NULL,
    ._global_intr_disable = radio_bt_global_intr_disable,
    ._global_intr_restore = radio_bt_global_intr_restore,
    ._task_yield = radio_bt_task_yield,
    ._task_yield_from_isr = radio_bt_task_yield_from_isr,
    ._semphr_create = radio_bt_semphr_create,
    ._semphr_delete = radio_bt_semphr_delete,
    ._semphr_take_from_isr = radio_bt_semphr_take_from_isr,
    ._semphr_give_from_isr = radio_bt_semphr_give_from_isr,
    ._semphr_take = radio_bt_semphr_take,
    ._semphr_give = radio_bt_semphr_give,
    ._mutex_create = radio_bt_mutex_create,
    ._mutex_delete = radio_bt_mutex_delete,
    ._mutex_lock = radio_bt_mutex_lock,
    ._mutex_unlock = radio_bt_mutex_unlock,
    ._queue_create = radio_bt_queue_create,
    ._queue_delete = radio_bt_queue_delete,
    ._queue_send = radio_bt_queue_send,
    ._queue_send_from_isr = radio_bt_queue_send_from_isr,
    ._queue_recv = radio_bt_queue_recv,
    ._queue_recv_from_isr = radio_bt_queue_recv_from_isr,
    ._task_create = radio_bt_task_create,
    ._task_delete = radio_bt_task_delete,
    ._is_in_isr = radio_bt_is_in_isr,
    ._cause_sw_intr_to_core = NULL,
    ._malloc = radio_bt_malloc,
    ._malloc_internal = radio_bt_malloc_internal,
    ._free = radio_bt_free,
    ._read_efuse_mac = radio_bt_read_efuse_mac,
    ._srand = radio_bt_srand,
    ._rand = radio_bt_rand,
    ._btdm_lpcycles_2_hus = radio_bt_btdm_lpcycles_2_hus,
    ._btdm_hus_2_lpcycles = radio_bt_btdm_hus_2_lpcycles,
    ._btdm_sleep_check_duration = radio_bt_btdm_sleep_check_duration,
    ._btdm_sleep_enter_phase1 = radio_bt_btdm_sleep_enter_phase1,
    ._btdm_sleep_enter_phase2 = radio_bt_btdm_sleep_enter_phase2,
    ._btdm_sleep_exit_phase1 = NULL,
    ._btdm_sleep_exit_phase2 = NULL,
    ._btdm_sleep_exit_phase3 = radio_bt_btdm_sleep_exit_phase3,
    ._coex_wifi_sleep_set = radio_bt_coex_wifi_sleep_set,
    ._coex_core_ble_conn_dyn_prio_get = NULL,
    ._coex_schm_register_btdm_callback =
        radio_bt_coex_schm_register_btdm_callback,
    ._coex_schm_status_bit_set = radio_bt_coex_schm_status_bit_set,
    ._coex_schm_status_bit_clear = radio_bt_coex_schm_status_bit_clear,
    ._coex_schm_interval_get = radio_bt_coex_schm_interval_get,
    ._coex_schm_curr_period_get = radio_bt_coex_schm_curr_period_get,
    ._coex_schm_curr_phase_get = radio_bt_coex_schm_curr_phase_get,
    ._interrupt_enable = radio_bt_interrupt_enable,
    ._interrupt_disable = radio_bt_interrupt_disable,
    ._esp_hw_power_down = radio_bt_esp_hw_power_down,
    ._esp_hw_power_up = radio_bt_esp_hw_power_up,
    ._ets_backup_dma_copy = radio_bt_ets_backup_dma_copy,
    ._ets_delay_us = radio_bt_ets_delay_us,
    ._btdm_rom_table_ready = radio_bt_btdm_rom_table_ready,
    ._coex_bt_wakeup_request = radio_bt_coex_bt_wakeup_request,
    ._coex_bt_wakeup_request_end = radio_bt_coex_bt_wakeup_request_end,
};
