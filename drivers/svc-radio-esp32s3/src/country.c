// The regulatory configuration the libraries are given: the build's
// `radioconfig`, recorded by `main`, laid out as the `wifi_country_t`
// `esp_wifi_set_country` takes.

#include <stdint.h>

#include "platform.h"
#include "radio.h"
#include "rtos.h"

static struct radio_country country;
static uint8_t is_set;

void radio_country_set(uint32_t first, uint32_t second, uint32_t schan,
                       uint32_t nchan, uint32_t policy) {
    radio_cs_enter();
    country.cc[0] = (char)first;
    country.cc[1] = (char)second;
    country.cc[2] = '\0';
    country.schan = (uint8_t)schan;
    country.nchan = (uint8_t)nchan;
    country.max_tx_power = 0;
    country.policy = policy;
    is_set = 1;
    radio_cs_leave();
}

const struct radio_country *radio_country_get(void) {
    if (!is_set) {
        radio_stop("radio: the country was never set: nothing is left at a "
                   "library default");
    }
    return &country;
}
