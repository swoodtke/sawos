// What the radio package's C units share: the stub that records a name and
// stops the process.
#ifndef RADIO_H
#define RADIO_H

// Writes `name` as a line to the log ring (`rtos.h`) and then stops the
// process with an illegal instruction, which the kernel ends it for.
void radio_stop(const char *name) __attribute__((noreturn));

// A function `radio_stop` calls after it has written its line and before it
// ends the process: where the serve path writes the ring to the console. NULL
// (the start) calls none.
void radio_set_stop_hook(void (*hook)(void));

// A function that is only a name to stop with.
#define RADIO_STUB(name) \
    void name(void) { radio_stop(#name); }

#endif
