// The radio's bring-up as far as the PHY: what the radio test image runs, and
// what board stage B3 reads. See bringup.h for the stages.
//
// Every line is made with `say`: formatted, appended to the ring and written
// to the console at once. A stage that stops the machine or never returns
// leaves its line as the last of the transcript, and the ring's contents with
// it, because the stop hook (`radio_set_stop_hook`) writes the ring out.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "bringup.h"
#include "format.h"
#include "intr.h"
#include "memory.h"
#include "phy.h"
#include "platform.h"
#include "radio.h"
#include "rtos.h"
#include "sys.h"
#include "watchdog.h"
#include "adapter.h"

// The mask ROM's, by the names its scripts give them (`radio.ld`).
extern void ets_install_putc1(radio_rom_putc_fn function);
extern void ets_install_putc2(radio_rom_putc_fn function);
extern uint32_t ets_get_cpu_frequency(void);

// The words of the ROM's reserved RAM the check reads, with the value each
// holds in the ROM's own image: the initial contents of `.data_coexist_rom`,
// `.data_net80211_rom`, the last word of `.data_pp_rom` and the first of
// `.data_phyrom` in `esp32s3_rev0_rom.elf` (esp-rom-elfs 20241011), the
// symbols `coexist_rom_version`, `net80211_rom_version`, `pp_rom_version` and
// `rom_phyFuns`. The first three are constants nothing writes: the ROM's
// versions of its coexistence, Wi-Fi and packet-processing code, each a
// pointer to its string in the ROM. `rom_phyFuns` is the ROM PHY's pointer to
// its table of functions, the one of the four the PHY's own code owns and
// could be seen to touch.
static const struct radio_rom_word words[RADIO_ROM_WORDS] = {
    {"coexist_rom_version", 0x3fcef1a4u, 0x3ff1a5f4u},
    {"net80211_rom_version", 0x3fcef1a8u, 0x3ff1a5f4u},
    {"pp_rom_version", 0x3fcef304u, 0x3ff1a5f4u},
    {"rom_phyFuns", 0x3fcef3d4u, 0x3fcef3d8u},
};

const struct radio_rom_word *radio_rom_word(uint32_t index) {
    return index < RADIO_ROM_WORDS ? &words[index] : NULL;
}

static uint32_t memory_read(uintptr_t address) {
    return *(volatile uint32_t *)address;
}

static radio_rom_reader reader = memory_read;

void radio_bringup_set_reader(radio_rom_reader read) {
    reader = read != NULL ? read : memory_read;
}

// Make a line and write it out.
void radio_say(const char *format, ...) {
    char line[160];
    va_list args;
    va_start(args, format);
    int n = radio_vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n >= (int)sizeof line) {
        n = (int)sizeof line - 1;
    }
    radio_log_write(line, (uint32_t)n);
    radio_log_drain();
}

// The guard: a range of memory, summed in blocks when it is armed and again
// before every stage, so a block that changed names the stage after which
// something wrote there, and the words it holds now say what. The radio test
// images leave a gap of unused memory, a pool nothing uses, just below this
// process's region, and the radio's `main` arms that gap (`radio_guard_arm`,
// the part's only): nothing is meant to write there, so a block that changed
// is a write outside the radio's region that landed in it. The guard sees only
// the gap: a write that lands elsewhere outside the region (root's, another
// process's or the kernel's memory, which others write legitimately) is not
// one it can tell from theirs, and the allocator's range check and the fault
// report are what name those. An image with no such gap guards whatever lies
// below the region. A test arms a range of its own, and a program that arms
// none is not guarded.
#define GUARD_BLOCK 0x200u
#define GUARD_GAP 0x1000u
#define GUARD_MAX_BLOCKS (GUARD_GAP / GUARD_BLOCK)

static uintptr_t guard_base;
static uint32_t guard_blocks;
static uint32_t guard_sums[GUARD_MAX_BLOCKS];
static uint32_t guard_changes;

