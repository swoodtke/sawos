// The radio's own `snprintf`: what the PHY library's print hook and its
// `sprintf` need, and what the bring-up prints its lines with. The C library
// the ROM scripts name has no formatted output of its own, so the radio brings
// the part it needs.

#ifndef RADIO_FORMAT_H
#define RADIO_FORMAT_H

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

// Write at most `cap - 1` characters of `format`'s output and a terminating 0
// to `out` (nothing when `cap` is 0), and answer the length the whole output
// has, as C's `vsnprintf` does.
//
// Conversions: `d` `i` `u` `x` `X` (a word, or two with `ll`), `s`, `c`, `p`
// (`0x` and the digits, `(nil)` for a null pointer) and `%%`, with the flags
// `-` and `0`, a width and a precision (a number or `*`), and the modifiers
// `h`, `l`, `ll` and `z`; a precision is the least digits of a number and the
// most characters of a string. A conversion it does not know (a float's
// among them) ends the output: what was written stands, then the conversion
// as it was written, and nothing after, since the arguments past it can no
// longer be told apart.
int radio_vsnprintf(char *out, size_t cap, const char *format, va_list args);

int radio_snprintf(char *out, size_t cap, const char *format, ...);

// The library's `sprintf`: the same, with no bound. The PHY library's version
// string and the Wi-Fi library's NVS key names reach it.
int sprintf(char *out, const char *format, ...);

#endif
