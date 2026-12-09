// The PHY's bring-up, ported from ESP-IDF v5.4.1 with calibration storage off
// (`CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE` unset), and the S3's clock
// and reset of the Wi-Fi and Bluetooth modem. phy.c, clock.c and
// phy_init_data.c say, function by function, where each piece comes from.
//
// The types and constants are ESP-IDF's (components/esp_phy/include/
// esp_phy_init.h, components/esp_phy/esp32s3/include/phy_init_data.h), and the
// names of the ported functions are the ones ESP-IDF gives them.

#ifndef RADIO_PHY_H
#define RADIO_PHY_H

#include <stddef.h>
#include <stdint.h>

// ---- Types (esp_phy_init.h:26-61) -----------------------------------------

typedef struct {
    uint8_t params[128];
} esp_phy_init_data_t;

typedef enum {
    PHY_MODEM_WIFI = 1,
    PHY_MODEM_BT = 2,
    PHY_MODEM_IEEE802154 = 4,
} esp_phy_modem_t;

typedef struct {
    uint8_t version[4];
    uint8_t mac[6];
    uint8_t opaque[1894];
} esp_phy_calibration_data_t;

typedef enum {
    PHY_RF_CAL_PARTIAL = 0x00000000,
    PHY_RF_CAL_NONE = 0x00000001,
    PHY_RF_CAL_FULL = 0x00000002,
} esp_phy_calibration_mode_t;

// ---- The initialization data (phy_init_data.h, phy_init_data.c) -----------

// `CONFIG_ESP_PHY_MAX_TX_POWER`: the Kconfig default of
// `ESP_PHY_MAX_WIFI_TX_POWER` (components/esp_phy/Kconfig:84-94).
#define RADIO_PHY_MAX_TX_POWER 20

// phy_init_data.h:15-17: constrain a value between `low` and `high`.
#define LIMIT(val, low, high) \
    (((val) < (low)) ? (low) : ((val) > (high)) ? (high) : (val))
#define PHY_INIT_MAGIC "PHYINIT"

extern const char phy_init_magic_pre[];
extern const esp_phy_init_data_t phy_init_data;
extern const char phy_init_magic_post[];

// ---- What the PHY library (libphy) gives the bring-up ---------------------

char *get_phy_version_str(void);
void phy_init_param_set(uint8_t combo);
int register_chipv7_phy(const esp_phy_init_data_t *init_data,
                        esp_phy_calibration_data_t *calibration,
                        esp_phy_calibration_mode_t mode);
void phy_wakeup_init(void);
void phy_close_rf(void);
void phy_xpd_tsens(void);
void phy_param_track_tot(int wifi, int ble_154);
void phy_wifi_enable_set(uint8_t enable);
void phy_bbpll_en_usb(int enable);

// ---- The ported functions (phy.c) -----------------------------------------

// `esp_phy_enable`/`esp_phy_disable`: the first modem to enable brings the PHY
// up (clock, then the one full calibration, a wake-up on every later enable),
// the last to disable closes the RF and the clock. A thread that may park.
void esp_phy_enable(esp_phy_modem_t modem);
void esp_phy_disable(esp_phy_modem_t modem);

// The modem flags (phy_common.c:125-137).
void phy_set_modem_flag(esp_phy_modem_t modem);
void phy_clr_modem_flag(esp_phy_modem_t modem);
esp_phy_modem_t phy_get_modem_flag(void);

// `esp_phy_common_clock_enable` and `_disable` (phy_init.c:261-269).
void esp_phy_common_clock_enable(void);
void esp_phy_common_clock_disable(void);

// ---- The modem's clock and reset (clock.c) --------------------------------

// `wifi_bt_common_module_enable` and `_disable` (esp_hw_support/
// periph_ctrl.c:96-123): the clock bits the Wi-Fi and Bluetooth modem share,
// counted, so the last disable clears them. `wifi_module_enable` and `_disable`
// (:127-145) are the Wi-Fi's own, and `periph_module_reset(PERIPH_WIFI_MODULE)`
// is `wifi_reset_mac`.
void wifi_bt_common_module_enable(void);
void wifi_bt_common_module_disable(void);
void wifi_module_enable(void);
void wifi_module_disable(void);
void radio_wifi_reset_mac_registers(void);

// The registers' two accessors: a word at a physical address. The defaults
// read and write the device; a test replaces both to see each access.
typedef uint32_t (*radio_reg_read_fn)(uintptr_t address);
typedef void (*radio_reg_write_fn)(uintptr_t address, uint32_t value);
void radio_reg_set(radio_reg_read_fn read, radio_reg_write_fn write);

// Registers (soc/esp32s3/register/soc/syscon_reg.h:145-195, reg_base.h:40).
#define RADIO_SYSCON_BASE 0x60026000u
#define RADIO_WIFI_CLK_EN_REG (RADIO_SYSCON_BASE + 0x14u)
#define RADIO_WIFI_RST_EN_REG (RADIO_SYSCON_BASE + 0x18u)
// `SYSTEM_WIFI_CLK_WIFI_BT_COMMON_M` (syscon_reg.h:180).
#define RADIO_WIFI_CLK_COMMON_MASK 0x78078Fu
// `SYSTEM_WIFI_CLK_WIFI_EN_M` (:171): the S3 defines the Wi-Fi's own clock mask
// as 0, so `wifi_module_enable` writes the register back as it was.
#define RADIO_WIFI_CLK_WIFI_MASK 0x0u
// `SYSTEM_WIFIMAC_RST` (:205): the Wi-Fi MAC's reset bit.
#define RADIO_WIFIMAC_RST 0x4u