static uint32_t guard_sum(uint32_t block) {
    const volatile uint32_t *p =
        (const volatile uint32_t *)(guard_base + block * GUARD_BLOCK);
    uint32_t sum = 2166136261u;
    for (uint32_t i = 0; i < GUARD_BLOCK / 4u; i = i + 1) {
        sum = (sum ^ p[i]) * 16777619u;
    }
    return sum;
}

void radio_guard_arm_range(const void *base, uint32_t blocks) {
    guard_base = (uintptr_t)base;
    guard_blocks = blocks < GUARD_MAX_BLOCKS ? blocks : GUARD_MAX_BLOCKS;
    guard_changes = 0;
    for (uint32_t b = 0; b < guard_blocks; b = b + 1) {
        guard_sums[b] = guard_sum(b);
    }
}

#if defined(__XTENSA__)
extern char SOS_REGION_BASE[];

void radio_guard_arm(void) {
    radio_guard_arm_range(
        SOS_REGION_BASE - GUARD_GAP, GUARD_MAX_BLOCKS);
}
#else
void radio_guard_arm(void) {}
#endif

// The guard block an address is in, or -1.
int radio_guard_block_of(uintptr_t address) {
    if (guard_blocks == 0 || address < guard_base ||
        address >= guard_base + guard_blocks * GUARD_BLOCK) {
        return -1;
    }
    return (int)((address - guard_base) / GUARD_BLOCK);
}

// Report each block that changed since the last look, once, with its first
// words, and take its sum again.
static void guard_check(const char *when) {
    for (uint32_t b = 0; b < guard_blocks; b = b + 1) {
        uint32_t now = guard_sum(b);
        if (now == guard_sums[b]) {
            continue;
        }
        const volatile uint32_t *p =
            (const volatile uint32_t *)(guard_base + b * GUARD_BLOCK);
        guard_sums[b] = now;
        guard_changes = guard_changes + 1;
        radio_say("radio: GUARD: %u bytes at 0x%x changed %s; now %x %x %x %x %x %x "
            "%x %x",
            GUARD_BLOCK, (uint32_t)(uintptr_t)p, when, p[0], p[1], p[2], p[3],
            p[4], p[5], p[6], p[7]);
        // A descriptor of the MAC's DMA is words that point: which of the
        // guarded blocks do the words of this one point into?
        uint32_t told = 0;
        for (uint32_t w = 0; w < GUARD_BLOCK / 4u && told < 6; w = w + 1) {
            int into = radio_guard_block_of(p[w]);
            if (into >= 0) {
                radio_say("radio: GUARD:   word %u (0x%x) = %x points into "
                          "guard block %d at offset %u",
                          w, (uint32_t)(uintptr_t)&p[w], p[w], into,
                          (uint32_t)(p[w] - guard_base) % GUARD_BLOCK);
                told = told + 1;
            }
        }
    }
}

static void guard_report(void) {
    if (guard_blocks != 0) {
        guard_check("by the end");
        radio_say("radio: guard: %u bytes, %u blocks changed",
            guard_blocks * GUARD_BLOCK, guard_changes);
    }
}

void radio_log_finish(void) {
    radio_log_drain();
    radio_console_sync();
}

void radio_guard_report(void) {
    guard_report();
}

void radio_stage(const char *board, uint32_t number, const char *what) {
    guard_check("before the stage");
    radio_progress(what);
    radio_say("radio: %s stage %u: %s", board, number, what);
}

void radio_rom_rate_check(uint32_t word, uint32_t frequency) {
    radio_say("radio: rom delay rate: s_ticks_per_us=%u, ets_get_cpu_frequency=%u "
        "(the image's clock is %u MHz)", word, frequency,
        RADIO_ROM_TICKS_PER_US);
    if (word != RADIO_ROM_TICKS_PER_US || frequency != RADIO_ROM_TICKS_PER_US) {
        // The ROM's delays are timed by this word; a PHY calibrated on a
        // wrong one waits the wrong time.
        static char why[128];
        radio_snprintf(why, sizeof why,
                       "radio: the ROM's delay rate is %u and "
                       "ets_get_cpu_frequency %u, not %u: the clock key is "
                       "not pll240", word, frequency, RADIO_ROM_TICKS_PER_US);
        radio_stop(why);
    }
}

