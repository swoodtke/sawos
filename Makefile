# sawos — the SOS microkernel, built with the Saw toolchain.
#
# The toolchain is resolved, not assumed: tools/toolchain.py tries, in order,
# SAWLANG_ROOT / SAWC / BLADE env overrides, a `sawc` on $PATH (whose
# --version must match sawlang.pin; a mismatch is refused, not skipped), then
# a cached fetch of the pinned sha.
# Building the kernel needs a sawlang checkout (SAWLANG_ROOT or the fetch): a
# $PATH sawc alone cannot supply the `imgformat` package's sources.

# Every case on riscv32 and arm64, and each smoke platform's list on
# riscv32-flat; the rest of that profile's cases are built and linked only.
.PHONY: sos-test
sos-test:
	@python3 tools/sos_runner.py

# Every case booted on every profile, riscv32-flat included.
.PHONY: sos-test-full
sos-test-full:
	@python3 tools/sos_runner.py --full

# The tests that read documents: all that the server runs for a patch that
# changes documents alone (tools/gate.py). It boots nothing.
.PHONY: sos-docs
sos-docs:
	@python3 tools/sos_runner.py --mutant documents

# Not gating: the ESP32-C3 board smoke — bringup + memory config only. Its
# cases are `c3_cases` in tools/sos_runner.py. The C3 has no atomic
# instructions, which the runtime's locks need, so the gate does not run it;
# it is kept for the day the C3 gets real support. Nothing builds for it now:
# the runtime takes std's `SpinLock`, which sawlang refuses without atomics,
# so it stops at its first kernel compile.
#
# It needs the Espressif toolchain under ~/.espressif (QEMU with the esp32c3
# machine, and esp-clang for the no-A multilib row); the target says so and
# exits 2 if either is missing.
.PHONY: sos-smoke-esp32c3
sos-smoke-esp32c3:
	@python3 tools/sos_runner.py --board esp32c3

# Gating: the ESP32-S3 board smoke — Xtensa, call0, the Flat tier. The server
# runs it after sos-test. Its cases are the ones of `tests/cases/xtensa/` and
# the gate's that `tests/cases/smoke.toml` names: harness kernels and gate
# cases with real processes.
#
# It needs the Espressif toolchain under ~/.espressif (QEMU with the esp32s3
# machine, esp-clang and its ld.lld) on the machine that runs the gate; the
# target says so and exits 2 if either is missing, which is a red gate, not a
# skip.
.PHONY: sos-smoke-esp32s3
sos-smoke-esp32s3:
	@python3 tools/sos_runner.py --board esp32s3

# Every case booted on the ESP32-S3 and its R8 board, not the smoke's list.
.PHONY: sos-smoke-esp32s3-full
sos-smoke-esp32s3-full:
	@python3 tools/sos_runner.py --board esp32s3 --full

# The plain ESP32 board smoke, on the same machinery as the S3's
# (`_xtensa_smoke`): Xtensa, call0, the Flat tier, booted from an esptool
# image under the emulator's `esp32` machine. Its cases are the ones
# `tests/cases/` names for the `esp32`.
#
# It needs the same Espressif toolchain as the S3's (QEMU with the esp32
# machine, esp-clang and its ld.lld); the target says so and exits 2 if either
# is missing.
.PHONY: sos-smoke-esp32
sos-smoke-esp32:
	@python3 tools/sos_runner.py --board esp32
