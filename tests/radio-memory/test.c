// The radio adapter's memory, NVS, random, MAC, ROM putc and country entries,
// driven the way the libraries drive them: through the entries of the three
// adapter tables, each called by the signature the library calls it by.
//
// A child of the stock root, with the radio's two arenas: a 32 KiB built-in
// heap (the runtime's arena) and a frames heap over a 32 KiB pool the image
// places (`process.toml`). Every group prints `SOS radiomem: GROUP: ok`, or
// each check it failed and the number. Nothing here reads the clock: a draw
// that waits for a seed waits for the source's script, and every other check
// is a state, a count or a byte.
//
// The scenarios past 0 each end the radio on purpose, and the stop hook writes
// the ring first, so the transcript says why the process ended.

#include <stddef.h>
#include <stdint.h>

#include "../../drivers/svc-radio-esp32s3/src/tables.c"
#include "../../drivers/svc-radio-esp32s3/src/platform.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"

uintptr_t sos_arena_base(void);

// ---- Reporting ------------------------------------------------------------

static uint32_t length(const char *s) {
    uint32_t n = 0;
    while (s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

static void out(const char *s) {
    sos_rt_write(s, length(s));
}

static void out_number(uint32_t v) {
    char digits[10];
    uint32_t n = 0;
    do {
        digits[n] = (char)('0' + v % 10);
        n = n + 1;
        v = v / 10;
    } while (v != 0);
    char text[10];
    for (uint32_t i = 0; i < n; i = i + 1) {
        text[i] = digits[n - 1 - i];
    }
    sos_rt_write(text, n);
}

static uint32_t failed;

static void check(const char *what, int holds) {
    if (!holds) {
        failed = failed + 1;
        out("SOS radiomem: FAIL ");
        out(what);
        out("\n");
    }
}

static uint32_t total_failed;

// End a group: its line says ok, or how many checks of it failed.
static void end_group(const char *name) {
    out("SOS radiomem: ");
    out(name);
    if (failed == 0) {
        out(": ok\n");
    } else {
        out(": ");
        out_number(failed);
        out(" failed\n");
    }
    total_failed = total_failed + failed;
    failed = 0;
}

// ---- The tables, called by the libraries' signatures ----------------------

#define WIFI_FN(ret, name, member, params, args) \
    static ret name params { \
        return ((ret(*) params)g_wifi_osi_funcs.member) args; \
    }
#define WIFI_VOID(name, member, params, args) \
    static void name params { \
        ((void (*) params)g_wifi_osi_funcs.member) args; \
    }
#define COEX_FN(ret, name, member, params, args) \
    static ret name params { \
        return ((ret(*) params)g_coex_adapter_funcs.member) args; \
    }
#define COEX_VOID(name, member, params, args) \
    static void name params { \
        ((void (*) params)g_coex_adapter_funcs.member) args; \
    }
#define BT_FN(ret, name, member, params, args) \
    static ret name params { \
        return ((ret(*) params)g_bt_osi_funcs.member) args; \
    }
#define BT_VOID(name, member, params, args) \
    static void name params { \
        ((void (*) params)g_bt_osi_funcs.member) args; \
    }

WIFI_FN(void *, w_malloc, _malloc, (size_t n), (n))
WIFI_VOID(w_free, _free, (void *p), (p))
WIFI_FN(uint32_t, w_free_heap, _get_free_heap_size, (void), ())
WIFI_FN(void *, w_malloc_internal, _malloc_internal, (size_t n), (n))
WIFI_FN(void *, w_realloc_internal, _realloc_internal, (void *p, size_t n),
        (p, n))
WIFI_FN(void *, w_calloc_internal, _calloc_internal, (size_t c, size_t n),
        (c, n))
WIFI_FN(void *, w_zalloc_internal, _zalloc_internal, (size_t n), (n))
WIFI_FN(void *, w_wifi_malloc, _wifi_malloc, (size_t n), (n))
WIFI_FN(void *, w_wifi_realloc, _wifi_realloc, (void *p, size_t n), (p, n))
WIFI_FN(void *, w_wifi_calloc, _wifi_calloc, (size_t c, size_t n), (c, n))
WIFI_FN(void *, w_wifi_zalloc, _wifi_zalloc, (size_t n), (n))
WIFI_FN(void *, w_spin_create, _spin_lock_create, (void), ())
WIFI_VOID(w_spin_delete, _spin_lock_delete, (void *l), (l))
WIFI_FN(void *, w_queue_create, _queue_create, (uint32_t l, uint32_t i),
        (l, i))
WIFI_VOID(w_queue_delete, _queue_delete, (void *q), (q))
WIFI_FN(int32_t, w_queue_send, _queue_send, (void *q, void *i, uint32_t t),
        (q, i, t))
WIFI_FN(int32_t, w_queue_recv, _queue_recv, (void *q, void *i, uint32_t t),
        (q, i, t))
WIFI_FN(void *, w_create_queue, _wifi_create_queue, (int32_t l, int32_t i),
        (l, i))
WIFI_VOID(w_delete_queue, _wifi_delete_queue, (void *q), (q))

WIFI_FN(int, n_open, _nvs_open,
        (const char *name, unsigned int mode, uint32_t *handle),
        (name, mode, handle))
WIFI_VOID(n_close, _nvs_close, (uint32_t h), (h))
WIFI_FN(int, n_commit, _nvs_commit, (uint32_t h), (h))
WIFI_FN(int, n_set_i8, _nvs_set_i8, (uint32_t h, const char *k, int8_t v),
        (h, k, v))
WIFI_FN(int, n_get_i8, _nvs_get_i8, (uint32_t h, const char *k, int8_t *v),
        (h, k, v))
WIFI_FN(int, n_set_u8, _nvs_set_u8, (uint32_t h, const char *k, uint8_t v),
        (h, k, v))
WIFI_FN(int, n_get_u8, _nvs_get_u8, (uint32_t h, const char *k, uint8_t *v),
        (h, k, v))
WIFI_FN(int, n_set_u16, _nvs_set_u16, (uint32_t h, const char *k, uint16_t v),
        (h, k, v))
WIFI_FN(int, n_get_u16, _nvs_get_u16, (uint32_t h, const char *k, uint16_t *v),
        (h, k, v))
WIFI_FN(int, n_set_blob, _nvs_set_blob,
        (uint32_t h, const char *k, const void *v, size_t n), (h, k, v, n))
WIFI_FN(int, n_get_blob, _nvs_get_blob,
        (uint32_t h, const char *k, void *v, size_t *n), (h, k, v, n))
WIFI_FN(int, n_erase, _nvs_erase_key, (uint32_t h, const char *k), (h, k))

WIFI_FN(int, w_get_random, _get_random, (uint8_t *b, size_t n), (b, n))
WIFI_FN(unsigned long, w_random, _random, (void), ())
WIFI_FN(uint32_t, w_rand, _rand, (void), ())
WIFI_FN(int, w_read_mac, _read_mac, (uint8_t *m, unsigned int t), (m, t))

COEX_FN(void *, c_malloc_internal, _malloc_internal, (size_t n), (n))
COEX_VOID(c_free, _free, (void *p), (p))

BT_FN(void *, b_malloc, _malloc, (size_t n), (n))
BT_FN(void *, b_malloc_internal, _malloc_internal, (size_t n), (n))
BT_VOID(b_free, _free, (void *p), (p))
BT_FN(int, b_read_mac, _read_efuse_mac, (uint8_t *m), (m))
BT_VOID(b_srand, _srand, (unsigned int s), (s))
BT_FN(int, b_rand, _rand, (void), ())
BT_FN(void *, b_queue_create, _queue_create, (uint32_t l, uint32_t i), (l, i))
BT_VOID(b_queue_delete, _queue_delete, (void *q), (q))

// ---- Helpers --------------------------------------------------------------

static int contains(const char *text, const char *needle) {
    for (uint32_t i = 0; text[i] != '\0'; i = i + 1) {
        uint32_t j = 0;
        while (needle[j] != '\0' && text[i + j] == needle[j]) {
            j = j + 1;
        }
        if (needle[j] == '\0') {
            return 1;
        }
    }
    return 0;
}

static uint32_t count(const char *text, const char *needle) {
    uint32_t n = 0;
    for (uint32_t i = 0; text[i] != '\0'; i = i + 1) {
        uint32_t j = 0;
        while (needle[j] != '\0' && text[i + j] == needle[j]) {
            j = j + 1;
        }
        if (needle[j] == '\0') {
            n = n + 1;
        }
    }
    return n;
}

static int same(const char *a, const char *b) {
    uint32_t i = 0;
    while (a[i] != '\0' && a[i] == b[i]) {
        i = i + 1;
    }
    return a[i] == b[i];
}

// The ring's contents as a string, emptying it.
static char ring_text[2048];

static void take_ring(void) {
    uint32_t n = 0;
    for (;;) {
        uint32_t got = radio_log_read(ring_text + n,
                                      (uint32_t)sizeof ring_text - 1 - n);
        if (got == 0) {
            break;
        }
        n = n + got;
    }
    ring_text[n] = '\0';
}

// `text` with `suffix` after it, and a number after that: `append(buf, "a ",
// 5)` is `a 5`.
static char *append(char *to, const char *text) {
    while (*text != '\0') {
        *to = *text;
        to = to + 1;
        text = text + 1;
    }
    *to = '\0';
    return to;
}

static char *append_number(char *to, uint32_t v) {
    char digits[10];
    uint32_t n = 0;
    do {
        digits[n] = (char)('0' + v % 10);
        n = n + 1;
        v = v / 10;
    } while (v != 0);
    for (uint32_t i = 0; i < n; i = i + 1) {
        to[i] = digits[n - 1 - i];
    }
    to[n] = '\0';
    return to + n;
}

static int in_arena(const void *p) {
    uintptr_t at = (uintptr_t)p;
    uintptr_t base = sos_arena_base();
    return at >= base && at - base < sos_arena_size();
}

static int aligned(const void *p) {
    return ((uintptr_t)p & 7u) == 0;
}

// What the heap spends on a block of `size` payload bytes: the header and the
// payload and the heap's own word, rounded to its granule of 8, at least 16.
static uint32_t heap_cost(uint32_t size) {
    uint32_t need = (size + RADIO_BLOCK_HEADER + 4 + 7) & ~7u;
    return need < 16 ? 16 : need;
}

static int bytes_equal(const void *a, const void *b, uint32_t n) {
    const uint8_t *x = a;
    const uint8_t *y = b;
    for (uint32_t i = 0; i < n; i = i + 1) {
        if (x[i] != y[i]) {
            return 0;
        }
    }
    return 1;
}

static int zeroed(const void *p, uint32_t n) {
    const uint8_t *b = p;
    for (uint32_t i = 0; i < n; i = i + 1) {
        if (b[i] != 0) {
            return 0;
        }
    }
    return 1;
}

static void fill(void *p, uint8_t value, uint32_t n) {
    uint8_t *b = p;
    for (uint32_t i = 0; i < n; i = i + 1) {
        b[i] = value;
    }
}

// Bytes `p[0..n)` are `value + index`.
static void pattern(void *p, uint8_t value, uint32_t n) {
    uint8_t *b = p;
    for (uint32_t i = 0; i < n; i = i + 1) {
        b[i] = (uint8_t)(value + i);
    }
}

static int pattern_holds(const void *p, uint8_t value, uint32_t n) {
    const uint8_t *b = p;
    for (uint32_t i = 0; i < n; i = i + 1) {
        if (b[i] != (uint8_t)(value + i)) {
            return 0;
        }
    }
    return 1;
}

static struct radio_arena_stats internal_stats(void) {
    struct radio_arena_stats s;
    radio_mem_stats(RADIO_ARENA_INTERNAL, &s);
    return s;
}

static struct radio_arena_stats frames_stats(void) {
    struct radio_arena_stats s;
    radio_mem_stats(RADIO_ARENA_FRAMES, &s);
    return s;
}

// ---- Memory: which arena, and what each call answers ----------------------

// The range the board's image places the frames heap's pool in, or 0 for a
// board that says none (`radioboard`).
static uintptr_t frames_base;
static uintptr_t frames_len;

static int in_frames_range(const void *p) {
    uintptr_t at = (uintptr_t)p;
    return at >= frames_base && at - frames_base < frames_len;
}

static void memory_routing(void) {
    struct radio_arena_stats i0 = internal_stats();
    struct radio_arena_stats f0 = frames_stats();
    check("memory: the frames heap was adopted over its pool",
          f0.capacity != 0);

    // The internal entries take the process's own arena.
    void *plain = w_malloc(100);
    void *internal = w_malloc_internal(100);
    void *coex = c_malloc_internal(100);
    void *bt = b_malloc(100);
    void *bt_internal = b_malloc_internal(100);
    check("memory: malloc and the internal entries are in the arena",
          in_arena(plain) && in_arena(internal) && in_arena(coex) &&
              in_arena(bt) && in_arena(bt_internal));
    check("memory: and their blocks say internal",
          radio_block_arena(plain) == RADIO_ARENA_INTERNAL &&
              radio_block_arena(internal) == RADIO_ARENA_INTERNAL &&
              radio_block_arena(coex) == RADIO_ARENA_INTERNAL &&
              radio_block_arena(bt) == RADIO_ARENA_INTERNAL &&
              radio_block_arena(bt_internal) == RADIO_ARENA_INTERNAL);
    check("memory: payloads are 8-aligned",
          aligned(plain) && aligned(internal) && aligned(coex) && aligned(bt));
    check("memory: a block knows the size it was asked for",
          radio_block_size(plain) == 100);

    // The Wi-Fi family takes the frames heap first.
    void *frames = w_wifi_malloc(100);
    check("memory: wifi_malloc is in the frames heap, not the arena",
          frames != NULL && !in_arena(frames) &&
              radio_block_arena(frames) == RADIO_ARENA_FRAMES);
    check("memory: and is 8-aligned", aligned(frames));
    check("memory: and is in the range the image placed the pool in",
          frames_len == 0 || in_frames_range(frames));
    check("memory: and an internal block is not",
          frames_len == 0 || !in_frames_range(plain));

    // Each answers zeroed memory where its name says calloc or zalloc.
    void *dirty = w_malloc_internal(64);
    fill(dirty, 0xA5, 64);
    w_free(dirty);
    void *calloced = w_calloc_internal(8, 8);
    check("memory: calloc_internal is zeroed over what was freed",
          calloced != NULL && zeroed(calloced, 64));
    fill(calloced, 0xA5, 64);
    w_free(calloced);
    calloced = NULL;
    void *zalloced = w_zalloc_internal(64);
    check("memory: zalloc_internal is zeroed",
          zalloced != NULL && zeroed(zalloced, 64));
    void *frames_dirty = w_wifi_malloc(64);
    fill(frames_dirty, 0xA5, 64);
    w_free(frames_dirty);
    void *frames_calloc = w_wifi_calloc(8, 8);
    check("memory: wifi_calloc is zeroed over what was freed",
          frames_calloc != NULL && zeroed(frames_calloc, 64));
    fill(frames_calloc, 0xA5, 64);
    w_free(frames_calloc);
    frames_calloc = w_wifi_calloc(8, 8);
    fill(frames_calloc, 0xA5, 64);
    w_free(frames_calloc);
    void *frames_zalloc = w_wifi_zalloc(64);
    frames_calloc = w_wifi_calloc(8, 8);
    check("memory: wifi_calloc and wifi_zalloc are zeroed, in the frames heap",
          frames_calloc != NULL && zeroed(frames_calloc, 64) &&
              frames_zalloc != NULL && zeroed(frames_zalloc, 64) &&
              radio_block_arena(frames_calloc) == RADIO_ARENA_FRAMES &&
              radio_block_arena(frames_zalloc) == RADIO_ARENA_FRAMES);

    // A request for nothing answers nothing and is no failure.
    struct radio_arena_stats i1 = internal_stats();
    check("memory: a block of 0 bytes is NULL",
          w_malloc_internal(0) == NULL && w_wifi_malloc(0) == NULL);
    check("memory: and not counted a failure",
          internal_stats().failed == i1.failed);

    // One `free` for every entry that takes memory, whichever arena it is in.
    w_free(NULL);
    w_free(plain);
    w_free(internal);
    c_free(coex);
    b_free(bt);
    b_free(bt_internal);
    w_free(frames);
    w_free(calloced);
    w_free(zalloced);
    w_free(frames_calloc);
    w_free(frames_zalloc);
    struct radio_arena_stats i3 = internal_stats();
    struct radio_arena_stats f3 = frames_stats();
    check("memory: everything freed gives the arenas back their bytes",
          i3.used == i0.used && i3.blocks == i0.blocks &&
              f3.used == f0.used && f3.blocks == f0.blocks);

    // The spin lock and the queues.
    void *spin = w_spin_create();
    check("memory: a spin lock is internal",
          spin != NULL && radio_block_arena(spin) == RADIO_ARENA_INTERNAL);
    w_spin_delete(spin);

    void *queue = w_queue_create(4, 8);
    check("memory: the Wi-Fi queue is in the frames heap",
          queue != NULL && radio_block_arena(queue) == RADIO_ARENA_FRAMES);
    uint64_t sent = 0x1122334455667788ull;
    uint64_t got = 0;
    check("memory: and a queue in it still queues",
          w_queue_send(queue, &sent, 0) == 1 &&
              w_queue_recv(queue, &got, 0) == 1 && got == sent);
    w_queue_delete(queue);
    check("memory: a queue whose storage size wraps a word is refused",
          w_queue_create(0x20000001u, 8) == NULL &&
              b_queue_create(0x20000001u, 8) == NULL);
    void *wrapper = w_create_queue(4, 8);
    check("memory: the queue the Wi-Fi library asks for by name is internal",
          wrapper != NULL &&
              radio_block_arena(wrapper) == RADIO_ARENA_INTERNAL &&
              radio_block_arena(*(void **)wrapper) == RADIO_ARENA_INTERNAL);
    w_delete_queue(wrapper);
    void *bt_queue = b_queue_create(4, 8);
    check("memory: the BLE controller's queue is internal",
          bt_queue != NULL &&
              radio_block_arena(bt_queue) == RADIO_ARENA_INTERNAL);
    b_queue_delete(bt_queue);
    struct radio_arena_stats i4 = internal_stats();
    struct radio_arena_stats f4 = frames_stats();
    check("memory: the objects give their bytes back",
          i4.used == i0.used && f4.used == f0.used);
    end_group("memory routing");
}

static void memory_realloc(void) {
    struct radio_arena_stats i0 = internal_stats();
    struct radio_arena_stats f0 = frames_stats();

    void *p = w_realloc_internal(NULL, 32);
    check("realloc: of NULL is a malloc",
          p != NULL && in_arena(p) && radio_block_size(p) == 32);
    pattern(p, 7, 32);
    void *grown = w_realloc_internal(p, 200);
    check("realloc: growing keeps the bytes and the arena",
          grown != NULL && pattern_holds(grown, 7, 32) && in_arena(grown) &&
              radio_block_size(grown) == 200);
    struct radio_arena_stats i1 = internal_stats();
    void *shrunk = w_realloc_internal(grown, 50);
    struct radio_arena_stats i2 = internal_stats();
    check("realloc: shrinking stays where it is, and the heap keeps the block",
          shrunk == grown && radio_block_size(shrunk) == 50 &&
              i2.used == i1.used && i2.blocks == i1.blocks);
    check("realloc: the bytes that stayed are still there",
          pattern_holds(shrunk, 7, 32));
    check("realloc: to 0 frees and answers NULL",
          w_realloc_internal(shrunk, 0) == NULL &&
              internal_stats().used == i0.used);

    void *f = w_wifi_malloc(40);
    pattern(f, 3, 40);
    void *f2 = w_wifi_realloc(f, 400);
    check("realloc: a frames block grown by wifi_realloc stays in frames",
          f2 != NULL && radio_block_arena(f2) == RADIO_ARENA_FRAMES &&
              pattern_holds(f2, 3, 40));
    void *shrunk_frames = w_wifi_malloc(500);
    pattern(shrunk_frames, 9, 100);
    void *moved_in = w_realloc_internal(shrunk_frames, 100);
    check("realloc: realloc_internal moves a frames block into the arena even "
          "when it shrinks",
          moved_in != NULL && in_arena(moved_in) &&
              pattern_holds(moved_in, 9, 100));
    w_free(moved_in);
    void *to_internal = w_realloc_internal(f2, 600);
    check("realloc: realloc_internal moves a frames block into the arena",
          to_internal != NULL && in_arena(to_internal) &&
              radio_block_arena(to_internal) == RADIO_ARENA_INTERNAL &&
              pattern_holds(to_internal, 3, 40));
    check("realloc: and the frames heap has its bytes back",
          frames_stats().used == f0.used);
    void *to_frames = w_wifi_realloc(to_internal, 900);
    check("realloc: wifi_realloc moves a block that grows into the frames heap",
          to_frames != NULL &&
              radio_block_arena(to_frames) == RADIO_ARENA_FRAMES &&
              pattern_holds(to_frames, 3, 40));
    check("realloc: and the arena has its bytes back",
          internal_stats().used == i0.used);
    w_free(to_frames);
    check("realloc: freed, both arenas are as they began",
          internal_stats().used == i0.used && frames_stats().used == f0.used);
    end_group("realloc");
}

// ---- Memory: the high-water marks and the report --------------------------

static void memory_marks(void) {
    take_ring();
    struct radio_arena_stats i0 = internal_stats();
    struct radio_arena_stats f0 = frames_stats();

    void *a = w_malloc_internal(1000);
    void *b = w_malloc_internal(2000);
    struct radio_arena_stats i1 = internal_stats();
    check("marks: live bytes are what the heap spent on each block",
          i1.used == i0.used + heap_cost(1000) + heap_cost(2000) &&
              i1.blocks == i0.blocks + 2);
    uint32_t top = i0.used + heap_cost(1000) + heap_cost(2000);
    check("marks: the peak follows them up",
          i1.peak == (top > i0.peak ? top : i0.peak) &&
              i1.peak_blocks >= i0.blocks + 2);
    check("marks: the free query is what is not accounted",
          w_free_heap() == i1.capacity - i1.used);
    w_free(a);
    w_free(b);
    struct radio_arena_stats i2 = internal_stats();
    check("marks: the peak stays after the blocks go",
          i2.peak == i1.peak && i2.used == i0.used &&
              i2.blocks == i0.blocks);
    check("marks: and the free query follows",
          w_free_heap() == i2.capacity - i2.used);

    void *c = w_wifi_malloc(1500);
    void *d = w_wifi_malloc(3000);
    struct radio_arena_stats f1 = frames_stats();
    uint32_t f_top = f0.used + heap_cost(1500) + heap_cost(3000);
    check("marks: the frames heap counts the same way",
          f1.used == f_top && f1.peak == (f_top > f0.peak ? f_top : f0.peak));
    check("marks: its region grew to hold them, inside its pool",
          f1.grown >= f_top && f1.grown <= f1.capacity);
    w_free(c);
    w_free(d);
    check("marks: its peak stays too",
          frames_stats().peak == f1.peak && frames_stats().used == f0.used);

    // The span the arena's blocks have been served from.
    struct radio_arena_stats span = internal_stats();
    check("marks: the lowest and highest address a block was served at",
          span.lowest != 0 && span.highest > span.lowest);
    void *spanned = w_malloc_internal(100);
    check("marks: a block's address and its end are inside the span",
          (uintptr_t)spanned - RADIO_BLOCK_HEADER >= internal_stats().lowest &&
              (uintptr_t)spanned + 100 <= internal_stats().highest);
    w_free(spanned);
    // A range the arena lies in lets its blocks through, one that does not
    // hold them is for the stop's case.
    radio_mem_set_range(RADIO_ARENA_INTERNAL, internal_stats().lowest,
                        internal_stats().highest + 4096);
    void *inside = w_malloc_internal(8);
    check("marks: a block inside the range is served", inside != NULL);
    w_free(inside);
    radio_mem_set_range(RADIO_ARENA_INTERNAL, 0, 0);

    // What an arena has served, and how much of it is frame-buffer sized
    // (`RADIO_BUFFER_SIZE`), which the scan's report reads.
    check("marks: a frame buffer is 1500 bytes or more", RADIO_BUFFER_SIZE == 1500u);
    struct radio_arena_stats t0 = frames_stats();
    void *small_block = w_wifi_malloc(RADIO_BUFFER_SIZE - 1);
    void *edge_block = w_wifi_malloc(RADIO_BUFFER_SIZE);
    void *large_block = w_wifi_malloc(RADIO_BUFFER_SIZE + 600);
    struct radio_arena_stats t1 = frames_stats();
    check("marks: the blocks served and their bytes are counted",
          t1.taken == t0.taken + 3 &&
              t1.taken_bytes == t0.taken_bytes + RADIO_BUFFER_SIZE - 1 +
                                    RADIO_BUFFER_SIZE +
                                    RADIO_BUFFER_SIZE + 600);
    check("marks: a block of the buffer size or more is a buffer, one less is "
          "not", t1.buffers == t0.buffers + 2 &&
              t1.buffer_bytes == t0.buffer_bytes + RADIO_BUFFER_SIZE +
                                     RADIO_BUFFER_SIZE + 600);
    struct radio_arena_stats ti0 = internal_stats();
    void *internal_block = w_malloc_internal(RADIO_BUFFER_SIZE);
    check("marks: each arena counts its own",
          frames_stats().buffers == t1.buffers &&
              internal_stats().buffers == ti0.buffers + 1);
    w_free(internal_block);
    w_free(small_block);
    w_free(edge_block);
    w_free(large_block);
    check("marks: a block given back is still counted as served",
          frames_stats().taken == t1.taken &&
              frames_stats().buffers == t1.buffers);

    // The report names both arenas with the numbers the counters hold.
    struct radio_arena_stats i = internal_stats();
    struct radio_arena_stats f = frames_stats();
    take_ring();
    radio_mem_report();
    take_ring();
    char want[128];
    char *end = append(want, "radio: memory internal: used ");
    end = append_number(end, i.used);
    end = append(end, ", peak ");
    end = append_number(end, i.peak);
    end = append(end, " of ");
    end = append_number(end, i.capacity);
    end = append(end, " bytes; blocks ");
    end = append_number(end, i.blocks);
    check("report: the internal arena's line", contains(ring_text, want));
    end = append(want, "radio: memory frames: used ");
    end = append_number(end, f.used);
    end = append(end, ", peak ");
    end = append_number(end, f.peak);
    end = append(end, " of ");
    end = append_number(end, f.capacity);
    check("report: the frames heap's line", contains(ring_text, want));
    end = append(want, "radio: memory frames heap: region ");
    end = append_number(end, f.grown);
    check("report: and the heap's region", contains(ring_text, want));
    check("report: it has not refused to grow yet",
          contains(ring_text, "last refusal to grow: never"));
    end_group("high-water marks");
}

// ---- Memory: failure and exhaustion ---------------------------------------

#define MANY 160u

static void *taken[MANY];

static void memory_exhaustion(void) {
    take_ring();
    struct radio_arena_stats i0 = internal_stats();
    struct radio_arena_stats f0 = frames_stats();

    // Frames first, then the arena, until neither has a block.
    uint32_t n = 0;
    uint32_t first_internal = MANY;
    while (n < MANY) {
        void *p = w_wifi_malloc(1000);
        if (p == NULL) {
            break;
        }
        if (first_internal == MANY &&
            radio_block_arena(p) == RADIO_ARENA_INTERNAL) {
            first_internal = n;
        }
        taken[n] = p;
        n = n + 1;
    }
    check("exhaustion: both arenas run out", n < MANY);
    check("exhaustion: the frames heap served first, the arena after",
          first_internal > 0 && first_internal < n);
    struct radio_arena_stats i1 = internal_stats();
    struct radio_arena_stats f1 = frames_stats();
    check("exhaustion: the frames heap's refusals were counted, and served",
          f1.refused > f0.refused && f1.failed == f0.failed);
    check("exhaustion: the failed call is the arena's, once",
          i1.failed == i0.failed + 1);
    check("exhaustion: the frames heap says it is spent, not out of rows",
          f1.refusal == 1 && f1.grown > 0 && f1.grown <= f1.capacity);

    // A second failure is counted and not told again.
    check("exhaustion: asking again is NULL again",
          w_wifi_malloc(1000) == NULL && w_malloc_internal(1000) == NULL);
    struct radio_arena_stats i2 = internal_stats();
    check("exhaustion: both counted", i2.failed == i1.failed + 2);
    take_ring();
    check("exhaustion: the log told it once",
          count(ring_text, "failed in the internal arena") == 1);
    check("exhaustion: and said what was asked",
          contains(ring_text, "allocation of 1000 bytes failed"));
    check("exhaustion: the frames heap, which was served from the arena, "
          "told nothing",
          !contains(ring_text, "failed in the frames arena"));

    // The report names the refusal.
    radio_mem_report();
    take_ring();
    check("exhaustion: the report says why the heap stopped",
          contains(ring_text, "last refusal to grow: spent"));

    // A product that does not fit is NULL and a failure, not a wrapped size;
    // the arena has told its failure already, so it is counted and not told.
    struct radio_arena_stats i2b = internal_stats();
    check("exhaustion: a calloc whose product overflows is NULL, and counted",
          w_calloc_internal(0x10000, 0x10000) == NULL &&
              internal_stats().failed == i2b.failed + 1);
    take_ring();
    check("exhaustion: and not told a second time",
          !contains(ring_text, "failed in the internal arena"));

    for (uint32_t i = 0; i < n; i = i + 1) {
        w_free(taken[i]);
    }
    struct radio_arena_stats i3 = internal_stats();
    struct radio_arena_stats f3 = frames_stats();
    check("exhaustion: freed, the counts are as they began",
          i3.used == i0.used && f3.used == f0.used && i3.blocks == i0.blocks &&
              f3.blocks == f0.blocks);
    void *again = w_wifi_malloc(1000);
    check("exhaustion: and the frames heap serves again",
          again != NULL && radio_block_arena(again) == RADIO_ARENA_FRAMES);
    w_free(again);
    end_group("exhaustion");
}

// The arena's true high-water mark: filled with small blocks until it refuses,
// the bytes counted as spent are all but the heap's front tables and one block
// too small for the next request. A count that left out the heap's rounding and
// its word per block would leave a gap of hundreds of bytes more.
static void memory_true_peak(void) {
    take_ring();
    struct radio_arena_stats s0 = internal_stats();
    uint32_t n = 0;
    while (n < MANY) {
        void *p = w_malloc_internal(200);
        if (p == NULL) {
            break;
        }
        taken[n] = p;
        n = n + 1;
    }
    struct radio_arena_stats s1 = internal_stats();
    check("true peak: the arena fills", n > 100 && n < MANY);
    check("true peak: what is counted is nearly all of the arena, the front "
          "tables and one block short",
          s1.capacity - s1.used <= 512 && s1.peak == s1.used);
    check("true peak: and the free query agrees",
          w_free_heap() == s1.capacity - s1.used);
    for (uint32_t i = 0; i < n; i = i + 1) {
        w_free(taken[i]);
    }
    check("true peak: freed, the count returns and the peak stays",
          internal_stats().used == s0.used && internal_stats().peak == s1.peak);
    take_ring();
    end_group("true peak");
}

// ---- NVS ------------------------------------------------------------------

#define ERR_INVALID_ARG 0x102
#define ERR_NOT_FOUND 0x1102
#define ERR_TYPE_MISMATCH 0x1103
#define ERR_READ_ONLY 0x1104
#define ERR_NO_SPACE 0x1105
#define ERR_INVALID_NAME 0x1106
#define ERR_INVALID_HANDLE 0x1107
#define ERR_KEY_TOO_LONG 0x1109
#define ERR_INVALID_LENGTH 0x110c
#define ERR_VALUE_TOO_LONG 0x110e

#define READONLY 0u
#define READWRITE 1u

static uint8_t blob_in[RADIO_NVS_BLOB_MAX + 8];
static uint8_t blob_out[RADIO_NVS_BLOB_MAX + 8];

static void nvs(void) {
    take_ring();
    uint32_t h = 0;
    check("nvs: a first open succeeds",
          n_open("wifi", READWRITE, &h) == 0 && h != 0);
    take_ring();
    check("nvs: and says the store is RAM and nvs_enable is 0",
          contains(ring_text, "namespace wifi opened") &&
              contains(ring_text, "nothing reaches flash") &&
              contains(ring_text, "nvs_enable is 0"));

    // Scalars round-trip, each as the type it was set.
    int8_t i8 = 0;
    uint8_t u8 = 0;
    uint16_t u16 = 0;
    check("nvs: i8", n_set_i8(h, "i", -5) == 0 && n_get_i8(h, "i", &i8) == 0 &&
                         i8 == -5);
    check("nvs: u8", n_set_u8(h, "b", 200) == 0 &&
                         n_get_u8(h, "b", &u8) == 0 && u8 == 200);
    check("nvs: u16", n_set_u16(h, "w", 0xBEEF) == 0 &&
                          n_get_u16(h, "w", &u16) == 0 && u16 == 0xBEEF);
    take_ring();
    check("nvs: the first write was told, once, naming its key",
          count(ring_text, "first write") == 1 && contains(ring_text, ", i,"));
    n_set_u8(h, "b", 201);
    take_ring();
    check("nvs: a later write is not told", !contains(ring_text, "first write"));
    check("nvs: a set replaces the value",
          n_get_u8(h, "b", &u8) == 0 && u8 == 201);
    check("nvs: a get of another type finds nothing, as IDF's typed lookup does",
          n_get_i8(h, "b", &i8) == ERR_NOT_FOUND &&
              n_get_u16(h, "b", &u16) == ERR_NOT_FOUND);
    check("nvs: a get of an absent key is not found",
          n_get_u8(h, "absent", &u8) == ERR_NOT_FOUND);
    check("nvs: a set of another type replaces the key's type",
          n_set_u16(h, "b", 513) == 0 && n_get_u16(h, "b", &u16) == 0 &&
              u16 == 513 && n_get_u8(h, "b", &u8) == ERR_NOT_FOUND);

    // Blobs.
    struct radio_arena_stats i0 = internal_stats();
    pattern(blob_in, 11, 100);
    size_t len = 0;
    check("nvs: a blob is set",
          n_set_blob(h, "blob", blob_in, 100) == 0);
    check("nvs: its length is asked with no buffer",
          n_get_blob(h, "blob", NULL, &len) == 0 && len == 100);
    len = 40;
    check("nvs: a buffer too small is refused and told the length",
          n_get_blob(h, "blob", blob_out, &len) == ERR_INVALID_LENGTH &&
              len == 100);
    len = 100;
    check("nvs: and an exact one is filled",
          n_get_blob(h, "blob", blob_out, &len) == 0 && len == 100 &&
              pattern_holds(blob_out, 11, 100));
    check("nvs: a blob read with no length is refused",
          n_get_blob(h, "blob", blob_out, NULL) == ERR_INVALID_LENGTH);
    check("nvs: a scalar is not a blob",
          n_get_blob(h, "i", blob_out, &len) == ERR_NOT_FOUND &&
              n_get_i8(h, "blob", &i8) == ERR_NOT_FOUND);
    check("nvs: a blob is kept in the arena",
          internal_stats().used == i0.used + heap_cost(100));
    pattern(blob_in, 99, 40);
    check("nvs: a replacement gives the old bytes back",
          n_set_blob(h, "blob", blob_in, 40) == 0 &&
              internal_stats().used == i0.used + heap_cost(40));
    check("nvs: a set of a scalar over it does too",
          n_set_u8(h, "blob", 1) == 0 && internal_stats().used == i0.used);
    check("nvs: a blob of nothing is a blob",
          n_set_blob(h, "empty", blob_in, 0) == 0 &&
              n_get_blob(h, "empty", NULL, &len) == 0 && len == 0);
    check("nvs: a blob past the limit is too long",
          n_set_blob(h, "big", blob_in, RADIO_NVS_BLOB_MAX + 1) ==
              ERR_VALUE_TOO_LONG);
    check("nvs: one at the limit is kept",
          n_set_blob(h, "big", blob_in, RADIO_NVS_BLOB_MAX) == 0);
    check("nvs: a blob with no bytes is refused",
          n_set_blob(h, "none", NULL, 4) == ERR_INVALID_ARG);

    // Erasing.
    check("nvs: erase", n_erase(h, "big") == 0 &&
                            n_get_blob(h, "big", NULL, &len) == ERR_NOT_FOUND);
    check("nvs: it gave the blob's bytes back",
          internal_stats().used == i0.used);
    check("nvs: erasing what is not there is not found",
          n_erase(h, "big") == ERR_NOT_FOUND);

    // Names and keys.
    check("nvs: an empty key is a key, and a read of one nobody stored is "
          "not found",
          n_get_u8(h, "", &u8) == ERR_NOT_FOUND && n_set_u8(h, "", 1) == 0 &&
              n_get_u8(h, "", &u8) == 0 && n_erase(h, "") == 0);
    check("nvs: a key of 15 characters is kept",
          n_set_u8(h, "123456789012345", 1) == 0);
    check("nvs: one of 16 is too long to write, and cannot be found",
          n_set_u8(h, "1234567890123456", 1) == ERR_KEY_TOO_LONG &&
              n_get_u8(h, "1234567890123456", &u8) == ERR_NOT_FOUND &&
              n_erase(h, "1234567890123456") == ERR_NOT_FOUND);
    uint32_t other = 0;
    check("nvs: an empty namespace is a bad name",
          n_open("", READWRITE, &other) == ERR_INVALID_NAME);
    check("nvs: and one of 16 characters",
          n_open("1234567890123456", READWRITE, &other) == ERR_INVALID_NAME);
    check("nvs: a namespace that is not there is not found read-only",
          n_open("nowhere", READONLY, &other) == ERR_NOT_FOUND);
    check("nvs: a missing out pointer is refused",
          n_open("wifi", READWRITE, NULL) == ERR_INVALID_ARG);

    // Read-only handles, and namespaces apart.
    uint32_t reader = 0;
    check("nvs: a namespace that exists opens read-only",
          n_open("wifi", READONLY, &reader) == 0 && reader != h);
    take_ring();
    check("nvs: a later open is not told",
          !contains(ring_text, "opened; the store is RAM"));
    check("nvs: and reads", n_get_u16(reader, "w", &u16) == 0 && u16 == 0xBEEF);
    check("nvs: and writes nothing",
          n_set_u8(reader, "x", 1) == ERR_READ_ONLY &&
              n_erase(reader, "w") == ERR_READ_ONLY &&
              n_set_blob(reader, "x", blob_in, 4) == ERR_READ_ONLY);
    check("nvs: commit", n_commit(h) == 0 && n_commit(reader) == 0);
    uint32_t apart = 0;
    check("nvs: another namespace has its own keys",
          n_open("phy", READWRITE, &apart) == 0 &&
              n_get_u16(apart, "w", &u16) == ERR_NOT_FOUND &&
              n_set_u16(apart, "w", 7) == 0 && n_get_u16(apart, "w", &u16) == 0 &&
              u16 == 7 && n_get_u16(h, "w", &u16) == 0 && u16 == 0xBEEF);

    // Closed and unknown handles.
    n_close(reader);
    check("nvs: a closed handle is invalid",
          n_get_u16(reader, "w", &u16) == ERR_INVALID_HANDLE &&
              n_set_u8(reader, "x", 1) == ERR_INVALID_HANDLE &&
              n_commit(reader) == ERR_INVALID_HANDLE);
    check("nvs: so are zero and an unknown one",
          n_get_u16(0, "w", &u16) == ERR_INVALID_HANDLE &&
              n_get_u16(9999, "w", &u16) == ERR_INVALID_HANDLE);
    uint32_t reopened = 0;
    check("nvs: a closed handle's number is not given out again",
          n_open("wifi", READONLY, &reopened) == 0 && reopened != reader);
    n_close(reopened);
    n_close(reader);

    // The limits: handles, namespaces, entries.
    uint32_t held[RADIO_NVS_HANDLES + 1];
    uint32_t held_n = 0;
    uint32_t last = 0;
    int code = 0;
    while (held_n < RADIO_NVS_HANDLES + 1) {
        code = n_open("wifi", READONLY, &last);
        if (code != 0) {
            break;
        }
        held[held_n] = last;
        held_n = held_n + 1;
    }
    check("nvs: the handles run out, with the full store's answer",
          code == ERR_NO_SPACE && held_n == RADIO_NVS_HANDLES - 2);
    for (uint32_t i = 0; i < held_n; i = i + 1) {
        n_close(held[i]);
    }
    check("nvs: closing gives them back",
          n_open("wifi", READONLY, &last) == 0);
    n_close(last);

    check("nvs: the namespaces run out",
          n_open("ns3", READWRITE, &last) == 0 &&
              (n_close(last), n_open("ns4", READWRITE, &last)) == 0 &&
              (n_close(last), n_open("ns5", READWRITE, &last)) == ERR_NO_SPACE);
    check("nvs: a namespace that exists still opens",
          n_open("ns3", READWRITE, &last) == 0);
    n_close(last);

    // Fill the entries: what is held is, in "wifi", "i", "b", "w", "blob",
    // "empty" and the 15-character key, and in "phy", "w": seven.
    char key[8] = {'k', '0', '0', '\0'};
    uint32_t stored = 0;
    code = 0;
    while (stored < RADIO_NVS_ENTRIES + 1) {
        key[1] = (char)('0' + stored / 10);
        key[2] = (char)('0' + stored % 10);
        code = n_set_u8(h, key, 1);
        if (code != 0) {
            break;
        }
        stored = stored + 1;
    }
    check("nvs: the entries run out, with the full store's answer",
          code == ERR_NO_SPACE && stored == RADIO_NVS_ENTRIES - 7);
    check("nvs: a key that exists is still set when the store is full",
          n_set_u8(h, "k00", 9) == 0 && n_get_u8(h, "k00", &u8) == 0 &&
              u8 == 9);
    check("nvs: an erase makes room", n_erase(h, "k00") == 0 &&
                                          n_set_u8(h, "k00", 2) == 0);
    n_close(h);
    n_close(apart);
    take_ring();
    end_group("nvs");
}

// ---- Random ---------------------------------------------------------------

static const uintptr_t *script;
static uint32_t script_len;
static uint32_t script_at;
static uint32_t script_words[8];

// A source that answers the script's statuses in turn, and the words after.
static uintptr_t scripted(uint32_t *word) {
    uintptr_t status = script_at < script_len ? script[script_at] : 0;
    uint32_t value = script_words[script_at < 8 ? script_at : 7];
    script_at = script_at + 1;
    if (status == 0) {
        *word = value;
    }
    return status;
}

static void script_set(const uintptr_t *statuses, uint32_t n) {
    script = statuses;
    script_len = n;
    script_at = 0;
    for (uint32_t i = 0; i < 8; i = i + 1) {
        script_words[i] = 0x01020304u * (i + 1);
    }
    radio_random_set_source(scripted);
}

static void random_group(void) {
    take_ring();
    // The kernel's own generator.
    uint8_t first[32];
    uint8_t second[32];
    fill(first, 0, 32);
    fill(second, 0, 32);
    int code = w_get_random(first, 32);
    while (code != 0) {
        radio_task_yield();
        code = w_get_random(first, 32);
    }
    check("random: the kernel's generator fills a buffer", code == 0);
    check("random: with something", !zeroed(first, 32));
    check("random: and not the same twice",
          w_get_random(second, 32) == 0 && !bytes_equal(first, second, 32));
    uint32_t a = (uint32_t)w_random();
    uint32_t b = w_rand();
    uint32_t c = (uint32_t)b_rand();
    uint32_t d = (uint32_t)w_random();
    check("random: the number entries answer numbers",
          !(a == b && b == c && c == d));
    b_srand(7);
    take_ring();
    check("random: and none refused, so nothing was told",
          radio_random_failures() == 0 && !contains(ring_text, "refused"));

    // A refusal: the library is told, and holds no part of a key.
    uint32_t before = radio_random_failures();
    // An unseeded generator is waited out by every entry, `_get_random`
    // included, and told.
    static const uintptr_t unseeded_once[] = {SOS_STATUS_UNSEEDED, 0};
    script_set(unseeded_once, 2);
    uint8_t buf[8];
    fill(buf, 0xAA, 8);
    check("random: an unseeded draw is waited out, not refused",
          w_get_random(buf, 8) == 0 && script_at == 3 && buf[0] != 0xAA);
    check("random: and counted once",
          radio_random_failures() == before + 1);
    take_ring();
    check("random: the first is told, naming the seed",
          count(ring_text, "refused a draw") == 1 &&
              contains(ring_text, "it has no seed yet"));
    check("random: and the wait is told, once",
          count(ring_text, "waiting for the kernel's random seed") == 1);
    // A refusal that is not the seed is -1, and holds no part of a key.
    static const uintptr_t fail_second[] = {0, 7};
    script_set(fail_second, 2);
    fill(buf, 0xAA, 8);
    check("random: a refusal after a word is -1",
          w_get_random(buf, 8) == -1);
    check("random: and what was drawn is cleared, not handed on",
          zeroed(buf, 4) && buf[4] == 0xAA && buf[7] == 0xAA);
    check("random: each refusal is counted",
          radio_random_failures() == before + 2);
    static const uintptr_t odd[] = {7};
    script_set(odd, 1);
    check("random: a refusal that is not the seed is -1 as well",
          w_get_random(buf, 8) == -1);
    check("random: the log tells each refusal once, not each time",
          (take_ring(), count(ring_text, "refused a draw") == 0));

    // The entries that cannot say so wait for the seed.
    static const uintptr_t waits[] = {SOS_STATUS_UNSEEDED, SOS_STATUS_UNSEEDED,
                                      0};
    script_set(waits, 3);
    uint32_t word = w_rand();
    check("random: a number entry waits out an unseeded generator",
          word == script_words[2] && script_at == 3);
    take_ring();
    check("random: and does not say it again",
          count(ring_text, "waiting for the kernel's random seed") == 0);
    script_set(waits, 3);
    check("random: the other number entries wait alike",
          (uint32_t)w_random() == script_words[2] && script_at == 3);
    script_set(waits, 3);
    check("random: the controller's too", (uint32_t)b_rand() == script_words[2]);
    take_ring();
    check("random: the wait is told once for the radio, not each time",
          !contains(ring_text, "waiting for the kernel's random seed"));
    radio_random_set_source(NULL);
    end_group("random");
}

// ---- The MAC address ------------------------------------------------------

static volatile uint32_t fake_efuse[0x40];

static void mac_group(void) {
    // The base 7c:df:a1:12:34:56: its high 16 bits in the second register and
    // its low 32 in the first.
    fake_efuse[0x44 / 4] = 0xA1123456u;
    fake_efuse[0x48 / 4] = 0x00007CDFu;
    radio_efuse_set_base(fake_efuse);
    uint8_t mac[8];
    fill(mac, 0xEE, 8);
    uint8_t want[6] = {0x7C, 0xDF, 0xA1, 0x12, 0x34, 0x56};
    check("mac: the station's address is the base",
          w_read_mac(mac, 0) == 0 && mac[0] == want[0] && mac[1] == want[1] &&
              mac[2] == want[2] && mac[3] == want[3] && mac[4] == want[4] &&
              mac[5] == want[5] && mac[6] == 0xEE);
    check("mac: the access point's is the base plus 1",
          w_read_mac(mac, 1) == 0 && mac[0] == 0x7C && mac[5] == 0x57);
    check("mac: Bluetooth's is the base plus 2",
          w_read_mac(mac, 2) == 0 && mac[0] == 0x7C && mac[5] == 0x58);
    check("mac: Ethernet's is the base plus 3",
          w_read_mac(mac, 3) == 0 && mac[5] == 0x59);
    fill(mac, 0xEE, 8);
    check("mac: the BLE controller's is Bluetooth's",
          b_read_mac(mac) == 0 && mac[0] == 0x7C && mac[1] == 0xDF &&
              mac[2] == 0xA1 && mac[3] == 0x12 && mac[4] == 0x34 &&
              mac[5] == 0x58 && mac[6] == 0xEE);
    check("mac: the base and factory types are the base address",
          w_read_mac(mac, 5) == 0 && mac[5] == 0x56 &&
              w_read_mac(mac, 6) == 0 && mac[5] == 0x56 && mac[0] == 0x7C);
    check("mac: a type it has none for is not supported",
          w_read_mac(mac, 4) == 0x106 && w_read_mac(mac, 7) == 0x106 &&
              w_read_mac(mac, 8) == 0x106);
    check("mac: a NULL address is an invalid argument",
          w_read_mac(NULL, 0) == 0x102);
    // A last octet that carries stays an octet: no carry into the next.
    fake_efuse[0x44 / 4] = 0xA11234FFu;
    radio_efuse_set_base(fake_efuse);
    check("mac: the last octet wraps without a carry",
          w_read_mac(mac, 2) == 0 && mac[4] == 0x34 && mac[5] == 0x01);
    // The base as the eFuse words are, octet by octet.
    fake_efuse[0x44 / 4] = 0x44332211u;
    fake_efuse[0x48 / 4] = 0xFFFF6655u;
    radio_efuse_set_base(fake_efuse);
    radio_mac_base(mac);
    check("mac: the high word's low half is octets 0 and 1, the low word's "
          "bytes are 2 to 5",
          mac[0] == 0x66 && mac[1] == 0x55 && mac[2] == 0x44 &&
              mac[3] == 0x33 && mac[4] == 0x22 && mac[5] == 0x11);
    // The window is read once: what the registers say after, or an unmapped
    // page, is not what a later read answers.
    fake_efuse[0x44 / 4] = 0;
    fake_efuse[0x48 / 4] = 0;
    check("mac: a later read answers from the copy, not the registers",
          w_read_mac(mac, 0) == 0 && mac[0] == 0x66 && mac[5] == 0x11 &&
              b_read_mac(mac) == 0 && mac[5] == 0x13);
    radio_efuse_set_base(NULL);
    end_group("mac");
}

// ---- The mask ROM's character output --------------------------------------

static radio_rom_putc_fn rom_putc1;
static radio_rom_putc_fn rom_putc2 = (radio_rom_putc_fn)1;

static void fake_install_putc1(radio_rom_putc_fn function) {
    rom_putc1 = function;
}

static void fake_install_putc2(radio_rom_putc_fn function) {
    rom_putc2 = function;
}

// What `ets_printf` does with a string: each character to `_putc1`.
static void fake_ets_printf(const char *text) {
    for (uint32_t i = 0; text[i] != '\0'; i = i + 1) {
        rom_putc1(text[i]);
    }
}

static void rom_group(void) {
    take_ring();
    radio_rom_putc_install(fake_install_putc1, fake_install_putc2);
    check("rom: putc1 is the adapter's", rom_putc1 == radio_rom_putc);
    check("rom: putc2 is set, to nothing", rom_putc2 == NULL);

    fake_ets_printf("hello from the ROM\n");
    take_ring();
    check("rom: a print lands in the ring, behind a prefix",
          same(ring_text, "rom: hello from the ROM\n"));
    fake_ets_printf("ab");
    check("rom: a partial line waits for its newline", radio_log_pending() == 0);
    fake_ets_printf("c\r\n");
    take_ring();
    check("rom: and a carriage return is not kept",
          same(ring_text, "rom: abc\n"));
    fake_ets_printf("\n");
    take_ring();
    check("rom: an empty line is a line", same(ring_text, "rom: \n"));
    // A line longer than the gathering buffer is cut into lines.
    static char longer[140];
    for (uint32_t i = 0; i < 130; i = i + 1) {
        longer[i] = 'x';
    }
    longer[130] = '\n';
    longer[131] = '\0';
    fake_ets_printf(longer);
    take_ring();
    check("rom: a long line is cut where the buffer ends",
          count(ring_text, "\n") == 2 && count(ring_text, "rom: xxxxxxxx") == 2 &&
              ring_text[5 + 112] == '\n' &&
              length(ring_text) == (5 + 112 + 1) + (5 + 18 + 1));
    end_group("rom putc");
}

// ---- The country ----------------------------------------------------------

_Static_assert(sizeof(struct radio_country) == 12,
               "wifi_country_t is 12 bytes on the S3");
_Static_assert(offsetof(struct radio_country, policy) == 8,
               "wifi_country_t's policy is at 8");

static void country_group(void) {
    const struct radio_country *c = radio_country_get();
    check("country: the code is CA",
          c->cc[0] == 'C' && c->cc[1] == 'A' && c->cc[2] == '\0');
    check("country: channels 1 to 11, the manual policy",
          c->schan == 1 && c->nchan == 11 && c->policy == RADIO_COUNTRY_MANUAL);
    check("country: no transmit power of its own", c->max_tx_power == 0);
    end_group("country");
}

// ---- The scenarios that stop the radio ------------------------------------

static void drain_hook(void) {
    radio_log_drain();
}

static uint32_t never_block[16];

static void stop_free_nothing(void) {
    out("SOS radiomem: freeing a pointer that is no block\n");
    radio_free((uint8_t *)never_block + RADIO_BLOCK_HEADER);
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_double_free(void) {
    void *p = w_malloc_internal(24);
    w_free(p);
    out("SOS radiomem: freeing a block twice\n");
    w_free(p);
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_no_country(void) {
    out("SOS radiomem: asking for a country that was never set\n");
    (void)radio_country_get();
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_random_refused(void) {
    static const uintptr_t refused[] = {3};
    script_set(refused, 1);
    out("SOS radiomem: a number from a generator that refuses\n");
    (void)w_random();
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_realloc_nothing(void) {
    out("SOS radiomem: reallocating a pointer that is no block\n");
    (void)w_realloc_internal((uint8_t *)never_block + RADIO_BLOCK_HEADER, 8);
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_random_in_section(void) {
    static const uintptr_t unseeded[] = {SOS_STATUS_UNSEEDED};
    script_set(unseeded, 1);
    out("SOS radiomem: a random number, inside a section, with no seed\n");
    radio_cs_enter();
    (void)w_rand();
    radio_cs_leave();
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_get_random_in_section(void) {
    static const uintptr_t unseeded[] = {SOS_STATUS_UNSEEDED};
    script_set(unseeded, 1);
    uint8_t key[8];
    out("SOS radiomem: key material, inside a section, with no seed\n");
    radio_cs_enter();
    (void)w_get_random(key, 8);
    radio_cs_leave();
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_outside_block(void) {
    // An arena that is nowhere near the heap's blocks: the first block the
    // heap returns is outside it.
    radio_mem_set_range(RADIO_ARENA_INTERNAL, 0x10, 0x20);
    out("SOS radiomem: a block outside the arena\n");
    (void)w_malloc_internal(24);
    out("SOS radiomem: the adapter let it through\n");
}

static void stop_mac_unread(void) {
    uint8_t mac[6];
    radio_efuse_set_base(NULL);
    out("SOS radiomem: a MAC address before the eFuse window was read\n");
    (void)w_read_mac(mac, 0);
    out("SOS radiomem: the adapter let it through\n");
}

int32_t radio_memory_test(int32_t scenario, uintptr_t base, uintptr_t len) {
    frames_base = base;
    frames_len = len;
    radio_set_stop_hook(drain_hook);
    switch (scenario) {
    case 1:
        stop_free_nothing();
        return 1;
    case 2:
        stop_double_free();
        return 1;
    case 3:
        stop_no_country();
        return 1;
    case 4:
        stop_random_refused();
        return 1;
    case 5:
        stop_realloc_nothing();
        return 1;
    case 6:
        stop_random_in_section();
        return 1;
    case 7:
        stop_get_random_in_section();
        return 1;
    case 8:
        stop_mac_unread();
        return 1;
    case 9:
        stop_outside_block();
        return 1;
    default:
        break;
    }
#if defined(__XTENSA__)
    // Before any allocation, so the defaults are not yet applied: on the part
    // the internal arena's range is its default, and setting the frames arena's
    // leaves it.
    radio_mem_set_range(RADIO_ARENA_FRAMES, 0, 0);
    check("range: setting the frames arena's range leaves the internal "
          "arena's check on", radio_mem_range_on(RADIO_ARENA_INTERNAL) &&
                                  !radio_mem_range_on(RADIO_ARENA_FRAMES));
#endif
    memory_routing();
    memory_realloc();
    memory_marks();
    memory_exhaustion();
    memory_true_peak();
    nvs();
    random_group();
    mac_group();
    rom_group();
    country_group();
    out("SOS radiomem: done\n");
    return total_failed == 0 ? 0 : 1;
}
