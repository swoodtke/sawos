# svc-openeth

The network driver for the ESP32-S3 emulator's OpenCores Ethernet MAC, serving
`netdevproto`. **No ESP32-S3 has this device:** Espressif's QEMU models it at
`0x600C_D000`, and the driver runs on the emulator alone
(`hal/xtensa-esp32s3/ABI.md` §22). Its package manifest has an Xtensa section
and no other.

It is the counterpart of `svc-virtio-net`: the same wire, the same client
(`tests/net-ping` pings through either), a different device. Every decision
about the device is in `drivers/openeth`, a hosted library with a fake device;
this package is the process around it.

## What it holds

- The MAC's window (`OPENETH`, the board's device row of that name): the
  registers and the 128 buffer descriptors, which are the device's own storage.
  Only the frames' buffers are memory, so only they are pinned.
- The MAC's interrupt, matrix source 0, taken through a Waiter with the serve
  end.
- A pool record, `ring`, which each client's ring is allocated from,
  contiguous, mapped, pinned while the device may address it, laid out as a
  `pktring`, and sent to the client in the reply to `Attach` as a sibling that
  can be mapped and transferred and neither pinned nor unpinned.

## How a frame goes

Frames are zero copy. A receive descriptor's buffer is a free `ToClient` slot
and a transmit descriptor's is a published `ToServer` slot: the descriptor
holds the pin's base and the checked slot's offset, and its length is the
checked length word. The driver never reads a frame's bytes.

- **Receive.** At `Attach` and whenever slots are returned, a free slot is
  posted to each free receive descriptor (64 of them). A descriptor completes
  in posting order; its length is checked (a header and the check sequence at
  least, and no more than the device can write) and its failure bits, the
  check sequence is taken off, and the slot is published. A frame longer than
  the MTU's is dropped and counted in `rx_dropped`: its descriptor is spent
  and its slot published with a length of 0, which the client drops as a
  runt, so the slots stay in the order the descriptors complete in.
- **Transmit.** Published slots are given to free transmit descriptors (64),
  a slot whose length is not an Ethernet frame of the MTU being refused and
  counted. The model sends at once, so the descriptors complete in the same
  call and the slots are released.
- **Interrupts.** One cause is a frame sent, one a frame received, one a frame
  dropped for want of a receive descriptor (`rx_dropped`). The device has no
  link-change interrupt: the link is read from the PHY on every interrupt.

## The lines it prints

`SOS openeth: mac M, link up, mtu 1500, descriptors 64 and 64` at start; one
line at the end naming how it stopped (`client gone`, a refusal, a device
fault, a ring fault) and one with the counts.

## Exit codes

0 the client is gone; 1 a refusal at start (the window is not the device, the
PHY does not answer, a pin refused); 2 a value of the client's ring failed a
check; 3 a value of the device's failed one; 4 a reset the driver could not see
complete, which leaves the ring pinned, since the device may still write it.

## Tests

`drivers/openeth` is the library's hosted tests, with a fake device that
models what the emulator does and misbehaves one way at a time. The S3 smoke's
`net_ping_r8` runs the gate's `net_ping` over this driver on the `esp32s3-r8`
board, with the runner's peer on the NIC's netdev and its log held line for
line; `openeth_no_device` runs it in a machine with no MAC. The gate's `svc-net`
cases (UDP, TCP, DHCP, the socket refusals), its DHCP client and the wire
refusals of its `netdevproto` (`net_attach_*`, `net_ring_*`,
`net_protocol_states`, `net_tx_length`, `net_client_dies`) run again over it as
`<case>_r8`, from `tests/images/<case>_s3.toml`. Two differences are the
device's: it pads a frame to 64 bytes, and it drops a frame for want of a
receive descriptor where the virtio device holds it, so `net_slow_client` is
not run here.
