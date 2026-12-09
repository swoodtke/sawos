/*
 * SPDX-FileCopyrightText: 2015-2025 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */

// The PHY's enable, full calibration and disable, ported from ESP-IDF v5.4.1:
// components/esp_phy/src/phy_init.c and phy_common.c, configured as an
// ESP32-S3 application is by default but for the calibration's storage:
//
//   CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE  off (the brief's rule 2.3):
//       `esp_phy_load_cal_and_init` makes the one full calibration and touches
//       no NVS (phy_init.c:874-900, the `#else` at :898)
//   CONFIG_ESP_PHY_INIT_DATA_IN_PARTITION        off: the init data is the
//       compiled-in table (phy_init.c:641-655, phy_init_data.c)
//   CONFIG_ESP_PHY_MULTIPLE_INIT_DATA_BIN        off: one init data for all
//       countries, so `esp_phy_update_country_info` has nothing to do
//   CONFIG_ESP_PHY_REDUCE_TX_POWER               off (it depends on the
//       brownout detector, which a radio of this tree has no use for)
//   CONFIG_ESP_PHY_ENABLE_USB                    on (the default for the S3,
//       components/esp_phy/Kconfig:113-118): `phy_bbpll_en_usb(true)`
//   CONFIG_ESP_PHY_IMPROVE_RX_11B, _RECORD_USED_TIME, CONFIG_MAC_BB_PD,
//   CONFIG_ESP_WIFI_ENHANCED_LIGHT_SLEEP         off, as by default
//
// What is not ported, because nothing of bring-up reaches it: the NVS reads
// and writes of calibration data (:658-805), `esp_phy_modem_init` and
// `_deinit` (:433-473), the MAC and baseband power-down (:476-547), the
// Wi-Fi/BT power domain (:394-431), the deep-sleep hooks (:913-919), antenna
// selection (phy_common.c:163-290, which `esp_phy_enable` reaches only when a
// caller has set an antenna configuration) and the used-time record.
//
// Also not ported: the store and load of the digital registers
// (`phy_digital_regs_store`/`_load`, :271-286), which act only on the buffer
// `esp_phy_modem_init` allocates. On a stock S3 they do run:
// `SOC_PM_MODEM_RETENTION_BY_BACKUPDMA` is 1 (soc_caps.h:486) and
// `esp_wifi_init` calls `esp_phy_modem_init` (wifi_init.c:419-421), so the
// load runs on a wake-up enable (:318-320) and the store on the last disable.
// This radio never calls `esp_phy_modem_init`, and its bring-up enables and
// disables the PHY once without waking it, so there is nothing to store or
// load. The unit that ports `esp_wifi_init` owes them.
//
// What is different: ESP-IDF's `_lock_t` is a `radio_mutex` (recursive, so a
// superset), `esp_timer` is the adapter's software timer, `ESP_LOGI` is a line
// in the ring, and `abort` is `radio_stop`.

#include <stddef.h>
#include <stdint.h>

#include "format.h"
#include "memory.h"
#include "phy.h"
#include "platform.h"
#include "radio.h"
#include "rtos.h"

// phy_init.c:55, a lock around every enable and disable.
static struct radio_mutex *access_lock;

static void lock(void) {
    if (access_lock == NULL) {
        access_lock = radio_mutex_create();
        if (access_lock == NULL) {
            radio_stop("radio: no memory for the PHY's lock");
        }
    }
    radio_mutex_lock(access_lock, RADIO_FOREVER);
}

static void unlock(void) {
    radio_mutex_unlock(access_lock);
}

// A line of the ring, written to the console at once: the steps of an enable
// that may not return, each a line before it. Not for a section.
static void progress(const char *line) {
    radio_logf("%s", line);
    radio_log_drain();
}

// phy_init.c:79, `s_is_phy_calibrated`.
static int is_calibrated;

int radio_phy_calibrated(void) {
    return is_calibrated;
}

// ---- The modem flag and the PLL tracking (phy_common.c) -------------------

// phy_common.c:27, `s_phy_modem_flag`.
static volatile uint16_t modem_flag;

void phy_set_modem_flag(esp_phy_modem_t modem) {
    modem_flag = (uint16_t)(modem_flag | modem);
}

void phy_clr_modem_flag(esp_phy_modem_t modem) {
    modem_flag = (uint16_t)(modem_flag & ~modem);
}

esp_phy_modem_t phy_get_modem_flag(void) {
    return (esp_phy_modem_t)modem_flag;
}

// phy_common.c:41-48, `phy_enabled_modem_contains`.
static int enabled_modem_contains(uint32_t modems) {
    return (modem_flag & modems) != 0;
}

// phy_common.c:31-35, 38: the instants the tracking last ran for each modem
// kind, and its period.
static volatile int64_t wifi_prev_timestamp;
static volatile int64_t bt_prev_timestamp;

