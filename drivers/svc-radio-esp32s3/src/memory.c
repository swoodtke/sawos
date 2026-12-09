// The adapter's two arenas (`memory.h`): the process's own heap and the frames
// heap over the declaration's pool, each block headed by its arena and size,
// each arena counting its live bytes and the most they have been.

#include <stddef.h>
#include <stdint.h>

#include "format.h"
#include "memory.h"
#include "radio.h"
#include "rtos.h"
#include "sys.h"

// A block's tag, in the top byte of its mark.
#define TAG_INTERNAL 1u
#define TAG_FRAMES 2u
#define TAG_FREED 0xffu

// Sits `RADIO_BLOCK_HEADER` bytes below the payload. The heap keeps its
// free-list links in the first two words of a block it holds free, and this
// header is the start of the heap's block, so the words that are the
// adapter's are the last two: `size`, and `mark`, the tag over a check of the
// size and tag, which fails for a pointer that never was a block or a header
// overwritten from the block below, and keeps its tag after the block is
// freed, so a second free finds it.
struct block {
    uint32_t heap_links[2];
    uint32_t size;
    uint32_t mark;
};

_Static_assert(sizeof(struct block) == RADIO_BLOCK_HEADER,
               "a block's header is RADIO_BLOCK_HEADER bytes");
_Static_assert(sizeof(uintptr_t) == 4,
               "the header's live words are the last two of four");

static uint32_t mark_of(uint32_t size, uint32_t tag) {
    // The salt keeps an all-zero header, which memory is full of, from being
    // a block's.
    uint32_t check = ((size * 0x9e3779b1u) >> 8) ^ (tag * 0x00123457u) ^
                     0x005a5a5au;
    return (tag << 24) | (check & 0x00ffffffu);
}

static uint32_t tag_of(const struct block *block) {
    return block->mark >> 24;
}

// What the section guards: the counters, and whether each arena's first
// failure has been told.
static struct radio_arena_stats counters[2];
static uint8_t failure_told[2];

static const char *const arena_name[2] = {"internal", "frames"};

// Where the heaps' blocks may be (`radio_mem_set_range`). On the part the
// internal arena is the process's region, whose bounds the process script
// gives.
#if defined(__XTENSA__)
extern char SOS_REGION_BASE[];
extern char SOS_REGION_LEN[];
static uintptr_t range_low[2] = {0, 0};
static uintptr_t range_high[2] = {0, 0};
#else
static uintptr_t range_low[2];
static uintptr_t range_high[2];
#endif
// Each arena's range is its own once it is set: one call leaves the other
// arena's default as it was.
static int range_set[2];

void radio_mem_set_range(radio_arena which, uintptr_t low, uintptr_t high) {
    range_low[which] = low;
    range_high[which] = high;
    range_set[which] = 1;
}

#if defined(__XTENSA__)
static void range_defaults(void) {
    if (!range_set[RADIO_ARENA_INTERNAL]) {
        range_set[RADIO_ARENA_INTERNAL] = 1;
        range_low[RADIO_ARENA_INTERNAL] = (uintptr_t)SOS_REGION_BASE;
        range_high[RADIO_ARENA_INTERNAL] =
            (uintptr_t)SOS_REGION_BASE + (uintptr_t)SOS_REGION_LEN;
    }
}
#else
static void range_defaults(void) {
}
#endif

int radio_mem_range_on(radio_arena which) {
    range_defaults();
    return range_high[which] != 0;
}

// A block outside the range stops the radio with the entry it was returned to,
// the address and the range.
static void check_range(radio_arena which, uintptr_t raw, uintptr_t total) {
    range_defaults();
    if (range_high[which] == 0 ||
        (raw >= range_low[which] && raw + total <= range_high[which])) {
        return;
    }
    static char why[160];
    radio_snprintf(why, sizeof why,
                   "radio: a block of %u bytes at 0x%x, returned to %s, is "
                   "outside the %s arena (0x%x to 0x%x)",
                   (uint32_t)total, (uint32_t)raw, radio_current_entry(),
                   arena_name[which], (uint32_t)range_low[which],
                   (uint32_t)range_high[which]);
    radio_stop(why);
}

