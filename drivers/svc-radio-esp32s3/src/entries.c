// The entry points a station and the BLE controller reach, called once each
// with arguments the stubs never let it use. They are what the link keeps the
// libraries alive by: with nothing here the linker would drop every library
// member, and a name referenced only from dead code would never be reported
// undefined. The adapter tables are passed where IDF passes them, so they are
// kept as well.
//
// The prototypes take pointers and words of the right width and nothing
// more: the real signatures are the libraries' own, which no header of the
// pin states.

#include <stddef.h>
#include <stdint.h>

#include "platform.h"
#include "radio.h"

// The mask ROM's, by the names its scripts give them (`radio.ld`).
extern void ets_install_putc1(radio_rom_putc_fn function);
extern void ets_install_putc2(radio_rom_putc_fn function);

// The tables, in tables.c.
extern struct wifi_osi_funcs g_wifi_osi_funcs;
extern struct coex_adapter_funcs g_coex_adapter_funcs;
extern struct bt_osi_funcs g_bt_osi_funcs;

// Wi-Fi, in libnet80211.
extern int esp_wifi_init_internal(const void *config);
extern int esp_wifi_set_mode(int mode);
extern int esp_wifi_start(void);
extern int esp_wifi_scan_start(const void *config, int block);
extern int esp_wifi_connect_internal(void);
extern int esp_wifi_internal_reg_rxcb(int interface, void *callback);
extern int esp_wifi_internal_tx(int interface, void *buffer, uint16_t length);
extern int esp_wifi_set_country(const void *country);

// The PHY, in libphy.
extern int register_chipv7_phy(const void *init_data, void *calibration,
                               int mode);
extern void phy_wakeup_init(void);

// Coexistence, in libcoexist.
extern int esp_coex_adapter_register(void *functions);
extern int coex_pre_init(void);
extern int coex_init(void);
extern int coex_enable(void);

// The BLE controller, in libbtdm_app.
extern int btdm_osi_funcs_register(void *functions);
extern int btdm_controller_init(void *config);
extern int btdm_controller_enable(int mode);
extern int API_vhci_host_register_callback(const void *callback);
extern void API_vhci_host_send_packet(uint8_t *data, uint16_t length);

// What `esp_wifi_init_internal` is given: IDF's `wifi_init_config_t` begins
// with the pointer to the table, and the stubs read nothing past it.
struct init_config {
    const struct wifi_osi_funcs *osi_funcs;
    uint32_t rest[64];
};

static const struct init_config wifi_config = {&g_wifi_osi_funcs, {0}};
static uint8_t scratch[64];

void radio_link_entries(void) {
    // The first act: the ROM's own prints go to the log ring, not to UART0.
    radio_rom_putc_install(ets_install_putc1, ets_install_putc2);
    esp_wifi_init_internal(&wifi_config);
    esp_wifi_set_mode(1);
    esp_wifi_start();
    esp_wifi_scan_start(scratch, 0);
    esp_wifi_connect_internal();
    esp_wifi_internal_reg_rxcb(0, scratch);
    esp_wifi_internal_tx(0, scratch, sizeof scratch);
    esp_wifi_set_country(radio_country_get());
    register_chipv7_phy(scratch, scratch, 0);
    phy_wakeup_init();
    esp_coex_adapter_register(&g_coex_adapter_funcs);
    coex_pre_init();
    coex_init();
    coex_enable();
    btdm_osi_funcs_register(&g_bt_osi_funcs);
    btdm_controller_init(scratch);
    btdm_controller_enable(1);
    API_vhci_host_register_callback(scratch);
    API_vhci_host_send_packet(scratch, sizeof scratch);
}

// What keeps the link's entry unit alive. The radio's `main` runs the
// bring-up (`radio_bringup`), which reaches only part of what the libraries
// are linked for; `radio_link_entries` reaches the rest, and the link checks
// (`tools/radiolink.py`) hold the libraries to that. Nothing sets the word, so
// the call is never made, and the linker, which cannot know that, keeps the
// unit and everything it calls.
volatile uint32_t radio_link_probe;

void radio_link_keep(void) {
    if (radio_link_probe != 0) {
        radio_link_entries();
    }
}
