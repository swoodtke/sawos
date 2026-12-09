// The radio's bring-up: what the radio test image runs (board stage B3).

#ifndef RADIO_BRINGUP_H
#define RADIO_BRINGUP_H

#include <stdint.h>

// The ROM's delay rate the radio runs at: the CPU's clock in MHz, which the
// S3's clock keys write into the ROM's `s_ticks_per_us`
// (`hal/xtensa-esp32s3/keys`). The radio's images state `pll240`, and the radio
// checks the word against this and stops on a difference.
#define RADIO_ROM_TICKS_PER_US 240u

// The ROM's word that `ets_delay_us` reads (`ets_update_cpu_frequency` writes
// it), inside the ROM's reserved RAM.
#define RADIO_ROM_TICKS_WORD 0x3fcef758u

// Bring the radio up as far as the PHY, a stage line before each step, each
// line written to the console as it is made (so a stop or a hang leaves the
// line of the step it was in):
//
//   1  the ROM's delay rate, and a stop when it is not `RADIO_ROM_TICKS_PER_US`
//   2  the base MAC
//   3  the ROM's data words against the ROM's own initial values, before
//   4  the PHY enabled with a full calibration
//   5  the PHY's version
//   6  the same words after
//   7  the arenas' high-water marks and the longest critical sections
//   8  the interrupt lines' latency records: how many lines the interrupt
//      threads hold, and for each its fires and its worst delivery
//   9  the PHY disabled
//
// Answers 0 when every step ran, and 1 when a ROM word was not as the ROM's
// image has it. A step that cannot go on stops the radio (`radio_stop`).
int radio_bringup(void);

// Sum the memory just below this process's region, which the stages then
// check (`radio: GUARD:` lines name a block that changed and when), or any
// range of `blocks` blocks of 512 bytes, 4-byte aligned. Only the radio's own
// `main` calls the first; a program that arms none guards nothing.
void radio_guard_arm(void);
void radio_guard_arm_range(const void *base, uint32_t blocks);
// The guarded block an address is in, or -1 (also for no range).
int radio_guard_block_of(uintptr_t address);

// Report the guard's range: the line `radio: guard: ...` that says how many
// blocks changed. A run calls it before its last line.
void radio_guard_report(void);

// The pieces `radio_bringup` is made of, which the scan (`scanrun.c`) runs
// under its own board stage's name:
//   `radio_say`            make a line and write it to the console at once
//   `radio_stage`          `radio: BOARD stage N: WHAT`
//   `radio_bringup_begin`  the first line and stages 1 to 6, the PHY enabled
//                          with its full calibration; answers how many ROM
//                          words differ. `what` is the first line's noun
//   `radio_bringup_report` the two stages that report, `stage` and the one
//                          after: the arenas' marks and the longest sections,
//                          and the interrupt lines' records; answers the stage
//                          number that follows
void radio_say(const char *format, ...);

// The end of a run: write the ring out and wait for the console to have
// written it, so the last lines are on it when the process ends (a console
// driver writes after its client has posted). A thread that may park.
void radio_log_finish(void);
void radio_stage(const char *board, uint32_t number, const char *what);
uint32_t radio_bringup_begin(const char *board, const char *what);
uint32_t radio_bringup_report(const char *board, uint32_t stage);

// The ROM's words: how many, and one's name, address and initial value.
#define RADIO_ROM_WORDS 4u
struct radio_rom_word {
    const char *name;
    uintptr_t address;
    uint32_t initial;
};
const struct radio_rom_word *radio_rom_word(uint32_t index);

// Read a word of the ROM's RAM through `read` instead of from memory, for a
// test whose memory is not the part's (NULL restores the default).
typedef uint32_t (*radio_rom_reader)(uintptr_t address);
void radio_bringup_set_reader(radio_rom_reader read);

// Check one ROM word, logging its line: 1 when it holds `initial`.
int radio_rom_word_check(const char *when, const struct radio_rom_word *word);

// Check the delay rate the ROM reads back against `RADIO_ROM_TICKS_PER_US`,
// logging its line; a difference stops the radio.
void radio_rom_rate_check(uint32_t word, uint32_t frequency);

#endif
