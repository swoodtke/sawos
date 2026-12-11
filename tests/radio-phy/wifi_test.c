// The radio's Wi-Fi start, scan and stop (`wifi.c`, `scanrun.c`, and `serve.c`
// for the served radio), driven with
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
#include "../../drivers/svc-radio-esp32s3/src/net.h"
#include "../../drivers/svc-radio-esp32s3/src/phy.h"
#include "../../drivers/svc-radio-esp32s3/src/platform.h"
#include "../../drivers/svc-radio-esp32s3/src/rtos.h"
#include "../../drivers/svc-radio-esp32s3/src/scan.h"
#include "../../drivers/svc-radio-esp32s3/src/serve.h"
#include "../../drivers/svc-radio-esp32s3/src/sys.h"
#include "../../drivers/svc-radio-esp32s3/src/watchdog.h"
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
    L_DEINIT, L_SUPP_INIT, L_SUPP_DEINIT, L_SET_CONFIG, L_CONNECT, L_DISCONNECT,
    L_AP_INFO, L_RXCB_SET,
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

// The supplicant: its `esp_supplicant_init` registers its callbacks with the
// library and `esp_supplicant_deinit` unregisters them, which here are the
// calls the radio makes, and its crypto table is words the configuration is
// checked to carry.
#define FAKE_CRYPTO_FIRST 0x4200a001u
#define FAKE_CRYPTO_LAST 0x4200a009u
const struct {
    uint32_t size;
    uint32_t version;
    uint32_t functions[9];
} g_wifi_default_wpa_crypto_funcs = {
    44, 1,
    {FAKE_CRYPTO_FIRST, 0x4200a002u, 0x4200a003u, 0x4200a004u, 0x4200a005u,
     0x4200a006u, 0x4200a007u, 0x4200a008u, FAKE_CRYPTO_LAST}};

// `esp_wifi_connect` (wifi.c) is the library's connect.
int esp_wifi_connect_internal(void) {
    return answer(L_CONNECT);
}

int esp_wifi_disconnect_internal(void) {
    return answer(L_DISCONNECT);
}

// What the library was given by `esp_wifi_set_config`: a copy of the
// configuration, which the radio wipes after the call.
static uint8_t config_seen[256];
static int config_interface = -1;
static int ap_info_rssi = -57;

int esp_wifi_set_config(int interface, void *config) {
    config_interface = interface;
    for (uint32_t i = 0; i < sizeof config_seen; i = i + 1) {
        config_seen[i] = ((const uint8_t *)config)[i];
    }
    return answer(L_SET_CONFIG);
}

int esp_wifi_sta_get_ap_info(void *record) {
    ((struct radio_ap_record *)record)->rssi = (int8_t)ap_info_rssi;
    return answer(L_AP_INFO);
}

int radio_supplicant_init(void) {
    return answer(L_SUPP_INIT);
}

