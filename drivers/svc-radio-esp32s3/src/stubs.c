// The names the libraries reference that no ROM script resolves and no unit
// of the adapter defines, each a stub that records its name and stops the
// process (`stop.c`). The list is every such name over the seven archives (a
// member the link does not pull may name one the link never needs). It defines
// no name a ROM script `PROVIDE`s: `ets_delay_us` is the ROM's, through its
// script.
//
// By group: the C library names the libraries call and the ROM's `newlib`
// script lacks (`puts`), the libraries' print hooks, `hexstr2bin`, and the
// Wi-Fi mesh and power-save hooks a station never reaches. The PHY's
// critical-section hooks are `adapter.c`'s, its print hook and `sprintf`
// (`format.c`) are real, `phy_printf` among them (`phy_entries.c`).

#include <stddef.h>
#include <stdint.h>

#include "radio.h"

// The event base the Wi-Fi library posts under: IDF defines it as a string
// naming itself.
const char *WIFI_EVENT = "WIFI_EVENT";

// The C library.
RADIO_STUB(puts)
RADIO_STUB(hexstr2bin)

// The print hooks.
RADIO_STUB(coexist_printf)
RADIO_STUB(net80211_printf)
RADIO_STUB(pp_printf)

// The library's own hooks, which the IDF glue defines.
RADIO_STUB(add_mic_ie_bip)
RADIO_STUB(cnx_node_leave)
RADIO_STUB(ieee80211_free_beacon_eb)
RADIO_STUB(ieee80211_init_mesh_assoc_ie)
RADIO_STUB(ieee80211_is_bufferable_mmpdu)
RADIO_STUB(ieee80211_pwrsave)
RADIO_STUB(ieee80211_set_tim)
RADIO_STUB(ieee80211_vnd_mesh_quick_get)
RADIO_STUB(ieee80211_vnd_mesh_quick_set)
RADIO_STUB(ieee80211_vnd_mesh_roots_get)
RADIO_STUB(ieee80211_vnd_mesh_roots_set)
RADIO_STUB(mesh_clear_parent_candidate)
RADIO_STUB(mesh_get_parent_candidate)
RADIO_STUB(mesh_get_parent_monitor_config)
RADIO_STUB(mesh_get_rssi_threshold)
RADIO_STUB(mesh_set_ie_crypto_config)
RADIO_STUB(mesh_set_parent_candidate)
RADIO_STUB(mesh_set_parent_monitor_config)
RADIO_STUB(mesh_set_rssi_threshold)
