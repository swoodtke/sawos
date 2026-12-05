#!/bin/bash
# Builds one of the ESP32 probes, images it as the port's boot would be
# written, boots it under the ESP32 emulator and writes the console to
# OUT/NAME.txt.
#
#   tests/xtensa-esp32/probe/run.sh NAME...      one or more of the names below
#   tests/xtensa-esp32/probe/run.sh all
#
#   run1      P1, at IRAM 0x40080400 (probe.ld), flash mapped from 0xD_0000
#   probe0    P1, linked at IRAM 0x40080000 (probe0.ld)
#   p2        P2: flash 0 at both windows, both MMU tables, both cores
#   p2b       P2 built -DNO_APP_MAP: the APP table and cache left as the ROM
#             left them, so core 1's first IROM fetch faults
#   t3t0      T3: TIMG0 timer 0, a short poll (-DTB=0 -DALU_SPIN)
#   t3t1      T3: TIMG0 timer 1 (-DTB=0x24 -DALU_SPIN)
#   t3lact    T3: TIMG0's LACT timer (-DLACT -DALU_SPIN)
#   t3g1      T3: TIMG1 timer 0 (-DTIMGBASE=0x3FF60000 -DALU_SPIN)
#   t3m       T3: TIMG0 timer 0 polled through the device on every pass, for
#             about half a second of counter time (no -D)
#
# OUT is $OUT, or .build/xtensa-esp32-probe in the tree. The transcripts in
# this directory are the reference; a run's counts differ with the host, and
# its lines do not. The probes are not cases of the suite. The emulator runs
# under the suite lock (tools/suite_lock.sh), and each run is cut off after
# 30 seconds.
#
# The toolchain is Espressif's, in ~/.espressif/tools: esp-clang and its
# ld.lld to build, qemu-xtensa to boot.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../../.." && pwd)
OUT=${OUT:-$ROOT/.build/xtensa-esp32-probe}
mkdir -p "$OUT"

BIN=$(ls -d "$HOME"/.espressif/tools/esp-clang/*/esp-clang/bin 2>/dev/null | tail -1)
QEMU=$(ls "$HOME"/.espressif/tools/qemu-xtensa/*/qemu/bin/qemu-system-xtensa 2>/dev/null | tail -1)
if [ -z "$BIN" ] || [ -z "$QEMU" ]; then
    echo "run.sh: needs esp-clang and qemu-xtensa under ~/.espressif/tools" >&2
    exit 1
fi

# probe NAME SOURCE SCRIPT MKIMG [CLANG FLAGS...]
probe() {
    local name=$1 src=$2 script=$3 mkimg=$4
    shift 4
    "$BIN/clang" --target=xtensa-esp-unknown-elf -mcpu=esp32 "$@" \
        -c "$HERE/$src" -o "$OUT/$name.o" || return 1
    "$BIN/ld.lld" -T "$HERE/$script" "$OUT/$name.o" -o "$OUT/$name.elf" || return 1
    python3 -I "$HERE/$mkimg" "$OUT/$name.elf" "$OUT/$name.bin" || return 1
    "$ROOT/tools/suite_lock.sh" perl -e '
        $p = fork;
        if (!$p) { exec @ARGV }
        $SIG{ALRM} = sub { kill 9, $p };
        alarm 30;
        waitpid($p, 0);
        exit($? >> 8)' \
        "$QEMU" -machine esp32 -nographic -semihosting \
        -drive "file=$OUT/$name.bin,if=mtd,format=raw" > "$OUT/$name.txt" 2>&1
    echo "$name: exit=$? ($OUT/$name.txt)"
}

run() {
    case $1 in
    run1)   probe run1 probe.S probe.ld mkimg.py ;;
    probe0) probe probe0 probe.S probe0.ld mkimg.py ;;
    p2)     probe p2 probe2.S probe2.ld mkimg2.py ;;
    p2b)    probe p2b probe2.S probe2.ld mkimg2.py -DNO_APP_MAP ;;
    t3t0)   probe t3t0 t3.S t3.ld mkimg.py -DTB=0 -DALU_SPIN ;;
    t3t1)   probe t3t1 t3.S t3.ld mkimg.py -DTB=0x24 -DALU_SPIN ;;
    t3lact) probe t3lact t3.S t3.ld mkimg.py -DLACT -DALU_SPIN ;;
    t3g1)   probe t3g1 t3.S t3.ld mkimg.py -DTIMGBASE=0x3FF60000 -DALU_SPIN ;;
    t3m)    probe t3m t3.S t3.ld mkimg.py ;;
    *)      echo "run.sh: no probe named $1" >&2; return 1 ;;
    esac
}

if [ $# -eq 0 ]; then
    echo "usage: run.sh NAME... | all" >&2
    exit 2
fi
if [ "$1" = all ]; then
    set -- run1 probe0 p2 p2b t3t0 t3t1 t3lact t3g1 t3m
fi
status=0
for n in "$@"; do
    run "$n" || status=1
done
exit $status
