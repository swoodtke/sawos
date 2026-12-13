//===- fp_ieee.h - IEEE-754 rounding and exception flags for the helpers --===//
//
// What the vendored soft-float sources (addtf3 and the rest of
// compiler-rt's builtins) lack: a result rounded as the floating-point
// environment says, and the flags a result raises. A patched helper hands its
// result, unrounded, to `crt_round_pack`, which rounds it by the mode
// `__fe_getround` reports, raises Overflow, Underflow and Inexact through
// `__fe_raise`, and packs the bits.
//
// Tininess is detected before rounding, as Arm defines it (the Arm
// Architecture Reference Manual's FPRound raises Underflow when the exponent
// is too small before rounding and the result is inexact): a result is tiny
// when its exact value is below the smallest normal number, even if rounding
// then carries it up to that number. This is what the hardware's own float
// and double units do, which the helpers match.
//
//===----------------------------------------------------------------------===//

#ifndef FP_IEEE_H
#define FP_IEEE_H

#include "fp_mode.h"
#include <stdbool.h>

typedef __uint128_t crt_u128;

#define CRT_HALF ((crt_u128)1 << 127)

// Whether a result of the sign `sign` (0 or 1) whose last kept bit is `lsb`
// and whose bits below it are `lo` (its top bit the half bit, every bit
// below it kept, none dropped) is rounded away from zero.
static __inline bool crt_round_up(int mode, int sign, unsigned lsb,
                                  crt_u128 lo) {
  switch (mode) {
  case CRT_FE_TONEAREST:
    return lo > CRT_HALF || (lo == CRT_HALF && lsb);
  case CRT_FE_UPWARD:
    return !sign && lo != 0;
  case CRT_FE_DOWNWARD:
    return sign && lo != 0;
  default:
    return false;
  }
}

// What a result too large for the format is: the infinity or the largest
// finite number, by the mode and the sign (bits below the sign bit).
static __inline crt_u128 crt_overflow_bits(int mode, int sign, int sigFracBits,
                                           int expBits) {
  const crt_u128 inf = (((crt_u128)1 << expBits) - 1) << sigFracBits;
  const crt_u128 max = inf - 1;
  switch (mode) {
  case CRT_FE_TONEAREST:
    return inf;
  case CRT_FE_UPWARD:
    return sign ? max : inf;
  case CRT_FE_DOWNWARD:
    return sign ? inf : max;
  default:
    return max;
  }
}

// Rounds and packs a finite, nonzero result.
//
// The result is `hi` . `lo`: the significand `hi`, normalized with its
// leading one at bit `sigFracBits` (so `hi` is below 2 * 2^sigFracBits), and
// the bits below it, `lo`, whose top bit is the half bit and whose lowest bit
// is sticky (set when anything nonzero was dropped from below it). `e` is the
// biased exponent the normalized significand has: at or below 0 the result is
// a subnormal one and `hi` is shifted down to it, at or above the format's
// all-ones exponent it overflows. `sign` is 0 or 1. The answer is the format's
// bits, sign included, in the low `sigFracBits + expBits + 1` bits.
static __inline crt_u128 crt_round_pack(int sign, int e, crt_u128 hi,
                                        crt_u128 lo, int sigFracBits,
                                        int expBits) {
  const int mode = __fe_getround();
  const int maxE = (1 << expBits) - 1;
  const crt_u128 implicit = (crt_u128)1 << sigFracBits;
  const crt_u128 signBit = (crt_u128)sign << (sigFracBits + expBits);
  int flags = 0;
  bool tiny = false;

  if (e >= maxE) {
    __fe_raise(CRT_FE_OVERFLOW | CRT_FE_INEXACT);
    return signBit | crt_overflow_bits(mode, sign, sigFracBits, expBits);
  }
  if (e <= 0) {
    // Tiny before rounding, whatever the rounding then makes of it.
    tiny = true;
    // Shift right to the subnormal range, keeping a sticky bit.
    const unsigned shift = 1 - e;
    if (shift < 128) {
      const crt_u128 lost = lo << (128 - shift);
      lo = (hi << (128 - shift)) | (lo >> shift) | (lost != 0);
      hi >>= shift;
    } else if (shift == 128) {
      lo = hi | (lo != 0);
      hi = 0;
    } else if (shift < 256) {
      const unsigned s = shift - 128;
      const crt_u128 lost = hi << (128 - s);
      lo = (hi >> s) | ((lost | lo) != 0);
      hi = 0;
    } else {
      lo = (hi | lo) != 0;
      hi = 0;
    }
    e = 0;
  }
  const bool inexact = lo != 0;
  crt_u128 bits = hi;
  if (e > 0)
    bits += (crt_u128)(e - 1) << sigFracBits;
  if (crt_round_up(mode, sign, (unsigned)(hi & 1), lo))
    bits++;
  if ((bits >> sigFracBits) >= (crt_u128)maxE)
    flags |= CRT_FE_OVERFLOW | CRT_FE_INEXACT;
  if (inexact) {
    flags |= CRT_FE_INEXACT;
    if (tiny)
      flags |= CRT_FE_UNDERFLOW;
  }
  if (flags)
    __fe_raise(flags);
  return signBit | bits;
}

// Whether the significand field `frac` of a NaN with `sigFracBits` fraction
// bits is a signaling one: its top bit, the quiet bit, is clear.
static __inline bool crt_is_snan(crt_u128 frac, int sigFracBits) {
  return (frac & ((crt_u128)1 << (sigFracBits - 1))) == 0;
}

#endif // FP_IEEE_H
