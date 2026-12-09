// The adapter's memory: two arenas and the calls the tables' allocation
// entries make of them.
//
//   internal  the process's own heap (the runtime's arena, linked into the
//             region the process's SRAM holds), DMA-capable: what the
//             libraries mean by `MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA`;
//   frames    the heap over the pool the declaration gives as
//             `[heap.frames]` (`drivers/radiothread`), which the image places
//             in PSRAM where the board has it.
//
// Which entry takes which arena follows ESP-IDF v5.4.1:
//   - `malloc`, the `*_internal` family and the allocations the adapter
//     makes for its own objects are internal only
//     (components/esp_wifi/esp32s3/esp_adapter.c:412-426, components/esp_coex/
//     esp32s3/esp_coex_adapter.c:127-130, :46-56, components/bt/controller/
//     esp32c3/bt.c:705-712);
//   - the `wifi_*alloc` family, and the Wi-Fi table's `_queue_create`, take the
//     frames heap first and the internal arena when it refuses
//     (esp_adapter.c:71-110, :258-274).
//
// Every block carries a 16-byte header below its payload, which says which
// arena the block came from, so `free` needs no hint and a `realloc` knows what
// it copies. Payloads are 8-aligned, the heap's own granule: IDF's heaps
// promise 4. Each arena keeps a count of the bytes its heap spent on live
// blocks (read from the heap's own block header, so rounding and the header's
// own word are in it), the highest that count has been, and the allocations it
// refused; `radio_mem_report` prints them.

#ifndef RADIO_MEMORY_H
#define RADIO_MEMORY_H

#include <stddef.h>
#include <stdint.h>

// The bytes in front of every payload, and the alignment of a payload.
#define RADIO_BLOCK_HEADER 16u
#define RADIO_BLOCK_ALIGN 8u

typedef enum {
    RADIO_ARENA_INTERNAL = 0,
    RADIO_ARENA_FRAMES = 1,
} radio_arena;

struct radio_arena_stats {
    // The most the arena can hold: the arena's size, or the pool's free bytes
    // when the frames heap was adopted (0 for a process with no pool).
    uint32_t capacity;
    // Bytes the heap spent on live blocks, and the most that has been.
    uint32_t used;
    uint32_t peak;
    // Live blocks, and the most there have been.
    uint32_t blocks;
    uint32_t peak_blocks;
    // Allocations the arena could not serve, whether or not the other arena
    // then did, and the calls that answered NULL after trying it last.
    uint32_t refused;
    uint32_t failed;
    // Frames only: the bytes the heap's region holds, why it last refused to
    // grow and, for a quota refusal, the `QuotaKind` (see `sys.h`).
    uint32_t grown;
    uint32_t refusal;
    uint32_t quota;
    // Blocks the arena has served, and the bytes they were asked for; and of
    // those the blocks of `RADIO_BUFFER_SIZE` bytes or more, the size of a
    // frame buffer, with their bytes: what the libraries' RX and TX buffers
    // are among.
    // The lowest address a block of the arena began at and the end of the
    // highest, or 0 and 0 before it served one.
    uintptr_t lowest;
    uintptr_t highest;
    uint32_t taken;
    uint32_t taken_bytes;
    uint32_t buffers;
    uint32_t buffer_bytes;
};

// The range a block of `which` must lie in: a block the heap returns outside it
// stops the radio, naming the entry it was returned to and the address. The
// internal arena's is the process's region (the linker's `SOS_REGION_BASE` and
// `_LEN`, on the part), so a pointer into another process's memory is told at
// the allocation and not at the fault it makes later; `0, 0` is no check. A
// call sets the one arena's range and leaves the other's as it was.
void radio_mem_set_range(radio_arena which, uintptr_t low, uintptr_t high);

// Whether `which` has a range its blocks are held to (the internal arena's
// default on the part, or what `radio_mem_set_range` gave).
int radio_mem_range_on(radio_arena which);

// The smallest payload `buffers` counts: IDF's `WIFI_MGMT_BUF`/RX buffer
// payload is 1600 bytes, a TX buffer's a little more, so a block of this size
// or more is one of the libraries' frame buffers or something as large.
#define RADIO_BUFFER_SIZE 1500u

// Internal only. `radio_alloc` zeroes what it returns; none of them answers a
// block for a size of 0, as `heap_caps_malloc` does not, and a call whose
// product overflows answers NULL.
void *radio_alloc(uintptr_t size);
void *radio_malloc_internal(uintptr_t size);
void *radio_calloc_internal(uintptr_t count, uintptr_t size);
void *radio_realloc_internal(void *block, uintptr_t size);

// The frames heap first, then the internal arena.
void *radio_malloc_frames(uintptr_t size);
void *radio_calloc_frames(uintptr_t count, uintptr_t size);
void *radio_realloc_frames(void *block, uintptr_t size);

// `count * size` into `*out`: 1, or 0 and `*out` left when it fits no block.
int radio_product_fits(uintptr_t count, uintptr_t size, uintptr_t *out);

// Give a block back to the arena it came from. NULL does nothing. A pointer
// that is not a block of the adapter's, or one already freed, stops the
// radio: the ring says which.
void radio_free(void *block);

// The arena a live block came from.
radio_arena radio_block_arena(const void *block);
// The payload bytes a live block was asked for.
uintptr_t radio_block_size(const void *block);

// A snapshot of one arena's counters.
void radio_mem_stats(radio_arena which, struct radio_arena_stats *out);

// The internal arena's bytes not accounted to a block: an upper bound on what
// an allocation can still get, since the heap's own tables are not counted.
uint32_t radio_mem_free_internal(void);

// Append one line per arena to the log ring: live bytes, high-water mark and
// capacity, blocks, refusals and failures, and for the frames heap its size
// and why it last refused to grow.
void radio_mem_report(void);

#endif
