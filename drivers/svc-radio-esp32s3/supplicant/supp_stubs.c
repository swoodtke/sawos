/*
 * SPDX-License-Identifier: Apache-2.0
 */

// What the supplicant's units name and the radio does not build: each stops
// the radio with its name, as the adapter's stubs do, unless it says it does
// something else.

#include <stddef.h>

#include "radio.h"

// The C library's calendar functions, which `utils/common.c`'s `os_mktime` and
// `os_gmtime` name. No station path converts a date.
RADIO_STUB(gmtime)
RADIO_STUB(mktime)

// `wpa_receive` is the soft-AP's EAPOL entry (`ap/wpa_auth.c`), which
// `wpa_ap_rx_eapol` names; the soft-AP is not built.
RADIO_STUB(wpa_receive)

// `wps_get_wps_sm_cb` (`esp_wps.c`) answers the WPS callbacks the station
// registered while a WPS session runs, and NULL otherwise; the station's
// disconnect handler asks for them at every disconnect. WPS is not built, so
// there are none and the answer is NULL. It is not a stub that stops the
// radio, because the disconnect that asks for it is an ordinary one.
void *wps_get_wps_sm_cb(void) {
    return NULL;
}
