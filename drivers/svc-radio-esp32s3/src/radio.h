// What the radio package's C units share: the stub that records a name and
// stops the process.
#ifndef RADIO_H
#define RADIO_H

// Writes `name` and a newline to the log ring, `radio_log`, and then stops the
// process with an illegal instruction, which the kernel ends it for.
void radio_stop(const char *name) __attribute__((noreturn));

// A function that is only a name to stop with.
#define RADIO_STUB(name) \
    void name(void) { radio_stop(#name); }

#endif
