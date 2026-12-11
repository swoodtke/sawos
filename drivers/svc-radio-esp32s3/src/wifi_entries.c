/*
 * SPDX-FileCopyrightText: 2015-2024 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */

// The Wi-Fi table's remaining entries, and the hooks the Wi-Fi libraries
// expect their host to define. Each follows ESP-IDF v5.4.1's wrapper in
// components/esp_wifi/esp32s3/esp_adapter.c (the line is the table's
// initializer, :631-743, or the wrapper itself):
//   `_env_is_chip`      esp_coex_common_env_is_chip_wrapper
//                       (components/esp_coex/esp32s3/esp_coex_adapter.c:37-44):
//                       a chip, not an FPGA (`CONFIG_IDF_ENV_FPGA` is off)
//   `_dport_access_stall_other_cpu_start_wrap` and `_end_wrap`
//                       `esp_empty_wrapper` (:569-572, :675-676): the S3 has
//                       no DPORT stall
//   `_wifi_apb80m_request` and `_release`  :359-371: nothing without
//                       `CONFIG_PM_ENABLE`
//   `_get_time`         get_time_wrapper (:408-411), `os_get_time`
//                       (components/wpa_supplicant/port/os_xtensa.c:33-40)
//   `_slowclk_cal_get`  esp_coex_common_clk_slowclk_cal_get_wrapper
//                       (esp_coex_adapter.c:132-143)
//   `_log_write`, `_log_writev`, `_log_timestamp`  esp_log_write,
//                       esp_log_writev, esp_log_timestamp
//
// The hooks are the definitions components/esp_wifi/src/wifi_init.c:544-586
// gives to "overwrite weak link in the Wi-Fi library", and the three print
// functions of components/esp_wifi/src/lib_printf.c and components/esp_coex/
// src/lib_printf.c.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "adapter.h"
#include "format.h"
#include "logfilter.h"
#include "rtos.h"

// ---- Entries --------------------------------------------------------------

int32_t radio_wifi_env_is_chip(void) {
    RADIO_ENTRY();
    return 1;
}

void radio_wifi_dport_access_stall_other_cpu_start_wrap(void) {
    RADIO_ENTRY();
}

void radio_wifi_dport_access_stall_other_cpu_end_wrap(void) {
    RADIO_ENTRY();
}

void radio_wifi_wifi_apb80m_request(void) {
    RADIO_ENTRY();
}

void radio_wifi_wifi_apb80m_release(void) {
    RADIO_ENTRY();
}

// What `os_get_time` writes: ESP-IDF's `struct os_time` over a 64-bit
// `time_t` (components/wpa_supplicant/port/include/os.h:27-39, newlib's
// `time_t` since IDF 5.0) and a `suseconds_t` that is a word.
struct radio_os_time {
    int64_t sec;
    int32_t usec;
};

// `value / divisor` without a 64-bit division: eight bits at a time, so every
// step divides at most 32 bits for a divisor under 2^24. The remainder goes to
// `*rest`.
static uint64_t divide(uint64_t value, uint32_t divisor, uint32_t *rest) {
    uint64_t quotient = 0;
    uint32_t remainder = 0;
    for (int shift = 56; shift >= 0; shift = shift - 8) {
        uint32_t step = (remainder << 8) | (uint32_t)((value >> shift) & 0xffu);
        quotient = (quotient << 8) | (step / divisor);
        remainder = step % divisor;
    }
    *rest = remainder;
    return quotient;
}

// The time is the Monotonic clock since the process began: the part has no
// wall clock the radio could read, and the libraries use the call for the
// intervals between two of them.
int32_t radio_wifi_get_time(void *time) {
    RADIO_ENTRY();
    struct radio_os_time *t = time;
    uint32_t usec;
    t->sec = (int64_t)divide(radio_now_us(), 1000000u, &usec);
    t->usec = (int32_t)usec;
    return 0;
}

