//===-- lib/fixdfsi.c - Double-precision -> integer conversion ----*- C -*-===//
//
// Part of the LLVM Project, under the Apache License v2.0 with LLVM Exceptions.
// See https://llvm.org/LICENSE.txt for license information.
// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
//
//===----------------------------------------------------------------------===//
//
// This file implements float to integer conversion for the
// compiler-rt library.
//
//===----------------------------------------------------------------------===//

#include "fp_lib.h"

static __inline fixint_t __fixint(fp_t a) {
  const fixuint_t fixint_max = (~(fixuint_t)0) / 2;
  // Break a into sign, exponent, significand parts.
  const rep_t aRep = toRep(a);
  const rep_t aAbs = aRep & absMask;
  const int negative = (aRep & signBit) != 0;
  const int exponent = (int)(aAbs >> significandBits) - exponentBias;
  const rep_t significand = (aAbs & significandMask) | implicitBit;

  // A NaN is invalid, and converts to zero.
  if (aAbs > infRep) {
    __fe_raise(CRT_FE_INVALID);
    return 0;
  }

  // If the exponent is negative, the value truncates to zero.
  if (exponent < 0) {
    if (aAbs)
      __fe_raise(CRT_FE_INEXACT);
    return 0;
  }

  // The truncated magnitude, if it fits the integer type.
  fixuint_t magnitude = 0;
  int inexact = 0;
  int fits = exponent < (int)(sizeof(fixuint_t) * CHAR_BIT);
  if (fits) {
    // exponent < the integer's width < significandBits
    const int dropped = significandBits - exponent;
    magnitude = (fixuint_t)(significand >> dropped);
    inexact = (significand & ((REP_C(1) << dropped) - 1)) != 0;
    fits = negative ? magnitude <= fixint_max + 1 : magnitude <= fixint_max;
  }

  // If the value is too large for the integer type, saturate.
  if (!fits) {
    __fe_raise(CRT_FE_INVALID);
    return negative ? (fixint_t)(-(fixint_t)fixint_max - 1) : (fixint_t)fixint_max;
  }
  if (inexact)
    __fe_raise(CRT_FE_INEXACT);
  return negative ? (fixint_t)(0 - magnitude) : (fixint_t)magnitude;
}
