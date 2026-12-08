// The mask ROM's character output, taken into the log ring.
//
// `ets_printf` is a plain ROM function the libraries call directly, and
// writes each character through the ROM's `_putc1` word (and `_putc2`), whose
// default is UART0's FIFO, the console's device, which the console driver
// owns. `ets_install_putc1` and `ets_install_putc2` set the words. The radio
// sets them before its first library call: `_putc1` to `radio_rom_putc` and
// `_putc2` to none.
//
// A line is gathered a character at a time and appended to the ring whole when
// its newline comes (or when it is as long as the gathering buffer), behind
// the prefix `rom: `. The gathering buffer is one, guarded by the section, so
// two threads printing at once through the ROM's unlocked `ets_printf` mix
// their characters as they do on the part's own UART.

#include <stddef.h>
#include <stdint.h>

#include "platform.h"
#include "rtos.h"

#define LINE_MAX 112u

static const char prefix[] = "rom: ";

static char line[sizeof prefix - 1 + LINE_MAX];
static uint32_t length;

// Append the gathered line to the ring and start another. The section is held.
static void flush(void) {
    radio_log_write(line, sizeof prefix - 1 + length);
    length = 0;
}

void radio_rom_putc(char c) {
    radio_cs_enter();
    if (length == 0) {
        for (uint32_t i = 0; i < sizeof prefix - 1; i = i + 1) {
            line[i] = prefix[i];
        }
    }
    if (c == '\n') {
        flush();
    } else if (c != '\r') {
        if (length == LINE_MAX) {
            flush();
            for (uint32_t i = 0; i < sizeof prefix - 1; i = i + 1) {
                line[i] = prefix[i];
            }
        }
        line[sizeof prefix - 1 + length] = c;
        length = length + 1;
    }
    radio_cs_leave();
}

void radio_rom_putc_install(radio_rom_install_fn install_putc1,
                            radio_rom_install_fn install_putc2) {
    install_putc1(radio_rom_putc);
    install_putc2(NULL);
}
