// The Ethernet driver's barrier on Xtensa: `memw` orders every load and store
// before it, the frame buffers' and the descriptors' in the device's window
// alike, ahead of every one after it, for the device as well as for the
// processor. Saw has no spelling of it, so it is C.

void sos_netdrv_fence(void) {
    __asm__ volatile("memw" ::: "memory");
}