// phy_common.c:71-99, `phy_track_pll_internal`. The BT branch is the one
// `CONFIG_BT_ENABLED` turns on: the radio links the BLE controller.
static void track_pll_internal(void) {
    int wifi_track = 0;
    int ble_track = 0;
    if (enabled_modem_contains(PHY_MODEM_WIFI)) {
        wifi_track = 1;
        wifi_prev_timestamp = (int64_t)radio_now_us();
    }
    if (enabled_modem_contains(PHY_MODEM_BT | PHY_MODEM_IEEE802154)) {
        ble_track = 1;
        bt_prev_timestamp = (int64_t)radio_now_us();
    }
    if (wifi_track || ble_track) {
        phy_param_track_tot(wifi_track, ble_track);
    }
}

// phy_common.c:50-69, `phy_track_pll`: track now when a modem has gone a
// period without it.
static void track_pll(void) {
    int need = 0;
    int64_t now = (int64_t)radio_now_us();
    if (enabled_modem_contains(PHY_MODEM_WIFI)) {
        need = need || (now - wifi_prev_timestamp) > RADIO_PHY_TRACK_PLL_US;
    }
    if (enabled_modem_contains(PHY_MODEM_BT | PHY_MODEM_IEEE802154)) {
        need = need || (now - bt_prev_timestamp) > RADIO_PHY_TRACK_PLL_US;
    }
    if (need) {
        track_pll_internal();
    }
}

// The timer's callback, `phy_track_pll_timer_callback` (phy_common.c:101-107):
// under the PHY's lock. Not static, so the test can call it where the timer
// thread would.
void radio_phy_track_pll_tick(void *arg) {
    (void)arg;
    lock();
    track_pll_internal();
    unlock();
}

// The `ETSTimer` the adapter's timers are keyed by (timers.c): its address is
// all that matters, so the record is a block of the size the libraries' is.
static uint32_t track_timer[8];

// phy_common.c:109-117, `phy_track_pll_init`: a periodic timer of
// `PHY_TRACK_PLL_PERIOD_IN_US`.
static void track_pll_init(void) {
    radio_timer_setfn(track_timer, radio_phy_track_pll_tick, NULL);
    radio_timer_arm_ns(track_timer, (uint64_t)RADIO_PHY_TRACK_PLL_US * 1000u,
                       1);
}

// phy_common.c:119-123, `phy_track_pll_deinit`.
static void track_pll_deinit(void) {
    radio_timer_disarm(track_timer);
    radio_timer_done(track_timer);
}

// ---- Enable and disable (phy_init.c) --------------------------------------

// phy_init.c:261-269.
void esp_phy_common_clock_enable(void) {
    wifi_bt_common_module_enable();
}

void esp_phy_common_clock_disable(void) {
    wifi_bt_common_module_disable();
}

// phy_init.c:823-923 with the options above: the PHY's version in the log,
// the one full calibration with the compiled-in init data, and the
// calibration data, which the PHY keeps a copy of, freed again.
static void load_cal_and_init(void) {
    char *version = get_phy_version_str();
    radio_logf("phy_init: phy_version %s", version);
    // Written out before the calibration begins, so a calibration that never
    // returns leaves its version and its start in the console's transcript.
    progress("radio: phy: full calibration begins");

    // phy_init.c:832-836: the S3 has Wi-Fi and BLE on one module
    // (`SOC_PHY_COMBO_MODULE`).
    phy_init_param_set(1);

    esp_phy_calibration_data_t *cal_data =
        radio_calloc_internal(1, sizeof(esp_phy_calibration_data_t));
    if (cal_data == NULL) {
        radio_stop("radio: no memory for the PHY's calibration data");
    }

    // phy_init.c:863-867, `esp_phy_get_init_data`: the compiled-in table.
    const esp_phy_init_data_t *init_data = &phy_init_data;

    // phy_init.c:870-872.
    phy_bbpll_en_usb(1);

    // phy_init.c:899. A calibration that never returns (the emulator's, which
    // has no analog I2C master to poll) leaves this line as the last of the
    // console's.
    progress("radio: phy: the library's calibration begins");
    register_chipv7_phy(init_data, cal_data, PHY_RF_CAL_FULL);
    progress("radio: phy: full calibration done");

    // phy_init.c:922: the PHY keeps a copy.
    radio_free(cal_data);
}

// phy_init.c:288-352 for the S3: the first modem to enable brings the PHY up
// (the common clock, then the one calibration; a wake-up on every later
// enable), starts the PLL tracking, and sets its flag.
void esp_phy_enable(esp_phy_modem_t modem) {
    lock();
    if (phy_get_modem_flag() == 0) {
        progress("radio: phy: modem clock on");
        esp_phy_common_clock_enable();
        if (!is_calibrated) {
            load_cal_and_init();
            is_calibrated = 1;
        } else {
            phy_wakeup_init();
        }
        progress("radio: phy: pll tracking starts");
        track_pll_init();
    }
    phy_set_modem_flag(modem);
    track_pll();
    unlock();
}

// phy_init.c:354-392: the last modem to disable stops the PLL tracking,
// closes the RF and the temperature sensor and takes the clock away.
void esp_phy_disable(esp_phy_modem_t modem) {
    lock();
    phy_clr_modem_flag(modem);
    if (phy_get_modem_flag() == 0) {
        track_pll_deinit();
        phy_close_rf();
        phy_xpd_tsens();
        esp_phy_common_clock_disable();
    }
    unlock();
}