int radio_rom_word_check(const char *when, const struct radio_rom_word *word) {
    uint32_t actual = reader(word->address);
    int same = actual == word->initial;
    radio_say("radio: rom word %s %s at 0x%x = 0x%x, the ROM's image has 0x%x: %s",
        when, word->name, (uint32_t)word->address, actual, word->initial,
        same ? "same" : "DIFFERS");
    return same;
}

static uint32_t check_words(const char *when) {
    uint32_t differ = 0;
    for (uint32_t i = 0; i < RADIO_ROM_WORDS; i = i + 1) {
        if (!radio_rom_word_check(when, &words[i])) {
            differ = differ + 1;
        }
    }
    return differ;
}

uint32_t radio_bringup_begin(const char *board, const char *what) {
    radio_self_name("main");
    // The first act: the ROM's prints go to the ring, not to UART0, and a
    // stop writes the ring out.
    radio_rom_putc_install(ets_install_putc1, ets_install_putc2);
    radio_set_stop_hook(radio_log_drain);
    radio_core_check();
    radio_section_set_fires(radio_intr_fires_total);
    radio_say("radio: %s: %s begins", board, what);

    radio_stage(board, 1, "the ROM's delay rate");
    radio_rom_rate_check(reader(RADIO_ROM_TICKS_WORD), ets_get_cpu_frequency());

    radio_stage(board, 2, "the base MAC");
    uint8_t mac[6];
    radio_mac_base(mac);
    radio_say("radio: mac %02x:%02x:%02x:%02x:%02x:%02x", mac[0], mac[1],
              mac[2], mac[3], mac[4], mac[5]);

    radio_stage(board, 3, "the ROM's data words, before the PHY");
    uint32_t differ = check_words("before");

    radio_stage(board, 4, "the PHY enabled, with a full calibration");
    uint64_t begin = radio_now_us();
    radio_wifi_phy_enable();
    radio_say("radio: phy enabled; the first enable took %u us",
              (uint32_t)(radio_now_us() - begin));

    radio_stage(board, 5, "the PHY's version");
    radio_say("radio: phy version %s", get_phy_version_str());

    radio_stage(board, 6, "the ROM's data words, after the PHY");
    differ = differ + check_words("after");
    return differ;
}

uint32_t radio_bringup_report(const char *board, uint32_t stage) {
    radio_stage(board, stage,
                "the arenas' high-water marks and the longest sections");
    radio_mem_report();
    radio_obj_report(board);
    radio_section_report(4);
    radio_log_drain();

    radio_stage(board, stage + 1, "the interrupt lines' latency records");
    // Each interrupt thread reads a line's record as it takes a fire
    // (`radio_intr_note`), so a line's count and worst are the fires the
    // kernel measured since the thread began. A line that fired no time reads
    // zero for both.
    radio_say("radio: interrupt lines bound: %u", radio_intr_bound());
    for (uint32_t slot = 0; slot < RADIO_LINES; slot = slot + 1) {
        if (radio_intr_is_bound(slot)) {
            radio_say("radio: interrupt line %s: %u fires, worst %u ns",
                      radio_intr_name(slot), radio_intr_fires(slot),
                      radio_intr_worst_ns(slot));
        }
    }
    return stage + 2;
}

int radio_bringup(void) {
    uint32_t differ = radio_bringup_begin("B3", "bring-up");
    uint32_t next = radio_bringup_report("B3", 7);
    radio_stage("B3", next, "the PHY disabled");
    radio_wifi_phy_disable();

    guard_report();
    radio_say("radio: B3: bring-up done, %u rom words differ", differ);
    radio_log_finish();
    return differ == 0 ? 0 : 1;
}
