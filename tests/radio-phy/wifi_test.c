// The radio's Wi-Fi start, scan and stop (`wifi.c`, `scanrun.c`), driven with
// the Wi-Fi library and the coexistence library stood in for by functions of
// this file that write down what they were asked and answer what a group
// tells them to. It runs inside `radio_phy_test` (`phy_test.c`), whose
// stand-ins for the PHY library and the ROM it uses: `radio_wifi_test` is its
// last group.
//
// Every group prints `SOS radiophy: GROUP: ok`, or each check it failed. The
// scan's own transcript is held in a buffer (`radio_log_set_sink`) and each
// scenario reads what it says. Nothing here reads the clock for more than "at
// least this long": the scan's waits are shortened to a few milliseconds where
// a library never answers, and every ordering is made by what a fake posted.

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#include "../../drivers/svc-radio-esp32s3/src/bringup.h"
#include "../../drivers/svc-radio-esp32s3/src/coex.h"
#include "../../drivers/svc-radio-esp32s3/src/events.h"
#include "../../drivers/svc-radio-esp32s3/src/phy.h"
#include "../../drivers/svc-radio-esp32s3/src/platform.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/scan.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"
#include "../../drivers/svc-radio-esp32s3/src/watchdog.h"
#include "../../drivers/svc-radio-esp32s3/src/wpa.h"
#include "../../drivers/svc-radio-esp32s3/src/wpa_ie.h"
#include "../../drivers/svc-radio-esp32s3/src/wifi.h"

// ---- Reporting ------------------------------------------------------------

