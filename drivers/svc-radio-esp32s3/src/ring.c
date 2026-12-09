// The log ring: where every line the radio prints goes first.
//
// With a console driver in the image the driver holds the console claim, and
// the kernel's debug print answers `Claimed` to every other caller, so a line
// the libraries' print hooks or the adapter write could reach nothing. The
// ring takes it instead: an append makes no trap and never parks, so it is
// legal inside a section, and a thread that may park drains the ring to the
// runtime's console (`radio_log_drain`), through the console driver when the
// image has one.
//
// The ring holds lines. An append is the whole line or nothing: a line that
// does not fit is dropped and counted, and the count goes in as a line of its
// own ahead of the next line that fits, so the reader of the console sees
// where lines are missing. One reader at a time drains it.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "rtos.h"
#include "sys.h"

#define LOG_LEN 2048u

static char ring[LOG_LEN];

// Indices that only grow: the bytes waiting are `head - tail`, and a byte's
// place is its index modulo `LOG_LEN`.
static uint32_t head;
static uint32_t tail;
static uint32_t dropped;

static void put(char byte) {
    ring[head % LOG_LEN] = byte;
    head = head + 1;
}

// The digits of `value` in `base` at `out`, the count of them.
static uint32_t digits(char *out, uint32_t value, uint32_t base) {
    char reversed[10];
    uint32_t n = 0;
    do {
        uint32_t digit = value % base;
        reversed[n] = (char)(digit < 10 ? '0' + digit : 'a' + (digit - 10));
        n = n + 1;
        value = value / base;
    } while (value != 0);
    for (uint32_t i = 0; i < n; i = i + 1) {
        out[i] = reversed[n - 1 - i];
    }
    return n;
}

uint32_t radio_log_write(const char *text, uint32_t len) {
    uint32_t body = len;
    if (len != 0 && text[len - 1] == '\n') {
        body = len - 1;
    }
    radio_cs_enter();
    // The note of lines lost, when there are any.
    static const char lost[] = "radio: log lines dropped: ";
    char note[48];
    uint32_t note_len = 0;
    if (dropped != 0) {
        for (uint32_t i = 0; i < sizeof lost - 1; i = i + 1) {
            note[note_len] = lost[i];
            note_len = note_len + 1;
        }
        note_len = note_len + digits(note + note_len, dropped, 10);
        note[note_len] = '\n';
        note_len = note_len + 1;
    }
    uint32_t room = LOG_LEN - (head - tail);
    if (note_len + body + 1 > room) {
        dropped = dropped + 1;
        radio_cs_leave();
        return 0;
    }
    for (uint32_t i = 0; i < note_len; i = i + 1) {
        put(note[i]);
    }
    for (uint32_t i = 0; i < body; i = i + 1) {
        put(text[i]);
    }
    put('\n');
    dropped = 0;
    radio_cs_leave();
    return 1;
}

void radio_logf(const char *format, ...) {
    char line[160];
    uint32_t n = 0;
    va_list args;
    va_start(args, format);
    for (const char *p = format; *p != '\0' && n < sizeof line - 12;
         p = p + 1) {
        if (*p != '%') {
            line[n] = *p;
            n = n + 1;
            continue;
        }
        p = p + 1;
        switch (*p) {
        case 's': {
            const char *s = va_arg(args, const char *);
            while (*s != '\0' && n < sizeof line - 12) {
                line[n] = *s;
                n = n + 1;
                s = s + 1;
            }
            break;
        }
        case 'd': {
            int32_t v = va_arg(args, int32_t);
            if (v < 0) {
                line[n] = '-';
                n = n + 1;
                n = n + digits(line + n, 0u - (uint32_t)v, 10);
            } else {
                n = n + digits(line + n, (uint32_t)v, 10);
            }
            break;
        }
        case 'u':
            n = n + digits(line + n, va_arg(args, uint32_t), 10);
            break;
        case 'x':
            n = n + digits(line + n, va_arg(args, uint32_t), 16);
            break;
        case '%':
            line[n] = '%';
            n = n + 1;
            break;
        default:
            // A format the ring does not know ends the line.
            va_end(args);
            radio_log_write(line, n);
            return;
        }
    }
    va_end(args);
    radio_log_write(line, n);
}

uint32_t radio_log_read(char *out, uint32_t cap) {
    radio_cs_enter();
    uint32_t n = head - tail;
    if (n > cap) {
        n = cap;
    }
    for (uint32_t i = 0; i < n; i = i + 1) {
        out[i] = ring[tail % LOG_LEN];
        tail = tail + 1;
    }
    radio_cs_leave();
    return n;
}

uint32_t radio_log_pending(void) {
    radio_cs_enter();
    uint32_t n = head - tail;
    radio_cs_leave();
    return n;
}

uint32_t radio_log_dropped(void) {
    radio_cs_enter();
    uint32_t n = dropped;
    radio_cs_leave();
    return n;
}

// Where a drain writes: the runtime's console, or a test's sink.
static void (*sink)(const char *bytes, uintptr_t len);

void radio_log_set_sink(void (*write)(const char *bytes, uintptr_t len)) {
    sink = write;
}

void radio_log_drain(void) {
    char chunk[64];
    for (;;) {
        uint32_t n = radio_log_read(chunk, sizeof chunk);
        if (n == 0) {
            return;
        }
        if (sink != NULL) {
            sink(chunk, n);
        } else {
            sos_rt_write(chunk, n);
        }
    }
}