// A size whose block (payload and header) is still a size the arenas' word can
// hold.
#define SIZE_LIMIT (0x7fffffffu - RADIO_BLOCK_HEADER)

// What the heap spent on a live block, as the heap says: the word below a
// payload holds the block's whole size, its own header, rounding and any
// remainder too small to stand alone included, with two flag bits under it
// (`rt/common/src/heap.saw`, `FLAGS`). The counters are in these bytes, so the
// peak is what the arena was really asked to hold.
static uint32_t spent(const void *raw) {
    return ((const uint32_t *)raw)[-1] & ~3u;
}

static void charge(radio_arena which, uint32_t bytes) {
    radio_cs_enter();
    struct radio_arena_stats *a = &counters[which];
    a->used = a->used + bytes;
    a->blocks = a->blocks + 1;
    if (a->used > a->peak) {
        a->peak = a->used;
    }
    if (a->blocks > a->peak_blocks) {
        a->peak_blocks = a->blocks;
    }
    radio_cs_leave();
}

static void discharge(radio_arena which, uint32_t bytes) {
    radio_cs_enter();
    struct radio_arena_stats *a = &counters[which];
    a->used = a->used - bytes;
    a->blocks = a->blocks - 1;
    radio_cs_leave();
}

static void note_refusal(radio_arena which) {
    radio_cs_enter();
    counters[which].refused = counters[which].refused + 1;
    radio_cs_leave();
}

// A call that found no block anywhere: counted against the arena it tried last,
// and told to the ring the first time that arena has failed.
static void note_failure(radio_arena which, uintptr_t size) {
    radio_cs_enter();
    counters[which].failed = counters[which].failed + 1;
    uint8_t first = failure_told[which] == 0;
    failure_told[which] = 1;
    uint32_t peak = counters[which].peak;
    radio_cs_leave();
    if (first) {
        radio_logf("radio: allocation of %u bytes failed in the %s arena "
                   "(peak %u bytes)",
                   (uint32_t)size, arena_name[which], peak);
    }
}

// A block of `size` payload bytes from `which`, with its header written and
// charged, or NULL. A refusal is counted here.
static void *take(radio_arena which, uintptr_t size) {
    if (size > SIZE_LIMIT) {
        note_refusal(which);
        return NULL;
    }
    uintptr_t total = size + RADIO_BLOCK_HEADER;
    uintptr_t raw;
    uint32_t tag;
    // The heap's own granule, 8, which gives every block it serves; a larger
    // alignment would make it split a gap off the front of about half of them.
    if (which == RADIO_ARENA_FRAMES) {
        raw = radio_pool_alloc(total, RADIO_BLOCK_ALIGN);
        tag = TAG_FRAMES;
    } else {
        raw = (uintptr_t)__saw_rt_alloc(total, RADIO_BLOCK_ALIGN);
        tag = TAG_INTERNAL;
    }
    if (raw == 0) {
        note_refusal(which);
        return NULL;
    }
    check_range(which, raw, total);
    struct block *block = (struct block *)raw;
    block->size = (uint32_t)size;
    block->mark = mark_of((uint32_t)size, tag);
    charge(which, spent((const void *)raw));
    radio_cs_enter();
    if (counters[which].lowest == 0 || raw < counters[which].lowest) {
        counters[which].lowest = raw;
    }
    if (raw + total > counters[which].highest) {
        counters[which].highest = raw + total;
    }
    counters[which].taken = counters[which].taken + 1;
    counters[which].taken_bytes = counters[which].taken_bytes + (uint32_t)size;
    if (size >= RADIO_BUFFER_SIZE) {
        counters[which].buffers = counters[which].buffers + 1;
        counters[which].buffer_bytes =
            counters[which].buffer_bytes + (uint32_t)size;
    }
    radio_cs_leave();
    return (uint8_t *)block + RADIO_BLOCK_HEADER;
}

