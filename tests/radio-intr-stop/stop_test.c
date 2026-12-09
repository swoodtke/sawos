// The stops of the radio's interrupt threads, one `main.saw` each: a fire with
// no handler (`radio-intr-stop`), a thread that fails (`radio-intr-fail`) and a
// thread on core 1 (`radio-intr-core`).
//
// A fire with no handler. The Wi-Fi line `mac` is routed to a CPU interrupt
// and switched on, and no handler is registered for that number, as a library
// that routed a line and never set its handler would leave it. UART0's
// transmit-empty interrupt raises the line; the interrupt thread claims the
// fire, finds nothing to run, and stops the radio: the stop hook writes the
// log ring to the console, and the process ends on an illegal instruction.

#include <stddef.h>
#include <stdint.h>

#include "../../drivers/svc-radio-esp32s3/src/tables.c"
#include "../../drivers/svc-radio-esp32s3/src/intr.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"

static volatile uint8_t *uart;

void radio_stop_test_window(uintptr_t window) {
    uart = (volatile uint8_t *)window;
    radio_set_stop_hook(radio_log_drain);
}

typedef void (*route_t)(int32_t, uint32_t, uint32_t, int32_t);
typedef void (*mask_t)(uint32_t);

// Give the process's other threads the processor for good.
void radio_stop_test_wait(void) {
    for (;;) {
        radio_task_yield();
    }
}

void radio_stop_test_fire(void) {
    ((route_t)g_wifi_osi_funcs._set_intr)(0, RADIO_SOURCE_WIFI_MAC, 5, 1);
    ((mask_t)g_wifi_osi_funcs._ints_on)(1u << 5);
    uart[1] = 2;
    for (;;) {
        radio_task_yield();
    }
}
