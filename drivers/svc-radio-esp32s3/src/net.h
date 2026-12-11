// The radio's frames: the Wi-Fi library's receive callback, its transmit call
// and the doorbell between them and the serving thread. The decisions are
// `drivers/netdevserve`'s and the ring is Saw's (`src/main.saw`); this file is
// the C half that touches the library.
//
// Every name of the library's is ESP-IDF v5.4.1's, from
// components/esp_wifi/include/esp_private/wifi.h:
//
//   `wifi_rxcb_t`                    :221, `esp_err_t (*)(void *buffer,
//                                    uint16_t len, void *eb)`
//   `esp_wifi_internal_reg_rxcb`     :235, one callback for each interface
//   `esp_wifi_internal_free_rx_buffer` :118, frees `eb`, the buffer the driver
//                                    allocated for the frame
//   `esp_wifi_internal_tx`           :142, "makes a copy of the input buffer
//                                    and then forwards the buffer copy to WiFi
//                                    driver": the caller's buffer is its own
//                                    again as the call returns

#ifndef RADIO_NET_H
#define RADIO_NET_H

#include <stdint.h>

// Saw's (`src/main.saw`), called by this file:
//
// `radio_net_rx` copies the first `len` bytes of `frame` into the next free
// `ToClient` slot of the attached client's ring under the radio's section
// (`netdevserve`'s `Core.receive`), and answers 1 when the frame was queued and
// the serving thread is owed a doorbell, 0 when it was dropped and counted.
// It makes no call into the kernel.
extern uint32_t radio_net_rx(const uint8_t *frame, uint32_t len);

// `radio_net_signal` signals the serving thread's event that the ring has
// something to report. It is a call into the kernel.
extern void radio_net_signal(void);

// The library's receive callback for the station interface (`wifi_rxcb_t`).
// It runs on the library's thread, possibly inside a section of the library's:
// it copies the frame (`radio_net_rx`), frees the library's buffer and, for a
// frame that was queued, asks for the doorbell after the last leave of the
// section it is in, if any (`radio_section_defer`). It answers `ESP_OK`: the
// buffer is freed whatever became of the frame.
int radio_net_rx_cb(void *buffer, uint16_t len, void *eb);

// Register `radio_net_rx_cb` as the station's callback, and clear it.
// 0, or the library's code.
int radio_net_register(void);
void radio_net_unregister(void);

// Hand a frame to the library: `esp_wifi_internal_tx` on the station
// interface. The library copies it. 0, or the library's code, which is counted
// and told once in the ring.
int radio_net_tx(const uint8_t *frame, uint32_t len);

// What the callback and the transmit call did since the start: callbacks made,
// frames queued, buffers freed, frames sent and frames the library refused.
uint32_t radio_net_calls(void);
uint32_t radio_net_queued(void);
uint32_t radio_net_freed(void);
uint32_t radio_net_sent(void);
uint32_t radio_net_refused(void);

#endif
