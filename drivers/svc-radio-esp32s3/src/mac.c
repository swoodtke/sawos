// The MAC addresses the libraries ask for, derived from the base MAC in the
// eFuse block's read registers as ESP-IDF v5.4.1 derives them.
//
// The base address is the S3's factory MAC. Its two registers are
// `EFUSE_RD_MAC_SPI_SYS_0_REG` and `_1_REG`, at offsets 0x44 and 0x48 of the
// eFuse block at 0x6000_7000 (components/soc/esp32s3/register/soc/
// efuse_reg.h:675-691, reg_base.h:13), holding the low 32 bits and the high 16
// bits of the address. IDF reads the address as the field `MAC_FACTORY`, six
// one-byte descriptors from bit 40 down to bit 0 of the block's first two
// words (components/efuse/esp32s3/esp_efuse_table.c:695-700), each placed at
// the next octet of the result (components/efuse/src/esp_efuse_utility.c:
// 38-110), so octet 0 is bits 15:8 of the second word, octet 1 its bits 7:0,
// and octets 2 to 5 the first word's bytes from its most significant down.
//
// The base address is read once, when the window is given
// (`radio_efuse_set_base` copies the six octets while the mapping is held), and
// every later read answers from the copy, so a mapping that goes away takes
// nothing with it. The radio's
// `main` keeps no mapping for the threads that call these entries later.
//
// `esp_read_mac` derives the other interfaces from it with the S3's default
// of four universal addresses (components/esp_hw_support/port/esp32s3/
// Kconfig.mac:1-30): the soft AP is the base plus 1 in the last octet, the BT
// controller's the base plus 2 (components/esp_hw_support/mac_addr.c:14-19,
// :363-399) and Ethernet's the base plus 3 (:401-407), each without carry.

#include <stddef.h>
#include <stdint.h>

#include "platform.h"
#include "radio.h"
#include "rtos.h"

// Register offsets of the eFuse block.
#define RD_MAC_SPI_SYS_0 (0x44u / 4u)
#define RD_MAC_SPI_SYS_1 (0x48u / 4u)

// `esp_mac_type_t`: `ESP_MAC_WIFI_STA`, `_WIFI_SOFTAP`, `_BT`, `_ETH`, and
// `ESP_MAC_BASE` and `ESP_MAC_EFUSE_FACTORY`, which `s_mac_table` answers with
// the base address on the S3 (components/esp_hw_support/include/esp_mac.h:
// 22-39, mac_addr.c:43-61). The IEEE 802.15.4 type 4 and the extension type 7
// and the custom type 8 are not the S3's.
enum {
    MAC_STA = 0, MAC_SOFTAP = 1, MAC_BT = 2, MAC_ETH = 3,
    MAC_BASE = 5, MAC_FACTORY = 6,
};

// `ESP_ERR_INVALID_ARG` and `ESP_ERR_NOT_SUPPORTED`.
#define ERR_INVALID_ARG 0x102
#define ERR_NOT_SUPPORTED 0x106

static uint8_t latched[6];
static uint8_t is_latched;

void radio_efuse_set_base(const volatile uint32_t *base) {
    radio_cs_enter();
    if (base == NULL) {
        is_latched = 0;
    } else {
        uint32_t low = base[RD_MAC_SPI_SYS_0];
        uint32_t high = base[RD_MAC_SPI_SYS_1];
        latched[0] = (uint8_t)(high >> 8);
        latched[1] = (uint8_t)high;
        latched[2] = (uint8_t)(low >> 24);
        latched[3] = (uint8_t)(low >> 16);
        latched[4] = (uint8_t)(low >> 8);
        latched[5] = (uint8_t)low;
        is_latched = 1;
    }
    radio_cs_leave();
}

void radio_mac_base(uint8_t mac[6]) {
    if (!is_latched) {
        radio_stop("radio: the base MAC was asked for before the eFuse "
                   "window was read");
    }
    for (uint32_t i = 0; i < 6; i = i + 1) {
        mac[i] = latched[i];
    }
}

int radio_wifi_read_mac(uint8_t *mac, unsigned int type) {
    RADIO_ENTRY();
    if (mac == NULL) {
        return ERR_INVALID_ARG;
    }
    if (type > MAC_ETH && type != MAC_BASE && type != MAC_FACTORY) {
        return ERR_NOT_SUPPORTED;
    }
    radio_mac_base(mac);
    if (type <= MAC_ETH) {
        mac[5] = (uint8_t)(mac[5] + type);
    }
    return 0;
}

// The BLE controller's `_read_efuse_mac`: the Bluetooth address
// (components/bt/controller/esp32c3/bt.c:728-736).
int radio_bt_read_efuse_mac(uint8_t *mac) {
    RADIO_ENTRY();
    return radio_wifi_read_mac(mac, MAC_BT);
}
