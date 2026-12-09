/*
 * SPDX-License-Identifier: Apache-2.0
 */

// The supplicant's operating-system port: what ESP-IDF v5.4.1's
// `components/wpa_supplicant/port/os_xtensa.c` and the C library give it.
// `port/include/os.h` maps `os_malloc`, `os_zalloc`, `os_realloc` and
// `os_free` to the C library's allocator, and `os_semphr_*`, `os_mutex_*`,
// `os_queue_*`, `os_task_*` and `os_timer_*` to the Wi-Fi adapter table, which
// is `tables.c`'s and needs nothing here. The C library the supplicant is
// compiled against is `supplicant/include`'s declarations of the few names it
// uses; this file defines the ones the mask ROM does not (`memcpy`, `strlen`
// and the like are the ROM's, through its scripts).
//
//   malloc, calloc, realloc   the internal arena (`memory.h`); `free` is
//                             `adapter.c`'s
//   os_get_time               the monotonic clock, as seconds and
//                             microseconds since the process began
//   os_random, os_get_random  the kernel's generator (`platform.h`)
//   os_sleep                  the calling thread parked for the time
//   snprintf, vsnprintf       `format.c`'s
//
// The supplicant has no clock of its own: its timers, which `eloop.c` and the
// state machine arm, are the adapter's (`timers.c`), and `os_get_time` is what
// its timeouts read.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "adapter.h"
#include "format.h"
#include "memory.h"
#include "os.h"
#include "platform.h"
#include "radio.h"
#include "rtos.h"

// ---- Memory ---------------------------------------------------------------

void *malloc(size_t size) {
    return radio_malloc_internal(size);
}

void *calloc(size_t count, size_t size) {
    return radio_calloc_internal(count, size);
}

void *realloc(void *block, size_t size) {
    return radio_realloc_internal(block, size);
}

// ---- Time -----------------------------------------------------------------

// The quotient and remainder of `us` by a million, by shifting and
// subtracting: the process has no 64-bit divide. The quotient takes 32 bits
// for any `us` below 2^52, which is a century of microseconds.
static void split_us(uint64_t us, uint32_t *seconds, uint32_t *rest) {
    uint32_t quotient = 0;
    for (int shift = 31; shift >= 0; shift = shift - 1) {
        uint64_t step = (uint64_t)1000000u << shift;
        if (us >= step) {
            us = us - step;
            quotient = quotient + (1u << shift);
        }
    }
    *seconds = quotient;
    *rest = (uint32_t)us;
}

int os_get_time(struct os_time *t) {
    uint32_t seconds;
    uint32_t micro;
    split_us(radio_now_us(), &seconds, &micro);
    t->sec = (os_time_t)seconds;
    t->usec = (suseconds_t)micro;
    return 0;
}

void os_sleep(os_time_t sec, os_time_t usec) {
    uint32_t ticks = 0;
    if (sec > 0) {
        ticks = ticks + (uint32_t)sec * RADIO_TICK_HZ;
    }
    if (usec > 0) {
        // Rounded up: a sleep is never shorter than asked.
        ticks = ticks + ((uint32_t)usec + RADIO_TICK_MS * 1000u - 1u) /
                            (RADIO_TICK_MS * 1000u);
    }
    radio_task_delay(ticks);
}

// ---- Random numbers -------------------------------------------------------

int os_get_random(unsigned char *buf, size_t len) {
    return radio_random_fill(buf, len) == 0 ? 0 : -1;
}

unsigned long os_random(void) {
    uint32_t word = 0;
    if (radio_random_fill(&word, sizeof word) != 0) {
        radio_stop("os_random: the kernel refused the generator");
    }
    return (unsigned long)word;
}

// ---- Formatted output -----------------------------------------------------

int snprintf(char *out, size_t cap, const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_vsnprintf(out, cap, format, args);
    va_end(args);
    return n;
}

int vsnprintf(char *out, size_t cap, const char *format, va_list args) {
    return radio_vsnprintf(out, cap, format, args);
}

// ---- A failed assertion ---------------------------------------------------

void __assert_func(const char *file, int line, const char *func,
                   const char *expr) {
    (void)file;
    (void)line;
    (void)func;
    radio_stop(expr);
}
