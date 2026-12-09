// The libraries' random numbers, from the kernel's generator
// (`SystemOp.RandomFill`, the `random` right).
//
// ESP-IDF's `esp_random` and `esp_fill_random` never fail, so most of the
// entries that reach them have no way to say that a draw was refused. The
// kernel's generator can refuse: until it has a seed it answers `Unseeded`,
// and a process without the right is refused for that. What a library sees:
//
//   - an `Unseeded` draw is waited out by every entry, a tick at a time, the
//     first such wait told to the ring: the seed arrives, and a number that was
//     never random is never answered. A wait parks, which a thread inside a
//     critical section must not do, and the libraries may draw after
//     `_wifi_int_disable`, `_global_intr_disable` or `phy_enter_critical`, so
//     there the radio stops, with a line that names the unseeded draw;
//   - any other refusal is `_get_random`'s -1 (the supplicant's key material,
//     with the bytes drawn before the refusal cleared, so a caller that ignores
//     the answer holds zeros and not a part-drawn key), and stops the radio for
//     `_random`, `_rand` and the BLE controller's `_rand`, which cannot say so,
//     with the status in the ring.

#include <stddef.h>
#include <stdint.h>

#include "platform.h"
#include "radio.h"
#include "rtos.h"
#include "sys.h"

static uintptr_t (*source)(uint32_t *out) = radio_system_random_u32;

static uint32_t failures;
static uint8_t told_failure;
static uint8_t told_wait;

void radio_random_set_source(uintptr_t (*replacement)(uint32_t *out)) {
    source = replacement != NULL ? replacement : radio_system_random_u32;
}

uint32_t radio_random_failures(void) {
    radio_cs_enter();
    uint32_t n = failures;
    radio_cs_leave();
    return n;
}

static void note_failure(uintptr_t status) {
    radio_cs_enter();
    failures = failures + 1;
    uint8_t first = !told_failure;
    told_failure = 1;
    radio_cs_leave();
    if (first) {
        radio_logf("radio: the kernel's generator refused a draw: %s "
                   "(status %u)",
                   status == SOS_STATUS_UNSEEDED ? "it has no seed yet"
                                                 : "see SosStatus",
                   (uint32_t)status);
    }
}

uintptr_t radio_random_fill(void *buf, size_t len) {
    uint8_t *out = buf;
    uint32_t word = 0;
    for (size_t i = 0; i < len; i = i + 1) {
        if (i % 4 == 0) {
            uintptr_t status = source(&word);
            if (status != 0) {
                // What was drawn before the refusal is not handed on.
                for (size_t j = 0; j < i; j = j + 1) {
                    out[j] = 0;
                }
                note_failure(status);
                return status;
            }
        }
        out[i] = (uint8_t)(word >> ((i % 4) * 8));
    }
    return 0;
}

// Draw into `buf`, waiting out an unseeded generator; any other refusal is the
// status.
static uintptr_t fill_waiting(void *buf, size_t len) {
    for (;;) {
        uintptr_t status = radio_random_fill(buf, len);
        if (status != SOS_STATUS_UNSEEDED) {
            return status;
        }
        if (radio_in_section()) {
            radio_stop("radio: the kernel's generator has no seed yet, and a "
                       "random number was asked for inside a critical "
                       "section, where the radio cannot wait for it");
        }
        radio_cs_enter();
        uint8_t first = !told_wait;
        told_wait = 1;
        radio_cs_leave();
        if (first) {
            radio_logf("radio: waiting for the kernel's random seed");
        }
        radio_task_delay(1);
    }
}

int radio_wifi_get_random(uint8_t *buf, size_t len) {
    RADIO_ENTRY();
    return fill_waiting(buf, len) == 0 ? 0 : -1;
}

// One word, for an entry that cannot say a draw was refused.
static uint32_t word_or_stop(void) {
    uint32_t word = 0;
    if (fill_waiting(&word, sizeof word) != 0) {
        radio_stop("radio: a random number was refused, and the library "
                   "cannot be told");
    }
    return word;
}

unsigned long radio_wifi_random(void) {
    RADIO_ENTRY();
    return word_or_stop();
}

uint32_t radio_wifi_rand(void) {
    RADIO_ENTRY();
    return word_or_stop();
}

// The BLE controller's `rand` is an `int` (components/bt/controller/esp32c3/
// bt.c:743-746); its `srand` does nothing (bt.c:738-741).
int radio_bt_rand(void) {
    RADIO_ENTRY();
    return (int)word_or_stop();
}

void radio_bt_srand(unsigned int seed) {
    RADIO_ENTRY();
    (void)seed;
}