// The header of a live block. A pointer the adapter did not allocate, a header
// that fails its check and a block freed already stop the radio.
static struct block *header_of(const void *payload) {
    struct block *block =
        (struct block *)((uint8_t *)payload - RADIO_BLOCK_HEADER);
    uint32_t tag = tag_of(block);
    if (block->mark != mark_of(block->size, tag)) {
        radio_logf("radio: block %x is not one the adapter allocated (in %s)",
                   (uint32_t)(uintptr_t)payload, radio_current_entry());
        radio_stop("radio: a free or realloc of a block the adapter did not "
                   "allocate");
    }
    if (tag == TAG_FREED) {
        radio_logf("radio: block %x was freed already (in %s)",
                   (uint32_t)(uintptr_t)payload, radio_current_entry());
        radio_stop("radio: a free or realloc of a block already freed");
    }
    if (tag != TAG_INTERNAL && tag != TAG_FRAMES) {
        radio_stop("radio: a block with an arena the adapter does not have");
    }
    return block;
}

static radio_arena arena_of(const struct block *block) {
    return tag_of(block) == TAG_FRAMES ? RADIO_ARENA_FRAMES
                                       : RADIO_ARENA_INTERNAL;
}

// `size` bytes from `first` and then, if it refuses, from `second`; a call
// that finds none is told once per arena.
static void *take_in_order(radio_arena first, radio_arena second, int fallback,
                           uintptr_t size) {
    if (size == 0) {
        return NULL;
    }
    void *block = take(first, size);
    if (block == NULL && fallback) {
        block = take(second, size);
        first = second;
    }
    if (block == NULL) {
        note_failure(first, size);
    }
    return block;
}

static void *take_internal(uintptr_t size) {
    return take_in_order(RADIO_ARENA_INTERNAL, RADIO_ARENA_INTERNAL, 0, size);
}

static void *take_frames_first(uintptr_t size) {
    return take_in_order(RADIO_ARENA_FRAMES, RADIO_ARENA_INTERNAL, 1, size);
}

static void zero(void *block, uintptr_t size) {
    uint8_t *bytes = block;
    for (uintptr_t i = 0; i < size; i = i + 1) {
        bytes[i] = 0;
    }
}

static void copy(void *to, const void *from, uintptr_t size) {
    uint8_t *d = to;
    const uint8_t *s = from;
    for (uintptr_t i = 0; i < size; i = i + 1) {
        d[i] = s[i];
    }
}

// `count * size`, or 0 with `*overflow` set when the product does not fit.
static uintptr_t product(uintptr_t count, uintptr_t size, int *overflow) {
    *overflow = 0;
    if (count != 0 && size > SIZE_LIMIT / count) {
        *overflow = 1;
        return 0;
    }
    return count * size;
}

int radio_product_fits(uintptr_t count, uintptr_t size, uintptr_t *out) {
    int overflow;
    uintptr_t total = product(count, size, &overflow);
    if (!overflow) {
        *out = total;
    }
    return !overflow;
}

static void *calloc_with(void *(*take_fn)(uintptr_t), radio_arena tried_last,
                         uintptr_t count, uintptr_t size) {
    int overflow;
    uintptr_t total = product(count, size, &overflow);
    if (overflow) {
        note_refusal(tried_last);
        note_failure(tried_last, SIZE_LIMIT);
        return NULL;
    }
    void *block = take_fn(total);
    if (block != NULL) {
        zero(block, total);
    }
    return block;
}

