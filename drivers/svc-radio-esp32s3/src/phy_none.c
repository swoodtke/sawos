// The Wi-Fi table's PHY, clock and reset entries for a program that links the
// adapter without the PHY library: each stops the process, as the stub of an
// entry nobody implemented does. The radio itself links `phy_entries.c`; the
// test programs of the adapter's other units link this.

#include "radio.h"

RADIO_STUB(radio_wifi_phy_enable)
RADIO_STUB(radio_wifi_phy_disable)
RADIO_STUB(radio_wifi_phy_update_country_info)
RADIO_STUB(radio_wifi_wifi_reset_mac)
RADIO_STUB(radio_wifi_wifi_clock_enable)
RADIO_STUB(radio_wifi_wifi_clock_disable)
RADIO_STUB(radio_wifi_wifi_rtc_enable_iso)
RADIO_STUB(radio_wifi_wifi_rtc_disable_iso)