int esp_supplicant_deinit(void) {
    call(L_SUPP_DEINIT);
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

static void release_the_start(void);

static void arm_when_parked(void *arg) {
    (void)arg;
    // The trace leaves out one thread's calls, the watchdog's, so this wait is
    // a timed take of a semaphore nobody gives, which the dump may show.
    struct radio_sem *never = radio_sem_create(1, 0);
    while (radio_sem_waiting(block_sem) == 0) {
        (void)radio_sem_take(never, 10000000ull);
    }
    radio_sem_delete(never);
    radio_watchdog_set(250000000ull, release_the_start);
    radio_task_delete(NULL);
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
        // The watchdog's short limit is set once the thread is parked, by a
        // thread above it that waits on the park and not on the clock, so a
        // host that stalls earlier in the run cannot make the watchdog dump
        // before the start has blocked.
        (void)radio_task_create(RADIO_OWNER_WIFI, arm_when_parked, "arm", 4096,
                                NULL, RADIO_WIFI_HIGH_PRIO, NULL, 0);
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
            // The fourth carries an auth mode no byte holds.
            fill_record(&r[i], NULL, 0, 1, -90, i == 3 ? 0x103u : 6u,
                        (uint8_t)(i + 1));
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

// The callback the station has, which `radio_net_register` sets and a clear
// takes away.
static void *sta_callback;

int esp_wifi_internal_reg_rxcb(int interface, void *callback) {
    if (callback != NULL) {
        if (interface == 0) {
            sta_callback = callback;
        }
        return answer(L_RXCB_SET);
    }
    if (interface == 0) {
        sta_callback = NULL;
    }
    call(interface == 0 ? L_RXCB_STA : L_RXCB_AP);
    return 0;
}

// The buffers the library was given back, and the frames it was handed.
#define NET_FREED_MAX 8
static void *net_freed[NET_FREED_MAX];
static uint32_t net_freed_count;

void esp_wifi_internal_free_rx_buffer(void *buffer) {
    if (net_freed_count < NET_FREED_MAX) {
        net_freed[net_freed_count] = buffer;
    }
    net_freed_count = net_freed_count + 1;
}

static int net_tx_interface = -1;
static uint16_t net_tx_length;
static uint8_t net_tx_copy[64];
static uint32_t net_tx_calls;
static int net_tx_answer;

int esp_wifi_internal_tx(int interface, void *buffer, uint16_t length) {
    net_tx_calls = net_tx_calls + 1;
    net_tx_interface = interface;
    net_tx_length = length;
    for (uint32_t i = 0; i < sizeof net_tx_copy && i < length; i = i + 1) {
        net_tx_copy[i] = ((const uint8_t *)buffer)[i];
    }
    return net_tx_answer;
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
        L_COEX_INIT, L_LOG_LEVEL, L_INIT, L_SUPP_INIT, L_COUNTRY, L_MODE, L_START,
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
    check("up: the supplicant is started after the library's initialization",
          called(L_SUPP_INIT));
    check("up: the mode is the station's", mode_given == 1);

    // The configuration `WIFI_INIT_CONFIG_DEFAULT` makes for the S3.
    check("up: the library was given the radio's configuration",
          init_config_given != NULL &&
              (const void *)(uintptr_t)config_word(0) == test_osi_funcs());
    check("up: its crypto table is 44 bytes, version 1, as the library checks",
          config_word(4) == 44 && config_word(8) == 1);
    check("up: and its nine functions are the supplicant's",
          config_word(12) == FAKE_CRYPTO_FIRST &&
              config_word(44) == FAKE_CRYPTO_LAST);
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
    check("up: no feature bits, as the supplicant is built without WPA3-SAE, "
          "GMAC and enterprise",
          config_word(120) == 0 && config_word(124) == 0);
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
        {L_COEX_INIT, L_COEX_INIT}, {L_INIT, L_INIT}, {L_SUPP_INIT, L_SUPP_INIT},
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
    check("down: the library stops, is asked whether it has, clears the "
          "receive callbacks and deinitializes, in that order",
          position(L_STOP) < position(L_USER_FLAG) &&
              position(L_USER_FLAG) < position(L_SUPP_DEINIT) &&
              position(L_SUPP_DEINIT) < position(L_RXCB_STA) &&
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

// ---- The served radio ------------------------------------------------------

// Saw's `radio_serve_signal`, which the radio's `main` defines: here it counts.
static uint32_t signals;

void radio_serve_signal(void) {
    signals = signals + 1;
}

static void start_transcript(void) {
    transcript_len = 0;
    transcript[0] = '\0';
    radio_log_set_sink(take_transcript);
}

static void stop_transcript(void) {
    radio_log_drain();
    radio_log_set_sink(NULL);
}

// A listed network as the accessor writes it.
static int net_is(uint32_t index, uint8_t channel, int8_t rssi, uint8_t auth,
                  uint8_t ssid_length, uint8_t last_octet) {
    uint8_t net[RADIO_SERVE_NET_BYTES];
    for (uint32_t i = 0; i < sizeof net; i = i + 1) {
        net[i] = 0xee;
    }
    if (radio_serve_net(index, net) != 0) {
        return 0;
    }
    return net[0] == 0x02 && net[5] == last_octet && net[6] == channel &&
           (int8_t)net[7] == rssi && net[8] == auth && net[9] == ssid_length;
}

// ---- A join -----------------------------------------------------------------

// The made-up network and key the join is driven with, and what `wifi.c`
// lays out of `wifi_sta_config_t`: the offsets the radio's static asserts hold.
#define NETWORK "sawos-test-ssid"
#define PASSPHRASE "sawos-test-passphrase"
#define CFG_PASSWORD 32u
#define CFG_SCAN_METHOD 96u
#define CFG_BSSID_SET 100u
#define CFG_THRESHOLD_AUTH 120u
#define CFG_PMF_CAPABLE 128u
#define CFG_PMF_REQUIRED 129u

static void text_copy(uint8_t *to, const char *from) {
    uint32_t n = 0;
    do {
        to[n] = (uint8_t)from[n];
        n = n + 1;
    } while (from[n - 1] != '\0');
}

// The made-up key in a buffer of 64 bytes, the rest zero.
static void put_key(uint8_t *key) {
    for (uint32_t i = 0; i < 64; i = i + 1) {
        key[i] = 0;
    }
    text_copy(key, PASSPHRASE);
}

static int bytes_are(const uint8_t *at, const char *text) {
    for (uint32_t i = 0; text[i] != '\0'; i = i + 1) {
        if (at[i] != (uint8_t)text[i]) {
            return 0;
        }
    }
    return 1;
}

static int all_zero(const uint8_t *at, uint32_t n) {
    for (uint32_t i = 0; i < n; i = i + 1) {
        if (at[i] != 0) {
            return 0;
        }
    }
    return 1;
}

// A `wifi_event_sta_connected_t` of the made-up network, on `channel`.
static void post_connected(uint8_t channel) {
    uint8_t data[47] = {0};
    text_copy(data, NETWORK);
    data[32] = (uint8_t)(sizeof NETWORK - 1);
    for (uint32_t i = 0; i < 6; i = i + 1) {
        data[33 + i] = (uint8_t)(0x02 + i);
    }
    data[39] = channel;
    data[40] = 3;
    post_event(RADIO_WIFI_EVENT_STA_CONNECTED, data, sizeof data);
}

// A `wifi_event_sta_disconnected_t` of the made-up network for `reason`.
static void post_disconnected(uint8_t reason) {
    uint8_t data[41] = {0};
    text_copy(data, NETWORK);
    data[32] = (uint8_t)(sizeof NETWORK - 1);
    for (uint32_t i = 0; i < 6; i = i + 1) {
        data[33 + i] = (uint8_t)(0x02 + i);
    }
    data[39] = reason;
    data[40] = (uint8_t)-60;
    post_event(RADIO_WIFI_EVENT_STA_DISCONNECTED, data, sizeof data);
}

static int link_event_is(uint32_t kind, uint8_t channel, uint8_t reason) {
    uint8_t out[RADIO_LINK_EVENT_BYTES];
    for (uint32_t i = 0; i < sizeof out; i = i + 1) {
        out[i] = 0xee;
    }
    if (radio_serve_link_event(out) != 1 || out[0] != kind) {
        return 0;
    }
    if (kind == RADIO_LINK_CONNECTED) {
        for (uint32_t i = 0; i < 6; i = i + 1) {
            if (out[1 + i] != 0x02 + i) {
                return 0;
            }
        }
        return out[7] == channel;
    }
    return out[8] == reason;
}

extern int net80211_printf(const char *format, ...);

extern void radio_wifi_log_write(uint32_t level, const char *tag,
                                 const char *format, ...);

static void join_checks(void) {
    uint8_t ssid[32];
    uint8_t key[64];

    // A WPA2-PSK join: the configuration, the library's two calls in order,
    // the key gone from the caller's buffer, and no name or key in the log.
    reset_fakes();
    start_transcript();
    int begin = radio_serve_begin();
    check("join: the radio is up", begin == 0);
    text_copy(ssid, NETWORK);
    put_key(key);
    int code = radio_serve_connect(ssid, sizeof NETWORK - 1, 2,
                                   key, sizeof PASSPHRASE - 1);
    radio_log_drain();
    check("join: the library took the join", code == 0);
    check("join: set_config for the station, then connect",
          config_interface == 0 && called(L_SET_CONFIG) && called(L_CONNECT) &&
              position(L_SET_CONFIG) < position(L_CONNECT));
    check("join: it was given the SSID and the key",
          bytes_are(config_seen, NETWORK) &&
              config_seen[sizeof NETWORK - 1] == 0 &&
              bytes_are(config_seen + CFG_PASSWORD, PASSPHRASE) &&
              config_seen[CFG_PASSWORD + sizeof PASSPHRASE - 1] == 0);
    check("join: the weakest mode is WPA2-PSK, PMF capable and not required",
          config_seen[CFG_THRESHOLD_AUTH] == 3 && config_seen[CFG_PMF_CAPABLE] == 1 &&
              config_seen[CFG_PMF_REQUIRED] == 0);
    check("join: the BSSID is not pinned and the scan is the default",
          config_seen[CFG_BSSID_SET] == 0 && config_seen[CFG_SCAN_METHOD] == 0);
    check("join: the caller's key is wiped", all_zero(key, sizeof key));
    check("join: the log says a join began, and names no network and no key",
          says("radio: wlan connect") && !says("sawos-test") &&
              !says("73 61 77") && !says("7361776f73"));
    check("join: the steps are named with their answers",
          says("radio: wifi: esp_wifi_set_config -> 0") &&
              says("radio: wifi: esp_wifi_connect -> 0"));

    // An Open join states the open mode and no key.
    reset_fakes();
    text_copy(ssid, NETWORK);
    code = radio_serve_connect(ssid, sizeof NETWORK - 1, 0, key, 0);
    check("join: an open join is taken", code == 0 && config_seen[CFG_THRESHOLD_AUTH] == 0 &&
                                              all_zero(config_seen + CFG_PASSWORD, 64));

    // A 64-digit key is the library's own pre-shared form: the whole field.
    reset_fakes();
    for (uint32_t i = 0; i < 64; i = i + 1) {
        key[i] = (uint8_t)'a';
    }
    code = radio_serve_connect(ssid, sizeof NETWORK - 1, 2, key, 64);
    check("join: a key of 64 bytes fills the password field",
          code == 0 && config_seen[CFG_PASSWORD + 63] == 'a' && all_zero(key, 64));

    // The library refuses the configuration: connect is not asked, the key is
    // wiped, and the answer is the library's.
    reset_fakes();
    fail_id = L_SET_CONFIG;
    put_key(key);
    code = radio_serve_connect(ssid, sizeof NETWORK - 1, 2, key, sizeof PASSPHRASE - 1);
    check("join: a configuration the library refuses is its code and no connect",
          code == (int)(0x100 + L_SET_CONFIG) && !called(L_CONNECT));
    check("join: and the key is wiped all the same", all_zero(key, sizeof key));

    // The library refuses to connect.
    reset_fakes();
    fail_id = L_CONNECT;
    put_key(key);
    code = radio_serve_connect(ssid, sizeof NETWORK - 1, 2, key, sizeof PASSPHRASE - 1);
    check("join: a connect the library refuses is its code",
          code == (int)(0x100 + L_CONNECT) && called(L_SET_CONFIG));
    check("join: and the key is wiped", all_zero(key, sizeof key));

    // Arguments the radio does not pass to the library.
    reset_fakes();
    put_key(key);
    check("join: an SSID of no bytes is refused, the key wiped",
          radio_serve_connect(ssid, 0, 2, key, sizeof PASSPHRASE - 1) == 0x102 &&
              all_zero(key, sizeof key));
    put_key(key);
    check("join: an SSID of 33 bytes is refused",
          radio_serve_connect(ssid, 33, 2, key, sizeof PASSPHRASE - 1) == 0x102 &&
              all_zero(key, sizeof key));
    put_key(key);
    check("join: an auth the station does not join is refused",
          radio_serve_connect(ssid, sizeof NETWORK - 1, 3, key,
                              sizeof PASSPHRASE - 1) == 0x102 &&
              all_zero(key, sizeof key));
    check("join: a key past 64 bytes is refused",
          radio_serve_connect(ssid, sizeof NETWORK - 1, 2, key, 65) == 0x102);
    check("join: none of them reached the library", !called(L_SET_CONFIG));

    // The outcomes: connected with its BSSID and channel, then disconnected
    // with the library's reason, each signalling the serving thread and each a
    // line with no name, address or data.
    reset_fakes();
    signals = 0;
    post_connected(6);
    check("join: a connected event signals the serving thread", signals == 1);
    check("join: it is not a scan's end", radio_serve_poll() == 0);
    check("join: it is a link event with the BSSID and channel",
          link_event_is(RADIO_LINK_CONNECTED, 6, 0));
    post_disconnected(15);
    check("join: a disconnected event signals too", signals == 2);
    radio_serve_poll();
    check("join: and is a link event with the library's reason",
          link_event_is(RADIO_LINK_DISCONNECTED, 0, 15));
    uint8_t spare[RADIO_LINK_EVENT_BYTES];
    check("join: then there are none", radio_serve_link_event(spare) == 0);
    radio_log_drain();
    check("join: the lines say the channel and the reason",
          says("radio: wlan connected channel 6") &&
              says("radio: wlan disconnected reason 15"));
    check("join: the event lines carry no data",
          says("radio: event WIFI_EVENT_STA_CONNECTED id=4 size=47 data=\n") &&
              says("radio: event WIFI_EVENT_STA_DISCONNECTED id=5 size=41 data=\n"));
    check("join: and nothing of the network, in text or in hex",
          !says("sawos-test") && !says("7361776f73") && !says("73:61"));
    for (uint32_t i = 0; i < 10; i = i + 1) {
        post_disconnected((uint8_t)(20 + i));
    }
    radio_serve_poll();
    uint32_t taken = 0;
    int in_order = 1;
    while (radio_serve_link_event(spare) == 1) {
        in_order = in_order && spare[8] == 20 + taken;
        taken = taken + 1;
    }
    radio_log_drain();
    check("join: past eight outcomes the newest are lost, in order, and said",
          taken == 8 && in_order &&
              says("radio: wlan: a join's event was lost, the ring is full"));
    // The other events are not outcomes.
    post_event(RADIO_WIFI_EVENT_STA_START, NULL, 0);
    radio_serve_poll();
    check("join: a station start is no link event", radio_serve_link_event(spare) == 0);

    // A disconnected event too short to hold its reason is not an outcome.
    uint8_t short_data[8] = {0};
    post_event(RADIO_WIFI_EVENT_STA_DISCONNECTED, short_data, sizeof short_data);
    radio_serve_poll();
    check("join: a disconnected event that lacks its reason is none",
          radio_serve_link_event(spare) == 0);

    // Leaving, and the signal.
    reset_fakes();
    code = radio_serve_disconnect();
    radio_log_drain();
    check("join: Disconnect is the library's", code == 0 && called(L_DISCONNECT) &&
                                                says("radio: wifi: esp_wifi_disconnect -> 0"));
    fail_id = L_DISCONNECT;
    check("join: and answers its code", radio_serve_disconnect() == (int)(0x100 + L_DISCONNECT));
    fail_id = 0;
    int32_t rssi = 0;
    check("join: the signal is the library's", radio_serve_rssi(&rssi) == 0 && rssi == -57);
    fail_id = L_AP_INFO;
    check("join: and none when the station is not joined",
          radio_serve_rssi(&rssi) == (int)(0x100 + L_AP_INFO));
    fail_id = 0;

    // The libraries' own lines that name a network are withheld; the rest are
    // as they were.
    reset_fakes();
    radio_wifi_log_write(3, "wifi", "wifi:connected with %s, aid = %d", NETWORK, 1);
    radio_wifi_log_write(3, "wifi", "I (1) wifi: SSID is %s", NETWORK);
    radio_wifi_log_write(3, "wifi", "wifi:bssid = %02x:%02x", 0xaa, 0xbb);
    radio_wifi_log_write(3, "wifi", "wifi:state: %d -> %d", 1, 2);
    net80211_printf("ieee80211 ssid %s\n", NETWORK);
    net80211_printf("auth timeout %d\n", 5);
    radio_wifi_log_write(3, "pp",
                         "<ba-add>idx:%d (ifx:%d, %02x:%02x:%02x:%02x:%02x:%02x), tid:%d",
                         1, 0, 0xde, 0xad, 0xbe, 0xef, 0x12, 0x34, 7);
    net80211_printf("ap found, mac=%02X-%02X-%02X-%02X-%02X-%02X\n", 0xde, 0xad,
                    0xbe, 0xef, 0x12, 0x34);
    radio_wifi_log_write(3, "wifi", "hash %02x%02x%02x%02x%02x%02x ok", 0xde, 0xad,
                         0xbe, 0xef, 0x12, 0x34);
    radio_wifi_log_write(3, "wifi", "five bytes %02x:%02x:%02x:%02x:%02x", 1, 2, 3, 4, 5);
    radio_log_drain();
    check("join: the library's association line is its text alone",
          says("wifi:connected with %s, aid = %d (arguments withheld)"));
    check("join: so is a line that says SSID in capitals",
          says("I (1) wifi: SSID is %s (arguments withheld)"));
    check("join: and one that says BSSID",
          says("wifi:bssid = %02x:%02x (arguments withheld)"));
    check("join: and the net80211 hook's",
          says("net80211: ieee80211 ssid %s (arguments withheld)"));
    check("join: a line that prints a MAC address is its text alone, in any spelling",
          says("(ifx:%d, %02x:%02x:%02x:%02x:%02x:%02x), tid:%d (arguments withheld)") &&
              says("net80211: ap found, mac=%02X-%02X-%02X-%02X-%02X-%02X (arguments withheld)") &&
              says("hash %02x%02x%02x%02x%02x%02x ok (arguments withheld)"));
    check("join: and none of it is on the log, in either case",
          !says("de:ad") && !says("DE-AD") && !says("deadbeef") && !says("dead"));
    check("join: five conversions are not an address",
          says("five bytes 01:02:03:04:05"));
    check("join: and no part of the network's name is on the log",
          !says(NETWORK) && !says("aa:bb"));
    check("join: a line that names none is as it was",
          says("wifi:state: 1 -> 2") && says("net80211: auth timeout 5"));

    int result = radio_serve_end(begin);
    radio_log_drain();
    check("join: the run ends well", result == 0);
    stop_transcript();
}

static void serve_group(void) {
    radio_serve_set_wait(20000000ull);

    // Up, a scan, its results, down.
    reset_fakes();
    signals = 0;
    start_transcript();
    int begin = radio_serve_begin();
    radio_log_drain();
    check("serve: begin is 0 when Wi-Fi is up", begin == 0);
    check("serve: it runs as board stage B4, under the name wlan",
          says("radio: B4: wlan begins") &&
          says("radio: B4 stage 4: the PHY enabled, with a full calibration") &&
          before("radio: B4 stage 7: Wi-Fi started as a station",
                 "radio: B4: the station started") &&
          before("radio: B4: the station started",
                 "radio: B4 stage 8: serving wlanproto"));
    check("serve: the station's start event does not signal a scan's end",
          signals == 0);
    check("serve: and nothing is polled that is not a scan's end",
          radio_serve_poll() == 0);
    post_event(17, NULL, 0);
    check("serve: an event of another kind signals nothing, and is not a "
          "scan's end", signals == 0 && radio_serve_poll() == 0);

    int code = radio_serve_scan_start();
    check("serve: a scan is the library's default one, not blocking",
          code == 0 && called(L_SCAN_START) && scan_config_given == NULL &&
              scan_block_given == 0);
    check("serve: its end signals the serving thread once", signals == 1);
    check("serve: the poll sees the end once", radio_serve_poll() == 1 &&
                                                  radio_serve_poll() == 0);
    check("serve: the end is logged by name",
          says("radio: event WIFI_EVENT_SCAN_DONE id=1 size=8 "
               "data=0000000003010000"));

    code = radio_serve_collect();
    radio_log_drain();
    check("serve: the results are read", code == 0 && records_in == 3 &&
                                             radio_serve_found() == 3 &&
                                             radio_serve_listed() == 3);
    check("serve: each network as its bytes", net_is(0, 6, -50, 3, 4, 1) &&
                                                 net_is(1, 11, -77, 0, 5, 2) &&
                                                 net_is(2, 1, -90, 6, 0, 3));
    uint8_t net[RADIO_SERVE_NET_BYTES];
    radio_serve_net(0, net);
    check("serve: the SSID follows, zero past its length",
          net[10] == 'H' && net[13] == 'e' && net[14] == 0 && net[41] == 0);
    radio_serve_net(1, net);
    check("serve: an SSID's bytes are kept as they are",
          net[10] == 'c' && net[13] == 0xc3 && net[14] == 0xa9 && net[15] == 0);
    check("serve: an index past the list is refused",
          radio_serve_net(3, net) == 1);
    check("serve: the radio's own line is the count",
          says("radio: B4 scan done: 3 networks"));
    check("serve: no name and no address is on the console",
          !says("Home") && !says("caf") && !says("02:00:00") &&
              !says("ssid") && !says("bssid"));

    // A second scan: the events are signalled again.
    code = radio_serve_scan_start();
    check("serve: a second scan signals again", code == 0 && signals == 2 &&
                                                   radio_serve_poll() == 1);

    // An auth mode past a byte is the byte's top.
    scan_count = 4;
    code = radio_serve_scan_start();
    check("serve: a scan of four", code == 0 && radio_serve_poll() == 1);
    code = radio_serve_collect();
    radio_log_drain();
    check("serve: an auth mode that does not fit a byte is 255",
          code == 0 && radio_serve_listed() == 4 &&
              net_is(3, 1, -90, 255, 0, 4) && net_is(2, 1, -90, 6, 0, 3));
    scan_count = 3;

    // More networks than the radio lists.
    scan_count = 45;
    code = radio_serve_scan_start();
    check("serve: a scan that finds more", code == 0 && radio_serve_poll() == 1);
    code = radio_serve_collect();
    radio_log_drain();
    check("serve: lists the most it keeps and says how many it found",
          code == 0 && radio_serve_found() == 45 && radio_serve_listed() == 40 &&
              records_in == 40 && radio_serve_net(39, net) == 0 &&
              radio_serve_net(40, net) == 1);
    check("serve: and says how many were left out",
          says("radio: B4: 5 networks were not listed") &&
              says("radio: B4 scan done: 45 networks"));
    scan_count = 3;

    // A scan the library did not start has no end to signal.
    post_scan_done = 0;
    uint32_t before_signals = signals;
    code = radio_serve_scan_start();
    check("serve: a scan with no end event signals nothing",
          code == 0 && signals == before_signals && radio_serve_poll() == 0);
    post_scan_done = 1;

    // The library refuses a scan, and then its results.
    fail_id = L_SCAN_START;
    code = radio_serve_scan_start();
    check("serve: a scan the library refuses is its code", code == 0x100 + L_SCAN_START);
    fail_id = 0;
    code = radio_serve_scan_start();
    check("serve: the poll before it", code == 0 && radio_serve_poll() == 1);
    fail_id = L_AP_RECORDS;
    code = radio_serve_collect();
    radio_log_drain();
    check("serve: results the library refuses are its code, and none are listed",
          code == 0x100 + L_AP_RECORDS && radio_serve_found() == 0 &&
              radio_serve_listed() == 0 && radio_serve_net(0, net) == 1);
    check("serve: and the radio says so",
          says("radio: B4: the scan's results were refused: 0x10e"));
    fail_id = 0;

    // Down: the hook is dropped, so a late scan's end signals nothing.
    int result = radio_serve_end(0);
    radio_log_drain();
    check("serve: a served run that ended well is 0", result == 0);
    check("serve: Wi-Fi is stopped, then the reports as stages 10 to 13",
          before("radio: B4 stage 9: Wi-Fi stopped",
                 "radio: wifi: esp_wifi_stop -> 0") &&
          before("radio: B4 stage 10: the arenas' high-water marks",
                 "radio: B4 stage 12: the frames heap") &&
          before("radio: B4 stage 12: the frames heap",
                 "radio: B4 stage 13: the PHY disabled"));
    check("serve: the last line", says("radio: B4: done, 0 rom words differ, "
                                       "result 0"));
    uint32_t after_end = signals;
    post_event(RADIO_WIFI_EVENT_SCAN_DONE, NULL, 0);
    check("serve: after the end a scan's end signals nothing", signals == after_end);
    stop_transcript();

    // The station does not start: the run is the refusal's code, and ends.
    reset_fakes();
    fail_id = L_START;
    start_transcript();
    begin = radio_serve_begin();
    result = radio_serve_end(begin);
    radio_log_drain();
    check("serve: a start the library refuses is result 2",
          begin == 2 && result == 2 &&
              says("radio: B4: Wi-Fi did not start: 0x10b") &&
              !says("radio: B4 stage 8: serving wlanproto"));
    stop_transcript();

    // The start's event never comes.
    reset_fakes();
    post_start = 0;
    start_transcript();
    signals = 0;
    begin = radio_serve_begin();
    result = radio_serve_end(begin);
    radio_log_drain();
    check("serve: a station that never reports its start is result 3",
          begin == 3 && result == 3 &&
              says("radio: B4: no station start event in 20 ms") &&
              !says("radio: B4 stage 8: serving wlanproto"));
    check("serve: and a run that did not serve hooks nothing", signals == 0);
    stop_transcript();

    join_checks();
    radio_serve_set_wait(0);
    end_group("wifi serve");
}

// ---- The radio's frames ----------------------------------------------------

// Saw's `radio_net_rx` and `radio_net_signal`, which the radio's `main`
// defines: here the first answers what the test says and notes what it was
// given, and the second notes whether it was called outside every section,
// which is the whole of what it must be.
static uint32_t net_rx_calls;
static const uint8_t *net_rx_frame;
static uint32_t net_rx_length;
static uint32_t net_rx_answer;
static uint32_t net_signals;
static uint32_t net_signals_in_section;

uint32_t radio_net_rx(const uint8_t *frame, uint32_t len) {
    net_rx_calls = net_rx_calls + 1;
    net_rx_frame = frame;
    net_rx_length = len;
    return net_rx_answer;
}

void radio_net_signal(void) {
    net_signals = net_signals + 1;
    if (radio_in_section()) {
        net_signals_in_section = net_signals_in_section + 1;
    }
}

typedef int (*rx_callback_t)(void *buffer, uint16_t len, void *eb);

// How many times `needle` is in the transcript.
static uint32_t occurrences(const char *needle) {
    uint32_t n = 0;
    for (const char *at = transcript; *at != ' '; at = at + 1) {
        int j = 0;
        while (needle[j] != ' ' && at[j] == needle[j]) {
            j = j + 1;
        }
        if (needle[j] == ' ') {
            n = n + 1;
        }
    }
    return n;
}

static void net_reset(void) {
    net_rx_calls = 0;
    net_rx_frame = NULL;
    net_rx_length = 0;
    net_rx_answer = 1;
    net_signals = 0;
    net_signals_in_section = 0;
    net_freed_count = 0;
    net_tx_calls = 0;
    net_tx_answer = 0;
    net_tx_interface = -1;
}

static void net_group(void) {
    static uint8_t frame[64];
    for (uint32_t i = 0; i < sizeof frame; i = i + 1) {
        frame[i] = (uint8_t)(0x40 + i);
    }
    int eb_a, eb_b, eb_c;

    // The callback is the station's, set and cleared.
    reset_fakes();
    sta_callback = NULL;
    check("net: the receive callback is the station's, registered",
          radio_net_register() == 0 && sta_callback == (void *)radio_net_rx_cb &&
              called(L_RXCB_SET));
    radio_net_unregister();
    check("net: and cleared", sta_callback == NULL && called(L_RXCB_STA));
    reset_fakes();
    fail_id = L_RXCB_SET;
    check("net: a registration the library refuses is its code",
          radio_net_register() == (int)(0x100 + L_RXCB_SET));
    fail_id = 0;

    // A frame that was queued: handed over once, its buffer freed once, and a
    // doorbell, made outside every section.
    net_reset();
    uint32_t calls_before = radio_net_calls();
    uint32_t queued_before = radio_net_queued();
    uint32_t freed_before = radio_net_freed();
    int result = radio_net_rx_cb(frame, 60, &eb_a);
    check("net: a queued frame is handed over as it was received",
          result == 0 && net_rx_calls == 1 && net_rx_frame == frame &&
              net_rx_length == 60);
    check("net: its library buffer is freed, once, whatever the callback was "
          "given as the frame", net_freed_count == 1 && net_freed[0] == &eb_a);
    check("net: a frame that was queued is a doorbell, and made outside every "
          "section", net_signals == 1 && net_signals_in_section == 0);
    check("net: the counts say so",
          radio_net_calls() == calls_before + 1 &&
              radio_net_queued() == queued_before + 1 &&
              radio_net_freed() == freed_before + 1);

    // A frame that was dropped: the buffer is as much the callee's, and nobody
    // is rung.
    net_reset();
    net_rx_answer = 0;
    result = radio_net_rx_cb(frame, 60, &eb_b);
    check("net: a dropped frame's buffer is freed all the same",
          result == 0 && net_freed_count == 1 && net_freed[0] == &eb_b);
    check("net: and nobody is rung for it", net_signals == 0);

    // A callback with no frame, or no buffer to give back.
    net_reset();
    result = radio_net_rx_cb(NULL, 0, &eb_c);
    check("net: a callback with no frame is not handed over, and its buffer is "
          "freed", result == 0 && net_rx_calls == 0 && net_freed_count == 1 &&
                       net_signals == 0);
    net_reset();
    result = radio_net_rx_cb(frame, 60, NULL);
    check("net: a callback with no buffer frees none",
          result == 0 && net_rx_calls == 1 && net_freed_count == 0 &&
              net_signals == 1);

    // Inside a section of the library's: the doorbell waits for its last
    // leave, and the many frames of the section are one.
    net_reset();
    radio_cs_enter();
    radio_cs_enter();
    (void)radio_net_rx_cb(frame, 60, &eb_a);
    (void)radio_net_rx_cb(frame, 61, &eb_b);
    radio_cs_leave();
    check("net: inside a section no doorbell is made, and the frames are handed "
          "over and their buffers freed", net_signals == 0 && net_rx_calls == 2 &&
                                             net_freed_count == 2);
    uint32_t traps = radio_section_traps();
    radio_cs_leave();
    check("net: it is made at the last leave, once, outside the section",
          net_signals == 1 && net_signals_in_section == 0);
    check("net: and the section made no kernel call", radio_section_traps() == traps);

    // Transmit: the library takes a copy of the frame on the station's
    // interface.
    net_reset();
    uint32_t sent_before = radio_net_sent();
    uint32_t refused_before = radio_net_refused();
    check("net: a frame is sent on the station's interface, as long as it is",
          radio_net_tx(frame, 60) == 0 && net_tx_calls == 1 &&
              net_tx_interface == 0 && net_tx_length == 60);
    check("net: with its bytes", net_tx_copy[0] == 0x40 && net_tx_copy[59] == 0x40 + 59);
    check("net: counted", radio_net_sent() == sent_before + 1 &&
                              radio_net_refused() == refused_before);
    start_transcript();
    net_tx_answer = 0x3011;
    check("net: a frame the library refuses is its code, counted",
          radio_net_tx(frame, 60) == 0x3011 &&
              radio_net_refused() == refused_before + 1 &&
              radio_net_sent() == sent_before + 1);
    check("net: and told, once",
          radio_net_tx(frame, 60) == 0x3011 && radio_net_refused() == refused_before + 2);
    stop_transcript();
    check("net: the line says which call and its code, and only the first "
          "refusal is told",
          says("radio: net: esp_wifi_internal_tx -> 0x3011") &&
              occurrences("esp_wifi_internal_tx") == 1);
    net_reset();
    check("net: a length the library cannot take is refused without a call",
          radio_net_tx(frame, 0x10000) != 0 && net_tx_calls == 0);
    end_group("wifi net");
}

int32_t radio_wifi_test(void) {
    up_group();
    scan_start_group();
    down_group();
    guard_group();
    run_group();
    quiet_group();
    serve_group();
    net_group();
    stall_group();
    check("sections: no kernel call was made inside one by the up, scan, down "
          "and run groups", radio_section_traps() == 0);
    end_group("wifi sections");
    return total_failed == 0 ? 0 : 1;
}