// `realloc` over `take_fn`: a block that is still the right arena and does not
// grow is kept where it is, with its size noted; any other is a new block, the
// old payload copied across and the old block freed. `internal_only` is the
// call's rule for which arenas a block may stay in.
static void *realloc_with(void *(*take_fn)(uintptr_t), int internal_only,
                          void *payload, uintptr_t size) {
    if (payload == NULL) {
        return take_fn(size);
    }
    struct block *old = header_of(payload);
    if (size == 0) {
        radio_free(payload);
        return NULL;
    }
    radio_arena home = arena_of(old);
    int acceptable = !internal_only || home == RADIO_ARENA_INTERNAL;
    if (acceptable && size <= old->size) {
        uint32_t shrunk = old->size - (uint32_t)size;
        old->size = (uint32_t)size;
        old->mark = mark_of(old->size, tag_of(old));
        // The heap's block is the size it was: nothing is given back.
        (void)shrunk;
        return payload;
    }
    void *fresh = take_fn(size);
    if (fresh == NULL) {
        return NULL;
    }
    uintptr_t keep = old->size < size ? old->size : size;
    copy(fresh, payload, keep);
    radio_free(payload);
    return fresh;
}

void *radio_malloc_internal(uintptr_t size) {
    return take_internal(size);
}

void *radio_calloc_internal(uintptr_t count, uintptr_t size) {
    return calloc_with(take_internal, RADIO_ARENA_INTERNAL, count, size);
}

void *radio_alloc(uintptr_t size) {
    return radio_calloc_internal(1, size);
}

void *radio_realloc_internal(void *block, uintptr_t size) {
    return realloc_with(take_internal, 1, block, size);
}

void *radio_malloc_frames(uintptr_t size) {
    return take_frames_first(size);
}

void *radio_calloc_frames(uintptr_t count, uintptr_t size) {
    return calloc_with(take_frames_first, RADIO_ARENA_INTERNAL, count, size);
}

void *radio_realloc_frames(void *block, uintptr_t size) {
    return realloc_with(take_frames_first, 0, block, size);
}

void radio_free(void *payload) {
    if (payload == NULL) {
        return;
    }
    struct block *block = header_of(payload);
    radio_arena which = arena_of(block);
    uint32_t total = spent(block);
    block->mark = mark_of(block->size, TAG_FREED);
    discharge(which, total);
    if (which == RADIO_ARENA_FRAMES) {
        radio_pool_free((uintptr_t)block);
    } else {
        __saw_rt_dealloc(block, 0, 0);
    }
}

radio_arena radio_block_arena(const void *payload) {
    return arena_of(header_of(payload));
}

uintptr_t radio_block_size(const void *payload) {
    return header_of(payload)->size;
}

void radio_mem_stats(radio_arena which, struct radio_arena_stats *out) {
    radio_cs_enter();
    *out = counters[which];
    radio_cs_leave();
    if (which == RADIO_ARENA_FRAMES) {
        uintptr_t state[4];
        radio_pool_state(state);
        out->grown = (uint32_t)state[0];
        out->capacity = (uint32_t)state[1];
        out->refusal = (uint32_t)state[2];
        out->quota = (uint32_t)state[3];
    } else {
        out->capacity = (uint32_t)sos_arena_size();
    }
}

uint32_t radio_mem_free_internal(void) {
    struct radio_arena_stats stats;
    radio_mem_stats(RADIO_ARENA_INTERNAL, &stats);
    return stats.capacity > stats.used ? stats.capacity - stats.used : 0;
}

static const char *const refusal_name[5] = {
    "never", "spent", "a quota", "no kernel room", "a right the ceilings took",
};

void radio_mem_report(void) {
    for (uint32_t i = 0; i < 2; i = i + 1) {
        struct radio_arena_stats s;
        radio_mem_stats((radio_arena)i, &s);
        radio_logf("radio: memory %s: used %u, peak %u of %u bytes; blocks "
                   "%u, peak %u; refused %u, failed %u",
                   arena_name[i], s.used, s.peak, s.capacity, s.blocks,
                   s.peak_blocks, s.refused, s.failed);
        radio_logf("radio: memory %s: blocks served from %x to %x", arena_name[i],
                   (uint32_t)s.lowest, (uint32_t)s.highest);
        if (i == RADIO_ARENA_FRAMES) {
            radio_logf("radio: memory frames heap: region %u bytes, last "
                       "refusal to grow: %s",
                       s.grown,
                       s.refusal < 5 ? refusal_name[s.refusal] : "unknown");
        }
    }
}
