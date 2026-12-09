// The radio's PHY bring-up and the code it stands on, driven as the radio
// drives it, with the PHY library and the mask ROM stood in for by functions of
// this program that write down what they were asked.
//
// A child of the stock root with the radio's internal arena. Its C is the radio
// package's own sources (`format.c`, `clock.c`, `phy.c`, `phy_entries.c`,
// `phy_init_data.c`, `bringup.c` and the adapter's), compiled into this image
// with this file, which includes `tables.c` for the Wi-Fi table.
//
// Every group prints `SOS radiophy: GROUP: ok`, or each check it failed and the
// number. The radio's own transcript (`bringup.c`'s lines, the PHY's stage
// lines) is the console's, in order, and the case that runs this holds it.
// Nothing here waits on the clock; the PLL tracking reads one of the
// test's own where a group sets it.
//
// Scenario 0 runs every group. The scenarios after it each end the radio, or
// make `radio_bringup` answer a difference, on purpose: 1 reads the ROM's
// delay rate as 80 in the ROM's word and in `ets_get_cpu_frequency`, 2 has a
// ROM word differ from the ROM's image, 3 and 4 enable the PHY with no memory
// left for its lock and for its calibration data, 5 and 6 read the rate as 80
// in the ROM's word alone and in `ets_get_cpu_frequency` alone, and 7 writes
// into memory the bring-up guards, which it reports.

#include <stddef.h>
#include <stdint.h>

#include "../../drivers/svc-radio-esp32s3/src/tables.c"
#include "../../drivers/svc-radio-esp32s3/src/bringup.h"
#include "../../drivers/svc-radio-esp32s3/src/format.h"
#include "../../drivers/svc-radio-esp32s3/src/phy.h"
#include "../../drivers/svc-radio-esp32s3/src/platform.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"

// `phy.c` is part of this program, with its `radio_free` watched: the
// calibration data the PHY is given is freed once the PHY has copied it, and
// the first thing that tells it is the free.
static const void *last_freed;
static uint32_t frees;

static void watched_free(void *block) {
    last_freed = block;
    frees = frees + 1;
    (radio_free)(block);
}

// And with the clock its tracking reads in the test's hands when it asks:
// the tracking's period is a second, and a test does not wait one.
static int fake_now_on;
static uint64_t fake_now;

static uint64_t phy_now_us(void) {
    return fake_now_on ? fake_now : radio_now_us();
}

#define radio_free(block) watched_free(block)
#define radio_now_us() phy_now_us()
#include "../../drivers/svc-radio-esp32s3/src/phy.c"
#undef radio_now_us
#undef radio_free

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
        out("SOS radiophy: FAIL ");
        out(what);
        out("\n");
    }
}

static uint32_t total_failed;