// The registers the slow clock's calibration is read from: SYSTEM's
// `BT_LPCK_DIV_FRAC` (soc/esp32s3/register/soc/system_reg.h:637, with
// `SYSTEM_LPCLK_SEL_XTAL`, bit 26) and RTC_CNTL's `STORE1`, where ESP-IDF's
// clock code keeps the RTC slow clock's period (`RTC_SLOW_CLK_CAL_REG`,
// rtc_cntl_reg.h:1099), a number of microseconds in 19 fractional bits.
#define SLOWCLK_LPCK_REG 0x600C002Cu
#define SLOWCLK_LPCK_XTAL (1u << 26)
#define SLOWCLK_CAL_REG 0x60008054u
// `RTC_CLK_CAL_FRACT` and `SOC_WIFI_LIGHT_SLEEP_CLK_WIDTH`.
#define SLOWCLK_FRACT 19u
#define SLOWCLK_WIDTH 12u
// The slow clock's period when nothing has calibrated it: the RC oscillator's
// nominal 136 kHz (`SOC_CLK_RC_SLOW_FREQ_APPROX`), 7.35 microseconds, in the
// same 19 fractional bits. ESP-IDF's startup calibrates it; the radio does
// not, and the libraries read the value for their sleep timing alone.
#define SLOWCLK_NOMINAL ((uint32_t)((1000000ull << SLOWCLK_FRACT) / 136000u))

static uint32_t device_read(uintptr_t address) {
    return *(volatile uint32_t *)address;
}

static uint32_t (*reader)(uintptr_t) = device_read;

void radio_slowclk_set_reader(uint32_t (*read)(uintptr_t address)) {
    reader = read != NULL ? read : device_read;
}

uint32_t radio_wifi_slowclk_cal_get(void) {
    RADIO_ENTRY();
    uint32_t shift = SLOWCLK_FRACT - SLOWCLK_WIDTH;
    if ((reader(SLOWCLK_LPCK_REG) & SLOWCLK_LPCK_XTAL) != 0) {
        // The 1 MHz crystal-derived clock: a microsecond a tick.
        return (uint32_t)((1000000ull << SLOWCLK_FRACT) / 1000000u) >> shift;
    }
    uint32_t calibration = reader(SLOWCLK_CAL_REG);
    if (calibration == 0) {
        calibration = SLOWCLK_NOMINAL;
    }
    return calibration >> shift;
}

// ---- The log --------------------------------------------------------------

// ESP-IDF's colour codes, which the console would show as noise: ESC `[`, up
// to the letter that ends the sequence.
static uint32_t strip_escapes(char *text, uint32_t length) {
    uint32_t kept = 0;
    for (uint32_t i = 0; i < length; i = i + 1) {
        if (text[i] == '\033' && i + 1 < length && text[i + 1] == '[') {
            i = i + 2;
            while (i < length && !((text[i] >= 'A' && text[i] <= 'Z') ||
                                   (text[i] >= 'a' && text[i] <= 'z'))) {
                i = i + 1;
            }
            continue;
        }
        text[kept] = text[i];
        kept = kept + 1;
    }
    return kept;
}

// The line of such a format: its own text without its closing newlines, and
// no arguments. Answers the length written, as `snprintf` does for one that
// fits.
static int withheld(char *text, uint32_t size, const char *format) {
    static const char tail[] = " (arguments withheld)";
    uint32_t n = 0;
    while (format[n] != '\0') {
        n = n + 1;
    }
    while (n != 0 && (format[n - 1] == '\n' || format[n - 1] == '\r')) {
        n = n - 1;
    }
    uint32_t at = 0;
    for (uint32_t i = 0; i < n && at + 1 < size; i = i + 1) {
        text[at] = format[i];
        at = at + 1;
    }
    for (uint32_t i = 0; i < sizeof tail - 1 && at + 1 < size; i = i + 1) {
        text[at] = tail[i];
        at = at + 1;
    }
    text[at] = '\0';
    return (int)at;
}

