// Formatted output for the radio: `radio_vsnprintf` and what is built on it
// (format.h). Nothing here allocates, takes a lock or reads the clock, so it
// is legal wherever the ring's append is, inside a section included.
//
// It does what the callers need and no more: the formats the PHY library's
// `phy_printf`, `rtc_printf` and `sprintf` are given (`%d`, `%x` and `%02d`
// style integers, `%s`, `%ld`, and `%02X` for the Wi-Fi library's NVS key
// names) and the bring-up's own lines.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "format.h"

struct sink {
    char *out;
    size_t cap;
    size_t length;
};

static void put(struct sink *s, char c) {
    if (s->cap != 0 && s->length < s->cap - 1) {
        s->out[s->length] = c;
    }
    s->length = s->length + 1;
}

// `count` of `c`.
static void fill(struct sink *s, uint32_t count, char c) {
    for (uint32_t i = 0; i < count; i = i + 1) {
        put(s, c);
    }
}

// The digits of `value` in `base`, most significant first, in `digits`; the
// count of them (at least one).
static uint32_t convert(uint32_t value, uint32_t base, int upper,
                        char *digits) {
    char reversed[10];
    uint32_t n = 0;
    do {
        uint32_t d = value % base;
        reversed[n] = (char)(d < 10 ? '0' + d : (upper ? 'A' : 'a') + (d - 10));
        n = n + 1;
        value = value / base;
    } while (value != 0);
    for (uint32_t i = 0; i < n; i = i + 1) {
        digits[i] = reversed[n - 1 - i];
    }
    return n;
}

int radio_vsnprintf(char *out, size_t cap, const char *format, va_list args) {
    struct sink s = {out, cap, 0};
    for (const char *p = format; *p != '\0'; p = p + 1) {
        if (*p != '%') {
            put(&s, *p);
            continue;
        }
        const char *start = p;
        p = p + 1;
        int zero = 0;
        if (*p == '0') {
            zero = 1;
            p = p + 1;
        }
        uint32_t width = 0;
        while (*p >= '0' && *p <= '9') {
            width = width * 10u + (uint32_t)(*p - '0');
            p = p + 1;
        }
        // `long` is a word, as `int` is, on every target the radio runs on.
        if (*p == 'l') {
            p = p + 1;
        }
        char digits[10];
        switch (*p) {
        case 'd':
        case 'u':
        case 'x':
        case 'X': {
            uint32_t value = va_arg(args, uint32_t);
            int negative = *p == 'd' && (int32_t)value < 0;
            if (negative) {
                value = 0u - value;
            }
            uint32_t n = convert(value, *p == 'x' || *p == 'X' ? 16u : 10u,
                                 *p == 'X', digits);
            uint32_t length = n + (negative ? 1u : 0u);
            uint32_t pad = width > length ? width - length : 0;
            // Zeros go after the sign, spaces before it.
            if (!zero) {
                fill(&s, pad, ' ');
            }
            if (negative) {
                put(&s, '-');
            }
            if (zero) {
                fill(&s, pad, '0');
            }
            for (uint32_t i = 0; i < n; i = i + 1) {
                put(&s, digits[i]);
            }
            break;
        }
        case 's': {
            const char *text = va_arg(args, const char *);
            uint32_t length = 0;
            while (text[length] != '\0') {
                length = length + 1;
            }
            fill(&s, width > length ? width - length : 0, ' ');
            for (uint32_t i = 0; i < length; i = i + 1) {
                put(&s, text[i]);
            }
            break;
        }
        default:
            // Not a conversion the radio knows. Its arguments are no longer
            // to be told apart, so the output ends here, with the conversion
            // as it was written (a `%` that ends the format stands alone).
            for (const char *q = start; q <= p && *q != '\0'; q = q + 1) {
                put(&s, *q);
            }
            goto done;
        }
    }
done:
    if (s.cap != 0) {
        s.out[s.length < s.cap ? s.length : s.cap - 1] = '\0';
    }
    return (int)s.length;
}

int radio_snprintf(char *out, size_t cap, const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_vsnprintf(out, cap, format, args);
    va_end(args);
    return n;
}

int sprintf(char *out, const char *format, ...) {
    va_list args;
    va_start(args, format);
    int n = radio_vsnprintf(out, (size_t)0x7fffffff, format, args);
    va_end(args);
    return n;
}
