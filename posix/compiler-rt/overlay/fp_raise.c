//===- fp_raise.c - Raising IEEE exception flags in FPSR -------*- C -*-===//
//
// Beside the vendored aarch64/fp_mode.c, which reads the rounding mode and
// raises Inexact: the other four flags, and any set at once. The flags are
// the cumulative bits of FPSR (IOC, DZC, OFC, UFC and IXC), which
// <fp_mode.h>'s CRT_FE_* constants name; nothing traps, so raising one only
// sets its bit.
//
//===----------------------------------------------------------------------===//

#include <stdint.h>

#include "fp_mode.h"

#define FPSR_FLAGS                                                             \
  (CRT_FE_INVALID | CRT_FE_DIVBYZERO | CRT_FE_OVERFLOW | CRT_FE_UNDERFLOW |    \
   CRT_FE_INEXACT)

int __fe_raise(int flags) {
  uint64_t fpsr;
  __asm__ __volatile__("mrs  %0, fpsr" : "=r"(fpsr));
  __asm__ __volatile__("msr  fpsr, %0"
                       :
                       : "r"(fpsr | ((uint64_t)flags & FPSR_FLAGS)));
  return 0;
}
