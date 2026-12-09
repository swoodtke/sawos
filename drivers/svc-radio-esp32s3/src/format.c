// Formatted output for the radio: `radio_vsnprintf` and what is built on it
// (format.h). Nothing here allocates, takes a lock or reads the clock, so it
// is legal wherever the ring's append is, inside a section included.
//
// It does what the callers need and no more: the formats the libraries' print
// hooks, their log and `sprintf` are given, and the bring-up's own lines. That
// is `d` `i` `u` `x` `X` (a word, or two with `ll`), `s`, `c`, `p` and `%%`,
// with the flags `-` and `0`, a width and a precision (each a number or `*`)
// and the length modifiers `h`, `l`, `ll` and `z`. No floating point.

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
static uint32_t convert(uint64_t value, uint32_t base, int upper,
                        char *digits) {
    char reversed[20];
    uint32_t n = 0;
    do {
        uint32_t d;
        if ((value >> 32) == 0) {
            uint32_t small = (uint32_t)value;
            d = small % base;
            value = small / base;
        } else {
            // A two-word quotient by long division, which needs no library
            // routine the process does not link.
            uint64_t quotient = 0;
            uint64_t rest = 0;
            for (int bit = 63; bit >= 0; bit = bit - 1) {
                rest = (rest << 1) | ((value >> bit) & 1u);
                if (rest >= base) {
                    rest = rest - base;
                    quotient = quotient | ((uint64_t)1 << bit);
                }
            }
            d = (uint32_t)rest;
            value = quotient;
        }
        reversed[n] = (char)(d < 10 ? '0' + d : (upper ? 'A' : 'a') + (d - 10));
        n = n + 1;
    } while (value != 0);
    for (uint32_t i = 0; i < n; i = i + 1) {
        digits[i] = reversed[n - 1 - i];
    }
    return n;
}

// One field: a sign, `zeros` zeros and `length` characters of `body`, padded
// to `width` on the left with spaces, on the right with spaces when `left`,
// or with zeros after the sign when `zero`.
static void field(struct sink *s, uint32_t width, int left, int zero,
                  char sign, uint32_t zeros, const char *body,
                  uint32_t length) {
    uint32_t total = (sign != '\0' ? 1u : 0u) + zeros + length;
    uint32_t pad = width > total ? width - total : 0;
    if (!left && !zero) {
        fill(s, pad, ' ');
    }
    if (sign != '\0') {
        put(s, sign);
    }
    if (!left && zero) {
        fill(s, pad, '0');
    }
    fill(s, zeros, '0');
    for (uint32_t i = 0; i < length; i = i + 1) {
        put(s, body[i]);
    }
    if (left) {
        fill(s, pad, ' ');
    }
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
        int left = 0;
        for (;; p = p + 1) {
            if (*p == '0') {
                zero = 1;
            } else if (*p == '-') {
                left = 1;
            } else {
                break;
            }
        }
        uint32_t width = 0;
        if (*p == '*') {
            int32_t w = va_arg(args, int32_t);
            if (w < 0) {
                left = 1;
                w = -w;
            }
            width = (uint32_t)w;
            p = p + 1;
        }
        while (*p >= '0' && *p <= '9') {
            width = width * 10u + (uint32_t)(*p - '0');
            p = p + 1;
        }
        // A precision: the digits a number has at least, the characters a
        // string has at most; none is -1.
        int32_t precision = -1;
        if (*p == '.') {
            p = p + 1;
            precision = 0;
            if (*p == '*') {
                precision = va_arg(args, int32_t);
                p = p + 1;
            }
            while (*p >= '0' && *p <= '9') {
                precision = precision * 10 + (*p - '0');
                p = p + 1;
            }
        }
        // `long` is a word, as `int` is, on every target the radio runs on;
        // `ll` is two.
        int wide = 0;
        while (*p == 'l' || *p == 'h' || *p == 'z') {
            if (*p == 'l' && p[1] == 'l') {
                wide = 1;
                p = p + 1;
            }
            p = p + 1;
        }
        char digits[20];
        switch (*p) {
        case 'd':
        case 'i':
        case 'u':
        case 'x':
        case 'X': {
            int is_signed = *p == 'd' || *p == 'i';
            uint64_t value = wide ? va_arg(args, uint64_t)
                                  : (uint64_t)va_arg(args, uint32_t);
            int negative = 0;
            if (is_signed) {
                negative = wide ? (int64_t)value < 0
                                : (int32_t)(uint32_t)value < 0;
                if (negative) {
                    value = wide ? 0u - value
                                 : (uint64_t)(0u - (uint32_t)value);
                }
            }
            uint32_t n = convert(value, *p == 'x' || *p == 'X' ? 16u : 10u,
                                 *p == 'X', digits);
            uint32_t zeros =
                precision > (int32_t)n ? (uint32_t)precision - n : 0;
            // A precision turns the zero flag off, as C's does.
            field(&s, width, left, zero && precision < 0,
                  negative ? '-' : '\0', zeros, digits, n);
            break;
        }
        case 'p': {
            // The pointer is a word: `0x` and its digits, `(nil)` for none.
            uint32_t value = (uint32_t)(uintptr_t)va_arg(args, void *);
            if (value == 0) {
                field(&s, width, left, 0, '\0', 0, "(nil)", 5);
            } else {
                uint32_t n = convert(value, 16u, 0, digits);
                char text[12];
                text[0] = '0';
                text[1] = 'x';
                for (uint32_t i = 0; i < n; i = i + 1) {
                    text[2 + i] = digits[i];
                }
                field(&s, width, left, 0, '\0', 0, text, n + 2);
            }
            break;
        }
        case 'c': {
            char c = (char)va_arg(args, int32_t);
            field(&s, width, left, 0, '\0', 0, &c, 1);
            break;
        }
        case 's': {
            const char *text = va_arg(args, const char *);
            uint32_t length = 0;
            while (text[length] != '\0' &&
                   (precision < 0 || length < (uint32_t)precision)) {
                length = length + 1;
            }
            field(&s, width, left, 0, '\0', 0, text, length);
            break;
        }
        case '%':
            put(&s, '%');
            break;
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
