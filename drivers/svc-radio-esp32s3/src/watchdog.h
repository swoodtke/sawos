// The radio's stall report. The watchdog runs at the highest band the radio
// has (`Rt3`, with BT's interrupt thread), so a stall of any thread below it
// is reported; one that holds the core inside a section is not. The log ring is
// written out by the main thread, so a call that never returns on that thread
// leaves everything the other threads logged in the ring, unseen. The watchdog
// is a thread of its own: it reads the stage the run is in and the call it is
// making, and when neither has moved for `RADIO_WATCHDOG_NS` it writes the ring
// out itself, prints a dump of what every thread is doing and the last calls
// the adapter made, and ends the run (`radio_watchdog_set_end` says how).

#ifndef RADIO_WATCHDOG_H
#define RADIO_WATCHDOG_H

#include <stdint.h>

// How long a run may stand still before the dump: the stage, the call or an
// event has not changed.
#define RADIO_WATCHDOG_NS 5000000000ull

// Note that the run is at `what` (a stage's name, a wait): the time a stall is
// measured from.
void radio_progress(const char *what);

// Note, and write out at once, that a call of the libraries is about to be
// made: `radio: calling NAME`. A call that never returns leaves this line as
// the last of the console's, and the dump names it.
void radio_calling(const char *call);

// Make the thread. `radio_watchdog_stop` ends it (it ends itself after a dump).
void radio_watchdog_start(void);
void radio_watchdog_stop(void);

// A test sets the time a run may stand still (0 restores the default) and what
// is done after a dump instead of ending the process (NULL restores it).
void radio_watchdog_set(uint64_t limit_ns, void (*end)(void));

// How many dumps have been made.
uint32_t radio_watchdog_dumps(void);

// What the dump says, for the thread that makes it and for a test.
void radio_watchdog_dump(const char *why);

#endif
