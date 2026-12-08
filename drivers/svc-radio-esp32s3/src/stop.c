// The one way the radio stops: a line in the log ring, then an illegal
// instruction, which the kernel ends the process for.
//
// The ring is the radio's own and dies with the process, so the serve path
// that drains it to the console installs a hook (`radio_set_stop_hook`) that
// writes what is waiting before the process ends. The hook runs wherever the
// stop was made, inside a section included, so it must do what a drain does
// there: nothing that parks.

#include <stddef.h>
#include <stdint.h>

#include "radio.h"
#include "rtos.h"

static void (*hook)(void);

void radio_set_stop_hook(void (*replacement)(void)) {
    hook = replacement;
}

void radio_stop(const char *name) {
    uint32_t len = 0;
    while (name[len] != '\0') {
        len = len + 1;
    }
    radio_log_write(name, len);
    if (hook != NULL) {
        hook();
    }
    for (;;) {
#if defined(__XTENSA__)
        __asm__ volatile("ill");
#else
        __builtin_trap();
#endif
    }
}