static uint32_t text_length(const char *s) {
    uint32_t n = 0;
    while (s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

static void say_out(const char *s) {
    sos_rt_write(s, text_length(s));
}

static uint32_t failed;
static uint32_t total_failed;

static void check(const char *what, int holds) {
    if (!holds) {
        failed = failed + 1;
        say_out("SOS radiophy: FAIL ");
        say_out(what);
        say_out("\n");
    }
}

static void end_group(const char *name) {
    say_out("SOS radiophy: ");
    say_out(name);
    if (failed == 0) {
        say_out(": ok\n");
    } else {
        say_out(": failed\n");
    }
    total_failed = total_failed + failed;
    failed = 0;
}

// The first place `needle` is in `text`, or -1.
static int index_of(const char *text, const char *needle) {
    for (int i = 0; text[i] != '\0'; i = i + 1) {
        int j = 0;
        while (needle[j] != '\0' && text[i + j] == needle[j]) {
            j = j + 1;
        }
        if (needle[j] == '\0') {
            return i;
        }
    }
    return -1;
}

// ---- What the libraries are here ------------------------------------------

// A call, by name, in the order the libraries were asked.
enum {
    L_REGISTER = 1, L_PRE_INIT, L_SLEEP_MIN, L_KEEP_ALIVE, L_BROADCAST,
    L_COEX_INIT, L_LOG_LEVEL, L_INIT, L_COUNTRY, L_MODE, L_START, L_SCAN_START,
    L_AP_NUM, L_AP_RECORDS, L_STOP, L_USER_FLAG, L_RXCB_STA, L_RXCB_AP,
    L_DEINIT, L_WPA, L_WPA_UNREG,
};

static uint32_t calls[40];
static uint32_t call_count;

static void call(uint32_t id) {
    if (call_count < sizeof calls / sizeof calls[0]) {
        calls[call_count] = id;
        call_count = call_count + 1;
    }
}

static int called(uint32_t id) {
    for (uint32_t i = 0; i < call_count; i = i + 1) {
        if (calls[i] == id) {
            return 1;
        }
    }
    return 0;
}

// Where `id` is in the calls, or -1.
static int position(uint32_t id) {
    for (uint32_t i = 0; i < call_count; i = i + 1) {
        if (calls[i] == id) {
            return (int)i;
        }
    }
    return -1;
}

// The call that answers an error, and the knobs the scenarios turn.
static uint32_t fail_id;
static uint32_t flag_answer;
static uint32_t post_start;       // 0 none, 1 the start event, 2 with fillers
static uint32_t post_scan_done;
static uint32_t scan_count = 3;
static uint32_t coex_inits;
static const void *init_config_given;
static const void *country_given;
static int mode_given = -1;
static const void *scan_config_given = (const void *)1;
static int scan_block_given = -1;
static uint16_t records_in;
static void *adapter_funcs_given;
static uint32_t sleep_args[3];
// A start that never returns until the semaphore is given.
static uint32_t start_blocks;
static struct radio_sem *block_sem;
static int log_level_given;

static int answer(uint32_t id) {
    call(id);
    return fail_id == id ? (int)(0x100 + id) : 0;
}

// The tables are `phy_test.c`'s, which includes them: the Wi-Fi table's event
// post, coexistence init and PHY enable and disable, as the library calls
// them, and the two tables' addresses.
extern void test_table_post(int32_t id, const void *data, uint32_t size);
extern int32_t test_table_coex_init(void);
extern void test_table_phy_enable(void);
extern void test_table_phy_disable(void);
extern const void *test_osi_funcs(void);
extern uint32_t test_clock_register(void);
extern void test_clock_register_set(uint32_t value);
extern const void *test_coex_funcs(void);

static void post_event(int32_t id, const void *data, uint32_t size) {
    test_table_post(id, data, size);
}

// libnet80211.
int esp_wifi_set_sleep_min_active_time(uint32_t time) {
    sleep_args[0] = time;
    return answer(L_SLEEP_MIN);
}

int esp_wifi_set_keep_alive_time(uint32_t time) {
    sleep_args[1] = time;
    return answer(L_KEEP_ALIVE);
}

int esp_wifi_set_sleep_wait_broadcast_data_time(uint32_t time) {
    sleep_args[2] = time;
    return answer(L_BROADCAST);
}

int esp_wifi_internal_set_log_level(int level) {
    log_level_given = level;
    return answer(L_LOG_LEVEL);
}

int esp_wifi_init_internal(const void *config) {
    init_config_given = config;
    int code = answer(L_INIT);
    // The library initializes the coexistence through the table.
    if (code == 0) {
        test_table_coex_init();
    }
    return code;
}

// The supplicant's callback table: the radio registers an empty one.
static const void *wpa_table_given;
static uint32_t wpa_table_words_set;
static int wpa_table_freed;
static int wpa_table_arena = -1;

int esp_wifi_register_wpa_cb_internal(const void *callbacks) {
    wpa_table_given = callbacks;
    wpa_table_words_set = 0;
    wpa_table_arena = (int)radio_block_arena(callbacks);
    for (uint32_t i = 0; i < RADIO_WPA_FUNCS; i = i + 1) {
        if (((const uint32_t *)callbacks)[i] != 0) {
            wpa_table_words_set = wpa_table_words_set + 1;
        }
    }
    return answer(L_WPA);
}

int esp_wifi_unregister_wpa_cb_internal(void) {
    call(L_WPA_UNREG);
    // The library frees the table it was given, as ESP-IDF's unregistration
    // frees the supplicant's: through the adapter's `_free`.
    if (wpa_table_given != NULL) {
        radio_free((void *)wpa_table_given);
        wpa_table_freed = 1;
        wpa_table_given = NULL;
    }
    return 0;
}

int esp_wifi_set_country(const void *country) {
    country_given = country;
    return answer(L_COUNTRY);
}

int esp_wifi_set_mode(int mode) {
    mode_given = mode;
    return answer(L_MODE);
}

int esp_wifi_start(void) {
    int code = answer(L_START);
    if (start_blocks) {
        // An event the run has not drained, which the dump shows waiting.
        uint8_t held[2] = {5, 6};
        post_event(17, held, sizeof held);
        // A trace that fills its ring, so the dump is longer than the log's.
        for (uint32_t i = 0; i < 70; i = i + 1) {
            radio_trace("filler", 0, i);
        }
        radio_sem_take(block_sem, RADIO_FOREVER);
    }
    if (code != 0) {
        return code;
    }
    // Starting enables the PHY through the table, as the library does.
    test_table_phy_enable();
    if (post_start == 2) {
        // Fifteen events, then the start: the queue holds sixteen. Four more
        // after it are lost.
        for (uint32_t i = 0; i < 15; i = i + 1) {
            post_event(17, NULL, 0);
        }
    }
    if (post_start != 0) {
        post_event(RADIO_WIFI_EVENT_STA_START, NULL, 0);
    }
    if (post_start == 2) {
        for (uint32_t i = 0; i < 4; i = i + 1) {
            post_event(17, NULL, 0);
        }
    }
    return 0;
}

int esp_wifi_scan_start(const void *config, int block) {
    scan_config_given = config;
    scan_block_given = block;
    int code = answer(L_SCAN_START);
    if (code == 0 && post_scan_done) {
        // `wifi_event_sta_scan_done_t`: a word of status, the number, the
        // scan's id.
        uint8_t done[8] = {0, 0, 0, 0, (uint8_t)scan_count, 1, 0, 0};
        post_event(RADIO_WIFI_EVENT_SCAN_DONE, done, sizeof done);
    }
    return code;
}

int esp_wifi_scan_get_ap_num(uint16_t *number) {
    *number = (uint16_t)scan_count;
    return answer(L_AP_NUM);
}

static void fill_record(struct radio_ap_record *r, const uint8_t *ssid,
                        uint32_t ssid_length, uint8_t channel, int8_t rssi,
                        uint32_t auth, uint8_t last_octet) {
    uint8_t *raw = (uint8_t *)r;
    for (uint32_t i = 0; i < sizeof *r; i = i + 1) {
        raw[i] = 0;
    }
    for (uint32_t i = 0; i < ssid_length; i = i + 1) {
        r->ssid[i] = ssid[i];
    }
    r->primary = channel;
    r->rssi = rssi;
    r->authmode = auth;
    r->bssid[0] = 0x02;
    r->bssid[5] = last_octet;
}

int esp_wifi_scan_get_ap_records(uint16_t *number, void *records) {
    records_in = *number;
    int code = answer(L_AP_RECORDS);
    if (code != 0) {
        return code;
    }
    struct radio_ap_record *r = records;
    static const uint8_t home[] = "Home";
    static const uint8_t cafe[] = {'c', 'a', 'f', 0xc3, 0xa9};
    for (uint32_t i = 0; i < *number; i = i + 1) {
        if (i == 0) {
            fill_record(&r[i], home, 4, 6, -50, 3, 1);
        } else if (i == 1) {
            fill_record(&r[i], cafe, sizeof cafe, 11, -77, 0, 2);
        } else {
            fill_record(&r[i], NULL, 0, 1, -90, 6, (uint8_t)(i + 1));
        }
    }
    return 0;
}

int esp_wifi_stop(void) {
    int code = answer(L_STOP);
    if (code != 0) {
        return code;
    }
    test_table_phy_disable();
    if (post_start != 0) {
        post_event(RADIO_WIFI_EVENT_STA_STOP, NULL, 0);
    }
    return 0;
}

uint8_t esp_wifi_get_user_init_flag_internal(void) {
    call(L_USER_FLAG);
    return (uint8_t)flag_answer;
}

int esp_wifi_internal_reg_rxcb(int interface, void *callback) {
    (void)callback;
    call(interface == 0 ? L_RXCB_STA : L_RXCB_AP);
    return 0;
}

int esp_wifi_deinit_internal(void) {
    return answer(L_DEINIT);
}

// libcoexist: the system's registration and the library's functions, of which
// the table forwards the ones the Wi-Fi library asks for.
int esp_coex_adapter_register(void *functions) {
    adapter_funcs_given = functions;
    return answer(L_REGISTER);
}

int coex_pre_init(void) {
    return answer(L_PRE_INIT);
}

int coex_init(void) {
    coex_inits = coex_inits + 1;
    return answer(L_COEX_INIT);
}

void coex_deinit(void) {
}

int coex_enable(void) {
    return 0;
}

void coex_disable(void) {
}

uint32_t coex_status_get(uint8_t bitmap) {
    (void)bitmap;
    return 0;
}

int coex_wifi_request(uint32_t event, uint32_t latency, uint32_t duration) {
    (void)event;
    (void)latency;
    (void)duration;
    return 0;
}

int coex_wifi_release(uint32_t event) {
    (void)event;
    return 0;
}

int coex_wifi_channel_set(uint8_t primary, uint8_t secondary) {
    (void)primary;
    (void)secondary;
    return 0;
}

int coex_event_duration_get(uint32_t event, uint32_t *duration) {
    (void)event;
    (void)duration;
    return 0;
}

int coex_pti_get(uint32_t event, uint8_t *pti) {
    (void)event;
    (void)pti;
    return 0;
}

void coex_schm_status_bit_clear(uint32_t type, uint32_t status) {
    (void)type;
    (void)status;
}

void coex_schm_status_bit_set(uint32_t type, uint32_t status) {
    (void)type;
    (void)status;
}

int coex_schm_interval_set(uint32_t interval) {
    (void)interval;
    return 0;
}

uint32_t coex_schm_interval_get(void) {
    return 0;
}

uint8_t coex_schm_curr_period_get(void) {
    return 0;
}

void *coex_schm_curr_phase_get(void) {
    return NULL;
}

int coex_register_start_cb(int (*callback)(void)) {
    (void)callback;
    return 0;
}

int coex_schm_process_restart(void) {
    return 0;
}

int coex_schm_register_callback(int type, void *callback) {
    (void)type;
    (void)callback;
    return 0;
}

static void reset_fakes(void) {
    call_count = 0;
    fail_id = 0;
    flag_answer = 0;
    post_start = 1;
    post_scan_done = 1;
    scan_count = 3;
    coex_inits = 0;
    init_config_given = NULL;
    country_given = NULL;
    mode_given = -1;
    scan_config_given = (const void *)1;
    scan_block_given = -1;
    records_in = 0;
    adapter_funcs_given = NULL;
    start_blocks = 0;
}

// ---- Wi-Fi up, a scan, down ------------------------------------------------

// A word of the configuration the library was given.
static int32_t config_word(uint32_t offset) {
    return ((const int32_t *)init_config_given)[offset / 4];
}

static void up_group(void) {
    radio_country_set('C', 'A', 1, 11, 1);
    radio_event_init();
    reset_fakes();
    test_clock_register_set(0);
    check("up: a start with every library answering is 0", radio_wifi_up() == 0);
    check("up: the modem's clocks are on, as the system's start-up leaves them",
          (test_clock_register() & 0x00FB9FCFu) == 0x00FB9FCFu);
    static const uint32_t order[] = {
        L_REGISTER, L_PRE_INIT, L_SLEEP_MIN, L_KEEP_ALIVE, L_BROADCAST,
        L_COEX_INIT, L_LOG_LEVEL, L_INIT, L_WPA, L_COUNTRY, L_MODE, L_START,
    };
    uint32_t in_order = 1;
    for (uint32_t i = 1; i < sizeof order / sizeof order[0]; i = i + 1) {
        if (position(order[i]) <= position(order[i - 1])) {
            in_order = 0;
        }
    }
    check("up: the calls are the system's, esp_wifi_init's and the "
          "application's, in that order", in_order == 1);
    check("up: the coexistence adapter the system registers is the radio's",
          adapter_funcs_given == test_coex_funcs());
    check("up: the sleep times are ESP-IDF's defaults, in microseconds",
          sleep_args[0] == 50000u && sleep_args[1] == 10000000u &&
              sleep_args[2] == 15000u);
    check("up: the log level is INFO", log_level_given == 3);
    check("up: the coexistence is initialized by the start and by the library "
          "through the table (the seam is installed)", coex_inits == 2);
    check("up: the country is the build's", country_given == radio_country_get());
    check("up: the supplicant's callbacks are registered: 25 of the 26 are "
          "functions, as ESP-IDF's table is",
          wpa_table_given != (const void *)radio_wpa_funcs &&
              wpa_table_words_set == 25);
    check("up: and the table is a block of the internal arena, which the "
          "library frees when it unregisters it",
          wpa_table_arena == (int)RADIO_ARENA_INTERNAL);
    check("up: `wpa_config_bss` is the one ESP-IDF leaves NULL",
          radio_wpa_funcs[RADIO_WPA_CONFIG_BSS] == NULL);
    for (uint32_t i = 0; i < RADIO_WPA_FUNCS; i = i + 1) {
        check("up: every other member is a function",
              i == RADIO_WPA_CONFIG_BSS || radio_wpa_funcs[i] != NULL);
    }
    check("up: the minimal members answer as a station that only scans needs",
          ((radio_wpa_bool_fn)radio_wpa_funcs[RADIO_WPA_STA_INIT])() == 1 &&
              ((radio_wpa_bool_fn)radio_wpa_funcs[RADIO_WPA_STA_DEINIT])() == 1 &&
              ((radio_wpa_bool_fn)
                   radio_wpa_funcs[RADIO_WPA_STA_IN_4WAY_HANDSHAKE])() == 0);
    ((void (*)(void))radio_wpa_funcs[RADIO_WPA_CONFIG_DONE])();
    ((void (*)(void))radio_wpa_funcs[RADIO_WPA_STA_CLEAR_CURR_PMKSA])();
    check("up: a beacon, a probe response and an action frame are not handled "
          "(-1, as ESP-IDF's default case)",
          ((radio_wpa_rx_mgmt_fn)radio_wpa_funcs[RADIO_WPA_STA_RX_MGMT])(
               8, NULL, 0, NULL, -50, 6, 0) == -1 &&
              ((radio_wpa_rx_mgmt_fn)radio_wpa_funcs[RADIO_WPA_STA_RX_MGMT])(
                  5, NULL, 0, NULL, -50, 6, 0) == -1 &&
              ((radio_wpa_rx_mgmt_fn)radio_wpa_funcs[RADIO_WPA_STA_RX_MGMT])(
                  13, NULL, 0, NULL, -50, 6, 0) == -1);
    check("up: the mode is the station's", mode_given == 1);

    // The configuration `WIFI_INIT_CONFIG_DEFAULT` makes for the S3.
    check("up: the library was given the radio's configuration",
          init_config_given != NULL &&
              (const void *)(uintptr_t)config_word(0) == test_osi_funcs());
    check("up: its crypto table is 44 bytes, version 1, as the library checks",
          config_word(4) == 44 && config_word(8) == 1);
    check("up: and its nine functions are empty (a scan calls none)",
          config_word(12) == 0 && config_word(44) == 0);
    check("up: static RX buffers 10, dynamic RX buffers 32",
          config_word(48) == 10 && config_word(52) == 32);
    check("up: TX buffers dynamic, none static, 32 dynamic",
          config_word(56) == 1 && config_word(60) == 0 && config_word(64) == 32);
    check("up: management RX buffers static, 5 of them, no cache TX buffers",
          config_word(68) == 0 && config_word(72) == 5 && config_word(76) == 0);
    check("up: CSI off, AMPDU RX and TX on, AMSDU TX off",
          config_word(80) == 0 && config_word(84) == 1 && config_word(88) == 1 &&
              config_word(92) == 0);
    check("up: NVS off (the radio's own), nano format off",
          config_word(96) == 0 && config_word(100) == 0);
    check("up: block-ack window 6, core 0, beacon 752, 32 short buffers",
          config_word(104) == 6 && config_word(108) == 0 &&
              config_word(112) == 752 && config_word(116) == 32);
    check("up: the feature bits are SAE, GMAC and enterprise",
          config_word(120) == 0xa1 && config_word(124) == 0);
    check("up: ESP-NOW peers 7, one HE TB queue",
          config_word(132) == 7 && config_word(136) == 1);
    check("up: and the magic the library checks",
          config_word(144) == 0x1F2F3F4F);

    // A step that is refused ends the start there.
    static const struct {
        uint32_t id;
        uint32_t last;
    } refusals[] = {
        {L_REGISTER, L_REGISTER}, {L_PRE_INIT, L_PRE_INIT},
        {L_COEX_INIT, L_COEX_INIT}, {L_INIT, L_INIT}, {L_WPA, L_WPA},
        {L_COUNTRY, L_COUNTRY}, {L_MODE, L_MODE}, {L_START, L_START},
    };
    for (uint32_t i = 0; i < sizeof refusals / sizeof refusals[0]; i = i + 1) {
        reset_fakes();
        fail_id = refusals[i].id;
        int code = radio_wifi_up();
        check("up: a refused step is the answer", code == (int)(0x100 + fail_id));
        check("up: and the steps after it are not made",
              position(refusals[i].last) == (int)(call_count - 1));
    }
    reset_fakes();
    fail_id = L_INIT;
    radio_wifi_up();
    check("up: a refused initialization leaves the country unset",
          !called(L_COUNTRY) && !called(L_MODE) && !called(L_START));
    end_group("wifi up");
}

static void scan_start_group(void) {
    reset_fakes();
    check("scan: the scan starts", radio_wifi_scan_start() == 0);
    check("scan: with the default configuration, not blocking",
          scan_config_given == NULL && scan_block_given == 0);
    reset_fakes();
    fail_id = L_SCAN_START;
    check("scan: a refused scan is the answer",
          radio_wifi_scan_start() == (int)(0x100 + L_SCAN_START));

    struct radio_ap_record records[5];
    uint32_t found = 99;
    uint32_t written = 99;
    reset_fakes();
    scan_count = 3;
    check("results: the results are read", radio_wifi_scan_results(
              records, 5, &found, &written) == 0);
    check("results: all three of them", found == 3 && written == 3 &&
              records_in == 3);
    check("results: asked for in the order the library gives them",
          position(L_AP_NUM) < position(L_AP_RECORDS));
    check("results: the library's own records",
          records[0].primary == 6 && records[0].rssi == -50 &&
              records[1].primary == 11 && records[2].authmode == 6);
    reset_fakes();
    scan_count = 7;
    radio_wifi_scan_results(records, 5, &found, &written);
    check("results: more found than there is room for are counted and not "
          "written", found == 7 && written == 5 && records_in == 5);
    reset_fakes();
    scan_count = 0;
    radio_wifi_scan_results(records, 5, &found, &written);
    check("results: none", found == 0 && written == 0 && records_in == 0);
    reset_fakes();
    fail_id = L_AP_NUM;
    check("results: a refused count is the answer and no records are read",
          radio_wifi_scan_results(records, 5, &found, &written) ==
              (int)(0x100 + L_AP_NUM) &&
              !called(L_AP_RECORDS) && written == 0);
    reset_fakes();
    fail_id = L_AP_RECORDS;
    check("results: and so are refused records, with none written",
          radio_wifi_scan_results(records, 5, &found, &written) ==
              (int)(0x100 + L_AP_RECORDS) && written == 0 && found == 3);
    end_group("wifi scan");
}

static void down_group(void) {
    reset_fakes();
    check("down: a stop is 0", radio_wifi_down() == 0);
    check("down: the unregistration freed the supplicant's table, a block "
          "the adapter allocated, without stopping the radio",
          wpa_table_freed == 1);
    check("down: the library stops, is asked whether it has, clears the "
          "receive callbacks and deinitializes, in that order",
          position(L_STOP) < position(L_USER_FLAG) &&
              position(L_USER_FLAG) < position(L_WPA_UNREG) &&
              position(L_WPA_UNREG) < position(L_RXCB_STA) &&
              position(L_RXCB_STA) < position(L_RXCB_AP) &&
              position(L_RXCB_AP) < position(L_DEINIT));
    reset_fakes();
    fail_id = L_STOP;
    check("down: a refused stop is the answer and nothing is deinitialized",
          radio_wifi_down() == (int)(0x100 + L_STOP) && !called(L_DEINIT));
    reset_fakes();
    flag_answer = 1;
    check("down: a library that says it is not stopped is not deinitialized",
          radio_wifi_down() == 0x3003 && !called(L_DEINIT));
    reset_fakes();
    fail_id = L_DEINIT;
    check("down: a refused deinitialization is the answer",
          radio_wifi_down() == (int)(0x100 + L_DEINIT));
    end_group("wifi down");
}

// ---- The scan's run ---------------------------------------------------------

static char transcript[11264];
static uint32_t transcript_len;

static void take_transcript(const char *bytes, uintptr_t len) {
    for (uintptr_t i = 0; i < len && transcript_len < sizeof transcript - 1;
         i = i + 1) {
        transcript[transcript_len] = bytes[i];
        transcript_len = transcript_len + 1;
    }
    transcript[transcript_len] = '\0';
}

// Run the scan and hold what it printed: its answer.
static int run_scan(void) {
    transcript_len = 0;
    transcript[0] = '\0';
    radio_log_set_sink(take_transcript);
    radio_log_drain();
    transcript_len = 0;
    transcript[0] = '\0';
    int result = radio_scan_run();
    radio_log_drain();
    radio_log_set_sink(NULL);
    return result;
}

static int says(const char *text) {
    return index_of(transcript, text) >= 0;
}

static int before(const char *a, const char *b) {
    int i = index_of(transcript, a);
    int j = index_of(transcript, b);
    return i >= 0 && j >= 0 && i < j;
}

// ---- The supplicant's parse of an information element -----------------------

// The public cipher types and the supplicant's key management bits the
// answers are held to.
enum { C_NONE = 0, C_TKIP = 3, C_CCMP = 4, C_TKIP_CCMP = 5, C_CMAC = 6,
       C_UNKNOWN = 12 };
#define KM_8021X 0x1
#define KM_PSK 0x2
#define KM_SAE 0x400
#define KM_OWE 0x400000

static int parse(const uint8_t *ie, size_t len, struct radio_wifi_wpa_ie *out) {
    uint8_t *raw = (uint8_t *)out;
    for (uint32_t i = 0; i < sizeof *out; i = i + 1) {
        raw[i] = 0xee;
    }
    return radio_wpa_parse_wpa_ie_wrapper(ie, len, out);
}

static void ie_group(void) {
    struct radio_wifi_wpa_ie d;
    // WPA2-PSK, CCMP.
    static const uint8_t wpa2[] = {
        0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00};
    check("ie: a WPA2-PSK CCMP IE parses", parse(wpa2, sizeof wpa2, &d) == 0);
    check("ie: as RSN, CCMP both ways, PSK, no capabilities, no PMKID",
          d.proto == 2 && d.pairwise_cipher == C_CCMP &&
              d.group_cipher == C_CCMP && d.key_mgmt == KM_PSK &&
              d.capabilities == 0 && d.pmkid == NULL);
    check("ie: and the management group cipher is the default, AES-CMAC",
          d.mgmt_group_cipher == C_CMAC);

    // WPA/WPA2 mixed: TKIP group, TKIP and CCMP pairwise.
    static const uint8_t mixed[] = {
        0x30, 0x18, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x02, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x00, 0x0f, 0xac, 0x02, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02,
        0x00, 0x00};
    check("ie: a TKIP and CCMP IE parses", parse(mixed, sizeof mixed, &d) == 0);
    check("ie: the group is TKIP, the pairwise ciphers are both",
          d.group_cipher == C_TKIP && d.pairwise_cipher == C_TKIP_CCMP &&
              d.key_mgmt == KM_PSK);

    // WPA3-SAE, with the capabilities and a management group cipher.
    static const uint8_t sae[] = {
        0x30, 0x1a, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x08, 0xc0, 0x00, 0x00, 0x00,
        0x00, 0x0f, 0xac, 0x06};
    check("ie: a WPA3-SAE IE parses", parse(sae, sizeof sae, &d) == 0);
    check("ie: its key management is SAE, its capabilities are MFPC and MFPR",
          d.key_mgmt == KM_SAE && d.capabilities == 0xc0);
    check("ie: and its management group cipher is AES-CMAC",
          d.mgmt_group_cipher == C_CMAC);

    // OWE.
    static const uint8_t owe[] = {
        0x30, 0x14, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x12, 0x00, 0x00};
    check("ie: an OWE IE parses to the OWE key management",
          parse(owe, sizeof owe, &d) == 0 && d.key_mgmt == KM_OWE);

    // A PMKID.
    static const uint8_t pmk[] = {
        0x30, 0x26, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00, 0x01, 0x00,
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16};
    check("ie: an IE with a PMKID parses and points at it",
          parse(pmk, sizeof pmk, &d) == 0 && d.pmkid == pmk + 24 &&
              d.pmkid[0] == 1);

    // The WPA vendor IE.
    static const uint8_t wpa1[] = {
        0xdd, 0x16, 0x00, 0x50, 0xf2, 0x01, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02,
        0x01, 0x00, 0x00, 0x50, 0xf2, 0x02, 0x01, 0x00, 0x00, 0x50, 0xf2, 0x02};
    check("ie: a WPA IE parses", parse(wpa1, sizeof wpa1, &d) == 0);
    check("ie: as WPA, TKIP both ways, PSK",
          d.proto == 1 && d.pairwise_cipher == C_TKIP &&
              d.group_cipher == C_TKIP && d.key_mgmt == KM_PSK);
    check("ie: and no management group cipher, which the public types call "
          "unknown, as ESP-IDF's mapping does of 0",
          d.mgmt_group_cipher == C_UNKNOWN);

    // What is refused, each as ESP-IDF's does.
    static const uint8_t no_ie[] = {0};
    check("ie: no IE is -1", parse(no_ie, 0, &d) == -1);
    static const uint8_t short_rsn[] = {0x30};
    check("ie: an RSN IE too short for its header is -1",
          parse(short_rsn, sizeof short_rsn, &d) == -1);
    uint8_t bad[sizeof wpa2];
    for (uint32_t i = 0; i < sizeof wpa2; i = i + 1) {
        bad[i] = wpa2[i];
    }
    bad[2] = 2;
    check("ie: an unknown version is -2", parse(bad, sizeof bad, &d) == -2);
    bad[2] = 1;
    bad[1] = 0x13;
    check("ie: a length that is not the IE's is -2",
          parse(bad, sizeof bad, &d) == -2);
    static const uint8_t cut_group[] = {0x30, 0x04, 0x01, 0x00, 0x00, 0x0f};
    check("ie: a group cipher cut short is -3",
          parse(cut_group, sizeof cut_group, &d) == -3);
    static const uint8_t cut_pair[] = {0x30, 0x07, 0x01, 0x00, 0x00, 0x0f,
                                       0xac, 0x04, 0x00};
    check("ie: one byte past the group cipher is -5",
          parse(cut_pair, sizeof cut_pair, &d) == -5);
    static const uint8_t zero_pair[] = {0x30, 0x0a, 0x01, 0x00, 0x00, 0x0f, 0xac,
                                        0x04, 0x00, 0x00, 0x00, 0x00};
    check("ie: a pairwise count of 0 is -4",
          parse(zero_pair, sizeof zero_pair, &d) == -4);
    static const uint8_t over_pair[] = {0x30, 0x0c, 0x01, 0x00, 0x00, 0x0f, 0xac,
                                        0x04, 0x02, 0x00, 0x00, 0x0f, 0xac, 0x04};
    check("ie: a pairwise count past the IE is -4",
          parse(over_pair, sizeof over_pair, &d) == -4);
    static const uint8_t zero_akm[] = {
        0x30, 0x0e, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x00, 0x00};
    check("ie: a key management count of 0 is -6",
          parse(zero_akm, sizeof zero_akm, &d) == -6);
    static const uint8_t over_akm[] = {
        0x30, 0x12, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x02, 0x00, 0x00, 0x0f, 0xac, 0x02};
    check("ie: a key management count past the IE is -6",
          parse(over_akm, sizeof over_akm, &d) == -6);
    static const uint8_t bare_wpa[] = {0xdd, 0x06, 0x00, 0x50, 0xf2, 0x01, 0x01,
                                       0x00};
    check("ie: a WPA IE with nothing after its version has the defaults, TKIP "
          "and 802.1X", parse(bare_wpa, sizeof bare_wpa, &d) == 0 &&
              d.pairwise_cipher == C_TKIP && d.group_cipher == C_TKIP &&
              d.key_mgmt == KM_8021X);
    static const uint8_t cut_caps[] = {
        0x30, 0x0d, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x00};
    check("ie: one byte past the pairwise ciphers is -7",
          parse(cut_caps, sizeof cut_caps, &d) == -7);
    static const uint8_t trailing[] = {
        0x30, 0x13, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00};
    check("ie: one byte past the key management is ignored, not refused",
          parse(trailing, sizeof trailing, &d) == 0 && d.key_mgmt == KM_PSK);
    static const uint8_t pmk_under[] = {
        0x30, 0x16, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0x00, 0x00, 0x01, 0x00};
    check("ie: a PMKID count past the IE is -9",
          parse(pmk_under, sizeof pmk_under, &d) == -9);
    static const uint8_t bad_mgmt[] = {
        0x30, 0x1a, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
        0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x08, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x0f, 0xac, 0x04};
    check("ie: a management group cipher that is not one is -10",
          parse(bad_mgmt, sizeof bad_mgmt, &d) == -10);
    uint8_t not_wpa[sizeof wpa1];
    for (uint32_t i = 0; i < sizeof wpa1; i = i + 1) {
        not_wpa[i] = wpa1[i];
    }
    not_wpa[2] = 0x01;
    check("ie: a vendor IE that is not WPA's is -2",
          parse(not_wpa, sizeof not_wpa, &d) == -2);
    static const uint8_t wapi[] = {0x44, 0x00};
    check("ie: a WAPI IE is 0", parse(wapi, sizeof wapi, &d) == 0);
    // Nothing is read of an element that is not there, or that is too short
    // for the byte asked of it.
    check("ie: no element at all, at length 0 and with no pointer, is -1",
          parse(NULL, 0, &d) == -1 && parse(wapi, 0, &d) == -1);
    static const uint8_t rsnx_one[] = {0xf4};
    static const uint8_t rsnx_empty[] = {0xf4, 0x00};
    static const uint8_t rsnx_two[] = {0xf4, 0x01};
    check("ie: an RSNXE of one byte is -1, whatever the station requires",
          parse(rsnx_one, sizeof rsnx_one, &d) == -1);
    check("ie: and an empty one, which is legal, and one cut before its "
          "capability byte",
          parse(rsnx_empty, sizeof rsnx_empty, &d) == -1 &&
              parse(rsnx_two, sizeof rsnx_two, &d) == -1);
    radio_wpa_set_sae_pwe(1);
    check("ie: the same when the station requires hash-to-element",
          parse(rsnx_one, sizeof rsnx_one, &d) == -1 &&
              parse(rsnx_empty, sizeof rsnx_empty, &d) == -1);
    radio_wpa_set_sae_pwe(0);
    // The wrapper writes the PMKID count, which it pre-filled with junk.
    check("ie: the wrapper writes the PMKID count, 1 and 0",
          parse(pmk, sizeof pmk, &d) == 0 && d.num_pmkid == 1 &&
              parse(wpa2, sizeof wpa2, &d) == 0 && d.num_pmkid == 0);

    // The RSN extension.
    static const uint8_t rsnx[] = {0xf4, 0x01, 0x20};
    check("ie: an RSNXE parses to its capabilities",
          parse(rsnx, sizeof rsnx, &d) == 0 && d.rsnxe_capa == 0x20 &&
              d.proto == 0);
    static const uint8_t rsnx_none[] = {0xf4, 0x01, 0x00};
    radio_wpa_set_sae_pwe(1);
    check("ie: and one without hash-to-element is refused when the station "
          "requires it", parse(rsnx_none, sizeof rsnx_none, &d) == -1);
    check("ie: one with it is not", parse(rsnx, sizeof rsnx, &d) == 0);
    radio_wpa_set_sae_pwe(0);
    check("ie: nor is one without it when the station does not require it",
          parse(rsnx_none, sizeof rsnx_none, &d) == 0);
    end_group("wifi ie");
}

// ---- The guard says where a changed block points
// ------------------------------

static uint32_t guard_desc[128] __attribute__((aligned(4)));

static void guard_group(void) {
    radio_guard_arm_range(guard_desc, 1);
    check("guard: an address in the range is in its block",
          radio_guard_block_of((uintptr_t)guard_desc) == 0 &&
              radio_guard_block_of((uintptr_t)&guard_desc[127]) == 0);
    check("guard: and one past it, or before it, is in none",
          radio_guard_block_of((uintptr_t)&guard_desc[128]) == -1 &&
              radio_guard_block_of((uintptr_t)guard_desc - 4) == -1);
    guard_desc[2] = (uint32_t)(uintptr_t)&guard_desc[100];
    guard_desc[7] = 0x1234;
    transcript_len = 0;
    transcript[0] = '\0';
    radio_log_set_sink(take_transcript);
    radio_stage("T", 1, "a stage");
    radio_log_drain();
    radio_log_set_sink(NULL);
    radio_guard_arm_range(guard_desc, 0);
    check("guard: a changed block is reported with its first words",
          index_of(transcript, "radio: GUARD: 512 bytes at 0x") >= 0);
    check("guard: and the words that point into the range are named, with "
          "the block and the offset",
          index_of(transcript, "word 2 (0x") >= 0 &&
              index_of(transcript, "points into guard block 0 at offset 400") >= 0);
    check("guard: a word that points nowhere in it is not",
          index_of(transcript, "word 7 (0x") < 0);
    end_group("wifi guard");
}

static void run_group(void) {
    radio_scan_set_waits(20000000ull, 20000000ull);

    // Every step answers: the whole run.
    reset_fakes();
    int result = run_scan();
    check("run: a scan whose steps all answer is 0", result == 0);
    check("run: it begins as board stage B4", says("radio: B4: scan begins") &&
          says("radio: B4 stage 1: the ROM's delay rate") &&
          says("radio: B4 stage 4: the PHY enabled, with a full calibration") &&
          says("radio: B4 stage 6: the ROM's data words, after the PHY"));
    check("run: Wi-Fi starts as a station, each step on the console",
          before("radio: B4 stage 7: Wi-Fi started as a station",
                 "radio: wifi: esp_wifi_start -> 0") &&
          says("radio: wifi: esp_wifi_set_country -> 0") &&
          says("radio: wifi: esp_wifi_set_mode -> 0"));
    check("run: each event is named as it is drained",
          before("radio: event WIFI_EVENT_STA_START id=2 size=0 data=",
                 "radio: B4: the station started"));
    check("run: the scan starts after the station has",
          before("radio: B4: the station started",
                 "radio: wifi: esp_wifi_scan_start -> 0") &&
          before("radio: wifi: esp_wifi_scan_start -> 0",
                 "radio: event WIFI_EVENT_SCAN_DONE id=1 size=8 "
                 "data=0000000003010000"));
    check("run: its done event is read", says("status 0, 3 results announced"));
    check("run: the networks follow it, one line each, escaped",
          before("radio: event WIFI_EVENT_SCAN_DONE",
                 "radio: B4 network: ssid=\"Home\" channel=6 rssi=-50 "
                 "auth=WPA2_PSK bssid=02:00:00:00:00:01") &&
          before("ssid=\"Home\"", "radio: B4 network: ssid=\"caf\\xc3\\xa9\" "
                                  "channel=11 rssi=-77 auth=OPEN "
                                  "bssid=02:00:00:00:00:02") &&
          says("radio: B4 network: ssid=\"\" channel=1 rssi=-90 "
               "auth=WPA3_PSK bssid=02:00:00:00:00:03"));
    check("run: then the count", before("auth=WPA3_PSK",
                                        "radio: B4 scan done: 3 networks"));
    check("run: Wi-Fi stops, and its stop event is named",
          before("radio: B4 scan done: 3 networks",
                 "radio: B4 stage 9: Wi-Fi stopped") &&
          before("radio: B4 stage 9: Wi-Fi stopped",
                 "radio: wifi: esp_wifi_stop -> 0") &&
          says("radio: event WIFI_EVENT_STA_STOP id=3 size=0 data="));
    check("run: the events' counts, none lost",
          says("radio: events: posted 3, dropped 0, truncated 0") &&
          !says("event queue was full"));
    check("run: then the reports of B3, as stages 10 and 11",
          before("radio: B4 stage 10: the arenas' high-water marks",
                 "radio: B4 stage 11: the interrupt lines' latency records") &&
          says("radio: sections: ") && says("radio: interrupt lines bound: "));
    check("run: the frames heap, which this image has none of, took nothing "
          "frame-sized",
          before("radio: B4 stage 12: the frames heap",
                 "radio: B4 heap internal: ") &&
          says("radio: B4 heap frames: 0 blocks, 0 bytes taken") &&
          says("radio: B4 dma from psram: no"));
    check("run: the PHY was closed by Wi-Fi's stop, not twice",
          before("radio: B4 stage 13: the PHY disabled",
                 "radio: phy was closed by Wi-Fi's stop") &&
          phy_get_modem_flag() == 0);
    check("run: the last line", says("radio: B4: done, 0 rom words differ, "
                                      "result 0"));

    // A start that is refused ends the run after its stop stage, with no scan.
    reset_fakes();
    fail_id = L_INIT;
    result = run_scan();
    check("run: a refused start is result 2", result == 2);
    check("run: and says which call", says("radio: wifi: esp_wifi_init_internal "
                                          "-> 108") &&
          says("radio: B4: Wi-Fi did not start: 0x108"));
    check("run: no scan is made and nothing is stopped",
          !called(L_SCAN_START) && !called(L_STOP) &&
          !says("radio: B4 stage 8"));
    check("run: the report and the PHY's close still come",
          says("radio: B4 stage 10:") && says("radio: B4 stage 13: the PHY "
                                              "disabled") &&
          phy_get_modem_flag() == 0);

    // No start event: the wait ends, the run says so, and Wi-Fi is stopped.
    reset_fakes();
    post_start = 0;
    result = run_scan();
    check("run: a station that never starts is result 3", result == 3);
    check("run: the run says it waited", says("radio: B4: no station start "
                                              "event in 20 ms"));
    check("run: it did not scan, and it stopped Wi-Fi",
          !called(L_SCAN_START) && called(L_STOP) &&
          says("radio: B4 stage 9: Wi-Fi stopped"));

    // A scan that is refused, or never says it is done.
    reset_fakes();
    fail_id = L_SCAN_START;
    result = run_scan();
    check("run: a refused scan is result 4",
          result == 4 && says("radio: B4: the scan did not start: 0x10c"));
    reset_fakes();
    post_scan_done = 0;
    result = run_scan();
    check("run: a scan that never ends is result 4 and says so",
          result == 4 && says("radio: B4: no scan done event in 20 ms") &&
          !says("radio: B4 network:") && called(L_STOP));

    // Results that are refused.
    reset_fakes();
    fail_id = L_AP_RECORDS;
    result = run_scan();
    check("run: refused results are result 4 and are said",
          result == 4 &&
          says("radio: B4: the scan's results were refused: 0x10e") &&
          !says("radio: B4 network:"));

    // More networks than the run lists.
    reset_fakes();
    scan_count = RADIO_SCAN_MAX + 5;
    result = run_scan();
    check("run: more networks than it lists: the count is the library's, the "
          "rest are said", result == 0 && records_in == RADIO_SCAN_MAX &&
          says("radio: B4: 5 networks were not listed") &&
          says("radio: B4 scan done: 45 networks"));

    // A stop that is refused.
    reset_fakes();
    fail_id = L_STOP;
    result = run_scan();
    check("run: a refused stop is result 5 and is said",
          result == 5 && says("radio: B4: Wi-Fi did not stop: 0x10f"));
    // The PHY was not closed by the stop that failed: the run closes it.
    check("run: and then the run closes the PHY itself",
          before("radio: B4 stage 13: the PHY disabled",
                 "radio: B4: done, 0 rom words differ, result 5") &&
          !says("radio: phy was closed by Wi-Fi's stop"));

    // A queue that fills: the events past its length are lost, and counted and
    // said, and the start event that fit is not.
    reset_fakes();
    post_start = 2;
    result = run_scan();
    check("run: a queue that fills loses the events past it and the run goes "
          "on", result == 0);
    check("run: the loss is told, once the queue is drained",
          says("radio: event queue was full: 4 events lost so far") &&
          says("radio: events: posted ") && says(", dropped 4, truncated 0"));
    radio_scan_set_waits(0, 0);
    end_group("wifi run");
}

// ---- A start that never returns
// ------------------------------------------------

// What the dump had said when the watchdog's end let the start go: the checks
// are made then, before the blocked thread runs again and drains the ring
// itself.
static int dump_before_release;
static int dump_names_thread;
static int dump_names_call;
static int dump_names_object;
static int dump_has_trace;
static int dump_has_events;
static int dump_has_lines;
static int dump_has_event;
static int dump_has_where;
static int dump_no_watchdog_trace;
static int dump_whole;

static void release_the_start(void) {
    dump_before_release = index_of(transcript, "radio: STALL: ") >= 0;
    dump_names_thread = index_of(transcript, "radio: thread main id ") >= 0 &&
                        index_of(transcript, "radio: thread radio_watchdog id ") >= 0;
    dump_names_call = index_of(transcript, "radio: the call in progress: "
                                           "esp_wifi_start") >= 0 &&
                      index_of(transcript, "radio: calling esp_wifi_start") >= 0;
    dump_names_object = index_of(transcript, "radio:   parked on semaphore ") >= 0 &&
                        index_of(transcript, ": count 0 of 1, 1 waiting") >= 0;
    dump_has_trace = index_of(transcript, "radio: the last ") >= 0 &&
                     index_of(transcript, " sem_take object ") >= 0;
    dump_has_events = index_of(transcript, "radio: events: ") >= 0;
    dump_has_lines = index_of(transcript, "radio: interrupt lines bound: ") >= 0;
    dump_has_event = index_of(transcript, "radio: waiting event 0:") >= 0 &&
                     index_of(transcript, "radio: event WIFI_EVENT_FTM_REPORT "
                                          "id=17 size=2 data=0506") >= 0;
    dump_has_where = index_of(transcript, "radio: thread main id ") >= 0 &&
                     index_of(transcript, "not in the adapter (last left ") >= 0;
    dump_no_watchdog_trace = index_of(transcript, " task_delay object ") < 0;
    dump_whole = index_of(transcript, "log lines dropped") < 0 &&
                 index_of(transcript, "radio: trace 63: ") >= 0;
    radio_sem_give(block_sem);
}

static void stall_group(void) {
    radio_trace_reset();
    block_sem = radio_sem_create(1, 0);
    reset_fakes();
    start_blocks = 1;
    radio_watchdog_set(250000000ull, release_the_start);
    int result = run_scan();
    radio_watchdog_set(0, NULL);
    check("stall: a start that never returns is dumped once",
          radio_watchdog_dumps() == 1);
    check("stall: and the dump was written out by the watchdog while the main "
          "thread was blocked", dump_before_release == 1);
    check("stall: it names the threads, main among them", dump_names_thread == 1);
    check("stall: the call that was in progress", dump_names_call == 1);
    check("stall: and the semaphore the blocked thread is parked on, with its "
          "count and waiters", dump_names_object == 1);
    check("stall: the adapter's last calls, with the semaphore take",
          dump_has_trace == 1);
    check("stall: the event waiting is named, with its data",
          dump_has_event == 1);
    check("stall: each thread is said to be in an entry or not in the adapter",
          dump_has_where == 1);
    check("stall: the watchdog's own delays are not in the trace",
          dump_no_watchdog_trace == 1);
    check("stall: no line of the dump was dropped", dump_whole == 1);
    check("stall: the events and the interrupt lines", dump_has_events == 1 &&
                                                         dump_has_lines == 1);
    check("stall: the run goes on once the start returns", result == 0 &&
              says("radio: B4 scan done: 3 networks"));
    start_blocks = 0;
    radio_sem_delete(block_sem);
    end_group("wifi stall");
}

// A run that does not stall makes no dump.
static void quiet_group(void) {
    reset_fakes();
    radio_watchdog_set(0, NULL);
    run_scan();
    check("watchdog: a run that moves makes no dump",
          radio_watchdog_dumps() == 0 && !says("radio: STALL"));
    end_group("wifi watchdog");
}

int32_t radio_wifi_test(void) {
    up_group();
    scan_start_group();
    down_group();
    guard_group();
    ie_group();
    run_group();
    quiet_group();
    stall_group();
    check("sections: no kernel call was made inside one by the up, scan, down "
          "and run groups", radio_section_traps() == 0);
    end_group("wifi sections");
    return total_failed == 0 ? 0 : 1;
}
