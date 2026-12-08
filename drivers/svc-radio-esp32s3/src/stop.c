// The one way the radio stops: a line in the log ring, then an illegal
// instruction, which the kernel ends the process for.

#include <stdint.h>

#include "radio.h"
#include "rtos.h"

void radio_stop(const char *name) {
    uint32_t len = 0;
    while (name[len] != '\0') {
        len = len + 1;
    }
    radio_log_write(name, len);
    for (;;) {
#if defined(__XTENSA__)
        __asm__ volatile("ill");
#else
        __builtin_trap();
#endif
    }
}
