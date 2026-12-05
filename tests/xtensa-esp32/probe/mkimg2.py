"""An ESP32 flash image under the r2 map: an esptool image of the ELF's RAM
segments at 0x1000; a segment in the IBUS window (0x400D_0000 up) at
VMA - 0x400D_0000 and one in the DBUS window (0x3F40_0000 up) at
VMA - 0x3F40_0000: flash 0 at each window's base."""
import struct, sys
elf, out = sys.argv[1], sys.argv[2]
data = open(elf, "rb").read()
entry, = struct.unpack_from("<I", data, 24)
phoff, = struct.unpack_from("<I", data, 28)
phentsize, phnum = struct.unpack_from("<HH", data, 42)
RAM = ((0x40070000, 0x400A0000), (0x3FFAE000, 0x40000000))
WINDOWS = ((0x400D0000, 0x40400000), (0x3F400000, 0x3F800000))
image = bytearray(b"\xff" * (4 << 20))
segs = []
for i in range(phnum):
    t, off, va, pa, fs, ms, fl, al = struct.unpack_from("<8I", data, phoff + phentsize * i)
    if t != 1 or fs == 0:
        continue
    body = data[off:off + fs]
    if any(lo <= va and va + fs <= hi for lo, hi in RAM):
        segs.append((va, body + b"\0" * (-len(body) % 4)))
        continue
    for lo, hi in WINDOWS:
        if lo <= va and va + fs <= hi:
            o = va - lo
            assert o >= 0x10000, "flash below 64 KiB is the boot image's"
            image[o:o + fs] = body
            print("flash %#x <- %#x (%d bytes)" % (o, va, fs))
            break
    else:
        sys.exit("segment at %#x is neither RAM nor a window" % va)
hdr = bytearray(struct.pack("<BBBBI", 0xE9, len(segs), 2, 0x20, entry))
hdr += struct.pack("<B3sHBHH4sB", 0xEE, b"\0\0\0", 0, 0, 0, 0xFFFF, b"\0" * 4, 0)
ck = 0xEF
for a, s in segs:
    hdr += struct.pack("<II", a, len(s)) + s
    for b in s:
        ck ^= b
hdr += b"\0" * (15 - len(hdr) % 16) + bytes([ck])
image[0x1000:0x1000 + len(hdr)] = hdr
open(out, "wb").write(image)
print("segments", [(hex(a), len(s)) for a, s in segs], "header bytes", len(hdr))
