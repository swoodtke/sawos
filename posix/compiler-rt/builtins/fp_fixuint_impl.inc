//===-- lib/fixdfsi.c - Double-precision -> integer conversion ----*- C -*-===//
//
// Part of the LLVM Project, under the Apache License v2.0 with LLVM Exceptions.
// See https://llvm.org/LICENSE.txt for license information.
// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
//
//===----------------------------------------------------------------------===//
//
// This file implements float to unsigned integer conversion for the
// compiler-rt library.
//
//===----------------------------------------------------------------------===//

#include "fp_lib.h"

static __inline fixuint_t __fixuint(fp_t a) {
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

  // A negative value that does not truncate to zero is out of range.
  if (negative) {
    __fe_raise(CRT_FE_INVALID);
    return 0;
  }

  // If the value is too large for the integer type, saturate.
  if (exponent >= (int)(sizeof(fixuint_t) * CHAR_BIT)) {
    __fe_raise(CRT_FE_INVALID);
    return ~(fixuint_t)0;
  }

  // exponent < the integer's width < significandBits
  const int dropped = significandBits - exponent;
  if (significand & ((REP_C(1) << dropped) - 1))
    __fe_raise(CRT_FE_INEXACT);
  return (fixuint_t)(significand >> dropped);
}
