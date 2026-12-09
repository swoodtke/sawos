// The runtime's C-callable seams the adapter is written on: the park and
// wake of the wait word, the inheritance lock, the section, the clock and the
// runtime's console, and the two thread calls `radiothread` exports. Each is
// declared where it is defined, in `kernel/sysapi/src/` (floor.saw, rt.saw,
// exec.saw, lock.saw) and `drivers/radiothread/`; a word is `uintptr_t`, as
// Saw's `UInt` is.

#ifndef RADIO_SYS_H
#define RADIO_SYS_H

#include <stddef.h>
#include <stdint.h>

// `SosStatus` tags the adapter reads.
#define SOS_STATUS_OK 0u
#define SOS_STATUS_REVOKED 8u
#define SOS_STATUS_TIMED_OUT 12u
#define SOS_STATUS_WOKEN 13u

// Park the calling thread until its wait word's deadline (TimedOut) or a wake
// (Woken); it never answers Ok. A park inside the thread's section ends the
// process.
uintptr_t sos_park(void);

// Wake the thread of this process whose ID is `id`: a thread parked wakeable
// is released, and any other has its latch set, which its next wakeable park
// answers at once.
uintptr_t sos_thread_wake(uintptr_t id);

// Take and give the in-process inheritance lock whose word is at `lock`.
// `sos_lock_take` answers Ok once the caller holds it, Revoked when the holder
// exited with it, and on a wakeable wait word Woken or TimedOut without it.
uintptr_t sos_lock_take(uintptr_t lock);
uintptr_t sos_lock_give(uintptr_t lock);

// The calling thread's wait word (exec.saw): `deadline` is an instant on the
// Monotonic clock in nanoseconds, UINT64_MAX for none (wakeable), 0 for a
// plain wait. The word stays as written until `sos_rt_wait_clear`.
void sos_rt_wait_until(uint64_t deadline);
void sos_rt_wait_clear(void);

// The calling thread's kernel ID, with no trap; give the processor up through
// the thread's own handle; end the thread through it, as when its entry
// returns.
intptr_t sos_rt_thread_id(void);
void sos_rt_yield(void);
void sos_rt_thread_exit(uintptr_t code) __attribute__((noreturn));

// Enter and leave the calling thread's section; they nest, and the last leave
// yields to a sibling the section held back.
void sos_section_enter(void);
void sos_section_leave(void);

// The core the calling thread is on, from 0.
uintptr_t sos_core(void);

// The Monotonic clock in nanoseconds.
int64_t __saw_rt_clock_monotonic_nanos(void);

// Write bytes through the runtime's console: the console driver when the image
// has one, the kernel's debug print when it holds `Debug`.
void sos_rt_write(const char *bytes, uintptr_t len);

// The runtime's allocator, which serves the process's built-in heap (the
// arena) when the declaration gives no default heap, and the arena's bounds.
void *__saw_rt_alloc(uintptr_t size, uintptr_t align);
void __saw_rt_dealloc(void *block, uintptr_t size, uintptr_t align);
uintptr_t sos_arena_size(void);

// `drivers/radiothread`: make and start a thread at `band` that runs
// `entry(arg)` below `stack_top`, answering 0 or the `SosStatus` that refused.
uintptr_t radio_thread_spawn(uintptr_t entry, uintptr_t arg,
                             uintptr_t stack_top, uintptr_t band);

// `drivers/radiothread`: park until the console has written what was posted to
// it. Not for a section.
void radio_console_sync(void);

// `drivers/radiothread`: end the process with `code`, after the console has
// written what was posted to it. Any thread may call it; it does not return.
void radio_process_exit(uintptr_t code) __attribute__((noreturn));

// `drivers/radiothread`: the frames heap, the heap over the pool the process's
// declaration gives as `[heap.frames]`. An allocation answers 0 when the heap
// refuses or the process has none. `radio_pool_state` writes four words: the
// bytes the heap's region holds, the bytes its pool held at adoption, why it
// last refused to grow (0 never, 1 spent, 2 a quota row, 3 no kernel room,
// 4 a right the ceilings took) and the `QuotaKind` a quota refusal names. A
// free of a block the heap does not hold ends the process.
uintptr_t radio_pool_alloc(uintptr_t size, uintptr_t align);
void radio_pool_free(uintptr_t block);
void radio_pool_state(uintptr_t *out);

// `drivers/radiothread`: one word from the kernel's generator: 0, else the
// `SosStatus` tag the draw was refused with.
#define SOS_STATUS_UNSEEDED 15u
uintptr_t radio_system_random_u32(uint32_t *out);

// The calls that trap into the kernel (or park, or write to the console),
// each noted when the calling thread is inside a section (section.c): the
// adapter's own sections cover its state and nothing that waits on the kernel,
// and a test holds the count of such calls to nothing. A call through these
// names is the call, with the note first. The clock's read is not one: it
// is a trap that only reads, and the libraries call the adapter's timers from
// inside their own sections.
void radio_section_trap(const char *what);
#define sos_park() (radio_section_trap("sos_park"), (sos_park)())
#define sos_thread_wake(id) \
    (radio_section_trap("sos_thread_wake"), (sos_thread_wake)(id))
#define sos_lock_take(word) \
    (radio_section_trap("sos_lock_take"), (sos_lock_take)(word))
#define sos_lock_give(word) \
    (radio_section_trap("sos_lock_give"), (sos_lock_give)(word))
#define sos_rt_yield() (radio_section_trap("sos_rt_yield"), (sos_rt_yield)())
#define sos_rt_write(bytes, len) \
    (radio_section_trap("sos_rt_write"), (sos_rt_write)((bytes), (len)))
#define radio_console_sync() \
    (radio_section_trap("radio_console_sync"), (radio_console_sync)())
#define radio_thread_spawn(entry, arg, top, band)                             \
    (radio_section_trap("radio_thread_spawn"),                                \
     (radio_thread_spawn)((entry), (arg), (top), (band)))
#define radio_pool_alloc(size, align)                                         \
    (radio_section_trap("radio_pool_alloc"),                                  \
     (radio_pool_alloc)((size), (align)))
#define radio_pool_free(block)                                                \
    (radio_section_trap("radio_pool_free"), (radio_pool_free)(block))

#endif