// What `esp_log_write` prints: the library's own formatted line, whole.
static void log_line(const char *format, va_list args) {
    char text[200];
    int n;
    if (radio_log_names_a_network(format)) {
        n = withheld(text, sizeof text, format);
    } else {
        n = radio_vsnprintf(text, sizeof text, format, args);
    }
    if (n >= (int)sizeof text) {
        n = (int)sizeof text - 1;
    }
    uint32_t length = strip_escapes(text, (uint32_t)n);
    while (length != 0 && (text[length - 1] == '\n' || text[length - 1] == '\r')) {
        length = length - 1;
    }
    if (length != 0) {
        radio_log_write(text, length);
    }
    if (radio_log_pending() > 1024u && !radio_in_section()) {
        radio_log_drain();
    }
}

void radio_wifi_log_write(uint32_t level, const char *tag, const char *format,
                          ...) {
    RADIO_ENTRY();
    (void)level;
    (void)tag;
    va_list args;
    va_start(args, format);
    log_line(format, args);
    va_end(args);
}

void radio_wifi_log_writev(uint32_t level, const char *tag, const char *format,
                           va_list args) {
    RADIO_ENTRY();
    (void)level;
    (void)tag;
    log_line(format, args);
}

// The milliseconds since the process began (`esp_log_timestamp`).
uint32_t radio_wifi_log_timestamp(void) {
    RADIO_ENTRY();
    uint32_t rest;
    return (uint32_t)divide(radio_now_us(), 1000u, &rest);
}

// ---- The libraries' print hooks -------------------------------------------

// The library's text, formatted into the 79 characters ESP-IDF gives it
// (`VPRINTF_STACK_BUFFER_SIZE` less one), cut of its trailing newlines,
// carriage returns and spaces, and logged behind `tag` when something other
// than a single character is left (components/esp_phy/src/lib_printf.c:25-41,
// which tests the index of the last character, not the length). The ring is
// drained when it is half full and the caller is not in a section, so a long
// calibration's log is not lost to a ring that never gets a turn.
int radio_lib_printf(const char *tag, const char *format, va_list args) {
    char text[80];
    int len = radio_log_names_a_network(format)
                  ? withheld(text, sizeof text - 1, format)
                  : radio_vsnprintf(text, sizeof text - 1, format, args);
    text[sizeof text - 1] = '\0';
    int kept = len < (int)sizeof text - 1 ? len : (int)sizeof text - 2;
    int i;
    for (i = kept - 1; i >= 0; i = i - 1) {
        if (text[i] != '\n' && text[i] != '\r' && text[i] != ' ') {
            break;
        }
        text[i] = '\0';
    }
    if (i > 0) {
        char line[96];
        int n = radio_snprintf(line, sizeof line, "%s: %s", tag, text);
        radio_log_write(line, (uint32_t)n);
        if (radio_log_pending() > 1024u && !radio_in_section()) {
            radio_log_drain();
        }
    }
    return len;
}

int net80211_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_lib_printf("net80211", format, args);
    va_end(args);
    return n;
}

int pp_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_lib_printf("pp", format, args);
    va_end(args);
    return n;
}

int coexist_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_lib_printf("coexist", format, args);
    va_end(args);
    return n;
}

// ---- The hooks wifi_init.c defines ----------------------------------------

int add_mic_ie_bip(void *p) {
    (void)p;
    return 0;
}

void ieee80211_free_beacon_eb(void) {
}

int ieee80211_pwrsave(void *p1, void *p2) {
    (void)p1;
    (void)p2;
    return 0;
}

int ieee80211_set_tim(void *p, int arg) {
    (void)p;
    (void)arg;
    return 0;
}

int ieee80211_is_bufferable_mmpdu(void *p) {
    (void)p;
    return 0;
}

void cnx_node_leave(void *p, uint8_t arg) {
    (void)p;
    (void)arg;
}
