// The critical section, in one place.
//
// IDF's critical sections mask interrupts and with them every task switch, so
// no other thread runs inside one. Here that is the thread's section: while a
// thread is inside it, the scheduler starts no sibling on its core in its
// place, and a sibling that wakes above it waits for the leave. It excludes
// threads on other cores not at all, so it keeps the radio's threads apart
// only while they are all on core 0: the process is granted that core alone,
// and each thread checks it at its start (`radio_core_check`).
//
// Every critical section the libraries take (`_wifi_int_disable`, BLE's
// `_global_intr_disable`, the PHY's `phy_enter_critical`) and every guard of
// the adapter's own state is these two functions. Were the radio to run on
// more than one core, or the scheduler to offer a ceiling instead, the change
// is here.

#include "radio.h"
#include "rtos.h"
#include "sys.h"

// How many sections the running thread is inside. While a thread is inside
// one no sibling runs on the core, and the radio holds to core 0, so one count
// is the section's depth whichever thread is in it.
static uint32_t depth;

void radio_cs_enter(void) {
    sos_section_enter();
    depth = depth + 1;
}

void radio_cs_leave(void) {
    depth = depth - 1;
    sos_section_leave();
}

int radio_in_section(void) {
    return depth != 0;
}

void radio_core_check(void) {
    if (sos_core() != 0) {
        radio_stop("radio thread off core 0");
    }
}
