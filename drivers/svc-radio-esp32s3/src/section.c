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
static uint32_t open_thread;
static uint32_t open_traps;
static uint32_t open_fires;

// The calls that trap into the kernel while a section is open, counted over
// the run (`radio_section_trap`, which sys.h puts before each such call).
static uint32_t traps;
static const char *trap_last;

void radio_section_trap(const char *what) {
    if (depth != 0) {
        traps = traps + 1;
        trap_last = what;
    }
}

uint32_t radio_section_traps(void) {
    return traps;
}

const char *radio_section_trap_last(void) {
    return trap_last != NULL ? trap_last : "none";
}

// Wakes asked for inside a section run after its last leave: a wake is a trap,
// and the section covers state, not a call into the kernel. A thread wakes at
// most once for a section, whatever the number of asks.
#define WAKES 16u
static uintptr_t wakes[WAKES];
static uint32_t wakes_pending;

void radio_section_wake(uintptr_t id) {
    if (depth == 0) {
        sos_thread_wake(id);
        return;
    }
    for (uint32_t i = 0; i < wakes_pending; i = i + 1) {
        if (wakes[i] == id) {
            return;
        }
    }
    if (wakes_pending == WAKES) {
        radio_stop("radio: more wakes in one section than the adapter holds");
    }
    wakes[wakes_pending] = id;
    wakes_pending = wakes_pending + 1;
}

// Calls asked for inside a section run after its last leave, as the wakes do:
// the call is one that traps (the radio's doorbell to its serving thread is an
// event's signal), and the section covers state. A call is made once for a
// section, whatever the number of asks; outside a section it is made at once.
#define DEFERS 4u
static void (*defers[DEFERS])(void);
static uint32_t defers_pending;

void radio_section_defer(void (*call)(void)) {
    if (depth == 0) {
        call();
        return;
    }
    for (uint32_t i = 0; i < defers_pending; i = i + 1) {
        if (defers[i] == call) {
            return;
        }
    }
    if (defers_pending == DEFERS) {
        radio_stop("radio: more deferred calls in one section than the adapter holds");
    }
    defers[defers_pending] = call;
    defers_pending = defers_pending + 1;
}

// The longest outermost sections, the most that were over `LONG_COUNTS`, with
// what each held: the kernel traps it made and the interrupt lines' fires
// that came while it was open (`radio_section_set_fires`), which say whether
// the time was the section's own or the system's.
#define LONGS 8u
struct long_section {
    uintptr_t site;
    uint32_t length;
    uint32_t traps;
    uint32_t fires;
    uint32_t thread;
    const char *entry;
};
static struct long_section longs[LONGS];
static uint32_t longs_kept;
static uint32_t longs_seen;
static uint32_t (*fires_probe)(void);

void radio_section_set_fires(uint32_t (*probe)(void)) {
    fires_probe = probe;
}

static void note_long(uint32_t length) {
    longs_seen = longs_seen + 1;
    struct long_section *at = NULL;
    if (longs_kept < LONGS) {
        at = &longs[longs_kept];
        longs_kept = longs_kept + 1;
    } else {
        for (uint32_t i = 0; i < LONGS; i = i + 1) {
            if (longs[i].length < length &&
                (at == NULL || longs[i].length < at->length)) {
                at = &longs[i];
            }
        }
    }
    if (at == NULL) {
        return;
    }
    at->site = open_site;
    at->length = length;
    at->traps = traps - open_traps;
    at->fires = (fires_probe != NULL ? fires_probe() : 0) - open_fires;
    at->thread = open_thread;
    at->entry = radio_current_entry();
}
// The section `radio_section_held_check` last told of, by its clock count.
static uint32_t told_at;
static uint32_t told_valid;

// The clock's counts in a millisecond: the core's cycles at the image's 240
// MHz, nanoseconds elsewhere.
#if defined(__XTENSA__)
#define COUNTS_PER_MS 240000u
#else
#define COUNTS_PER_MS 1000000u
#endif

// A section this long is kept with what it held.
#define LONG_COUNTS (COUNTS_PER_MS / 4u)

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
        open_thread = (uint32_t)sos_rt_thread_id();
        open_traps = traps;
        open_fires = fires_probe != NULL ? fires_probe() : 0;
    }
    depth = depth + 1;
}

void radio_cs_enter(void) {
    radio_cs_enter_at(__builtin_return_address(0));
}

void radio_cs_leave(void) {
    uintptr_t wake_ids[WAKES];
    uint32_t wake_count = 0;
    void (*defer_calls[DEFERS])(void);
    uint32_t defer_count = 0;
    if (depth == 1) {
        uint32_t length = clock_source() - open_at;
        // The long section's entry is looked up while the section is still
        // open: the lookup may enter a section of its own, for a thread the
        // adapter has not met, which is then inside this one and records
        // nothing.
        if (length >= LONG_COUNTS) {
            note_long(length);
        }
        depth = 0;
        record(open_site, length);
        wake_count = wakes_pending;
        for (uint32_t i = 0; i < wake_count; i = i + 1) {
            wake_ids[i] = wakes[i];
        }
        wakes_pending = 0;
        defer_count = defers_pending;
        for (uint32_t i = 0; i < defer_count; i = i + 1) {
            defer_calls[i] = defers[i];
        }
        defers_pending = 0;
    } else {
        depth = depth - 1;
    }
    sos_section_leave();
    for (uint32_t i = 0; i < wake_count; i = i + 1) {
        sos_thread_wake(wake_ids[i]);
    }
    for (uint32_t i = 0; i < defer_count; i = i + 1) {
        defer_calls[i]();
    }
}

int radio_in_section(void) {
    return depth != 0;
}

int radio_section_held_check(uint32_t limit_ms) {
    if (depth == 0) {
        return 0;
    }
    uint32_t at = open_at;
    uint32_t held = (clock_source() - at) / COUNTS_PER_MS;
    if (held <= limit_ms) {
        return 0;
    }
    // One line for each section, however many fires find it open.
    if (told_valid && told_at == at) {
        return 1;
    }
    told_valid = 1;
    told_at = at;
    radio_logf("radio: section held %u ms by thread %u at site %x", held,
               open_thread, (uint32_t)open_site);
    return 1;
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
    longs_kept = 0;
    longs_seen = 0;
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
    radio_logf("radio: sections: %u kernel calls made while one was open "
               "(the last: %s)", traps, radio_section_trap_last());
    radio_logf("radio: sections: %u were over %u " UNIT ", the longest %u "
               "kept", longs_seen, LONG_COUNTS, longs_kept);
    for (uint32_t i = 0; i < longs_kept; i = i + 1) {
        radio_logf("radio: long section: site 0x%x %u " UNIT ", %u kernel "
                   "calls, %u interrupt fires, thread %u, in %s",
                   (uint32_t)longs[i].site, longs[i].length, longs[i].traps,
                   longs[i].fires, longs[i].thread, longs[i].entry);
    }
}

uint32_t radio_section_long_count(void) {
    return longs_seen;
}