// ---- The modem's clocks as the system's start-up leaves them (clock.c) -----

// `esp_perip_clk_init`'s Wi-Fi and Bluetooth part for the S3
// (components/esp_system/port/soc/esp32s3/clk.c:326-333), which ESP-IDF runs
// before any application: the clock bits of the modem that are on for good
// (`SYSTEM_WIFI_CLK_EN`, the Wi-Fi MAC's among them) are set, the three it
// switches off are cleared, and the light-sleep clock is the RTC slow clock.
// The ESP32-S3 boots with them gated; the MAC's `hal_init` polls its ready bit
// for ever without them. The radio runs it before it starts Wi-Fi.
void radio_wifi_clock_init(void);

// `SYSTEM_WIFI_CLK_EN` (soc/esp32s3/register/soc/syscon_reg.h:164), and the
// bits the start-up clears first: `SYSTEM_WIFI_CLK_I2C_CLK_EN` (bit 5),
// `SYSTEM_WIFI_CLK_UNUSED_BIT12` and `SYSTEM_WIFI_CLK_SDIO_HOST_EN` (bit 13);
// the others it clears are masks the S3 defines as 0 (:170-177).
#define RADIO_WIFI_CLK_ON 0x00FB9FCFu
#define RADIO_WIFI_CLK_OFF 0x00003020u
// SYSTEM's `BT_LPCK_DIV_INT` (`SYSTEM_BT_LPCK_DIV_NUM`, bits 11:0) and
// `BT_LPCK_DIV_FRAC` (system_reg.h:629-667) with its clock selects
// (`SYSTEM_LPCLK_SEL_XTAL32K`, `_XTAL`, `_8M`, `_RTC_SLOW`: bits 27 to 24).
#define RADIO_BT_LPCK_DIV_INT_REG 0x600C0028u
#define RADIO_BT_LPCK_DIV_FRAC_REG 0x600C002Cu
#define RADIO_BT_LPCK_DIV_NUM 0x00000FFFu
#define RADIO_LPCLK_SEL_ALL 0x0F000000u
#define RADIO_LPCLK_SEL_RTC_SLOW 0x01000000u

// ---- The modem's power domain (clock.c) -----------------------------------

// `esp_wifi_bt_power_domain_on` and `_off` (components/esp_phy/src/
// phy_init.c:394-430, S3's `SOC_PM_MODEM_PD_BY_SW`) with the count that makes
// the first on and the last off act: clear (or set) the domain's force-off and
// force-isolate bits in RTC_CNTL, with the modem reset pulsed between them.
// `esp_wifi_power_domain_on` is the Wi-Fi's name for the first
// (phy_init.c:1171).
void esp_wifi_bt_power_domain_on(void);
void esp_wifi_bt_power_domain_off(void);
void esp_wifi_power_domain_on(void);
void esp_wifi_power_domain_off(void);

// RTC_CNTL (soc/esp32s3/register/soc/rtc_cntl_reg.h): `DIG_PWC` and `DIG_ISO`,
// and their bits for the Wi-Fi's domain.
#define RADIO_RTC_BASE 0x60008000u
#define RADIO_RTC_DIG_PWC_REG (RADIO_RTC_BASE + 0x90u)
#define RADIO_RTC_DIG_ISO_REG (RADIO_RTC_BASE + 0x94u)
#define RADIO_RTC_WIFI_FORCE_PD (1u << 17)
#define RADIO_RTC_WIFI_FORCE_ISO (1u << 28)
// `MODEM_RESET_FIELD_WHEN_PU` (syscon_reg.h:213-220): Wi-Fi baseband, front
// end and MAC, the Bluetooth baseband and MAC and their registers.
#define RADIO_MODEM_RESET_WHEN_PU 0x2a1fu

// ---- The library's print hooks (phy_entries.c) ----------------------------

// `phy_printf` and `rtc_printf` (components/esp_phy/src/lib_printf.c:23-62):
// the PHY library's own log, formatted into a line of at most 79 characters
// with its trailing newlines and spaces cut, and appended to the log ring
// behind `phy: ` or `rtc: `. A line that is empty after the cut is not logged.
int phy_printf(const char *format, ...);
int rtc_printf(const char *format, ...);

// ---- The seams of the ported code (phy.c) ---------------------------------

// The PHY's critical section and the two the I2C master of the PHY takes are
// the adapter's (adapter.c, `phy_enter_critical`).

// The time the PHY's `track pll` timer is armed for, in microseconds
// (phy_common.c:35, `PHY_TRACK_PLL_PERIOD_IN_US`).
#define RADIO_PHY_TRACK_PLL_US 1000000u

// Whether the PHY has been calibrated: the tests read it.
int radio_phy_calibrated(void);

// What the PLL tracking timer runs (phy_common.c:101-107), under the PHY's
// lock; the test calls it where the timer thread would.
void radio_phy_track_pll_tick(void *argument);

#endif