static void end_group(const char *name) {
    out("SOS radiophy: ");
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

static int same(const char *a, const char *b) {
    uint32_t i = 0;
    while (a[i] != '\0' && a[i] == b[i]) {
        i = i + 1;
    }
    return a[i] == b[i];
}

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

static char ring_text[2048];

// The ring's contents as a string, emptying it.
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

// ---- What the PHY library and the ROM are here ----------------------------

// What the library was asked, in order.
enum {
    E_PUTC1 = 1, E_PUTC2, E_VERSION, E_PARAM, E_USB, E_REGISTER, E_WAKEUP,
    E_CLOSE, E_TSENS, E_WIFI_SET,
};

static uint32_t trace[48];
static uint32_t trace_len;

static void note(uint32_t event, uint32_t argument) {
    if (trace_len < sizeof trace / sizeof trace[0]) {
        trace[trace_len] = event | (argument << 8);
        trace_len = trace_len + 1;
    }
}

// Does the trace hold exactly these events? Each is an event or an event with
// its argument in the next byte up.
static int trace_is(const uint32_t *want, uint32_t count) {
    if (trace_len != count) {
        return 0;
    }
    for (uint32_t i = 0; i < count; i = i + 1) {
        if (trace[i] != want[i]) {
            return 0;
        }
    }
    return 1;
}

// The calls the track timer's code makes: not events of the trace, since
// whether the first enable tracks depends on how long the machine has run.
static uint32_t tracked_calls;
static int tracked_wifi;
static int tracked_ble;

// The registers `clock.c` writes: the Wi-Fi clock register and the reset
// register, and each write.
static uint32_t clock_register;
static uint32_t reset_register;
static uint32_t writes[16][2];
static uint32_t write_count;

static uint32_t fake_read(uintptr_t address) {
    return address == RADIO_WIFI_CLK_EN_REG ? clock_register : reset_register;
}

static void fake_write(uintptr_t address, uint32_t value) {
    if (write_count < 16) {
        writes[write_count][0] = (uint32_t)address;
        writes[write_count][1] = value;
        write_count = write_count + 1;
    }
    if (address == RADIO_WIFI_CLK_EN_REG) {
        clock_register = value;
    } else {
        reset_register = value;
    }
}

static int clock_is_on(void) {
    return (clock_register & RADIO_WIFI_CLK_COMMON_MASK) ==
           RADIO_WIFI_CLK_COMMON_MASK;
}

// The library.
static char version_text[] = "fake,0123abcd,Jan  1 2000,00:00:00";
static esp_phy_calibration_data_t *calibration_given;
static const esp_phy_init_data_t *init_given;
static int calibration_zeroed;
static int clock_on_at_register;
static int register_calls;

char *get_phy_version_str(void) {
    note(E_VERSION, 0);
    return version_text;
}

void phy_init_param_set(uint8_t combo) {
    note(E_PARAM, combo);
}

void phy_bbpll_en_usb(int enable) {
    note(E_USB, (uint32_t)enable);
}

int register_chipv7_phy(const esp_phy_init_data_t *init_data,
                        esp_phy_calibration_data_t *calibration,
                        esp_phy_calibration_mode_t mode) {
    note(E_REGISTER, (uint32_t)mode);
    register_calls = register_calls + 1;
    init_given = init_data;
    calibration_given = calibration;
    clock_on_at_register = clock_is_on();
    calibration_zeroed = 1;
    const uint8_t *bytes = (const uint8_t *)calibration;
    for (uint32_t i = 0; i < sizeof *calibration; i = i + 1) {
        if (bytes[i] != 0) {
            calibration_zeroed = 0;
        }
    }
    // The library's own log, through the hook the radio gives it.
    phy_printf("cal: mode %d, init data %02x%02x\n", (int)mode,
               init_data->params[2], init_data->params[3]);
    return 0;
}

void phy_wakeup_init(void) {
    note(E_WAKEUP, 0);
}

void phy_close_rf(void) {
    note(E_CLOSE, 0);
}

void phy_xpd_tsens(void) {
    note(E_TSENS, 0);
}

void phy_param_track_tot(int wifi, int ble) {
    tracked_calls = tracked_calls + 1;
    tracked_wifi = wifi;
    tracked_ble = ble;
}

void phy_wifi_enable_set(uint8_t enable) {
    note(E_WIFI_SET, enable);
}

// The ROM.
static radio_rom_putc_fn putc1_given;
// `ets_get_cpu_frequency`'s answer, and the ROM's own word (`s_ticks_per_us`),
// which the two scenarios that read one of them wrong set apart.
static uint32_t fake_rate = 240;
static uint32_t fake_word_rate = 240;

void ets_install_putc1(radio_rom_putc_fn function) {
    note(E_PUTC1, 0);
    putc1_given = function;
}

void ets_install_putc2(radio_rom_putc_fn function) {
    note(E_PUTC2, function == NULL);
}

uint32_t ets_get_cpu_frequency(void) {
    return fake_rate;
}

// The ROM's words, as the ROM's image has them but for the one scenario 2
// changes.
static int word_differs;

// Scenario 7's guarded block, and the switch that has the reader write in it
// once, as the radio's first stage reads the delay rate.
#if defined(__XTENSA__)
extern char SOS_REGION_BASE[];
#endif
static uint32_t guarded[128] __attribute__((aligned(4)));
static int guard_write_at_read;

// Scenario 8: the reader writes a word at this address (the memory the
// radio's own arming guards) instead.
static volatile uint32_t *gap_write;

static uint32_t rom_reader(uintptr_t address) {
    if (address == RADIO_ROM_TICKS_WORD) {
        if (guard_write_at_read) {
            guard_write_at_read = 0;
            guarded[5] = 0xdeadbeef;
        }
        if (gap_write != NULL) {
            *gap_write = 0xdeadbeef;
            gap_write = NULL;
        }
        return fake_word_rate;
    }
    for (uint32_t i = 0; i < RADIO_ROM_WORDS; i = i + 1) {
        const struct radio_rom_word *w = radio_rom_word(i);
        if (w->address == address) {
            return word_differs && i == 3 ? w->initial + 4 : w->initial;
        }
    }
    return 0;
}

// The efuse block the MAC is read from: the registers at 0x44 and 0x48.
static uint32_t efuse_block[0x20];

// ---- Formatted output -----------------------------------------------------

static int formatted(const char *want, const char *format, ...) {
    char text[96];
    va_list args;
    va_start(args, format);
    int n = radio_vsnprintf(text, sizeof text, format, args);
    va_end(args);
    return same(text, want) && n == (int)length(want);
}

static void format_group(void) {
    check("format: plain text", formatted("plain", "plain"));
    check("format: %d", formatted("0 -5 2147483647 -2147483648", "%d %d %d %d",
                                  0, -5, 2147483647, (int)0x80000000u));
    check("format: %u", formatted("4294967295 0", "%u %u", 4294967295u, 0u));
    check("format: %x and %X", formatted("deadbeef DEADBEEF 0 a A",
                                         "%x %X %x %x %X", 0xdeadbeefu,
                                         0xdeadbeefu, 0u, 10u, 10u));
    check("format: width pads on the left", formatted("   42|  -42|12345|",
                                                      "%5d|%5d|%2d|", 42, -42,
                                                      12345));
    check("format: zero padding", formatted("00042 -0042 0000beef 007 05 -7",
                                            "%05d %05d %08x %03d %02d %01d",
                                            42, -42, 0xbeefu, 7, 5, -7));
    check("format: zero padding is of the digits", formatted("AB 05 FFFFFFFF",
                                                             "%02X %02X %02X",
                                                             0xabu, 5u,
                                                             0xffffffffu));
    check("format: a width with a leading zero is the flag and then the "
          "width", formatted("0000000042", "%010d", 42));
    check("format: strings", formatted("abc|  abc|abc|", "%s|%5s|%2s|", "abc",
                                       "abc", "abc"));
    check("format: an empty string", formatted("[]", "[%s]", ""));
    check("format: a long is a word", formatted("-1 4294967295 ff 0A",
                                                "%ld %lu %lx %02lX", -1l,
                                                4294967295ul, 255ul, 10ul));

    // A conversion it does not know ends the output there, as it was
    // written, and the arguments after it are not read: the `%s` that would
    // follow is not given its pointer.
    check("format: an unknown conversion ends the output with its text",
          formatted("v=%q", "v=%q%s tail", "never read"));
    check("format: a float conversion is one it does not know",
          formatted("<%f", "<%f>", 1.5) && formatted("<%e", "<%e>", 1.5));
    check("format: characters, integers by `i`, pointers and a percent",
          formatted("x 7 -7 0x1f (nil) 100%", "%c %i %i %p %p 100%%", 'x', 7,
                    -7, (void *)0x1f, (void *)0));
    check("format: left justification",
          formatted("[7    ]|[ab   ]|[-7   ]|[x ]", "[%-5d]|[%-5s]|[%-5d]|[%-2c]",
                    7, "ab", -7, 'x'));
    check("format: a precision is the least digits of a number",
          formatted("[007]|[0042]|[12345]|[-007]|[ 007]",
                    "[%.3d]|[%.4u]|[%.3d]|[%.3d]|[%4.3d]", 7, 42u, 12345, -7,
                    7));
    check("format: and the most characters of a string",
          formatted("[abc]|[ab]|[]|[abc]", "[%.3s]|[%.*s]|[%.0s]|[%.9s]",
                    "abcdef", 2, "abcdef", "abc", "abc"));
    check("format: a width or a precision of `*` is an argument",
          formatted("[   42]|[42   ]|[0042]", "[%*d]|[%*d]|[%.*d]", 5, 42, -5,
                    42, 4, 42));
    check("format: a precision turns the zero flag off",
          formatted("[    007]", "[%07.3d]", 7));
    check("format: two words with `ll`, a half with `h`",
          formatted("4294967296 -4294967296 ffffffffff -1 255",
                    "%llu %lld %llx %hd %hhu", 4294967296ull,
                    -4294967296ll, 0xffffffffffull, -1, 255));
    check("format: 64 bits of the largest",
          formatted("18446744073709551615 -9223372036854775808",
                    "%llu %lld", 0xffffffffffffffffull,
                    (long long)0x8000000000000000ull));
    check("format: a size is a word", formatted("5 ff", "%zu %zx", (size_t)5,
                                                (size_t)255));
    check("format: with a width in the text it ends on",
          formatted("a%5q", "a%5q%d", 1));
    check("format: a lone percent at the end stands", formatted("50%", "50%"));
    {
        char text[16];
        int n = radio_snprintf(text, sizeof text, "x%qy");
        check("format: the answer is the length written",
              n == 3 && same(text, "x%q"));
    }

    // The bound: the output is cut at `cap - 1` and ends in 0, and the answer
    // is the length the whole output has.
    char small[5];
    int n = radio_snprintf(small, sizeof small, "%s", "abcdefgh");
    check("format: the bound cuts the text", same(small, "abcd") && n == 8);
    n = radio_snprintf(small, sizeof small, "%d", 123456);
    check("format: and a number", same(small, "1234") && n == 6);
    n = radio_snprintf(small, 0, "%s", "abcdefgh");
    check("format: a bound of 0 writes nothing and still counts", n == 8);
    small[0] = 'z';
    n = radio_snprintf(small, 1, "%d", 123);
    check("format: a bound of 1 holds the terminator alone",
          small[0] == '\0' && n == 3);

    // What the PHY library's version call gives it: four arguments after the
    // format, all in registers on the part's calling convention and the first
    // of the ones that do not fit the named two.
    char version[64];
    n = sprintf(version, "%d,%s,%s,%s", 4670, "8582a7fd", "Feb 10 2025",
                "20:13:11");
    check("format: sprintf, the library's version call",
          same(version, "4670,8582a7fd,Feb 10 2025,20:13:11") && n == 34);
    // And the Wi-Fi library's NVS key name.
    n = sprintf(version, "ESP_%02X%02X%02X", 0x1u, 0xabu, 0xcdu);
    check("format: sprintf, the library's key names",
          same(version, "ESP_01ABCD") && n == 10);
    end_group("format");
}

// ---- The modem's clock and reset ------------------------------------------

static void clock_group(void) {
    radio_reg_set(fake_read, fake_write);
    clock_register = 0x20;
    reset_register = 0x30;
    write_count = 0;

    wifi_bt_common_module_enable();
    check("clock: the first enable sets the common clock bits",
          clock_register == (0x20 | RADIO_WIFI_CLK_COMMON_MASK) &&
          write_count == 1 && writes[0][0] == RADIO_WIFI_CLK_EN_REG);
    check("clock: and touches nothing else", reset_register == 0x30);
    wifi_bt_common_module_enable();
    check("clock: a second enable writes nothing", write_count == 1);
    wifi_bt_common_module_disable();
    check("clock: one disable of two leaves the bits", write_count == 1 &&
          clock_is_on());
    wifi_bt_common_module_disable();
    check("clock: the last disable clears them and no others",
          clock_register == 0x20 && write_count == 2);

    write_count = 0;
    wifi_module_enable();
    check("clock: the Wi-Fi module's enable writes both registers back as they "
          "were (the S3 gives its own bit no mask)",
          write_count == 2 && clock_register == 0x20 &&
          reset_register == 0x30 &&
          writes[0][0] == RADIO_WIFI_CLK_EN_REG &&
          writes[1][0] == RADIO_WIFI_RST_EN_REG);
    write_count = 0;
    wifi_module_disable();
    check("clock: and so does its disable", write_count == 2 &&
          clock_register == 0x20 && reset_register == 0x30);

    write_count = 0;
    radio_wifi_reset_mac_registers();
    check("clock: the MAC's reset sets the reset bit and then clears it",
          write_count == 2 && writes[0][0] == RADIO_WIFI_RST_EN_REG &&
          writes[0][1] == (0x30 | RADIO_WIFIMAC_RST) &&
          writes[1][0] == RADIO_WIFI_RST_EN_REG && writes[1][1] == 0x30);
    check("clock: other reset bits are as they were",
          reset_register == 0x30);

    // Through the table, as the library calls them.
    write_count = 0;
    ((void (*)(void))g_wifi_osi_funcs._wifi_reset_mac)();
    check("clock: the table's reset is the MAC's reset", write_count == 2);
    ((void (*)(void))g_wifi_osi_funcs._wifi_clock_enable)();
    ((void (*)(void))g_wifi_osi_funcs._wifi_clock_disable)();
    check("clock: the table's clock entries are the module's",
          write_count == 6);
    write_count = 0;
    ((void (*)(void))g_wifi_osi_funcs._wifi_rtc_enable_iso)();
    ((void (*)(void))g_wifi_osi_funcs._wifi_rtc_disable_iso)();
    check("clock: the isolation entries do nothing without MAC and baseband "
          "power-down", write_count == 0);
    end_group("clock");
}

// ---- The modem's clocks as the system leaves them --------------------------

static uint32_t sysclk_regs[3];

static uint32_t sysclk_index(uintptr_t address) {
    return address == RADIO_WIFI_CLK_EN_REG ? 0
           : address == RADIO_BT_LPCK_DIV_INT_REG ? 1 : 2;
}

static uint32_t sysclk_read(uintptr_t address) {
    return sysclk_regs[sysclk_index(address)];
}

static void sysclk_write(uintptr_t address, uint32_t value) {
    if (write_count < 16) {
        writes[write_count][0] = (uint32_t)address;
        writes[write_count][1] = value;
        write_count = write_count + 1;
    }
    sysclk_regs[sysclk_index(address)] = value;
}

// What ESP-IDF's start-up does to the modem's clocks, which the radio does
// before Wi-Fi starts: the S3 boots with the MAC's clock gated.
static void sysclk_group(void) {
    radio_reg_set(sysclk_read, sysclk_write);
    sysclk_regs[0] = 0xffff0000u | RADIO_WIFI_CLK_OFF;
    sysclk_regs[1] = 0x12345ABCu;
    sysclk_regs[2] = 0x0e000123u;
    write_count = 0;
    radio_wifi_clock_init();
    check("sysclk: the modem's on-for-good clock bits are set and the three "
          "it switches off are cleared, the others as they were",
          sysclk_regs[0] == (((0xffff0000u | RADIO_WIFI_CLK_OFF) &
                              ~RADIO_WIFI_CLK_OFF) | RADIO_WIFI_CLK_ON));
    check("sysclk: the MAC's clock bits are in them",
          (sysclk_regs[0] & 0x00FB9FCFu) == 0x00FB9FCFu &&
          RADIO_WIFI_CLK_ON == 0x00FB9FCFu && RADIO_WIFI_CLK_OFF == 0x3020u);
    check("sysclk: the light-sleep divider is 0 and its other bits stay",
          sysclk_regs[1] == 0x12345000u);
    check("sysclk: its clock is the RTC slow clock alone, the rest as they were",
          sysclk_regs[2] == ((0x0e000123u & ~0x0f000000u) | 0x01000000u));
    check("sysclk: all of it is the S3's addresses",
          RADIO_WIFI_CLK_EN_REG == 0x60026014u &&
          RADIO_BT_LPCK_DIV_INT_REG == 0x600C0028u &&
          RADIO_BT_LPCK_DIV_FRAC_REG == 0x600C002Cu);
    radio_reg_set(fake_read, fake_write);
    end_group("sysclk");
}

// ---- The modem's power domain ---------------------------------------------

// The four registers the domain's power-up reads and writes: RTC_CNTL's
// `DIG_PWC` and `DIG_ISO`, and SYSCON's reset and clock registers.
static uint32_t domain_regs[4];

static uint32_t domain_index(uintptr_t address) {
    return address == RADIO_RTC_DIG_PWC_REG ? 0
           : address == RADIO_RTC_DIG_ISO_REG ? 1
           : address == RADIO_WIFI_RST_EN_REG ? 2 : 3;
}

static uint32_t domain_read(uintptr_t address) {
    return domain_regs[domain_index(address)];
}

static void domain_write(uintptr_t address, uint32_t value) {
    if (write_count < 16) {
        writes[write_count][0] = (uint32_t)address;
        writes[write_count][1] = value;
        write_count = write_count + 1;
    }
    domain_regs[domain_index(address)] = value;
}

static void domain_group(void) {
    radio_reg_set(domain_read, domain_write);
    domain_regs[0] = RADIO_RTC_WIFI_FORCE_PD | 0x5;
    domain_regs[1] = RADIO_RTC_WIFI_FORCE_ISO | 0x6;
    domain_regs[2] = 0x4020;
    domain_regs[3] = 0x20;
    write_count = 0;

    esp_wifi_power_domain_on();
    check("domain: the first power-up clears the force-off and the isolation, "
          "and nothing else of those registers",
          domain_regs[0] == 0x5 && domain_regs[1] == 0x6);
    check("domain: the modem's reset is pulsed and left as it was",
          domain_regs[2] == 0x4020 && write_count == 6 &&
          writes[2][0] == RADIO_WIFI_RST_EN_REG &&
          writes[2][1] == (0x4020 | RADIO_MODEM_RESET_WHEN_PU) &&
          writes[3][0] == RADIO_WIFI_RST_EN_REG && writes[3][1] == 0x4020);
    check("domain: the power comes before the reset, the isolation after it",
          writes[0][0] == RADIO_RTC_DIG_PWC_REG &&
          writes[4][0] == RADIO_RTC_DIG_ISO_REG);
    check("domain: the common clock it needed is given back",
          domain_regs[3] == 0x20 &&
          writes[1][1] == (0x20 | RADIO_WIFI_CLK_COMMON_MASK) &&
          writes[5][0] == RADIO_WIFI_CLK_EN_REG);
    check("domain: the reset bits are the modem's",
          RADIO_MODEM_RESET_WHEN_PU == 0x2a1fu);

    esp_wifi_bt_power_domain_on();
    check("domain: a second user writes nothing", write_count == 6);
    esp_wifi_power_domain_off();
    check("domain: one off of two writes nothing", write_count == 6 &&
          domain_regs[0] == 0x5);
    esp_wifi_bt_power_domain_off();
    check("domain: the last off isolates and then powers down",
          write_count == 8 &&
          writes[6][0] == RADIO_RTC_DIG_ISO_REG &&
          writes[7][0] == RADIO_RTC_DIG_PWC_REG &&
          domain_regs[1] == (0x6 | RADIO_RTC_WIFI_FORCE_ISO) &&
          domain_regs[0] == (0x5 | RADIO_RTC_WIFI_FORCE_PD));
    radio_reg_set(fake_read, fake_write);
    end_group("domain");
}

// ---- The PHY library's print hooks ----------------------------------------

static void print_group(void) {
    take_ring();
    int n = phy_printf("calibrating %d\n", 5);
    check("print: the answer is the text's length", n == 14);
    take_ring();
    check("print: a line is behind the tag, newline cut",
          same(ring_text, "phy: calibrating 5\n"));

    phy_printf("\n");
    phy_printf("   \r\n");
    take_ring();
    check("print: a line of nothing is not logged", same(ring_text, ""));

    phy_printf("x\n");
    take_ring();
    check("print: a line of one character is not logged either, as in "
          "ESP-IDF", same(ring_text, ""));

    phy_printf("ab  \n");
    take_ring();
    check("print: trailing spaces and newlines are cut",
          same(ring_text, "phy: ab\n"));

    char long_line[100];
    for (uint32_t i = 0; i < sizeof long_line - 1; i = i + 1) {
        long_line[i] = 'a';
    }
    long_line[sizeof long_line - 1] = '\0';
    n = phy_printf("%s", long_line);
    take_ring();
    check("print: the text is cut at 78 characters and the answer is whole",
          n == 99 && length(ring_text) == 5 + 78 + 1 &&
          ring_text[5] == 'a' && ring_text[5 + 77] == 'a' &&
          ring_text[5 + 78] == '\n');

    rtc_printf("rtc says %s\n", "hello");
    take_ring();
    check("print: the RTC's hook has its own tag",
          same(ring_text, "rtc: rtc says hello\n"));

    // A call inside a section only appends: nothing is written out there.
    radio_cs_enter();
    phy_printf("inside a section\n");
    int in_section = radio_in_section();
    radio_cs_leave();
    take_ring();
    check("print: legal inside a section", in_section &&
          same(ring_text, "phy: inside a section\n"));

    // A ring more than a kilobyte full is written out by the call that made
    // it so, unless the call is in a section, which has nothing to park on:
    // there it stays in the ring, and a call after the section writes it.
    // Each line is 5 + 70 + 1 characters.
    char filler[71];
    for (uint32_t i = 0; i < 70; i = i + 1) {
        filler[i] = (char)('a' + i % 26);
    }
    filler[70] = '\0';
    radio_cs_enter();
    for (uint32_t i = 0; i < 16; i = i + 1) {
        phy_printf("%s", filler);
    }
    uint32_t held = radio_log_pending();
    in_section = radio_in_section();
    radio_cs_leave();
    check("print: a ring over a kilobyte full is left alone in a section",
          in_section && held == 16 * 76);
    phy_printf("%s", filler);
    check("print: and written out by the next call outside one",
          radio_log_pending() == 0);
    for (uint32_t i = 0; i < 20; i = i + 1) {
        phy_printf("%s", filler);
    }
    check("print: a ring more than half full is written out",
          radio_log_pending() <= 1024);
    take_ring();
    end_group("print");
}

// ---- The bring-up's lines -------------------------------------------------

// A line the bring-up makes that is longer than its buffer is cut, not read
// past: a name of 200 characters in a ROM word's line leaves one of 159, which
// the case holds on the console (`RADIO_PHY_CLEAN`).
static void say_group(void) {
    char name[201];
    for (uint32_t i = 0; i < 200; i = i + 1) {
        name[i] = 'w';
    }
    name[200] = '\0';
    radio_bringup_set_reader(rom_reader);
    int same_word = radio_rom_word_check(name, radio_rom_word(0));
    check("say: the line is made whatever its length", same_word);
    radio_bringup_set_reader(NULL);
    end_group("say");
}

// ---- The bring-up ---------------------------------------------------------

static int bringup_answer;
static int mutex_ready;

static void bringup_group(void) {
    // Memory that has held other bytes, so a calibration buffer that was not
    // zeroed reads nonzero.
    uint8_t *dirty = radio_malloc_internal(4096);
    for (uint32_t i = 0; i < 4096; i = i + 1) {
        dirty[i] = 0xaa;
    }
    radio_free(dirty);
    efuse_block[0x44 / 4] = 0x00123456;
    efuse_block[0x48 / 4] = 0x00005254;
    radio_efuse_set_base(efuse_block);
    radio_bringup_set_reader(rom_reader);
    trace_len = 0;
    bringup_answer = radio_bringup();
    const uint32_t first_cycle[] = {
        E_PUTC1, E_PUTC2 | (1u << 8),
        E_VERSION, E_PARAM | (1u << 8), E_USB | (1u << 8),
        E_REGISTER | (PHY_RF_CAL_FULL << 8), E_WIFI_SET | (1u << 8),
        E_VERSION,
        E_WIFI_SET, E_CLOSE, E_TSENS,
    };
    check("bring-up: every ROM word is as the ROM has it", bringup_answer == 0);
    check("bring-up: the ROM's output is the radio's before any library call, "
          "then the calibration is a full one with the library's init data, "
          "the Wi-Fi's receive on, the version asked again, the PHY closed",
          trace_is(first_cycle, sizeof first_cycle / sizeof first_cycle[0]));
    check("bring-up: the ROM's output is the ring's", putc1_given == radio_rom_putc);
    check("bring-up: the library was given the compiled-in init data",
          init_given == &phy_init_data);
    check("bring-up: the init data holds the part's transmit powers",
          phy_init_data.params[2] == 0x50 && phy_init_data.params[7] == 0x48 &&
          phy_init_data.params[111] == 0x74 && phy_init_data.params[127] == 0);
    check("bring-up: the calibration data was zeroed and the clock was on",
          calibration_zeroed && clock_on_at_register && calibration_given != NULL);
    check("bring-up: one calibration", register_calls == 1 &&
          radio_phy_calibrated());
    check("bring-up: the calibration data was freed once the PHY had it",
          calibration_given != NULL && last_freed == calibration_given &&
          frees >= 1);
    check("bring-up: the modem clock is off again", !clock_is_on());
    check("bring-up: and no modem is enabled", phy_get_modem_flag() == 0);
    end_group("bring-up");
}

static uint32_t internal_blocks(void) {
    struct radio_arena_stats stats;
    radio_mem_stats(RADIO_ARENA_INTERNAL, &stats);
    return stats.blocks;
}

static void phy_group(void) {
    // The blocks the arena holds with no modem enabled: the enable makes the
    // tracking timer's record and the last disable gives it back.
    uint32_t idle_blocks = internal_blocks();

    // After one calibration, an enable is a wake-up.
    trace_len = 0;
    esp_phy_enable(PHY_MODEM_WIFI);
    const uint32_t wake[] = {E_WAKEUP};
    check("phy: a later enable wakes the PHY and does not calibrate",
          trace_is(wake, 1) && register_calls == 1 && clock_is_on());
    check("phy: the Wi-Fi's flag is set", phy_get_modem_flag() == PHY_MODEM_WIFI);
    check("phy: the tracking timer has a record of its own again",
          internal_blocks() == idle_blocks + 1);
    check("phy: the PLL tracking timer runs", radio_timer_armed() == 1);

    trace_len = 0;
    esp_phy_enable(PHY_MODEM_BT);
    check("phy: a second modem enables nothing", trace_len == 0 &&
          phy_get_modem_flag() == (PHY_MODEM_WIFI | PHY_MODEM_BT));
    esp_phy_disable(PHY_MODEM_WIFI);
    check("phy: the first of two to disable closes nothing", trace_len == 0 &&
          clock_is_on() && phy_get_modem_flag() == PHY_MODEM_BT &&
          radio_timer_armed() == 1);

    // The PLL tracking, as its timer's callback does it, for each modem kind.
    tracked_calls = 0;
    radio_phy_track_pll_tick(NULL);
    check("phy: tracking tracks the Bluetooth modem alone",
          tracked_calls == 1 && tracked_wifi == 0 && tracked_ble == 1);
    esp_phy_enable(PHY_MODEM_WIFI);
    tracked_calls = 0;
    radio_phy_track_pll_tick(NULL);
    check("phy: and both when both are on", tracked_calls == 1 &&
          tracked_wifi == 1 && tracked_ble == 1);
    esp_phy_disable(PHY_MODEM_BT);
    tracked_calls = 0;
    radio_phy_track_pll_tick(NULL);
    check("phy: and the Wi-Fi's alone", tracked_calls == 1 &&
          tracked_wifi == 1 && tracked_ble == 0);

    trace_len = 0;
    esp_phy_disable(PHY_MODEM_WIFI);
    const uint32_t close[] = {E_CLOSE, E_TSENS};
    check("phy: the last disable closes the RF and the temperature sensor",
          trace_is(close, 2) && !clock_is_on() &&
          phy_get_modem_flag() == 0 && radio_timer_armed() == 0);
    check("phy: and gives the tracking timer's record back",
          internal_blocks() == idle_blocks);

    // Through the Wi-Fi table, as the library enables and disables.
    trace_len = 0;
    ((void (*)(void))g_wifi_osi_funcs._phy_enable)();
    ((void (*)(void))g_wifi_osi_funcs._phy_disable)();
    const uint32_t through[] = {
        E_WAKEUP, E_WIFI_SET | (1u << 8), E_WIFI_SET, E_CLOSE, E_TSENS,
    };
    check("phy: the table's enable enables the Wi-Fi modem and then its "
          "receive, and its disable the receive and then the modem",
          trace_is(through, 5));
    check("phy: the table's country call has nothing to do and says it did it",
          ((int32_t (*)(const char *))
               g_wifi_osi_funcs._phy_update_country_info)("CA") == 0);

    // The tracking an enable makes when a modem has gone a period without
    // it, on a clock of the test's. The timer that would track on its own is
    // disarmed, so only the enables' own tracking is counted.
    fake_now_on = 1;
    fake_now = 1000000000u;
    tracked_calls = 0;
    esp_phy_enable(PHY_MODEM_WIFI);
    radio_timer_disarm(track_timer);
    check("phy: a first enable tracks, the Wi-Fi having gone a period without "
          "it", tracked_calls == 1 && tracked_wifi == 1 && tracked_ble == 0);
    tracked_calls = 0;
    esp_phy_enable(PHY_MODEM_BT);
    check("phy: a second modem's enable tracks both, the Bluetooth having "
          "gone a period without it", tracked_calls == 1 &&
          tracked_wifi == 1 && tracked_ble == 1);
    tracked_calls = 0;
    esp_phy_enable(PHY_MODEM_WIFI);
    esp_phy_enable(PHY_MODEM_BT);
    check("phy: an enable tracks nothing when neither has gone a period",
          tracked_calls == 0);
    fake_now = fake_now + RADIO_PHY_TRACK_PLL_US;
    esp_phy_enable(PHY_MODEM_BT);
    check("phy: nor when a period has not quite passed", tracked_calls == 0);
    fake_now = fake_now + 1;
    esp_phy_enable(PHY_MODEM_BT);
    check("phy: and tracks once it has", tracked_calls == 1 &&
          tracked_wifi == 1 && tracked_ble == 1);
    esp_phy_disable(PHY_MODEM_WIFI);
    fake_now = fake_now + RADIO_PHY_TRACK_PLL_US + 1;
    tracked_calls = 0;
    esp_phy_enable(PHY_MODEM_BT);
    check("phy: the Bluetooth alone, when it alone is enabled",
          tracked_calls == 1 && tracked_wifi == 0 && tracked_ble == 1);
    esp_phy_disable(PHY_MODEM_BT);
    fake_now_on = 0;
    check("phy: and the clock is back to the machine's",
          phy_get_modem_flag() == 0);
    end_group("phy");
}

// ---- The Wi-Fi table, for `wifi_test.c` -----------------------------------

extern int32_t radio_wifi_test(void);

void test_table_post(int32_t id, const void *data, uint32_t size) {
    ((int32_t (*)(const char *, int32_t, void *, size_t, uint32_t))
         g_wifi_osi_funcs._event_post)("WIFI_EVENT", id, (void *)data, size, 0);
}

int32_t test_table_coex_init(void) {
    return ((int32_t (*)(void))g_wifi_osi_funcs._coex_init)();
}

void test_table_phy_enable(void) {
    ((void (*)(void))g_wifi_osi_funcs._phy_enable)();
}

void test_table_phy_disable(void) {
    ((void (*)(void))g_wifi_osi_funcs._phy_disable)();
}

uint32_t test_clock_register(void) {
    return clock_register;
}

void test_clock_register_set(uint32_t value) {
    clock_register = value;
}

const void *test_osi_funcs(void) {
    return &g_wifi_osi_funcs;
}

const void *test_coex_funcs(void) {
    return &g_coex_adapter_funcs;
}

// ---- The scenarios --------------------------------------------------------

// Take every block of the internal arena that allocations of 64 bytes, then of
// 8, can get, and give a 64-byte one back when asked: room for a small object
// and no more.
static void *taken[4096];
static uint32_t taken_count;

static void fill_arena(int give_one_back) {
    static const uintptr_t sizes[] = {64, 8};
    void *spare = NULL;
    for (uint32_t k = 0; k < 2; k = k + 1) {
        while (taken_count < sizeof taken / sizeof taken[0]) {
            void *block = radio_malloc_internal(sizes[k]);
            if (block == NULL) {
                break;
            }
            if (k == 0 && spare == NULL) {
                spare = block;
            } else {
                taken[taken_count] = block;
                taken_count = taken_count + 1;
            }
        }
    }
    if (give_one_back) {
        radio_free(spare);
    }
}

int32_t radio_phy_test(int32_t scenario) {
    radio_set_stop_hook(radio_log_drain);
    radio_reg_set(fake_read, fake_write);
    switch (scenario) {
    case 1:
        fake_rate = 80;
        fake_word_rate = 80;
        efuse_block[0x44 / 4] = 0x00123456;
        efuse_block[0x48 / 4] = 0x00005254;
        radio_efuse_set_base(efuse_block);
        radio_bringup_set_reader(rom_reader);
        radio_bringup();
        out("SOS radiophy: the bring-up went on at the wrong rate\n");
        return 1;
    case 2:
        word_differs = 1;
        efuse_block[0x44 / 4] = 0x00123456;
        efuse_block[0x48 / 4] = 0x00005254;
        radio_efuse_set_base(efuse_block);
        radio_bringup_set_reader(rom_reader);
        if (radio_bringup() == 0) {
            out("SOS radiophy: a ROM word that differs was not reported\n");
            return 1;
        }
        out("SOS radiophy: the bring-up answered the difference\n");
        return 0;
    case 3:
        // No room for the PHY's lock: the enable stops.
        fill_arena(0);
        esp_phy_enable(PHY_MODEM_WIFI);
        out("SOS radiophy: the enable went on with no memory for its lock\n");
        return 1;
    case 4:
        // Room for the lock and none for the calibration data.
        fill_arena(1);
        esp_phy_enable(PHY_MODEM_WIFI);
        out("SOS radiophy: the enable went on with no memory for the "
            "calibration data\n");
        return 1;
    case 5:
        // The ROM's word alone reads wrong.
        fake_word_rate = 80;
        efuse_block[0x44 / 4] = 0x00123456;
        efuse_block[0x48 / 4] = 0x00005254;
        radio_efuse_set_base(efuse_block);
        radio_bringup_set_reader(rom_reader);
        radio_bringup();
        out("SOS radiophy: the bring-up went on at the wrong word\n");
        return 1;
    case 6:
        // `ets_get_cpu_frequency` alone reads wrong.
        fake_rate = 80;
        efuse_block[0x44 / 4] = 0x00123456;
        efuse_block[0x48 / 4] = 0x00005254;
        radio_efuse_set_base(efuse_block);
        radio_bringup_set_reader(rom_reader);
        radio_bringup();
        out("SOS radiophy: the bring-up went on at the wrong frequency\n");
        return 1;
    case 7:
        // A write into the guarded range during stage 1, reported before the
        // next stage and counted in the guard's last line.
        guard_write_at_read = 1;
        radio_guard_arm_range(guarded, 1);
        efuse_block[0x44 / 4] = 0x00123456;
        efuse_block[0x48 / 4] = 0x00005254;
        radio_efuse_set_base(efuse_block);
        radio_bringup_set_reader(rom_reader);
        radio_bringup();
        out("SOS radiophy: the guard run ended\n");
        return 0;
#if defined(__XTENSA__)
    case 8:
        // The radio's own arming (`radio_guard_arm`) guards the gap below its
        // region, which the image leaves unused; a write into it is reported
        // before the next stage, and the gap is the whole of what is guarded.
        radio_guard_arm();
        gap_write = (volatile uint32_t *)(SOS_REGION_BASE - 0x800 + 20);
        efuse_block[0x44 / 4] = 0x00123456;
        efuse_block[0x48 / 4] = 0x00005254;
        radio_efuse_set_base(efuse_block);
        radio_bringup_set_reader(rom_reader);
        radio_bringup();
        out("SOS radiophy: the gap run ended\n");
        return 0;
#endif
    default:
        break;
    }
    format_group();
    print_group();
    clock_group();
    domain_group();
    sysclk_group();
    say_group();
    bringup_group();
    phy_group();
    if (radio_wifi_test() != 0) {
        total_failed = total_failed + 1;
    }
    out("SOS radiophy: done\n");
    return total_failed == 0 ? 0 : 1;
}
