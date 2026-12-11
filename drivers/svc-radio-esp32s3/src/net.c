// The radio's frames (net.h).
//
// Receive. The library calls `radio_net_rx_cb` on its own thread for each
// frame the station received, with the frame in a buffer it allocated (`eb`).
// The callback copies the frame into the client's ring (Saw's `radio_net_rx`),
// frees the buffer and returns. The copy is a few microseconds of loads and
// stores under the adapter's section; the call the callback ends with, the
// doorbell, is a call into the kernel, which the section does not cover. The
// doorbell is made after the last leave of whatever section the library holds
// the callback in (`radio_section_defer`), which is at once when it holds none.
//
// Transmit. The serving thread hands each frame to `esp_wifi_internal_tx`,
// which copies it into a buffer of the library's own, so the frame is wherever
// the caller keeps it and the library keeps nothing of it.

#include <stdint.h>

#include "net.h"
#include "rtos.h"

// ESP-IDF v5.4.1's `wifi_interface_t`: `WIFI_IF_STA` is 0.
#define WIFI_IF_STA 0

// The library (libnet80211).
extern int esp_wifi_internal_reg_rxcb(int interface, void *callback);
extern void esp_wifi_internal_free_rx_buffer(void *buffer);
extern int esp_wifi_internal_tx(int interface, void *buffer, uint16_t length);

static uint32_t calls;
static uint32_t queued;
static uint32_t freed;
static uint32_t sent;
static uint32_t refused;
static uint32_t told;

int radio_net_rx_cb(void *buffer, uint16_t len, void *eb) {
    calls = calls + 1;
    uint32_t took = 0;
    if (buffer != NULL) {
        took = radio_net_rx((const uint8_t *)buffer, len);
    }
    // The buffer is the callee's whatever became of the frame: a frame that
    // was dropped is as much a buffer to give back as one that was queued.
    if (eb != NULL) {
        esp_wifi_internal_free_rx_buffer(eb);
        freed = freed + 1;
    }
    if (took != 0) {
        queued = queued + 1;
        radio_section_defer(radio_net_signal);
    }
    return 0;
}

int radio_net_register(void) {
    return esp_wifi_internal_reg_rxcb(WIFI_IF_STA, (void *)radio_net_rx_cb);
}

void radio_net_unregister(void) {
    esp_wifi_internal_reg_rxcb(WIFI_IF_STA, NULL);
}

int radio_net_tx(const uint8_t *frame, uint32_t len) {
    // The library takes a 16-bit length and a mutable pointer it does not
    // write through; a frame is at most a slot, which is under 64 KiB.
    if (len > 0xffffu) {
        refused = refused + 1;
        return -1;
    }
    int code = esp_wifi_internal_tx(WIFI_IF_STA, (void *)frame, (uint16_t)len);
    if (code != 0) {
        refused = refused + 1;
        if (told == 0) {
            told = 1;
            radio_logf("radio: net: esp_wifi_internal_tx -> 0x%x (told once)",
                       (uint32_t)code);
        }
        return code;
    }
    sent = sent + 1;
    return 0;
}

uint32_t radio_net_calls(void) {
    return calls;
}

uint32_t radio_net_queued(void) {
    return queued;
}

uint32_t radio_net_freed(void) {
    return freed;
}

uint32_t radio_net_sent(void) {
    return sent;
}

uint32_t radio_net_refused(void) {
    return refused;
}
