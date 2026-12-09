// The radio's interrupt lines, as the libraries see them and as the interrupt
// threads serve them (`intr.c`).
//
// Four lines of two devices, each a kernel Interrupt held by one of two
// threads of the process: the Wi-Fi thread's `mac` and `pwr` (`WIFI_MAC`), and
// the BT thread's `bb` and `ble` (`BT_BB` and `RWBLE`). A thread's loop is
// Saw's (`drivers/radiothread`); the adapter's part is what a library
// registers for a line and what a thread does with a fire.

#ifndef RADIO_INTR_H
#define RADIO_INTR_H

#include <stddef.h>
#include <stdint.h>

// The lines, by slot, and the matrix source each answers to
// (`ETS_*_INTR_SOURCE`).
#define RADIO_LINE_MAC 0u
#define RADIO_LINE_PWR 1u
#define RADIO_LINE_BB 2u
#define RADIO_LINE_BLE 3u
#define RADIO_LINES 4u

#define RADIO_SOURCE_WIFI_MAC 0u
#define RADIO_SOURCE_WIFI_PWR 2u
#define RADIO_SOURCE_BT_BB 5u
#define RADIO_SOURCE_RWBLE 8u

// The two interrupt threads: Wi-Fi's serves slots 0 and 1, BT's 2 and 3.
#define RADIO_GROUP_WIFI 0u
#define RADIO_GROUP_BT 1u

// What an interrupt thread calls (`drivers/radiothread`), in this order: its
// thread's stack comes from the adapter (`stack_top`); each line is bound to
// a thread once (`bind`); the thread makes itself known
// (`begin`); each fire it measures (`note`), claims (`claim`: answers whether
// the line is on, `off` asks again for a held one) and runs (`run`).
uintptr_t radio_intr_stack_top(uintptr_t group);
void radio_intr_bind(uintptr_t slot);
void radio_intr_begin(uintptr_t group);
void radio_intr_note(uintptr_t slot, uintptr_t fires, uintptr_t worst_ns);
uintptr_t radio_intr_claim(uintptr_t slot);
uintptr_t radio_intr_off(uintptr_t slot);
void radio_intr_run(uintptr_t slot);
// Forget a group's lines and thread: they are bound again by the next group.
void radio_intr_unbind(uintptr_t group);
// A group's thread could not be told a held line came on: stops the radio.
void radio_intr_poke_failed(void);
// A group's thread ended with an error: stops the radio, naming the group.
void radio_intr_thread_failed(uintptr_t group);
// The kernel's ID of a group's thread, 0 when it has none (before it begins and
// after it is unbound).
uintptr_t radio_intr_thread_id(uintptr_t group);

// Wi-Fi's `_set_intr`, `_clear_intr`, `_set_isr`, `_ints_on`, `_ints_off`,
// `_is_from_isr`. A CPU interrupt is a number; `set_intr` routes a source to
// one, `set_isr` gives a number its handler, and `ints_on` and `ints_off` take
// a mask of numbers.
void radio_wifi_set_intr(int32_t cpu, uint32_t source, uint32_t number,
                         int32_t priority);
void radio_wifi_clear_intr(uint32_t source, uint32_t number);
void radio_wifi_set_isr(int32_t number, void *handler, void *argument);
void radio_wifi_ints_on(uint32_t mask);
void radio_wifi_ints_off(uint32_t mask);
int32_t radio_wifi_is_from_isr(void);

// The coexistence table's `_is_in_isr`, which answers as `_is_from_isr` does
// (true in a handler or in the radio's section), and the BLE table's, which is
// true in a handler alone.
int32_t radio_coex_is_in_isr(void);
int32_t radio_bt_is_in_isr(void);

// The BLE controller's `_interrupt_alloc`, `_interrupt_free`,
// `_interrupt_enable` and `_interrupt_disable`: an allocation names a source
// and gives its handler, and answers a handle the other three take.
int32_t radio_bt_interrupt_alloc(int32_t cpu, int32_t source, void *handler,
                                 void *argument, void **handle);
int32_t radio_bt_interrupt_free(void *handle);
int32_t radio_bt_interrupt_enable(void *handle);
int32_t radio_bt_interrupt_disable(void *handle);

// What the lines have done, for the bring-up's report and the tests.
//   `bound`     lines a thread serves
//   `name`      a slot's name (`mac`, `pwr`, `bb`, `ble`)
//   `fires`     the fires the kernel measured since the process began
//   `worst_ns`  the longest of them, in nanoseconds
//   `handler_set` whether a BLE allocation holds a handler for the slot
//   `refused`   registrations the adapter did not take: a source of no line, a
//               number past the CPU's 32
//   `claimed`   fires a thread has taken, before it checks the line's mask
//   `ran`       handlers a thread has run to their end
uint32_t radio_intr_bound(void);
const char *radio_intr_name(uint32_t slot);
int radio_intr_is_bound(uint32_t slot);
uint32_t radio_intr_fires(uint32_t slot);
uint32_t radio_intr_fires_total(void);
uint32_t radio_intr_worst_ns(uint32_t slot);
int radio_intr_handler_set(uint32_t slot);
uint32_t radio_intr_refused(void);
uint32_t radio_intr_claimed(uint32_t slot);
uint32_t radio_intr_ran(uint32_t slot);

// The storm guard: a line that fires more than `RADIO_STORM_FIRES` times in
// `RADIO_STORM_WINDOW_NS` is held and told (`radio: storm on LINE: N fires in U
// us, handler H`). A test sets other numbers (0 restores the defaults). The
// fires of an interrupt thread's claim are also checked against the section's
// length (`RADIO_SECTION_LIMIT_MS`) and the line's first fire is written out.
#define RADIO_STORM_FIRES 40u
#define RADIO_STORM_WINDOW_NS 10000000ull
#define RADIO_SECTION_LIMIT_MS 50u
void radio_intr_set_storm(uint32_t fires, uint64_t window_ns);
// How many times a slot has been held for a storm, the fires in the window
// that last did it, and the handler it was running.
uint32_t radio_intr_storms(uint32_t slot);
uint32_t radio_intr_storm_fires(uint32_t slot);
uintptr_t radio_intr_storm_handler(uint32_t slot);

// The history of what the libraries did to the lines, for the dump: every
// route (`_set_intr`), handler (`_set_isr`), mask (`_ints_on`, `_ints_off`) and
// BLE allocation, enable and disable, with when, the last `RADIO_INTR_HISTORY`
// of them, and for each line the adapter's state of it: its source and number,
// whether it is on, whether a handler is registered for it, and its counts.
// One line each, written as lines of the ring.
#define RADIO_INTR_HISTORY 32u
void radio_intr_dump(void);
uint32_t radio_intr_history_count(void);

// Forget every registration and count, and switch every line off: a test begins
// a round clean.
void radio_intr_reset(void);

#endif
