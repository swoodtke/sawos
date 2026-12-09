/*
 * SPDX-FileCopyrightText: 2015-2024 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */

// The S3's clock and reset of the Wi-Fi and Bluetooth modem, ported from
// ESP-IDF v5.4.1: components/esp_hw_support/periph_ctrl.c and
// components/hal/esp32s3/include/hal/clk_gate_ll.h. The S3 does not define
// `SOC_MODEM_CLOCK_IS_INDEPENDENT`, so the modem's clock is the common-clock
// bits of the Wi-Fi clock register (`modem_clock.c`, the independent clock's
// code, is not part of this chip's bring-up).
//
// The registers are in the SYSCON block (0x6002_6000). Their addresses are the
// physical ones on every tier, as the libraries' own are, and a test replaces
// the two accessors (`radio_reg_set`) to see each access.
//
// ESP-IDF guards the reference counts and the read-modify-writes with a
// spin lock (`periph_spinlock`); the radio's guard is its critical section
// (section.c).

#include <stdint.h>

#include "phy.h"
#include "rtos.h"

static uint32_t device_read(uintptr_t address) {
    return *(volatile uint32_t *)address;
}

static void device_write(uintptr_t address, uint32_t value) {
    *(volatile uint32_t *)address = value;
}

static radio_reg_read_fn reg_read = device_read;
static radio_reg_write_fn reg_write = device_write;

void radio_reg_set(radio_reg_read_fn read, radio_reg_write_fn write) {
    reg_read = read != NULL ? read : device_read;
    reg_write = write != NULL ? write : device_write;
}

// `DPORT_SET_PERI_REG_MASK` and `DPORT_CLEAR_PERI_REG_MASK`
// (soc/esp32s3/include/soc/dport_access.h): a read-modify-write, made even
// when the mask is zero.
static void set_mask(uintptr_t address, uint32_t mask) {
    reg_write(address, reg_read(address) | mask);
}

static void clear_mask(uintptr_t address, uint32_t mask) {
    reg_write(address, reg_read(address) & ~mask);
}

// `ref_counts[PERIPH_WIFI_BT_COMMON_MODULE]` (periph_ctrl.c:20).
static uint32_t common_refs;

// periph_ctrl.c:96-108, `periph_ll_wifi_bt_module_enable_clk`
// (clk_gate_ll.h:267-270).
void wifi_bt_common_module_enable(void) {
    radio_cs_enter();
    if (common_refs == 0) {
        set_mask(RADIO_WIFI_CLK_EN_REG, RADIO_WIFI_CLK_COMMON_MASK);
    }
    common_refs = common_refs + 1;
    radio_cs_leave();
}

// periph_ctrl.c:110-123, `periph_ll_wifi_bt_module_disable_clk`
// (clk_gate_ll.h:272-275).
void wifi_bt_common_module_disable(void) {
    radio_cs_enter();
    common_refs = common_refs - 1;
    if (common_refs == 0) {
        clear_mask(RADIO_WIFI_CLK_EN_REG, RADIO_WIFI_CLK_COMMON_MASK);
    }
    radio_cs_leave();
}

// periph_ctrl.c:127-134, `periph_ll_wifi_module_enable_clk_clear_rst`
// (clk_gate_ll.h:289-293): set the Wi-Fi clock bits and clear the core reset
// mask `0`.
void wifi_module_enable(void) {
    radio_cs_enter();
    set_mask(RADIO_WIFI_CLK_EN_REG, RADIO_WIFI_CLK_WIFI_MASK);
    clear_mask(RADIO_WIFI_RST_EN_REG, 0);
    radio_cs_leave();
}

// periph_ctrl.c:138-145, `periph_ll_wifi_module_disable_clk_set_rst`
// (clk_gate_ll.h:295-299).
void wifi_module_disable(void) {
    radio_cs_enter();
    clear_mask(RADIO_WIFI_CLK_EN_REG, RADIO_WIFI_CLK_WIFI_MASK);
    set_mask(RADIO_WIFI_RST_EN_REG, 0);
    radio_cs_leave();
}

