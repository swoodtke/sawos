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
// the adapter's own state is these functions. Were the radio to run on
// more than one core, or the scheduler to offer a ceiling instead, the change
// is here.
//
// The length of each outermost section is recorded: the clock's count at the
// enter and at the leave, and the longest kept per call site, the address the
// enter was called from (the entries of the tables pass their own caller's,
// the libraries'). A section the thread leaves inside another is part of the
// outer one and has no length of its own. The recorder is always on: an
// outermost enter reads the clock once and its leave reads it again and
// updates one slot of a table of `SITES`, a handful of instructions beside the
// calls into the kernel's section that surround it.

#include <stdint.h>

#include "radio.h"
#include "rtos.h"
#include "sys.h"

// How many sections the running thread is inside. While a thread is inside
// one no sibling runs on the core, and the radio holds to core 0, so one count
// is the section's depth whichever thread is in it.
static uint32_t depth;

// The clock the lengths are counted on: the Xtensa core's cycle count, and on
// any other target the Monotonic clock in nanoseconds (the test programs'
// gate). A test replaces it to make the lengths its own.
static uint32_t default_clock(void) {
#if defined(__XTENSA__)
    uint32_t count;
    __asm__ volatile("rsr.ccount %0" : "=a"(count));
    return count;
#else
    return (uint32_t)__saw_rt_clock_monotonic_nanos();
#endif
}

static uint32_t (*clock_source)(void) = default_clock;

void radio_section_set_clock(uint32_t (*source)(void)) {
    clock_source = source != NULL ? source : default_clock;
}

// What the section's lengths are counted in, for the report.
#if defined(__XTENSA__)
#define UNIT "cycles"
#else
#define UNIT "ns"
#endif

// A windowed call's return address carries the window increment in its top two
// bits (the Xtensa ABI); the address of the call site is the rest with the
// code's own top bits.
uintptr_t radio_section_key(uintptr_t return_address) {
#if defined(__XTENSA__)
    return (return_address & 0x3fffffffu) | 0x40000000u;
#else
    return return_address;
#endif
}

#define SITES 32u

struct site {
    uintptr_t address;
    uint32_t longest;
    uint32_t count;
};

static struct site sites[SITES];
static uint32_t sites_used;

// Sections that found the table full, and the longest of them.
static uint32_t lost_count;
static uint32_t lost_longest;

// The outermost section now open: its call site and the clock at its enter.
static uintptr_t open_site;
static uint32_t open_at;

static void record(uintptr_t address, uint32_t length) {
    uint32_t slot = (uint32_t)(address >> 1) % SITES;
    for (uint32_t probe = 0; probe < SITES; probe = probe + 1) {
        struct site *s = &sites[(slot + probe) % SITES];
        if (s->count == 0) {
            s->address = address;
            sites_used = sites_used + 1;
        } else if (s->address != address) {
            continue;
        }
        s->count = s->count + 1;
        if (length > s->longest) {
            s->longest = length;
        }
        return;
    }
    lost_count = lost_count + 1;
    if (length > lost_longest) {
        lost_longest = length;
    }
}

void radio_cs_enter_at(void *call_site) {
    sos_section_enter();
    if (depth == 0) {
        open_site = radio_section_key((uintptr_t)call_site);
        open_at = clock_source();
    }
    depth = depth + 1;
}

void radio_cs_enter(void) {
    radio_cs_enter_at(__builtin_return_address(0));
}

void radio_cs_leave(void) {
    depth = depth - 1;
    if (depth == 0) {
        record(open_site, clock_source() - open_at);
    }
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

// ---- The record -----------------------------------------------------------

// The functions that read or clear the record hold the kernel's section
// themselves, not `radio_cs_enter`: a query is not a section of the radio's and
// has no length to record, and one that recorded itself would be in the record
// it reads.

uint32_t radio_section_longest(uintptr_t call_site) {
    sos_section_enter();
    uint32_t longest = 0;
    for (uint32_t i = 0; i < SITES; i = i + 1) {
        if (sites[i].count != 0 && sites[i].address == call_site) {
            longest = sites[i].longest;
        }
    }
    sos_section_leave();
    return longest;
}

uint32_t radio_section_sites(void) {
    return sites_used;
}

uint32_t radio_section_lost(void) {
    return lost_count;
}

void radio_section_reset(void) {
    sos_section_enter();
    for (uint32_t i = 0; i < SITES; i = i + 1) {
        sites[i].address = 0;
        sites[i].longest = 0;
        sites[i].count = 0;
    }
    sites_used = 0;
    lost_count = 0;
    lost_longest = 0;
    sos_section_leave();
}

// The call site of the section that was `rank`th longest, the longest being
// rank 0, or 0 when fewer sites than that have a record. Sites of equal
// length rank in table order: an entry's rank is the number of entries that
// come before it in that order.
uintptr_t radio_section_site(uint32_t rank) {
    sos_section_enter();
    uintptr_t found = 0;
    for (uint32_t i = 0; i < SITES; i = i + 1) {
        if (sites[i].count == 0) {
            continue;
        }
        uint32_t before = 0;
        for (uint32_t j = 0; j < SITES; j = j + 1) {
            if (sites[j].count != 0 &&
                (sites[j].longest > sites[i].longest ||
                 (sites[j].longest == sites[i].longest && j < i))) {
                before = before + 1;
            }
        }
        if (before == rank) {
            found = sites[i].address;
        }
    }
    sos_section_leave();
    return found;
}

uint32_t radio_section_count(uintptr_t call_site) {
    sos_section_enter();
    uint32_t count = 0;
    for (uint32_t i = 0; i < SITES; i = i + 1) {
        if (sites[i].count != 0 && sites[i].address == call_site) {
            count = sites[i].count;
        }
    }
    sos_section_leave();
    return count;
}

// The `top` longest sites, longest first, as lines in the ring: the call site's
// address (which the radio's ELF names), the longest section it made, and how
// many it made.
void radio_section_report(uint32_t top) {
    radio_logf("radio: sections: %u call sites, the longest section of each "
               "in " UNIT, sites_used);
    for (uint32_t rank = 0; rank < top; rank = rank + 1) {
        uintptr_t site = radio_section_site(rank);
        if (site == 0) {
            break;
        }
        radio_logf("radio: section %u: site 0x%x longest %u " UNIT
                   " in %u sections", rank + 1u, (uint32_t)site,
                   radio_section_longest(site), radio_section_count(site));
    }
    if (lost_count != 0) {
        radio_logf("radio: sections: %u past the table, the longest %u " UNIT,
                   lost_count, lost_longest);
    }
}