// `periph_module_reset(PERIPH_WIFI_MODULE)` (periph_ctrl.c:84-93,
// clk_gate_ll.h:277-281 with :116-117's mask `SYSTEM_WIFIMAC_RST` and :234's
// register `SYSTEM_CORE_RST_EN_REG`): set the Wi-Fi MAC's reset bit, then
// clear it.
void radio_wifi_reset_mac_registers(void) {
    radio_cs_enter();
    set_mask(RADIO_WIFI_RST_EN_REG, RADIO_WIFIMAC_RST);
    clear_mask(RADIO_WIFI_RST_EN_REG, RADIO_WIFIMAC_RST);
    radio_cs_leave();
}

// ---- The modem's clocks as the system leaves them
// ----------------------------

void radio_wifi_clock_init(void) {
    radio_cs_enter();
    // clk.c:326-328: the clocks the S3 starts without, on.
    clear_mask(RADIO_WIFI_CLK_EN_REG, RADIO_WIFI_CLK_OFF);
    set_mask(RADIO_WIFI_CLK_EN_REG, RADIO_WIFI_CLK_ON);
    // clk.c:330-333: the light-sleep clock is the RTC slow clock, undivided.
    reg_write(RADIO_BT_LPCK_DIV_INT_REG,
              reg_read(RADIO_BT_LPCK_DIV_INT_REG) & ~RADIO_BT_LPCK_DIV_NUM);
    clear_mask(RADIO_BT_LPCK_DIV_FRAC_REG, RADIO_LPCLK_SEL_ALL);
    set_mask(RADIO_BT_LPCK_DIV_FRAC_REG, RADIO_LPCLK_SEL_RTC_SLOW);
    radio_cs_leave();
}

// ---- The modem's power domain ---------------------------------------------

// `esp_wifi_bt_power_domain_on` and `_off` (phy_init.c:394-430), the bodies the
// S3's `SOC_PM_MODEM_PD_BY_SW` selects, under the count `s_wifi_bt_pd_
// controller` keeps. The clock the reset needs is the modem's common one.
static uint32_t domain_count;

// `esp_rom_delay_us` over the Monotonic clock: the ROM's loop needs its
// calibrated rate, which the radio checks apart (`radio_rom_rate_check`).
static void delay_us(uint64_t us) {
    uint64_t end = radio_now_us() + us;
    while (radio_now_us() < end) {
    }
}

void esp_wifi_bt_power_domain_on(void) {
    radio_cs_enter();
    uint32_t first = domain_count == 0;
    domain_count = domain_count + 1;
    radio_cs_leave();
    if (!first) {
        return;
    }
    clear_mask(RADIO_RTC_DIG_PWC_REG, RADIO_RTC_WIFI_FORCE_PD);
    delay_us(10);
    wifi_bt_common_module_enable();
    // The modem's reset, when it powers up.
    set_mask(RADIO_WIFI_RST_EN_REG, RADIO_MODEM_RESET_WHEN_PU);
    clear_mask(RADIO_WIFI_RST_EN_REG, RADIO_MODEM_RESET_WHEN_PU);
    clear_mask(RADIO_RTC_DIG_ISO_REG, RADIO_RTC_WIFI_FORCE_ISO);
    wifi_bt_common_module_disable();
}

void esp_wifi_bt_power_domain_off(void) {
    radio_cs_enter();
    domain_count = domain_count - 1;
    uint32_t last = domain_count == 0;
    radio_cs_leave();
    if (last) {
        set_mask(RADIO_RTC_DIG_ISO_REG, RADIO_RTC_WIFI_FORCE_ISO);
        set_mask(RADIO_RTC_DIG_PWC_REG, RADIO_RTC_WIFI_FORCE_PD);
    }
}

void esp_wifi_power_domain_on(void) {
    esp_wifi_bt_power_domain_on();
}

void esp_wifi_power_domain_off(void) {
    esp_wifi_bt_power_domain_off();
}
