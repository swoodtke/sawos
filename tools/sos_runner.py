#!/usr/bin/env python3
"""SOS QEMU test harness.

Builds the freestanding SOS kernel (and, for the cases that need one, a root
server image), runs it under QEMU `virt` on every profile SOS targets, and
asserts the console transcript and the emulator's exit status. `make sos-test`
green means sawc-built code boots, crosses into user mode, and gets the right
answer or the right diagnostic on every profile; any profile failing is red.

One arch-free kernel (`kernel/core/`) plus one directory per machine
(`hal/<arch>/kernel/`) is what makes a new target a table entry and a
directory. `_check_arch_free` keeps that true: an architecture name in the
arch-free kernel would still compile, and would only be wrong on the profile
nobody happened to be building.

Every kernel source builds under `--no-hidden-alloc`, so any compiler-inserted
allocation the source does not name breaks the build here.

The images are built by the image builder, `tools/sosimage/` (a hosted Saw
program; see "The image builder" below). Per architecture:
  1. sosimage native : boot.S, any trap entry split out of it, sink.c (board
                       hooks + protection) and support.c (the arena accessors
                       and the word atomics — the C that must stay C), once
     sosimage board  : the profile's `hal/<profile>/board.toml`, held to the
                       profile and to the HAL's numbers, once
  2. blade           : every root and child package the cases name, once
  3. sosimage kernel : each kernel entry the cases boot, once (sawc
                       --freestanding --no-hidden-alloc --target <triple>,
                       --module-path kcore=… hal=… — the arch-free kernel and
                       the HAL it reaches the machine through)
Per case:
  4. sosimage link   : the `.payload` blob, if the case has one — EITHER a
                       hand-written `.S` from `tests/<arch>/` (user-mode code,
                       hand-assembled sosimgs) OR a root package's image —,
                       the child images and the boot region table; ld.lld
                       with the HAL's virt.ld --gc-sections -> <name>.elf
  5. qemu            : run with a hard timeout; capture console stdout + exit
                       status

A root package (`root_pkg`) is a real Blade package with `[sos] emit =
"sosimg"` in its manifest and a `[sos.<triple>]` section per machine, so the
two-image cases exercise the same build path any SOS process uses, and one
unchanged `src/` builds for every profile.

QEMU, ld.lld and clang are host prerequisites, not Blade-managed; the harness
probes for them up front and fails with an install hint.

The sawlang side (the compiler, Blade, and the
`imgformat`/`toml`/`semver`/`sha256` packages) is not a host prerequisite and
no path to it is computed here: it comes from `tools/toolchain.py`, the one
place allowed to locate a sawlang artifact.

`--arch <name>` runs one architecture, for development; the gate runs all.
`--arch arm64-hvf` is the arm64 board under the host's hardware accelerator,
which the gate does not run (`ARM64_HVF`).

The full suite is riscv32 and arm64, the 32-bit and the 64-bit target, where
every case boots. riscv32-flat, the ESP32-S3 and its R8 board and the ESP32
run a smoke: the cases `tests/cases/smoke.toml` names boot, and on the Xtensa
boards every case that exists for the part alone, and every other case is built
and linked and not booted, so what a build can catch is caught on every
platform. `--case` boots the cases it names anywhere and `--full` boots every
case on every platform.

`-j N` runs N package builds, and then N cases, at a time. It defaults to one
job per performance core (`_default_jobs`): the parallelism tracks the P-cores
rather than the core count, because a QEMU boot parked on an efficiency core is
the slowest thing in the run. `SOS_JOBS` overrides the detection and `-j`
overrides both. The count is never printed, so it cannot move a transcript.
`-j 1` is the serial harness, for reading a transcript against a serial run's.

Parallelism must not move a case's transcript, its assertions, or the order
the report prints in. Workers return text and a verdict; the caller prints,
walking the case list in definition order, so a parallel run's output is
byte-identical to a serial one's. The isolation that makes the transcripts
identical is stated at the three places it is needed: the per-case staging
directory (`_image_description`, and `_stitch_root_image` on the runner's own
path), `_run_qemu`'s own stdin, and `main`'s eager `tc()`.

The cases, the mutants of the hosted packages' tests and the smokes' lists are
TOML files (`docs/formats.md`, "Case files"), which `casefiles` finds and
reads: `tests/cases/`, and `mutants.toml` beside a package. This file is how a
case is built, booted and judged.
"""

import argparse
import ast
import atexit
import bisect
import collections
import concurrent.futures
import contextlib
import functools
import glob
import hashlib
import itertools
import json
import os
import random
import re
import resource
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tomllib

import buildkey
import buildstore
import casefiles
import casekinds
import espressif
import gatecheck
import libctest
import posixsuite
import sawtests
import radiolink
import seamtags
import shadow
import toolchain
import verdicts

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KERNEL_DIR = os.path.join(REPO_ROOT, "kernel")
CORE_DIR = os.path.join(KERNEL_DIR, "core")
TESTS_DIR = os.path.join(REPO_ROOT, "tests")
DRIVERS_DIR = os.path.join(REPO_ROOT, "drivers")
HAL_DIR = os.path.join(REPO_ROOT, "hal")

# The sawlang side comes from the resolver, not from `REPO_ROOT`: the compiler,
# Blade, and the `imgformat`/`toml`/`semver`/`sha256` packages live in the
# language repository, so each is a `tools/toolchain.py` call and none is a
# path computed here. SOS's own sources are computed off `REPO_ROOT`.
_TOOLCHAIN = None


def tc():
    """The resolved sawlang toolchain, resolved once.

    Lazy so that importing this file cannot exit: the refusal is a message for
    an operator running the harness, and it is printed once, here.
    """
    global _TOOLCHAIN
    if _TOOLCHAIN is None:
        try:
            _TOOLCHAIN = toolchain.resolve()
        except toolchain.ToolchainError as e:
            print(f"\033[1;31merror\033[0m: {e}", file=sys.stderr)
            sys.exit(1)
        _use_stage_compiler(_TOOLCHAIN)
        for note in _TOOLCHAIN.notes:
            print(note)
    return _TOOLCHAIN


def _use_stage_compiler(t):
    """Run the compiler of a checkout's `bin/sawc` without its shim.

    The shim has `compiler/tools/build.py` check the stages on every call
    before it execs the stage-2 binary, and every compile and every Blade
    up-to-date check calls the compiler. One call of the shim here brings the
    stages up to date, and the binary it execs is the compiler from then on.
    Only a fetched toolchain switches: its tree is the pin's and cannot change
    during the run. A checkout named by `SAWLANG_ROOT` may be a live tree that
    moves under the run, which the shim's check would notice and the binary
    would not. A compiler the operator named (`SAWC`), a toolchain with no
    checkout, and a checkout whose shim fails or leaves no stage-2 binary also
    keep what the resolver answered.
    """
    if t.root is None or getattr(t, "source", None) != "fetch":
        return
    shim = os.path.join(t.root, "bin", "sawc")
    if t.sawc_argv != [shim]:
        return
    stage = os.path.join(t.root, ".build", "sawc-stage2")
    try:
        subprocess.run([shim, "--version"], capture_output=True, check=True)
    except (OSError, subprocess.SubprocessError):
        return
    if os.access(stage, os.X_OK):
        t.sawc_argv = [stage]


# The arch-free kernel module every image shares. It carries the trap handler
# the HAL's boot code calls, so it is required for every case.
CORE_MODULE = f"kcore={CORE_DIR}"

# Arch-free, role-free Saw runtime helpers, shared with every process build.
SOSRT_DIR = os.path.join(REPO_ROOT, "rt", "common", "src")
SOSRT_MODULE = f"sosrt={SOSRT_DIR}"

# The call numbers. Kernel-internal (spec.md §5.7's vDSO discipline): the
# dispatch tables here and the `sos` module the kernel exports to userspace
# share it, and nothing else does. A process links `sos` and never sees a
# number, so it never needs this path.
SOSABI_DIR = os.path.join(KERNEL_DIR, "abi", "src")
SOSABI_MODULE = f"sosabi={SOSABI_DIR}"

# The stats page's layout and the rule its writer and its readers keep
# (`rt/statspage`): the kernel writes the page by it and the `sos` library
# reads it by it.
SOSSTATSPAGE_DIR = os.path.join(REPO_ROOT, "rt", "statspage", "src")
SOSSTATSPAGE_MODULE = f"sosstatspage={SOSSTATSPAGE_DIR}"

RT_COMMON_C_DIR = os.path.join(REPO_ROOT, "rt", "common_c")

# The stats key's module, `kstats`, one directory for each level
# (`kernel/keys/stats-*`). The isolated and flat gate boards keep the page of
# the process table by default and the small boards keep none, as their
# `board.toml`s' images may state otherwise through `[keys]`.
KSTATS_KEYS_DIR = os.path.join(KERNEL_DIR, "keys")
KSTATS_DEFAULT = "rows"


def _kstats_module(level=KSTATS_DEFAULT):
    """The `--module-path` of the stats key at `level`."""
    return f"kstats={os.path.join(KSTATS_KEYS_DIR, 'stats-' + level)}"


# The shared riscv32 HAL (`hal/riscv32-common`): `kernel/sink.c`,
# `user/syscall.c` and the architectural half of `kernel/lib.saw` (trap frame,
# cause decoding, syscall accessors, PMP staging, payload/region seams) exist in
# one copy that both boards use. Each board's build entry points at it: the C
# files by path (`hal_native` below, and every Saw root/child manifest's
# `native` line; `tests/c-child` names its own C files), the Saw half as one
# more `--module-path` beside the board's own `hal=`.
#
# `kernel/core` imports a module named `hal` and the runner maps
# `hal=<board>/kernel`; the board's `hal` module `public import`s from
# `rv32core` and re-exports what `kcore` consumes.
RV32_COMMON_DIR = os.path.join(HAL_DIR, "riscv32-common")
RV32_CORE_MODULE = f"rv32core={os.path.join(RV32_COMMON_DIR, 'kernel')}"

# The shared Xtensa HAL (`hal/xtensa-common`): the vectors and trap entry
# (`kernel/trap.S`), the core's leaves (`kernel/sink.c`), the Saw half of the
# HAL as the module `xtcore`, and the profile key `xtprof`. A board's `hal`
# module `public import`s from `xtcore`, as the riscv32 boards' do from
# `rv32core`.
XTENSA_COMMON_DIR = os.path.join(HAL_DIR, "xtensa-common")

# The virt board under a second module name.
#
# The directory the isolated profile maps as `hal=` is mapped as `rv32virt=` for
# the flat profile, whose own `hal` module re-exports the board half from it and
# defines only the protection surface. A Saw module's name comes from its
# `--module-path` mapping, so one directory can be the board's `hal` in one
# build and a component of another `hal` in a second, with no second copy of
# the UART, CLINT, PLIC and memory map.
RV32_VIRT_MODULE = f"rv32virt={os.path.join(HAL_DIR, 'riscv32', 'kernel')}"


# What a case's input is given as to have the builder write it from the
# environment (`sosimage.envinput`).
ENV_INPUT = "env"

# The key of a test root's inputs among a case's resolved ones, which are
# otherwise a child's index.
ROOT_INPUTS = "root"


# The longest handle table of a profile that is not the 240 entries of the rest:
# `MAX_HANDLES` + `hal.MAX_TABLE_BLOCKS` x `HANDLE_BLOCK`.
LONGEST_TABLE = {"arm64": 2032}


def _longest_table(arch):
    return LONGEST_TABLE.get(arch["name"], 240)


def _longest_table_blocks(arch):
    return (_longest_table(arch) - 32) // 16


# How far below a local of the calling function the `sp` of a fault line may
# lie: a frame's distance.
FAULT_SP_FRAME = 512


# The musl package (`posix/musl`) under a C program: `c-hello` launches it, as
# it does `c-child`, and reads its exit back.
POSIX_DIR = os.path.join(REPO_ROOT, "posix")
LIBCTEST_DIR = os.path.join(POSIX_DIR, "libc-test")
LIBCTEST_EXPECTED = os.path.join(LIBCTEST_DIR, "expected.toml")

# The binary128 helpers (`posix/compiler-rt`) under a C program that holds
# each to the answers `tools/binary128_vectors.py` worked out
# (`posix/tests/binary128`): one line for each group of rows.
BINARY128_PKG = os.path.join(POSIX_DIR, "tests", "binary128")


# How long the harness waits before each byte it types.
#
# The delay is the test. Handed the whole string up front, the emulator buffers
# it before the guest's driver exists and every byte is already waiting when the
# driver looks, which proves the echo and not the interrupt path (a driver that
# simply polled would pass). Withholding each byte forces the driver to park,
# leaving the kernel with nothing runnable until a wake from outside the
# runnable set: one wake per byte.
#
# It costs `len(ECHO_INPUT) * this` per echo case, well inside the QEMU timeout,
# and a slower machine only makes the guest wait longer.
SERIAL_TYPE_DELAY_S = 0.15

# How long an emulator may run before the harness kills it, on the gate's
# profiles; `ESP32S3_TIMEOUT_S` is the Xtensa smokes'. A timeout is the
# harness's end for a run that hung, never an assertion, and a passing case
# does not wait for it, so it is set far above any case's boot on a loaded
# host: a boot's time is host speed times the work, and a loaded host stretches
# it with no bound. The rule is a margin of at least four times a case's
# slowest boot at twice as many jobs as the host has cores, which each suite's
# default clears for every case but a few; such a case carries its own
# `timeout_s`, the emulator's deadline in seconds in place of the suite's. A
# case that `hangs` by its nature runs its whole timeout, which is its length
# and not a margin: it asserts the transcript up to the hang, which is printed
# in a small fraction of that time, and a host too slow to print it fails the
# case and cannot pass it.
QEMU_TIMEOUT_S = 30


def _case_timeout(case, default):
    """The seconds the emulator may run for `case`: its `timeout_s`, else the
    suite's `default`."""
    return (case or {}).get("timeout_s", default)


def _timeout_red_refusal(case, timed_out, allowed=None):
    """The refusal for a mutant (`expect_red`) whose boot ended at its
    timeout and is not on `allowed` (the cases that state `timeout-red`, each
    with its reason), or None. A case that `hangs` by its nature is not a
    mutant's red case."""
    allowed = _tree_cases().timeouts if allowed is None else allowed
    if (not timed_out or not case.get("expect_red") or case.get("hangs")
            or case["name"] in allowed):
        return None
    return (f"{case['name']} is red only by running out its timeout; its "
            f"program must print a line that names the failure and stop the "
            f"machine, or the case states its reason as `timeout-red`")


def _note_timeout(case, rec, allowed=None):
    """Record on `rec` why the case's boot ended at its timeout, and return
    `_timeout_red_refusal`."""
    if not rec["timed_out"]:
        return None
    rec["why_timeout"] = ("hangs by its nature" if case.get("hangs")
                          else "quiet halt" if case.get("quiet_halt")
                          else "red by the timeout" if case.get("expect_red")
                          else "hung")
    return _timeout_red_refusal(case, True, allowed)


# =============================================================================
# The architectures
# =============================================================================
#
# One entry per machine SOS targets (spec §5b). Everything that differs between
# them is here, in data: a second architecture is a table row and a directory.
#
# `hex_width` is how many digits the kernel's `write_hex` prints: one per nibble
# of a machine word, so eight on a 32-bit profile and sixteen on a 64-bit one.
# Expectations below are written with placeholders and formatted per
# architecture, so a case asserts the same fact on both and the widths follow
# the target.

# =============================================================================
# The protection tiers
# =============================================================================
#
# Two words, because the kernel advertises two: `Isolated` means the hardware
# refuses an access a process was not granted, `Flat` means it does not. They
# are the runner's own constants rather than read out of the kernel, because the
# harness decides which cases to run before it has booted anything; the
# `tier_word` case checks that the runner's claim and the kernel's answer agree.
#
# The word decides whether a case whose assertion is that the hardware denied
# something is meaningful on this profile. On the flat profile user mode is
# read/write/execute over the whole address space, so a process can touch any
# address, the kernel's memory and the test finisher included, and rights hold
# only for a process that reaches the kernel through syscalls. The checks on the
# syscall path (handles, rights, quotas and lifetimes) are identical on every
# tier. Only a case whose assertion is a hardware denial carries a tier; the
# rest run on every profile apart from the few that name their `arches`. The
# flat tier disclaims protecting memory, the kernel's included, from a process.
TIER_ISOLATED = "isolated"
TIER_FLAT = "flat"

# The stack at the top of a process's region: `STACK_LEN`, the stack proper,
# on a board that cannot deny an access; on an isolated board the length the
# HAL states (`ROOT_STACK_LEN`) is longer by the guard below the stack, bytes
# that lie in no row (`kcore.process.STACK_GUARD_BYTES`).
STACK_LEN = 0x4000
STACK_GUARD_BYTES = 0x1000
ISOLATED_STACK_LEN = STACK_LEN + STACK_GUARD_BYTES


# The images `--emit-set l0` writes for the part, as (case, clock key, flash
# key): the interrupt latency and inversion measurement at the fast keys, and
# the windowed and floating-point cases at the ROM's keys, which a first run
# of them on the part should not mix with a clock switch. The windowed ones
# cover each hardware path once: overflow and underflow at every call size, a
# system call deep in a chain, `movsp`, the Alloca exception, threads crossing
# by tick mid-chain (`windowed_process`, `windowed_alloca`), windowed Saw
# (`windowed_saw_threads`), a fault taken deep in windowed code
# (`windowed_saw_fault`), and a spill and a fill that fault through the
# call12 handlers, which move the window furthest (`windowed_spill_fault12`,
# `windowed_fill_fault12`; the call4 and call8 handlers are the emulator's).
# The floating-point ones cover the first-use trap and a thread's own state
# across tick switches (`s3_fp_threads`), another process never seeing it
# (`s3_fp_leak`) and a thread that clears CPENABLE (`s3_fp_cpenable_cleared`).
L0_IMAGES = [
    ("irq_latency", "pll240", "qio80"),
    ("windowed_process", None, None),
    ("windowed_alloca", None, None),
    ("windowed_saw_threads", None, None),
    ("windowed_saw_fault", None, None),
    ("windowed_spill_fault12", None, None),
    ("windowed_fill_fault12", None, None),
    ("s3_fp_threads", None, None),
    ("s3_fp_leak", None, None),
    ("s3_fp_cpenable_cleared", None, None),
]
EMIT_SETS = {"l0": L0_IMAGES}


# The ESP32-S3 smoke runs its cases `-j N` at a time, except the ones built at
# these clock keys or at a console key other than `rom`, which each run alone:
# no other case is linking or booting while one runs. The emulator executes a
# case at 160 or 240 MHz, or a console at a raised baud rate, as fast as a
# host core lets it, and one that shares its cores with other boots and links
# misses the run's deadline (`ESP32S3_TIMEOUT_S`) with no console past the
# ROM's banner. The deadline is the harness's, not an assertion, and stays.
S3_ALONE_CLOCKS = ("pll160", "pll240")


def _s3_runs_alone(clock, console):
    """Whether a case built at these clock and console keys runs alone."""
    return clock in S3_ALONE_CLOCKS or console != "rom"


@functools.lru_cache(maxsize=None)
def _tree_cases():
    """The tree's cases, mutants and smoke lists (`casefiles.Cases`), read
    once."""
    casekinds.GIVEN["board-areas"] = _board_area_lines
    return casefiles.load(REPO_ROOT)


def _gate_cases():
    """The gate's cases, in the report's order."""
    return list(_tree_cases().rows["gate"].values())


def _say_cases(suites):
    """Print how many cases of `suites` the tree holds, by family, and name
    each case or mutant that main has and the tree has not."""
    cases = _tree_cases()
    counts = {rel: names for rel, names in cases.files.items()
              if any(rel.startswith(f"{casefiles.CASES_DIR}/{s}/")
                     for s in suites)}
    families = ", ".join(
        f"{os.path.basename(rel)[:-len('.toml')]}\u00a0{len(names)}"
        for rel, names in counts.items())
    print("\n".join(textwrap.wrap(
        f"cases: {sum(map(len, counts.values()))} in {len(counts)} families: "
        f"{families}; hosted mutants: {len(cases.mutants)}", 78,
        initial_indent="  ", subsequent_indent="    ")).replace("\u00a0", " "))
    for line in casefiles.lost(REPO_ROOT, cases):
        print(f"  {RED}{line}{RESET}")


class _SharedOrAlone:
    """A gate that lets any number of `shared()` holders in at once and
    `alone()` a holder with nobody else in. A waiting `alone()` keeps new
    `shared()` holders out, so it is not starved."""

    def __init__(self):
        self._cond = threading.Condition()
        self._shared = 0
        self._alone = False
        self._waiting = 0

    @contextlib.contextmanager
    def shared(self):
        with self._cond:
            while self._alone or self._waiting:
                self._cond.wait()
            self._shared += 1
        try:
            yield
        finally:
            with self._cond:
                self._shared -= 1
                self._cond.notify_all()

    @contextlib.contextmanager
    def alone(self):
        with self._cond:
            self._waiting += 1
            while self._alone or self._shared:
                self._cond.wait()
            self._waiting -= 1
            self._alone = True
        try:
            yield
        finally:
            with self._cond:
                self._alone = False
                self._cond.notify_all()


def _start_order(cases, alone, hangs):
    """The places of `cases` in the order a pool starts them: the ones that
    `hangs` (a boot only the harness's timeout ends) first, so that the run
    does not end waiting for the last of them, then the rest as listed, and
    last the ones that run `alone`, which then find the other work done and
    wait for no case in flight. The order is a function of the cases alone."""
    def rank(case):
        return 2 if alone(case) else 0 if hangs(case) else 1
    return sorted(range(len(cases)), key=lambda at: (rank(cases[at]), at))


class _Place:
    """A case's place at a `_SharedOrAlone` gate: beside the others from the
    start, and from `boot` on by itself when it is to run `alone`."""

    def __init__(self, gate, alone):
        self._gate, self._alone = gate, alone

    def __enter__(self):
        self._held = self._gate.shared()
        self._held.__enter__()
        return self

    def boot(self):
        if self._alone:
            began = time.monotonic()
            self._held.__exit__(None, None, None)
            self._held = self._gate.alone()
            self._held.__enter__()
            _TIMING_LOCAL.rec["gate_s"] = time.monotonic() - began

    def __exit__(self, *exc):
        self._held.__exit__(None, None, None)
        return False


# A case's `limits` when it asks for its board's defaults: the `[limits.default]`
# of the profile's `hal/<name>/board.toml`, as an image that states no limits
# of its own is given them (`_board_defaults`). A test image otherwise gets
# none of a board's defaults: it states its limits, or boots at the kernel's
# floors, so a case that reaches a floor reads the same on every board.
BOARD_LIMITS = "board"

# The slab areas an image given the riscv32 and arm64 boards' defaults links
# (`BOARD_LIMITS`), as `(kind, slots above the floor)` in the order the kernel
# installs them: sixteen bodies, events, Waiters and timers, 32 Memories, 16
# IoMemories and eight pipes, and what derives from the bodies (threads 16,
# records 64, Mappings 64) and from the waitables (attachments 100).
VIRT_BOARD_AREAS = [(0, 8), (1, 12), (3, 68), (4, 8), (5, 16), (6, 8),
                    (7, 56), (9, 8), (10, 4), (11, 13), (12, 52)]


def _board_area_lines(arch):
    """The kernel's `slab area` lines for the areas a profile's board
    defaults come to (`board_areas`), in the order it installs them."""
    width = arch["hex_width"]
    return [f"SOS: slab area kind=0x{kind:0{width}x} slots=0x{slots:0{width}x}"
            for kind, slots in arch["board_areas"]]

ARCHES = [
    {
        "name": "riscv32",
        "triple": "riscv32-unknown-none-elf",
        "qemu": "qemu-system-riscv32",
        # PMP: an unmatched U-mode access faults whenever any entry is
        # implemented, which locks the kernel, the UART and the finisher away
        # from root by saying nothing about them.
        "tier": TIER_ISOLATED,
        # `-bios none`: no OpenSBI, the kernel IS the reset target. Two harts,
        # the board's `cores`: the emulator runs each on a host thread of its
        # own (multi-threaded TCG is its default for this target).
        "qemu_args": ["-M", "virt", "-bios", "none", "-cpu", "rv32,zkr=on",
                      "-smp", "2"],
        # The virtio-mmio bus a network device is placed at (`-device ...,
        # bus=virtio-mmio-bus.N`): the last transport, which is the board's
        # `VIRTIO7` (`hal/riscv32/board.toml`).
        "net_bus": 7,
        # A triple names the architecture but not which optional extensions the
        # part has: without `+m` the Saw half is built for base rv32i and
        # formatting an integer emits `__divsi3` calls this link cannot satisfy.
        # The C half gets the same set through `-march`.
        "cc_args": ["-march=rv32imac_zicsr", "-mabi=ilp32"],
        "features": "+m,+a,+c",
        # This board's `sink.c` and the architectural half of its `hal` module
        # are the shared riscv32 ones, so both are named here rather than under
        # `hal/riscv32/`.
        "hal_native": os.path.join("riscv32-common", "kernel"),
        "hal_modules": [RV32_CORE_MODULE],
        "hal_asm": [os.path.join("riscv32-common", "kernel", "trap.S")],
        "hex_width": 8,
        "root_entry": 0x80200000,
        # Root's region, mirroring `hal.ROOT_LOAD_BASE` and `ROOT_REGION_TOP`:
        # what root's package is linked for (`_process_placement`).
        "root_region": (0x80200000, 0x40000),
        # The stack at a region's top, mirroring `hal.ROOT_STACK_LEN`: the
        # stack proper and the guard below it.
        "stack_len": ISOLATED_STACK_LEN,
        # Where a child process's memory is. The build assigns this destination
        # range: the kernel never knows it, the region table publishes it as an
        # ordinary free-RAM row, and root learns it as a capability. It is one
        # region above root's top, and child 0's package is linked for exactly
        # this region, child i's for the i-th from it.
        "child_region_base": 0x80240000,
        # The line `hal.irq_raise_selftest_line()` raises. It is per-machine
        # because what a board can interrupt itself with is: this one has no
        # software trigger, so the HAL makes the console interrupt, on the line
        # this board wires it to.
        "selftest_line": 10,
        # The RAM pool a `"pool": True` case publishes: a free window above
        # every child region, so a case may have children and a pool at once
        # and neither moves. A runner constant mirroring a HAL fact: ordinary
        # RAM, past root's region (0x8024_0000) and the one child region above
        # it.
        #
        # The test packages know this number through a one-line C constant per
        # architecture (`tests/poolbase_<arch>.c`). Root's config says which
        # ordinal means what, and where a pool is belongs to the same class of
        # config (the uart-echo driver knows `UART_BASE` for the same reason).
        # Saw cannot name an address any other way, hence C.
        "pool_base": 0x80280000,
        "pool_len": 0x40000,
        # The protection grain, mirroring `hal.PROT_GRAIN`: the one granularity
        # a pool accepts, which `available` answers as its set.
        "prot_grain": 4,
        # The device window a `"device": True` case publishes: the console
        # UART's page, mirroring `hal.DEVICE_GRANT_BASE` / `DEVICE_GRANT_LEN`.
        # The uart-echo cases obtain it rather than declaring it.
        "device_base": 0x10000000,
        "device_len": 0x1000,
        # What the board's `[limits.default]` comes to (`board_limits`): its
        # areas, and the PMP budget's eight rows less an image's four.
        "board_areas": VIRT_BOARD_AREAS,
        "board_mappings": 4,
        "grant_budget": 8,
    },
    {
        "name": "arm64",
        "triple": "aarch64-unknown-none-elf",
        "qemu": "qemu-system-aarch64",
        # Page tables: the kernel lives under TTBR1 and a process reaches
        # exactly what its own tables map (isolation by absence).
        "tier": TIER_ISOLATED,
        # `-cpu neoverse-v1`: an ARMv8.4 core with `FEAT_RNG`, which the
        # kernel's seed source reads, and EL1 as well exercised as any.
        # `gic-version=3` is pinned rather than defaulted: the HAL programs a
        # v3 controller (the one controller a hardware accelerator offers), and
        # a newer emulator changing its default would swap the hardware under a
        # kernel that cannot say so.
        "qemu_args": ["-M", "virt,gic-version=3", "-cpu", "neoverse-v1",
                      "-smp", "2", "-m", "512M"],
        # The kernel stops the machine with PSCI, which exits the emulator
        # with status 0, and says its status on the console's last line
        # (`_console_exit`; hal/arm64/kernel/sink.c).
        "exit_on_console": True,
        # The virtio-mmio bus a network device is placed at: the first
        # transport of the page the board's `VIRTIO24` is
        # (`hal/arm64/board.toml`), so the transport sits at the window's
        # start. Transport N is at 0x0A00_0000 + N * 0x200.
        "net_bus": 24,
        # The base aarch64 triple already has everything this kernel uses, and
        # there is no ABI variant to select.
        "cc_args": [],
        # The kernel executes no FP/SIMD instruction, so its C is compiled
        # without them, and every image is then disassembled to check it
        # (`_check_kernel_fp_free`). Only the kernel's C takes the flag: the
        # HAL's assembly spells the user-state save and load with them, and a
        # user image's C is its own.
        "kernel_c_args": ["-mgeneral-regs-only"],
        # The kernel's Saw is built for speed, as the board file says
        # (`[board] kernel-optimize`): the 32 MiB kernel region holds the
        # larger code, and there is no IRAM for the hot path to fit.
        "kernel_optimize": "speed",
        "kernel_fp_free": True,
        "features": None,
        # There is one arm64 board, so its HAL is whole: its own `sink.c`, and
        # no shared module beside its `hal`.
        "hal_native": os.path.join("arm64", "kernel"),
        "hal_modules": [],
        "hal_asm": [],
        "hex_width": 16,
        # The one virtual base every image on this board is linked at,
        # mirroring `hal.USER_IMAGE_BASE` and `hal/arm64/user/user.ld`.
        "root_entry": 0x40200000,
        # Root's physical region, mirroring `hal.ROOT_LOAD_BASE` and
        # `ROOT_REGION_TOP`: above the kernel's 32 MiB region, so not the
        # address root sees its image at.
        "root_region": (0x42000000, 0x40000),
        # Mirroring `hal.ROOT_STACK_LEN`: the stack proper and its guard page.
        "stack_len": ISOLATED_STACK_LEN,
        # A child's destination frames: physical, and not an address any
        # program sees (the kernel translates, and a child links at
        # `root_entry`). One region above root's, as on riscv32. The build's
        # region table hands a launcher this range.
        #
        # The frames must be RAM the linear map covers (`map_source_ok`), while
        # the virtual range must land in the HAL's grant window
        # (`map_target_ok`).
        "child_region_base": 0x42040000,
        # This controller has a software trigger, so the selftest line is a
        # software-generated one and no device is involved.
        "selftest_line": 5,
        # The RAM pool, one region above the child region as on riscv32. Its
        # frames only have to be RAM the linear map covers (`map_source_ok`);
        # the grant window bounds the virtual range it can be mapped at
        # (`map_target_ok`).
        "pool_base": 0x42080000,
        "pool_len": 0x40000,
        # The protection grain, mirroring `hal.PROT_GRAIN`: the one granularity
        # a pool accepts, which `available` answers as its set.
        "prot_grain": 4096,
        # A mapping here takes an address of its own, so it meets no row of the
        # target's image.
        "map_places": True,
        # How long a child's destination may be: a process's RAM rows lie in
        # the HAL's page-granular window (`map_target_ok`), which ends this far
        # above `hal.USER_IMAGE_BASE` (`USER_RAM_TOP`), and a destination's
        # top is its stack grant's. The riscv32 profiles have no such window;
        # any RAM serves.
        "image_window_len": 0x3E00000,
        # The console UART's page, mirroring `hal.DEVICE_GRANT_BASE` / `_LEN`.
        "device_base": 0x09000000,
        "device_len": 0x1000,
        # What the board's `[limits.default]` comes to (`board_limits`): the
        # riscv32 board's areas, and the board file's mapping default
        # (`hal/arm64/board.toml`); the grant budget is `hal.GRANT_ROW_BUDGET`.
        "board_areas": VIRT_BOARD_AREAS,
        "board_mappings": 12,
        "grant_budget": 64,
    },
    # =========================================================================
    # The flat build profile
    # =========================================================================
    #
    # The same board with the protection turned off and the tier word saying so.
    # Not a third architecture or board: the riscv32 `virt` machine, with the
    # same QEMU invocation, triple, toolchain, `boot.S`, linker scripts,
    # `tests/riscv32` payloads, and root and child images down to the byte. What
    # differs is one module, `hal/riscv32-flat/kernel/lib.saw`, whose `prot_*`
    # bodies are empty, whose PMP is opened once to permit everything, and whose
    # `prot_isolated()` answers `false`.
    #
    # It is last in this list deliberately. The architectures run in list
    # order and each prints a contiguous block, so appending here leaves the
    # riscv32 and arm64 sections where they were. The tier word and the case
    # sorting must cost the isolated profiles nothing, and a transcript diff
    # is how that is checked.
    #
    # Why a third profile rather than a build flag: the flat/isolated choice has
    # to change the values of constants that `kernel/core`'s `static_assert`s
    # and `load_domain`'s folded `if` read, and this toolchain has no
    # conditional compilation (no `--define`, no `cfg`; the only build-side
    # switches in this file are `--target-features` and `--module-path`). A
    # module swap is the mechanism the language gives, and the profile is a HAL,
    # so it is a HAL directory.
    {
        "name": "riscv32-flat",
        "tier": TIER_FLAT,
        # The same machine, so the same everything the machine decides.
        "triple": "riscv32-unknown-none-elf",
        "qemu": "qemu-system-riscv32",
        "qemu_args": ["-M", "virt", "-bios", "none", "-cpu", "rv32,zkr=on"],
        "net_bus": 7,
        "cc_args": ["-march=rv32imac_zicsr", "-mabi=ilp32"],
        "features": "+m,+a,+c",
        # `hal=` is this profile's own module; `rv32core` and `rv32virt` are
        # the arch half and the board half it re-exports from. `hal_native` and
        # `hal_asm` are the shared riscv32 ones: the trap entry and the CSR
        # sinks are facts about the ISA, which this profile does not touch.
        "hal_native": os.path.join("riscv32-common", "kernel"),
        "hal_modules": [RV32_CORE_MODULE, RV32_VIRT_MODULE],
        "hal_asm": [os.path.join("riscv32-common", "kernel", "trap.S")],
        # `boot.S` and `virt.ld` come from the board, because they are the
        # board's: where the stack is, where the payload section lands, where
        # RAM begins. There is deliberately no copy of either under
        # `hal/riscv32-flat/`.
        "hal_board": os.path.join("riscv32", "kernel"),
        # The hand-assembled payloads under `tests/riscv32/` are riscv32
        # instructions, so they are this profile's too.
        "tests_arch": "riscv32",
        # Must not be shared: two profiles on one triple would write their
        # kernel objects into the same `.build/<triple>/sos/`, and the second
        # would silently relink the first's. The esp32c3 section below avoids
        # the same hazard the same way.
        "build_tag": "riscv32-unknown-none-elf-flat",
        # The banner names the architecture, not the profile: the kernel prints
        # "riscv32 (QEMU virt, flat profile)" and this is matched as a prefix
        # of it, so a case asserts the same fact on every profile.
        "banner_arch": "riscv32",
        "hex_width": 8,
        "root_entry": 0x80200000,
        "root_region": (0x80200000, 0x40000),
        "child_region_base": 0x80240000,
        "selftest_line": 10,
        "pool_base": 0x80280000,
        "pool_len": 0x40000,
        # The protection grain, mirroring `hal.PROT_GRAIN`: the one granularity
        # a pool accepts, which `available` answers as its set.
        "prot_grain": 4,
        "device_base": 0x10000000,
        "device_len": 0x1000,
        # What the board's `[limits.default]` comes to (`board_limits`): the
        # riscv32 board's.
        "board_areas": VIRT_BOARD_AREAS,
        "board_mappings": 4,
        "grant_budget": 8,
    },
]

# The arm64 board under the host's hardware accelerator: the same images as
# `arm64`, run by `-accel hvf -cpu host` (Apple's Hypervisor.framework) in place
# of the emulated core. A development profile: not in `ARCHES`, so the gate does
# not run it, and `--arch arm64-hvf` does. It keeps `arm64`'s `name`, which is
# what every table keyed by profile (cases' `arches`, `image_file`, `net_bus`,
# the build directory, the board file) reads, so it builds and links nothing of
# its own; `label` is what names it in the report and `--arch`, and `cpu_key` is
# the key of a case's own `cpu` for it, which no case has: `host` is the one
# core there is.
#
# `exclude` names the cases that cannot run here, each with the reason, printed
# above the rows as the flat profile prints its own. QEMU ignores SIGALRM, so
# the harness's timeout kills a hung emulator with SIGKILL (`_run_qemu`'s
# `subprocess` deadline does), which `-accel hvf` needs as much as TCG.
ARM64_HVF = dict(
    next(a for a in ARCHES if a["name"] == "arm64"),
    label="arm64-hvf",
    cpu_key="arm64-hvf",
    qemu_args=["-M", "virt,gic-version=3", "-accel", "hvf", "-cpu", "host",
               "-smp", "2", "-m", "512M"],
    # A case that asks for `-icount` counts guest instructions, which a
    # hardware accelerator does not emulate (QEMU refuses the pair), so the
    # profile leaves out every such case by its arguments, with this reason.
    exclude_icount="the case's `-icount` counts guest instructions, which a "
                   "hardware accelerator does not emulate",
    # Hypervisor.framework does not trap an EL0 read of the performance
    # monitors under `PMUSERENR_EL0`, so the read completes.
    exclude={name: "the hypervisor leaves EL0 the performance monitors "
                   "whatever `PMUSERENR_EL0` says"
             for name in ("pmu_denied", "pmu_denied_mutant_pmuserenr_en")})

# The profiles `--arch` also names, which the gate's default run does not.
EXTRA_PROFILES = [ARM64_HVF]


def _profile_name(arch):
    """What names a profile in the report and on `--arch`: its `label`, else
    its `name`."""
    return arch.get("label", arch["name"])


# The ESP32-S3 board, Xtensa, as an arch entry. Not in `ARCHES`: the gate does
# not run it, `--board esp32s3` does (`_xtensa_smoke`). It has the shape of an
# `ARCHES` entry so that the gate's own helpers serve it unchanged: `arch_dirs`,
# `expectations`, `_check`, Blade's image build, the profile and image
# descriptions the image builder reads, and the runner's own root-image and
# region-table stitchers. Every address mirrors
# `hal/xtensa-esp32s3/kernel/lib.saw` and the board's `user/` linker scripts.
ESP32S3_ARCH = {
    "name": "xtensa-esp32s3",
    "triple": "xtensa-esp-unknown-elf",
    # The core has no privilege at all (hal/xtensa-esp32s3/ABI.md §5e).
    "tier": TIER_FLAT,
    # Espressif's clang, after `--target=<triple>`: the chip, and the two cc1
    # features that make C call0 and FPU-free like sawc's objects (ABI.md
    # §1a; the driver has no `-mabi`). The assembler takes FP instructions
    # under either feature, which `boot.S`'s save and load of a thread's FP
    # state spell; the image's disassembly holds every other kernel
    # instruction to the rule (`_check_s3_kernel_fp_free`). `-fintegrated-as`
    # keeps `.S` files off the external assembler, whose compressed debug
    # sections this board's ld.lld refuses.
    "cc_args": ["-mcpu=esp32s3",
                "-Xclang", "-target-feature", "-Xclang", "-windowed",
                "-Xclang", "-target-feature", "-Xclang", "-fp",
                "-fintegrated-as", "-ffreestanding", "-fno-builtin",
                "-ffunction-sections", "-fdata-sections"],
    "hal_native": os.path.join("xtensa-esp32s3", "kernel"),
    "build_tag": "esp32s3",
    "tests_arch": "xtensa",
    "banner_arch": "xtensa",
    "hex_width": 8,
    # Where root's code starts: the instruction-window address of its flash
    # slot plus the image's header and segment table (`user/user.ld`). The
    # entry is somewhere in that code and moves with it, so no case on this
    # board asserts `{entry}`.
    "root_entry": 0x42100060,
    # Root's region in the runner's own images: the `s3root` module's default
    # (`hal/xtensa-esp32s3/rootregion`), which the kernel is compiled with.
    # It stays fixed here, so the layout below holds for every case that
    # places its own processes; an image `sosimage build` places has the
    # region root's need makes.
    "root_region": (0x3FCB0000, 0x18000),
    # The child's writable segment and stack: one region above root's, in
    # DRAM, where child 0's package is linked. The region is the size of
    # root's less 0x11D0 bytes, and smaller than `CHILD_REGION_LEN`: this part
    # has 400 KiB of SRAM in all, and the pool above must end below `RAM_TOP`.
    "child_region_base": 0x3FCC8000,
    "child_region_len": 0x16E30,
    # The board's flash slots (`board.toml`'s `[flash]`): root's, the range
    # the other processes' slots lie in, and the flash MMU's page.
    "root_slot": (0x100000, 0x80000),
    "slots": (0x180000, 0x80000),
    "flash_page": 0x10000,
    # Flash offset 0 in each window: the data window, where the kernel reads
    # its read-only data and every image (`FLASH_DBUS`), and the instruction
    # window.
    "flash_ibus": 0x42000000,
    "flash_dbus": 0x3C000000,
    # UART0's matrix source, which `hal.irq_raise_selftest_line()` raises.
    "selftest_line": 27,
    # Above the one child region, 64 KiB, ending at 0x3FCE_EE30, below
    # `hal.RAM_TOP` (the ROM's radio RAM begins there); the child region is
    # shortened to make room so the pool keeps its length.
    # `tests/poolbase_xtensa.c` says the same.
    "pool_base": 0x3FCDEE30,
    "pool_len": 0x10000,
    # The protection grain, mirroring `hal.PROT_GRAIN`: the one granularity
    # a pool accepts, which `available` answers as its set.
    "prot_grain": 4,
    # UART0's page, mirroring `hal.DEVICE_GRANT_BASE` / `DEVICE_GRANT_LEN`.
    "device_base": 0x60000000,
    "device_len": 0x1000,
    # What the board's `[limits.default]` comes to (`board_limits`): eight
    # bodies and a Waiter each, the derived totals following (records 32,
    # attachments 52, Mappings 32), every other kind at its floor; and the
    # grant budget's sixteen rows less an image's four.
    "board_areas": [(1, 4), (3, 20), (7, 24), (11, 5), (12, 20)],
    "board_mappings": 12,
    # The grant-row budget (`hal.GRANT_ROW_BUDGET`) the board's kernel states.
    "grant_budget": 16,
    # The emulator's arguments for the part's in-package PSRAM, the N8R8's
    # 8 MiB octal AP chip: `-m` sizes it, and without the property the
    # machine's model is a quad chip (ABI.md §16e). A case that boots the
    # PSRAM's harnesses passes these unless it names its own `qemu_args`.
    "psram_qemu_args": ["-m", "8M", "-global", "ssi_psram.is_octal=true"],
}

# The ESP32-S3 with 8 MiB of octal PSRAM in its package, the `esp32s3-r8`
# board: the S3's machine and HAL under the facade `hal/xtensa-esp32s3-r8/`,
# whose `memory_init` brings the PSRAM up at every boot (ABI.md §17). Its
# images run in the same smoke, every run with the part's PSRAM and eFuse.
# The Blade-built processes are placed as on the S3 (`child_region_base`), so
# both boards share their images; what this board puts in PSRAM is a
# hand-assembled child's destination (`asm_child_region_base`, where the
# kernel grants its stack) and the pool, mirroring `PSRAM_BASE`.
ESP32S3_R8_ARCH = dict(
    ESP32S3_ARCH,
    name="xtensa-esp32s3-r8",
    build_tag="esp32s3-r8",
    asm_child_region_base=0x3D000000,
    pool_base=0x3D040000,
    # The R8 HAL's grant-row budget (`hal/xtensa-esp32s3-r8/kernel/lib.saw`).
    grant_budget=20,
    # The R8's flash slots (`hal/xtensa-esp32s3-r8/board.toml`'s `[flash]`): a
    # range wide enough for the radio's image beside the console driver's.
    slots=(0x180000, 0x200000),
)

# The plain ESP32, Xtensa, as an arch entry in the shape of the S3's, run by
# the same smoke (`_xtensa_smoke`, `--board esp32`). Every address mirrors
# `hal/xtensa-esp32/kernel/lib.saw` and `board.toml`: the 216 KiB of DRAM
# above the kernel's 104 KiB is root's 96 KiB, one child's 64 KiB and the
# pool. The kernel and its C are built for the LX6 with `-dfpaccel`, which
# turns off the DFP-assist state the trap frame does not hold, in the C flags
# and in sawc's features, so nothing the tree compiles can reach it
# (`_check_xtensa_kernel_isa` holds the linked kernel to it). A process
# package is built with the same CPU and features (`sosimage` passes them to
# Blade; `_check_xtensa_process_cpu` shows they arrived), and the disassembly
# check holds each image of one to the same ISA.
ESP32_ARCH = {
    "name": "xtensa-esp32",
    "triple": "xtensa-esp-unknown-elf",
    "tier": TIER_FLAT,
    "cc_args": ["-mcpu=esp32",
                "-Xclang", "-target-feature", "-Xclang", "-windowed",
                "-Xclang", "-target-feature", "-Xclang", "-fp",
                "-Xclang", "-target-feature", "-Xclang", "-dfpaccel",
                "-fintegrated-as", "-ffreestanding", "-fno-builtin",
                "-ffunction-sections", "-fdata-sections"],
    "target_cpu": "esp32",
    "features": "-dfpaccel",
    "hal_native": os.path.join("xtensa-esp32", "kernel"),
    "build_tag": "esp32",
    "tests_arch": "xtensa",
    "banner_arch": "xtensa",
    "hex_width": 8,
    # Where root's code starts: the instruction-window address of its flash
    # slot plus the image's header and segment table. The entry is somewhere
    # in that code and moves with it, so no case on this board asserts
    # `{entry}`.
    "root_entry": 0x401D0060,
    "root_region": (0x3FFCA000, 0x18000),
    # The child's writable segment and stack: one region above root's.
    "child_region_base": 0x3FFE2000,
    "child_region_len": 0x10000,
    # The board's flash slots (`board.toml`'s `[flash]`): root's, the range
    # the other processes' slots lie in, and the flash MMU's page.
    "root_slot": (0x100000, 0x80000),
    "slots": (0x180000, 0x80000),
    "flash_page": 0x10000,
    # Flash offset 0 in each window.
    "flash_ibus": 0x400D0000,
    "flash_dbus": 0x3F400000,
    # UART0's matrix source, which `hal.irq_raise_selftest_line()` raises.
    "selftest_line": 34,
    # Above the one child region, to `hal.RAM_TOP`.
    "pool_base": 0x3FFF2000,
    "pool_len": 0x10000,
    "prot_grain": 4,
    # UART0's page, mirroring `hal.DEVICE_GRANT_BASE` / `DEVICE_GRANT_LEN`.
    "device_base": 0x3FF40000,
    "device_len": 0x1000,
    # What the board's `[limits.default]` comes to (`board_limits`): four
    # bodies and a Waiter each, the derived totals following, every other kind
    # at its floor, the Mappings the child's grant budget leaves it and the
    # handle quota it is born with.
    "board_areas": [(3, 4), (7, 8), (11, 1), (12, 4)],
    "board_mappings": 2,
    # The grant-row budget (`hal.GRANT_ROW_BUDGET`) the board's kernel states.
    "grant_budget": 16,
    "board_child_handles": 16,
}

# How big a child's destination region is.
#
# The same size root gets, for the same reasons: its image plus the kernel's
# stack grant at the top (`hal.ROOT_STACK_LEN`, the one stack length). Keeping
# the two the same size lets one number here and one `ORIGIN` per child linker
# script express the whole layout. A board with less RAM states its own
# (`child_region_len` in its arch entry); `_child_region_len` reads it.
CHILD_REGION_LEN = 0x40000


def _child_region_len(arch):
    return arch.get("child_region_len", CHILD_REGION_LEN)


# The stack at the top of every process's region, mirroring each HAL's
# `ROOT_STACK_LEN` (an arch entry's `stack_len` where it differs; the
# constants are defined with `TIER_ISOLATED`).

# A test image's flash slots are the runner's, as its regions are: child i's is
# the i-th slot of `TEST_SLOT_LEN` bytes from the base of the board's slot
# range, whatever its image's length, so a package is linked once for a role
# and every case that names the role shares the build. The builder holds them
# to the board's range and page (`sosimage.layout.check_slots`), so an image
# of more children than the range holds such slots is refused. The cache
# stagger divides a way among `TEST_PROCESSES` processes (root and four
# children) whatever the image's count.
TEST_SLOT_LEN = 0x20000
TEST_PROCESSES = 5


def _process_placement(arch, role):
    """Where a test image's process is linked: `role` is `root` (or
    `root-<case>`, a stock root built with that case's plan) or `child<i>`
    (or `child<i>-<case>`, built with that case's inputs).

    Root's region is the HAL's; child i's is the i-th region from
    `child_region_base`, which the case's region table publishes as its
    destination (`_region_row_specs`). On a board with flash slots root's
    image is in root's slot and child i's in the i-th test slot
    (`TEST_SLOT_LEN`). The builder writes the
    process's script from these numbers (`sosimage package`).
    """
    if role == "root" or role.startswith("root-"):
        base, length = arch["root_region"]
        index = None
    else:
        index = int(role[len("child"):].split("-")[0])
        length = _child_region_len(arch)
        base = arch["child_region_base"] + index * length
    placement = {"region": {"base": base, "len": length},
                 "stack": arch.get("stack_len", STACK_LEN)}
    if "slots" in arch:
        if index is None:
            slot_base, slot_len = arch["root_slot"]
            process = 0
        else:
            slot_base = arch["slots"][0] + index * TEST_SLOT_LEN
            slot_len = TEST_SLOT_LEN
            process = index + 1
        placement["slot"] = {"base": slot_base, "len": slot_len}
        placement["stagger"] = {"index": process,
                                "processes": TEST_PROCESSES}
    return placement


def _case_processes(case):
    """A case's processes as (package, role), root first: `root`, unless the
    case links root's package for another role (`root_link`) or hands the
    stock root a plan of its own (`root_plan`, as `root-<case>`), then
    `child<i>` for each of its children, or `child<i>-<case>` for one built
    with build inputs (`_resolve_case`), since the inputs are the case's."""
    out = []
    inputs = case.get("_inputs", {})
    if case.get("root_plan") is not None or inputs.get(ROOT_INPUTS):
        out.append((case["root_pkg"], f"root-{case['name']}"))
    elif case.get("root_pkg"):
        out.append((case["root_pkg"], case.get("root_link", "root")))
    for i, pkg in enumerate(case.get("children", ())):
        if inputs.get(i):
            out.append((pkg, f"child{i}-{case['name']}"))
        else:
            out.append((pkg, f"child{i}"))
    return out


def _expected_build_failure(cases, pkg, role, error, refused):
    """Record `error`, the failure of building `pkg` as `role`, as the build
    error of every case that builds it, when each of them expects a build
    error (`expect_build_error`), and say whether it did. A failure a case
    does not expect stops the run as before."""
    owners = [case for case in cases
              if (pkg, role) in _case_processes(case)]
    if not owners or not all(case.get("expect_build_error")
                             for case in owners):
        return False
    for case in owners:
        refused[case["name"]] = error
    return True


def _case_builds(cases):
    """What each role of the cases' processes is built with beyond its
    placement: a stock root's plan (`root_plan`), a child's build inputs
    (`_resolve_case`) and the environment variables the case sets for that
    build alone (`input_env`), as `{role: (plan, inputs, env)}`."""
    builds = {}
    for case in cases:
        if case.get("root_plan") is not None:
            builds[f"root-{case['name']}"] = (case["root_plan"], None, None)
        for i, inputs in case.get("_inputs", {}).items():
            if inputs and i == ROOT_INPUTS:
                # A root's inputs (a test root that declares some), beside the
                # plan a stock root is given.
                plan = builds.get(f"root-{case['name']}", (None,))[0]
                builds[f"root-{case['name']}"] = (plan, inputs,
                                                  case.get("input_env"))
            elif inputs:
                input_env = case.get("input_env")
                if case.get("sawc_cache"):
                    # The compiler's cache of this build and Blade's store of
                    # objects are the case's own, emptied first, for
                    # `_wifi_leaks` to read.
                    input_env = {**(input_env or {}),
                                 **_wifi_caches(_wifi_cache_dir(case))}
                if case.get("caches_on"):
                    input_env = {**(input_env or {}), CACHES_ON: "1"}
                builds[f"child{i}-{case['name']}"] = (None, inputs, input_env)
    return builds


# What `sosimage devices` printed for each board file, and what `sosimage
# declared` printed for each declaration, read once per run.
_DEVICES = {}
_DECLARED = {}
_DESCRIBED_LOCK = threading.Lock()


def _board_devices(packager, arch):
    """The devices of the profile's board (`hal/<profile>/board.toml`), as
    `sosimage devices` prints them: `{name: (base, len)}`, in the file's
    order."""
    board = os.path.join(HAL_DIR, arch["name"], "board.toml")
    with _DESCRIBED_LOCK:
        if board in _DEVICES:
            return _DEVICES[board]
    devices = {}
    for line in _run_sosimage(packager, ["devices", board]).splitlines():
        name, *fields = line.split()
        values = dict(field.split("=", 1) for field in fields)
        devices[name] = (int(values["base"], 16), int(values["len"], 16))
    with _DESCRIBED_LOCK:
        _DEVICES[board] = devices
    return devices


def _declared(packager, pkg):
    """What the package `pkg`'s `process.toml` declares of its build inputs,
    as `sosimage declared` prints it: `(inputs, defaults, env)`, the names in
    order, each default's path (from the package's directory) and each
    environment input's source. None for a package with no declaration."""
    declaration = os.path.join(pkg, "process.toml")
    with _DESCRIBED_LOCK:
        if declaration in _DECLARED:
            return _DECLARED[declaration]
    inputs, defaults, env = [], {}, {}
    if os.path.exists(declaration):
        for line in _run_sosimage(packager,
                                  ["declared", declaration]).splitlines():
            word, name, *rest = line.split()
            if word == "input":
                inputs.append(name)
            elif word == "default":
                defaults[name] = rest[0]
            elif word == "env":
                env[name] = rest[0]
    with _DESCRIBED_LOCK:
        _DECLARED[declaration] = (inputs, defaults, env)
    return _DECLARED[declaration]


def _declared_inputs(packager, pkg):
    """The build inputs the package `pkg` declares, in order."""
    return _declared(packager, pkg)[0]


def _resolve_case(case, arch, packager, trees=True):
    """Read what a case's `devices` and `inputs` name, before anything of the
    case is built; a refusal is the case's build error.

    `devices` names devices of the profile's board, each a device row of the
    case's region table (`_region_row_specs`); a name the board does not have
    is refused. `inputs` maps a build input's name to a file, from the tree's
    top (or to a table of a profile's name to one, with `default` for the
    rest, for an input that differs by board): each child whose declaration
    lists the input is built with the file as the module of its name
    (`sosimage package`). A case states every input
    its children declare, a default included, so a child's input the case
    does not give is refused; so is a file that does not exist, and an input
    no child declares, which no build would read. A test root that
    declares inputs of its own (`posix/tests/spawner`) is given them the same
    way. An input given as `ENV_INPUT` is built from the environment when its child's
    declaration says it may (`[build] env`), with its default the stub; the
    case's `input_env` is the environment of that build alone.
    """
    name = case["name"]
    if (case.get("stats", KSTATS_DEFAULT) != KSTATS_DEFAULT
            and not arch["triple"].startswith("xtensa")):
        raise ToolError(
            f"case {name!r}: `stats` is {case['stats']!r}, and the "
            f"{arch['name']} board builds the level {KSTATS_DEFAULT!r}: a "
            "kernel at another level is an image whose `[keys]` states it")
    if (case.get("suite") or {}).get("programs"):
        # The shard's packages are made before the build's key is asked for,
        # which holds their bytes.
        _sawlang_prepare(case, REPO_ROOT)
    if trees and (case.get("root_pkg") or case.get("children")):
        tree = _case_tree(case)
        if case.get("root_pkg"):
            case["root_pkg"] = _in_tree(case["root_pkg"], tree)
        if case.get("children"):
            case["children"] = [_in_tree(pkg, tree)
                                for pkg in case["children"]]
    wanted = case.get("devices", ())
    if wanted:
        devices = _board_devices(packager, arch)
        rows = []
        for device in wanted:
            if device not in devices:
                raise ToolError(
                    f"case {name!r}: `devices` names {device}, which the "
                    f"{arch['name']} board does not have; its devices are "
                    f"{', '.join(devices)}")
            base, length = devices[device]
            rows.append((device, base, length))
        case.setdefault("_device_rows", {})[arch["name"]] = rows
    given = {}
    for input_name, path in case.get("inputs", {}).items():
        # An input may differ by board: a table of the profile's name to its
        # path, with `default` for every other.
        if isinstance(path, dict):
            path = path.get(arch["name"], path["default"])
        given[input_name] = path
    for input_name, path in given.items():
        if path == ENV_INPUT:
            continue
        if not os.path.isfile(os.path.join(REPO_ROOT, path)):
            raise ToolError(f"case {name!r}: the input {input_name} is "
                            f"{path}, which is not a file in the tree")
    used = set()
    resolved = {}
    for i, pkg in enumerate(case.get("children", ())):
        inputs = []
        for input_name in _declared_inputs(packager, pkg):
            if input_name not in given:
                raise ToolError(
                    f"case {name!r}: child {i} "
                    f"({os.path.relpath(pkg, REPO_ROOT)}) declares the input "
                    f"{input_name}, which the case does not give")
            used.add(input_name)
            if given[input_name] == ENV_INPUT:
                _inputs, defaults, env = _declared(packager, pkg)
                if input_name not in env:
                    raise ToolError(
                        f"case {name!r}: the input {input_name} is "
                        f"{ENV_INPUT!r}, and child {i} "
                        f"({os.path.relpath(pkg, REPO_ROOT)}) does not say "
                        "it may come from the environment: its declaration "
                        "has no [build] env for it")
                inputs.append({"name": input_name,
                               "path": os.path.join(pkg, defaults[input_name]),
                               "env": env[input_name]})
                continue
            inputs.append({"name": input_name,
                           "path": os.path.join(REPO_ROOT, given[input_name])})
        resolved[i] = inputs
    # A test root may declare inputs too (`posix/tests/spawner`'s argv): the
    # same rules, and it is built as `root-<case>`.
    root_pkg = case.get("root_pkg")
    if root_pkg and case.get("root_plan") is None:
        inputs = []
        for input_name in _declared_inputs(packager, root_pkg):
            if input_name not in given:
                raise ToolError(
                    f"case {name!r}: root "
                    f"({os.path.relpath(root_pkg, REPO_ROOT)}) declares the "
                    f"input {input_name}, which the case does not give")
            if given[input_name] == ENV_INPUT:
                raise ToolError(
                    f"case {name!r}: the input {input_name} is "
                    f"{ENV_INPUT!r}, which only a child may take from the "
                    "environment")
            used.add(input_name)
            inputs.append({"name": input_name,
                           "path": os.path.join(REPO_ROOT, given[input_name])})
        if inputs:
            resolved[ROOT_INPUTS] = inputs
    unused = [n for n in given if n not in used]
    if unused:
        raise ToolError(f"case {name!r} gives the input {unused[0]}, which "
                        "no child declares")
    case["_inputs"] = resolved


def _resolve_built(cases, arch_of, packager, refused, jobs=1):
    """After the decision which cases are built: read again, in the copy of
    the tree each makes, those whose `mutate` has package rows, which were read
    from the tree itself for the key (`_resolve_cases` with no `trees`). The
    copies are made for the cases that are built alone. The answers of the
    first reading that were refusals are given up for the second's."""
    again = [c for c in cases if _package_mutate(c)
             and (c.get("root_pkg") or c.get("children"))]
    for case in again:
        refused.pop(case["name"], None)
    placements = []
    for case in again:
        if arch_of(case) not in placements:
            placements.append(arch_of(case))
    for placement in placements:
        refused.update(_resolve_cases(
            [c for c in again if arch_of(c) == placement], placement,
            packager, jobs))
    return refused


def _resolve_cases(cases, arch, packager, jobs=1, trees=True):
    """`_resolve_case` for each case, before any is built: answers the
    refusals by case name. A refused case's processes are not built. The
    copies of the tree that cases with package rows build against are made
    `jobs` at a time first (`_case_tree`); a copy that fails is the failure
    of its case's resolution, below. A described image names no package to
    resolve, and its copy is made when it is built."""
    def copy_tree(case):
        try:
            _case_tree(case)
        except ToolError:
            pass

    if trees:
        list(_map_ordered(jobs, [c for c in cases if _package_mutate(c) and
                                 (c.get("root_pkg") or c.get("children"))],
                          copy_tree))
    errors = {}
    for case in cases:
        try:
            _resolve_case(case, arch, packager, trees)
        except ToolError as e:
            errors[case["name"]] = e
    return errors


# What the builder printed for each (package, role) it built, on its standard
# output and its standard error, and the directory it built into, which
# `_wifi_leaks` reads.
_BUILDER_SAID = {}
# Image path -> the directory of the build whose compile made the image (what
# `_build_process` recorded, `<out>/<name>`), under which Blade keeps `native/`.
_BUILD_DIRS = {}


def _wifi_cache_dir(case):
    """The directory of the compiler's cache and Blade's store of objects that
    a case which states `sawc_cache` builds with."""
    return os.path.join(REPO_ROOT, ".build", "wifi-sawc-cache", case["name"])


def _wifi_caches(directory):
    """Make `directory` an empty compiler cache and an empty Blade store, and
    return the variables of a build that uses them. Blade's store is asked
    for: the builder is to turn it off for a build that holds credentials,
    whatever the environment says."""
    shutil.rmtree(directory, ignore_errors=True)
    caches = {"SAWC_CACHE_DIR": os.path.join(directory, "sawc"),
              "BLADE_CACHE_DIR": os.path.join(directory, "blade")}
    for path in caches.values():
        os.makedirs(path)
    return {**caches, buildstore.BLADE_STORE_ENV: "on"}


def _cached_secret(directory, secrets):
    """Which of the two `_wifi_caches` made in `directory` holds one of
    `secrets`, as a sentence, or None."""
    for part, what in (("blade", "Blade's store of objects"),
                       ("sawc", "the compiler's cache")):
        for d, _s, fs in os.walk(os.path.join(directory, part)):
            for f in fs:
                path = os.path.join(d, f)
                with open(path, "rb") as fh:
                    data = fh.read()
                if any(secret.encode() in data for secret in secrets):
                    return (f"{what} holds a secret, in "
                            f"{os.path.relpath(path, REPO_ROOT)}")
    return None


# The variable of `input_env` that has `_build_process` take back the
# builder's `off` for the object caches (`_caches_on_profile`), for the case
# that shows what they would then keep.
CACHES_ON = "SOS_TEST_CACHES_ON"


def _caches_on_profile(profile, out, name):
    """The profile `profile` with a Blade that is started without the two
    variables that turn the object caches off, written into `out` for the
    process `name`; returns its path."""
    with open(profile) as f:
        described = json.load(f)
    stub = os.path.join(out, f"{name}-caches-on")
    with open(stub, "w") as f:
        f.write("#!/bin/sh\nexec env -u BLADE_OBJECT_CACHE "
                f"-u SAWC_OBJECT_CACHE '{described['blade']}' \"$@\"\n")
    os.chmod(stub, 0o755)
    path = f"{stub}.json"
    _write_json(path, {**described, "blade": stub})
    return path


def _wifi_leaks(case):
    """What is wrong with how the builds of `case`'s processes kept the
    secrets the case names (`secrets`), as a sentence; None when nothing is.

    The builder may write a secret to one file, the module of the input
    `wifi_module` names, in the process's build directory (`write_wifi_input`),
    readable by its owner alone; the build's products (Blade's own directory
    and the image) hold it of necessity. The compiler's caches and Blade's
    store of objects, which are outside the build directory, may not: a case
    that states `sawc_cache` builds with ones of its own, which must hold no
    secret. Nothing else it printed or wrote may: its standard output, its
    standard error, and every other file it wrote for the process
    (`ROLE.process.json`, the script `ROLE.ld`, the module directories' other
    files). With `wifi_module` the module must be
    there, hold the first secret and be 0600.
    """
    secrets = case.get("secrets", ())
    module = case.get("wifi_module")
    if case.get("sawc_cache"):
        # Both keep what they compile outside the build directory, where the
        # secret would stay for every later build of the machine.
        held = _cached_secret(_wifi_cache_dir(case), secrets)
        if held:
            return held
    for pkg, role in _case_processes(case):
        said = _BUILDER_SAID.get((pkg, role))
        if said is None:
            continue
        stdout, stderr, out = said
        for text, stream in ((stdout, "standard output"),
                             (stderr, "standard error")):
            if any(secret in text for secret in secrets):
                return f"the builder printed a secret on its {stream}"
        kept = None
        if module and role.startswith("child"):
            kept = os.path.join(out, f"{role}.inputs", module, "lib.saw")
        for entry in sorted(os.listdir(out)):
            if not entry.startswith(f"{role}.") or entry.endswith(".sosimg"):
                continue
            where = os.path.join(out, entry)
            files = [where]
            if os.path.isdir(where):
                files = [os.path.join(d, f) for d, _s, fs in os.walk(where)
                         for f in fs]
            for path in files:
                if path == kept:
                    continue
                with open(path, "rb") as f:
                    data = f.read()
                if any(secret.encode() in data for secret in secrets):
                    return (f"the builder wrote a secret to "
                            f"{os.path.relpath(path, REPO_ROOT)}, which is "
                            "not the input's module")
        if kept is not None:
            if not os.path.isfile(kept):
                return f"the builder wrote no module {module} for {role}"
            if os.stat(kept).st_mode & 0o777 != 0o600:
                return (f"the module {os.path.relpath(kept, REPO_ROOT)} is "
                        f"{os.stat(kept).st_mode & 0o777:o}, not 600")
            with open(kept, "rb") as f:
                if secrets and secrets[0].encode() not in f.read():
                    return f"the module of {role} does not hold the secret"
    return None


def _builder_said_wrong(case):
    """Why what the builder printed for `case`'s processes is not what the
    case expects (`expect_builder_says`, lines that must be among them), or
    what it may not hold (`secrets`, `wifi_module`; `_wifi_leaks`), or, with
    `expect_leak`, that the leak this text names was not found; None when it
    is."""
    said = [_BUILDER_SAID.get(process) for process in _case_processes(case)]
    printed = "".join(s[0] for s in said if s)
    for line in case.get("expect_builder_says", ()):
        if line not in printed.splitlines():
            return f"the builder did not print {line!r}; it printed {printed!r}"
    if case.get("secrets") or case.get("wifi_module"):
        leaked = _wifi_leaks(case)
        want = case.get("expect_leak")
        if want is None:
            return leaked
        if want not in (leaked or ""):
            return f"the leak rules must find that {want}, and found {leaked}"
    return None


# Roles of one package whose builds are one build. A role is built through
# `sosimage package` from its placement, plan and inputs, and its image is a
# function of those alone: its name reaches neither the script nor the image.
# So a package's second role with the same placement, plan and input files as
# an earlier one takes that one's image (`_share_image`) and is not built.
# Nothing that reads the build's own products is shared: an input taken from
# the environment, a variable set for one build, a compiler cache of the
# case's own, the cases that hold what the builder printed or wrote, and the
# cases that read the role's own ELF (`startup_frame`, `fault_pc_in`), which a
# shared role does not have: only its image is copied.
_SHARED_BUILDS = []             # (group, package, role, role it shared)
_SHARE_CHECKED = set()          # groups whose shared image was built again
_LINK_CHECKED = set()           # groups whose linked image was built again
_SHARE_LOCK = threading.Lock()


def _unshared_roles(cases):
    """The roles whose builds are observed by their case, which is the
    reason their builds are never shared."""
    roles = set()
    for case in cases:
        if not any(case.get(key) for key in (
                "expect_builder_says", "secrets", "wifi_module",
                "sawc_cache", "input_env", "startup_frame", "fault_pc_in")):
            continue
        roles.update(role for _pkg, role in _case_processes(case))
    return roles


def _share_key(profile, arch, role, plan, inputs, input_env):
    """What a role's image is a function of, as a string, or None for a build
    that is not shared (see above). Two roles with one key build one image."""
    if input_env or any("env" in i for i in inputs or ()):
        return None
    return json.dumps(
        [_file_digest(profile), _process_placement(arch, role), plan,
         [[i["name"], _file_digest(i["path"])] for i in inputs or ()]],
        sort_keys=True)


def _same_image(shared, built, what):
    """Hold the image `shared` copied to the one `built` made by itself, or
    refuse naming `what`."""
    with open(shared, "rb") as a, open(built, "rb") as b:
        if a.read() != b.read():
            raise ToolError(f"{what}: the image shared from an identical "
                            "build is not the one built for the role")


# The facts of a profile a process's compile reads. The rest of a profile
# (the kernel's modules, objects and script) reaches no process, so two
# profiles that agree on these compile a process alike.
_PROCESS_FACTS = ("triple", "word_bytes", "sawc", "clang", "lld", "cc_args",
                  "target_cpu", "features", "blade")


def _compile_key(profile, plan, inputs, input_env):
    """What the compile of a role's package is a function of, as a string, or
    None for a build that does not share an output directory (see below). The
    placement is left out: it reaches the linker script alone, so a package
    built at two placements with one key is compiled once and linked twice."""
    if input_env or any("env" in i for i in inputs or ()):
        return None
    with open(profile) as f:
        described = json.load(f)
    return json.dumps(
        [[described.get(k) for k in _PROCESS_FACTS], plan,
         [[i["name"], _file_digest(i["path"])] for i in inputs or ()]],
        sort_keys=True)


def _build_name(key):
    """The name a build with the compile key `key` is made under: it names
    the output directory Blade keeps the package's objects in, so every role
    with this key, and every run, builds into one."""
    return "build-" + hashlib.sha1(key.encode()).hexdigest()[:12]


def _clear_build(pkg, arch, name):
    """Remove what an earlier build made under `name` in the package's build
    directory for `arch`: its process description, script, inputs, image and
    Blade's directory, so the next build of the name compiles."""
    out = os.path.join(pkg, ".build", arch["triple"])
    for entry in glob.glob(os.path.join(out, f"{name}.*")) + [
            os.path.join(out, name)]:
        if os.path.isdir(entry):
            shutil.rmtree(entry)
        elif os.path.exists(entry):
            os.remove(entry)


def _build_apart(packager, profile, arch, pkg, role, env, plan, inputs,
                 input_env, clear=True):
    """`_build_process` of `role` into a directory no other build uses, made
    empty first (`_clear_build`), which must compile: the build a shared or
    linked image is held to. A build that only links, or does nothing, is
    refused, since it would be held to objects as old as the ones it checks.
    `clear` false leaves what an earlier build of the role made."""
    if clear:
        _clear_build(pkg, arch, role)
    image = _build_process(packager, profile, arch, pkg, role, _apart(env),
                           plan, inputs, input_env)
    said = _blade_said(pkg, role)
    if not any(line.startswith("Compiling") for line in said):
        raise ToolError(f"{os.path.relpath(pkg, REPO_ROOT)} as {role} was "
                        f"built to be held to, and Blade did not compile "
                        f"it: {json.dumps(said)}")
    return image


def _build_or_share(shared, packager, profile, arch, pkg, role, env, plan,
                    inputs, input_env, unshared):
    """`_build_process`, or for a role whose `_share_key` is one `shared`
    holds (a dict of key to role, one package's) the image of that earlier
    role, copied. The first sharing of each group (`_GROUP`, a profile's
    phases) is held to the build it stands for: the role built again under a
    name of its own, which must make the image the copy is.

    A role that is built is built under the name of its `_compile_key`, so
    the roles of one package with one key, and the profiles that run one after
    another, share an output directory: Blade compiles the package once and
    each later placement is a link of the objects it left. The image and ELF
    are copied to the role's own names. The first such link of each group is
    held to a build of the role in a directory of its own, which compiles and
    must make the image the link made. Returns the image's path."""
    key = (None if role in unshared
           else _share_key(profile, arch, role, plan, inputs, input_env))
    if key is None or key not in shared:
        into = None
        if key is not None:
            ckey = _compile_key(profile, plan, inputs, input_env)
            into = _build_name(ckey) if ckey is not None else None
        out = os.path.join(pkg, ".build", arch["triple"])
        linked = into is not None and os.path.exists(
            os.path.join(out, f"{into}.sosimg"))
        image = _build_process(packager, profile, arch, pkg, role, env, plan,
                               inputs, input_env, into)
        if linked:
            with _SHARE_LOCK:
                check = _GROUP[0] not in _LINK_CHECKED
                _LINK_CHECKED.add(_GROUP[0])
            if check:
                again = _build_apart(packager, profile, arch, pkg,
                                     f"{role}-linkcheck", env, plan, inputs,
                                     input_env)
                _same_image(image, again,
                            f"{os.path.relpath(pkg, REPO_ROOT)} as {role}, "
                            "linked from the objects of an earlier "
                            "placement,")
        if key is not None:
            shared[key] = role
        return image
    image = _process_image(pkg, role, arch)
    shutil.copyfile(_process_image(pkg, shared[key], arch), image)
    _BUILD_DIRS[image] = _BUILD_DIRS[_process_image(pkg, shared[key], arch)]
    with _SHARE_LOCK:
        _SHARED_BUILDS.append((_GROUP[0], pkg, role, shared[key]))
        check = _GROUP[0] not in _SHARE_CHECKED
        _SHARE_CHECKED.add(_GROUP[0])
    if check:
        probe = f"{role}-sharecheck"
        again = _build_apart(packager, profile, arch, pkg, probe, env, plan,
                             inputs, input_env)
        _same_image(image, again, f"{os.path.relpath(pkg, REPO_ROOT)} as "
                                  f"{role}")
    return image


def _build_process(packager, profile, arch, pkg, role, env, plan=None,
                   inputs=None, input_env=None, into=None):
    """Have the builder build the package `pkg` as the process `role` of a
    test image (`sosimage package`); return its image's path. `plan` is a
    stock root's plan, which the builder writes as its `imageplan`; `inputs`
    are its build inputs, `[{"name": ..., "path": ...}]`, each file the
    module of its name; an input with an `"env"` takes the credentials of the
    build's environment when it holds them, and its file is the stub that
    stands when it does not. `input_env` is variables set for this build
    alone, over `env`.

    Its outputs land under the package's `.build/<triple>/`: the process
    description `<role>.process.json`, the script `<role>.ld`, Blade's own
    directory `<role>/` and the image, `<role>.sosimg`. With `into`, the
    build is made under that name (`_build_name`), whose directory Blade
    keeps between builds, and the image and the ELFs are copied to the
    role's own paths.
    """
    out = os.path.join(pkg, ".build", arch["triple"])
    name = into or role
    description = dict(version=SOSIMAGE_SCHEMA_VERSION, name=name,
                       package=pkg, out=out,
                       **_process_placement(arch, role))
    if plan is not None:
        description["plan"] = plan
    if inputs:
        description["inputs"] = inputs
    path = os.path.join(out, f"{name}.process.json")
    _write_json(path, description)
    if input_env:
        env = {**_apart(env), **input_env}
        if env.pop(CACHES_ON, None):
            profile = _caches_on_profile(profile, out, name)
    # Modules an earlier build wrote for this name are not this build's.
    shutil.rmtree(os.path.join(out, f"{name}.inputs"), ignore_errors=True)
    said = _run_sosimage_said(packager, ["package", profile, path], env=env)
    _BUILDER_SAID[(pkg, role)] = (*said, out)
    _BUILD_DIRS[os.path.join(out, f"{role}.sosimg")] = os.path.join(out, name)
    if into:
        shutil.copyfile(os.path.join(out, f"{into}.sosimg"),
                        os.path.join(out, f"{role}.sosimg"))
        os.makedirs(os.path.join(out, role), exist_ok=True)
        for elf in glob.glob(os.path.join(out, into, "*.elf")):
            shutil.copyfile(elf, os.path.join(out, role,
                                              os.path.basename(elf)))
    return os.path.join(out, f"{role}.sosimg")


def _blade_said(pkg, role):
    """The lines Blade said of the last build of `role` (`sosimage package`
    prints each as `blade: NAME: LINE`)."""
    stdout = _BUILDER_SAID[(pkg, role)][0]
    return [line.split(": ", 2)[2] for line in stdout.splitlines()
            if line.startswith("blade: ")]


def _judge_freshness(steps, moves=True):
    """Why four builds of one package into one build directory are not what
    Blade's freshness rules make of them, or None. Each step is the lines
    Blade said and the image the build made: the first, at a placement, must
    compile; the second, at another placement, must only link the objects
    and make another image; the third, the second again, must do neither and
    make the same image; the fourth, with another input, must compile and
    make another image. A board whose processes run at one address
    (`moves` false) makes the same image at both placements."""
    names = ("the first build", "the build at another placement",
             "the build at the same placement again",
             "the build with another input")
    def says(i, word):
        return any(line.startswith(word) for line in steps[i][0])
    if not says(0, "Compiling"):
        return f"{names[0]} did not compile"
    if says(1, "Compiling"):
        return f"{names[1]} compiled again"
    if not says(1, "Linking"):
        return f"{names[1]} did not link"
    if moves and steps[1][1] == steps[0][1]:
        return f"{names[1]} kept the image of the first placement"
    if not moves and steps[1][1] != steps[0][1]:
        return f"{names[1]} changed an image that has no address to move"
    if says(2, "Compiling") or says(2, "Linking"):
        return f"{names[2]} built again"
    if steps[2][1] != steps[1][1]:
        return f"{names[2]} changed the image"
    if not says(3, "Compiling"):
        return f"{names[3]} did not compile"
    if steps[3][1] == steps[2][1]:
        return f"{names[3]} kept the image of the first input"
    return None


def _check_freshness_judge():
    """Hold `_judge_freshness` on steps made by hand: the sequence it
    expects passes, and each way a build can be wrong is refused."""
    compiled = (["Compiling x v0.1.0 (sosimg, t)"], b"a")
    linked = (["Linking x (objects up to date)"], b"b")
    same = (["Finished x (up to date)"], b"b")
    other = (["Compiling x v0.1.0 (sosimg, t)"], b"c")
    if _judge_freshness([compiled, linked, same, other]) is not None:
        raise ToolError("the freshness judge refused the expected builds")
    refused = {
        "a first build that does not compile":
            [(linked[0], b"a"), linked, same, other],
        "a moved placement that compiles":
            [compiled, (compiled[0] + linked[0], b"b"), same, other],
        "a moved placement that keeps the old image":
            [compiled, (linked[0], b"a"), (same[0], b"a"), other],
        "a moved placement that says nothing":
            [compiled, ([], b"b"), same, other],
        "a repeat that compiles":
            [compiled, linked, (compiled[0], b"b"), other],
        "a repeat that links":
            [compiled, linked, (linked[0], b"b"), other],
        "a repeat that changes the image":
            [compiled, linked, (same[0], b"x"), other],
        "a changed input that only links":
            [compiled, linked, same, (linked[0], b"c")],
        "a changed input that keeps the old image":
            [compiled, linked, same, (other[0], b"b")],
    }
    for what, steps in refused.items():
        if _judge_freshness(steps) is None:
            raise ToolError(f"the freshness judge accepted {what}")
    if _judge_freshness([compiled, (linked[0], b"a"), (same[0], b"a"),
                         other], moves=False) is not None:
        raise ToolError("the freshness judge refused a board whose image "
                        "does not move")
    if _judge_freshness([compiled, linked, same, other],
                        moves=False) is None:
        raise ToolError("the freshness judge accepted an image that moved "
                        "on a board whose does not")


def _check_blade_freshness(packager, profile, arch, env):
    """Hold that Blade's freshness rules are what the builder's reuse of an
    output directory relies on, on a package that takes a build input
    (`_judge_freshness`): a package built at one placement and again at
    another is linked and not compiled, built at the same placement again it
    is left alone, and built with another input it is compiled."""
    env = _apart(env)
    pkg = os.path.join(TESTS_DIR, "child-area-send")
    trials = [{"name": "areatrial",
               "path": os.path.join(pkg, "trials", f"{trial}.saw")}
              for trial in ("refused_long", "meta")]
    into = "freshness"
    _clear_build(pkg, arch, into)
    steps = []
    for role, trial in (("child0", 0), ("child1", 0), ("child1", 0),
                        ("child1", 1)):
        role = f"{role}-freshness"
        image = _build_process(packager, profile, arch, pkg, role, env, None,
                               [trials[trial]], None, into)
        with open(image, "rb") as f:
            steps.append((_blade_said(pkg, role), f.read()))
    with open(os.path.join(HAL_DIR, arch["name"], "board.toml"), "rb") as f:
        moves = tomllib.load(f)["board"]["placement"] != "translated"
    why = _judge_freshness(steps, moves)
    if why is not None:
        raise ToolError("Blade's freshness rules: " + why + ": "
                        + json.dumps([lines for lines, _image in steps]))
    # A check build whose directory is not cleared is built a second time
    # from the objects of the first, and `_build_apart` must refuse it.
    role = "child0-freshred"
    _build_apart(packager, profile, arch, pkg, role, env, None, [trials[0]],
                 None)
    try:
        _build_apart(packager, profile, arch, pkg, role, env, None,
                     [trials[0]], None, clear=False)
    except ToolError:
        return
    raise ToolError("a check build that was not cleared compiled again, or "
                    "was not refused for not compiling")


# The boot region table's wire format (version 6), frozen: an 8-byte header
# (magic, version u16, count u8, boot flags u8) then `count` rows of {base: u64,
# len: u64, kind: u8, reserved x 7}, all little-endian. The header's size puts
# the first row on an 8-byte boundary and the row's padding keeps the next one
# there, which lets the kernel overlay a struct on the section instead of
# assembling bytes. Kept in step with `kernel/core/process.saw`'s
# `RegionTableHeader` / `RegionRow` / `RegionKind` and the two `static_assert`s
# beside them. After the rows comes nothing, or the image's slab block
# (`kernel/core/areas.saw`), which only the image builder writes: this path
# writes tables that end with their rows.
#
# The kernel accepts exactly version 6, so this constant and that file change
# together. An image with no table at all is unaffected: the kernel's `len == 0`
# short-circuit runs ahead of the header read.
REGION_TABLE_MAGIC = 0x4E475253          # 'S','R','G','N' read little-endian
REGION_TABLE_VERSION = 6

# The header's boot flags byte, mirroring `kernel/core/process.saw`'s
# `BOOT_FLAG_NO_TICK`. The kernel arms the scheduler tick unless this bit is
# set, so every image asks for none by default and a case that wants the tick
# says `"tick": True`. An image with no table gets the tick, which is why the
# default image carries a table even when it has no rows.
REGION_FLAG_NO_TICK = 0x01


def boot_flags(case):
    """The boot flags byte this case's region table carries."""
    return 0 if case.get("tick") else REGION_FLAG_NO_TICK


def needs_region_table(case):
    """Does this case's image carry a region table the build writes?

    A case with rows does, and so does one that states `limits`, whose slab
    block rides after the rows. A case with none still does unless it wants
    the tick, because a table is the only way an image tells the kernel not to
    arm it, and the flags it would carry are zero. A `slab_block` case writes
    its own whole table (`_slab_block_asm`), so the build writes none.
    """
    if case.get("slab_block"):
        return False
    return bool(case.get("children") or case.get("child_asm")
                or case.get("pool") or case.get("heap_pools")
                or case.get("device")
                or case.get("limits") or not case.get("tick"))


def _builder_only(case):
    """Refuse, on the runner's own image path, a case only the image builder
    can build: one that states `limits` or carries a hand-made `slab_block`,
    which this path's region tables cannot hold, a PSRAM harness's `psram`
    description, or the flash switch harness's block (`flash_switch`),
    which this path does not write, or an image for another board of the
    S3 smoke (`board`), which this path does not stitch. A case whose
    `limits` state the handle blocks (`handle-blocks` under `slabs`) or
    root's table (`root-handles`) is refused by that key's name."""
    limits = case.get("limits")
    if isinstance(limits, dict):
        named = []
        if "handle-blocks" in (limits.get("slabs") or {}):
            named.append("handle-blocks")
        if "root-handles" in limits:
            named.append("root-handles")
        if named:
            keys = " and ".join(f"`{k}`" for k in named)
            raise ToolError(f"case {case['name']!r} states {keys} in its "
                            "`limits`, which only the image builder builds "
                            "(unset SOS_IMAGE_BUILDER=python)")
    for key in ("limits", "slab_block", "psram", "flash_switch", "board",
                "asm_set"):
        if case.get(key):
            raise ToolError(f"case {case['name']!r} has `{key}`, which only "
                            "the image builder builds (unset "
                            "SOS_IMAGE_BUILDER=python)")


def _child_count(case):
    """How many child images the case's region table names: its Blade-built
    `children`, or its one hand-assembled `child_asm`, which defines
    `_sos_child0_start` and `_sos_child0_len` itself and is linked in place
    of an appended image. A case names one kind or the other."""
    if case.get("child_asm"):
        if case.get("children"):
            raise ToolError(f"case {case['name']!r}: `child_asm` is the "
                            "case's one child; it cannot have `children` too")
        return 1
    return len(case.get("children", ()))

# The kind column's values, mirroring `kernel/core/process.saw`'s `RegionKind`.
# A Ram row mints a Memory (an allocation), a Pool row a Pool, and a Device row
# an IoMemory: kind, not a flag, at the one place a window enters the system.
REGION_KIND_RAM = 0
REGION_KIND_DEVICE = 1
REGION_KIND_POOL = 2

# A `heap_pools` length naming one growth of a heap: the runtime's fewest
# bytes a growth takes (`sosrt`'s `MIN_GROWTH`), or the board's grain when
# that is larger.
MIN_GROWTH = "one growth"
HEAP_MIN_GROWTH = 1024

# A `heap_pools` length naming the pool `core_map_grow` grows a row through:
# one first step and each of `GROWTHS` growths of `tests/corekit`, each a
# step of 64 bytes or the board's grain when that is larger, and no fewer
# than 8 KiB.
GROW_POOL = "growth pool"
COREKIT_GROWTHS = 32
COREKIT_STEP = 0x40

# The top of the pool window an `off_grain_destinations` case gives to its two
# allocations off the grain, half each.
OFF_GRAIN_SPAN = 0x2_0000


def arch_dirs(arch):
    """The per-profile directories a build reaches into.

    `hal_kernel` is where the `hal` module lives. `hal_board` is where the
    board's native half lives (`boot.S` and the linker script); it is the same
    directory for every profile that is a board in its own right.
    `hal_native` is where this architecture's `sink.c` lives: the arm64
    directory, or the shared `riscv32-common` one for riscv32.

    The three `.get` defaults are what make a variant profile possible. A
    profile that is a variant of an existing board (riscv32-flat) shares that
    board's `boot.S`, its linker script and its `tests/` payloads, and differs
    only in the `hal` module it compiles and the `.build/` directory it
    writes into.

    `build` is keyed on `build_tag` rather than on the triple: two profiles
    can share a target triple, and a shared `.build/<triple>/` would let one
    silently relink the other's objects.
    """
    return {
        "hal_kernel": os.path.join(HAL_DIR, arch["name"], "kernel"),
        "hal_board": os.path.join(HAL_DIR,
                                  arch.get("hal_board",
                                           os.path.join(arch["name"], "kernel"))),
        "hal_native": os.path.join(HAL_DIR, arch["hal_native"]),
        "tests": os.path.join(TESTS_DIR, arch.get("tests_arch", arch["name"])),
        "build": os.path.join(REPO_ROOT, ".build",
                              arch.get("build_tag", arch["triple"]), "sos"),
    }


def _guard_page(arch, width):
    """The digits of the page of the first child's stack guard (see
    `expectations`'s `guard_page`)."""
    link = arch["root_entry"] if width == 16 else arch.get("child_region_base", 0)
    top = link + _child_region_len(arch)
    low = top - arch.get("stack_len", STACK_LEN)
    return f"{low:0{width}x}"[:-3]


@functools.lru_cache(maxsize=None)
def _board_attachment_row(name):
    """The `attachments` quota row the `[limits.default]` of the board
    `hal/NAME/board.toml` states, or None."""
    with open(os.path.join(HAL_DIR, name, "board.toml"), "rb") as f:
        limits = tomllib.load(f).get("limits", {})
    return limits.get("default", {}).get("quota", {}).get("attachments")


def _board_words(arch):
    """The words of `expectations` that are the board's own: the length of a
    child's region, the attachments row its defaults give a child, and on an
    Xtensa board the ROM's first line, the part's name in the banner, the
    prefix of the HAL's own lines and the interrupt line the harness kernels
    raise."""
    words = {"region_len": _child_region_len(arch),
             "attachment_row": _board_attachment_row(arch["name"])}
    if arch["name"].startswith("xtensa"):
        esp32 = arch["name"] == "xtensa-esp32"
        words.update(
            rom=ESP32_ROM_LINE if esp32 else ESP32S3_ROM_LINE,
            chip="ESP32" if esp32 else "ESP32-S3",
            hal="SOS-E32:" if esp32 else "SOS-S3:",
            irq_line=f"0x{arch['selftest_line']:08x}")
    return words


def expectations(arch):
    """The per-architecture substitutions a case's expected output is written in.

    A case says `entry={entry}`, not `entry=0x80200000`, because the fact
    under test is "the entry the image declared came through intact" and the
    digits are the target's word width.
    """
    width = arch["hex_width"]
    meet_at = arch["root_entry"] + 2 * arch.get("prot_grain", 0)
    return {
        **_board_words(arch),
        # `banner_arch` is the architecture's name: the profile's own name for
        # a profile that is a board in its own right, the board's for a variant
        # of one. The kernel prints `hal.arch_name()` and this is matched as a
        # prefix of it, so riscv32-flat's banner ("SOS M1: kernel up on riscv32
        # (QEMU virt, flat profile)") is asserted by the same string the
        # isolated profile asserts.
        "banner": f"SOS M1: kernel up on {arch.get('banner_arch', arch['name'])}",
        # The tier word as a case writes it: `tier={tier}` gives `Isolated` on
        # the two protected profiles and `Flat` on the flat one, for the same
        # reason as `{entry}` and `{banner}`: the fact under test is that the
        # platform advertised what it can actually deny, and the word is the
        # target's.
        "tier": "Isolated" if arch["tier"] == TIER_ISOLATED else "Flat",
        # What a `map` over the child's own region answers: where a mapping's
        # address is its memory's own it is refused over an image row, and where
        # a mapping has an address of its own it is taken.
        "own_map": ("taken at an address of its own"
                    if arch.get("map_places") else "refused with NoResource"),
        # How the child ends after its own region was mapped into it
        # read-execute: where the map is refused, its data is still no entry;
        # where it is taken, every byte of the region is one the child may
        # execute, so none of it is a buffer and its first record ends it.
        "own_rx_map_end": ("the child's own memory is no buffer"
                           if arch.get("map_places")
                           else "an entry in the child's data is refused"),
        # What a create into a destination of two MiB and a grain answers
        # (`destination_past_window`): `BadImage` where a child's rows must
        # fit a window shorter than that above its link base, and loaded where
        # any RAM can be granted.
        # `map_refused_regions`: a row's length is a signed 64-bit integer in
        # the description, so a 64-bit word has no row whose length runs off
        # the end of the address space, and its table has one row fewer.
        "map_regions": f"0x{4 if arch['name'] == 'arm64' else 5:0{width}x}",
        "map_wrap_line": ("SOS mapgrain: no row runs off a 64-bit "
                          "address space"
                          if arch["name"] == "arm64" else
                          "SOS mapgrain: a length past the end of the "
                          "address space: no room for what was asked"),
        # What a create from an image root wrote answers (`image_align`): the
        # Xtensa boards run code in place from flash and refuse a copied
        # segment of it, so the image's second record is refused there; every
        # other profile loads it. The line for an image a word past a
        # doubleword is the case's only where a grain is smaller than one.
        "image_copy": ("BadImage" if arch["name"].startswith("xtensa")
                       else "loaded"),
        "image_off_line": ("no base a word past a doubleword at this grain"
                           if arch.get("prot_grain", 0) >= 8 else
                           "an image a word past a doubleword: "
                           + ("BadImage" if arch["name"].startswith("xtensa")
                              else "loaded")),
        "wide_destination": ("BadImage"
                             if arch.get("image_window_len") is not None
                             and arch["image_window_len"]
                             < 0x200000 + arch["prot_grain"]
                             else "loaded"),
        # How a call through an allocation mapped twice into a child ends
        # (`late_door_buffer_gone`): where a mapping has an address of its own
        # both views are rows and the read-write one is no buffer beside the
        # read-execute one; where a mapping takes its memory's own address the
        # second map is refused and the call is judged by the first row alone.
        "late_rw_rx": ("BadBuffer" if arch.get("map_places")
                       else "the read-execute map refused, taken"),
        "late_rx_rw": ("BadBuffer" if arch.get("map_places")
                       else "the read-write map refused, BadBuffer"),
        # How a parked wait whose record a second view makes executable ends
        # (`late_door_buffer_gone`): where a mapping has an address of its
        # own the view is added, or grown over the record, and the wake ends
        # the child; where a mapping takes its memory's own address the
        # second view is refused.
        "late_alias_map": ("BadBuffer" if arch.get("map_places")
                           else "the read-execute map refused, delivered"),
        "late_alias_grow": ("BadBuffer" if arch.get("map_places")
                            else "the read-write map refused"),
        # Whether a pool case read an allocation's place from its mapping's
        # address: where a mapping's address is its memory's own the case
        # reads it and answers `yes`, and where a mapping has an address of
        # its own it does not read it.
        "place_read": "not read" if arch.get("map_places") else "yes",
        # The address a refused root image's second meeting segment is named
        # by: `payload_segments_meet.S` links it two grains above the entry.
        "segments_meet_at": f"0x{meet_at:0{width}x}",
        # The device window's base, which `payload_devices_meet.S` declares.
        "device_grant_base": f"0x{arch.get('device_base', 0):0{width}x}",
        # The page after it, and the length of two pages, which
        # `payload_device_grant.S` declares for a window of one.
        "device_grant_next":
            f"0x{arch.get('device_base', 0) + 0x1000:0{width}x}",
        "two_pages": f"0x{0x2000:0{width}x}",
        "entry": f"0x{arch['root_entry']:0{width}x}",
        # A pool's numbers as `Pool.available` reports them, in decimal: the
        # granularity set (one bit, the grain) and a fresh pool's bytes.
        "grain": str(arch.get("prot_grain")),
        "pool_bytes": str(arch.get("pool_len")),
        # A pool row moved off the grain (`pool_skew`) loses the rest of its
        # first grain, and one whose top is off it too (`pool_short_top`)
        # loses the part of its last grain as well.
        "pool_less_grain": str(arch.get("pool_len", 0)
                               - arch.get("prot_grain", 0)),
        "pool_less_two_grains": str(arch.get("pool_len", 0)
                                    - 2 * arch.get("prot_grain", 0)),
        # A fresh pool with a page out of it, in `Pool.available`'s decimal.
        "pool_less_page": str(arch.get("pool_len", 0) - 0x1000),
        # A child's Mapping default under the board's defaults (`board_limits`):
        # in decimal as the child prints it, as the kernel's exit line prints
        # it, and in the §8 status word of a child that exited with it.
        "board_mappings": str(arch.get("board_mappings")),
        # The grant-row budget the board's kernel states, as a slab area's
        # slot count prints.
        "grant_budget": f"0x{arch.get('grant_budget', 0):0{width}x}",
        # The handle quota a child is born with under the same defaults.
        "board_child_handles": str(arch.get("board_child_handles", 28)),
        "board_mappings_word": f"0x{arch.get('board_mappings', 0):0{width}x}",
        "board_exit_status": str(0x10000 | arch.get("board_mappings", 0)),
        # The first child's stack guard, as the page its fault's address
        # lies in: the hex digits above the page offset, which follow `0x`
        # (`stack_guard`). The child sees its region at the board's one link
        # base where an image is translated, and at its destination where
        # not; the guard is the bytes under the stack grant, which the HAL's
        # `ROOT_STACK_LEN` ends the stack's length with.
        "guard_page": _guard_page(arch, width),
        "zero": f"0x{0:0{width}x}",
        "one": f"0x{1:0{width}x}",
        "two": f"0x{2:0{width}x}",
        "three": f"0x{3:0{width}x}",
        "four": f"0x{4:0{width}x}",
        "five": f"0x{5:0{width}x}",
        "six": f"0x{6:0{width}x}",
        "seven": f"0x{7:0{width}x}",
        # The getters mint, so handle counts exceed seven. `ten` is
        # thread-basics, where three threads each derive their own Process and
        # Thread handles.
        "eight": f"0x{8:0{width}x}",
        "nine": f"0x{9:0{width}x}",
        "ten": f"0x{10:0{width}x}",
        "eleven": f"0x{11:0{width}x}",
        "twelve": f"0x{12:0{width}x}",
        "thirteen": f"0x{13:0{width}x}",
        # The handle blocks a table may link on this board.
        "table_blocks": f"0x{_longest_table_blocks(arch):0{width}x}",
        "sixteen": f"0x{16:0{width}x}",
        "seventeen": f"0x{17:0{width}x}",
        "twenty_five": f"0x{25:0{width}x}",
        "twenty_nine": f"0x{29:0{width}x}",
        "thirty_four": f"0x{34:0{width}x}",
        "forty_one": f"0x{41:0{width}x}",
        "forty_two": f"0x{42:0{width}x}",
        "forty_five": f"0x{45:0{width}x}",
        "prio": f"0x{0x01010100:0{width}x}",
        # The map of a root built by Blade from a manifest that states
        # `normal = 2, high = 3`.
        "root_prio": f"0x{0x03020100:0{width}x}",
        "irq_line": f"0x{arch['selftest_line']:0{width}x}",
        # The byte `child-touch` writes into the page its launcher mapped and
        # reads back; it is also its exit code, so `map_into_child` can assert
        # the round trip through the kernel's exit line as well as through the
        # child's own console line and root's §8 status word. Like the marks
        # below, it appears nowhere else in any transcript.
        "touch_mark": f"0x{0x3C:0{width}x}",
        # The exit codes the fused-path cases assert. Each is chosen to appear
        # nowhere else in any transcript, so that no other ending can produce
        # it.
        #
        #   pingpong_mark  every round trip's reply matched its own request
        #   caller_mark    BOTH parked fused calls came back `PeerClosed`
        #   orphan_mark    the thread whose call was answered ended the process
        "pingpong_mark": f"0x{0x21:0{width}x}",
        "caller_mark": f"0x{0x33:0{width}x}",
        "orphan_mark": f"0x{0x3D:0{width}x}",
        # The thread whose resolve was answered ended the process, leaving its
        # sibling parked in one.
        "resolve_orphan_mark": f"0x{0x47:0{width}x}",
        # The byte root writes into the shared page, also `child-share`'s exit
        # code, so `share_double_map` asserts the first direction of the round
        # trip through the kernel's exit line as well as through root's §8
        # status word. Its partner (0x5A, the byte the child writes) needs no
        # placeholder: it comes back as a decimal on a console line.
        "share_mark": f"0x{0xA5:0{width}x}",
        # `child-disown`'s charger exit code ("its objects went"), asserted
        # through the kernel's exit line in `charge_disown`.
        "charger_mark": f"0x{0x2C:0{width}x}",
        # `child-keeper`'s "everything is held" exit code, asserted the same
        # way in `charge_reap`.
        "keeper_mark": f"0x{0x2D:0{width}x}",
        # `child-event`'s owner exit code, asserted the same way in
        # `event_outlive`.
        "owner_mark": f"0x{0x2C:0{width}x}",
        # `child-thread`'s "both threads were taken" exit code, asserted the
        # same way in `thread_give`.
        "sent_mark": f"0x{0x2E:0{width}x}",
        # `child-thread`'s other roles' exit codes: the leaver's and the quota
        # role's in `thread_quota`, the hanger's in `thread_hang`.
        "left_mark": f"0x{0x2F:0{width}x}",
        "quota_mark": f"0x{0x30:0{width}x}",
        "hung_mark": f"0x{0x31:0{width}x}",
        # `child-teardown-mint`'s exit code, asserted in `teardown_mint`.
        "ended_mark": f"0x{0x32:0{width}x}",
        # `child-waitable`'s exit codes: the peer's in `waitable_give`, the
        # owners' in `timer_outlive`, `waiter_outlive`, `teardown_detach` and
        # `timer_disarm`, the parker's in `waiter_parked`, and the attacher's in
        # `teardown_timer_before_release`.
        "served_mark": f"0x{0x33:0{width}x}",
        "owned_mark": f"0x{0x34:0{width}x}",
        "parked_mark": f"0x{0x35:0{width}x}",
        "attached_mark": f"0x{0x37:0{width}x}",
        # `child-churn`'s exit code, from its last thread's `Exit`, asserted in
        # `thread_exit`.
        "churn_mark": f"0x{0x36:0{width}x}",
    }


# =============================================================================
# The seam check
# =============================================================================

ARCH_FREE_DIRS = [
    os.path.join(REPO_ROOT, "kernel", "core"),
    os.path.join(REPO_ROOT, "kernel", "main.saw"),
]
ARCH_WORDS = [
    "riscv", "rv32", "rv64", "aarch64", "arm64", "armv8",
    "mcause", "mepc", "mtval", "mstatus", "mscratch", "mtvec", "ecall", "pmp",
    "sifive", "ns16550", "csr", "m-mode", "u-mode",
    "esr_el", "elr_el", "far_el", "vbar", "ttbr", "sctlr", "tcr_el", "mair",
    "pl011", "psci", "semihost", " svc ", "el0", "el1",
    "xtensa", "exccause", "excvaddr", "excsave", "epc1", "vecbase", "simcall",
    "intenable", "scompare1", "windowbase",
    # The interrupt controllers and the timers are spelled to avoid English
    # where they can (`gic` alone would match "magic", which the loader's own
    # diagnostics say), but `plic` still occurs inside English words;
    # `_is_english_embedding` below is what keeps those from firing.
    "plic", "clint", "gicd", "gicc", "gicv", "sgir",
    "mtime", "cntp", "cntfrq", "sstc",
]

# A token buried in a longer English word is not a leak. `plic` is inside
# "duplicate", "explicit", "implicit", "complicated" and "replica", and the
# check must not dictate the kernel's vocabulary, since it exists to police the
# kernel's dependencies.
#
# A hit is suppressed only when the token has a letter on both sides. That is
# weaker than a word boundary because the real usages are prefixes and suffixes
# of longer identifiers (`mtimecmp`, `csrw`, `PLIC_BASE`, `gicd_ctlr`,
# `cntfrq_el0`), which a boundary on both sides would miss. An arch token in
# the middle of an alphabetic word is English; at either end it is an
# identifier.
def _is_english_embedding(line, token, at):
    before = line[at - 1] if at > 0 else ""
    after_index = at + len(token)
    after = line[after_index] if after_index < len(line) else ""
    return before.isalpha() and after.isalpha()

# ANSI colors (disabled when not a TTY).
_TTY = sys.stdout.isatty()
GREEN = "\033[92m" if _TTY else ""
RED = "\033[91m" if _TTY else ""
BOLD = "\033[1m" if _TTY else ""
RESET = "\033[0m" if _TTY else ""
CHECK = f"{GREEN}✓{RESET}"
CROSS = f"{RED}✗{RESET}"

# =============================================================================
# The cases
# =============================================================================
#
# `tests/cases/` holds them (`_tree_cases`). A row is a dict by the names of
# `docs/formats.md`'s keys, each `-` an `_`, and its expected texts are
# `str.format`ed with `expectations(arch)`.


# The stall a `stall_ms` of a net case may be given for the whole run
# (`SOS_NET_STALL_MS`).
NET_STALL_ENV_MS = int(os.environ.get("SOS_NET_STALL_MS", "0"))

# How the kernel's report of its stack's peak begins, on a kernel with the
# report on (`tests/stack_peak.saw`). The peak is printed and never matched.
STACK_PEAK_PREFIX = "SOS: kernel stack peak="

# What a server says of its worker's stack when it peaked past its bound
# (`nsport`'s `Stack`, `svc-net`): any case that prints it is red.
STACK_OVER_TEXT = "the stack peaked at"


INSTALL_HINTS = {
    "qemu-system-riscv32": "brew install qemu   (macOS)  |  apt install qemu-system-misc   (Debian/Ubuntu)",
    "qemu-system-aarch64": "brew install qemu   (macOS)  |  apt install qemu-system-arm    (Debian/Ubuntu)",
    "ld.lld": "brew install lld    (macOS)  |  apt install lld                (Debian/Ubuntu)",
    "clang": "install Xcode/`brew install llvm` (macOS)  |  apt install clang  (Debian/Ubuntu)",
}


class ToolError(Exception):
    pass


# How long one hosted package's or one hosted mutant's `blade test` may run
# before it is ended as hung. Generous: it only has to tell a test that
# finishes from one that never will.
HOSTED_TEST_TIMEOUT_S = 900

# What a hosted test's processes together may hold, as a physical footprint
# (compressed memory counted). `HOSTED_TEST_LARGEST_BYTES` is a little over
# what the largest package's `blade test` held, the compiler and the test
# together, when it was measured; the bound is several times that and far
# short of what would hurt the machine (`_check_bounds_given` holds both).
HOSTED_TEST_LARGEST_BYTES = 512 * 2**20
HOSTED_TEST_MEMORY_BYTES = 3 * 2**30

# How long one hosted mutant's `blade test` may run: one test of a package
# and the compile of its copy, which takes seconds, with room for a loaded
# host. A mutant that removes a loop's end is found in this, not in
# `HOSTED_TEST_TIMEOUT_S`.
HOSTED_MUTANT_TIMEOUT_S = 180


def _children_of(pid):
    """The pids whose parent is `pid`: `proc_listchildpids` of the system's
    `libproc` where there is one, else `pgrep -P` (which a sandbox that
    refuses `ps` still allows)."""
    lister = _child_lister()
    if lister is not None:
        return lister(pid)
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True,
                         text=True).stdout
    return [int(w) for w in out.split() if w.isdigit()]


_LISTER = []    # [the `libproc` lister, or None], made once


def _child_lister():
    if not _LISTER:
        import ctypes

        try:
            lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            lib.proc_listchildpids.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                               ctypes.c_int]
        except (OSError, AttributeError):
            _LISTER.append(None)
        else:
            def lister(pid):
                room = (ctypes.c_int * 4096)()
                count = lib.proc_listchildpids(pid, room,
                                               ctypes.sizeof(room))
                return [room[i] for i in range(max(0, count))]

            _LISTER.append(lister)
    return _LISTER[0]


def _libproc():
    """The system's `libproc`, with `proc_pid_rusage` typed; None where the
    host has none (this is macOS's call, and the memory bound needs it)."""
    import ctypes

    class Rusage(ctypes.Structure):
        # `rusage_info_v2`, whole: the call writes all of it.
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
            (name, ctypes.c_uint64) for name in (
                "user_time", "system_time", "pkg_idle_wkups",
                "interrupt_wkups", "pageins", "wired_size", "resident_size",
                "phys_footprint", "start_abstime", "exit_abstime",
                "child_user_time", "child_system_time", "child_pkg_idle_wkups",
                "child_interrupt_wkups", "child_pageins",
                "child_elapsed_abstime", "diskio_bytesread",
                "diskio_byteswritten")]

    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    except OSError:
        return None
    lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int,
                                    ctypes.c_void_p]

    def usage(pid):
        """(start time, physical footprint in bytes) of `pid`, or None if it
        is gone. The footprint counts compressed and swapped memory, which
        the resident size does not."""
        info = Rusage()
        if lib.proc_pid_rusage(pid, 2, ctypes.byref(info)) != 0:
            return None
        return info.start_abstime, info.phys_footprint

    return usage


_USAGE = []     # [the reader of a process's size, or None], made once


def _process_usage(pid):
    """(start time, footprint) of the process `pid`, or None once it is gone.
    A host that says neither answers 0 for both of a process that is there: its
    commands are still ended whole, and no memory bound holds."""
    if not _USAGE:
        _USAGE.append(_libproc())
    if _USAGE[0]:
        return _USAGE[0](pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return 0, 0


class _CommandTree:
    """The processes a command started. `look` finds the command's
    descendants by parent and keeps each with its start time, so a process
    that was seen and whose parent has since gone (a driver that exits and
    leaves its child) is still the command's, and a pid reused later is not.
    `end` ends every one of them: each is stopped first, so none can start
    another while the rest are found, and then all are killed. A child whose
    parent ends before any look has seen either is not found."""

    def __init__(self, root):
        self.root = root
        self.known = {}                 # pid -> start time

    def look(self):
        """Adds what is new, below every process known and not the command
        alone, since one whose parent has gone may start more; answers the
        footprint of every one of the tree still alive, in bytes."""
        if self.root not in self.known and (seen := _process_usage(self.root)):
            self.known[self.root] = seen[0]
        todo = self.alive()
        while todo:
            for pid in _children_of(todo.pop()):
                seen = _process_usage(pid)
                if seen and self.known.get(pid) != seen[0]:
                    self.known[pid] = seen[0]
                    todo.append(pid)
        return sum(seen[1] for pid in self.alive()
                   if (seen := _process_usage(pid)))

    def alive(self):
        return [pid for pid, began in self.known.items()
                if (seen := _process_usage(pid)) and seen[0] == began]

    def end(self):
        stopped = set()
        while True:
            self.look()
            fresh = [pid for pid in self.alive() if pid not in stopped]
            if not fresh:
                break
            for pid in fresh:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGSTOP)
                stopped.add(pid)
        for pid in stopped:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)


# The longest the runner goes between two looks at a command's tree.
WATCH_PAUSE_S = 0.25

# Set when the run is ending early (an exception or an interrupt on the main
# thread): every command being watched is ended with its whole tree at its
# next look, so a thread that runs commands beside the main one leaves no
# process behind.
_CANCEL = threading.Event()


class _Slots:
    """The run's job slots, `-j N` of them: a unit of work that is not on the
    thread that holds the run (a case's worker in a pool, a command of the
    product phase) holds one while it runs, so the machine is never given more
    work than the cores `-j` names. Unconfigured (`limit` None) a slot is
    free, and only the count is kept, which `high` records for the checks."""

    def __init__(self):
        self._cond = threading.Condition()
        self._queue = collections.deque()
        self.limit = None
        self.active = 0
        self.high = 0

    def configure(self, limit):
        with self._cond:
            self.limit = limit
            self.active = self.high = 0

    @contextlib.contextmanager
    def hold(self):
        # In the order they asked, so that a thread that asks for one slot
        # after another is not kept from them by pools that ask at once.
        turn = object()
        with self._cond:
            self._queue.append(turn)
            while (self._queue[0] is not turn or (
                    self.limit is not None and self.active >= self.limit)):
                self._cond.wait()
            self._queue.popleft()
            self.active += 1
            self.high = max(self.high, self.active)
            self._cond.notify_all()
        try:
            yield
        finally:
            with self._cond:
                self.active -= 1
                self._cond.notify_all()


_SLOTS = _Slots()
_SLOT_LOCAL = threading.local()


@contextlib.contextmanager
def _in_slot():
    """A job slot for the calling thread's work, unless it holds one already
    (the work of a worker that holds one is the worker's)."""
    if getattr(_SLOT_LOCAL, "held", False):
        yield
        return
    with _SLOTS.hold():
        _SLOT_LOCAL.held = True
        try:
            yield
        finally:
            _SLOT_LOCAL.held = False


def _watch_command(proc, timeout, memory):
    """Waits for `proc`, looking at its tree every `WATCH_PAUSE_S`: a test
    that grows can take gigabytes between two looks a second apart. Answers
    (output, error output, None) when it ends, or (output, error output, why)
    after ending the whole tree when it passed `timeout` seconds or `memory`
    bytes of footprint. A command with neither bound is not looked at."""
    if timeout is None and memory is None:
        return (*proc.communicate(), None)
    tree = _CommandTree(proc.pid)
    began = time.monotonic()
    pause = 0.05
    why = None
    while True:
        left = None if timeout is None else timeout - (time.monotonic() - began)
        if left is not None and left <= 0:
            why = f"did not finish in {timeout}s"
            break
        try:
            out, err = proc.communicate(
                timeout=pause if left is None else min(pause, left))
            return out, err, None
        except subprocess.TimeoutExpired:
            pass
        used = tree.look()
        if memory is not None and used > memory:
            why = (f"used {used // 2**20} MB, past its bound of "
                   f"{memory // 2**20} MB")
            break
        pause = min(pause * 2, WATCH_PAUSE_S)
        if _CANCEL.is_set():
            why = "was cancelled, the run being at its end"
            break
    tree.end()
    # Nothing is left to hold the pipes, unless a process was never seen.
    try:
        out, err = proc.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        out, err = "", ""
    return out, err, why


def _run_ended(cmd, stdin, timeout=None, memory=None, **kw):
    """`_run_started`, in a job slot when the thread runs its commands one at
    a time beside the pools' (`_SLOT_LOCAL.per_command`, the product phase's):
    the command's time does not begin before it has one. When the phase has a
    `_SharedOrAlone` gate (`_SLOT_LOCAL.gate`, a smoke's), the command is one
    of its shared holders: it never runs beside a case that runs alone."""
    if not getattr(_SLOT_LOCAL, "per_command", False):
        return _run_started(cmd, stdin, timeout, memory, **kw)
    # The slot first: a command that held the gate and waited for a slot
    # would be waited for by the cases that run alone, which hold the slots
    # while they wait for it.
    gate = getattr(_SLOT_LOCAL, "gate", None)
    with _in_slot(), (gate.shared() if gate else contextlib.nullcontext()):
        return _run_started(cmd, stdin, timeout, memory, **kw)


def _run_started(cmd, stdin, timeout=None, memory=None, **kw):
    """Runs `cmd` to completion with `stdin` as its standard input. The
    command stays in the runner's process group, so a signal sent to the
    group reaches it. Past `timeout` seconds, or when its processes together
    hold more than `memory` bytes (their physical footprint, which counts
    compressed memory), the command and every process below it are ended and
    the command is a ToolError naming it. Answers the CompletedProcess,
    output captured as text."""
    proc = subprocess.Popen(cmd, stdin=stdin,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, **kw)
    out, err, why = _watch_command(proc, timeout, memory)
    if why is not None:
        raise ToolError(f"{' '.join(cmd)} {why} and was ended:\n"
                        f"{(out or '') + (err or '')}")
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _run_no_stdin(cmd, timeout=None, memory=None, **kw):
    """`_run_ended` with the standard input /dev/null, so a program that asks
    a question of its terminal (`patch` does) reads the end of the input
    instead of stopping the run, as a background job that reads its terminal
    is stopped."""
    _hold_blade_dir(cmd, kw.get("env"))
    return _run_ended(cmd, subprocess.DEVNULL, timeout, memory, **kw)


def _run(cmd, timeout=None, memory=None, **kw):
    """Run a build command, raising ToolError with captured output on failure.
    Its standard input is /dev/null (`_run_no_stdin`)."""
    if kw.get("env") is None:
        kw["env"] = _environ()
    with _command(_tool_kind(cmd), " ".join(cmd[1:3])[:70],
                  (tuple(cmd), kw.get("cwd"))):
        proc = _run_no_stdin(cmd, timeout=timeout, memory=memory, **kw)
    if proc.returncode != 0:
        out = (proc.stdout or "") + (proc.stderr or "")
        raise ToolError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{out}")
    return proc


def _blade_test(blade_bin, package, env, mutant=False, check=False):
    """`blade test` in `package`, with the time and the memory a hosted test
    has: every run of a hosted package's tests goes through here. A hosted
    mutant has its own, shorter time. With `check` a failing run is a
    ToolError (`_run`); else the finished process is answered, whatever its
    status."""
    run = _run if check else _run_no_stdin
    return run([blade_bin, "test"], cwd=package, env=env,
               timeout=(HOSTED_MUTANT_TIMEOUT_S if mutant
                        else HOSTED_TEST_TIMEOUT_S),
               memory=HOSTED_TEST_MEMORY_BYTES)


# ---------------------------------------------------------------------------
# Timing. A run measures where its wall-clock goes and prints it for a
# reader; nothing here decides a case's outcome. Every reading is
# `time.monotonic()`.
#
# Phases are laps on the main thread: `_lap(name)` ends the phase that began
# at the previous lap, prints one line and records it under the group the run
# is in (a profile's name, or none). A case is timed by the worker that runs
# it (`_CaseTimer`), so a parallel run's times are per case and not wall: the
# case's total is its whole time in the worker, `boot` is the part spent in
# the emulator (the `_boot_timed` functions), and its build is the rest, the
# link and the checks on the linked image.
# ---------------------------------------------------------------------------
_T0 = time.monotonic()
_TIMING_LOCK = threading.Lock()
_PHASES = []        # {"group", "name", "seconds", "work_seconds", "detail"}
_CASE_TIMES = []    # one record per case a worker ran
_WORK = {}          # (group, phase name) -> summed seconds of the units in it
_LAP_AT = [_T0]
_CPU_AT = [0.0]     # children's user + system seconds at the last lap
_TIMING_DIR = os.path.join(REPO_ROOT, ".build", "timing")
_GROUP = [""]
_TIMING_LOCAL = threading.local()
_COMMANDS = []      # one record per command a build ran (`_command`)
_WAITS = {}         # pool phase -> [items, seconds queued, longest queued]
_COPIES = []        # (what, seconds) of each tree copy a mutant builds in


def _fmt_secs(secs):
    """`3m12s`, `45s`, `1.2s` or `1h02m`: for a reader, never parsed."""
    if secs < 10:
        return f"{secs:.1f}s"
    secs = int(round(secs))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m{secs % 60:02d}s"
    return f"{secs // 3600}h{secs % 3600 // 60:02d}m"


def _children_cpu():
    """User and system seconds of every process this run has waited for."""
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def _timing_reset():
    """Begin a suite's measurements at this moment."""
    global _T0
    with _TIMING_LOCK:
        _T0 = time.monotonic()
        _LAP_AT[0] = _T0
        _CPU_AT[0] = _children_cpu()
        _GROUP[0] = ""
        _PHASES.clear()
        _CASE_TIMES.clear()
        _WORK.clear()
        _COMMANDS.clear()
        _WAITS.clear()
        _COPIES.clear()
        _SHARED_BUILDS.clear()


def _lap_restart():
    """Begin the next phase now, without recording the time since the last
    lap."""
    _LAP_AT[0] = time.monotonic()


def _set_group(group):
    """Name the group (a profile) the next laps and units belong to."""
    _GROUP[0] = group


def _lap(name, detail=None):
    """End the phase that began at the previous lap: print its line and
    record it."""
    now = time.monotonic()
    seconds = now - _LAP_AT[0]
    _LAP_AT[0] = now
    group = _GROUP[0]
    cpu = _children_cpu()
    with _TIMING_LOCK:
        work = _WORK.pop((group, name), None)
        _PHASES.append({"group": group, "name": name, "seconds": seconds,
                        "work_seconds": work, "detail": detail,
                        "cpu_seconds": cpu - _CPU_AT[0]})
        _CPU_AT[0] = cpu
    label = f"{group} {name}" if group else name
    print(f"time: {label} {_fmt_secs(seconds)}", flush=True)


@contextlib.contextmanager
def _unit(name):
    """One unit of a parallel phase (a package's build, a kernel compile):
    its time is added to the sum the phase's lap records beside its wall."""
    group = _GROUP[0]
    began = time.monotonic()
    _TIMING_LOCAL.unit = name
    try:
        yield
    finally:
        _TIMING_LOCAL.unit = None
        spent = time.monotonic() - began
        with _TIMING_LOCK:
            _WORK[(group, name)] = _WORK.get((group, name), 0.0) + spent


class _CaseTimer:
    """Times one case in the worker that runs it. `kind` is set by the
    caller before the block ends."""

    def __init__(self, group, name):
        self.rec = {"profile": group, "name": name, "kind": "link-only",
                    "boot_s": 0.0, "booted": False, "timed_out": False,
                    "_depth": 0}

    def __enter__(self):
        self.began = time.monotonic()
        _TIMING_LOCAL.rec = self.rec
        return self.rec

    def __exit__(self, *exc):
        ended = time.monotonic()
        _TIMING_LOCAL.rec = None
        rec = self.rec
        # Less the wait for the board, when the case was to have it alone.
        total = ended - self.began - rec.pop("gate_s", 0.0)
        rec["total_s"] = total
        rec["build_s"] = max(0.0, total - rec["boot_s"])
        rec["start_s"] = self.began - _T0
        rec["end_s"] = ended - _T0
        del rec["_depth"]
        with _TIMING_LOCK:
            _CASE_TIMES.append(rec)
        return False


def _boot_timed(fn):
    """Add the time `fn` takes to the running case's boot time. A nested
    call (the net run's own boot) counts once; a call outside a case, the
    product phase's, is not timed."""
    @functools.wraps(fn)
    def timed(*args, **kw):
        rec = getattr(_TIMING_LOCAL, "rec", None)
        if rec is None or rec["_depth"]:
            return fn(*args, **kw)
        rec["_depth"] = 1
        rec["booted"] = True
        began = time.monotonic()
        try:
            result = fn(*args, **kw)
            if _boot_ended_at_timeout(fn, result):
                rec["timed_out"] = True
            return result
        finally:
            rec["boot_s"] += time.monotonic() - began
            rec["_depth"] = 0
    return timed


def _file_digest(path):
    """The SHA-1 of a file's bytes, or None for a path that is no file."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return None


def _sosimage_identity(args):
    """What a builder command is, for the profile: `(label, same, equal)`.
    `same` is the command's inputs (the files its arguments name by content,
    its output path left out): two runs with one `same` made the same thing.
    `equal`, for a process package, is its description with the process's
    name and output left out, so two roles with one `equal` are one build
    under two names."""
    sub = args[0]
    rest = list(args[1:])
    if sub == "kernel" and rest:
        rest = rest[:-1]
    same = (sub, *((_file_digest(a) if a.endswith(".json") else None) or a
                   for a in rest))
    label = f"{sub} {os.path.basename(rest[-1])}" if rest else sub
    equal = None
    if sub == "package" and len(args) == 3:
        try:
            with open(args[2]) as f:
                description = json.load(f)
            label = (f"{os.path.relpath(description['package'], REPO_ROOT)}"
                     f" as {description['name']}")
            trimmed = {k: v for k, v in description.items()
                       if k not in ("name", "out")}
            inputs = [_file_digest(i.get("path", ""))
                      for i in description.get("inputs", ())]
            equal = json.dumps([_file_digest(args[1]), trimmed, inputs],
                               sort_keys=True)
        except (OSError, ValueError, KeyError):
            pass
    return label, same, equal


@contextlib.contextmanager
def _command(kind, label, same, equal=None):
    """Record one command a build runs: its kind, what it was and how long it
    took, against the case and unit that ran it. `same` and `equal` are the
    identities `_sosimage_identity` explains."""
    began = time.monotonic()
    try:
        yield
    finally:
        spent = time.monotonic() - began
        rec = getattr(_TIMING_LOCAL, "rec", None)
        with _TIMING_LOCK:
            _COMMANDS.append({
                "group": _GROUP[0], "kind": kind, "label": label,
                "seconds": spent, "same": same, "equal": equal,
                "case": rec["name"] if rec else None,
                "unit": getattr(_TIMING_LOCAL, "unit", None)})


def _tool_kind(cmd):
    """The kind a `_run` command is profiled under: the program, and for
    Blade its subcommand."""
    name = os.path.basename(cmd[0])
    if name == "blade" and len(cmd) > 1:
        return f"blade {cmd[1]}"
    return name


def _command_profile(commands=None):
    """The profile of `commands` (`_COMMANDS` by default).

    `kinds`: kind -> n, seconds, longest, and the commands that ran again
    with identical inputs in one profile (`repeats`, and what they cost,
    `repeat_seconds`). `repeated`: those commands, `{kind, label, runs,
    seconds}` with the seconds of the runs beyond the first, dearest first.
    `renamed`: process packages built under several roles with identical
    inputs, `{label, roles, seconds}` for the builds beyond the first."""
    commands = _COMMANDS if commands is None else commands
    kinds = {}
    seen = set()
    repeated = {}
    first = {}
    renamed = {}
    for c in commands:
        k = kinds.setdefault(c["kind"], {"n": 0, "seconds": 0.0,
                                         "longest": 0.0, "repeats": 0,
                                         "repeat_seconds": 0.0})
        k["n"] += 1
        k["seconds"] += c["seconds"]
        k["longest"] = max(k["longest"], c["seconds"])
        key = (c["group"], c["kind"], c["same"])
        if key in seen:
            k["repeats"] += 1
            k["repeat_seconds"] += c["seconds"]
            r = repeated.setdefault(key, {"kind": c["kind"],
                                          "label": c["label"], "runs": 1,
                                          "seconds": 0.0})
            r["runs"] += 1
            r["seconds"] += c["seconds"]
        elif c["equal"] is not None:
            ekey = (c["group"], c["kind"], c["equal"])
            if ekey not in first:
                first[ekey] = c["label"]
            else:
                r = renamed.setdefault(ekey, {"label": first[ekey],
                                              "roles": 1, "seconds": 0.0})
                r["roles"] += 1
                r["seconds"] += c["seconds"]
        seen.add(key)
    return {"kinds": kinds,
            "repeated": sorted(repeated.values(),
                               key=lambda r: -r["seconds"]),
            "renamed": sorted(renamed.values(),
                              key=lambda r: -r["seconds"])}


def _timed_copy(what, copy):
    """`copy()`, a tree copy a mutant builds in, timed under `what`."""
    began = time.monotonic()
    try:
        return copy()
    finally:
        with _TIMING_LOCK:
            _COPIES.append((what, time.monotonic() - began))


def _boot_ended_at_timeout(fn, result):
    """Whether a boot's result says the emulator was killed at its deadline:
    `_boot_esp32s3` returns (transcript, status) with no status for a killed
    run, and the gate's runs return (status, transcript, timed_out, ...)."""
    if fn.__name__ == "_boot_esp32s3":
        return result[1] is None
    return bool(result[2])


def _busy_wall(recs):
    """The seconds at least one of `recs` was running: the union of their
    intervals."""
    busy = 0.0
    end = None
    for rec in sorted(recs, key=lambda r: r["start_s"]):
        if end is None or rec["start_s"] > end:
            busy += rec["end_s"] - rec["start_s"]
            end = rec["end_s"]
        elif rec["end_s"] > end:
            busy += rec["end_s"] - end
            end = rec["end_s"]
    return busy


def _write_timing(suite, jobs, narrowed):
    """Write the suite's phases and cases to `.build/timing/SUITE.json`;
    return the path."""
    wall = time.monotonic() - _T0
    waited = os.environ.get("SOS_LOCK_WAITED_S")
    try:
        commit = _head_commit()
    except (OSError, subprocess.SubprocessError):
        commit = None
    doc = {"suite": suite, "commit": commit, "jobs": jobs,
           "narrowed": narrowed, "argv": sys.argv[1:],
           "lock_waited_s": (float(waited) if waited and
                             waited.replace(".", "", 1).isdigit() else None),
           "wall_s": wall,
           "phases": [{"group": p["group"], "name": p["name"],
                       "seconds": p["seconds"],
                       "work_seconds": p["work_seconds"],
                       "cpu_seconds": p["cpu_seconds"],
                       "detail": p["detail"]} for p in _PHASES],
           "commands": _profile_document(),
           "cases": [{k: r[k] for k in ("profile", "name", "kind", "build_s",
                                        "boot_s", "total_s", "start_s",
                                        "end_s", "timed_out")}
                     | ({"why_timeout": r["why_timeout"]}
                        if "why_timeout" in r else {})
                     for r in _CASE_TIMES]}
    path = os.path.join(_TIMING_DIR, f"{suite}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    return path


def _store_log(store=None):
    """What the build store (`store`, or the run's) answered, in the lines of
    its log (`Store.note`): `[tool, how, what, seconds, seconds waited for
    another build, the mutant that asked or ""]` each. `how` is `taken` whole
    from an earlier build of the run, or built: `compiled`, or `linked` from an
    object Blade had, either `for a mutant` whose edit reaches the process."""
    store = store or _STORE
    if store is None:
        return []
    try:
        with open(os.path.join(store, "log")) as f:
            return [json.loads(line) for line in f]
    except FileNotFoundError:
        return []


def _store_counts():
    """The store's answers by tool and how each was made: `{(tool, how): [n,
    seconds, seconds waited]}`."""
    counts = {}
    for tool, how, _what, seconds, waited, mutant in _store_log():
        if mutant and how == "taken":
            how = "taken for a mutant"
        count = counts.setdefault((tool, how), [0, 0.0, 0.0])
        count[0] += 1
        count[1] += seconds
        count[2] += waited
    return counts


def _profile_document():
    """The build profile as the timing file holds it: `_command_profile`, the
    dearest commands, the job-slot waits, the tree copies and what the build
    store answered."""
    profile = _command_profile()
    profile["store"] = [
        {"tool": tool, "how": how, "what": what, "seconds": seconds,
         "waited_s": waited, "mutant": mutant}
        for tool, how, what, seconds, waited, mutant in _store_log()]
    profile["slowest"] = [
        {"group": c["group"], "kind": c["kind"], "label": c["label"],
         "seconds": c["seconds"], "case": c["case"], "unit": c["unit"]}
        for c in sorted(_COMMANDS, key=lambda c: -c["seconds"])[:30]]
    profile["waits"] = [
        {"group": g, "phase": ph, "items": w[0], "queued_s": w[1],
         "longest_s": w[2]} for (g, ph), w in _WAITS.items()]
    profile["copies"] = [{"what": w, "seconds": t} for w, t in _COPIES]
    profile["shared"] = [{"group": g, "package": os.path.relpath(p, REPO_ROOT),
                          "role": r, "from": f}
                         for g, p, r, f in _SHARED_BUILDS]
    return profile


def _print_build_profile():
    """The build profile for a reader: each kind of command with its count,
    seconds and repeats, the identical builds, the dearest commands, the
    waits for a job slot and the tree copies."""
    if not _COMMANDS:
        return
    profile = _command_profile()
    print(f"  {'command':<22}{'n':>6}  {'seconds':>8}  {'longest':>8}  "
          f"{'repeats':>7}  {'repeat s':>8}")
    for kind, k in sorted(profile["kinds"].items(),
                          key=lambda kv: -kv[1]["seconds"]):
        print(f"  {kind:<22}{k['n']:>6}  {_fmt_secs(k['seconds']):>8}  "
              f"{_fmt_secs(k['longest']):>8}  {k['repeats']:>7}  "
              f"{_fmt_secs(k['repeat_seconds']):>8}")
    renamed = profile["renamed"]
    if renamed:
        print(f"  {len(renamed)} package builds repeated under another role, "
              f"{_fmt_secs(sum(r['seconds'] for r in renamed))}: "
              + ", ".join(f"{r['label']} x{r['roles'] + 1}"
                          for r in renamed[:4]))
    for r in profile["repeated"][:4]:
        print(f"  repeated {r['runs']}x, {_fmt_secs(r['seconds'])} beyond "
              f"the first: {r['kind']} {r['label']}")
    slow = sorted(_COMMANDS, key=lambda c: -c["seconds"])[:8]
    print("  dearest commands:")
    for c in slow:
        where = f" ({c['case']})" if c["case"] else ""
        print(f"    {_fmt_secs(c['seconds']):>6}  {c['kind']} "
              f"{c['label'][:44]}{where}")
    for (group, phase), w in sorted(_WAITS.items()):
        print(f"  {group or 'shared'} {phase}: {w[0]} items, waited "
              f"{_fmt_secs(w[1])} for a job slot in all, longest "
              f"{_fmt_secs(w[2])}")
    if _SHARED_BUILDS:
        print(f"  {len(_SHARED_BUILDS)} package builds shared an earlier "
              "role's identical image and were not run")
    counts = _store_counts()
    for tool, what in (("process", "process builds"),
                       ("kernel", "kernel compiles")):
        parts = [f"{counts[(tool, how)][0]} {how} "
                 f"({_fmt_secs(counts[(tool, how)][1])}, "
                 f"{_fmt_secs(counts[(tool, how)][2])} of it waiting)"
                 for how in ("taken", "linked", "compiled",
                             "taken for a mutant", "linked for a mutant",
                             "compiled for a mutant")
                 if (tool, how) in counts]
        if parts:
            print(f"  build store, {what}: {', '.join(parts)}")
    if _COPIES:
        print(f"  {len(_COPIES)} tree copies for mutants, "
              f"{_fmt_secs(sum(t for _, t in _COPIES))} in all")


def _print_timing_summary(suite, jobs, narrowed):
    """`_print_timing_summary_raw`, which can never change a run's verdict:
    the summary prints after the totals, so a failure to write or format it
    (an unwritable `.build/timing/`) is one line and the run's own status
    stands."""
    try:
        _print_timing_summary_raw(suite, jobs, narrowed)
    except Exception as e:
        print(f"time summary: not written: {type(e).__name__}: {e}")


def _print_timing_summary_raw(suite, jobs, narrowed):
    """The suite's time summary, printed after its totals for a reader."""
    path = _write_timing(suite, jobs, narrowed)
    wall = time.monotonic() - _T0
    print(f"time summary: {suite}, jobs {jobs}, wall {_fmt_secs(wall)}"
          f"{' (narrowed run)' if narrowed else ''}")
    waited = os.environ.get("SOS_LOCK_WAITED_S")
    if waited:
        print(f"  waited {waited}s for the suite lock before the run")
    # Phases, one line a group.
    groups = []
    for p in _PHASES:
        if p["group"] not in groups:
            groups.append(p["group"])
    for group in groups:
        parts = []
        for p in _PHASES:
            if p["group"] != group:
                continue
            text = f"{p['name']} {_fmt_secs(p['seconds'])}"
            if p["work_seconds"] is not None and p["seconds"] > 0:
                text += (f" (units sum {_fmt_secs(p['work_seconds'])}, "
                         f"{p['work_seconds'] / p['seconds']:.1f}x")
                if p["seconds"] >= 30:
                    text += (f", cpu {p['cpu_seconds'] / p['seconds']:.1f} "
                             "busy")
                text += ")"
            parts.append(text)
        line = f"  {group or 'shared'}:"
        for part in parts:
            if len(line) + len(part) + 2 > 96 and line.endswith(";"):
                print(line)
                line = "   "
            line += f" {part};"
        print(line.rstrip(";"))
    # Cases by kind.
    if _CASE_TIMES:
        print(f"  {'kind':<11}{'n':>4}  {'build sum':>9}  {'boot sum':>9}  "
              f"{'busy wall':>9}")
        for kind in ("booted", "net", "alone", "kept", "not-built",
                     "link-only", "refusal", "check", "board-only"):
            recs = [r for r in _CASE_TIMES if r["kind"] == kind]
            if not recs:
                continue
            print(f"  {kind:<11}{len(recs):>4}  "
                  f"{_fmt_secs(sum(r['build_s'] for r in recs)):>9}  "
                  f"{_fmt_secs(sum(r['boot_s'] for r in recs)):>9}  "
                  f"{_fmt_secs(_busy_wall(recs)):>9}")
        # Parallel efficiency of the case phases.
        for p in _PHASES:
            if p["name"] != "cases":
                continue
            recs = [r for r in _CASE_TIMES if r["profile"] == p["group"]]
            total = sum(r["total_s"] for r in recs)
            alone = sum(r["boot_s"] for r in recs if r["kind"] == "alone")
            if p["seconds"] <= 0 or not recs:
                continue
            eff = total / (p["seconds"] * max(jobs, 1))
            more = (f"; alone {_fmt_secs(alone)} of the wall"
                    if alone else "")
            print(f"  {p['group'] or 'cases'} cases: wall "
                  f"{_fmt_secs(p['seconds'])}, sum of case times "
                  f"{_fmt_secs(total)}, {total / p['seconds']:.1f} busy of "
                  f"{jobs} jobs ({eff:.0%}){more}")
        # The boots the harness had to kill: each ran out its timeout rather
        # than stopping, so it cost the whole timeout and said nothing about
        # why. A case that hangs by its nature and a mutant red by the
        # timeout (which `_guard_timeout_red` holds to its list) are marked.
        ran_out = sorted((r for r in _CASE_TIMES if r["timed_out"]),
                         key=lambda r: -r["boot_s"])
        print(f"  boots ended by their timeout: {len(ran_out)}, "
              f"{_fmt_secs(sum(r['boot_s'] for r in ran_out))}")
        for r in ran_out:
            name = r["name"] + (f"@{r['profile']}" if r["profile"] else "")
            mark = f"  ({r['why_timeout']})" if r.get("why_timeout") else ""
            print(f"    {name:<44}{_fmt_secs(r['boot_s']):>7}{mark}")
        top = 15
        by_build = sorted(_CASE_TIMES, key=lambda r: -r["build_s"])[:top]
        by_boot = sorted(_CASE_TIMES, key=lambda r: -r["boot_s"])[:top]
        print(f"  {'slowest build':<40}{'slowest boot'}")

        def cell(rec, field):
            if rec is None or rec[field] <= 0:
                return ""
            name = rec["name"] + (f"@{rec['profile']}" if rec["profile"]
                                  else "")
            return f"{name[:30]:<30} {_fmt_secs(rec[field]):>6}"

        for i in range(top):
            build = by_build[i] if i < len(by_build) else None
            boot = by_boot[i] if i < len(by_boot) else None
            left, right = cell(build, "build_s"), cell(boot, "boot_s")
            if left or right:
                print(f"  {left:<40}{right}".rstrip())
    _print_build_profile()
    print(f"  timing written to {os.path.relpath(path, REPO_ROOT)}")


def _map_ordered(jobs, items, work, phase=None, order=None):
    """`work(item)` over `items`, `jobs` at a time, yielding in item order.

    The ordering is the whole point. A parallel suite that reported in
    completion order would print a different transcript every run, and the
    transcript has to be diffable, so the report has to be a function of the
    case list and nothing else. Submitting every item up front and then
    awaiting the futures in submission order gives exactly that: work
    overlaps, results arrive in the order the caller asked for them, and each
    one prints the moment the head of the queue is ready rather than at the
    end of the run.

    Threads, not processes: every unit of work below is a `subprocess.run`, so
    the GIL is released for the duration and a process pool would buy nothing
    but a pickling constraint on the case dictionaries.

    `jobs <= 1` runs inline, on this thread, not as a one-worker pool: the
    serial harness is the reference the parallel one is diffed against, so
    `-j 1` takes no code path that `-j 4` introduced.

    A consumer that breaks out early (the package phase does, on the first
    failure) cancels whatever has not started; the pool's own shutdown then
    waits only for what is already running.

    `phase`, when given, names the pool for the profile: each item's time
    between its submission and its start, the wait for a job slot, is
    recorded under it.

    `order`, when given, is every place in `items` once, in the order the
    items are started in a pool; the results are yielded as before. Run
    inline (`jobs <= 1`) the items go in their own order.
    """
    inherited = getattr(_SLOT_LOCAL, "held", False)

    def slotted(item):
        # Each item holds one of the run's job slots (`_Slots`) while it
        # works, beside whatever else the run has at work; a pool started by
        # a worker that holds one shares it.
        if inherited:
            return work(item)
        with _in_slot():
            return work(item)

    if jobs <= 1 or len(items) <= 1:
        for item in items:
            yield slotted(item)
        return
    submitted = time.monotonic()

    def timed(item):
        queued = time.monotonic() - submitted
        with _TIMING_LOCK:
            w = _WAITS.setdefault((_GROUP[0], phase), [0, 0.0, 0.0])
            w[0] += 1
            w[1] += queued
            w[2] = max(w[2], queued)
        return slotted(item)

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        # Items start in the order of `order` (their places in `items`) and
        # are yielded in the order of `items`.
        futures = [None] * len(items)
        for at in (range(len(items)) if order is None else order):
            futures[at] = pool.submit(timed if phase else slotted, items[at])
        try:
            for fut in futures:
                yield fut.result()
        finally:
            for fut in futures:
                fut.cancel()


def _default_jobs():
    """How many package builds, and then cases, run at once without `-j`.

    One per performance core. Apple silicon reports those as perflevel 0,
    read with `sysctl`; a host without that key has one kind of core and gets
    all of them from `os.cpu_count()`. `SOS_JOBS` overrides the detection; a
    malformed value is refused with exit 2 rather than ignored.
    """
    named = os.environ.get("SOS_JOBS")
    if named:
        if not named.isdigit() or int(named) < 1:
            print(f"{RED}SOS_JOBS must be a whole number, at least 1 "
                  f"(got {named!r}){RESET}", file=sys.stderr)
            sys.exit(2)
        return int(named)
    try:
        probe = subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"],
                               capture_output=True, text=True)
    except OSError:
        probe = None
    if (probe is not None and probe.returncode == 0
            and probe.stdout.strip().isdigit()):
        return max(1, int(probe.stdout.strip()))
    return os.cpu_count() or 1


def _find_clang(arches, scratch=None):
    """Return the first clang that can assemble every target's boot code.

    Plain `clang` is tried before the Homebrew `llvm` ones. macOS's Apple
    clang mis-drives the riscv integrated assembler, so it fails the probe and
    a real LLVM clang is found there instead. `SOS_CLANG`, when set, is tried
    ahead of all of them. The probe compiles each architecture's own `boot.S`,
    because "can target riscv32" and "can target aarch64" are separate
    questions and one harness needs both answered yes. Its object goes in
    each profile's build directory, or in `scratch` when one is given.
    """
    candidates = []
    if os.environ.get("SOS_CLANG"):
        candidates.append(os.environ["SOS_CLANG"])
    candidates += ["clang", "/opt/homebrew/opt/llvm/bin/clang", "/usr/local/opt/llvm/bin/clang"]
    for cand in candidates:
        path = shutil.which(cand) or (cand if os.path.exists(cand) else None)
        if not path:
            continue
        ok = True
        for arch in arches:
            dirs = arch_dirs(arch)
            build = scratch or dirs["build"]
            os.makedirs(build, exist_ok=True)
            # The board's boot.S: a profile that is a variant of an existing
            # board has none of its own.
            probe_src = os.path.join(dirs["hal_board"], "boot.S")
            try:
                _run([path, f"--target={arch['triple']}", *arch["cc_args"],
                      "-nostdlib", "-c", probe_src,
                      "-o", os.path.join(build, "_probe.o")])
            except ToolError:
                ok = False
                break
        if ok:
            return path
    return None


def _probe_tools(arches, scratch=None):
    """Locate every qemu, ld.lld and a clang; print hints and exit on any miss.
    `scratch` is where the clang probe writes (`_find_clang`)."""
    missing = []

    qemus = {}
    for arch in arches:
        found = shutil.which(arch["qemu"])
        if not found:
            missing.append(arch["qemu"])
        qemus[arch["name"]] = found

    lld = shutil.which("ld.lld")
    if not lld:
        missing.append("ld.lld")
    clang = _find_clang(arches, scratch)
    if not clang:
        missing.append("clang")

    if missing:
        print(f"{RED}{BOLD}sos-test: missing host prerequisites{RESET}", file=sys.stderr)
        for tool in missing:
            print(f"  - {tool}: {INSTALL_HINTS[tool]}", file=sys.stderr)
        sys.exit(2)

    return qemus, lld, clang


def _sources_under(path):
    """Every `.saw` file at or under `path`."""
    if os.path.isfile(path):
        return [path]
    found = []
    for root, _dirs, files in os.walk(path):
        for name in sorted(files):
            if name.endswith(".saw"):
                found.append(os.path.join(root, name))
    return found


def _check_arch_free():
    """Fail the run if an architecture name appears in the arch-free kernel.

    The seam is as much a deliverable as the port. A kernel that names its
    architecture still compiles; the leak only shows up on the other target,
    whenever someone next ports, so the check that keeps the seam honest has
    to be mechanical. Comments count: a note that says `mepc` is a note that
    will be wrong on the profile that has no `mepc`.
    """
    bad = []
    for path in ARCH_FREE_DIRS:
        for src in _sources_under(path):
            with open(src, encoding="utf-8") as f:
                for lineno, line in enumerate(f, 1):
                    low = line.lower()
                    for word in ARCH_WORDS:
                        at = low.find(word)
                        while at >= 0:
                            if not _is_english_embedding(low, word, at):
                                rel = os.path.relpath(src, REPO_ROOT)
                                bad.append(f"{rel}:{lineno}: {word!r} in: "
                                           f"{line.strip()}")
                                break
                            at = low.find(word, at + 1)
    if bad:
        print(f"{RED}{BOLD}sos-test: architecture names in the arch-free kernel"
              f"{RESET}", file=sys.stderr)
        for line in bad:
            print(f"  {line}", file=sys.stderr)
        print("  (kcore reaches the machine through `hal` only)",
              file=sys.stderr)
        return False
    return True


def _build_shared(arch, clang):
    """Build one architecture's native objects once; return them as a list.

    A kernel image is that architecture's kernel HAL (boot + trap entry, the
    board sinks, the protection primitive) plus the shared C floor every SOS
    build links: the same `support.c` a root package names in its
    `[sos.<triple>] native`, which holds the arena accessors and the word
    atomics. The runtime seams are Saw and reach the image through
    `--module-path sosrt=` below.
    """
    dirs = arch_dirs(arch)
    build = dirs["build"]
    # Ensure our own output directory rather than relying on the tool probe
    # having made it: a cold tree with `SOS_CLANG` set skips that probe path
    # entirely, and a build step should not depend on a search for its side
    # effects.
    os.makedirs(build, exist_ok=True)
    boot_o = os.path.join(build, "boot.o")
    sink_o = os.path.join(build, "sink.o")
    support_o = os.path.join(build, "support.o")
    _run([clang, f"--target={arch['triple']}", *arch["cc_args"],
          "-nostdlib", "-c", os.path.join(dirs["hal_board"], "boot.S"),
          "-o", boot_o])
    # Any shared assembly this architecture's HAL splits out of its board
    # `boot.S`: the riscv32 trap entry and M -> U transition, which are the
    # ISA's rather than the board's. arm64 brings none.
    asm_objs = []
    for rel in arch["hal_asm"]:
        obj = os.path.join(build, os.path.basename(rel).replace(".S", ".o"))
        _run([clang, f"--target={arch['triple']}", *arch["cc_args"],
              "-nostdlib", "-c", os.path.join(HAL_DIR, rel), "-o", obj])
        asm_objs.append(obj)
    # `sink.c` comes from `hal_native`, which is this board's own directory on
    # arm64 and the shared `riscv32-common` one on riscv32.
    for src, obj in ((os.path.join(dirs["hal_native"], "sink.c"), sink_o),
                     (os.path.join(RT_COMMON_C_DIR, "support.c"), support_o)):
        # -fno-builtin: freestanding C must not be rewritten into calls to
        # memcpy and friends.
        _run([clang, f"--target={arch['triple']}", *arch["cc_args"],
              *arch.get("kernel_c_args", []),
              "-ffreestanding", "-fno-builtin", "-ffunction-sections",
              "-fdata-sections", "-nostdlib", "-O2", "-c", src, "-o", obj])
    return [boot_o, *asm_objs, sink_o, support_o]


def _build_blade(build_dir):
    """Get a Blade to drive: the resolver's, or one built from its sources.

    The SOS root packages are built by Blade, so the harness needs one. A
    resolved binary (`BLADE=…`, or one found on `$PATH`) is used as it is.
    Otherwise the toolchain came with a checkout and Blade is built out of it,
    which keeps a sawlang checkout testing its own package manager rather than
    whatever happens to be installed.
    """
    resolved = tc().blade_binary()
    if resolved:
        return resolved
    blade_bin = os.path.join(build_dir, "blade")
    _run(tc().sawc() +
         [os.path.join(tc().blade_package_dir(), "src", "main.saw"),
          "-o", blade_bin,
          "--module-path", "blade=" + os.path.join(tc().blade_package_dir(), "src"),
          "--module-path", tc().module_path_arg("toml"),
          "--module-path", tc().module_path_arg("semver"),
          "--module-path", tc().module_path_arg("sha256"),
          "--module-path", tc().module_path_arg("imgformat")])
    return blade_bin


# The variables a build input may take Wi-Fi credentials from
# (`sosimage.envinput`). The gate builds stubs and never reads them: once
# `main` has made this run the gate (`_GATE`), `_environ` leaves them out of
# every environment a builder or Blade is started with, the product phase's
# included. A product's own `tools/product.py` run, which uses this file as a
# library and never calls `main`, keeps them, since its images are the ones
# that are meant to carry credentials.
WIFI_VARIABLES = ("SAWOS_WIFI_SSID", "SAWOS_WIFI_PASSPHRASE")
_GATE = False


def _scrub(env):
    """`env` less the Wi-Fi variables, when this run is the gate."""
    if _GATE:
        return {k: v for k, v in env.items() if k not in WIFI_VARIABLES}
    return env


# The store of what this run's builds made (`tools/buildstore.py`), or None: a
# run that builds an image to be flashed, and one started with
# `SOS_BUILD_STORE=off`, keep nothing and build every process and kernel where
# it is asked for.
_STORE = None


def _start_store():
    """Make this run's build store, which lasts as long as the run does. From
    here a profile names the store's programs as its Blade and its sawc."""
    global _STORE
    asked = os.environ.pop(buildstore.STORE_ENV, None)
    if asked not in (None, "", "on", "off"):
        print(f"{RED}{buildstore.STORE_ENV} must be `on` or `off` "
              f"(got {asked!r}){RESET}", file=sys.stderr)
        sys.exit(2)
    if asked == "off":
        return
    _STORE = buildstore.make_store(os.path.join(REPO_ROOT, ".build", "store"))
    atexit.register(shutil.rmtree, _STORE, ignore_errors=True)


def _apart(env):
    """`env` without the build store and without Blade's own store of objects
    (`BLADE_STORE_DIR`): a build in it is made from nothing by the tools
    themselves, and nothing of it is kept."""
    return {**{k: v for k, v in env.items() if k != buildstore.STORE_ENV},
            buildstore.BLADE_STORE_ENV: "off"}


# Where Blade keeps the objects it compiles (`BLADE_CACHE_DIR`), unless the
# environment names a directory: one for all of the user's sawos checkouts, a
# product's own runs of `tools/product.py` among them. Blade's own default is
# every build's of the machine's user, and a build drops entries by its own
# bound, so a Blade run elsewhere at a lower one would empty it.
BLADE_STORE_DIR = os.path.join("~", ".cache", "sawos-blade")

# How many entries of each kind Blade's store of objects keeps
# (`BLADE_CACHE_ENTRIES`), unless the environment says. Blade drops the half no
# build has used for longest when the other half is full, so half of this has
# to hold the Saw objects of two whole gates: one of a change that reaches every
# process makes them all anew, and the next gate, without that change, takes the
# ones of the gate before it. A gate makes one for each process build the
# summary counts as `compiled` when Blade's store is empty.
BLADE_STORE_ENTRIES = "16384"


def _environ(base=None):
    """The environment a build tool of this run is started with: this
    process's (or `base`, when a probe holds variables this process does not),
    less the Wi-Fi variables when this run is the gate, and with the run's
    build store, and Blade's store of objects where the runner keeps it, with
    room for what a gate builds."""
    env = _scrub(dict(os.environ if base is None else base))
    env.setdefault("BLADE_CACHE_DIR", os.path.expanduser(BLADE_STORE_DIR))
    env.setdefault("BLADE_CACHE_ENTRIES", BLADE_STORE_ENTRIES)
    if _STORE is not None:
        env[buildstore.STORE_ENV] = _STORE
    return env


def _hold_blade_dir(cmd, env):
    """Refuse the command `cmd`, a Blade or an image builder, which starts
    one, in an environment `env` (None for this process's) that names no
    directory for Blade's store: Blade would use the one every build of the
    machine's user shares. An environment made by `_environ` names one."""
    if os.path.basename(cmd[0]) in ("blade", "sosimage") and not (
            os.environ if env is None else env).get("BLADE_CACHE_DIR"):
        raise ToolError(f"{' '.join(cmd[:2])} was to run with no "
                        "BLADE_CACHE_DIR, on the store of objects every Blade "
                        "of the machine shares")


def _check_blade_dir():
    """Hold where the runner's builds keep Blade's objects: in
    `BLADE_STORE_DIR`, or where the environment says, in every environment
    made for a build, and never in Blade's own default, which each way a
    command is started refuses (`_hold_blade_dir`) before it starts it."""
    named = os.environ.get("BLADE_CACHE_DIR")
    want = named or os.path.expanduser(BLADE_STORE_DIR)
    for env in (_environ(), _blade_env("clang"), _apart(_environ())):
        if env.get("BLADE_CACHE_DIR") != want:
            raise ToolError("a build's environment keeps Blade's objects in "
                            f"{env.get('BLADE_CACHE_DIR')}, not {want}")
    without = {k: v for k, v in _environ().items() if k != "BLADE_CACHE_DIR"}
    # Neither program is there to be started.
    with tempfile.TemporaryDirectory() as gone:
        blade, builder = (os.path.join(gone, name)
                          for name in ("blade", "sosimage"))
        for what, start in (
                ("Blade", lambda: _run([blade, "build"], env=without)),
                ("a hosted test",
                 lambda: _run_no_stdin([blade, "test"], env=without)),
                ("the image builder",
                 lambda: _run_sosimage(builder, ["build"], without))):
            try:
                start()
            except ToolError as e:
                if "no BLADE_CACHE_DIR" in str(e):
                    continue
                raise
            except FileNotFoundError:
                pass
            raise ToolError(f"{what} was started on the store of objects "
                            "every Blade of the machine shares")


def _blade_env(clang, lld=None):
    env = _environ()
    # Blade refuses an -O in SAWC: a process's level is the image builder's
    # `--optimize` (package.saw's `build_process`).
    env["SAWC"] = tc().sawc_env_value()
    # macOS's Apple clang mis-drives the riscv integrated assembler; hand Blade
    # the same clang this harness probed for.
    env["SOS_CLANG"] = clang
    # A board whose images only its vendor's linker can link (the ESP32-S3's
    # Xtensa objects) names that linker; Blade's default is `ld.lld` on PATH.
    if lld is not None:
        env["SOS_LD"] = lld
    return env


def _blade_env_under(clang, cases):
    """`_blade_env`, made while this process's own environment holds the
    variables the cases' `ambient_env` name: a case that states it checks
    that the gate leaves them out of every build (`_scrub`), as it would were
    the runner started with them set. They are put back as they were once the
    environment is made."""
    ambient = {}
    for case in cases:
        ambient.update(case.get("ambient_env", {}))
    saved = {k: os.environ.get(k) for k in ambient}
    os.environ.update(ambient)
    try:
        return _blade_env(clang)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _stitch_root_image(image, arch, clang, name):
    """Assemble the `.incbin` stub that pulls `image` into `.payload`.

    The stub names `root.sosimg` and is assembled with `-I` pointing at a
    directory holding one, so one committed stub stitches whichever root image
    the case asked for.

    The staging directory is per case, which makes this step safe to run
    concurrently. `kernel/rootimg.S` is committed and names a fixed filename,
    so the case cannot be distinguished by the file's name the way every other
    artifact here is (`<case>.o`, `<case>.elf`, `<case>.regions.S`); it has to
    be distinguished by the directory the `-I` points at. Staged into one
    shared build directory, two cases running at once would each copy their
    own root image over `root.sosimg` and one of them would boot the other's
    image: a wrong-but-plausible transcript, which is the worst failure a test
    harness can have.
    """
    dirs = arch_dirs(arch)
    stage = os.path.join(dirs["build"], f"{name}.rootimg")
    os.makedirs(stage, exist_ok=True)
    staged = os.path.join(stage, "root.sosimg")
    shutil.copyfile(image, staged)
    stub_o = os.path.join(dirs["build"], f"{name}.rootimg.o")
    _run([clang, f"--target={arch['triple']}", *arch["cc_args"],
          "-nostdlib", "-I", stage, "-c",
          os.path.join(KERNEL_DIR, "rootimg.S"), "-o", stub_o])
    return stub_o


def _emit_word64(lines, arch, expr):
    """Emit one 64-bit little-endian field, however wide `.word` is here.

    The region table's fields are 64-bit on every profile, so both kernels read
    one layout. A 32-bit assembler has no 8-byte relocation to point at a
    symbol with, so a 32-bit target writes the low half and a zero high half,
    which is the same bytes little-endian. A 64-bit one writes the field.
    """
    if arch["hex_width"] == 8:
        lines.append(f"    .4byte {expr}")
        lines.append("    .4byte 0")
    else:
        lines.append(f"    .8byte {expr}")


def _emit_row(lines, arch, base_expr, len_expr, kind):
    """Emit one region row: {base u64, len u64, kind u8, 7 reserved}.

    24 bytes, which keeps the next row 8-aligned without a `.balign` the
    kernel's overlay would have to know about.
    """
    _emit_word64(lines, arch, base_expr)
    _emit_word64(lines, arch, len_expr)
    lines.append(f"    .byte  {kind}")
    lines.append("    .byte  0, 0, 0, 0, 0, 0, 0")


def _region_table_section(arch, rows, flags):
    """The `.regions` section, header and rows, as assembler lines.

    The one place the header is written, for every board's stitcher: magic,
    version, row count and the boot flags byte (`boot_flags`). `rows` are
    (comment, base-expression, length-expression, kind), as `_region_rows`
    makes them.
    """
    lines = [
        "    .section .regions, \"a\", @progbits",
        "    .balign 8",
        f"    .4byte {REGION_TABLE_MAGIC:#010x}",
        f"    .2byte {REGION_TABLE_VERSION}",
        f"    .byte  {len(rows)}",
        f"    .byte  {flags}",
    ]
    for i, (what, base_expr, len_expr, kind) in enumerate(rows):
        lines.append(f"    /* row {i}: {what} */")
        _emit_row(lines, arch, base_expr, len_expr, kind)
    return lines


def _region_row_specs(case, arch):
    """Which rows this case's table carries, in order: the whole contract.

    Row order is the contract, and it is stated here because it is stated
    nowhere else. Root's config reads it as tags:

        every blob row       one per child, in the order the case lists them
        every destination    one per child, same order
        the RAM pool         if the case asks for one
        the device window    if the case asks for one

    Blobs and destinations come first so that a child's tags stay put whatever
    else the case asks for (tag 0 is child 0's image, tag N is child 0's RAM),
    and the pool and device rows append rather than insert. A case that wants
    only a pool gets tag 0 for it; that is not a special case, it is the same
    rule with no children in front.

    Each row is a dict in the image description's row shape
    (`tools/sosimage/src/image.saw`): a `what` comment, a `kind` (`ram`,
    `device` or `pool`), and either the `blob` index of the child whose image
    it covers or a numeric `base` and `len`. A blob row's base and length are
    the linker's: that is what makes it work at all, since the address is
    whatever `ld.lld` decides.

    The kind column types each row by its role (spec §12). A blob and a
    destination are allocations (`Ram`), because `process_create` takes
    allocations and a launcher cannot allocate a blob out of a pool without
    its length, which is a linker expression here. The pool row is a pool. A
    case that allocates out of a child's blob names that child in
    `pool_blobs`, and its blob row is typed as a pool instead; what it
    allocates there reads zero, so a case that runs a child from an allocation
    in RAM keeps the blob a `Ram` row, names the child in `page_blobs` (the
    blob is placed on a page and padded to one, which is what a root maps to
    copy the image out) and asks for the RAM pool. A case that
    allocates a child's destination, and memory beside it, out of the
    child's own region names that child in `pool_destinations`, and its
    destination row is typed as a pool: that is how a case with two children
    has pools, since the RAM pool row would name the second child's region.
    """
    children = range(_child_count(case))
    # Two children and a pool cannot coexist, and the refusal is here rather
    # than in a comment because the collision is silent otherwise. The pool
    # base is one region above the one child region above root, so with two
    # children the second one's destination is the pool's window, and the
    # table would publish two rows naming the same bytes under two kinds.
    # Widening the layout is a decision for this file to make out loud.
    if len(children) > 1 and (case.get("pool") or case.get("heap_pools")):
        raise ToolError(
            f"case {case['name']!r}: a case with two children cannot also ask "
            f"for a pool — the second child's destination region and the pool "
            f"share a base (`_process_placement`)")
    if case.get("pool") and case.get("heap_pools"):
        raise ToolError(f"case {case['name']!r}: `heap_pools` cuts the pool "
                        "window into rows of its own, so it cannot also ask "
                        "for the whole window as `pool`")
    page_blobs = case.get("page_blobs", ())
    for i in page_blobs:
        if i not in children:
            raise ToolError(f"case {case['name']!r}: `page_blobs` names child "
                            f"{i}, which the case does not have")
    pool_blobs = case.get("pool_blobs", ())
    for i in pool_blobs:
        if i not in children:
            raise ToolError(f"case {case['name']!r}: `pool_blobs` names child "
                            f"{i}, which the case does not have")
    rows = []
    for i, _pkg in enumerate(children):
        if i in pool_blobs:
            rows.append({"what": f"child {i}'s image blob, as a POOL "
                                 "(linker-resolved)",
                         "kind": "pool", "blob": i})
        elif i in page_blobs:
            rows.append({"what": f"child {i}'s image blob, on a page "
                                 "(linker-resolved)",
                         "kind": "ram", "blob": i, "page": True})
        else:
            rows.append({"what": f"child {i}'s image blob (linker-resolved)",
                         "kind": "ram", "blob": i})
    pool_destinations = case.get("pool_destinations", ())
    for i in pool_destinations:
        if i not in children:
            raise ToolError(f"case {case['name']!r}: `pool_destinations` names "
                            f"child {i}, which the case does not have")
    # A case whose images the builder placed (`FROM_FILES`) publishes the
    # regions it placed them in.
    placed = case.get("_destinations", {}).get(arch["name"])
    region_len = _child_region_len(arch)
    # A hand-assembled child's destination is `asm_child_region_base`'s on a
    # board that names one: it is linked for no region, so it can be put in
    # RAM the board's Blade-built processes are not placed in.
    child_base = arch["child_region_base"]
    if case.get("child_asm"):
        child_base = arch.get("asm_child_region_base", child_base)
    for i, _pkg in enumerate(children):
        base = child_base + i * region_len
        length = region_len
        if placed is not None:
            base, length = placed[i]
        if i in pool_destinations:
            rows.append({"what": f"child {i}'s destination RAM, as a POOL",
                         "kind": "pool", "base": base, "len": length})
        else:
            rows.append({"what": f"child {i}'s destination RAM",
                         "kind": "ram", "base": base, "len": length})
    if case.get("pool"):
        # `pool_skew` moves the pool row's base that many bytes up, off the
        # grain, and shortens it to keep its top. `pool_short_top` shortens
        # it by that many bytes at its top, so the top is off the grain too.
        # `pool_bytes` makes the row exactly that many bytes long, from where
        # `pool_skew` puts its base, longer than the arch's own pool as well
        # as shorter. They write the only rows the build puts off the grain,
        # for the cases that show the kernel trims a pool to whole grains.
        skew = case.get("pool_skew", 0)
        short_top = case.get("pool_short_top", 0)
        if "pool_bytes" in case:
            short_top = arch["pool_len"] - skew - case["pool_bytes"]
        # `off_grain_destinations` gives the pool window's top half to two
        # allocations off the grain, after the pool row, so the pool is the
        # bottom half.
        if case.get("off_grain_destinations"):
            short_top += OFF_GRAIN_SPAN
        rows.append({"what": "the RAM POOL — free memory above every child "
                             "region",
                     "kind": "pool", "base": arch["pool_base"] + skew,
                     "len": arch["pool_len"] - skew - short_top})
        if case.get("off_grain_destinations"):
            # A row whose base is on the grain and whose length is three
            # bytes short of whole grains (a byte past the last whole
            # four-byte grain, and off a page's), then one whose base is a
            # byte past the grain and whose length is whole grains
            # (`tests/dest-grain`).
            base = arch["pool_base"] + arch["pool_len"] - OFF_GRAIN_SPAN
            rows.append({"what": "an allocation whose length is off the grain",
                         "kind": "ram", "base": base,
                         "len": OFF_GRAIN_SPAN // 2 - 3})
            rows.append({"what": "an allocation whose base is off the grain",
                         "kind": "ram",
                         "base": base + OFF_GRAIN_SPAN // 2 + 1,
                         "len": OFF_GRAIN_SPAN // 2 - 0x1000})
    if case.get("wrapping_region"):
        # A row on the grain whose length runs past the end of the address
        # space: the longest whole-grain length the word holds, from a base
        # that is ordinary RAM.
        # A 64-bit word has none: a length is a signed integer in the
        # description.
        if arch["name"] != "arm64":
            rows.append({"what": "an allocation whose length runs off the "
                                 "end of the address space",
                         "kind": "ram", "base": arch["pool_base"],
                         "len": (1 << 32) - 0x1000})
    if case.get("pool_head"):
        # The pool's first bytes a second time, as an allocation of exactly
        # that many: one shorter than the pool makes on a board whose grain is
        # a page. What the pool's first allocation holds, it holds.
        rows.append({"what": "the pool's first bytes, as an allocation",
                     "kind": "ram", "base": arch["pool_base"],
                     "len": case["pool_head"]})
    if case.get("empty_region"):
        # A row of no bytes whose base is ordinary RAM, so only its length
        # says it is empty.
        rows.append({"what": "an allocation of no bytes",
                     "kind": "ram", "base": arch["pool_base"], "len": 0})
    # `heap_pools`: a pool row per length, cut in order from the pool
    # window's base, for a launcher to give a child as its heaps' pools.
    # `MIN_GROWTH` names one growth of a heap at the board's grain.
    base = arch["pool_base"]
    for i, length in enumerate(case.get("heap_pools", ())):
        if length == MIN_GROWTH:
            length = max(HEAP_MIN_GROWTH, arch["prot_grain"])
        if length == GROW_POOL:
            length = max(0x2000, (COREKIT_GROWTHS + 1)
                         * max(COREKIT_STEP, arch["prot_grain"]))
        if base + length > arch["pool_base"] + arch["pool_len"]:
            raise ToolError(f"case {case['name']!r}: its heap pools pass the "
                            f"end of the {arch['name']} pool window")
        rows.append({"what": f"heap pool {i}", "kind": "pool", "base": base,
                     "len": length})
        base += length
    if case.get("device"):
        rows.append({"what": "the DEVICE window — the console UART's register "
                             "page",
                     "kind": "device", "base": arch["device_base"],
                     "len": arch["device_len"]})
    # `odd_regions`: a row for each kind over what the board cannot give a
    # process: an allocation over the console UART's registers, which are no
    # RAM, and a window a page and a half long, which is neither a power of two
    # nor whole pages.
    if case.get("odd_regions"):
        rows.append({"what": "an allocation over no RAM", "kind": "ram",
                     "base": arch["device_base"], "len": arch["device_len"]})
        rows.append({"what": "a window of no shape the hardware grants",
                     "kind": "device", "base": arch["device_base"],
                     "len": 0x1800})
    # `devices`: a row per device the case names, in its order, as the
    # board states it (`_resolve_case`).
    if case.get("devices"):
        for device, base, length in case["_device_rows"][arch["name"]]:
            rows.append({"what": f"the {device} window", "kind": "device",
                         "base": base, "len": length})
    # `spare_rows`: that many rows of no bytes after the others, each a
    # handle in root's table, so a case can bring root's table to its edge
    # at a step of its choosing.
    for i in range(case.get("spare_rows", 0)):
        rows.append({"what": f"spare row {i}", "kind": "ram", "base": 0,
                     "len": 0})
    return rows


# A row spec's kind as the Python path's table writer spells it.
_REGION_KIND_VALUES = {"ram": REGION_KIND_RAM, "device": REGION_KIND_DEVICE,
                       "pool": REGION_KIND_POOL}


def _region_rows(case, arch):
    """`_region_row_specs` as (comment, base-expression, length-expression,
    kind), for `_region_table_section`. A blob row's base and length are
    linker expressions over the child section's own symbols. A hand-assembled
    child is another object, and an assembler that cannot subtract two symbols
    it does not define (Xtensa's) needs its length as a symbol of its own,
    which the child's file defines."""
    rows = []
    for spec in _region_row_specs(case, arch):
        kind = _REGION_KIND_VALUES[spec["kind"]]
        if "blob" in spec:
            i = spec["blob"]
            length = (f"_sos_child{i}_len" if case.get("child_asm") else
                      f"_sos_child{i}_end - _sos_child{i}_start")
            rows.append((spec["what"], f"_sos_child{i}_start", length, kind))
        else:
            rows.append((spec["what"], f"{spec['base']:#x}",
                         f"{spec['len']:#x}", kind))
    return rows


def _stitch_regions(case, arch, clang):
    """Append this case's child images and emit the boot region table.

    The stitcher appends each child sosimg as it is (no flattening, no
    absolute placement, the blob lands wherever the linker puts it) and
    records offsets and lengths in a table. The kernel mints one object per row
    and interprets nothing; root's config says which ordinal is which.

    It emits rows for three roles: a case asks for `children`, a `pool`, a
    `device` window, or any combination, and `_region_rows` above is the order
    they land in. The kind column is what the kernel reads (a Ram row mints a
    Memory, a Pool row a Pool, a Device row an IoMemory) and it is the only
    thing in a row the kernel interprets at all.

    The stub is generated rather than committed, which is what buys the
    linker-resolved bases: a blob row names the child section's own symbols,
    so `ld.lld` fills in the address when it places the section and nothing
    here computes one. A committed stub would have had to be per-case anyway
    (the number of children is a property of the case), so generating it
    costs a file nobody has to keep in step and removes the one thing that
    could have gone wrong.
    """
    dirs = arch_dirs(arch)
    os.makedirs(dirs["build"], exist_ok=True)
    name = case["name"]
    children = case.get("children", ())

    lines = [
        "/* GENERATED by tools/sos_runner.py */",
        "",
    ]
    # A case with no children links no `.childimg` section at all, which is what
    # keeps a pool-only or device-only case from carrying an empty one. On a
    # board with flash slots each child is a section of its own,
    # `.childimg.<i>`, which the kernel's script places at slot i.
    slotted = "slots" in arch
    if children and not slotted:
        lines += [
            "    .section .childimg, \"a\", @progbits",
            "    .balign 16",
        ]
    if children:
        for i, _pkg in enumerate(children):
            if slotted:
                lines += [f"    .section .childimg.{i}, \"a\", @progbits",
                          "    .balign 16"]
            staged = os.path.join(dirs["build"], f"{name}.child{i}.sosimg")
            shutil.copyfile(case["_child_images"][arch["name"]][i], staged)
            # A pool row's base is on the protection grain (spec §12), and its
            # length is padded to it, so the pool's longest run is the whole
            # blob: a page is a multiple of every profile's grain.
            pool_blob = (i in case.get("pool_blobs", ())
                         or i in case.get("page_blobs", ()))
            # A blob typed as a pool is memory the kernel writes, so on arm64,
            # where the linear map holds `.images` read-only, it is a
            # writable section the script places after it.
            writable = (arch["name"].startswith("arm64")
                        and i in case.get("pool_blobs", ()))
            if writable:
                lines.append("    .section .childimg.data, \"aw\", @progbits")
            if pool_blob:
                lines.append("    .balign 4096")
            lines += [
                f"_sos_child{i}_start:",
                f"    .incbin \"{os.path.basename(staged)}\"",
            ]
            if pool_blob:
                lines.append("    .balign 4096")
            lines += [
                f"_sos_child{i}_end:",
                "    .balign 16",
            ]
            if writable:
                lines.append("    .section .childimg, \"a\", @progbits")
    lines.append("")
    lines += _region_table_section(arch, _region_rows(case, arch),
                                   boot_flags(case))
    lines.append("")

    stub_s = os.path.join(dirs["build"], f"{name}.regions.S")
    with open(stub_s, "w") as f:
        f.write("\n".join(lines))
    stub_o = os.path.join(dirs["build"], f"{name}.regions.o")
    _run([clang, f"--target={arch['triple']}", *arch["cc_args"],
          "-nostdlib", "-I", dirs["build"], "-c", stub_s, "-o", stub_o])
    return stub_o


def _stagger_offset(arch, index):
    """The bytes process `index` (root 0, child i `i + 1`) is moved up in its
    flash slot on a board that states `[cache.icache]`, 0 on any other: `index`
    times a way's lines over `TEST_PROCESSES`, in lines
    (`tools/sosimage/src/layout.saw`'s `stagger_offset`)."""
    import tomllib

    with open(os.path.join(HAL_DIR, arch["name"], "board.toml"), "rb") as f:
        cache = tomllib.load(f).get("cache", {}).get("icache")
    if cache is None:
        return 0
    way_lines = cache["len"] // cache["ways"] // cache["line"]
    k = way_lines // TEST_PROCESSES
    return index * k * cache["line"]


def _write_image_slots(arch, children, staging):
    """Write the two files a slotted board's kernel script INCLUDEs for an
    image with `children` children into `staging`, as the image builder does
    (`tools/sosimage/src/layout.saw`'s `image_slots`): root's slot and
    `DROM_FLASH`, the end of the slot range, then a section per child at its
    slot. Returns `staging`, the directory the linker is told to look in."""
    first, total = arch["slots"]
    if children * TEST_SLOT_LEN > total:
        raise ToolError(f"the image has {children} processes besides root, "
                        f"and the board's slot range is {total:#x} bytes of "
                        f"{TEST_SLOT_LEN:#x}-byte test slots")
    slot_len = TEST_SLOT_LEN
    root_base, root_len = arch["root_slot"]
    os.makedirs(staging, exist_ok=True)
    with open(os.path.join(staging, "image_slots.ld"), "w") as f:
        f.write("/* GENERATED by tools/sos_runner.py */\n"
                f"ROOT_IMAGE_SLOT = {root_base:#x};\n"
                f"ROOT_IMAGE_SLOT_LEN = {root_len:#x};\n"
                f"DROM_FLASH = {first + total:#x};\n")
    with open(os.path.join(staging, "image_slot_sections.ld"), "w") as f:
        f.write("/* GENERATED by tools/sos_runner.py */\n")
        for i in range(children):
            skip = _stagger_offset(arch, i + 1)
            base = first + i * slot_len + skip
            f.write(f"    .childimg{i} (FLASH_DBUS + {base:#x}) : "
                    f"AT(FLASH_IBUS + {base:#x}) {{\n"
                    f"        KEEP(*(.childimg.{i}))\n"
                    "    }\n"
                    f"    ASSERT(SIZEOF(.childimg{i}) <= {slot_len - skip:#x}, "
                    f"\"image_slot_sections.ld: child {i}'s image does not "
                    "fit its slot\")\n")
    return staging


def _write_hot_pieces(builder, hal, value, staging, objects):
    """Write the hot path's script pieces for the board in `hal/<hal>` at the
    `hot` key `value` (None for the board's default) into `staging`, with the
    image builder, sized from the `objects` the kernel is linked from."""
    _run_sosimage(builder, ["hot", os.path.join(HAL_DIR, hal, "board.toml"),
                            value or "", staging, *objects])


def _hot_lines(printed):
    """The hot path's regions in what the image builder printed, a
    (name, bytes used, bytes the region has, DRAM left or None) for each."""
    regions = []
    for found in re.finditer(r"^hot (\w+) used=(\d+) window=(\d+)"
                             r"(?: dram_left=(\d+))?$", printed, re.M):
        left = found.group(4)
        regions.append((found.group(1), int(found.group(2)),
                        int(found.group(3)),
                        None if left is None else int(left)))
    return regions


def _cache_lines(printed):
    """The instruction cache's lines in what the image builder printed, as it
    printed them (`cache icache gather=G max_set_lines=M ways=W`)."""
    return re.findall(r"^cache .*$", printed, re.M)


def _board_hot_default(hal):
    """The `hot` key's value `hal/<hal>/board.toml` gives an image that
    states none (`[hot] default`)."""
    import tomllib

    with open(os.path.join(HAL_DIR, hal, "board.toml"), "rb") as f:
        return tomllib.load(f)["hot"]["default"]


def _check_drom(elf, name, arch):
    """Refuse an S3 image whose `.drom`, the kernel's read-only data, is not
    at the end of the board's slot range in the flash data window: it lies
    there whatever the image's process count (`hal/xtensa-esp32s3/board.toml`),
    so no image's read-only data moves with how many slots it uses."""
    import struct
    with open(elf, "rb") as f:
        data = f.read()
    shoff, = struct.unpack_from("<I", data, 32)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 46)
    names_at, = struct.unpack_from("<I", data, shoff + shentsize * shstrndx + 16)
    first, total = arch["slots"]
    want = arch["flash_dbus"] + first + total
    for i in range(shnum):
        sh = shoff + shentsize * i
        name_off, = struct.unpack_from("<I", data, sh)
        end = data.index(b"\0", names_at + name_off)
        if data[names_at + name_off:end] != b".drom":
            continue
        addr, = struct.unpack_from("<I", data, sh + 12)
        if addr != want:
            raise ToolError(f"{name}: the kernel's read-only data is at "
                            f"{addr:#x}, and the end of the board's slot range "
                            f"is {want:#x}")
        return
    raise ToolError(f"{name}: the linked image has no `.drom`")


def _child_asm_obj(case, arch, clang):
    """Assemble a case's hand-written child image, from this architecture's
    test directory. It is its own `.childimg` and defines the symbols the
    region table's blob row names (`_child_count`)."""
    dirs = arch_dirs(arch)
    src = os.path.join(dirs["tests"], case["child_asm"])
    obj = os.path.join(dirs["build"], f"{case['name']}.child0.o")
    # The two flash windows are given to the source as the image builder gives
    # them to a payload it assembles.
    windows = []
    if "flash_ibus" in arch:
        windows = [f"-DSOS_FLASH_IBUS={arch['flash_ibus']}",
                   f"-DSOS_FLASH_DBUS={arch['flash_dbus']}"]
    _run([clang, f"--target={arch['triple']}", *arch["cc_args"], *windows,
          "-nostdlib", "-c", src, "-o", obj])
    return obj


def _build_elf(case, arch, shared_objs, lld, clang):
    """Compile + link one test case for one architecture; return its ELF path.

    A case may name an extra `.S` payload, taken from this architecture's test
    directory, which lands in the `.payload` section the HAL's linker script
    bounds: raw user-mode code or a hand-assembled sosimg fixture. A root
    image arrives through `root_pkg` and `kernel/rootimg.S`'s `.incbin`.
    """
    _builder_only(case)
    dirs = arch_dirs(arch)
    os.makedirs(dirs["build"], exist_ok=True)
    name = case["name"]
    obj = os.path.join(dirs["build"], f"{name}.o")
    elf = os.path.join(dirs["build"], f"{name}.elf")
    # `--no-hidden-alloc` rides along on every kernel build. The kernel logs
    # through the alloc-free formatting path, so this costs nothing and is what
    # keeps it that way: an interpolated log line or an escaping closure added
    # later fails the gate instead of quietly reaching for an allocator the
    # kernel may not have.
    #
    # `--runtime-provider` says this compile implements the frozen `__saw_rt_*`
    # seams rather than merely calling them. It has to be here rather than in a
    # manifest because a kernel image is not a Blade package: `sosrt` carries
    # the seam bodies and rides in on --module-path, so this is the compile that
    # defines them. Without it the `@export`s are refused by name; with it every
    # signature is checked against sawlang's runtime/ABI.md.
    #
    # A freestanding Saw build asks for -Oz unless its board's
    # `kernel-optimize` is speed: size is the scarce resource on most
    # targets, and one configuration keeps one baseline. The C objects keep
    # their own -O2; blade-built packages get the same size level from the
    # builder's `--optimize size`.
    level = "-O2" if arch.get("kernel_optimize") == "speed" else "-Oz"
    cmd = tc().sawc() + [case["src"], "-o", obj, level,
                         "--freestanding", "--no-hidden-alloc",
                         "--runtime-provider", "--target", arch["triple"]]
    if arch["features"]:
        cmd += ["--target-features", arch["features"]]
    cmd += ["--module-path", CORE_MODULE,
            "--module-path", f"hal={dirs['hal_kernel']}",
            "--module-path", tc().module_path_arg("imgformat"),
            "--module-path", SOSRT_MODULE,
            "--module-path", SOSABI_MODULE,
            "--module-path", SOSSTATSPAGE_MODULE,
            "--module-path", _kstats_module()]
    # A riscv32 board's `hal` module re-exports the shared `rv32core`, so that
    # module has to be on the path beside it. arm64 brings none and this adds
    # nothing there.
    for extra in arch["hal_modules"]:
        cmd += ["--module-path", extra]
    _run(cmd)

    objs = list(shared_objs) + [obj]
    if case.get("asm"):
        payload_src = os.path.join(dirs["tests"], case["asm"])
        payload_o = os.path.join(dirs["build"], f"{name}.payload.o")
        _run([clang, f"--target={arch['triple']}", *arch["cc_args"],
              "-nostdlib", "-c", payload_src, "-o", payload_o])
        objs.append(payload_o)
    if case.get("child_asm"):
        objs.append(_child_asm_obj(case, arch, clang))
    if case.get("root_pkg"):
        objs.append(_stitch_root_image(case["_root_image"][arch["name"]], arch,
                                       clang, name))
    # The child images and the boot region table that names them, the RAM pool
    # and the device window, and the boot flags in its header. A case that
    # needs none of them (it asks for no rows and wants the tick) links no
    # `.regions` section, so `_region_table_start` and `_region_table_end` come
    # out equal and the kernel sees zero regions and the default flags.
    if needs_region_table(case):
        objs.append(_stitch_regions(case, arch, clang))

    # The board's linker script, for `boot.S`'s reason: the memory map, the
    # payload section and the region table are the board's, and a protection
    # profile moves none of them.
    _run([lld, "-T", os.path.join(dirs["hal_board"], "virt.ld"), "--gc-sections",
          "-o", elf, *objs])
    if arch.get("kernel_fp_free"):
        _check_kernel_fp_free(elf, clang)
    return elf


# The kernel's own FP/SIMD instructions are exactly these two routines: the
# user-state save and load that run at a thread switch (`boot.S`). Anything else
# that touches a vector or floating-point register would clobber a user thread's
# state at a trap, where nothing saves it.
FP_ALLOWED_SYMBOLS = ("sos_fp_save", "sos_fp_load")

# A scalar, vector or SIMD register operand (`v0.16b`, `q3`, `d31`, `s0`, `h1`,
# `b2`), or the floating-point control registers. Registers are matched as whole
# tokens after the symbol annotation and comments are stripped, so a hex address
# or a symbol name cannot match.
_FP_REGISTER = re.compile(r"(?<![\w.])(?:[vqdshb](?:[12]?[0-9]|3[01])(?![\w])"
                          r"|fpcr|fpsr)", re.IGNORECASE)
_DISASM_SECTION = re.compile(r"^Disassembly of section (\S+):")
_DISASM_SYMBOL = re.compile(r"^[0-9a-f]+ <([^>]+)>:")
_DISASM_INSN = re.compile(r"^\s*[0-9a-f]+:\s*(\S+)\s*(.*)$")
# What objdump prints for a literal pool or other data in a text section: the
# raw bytes come first, then a directive. Not instructions, and its bytes
# (`b0`, `d1`) would read as register names.
_DISASM_DATA = re.compile(r"^\s*[0-9a-f]+:\s*(?:[0-9a-f]{2}\s+)*\.(?:word|long|quad|xword|hword|short|byte)\b")


def _fp_instructions(disassembly):
    """Yield (symbol, line) for each FP/SIMD instruction in kernel text.

    Only `.text*` sections are read: the root image and the child images ride
    in `.payload` and `.regions`, which are user code the kernel never runs.
    """
    section, symbol = None, None
    for line in disassembly.splitlines():
        m = _DISASM_SECTION.match(line)
        if m:
            section, symbol = m.group(1), None
            continue
        if section is None or not section.startswith(".text"):
            continue
        m = _DISASM_SYMBOL.match(line)
        if m:
            symbol = m.group(1)
            continue
        if _DISASM_DATA.match(line):
            continue
        m = _DISASM_INSN.match(line)
        if not m:
            continue
        operands = re.sub(r"<[^>]*>|//.*|#\S+", "", m.group(2))
        if _FP_REGISTER.search(operands):
            yield symbol, line.strip()


def _disassemble(elf, clang, what, raw=False, mcpu=None):
    """`elf`'s disassembly, by the llvm-objdump that goes with `clang`, with
    each instruction's bytes when `raw` is true and for the CPU `mcpu` when
    one is named; `what` names the check that needs it, for the refusal when
    there is none."""
    # Where `_find_clang` looks for an LLVM, in the same order: beside the
    # clang in use, on PATH, then the Homebrew prefixes (Apple's clang ships
    # without one).
    objdump = None
    for cand in (os.path.join(os.path.dirname(clang), "llvm-objdump"),
                 "llvm-objdump",
                 "/opt/homebrew/opt/llvm/bin/llvm-objdump",
                 "/usr/local/opt/llvm/bin/llvm-objdump"):
        objdump = shutil.which(cand) or (cand if os.path.exists(cand) else None)
        if objdump:
            break
    if not objdump:
        raise ToolError(f"{what} needs llvm-objdump (next to clang, on PATH, "
                        "or in the Homebrew llvm)")
    shown = [] if raw else ["--no-show-raw-insn"]
    cpu = [f"--mcpu={mcpu}"] if mcpu else []
    result = subprocess.run([objdump, "-d", *shown, *cpu, elf],
                            capture_output=True, text=True)
    if result.returncode != 0 and raw:
        # esp-clang's llvm-objdump crashes printing the raw bytes of a long
        # run it cannot decode, as a literal pool that begins with an
        # undecodable word is. The same disassembly without the bytes is
        # read, and each line's bytes are taken from the image.
        plain = subprocess.run([objdump, "-d", "--no-show-raw-insn", *cpu,
                                elf], capture_output=True, text=True)
        if plain.returncode == 0:
            return _with_raw_bytes(plain.stdout, elf)
    if result.returncode != 0:
        raise ToolError(f"llvm-objdump failed on {elf}: {result.stderr}")
    return result.stdout


_DISASM_ADDRESS = re.compile(r"^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$")


def _with_raw_bytes(plain, elf):
    """`plain`, an `llvm-objdump -d --no-show-raw-insn` listing of the ELF32
    `elf`, in the form `-d` prints with each instruction's bytes: a line's
    bytes run to the next line or symbol of its section, or the section's end,
    for an instruction the disassembler could not decode, and are the
    instruction's own two or three, by its first byte, otherwise."""
    with open(elf, "rb") as f:
        data = f.read()
    shoff, = struct.unpack_from("<I", data, 32)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 46)
    headers = [struct.unpack_from("<10I", data, shoff + shentsize * i)
               for i in range(shnum)]
    names = headers[shstrndx][4]
    sections = {}
    for h in headers:
        name = data[names + h[0]:data.index(b"\0", names + h[0])].decode()
        sections[name] = (h[3], h[4], h[5])          # address, offset, size
    out, section = [], None
    # Every address a line or a symbol of a section starts at.
    starts, current = {}, None
    plain_lines = plain.splitlines()
    for text in plain_lines:
        m = _DISASM_SECTION.match(text)
        if m:
            current = m.group(1)
            starts[current] = []
            continue
        if current is not None and (_DISASM_SYMBOL.match(text)
                                    or _DISASM_ADDRESS.match(text)):
            starts[current].append(int(text.split()[0].rstrip(":"), 16))
    for found in starts.values():
        found.sort()
    for text in plain_lines:
        m = _DISASM_SECTION.match(text)
        if m:
            section = m.group(1)
            out.append(text)
            continue
        m = _DISASM_ADDRESS.match(text)
        if not m or section is None:
            out.append(text)
            continue
        at, mnemonic, ops = int(m.group(1), 16), m.group(2), m.group(3)
        base, offset, size = sections[section]
        first = data[offset + at - base]
        if mnemonic == "<unknown>":
            after = bisect.bisect_right(starts[section], at)
            length = min([*starts[section][after:after + 1],
                          base + size]) - at
        else:
            length = 2 if (first & 15) >= 8 else 3
        raw = data[offset + at - base:offset + at - base + length]
        out.append(f"{at:x}: {' '.join(f'{b:02x}' for b in raw)} "
                   f"\t{mnemonic} {ops}".rstrip())
    return "\n".join(out) + "\n"


def _check_kernel_fp_free(elf, clang):
    """Fail the build if the kernel's text executes FP/SIMD outside the two
    user-state routines. The kernel is free of them so that a trap never
    disturbs a thread's vector registers; see `hal/arm64/kernel/boot.S`.
    """
    disassembly = _disassemble(elf, clang, "the arm64 kernel's FP-free check")
    bad = [(sym, line) for sym, line in _fp_instructions(disassembly)
           if sym not in FP_ALLOWED_SYMBOLS]
    if bad:
        shown = "\n".join(f"  in {sym}: {line}" for sym, line in bad[:8])
        raise ToolError(f"{os.path.basename(elf)}: the kernel executes "
                        f"FP/SIMD instructions outside "
                        f"{', '.join(FP_ALLOWED_SYMBOLS)}:\n{shown}")


# The ESP32-S3 kernel's own FP instructions are exactly these two routines: the
# user-state save and load that run at a thread switch and at a thread's first
# FP use (`hal/xtensa-common/kernel/trap.S`). Anything else that touched
# f0..f15, FCR or FSR would clobber a thread's FP state at a trap, where
# nothing saves it. The check allows them by their sized ranges.
S3_FP_ALLOWED_SYMBOLS = ("sos_fp_save", "sos_fp_load")

# An FP register operand (`f0`..`f15`), or FCR or FSR named as a user register;
# matched as whole tokens once branch targets are stripped, so an address
# cannot match. BR and the Boolean ops are not FP state: the trap frame carries
# BR, and the trap entry reads it.
_S3_FP_OPERAND = re.compile(r"(?<![\w.])(?:f(?:1[0-5]|[0-9])|fcr|fsr)(?![\w])")
# A mnemonic of the FP option (`add.s`, `oeq.s`, `float.s`), one that names FCR
# or FSR itself (`wur.fcr`), or a PIE op (`ee.zero.q`), whose coprocessor the
# kernel never enables either.
_S3_FP_MNEMONIC = re.compile(r"\.s$|(?:^|\.)(?:fcr|fsr)$|^ee\.")
# An instruction line of `llvm-objdump -d`, raw bytes shown.
_S3_DISASM_INSN = re.compile(r"^\s*([0-9a-f]+):\s+((?:[0-9a-f]{2} )+)\s*(\S+)"
                             r"\s*(.*)$")
# A PC-relative target as the disassembler prints one, `. +12` or `. -3`.
_S3_PC_RELATIVE = re.compile(r"\.\s*([+-])\s*(\d+)")
# The instructions after which execution never falls through to the next one.
_S3_NO_FALL_THROUGH = frozenset((
    "ret", "ret.n", "retw", "retw.n", "j", "jx", "rfe", "rfde", "rfwo",
    "rfwu", "rfi", "rfme", "ill", "ill.n"))


def _s3_disasm_lines(disassembly):
    """`llvm-objdump -d`'s instruction lines from the executable sections of
    an S3 kernel image, but `.payload*`, which holds a harness's user code,
    which the kernel never runs; the root image and the child images ride in
    data sections. Each is (address, bytes, mnemonic, operands, symbol, text,
    root), `root` true for the first line after a symbol that names no data.
    `data` is the set of data symbols' names."""
    def parse(data):
        lines = []
        symbol, root = None, False
        read = False                    # whether the section is the kernel's
        for text in disassembly.splitlines():
            # Nearly every line is an instruction, and none of those is a
            # symbol's or a section's line.
            m = _S3_DISASM_INSN.match(text)
            if m:
                if read:
                    at, raw, mnemonic, operands = m.groups()
                    lines.append((int(at, 16), bytes.fromhex(raw), mnemonic,
                                  operands, symbol, text.strip(), root))
                    root = False
                continue
            m = _DISASM_SECTION.match(text)
            if m:
                section, symbol = m.group(1), None
                read = not section.startswith(".payload")
                continue
            m = _DISASM_SYMBOL.match(text) if read else None
            if m:
                symbol, root = m.group(1), m.group(1) not in data
        return lines
    return parse


def _s3_kernel_fp_findings(disassembly, esp32s3, symbols, refusal=None,
                           lenient=False):
    """Each line of an S3 kernel image's code that executes an FP or PIE
    instruction outside `S3_FP_ALLOWED_SYMBOLS`, that cannot be decoded, or
    that the check cannot place, as (symbol, finding, line). `disassembly` is
    the image's by the disassembler's generic Xtensa table, and `esp32s3()`
    answers the one by its table for this core, which is asked for only when
    the generic table leaves an instruction of the code undecoded; `symbols`
    is `_elf32_code_symbols`' answer. `refusal(mnemonic, operands)` says what
    an instruction is refused for (`_s3_kernel_refusal` unless it is given),
    and `lenient` leaves out the findings about what the check cannot read or
    place, for an image that is held only to what `refusal` names.

    The generic table is the one read, because the core's table lacks
    special registers the kernel uses (CCOUNT, MISC0..MISC3): it prints
    `rsr a8, ccount` as a two-byte `<unknown>` and decodes on out of step.
    The generic table lacks the PIE ops instead, so a line it cannot decode
    is read again in the core's table, at the same address.

    Xtensa code carries its constants in literal pools that the linker places
    in the same output section as the code, just below the function that
    loads them, and nothing in the linked image marks where a pool is. The
    disassembler decodes a pool as instructions, and a constant can decode as
    an FP one, or as an `l32r` that seems to load something else. So the
    check first decides which lines are code, and only then which words are
    literals:

      * a line inside a sized function is code: a compiled function's symbol
        covers its instructions and not the pool below it;
      * so is a line reached from a symbol that names no data, through
        instructions that fall through to the next and through the
        PC-relative targets of branches, jumps and calls; hand-written
        assembly is not always sized, and a pool is never reached this way,
        since it lies below the function that loads it, past an instruction
        that does not fall through;
      * a literal is a word an `l32r` of that code loads (the word at
        ((PC + 3) & ~3) + (imm16 - 65536) * 4, from the encoding);
      * a line that runs past where the next line starts is not code: the
        disassembler starts afresh at every symbol, so it was decoded out of
        the padding or pool before the symbol, and nothing reaches past it;
      * a line inside a sized data symbol is data.

    Code is refused when it executes an FP or PIE instruction outside the
    allowed routines' ranges, or when neither table decodes it. Zero bytes
    are padding wherever they are. A line that is not code is passed over
    when it overlaps a literal or lies in a data symbol, when it is a `nop`
    or `nop.n` (the assembler's alignment fill), or when it runs past the
    next line; anything else is refused as bytes the check cannot place."""
    functions, allowed, objects, data = symbols
    refusal = refusal or _s3_kernel_refusal
    lines = _s3_disasm_lines(disassembly)(data)
    core = None

    def within(ranges, at, raw):
        i = bisect.bisect_right(ranges, (at, float("inf"))) - 1
        return i >= 0 and ranges[i][0] <= at and at + len(raw) <= ranges[i][1]

    starts = {ln[0]: i for i, ln in enumerate(lines)}
    straddles = [i + 1 < len(lines)
                 and ln[0] < lines[i + 1][0] < ln[0] + len(ln[1])
                 for i, ln in enumerate(lines)]
    held = [within(objects, ln[0], ln[1]) for ln in lines]
    sized = [within(functions, ln[0], ln[1]) and not straddles[i]
             for i, ln in enumerate(lines)]
    code = list(sized)
    work = [i for i, ln in enumerate(lines)
            if (ln[6] or sized[i]) and not straddles[i] and not held[i]]
    seen = set()
    while work:
        i = work.pop()
        if i in seen or straddles[i] or held[i]:
            continue
        seen.add(i)
        code[i] = True
        at, raw, mnemonic, ops = lines[i][:4]
        if (mnemonic not in _S3_NO_FALL_THROUGH and i + 1 < len(lines)
                and lines[i + 1][0] == at + len(raw)):
            work.append(i + 1)
        m = _S3_PC_RELATIVE.search(ops)
        if m and mnemonic != "l32r":
            target = at + int(m.group(2)) * (1 if m.group(1) == "+" else -1)
            if target in starts:
                work.append(starts[target])

    literals = set()
    for i, (at, raw, mnemonic, _ops, _sym, _text, _root) in enumerate(lines):
        if code[i] and mnemonic == "l32r" and len(raw) == 3:
            imm16 = raw[1] | (raw[2] << 8)
            literals.add((((at + 3) & ~3) + ((imm16 - 0x10000) << 2))
                         & 0xFFFFFFFF)

    def overlaps(at, raw):
        return any(((at + k) & ~3) in literals for k in range(len(raw)))

    for i, (at, raw, mnemonic, ops, sym, text, _root) in enumerate(lines):
        if within(allowed, at, raw) or not any(raw):
            continue
        # Code, unless it is an unsized line over a word that code loads:
        # data in a text section, under a label of its own.
        if code[i] and (sized[i] or not overlaps(at, raw)):
            if mnemonic == "<unknown>":
                if core is None:
                    core = {ln[0]: ln
                            for ln in _s3_disasm_lines(esp32s3())(data)}
                again = core.get(at)
                if again is None or again[2] == "<unknown>":
                    if not lenient:
                        yield sym, "an instruction that cannot be decoded", text
                    continue
                mnemonic, ops, text = again[2], again[3], again[5]
            operands = re.sub(r"<[^>]*>|\.\s*[+-]\s*\d+", "", ops)
            what = refusal(mnemonic, operands)
            if what:
                yield sym, what, text
            continue
        if (overlaps(at, raw) or held[i] or straddles[i]
                or mnemonic in ("nop", "nop.n")):
            continue
        if lenient:
            continue
        yield sym, "bytes that are neither code nor a literal", text


def _s3_kernel_refusal(mnemonic, operands):
    """What an S3 or ESP32 kernel's instruction is refused for, or None: an
    FP or PIE instruction, or a register of the ESP32's DFP assist, which no
    trap saves."""
    if (_S3_FP_MNEMONIC.search(mnemonic) or _S3_FP_OPERAND.search(operands)
            or _XT_DFP_OPERAND.search(operands)):
        return "an FP, DFP or PIE instruction"
    return None


# A register of the ESP32's DFP assist, named as a user register.
_XT_DFP_OPERAND = re.compile(r"(?<![\w.])f64(?:r_lo|r_hi|s)(?![\w])")


def _xtensa_process_refusal(esp32):
    """The refusal a process image's instruction is held to on a board, as
    `_s3_kernel_fp_findings` takes it: the DFP assist's registers on either
    board, which no switch saves, and on the ESP32 the S3's PIE instructions,
    which its core lacks. A process may use the FPU."""
    def refusal(mnemonic, operands):
        if _XT_DFP_OPERAND.search(operands):
            return "a DFP-assist register"
        if esp32 and mnemonic.startswith("ee."):
            return "a PIE instruction, which the ESP32's core lacks"
        return None
    return refusal


def _elf32_code_symbols(path):
    """What `_s3_kernel_fp_findings` reads of the ELF32 at `path`'s symbols:
    its sized function symbols as sorted (start, end) pairs, the ranges of
    `S3_FP_ALLOWED_SYMBOLS` among them, its sized data symbols' ranges, and
    the names of its data symbols, which name no code."""
    with open(path, "rb") as f:
        data = f.read()
    sections = _elf32_sections(data)
    functions, allowed, held, objects = [], [], [], set()
    for _name, kind, _flags, offset, size, link, entsize in sections:
        if kind != 2:                           # SHT_SYMTAB
            continue
        strtab = sections[link][3]
        for at in range(offset, offset + size, entsize):
            st_name, value, length, info, _other, shndx = \
                struct.unpack_from("<IIIBBH", data, at)
            name = data[strtab + st_name:data.index(b"\0", strtab + st_name)]
            name = name.decode()
            if info & 15 == 1:                  # STT_OBJECT
                objects.add(name)
                if length and shndx:
                    held.append((value, value + length))
            if info & 15 == 2 and length and shndx:     # STT_FUNC
                functions.append((value, value + length))
                if name in S3_FP_ALLOWED_SYMBOLS:
                    allowed.append((value, value + length))
    return sorted(functions), sorted(allowed), sorted(held), objects


def _check_s3_kernel_fp_free(elf, clang, name):
    """Fail the build if an Xtensa kernel image, the S3's or the ESP32's,
    executes an FP or PIE instruction outside the two user-state routines, or
    names a register of the ESP32's DFP assist anywhere, or holds code the
    check cannot read (`_s3_kernel_fp_findings`). The kernel is free of them
    so that a trap never disturbs a thread's FP state; see
    `hal/xtensa-esp32s3/ABI.md` §7c."""
    what = "the S3 kernel's FP-free check"
    bad = list(_s3_kernel_fp_findings(
        _disassemble(elf, clang, what, raw=True),
        lambda: _disassemble(elf, clang, what, raw=True, mcpu="esp32s3"),
        _elf32_code_symbols(elf)))
    allowed = ", ".join(S3_FP_ALLOWED_SYMBOLS)
    if bad:
        shown = "\n".join(f"  in {sym}: {what}: {line}"
                          for sym, what, line in bad[:8])
        raise ToolError(f"{name}: the kernel executes FP instructions outside "
                        f"{allowed}, or code the check cannot read:\n{shown}")


def _check_xtensa_process_isa(elf, clang, name, esp32):
    """A process image's ELF, held to its board's ISA by the same disassembly
    and the same reading of which bytes are code: no DFP-assist register on
    either board, and on the ESP32 no PIE instruction. A process may use the
    FPU, so the S3's FP rule is not the one it is held to."""
    what = "the process ISA check"
    functions, _allowed, held, objects = _elf32_code_symbols(elf)
    bad = list(_s3_kernel_fp_findings(
        _disassemble(elf, clang, what, raw=True),
        lambda: _disassemble(elf, clang, what, raw=True, mcpu="esp32s3"),
        (functions, [], held, objects),
        refusal=_xtensa_process_refusal(esp32), lenient=True))
    if bad:
        shown = "\n".join(f"  in {sym}: {why}: {line}"
                          for sym, why, line in bad[:8])
        raise ToolError(f"{name}: {os.path.basename(elf)} holds an opcode its "
                        f"board's core lacks or its switch does not "
                        f"save:\n{shown}")


def _env_with_ir(env):
    """`env` for the builds `_check_xtensa_process_cpu` reads the LLVM IR of,
    which only a compile leaves: an object from Blade's store has none."""
    return {**env, buildstore.BLADE_STORE_ENV: "off"}


def _check_xtensa_process_cpu(elf, name):
    """A process image built for the ESP32 carries the ESP32's CPU: the LLVM
    IR Blade leaves beside the ELF (`PKG.o.ll`) gives every function of the
    Saw half `"target-cpu"="esp32"` and the profile's features (`-dfpaccel`),
    and nothing else. The disassembly check above is the guard that holds the
    code to the core; this one shows the CPU reached the compiler, which a
    program that happens to use no instruction the two CPUs differ in cannot."""
    ll = os.path.splitext(elf)[0] + ".o.ll"
    if not os.path.exists(ll):
        raise ToolError(f"{name}: {os.path.basename(elf)} has no {ll} to show "
                        "which CPU its Saw half was built for")
    with open(ll, encoding="utf-8", errors="replace") as f:
        text = f.read()
    cpus = set(re.findall(r'"target-cpu"="([^"]*)"', text))
    if cpus != {ESP32_ARCH["target_cpu"]}:
        raise ToolError(f"{name}: {os.path.basename(elf)}'s Saw half was built "
                        f"for CPU {sorted(cpus) or 'none stated'}, and the "
                        f"board's is {ESP32_ARCH['target_cpu']}")
    for feature in re.findall(r'"target-features"="([^"]*)"', text):
        if "-dfpaccel" not in feature.split(","):
            raise ToolError(f"{name}: {os.path.basename(elf)}'s Saw half was "
                            f"built with features {feature!r}, without "
                            f"{ESP32_ARCH['features']}")


def _check_image_isa(out, name, clang, esp32, kernel=True):
    """The ISA checks over an image `sosimage build` or `flash` wrote into
    `out`, which holds the kernel's `NAME.elf` and each process's ELF in a
    directory of its own: the kernel's rule on the kernel (unless `kernel` is
    false, its check made already), the process rule on every process, root's
    included. A refused image's ELF and flash images are deleted, so nothing
    refused is left to boot or to write to a board."""
    kernel_elf = os.path.join(out, f"{name}.elf")
    try:
        if kernel:
            _check_s3_kernel_fp_free(kernel_elf, clang, name)
        elfs = sorted(glob.glob(os.path.join(out, "*", "*.elf")))
        if not elfs:
            raise ToolError(f"{name}: {out} holds no process ELF to check "
                            "(root's is always there)")
        for elf in elfs:
            _check_xtensa_process_isa(elf, clang, name, esp32)
    except ToolError:
        for path in (kernel_elf, os.path.join(out, f"{name}.flash.bin"),
                     os.path.join(out, f"{name}.board.bin")):
            if os.path.exists(path):
                os.remove(path)
        raise


# The start-up of a program written with `main` (`rt/main`), from its image:
# `_start`'s frame stays on the main thread's stack for the process's whole
# life, under everything `main` does, so it must hold no copy of the boot
# set, whose records are a few words per record of `BOOT_SET_CAPACITY`. The
# start-up drains the set into a static in place (`BootSet.drain_into`) and
# adopts the boot word in a call of its own (`sos_main_adopt`), so `_start`
# keeps a thread block and a few words; a copy of the set in it makes it at
# least one set long.
BOOT_SET_CAPACITY_SOURCE = os.path.join(KERNEL_DIR, "abi", "src", "boot.saw")

# The symbol prefix of `sosmain`'s functions, which a program written with
# `main` links and no other program does.
SOSMAIN_SYMBOLS = "saw sosmain."

# A function's first line, whose name may hold `<` and `>` of its own, and an
# instruction.
_FRAME_SYMBOL = re.compile(r"^[0-9a-f]+ <(.+)>:$")
_FRAME_INSN = re.compile(r"^\s*[0-9a-f]+:\s+(\S+)\s*(.*)$")


def _number(text):
    """An immediate as objdump prints one: decimal or hex, `#` and sign."""
    text = text.strip().lstrip("#")
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("-")
    return sign * int(text, 16 if text.startswith("0x") else 10)


def _function_frames(disassembly, sp):
    """Each function's stack frame in bytes, from its disassembly: the
    deepest `sp`, the stack pointer's name, goes below its value at entry,
    following the function's instructions in address order. `sp` moves by
    an immediate (`addi`, `addmi`, `add`/`sub`, an arm64 pre- or
    post-indexed pair), by a register a constant was loaded into (`li`,
    `lui`, `movi`, then `sub`), or by a move into `sp` of a register that
    holds `sp` plus a constant (Xtensa's `add.n a8, a1, a8; mov.n a1, a8`)."""
    frames = {}
    name = None
    for line in disassembly.splitlines():
        m = _FRAME_SYMBOL.match(line)
        if m:
            name = m.group(1)
            frames[name] = 0
            depth = 0
            consts, off_sp = {}, {}
            continue
        m = _FRAME_INSN.match(line) if name is not None else None
        if not m or _DISASM_DATA.match(line):
            continue
        op, args = m.group(1), m.group(2)
        ops = [a.strip() for a in
               re.sub(r"<[^>]*>|//.*", "", args).split(",")]
        dest = ops[0]
        moved = None
        try:
            if op in ("li", "movi", "movi.n", "mov", "mov.n", "mv") \
                    and len(ops) == 2:
                consts.pop(dest, None)
                if dest == sp and ops[1] in off_sp:
                    moved = off_sp[ops[1]]
                off_sp.pop(dest, None)
                if dest != sp:
                    consts[dest] = _number(ops[1])
            elif op == "lui" and len(ops) == 2:
                consts[dest] = _number(ops[1]) << 12
            elif op in ("addi", "addi.n", "addmi") and len(ops) == 3:
                if dest == ops[1] == sp:
                    moved = _number(ops[2])
                elif ops[1] == sp:
                    off_sp[dest] = _number(ops[2])
                elif dest == ops[1] and dest in consts:
                    consts[dest] += _number(ops[2])
            elif op in ("add", "add.n", "sub") and len(ops) >= 3 \
                    and ops[1] == sp:
                sign = -1 if op == "sub" else 1
                amount = None
                if ops[2].startswith("#"):
                    shift = (_number(ops[3].split()[-1])
                             if len(ops) == 4 and "lsl" in ops[3] else 0)
                    amount = sign * (_number(ops[2]) << shift)
                elif ops[2] in consts:
                    amount = sign * consts[ops[2]]
                if amount is not None and dest == sp:
                    moved = amount
                elif amount is not None:
                    off_sp[dest] = amount
            elif op in ("stp", "str") and args.rstrip().endswith("]!") \
                    and f"[{sp}, #-" in args:
                moved = _number(
                    re.search(r"\[\w+, (#-[0-9a-fx]+)\]!", args).group(1))
            elif op in ("ldp", "ldr") and re.search(
                    rf"\[{sp}\], #[0-9a-fx]+$", args.strip()):
                moved = _number(args.strip().rsplit("#", 1)[1])
        except ValueError:
            pass
        if moved is not None:
            depth = max(depth - moved, 0)
            frames[name] = max(frames[name], depth)
    return frames


def _boot_set_bytes(arch):
    """One `BootSet`'s bytes on `arch`: three words a record, at
    `BOOT_SET_CAPACITY` records, and its count."""
    with open(BOOT_SET_CAPACITY_SOURCE) as f:
        found = re.search(r"^public static BOOT_SET_CAPACITY: Int = (\d+)$",
                          f.read(), re.M)
    if not found:
        raise ToolError(f"{BOOT_SET_CAPACITY_SOURCE} states no "
                        "BOOT_SET_CAPACITY")
    word = 4 if arch["hex_width"] == 8 else 8
    return (3 * int(found.group(1)) + 1) * word


def _check_startup_frame(elf, arch, clang):
    """Hold the start-up of the program `elf` to the boot set's bound:
    `_start`'s frame is shorter than one boot set. Returns the line the
    report prints, the frame and the bound; or None for a program that is not
    written with `main`, which links none of `sosmain`'s functions."""
    frames = _function_frames(
        _disassemble(elf, clang, "the start-up's frame check"),
        "a1" if "xtensa" in arch["triple"] else "sp")
    if "_start" not in frames or not any(
            f.startswith(SOSMAIN_SYMBOLS) for f in frames):
        return None
    program = os.path.basename(elf)
    frame, bound = frames["_start"], _boot_set_bytes(arch)
    if frame >= bound:
        raise ToolError(f"{program}: _start's frame is {frame} bytes, at "
                        f"least one boot set's {bound}, which stays under "
                        "`main` for the process's life: a copy of the set, "
                        "or the start-up's own work, in `_start`")
    return f"{program}: _start's frame {frame} bytes, one boot set {bound}"


def _startup_frame_lines(case, arch, build_dir, clang):
    """`_check_startup_frame` on every process of a case that says
    `startup_frame`, built from its packages or from its `image_file` into
    `build_dir`: the lines the report prints under the case's row, one for
    each program written with `main`. A case none of whose processes is one
    is refused, since the check would hold nothing."""
    if case.get("image_file"):
        elfs = sorted(glob.glob(os.path.join(build_dir, "images",
                                             case["name"], "*", "*.elf")))
    else:
        elfs = []
        for pkg, role in _case_processes(case):
            elfs += sorted(glob.glob(os.path.join(
                pkg, ".build", arch["triple"], role, "*.elf")))
    lines = [line for line in (_check_startup_frame(elf, arch, clang)
                               for elf in elfs) if line is not None]
    if not lines:
        raise ToolError(f"{case['name']} asks for the start-up's frames, and "
                        "none of its processes is written with `main`")
    return lines


# =============================================================================
# The image builder
# =============================================================================
#
# `tools/sosimage/` is a hosted Saw program, built by Blade, that compiles a
# kernel, stitches root's image, the child images and the region table into
# it, and links it (its `src/main.saw` lists the commands). The runner keeps
# the package phase, the case table, QEMU and the judging; per profile it
# writes a profile description and per case an image description, both JSON,
# whose schemas `tools/sosimage/src/profile.saw` and `image.saw` state.
#
# `SOS_IMAGE_BUILDER=python` builds every image through the runner's own code
# instead (`_build_shared`, `_build_elf` and the S3 smoke's
# `case_objs`/`flash_image`), so the two can be compared image for image.

SOSIMAGE_DIR = os.path.join(REPO_ROOT, "tools", "sosimage")

# The network peer a case with a `net` key boots beside QEMU (`_run_net_qemu`).
NETPEER_DIR = os.path.join(REPO_ROOT, "tools", "netpeer")

# The packages whose own tests run on the host in a full run, beside the
# builder's: `blade test` in each. A file of its own names them, since this one
# is in the key of every build and a new package is no reason to build again.
HOSTED_LIST = os.path.join(REPO_ROOT, "tools", "hosted.txt")


def _hosted_packages(text, root=REPO_ROOT):
    """The packages that `text`, a file as `HOSTED_LIST`, names by their
    directories in the tree `root`, one a line, `#` a comment: each a package,
    and once."""
    found = []
    for line in text.splitlines():
        rel = line.partition("#")[0].strip()
        if not rel:
            continue
        path = os.path.join(root, rel)
        if not os.path.isfile(os.path.join(path, "Saw.toml")):
            raise ToolError(f"tools/hosted.txt: {rel} is no package")
        if path in found:
            raise ToolError(f"tools/hosted.txt names {rel} twice")
        found.append(path)
    return found


with open(HOSTED_LIST, encoding="utf-8") as _f:
    HOSTED_TESTS = _hosted_packages(_f.read())

# The link the builder's manifest reaches the sawlang checkout's packages
# through: `imgformat = { path = "../../.sawlang/libs/imgformat" }`.
SAWLANG_LINK = os.path.join(REPO_ROOT, ".sawlang")

# The schema version both descriptions carry; the builder reads only this.
SOSIMAGE_SCHEMA_VERSION = 1


def _python_builder():
    """Whether `SOS_IMAGE_BUILDER` asks for the runner's own image build.

    Unset or `sosimage` is the builder; `python` is the runner's path. Any
    other value is refused with exit 2 rather than read as one of them.
    """
    named = os.environ.get("SOS_IMAGE_BUILDER", "sosimage")
    if named not in ("sosimage", "python"):
        print(f"{RED}SOS_IMAGE_BUILDER must be `sosimage` or `python` "
              f"(got {named!r}){RESET}", file=sys.stderr)
        sys.exit(2)
    return named == "python"


def _link_sawlang():
    """Point `<sawos>/.sawlang` at the sawlang checkout the toolchain resolved.

    A link that already names it is left alone; one naming anything else is
    replaced, since the builder must compile against the checkout this run
    resolved and no other.
    """
    root = tc().root
    if not root:
        raise ToolError("the image builder depends on the sawlang checkout's "
                        "`imgformat` package, and the toolchain resolved no "
                        "checkout (name one with SAWLANG_ROOT)")
    if os.path.islink(SAWLANG_LINK):
        if os.readlink(SAWLANG_LINK) == root:
            return
        os.remove(SAWLANG_LINK)
    elif os.path.exists(SAWLANG_LINK):
        raise ToolError(f"{SAWLANG_LINK} exists and is not a link; it is the "
                        "runner's, to point at the sawlang checkout")
    os.symlink(root, SAWLANG_LINK)


def _build_sosimage(blade_bin):
    """`blade build --force` the image builder; return its binary's path.

    The previous binary is deleted first, so a build that fails cannot leave
    it to be run as if it were current.
    """
    binary = os.path.join(SOSIMAGE_DIR, ".build", "host", "sosimage")
    if os.path.exists(binary):
        os.remove(binary)
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    # Forced: a few seconds buys not trusting a stamp for a tool whose
    # verdicts the whole run rests on.
    _run([blade_bin, "build", "--force"], cwd=SOSIMAGE_DIR, env=env)
    if not os.path.exists(binary):
        raise ToolError(f"blade built the image builder and left no {binary}")
    return binary


def _hosted_mutant_copy(package, scratch):
    """Copies `package` and the packages it reaches by path into `scratch`,
    at their places under the tree, and answers the copy of `package`; each is
    a clone of the run's own copy of the tree (`_pristine_tree`). A package
    that reaches the sawlang checkout through `.sawlang` finds the same
    checkout through a link in `scratch`."""
    copies = {}
    pristine = _pristine_tree()

    def visit(directory):
        directory = os.path.realpath(directory)
        if directory in copies:
            return
        rel = os.path.relpath(directory, os.path.realpath(REPO_ROOT))
        if rel.startswith(".."):
            raise ToolError(f"hosted package {directory} lies outside the tree")
        dest = os.path.join(scratch, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        buildstore.clone(os.path.join(pristine, rel), dest)
        copies[directory] = dest
        with open(os.path.join(directory, "Saw.toml"), "rb") as f:
            manifest = tomllib.load(f)
        for dep in manifest.get("dependencies", {}).values():
            if isinstance(dep, dict) and "path" in dep:
                if ".sawlang" in dep["path"].split("/"):
                    # The sawlang checkout is not the tree's: the copy
                    # reaches it through a link of its own, as the tree does.
                    continue
                visit(os.path.join(directory, dep["path"]))

    visit(package)
    if os.path.lexists(SAWLANG_LINK):
        os.symlink(os.path.realpath(SAWLANG_LINK),
                   os.path.join(scratch, ".sawlang"))
    return copies[os.path.realpath(package)]


def _check_hosted_mutant(blade_bin, mutant):
    """Holds that one hosted mutant is caught: its edit matches once, the
    package still compiles, and the named test fails. Raises ToolError naming
    the mutant otherwise."""
    name = mutant["name"]
    base = os.path.join(REPO_ROOT, ".build", "hosted-mutants")
    os.makedirs(base, exist_ok=True)
    scratch = tempfile.mkdtemp(prefix=name + "-", dir=base)
    try:
        package = _hosted_mutant_copy(mutant["package"], scratch)
        path = os.path.join(package, mutant["file"])
        with open(path) as f:
            text = f.read()
        found = text.count(mutant["old"])
        if found != 1:
            raise ToolError(f"hosted mutant {name}: its edit matches {found} "
                            f"times in {mutant['file']}, not once")
        with open(path, "w") as f:
            f.write(text.replace(mutant["old"], mutant["new"]))
        tests = os.path.join(package, "tests")
        kept = mutant["test"] + ".saw"
        if not os.path.exists(os.path.join(tests, kept)):
            raise ToolError(f"hosted mutant {name}: the package has no test "
                            f"{mutant['test']}")
        for entry in os.listdir(tests):
            if entry.endswith(".saw") and entry != kept:
                os.remove(os.path.join(tests, entry))
        env = _environ()
        env["SAWC"] = tc().sawc_env_value()
        proc = _blade_test(blade_bin, package, env, mutant=True)
        out = (proc.stdout or "") + (proc.stderr or "")
        if re.search(r"^ERROR\t", out, re.M):
            raise ToolError(f"hosted mutant {name} does not compile:\n{out}")
        if re.search(r"^test %s \.\.\. FAILED" % re.escape(mutant["test"]),
                     out, re.M):
            return
        raise ToolError(f"hosted mutant {name} is not caught: "
                        f"{mutant['test']} passes with {mutant['why']}\n{out}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _hosted_mutants_named(names=None):
    """The packages' mutants that `names` names, or all of them."""
    mutants = _tree_cases().mutants
    known = [m["name"] for m in mutants]
    if names is None:
        return mutants
    for n in names:
        if n not in known:
            raise ToolError(f"no hosted mutant {n}; they are: "
                            + ", ".join(known))
    return [m for m in mutants if m["name"] in names]


def _run_hosted(units, jobs, phase):
    """Runs `units`, `(name, work)` each, `jobs` at a time as the phase
    `phase`, and raises the first failure in their order. None prints when it
    passes, and none needs an emulator."""
    detail = {}

    def run(unit):
        began = time.monotonic()
        with _unit(phase):
            unit[1]()
        detail[unit[0]] = time.monotonic() - began

    for _ in _map_ordered(jobs, units, run, phase):
        pass
    _lap(phase, {name: detail[name] for name, _work in units})


def _test_hosted_mutants(blade_bin, names, jobs):
    """Runs the hosted mutants (all of them, or those named); prints nothing
    when each is red as it must be."""
    _run_hosted([(m["name"],
                  functools.partial(_check_hosted_mutant, blade_bin, m))
                 for m in _hosted_mutants_named(names)], jobs,
                "hosted mutants")


def _shadow_call(call, *args, **kw):
    """`call` of `tools/shadow.py`, its refusal a ToolError."""
    try:
        return call(*args, **kw)
    except shadow.ShadowError as e:
        raise ToolError(f"the shadow run: {e}")


def _shadow_tools():
    """The environment and the way to run a command of the shadow run: as a
    hosted test is, with its time and memory."""
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    return env, functools.partial(
        _run_no_stdin, timeout=HOSTED_TEST_TIMEOUT_S,
        memory=HOSTED_TEST_MEMORY_BYTES)


def _check_shadow(blade_bin, jobs, red=False, binary=None):
    """The build and test tools in Saw beside the Python they replace
    (`tools/shadow.py`): every row on the tree and on its fixtures, or with
    `red` the run's own red cases. The time of both sides is printed, and
    asserted nowhere."""
    env, run = _shadow_tools()
    for line in _shadow_call(shadow.check, REPO_ROOT, blade_bin, env, run,
                             _split_sawc_clang(), jobs, _libctest_shards,
                             red=red, binary=binary):
        print(f"time: {line}", flush=True)


def _test_hosted(blade_bin, packager, jobs):
    """`blade test` the image builder's own tests (its description readers'
    refusals, the region table's bytes and the in-place check) and each
    package of `HOSTED_TESTS`, and run every hosted mutant. A package is
    tested where it lies and its mutants in copies of the tree as the run
    found it, so the two run side by side, and the build store's checks, which
    take as long as many mutants do, run beside both."""
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()

    def test(package):
        _blade_test(blade_bin, package, env, check=True)

    _pristine_tree()
    # Built before the tests, which run in the same directory.
    binary = _shadow_call(shadow.build, REPO_ROOT, blade_bin, *_shadow_tools())
    units = [(os.path.relpath(package, REPO_ROOT),
              functools.partial(test, package))
             for package in [SOSIMAGE_DIR, *HOSTED_TESTS]]
    units.append(("the shadow run", functools.partial(
        _check_shadow, blade_bin, jobs, binary=binary)))
    units.append(("the shadow run's red cases", functools.partial(
        _check_shadow, blade_bin, jobs, red=True)))
    if _STORE is not None:
        units += [("the build store", _check_build_store),
                  ("the build store, broken", _check_build_store_red),
                  ("the build store's images",
                   functools.partial(_check_store_images, blade_bin, packager,
                                     min(jobs, 4)))]
    units += [(m["name"], functools.partial(_check_hosted_mutant, blade_bin,
                                            m))
              for m in _hosted_mutants_named()]
    _run_hosted(units, jobs, "hosted tests and mutants")


def _check_wipe_volatile():
    """Hold that `sosrt.wipe.wipe` keeps `store volatile` at -O2.

    `tests/wipe_volatile.saw` wipes a stack key through it. A `Normal` view
    also zeroes the buffer, so no value test sees the difference: the stores
    through a `Device` view are volatile in the IR and the optimizer may not
    drop them, while a plain store into a buffer that is never read again can
    go. The object code is no check, since at -O2 both kept every store there;
    the IR is. Every store in the function through a pointer that is not one
    of its own locals (`%l`) must be volatile, and the word loop's, which
    zeroes an aligned key, must be among them.
    """
    source = os.path.join(TESTS_DIR, "wipe_volatile.saw")
    proc = _run(tc().sawc() + [source, "-O2", "--freestanding",
                               "--target", "riscv32-unknown-none-elf",
                               "--module-path", SOSRT_MODULE, "--emit-ll"])
    found = False
    inside = False
    volatile = 0
    volatile_words = 0
    plain = []
    for line in proc.stdout.splitlines():
        if line.startswith("define "):
            inside = "sosrt.wipe.wipe(" in line
            found = found or inside
        elif line.startswith("}"):
            inside = False
        elif inside and "store volatile" in line:
            volatile += 1
            if "store volatile i32" in line:
                volatile_words += 1
        elif (inside and line.lstrip().startswith("store ")
              and not re.search(r", ptr %l\d+,", line)):
            plain.append(line.strip())
    if not found:
        raise ToolError("the volatility check found no definition of "
                        "sosrt.wipe.wipe in the IR of tests/wipe_volatile.saw")
    if plain or not volatile_words:
        raise ToolError("sosrt.wipe.wipe holds a store that is not "
                        "`store volatile`, or no `store volatile i32`, in the "
                        "IR of tests/wipe_volatile.saw at -O2: that store may "
                        "be dropped from a buffer that is never read again"
                        + "".join(f"\n    {line}" for line in plain))


LAYOUTS_C = os.path.join(POSIX_DIR, "tests", "layouts.c")

# The mutant of the layout check: one field of `LinuxStat` moved by 8 bytes,
# to a place no other field of the table holds (the struct's own padding), so
# the hosted test is green and the C compile is what stops it.
LAYOUTS_MUTANT = ("src/linux/layout.saw",
                  "    rdev: LinuxField(offset: 32, width: 8, whole: true),\n",
                  "    rdev: LinuxField(offset: 40, width: 8, whole: true),\n",
                  "struct stat.st_rdev: offset")


def _check_layouts(blade_bin, mutant=None):
    """Hold the Linux layout tables of `sosposix.linux.layout` to musl's own
    structs: the hosted test of `posix/rt` (`tests/layouts.saw`) writes the
    tables as a C header (`SOS_LAYOUT_HEADER`), and `posix/tests/layouts.c` is
    compiled for aarch64, with the clang `sawc tools` names, against that
    header and musl's headers. Its `_Static_assert`s hold every struct's size
    and every field's offset and width, so a table that is not musl's fails
    the compile, naming the struct and the member.

    With `mutant`, a row of `(file, old, new, message)`: the same check on a
    copy of the package with the edit made, which must pass the hosted test
    and fail the compile with `message` among the compiler's errors."""
    base = os.path.join(REPO_ROOT, ".build", "layouts")
    os.makedirs(base, exist_ok=True)
    scratch = tempfile.mkdtemp(prefix="layouts-", dir=base)
    try:
        package = _hosted_mutant_copy(POSIX_RT_DIR, scratch)
        if mutant:
            name, old, new, _message = mutant
            path = os.path.join(package, name)
            with open(path) as f:
                text = f.read()
            if text.count(old) != 1:
                raise ToolError(f"the layout mutant's edit matches "
                                f"{text.count(old)} times in {name}, not once")
            with open(path, "w") as f:
                f.write(text.replace(old, new))
        tests = os.path.join(package, "tests")
        for entry in os.listdir(tests):
            if entry.endswith(".saw") and entry != "layouts.saw":
                os.remove(os.path.join(tests, entry))
        header = os.path.join(scratch, "layouts.h")
        env = _environ()
        env["SAWC"] = tc().sawc_env_value()
        env["SOS_LAYOUT_HEADER"] = header
        proc = _blade_test(blade_bin, package, env)
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 or not os.path.exists(header):
            raise ToolError("the layout tables' hosted test did not write "
                            f"their header:\n{out}")
        with open(os.path.join(POSIX_RT_DIR, "Saw.toml"), "rb") as f:
            native = tomllib.load(f)["native"]["aarch64-unknown-none-elf"]
        compile_cmd = [
            _split_sawc_clang(), "--target=aarch64-unknown-none-elf",
            "-ffreestanding", "-fno-builtin", "-O2", *native["c-flags"],
            "-Wall", "-Werror", f"-I{scratch}",
            f"-I{os.path.join(POSIX_DIR, 'musl', 'upstream')}",
            f"-I{os.path.join(POSIX_DIR, 'musl', 'sos')}",
            *(f"-I{os.path.join(POSIX_RT_DIR, d)}"
              for d in native["include-dirs"]),
            "-c", LAYOUTS_C, "-o", os.path.join(scratch, "layouts.o")]
        built = _run_no_stdin(compile_cmd)
        said = (built.stdout or "") + (built.stderr or "")
        if not mutant:
            if built.returncode != 0:
                raise ToolError("posix/tests/layouts.c does not compile "
                                f"against the tables' header:\n{said}")
            return
        if built.returncode == 0:
            raise ToolError("the layout check passes with a field of "
                            "LinuxStat moved: the table is not held")
        if not re.search(r"static assertion failed.*%s" % re.escape(mutant[3]),
                         said):
            raise ToolError("the layout mutant failed, but not at the "
                            f"assertion that names {mutant[3]!r}:\n{said}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


REGCOMP_ALLOC_DIR = os.path.join(POSIX_DIR, "tests", "regcomp-alloc")

# What the allocation test of `regcomp` runs against: the files of musl's
# regex directory it compiles, and each place the file `regcomp.c` is taken
# from, the patched file and (for the red case) the release's.
REGCOMP_ALLOC_SOURCES = ("regcomp.c", "tre-mem.c")


def _check_regcomp_alloc(mutant=False):
    """Hold that `regcomp` meets every failed allocation as REG_ESPACE.

    `posix/tests/regcomp-alloc` compiles musl's `regcomp.c` and `tre-mem.c` on
    the host, against musl's own headers, with the allocator renamed to a
    stand-in that fails one numbered call (`oom.c`), and runs a few hundred
    patterns once for each of their allocations failing. The program ends 0
    when each compile has said REG_ESPACE or succeeded, and by a signal when
    one went on to read through the null pointer.

    With `mutant`, the same on the release's own `regcomp.c`, which has no
    check of its allocations, and which must end the program by a signal."""
    base = os.path.join(REPO_ROOT, ".build", "regcomp-alloc")
    os.makedirs(base, exist_ok=True)
    scratch = tempfile.mkdtemp(prefix="regcomp-", dir=base)
    try:
        clang = _split_sawc_clang()
        regex = os.path.join(MUSL_DIR, "upstream", "src", "regex")
        patched = os.path.join(MUSL_DIR, "patched", "src", "regex")
        compile_flags = [
            "-std=c99", "-O1", "-fno-builtin", "-w", "-nostdinc",
            "-D_XOPEN_SOURCE=700",
            *(f"-I{os.path.join(MUSL_DIR, d)}" for d in (
                "upstream/arch/aarch64", "upstream/arch/generic", "generated",
                "upstream/src/include", "upstream/src/internal",
                "upstream/include", "upstream/src/regex")),
            "-Dmalloc=oom_malloc", "-Dcalloc=oom_calloc",
            "-Drealloc=oom_realloc", "-Dfree=oom_free",
            "-Dregcomp=musl_regcomp", "-Dregfree=musl_regfree",
            "-Dregerror=musl_regerror"]
        taken = {"regcomp.c": os.path.join(regex if mutant else patched,
                                           "regcomp.c"),
                 "tre-mem.c": os.path.join(regex, "tre-mem.c")}
        objects = []
        for name in (*REGCOMP_ALLOC_SOURCES, "regcomp_alloc.c"):
            source = taken.get(name) or os.path.join(REGCOMP_ALLOC_DIR, name)
            out = os.path.join(scratch, name[:-2] + ".o")
            _run([clang, *compile_flags, "-c", source, "-o", out])
            objects.append(out)
        # The stand-in allocator is the host's own C, with the host's headers.
        out = os.path.join(scratch, "oom.o")
        _run([clang, "-O1", "-c", os.path.join(REGCOMP_ALLOC_DIR, "oom.c"),
              "-o", out])
        objects.append(out)
        program = os.path.join(scratch, "regcomp_alloc")
        _run([clang, "-o", program, *objects])
        proc = _run_no_stdin([program], memory=HOSTED_TEST_MEMORY_BYTES,
                             timeout=HOSTED_MUTANT_TIMEOUT_S)
        said = (proc.stdout or "") + (proc.stderr or "")
        if mutant:
            if proc.returncode >= 0:
                raise ToolError("regcomp of the release's file survived every "
                                "failed allocation: the test does not show "
                                f"the null pointer ({proc.returncode})\n{said}")
        elif proc.returncode != 0:
            raise ToolError("regcomp does not meet a failed allocation as "
                            f"REG_ESPACE ({proc.returncode})\n{said}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


POSIX_SPLIT_DIR = os.path.join(POSIX_DIR, "tests", "split-check")

# What the split check reads of the backend: the Saw trees, and the glue and
# the manifest whose flags compile it.
POSIX_RT_DIR = os.path.join(POSIX_DIR, "rt")
POSIX_SPLIT_TREES = [os.path.join(POSIX_RT_DIR, "src"),
                     os.path.join(POSIX_DIR, "port", "src")]

_SPLIT_IMPORT = re.compile(r"^\s*import\s+sosposix\.linux\b")
_SPLIT_LINUX_NAME = re.compile(r"\bLinux\w*")
_SPLIT_NUMBER = re.compile(r"\b(?:SYS_|__NR_)\w*")
_SPLIT_RAW_MEMORY = re.compile(
    r"\b(?:UnsafePointer|UnsafeConstPointer|UnsafeMemory|UnsafeMmioReg)\b")
_SPLIT_EXTERN = re.compile(r'\bextern\s*"C"\s*\{')
_SPLIT_FUNC = re.compile(r"\bfunc\s+(\w+)")


def _split_blank(text):
    """`text` with its comments and the contents of its string literals
    replaced by spaces, newlines kept, so a match's line is the source's. The
    one string whose contents stay is `"C"`, the ABI of an `extern` block."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "//":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif two == "/*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.extend(c if c == "\n" else " " for c in text[i:end])
            i = end
        elif text[i] == '"':
            j = i + 1
            while j < n and text[j] != '"' and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            body = text[i + 1:j]
            out.append('"')
            out.extend(body if body == "C" else
                       (c if c == "\n" else " " for c in body))
            out.append('"')
            i = j + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _split_externs(text):
    """The functions the `extern "C"` blocks of blanked `text` declare, as
    (name, position)."""
    found = []
    for block in _SPLIT_EXTERN.finditer(text):
        depth = 1
        end = block.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        for func in _SPLIT_FUNC.finditer(text, block.end(), end):
            found.append((func.group(1), func.start(1)))
    return found


_SPLIT_UNSAFE = re.compile(r"\bunsafe\b")


def _split_saw_findings(trees, defined):
    """What the Saw under the `src/` directories `trees` breaks of the split's
    rules, as (findings, the number of files read), a finding being
    `path:line: text` with the path relative to the repository.

    A file outside `linux/` must not import `sosposix.linux`, name
    `LinuxSyscall` or any type beginning `Linux`, or name a `SYS_` or `__NR_`
    constant; a file of `core/` must not declare a foreign function musl
    defines (`defined`).

    The Linux front end (`linux/`) and a native export's module reach C
    memory through `cabi`'s views alone, and the check holds that for a
    native export's module only when the backend has one, which it does not
    yet. A function needs `unsafe` when its body or signature names, binds,
    receives or returns an unsafe-typed value (an `UnsafePointer`, an alias of
    one, what `Atomic.pointer()` answers) or touches an `unsafe static var`,
    so a file of `linux/` that holds the keyword `unsafe` anywhere, or spells
    an unsafe type, is refused; the spelled types are the message's hint.
    """
    files = []
    for tree in trees:
        for base, _dirs, names in sorted(os.walk(tree)):
            for name in sorted(names):
                if name.endswith(".saw"):
                    path = os.path.join(base, name)
                    with open(path) as f:
                        files.append((
                            path, os.path.relpath(path, tree).split(os.sep)[0],
                            _split_blank(f.read())))
    findings = []
    for path, part, text in files:
        shown = os.path.relpath(path, REPO_ROOT)

        def say(pos, message):
            findings.append(
                f"{shown}:{text.count(chr(10), 0, pos) + 1}: {message}")

        offset = 0
        for line in text.splitlines(keepends=True):
            if part != "linux":
                if _SPLIT_IMPORT.match(line):
                    say(offset, "imports sosposix.linux, which only "
                                "src/linux/ may")
                for m in _SPLIT_LINUX_NAME.finditer(line):
                    say(offset + m.start(),
                        f"names {m.group()}, a Linux name outside "
                        "src/linux/")
                for m in _SPLIT_NUMBER.finditer(line):
                    say(offset + m.start(),
                        f"names {m.group()}, a Linux number outside "
                        "src/linux/")
            else:
                for m in _SPLIT_RAW_MEMORY.finditer(line):
                    say(offset + m.start(),
                        f"makes {m.group()}: C memory is reached through "
                        "cabi's views alone")
                for m in _SPLIT_UNSAFE.finditer(line):
                    say(offset + m.start(),
                        "holds `unsafe`: a raw pointer or an unsafe static "
                        "(UnsafePointer and the like) is no part of src/"
                        "linux/, which reaches C memory through cabi's "
                        "views alone")
            offset += len(line)
        if part == "core":
            for func, pos in _split_externs(text):
                if func in defined:
                    say(pos, f"declares the foreign function {func}, "
                             "which musl defines")
    return findings, len(files)


def _llvm_tool(name, clang):
    """The LLVM tool `name`: beside `clang`, on PATH, or under a Homebrew
    prefix, in the order `_find_clang` looks."""
    for cand in (os.path.join(os.path.dirname(clang), name), name,
                 f"/opt/homebrew/opt/llvm/bin/{name}",
                 f"/usr/local/opt/llvm/bin/{name}"):
        path = shutil.which(cand) or (cand if os.path.exists(cand) else None)
        if path:
            return path
    raise ToolError(f"the split check needs {name} (next to clang, on PATH, "
                    "or in Homebrew's llvm)")


def _split_symbols(nm, flags, objects):
    """The names `nm` (`llvm-nm`) prints for `objects` under `flags`, as a
    set, from the POSIX format's first column."""
    names = set()
    for chunk in range(0, len(objects), 400):
        out = _run([nm, "-P", "-g", *flags, *objects[chunk:chunk + 400]])
        for line in out.stdout.splitlines():
            fields = line.split()
            if len(fields) >= 2 and not line.endswith(":"):
                names.add(fields[0])
    return names


def _split_sawc_clang():
    """The clang `sawc tools` names, which builds the glue as Blade does."""
    for line in _run(tc().sawc() + ["tools"]).stdout.splitlines():
        words = line.split(None, 1)
        if len(words) == 2 and words[0] == "clang":
            return words[1].strip()
    raise ToolError("`sawc tools` names no clang")


def _split_glue_object(source, out, clang):
    """Compile the glue file `source` to the object `out` with the backend's
    C flags and include directories (`posix/rt/Saw.toml`)."""
    with open(os.path.join(POSIX_RT_DIR, "Saw.toml"), "rb") as f:
        native = tomllib.load(f)["native"]["aarch64-unknown-none-elf"]
    os.makedirs(os.path.dirname(out), exist_ok=True)
    _run([clang, "--target=aarch64-unknown-none-elf", "-ffreestanding",
          "-fno-builtin", "-O2", *native["c-flags"],
          *(f"-I{os.path.join(POSIX_RT_DIR, d)}"
            for d in native["include-dirs"]),
          "-c", source, "-o", out])
    return out


def _split_glue_findings(objects, defined, nm):
    """What the C glue's objects (`objects`, by file name without `.c`) break:
    the symbols `core`'s and `support`'s leave undefined include none that
    musl defines, and `cabi`'s leave exactly `__errno_location`. A name with
    no object is not checked."""
    findings = []
    for name in ("core", "support"):
        if objects.get(name) is None:
            continue
        shown = os.path.relpath(objects[name], REPO_ROOT)
        for sym in sorted(_split_symbols(nm, ["-u"], [objects[name]])
                          & defined):
            findings.append(f"{shown}: undefined symbol {sym}, which musl "
                            f"defines: glue/{name}.c names no musl symbol")
    if objects.get("cabi") is not None:
        shown = os.path.relpath(objects["cabi"], REPO_ROOT)
        left = _split_symbols(nm, ["-u"], [objects["cabi"]])
        for sym in sorted(left - {"__errno_location"}):
            findings.append(f"{shown}: undefined symbol {sym}: the C "
                            "boundary names __errno_location and no other")
        if "__errno_location" not in left:
            findings.append(f"{shown}: undefined symbol __errno_location is "
                            "missing: the C boundary's one musl symbol")
    return findings


_GLUE_FILES = ("core", "cabi", "support")


def _check_posix_split(native, fixture=None, scratch=None, floor=False):
    """Hold what a check can of the backend's split: only `sosposix.linux`
    names Linux numbers and layouts, the core names no musl symbol, and the
    Linux front end and a native export's module reach C memory through
    `cabi`'s views (the module part is held once the backend has such a
    module; `_split_saw_findings` says what the net over raw pointers is).

    `native` is the `native/` directory of the build of `posix_start`'s image,
    holding musl's archive (`musl/`) and the backend's objects (`sosposix/`);
    the names musl defines are read from the first with `llvm-nm`: the archive
    is there whether Blade compiled its members or took it from its store,
    which leaves none of them. With no
    `fixture` the check reads the backend (the Saw under `posix/rt/src/` and
    `posix/port/src/`, and the objects of `glue/core.c`, `glue/cabi.c` and
    `glue/support.c` in `native`). `glue/support.c` is held like `core.c`: it
    is the runtime's C, which names no musl function. With a `fixture`, a
    directory of `posix/tests/split-check/`, it reads that tree as it reads
    the backend: its `src/` as the Saw, and the C of its `glue/` compiled to
    objects under `scratch` with the clang `sawc tools` names.

    On the backend, and on a fixture when `floor` is set, `src/core/` and
    `src/linux/` must each hold a Saw file, or a renamed or emptied directory
    would leave its rules reading nothing: a ToolError names the directory.
    Answers the findings, each naming a file and a line or a symbol, and a
    line that says how many Saw files and glue objects were read.
    """
    clang = _split_sawc_clang()
    nm = _llvm_tool("llvm-nm", clang)
    musl = os.path.join(native, "musl", "archive.a")
    if not os.path.isfile(musl):
        raise ToolError(f"the split check found no musl archive in {native}")
    defined = _split_symbols(nm, ["--defined-only"], [musl])
    objects = {}
    if fixture is None:
        trees = POSIX_SPLIT_TREES
        for name in _GLUE_FILES:
            found = glob.glob(os.path.join(native, "sosposix", f"*-{name}.o"))
            if len(found) != 1:
                raise ToolError(f"the split check found {len(found)} "
                                f"objects of glue/{name}.c in {native}")
            objects[name] = found[0]
    else:
        trees = [os.path.join(fixture, "src")]
        for name in _GLUE_FILES:
            source = os.path.join(fixture, "glue", f"{name}.c")
            objects[name] = (_split_glue_object(
                source, os.path.join(scratch, f"{name}.o"), clang)
                if os.path.exists(source) else None)
    for tree in trees:
        if not os.path.isdir(tree):
            if fixture is None:
                raise ToolError(f"the split check found no directory {tree}")
    if fixture is None or floor:
        for part in ("core", "linux"):
            directory = os.path.join(trees[0], part)
            if not glob.glob(os.path.join(directory, "**", "*.saw"),
                             recursive=True):
                raise ToolError(f"the split check found no Saw file under "
                                f"{os.path.relpath(directory, REPO_ROOT)}")
    findings, files = _split_saw_findings(
        [t for t in trees if os.path.isdir(t)], defined)
    findings += _split_glue_findings(objects, defined, nm)
    read = sum(1 for o in objects.values() if o is not None)
    return findings, f"{files} Saw files, {read} glue objects"


def _run_split_case(case, arch):
    """A `split_check` case: the check on the backend (green), or on the
    fixture `split_fixture` (red, as it must be, with every part of
    `expect_text` in one finding, or in the refusal of a `split_floor`
    fixture). Answers what a case answers."""
    name = case["name"]
    image = case["_child_images"][arch["name"]][0]
    built = _BUILD_DIRS.get(image)
    if built is None or not os.path.isdir(built):
        return (False, f"{CROSS} {name}  (the split check did not run)",
                [f"    the build directory of {image} is "
                 f"{'not recorded' if built is None else built + ' (gone)'}"])
    native = os.path.join(built, "native")
    fixture = case.get("split_fixture")
    parts = case.get("expect_text", [])
    try:
        findings, read = _check_posix_split(
            native,
            None if fixture is None else os.path.join(POSIX_SPLIT_DIR,
                                                      fixture),
            os.path.join(REPO_ROOT, ".build", "split-check", name),
            floor=bool(case.get("split_floor")))
    except ToolError as e:
        if case.get("split_floor") and all(p in str(e) for p in parts):
            return True, f"{CHECK} {name}  (refused, as it must be)", []
        return (False, f"{CROSS} {name}  (the split check did not run)",
                [f"    {line}" for line in str(e).splitlines()])
    if case.get("split_floor"):
        return (False, f"{CROSS} {name}  (the check read a tree with no "
                       "linux/ and did not refuse it)", [])
    if fixture is None:
        if findings:
            return (False, f"{CROSS} {name}  (the split is broken)",
                    [f"    {line}" for line in findings])
        return True, f"{CHECK} {name}  ({read})", []
    if not any(all(part in line for part in parts) for line in findings):
        return (False, f"{CROSS} {name}  (the check did not refuse the "
                       f"fixture with {parts!r})",
                [f"    {line}" for line in findings])
    return True, f"{CHECK} {name}  (refused, as it must be)", []


def _run_sosimage(builder, args, env=None):
    """Run the image builder; return what it printed.

    A failure is the builder's own message, which says what was refused or
    which tool failed and how; the command line that ran the builder adds
    nothing to it. `env` is the environment of a command that runs Blade
    (`_blade_env`), which Blade inherits through the builder.
    """
    return _run_sosimage_said(builder, args, env)[0]


def _run_sosimage_said(builder, args, env=None):
    """`_run_sosimage`, answering what the builder printed on its standard
    output and on its standard error."""
    env = _environ() if env is None else env
    _hold_blade_dir([builder, *args], env)
    label, same, equal = _sosimage_identity(args)
    with _command(f"sosimage {args[0]}", label, same, equal):
        proc = subprocess.run([builder, *args], capture_output=True,
                              text=True, env=env)
    if proc.returncode != 0:
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        raise ToolError(out or f"sosimage {args[0]} exited {proc.returncode} "
                               "and said nothing")
    return proc.stdout, proc.stderr


def _write_json(path, value):
    """Write `value` to `path` whole, by a rename: two builds of one tree
    write its profile at once, and each reads it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pending = f"{path}.{threading.get_ident()}"
    with open(pending, "w") as f:
        json.dump(value, f, indent=1)
        f.write("\n")
    os.replace(pending, path)


def _profile_description(arch, clang, lld, native, linker_script,
                         module_paths, kernel_c_args=(), flash=None,
                         blade=None):
    """A profile description: every fact about the board an image needs, and
    the Blade that builds its processes' packages. In a run with a build
    store the Blade and the sawc it names are the store's, over the run's."""
    sawc = tc().sawc()
    if _STORE is not None:
        sawc = buildstore.sawc_command(sawc)
        if blade is not None:
            stub = os.path.join(REPO_ROOT, ".build", "store", "blade")
            buildstore.write_stub(stub, blade)
            blade = stub
    profile = {
        "version": SOSIMAGE_SCHEMA_VERSION,
        "triple": arch["triple"],
        "word_bytes": 4 if arch["hex_width"] == 8 else 8,
        "sawc": sawc,
        "clang": clang,
        "lld": lld,
        "cc_args": list(arch["cc_args"]),
        "kernel_c_args": list(kernel_c_args),
        "target_cpu": arch.get("target_cpu") or "",
        "features": arch.get("features") or "",
        "module_paths": list(module_paths),
        "native": [{"source": src, "object": obj} for src, obj in native],
        "linker_script": linker_script,
    }
    if arch.get("kernel_optimize"):
        profile["kernel_optimize"] = arch["kernel_optimize"]
    if blade is not None:
        profile["blade"] = blade
    if flash is not None:
        profile["flash"] = flash
    return profile


def _gate_profile(arch, clang, lld, blade, build=None):
    """The profile description of one of the gate's `ARCHES`, written into
    its build directory, or into `build` when one is given, with the native
    units' objects beside it; returns its path.

    The native units are the HAL's: the board's `boot.S`, any assembly the
    architecture splits out of it (`hal_asm`), and the C every kernel links,
    `sink.c` from `hal_native` and the shared `support.c`.
    """
    dirs = arch_dirs(arch)
    build = build or dirs["build"]
    native = [(os.path.join(dirs["hal_board"], "boot.S"),
               os.path.join(build, "boot.o"))]
    for rel in arch["hal_asm"]:
        native.append((os.path.join(HAL_DIR, rel),
                       os.path.join(build,
                                    os.path.basename(rel).replace(".S", ".o"))))
    native.append((os.path.join(dirs["hal_native"], "sink.c"),
                   os.path.join(build, "sink.o")))
    native.append((os.path.join(RT_COMMON_C_DIR, "support.c"),
                   os.path.join(build, "support.o")))
    module_paths = [CORE_MODULE, f"hal={dirs['hal_kernel']}",
                    tc().module_path_arg("imgformat"), SOSRT_MODULE,
                    SOSABI_MODULE, SOSSTATSPAGE_MODULE, _kstats_module(),
                    *arch["hal_modules"]]
    path = os.path.join(build, "sosimage.profile.json")
    _write_json(path, _profile_description(
        arch, clang, lld, native,
        os.path.join(dirs["hal_board"], "virt.ld"), module_paths,
        kernel_c_args=arch.get("kernel_c_args", []), blade=blade))
    return path


def _kernel_mutate(case):
    """The rows of a case's `mutate` that change the kernel: those of the
    forms `(file, old, new)` and `(module, file, old, new)`."""
    return [row for row in case.get("mutate", ()) if row[0] != "package"]


def _package_mutate(case):
    """The rows of a case's `mutate` that change a package of the tree:
    `("package", path, file, old, new)`, `path` a package's directory under
    the tree and `file` one under it."""
    return [row for row in case.get("mutate", ()) if row[0] == "package"]


# The copy of the tree every changed copy is a clone of (`_pristine_tree`).
_PRISTINE = []
_PRISTINE_LOCK = threading.Lock()


def _pristine_tree():
    """A copy of the tree as this run found it, without what builds write in
    it, made once a run: a mutant's copy is a clone of it, one call and no
    bytes, and no build changes it under a copy being made."""
    with _PRISTINE_LOCK:
        if not _PRISTINE:
            tree = os.path.join(REPO_ROOT, ".build", "pristine")
            shutil.rmtree(tree, ignore_errors=True)
            os.makedirs(os.path.dirname(tree), exist_ok=True)
            _timed_copy("the tree", lambda: shutil.copytree(
                REPO_ROOT, tree, symlinks=True, copy_function=buildstore.clone,
                # A checkout's own working state stays behind: `.claude` holds
                # other worktrees and credentials, `.leadwork` working notes.
                ignore=shutil.ignore_patterns(".build", ".blade", ".git",
                                              ".sawtracker", ".toolchains",
                                              ".claude", ".leadwork",
                                              "__pycache__")))
            _PRISTINE.append(tree)
        return _PRISTINE[0]


# The trees `_case_tree` made, by case name, or the refusal of one it could not
# make, and the lock that makes each once.
_CASE_TREES = {}
_CASE_TREES_LOCK = threading.Lock()
_CASE_TREE_LOCKS = {}


def _case_tree(case):
    """The tree a case is built against: the tree itself, or for a case whose
    `mutate` has package rows, a copy of it made under the case's own build
    directory, `.build/pkg-mutants/NAME/tree`, with each row's edit made once
    in the copy. The copy holds every package of the tree, so a package that
    reaches the changed one by a `path` dependency, as every process that
    links `nsport` does, builds against the changed copy; its `.sawlang` link
    is the tree's. The tree itself is never touched. A row whose edit does not
    match exactly once is a `ToolError` naming the row."""
    rows = _package_mutate(case)
    if not rows:
        return REPO_ROOT
    name = case["name"]
    with _CASE_TREES_LOCK:
        lock = _CASE_TREE_LOCKS.setdefault(name, threading.Lock())
    with lock:
        if name not in _CASE_TREES:
            try:
                _CASE_TREES[name] = _changed_tree(name, rows)
            except ToolError as e:
                _CASE_TREES[name] = e
    made = _CASE_TREES[name]
    if isinstance(made, ToolError):
        raise made
    return made


def _changed_tree(name, rows):
    """Make the copy of the tree the mutant `name` builds against, with the
    edits of its package rows `rows` made, and answer its path."""
    tree = os.path.join(REPO_ROOT, ".build", "pkg-mutants", name, "tree")
    pristine = _pristine_tree()
    shutil.rmtree(os.path.dirname(tree), ignore_errors=True)
    os.makedirs(os.path.dirname(tree))
    _timed_copy(f"{name} tree", lambda: buildstore.clone(pristine, tree))
    for _, package, rel, old, new in rows:
        where = os.path.join(tree, package, rel)
        if not os.path.isfile(where):
            raise ToolError(f"mutant {name}: {package}/{rel} is no file "
                            "of the tree")
        with open(where) as f:
            text = f.read()
        if text.count(old) != 1:
            raise ToolError(f"mutant {name}: {package}/{rel} holds "
                            f"{text.count(old)} copies of {old!r}, not "
                            "one")
        with open(where, "w") as f:
            f.write(text.replace(old, new))
    # What the build store decides by which processes the edits reach.
    _write_json(os.path.join(os.path.dirname(tree), "edits.json"),
                sorted({os.path.normpath(os.path.join(package, rel))
                        for _, package, rel, _old, _new in rows}))
    return tree


def _case_passed(case, arch):
    """Delete what was built for `case` alone, which passed: a mutant's copy of
    the tree with every process built in it, made again if a later profile runs
    the case, and a described image's build directory. Kept until the run's end
    they are most of what it writes. A case that failed keeps both, to be
    looked at."""
    name = case["name"]
    if _package_mutate(case):
        # A refused edit leaves a tree too.
        with _CASE_TREES_LOCK:
            _CASE_TREES.pop(name, None)
        shutil.rmtree(os.path.join(REPO_ROOT, ".build", "pkg-mutants", name),
                      ignore_errors=True)
    if case.get("image_file"):
        shutil.rmtree(os.path.join(arch_dirs(arch)["build"], "images", name),
                      ignore_errors=True)


def _in_tree(path, tree):
    """`path`, a place in the tree, as the same place in `tree`."""
    if (tree == REPO_ROOT or not path.startswith(REPO_ROOT + os.sep)
            or path.startswith(tree + os.sep)):
        return path
    return os.path.join(tree, os.path.relpath(path, REPO_ROOT))


def _profile_in_tree(profile, tree, case):
    """A copy of the profile description `profile` that names the places of
    the tree (the HAL, the runtime, the root) as the same places of `tree`,
    beside the tree, and its path. What lies under the tree's `.build` stays,
    as the kernel's objects do, and so do the programs that build (`blade`,
    `sawc`), which are the run's."""
    with open(profile) as f:
        description = json.load(f)
    build = os.path.join(REPO_ROOT, ".build")

    def move(value):
        if isinstance(value, str):
            at = value.find(REPO_ROOT + os.sep)
            if at >= 0 and not value.startswith(build, at):
                return (value[:at] + tree
                        + value[at + len(REPO_ROOT):])
            return value
        if isinstance(value, list):
            return [move(v) for v in value]
        if isinstance(value, dict):
            return {k: move(v) for k, v in value.items()}
        return value

    out = os.path.join(os.path.dirname(tree),
                       f"{os.path.basename(profile)}")
    _write_json(out, {key: value if key in ("blade", "sawc") else move(value)
                      for key, value in description.items()})
    return out


def _case_kernel_key(case):
    """What names the kernel a case boots: its entry's path, or for a mutant
    case (`mutate`) the entry's path and the case's name, since its kernel is
    compiled from a changed copy of the core. Cases that make the same edits
    may share one kernel, compiled once, by naming it in `mutant_kernel`
    (`_kernel_entries` refuses a name two different edits share). A case that a
    description also states (`FROM_FILES`) has a kernel of its own, whose
    stats page is of the size the image states (`_sized_profile`)."""
    if _kernel_mutate(case):
        return f"{case['src']}#{case.get('mutant_kernel', case['name'])}"
    if case.get("_stats_page"):
        return f"{case['src']}#sized-{case['name']}"
    return case["src"]


def _kernel_object(arch, key):
    """Where one kernel entry's object goes: a path of its own per profile and
    entry (`key` is `_case_kernel_key`'s), since two compiles must never write
    one output. A sized kernel's is in a directory of its own under the name
    the entry's has, since the image it is linked into holds that name."""
    src, _, mutant = key.partition("#")
    rel = os.path.relpath(src, REPO_ROOT)
    stem = os.path.splitext(rel)[0].replace(os.sep, "-")
    if mutant.startswith("sized-"):
        return os.path.join(arch_dirs(arch)["build"], "kernels", mutant,
                            f"{stem}.o")
    if mutant:
        stem = f"{stem}-mutant-{mutant}"
    return os.path.join(arch_dirs(arch)["build"], "kernels", f"{stem}.o")


def _mutant_profile(arch, profile, case):
    """A copy of `profile`, in the case's own directory, whose `kcore` is a
    copy of the core, and whose `hal` is a copy of the profile's HAL module
    where an edit names it, with the case's `mutate` edits made: a list of
    (file under `kernel/core`, text, replacement) or of (module, file under
    that module's directory, text, replacement) with the module `kcore`,
    `hal` or `sosabi` (the kernel's copy alone: userspace is built against the
    tree's), each text found once. A mutant case holds the same expectations as
    the case it mutates and must be red (`expect_red`), which proves the
    expectations see the change. Only a module's Saw is compiled again: an
    edit to the HAL names `lib.saw`, since the native units are the
    profile's."""
    base = os.path.join(arch_dirs(arch)["build"], "mutants", case["name"])
    shutil.rmtree(base, ignore_errors=True)
    copies = {"kcore": os.path.join(base, "core")}
    shutil.copytree(CORE_DIR, copies["kcore"])
    for edit in _kernel_mutate(case):
        module, rel, old, new = edit if len(edit) == 4 else ("kcore", *edit)
        if module not in copies:
            if module == "hal":
                source = arch_dirs(arch)["hal_kernel"]
            elif module == "sosabi":
                source = SOSABI_DIR
            elif module == "sosstatspage":
                source = SOSSTATSPAGE_DIR
            else:
                raise ToolError(f"mutant {case['name']}: no module {module!r}")
            copies[module] = os.path.join(base, module)
            shutil.copytree(source, copies[module])
        path = os.path.join(copies[module], rel)
        with open(path) as f:
            text = f.read()
        if text.count(old) != 1:
            raise ToolError(f"mutant {case['name']}: {rel} holds "
                            f"{text.count(old)} copies of {old!r}, not one")
        with open(path, "w") as f:
            f.write(text.replace(old, new))
    with open(profile) as f:
        description = json.load(f)
    if "hal" in copies:
        # The profile says whose copy its `hal` is, which the builder's board
        # check holds to the board's own directory.
        description["hal_copy_of"] = next(
            m.partition("=")[2] for m in description["module_paths"]
            if m.partition("=")[0] == "hal")
    description["module_paths"] = [
        f"{m.partition('=')[0]}={copies[m.partition('=')[0]]}"
        if m.partition("=")[0] in copies else m
        for m in description["module_paths"]]
    out = os.path.join(base, "sosimage.profile.json")
    _write_json(out, description)
    return out


def _sized_profile(arch, profile, case):
    """A copy of `profile` whose `kstats` is the module the image builder wrote
    for the case's description (`_place_from_files`), which has a row for each
    process body the image states. The kernel compiled from it is the one the
    builder compiles for the image."""
    page = case["_stats_page"].get(arch["name"])
    if page is None:
        return profile
    with open(profile) as f:
        description = json.load(f)
    description["module_paths"] = [
        f"kstats={page}" if m.startswith("kstats=") else m
        for m in description["module_paths"]]
    out = os.path.join(os.path.dirname(page), "sized.profile.json")
    _write_json(out, description)
    return out


def _kernel_entries(cases):
    """The kernels `cases` boot, in order: each kernel's key and the first
    case that names it. Two mutants that name one kernel (`mutant_kernel`) and
    make different edits are a `ToolError` naming both, since the second would
    boot the first's."""
    by_key = {}
    for case in cases:
        key = _case_kernel_key(case) if "name" in case else case["src"]
        first = by_key.setdefault(key, case)
        if "#" in key and _kernel_mutate(case) != _kernel_mutate(first):
            raise ToolError(f"mutants {first['name']} and {case['name']} name "
                            "one kernel and make different edits")
    return by_key


def _check_smoke_order(runner=None):
    """Hold the order and the pool of a board smoke's work, each in a process
    of its own that imports `runner` (the runner, or a copy for a red case):

    - The order a pool starts the cases in (`_start_order`), by a table: the
      cases that hang first, then the rest as listed, last the ones that run
      alone, and one that hangs and runs alone with them; ties keep the
      list's order. The report's order is the list's (`_map_ordered`'s
      `order`), whatever the start.
    - The kernels of every set of keys are compiled in one pool: with two
      sets of one entry each, both compiles are at work at once, and an entry
      that fails is named by its set and its key, the other entries
      compiled."""
    runner = runner or os.path.abspath(__file__)
    order = '''
cases = [dict(n=name, **kw) for name, kw in (
    ("a", {}), ("b", {"alone": 1}), ("c", {"hangs": 1}), ("d", {}),
    ("e", {"alone": 1, "hangs": 1}), ("f", {"hangs": 1}))]
got = r._start_order(cases, lambda c: "alone" in c, lambda c: "hangs" in c)
print("start", "".join(cases[at]["n"] for at in got))
seen = []
def work(item):
    seen.append(item)
    time.sleep(0.3)
    return item
out = list(r._map_ordered(2, "uvwxyz", work, None, [5, 4, 3, 2, 1, 0]))
print("yielded", "".join(out), "started", "".join(sorted(seen[:2])))
'''
    pool = '''
import threading
inside, peak, lock = [0], [0], threading.Lock()
both = threading.Event()
def fake(builder, args):
    with lock:
        inside[0] += 1
        peak[0] = max(peak[0], inside[0])
        if inside[0] == 2:
            both.set()
    both.wait(5)
    with lock:
        inside[0] -= 1
    if args[2].endswith("bad.saw"):
        raise r.ToolError("it is refused")
r._run_sosimage = fake
r._kernel_object = lambda arch, key: "/dev/null/" + key.replace("/", "_")
r.os.makedirs = lambda *a, **k: None
got = r._build_kernel_sets("builder", [
    ("one", "p1", {"name": "x"}, [{"src": "a/good.saw"}]),
    ("two", "p2", {"name": "y"}, [{"src": "b/bad.saw"}])], 2)
print("peak", peak[0], {k: {s: str(f) for s, f in v.items()}
                        for k, v in got.items()})
'''
    said = _in_runner(runner, order, timeout=30)
    if "start cfadbe" not in said:
        raise ToolError("the cases were not started in the order of hanging, "
                        f"the rest, alone: {said.strip()[-300:]}")
    if "yielded uvwxyz started yz" not in said:
        raise ToolError("the results were not in the cases' order, or the "
                        f"start was not the one given: {said.strip()[-300:]}")
    said = _in_runner(runner, pool, timeout=30)
    if "peak 2 " not in said:
        raise ToolError("the kernels of two sets of keys were not at work "
                        f"together: {said.strip()[-300:]}")
    if ("{'one': {'a/good.saw': 'None'}, 'two': {'b/bad.saw': "
            "'it is refused'}}") not in said:
        raise ToolError("a kernel's failure was not named by its set and its "
                        f"key: {said.strip()[-300:]}")


def _check_smoke_order_red():
    """`_check_smoke_order`'s red cases: alone cases first, a pool that starts
    in the list's order, a pool for each set, and a failure lost."""
    _red_cases(_check_smoke_order, [
        ("order_alone_first",
         "        return 2 if alone(case) else 0 if hangs(case) else 1\n",
         "        return 0 if alone(case) else 0 if hangs(case) else 1\n",
         "were not started in the order"),
        ("order_ignored",
         "        for at in (range(len(items)) if order is None else order):\n",
         "        for at in range(len(items)):\n",
         "not the one given"),
        ("pool_per_set",
         "_map_ordered(jobs, work, compile_entry,\n",
         "_map_ordered(1, work, compile_entry,\n",
         "were not at work together"),
        ("pool_failure_lost",
         "[item[3]] = failure\n    return failures",
         "[item[3]] = None\n    return failures",
         "was not named by its set")])


def _check_kernel_entries(entries=_kernel_entries):
    """Hold `_kernel_entries` to its rule: mutants that name one kernel and
    make the same edits share it, mutants that name none have one each, and
    two that name one and differ, in an edit or in how many they make, are
    refused by name."""
    def mutant(name, *edits, kernel="shared"):
        case = {"name": name, "src": "main.saw", "mutate": list(edits)}
        return dict(case, mutant_kernel=kernel) if kernel else case

    one, other = ("a.saw", "x", "y"), ("a.saw", "x", "z")
    clean = {"name": "clean", "src": "main.saw"}
    got = {key: case["name"] for key, case in entries(
        [clean, mutant("first", one), mutant("second", one),
         mutant("third", other, kernel=None)]).items()}
    want = {"main.saw": "clean", "main.saw#shared": "first",
            "main.saw#third": "third"}
    if got != want:
        raise ToolError(f"mutants of the same edits: the kernels are {got}, "
                        f"not {want}")
    for second in ([other], [one, other], [other, one]):
        try:
            entries([clean, mutant("first", one), mutant("second", *second)])
        except ToolError as e:
            if "mutants first and second name one kernel" not in str(e):
                raise
        else:
            raise ToolError("two mutants that name one kernel and make "
                            f"different edits ({second}) were not refused")


def _check_kernel_entries_red():
    """`_check_kernel_entries`'s red cases: entries that take the second
    mutant for the first, and entries that refuse the same edits twice."""
    def by_name_alone(cases):
        by_key = {}
        for case in cases:
            by_key.setdefault(_case_kernel_key(case), case)
        return by_key

    def one_each(cases):
        by_key = _kernel_entries(cases)
        named = [c["name"] for c in cases if c.get("mutant_kernel")]
        if len(named) > 1:
            raise ToolError(f"mutants {named[0]} and {named[1]} name one "
                            "kernel and make different edits")
        return by_key

    for broken, want in ((by_name_alone, "were not refused"),
                         (one_each, "mutants first and second name one")):
        try:
            _check_kernel_entries(broken)
        except ToolError as e:
            if want not in str(e):
                raise ToolError("the shared kernels' check refused a broken "
                                f"rule for another reason: {e}") from e
        else:
            raise ToolError("the shared kernels' check passed a broken rule: "
                            f"{broken.__name__}")


def _build_kernels(builder, profile, arch, cases, jobs):
    """`sosimage kernel` once for each entry `cases` use; return each entry's
    failure, or None for one that compiled.

    The compiles run `jobs` at a time and print nothing: an entry that fails
    is reported by each case that boots it, with the builder's message.
    """
    return _build_kernel_sets(builder, [(None, profile, arch, cases)],
                              jobs)[None]


def _build_kernel_sets(builder, sets, jobs):
    """`sosimage kernel` once for each entry of each of `sets`, `(label,
    profile, arch, cases)`, in one pool: the entries of every set are at work
    together, `jobs` at a time. Returns, for each label, each entry's failure
    or None. Each set's entries are read first (`_kernel_entries`), so that a
    refusal of them is raised before anything is compiled.

    A set's own state is in its arch's build directory (the kernel's object,
    a mutant's copy of the core and its profile), which no other set shares,
    and an entry that two sets compile the same is the build store's to make
    once (`buildstore`'s `one_compiles`)."""
    work = []
    for label, profile, arch, cases in sets:
        by_key = _kernel_entries(cases)
        work += [(label, profile, arch, key, case)
                 for key, case in by_key.items()]

    def compile_entry(item):
        _label, profile, arch, key, case = item
        src = key.partition("#")[0]
        out = _kernel_object(arch, key)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        try:
            with _unit("kernel compiles"):
                use = profile
                if "#" in key:
                    use = (_mutant_profile if _kernel_mutate(case)
                           else _sized_profile)(arch, profile, case)
                _run_sosimage(builder, ["kernel", use, src, out])
            return None
        except ToolError as e:
            return e

    failures = {label: {} for label, *_ in sets}
    for item, failure in zip(work, _map_ordered(jobs, work, compile_entry,
                                                "kernel compiles")):
        failures[item[0]][item[3]] = failure
    return failures


def _image_description(case, arch, kernel_obj, output, flash=None,
                       link_args=(), board_limits=None):
    """The image description of one case on one profile. A case whose
    `limits` is `BOARD_LIMITS` states its board's defaults, `board_limits`
    (`_board_defaults`), or none when the board has none."""
    dirs = arch_dirs(arch)
    name = case["name"]
    image = dict(version=SOSIMAGE_SCHEMA_VERSION, name=name, kernel=kernel_obj,
                 staging=os.path.join(dirs["build"], f"{name}.image"),
                 output=output)
    if case.get("asm"):
        image["asm"] = os.path.join(dirs["tests"], case["asm"])
    if case.get("child_asm"):
        image["child_asm"] = os.path.join(dirs["tests"], case["child_asm"])
    if case.get("root_pkg"):
        image["root_image"] = case["_root_image"][arch["name"]]
    if case.get("children"):
        image["children"] = list(case["_child_images"][arch["name"]])
    if "slots" in arch:
        kids = (len(case["children"]) if case.get("children")
                else 1 if case.get("child_asm") else 0)
        image["slots"] = [{"base": arch["slots"][0] + i * TEST_SLOT_LEN,
                           "len": TEST_SLOT_LEN} for i in range(kids)]
        image["processes"] = TEST_PROCESSES
    if needs_region_table(case):
        image["regions"] = {"flags": boot_flags(case),
                            "rows": _region_row_specs(case, arch)}
    if case.get("limits") == BOARD_LIMITS:
        if board_limits is not None:
            image["limits"] = board_limits
    elif case.get("limits"):
        # A case's limits may be a function of the profile, for numbers that
        # differ by board.
        limits = case["limits"]
        image["limits"] = limits(arch) if callable(limits) else limits
    if link_args:
        image["link_args"] = list(link_args)
    if flash is not None:
        image["flash"] = flash
    return image


def _link_image(builder, profile, case, arch, output, flash=None,
                link_args=(), payload=None):
    """Write a case's image description into its staging directory and have
    the builder link it; return what the builder printed.

    A `slab_block` case's payload is its hand-made table, written into the
    staging directory from the kernel's own slab sizes (`_slab_block_asm`).
    Any other payload the caller writes is `payload`, the assembly's text,
    written there as `payload.S`; so is a case's `asm` with the symbols its
    `asm_set` defines (name to number) ahead of it.
    """
    kernel_obj = _kernel_object(arch, _case_kernel_key(case))
    board_limits = None
    if case.get("limits") == BOARD_LIMITS:
        board_limits = _board_defaults(builder, arch, kernel_obj)
    description = _image_description(case, arch, kernel_obj, output, flash,
                                     link_args, board_limits)
    if case.get("asm_set"):
        # The case's symbols, ahead of the fixture that reads them.
        with open(description["asm"]) as f:
            payload = "".join(f"    .equ {name}, {value}\n" for name, value
                              in case["asm_set"].items()) + f.read()
    if payload is not None:
        os.makedirs(description["staging"], exist_ok=True)
        path = os.path.join(description["staging"], "payload.S")
        with open(path, "w") as f:
            f.write(payload)
        description["asm"] = path
    if case.get("slab_block"):
        os.makedirs(description["staging"], exist_ok=True)
        payload = os.path.join(description["staging"], "slab_block.S")
        with open(payload, "w") as f:
            f.write(_slab_block_asm(case, arch,
                                    _slab_facts(builder, kernel_obj)))
        description["asm"] = payload
    path = os.path.join(description["staging"], "image.json")
    _write_json(path, description)
    if case.get("script_without_slab_gathering"):
        profile = _profile_without_slab_gathering(profile,
                                                  description["staging"])
    if case.get("native_mutate"):
        profile = _profile_with_native_mutation(builder, profile, case,
                                                description["staging"])
    return _run_sosimage(builder, ["link", profile, path])


def _profile_with_native_mutation(builder, profile, case, staging):
    """A copy of `profile`'s description, in `staging`, whose native units
    are compiled again in `staging` with the case's `native_mutate` edits
    made: a list of (file name of a native unit, text, replacement), each text
    found once. The case links against these objects and the kernel it names,
    so the edit is a slip in the HAL's assembly or C alone. A mutant case holds
    the clean case's expectations and must be red (`expect_red`). Every unit's
    object is moved into `staging`, so no other case's link reads one that is
    being written."""
    with open(profile) as f:
        description = json.load(f)
    native_dir = os.path.join(staging, "native_mutant")
    shutil.rmtree(native_dir, ignore_errors=True)
    os.makedirs(native_dir)
    units = []
    for unit in description["native"]:
        name = os.path.basename(unit["source"])
        source = os.path.join(native_dir, name)
        shutil.copyfile(unit["source"], source)
        units.append(dict(source=source,
                          object=os.path.join(native_dir, name + ".o")))
    for rel, old, new in case["native_mutate"]:
        unit = next((u for u in units
                     if os.path.basename(u["source"]) == rel), None)
        if unit is None:
            raise ToolError(f"mutant {case['name']}: no native unit {rel!r}")
        with open(unit["source"]) as f:
            text = f.read()
        if text.count(old) != 1:
            raise ToolError(f"mutant {case['name']}: {rel} holds "
                            f"{text.count(old)} copies of {old!r}, not one")
        with open(unit["source"], "w") as f:
            f.write(text.replace(old, new))
    description["native"] = units
    out = os.path.join(native_dir, "sosimage.profile.json")
    _write_json(out, description)
    _run_sosimage(builder, ["native", out])
    return out


def _profile_without_slab_gathering(profile, staging):
    """A copy of `profile`'s description, in `staging`, whose linker script is
    a copy of the board's without the rule that gathers `.bss.sos_slab*`;
    returns its path. The board's script is the one that is read, so a script
    that stops carrying the rule fails here rather than passing quietly."""
    with open(profile) as f:
        description = json.load(f)
    with open(description["linker_script"]) as f:
        lines = f.readlines()
    kept = [line for line in lines if line.strip() != "*(.bss.sos_slab*)"]
    if len(kept) != len(lines) - 1:
        raise ToolError(f"{description['linker_script']} does not carry "
                        "exactly one `*(.bss.sos_slab*)` rule")
    script = os.path.join(staging, "no_slab_gathering.ld")
    with open(script, "w") as f:
        f.writelines(kept)
    description["linker_script"] = script
    path = os.path.join(staging, "profile_no_slab_gathering.json")
    _write_json(path, description)
    return path


# What `sosimage slabs` says about each compiled kernel object, read once per
# object: the cases of one profile link in parallel and share it.
_SLAB_FACTS = {}
_SLAB_FACTS_LOCK = threading.Lock()


def _slab_facts(builder, kernel_obj):
    """The kernel object's slab kinds, quota defaults and numbers, as the
    image builder reads them (`sosimage slabs`): a dict with `slabs` (name ->
    {kind, floor, unit, align}), `quotas` (name -> {kind, default}) and
    `limits` (name -> number)."""
    with _SLAB_FACTS_LOCK:
        if kernel_obj in _SLAB_FACTS:
            return _SLAB_FACTS[kernel_obj]
    printed = _run_sosimage(builder, ["slabs", kernel_obj])
    facts = {"slabs": {}, "quotas": {}, "limits": {}}
    for line in printed.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0] == "limits":
            facts["limits"] = {k: int(v) for k, v in
                               (w.split("=") for w in words[1:])}
        elif words[0] == "quota":
            facts["quotas"][words[1]] = {k: int(v) for k, v in
                                         (w.split("=") for w in words[2:])}
        else:
            facts["slabs"][words[0]] = {k: int(v) for k, v in
                                        (w.split("=") for w in words[1:])}
    with _SLAB_FACTS_LOCK:
        _SLAB_FACTS[kernel_obj] = facts
    return facts


# What `sosimage defaults` printed for each (kernel object, board), read once:
# the cases of one profile link in parallel and share it.
_BOARD_DEFAULTS = {}
_BOARD_DEFAULTS_LOCK = threading.Lock()


def _board_defaults(builder, arch, kernel_obj):
    """The profile's board's `[limits.default]`, planned against the kernel
    object as an image stating no limits of its own is (`sosimage
    defaults`): the `limits` object of an image description, or None for a
    board that states none. A default that breaks a bound or a derivation is
    the builder's refusal, naming the file, and so a `ToolError`."""
    board = os.path.join(HAL_DIR, arch["name"], "board.toml")
    key = (kernel_obj, board)
    with _BOARD_DEFAULTS_LOCK:
        if key in _BOARD_DEFAULTS:
            return _BOARD_DEFAULTS[key]
    limits = json.loads(_run_sosimage(builder, ["defaults", kernel_obj, board]))
    with _BOARD_DEFAULTS_LOCK:
        _BOARD_DEFAULTS[key] = limits
    return limits


def _check_tree(builder, profile, board_dir, kernel_obj, staging):
    """Hold every description in the tree to the board in `hal/<board_dir>/`
    and its kernel object (`sosimage check-tree`): each declaration to every
    board it runs on and to this board's kernel, each image for this board
    read and bound. A refusal names the file, and is a `ToolError`."""
    _run_sosimage(builder, ["check-tree", profile, REPO_ROOT,
                            os.path.join(HAL_DIR, board_dir, "board.toml"),
                            kernel_obj, staging])


# The slab block's magic, mirroring `kernel/core/areas.saw`'s
# `SLAB_BLOCK_MAGIC`: 'S','L','A','B' read little-endian.
SLAB_BLOCK_MAGIC = 0x42414C53


def _slab_block_asm(case, arch, facts):
    """A `slab_block` case's payload: a whole region table, with a hand-made
    slab block after its rows and the storage its areas name, as assembly. It
    writes what the image builder would refuse to, so the kernel's own stops
    are what the case meets.

    The spec (`case["slab_block"]`) is a dict:

      `version`  the table's version, when it is not `REGION_TABLE_VERSION`
      `table_magic`, `table_flags`, `row_count`  the table's magic, its boot
                 flags and the count its header states, when they are not the
                 table's, the case's and the rows'
      `table_bytes`  write only this many bytes of the table's header, and
                 nothing after them
      `rows`     rows in the table, before the block: a count of zero-length
                 `Ram` rows, or a list of rows, each a dict with `base` (a
                 number or a symbol expression) or `root_offset`
                 (from where root's region begins), `len` and `kind` (a
                 `REGION_KIND_*` number, `Ram` by default)
      `quotas`   quota defaults by name; the others are the compiled ones
      `root_blocks`  the handle blocks the header gives root's table (0)
      `areas`    a list of areas, each a dict: `kind` (a slab kind's name) or
                 `kind_raw` (any number); `slots`, the slots it holds, or
                 `len`, its length in bytes; `extra`, bytes added to the
                 length; and where its base is. By default that is storage
                 of its own, a slab section (`.bss.sos_slab*`, inside the
                 kernel's slab region; a plain `.bss` static with `place:
                 "bss"`, or a `.data` section with `place: "data"`, both
                 outside it) holding `storage` bytes (the length, unless
                 stated), `pad` bytes of which come before the base, and the
                 base `skew` bytes past its aligned start. Otherwise `at` is
                 a symbol expression (`"_arena_start"`, `"_sos_hand0 - 32"`,
                 area 0's base being `_sos_hand0`), or `base` a literal, and
                 nothing is linked, unless `reserve` names a number of bytes
                 of slab section to link anyway
      `count`    the header's area count, when it is not the list's length
      `magic`    the block's magic, when it is not the block's
      `header_only`  write only the block's first 8 bytes
      `tail`     zero bytes written after the last area

    Any number may be a function of `facts` (`_slab_facts`), for one that is
    the kernel's: `lambda f: f["limits"]["domains"] + 1`.

    Each area's storage, in a section of its own, is gathered into the slab
    region in link order, and the payload's object follows the kernel's:
    the last one ends at `_sos_slabs_end`.
    """
    spec = case["slab_block"]
    wide = arch["hex_width"] != 8

    def value(v):
        return v(facts) if callable(v) else v

    def word64(expr):
        if wide or isinstance(expr, int):
            return [f"    .8byte {expr}"]
        return [f"    .4byte {expr}", "    .4byte 0"]

    rows = spec.get("rows", 0)
    if isinstance(rows, int):
        rows = [{"base": 0, "len": 0}] * rows
    lines = ["/* GENERATED by tools/sos_runner.py: a hand-made slab block */",
             "    .section .regions, \"a\", @progbits",
             "    .balign 8",
             f"    .4byte {spec.get('table_magic', REGION_TABLE_MAGIC):#010x}",
             f"    .2byte {spec.get('version', REGION_TABLE_VERSION)}",
             f"    .byte  {spec.get('row_count', len(rows))}",
             f"    .byte  {spec.get('table_flags', boot_flags(case))}"]
    if "table_bytes" in spec:
        header = struct.pack("<IHBB", REGION_TABLE_MAGIC, REGION_TABLE_VERSION,
                             len(rows), boot_flags(case))
        return "\n".join(lines[:3] + ["    .byte  " + ", ".join(
            str(b) for b in header[:spec["table_bytes"]]), ""])
    for row in rows:
        base = (arch["root_region"][0] + row["root_offset"]
                if "root_offset" in row else value(row["base"]))
        lines += word64(base) + word64(value(row["len"]))
        lines += [f"    .byte  {row.get('kind', REGION_KIND_RAM)}, "
                  "0, 0, 0, 0, 0, 0, 0"]
    areas = [] if spec.get("header_only") else spec.get("areas", [])
    lines += [f"    .4byte {value(spec.get('magic', SLAB_BLOCK_MAGIC)):#010x}",
              f"    .4byte {value(spec.get('count', len(areas)))}"]
    if not spec.get("header_only"):
        quotas = dict(spec.get("quotas", {}))
        for name, q in sorted(facts["quotas"].items(),
                              key=lambda kv: kv[1]["kind"]):
            lines.append(f"    .4byte {value(quotas.pop(name, q['default']))}")
        if quotas:
            raise ToolError(f"case {case['name']!r}: `slab_block` names "
                            f"quotas the kernel has not: {sorted(quotas)}")
        lines.append(f"    .4byte {value(spec.get('root_blocks', 0))}")
        lines.append("    .4byte 0")
    storage = []
    for i, area in enumerate(areas):
        if "kind" in area:
            slab = facts["slabs"][area["kind"]]
            kind, unit, align = slab["kind"], slab["unit"], slab["align"]
        else:
            kind, unit, align = value(area["kind_raw"]), 1, 16
        if "len" in area:
            length = value(area["len"])
        else:
            length = value(area.get("slots", 1)) * unit
        length += area.get("extra", 0)
        skew = area.get("skew", 0)
        pad = value(area.get("pad", 0))
        label = f"_sos_hand{i}"
        literal = None
        if "base" in area:
            literal = value(area["base"])
        elif "at" in area:
            base = value(area["at"])
        else:
            base = f"{label} + {skew}" if skew else label
            # `storage` links fewer bytes than the length says, for an area
            # the kernel refuses before its bytes matter.
            reserve = max(area.get("storage", length + skew), 1)
            if area.get("place") == "data":
                section = [f"    .section .data.sos_hand{i}, \"aw\", "
                           "@progbits", f"    .balign {align}"]
                fill = ".zero"
            else:
                # `bss` is an ordinary static of the kernel's, outside the
                # slab region; the default is a slab section, inside it.
                name = "sos_hand" if area.get("place") == "bss" \
                    else "sos_slab_hand"
                section = [f"    .section .bss.{name}{i}, \"aw\", "
                           "@nobits", f"    .balign {align}"]
                fill = ".skip"
            if pad:
                section.append(f"    {fill} {pad}")
            storage += section + [f"{label}:", f"    {fill} {reserve}"]
        if "reserve" in area:
            # Slab-region storage of its own for an area placed `at` a symbol;
            # nothing refers to it, so `R` keeps the link from collecting it.
            storage += [f"    .section .bss.sos_slab_room{i}, \"awR\", "
                        "@nobits", f"    .balign {align}",
                        f"    .skip {value(area['reserve'])}"]
        lines += [f"    /* area {i}: {area.get('kind', kind)} */",
                  f"    .4byte {kind}", "    .4byte 0"]
        if literal is not None:
            lines += [f"    .8byte {literal:#x}"]
        else:
            lines += word64(base)
        lines += [f"    .8byte {length}"]
    if spec.get("tail"):
        lines.append(f"    .zero {spec['tail']}")
    return "\n".join(lines + [""] + storage + [""])


def _qemu_args(arch, case=None):
    """The machine arguments of a gate case's QEMU: the profile's own, with
    the case's `cpu` in place.

    `cpu` is a value per profile name; it replaces the value after the
    profile's `-cpu`, or adds `-cpu` where the profile names none, and a
    profile it does not name keeps the profile's own.

    QEMU's `-seed` is refused, here and so in every command a gate case builds
    (`_run_qemu`, `_net_command`): it makes a boot's host-entropy sources
    repeat, which would hide a kernel that draws the same on every boot from
    `random_boots_differ`. A `-seed` in the profile's arguments or in the
    case's is a `ToolError`, the case's build error.
    """
    args = list(arch["qemu_args"])
    cpu = (case or {}).get("cpu", {}).get(arch.get("cpu_key", arch["name"]))
    if cpu is not None:
        if "-cpu" in args:
            args[args.index("-cpu") + 1] = cpu
        else:
            args += ["-cpu", cpu]
    args += list((case or {}).get("qemu_args", ()))
    if any(_is_qemu_seed(a) for a in args):
        raise ToolError("QEMU's -seed is refused: it makes a boot's "
                        "entropy sources repeat")
    return args


def _is_qemu_seed(arg):
    """Whether `arg` is QEMU's `-seed` option in any spelling QEMU takes or
    might: one leading dash or two, alone or with `=VALUE`."""
    if not arg.startswith("-"):
        return False
    name = arg.lstrip("-")
    return name == "seed" or name.startswith("seed=")


def _check_split_build_dir():
    """Hold `_run_split_case` to reading only a build directory a build
    recorded: an image no build recorded, and one whose recorded directory
    is gone, are each refused by name before anything is read."""
    with tempfile.TemporaryDirectory() as scratch:
        image = os.path.join(scratch, "child0.sosimg")
        case = {"name": "split-dir-check",
                "_child_images": {"arm64": [image]}}
        for recorded, want in ((None, "not recorded"),
                               (os.path.join(scratch, "build-gone"),
                                "(gone)")):
            if recorded is not None:
                _BUILD_DIRS[image] = recorded
            try:
                passed, _row, lines = _run_split_case(case, {"name": "arm64"})
            finally:
                _BUILD_DIRS.pop(image, None)
            if passed or not any(want in line for line in lines):
                raise ToolError("the split check read a build directory "
                                f"that is {want}")


# The regions the cases that link a POSIX program at a fixed region are placed
# in, by profile: a POSIX image (musl, the backend and the Saw runtime's arena)
# is larger than the default child region holds. The profile's own numbers
# stay the gate's everywhere else, so a case that is not a spawner-based POSIX
# case is placed exactly as before. The pool moves with the region, to the
# first address past it.
POSIX_REGIONS = {
    "arm64": {"child_region_len": 0x60000, "pool_base": 0x420A0000},
}


def _posix_region_case(case):
    """Whether `case` links its POSIX program into the profile's fixed child
    region (the test spawner's cases), and so takes `POSIX_REGIONS`."""
    # A mutant's package is the copy of the tree's under its own directory.
    root = case.get("root_pkg") or ""
    return os.path.normpath(root).endswith(
        os.path.join("posix", "tests", "spawner"))


def _arch_with_region(arch, regions, children):
    """`arch` with the child region and pool of `regions` for its profile, or
    `arch` itself when `regions` has none. The `children` regions it holds
    must end before the pool begins, or the run is refused naming both."""
    over = regions.get(arch["name"])
    if over is None:
        return arch
    derived = dict(arch, **over)
    base = derived["child_region_base"]
    length = _child_region_len(derived)
    if base + max(children, 1) * length > derived["pool_base"]:
        raise ToolError(
            f"{arch['name']}: {max(children, 1)} child region(s) of "
            f"{length:#x} bytes from {base:#x} reach the pool at "
            f"{derived['pool_base']:#x}")
    return derived


def _check_arch_regions():
    """Hold `_arch_with_region` to its rule: the POSIX regions of every
    profile that has them fit one child before the pool, and a region that
    would overlap the pool is refused, naming the pool."""
    for arch in ARCHES:
        derived = _arch_with_region(arch, POSIX_REGIONS, 1)
        if arch["name"] in POSIX_REGIONS and \
                derived["pool_base"] == arch["pool_base"]:
            raise ToolError(f"{arch['name']}: the POSIX regions did not "
                            "move the pool")
        if arch["name"] not in POSIX_REGIONS and derived is not arch:
            raise ToolError(f"{arch['name']}: a profile with no POSIX "
                            "regions was changed")
    for name, over in POSIX_REGIONS.items():
        arch = next(a for a in ARCHES if a["name"] == name)
        try:
            _arch_with_region(arch, {name: dict(over, pool_base=over["pool_base"] - 1)}, 1)
        except ToolError as e:
            if "reach the pool" not in str(e):
                raise ToolError(f"{name}: an overlapping region was refused "
                                f"without naming the pool: {e}")
            continue
        raise ToolError(f"{name}: a region that overlaps the pool was taken")


def _check_build_sharing():
    """Hold the rules of `_share_key` and `_same_image`, each by a case that
    must come out as stated: a role's name alone does not change the key;
    another input file's bytes, another input, a plan, another profile,
    another placement, an input from the environment and a variable of the
    build's own each do; a case that reads its role's own ELF keeps its roles
    unshared; and an image that is not the one a build made is refused."""
    arch = ARCHES[0]
    with tempfile.TemporaryDirectory() as scratch:
        def write(name, text):
            path = os.path.join(scratch, name)
            with open(path, "w") as f:
                f.write(text)
            return path

        profile = write("profile.json", "{}")
        other_profile = write("other.json", "{\"x\": 1}")
        a = write("a.saw", "one")
        b = write("b.saw", "two")
        a_again = write("a2.saw", "one")

        def key(role="child0", prof=profile, plan=None, inputs=None,
                input_env=None):
            return _share_key(prof, arch, role, plan,
                              inputs if inputs is not None
                              else [{"name": "n", "path": a}], input_env)

        must_equal = [
            ("a role's name", key("child0"), key("child0-other")),
            ("the same input bytes under another path", key(),
             key(inputs=[{"name": "n", "path": a_again}])),
        ]
        must_differ = [
            ("another input's bytes", key(),
             key(inputs=[{"name": "n", "path": b}])),
            ("another input's name", key(),
             key(inputs=[{"name": "m", "path": a}])),
            ("a plan", key(), key(plan={"rows": 1})),
            ("another profile", key(), key(prof=other_profile)),
            ("another placement", key("child0"), key("child1")),
        ]
        for what, first, second in must_equal:
            if first is None or first != second:
                raise ToolError(f"build sharing: {what} changed the key")
        for what, first, second in must_differ:
            if first == second:
                raise ToolError(f"build sharing: {what} did not change the "
                                "key, so two different builds would share")
        for what, value in (
                ("an input from the environment",
                 key(inputs=[{"name": "n", "path": a, "env": "wifi"}])),
                ("a variable of the build's own",
                 key(input_env={"SAWC_CACHE_DIR": scratch}))):
            if value is not None:
                raise ToolError(f"build sharing: {what} gave a key, so the "
                                "build would be shared")
        for key in ("startup_frame", "fault_pc_in"):
            reader = {"name": "c", "root_pkg": "pkg", "children": ["kid"],
                      "_inputs": {0: True}, key: True}
            if _unshared_roles([reader]) != {"root", "child0-c"}:
                raise ToolError(f"build sharing: a `{key}` case's roles "
                                "would be shared, and it reads their ELF")
        same = write("same.img", "image")
        copy = write("copy.img", "image")
        wrong = write("wrong.img", "imagf")
        _same_image(same, copy, "fixture")
        try:
            _same_image(same, wrong, "fixture")
        except ToolError:
            return
        raise ToolError("build sharing: an image other than the one built "
                        "was accepted as it")


# What stands where Blade and sawc do in `_check_build_store`, `mode` beside it
# saying how it ends. As Blade it makes a package's image of the bytes of its
# source and of each package it depends on, of their C, of the script and the
# modules its command names, and of the header its source names, which only the
# depfile it writes says was read (or the `.inputs`, in the mode `stored`, as
# for an object from Blade's own store; in the mode `hidden` nothing does); as
# sawc, an object of the bytes its command names. Both add what the file
# `unnamed` holds, which nothing says was read. In the mode `untold` nothing
# says what the C was made of, and in the mode `strange` its list is none this
# program reads. `runs` gets a line when a run begins, one when it ends, and
# one for a run whose Blade may take nothing from its own store. A run goes on
# once two have run side by side, which leaves the file `met`, or after the
# seconds in `meet`.
_STORE_FIXTURE = """
import json, os, signal, sys, time, tomllib
base = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
def read(path):
    with open(path) as f:
        return f.read()
def ran(what):
    with open(os.path.join(base, "runs"), "a") as f:
        f.write(what + "\\n")
def source(package):
    return read(os.path.join(package, "src", "lib.saw"))
ran("run")
if os.environ.get("BLADE_OBJECT_CACHE") == "off":
    ran("compiles all")
mode = read(os.path.join(base, "mode"))
made = read(os.path.join(base, "unnamed"))
if args[0] == "build":
    out = args[args.index("--out-dir") + 1]
    os.makedirs(out, exist_ok=True)
    units = []
    todo = [os.getcwd()]
    if "--image" in args:
        image = args[args.index("--image") + 1]
        found = tomllib.loads(read(image))["sos"]
        here = os.path.dirname(image)
        made += read(os.path.join(here, found["linker-script"]))
        todo.append(os.path.normpath(os.path.join(here, found["runtime"])))
        units = [os.path.normpath(os.path.join(here, u))
                 for u in found["native"].split()]
        made += found["target"]
        for unit in units:
            made += read(unit)
    else:
        made += read(args[args.index("--linker-script") + 1])
    while todo:
        package = todo.pop(0)
        manifest = tomllib.loads(read(os.path.join(package, "Saw.toml")))
        made += source(package)
        native = manifest.get("native", {}).get("t", {})
        if "c-sources" in native:
            kept = os.path.join(out, "native", manifest["package"]["name"])
            os.makedirs(kept, exist_ok=True)
            with open(os.path.join(kept, "archive.a"), "w") as f:
                f.write(read(os.path.join(package, native["c-sources"][0])))
            if mode != "untold":
                with open(os.path.join(kept, "archive.a.inputs"), "w") as f:
                    f.write("a list\\n" if mode == "strange" else "inputs\\n")
            made += read(os.path.join(kept, "archive.a"))
        for unit in manifest.get("sos", {}).get("t", {}).get("native",
                                                             "").split():
            made += read(os.path.join(package, unit))
        todo += [os.path.normpath(os.path.join(package, d["path"]))
                 for d in manifest.get("dependencies", {}).values()]
    header = os.path.join(os.getcwd(), "..", "..", "shared",
                          source(os.getcwd()).split()[-1])
    made += read(header)
    if mode == "stored":
        with open(os.path.join(out, "p.o.inputs"), "w") as f:
            f.write("inputs\\n<" + os.path.basename(os.getcwd()) + ">/"
                    + os.path.relpath(header) + "\\n")
    elif mode != "hidden":
        with open(os.path.join(out, "p.o.d"), "w") as f:
            f.write("p.o: \\\\\\n  " + " ".join([header] + units) + "\\n")
    path = os.path.join(out, "p.sosimg")
else:
    path = args[args.index("-o") + 1]
    made += read(args[0])
    made += read(os.path.join(os.path.dirname(args[0]), "beside.saw"))
    made += os.path.basename(path)
made += " ".join(a for a in args if a.startswith("--opt"))
for at, word in enumerate(args):
    if word == "--module-path":
        name, _, where = args[at + 1].partition("=")
        made += name + read(os.path.join(where, "lib.saw"))
made += os.environ.get("STORE_FIXTURE", "")
if mode == "stored" and os.environ.get("BLADE_OBJECT_CACHE") != "off":
    print("    Linking p (object from the store)", flush=True)
else:
    print("   Compiling p (sosimg, t)", flush=True)
until = time.monotonic() + float(read(os.path.join(base, "meet")))
met = os.path.join(base, "met")
while time.monotonic() < until and not os.path.exists(met):
    lines = read(os.path.join(base, "runs")).split("\\n")
    if lines.count("run") - lines.count("end") > 1:
        open(met, "w").close()
    time.sleep(0.01)
with open(path, "w") as f:
    f.write("half" if mode in ("fails", "killed") else made)
ran("end")
if mode == "killed":
    os.kill(os.getppid(), signal.SIGKILL)
sys.exit(1 if mode == "fails" else 0)
"""


def _check_build_store(part=None, broken=None, meet=0.5):
    """Hold the build store's rules (`tools/buildstore.py`), each by builds
    that must come out as stated, in a small tree of the check's own with
    `_STORE_FIXTURE` in place of Blade and of sawc. `part` names one of the
    parts below to run alone, and `broken` an edit `(old, new)` made in the
    tool first (`BUILD_STORE_BROKEN`). Where one build must not begin before
    another ends, the first waits `meet` seconds for one that does: a stalled
    host can hide one from a short wait, and never makes one up.

    `keys`: one build asked for four times at once runs once, and once more for
    the build it is held to, which compiles everything; each thing a build's
    command, directory or environment names makes another build when it changes,
    and where an output, a script or a module lies does not; a build with
    credentials in its environment or the compiler's caches off leaves nothing;
    a build that fails and one that is killed leave nothing for the next, which
    is whole; and a build that reads what nothing says it read is refused by
    the first answer that would hide it.

    `waits` and `shared`: of two builds of one process at two placements, and
    of two processes that share a package's C, the second runs once the first
    has ended. `made`: one build whose objects are made, asked for four times
    at once, runs once and once more to be held.

    `mutants`: in a mutant's copy of the tree, a process is the tree's own when
    the edit is in no package it is made of and in no file its depfiles name,
    and is built there otherwise, with each of two mutants built at once seeing
    its own edit; the first answer for each package is held to a build there,
    which refuses one that hid the edit; and a copy that does not say what was
    changed is refused.

    `std`: a program built over the standard library's runtime, by the file
    Blade is given instead of a script, is known by the file's parts but its
    paths, its script, the unit that names it, its runtime's package and the C
    of the floor, and its triple is the file's, so that the check of what it
    read looks at its own; in a mutant's tree an edit in the runtime, the
    floor or the program is built there and any other leaves the tree's build.

    `stored`: the same for objects Blade took from its own store, which have a
    list of their inputs and no depfile; and C with neither, or with a list of
    another form, is refused.

    `orders`: what the store's log says of the tree and two mutants holds
    (`_judge_answers`) in whichever order the three ask, and a mutant given the
    tree's process that its edit reaches is refused in each."""
    with tempfile.TemporaryDirectory() as scratch:
        scratch = os.path.realpath(scratch)

        def write(name, text):
            path = os.path.join(scratch, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
            return path

        def package(name, header, *deps, native=""):
            write(f"pkg/{name}/Saw.toml",
                  f'[package]\nname = "{name}"\n[dependencies]\n'
                  + "".join(f'{d} = {{ path = "../{d}" }}\n' for d in deps)
                  + native)
            write(f"pkg/{name}/src/lib.saw", f"{name} {header}")
            write(f"shared/{header}", f"header {header}")

        def reset():
            write("mode", "whole")
            write("meet", "0")
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(scratch, "met"))
            write("unnamed", "")
            write("runs", "")
            for name in ("a.ld", "a2.ld"):
                write(name, "script a")
            write("b.ld", "script b")
            for name in ("m", "m2"):
                write(f"{name}/lib.saw", "module one")
            write("n/lib.saw", "module two")
            for name in ("k", "k2"):
                write(f"{name}/main.saw", "entry")
                write(f"{name}/beside.saw", "beside")
            write("k3/main.saw", "entry")
            write("k3/beside.saw", "changed")
            write("k4/main.saw", "changed")
            write("k4/beside.saw", "beside")
            return buildstore.make_store(os.path.join(scratch, "stores"))

        # `one` reaches `leaf` through `middle`, and the C of `clib`, which
        # `five` reaches too.
        package("one", "one.h", "middle", "clib")
        package("five", "five.h", "clib")
        package("middle", "middle.h", "leaf")
        package("leaf", "leaf.h")
        package("two", "two.h")
        # A std program is an ordinary package, built over the runtime `rtm`
        # and the C of the floor, which the file Blade is given names.
        package("prog", "prog.h")
        package("rtm", "rtm.h")
        write("floor/syscall.c", "the floor's syscall")
        write("floor/support.c", "the floor's support")
        package("clib", "clib.h", native='[native.t]\narchive = true\n'
                                         'c-sources = [\n    "c.c",\n]\n')
        write("pkg/clib/c.c", "the C")
        # The C of `three` and of `four` lies outside them, where only their
        # manifests name it.
        package("three", "three.h",
                native='[native.t]\nc-sources = ["../../shared/three.c"]\n')
        package("four", "four.h",
                native='[sos.t]\nnative = "../../shared/four.c"\n')
        for name in ("three", "four"):
            write(f"shared/{name}.c", "the C outside")
        with open(os.path.join(REPO_ROOT, "tools", "buildstore.py")) as f:
            text = f.read()
        if broken is not None:
            if text.count(broken[0]) != 1:
                raise ToolError(f"build store: the tool holds "
                                f"{text.count(broken[0])} copies of "
                                f"{broken[0]!r}, not one")
            text = text.replace(*broken)
        tool = [sys.executable, "-S", "-E",
                write("tools/buildstore.py", text)]
        fixture = write("fixture.py", _STORE_FIXTURE)
        stub = write("fixture", f"#!/bin/sh\nexec '{sys.executable}' -S -E "
                                f"'{fixture}' \"$@\"\n")
        os.chmod(stub, 0o755)

        def runs(what="run"):
            with open(os.path.join(scratch, "runs")) as f:
                return f.read().splitlines().count(what)

        def process(out, package="one", script="a.ld", module="m", name="m",
                    flag="--opt=1", tree="", **env):
            path = os.path.join(scratch, "out", out)
            return [*tool, "blade", stub, "build", flag, "--target", "t",
                    "--linker-script", os.path.join(scratch, script),
                    "--out-dir", path, "--module-path",
                    f"{name}={os.path.join(scratch, module)}"], \
                os.path.join(scratch, tree, "pkg", package), env, \
                os.path.join(path, "p.sosimg")

        def kernel(out, entry="k", module="m", name="m", flag="--opt=1",
                   file="k.o", **env):
            path = os.path.join(scratch, "out", out, file)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            return [*tool, "sawc", stub,
                    os.path.join(scratch, entry, "main.saw"), "-o", path,
                    flag, "--runtime-provider", "--module-path",
                    f"{name}={os.path.join(scratch, module)}"], \
                REPO_ROOT, env, path

        def std(out, tree="", unit="prog", script="script a", target="t",
                **env):
            """A std program built as the image builder has Blade build it: in
            the output directory `out` below `tree`'s `out`, with the file
            Blade is given, its script and the unit that names the program
            beside it, and every path in the file a path from it."""
            where = os.path.join(tree, "out", out)
            write(os.path.join(where, "prog.ld"), script)
            write(os.path.join(where, "prog.name.c"), unit)
            file = write(os.path.join(where, "prog.image.toml"),
                         '[sos]\nemit = "sosimg"\n'
                         f'target = "{target}"\n'
                         'linker-script = "prog.ld"\n'
                         'native = "prog.name.c ../../floor/syscall.c '
                         '../../floor/support.c"\n'
                         'runtime = "../../pkg/rtm"\n')
            # Blade's own output is a directory of its own beside the file.
            path = os.path.join(scratch, where, "o")
            return [*tool, "blade", stub, "build", "--image", file,
                    "--out-dir", path], \
                os.path.join(scratch, tree, "pkg", "prog"), env, \
                os.path.join(path, "p.sosimg")

        def ask(store, command):
            """The status, what was said and what was made of one build."""
            argv, cwd, env, path = command
            env = {**_environ(), buildstore.STORE_ENV: store, **env}
            ran = subprocess.run(argv, cwd=cwd, env=env, text=True,
                                 capture_output=True)
            made = None
            if os.path.exists(path):
                with open(path) as f:
                    made = f.read()
            return ran.returncode, ran.stdout + ran.stderr, made

        def need(held, what):
            if not held:
                raise ToolError(f"build store: {what}")

        tools = (
            ("Blade", process,
             [("another package", {"package": "two"}, 1),
              ("another script", {"script": "b.ld"}, 1),
              ("another module's bytes", {"module": "n"}, 1),
              ("another module's name", {"name": "o"}, 1),
              ("another flag", {"flag": "--opt=2"}, 1),
              ("another environment", {"STORE_FIXTURE": "x"}, 1)],
             [("the script's place", {"script": "a2.ld"}),
              ("the module's place", {"module": "m2"})]),
            ("sawc", kernel,
             [("another entry", {"entry": "k4"}, 1),
              ("another module beside the entry", {"entry": "k3"}, 1),
              ("another module's bytes", {"module": "n"}, 1),
              ("another module's name", {"name": "o"}, 1),
              ("another flag", {"flag": "--opt=2"}, 1),
              ("another name of its output", {"file": "o.o"}, 1),
              ("another environment", {"STORE_FIXTURE": "x"}, 1)],
             [("the entry's place", {"entry": "k2"}),
              ("the module's place", {"module": "m2"})]))
        for tool_name, build, changes, same in (
                tools if part in (None, "keys") else ()):
            store = reset()
            write("meet", str(meet))
            answers = list(_map_ordered(4, range(4), lambda i: ask(
                store, build(f"first{i}"))))
            write("meet", "0")
            need(all(a[0] == 0 and a[2] == answers[0][2] and a[2]
                     for a in answers),
                 f"one {tool_name} build asked for four times at once was "
                 f"answered {answers}")
            need(runs() == 2, f"one {tool_name} build asked for four times ran "
                              f"{runs()} times, not once and once to hold it")
            need(tool_name == "sawc" or runs("compiles all") == 1,
                 "the build an answer was held to could take its objects from "
                 "Blade's store")
            first = answers[0][2]
            for what, change, most in changes:
                before = runs()
                status, said, made = ask(store, build("changed", **change))
                need(status == 0 and made and made != first,
                     f"{tool_name} with {what} was answered with the first "
                     f"build: {status} {said}")
                need(1 <= runs() - before <= most,
                     f"{tool_name} with {what} ran {runs() - before} times, "
                     f"not {most} at most")
            for what, change in same:
                before = runs()
                status, said, made = ask(store, build("same", **change))
                need((status, made, runs()) == (0, first, before),
                     f"{what} made another {tool_name} build: {status} {said}")
            # Nothing kept of a build that may hold a secret.
            for name, value in (("SAWC_FRONT_CACHE", "off"),
                                ("SAWC_OBJECT_CACHE", "off"),
                                ("SAWOS_WIFI_SSID", "sawos-test-ssid")):
                store = reset()
                for _ in range(2):
                    need(ask(store, build("secret", **{name: value}))[0] == 0,
                         f"a {tool_name} build with {name} set failed")
                kept = [f for d, _s, fs in os.walk(store) for f in fs]
                need(runs() == 2 and not kept,
                     f"a {tool_name} build with {name} set was kept: {kept}")
            for mode in ("fails", "killed"):
                store = reset()
                write("mode", mode)
                need(ask(store, build(mode))[0] != 0,
                     f"a {tool_name} build that {mode} was a success")
                write("mode", "whole")
                status, said, made = ask(store, build(mode))
                need(status == 0 and made == first,
                     f"after a {tool_name} build that {mode} the next made "
                     f"{made!r}: {status} {said}")
            store = reset()
            ask(store, build("before"))
            write("unnamed", "read, and named by nothing")
            status, said, _made = ask(store, build("after"))
            need(status == 3 and "misses something" in said,
                 f"a {tool_name} build that read what nothing names was taken "
                 f"from the store: {status} {said}")

        def order(what, *commands):
            """Ask for `commands` at once in a new store: the second must
            begin once the first has ended."""
            store = reset()
            write("meet", str(meet))
            answers = list(_map_ordered(len(commands), commands,
                                        lambda one: ask(store, one)))
            with open(os.path.join(scratch, "runs")) as f:
                ran = f.read().split()
            need(all(a[0] == 0 for a in answers)
                 and ran == ["run", "end"] * len(commands),
                 f"{what}, asked for at once, ran as {ran}: {answers}")

        if part in (None, "waits"):
            order("one process at two placements", process("a"),
                  process("b", script="b.ld"))
        if part in (None, "shared"):
            order("two processes that share a package's C", process("a"),
                  process("b", "five"))
        if part in (None, "made"):
            # With its objects made, a build waits for no compile, and one
            # asked for again waits for the first.
            store = reset()
            ask(store, process("a"))
            before = runs()
            write("meet", str(meet))
            answers = list(_map_ordered(4, range(4), lambda i: ask(
                store, process(f"b{i}", script="b.ld"))))
            need(all(a[0] == 0 and a[2] == answers[0][2] for a in answers)
                 and runs() - before == 2,
                 "one build of made objects, asked for four times at once, "
                 f"ran {runs() - before} times, not once and once to hold it: "
                 f"{answers}")

        if part in (None, "made"):
            # A package the runner makes under `.build/sawlang` is known to
            # the store: asked for three times, it runs once and once to be
            # held, as any other.
            store = reset()
            made = os.path.join(scratch, ".build", "sawlang", "s", "pkgs", "p")
            write(os.path.join(made, "Saw.toml"), '[package]\nname = "p"\n')
            write(os.path.join(made, "src", "lib.saw"), "p p")
            write(os.path.join(scratch, ".build", "sawlang", "s", "shared",
                               "p"), "header p")
            before = runs()
            for i in range(3):
                argv, _cwd, env, _path = process(f"sl{i}")
                last = ask(store, (argv, made, env, _path))
            need(runs() - before == 2,
                 "a package made under .build/sawlang, asked for three "
                 f"times, ran {runs() - before} times, not once and once to "
                 f"be held: {last[:2]}")

        def mutant(name, edits):
            """A changed copy of the tree: `edits` is `{file: text}`."""
            at = os.path.join(".build", "pkg-mutants", name)
            for folder in ("pkg", "shared", "floor"):
                shutil.copytree(os.path.join(scratch, folder),
                                os.path.join(scratch, at, "tree", folder))
            for file, text in edits.items():
                write(os.path.join(at, "tree", file), text)
            write(os.path.join(at, "edits.json"), json.dumps(sorted(edits)))
            return os.path.join(at, "tree")

        def check_mutants():
            store = reset()
            own = {name: ask(store, process(f"own-{name}", name))[2]
                   for name in ("one", "two")}
            again = process("own-again", "one")
            need(ask(store, again)[2] == own["one"] and
                 os.path.exists(os.path.join(os.path.dirname(again[3]),
                                             "native", "clib", "archive.a")),
                 "a build taken from the store does not hold its C objects")
            leaf = "pkg/leaf/src/lib.saw"
            trees = {name: mutant(name, edits) for name, edits in (
                ("leaf-a", {leaf: "edit-a leaf.h"}),
                ("leaf-b", {leaf: "edit-b leaf.h"}),
                ("header", {"shared/one.h": "edit-h"}),
                ("elsewhere", {"shared/two.h": "edit-e"}),
                ("own-c", {"pkg/clib/c.c": "edit-c"}))}
            asked = [(tree, name) for tree in trees for name in ("one", "two")]
            before, whole = runs(), runs("compiles all")
            answers = dict(zip(asked, _map_ordered(6, asked, lambda a: ask(
                store, process(f"{a[0]}-{a[1]}", a[1], tree=trees[a[0]])))))
            edit = {"leaf-a": "edit-a", "leaf-b": "edit-b",
                    "header": "edit-h", "elsewhere": "edit-e",
                    "own-c": "edit-c"}
            for (tree, name), (status, said, made) in answers.items():
                sees = (name == "two") == (tree == "elsewhere")
                wrong = [e for e in edit.values() if made and e in made
                         and not (sees and e == edit[tree])]
                need(status == 0 and not wrong
                     and (edit[tree] in made if sees else made == own[name]),
                     f"`{name}` in the mutant {tree} was made {made!r}, where "
                     f"the tree's is {own[name]!r}: {status} {said}")
            # One for each of the five the edits reach, and one that the first
            # answer for each of the two packages is held to, which Blade's
            # own store may serve.
            need((runs() - before, runs("compiles all")) == (7, whole),
                 f"the mutants ran {runs() - before} builds, "
                 f"{runs('compiles all') - whole} of them compiling all, not "
                 "7 and 0")
            before = runs()
            for tree, name in (("elsewhere", "one"), ("leaf-a", "two")):
                need(ask(store, process("again", name, tree=trees[tree]))[2]
                     == own[name] and runs() == before,
                     f"`{name}`, which the mutant {tree} does not reach, was "
                     "built again")
            # A mutant built before the tree is leaves the tree's build its
            # own.
            store = reset()
            for name in ("one", "middle"):
                theirs = ask(store, process("before", name,
                                            tree=trees["leaf-b"]))[2]
                ours = ask(store, process("after", name))[2]
                need("edit-b" in theirs and "edit-b" not in ours,
                     f"`{name}` built in a mutant first was {theirs!r}, and "
                     f"then the tree's was {ours!r}")
            # A header nothing says was read hides the edit until the answer
            # is held.
            store = reset()
            write("mode", "hidden")
            status, said, _made = ask(store, process("hidden", "one",
                                                     tree=trees["header"]))
            need(status == 3 and "misses something" in said,
                 "a mutant was given the tree's process, which reads the "
                 f"edited header and does not say so: {status} {said}")
            os.remove(os.path.join(scratch, ".build", "pkg-mutants", "leaf-a",
                                   "edits.json"))
            status, said, _made = ask(store, process("unsaid", "one",
                                                     tree=trees["leaf-a"]))
            need(status == 3 and "what was changed" in said,
                 f"a changed tree that does not say its changes was built: "
                 f"{status} {said}")

        def check_stored():
            # The list of an object from Blade's own store leaves its source
            # out.
            trees = {"header": mutant("stored-h", {"shared/one.h": "edit-h"})}
            for name in ("three", "four"):
                trees[name] = mutant(name, {f"shared/{name}.c": "edit-o"})
            store = reset()
            write("mode", "stored")
            for name, tree, edited in (("one", "header", "edit-h"),
                                       ("three", "three", "edit-o"),
                                       ("four", "four", "edit-o")):
                ours = ask(store, process("stored", name))[2]
                status, said, theirs = ask(store, process("stored-m", name,
                                                          tree=trees[tree]))
                need(status == 0 and edited in theirs and edited not in ours,
                     f"`{name}`, whose objects Blade took from its own store, "
                     f"was {theirs!r} in the mutant {tree} and {ours!r} in "
                     f"the tree: {status} {said}")
            for mode, why in (("untold", "nothing says what"),
                              ("strange", "is no list of what")):
                store = reset()
                write("mode", mode)
                status, said, _made = ask(store, process(mode))
                need(status == 3 and why in said,
                     f"C whose inputs are {mode} was kept: {status} {said}")

        def check_orders():
            # `one` is reached by both edits and `two`, as an image's root, by
            # neither.
            leaf = "pkg/leaf/src/lib.saw"
            trees = {"": "", **{name: mutant(name, {leaf: f"{name} leaf.h"})
                                for name in ("order-a", "order-b")}}
            mutants = set(trees) - {""}
            for order in itertools.permutations(trees):
                store = reset()
                write("mode", "stored")
                for name in ("two", "one"):
                    for tree in order:
                        status, said, _made = ask(store, process(
                            f"order-{tree}-{name}", name, tree=trees[tree]))
                        need(status == 0, f"`{name}` in {tree or 'the tree'} "
                                          f"failed: {status} {said}")
                log = _store_log(store)
                why = _judge_answers(log, {"pkg/two"}, mutants)
                need(why is None, f"asked for in the order {order}, {why}")
                for name in mutants:
                    given = [[*line[:1], "taken", *line[2:]]
                             if (line[2], line[5]) == ("pkg/one", name)
                             else line for line in log]
                    need(_judge_answers(given, {"pkg/two"}, mutants),
                         f"asked for in the order {order}, {name} given the "
                         "tree's `one`, which its edit reaches, was accepted")

        def check_std():
            # A std program's build is known by what it is made of and by
            # nothing of where it was made: the file Blade is given, its
            # script, the unit that names the program, the runtime and the C
            # of the floor, and its triple is the file's.
            store = reset()
            first = ask(store, std("a"))
            need(first[0] == 0 and first[2],
                 f"a std build was not made: {first}")
            # The first build taken from the store is held to one made apart.
            ask(store, std("held"))
            before = runs()
            need(ask(store, std("b"))[2:] == first[2:] and runs() == before,
                 "a std build asked for again, with its output elsewhere, "
                 "was built again")
            with open(os.path.join(store, buildstore.READ_LOG)) as f:
                said = [json.loads(line) for line in f]
            need(said and said[-1][2] == "t",
                 "a std build's reads do not say its triple, so the check of "
                 f"them looks at none: {said}")
            for what, change in (("the unit that names it", {"unit": "other"}),
                                 ("its script's bytes", {"script": "script b"}),
                                 ("its triple", {"target": "u"})):
                before = runs()
                status, said_now, made = ask(store, std("changed", **change))
                need(status == 0 and made and made != first[2]
                     and runs() > before,
                     f"a std build with {what} changed was answered with the "
                     f"first build: {status} {said_now}")
            # What the build is made over, changed in place.
            for what, rel, text in (
                    ("the runtime's source", "pkg/rtm/src/lib.saw",
                     "rtm edited rtm.h"),
                    ("the C of the floor", "floor/support.c",
                     "edited floor C")):
                path = os.path.join(scratch, rel)
                with open(path) as f:
                    kept = f.read()
                write(rel, text)
                try:
                    status, said_now, made = ask(store, std("edited"))
                finally:
                    write(rel, kept)
                need(status == 0 and made and text in made
                     and made != first[2],
                     f"a std build with {what} changed was answered with "
                     f"the first build: {status} {said_now}")
            # A mutant's tree: the edits that reach what the build is made of
            # are built there, and any other leaves the tree's own, whatever
            # the output directories are called.
            trees = {name: mutant(f"std-{name}", edits) for name, edits in (
                ("runtime", {"pkg/rtm/src/lib.saw": "rtm edit rtm.h"}),
                ("floor", {"floor/syscall.c": "edit-floor"}),
                ("program", {"shared/prog.h": "edit-prog"}),
                ("elsewhere", {"shared/two.h": "edit-else"}))}
            own = ask(store, std("own"))[2]
            for name, edited in (("runtime", "rtm edit"),
                                 ("floor", "edit-floor"),
                                 ("program", "edit-prog"),
                                 ("elsewhere", None)):
                status, said_now, made = ask(store, std(f"m-{name}",
                                                        tree=trees[name]))
                need(status == 0 and made
                     and (edited in made if edited else made == own)
                     and (edited is None or edited not in own),
                     f"a std build in the mutant whose edit is in the {name} "
                     f"was {made!r}, where the tree's is {own!r}: {status} "
                     f"{said_now}")
            # A mutant asked first has the tree's build made for it, with the
            # key the tree's own has.
            store = reset()
            status, said_now, theirs = ask(store, std("m-first",
                                                      tree=trees["elsewhere"]))
            need(status == 0 and theirs == own,
                 "a std build in a mutant that does not reach it, asked "
                 "before the tree's, was refused or was not the tree's: "
                 f"{status} {said_now}")
            need(ask(store, std("after"))[2] == own,
                 "the tree's std build, after a mutant's, was not the same")
            store = reset()
            ask(store, std("own"))
            # What the mutant does not reach is not built again.
            ask(store, std("once", tree=trees["elsewhere"]))
            before = runs()
            need(ask(store, std("again", tree=trees["elsewhere"]))[2] == own
                 and runs() == before,
                 "a std build in a mutant that does not reach it was built "
                 "again")

        if part in (None, "std"):
            check_std()
        if part in (None, "mutants"):
            check_mutants()
        if part in (None, "stored"):
            check_stored()
        if part in (None, "orders"):
            check_orders()


# Edits that each break one rule of the build store, the part of
# `_check_build_store` that must see it, and text its refusal must hold. The
# ones in `BUILD_STORE_MEET` let two builds run at once: there the first waits
# for the other as long as a loaded host may take to start it, so their part
# holds no step in which the two still take turns.
BUILD_STORE_MEET_S = 120
BUILD_STORE_MEET = {"no lock at all", "no lock on one build",
                    "nobody waits for a compile", "nobody waits for shared C"}
BUILD_STORE_BROKEN = {
    "no lock at all":
        ("keys", "            fcntl.flock(f, fcntl.LOCK_EX)\n", "",
         "Blade build asked for four times"),
    "no lock on one build":
        ("made", "        with store.lock(build.key):\n"
                 "            if not os.path.isdir(store.at(\"builds\", "
                 "build.key)):\n                return make_own",
         "        if True:\n"
         "            if not os.path.isdir(store.at(\"builds\", "
         "build.key)):\n                return make_own",
         "one build of made objects"),
    "the first answer held to Blade's own store":
        ("keys", '"taken from an earlier build", True)',
         '"taken from an earlier build", False)',
         "could take its objects from Blade's store"),
    "the first answer not held":
        ("keys", "if image_of(build.out) != image_of(apart):", "if False:",
         "read what nothing names was taken"),
    "nobody waits for a compile":
        ("waits", "                    held.push(lock)",
         "                    lock.__exit__(None, None, None)",
         "one process at two placements"),
    "nobody waits for shared C":
        ("shared", "    return sorted(names)", "    return []",
         "two processes that share a package's C"),
    "a mutant's answer not held":
        ("mutants", 'if store.first("taken by a mutant", build.rel, '
                    "build.flags):", "if False:", "not 7 and 0"),
    "depfiles not read":
        ("mutants", 'if name.endswith(".d"):', 'if name.endswith(".x"):',
         "in the mutant header was made"),
    "lists of inputs not read":
        ("stored", 'elif name.endswith(".inputs"):',
         'elif name.endswith(".x"):', "whose objects Blade took"),
    "C sources not read from the manifests":
        ("stored", "        found += glob.glob(os.path.join(where, "
                   "source))", "        pass", "`three`"),
    "C with no inputs kept":
        ("stored", 'raise StoreError(f"nothing says what {path} was made '
                   'of")', "pass", "inputs are untold"),
    "a std build's reads without its triple":
        ("std", "        return build.target\n", '        return ""\n',
         "do not say its triple"),
    "a std build's runtime not in its key":
        ("std", "for where, _manifest in self.made_of()[1:]:",
         "for where, _manifest in []:", "with the runtime's source changed"),
    "a std build's floor not reached by an edit":
        ("std", '"files": [os.path.relpath(f, build.tree) for f in '
                'build.floor\n                         if os.path.dirname(f)'
                ' != build.made_in]}', '"files": []}',
         "in the mutant whose edit is in the floor"),
    "a std build's name unit by its place":
        ("std", "        if os.path.dirname(path) == self.made_in:\n"
                "            return os.path.basename(path)\n",
         "", "with its output elsewhere"),
    "a std build's name unit not copied":
        ("std", "        if os.path.dirname(path) != self.made_in:\n"
                "            return self.at_home(path)\n",
         "        if True:\n            return self.at_home(path)\n",
         "asked before the tree's"),
    "a std build's file's bytes not in its key":
        ("std", 'modules.append(["image file", self.said])',
         'pass', "its triple changed"),
    "the packages under .build/sawlang not known":
        ("made", '    made = rel[:2] == [".build", "sawlang"] and ".build" '
                 'not in rel[2:]\n', "    made = False\n",
         "a package made under .build/sawlang"),
    "a list of another form read":
        ("stored", 'if head != "inputs":', "if False:",
         "inputs are strange"),
}


def _check_build_store_red():
    """Hold that `_check_build_store` sees each rule of the build store
    broken, by the text that names it."""
    for name, (part, old, new, text) in BUILD_STORE_BROKEN.items():
        try:
            _check_build_store(part, (old, new), BUILD_STORE_MEET_S
                               if name in BUILD_STORE_MEET else 0)
        except ToolError as e:
            if text in str(e):
                continue
            raise ToolError(f"build store: the check refused the tool with "
                            f"{name}, but not by {text!r}: {e}")
        raise ToolError(f"build store: the check passed the tool with {name}")


# The edits of the two mutants `_check_store_images` builds beside the tree's
# own image, each to the package every process of the image but root reaches
# only through another's dependency or its own, and the image.
STORE_IMAGE = "ns_mounts"
STORE_LEAF = ("drivers/nsproto", "src/lib.saw",
              "public static REPLY_INLINE_AT: Int = 8")
STORE_EDITS = {"store-first": "public static REPLY_INLINE_AT: Int = 16",
               "store-second": "public static REPLY_INLINE_AT: Int = 24"}


def _judge_answers(log, unreached, mutants):
    """Why `log`, the lines of a build store (`_store_log`) from which the tree
    and each of `mutants` asked for the same processes, with every object in
    Blade's own store, is wrong, or None. The edits reach every process but
    those of the packages `unreached`.

    It holds what no order of the asking changes: each process an edit reaches
    is built for each mutant as often as the tree asked for it and is never
    taken, a process it does not reach is taken by each mutant and built once
    in all, and nothing is compiled. Whether the tree built that one or took
    the one a mutant had needed first is a matter of who came first."""
    asked = {}
    for tool, how, what, _seconds, _waited, mutant in log:
        if tool == "process":
            hows = asked.setdefault(mutant, {}).setdefault(what, {})
            hows[how] = hows.get(how, 0) + 1
    if set(asked) != {"", *mutants}:
        return f"the log has the askers {sorted(asked)}"
    own = asked[""]
    for what, hows in own.items():
        if not set(hows) <= {"linked", "taken"} or "linked" not in hows:
            return f"the tree's {what} was {hows}, and Blade had its object"
        if what in unreached and hows["linked"] != 1:
            return f"the tree's {what} was built {hows['linked']} times"
    for mutant in sorted(mutants):
        if set(asked[mutant]) != set(own):
            return (f"{mutant} asked for {sorted(asked[mutant])}, and the "
                    f"tree for {sorted(own)}")
        for what, hows in asked[mutant].items():
            if what in unreached:
                if set(hows) != {"taken"}:
                    return (f"{mutant}: {what} was {hows}, which the edit "
                            "does not reach")
            elif hows != {"linked for a mutant": sum(own[what].values())}:
                return (f"{mutant}: {what}, which the edit reaches, was "
                        f"{hows}, and the tree's was {own[what]}")
    return None


def _judge_store_images(shared, stored, apart, compiled, answers):
    """Why images built side by side from the build store are wrong, or None.
    `shared`, `stored` and `apart` are `{tree: {file: bytes}}`, the images of
    each tree's processes and the whole image's ELF: built with the store,
    built with a new one once Blade's own store has every object, and built
    with neither. `compiled` is `{tree: processes Blade compiled}` of the
    first, and `answers` the log of the store of the second
    (`_judge_answers`). The tree's own is "tree"; the others are mutants of one
    leaf that every process but root reaches."""
    for made, whose in ((shared, "the store"),
                        (stored, "Blade's objects")):
        for tree, files in apart.items():
            if sorted(files) != sorted(made[tree]):
                return f"{tree}: the builds made different files"
            for name, data in files.items():
                if made[tree][name] != data:
                    return (f"{tree}: {name} from {whose} is not the one a "
                            "build without it makes")
    trees = sorted(apart)
    # A process may be made of the leaf and hold nothing of what the edits
    # change, but some must tell every tree from the others.
    made = {name: len({files[name] for files in apart.values()})
            for name in apart["tree"]}
    if made["root.sosimg"] != 1:
        return "root reaches no edited package, and its image changed"
    if sum(n == len(trees) for name, n in made.items()
           if name.endswith(".sosimg")) < 2:
        return "the edits are not seen in two processes' images"
    for tree in trees:
        reached = {name.partition(".")[0] for name in apart[tree]
                   if name.endswith(".sosimg")} - {"root"}
        if tree != "tree" and compiled[tree] != reached:
            return (f"{tree}: Blade compiled {sorted(compiled[tree])}, and "
                    f"the edit reaches {sorted(reached)}")
    why = _judge_answers(answers, {"root"}, set(trees) - {"tree"})
    return why and f"with every object in Blade's store, {why}"


def _check_store_images(blade_bin, packager, jobs):
    """Hold a described image built with the build store to the same image
    built without it, for the tree and for two mutants of a package its
    processes reach through others, the mutants and the tree built side by
    side: each tree's images are its own, a process is compiled in a mutant
    when the edit reaches it and not otherwise, and no build sees another's
    edit. Blade's own store is one of the check's, empty at first: once it has
    every object, the three are built again with a new build store, which
    holds what Blade takes from it to what the tools make, and the answers to
    mutants to what an object says of itself that Blade did not compile."""
    arch = ARCHES[0]
    _qemus, lld, clang = _probe_tools([arch])
    base = os.path.join(REPO_ROOT, ".build", "store-check")
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)
    profile = _gate_profile(arch, clang, lld, blade_bin, base)
    _run_sosimage(packager, ["native", profile])
    package, rel, old = STORE_LEAF
    trees = {"tree": REPO_ROOT}
    for name, new in STORE_EDITS.items():
        trees[name] = _changed_tree(name, [("package", package, rel, old,
                                            new)])

    again = buildstore.make_store(os.path.join(base, "stores"))

    def build(work):
        name, how = work
        # The tree is built a second time, beside the mutants.
        tree = trees[name.partition(" ")[0]]
        out = os.path.join(base, f"{name.replace(' ', '-')}-{how}")
        use = (profile if tree == REPO_ROOT
               else _profile_in_tree(profile, tree, None))
        env = {**_blade_env(clang), buildstore.BLADE_STORE_ENV: "on",
               "BLADE_CACHE_DIR": os.path.join(base, "blade")}
        if how == "apart":
            env = _apart(env)
        elif how == "stored":
            env[buildstore.STORE_ENV] = again
        said = _run_sosimage(packager, [
            "build", use, tree, tree,
            os.path.join(tree, "tests", "images", f"{STORE_IMAGE}.toml"),
            out], env=env)
        files = {}
        for path in glob.glob(os.path.join(out, "*.sosimg")) + [
                os.path.join(out, f"{STORE_IMAGE}.elf")]:
            with open(path, "rb") as f:
                files[os.path.basename(path)] = f.read()
        return files, {line.split(": ")[1] for line in said.splitlines()
                       if line.startswith("blade: ")
                       and ": Compiling " in line}

    # The tree's build comes first, so that what a mutant compiles is what its
    # edit reaches and not what no build had made yet.
    made = {("tree", "store"): build(("tree", "store"))}
    works = [("tree again", "store"),
             *((name, "store") for name in STORE_EDITS),
             *((name, "apart") for name in trees)]
    made.update(zip(works, _map_ordered(jobs, works, build)))
    works = [(name, "stored") for name in trees]
    made.update(zip(works, _map_ordered(jobs, works, build)))
    if made[("tree again", "store")][0] != made[("tree", "store")][0]:
        raise ToolError("build store: the tree's image, built again beside "
                        "its mutants, is another")
    shared, stored, apart = ({name: made[(name, how)][0] for name in trees}
                             for how in ("store", "stored", "apart"))
    compiled = {name: made[(name, "store")][1] for name in trees}
    answers = _store_log(again)
    why = _judge_store_images(shared, stored, apart, compiled, answers)
    if why:
        raise ToolError(f"build store: {why}")
    # What the judge must refuse: a mutant given the tree's image of one
    # process, one whose edit reached nothing, an object of Blade's that is not
    # the tools', and a mutant given what it must link.
    first, second = STORE_EDITS
    victim = next(n for n in sorted(shared[first])
                  if n.endswith(".sosimg")
                  and shared[first][n] != shared["tree"][n])
    stale = {**shared, first: {**shared[first],
                               victim: shared["tree"][victim]}}
    wrongly = next(i for i, line in enumerate(answers)
                   if line[1] == "linked for a mutant")
    given = [[*line[:1], "taken", *line[2:]] if i == wrongly else line
             for i, line in enumerate(answers)]
    for what, wrong in (
            ("the tree's image of a process the edit reaches",
             (stale, stored, apart, compiled, answers)),
            ("an image of Blade's objects the tools do not make",
             (shared, stale, apart, compiled, answers)),
            ("edits no process saw",
             (*({tree: made["tree"] for tree in made}
                for made in (shared, stored, apart)), compiled, answers)),
            ("a process compiled that the edit does not reach",
             (shared, stored, apart, {**compiled, second:
                                      compiled[second] | {"root"}}, answers)),
            ("a mutant given the tree's process that its edit reaches",
             (shared, stored, apart, compiled, given))):
        if _judge_store_images(*wrong) is None:
            raise ToolError(f"build store: the judge accepted {what}")
    shutil.rmtree(base)
    for name in STORE_EDITS:
        shutil.rmtree(os.path.dirname(trees[name]))


def _check_command_profile():
    """Hold `_command_profile`'s counts on records made by hand: a command
    run twice with one input is a repeat, one run with another input is not,
    and a package built under two names with one input is one build."""
    def rec(kind, same, equal=None, label="x", seconds=1.0, group="g"):
        return {"group": group, "kind": kind, "label": label,
                "seconds": seconds, "same": same, "equal": equal,
                "case": None, "unit": None}

    profile = _command_profile([
        rec("sosimage kernel", ("kernel", "k")),
        rec("sosimage kernel", ("kernel", "k")),
        rec("sosimage kernel", ("kernel", "other")),
        rec("sosimage package", ("p", "a"), "e", "pkg as r1"),
        rec("sosimage package", ("p", "b"), "e", "pkg as r2"),
        rec("sosimage package", ("p", "c"), "different", "pkg as r3"),
        rec("sosimage kernel", ("kernel", "k"), group="h"),
    ])
    kernel = profile["kinds"]["sosimage kernel"]
    if (kernel["n"], kernel["repeats"]) != (4, 1):
        raise ToolError("the command profile counted "
                        f"{kernel['n']} kernel compiles and "
                        f"{kernel['repeats']} repeats, not 4 and 1 (a "
                        "command in another profile is no repeat)")
    renamed = profile["renamed"]
    if len(renamed) != 1 or renamed[0]["roles"] != 2:
        raise ToolError(f"the command profile found {renamed!r} for one "
                        "package built under two names")


def _check_timing_unwritable():
    """Hold that the time summary survives a timing directory it cannot
    make: with the path under a regular file the summary prints its `not
    written` line and returns, as it must after a passing verdict."""
    global _TIMING_DIR
    import io
    import tempfile
    saved = _TIMING_DIR
    out = io.StringIO()
    with tempfile.NamedTemporaryFile() as blocker:
        _TIMING_DIR = os.path.join(blocker.name, "timing")
        try:
            with contextlib.redirect_stdout(out):
                _print_timing_summary("timing-check", 1, True)
        except Exception as e:
            raise ToolError("the time summary raised on an unwritable "
                            f"timing directory: {type(e).__name__}: {e}")
        finally:
            _TIMING_DIR = saved
    if "time summary: not written:" not in out.getvalue():
        raise ToolError("the time summary did not report an unwritable "
                        f"timing directory: {out.getvalue()!r}")


def _check_case_timeout():
    """Hold a case's `timeout_s` to the emulator's deadline: a fixture that
    runs past the suite's default (set shorter here) is killed as a hang
    without the key and ends by itself with it. The fixture stands where
    QEMU does."""
    global QEMU_TIMEOUT_S
    import tempfile

    arch = {"name": "fixture", "qemu_args": []}
    default = QEMU_TIMEOUT_S
    with tempfile.TemporaryDirectory() as tmp:
        qemu = os.path.join(tmp, "slow-qemu")
        with open(qemu, "w") as f:
            f.write("#!/bin/sh\nsleep 3\necho fixture-done\n")
        os.chmod(qemu, 0o755)
        QEMU_TIMEOUT_S = 1
        try:
            plain = _run_qemu(qemu, arch, "none")
            keyed = _run_qemu(qemu, arch, "none", case={"timeout_s": 30})
        finally:
            QEMU_TIMEOUT_S = default
    if plain[2] is not True or keyed[2] is not False or \
            keyed[1].strip() != "fixture-done":
        raise ToolError("a case's `timeout_s` does not set its deadline: "
                        f"without it {plain}, with it {keyed}")


VENDOR_DIR = os.path.join(REPO_ROOT, "tools", "vendor")
MUSL_DIR = os.path.join(POSIX_DIR, "musl")
LINUX_SYSCALL_FILE = os.path.join(POSIX_DIR, "rt", "src", "linux", "syscall.saw")


def _check_vendored_musl(blade_bin):
    """Hold the vendored musl to its pin: `vendor musl check` finds every taken
    file as `upstream.sha256` states it, each patch as `VENDOR.toml` pins it,
    `patched/` as the patches make it, and every generated file, the source
    lists of `Saw.toml` and the table of Linux system call numbers as the
    import would write them. Then a copy of the package with one slip must be
    refused, naming the file: a vendored header, a patch and a patched file
    edited, a patch the pin does not name, a patched file that no patch makes,
    a source gone from the lists, and a header that a source beside it reads
    which its patch does not name. A check that passed one would hold
    nothing.
    """
    import shutil
    import tempfile

    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    # Forced: a few seconds buys not trusting a stamp for a tool whose
    # verdicts the whole run rests on.
    _run([blade_bin, "build", "--force"], cwd=VENDOR_DIR, env=env)
    vendor = os.path.join(VENDOR_DIR, ".build", "host", "vendor")
    if not os.path.exists(vendor):
        raise ToolError(f"blade built the vendor tool and left no {vendor}")
    _run([vendor, "musl", "check", MUSL_DIR, LINUX_SYSCALL_FILE])

    def edited(text):
        return text + "/* edited */\n"

    listed = '    "upstream/src/regex/glob.c",\n'

    def unread_out(body):
        # The header of the strptime patch, which the other sources of
        # src/time include and need not read, now claimed by none.
        out = re.sub(r'unread = \["src/time/time_impl\.h"\]\n'
                     r'unread_reason = "[^"]*"\n', "", body)
        return out
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "musl")
        shutil.copytree(MUSL_DIR, copy,
                        ignore=shutil.ignore_patterns(".build"))
        for rel, change, names, text in (
                ("upstream/include/stdio.h", edited, None,
                 "not the file the pin names"),
                ("patches/0001-regexec-multibyte.patch", edited, None,
                 "is not the patch VENDOR.toml pins"),
                ("patches/unnamed.patch", edited, None,
                 "is no patch VENDOR.toml names"),
                ("patched/src/regex/regexec.c", edited, None,
                 "is not what the patches make"),
                ("patched/src/regex/glob.c", edited, None,
                 "is no file the patches make"),
                ("Saw.toml", lambda body: body.replace(listed, ""),
                 "upstream/src/regex/glob.c", "Saw.toml compiles no"),
                ("VENDOR.toml", unread_out, "src/time/time_impl.h",
                 "which patches/0005-strptime-zone.patch changes, and reads"),
                ("Saw.toml", lambda body: body.replace(
                    '    "patched/src/malloc/mallocng",\n', ""),
                 "src/malloc/mallocng/meta.h",
                 "ahead of upstream/src/malloc/mallocng")):
            path = os.path.join(copy, rel)
            was = None
            if os.path.exists(path):
                with open(path) as f:
                    was = f.read()
            now = change(was or "")
            if now == was:
                raise ToolError(f"the red case of {rel} changes nothing")
            with open(path, "w") as f:
                f.write(now)
            proc = subprocess.run(
                [vendor, "musl", "check", copy, LINUX_SYSCALL_FILE],
                capture_output=True, text=True, env=_environ())
            said = proc.stdout + proc.stderr
            if proc.returncode == 0 or (names or rel) not in said or \
                    text not in said:
                raise ToolError("`vendor musl check` did not refuse an edited "
                                f"{rel}: {proc.returncode}, {said}")
            if was is None:
                os.remove(path)
            else:
                with open(path, "w") as f:
                    f.write(was)
        _check_vendored_musl_public(vendor, copy)


def _check_vendored_musl_public(vendor, copy):
    """The last slip of `_check_vendored_musl`: a patch of `include/regex.h`,
    a header the sources of every directory read through `include-dirs`, whose
    `patched/` directory is in no `include-dirs` ahead of the release's. The
    copy gets the patch, its pin and the patched header, all in step, so that
    only the search is wrong; `vendor musl check` must name the header."""
    import hashlib

    with open(os.path.join(copy, "upstream", "include", "regex.h")) as f:
        lines = f.read().split("\n")
    last = len(lines) - 2
    patch = ("one more line\n\n--- a/include/regex.h\n+++ b/include/regex.h\n"
             f"@@ -{last} +{last},2 @@\n {lines[last - 1]}\n+int slip;\n")
    with open(os.path.join(copy, "patches", "0054-slip.patch"), "w") as f:
        f.write(patch)
    os.makedirs(os.path.join(copy, "patched", "include"), exist_ok=True)
    with open(os.path.join(copy, "patched", "include", "regex.h"), "w") as f:
        f.write("\n".join(lines[:last]) + "\nint slip;\n" + lines[last] + "\n")
    pin = os.path.join(copy, "VENDOR.toml")
    with open(pin) as f:
        was = f.read()
    digest = hashlib.sha256(patch.encode()).hexdigest()
    with open(pin, "w") as f:
        f.write(was + '\n[[patch]]\npath = "patches/0054-slip.patch"\n'
                f'sha256 = "{digest}"\n'
                'source = "https://www.openwall.com/lists/musl/2026/11/29/14/1"\n'
                'merged = false\nreason = "a slip"\n'
                'touches = ["include/regex.h"]\n')
    proc = subprocess.run([vendor, "musl", "check", copy, LINUX_SYSCALL_FILE],
                          capture_output=True, text=True, env=_environ())
    said = proc.stdout + proc.stderr
    if proc.returncode == 0 or "include/regex.h" not in said or \
            "include-dirs" not in said:
        raise ToolError("`vendor musl check` did not refuse a patch of "
                        f"include/regex.h that include-dirs reads the "
                        f"release's: {proc.returncode}, {said}")


COMPILERRT_DIR = os.path.join(POSIX_DIR, "compiler-rt")
BINARY128_VECTORS = os.path.join(BINARY128_PKG, "vectors.inc")

# The seam suite's time zone: the text it is made from, and the file.
SEAM_ZONE_TEXT = os.path.join(POSIX_DIR, "tests", "seam", "zone", "test.zone")
SEAM_ZONE_FILE = os.path.join(POSIX_DIR, "tests", "seam", "zone", "test")


def _check_seam_tags():
    """`tools/seamtags.py`: no export of the runtime answers a failure by a
    bare tag, and the reading refuses each form of one."""
    try:
        seamtags.check_red()
        seamtags.check(REPO_ROOT)
    except seamtags.SeamsError as e:
        raise ToolError(f"the runtime's seams: {e}")


def _check_zone_file(blade_bin):
    """Hold the time-zone file of the seam suite's archive to the text it is
    made from (`vendor zone check`), and a copy one bit off must be refused by
    its byte. The build is not forced: in a full run the vendor tool's own
    checks have just forced it, and Blade then finds nothing to do.
    """
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    _run([blade_bin, "build"], cwd=VENDOR_DIR, env=env)
    vendor = os.path.join(VENDOR_DIR, ".build", "host", "vendor")
    _run([vendor, "zone", "check", SEAM_ZONE_TEXT, SEAM_ZONE_FILE])
    with open(SEAM_ZONE_FILE, "rb") as f:
        body = bytearray(f.read())
    at = len(body) // 2
    body[at] ^= 1
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "test")
        with open(copy, "wb") as f:
            f.write(body)
        proc = subprocess.run([vendor, "zone", "check", SEAM_ZONE_TEXT, copy],
                              capture_output=True, text=True, env=_environ())
    said = proc.stdout + proc.stderr
    if proc.returncode == 0 or f"byte {at} differs" not in said:
        raise ToolError("`vendor zone check` did not refuse a zone file one "
                        f"bit off at byte {at}: {proc.returncode}, {said}")


def _check_vendored_compilerrt(blade_bin):
    """Hold the vendored compiler-rt to its pin: `vendor compilerrt check`
    finds every file of `upstream/` as `upstream.sha256` states it, each patch
    as `VENDOR.toml` pins it (its digest and the files it changes) and
    `builtins/` as the patches make it from them. Then a copy of the package
    with one slip must be refused, naming the file: an upstream file edited, a
    patched one edited, a patch edited, a patch whose context is not the
    file's (with its digest kept in step, so that only the hunk is wrong), a
    patch that changes a file its `touches` does not list, and a `touches`
    that lists a file the patch does not change.
    """
    import hashlib
    import shutil
    import tempfile

    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    # Forced: a few seconds buys not trusting a stamp for a tool whose
    # verdicts the whole run rests on.
    _run([blade_bin, "build", "--force"], cwd=VENDOR_DIR, env=env)
    vendor = os.path.join(VENDOR_DIR, ".build", "host", "vendor")
    if not os.path.exists(vendor):
        raise ToolError(f"blade built the vendor tool and left no {vendor}")
    _run([vendor, "compilerrt", "check", COMPILERRT_DIR])

    def refused(rel, edit, text, what):
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "compiler-rt")
            shutil.copytree(COMPILERRT_DIR, copy)
            edit(copy, os.path.join(copy, rel))
            proc = subprocess.run([vendor, "compilerrt", "check", copy],
                                  capture_output=True, text=True,
                                  env=_environ())
        said = proc.stdout + proc.stderr
        if proc.returncode == 0 or rel not in said or text not in said:
            raise ToolError("`vendor compilerrt check` did not refuse "
                            f"{what} ({rel}): {proc.returncode}, {said}")

    def append(copy, path):
        with open(path) as f:
            body = f.read()
        with open(path, "w") as f:
            f.write(body + "/* edited */\n")

    def pinned(copy, path, body, touches=None):
        """Writes `body` as the patch at `path`, with its digest in the pin
        (and its `touches`, where given) in step."""
        manifest = os.path.join(copy, "VENDOR.toml")
        with open(path, "rb") as f:
            was = hashlib.sha256(f.read()).hexdigest()
        with open(path, "w") as f:
            f.write(body)
        now = hashlib.sha256(body.encode()).hexdigest()
        with open(manifest) as f:
            pin = f.read()
        if was not in pin:
            raise ToolError(f"{manifest} does not pin the digest of {path}")
        pin = pin.replace(was, now)
        if touches:
            if pin.count(touches[0]) != 1:
                raise ToolError(f"{manifest} does not list {touches[0]} once")
            pin = pin.replace(*touches)
        with open(manifest, "w") as f:
            f.write(pin)

    def other_context(copy, path):
        with open(path) as f:
            body = f.read()
        old = "     const rep_t bAbs = toRep(b) & absMask;"
        if old not in body:
            raise ToolError(f"{path} has no line {old!r}")
        pinned(copy, path, body.replace(old, old + " ", 1))

    def other_file(copy, path):
        with open(path) as f:
            body = f.read()
        with open(os.path.join(copy, "upstream", "int_lib.h")) as f:
            first = f.readline().rstrip("\n")
        pinned(copy, path, body + "--- a/int_lib.h\n+++ b/int_lib.h\n"
               f"@@ -1 +1 @@\n-{first}\n+{first} \n")

    def not_changed(copy, path):
        with open(path) as f:
            body = f.read()
        pinned(copy, path, body, touches=(
            'touches = ["fp_mul_impl.inc"]',
            'touches = ["fp_mul_impl.inc", "int_lib.h"]'))

    refused("upstream/fp_lib.h", append,
            "not the file the pin names", "an upstream file edited")
    refused("builtins/fp_lib.h", append,
            "not what the patches make", "a patched file edited")
    refused("patches/0003-mul.patch", append,
            "is not the patch VENDOR.toml pins", "a patch edited")
    refused("patches/0003-mul.patch", other_context,
            "does not apply", "a patch whose context is not the file's")
    refused("patches/0003-mul.patch", other_file,
            "changes int_lib.h, which VENDOR.toml's touches does not list",
            "a patch that changes a file its touches does not list")
    refused("patches/0003-mul.patch", not_changed,
            "touches lists int_lib.h, which",
            "a touches that lists a file the patch does not change")


TOYBOX_DIR = os.path.join(POSIX_DIR, "toybox")


def _check_vendored_toybox(blade_bin):
    """Hold the vendored toybox to its pin: `vendor toybox check` finds every
    file of `upstream/` as `upstream.sha256` states it, the patch as
    `VENDOR.toml` pins it, `patched/` as the patch makes it from them and
    `generated/` as toybox's own scripts make it from `patched/` and
    `miniconfig` (so this needs the host's `cc` and `sh`). Then a copy of the
    package with one slip must be refused, naming the file: an upstream file
    edited, a patched one edited, a generated header edited, and a hunk of the
    patch whose context is not the file's, with the patch's digest kept in step
    so that only the hunk is wrong.
    """
    import hashlib
    import shutil
    import tempfile

    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    # Forced: a few seconds buys not trusting a stamp for a tool whose
    # verdicts the whole run rests on.
    _run([blade_bin, "build", "--force"], cwd=VENDOR_DIR, env=env)
    vendor = os.path.join(VENDOR_DIR, ".build", "host", "vendor")
    if not os.path.exists(vendor):
        raise ToolError(f"blade built the vendor tool and left no {vendor}")
    _run([vendor, "toybox", "check", TOYBOX_DIR])

    def refused(rel, edit, text, what):
        with tempfile.TemporaryDirectory() as tmp:
            copy = os.path.join(tmp, "toybox")
            shutil.copytree(TOYBOX_DIR, copy,
                            ignore=shutil.ignore_patterns(".build"))
            edit(copy, os.path.join(copy, rel))
            proc = subprocess.run([vendor, "toybox", "check", copy],
                                  capture_output=True, text=True,
                                  env=_environ())
        said = proc.stdout + proc.stderr
        if proc.returncode == 0 or rel not in said or text not in said:
            raise ToolError("`vendor toybox check` did not refuse "
                            f"{what} ({rel}): {proc.returncode}, {said}")

    def append(copy, path):
        with open(path, "a") as f:
            f.write("/* edited */\n")

    def other_context(copy, path):
        with open(path) as f:
            body = f.read()
        was = hashlib.sha256(body.encode()).hexdigest()
        # The first hunk's context line `void xexec(char **argv);` with a
        # trailing space, so the hunk no longer fits `lib/lib.h`.
        body = body.replace(" void xexec(char **argv);\n",
                            " void xexec(char **argv); \n", 1)
        now = hashlib.sha256(body.encode()).hexdigest()
        with open(path, "w") as f:
            f.write(body)
        manifest = os.path.join(copy, "VENDOR.toml")
        with open(manifest) as f:
            pin = f.read()
        if was not in pin:
            raise ToolError(f"{manifest} does not pin the digest of {path}")
        with open(manifest, "w") as f:
            f.write(pin.replace(was, now))

    refused("upstream/lib/lib.c", append, "not the file the pin names",
            "an upstream file edited")
    refused("patched/lib/xwrap.c", append, "not what the patch makes",
            "a patched file edited")
    refused("generated/flags.h", append, "not what toybox's scripts make",
            "a generated header edited")
    refused("patches/spawn.patch", other_context, "does not apply",
            "a hunk whose context is not the file's")


def _check_vendored_libctest(blade_bin):
    """Hold the vendored libc-test to its pin: `vendor libctest check` finds
    every file of `upstream/` as `upstream.sha256` states it, each patch as
    `VENDOR.toml` pins it, and `patched/` and `absent/` as the import makes
    them. Then a copy of the package with one slip must be refused, naming the
    file: an upstream file, a patched one and a stand-in header edited, and a
    file under each of the two directories left out for their terms.
    """
    import shutil
    import tempfile

    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    # Forced: a few seconds buys not trusting a stamp for a tool whose
    # verdicts the whole run rests on.
    _run([blade_bin, "build", "--force"], cwd=VENDOR_DIR, env=env)
    vendor = os.path.join(VENDOR_DIR, ".build", "host", "vendor")
    if not os.path.exists(vendor):
        raise ToolError(f"blade built the vendor tool and left no {vendor}")
    _run([vendor, "libctest", "check", LIBCTEST_DIR])
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "libc-test")
        shutil.copytree(LIBCTEST_DIR, copy,
                        ignore=shutil.ignore_patterns(".build"))
        for rel, text in (
                ("upstream/src/common/print.c", "not the file the pin names"),
                ("patched/src/functional/vfork.c",
                 "not what the patches make"),
                ("absent/ucb/sin.h", "not what the import makes"),
                ("upstream/src/math/crlibm/acos.h",
                 "VENDOR.toml leaves src/math/crlibm out"),
                ("upstream/src/math/ucb/acos.h",
                 "VENDOR.toml leaves src/math/ucb out")):
            path = os.path.join(copy, rel)
            was = None
            if os.path.exists(path):
                with open(path) as f:
                    was = f.read()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a") as f:
                f.write("/* edited */\n")
            proc = subprocess.run([vendor, "libctest", "check", copy],
                                  capture_output=True, text=True,
                                  env=_environ())
            said = proc.stdout + proc.stderr
            if proc.returncode == 0 or rel not in said or text not in said:
                raise ToolError("`vendor libctest check` did not refuse an "
                                f"edited {rel}: {proc.returncode}, {said}")
            if was is None:
                os.remove(path)
            else:
                with open(path, "w") as f:
                    f.write(was)


def _case_names_in_saw(scratch):
    """The names sawlang's `toml` package finds in the case files, as the image
    builder's own test of them writes them (`tests/case_files.saw`)."""
    test = os.path.join(scratch, "case_files")
    names = os.path.join(scratch, "names")
    modules = [f"sosimage={os.path.join(SOSIMAGE_DIR, 'src')}",
               f"bootplan={os.path.join(REPO_ROOT, 'root', 'bootplan', 'src')}",
               tc().module_path_arg("toml"), tc().module_path_arg("imgformat")]
    _run([*tc().sawc(), os.path.join(SOSIMAGE_DIR, "tests", "case_files.saw"),
          "-o", test, *(word for m in modules for word in ("--module-path", m))])
    _run([test], cwd=SOSIMAGE_DIR, env=dict(_environ(), SOS_CASE_NAMES=names))
    with open(names, encoding="utf-8") as f:
        return f.read().splitlines()


def _check_case_files():
    """The case files' reader: each refusal of it held to a fixture tree of
    `tests/case-files/`, and each place that refuses to have one,
    `docs/formats.md` to its keys both ways, the cases
    main has and a tree has not to a repository made for it, and the names it
    finds to those sawlang's `toml` package finds."""
    wrong = (casefiles.check_refusals(REPO_ROOT)
             + casefiles.check_refusals_red(REPO_ROOT)
             + casefiles.check_doc(REPO_ROOT)
             + casefiles.check_doc_red(REPO_ROOT))
    with tempfile.TemporaryDirectory() as scratch:
        wrong += casefiles.check_lost(os.path.join(scratch, "repository"))
        wrong += casefiles.names_apart(_tree_cases(),
                                       _case_names_in_saw(scratch))
    if wrong:
        raise ToolError("the case files' reader: " + "; ".join(wrong))


def _libctest_shards():
    """The list and the image description of each shard of libc-test the gate
    boots, each once."""
    return list(dict.fromkeys(
        (case["suite"]["list"],
         os.path.join(TESTS_DIR, "images", case["image_file"]["arm64"]))
        for case in _gate_cases()
        if case.get("suite", {}).get("expected") == LIBCTEST_EXPECTED
        and "expect_red" not in case))


def _check_libctest(jobs):
    """`tools/libctest.py`: every test of the vendored libc-test is in a shard
    or says why not, a shard's list, its program's sources and its image's
    links are the same tests, none that runs does nothing, and its header tests
    compile; and each of those comparisons refuses what it is for."""
    try:
        libctest.check_red()
        libctest.check(_split_sawc_clang(), POSIX_DIR, _libctest_shards(),
                       os.path.join(REPO_ROOT, ".build", "libctest"), jobs)
    except (libctest.LibctestError, posixsuite.SuiteError) as e:
        raise ToolError(f"libc-test: {e}")


def _differs(have, want):
    return have != want


def _check_binary128_vectors():
    """Hold the vector file of `posix/tests/binary128` to what
    `tools/binary128_vectors.py` writes, and that the comparison sees one
    changed character."""
    import binary128_vectors as gen

    want = gen.render(gen.make_rows())
    with open(BINARY128_VECTORS) as f:
        have = f.read()
    if _differs(have, want):
        raise ToolError(f"{BINARY128_VECTORS} is not what "
                        "tools/binary128_vectors.py writes: run it, and do "
                        "not edit the file")
    at = len(have) // 2
    changed = have[:at] + ("a" if have[at] != "a" else "b") + have[at + 1:]
    if not _differs(changed, want):
        raise ToolError("the vector file check does not see a changed "
                        "character")


def _descendants(root):
    """The processes below `root`, by parent, as (pid, command) pairs, read
    with `pgrep`."""
    found = []
    todo = [root]
    while todo:
        out = subprocess.run(["pgrep", "-l", "-f", "-P", str(todo.pop())],
                             capture_output=True, text=True).stdout
        for line in out.splitlines():
            pid, _, cmd = line.strip().partition(" ")
            if pid.isdigit():
                found.append((int(pid), cmd))
                todo.append(int(pid))
    return found


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _check_signal_reaches_children(runner=None):
    """Hold that a signal sent to the runner's process group ends the commands
    it runs, as a Ctrl-C at `make sos-test` or the gate's stop does: a child
    that left the group would go on running unowned, outside the suite lock,
    and write into `.build/` while the next run began.

    A process of its own imports the runner and has `_run` run `sleep`, in a
    session of its own (this check's harness, not `_run`); the check waits
    until the `sleep` exists, notes every process below the process, sends
    SIGTERM to its process group, and requires that none of them is left
    within a bound. A command that lived a few seconds only would be gone
    in the bound whatever the signal did, which is why `sleep` is long.
    `runner` is the script to import: the runner itself, or for the check's
    red case a copy whose `_run_no_stdin` starts each command in a session of
    its own, which must fail it. Needs `pgrep`.
    """
    import signal

    runner = runner or os.path.abspath(__file__)
    module = os.path.splitext(os.path.basename(runner))[0]
    code = (f"import sys; sys.path.insert(0, {os.path.dirname(runner)!r}); "
            f"import {module}; {module}._run(['sleep', '600'])")
    proc = subprocess.Popen([sys.executable, "-c", code],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True, env=_environ())
    below = []
    try:
        deadline = time.monotonic() + 60
        while True:
            below = _descendants(proc.pid)
            if any(cmd.startswith("sleep ") for _, cmd in below):
                break
            if proc.poll() is not None or time.monotonic() > deadline:
                raise ToolError("the signal check never saw the runner's "
                                "`sleep` child")
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=60)
        deadline = time.monotonic() + 10
        while (any(_alive(pid) for pid, _ in below)
               and time.monotonic() < deadline):
            time.sleep(0.1)
        left = [(pid, cmd) for pid, cmd in below if _alive(pid)]
        if left:
            raise ToolError("a signal to the runner's process group left its "
                            "commands running: "
                            + "; ".join(f"{pid} {cmd[:80]}"
                                        for pid, cmd in left))
    finally:
        # Whatever the check found, none of it stays.
        for pid, _ in below:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def _check_signal_reaches_children_red():
    """The check's red case: the runner with each command started in a
    session of its own must fail `_check_signal_reaches_children`."""
    with open(os.path.abspath(__file__)) as f:
        text = f.read()
    old = ("                            stdout=subprocess.PIPE, "
           "stderr=subprocess.PIPE,\n"
           "                            text=True, **kw)\n")
    if text.count(old) != 1:
        raise ToolError("the signal check's red case does not find "
                        "`_run_no_stdin`'s Popen")
    mutant = os.path.join(REPO_ROOT, "tools", "sos_runner_session_mutant.py")
    with open(mutant, "w") as f:
        f.write(text.replace(old, old.replace("text=True, **kw)",
                                              "text=True, "
                                              "start_new_session=True, "
                                              "**kw)")))
    try:
        try:
            _check_signal_reaches_children(mutant)
        except ToolError as e:
            if "left its commands running" not in str(e):
                raise
            return
        raise ToolError("the signal check passed a runner whose commands "
                        "start in sessions of their own")
    finally:
        os.remove(mutant)


def _pgrep_pids(pattern):
    """The pids whose command line holds `pattern`."""
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True,
                         text=True).stdout
    return [int(w) for w in out.split() if w.isdigit()]


def _in_runner(runner, body, timeout=120):
    """Runs `body`, Python, in a process of its own that has imported the
    runner `runner` names (the runner itself, or a copy for a red case) as
    `r`, in a session of its own, so the check's harness can end all of it
    whatever the body did. Answers what the body printed. A body that does
    not end by itself is the check's failure, after `timeout` seconds."""
    module = os.path.splitext(os.path.basename(runner))[0]
    code = (f"import os, sys, threading, time; "
            f"sys.path.insert(0, {os.path.dirname(runner)!r}); "
            f"import {module} as r\n{body}")
    proc = subprocess.Popen([sys.executable, "-c", code],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            start_new_session=True, env=_environ())
    try:
        out, _ = proc.communicate(timeout=timeout)
        return out
    except subprocess.TimeoutExpired:
        raise ToolError(f"a check's process did not end in {timeout}s")
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def _red_runner(name, old, new):
    """A copy of this runner with the text `old` (which must be there once)
    replaced by `new`, written beside it as `name`; answers its path."""
    with open(os.path.abspath(__file__)) as f:
        text = f.read()
    if text.count(old) != 1:
        raise ToolError(f"the red case {name} does not find its text once "
                        f"in the runner: {old.strip()[:60]}")
    path = os.path.join(REPO_ROOT, "tools", name)
    with open(path, "w") as f:
        f.write(text.replace(old, new))
    return path


def _red_cases(check, cases):
    """Holds that `check` fails for each of `cases`, `(name, old, new,
    needle)`: a copy of the runner with `old` made `new` must fail it with
    `needle` in what it says, and a check that passes the copy, or fails it
    otherwise, is itself the failure. The copies are run at once."""
    def one(case):
        name, old, new, needle = case
        mutant = _red_runner(f"sos_runner_{name}_mutant.py", old, new)
        try:
            check(mutant)
        except ToolError as e:
            if needle not in str(e):
                return f"{name}: the check failed it, but not as it must: {e}"
            return None
        finally:
            os.remove(mutant)
        return f"{name}: the check passed it"

    with concurrent.futures.ThreadPoolExecutor(len(cases)) as pool:
        failed = [f for f in pool.map(one, cases) if f]
    if failed:
        raise ToolError("a red case of the checks of how a command is ended "
                        "was not red:\n" + "\n".join(failed))


def _check_command_ends_whole(runner=None):
    """Hold that a command the runner ends for its time is ended with every
    process below it. The driver starts a program (a `sleep`) and a helper;
    the helper starts a second `sleep` and a third program, which waits for
    the helper to end and then starts a third `sleep`, so that the third is
    below a process whose parent has gone. The `sleep`s have times nothing
    else has, are found by name, and end themselves in two minutes; the
    other programs end by themselves too.

    Nothing here turns on the host's speed. Each program writes a file when
    it is up. The helper ends only once the runner has looked at the tree
    twice with the rest up (`_CommandTree.look`, counted), and the command's
    time, which the runner reads from `time.monotonic`, does not begin to run
    until the third `sleep` is up too: the runner's own clock is the check's,
    stopped until then. A process paused for any time only delays the
    check. After the command is ended each `sleep` is looked for; a process
    that was killed is gone at once, so the look is short, and any left fails
    the check. `runner` is the script to import: the runner, or a copy for a
    red case. Needs `pgrep`."""
    runner = runner or os.path.abspath(__file__)
    tag = random.randrange(10**5, 10**6)
    marks = [f"{100 + i}.{tag}" for i in range(5)]
    where = tempfile.mkdtemp(prefix="ends-whole-")
    quiet = "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL"

    def up(name):
        return f"open({where + '/' + name!r}, 'w').close()"

    late = ("import os, subprocess, time\n"
            "born = os.getppid()\n"
            f"{up('late')}\n"
            "while os.getppid() == born: time.sleep(0.05)\n"
            f"subprocess.Popen(['sleep', {marks[3]!r}], {quiet})\n"
            f"{up('third')}\n"
            "time.sleep(100)")
    helper = ("import os, subprocess, sys, time\n"
              f"subprocess.Popen(['sleep', {marks[1]!r}], {quiet})\n"
              f"subprocess.Popen([sys.executable, '-c', {late!r}], {quiet})\n"
              f"{up('helper')}\n"
              f"while not os.path.exists({where + '/released'!r}): "
              "time.sleep(0.05)")
    driver = ("import subprocess, sys, time\n"
              f"subprocess.Popen(['sleep', {marks[0]!r}], {quiet})\n"
              f"subprocess.Popen([sys.executable, '-c', {helper!r}], "
              f"{quiet})\n"
              f"{up('driver')}\n"
              "time.sleep(100)")
    body = (f"where = {where!r}\n"
            "def there(*names):\n"
            "    return all(os.path.exists(where + '/' + n) for n in names)\n"
            "looked = [0]\n"
            "real_look = r._CommandTree.look\n"
            "def look(self):\n"
            "    used = real_look(self)\n"
            "    if there('driver', 'helper', 'late'):\n"
            "        looked[0] += 1\n"
            "        if looked[0] >= 2:\n"
            "            open(where + '/released', 'w').close()\n"
            "    return used\n"
            "r._CommandTree.look = look\n"
            "began = []\n"
            "class Clock:\n"
            "    def monotonic(self):\n"
            "        if not began and there('driver', 'helper', 'late', "
            "'third'):\n"
            "            began.append(time.monotonic())\n"
            "        return time.monotonic() - began[0] if began else 0.0\n"
            "r.time = Clock()\n"
            "try:\n"
            f"    r._run_no_stdin([sys.executable, '-c', {driver!r}], "
            "timeout=1, start_new_session=True)\n"
            "except r.ToolError:\n"
            "    print('ended')\n")

    def left():
        return [(pid, m) for m in marks for pid in _pgrep_pids(f"sleep {m}")]

    # A product phase's command is ended the same way: its `sleep` leads a
    # session of its own, which the harness's clean-up of its group would
    # otherwise end.
    product = ("import subprocess, sys, time\n"
               f"subprocess.Popen(['sleep', {marks[4]!r}], {quiet}, "
               "start_new_session=True)\n"
               f"{up('product')}\n"
               "time.sleep(100)")
    body_product = (
        f"where = {where!r}\n"
        "began = []\n"
        "class Clock:\n"
        "    def monotonic(self):\n"
        "        if not began and os.path.exists(where + '/product'):\n"
        "            began.append(time.monotonic())\n"
        "        return time.monotonic() - began[0] if began else 0.0\n"
        "r.time = Clock()\n"
        "r.PRODUCT_TIMEOUT_S = 1\n"
        "r._PRODUCT_SCRATCH = where\n"
        "try:\n"
        f"    r._product_run([sys.executable, '-c', {product!r}])\n"
        "except (r.ToolError, r.subprocess.TimeoutExpired):\n"
        "    print('ended')\n")

    try:
        for what, script in (("command", body), ("product", body_product)):
            said = _in_runner(runner, script)
            if "ended" not in said:
                raise ToolError(f"the {what} that outlives its time was not "
                                f"ended as a failure: {said.strip()}")
            deadline = time.monotonic() + 2
            while left() and time.monotonic() < deadline:
                time.sleep(0.05)
            if left():
                raise ToolError("a command ended for its time left its "
                                "processes running: "
                                + "; ".join(f"{pid} sleep {m}"
                                            for pid, m in left()))
    finally:
        for pid, _ in left():
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        for pid in _pgrep_pids(where):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        shutil.rmtree(where, ignore_errors=True)


def _check_command_ends_whole_red():
    """The check's red cases: a runner that ends only the command itself, and
    one that looks for children below the command alone, and so misses what a
    process starts whose parent has gone, and a product phase's command that is
    ended alone, each fail `_check_command_ends_whole`. The last waits by the
    runner's clock as the runner does, since the check stops that one until
    the command's program is up."""
    _red_cases(_check_command_ends_whole, [
        ("product_alone",
         "        return _run_ended(argv, read_fd, timeout=PRODUCT_TIMEOUT_S, "
         "env=full)",
         "        proc = subprocess.Popen(argv, env=full, stdin=read_fd, "
         "stdout=subprocess.PIPE, stderr=subprocess.PIPE)\n"
         "        began = time.monotonic()\n"
         "        while time.monotonic() - began < PRODUCT_TIMEOUT_S:\n"
         "            with contextlib.suppress(subprocess.TimeoutExpired):\n"
         "                proc.wait(timeout=0.05)\n"
         "        proc.kill()\n"
         "        raise ToolError('ended alone')",
         "left its processes running"),
        ("alone", "    tree.end()\n    # Nothing is left",
         "    proc.kill()\n    # Nothing is left",
         "left its processes running"),
        ("root_only", "        todo = self.alive()\n",
         "        todo = [self.root]\n", "left its processes running")])


def _check_product_beside(runner=None):
    """Hold the rules of the product phase that runs beside the cases, each in
    a process of its own that imports `runner` (the runner, or a copy for a
    red case):

    - Slots: with two job slots, a pool of cases' items and a thread that runs
      the phase's commands one at a time have no more than two at work at
      once, the longest overlap of their times counted from the times each
      writes down, and have two (a check that never saw the slots full would
      hold nothing).
    - Alone: a phase whose commands are shared holders of a `_SharedOrAlone`
      gate and cases that take it alone, each with its time written down,
      never have a command and a case at work together, both are at work, and
      the run ends with every job slot held by a case that waits to be alone.
    - A failing row of the phase is reported while the cases still run, as a
      line printed before the pool's last item ends, and the phase answers it
      as failed, with the row's reason among its lines. The time it is said
      to have taken ends with its work, and not with the wait for it.
    - A phase ended early (`finish` with `cancel`) leaves no command running:
      its row's command, a `sleep` that has a time of its own, is gone, and
      the phase has ended in far less than the command's own time.
    - An interrupt while the run has nothing to do but wait for the phase, or
      for the runner's own checks, ends their commands, and the phase's
      scratch directory is gone.
    - A command that writes in the tree the cases read is named by the
      stamps taken before and after (`_tree_stamp`, `_tree_written`), and one
      that writes in a copy of it, or a file that git does not track, is not.
    - The runner's own checks run in a process of their own (`_BesideChecks`):
      what a command that patches this module and `os.environ` does is not
      seen by the process that started it.
    Needs `pgrep`."""
    runner = runner or os.path.abspath(__file__)
    import tempfile
    where = tempfile.mkdtemp(prefix="sawos-beside-")
    mark = 7000000 + int.from_bytes(os.urandom(3), "big") % 2000000
    slots = '''
spans = []
def item(i):
    began = time.time(); time.sleep(0.4)
    spans.append((began, time.time()))
def commands():
    r._SLOT_LOCAL.per_command = True
    for _ in range(3):
        out = r._run_ended([sys.executable, '-c', 'import time; a = time.time(); time.sleep(0.4); print(a, time.time())'], r.subprocess.DEVNULL).stdout.split()
        spans.append((float(out[0]), float(out[1])))
r._SLOTS.configure(2)
thread = threading.Thread(target=commands)
thread.start()
list(r._map_ordered(3, range(6), item, 'cases'))
thread.join()
edges = sorted([(a, 1) for a, _ in spans] + [(b, -1) for _, b in spans])
at = most = 0
for _, step in edges:
    at += step; most = max(most, at)
print('overlap', most)
'''
    alone = f'''
where = {where!r}
builder = where + '/builder'
open(builder, 'w').write('x')
gate = r._SharedOrAlone()
spans = []
def rows_of(scratch, builder):
    def commands():
        for _ in range(10):
            out = r._run_ended([sys.executable, '-c', 'import time; a = time.time(); time.sleep(0.2); print(a, time.time())'], r.subprocess.DEVNULL).stdout.split()
            spans.append(('product', float(out[0]), float(out[1])))
    return [('commands', lambda: commands())]
phase = r._BesidePhase(rows_of, 3, lambda scratch: scratch, builder, gate)
def case(i):
    time.sleep(0.5)
    with gate.alone():
        began = time.time(); time.sleep(0.2)
        spans.append(('alone', began, time.time()))
list(r._map_ordered(3, range(3), case, 'cases'))
phase.finish()
both = [(a, b) for a in spans if a[0] == 'product' for b in spans
        if b[0] == 'alone' and a[1] < b[2] and b[1] < a[2]]
print('product', sum(1 for x in spans if x[0] == 'product'),
      'alone', sum(1 for x in spans if x[0] == 'alone'),
      'together', len(both))
'''
    report = f'''
where = {where!r}
def rows_of(scratch, builder):
    return [('fine', lambda: None), ('broken', lambda: 'its reason')]
builder = where + '/builder'
open(builder, 'w').write('x')
phase = r._BesidePhase(rows_of, 2, lambda scratch: scratch, builder)
def item(i):
    if i == 0:
        return time.sleep(0.2)
    while phase.thread.is_alive():
        time.sleep(0.05)
    time.sleep(1)
list(r._map_ordered(2, range(2), item, 'cases'))
print('cases ended')
passed, failed = phase.finish()
print('answer', passed, failed)
print('own time', r._PHASES[-1]['seconds'] <= time.monotonic() - phase.began - 1)
'''
    sleeper = ("import subprocess, sys, time\n"
               f"subprocess.Popen(['sleep', '{mark}'])\n"
               f"open('{where}/up', 'w').close()\n"
               "time.sleep(100)")
    cancelled = f'''
where = {where!r}
builder = where + '/builder'
open(builder, 'w').write('x')
r.PRODUCT_TIMEOUT_S = 40
phase = r._BesidePhase(lambda s, b: [('long', lambda: r._product_run([sys.executable, '-c', {sleeper!r}]) and None)], 2, lambda scratch: scratch, builder)
while not os.path.exists(where + '/up'):
    time.sleep(0.05)
began = time.monotonic()
phase.finish(cancel=True)
print('finished', time.monotonic() - began < 10)
'''
    written = f'''
where = {where!r}
tree, copy = where + '/tree', where + '/copy'
os.makedirs(tree + '/tools'); os.makedirs(copy)
open(tree + '/tools/a.saw', 'w').write('a')
for words in (['init', '-q'], ['add', 'tools/a.saw']):
    r.subprocess.run(['git', '-C', tree, *words], check=True)
before = r._tree_stamp(tree)
def writes(path, text):
    r._run_ended([sys.executable, '-c', 'open(' + repr(path) + ', "w").write(' + repr(text) + ')'], r.subprocess.DEVNULL)
writes(copy + '/b', 'x')
writes(tree + '/run.log', 'x')
print('copy', r._tree_written(before, r._tree_stamp(tree)))
writes(tree + '/tools/a.saw', 'yy')
print('tree', r._tree_written(before, r._tree_stamp(tree)))
'''
    patch = ("import os, sys, time\n"
             "m = sys.modules.get(%r)\n"
             "if m is not None:\n"
             "    m.tc = lambda: 'stand-in'\n"
             "os.environ['BESIDE_PROBE'] = 'another'\n"
             f"open('{where}/patched', 'w').close()\n"
             "time.sleep(1)")
    isolated = f'''
where = {where!r}
patch = {patch!r} % r.__name__
before = r.tc
phase = r._BesideChecks('blade', 2, command=[sys.executable, '-c', patch])
while not os.path.exists(where + '/patched'):
    time.sleep(0.05)
time.sleep(0.3)
print('isolated', r.tc is before, 'BESIDE_PROBE' not in os.environ)
phase.finish()
'''
    interrupted = f'''
import signal
where = {where!r}
builder = where + '/builder'
open(builder, 'w').write('x')
r.PRODUCT_TIMEOUT_S = 40
long = [sys.executable, '-c', {sleeper!r}]
def ended(name, beside):
    while not os.path.exists(where + '/up'):
        time.sleep(0.05)
    os.remove(where + '/up')
    began = time.monotonic()
    threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGINT)).start()
    try:
        beside.finish()
        said = 'was not interrupted'
    except KeyboardInterrupt:
        said = time.monotonic() - began < 10
    r._CANCEL.clear()
    print(name, said, beside.thread.is_alive(), flush=True)
ended('checks', r._BesideChecks('blade', 2, command=long))
def rows_of(scratch, builder):
    open(where + '/scratch', 'w').write(scratch)
    return [('long', lambda: r._product_run(long) and None)]
ended('phase', r._BesidePhase(rows_of, 2, lambda scratch: scratch, builder))
print('copy left', os.path.exists(open(where + '/scratch').read()))
'''
    def left_running():
        """The sleeps of this check that are still there after two seconds,
        which are ended."""
        deadline = time.monotonic() + 2
        while _pgrep_pids(f"sleep {mark}") and time.monotonic() < deadline:
            time.sleep(0.05)
        left = _pgrep_pids(f"sleep {mark}")
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        return left

    try:
        said = _in_runner(runner, slots, timeout=60)
        if "overlap 2" not in said:
            raise ToolError("the phase's commands and the cases' items were "
                            "not held to the two job slots: "
                            f"{said.strip()[-200:]}")
        said = _in_runner(runner, alone, timeout=40)
        if "product 10 alone 3 together 0" not in said:
            raise ToolError("a command of the phase and a case that ran "
                            "alone were at work together, or one of them "
                            f"never was: {said.strip()[-300:]}")
        said = _in_runner(runner, report, timeout=60)
        lines = said.splitlines()
        row = next((i for i, l in enumerate(lines)
                    if "product row broken failed" in l), None)
        ended = next((i for i, l in enumerate(lines)
                      if l == "cases ended"), None)
        if row is None or ended is None or row > ended:
            raise ToolError("a failing row of the phase was not reported "
                            "while the cases still ran: "
                            f"{said.strip()[-300:]}")
        if "answer 1 1" not in said or "its reason" not in said:
            raise ToolError("the phase did not answer its failing row as "
                            f"failed, with its reason: {said.strip()[-300:]}")
        if "own time True" not in said:
            raise ToolError("the phase's time is not its own but that of the "
                            f"wait for it: {said.strip()[-300:]}")
        try:
            said = _in_runner(runner, cancelled, timeout=60)
        finally:
            left = left_running()
        if "finished True" not in said or left:
            raise ToolError("a phase that was ended early left its command "
                            f"running: {said.strip()[-200:]} {left}")
        said = _in_runner(runner, isolated, timeout=60)
        if "isolated True True" not in said:
            raise ToolError("the runner's own checks patched the process "
                            f"that started them: {said.strip()[-300:]}")
        try:
            said = _in_runner(runner, interrupted, timeout=120)
        finally:
            left = left_running()
        if ("checks True False" not in said or "phase True False" not in said
                or "copy left False" not in said or left):
            raise ToolError("a wait that was interrupted left what it waited "
                            f"for: {said.strip()[-300:]} {left}")
        said = _in_runner(runner, written, timeout=60)
        if "copy []" not in said or "tree ['tools/a.saw']" not in said:
            raise ToolError("a command's writes were not told apart by where "
                            f"they were made: {said.strip()[-300:]}")
    finally:
        shutil.rmtree(where, ignore_errors=True)


def _check_product_beside_red():
    """The check's red cases: a phase whose commands take no job slot, one
    whose failing row is not counted, one whose failing row is not reported
    until the end, a phase ended early whose command is left, and stamps
    that tell no writes."""
    _red_cases(_check_product_beside, [
        ("beside_no_slot",
         "    with _in_slot(), (gate.shared() if gate else "
         "contextlib.nullcontext()):",
         "    with (gate.shared() if gate else contextlib.nullcontext()):",
         "were not held to the two job slots"),
        ("beside_no_gate",
         "    with _in_slot(), (gate.shared() if gate else "
         "contextlib.nullcontext()):",
         "    with _in_slot():",
         "were at work together"),
        ("beside_gate_first",
         "    with _in_slot(), (gate.shared() if gate else "
         "contextlib.nullcontext()):",
         "    with (gate.shared() if gate else contextlib.nullcontext()), "
         "_in_slot():",
         "did not end in 40s"),
        ("beside_not_failed",
         "        return self.result\n\n\n",
         "        return (self.result[0] + self.result[1], 0)\n\n\n",
         "did not answer its failing row as failed"),
        ("beside_unreported",
         "                if tree_for is not None:\n"
         "                    print(f\"{CROSS} product row",
         "                if False:\n"
         "                    print(f\"{CROSS} product row",
         "while the cases still ran"),
        ("beside_left",
         '        if _CANCEL.is_set():\n'
         '            why = "was cancelled, the run being at its end"\n'
         '            break\n',
         '', "left its command running"),
        ("beside_time_of_the_wait",
         "        seconds = self.seconds\n        for line in self.lines:",
         "        seconds = time.monotonic() - self.began\n"
         "        for line in self.lines:",
         "is not its own but that of the wait"),
        ("beside_wait_left",
         "    except BaseException:\n        _CANCEL.set()\n"
         "        thread.join()\n        raise\n",
         "    except BaseException:\n        raise\n",
         "a wait that was interrupted left"),
        ("beside_in_thread",
         "        env = _environ()\n        env.pop(buildstore.STORE_ENV, "
         "None)\n        try:\n            done = _run_started(self.command, "
         "subprocess.DEVNULL,\n                                "
         "timeout=BESIDE_CHECKS_TIMEOUT_S, env=env)\n",
         "        try:\n            exec(self.command[2], {})\n"
         "            done = subprocess.CompletedProcess([], 0, '', '')\n",
         "patched the process that started them"),
        ("beside_no_stamp",
         "    return sorted(path for path in before.keys() | after.keys()\n"
         "                  if before.get(path) != after.get(path))",
         "    return []", "were not told apart")])


def _stand_in_blade(where):
    """A program named `blade` in `where` for the checks of a hosted test's
    bounds: it starts a driver, which starts a program that takes memory in
    10 MB steps to 300 MB and says so in a file; that one holds it until it
    is ended, or for two minutes. The program that grows is the command's
    grandchild, as a test program under `blade` is. Answers its path."""
    grower = ("import os, time\n"
              "held = []\n"
              "for _ in range(30):\n"
              "    held.append(os.urandom(10 * 2**20)); time.sleep(0.05)\n"
              f"open({where + '/full'!r}, 'w').close()\n"
              "time.sleep(100)")
    driver = ("import subprocess, sys\n"
              f"subprocess.run([sys.executable, '-c', {grower!r}])")
    path = os.path.join(where, "blade")
    with open(path, "w") as f:
        f.write(f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                f"subprocess.run([sys.executable, '-c', {driver!r}])\n")
    os.chmod(path, 0o755)
    return path


def _check_memory_bound(runner=None):
    """Hold that a hosted test whose processes hold more than the bound is
    ended and named, however deep in the command's tree the memory is.
    `_blade_test` runs a stand-in for Blade (`_stand_in_blade`) whose
    grandchild takes 300 MB, with the bound set to 100 MB for the run (the
    constant's own value is `_check_bounds_given`'s). The command must be
    ended, and the failure must say the size and the bound after the command
    it names.

    A run that is not ended is known without waiting on the clock: the check
    counts the runner's looks at the tree once the program has all it takes
    and calls it not ended after three. A runner that stalls only delays
    them. `runner` is the script to import: the runner, or a copy for a red
    case."""
    where = tempfile.mkdtemp(prefix="memory-bound-")
    blade = _stand_in_blade(where)
    body = (f"where = {where!r}\n"
            "r.HOSTED_TEST_MEMORY_BYTES = 100 * 2**20\n"
            "after = [0]\n"
            "real_look = r._CommandTree.look\n"
            "def look(self):\n"
            "    if os.path.exists(where + '/full'):\n"
            "        after[0] += 1\n"
            "    return real_look(self)\n"
            "r._CommandTree.look = look\n"
            "said = []\n"
            "def call():\n"
            "    try:\n"
            f"        r._blade_test({blade!r}, where, r._environ(), "
            "check=True)\n"
            "        said.append('completed')\n"
            "    except r.ToolError as e:\n"
            "        said.append('ended ' + ' '.join(l for l in "
            "str(e).splitlines() if 'past its bound' in l))\n"
            "t = threading.Thread(target=call, daemon=True)\n"
            "t.start()\n"
            "while t.is_alive() and after[0] < 3:\n"
            "    time.sleep(0.02)\n"
            "print(said[0] if said else 'not ended')\n")
    try:
        said = _in_runner(runner or os.path.abspath(__file__), body)
    finally:
        for pid in _pgrep_pids(where):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        shutil.rmtree(where, ignore_errors=True)
    if not re.search(r"^ended .*used \d+ MB, past its bound of 100 MB and "
                     r"was ended", said, re.M):
        raise ToolError("a test whose grandchild took three times the memory "
                        f"bound was not ended and named: {said.strip()}")


def _check_memory_bound_red():
    """The check's red cases: a runner whose bound never trips, one that
    counts the footprint of the command alone and one that counts it and its
    children, and not what is below, each fail `_check_memory_bound`."""
    count = "        return sum(seen[1] for pid in self.alive()\n"
    _red_cases(_check_memory_bound, [
        ("unbound", "        if memory is not None and used > memory:\n"
                    "            why = (f",
         "        if False and used > memory:\n            why = (f",
         "was not ended"),
        ("command_alone", count,
         "        return sum(seen[1] for pid in [self.root]\n",
         "was not ended"),
        ("one_level", count,
         "        return sum(seen[1] for pid in [self.root] "
         "+ _children_of(self.root)\n", "was not ended")])


def _blade_test_sites(path):
    """What a runner's source does with `blade test`: the names of the
    functions that start it themselves (a list of a Blade and "test"), and
    for each call of `_blade_test` the function it is in, and whether it
    gives `mutant`, `check`."""
    with open(path) as f:
        tree = ast.parse(f.read())
    starts, calls = set(), []

    def visit(node, inside):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = node.name
        if (isinstance(node, ast.List) and len(node.elts) == 2
                and isinstance(node.elts[1], ast.Constant)
                and node.elts[1].value == "test"
                and isinstance(node.elts[0], ast.Name)
                and node.elts[0].id.startswith("blade")):
            starts.add(inside)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_blade_test"):
            given = {k.arg: getattr(k.value, "value", None)
                     for k in node.keywords}
            calls.append((inside, bool(given.get("mutant")),
                          bool(given.get("check"))))
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, None)
    return starts, sorted(calls)


def _check_bounds_given(runner=None):
    """Hold the bounds of a hosted test where they are given. Every run of a
    package's `blade test` goes through `_blade_test`: no other function of
    the runner starts one (but the checks of a missing Blade and of its
    directory), and each place that calls it is the one the tree has, a
    mutant's with `mutant` and no other's. `_blade_test` hands
    `_run_no_stdin` the time of its kind and `HOSTED_TEST_MEMORY_BYTES`,
    through `_run` as well, which a stand-in for `_run_no_stdin` that notes
    what it is given shows. The memory bound is held to a range: at least
    four times `HOSTED_TEST_LARGEST_BYTES`, and at most a quarter of the
    machine's memory, and a mutant's time is shorter than a package's."""
    runner = runner or os.path.abspath(__file__)
    starts, calls = _blade_test_sites(runner)
    others = starts - {"_blade_test", "_check_timeout_guard",
                       "_check_blade_dir"}
    if others:
        raise ToolError("a hosted test is started without `_blade_test`, by "
                        + ", ".join(sorted(others)))
    want = [("_check_hosted_mutant", True, False),
            ("_check_layouts", False, False),
            ("_check_documents", False, True),
            ("box_hosted", False, False),
            ("test", False, True)]
    if calls != sorted(want):
        raise ToolError("`_blade_test` is called as it must not be: "
                        f"{calls}, not {sorted(want)}")
    body = ("import subprocess\n"
            "noted = []\n"
            "def stand_in(cmd, timeout=None, memory=None, **kw):\n"
            "    noted.append((timeout, memory))\n"
            "    return subprocess.CompletedProcess(cmd, 0, '', '')\n"
            "r._run_no_stdin = stand_in\n"
            "env = r._environ()\n"
            "for mutant, check in ((False, False), (True, False), "
            "(False, True), (True, True)):\n"
            "    r._blade_test('blade', '.', env, mutant=mutant, "
            "check=check)\n"
            "    want = (r.HOSTED_MUTANT_TIMEOUT_S if mutant else "
            "r.HOSTED_TEST_TIMEOUT_S, r.HOSTED_TEST_MEMORY_BYTES)\n"
            "    if noted[-1] != want:\n"
            "        print('gave', noted[-1], 'for', mutant, check, "
            "'not', want)\n"
            "ram = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')\n"
            "bound = r.HOSTED_TEST_MEMORY_BYTES\n"
            "if not 4 * r.HOSTED_TEST_LARGEST_BYTES <= bound <= ram // 4:\n"
            "    print('the bound', bound, 'is not in', "
            "4 * r.HOSTED_TEST_LARGEST_BYTES, ram // 4)\n"
            "if r.HOSTED_MUTANT_TIMEOUT_S >= r.HOSTED_TEST_TIMEOUT_S:\n"
            "    print('a mutant has no shorter time')\n"
            "print('checked')\n")
    said = _in_runner(runner, body)
    if said.strip() != "checked":
        raise ToolError(f"the bounds of a hosted test are not given: "
                        f"{said.strip()}")


def _check_bounds_given_red():
    """The check's red cases: `_run` that does not hand the bound on,
    `_blade_test` without it, a hosted test and a mutant that start Blade
    themselves, a mutant that does not say it is one, and a bound a thousand
    times as large, each fail `_check_bounds_given`."""
    _red_cases(_check_bounds_given, [
        ("run_drops", "        proc = _run_no_stdin(cmd, timeout=timeout, "
                      "memory=memory, **kw)",
         "        proc = _run_no_stdin(cmd, timeout=timeout, **kw)",
         "not given"),
        ("test_drops", "               memory=HOSTED_TEST_MEMORY_BYTES)\n",
         "               memory=None)\n", "not given"),
        ("package_alone", "        _blade_test(blade_bin, package, env, "
                          "check=True)",
         "        _run([blade_bin, \"test\"], cwd=package, env=env)",
         "without `_blade_test`"),
        ("mutant_alone", "        proc = _blade_test(blade_bin, package, env, "
                         "mutant=True)",
         "        proc = _run_no_stdin([blade_bin, \"test\"], cwd=package, "
         "env=env)", "without `_blade_test`"),
        ("mutant_not", "        proc = _blade_test(blade_bin, package, env, "
                       "mutant=True)",
         "        proc = _blade_test(blade_bin, package, env)",
         "called as it must not be"),
        ("huge", "HOSTED_TEST_MEMORY_BYTES = 3 "
                 "* 2**30\n",
         "HOSTED_TEST_MEMORY_BYTES = 3 * 2**40\n", "is not in")])


SUITE_LOCK = os.path.join(REPO_ROOT, "tools", "suite_lock.sh")


def _check_suite_lock(script=SUITE_LOCK):
    """Hold `tools/suite_lock.sh` to its lock's rules, on a lock directory of
    the check's own: a command runs under a lock of its own, which is gone when
    it ends; a lock whose owner is no process is cleared; one whose owner is
    alive and may not be signalled (pid 1, for any user but root) is waited on
    and left as it is; and a lock whose owner changed while the command ran is
    not released. `free` says whether the lock is held, and `release-if --run`
    gives back the lock of the run it is given, and no other, once its
    processes are gone. The run's name is beside the lock and never in it, so
    that the lock of one that was KILLed holds its `owner` alone, as every
    copy of the script expects. `script` is the script, or a copy with one
    rule broken."""
    gone = subprocess.Popen(["true"])
    gone.wait()
    with tempfile.TemporaryDirectory() as scratch:
        lock = os.path.join(scratch, "lock")
        owner = os.path.join(lock, "owner")

        def held_by():
            try:
                with open(owner) as f:
                    return f.read().strip()
            except FileNotFoundError:
                return None

        def take(pid):
            os.mkdir(lock)
            with open(owner, "w") as f:
                f.write(f"{pid}\n")

        # The server names its run in the environment, this check's too when
        # the gate runs it, and a script here is told of a run by `ask` alone.
        plain = {k: v for k, v in os.environ.items()
                 if not k.startswith("SAWTRACKER_")}

        def run(command):
            return subprocess.run(["/bin/bash", script, "--lock", lock,
                                   "/bin/sh", "-c", command], env=plain,
                                  capture_output=True, text=True, timeout=60)

        ran = run(f"cat '{owner}'")
        if not ran.stdout.strip().isdigit() or os.path.exists(lock):
            raise ToolError("suite lock: a command did not run under a lock "
                            f"that was gone after it: {ran.stdout}"
                            f"{ran.stderr}")
        take(gone.pid)
        ran = run("echo ran")
        if ran.stdout.strip() != "ran" or "is dead; clearing" not in \
                ran.stderr:
            raise ToolError("suite lock: a lock whose owner is no process was "
                            f"not cleared: {ran.stdout}{ran.stderr}")
        take(1)
        waiter = subprocess.Popen(["/bin/bash", script, "--lock", lock,
                                   "/bin/sh", "-c", "echo ran"], env=plain,
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, text=True)
        try:
            # The script's first line says which it does.
            said = waiter.stderr.readline()
        finally:
            waiter.kill()
            waiter.wait()
            waiter.stderr.close()
        if "waiting for the suite lock (owner 1)" not in said or \
                held_by() != "1":
            raise ToolError("suite lock: a lock whose owner is alive and may "
                            f"not be signalled was not waited on: {said}")
        shutil.rmtree(lock)
        run(f"echo 1 > '{owner}'")
        if held_by() != "1":
            raise ToolError("suite lock: a command released a lock whose "
                            "owner was no longer its script")
        shutil.rmtree(lock)

        def ask(*words, run=None, group=None):
            env = {**plain, "SUITE_LOCK_TRIES": "1"}
            env.update({} if run is None else {"SAWTRACKER_RUN": run})
            env.update({} if group is None
                       else {"SAWTRACKER_KILLED_PGID": str(group)})
            return subprocess.run(["/bin/bash", script, "--lock", lock,
                                   *words], capture_output=True, text=True,
                                  timeout=60, env=env)
        if ask("free").returncode != 0:
            raise ToolError("suite lock: `free` does not say that nobody "
                            "holds the lock")
        beside = f"{lock}.run"
        ask("true")
        if os.path.exists(beside):
            raise ToolError("suite lock: a run the server did not make is "
                            "named beside its lock")
        # The command KILLs the script, as the server does a run of its own.
        ran = ask("/bin/sh", "-c", f"cat '{owner}' '{beside}'; kill -9 $PPID",
                  run="r1")
        said = ran.stdout.split("\n")
        if len(said) != 3 or said[1] != f"{said[0]} r1":
            raise ToolError("suite lock: a server's run and its owner are not "
                            "named beside the lock it holds: "
                            f"{ran.stdout}{ran.stderr}")
        if held_by() != said[0] or os.listdir(lock) != ["owner"]:
            raise ToolError("suite lock: the lock of a run that was KILLed "
                            "holds more than its owner")
        if ask("true").returncode != 0 or os.path.exists(lock):
            raise ToolError("suite lock: the lock of a run that was KILLed "
                            "was not cleared")
        # A process that lives, the first of a group of its own.
        lives = subprocess.Popen(["sleep", "60"], start_new_session=True)
        atexit.register(lives.kill)
        for pid, names, asked, group, kept in (
                (gone.pid, f"{gone.pid} r1", "r2", gone.pid,
                 "it is not run r2's"),
                (gone.pid, None, "r1", gone.pid, "nothing names the run"),
                (gone.pid, f"{lives.pid} r1", "r1", gone.pid,
                 "nothing names the run"),
                (gone.pid, f"{gone.pid} r1", None, gone.pid, "names no run"),
                (gone.pid, f"{gone.pid} r1", "r1", None,
                 "names no process group"),
                (lives.pid, f"{lives.pid} r1", "r1", gone.pid,
                 "is still there"),
                (gone.pid, f"{gone.pid} r1", "r1", lives.pid,
                 "is still there"),
                (gone.pid, f"{gone.pid} r1", "r1", gone.pid, None)):
            take(pid)
            if os.path.exists(beside):
                os.remove(beside)
            if names is not None:
                with open(beside, "w") as f:
                    f.write(f"{names}\n")
            if ask("free").returncode != 1:
                raise ToolError("suite lock: `free` says a held lock is free")
            ran = ask("release-if", "--run", run=asked, group=group)
            if kept is None:
                if ran.returncode != 0 or os.path.exists(lock):
                    raise ToolError("suite lock: the lock of a run that was "
                                    f"KILLed was not given back: {ran.stderr}")
                continue
            if ran.returncode != 1 or kept not in ran.stderr or \
                    held_by() != str(pid):
                raise ToolError("suite lock: `release-if` did not keep a lock "
                                f"for {kept!r}: {ran.stdout}{ran.stderr}")
            shutil.rmtree(lock)
        lives.kill()
        lives.wait()


def _check_suite_lock_red():
    """The check's red cases: a script that takes every owner it may not
    signal for dead, one that releases a lock that is not its own, one that
    names a run in the lock, one that gives back another run's, one that takes
    an earlier run's name for its owner's and one that gives back a run's that
    lives, must each fail `_check_suite_lock` by the rule it breaks."""
    with open(SUITE_LOCK) as f:
        text = f.read()
    for old, new, want in (
            ('kill -0 "$1" 2>&1 | grep -q "No such process"',
             '! kill -0 "$1" 2>/dev/null', "was not waited on"),
            ('echo "$$ $SAWTRACKER_RUN" > "$LOCK.run"\n',
             'echo "$$ $SAWTRACKER_RUN" | tee "$LOCK.run" > "$LOCK/run"\n',
             "holds more than its owner"),
            ('    [ "$run" = "$SAWTRACKER_RUN" ] ||\n'
             '        keep "it is not run $SAWTRACKER_RUN\'s (owner $owner)"\n',
             "", "\"it is not run r2's\""),
            ('    [ "$pid" = "$owner" ] ||\n'
             '        keep "nothing names the run of its owner (owner $owner)"\n',
             "", "'nothing names the run'"),
            ('until dead "$owner" && ', "until ", "'is still there'"),
            ('    [ "$(cat "$LOCK/owner" 2>/dev/null)" = "$$" ] || return 0\n',
             "", "no longer its script")):
        if text.count(old) != 1:
            raise ToolError(f"the suite lock's red case does not find {old!r}")
        with tempfile.TemporaryDirectory() as scratch:
            broken = os.path.join(scratch, "suite_lock.sh")
            with open(broken, "w") as f:
                f.write(text.replace(old, new))
            try:
                _check_suite_lock(broken)
            except ToolError as e:
                if want not in str(e):
                    raise
                continue
        raise ToolError("the suite lock's check passed a script without "
                        f"{old!r}")


def _check_gate_choice():
    """`tools/gate.py`, the server's run of a patch: the run it chooses in
    each scene of `gatecheck`, a script with each rule broken choosing the
    wrong one, and the files of the tree it goes by."""
    with tempfile.TemporaryDirectory() as scratch:
        wrong = (gatecheck.check(REPO_ROOT, os.path.join(scratch, "green"))
                 + gatecheck.check_red(REPO_ROOT, os.path.join(scratch, "red"))
                 + gatecheck.check_tree(REPO_ROOT,
                                        os.path.join(scratch, "tree")))
    if wrong:
        raise ToolError("the gate's choice of a run: " + "; ".join(wrong))


def _check_documents(blade_bin):
    """The tests that read documents: the image builder's own, which hold
    `docs/formats.md` to its readers, and the case files' check, which holds
    the document's part about them to theirs. `make sos-docs` runs these, all
    that a patch of documents alone gets, and with them the check of the
    choice itself: a patch runs its own `tools/gate.py`, and one that chose
    the short run for everything would otherwise pass by it."""
    _check_gate_choice()
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    _blade_test(blade_bin, SOSIMAGE_DIR, env, check=True)
    _check_case_files()
    print(f"{GREEN}{BOLD}THE DOCUMENTS' TESTS PASSED{RESET} (the image "
          "builder's own, the case files' check and the gate's choice)")


def _check_stage_compiler(use=None):
    """Hold `_use_stage_compiler`'s rules on fake checkouts: a fetched checkout
    whose shim leaves a stage-2 binary runs that binary; a checkout the
    environment named, a compiler the operator named, a shim that fails and a
    checkout with no stage-2 binary keep the resolver's answer."""
    use = use or _use_stage_compiler

    class Fake:
        def __init__(self, root, argv, source="fetch"):
            self.root = root
            self.sawc_argv = list(argv)
            self.source = source

    with tempfile.TemporaryDirectory() as scratch:
        def checkout(name, shim_body, stage):
            root = os.path.join(scratch, name)
            os.makedirs(os.path.join(root, "bin"))
            os.makedirs(os.path.join(root, ".build"))
            shim = os.path.join(root, "bin", "sawc")
            with open(shim, "w") as f:
                f.write("#!/bin/sh\n" + shim_body + "\n")
            os.chmod(shim, 0o755)
            if stage:
                path = os.path.join(root, ".build", "sawc-stage2")
                with open(path, "w") as f:
                    f.write("#!/bin/sh\nexit 0\n")
                os.chmod(path, 0o755)
            return root, shim

        root, shim = checkout("good", "exit 0", True)
        t = Fake(root, [shim])
        use(t)
        stage = os.path.join(root, ".build", "sawc-stage2")
        if t.sawc_argv != [stage]:
            raise ToolError("the stage compiler: a checkout with a stage-2 "
                            f"binary still runs {t.sawc_argv}")
        live = Fake(root, [shim], source="SAWLANG_ROOT")
        use(live)
        if live.sawc_argv != [shim]:
            raise ToolError("the stage compiler: a checkout the environment "
                            "named, which may move during the run, was "
                            "given its stage-2 binary")
        named = Fake(root, ["/opt/my/sawc"])
        use(named)
        if named.sawc_argv != ["/opt/my/sawc"]:
            raise ToolError("the stage compiler: a compiler the operator "
                            "named was replaced")
        root, shim = checkout("failing", "exit 1", True)
        t = Fake(root, [shim])
        use(t)
        if t.sawc_argv != [shim]:
            raise ToolError("the stage compiler: a shim that fails was "
                            "passed over")
        root, shim = checkout("bare", "exit 0", False)
        t = Fake(root, [shim])
        use(t)
        if t.sawc_argv != [shim]:
            raise ToolError("the stage compiler: a checkout with no stage-2 "
                            "binary was given one")


def _check_stage_compiler_red():
    """`_check_stage_compiler` refuses a rule that leaves the shim in place."""
    try:
        _check_stage_compiler(use=lambda t: None)
    except ToolError:
        return
    raise ToolError("the stage compiler's check passed a rule that never "
                    "switches to the stage-2 binary")


def _check_timeout_guard():
    """Hold `_timeout_red_refusal` to its cases: a mutant whose boot was
    killed at its deadline is refused by name unless listed, and every other
    run is let through."""
    mutant = {"name": "some_mutant", "expect_red": True}
    wrong = []
    if _timeout_red_refusal(mutant, True, {}) is None:
        wrong.append("an unlisted mutant that timed out passed")
    elif "some_mutant" not in _timeout_red_refusal(mutant, True, {}):
        wrong.append("the refusal does not name the case")
    if _timeout_red_refusal(mutant, False, {}) is not None:
        wrong.append("a mutant that stopped was refused")
    if _timeout_red_refusal(mutant, True, {"some_mutant": "why"}) is not None:
        wrong.append("a listed mutant was refused")
    if _timeout_red_refusal({"name": "plain"}, True, {}) is not None:
        wrong.append("a case that is no mutant was refused")
    if _timeout_red_refusal(dict(mutant, hangs=True), True, {}) is not None:
        wrong.append("a case that hangs by its nature was refused")
    unreasoned = [n for n, why in _tree_cases().timeouts.items() if not why]
    if unreasoned:
        wrong.append(f"{unreasoned} are listed with no reason")
    if wrong:
        raise ToolError("the timeout guard misjudges: " + "; ".join(wrong))


def _check_timeout_guard_red():
    """The guard's red case: a case made to hang that is not on the list
    must fail a run of `_note_timeout` by name, and one on the list must
    not."""
    rec = {"timed_out": True}
    hung = {"name": "made_to_hang", "expect_red": True}
    refusal = _note_timeout(hung, rec, {})
    if refusal is None or "made_to_hang" not in refusal:
        raise ToolError("a mutant made to hang, not on the list, did not "
                        "fail the run by name")
    if _note_timeout(hung, {"timed_out": True},
                     {"made_to_hang": "its rule is a hang"}) is not None:
        raise ToolError("a mutant on the list was refused")


def _check_seed_refusal():
    """Hold `_is_qemu_seed` to every spelling of `-seed`, and to the
    neighbours it must let through."""
    refused = ["-seed", "--seed", "-seed=1", "--seed=1"]
    passed = ["seed", "-seedx", "--seeds", "-cpu", "rv32,zkr=on"]
    wrong = ([a for a in refused if not _is_qemu_seed(a)]
             + [a for a in passed if _is_qemu_seed(a)])
    if wrong:
        raise ToolError("the -seed refusal misjudges: " + ", ".join(wrong))


# What a profile whose kernel says its exit status on the console gets for a
# run whose last line is not that line (`_console_exit`): the machine stopped
# without the kernel saying why, which no status of the kernel's is.
NO_EXIT_LINE = -1

# The line the arm64 kernel writes last, before it powers the machine off:
# the status in decimal, between two newlines (hal/arm64/kernel/sink.c).
EXIT_LINE = re.compile(r"\nSOS exit status ([0-9]+)\n\Z")


def _console_exit(arch, status, out, timed_out):
    """The exit status and transcript of a boot on a profile whose kernel
    stops the machine with PSCI (`exit_on_console`): the emulator's own
    status is 0 whatever the kernel meant, so the status is the number in the
    transcript's last line, taken out of the transcript, and held to the
    eight bits an emulator's exit status has. A run with no such line, a
    machine that stopped by itself or a kernel that never got to say, has
    `NO_EXIT_LINE`, and never the emulator's 0, which would read as a pass it
    did not earn. A run that timed out has neither a status nor a line."""
    if not arch.get("exit_on_console") or timed_out:
        return status, out
    found = EXIT_LINE.search(out)
    if found is None:
        return (status if status else NO_EXIT_LINE), out
    return int(found.group(1)) & 0xFF, out[:found.start()]


# A case's typed dialogue (`dialogue`): a list of `{"after": A, "type": T}`.
# Each step waits until the console has printed `A`, looking only past where
# the previous step's `after` matched, and then types `T` byte by byte behind
# `SERIAL_TYPE_DELAY_S` (or all at once with `stdin_at_once`). Control bytes
# are typed as any other. Nothing waits on a clock: a step waits on text the
# guest printed, and a run that ends before it appeared is the case's failure,
# named by the step, not the harness's timeout. A case holds a `dialogue` or a
# `stdin`, not both.
#
# A step is unmet in two ways. Its text was never printed (`NEVER_PRINTED`): the
# console decided that, and it is the whole reason. Or its text came and the
# guest was gone before all of it was typed: whether the last bytes still go in
# is the host's speed, so the transcript is judged as any other and what is
# wrong with it is in the reason too (`_judge_boots`).
DIALOGUE_UNMET = "\n\0dialogue step "
NEVER_PRINTED = "was never printed"


class _Dialogue:
    """The typist of a `dialogue`, a thread that owns the write end `fd` of
    the guest's console input for its whole life, including the closing.

    The run feeds it the console's output with `note` as the output arrives,
    and ends it with `finish` once the emulator has ended and its last output
    has been noted; `finish` returns the text a run that ended short of a step
    adds to its transcript (`DIALOGUE_UNMET`), or "" when every step was
    typed."""

    def __init__(self, steps, fd, at_once=False):
        if (not isinstance(steps, (list, tuple)) or not steps
                or not all(isinstance(s, dict)
                           and set(s) == {"after", "type"}
                           and isinstance(s["after"], str)
                           and isinstance(s["type"], str) for s in steps)):
            os.close(fd)
            raise ToolError("a dialogue is a non-empty list of "
                            "{after: text, type: text} steps")
        self.steps = steps
        self.fd = fd
        self.at_once = at_once
        self.out = bytearray()
        self.done = False
        self.unmet = ""
        self.cv = threading.Condition()
        self.thread = threading.Thread(target=self._type, daemon=True)
        self.thread.start()

    def note(self, chunk):
        with self.cv:
            self.out += chunk
            self.cv.notify_all()

    def finish(self):
        with self.cv:
            self.done = True
            self.cv.notify_all()
        self.thread.join()
        return self.unmet

    def _type(self):
        pos = 0
        lost = None
        try:
            for n, step in enumerate(self.steps, 1):
                want = step["after"].encode()
                with self.cv:
                    while True:
                        at = self.out.find(want, pos)
                        if at >= 0 or self.done:
                            break
                        self.cv.wait(0.5)
                    if at < 0:
                        self.unmet = (f"{DIALOGUE_UNMET}{n} of "
                                      f"{len(self.steps)}: {step['after']!r} "
                                      f"{NEVER_PRINTED}\n")
                        return
                    pos = at + len(want)
                if lost is not None:
                    continue
                try:
                    for ch in step["type"].encode():
                        if not self.at_once:
                            time.sleep(SERIAL_TYPE_DELAY_S)
                        os.write(self.fd, bytes([ch]))
                except OSError:
                    lost = n        # the guest stopped before it was typed
            if lost is not None:
                self.unmet = (f"{DIALOGUE_UNMET}{lost} of "
                              f"{len(self.steps)}: the guest ended before "
                              f"{self.steps[lost - 1]['type']!r} was typed\n")
        finally:
            os.close(self.fd)


def _check_dialogue_gone(typist=None):
    """Hold the typist's second refusal without an emulator: a step whose text
    has been printed, typed into a console the guest has already closed, ends
    the run with the line that names the step. The pipe's read end is closed
    before the typist starts, so its first write fails (Python ignores
    SIGPIPE, so the write raises) whatever the host's speed."""
    typist = typist or _Dialogue
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    dialogue = typist([{"after": "the last line", "type": "ok"}], write_fd,
                      at_once=True)
    dialogue.note(b"the last line\n")
    said = dialogue.finish()
    want = ("dialogue step 1 of 1: the guest ended before 'ok' was typed")
    if want not in said:
        raise ToolError("the dialogue: a step typed to a closed console "
                        f"said {said!r}, not {want!r}")


def _check_dialogue_judged(judge=None):
    """What a boot's unmet step does to its reason (`_judge_boots`), over boots
    made up here: a text never printed is the whole reason; a guest that was
    gone before a step was typed is judged by its transcript too, so that a
    mutant is red by the line it lacks however fast the host types; and a
    transcript with nothing wrong is refused all the same, by the step."""
    judge = judge or _judge_boots
    case = {"name": "made_up", "expect_out": ["ready", "the line"],
            "expect_clean_exit": True}
    arch = ARCHES[0]
    never = "dialogue step 1 of 1: 'ready' " + NEVER_PRINTED
    gone = "dialogue step 1 of 1: the guest ended before 'x' was typed"
    lacks = "missing expected output"
    rows = (
        ("a text never printed", "boot\n", never, [never], [lacks]),
        ("a guest gone, a line missing", "ready\n", gone, [gone, lacks], []),
        ("a guest gone, nothing missing", "ready\nthe line\n", gone, [gone],
         [lacks]),
    )
    for what, out, step, has, lacks_it in rows:
        said = out + DIALOGUE_UNMET + step[len("dialogue step "):] + "\n"
        ok, reason, _ = judge(case, arch, lambda: (0, said, False, None))
        if ok or not all(t in reason for t in has) \
                or any(t in reason for t in lacks_it):
            raise ToolError(f"the dialogue's judge, {what}: {ok}, {reason!r}")


def _check_dialogue_judged_red():
    """`_check_dialogue_judged` refuses a judge that takes every unmet step for
    the whole reason, and one that forgets the step."""
    def step_alone(case, arch, boot):
        out = boot()[1]
        return False, out[out.index(DIALOGUE_UNMET):].strip("\n\0"), out

    def forgets(case, arch, boot):
        status, out, late, peer = boot()
        plain = out[:out.index(DIALOGUE_UNMET)]
        return _judge_boots(case, arch, lambda: (status, plain, late, peer))

    for judge in (step_alone, forgets):
        try:
            _check_dialogue_judged(judge=judge)
        except ToolError:
            continue
        raise ToolError(f"the check of the dialogue's judge passed "
                        f"{judge.__name__}")


def _check_dialogue_gone_red():
    """`_check_dialogue_gone` refuses a typist that says nothing of a step it
    could not type."""
    class Silent(_Dialogue):
        def finish(self):
            super().finish()
            return ""

    try:
        _check_dialogue_gone(typist=Silent)
    except ToolError:
        return
    raise ToolError("the dialogue's check passed a typist that never names "
                    "the step it could not type")


def _run_qemu_dialogue(cmd, steps, at_once, timeout_s):
    """`_run_qemu`'s run of a case with a `dialogue`: the same emulator and
    the same results, the console read as it is printed so each step can
    wait for its text."""
    read_fd, write_fd = os.pipe()
    proc = subprocess.Popen(cmd, stdin=read_fd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            env=verdicts.EMULATOR_ENV)
    os.close(read_fd)
    dialogue = _Dialogue(steps, write_fd, at_once)
    chunks = []

    def reader():
        while True:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                return
            chunks.append(chunk)
            dialogue.note(chunk)

    watcher = threading.Thread(target=reader, daemon=True)
    watcher.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        timed_out = True
    watcher.join()
    proc.stdout.close()
    unmet = dialogue.finish()
    out = b"".join(chunks).decode(errors="replace")
    if unmet and not timed_out:
        out += unmet
    return (None if timed_out else proc.returncode), out, timed_out


# =============================================================================
# The verdicts kept from one gate to the next (`tools/verdicts.py`)
# =============================================================================

# This run's store, and the tools its verdicts rest on. A run that names cases
# keeps none and boots what it names; `SOS_VERDICTS_DIR` gives it a store.
_VERDICTS = None
_TOOLS = None
# The groups of cases this run has come to the end of.
_ENDED = set()

# The runner's own part in a verdict: what boots a case, holds its row and
# judges it, whole files, so that no line of them can be left out.
VERDICT_CODE = ("sos_runner.py", "verdicts.py", "casefiles.py", "casekinds.py")


def _version_of(argv):
    """The first line a tool says of its version."""
    ran = subprocess.run(argv, capture_output=True, text=True,
                         stdin=subprocess.DEVNULL)
    said = (ran.stdout or ran.stderr).strip().splitlines()
    return said[0] if said else "says no version"


def _start_verdicts(suite, narrowed, emulators, clang, lld, triples=()):
    """Take note of the run's tools, which its header names, and open the
    store of verdicts in the mode `SOS_VERDICTS` asks for. `emulators` is the
    path of each, and `triples` the targets the run builds for."""
    global _VERDICTS, _TOOLS
    mode = os.environ.get(verdicts.MODE_ENV) or "off"
    base = os.environ.get(verdicts.DIR_ENV)
    if mode not in verdicts.MODES:
        print(f"{RED}{verdicts.MODE_ENV} must be one of "
              f"{', '.join(verdicts.MODES)} (got {mode!r}){RESET}",
              file=sys.stderr)
        sys.exit(2)
    if narrowed and not base:
        mode = "off"
    _VERDICTS = verdicts.Store(base or verdicts.DIR, suite, mode, _run_name(),
                               of_all=not narrowed)
    if narrowed and mode == "off":
        return
    try:
        _TOOLS = _say_tools(emulators, clang, lld, triples)
    except (verdicts.VerdictError, ToolError) as e:
        print(f"{RED}the run's tools cannot be told from others: {e}{RESET}",
              file=sys.stderr)
        sys.exit(2)


def _sawc_programs(triple):
    """The programs `sawc` itself runs in a build for `triple`, by the record
    `sawc tools` prints: `[(name, path)]`. They need not be the runner's own:
    `sawc` compiles all Saw with the clang it names here. macOS's
    `/usr/bin/clang` is a stand-in whose bytes stay when Xcode's compiler
    changes, so a clang is asked which program it is."""
    found = []
    for line in _run([*tc().sawc(), "tools", "--target",
                      triple]).stdout.splitlines():
        name, _, path = line.partition(" ")
        path = path.strip()
        if not path.startswith("/"):
            continue                    # the triple, the CPU
        if name == "clang":
            behind = _run([path, "-print-prog-name=clang"]).stdout.strip()
            if behind.startswith("/"):
                path = behind
        found.append((name, os.path.realpath(path)))
    if "clang" not in [name for name, _path in found]:
        raise ToolError(f"`sawc tools` names no clang for {triple}")
    return found


def _of_sawc(name, triple):
    """What a run's tools call the program `name` that `sawc` runs for
    `triple`."""
    return f"{name} of sawc for {triple}"


def _say_tools(emulators, clang, lld, triples=()):
    """The tools a run rests on, each printed with its version and the first
    digits of what tells it from another."""
    objdump = _llvm_tool("llvm-objdump", clang)
    sawc = tc().sawc()[-1]
    asked = [(os.path.basename(path), path, [path, "--version"],
              verdicts.emulator_files(path)) for path in emulators]
    asked += [(name, path, [path, "--version"],
               [os.path.realpath(path), *verdicts.libraries(path)])
              for name, path in (("clang", clang), ("ld.lld", lld),
                                 ("llvm-objdump", objdump))]
    asked.append(("sawc", sawc, [*tc().sawc(), "--version"],
                  [os.path.realpath(sawc)]))
    asked += [(_of_sawc(name, triple), path, [path, "--version"],
               [path, *verdicts.libraries(path)])
              for triple in sorted(set(triples))
              for name, path in _sawc_programs(triple)]
    asked.append(("python", sys.executable, [sys.executable, "--version"],
                  [os.path.realpath(sys.executable)]))
    # What this process holds of the runner was read before this, so a file
    # of it that is edited while the run lasts is not what judged.
    asked.append(("the runner", _verdict_code(True)[0], None,
                  _verdict_code(True)))
    tools = verdicts.Tools([(name, path, files)
                            for name, path, _said, files in asked])
    print("  tools:")
    for name, _path, said, _files in asked:
        print(f"    {name}: {_version_of(said) if said else 'this tree'} "
              f"({tools.known[name][:12]})")
    print(f"    host: {' '.join(tools.host)}")
    return tools


def _verdict_code(suite):
    """The runner's files that have a part in a verdict: those of every case,
    and with `suite` the judge of the suites."""
    return [*(os.path.join(REPO_ROOT, "tools", n) for n in VERDICT_CODE),
            *([posixsuite.__file__, sawtests.__file__] if suite else ())]


def _run_name():
    """What this run is called in the verdicts it writes: the server's name for
    it, when it has one, and the commit."""
    ran = subprocess.run(["git", "-C", REPO_ROOT, "rev-parse", "--short",
                          "HEAD"], capture_output=True, text=True)
    return " ".join(filter(None, [os.environ.get("SAWTRACKER_RUN"),
                                  ran.stdout.strip()])) or "a run"


class _Known(str):
    """The digest of a file the run is given, as the table of builds has it
    of a build that is not made."""


def _verdict_parts(case, arch, qemu, files):
    """The parts of a case's key (`verdicts`): what has a part in what its
    boots print and in how they are judged. `files` names each file the run
    is given, by its path or, as a `_Known`, by its digest."""
    def plain(value):
        return verdicts.plain(value, arch, REPO_ROOT)
    row = {k: v for k, v in case.items() if not k.startswith("_")}
    found = {}
    if case.get("fault_pc_in"):
        found["fault_pc_range"] = _fault_pc_range(case, arch)
    if case.get("suite"):
        for name in ("list", "expected"):
            found[name] = verdicts.file_digest(case["suite"][name])
        if case["suite"].get("programs"):
            # The judge reads each program's header from the toolchain's
            # tree: what it reads is part of the verdict.
            found["programs"] = verdicts.file_digest(
                case["suite"]["programs"])
            found["headers"] = [
                verdicts.file_digest(os.path.join(tc().root, path))
                for path in _sawlang_paths(case)]
    # What the host's program prints is read by the judge and is no file
    # of the run's. One that fails is the judge's to tell, by the same text.
    if case.get("same_as_host"):
        try:
            found["host_output"] = list(_host_output(case))
        except ToolError as e:
            found["host_failed"] = str(e)
    # `timeout-red` is how the row is made and is not in it; the judge reads
    # it from the list of the tree's.
    found["timeout_red"] = case["name"] in _tree_cases().timeouts
    return {
        "files": verdicts.digest({
            name: path if isinstance(path, _Known)
            else verdicts.file_digest(path)
            for name, path in files.items()}),
        "row": verdicts.digest([plain(row), plain(found)]),
        "profile": verdicts.digest([plain(arch), plain(expectations(arch))]),
        "code": verdicts.digest([[os.path.basename(path),
                                  _TOOLS.seen[path]] for path in
                                 _verdict_code(bool(case.get("suite")))]
                                + [sys.version]),
        "tools": verdicts.digest([_TOOLS.known[os.path.basename(qemu)],
                                  _TOOLS.host]),
        "run": verdicts.digest({"SOS_NET_STALL_MS": NET_STALL_ENV_MS}),
    }


def _passed_before(case, arch, qemu, image, peer=None):
    """The verdict the store has of a case whose image is built, or None for
    one that is to be booted. `peer` is the network peer's binary, which a
    `net` case is given too. The key is noted in the running case's record,
    for `_note_verdict`."""
    if _VERDICTS is None or _VERDICTS.mode == "off":
        return None
    files = {"image": image, **({"peer": peer} if case.get("net") else {})}
    try:
        parts = _verdict_parts(case, arch, qemu, files)
    except verdicts.VerdictError as e:
        raise ToolError(str(e))
    asked = (_profile_name(arch), case["name"], parts)
    found = _VERDICTS.kept(*asked)
    rec = _TIMING_LOCAL.rec
    if found is None:
        rec["_verdict"] = asked
    else:
        rec["kept"] = True
    return found


def _note_verdict(rec, case, ok, refusal, detail=()):
    """Give the store the result of a case that was booted: a pass that
    `_note_timeout` refused is a failure. Returns what to say of a failure
    where the case had passed."""
    settled = rec.pop("_built", None)
    if ok and not refusal and _VERDICTS is not None:
        _VERDICTS.built_ok(settled)
    asked = rec.pop("_verdict", None)
    if asked is None:
        return ""
    return _VERDICTS.ran(*asked, bool(ok and not refusal),
                         verdicts.RED if case.get("expect_red")
                         else verdicts.PASSED, detail)


# =============================================================================
# The key of a build's inputs (`tools/buildkey.py`)
# =============================================================================

# What a run says of the digests of the tree, made once.
_DIGESTS = buildkey.Digests(REPO_ROOT)
# The key of each build the run asked for, by profile and case, with what its
# processes are and the triple they were built for, for `_check_reads`.
_BUILD_KEYS = {}

# The runner's files that build, check and judge, whole.
BUILD_CODE = ("tools/sos_runner.py", "tools/verdicts.py", "tools/casefiles.py",
              "tools/casekinds.py", "tools/buildkey.py",
              "tools/buildstore.py", "tools/toolchain.py",
              "tools/espressif.py")

# The cases whose builds are made whatever the table says, by the row's key:
# what they show is the build's own doing, or they read what only a build of
# theirs leaves.
ALWAYS_BUILT = {
    "expect_build_error": "the case is the build's refusal",
    "expect_builder_says": "the case is what the builder prints",
    "secrets": "the case is what the build keeps of a secret",
    "expect_leak": "the case is what the build keeps of a secret",
    "wifi_module": "the case is what the build keeps of a secret",
    "input_env": "the case is the environment of a build",
    "ambient_env": "the case is the environment of a build",
    "sawc_cache": "the case is the compiler's cache",
    "caches_on": "the case is the build's caches",
    "startup_frame": "the case reads a process's ELF",
    "fault_pc_in": "the case reads addresses out of a process's ELF",
    "sampler_pc_in": "the case reads addresses out of a process's ELF",
    "split_check": "the case is the check of the sources' split",
    "process_symbols_absent": "the case reads a process's symbols",
    "read_only_probe": "the case is a check of the kernel's source",
}

# The variables of the build's environment that name a run or a terminal and
# no input of a build, and those of Blade's store, whose place changes no
# byte: left out of the key by name. The tools' paths are in `tools`.
ENV_NOT_INPUT = ("SAWTRACKER_", "SOS_VERDICTS", "SOS_JOBS", "SOS_BUILD_STORE",
                 "SOS_LOCK_WAITED_S",
                 "BLADE_",
                 "TERM_", "ITERM_", "TMUX", "SSH_", "XPC_", "__CF", "KITTY_",
                 "GHOSTTY_", "CLAUDE", "SECURITYSESSIONID", "COLUMNS", "LINES",
                 "SAWC", "SOS_CLANG", "SOS_LD", "PWD", "OLDPWD", "SHLVL", "_",
                 "TMPDIR", "LC_TERMINAL")

_MUTANT_TREE = re.compile(r"^(.*?)[/]\.build/pkg-mutants/[^/]+/tree(?=/|$)")


def _home_of(path):
    """`path` of a mutant's copy of the tree as the same place of the tree."""
    return _MUTANT_TREE.sub(lambda m: m.group(1), path, count=1)


# The files that say what an image or a package is made of: a manifest, a
# process's or an image's description, a linker script.
SAYS_INPUTS = (".toml", ".ld")


def _moves_inputs(case):
    """Whether a row of the case's own `mutate` changes what the case is made
    of, and not only the text of a part of it. The key is read from the tree,
    before the rows: the files such a row brings in are in no part of it, and a
    build that is refused leaves no read list that would say so."""
    return any(file.endswith(SAYS_INPUTS)
               or any(buildkey.brings_in(text) for text in (old, new))
               for _kind, _path, file, old, new in _package_mutate(case))


def _always_built(case, arch):
    """Why the case's build is made whatever the table says, or None."""
    for key, why in ALWAYS_BUILT.items():
        if case.get(key):
            return why
    if _moves_inputs(case):
        return "the case's own rows change what it is made of"
    if (arch["name"], case["name"]) in FROM_FILES:
        return "the case is held to the build of its description"
    return None


def _profile_words(path):
    """The profile description at `path` as a value for a key: its tools'
    places are in `tools`, the tree's and the checkout's are written from their
    own."""
    with open(path) as f:
        described = json.load(f)
    for tool in ("clang", "lld", "blade", "sawc"):
        described.pop(tool, None)
    text = json.dumps(described, sort_keys=True).replace(REPO_ROOT + os.sep,
                                                         "<tree>/")
    root = tc().root
    return text.replace(root, "<sawlang>") if root else text, described


def _kernel_places(described):
    """What the kernel and the processes of the profile `described` are made
    of beside `buildkey.WHOLE`, as paths in the tree: `(dirs, files)`. A HAL's
    directory is whole; a place under `.build` is made from the rest."""
    dirs, files = set(), set()
    paths = [m.partition("=")[2] for m in described["module_paths"]]
    paths += [n["source"] for n in described["native"]]
    paths.append(described["linker_script"])
    for path in paths:
        if not path.startswith(REPO_ROOT + os.sep):
            continue                    # the checkout's, in `tools`
        rel = os.path.relpath(path, REPO_ROOT).split(os.sep)
        if rel[0] == ".build" or buildkey.is_whole("/".join(rel)):
            continue
        if rel[0] == "hal":
            dirs.add("/".join(rel[:2]))
        elif os.path.isdir(path):
            dirs.add("/".join(rel))
        else:
            dirs.add("/".join(rel[:-1]))
    return dirs, files


_RESOURCES = {}


def _clang_resources(clang):
    """The directories of the headers the compiler `clang` brings, which its
    builds read and its own digest does not hold."""
    if clang not in _RESOURCES:
        ran = subprocess.run([clang, "-print-resource-dir"],
                             capture_output=True, text=True,
                             stdin=subprocess.DEVNULL)
        if ran.returncode != 0 or not ran.stdout.strip():
            raise buildkey.Refused(f"{clang} does not say where its headers "
                                   "are")
        found = [ran.stdout.strip()]
        # A bare-metal install's library headers lie beside its compiler.
        runtimes = os.path.join(os.path.dirname(os.path.dirname(
            os.path.realpath(clang))), "lib", "clang-runtimes")
        if os.path.isdir(runtimes):
            found.append(runtimes)
        _RESOURCES[clang] = found
    return _RESOURCES[clang]


def _build_env():
    """The environment of this run's builds as a value for a key."""
    env = _environ()
    return [[k, v.replace(REPO_ROOT + os.sep, "<tree>/")]
            for k, v in sorted(env.items())
            if not k.startswith(ENV_NOT_INPUT) and k != "_"]


def _build_spec(case, arch, profile):
    """What the key of the build of `case` on the profile `arch`, described
    by the file `profile`, is made of (`buildkey.make`)."""
    row = {k: v for k, v in case.items() if not k.startswith("_")}
    text, described = _profile_words(profile)
    dirs, files = _kernel_places(described)
    src = case.get("src")
    if src:
        rel = os.path.relpath(src, REPO_ROOT).split(os.sep)
        if not buildkey.is_whole("/".join(rel)):
            dirs.add("/".join(rel[:-1]))
    tests = os.path.relpath(arch_dirs(arch)["tests"], REPO_ROOT)
    for key in ("asm", "child_asm"):
        if case.get(key):
            files.add(os.path.join(tests, case[key]))
    processes = [(role, os.path.relpath(_home_of(pkg), REPO_ROOT))
                 for pkg, role in _case_processes(case)]
    given = sorted({os.path.relpath(_home_of(i["path"]), REPO_ROOT)
                    for inputs in case.get("_inputs", {}).values()
                    for i in inputs})
    image = case.get("image_file")
    known = _TOOLS.known if _TOOLS is not None else {}
    tools = {}
    for name in ("clang", "ld.lld", "llvm-objdump", "sawc"):
        if name not in known:
            raise buildkey.Refused(f"the run does not know the digest of "
                                   f"{name}")
        tools[name] = known[name]
    own = {name: known[name] for name in known
           if name.endswith(_of_sawc("", arch["triple"]))}
    if _of_sawc("clang", arch["triple"]) not in own:
        raise buildkey.Refused("the run does not know the digest of the clang "
                               f"that sawc runs for {arch['triple']}")
    tools.update(own)
    clangs = [path for name, path, _files in _TOOLS.programs
              if name in ("clang", _of_sawc("clang", arch["triple"]))]
    root = tc().root
    if root is None or os.path.realpath(
            os.path.join(REPO_ROOT, ".sawlang")) != os.path.realpath(root):
        raise buildkey.Refused("the tree's .sawlang is not the checkout the "
                               "run builds with")
    return {
        "row": verdicts.plain(row, arch, REPO_ROOT),
        "profile": [verdicts.plain(arch, arch, REPO_ROOT), text],
        "processes": processes, "inputs": given,
        "description": (os.path.relpath(os.path.join(
            TESTS_DIR, "images", image[arch["name"]]), REPO_ROOT)
            if image else None),
        "dirs": sorted(dirs), "files": sorted(files), "tools": tools,
        "outside": sorted({where for clang in clangs
                           for where in _clang_resources(clang)}),
        "sawlang": True, "triple": arch["triple"],
        "espressif": bool(case.get("needs_espressif")),
        "env": _build_env(), "code": BUILD_CODE,
    }


# What `_ask_build` made of each case's key, by profile and case: the key, or
# None for a case without one.
_ASKED = {}
# The cases `_decide_builds` did not build, by profile and case, with what it
# decided (`verdicts.Store.skip`).
_DECIDED = {}


def _ask_build(case, arch, profile):
    """The key of the inputs of the build of `case` on `arch`, whose profile
    description is the file `profile`, or None for a case whose build is made
    whatever the table says or whose inputs cannot be told: it is counted by
    why, once."""
    if _VERDICTS is None or _VERDICTS.mode == "off":
        return None
    name = (_profile_name(arch), case["name"])
    if name in _ASKED:
        return _ASKED[name]
    built = None
    why = _always_built(case, arch)
    if why:
        _VERDICTS.build_always(why)
    else:
        try:
            if _python_builder():
                raise buildkey.Refused("the runner's own image build")
            built = buildkey.make(_DIGESTS, _build_spec(case, arch, profile))
        except (buildkey.Refused, verdicts.VerdictError) as e:
            _VERDICTS.build_refused(str(e))
    _ASKED[name] = built
    return built


def _build_asked(case, arch, profile):
    """Before the build of `case` on `arch`, whose profile description is the
    file `profile`: take the key of its inputs, to hold the build to when it
    is made (`_built`)."""
    built = _ask_build(case, arch, profile)
    if built is None:
        return
    name = _profile_name(arch)
    _TIMING_LOCAL.rec["_key"] = (name, case["name"], built)
    _BUILD_KEYS[(name, case["name"])] = (built, arch["triple"])


def _tree_in(image):
    """The first text in the file `image` that begins with the tree's path, or
    None: C that uses `__FILE__` puts one there when its source lies outside
    its package, whose directory alone Blade takes out."""
    with open(image, "rb") as f:
        data = f.read()
    at = data.find(REPO_ROOT.encode() + b"/")
    if at < 0:
        return None
    return data[at:at + 300].split(b"\0")[0].decode(errors="replace")


def _built(case, image):
    """After the build of `case`, whose image is the file `image`: hold it to
    the table. A build that made other bytes than the table has of its key has
    an input the key does not name, and is refused by name. An image that
    holds the path of the tree is refused whether or not there is a table: it
    is another image in another checkout."""
    text = _tree_in(image)
    if text is not None:
        raise ToolError(f"{case['name']}: the image holds the path of the "
                        f"tree it was built in: {text!r}")
    asked = _TIMING_LOCAL.rec.pop("_key", None)
    if asked is None:
        return
    profile, name, built = asked
    digest = verdicts.file_digest(image)
    settled, said = _VERDICTS.built(profile, name, built.parts,
                                    verdicts.digest({"image": digest}),
                                    digest)
    _TIMING_LOCAL.rec["_built"] = settled
    if said:
        raise ToolError(f"{name}: an input is missing from the build's key: "
                        f"{said}; "
                        f"the case is made of {', '.join(built.made_of)}")


def _decide_builds(cases, arch_of, profile_of, qemu, peer, boots, refused=()):
    """Before anything of the cases is built: which of them are not, because
    the table knows their builds and their verdicts are kept
    (`verdicts.Store.skip`). Returns the cases that are to be built. `arch_of`
    gives the profile a case is built for and `profile_of` the file that
    describes it to the builder, `peer` is the network peer's binary and
    `boots` says whether the run boots a case; `refused` names the cases that
    end at a refusal of their inputs."""
    _DECIDED.clear()
    if _VERDICTS is None or _VERDICTS.mode != "gate":
        return list(cases)
    kept = []
    seen = _Known(verdicts.file_digest(peer)) if peer else None
    for case in cases:
        carch = arch_of(case)
        built = (None if case["name"] in refused
                 else _ask_build(case, carch, profile_of(case)))
        if built is None:
            kept.append(case)
            continue
        name = _profile_name(carch)
        files = {"peer": seen} if case.get("net") else {}

        def verdict_of(image, case=case, carch=carch, name=name, files=files):
            if not boots(case):
                return None
            parts = _verdict_parts(case, carch, qemu,
                                   {"image": _Known(image), **files})
            return name, case["name"], parts

        got = _VERDICTS.skip(name, case["name"], built.parts, verdict_of)
        if got is None:
            kept.append(case)
        else:
            _DECIDED[(name, case["name"])] = got
    return kept


def _skipped(case, arch):
    """The result of a case that `_decide_builds` did not build, as the
    case's worker answers it (`(ok, headline, detail)`, a headline None for a
    case that is never booted), or None for one that is to be built."""
    got = _DECIDED.get((_profile_name(arch), case["name"]))
    if got is None:
        return None
    rec = _TIMING_LOCAL.rec
    rec["skipped"] = True
    found = got["verdict"]
    if found is None:
        return True, None, []
    rec["kept"] = True
    red = "red, as it must be; " if case.get("expect_red") else ""
    return (True, f"{CHECK} {case['name']}  ({red}passed before: "
                  f"{found['date']}, {found['run']})", found["detail"])


def _gate_boots(case, smoke):
    """Whether the gate's profile boots `case`: every case on a full profile,
    and on a smoke profile (`smoke`, the names it boots) the ones its list
    names and the ones that end at a refused build."""
    return (smoke is None or case["name"] in smoke
            or bool(case.get("expect_build_error")))


def _gate_linked_names(cases, smoke):
    """The names of the cases a profile links and does not boot, told from
    the profile's list alone and not from what the run handed to
    `_decide_builds`."""
    if smoke is None:
        return set()
    return ({c["name"] for c in cases if not c.get("expect_build_error")}
            - set(smoke))


def _smoke_linked_names(cases, full, wanted, esp32):
    """The names of the cases a board's smoke links and does not boot: with
    no `full` and no named cases, the ones that make an image and are not
    `_s3_boots` (the ESP32's smoke boots every one)."""
    if full or wanted or esp32:
        return set()
    return {c["name"] for c in cases
            if not _xtensa_checks_only(c)
            and not c.get("expect_build_error")
            and not _s3_boots(c["name"])}


def _ended_wrong(names, passed, failed, linked, expected):
    """What is wrong with how a profile's cases ended, by name, or None. Each
    of `names` is in one of `passed` (booted or kept), `failed` and `linked`
    (only linked), once; and the ones linked are the ones `expected` says the
    profile does not boot, less those that failed. A profile whose cases to
    boot all ended as linked is refused by those names, so none ends as
    passed with nothing booted or kept."""
    names = list(names)
    found = [*passed, *failed, *linked]
    if sorted(found) != sorted(names):
        lost = sorted(set(names) - set(found))
        twice = sorted({n for n in found if found.count(n) > 1})
        extra = sorted(set(found) - set(names))
        return (f"{len(found)} cases ended of the {len(names)} the profile "
                f"has: missing {lost}, twice {twice}, not its own {extra}")
    want = set(expected) - set(failed)
    if set(linked) != want:
        return ("the cases linked and not booted are not the cases the "
                f"profile does not boot: linked and booted by it "
                f"{sorted(set(linked) - want)}, not linked "
                f"{sorted(want - set(linked))}")
    return None


def _read_lists():
    """What the builds of this run read, as `buildstore.note_reads` wrote it."""
    if _STORE is None:
        return []
    try:
        with open(os.path.join(_STORE, buildstore.READ_LOG)) as f:
            return [json.loads(line) for line in f]
    except FileNotFoundError:
        return []


def _check_reads():
    """Hold the builds of the cases the run has asked a key of, since the last
    call, to their keys: a file a process's build read that lies in no part of
    its case's key is an input nobody named. Returns the number of cases that
    fail, each said by the file."""
    if _VERDICTS is None or _VERDICTS.mode == "off":
        return 0
    # One package's builds that read the same are one list: a case is held to
    # every list of each of its processes, and there are thousands of cases.
    lists = {}
    for rel, mutant, triple, read in _read_lists():
        lists.setdefault((rel, mutant, triple), {})[
            json.dumps(read, sort_keys=True)] = read
    asked = sorted(_BUILD_KEYS.items())
    _BUILD_KEYS.clear()
    failed, held, unlisted = 0, 0, 0
    for (_profile, name), (built, triple) in asked:
        found = [(rel, read) for rel in built.processes
                 for mutant in ("", name)
                 for read in lists.get((rel, mutant, triple), {}).values()]
        if not found:
            unlisted += 1
            continue
        held += len(found)
        wrong = sorted({(rel, f) for rel, read in found
                        for f in buildkey.unnamed(read, built)})
        for rel, f in wrong[:3]:
            print(f"{CROSS} {name}  ({rel} read {f}, which no part of its "
                  "key names)")
        failed += bool(wrong)
    _VERDICTS.reads_held(held, unlisted)
    return failed


def _check_verdicts():
    """The rules of the kept verdicts and their red cases
    (`tools/verdictcheck.py`)."""
    import verdictcheck
    scratch = _suite_scratch("verdicts")
    try:
        verdictcheck.check(sys.modules[__name__], scratch)
        verdictcheck.check_red(sys.modules[__name__], scratch)
    except (verdictcheck.CheckError, verdicts.VerdictError) as e:
        raise ToolError(str(e))
    shutil.rmtree(scratch, ignore_errors=True)


def _check_build_keys():
    """The key of a build's inputs, its table and the runner's use of them,
    and their red cases (`tools/buildkeycheck.py`)."""
    import buildkeycheck
    scratch = _suite_scratch("build-keys")
    try:
        buildkeycheck.check(sys.modules[__name__], scratch)
        buildkeycheck.check_red(sys.modules[__name__], scratch)
    except (buildkeycheck.CheckError, verdicts.VerdictError,
            buildkey.Refused) as e:
        raise ToolError(str(e))
    shutil.rmtree(scratch, ignore_errors=True)


def _kept_words():
    """What the last line of a run says of the cases it did not boot."""
    kept = _VERDICTS.counts["kept"] if _VERDICTS is not None else 0
    return f", {kept} of them passed before and not booted" if kept else ""


def _end_verdicts(groups, narrowed):
    """At the end of a run: hold its tools to what they were, publish its
    verdicts and say what was kept. `groups` are the names of all the suite's
    groups of cases. Returns whether the tools are what they were."""
    changed = _TOOLS.changed() if _TOOLS is not None else []
    if changed:
        print(f"{CROSS} a tool changed during the run, so nothing it says "
              f"holds and no verdict of it is kept: {', '.join(changed)}")
        return False
    if _VERDICTS is not None:
        _VERDICTS.finish(not narrowed and _ENDED == set(groups))
        for line in _VERDICTS.summary():
            print(line)
    return True


@_boot_timed
def _run_qemu(qemu, arch, elf, feed=None, at_once=False, case=None):
    """Run the ELF under QEMU with a hard timeout.

    Returns (exit_status, stdout, timed_out), a byte the guest writes that is
    no part of any text as U+FFFD. A timeout is a hang: the kernel-bug path
    exits the machine, so a fault never reaches the timeout.

    Serial input: `-nographic` wires the guest's console UART to this
    process's stdin and stdout both, so a case with a `stdin` key gets its
    bytes typed at the guest, which is the only way to test a receive driver,
    since nothing inside the guest can make its own UART receive.

    The bytes go one at a time behind `SERIAL_TYPE_DELAY_S`, for the reason
    stated there: withholding them is what makes the driver park and the
    kernel idle, and a burst handed over at once would test neither. With
    `at_once` they are written without the delay, so the guest finds each
    byte as soon as the emulator has passed it on (a UART holds one byte at a
    time). A case may not assert how many the driver has buffered at any
    moment: that is the emulator's speed.

    The pipe is made here rather than by `Popen(stdin=PIPE)`, because
    `communicate()` closes the stdin it owns as soon as it is called, which
    would shut the port before the first delayed byte and leave the guest
    waiting forever for input that was never sent. That failure looks exactly
    like a kernel that cannot wake.

    A case with no input gets a port of its own anyway: an empty pipe this
    process holds the write end of, so the guest's console never sees a byte
    and never sees an EOF either. Inheriting the harness's stdin is wrong once
    cases run concurrently: `-nographic` on a TTY puts the terminal in raw
    mode and restores what it found, so several QEMUs saving and restoring each
    other's termios leave the operator's shell in whichever state the last one
    to exit happened to have seen. An unwritten pipe is what an idle console
    always was, without the shared device underneath it.
    """
    cmd = [qemu, *_qemu_args(arch, case), "-nographic", "-kernel", elf]
    timeout_s = _case_timeout(case, QEMU_TIMEOUT_S)
    if case and case.get("dialogue"):
        if feed is not None:
            raise ToolError("a case holds a dialogue or a stdin, not both")
        return _run_qemu_dialogue(cmd, case["dialogue"], at_once, timeout_s)
    if feed is None:
        read_fd, write_fd = os.pipe()
        try:
            proc = subprocess.run(cmd, stdin=read_fd, capture_output=True,
                                  text=True, errors="replace",
                                  env=verdicts.EMULATOR_ENV,
                                  timeout=timeout_s)
            return proc.returncode, proc.stdout, False
        except subprocess.TimeoutExpired as e:
            return None, (e.stdout or (e.stdout and e.stdout.decode()) or ""), True
        finally:
            # The write end is held open for the child's whole life above and
            # closed only here: closing it earlier would EOF the guest's
            # console rather than leave it quiet.
            os.close(read_fd)
            os.close(write_fd)

    read_fd, write_fd = os.pipe()
    proc = subprocess.Popen(cmd, stdin=read_fd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            errors="replace", env=verdicts.EMULATOR_ENV)
    os.close(read_fd)

    def typist():
        # Owns the write end for its whole life, including the closing: a
        # second closer would be racing an fd number this process may already
        # have reused.
        try:
            for ch in feed:
                if not at_once:
                    time.sleep(SERIAL_TYPE_DELAY_S)
                os.write(write_fd, ch.encode())
        except OSError:
            pass                    # the guest stopped first; nothing to say
        finally:
            os.close(write_fd)

    threading.Thread(target=typist, daemon=True).start()
    try:
        out, _err = proc.communicate(timeout=timeout_s)
        return proc.returncode, out, False
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _err = proc.communicate()
        return None, out, True


# The network path (`_run_net_qemu`).
#
# A case with a `net` key boots a guest whose virtio-net device is wired to a
# peer process (`tools/netpeer`) over a loopback stream, so a driver has
# something to talk to and nothing leaves the host. Every case has a peer of
# its own on a port the system picks, and a QMP socket of its own passed by
# descriptor, so cases running in parallel share nothing.
#
# QEMU's stream backend connects after it starts, and delivers nothing
# through a netdev that has not connected, so a guest that transmitted at once
# could lose its first frame to the host's speed. QEMU therefore starts
# paused (`-S`), the runner waits until the netdev reports it is connected,
# and only then resumes the guest: its first instruction runs with the
# stream up, whatever the load. Nothing here asserts or waits on a duration;
# `QEMU_TIMEOUT_S` only bounds a case that has hung.
#
# A `net` key is a dict:
#   script   the peer's script (`tools/netpeer/src/peer.saw`), default `ping`
#   device   the `-device` driver, default `virtio-net-device`; `none` leaves
#            the device out, so the transport reads empty
#   props    extra `-device` properties, as `key=value,key=value`
#   stall_ms the peer answers its first ARP request for itself and its first
#            DNS query that many milliseconds late, as a peer whose host
#            stalled would (`netpeer --stall-ms`); `SOS_NET_STALL_MS` in the
#            environment gives every case without one a stall, to try the
#            suite under it. This is a wait the peer makes in real time, which
#            asserts nothing: it only holds an answer back
#   legacy   leave the transports legacy (version 1), which QEMU does by
#            default; without it they are modern (version 2)
#   before_cont  QMP commands, each `[execute, arguments]`, sent while QEMU is
#            still paused, after the stream has connected and before the guest
#            runs
#   on_console   what the console causes: a list of `{"text": T, "qmp":
#            [execute, arguments]}` or `{"text": T, "peer": LINE}`, each done
#            once, when `T` has appeared in what the guest has printed: the
#            QMP command sent, or the line written to the peer's standard
#            input, which a script that waits for it (`greet`) is held by.
#            What it waits on is what the guest did, not a clock
# and a case's `expect_peer` is the peer's log, line for line. The device sits
# on the profile's `net_bus` unless the case's own `net_bus`, a profile's name
# to a bus, names another (`_net_bus`), so a case can hold a board row other
# than the profile's.

NET_MAC = "52:54:00:12:34:56"

NET_DEVICE = "virtio-net-device"


class _Qmp:
    """The runner's end of QEMU's QMP socket: newline-delimited JSON."""

    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline
        self.buf = b""
        self.events = []

    def _message(self):
        while b"\n" not in self.buf:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise ToolError("QEMU's QMP socket said nothing in time")
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                raise ToolError("QEMU's QMP socket said nothing in time")
            if not chunk:
                raise ToolError("QEMU closed its QMP socket")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def greeting(self):
        msg = self._message()
        if "QMP" not in msg:
            raise ToolError(f"QEMU's QMP socket opened with {msg!r}")

    def event_seen(self, name):
        return any(e.get("event") == name for e in self.events)

    def wait_event(self, name):
        while not self.event_seen(name):
            msg = self._message()
            if "event" in msg:
                self.events.append(msg)

    def command(self, execute, **arguments):
        request = {"execute": execute}
        if arguments:
            request["arguments"] = arguments
        self.sock.sendall(json.dumps(request).encode() + b"\n")
        while True:
            msg = self._message()
            if "event" in msg:
                self.events.append(msg)
            elif "return" in msg:
                return msg["return"]
            elif "error" in msg:
                raise ToolError(f"QMP {execute}: {msg['error']}")


def _net_command(qemu, arch, elf, net, port, qmp_fd, bus, case=None):
    """QEMU's command line for a `net` case: the arch's own, paused, with QMP
    on the inherited descriptor `qmp_fd`, the stream to the peer's `port`, and
    the device on virtio-mmio bus `bus`."""
    cmd = [qemu, *_qemu_args(arch, case), "-nographic", "-kernel", elf, "-S",
           "-chardev", f"socket,id=qmp0,fd={qmp_fd}",
           "-object", "monitor-qmp,id=qmp,chardev=qmp0"]
    if not net.get("legacy"):
        cmd += ["-global", "virtio-mmio.force-legacy=false"]
    cmd += ["-netdev", "stream,id=net0,server=off,addr.type=inet,"
                       f"addr.host=127.0.0.1,addr.port={port}"]
    device = net.get("device", NET_DEVICE)
    props = net.get("props")
    if device == NET_DEVICE:
        cmd += ["-device", f"{device},netdev=net0,"
                           f"bus=virtio-mmio-bus.{bus},"
                           f"mac={NET_MAC}" + (f",{props}" if props else "")]
    elif device != "none":
        # Any other device is only placed on the bus: it has no netdev.
        cmd += ["-device", f"{device},bus=virtio-mmio-bus.{bus}" +
                           (f",{props}" if props else "")]
    return cmd


def _net_command_esp32s3(qemu, flash, extra, machine, port, qmp_fd):
    """QEMU's command line for an ESP32-S3 `net` case: the flash image booted
    as the machine `machine`, paused, with QMP on the inherited descriptor
    `qmp_fd` and the stream to the peer's `port`, as `_net_command` has it.
    The network device is the machine's own OpenCores Ethernet MAC at its
    address, which the machine creates only when a NIC of its model is given:
    `-nic` has no spelling for a stream backend with its address, so the NIC
    is the `-net nic` of the netdev. This QEMU has no `monitor-qmp` object, so
    QMP is `-mon`."""
    return [*_esp32s3_qemu_command(qemu, flash, extra, machine), "-S",
            "-chardev", f"socket,id=qmp0,fd={qmp_fd}",
            "-mon", "chardev=qmp0,mode=control",
            "-netdev", "stream,id=net0,server=off,addr.type=inet,"
                       f"addr.host=127.0.0.1,addr.port={port}",
            "-net", f"nic,model=open_eth,netdev=net0,macaddr={NET_MAC}"]


def _net_bus(case, arch):
    """The virtio-mmio bus a `net` case's device sits on: the case's
    `net_bus` for this profile, else the profile's own."""
    return case.get("net_bus", {}).get(arch["name"], arch["net_bus"])


def _start_peer(netpeer, script, stall_ms=0):
    """Start `netpeer serve` and return (process, its port): the port is the
    first line it prints. With `stall_ms` the peer answers its first ARP
    request and first DNS query that long late."""
    argv = [netpeer, "serve", "--script", script]
    if stall_ms:
        argv += ["--stall-ms", str(stall_ms)]
    peer = subprocess.Popen(argv,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=0,
                            env=verdicts.EMULATOR_ENV)
    deadline = time.monotonic() + QEMU_TIMEOUT_S
    line = b""
    while not line.endswith(b"\n"):
        left = deadline - time.monotonic()
        ready = select.select([peer.stdout], [], [], max(left, 0))[0]
        byte = peer.stdout.read(1) if ready else b""
        if not byte:
            peer.kill()
            _out, err = peer.communicate()
            raise ToolError("netpeer did not announce a port: "
                            f"{(line + err).decode(errors='replace').strip()}")
        line += byte
    words = line.decode().split()
    if len(words) != 2 or words[0] != "port" or not words[1].isdigit():
        peer.kill()
        peer.communicate()
        raise ToolError(f"netpeer's first line was {line!r}, not `port N`")
    return peer, int(words[1])


@_boot_timed
def _run_net_qemu(qemu, arch, elf, net, netpeer, bus, case=None,
                  command=None):
    """Run the ELF under QEMU with the peer of `net` wired to its network
    device, as the comment above says. A machine that is not the `virt`
    boards' gives `command`, `(port, qmp_fd) -> argument list`, in place of
    `_net_command` (`_net_command_esp32s3`).

    Returns (exit_status, stdout, timed_out, peer) where `peer` is
    (exit_status, log_lines, stderr): the lines the peer printed after its
    port, once QEMU's end of the stream had closed. A start-up failure raises
    `ToolError`, which is the case's build error.
    """
    parent, child = socket.socketpair()
    read_fd, write_fd = os.pipe()
    proc = None
    peer = None
    timeout_s = _case_timeout(case, QEMU_TIMEOUT_S)
    try:
        peer, port = _start_peer(netpeer, net.get("script", "ping"),
                                 net.get("stall_ms", NET_STALL_ENV_MS))
        if command is not None:
            cmd = command(port, child.fileno())
        else:
            cmd = _net_command(qemu, arch, elf, net, port, child.fileno(), bus,
                               case)
        proc = subprocess.Popen(cmd, stdin=read_fd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True,
                                errors="replace",
                                pass_fds=(child.fileno(),),
                                env=verdicts.EMULATOR_ENV)
        child.close()
        qmp = _Qmp(parent, time.monotonic() + timeout_s)
        qmp.greeting()
        qmp.command("qmp_capabilities")
        # An event raised before `qmp_capabilities` is not delivered, so the
        # state is asked for, and the event waited for only if it is not yet.
        shown = qmp.command("human-monitor-command",
                            **{"command-line": "info network"})
        if "connecting" in shown:
            qmp.wait_event("NETDEV_STREAM_CONNECTED")
        # A connect the peer refused is neither `connecting` nor an event:
        # the guest runs only when the netdev reads connected to the peer's
        # port and QEMU is still paused.
        shown = qmp.command("human-monitor-command",
                            **{"command-line": "info network"})
        if f"tcp:127.0.0.1:{port}" not in shown:
            raise ToolError("the netdev is not connected to the peer: "
                            f"{shown.strip()}")
        if qmp.command("query-status").get("status") != "prelaunch":
            raise ToolError("QEMU is running before the netdev connected")
        for execute, arguments in net.get("before_cont", []):
            qmp.command(execute, **arguments)
        qmp.command("cont")
        hooks = net.get("on_console", [])
        if hooks:
            out, status, timed_out = _watch_console(proc, qmp, peer, hooks,
                                                     timeout_s)
        else:
            try:
                out, _err = proc.communicate(timeout=timeout_s)
                status, timed_out = proc.returncode, False
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _err = proc.communicate()
                status, timed_out = None, True
    except BaseException as e:
        said = ""
        if proc is not None:
            proc.kill()
            _out, said = proc.communicate()
        if peer is not None:
            peer.kill()
            peer.communicate()
        if isinstance(e, ToolError) and said.strip():
            raise ToolError(f"{e}\nQEMU said: {said.strip()}")
        raise
    finally:
        parent.close()
        child.close()
        os.close(read_fd)
        os.close(write_fd)
    try:
        peer_out, peer_err = peer.communicate(timeout=QEMU_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        peer.kill()
        peer_out, peer_err = peer.communicate()
        raise ToolError("netpeer did not end when QEMU did")
    lines = peer_out.decode(errors="replace").splitlines()
    return status, out, timed_out, (peer.returncode, lines, peer_err.decode(
        errors="replace"))


def _watch_console(proc, qmp, peer, hooks, timeout_s):
    """Read QEMU's console to its end, doing each hook once, the first time
    its text is in what has been read: its QMP command sent, or its line
    written to the peer's standard input. Returns (output, exit status, timed
    out), as `communicate` does. The reads are bounded by the case's timeout,
    which only a hung case reaches."""
    deadline = time.monotonic() + timeout_s
    pending = list(hooks)
    seen = b""
    fd = proc.stdout.fileno()
    errors = threading.Thread(target=proc.stderr.read, daemon=True)
    errors.start()
    timed_out = False
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            timed_out = True
            break
        if not select.select([fd], [], [], left)[0]:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        seen += chunk
        text = seen.decode(errors="replace")
        for hook in list(pending):
            if hook["text"] in text:
                pending.remove(hook)
                if "qmp" in hook:
                    execute, arguments = hook["qmp"]
                    qmp.command(execute, **arguments)
                else:
                    peer.stdin.write(hook["peer"].encode())
                    peer.stdin.flush()
    if timed_out:
        proc.kill()
    proc.wait()
    errors.join()
    proc.stdout.close()
    proc.stderr.close()
    return seen.decode(errors="replace"), (None if timed_out else
                                          proc.returncode), timed_out


def _check_peer(case, peer):
    """Return (ok, reason) for the peer's end of a `net` case: it exited 0
    and its log is `expect_peer`, line for line."""
    status, lines, err = peer
    # A peer that fails prints an `error:` line, which the log comparison
    # below sees too, so this check is the only one that sees a peer that
    # dies after its last line.
    if status != 0:
        return False, (f"netpeer exited {status}: "
                       f"{(' '.join(lines) + ' ' + err).strip()}")
    want = case.get("expect_peer")
    if want is None:
        return False, "a `net` case states `expect_peer`, the peer's log"
    if lines != want:
        return False, f"the peer logged {lines!r}, expected {want!r}"
    return True, ""


def _take_differ_peer(peer, prefix):
    """Split a `net` case's peer log at its `differ_peer` lines: returns
    (the peer with those lines removed, the lines, None), or (peer, None, why)
    when the peer logged none. A line is the peer's `peer: ` prefix and then
    `prefix`."""
    status, lines, err = peer
    head = "peer: " + prefix
    kept = [line for line in lines if not line.startswith(head)]
    found = [line for line in lines if line.startswith(head)]
    if not found:
        return peer, None, (f"the peer logged no line starting {head!r} "
                            f"(got {lines!r})")
    return (status, kept, err), found, None


def _netpeer_binary(blade_bin):
    """`blade build --force` the network peer; return its binary's path. The
    previous binary is deleted first, as `_build_sosimage` does."""
    binary = os.path.join(NETPEER_DIR, ".build", "host", "netpeer")
    if os.path.exists(binary):
        os.remove(binary)
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    # Forced: a few seconds buys not trusting a stamp for a tool whose
    # verdicts the whole run rests on.
    _run([blade_bin, "build", "--force"], cwd=NETPEER_DIR, env=env)
    if not os.path.exists(binary):
        raise ToolError(f"blade built the network peer and left no {binary}")
    return binary


# The letters-only projection.
#
# The kernel and a user process share one serial port with no locking, so the
# kernel's own narration lands inside a process's byte stream. That is harmless
# for a case asserting a line, and fatal for a case asserting adjacency:
# `thread_preempt` claims the processor crossed between two threads by matching
# `AB`, `BA`, `AB` as ordered substrings, and a `SOS: timer tick …` line landing
# between the `B` and the `A` breaks the match on a run that demonstrated the
# property perfectly.
#
# So a case may ask to be matched against the output with the kernel's own
# lines removed. The removal is exact rather than approximate: the kernel
# writes a diagnostic line from inside a trap handler, start to newline, with
# no preemption point in it, so `SOS: …\n` always appears whole and never has a
# user byte inside it. It is the user's stream that gets split, which is the
# thing being repaired. What is left is the process's bytes in the order the
# process wrote them.
#
# It changes what the harness matches and nothing about what the kernel prints.
# A case asks for it with `strip_kernel_lines`, and any case that does must
# not expect a line beginning `SOS: `.
_KERNEL_DIAGNOSTIC_LINE = re.compile(r"SOS: [^\r\n]*(?:\r?\n)?")


def _strip_kernel_diagnostics(out):
    return _KERNEL_DIAGNOSTIC_LINE.sub("", out)


# The `stack=N/L` field of each process's peak line
# (`kcore.sched.report_teardown`): the bytes its first thread's stack reached
# over the stack's length, in decimal, before the line's `process=`. And the
# fault line of a process whose stack ran past its bottom.
_PROCESS_STACK_FIELD = re.compile(
    r"(SOS: process peak [^\r\n]*?) stack=([0-9]+)/([0-9]+)"
    r" process=(0x[0-9a-f]+)")
_STACK_OVERFLOW_LINE = re.compile(
    r"SOS: process fault: stack overflow process=0x([0-9a-f]+)")

# The share of its stack a process may use before the run is red: the figure
# is exact for the path a program takes, so the margin is a property of the
# program and not of the host.
STACK_MARGIN_PERCENT = 75


def _take_stack_peaks(out):
    """Split a transcript into itself without the peak lines' `stack=` field
    and a list of (process, peak, length) for each one. The field is the
    runner's data, not a case's expectation: every peak line carries it, so
    the peak line's helpers (`_peak_line`) and the cases that spell the line
    leave it out."""
    figures = [(int(m.group(4), 16), int(m.group(2)), int(m.group(3)))
               for m in _PROCESS_STACK_FIELD.finditer(out)]
    return _PROCESS_STACK_FIELD.sub(r"\1 process=\4", out), figures


def _stack_margin_reason(case, out, figures):
    """Why `figures` break the case's stack expectations, or None: a process
    that used more than `STACK_MARGIN_PERCENT` of its stack, unless the
    process ended in the stack overflow fault, which is that case's point; or,
    for a case with `expect_stack_peak` ({process: (low, high)} in bytes), a
    process whose peak lies outside its range or is not reported. A case with
    `expect_over_margin` must have a process over the margin and no other
    failure; the margin is then the property it asserts."""
    overflowed = {int(m.group(1), 16) for m in _STACK_OVERFLOW_LINE.finditer(out)}
    over = [(process, peak, length) for process, peak, length in figures
            if peak * 100 > length * STACK_MARGIN_PERCENT
            and process not in overflowed]
    for process, (low, high) in case.get("expect_stack_peak", {}).items():
        found = [peak for p, peak, _ in figures if p == process]
        if not found:
            return f"no stack peak line for process {process} (got {out!r})"
        if not low <= found[0] <= high:
            return (f"process {process} stack peak {found[0]} is outside "
                    f"{low}..{high}")
    if case.get("expect_over_margin"):
        if not over:
            return (f"the case asserts a process over {STACK_MARGIN_PERCENT}% "
                    f"of its stack and none was (figures {figures!r})")
        return None
    if over:
        process, peak, length = over[0]
        return (f"process {process} used {peak} of {length} bytes of its "
                f"stack, over {STACK_MARGIN_PERCENT}%")
    return None


# The single-boot suites: a case with a `suite` key is one shard of a suite,
# `{"list": PATH, "expected": PATH}`, whose image's first program is `posixrun`
# (`posix/runner`). The run types the names of the tests to run once the guest
# has printed its ready line (`*`, every test of the shard, unless `--test`
# names some), and `_check` judges the transcript by `tools/posixsuite.py`.
# The shards of one suite are the cases that name one `expected` file. A suite
# may also name words typed that are no test (`unknown`), tests whose output is
# cut (`cut`) and tests the guest cannot run, each with what it then says
# (`errors`).
SUITE_READY = posixsuite.READY


def _suite_names(case):
    """The tests a suite case runs, in list order."""
    suite = case["suite"]
    return posixsuite.selection(suite, suite.get("only"))


def _sawlang_paths(case):
    """The programs of a sawlang shard: the case's own (a shard made on
    demand states them), else the gate's of the list."""
    if case.get("_sawlang_paths") is not None:
        return case["_sawlang_paths"]
    return sawtests.gate_paths(sawtests.read_list(case["suite"]["programs"]))


def _sawlang_shard(case):
    """The shard's name, which its image and packages are named by."""
    return case.get("_sawlang_shard", "sawlang_gate")


def _sawlang_prepare(case, tree):
    """Make the packages of a sawlang shard from the toolchain's tree, before
    the shard's image is built."""
    sawtests.materialize(tc().root, tree, _sawlang_shard(case),
                         _sawlang_paths(case))


def _suite_problems(case, out, timed_out):
    if isinstance(out, bytes):
        out = out.decode(errors="replace")
    if case["suite"].get("programs"):
        try:
            return sawtests.judge(
                _sawlang_paths(case), tc().root,
                sawtests.read_expected(case["suite"]["expected"]), out,
                timed_out, set(_suite_names(case)))
        except (sawtests.SawtestsError, posixsuite.SuiteError) as e:
            return [str(e)]
    try:
        return posixsuite.judge(case["suite"], _suite_names(case), out,
                                timed_out)
    except posixsuite.SuiteError as e:
        return [str(e)]


def _suite_shards(cases):
    """[(expected path, [list path of each shard])] over the suite cases."""
    families = {}
    for case in cases:
        suite = case.get("suite")
        if suite and not suite.get("programs"):
            lists = families.setdefault(suite["expected"], [])
            if suite["list"] not in lists:
                lists.append(suite["list"])
    return list(families.items())


def _check_suite_shards(cases=None):
    """Every test an expected file names lies in exactly one shard."""
    try:
        posixsuite.check_shards(_suite_shards(
            _gate_cases() if cases is None else cases))
    except posixsuite.SuiteError as e:
        raise ToolError(str(e))


def _suite_scratch(name):
    path = os.path.join(REPO_ROOT, ".build", "suite-check", name)
    shutil.rmtree(path, ignore_errors=True)
    return path


def _check_suite_parser():
    """The suite's judge over fixture transcripts (a crash mid-test, a hung
    test, an END count that disagrees, a SUB line, a test that newly passes,
    and more), and over fixture trees for the shard check."""
    _check_select_cases()
    try:
        posixsuite.check_judge(_suite_scratch("judge"))
        posixsuite.check_files(_suite_scratch("files"))
        sawtests.check_judge(_suite_scratch("sawlang"))
    except (posixsuite.SuiteError, sawtests.SawtestsError) as e:
        raise ToolError(f"the suite checks: {e}")
    _check_sawlang_lists()


def _check_suite_parser_red():
    """The fixtures refuse a judge that finds nothing, one that trusts the
    runner's count, one that takes a pass for an expected failure, one that
    forgives a crash, and a shard check that lets a test lie in two."""
    try:
        posixsuite.check_judge_red(_suite_scratch("judge-red"))
        posixsuite.check_files_red(_suite_scratch("files-red"))
        sawtests.check_judge_red(_suite_scratch("sawlang-red"))
    except (posixsuite.SuiteError, sawtests.SawtestsError) as e:
        raise ToolError(f"the suite checks' red cases: {e}")


def _suite_apply_tests(cases, every, names):
    """`cases`, each suite case narrowed to the tests of `names` it holds
    (`--test`), typed at its ready line. With no `--case`, `cases` is None and
    they are the suite cases of `every` that hold one of them. A name no case
    holds, or a case holding none, is refused."""
    names = list(dict.fromkeys(names))
    chosen = cases
    if chosen is None:
        chosen = [c for c in every if c.get("suite")
                  and set(names) & set(_suite_names(c))]
    out, held = [], set()
    for case in chosen:
        if not case.get("suite"):
            raise ToolError(f"--test names tests, and {case['name']} is not a "
                            f"suite case")
        mine = [t for t in _suite_names(case) if t in names]
        if not mine:
            raise ToolError(f"--test: {case['name']} holds none of "
                            f"{', '.join(names)}")
        held.update(mine)
        out.append(dict(case, suite=dict(case["suite"], only=mine, unknown=[]),
                        dialogue=[{"after": SUITE_READY,
                                   "type": posixsuite.typed_line(mine)}]))
    lost = [n for n in names if n not in held]
    if lost:
        raise ToolError(f"--test: no shard holds {', '.join(lost)}")
    return out


def _select_cases(case_options, test_options):
    """The gate's cases that `--case` and `--test` name, each option a list of
    names joined by commas, or every one; and whether the product phase is
    asked for. The names are matched with '-' and '_' interchangeable: the
    cases' use underscores while the `tests/` directories use hyphens. A name
    that is no case's is a `ToolError`."""
    def split(options):
        return [n.strip() for option in options or () for n in option.split(",")
                if n.strip()]
    every = _gate_cases()
    chosen, product = None, True
    if case_options:
        wanted = [w.replace("-", "_") for w in split(case_options)]
        product = PRODUCT_PHASE in wanted
        by_name = {c["name"].replace("-", "_"): c for c in every}
        if any(w.startswith(SAWLANG_WHOLE) for w in wanted):
            by_name.update(_sawlang_whole_cases(by_name))
            wanted = [n for w in wanted for n in (
                [m for m in by_name if m.startswith(SAWLANG_WHOLE + "_")]
                if w == SAWLANG_WHOLE else [w])]
        wanted = [w for w in dict.fromkeys(wanted) if w != PRODUCT_PHASE]
        unknown = [w for w in wanted if w not in by_name]
        if unknown:
            import difflib
            lines = []
            for w in unknown:
                close = difflib.get_close_matches(w, by_name, n=3)
                hint = f" (did you mean: {', '.join(close)}?)" if close else ""
                lines.append(f"unknown --case {w!r}{hint}")
            raise ToolError("\n".join(lines))
        chosen = [by_name[w] for w in wanted]
    if test_options:
        return _suite_apply_tests(chosen, every, split(test_options)), product
    return every if chosen is None else chosen, product


# The name of the sawlang programs run on demand: `sawlang_whole` is every
# shard of them, `sawlang_whole_NN` one. The gate has none of them; each is made
# from the list when it is asked for.
SAWLANG_WHOLE = "sawlang_whole"
SAWLANG_SHARD = 60


def _sawlang_whole_cases(by_name):
    """The on-demand cases of sawlang's programs: the programs of the list that
    run (the gate's shard and the rest), `SAWLANG_SHARD` to a case, each made as
    the gate's case is, with its list and image description written under
    `.build/sawlang`. They are the arm64 images, run on `arm64` or on
    `arm64-hvf` alike."""
    base = by_name["sawlang_gate"]
    groups = sawtests.read_list(base["suite"]["programs"])
    paths = sorted(p for g in groups if g["place"] != "none"
                   for p in g["paths"])
    with open(os.path.join(TESTS_DIR, "images", "posix_suite_arm64.toml")) as f:
        image = f.read()
    out = {}
    for n in range(0, (len(paths) + SAWLANG_SHARD - 1) // SAWLANG_SHARD):
        mine = paths[n * SAWLANG_SHARD:(n + 1) * SAWLANG_SHARD]
        name = f"{SAWLANG_WHOLE}_{n:02d}"
        work = os.path.join(REPO_ROOT, sawtests.WORK, name)
        os.makedirs(work, exist_ok=True)
        list_path = os.path.join(work, "run.list")
        image_path = os.path.join(work, "image.toml")
        with open(list_path, "w") as f:
            f.write(sawtests.list_text(name, mine))
        with open(image_path, "w") as f:
            f.write(sawtests.image_text(
                image, name, mine, os.path.join(sawtests.WORK, name,
                                                "run.list")))
        out[name] = dict(
            base, name=name,
            image_file={"arm64": os.path.relpath(
                image_path, os.path.join(TESTS_DIR, "images"))},
            suite=dict(base["suite"], list=list_path),
            _sawlang_paths=mine, _sawlang_shard=name)
    return out


def _check_sawlang_lists():
    """The list of sawlang's programs holds the toolchain's tree by names, and
    the gate's files are what the list makes."""
    try:
        groups = sawtests.read_list(os.path.join(REPO_ROOT, sawtests.LIST))
        sawtests.check_expected(sawtests.read_expected(
            os.path.join(REPO_ROOT, sawtests.EXPECTED)), groups)
        sawtests.check_names(groups, tc().root)
        paths = sawtests.gate_paths(groups)
        with open(os.path.join(REPO_ROOT, sawtests.GATE_LIST)) as f:
            if f.read() != sawtests.list_text("sawlang_gate", paths):
                raise sawtests.SawtestsError(
                    f"{sawtests.GATE_LIST} is not what the list makes of the "
                    f"gate's programs: run `python3 tools/sawtests.py write`")
        with open(os.path.join(TESTS_DIR, "images",
                               "posix_suite_arm64.toml")) as f:
            image = f.read()
        with open(os.path.join(REPO_ROOT, sawtests.GATE_IMAGE)) as f:
            if f.read() != sawtests.image_text(image, "sawlang_gate", paths,
                                               sawtests.GATE_LIST):
                raise sawtests.SawtestsError(
                    f"{sawtests.GATE_IMAGE} is not what the list makes of "
                    f"the gate's programs: run `python3 tools/sawtests.py "
                    f"write`")
    except (sawtests.SawtestsError, OSError) as e:
        raise ToolError(f"the list of sawlang's programs: {e}")


def _check_select_cases():
    """Hold `--case` and `--test` to what they select: a test named alone is
    run by each suite case that holds it and by no other, one named with a
    case by that case, and each name nothing has is refused."""
    suites = [c for c in _gate_cases() if c.get("suite")]
    suite, other = suites[0], next(c for c in _gate_cases()
                                   if not c.get("suite"))
    test = _suite_names(suite)[0]
    holders = [c["name"] for c in suites if test in _suite_names(c)]
    wrong = []

    def picks(cases, tests, names):
        chosen, _product = _select_cases(cases, tests)
        have = [c["name"] for c in chosen]
        if have != names:
            wrong.append(f"--case {cases} --test {tests} is {have[:5]}, not "
                         f"{names[:5]}")
        elif tests and any(
                c["suite"]["only"] != [test]
                or c["dialogue"][0]["type"] != posixsuite.typed_line([test])
                for c in chosen):
            wrong.append(f"--case {cases} --test {tests} does not type {test}")

    def refuses(cases, tests, text):
        try:
            _select_cases(cases, tests)
        except ToolError as e:
            if text in str(e):
                return
        wrong.append(f"--case {cases} --test {tests} is not refused with "
                     f"{text!r}")
    picks([], [], [c["name"] for c in _gate_cases()])
    picks([], [test], holders)
    picks([suite["name"]], [test], [suite["name"]])
    picks([f"{other['name']},{suite['name']}"], [],
          [other["name"], suite["name"]])
    refuses([], ["no_such_test"], "no shard holds no_such_test")
    refuses([other["name"]], [test], "is not a suite case")
    refuses(["no_such_case"], [], "unknown --case 'no_such_case'")
    if wrong:
        raise ToolError("the cases a run selects: " + "; ".join(wrong))


# =============================================================================
# One program, the guest's and the host's (`same-as-host`)
# =============================================================================

# The Blade the run has built, for the programs it builds for the host, and the
# time the host's program has to run.
_HOST_BLADE = [None]
HOST_RUN_TIMEOUT_S = 60
# What each program printed on the host, by what makes it: the answer, or the
# failure, so that a program is built and run once for the cases that ask.
_HOST_RUNS = {}
_HOST_LOCK = threading.Lock()


def _host_key(spec, tree):
    """What the host's run is made of: the tree it is built in, the package,
    the arguments, the files and the directories."""
    return json.dumps([tree, spec["package"], spec.get("args", []),
                       sorted(spec.get("files", {}).items()),
                       spec.get("dirs", []), spec.get("stdin", "")])


def _host_output(case):
    """What the host's program prints on the case's arguments and files, as
    `(status, lines)`: the package `same_as_host` names is built with the run's
    Blade and run in a scratch directory that holds the files and directories
    the case names, bounded as a hosted test is (`_run_ended`) and in an
    environment made for it. A program that does not build, run or end by its
    status, or that prints nothing, is a ToolError saying so."""
    spec = case["same_as_host"]
    tree = _case_tree(case)
    key = _host_key(spec, tree)
    with _HOST_LOCK:
        if key not in _HOST_RUNS:
            try:
                _HOST_RUNS[key] = (True, _host_run(spec, tree))
            except ToolError as e:
                _HOST_RUNS[key] = (False, str(e))
        ok, answer = _HOST_RUNS[key]
    if not ok:
        raise ToolError(answer)
    return answer


def _host_run(spec, tree):
    package = _in_tree(spec["package"], tree)
    blade = _HOST_BLADE[0]
    if blade is None:
        raise ToolError("the host's program is to be built, and this run has "
                        "no Blade")
    env = _environ()
    env["SAWC"] = tc().sawc_env_value()
    try:
        _run([blade, "build"], cwd=package, env=env,
             timeout=HOSTED_TEST_TIMEOUT_S, memory=HOSTED_TEST_MEMORY_BYTES)
    except ToolError as e:
        raise ToolError(f"the host's program {package} does not "
                        f"build: {e}")
    with open(os.path.join(package, "Saw.toml"), "rb") as f:
        name = tomllib.load(f)["package"]["name"]
    program = os.path.join(package, ".build", "host", name)
    if not os.path.exists(program):
        raise ToolError(f"Blade built {package} and left no {program}")
    base = os.path.join(REPO_ROOT, ".build", "host-runs")
    os.makedirs(base, exist_ok=True)
    scratch = tempfile.mkdtemp(prefix=name + "-", dir=base)
    try:
        for rel in spec.get("dirs", []):
            os.makedirs(os.path.join(scratch, rel), exist_ok=True)
        for rel, source in spec.get("files", {}).items():
            at = os.path.join(scratch, rel)
            os.makedirs(os.path.dirname(at), exist_ok=True)
            shutil.copyfile(_in_tree(source, tree), at)
        try:
            # The standard input is a file of the scratch directory's own
            # that holds the case's text, or is empty, as `/dev/null` is.
            fed = os.path.join(base, f"{name}.stdin")
            with open(fed, "w") as f:
                f.write(spec.get("stdin", ""))
            with open(fed, "rb") as input_file:
                proc = _run_ended([program, *spec.get("args", [])],
                                  input_file, HOST_RUN_TIMEOUT_S,
                                  HOSTED_TEST_MEMORY_BYTES, cwd=scratch,
                                  env=dict(verdicts.EMULATOR_ENV))
            os.unlink(fed)
        except ToolError as e:
            raise ToolError(f"the host's program {name}: {e}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    want = spec.get("status", 0)
    if proc.returncode != want:
        raise ToolError(f"the host's program {name} ended with status "
                        f"{proc.returncode}, not {want}:\n"
                        f"{(proc.stdout or '') + (proc.stderr or '')}")
    lines = proc.stdout.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise ToolError(f"the host's program {name} printed nothing, which "
                        "there is nothing to compare with")
    return proc.returncode, lines


def _same_as_host(case, hay):
    """Why the guest's transcript `hay` is not the host's output, or None.
    The guest's lines are the ones that begin with the case's `prefix`, cut
    of it. The program's first is the first of them, or the one after the
    first line that is `after` when the case names one (an image that says
    other things before the program begins); the host's lines are matched
    there in order, each as the guest printed it, so that a line the guest
    says before the host's first is red, and none lies between the first and
    the last that is not one of them; the next one after them is `then`."""
    spec = case["same_as_host"]
    try:
        _status, host = _host_output(case)
    except ToolError as e:
        return str(e)
    prefix = spec["prefix"]
    guest = [line[len(prefix):] for line in hay.split("\n")
             if line.startswith(prefix)]
    first = 0
    if "after" in spec:
        place = next((i for i, line in enumerate(guest)
                      if line == spec["after"]), None)
        if place is None:
            return (f"the guest never printed the line {spec['after']!r} "
                    f"that the program's first follows (the guest's lines: "
                    f"{guest!r})")
        first = place + 1
    for n, line in enumerate(host):
        at = first + n
        if at >= len(guest):
            return (f"the guest's output ends at its line {n}, and the host's "
                    f"line {n} is {line!r}")
        if guest[at] != line:
            # Every line that differs, to the eighth, so that a run says all
            # there is to mend.
            more = [f"line {k}: guest {guest[first + k]!r}, host {host[k]!r}"
                    for k in range(n + 1, len(host))
                    if first + k < len(guest) and guest[first + k] != host[k]]
            tail = ("; also " + "; ".join(more[:8])) if more else ""
            return (f"the guest's line {n} is {guest[at]!r}, and the host's "
                    f"is {line!r}{tail}")
    after = first + len(host)
    if after >= len(guest) or guest[after] != spec["then"]:
        got = guest[after] if after < len(guest) else None
        return (f"the guest's line after the host's last is {got!r}, not "
                f"{spec['then']!r}")
    return None


def _check(case, arch, status, out, timed_out):
    """Return (ok, reason). Validates console output and exit expectations.

    A case with a `transcript_mutant` is the same case with its fault line
    damaged that way, and passes only when the checks refuse it."""
    if isinstance(out, bytes):
        out = out.decode(errors="replace")
    if case.get("transcript_mutant"):
        plain = dict(case)
        plain.pop("transcript_mutant")
        ok, reason = _check(plain, arch, status,
                            _mutate_fault_line(out, case["transcript_mutant"]),
                            timed_out)
        if ok:
            return False, (f"the checks passed a transcript mutated "
                           f"{case['transcript_mutant']!r} (got {out!r})")
        return True, ""
    # A suite case is judged by what its transcript says of each test
    # (`posixsuite`); a run that ended at its timeout says which test it was
    # in and which did not run.
    if case.get("suite"):
        problems = _suite_problems(case, out, timed_out)
        if timed_out:
            limit = _case_timeout(case, QEMU_TIMEOUT_S)
            return False, (f"QEMU hung (> {limit}s) — no clean exit; "
                           + "; ".join(problems))
        if problems:
            return False, "\n".join(problems)
    # A server that says its worker's stack peaked over its bound fails every
    # case that prints it: the line is the one place a stack too small is
    # found, so that no case has to expect its absence. A case made to print
    # it (`red-by` naming it) is red by this.
    for line in out.splitlines():
        if STACK_OVER_TEXT in line:
            return False, (f"a server's stack peaked over its bound: "
                           f"{line.strip()!r} (got {out!r})")
    # The stack lines are the runner's, taken out before the case's text is
    # matched; a failure still reports the console as the machine wrote it.
    judged_out, stack_figures = _take_stack_peaks(out)
    # A case that `hangs` ends in the emulator's timeout by its nature: it
    # runs a program the emulator cannot finish (a radio's calibration, which
    # polls a register the emulator has no model for), and the transcript up to
    # the hang is what it asserts. Every other check of the transcript holds;
    # the exit's do not, since there is none.
    hung = timed_out and case.get("hangs")
    if timed_out and not hung:
        limit = _case_timeout(case, QEMU_TIMEOUT_S)
        return False, (f"QEMU hung (> {limit}s) — no clean exit "
                       f"(got {out!r})")
    # A `hangs` case must hang: a run that ends instead (a stop, a fault, a
    # machine that halts) is not the run the case holds the transcript of, and
    # the lines it asserts would be matched on a run that went wrong after
    # them.
    if case.get("hangs") and not timed_out:
        return False, (f"the case hangs by its nature, and the run ended "
                       f"with status {status} instead of the emulator's "
                       f"timeout (got {out!r})")
    # The raw output is what a failure reports, always: a reader diagnosing a
    # red row needs the console as the machine wrote it, ticks included.
    hay = judged_out
    if case.get("strip_kernel_lines"):
        hay = _strip_kernel_diagnostics(judged_out)
    expected = case["expect_out"]
    if expected is not None:
        # A single substring or a list of them — one boot can assert several
        # lines without rebuilding the kernel once per assertion.
        if isinstance(expected, str):
            expected = [expected]
        # An entry may be a function of the profile, for lines whose number
        # differs by board (`board_limits`): it gives the lines in its place.
        expected = [line for want in expected
                    for line in (want(arch) if callable(want) else [want])]
        fmt = expectations(arch)
        # Matched in order: each expectation starts where the previous one
        # ended. A console transcript is a sequence, and a case like the task
        # dump asserts that the dump comes after the panic line, which an
        # unordered `in` cannot see.
        #
        # A case may ask for overlapping matches (`overlapping_matches`): the
        # cursor then advances by one character instead of past the whole
        # match, so the next expectation may begin inside the previous one. The
        # default stays non-overlapping and is right for every case asserting
        # lines: two expectations must not be satisfied by one line. It is
        # wrong for the case asserting adjacent pairs, where three crossings
        # can be consecutive; see `thread_preempt`.
        step_one = case.get("overlapping_matches", False)
        cursor = 0
        for want in expected:
            want = want.format(**fmt)
            at = hay.find(want, cursor)
            if at < 0:
                where = "out of order" if want in hay else "missing"
                return False, (f"{where} expected output {want!r} "
                               f"(got {out!r})")
            cursor = at + (1 if step_one else len(want))
    # A case may match lines as groups (`expect_groups`): each group is
    # matched in order on its own, from the transcript's start, so the order
    # between groups is free. Where the order between processes is the
    # scheduler's, each process's lines are a group; a line every group ends
    # with holds them all before it.
    for group in case.get("expect_groups", ()):
        fmt = expectations(arch)
        cursor = 0
        for want in group:
            want = want.format(**fmt)
            at = hay.find(want, cursor)
            if at < 0:
                where = "out of order" if want in hay else "missing"
                return False, (f"{where} expected output {want!r} in its "
                               f"group (got {out!r})")
            cursor = at + len(want)
    # A `stack_peak` case must have printed its report line: a kernel that
    # never reports would otherwise pass for one that measured. The prefix is
    # matched and the number never is.
    if case.get("stack_peak") and not hung and STACK_PEAK_PREFIX not in hay:
        return False, f"the report line {STACK_PEAK_PREFIX!r} is missing (got {out!r})"
    # Lines the transcript must not hold (`expect_absent`: one text or a
    # list), the ones that say the run went wrong where a case would otherwise
    # let it pass: a hang or a stop after the last line it expects.
    absent = case.get("expect_absent", ())
    if isinstance(absent, str):
        absent = [absent]
    for text in absent:
        if text in hay:
            return False, (f"the transcript holds {text!r}, which this case "
                           f"must not print (got {out!r})")
    # A case may hold one part of the transcript to another (`expect_regex`):
    # each pattern must match somewhere, so a backreference states that a
    # value the case cannot know in advance (a trap's registers) reads the
    # same in two lines. The patterns are not formatted.
    for pattern in case.get("expect_regex", ()):
        if re.search(pattern, hay) is None:
            return False, (f"no match for {pattern!r} (got {out!r})")
    # A case that runs a program on the host too (`same_as_host`) holds the
    # transcript to what the host's program printed.
    if case.get("same_as_host"):
        why = _same_as_host(case, hay)
        if why is not None:
            return False, f"{why} (got {out!r})"
    # A `fault_pc_in` case holds its process's fault line to a call through
    # null: epc zero, and the line's `ra` (or `caller`, on a windowed
    # process) inside the calling function, whose range the process's ELF
    # gives.
    if case.get("fault_pc_in"):
        field = case["fault_pc_in"][2]
        low, high = _fault_pc_range(case, arch)
        found = _FAULT_LINE.search(hay)
        if found is None:
            return False, (f"no fault line with its registers to hold to "
                           f"the call (got {out!r})")
        epc, ra, sp, caller = found.groups()
        if int(epc, 16) != 0:
            return False, f"the fault's epc is {epc}, not zero (got {out!r})"
        # `sp` is the calling function's own: the child printed the address
        # of one of its locals, and the stack pointer is at or below it, a
        # frame's distance (`FAULT_SP_FRAME`) away.
        local = re.search(r"SOS nullcall: local=(\d+)", hay)
        if local is None:
            return False, f"the child printed no local's address (got {out!r})"
        local = int(local.group(1))
        if not local - FAULT_SP_FRAME < int(sp, 16) <= local:
            return False, (f"the fault line's sp {sp} is not within "
                           f"{FAULT_SP_FRAME} bytes below the local at "
                           f"{local:#x} (got {out!r})")
        value = {"ra": ra, "caller": caller}[field]
        if value is None:
            return False, f"the fault line has no {field} (got {out!r})"
        if not low <= int(value, 16) < high:
            return False, (f"the fault line's {field} {value} lies outside "
                           f"the calling function, {low:#x}..{high:#x} "
                           f"(got {out!r})")
    # A `sampler_pc_in` case holds every stall sampler line's `pc` to the
    # address ranges of the function the process spins in and of all it
    # reaches, which the build read out of the process's ELF
    # (`_sampler_pc_range`).
    if case.get("sampler_range"):
        ranges = case["sampler_range"]
        pcs = [int(m.group(1), 16) for m in _SAMPLER_LINE.finditer(hay)]
        if not pcs:
            return False, (f"no sampler line to hold to the spin "
                           f"(got {out!r})")
        for pc in pcs:
            if not any(low <= pc < high for low, high in ranges):
                spans = ", ".join(f"{low:#x}..{high:#x}"
                                  for low, high in ranges)
                return False, (f"a sampler line's pc {pc:#x} lies outside "
                               f"the spin and what it calls, {spans} "
                               f"(got {out!r})")
    # A case may say how the console ends: the transcript, trailing whitespace
    # aside, must end with this text. It asserts that nothing was written after
    # the last line a case expects, which matching in order cannot.
    tail = case.get("expect_tail")
    if tail is not None:
        want = tail.format(**expectations(arch))
        if not hay.rstrip().endswith(want):
            return False, (f"the console does not end with {want!r} "
                           f"(got {out!r})")
    why = _stack_margin_reason(case, judged_out, stack_figures)
    if why is not None:
        return False, why
    if hung:
        return True, ""
    if case["expect_clean_exit"]:
        if status != 0:
            return False, f"expected clean exit (0), got status {status}"
    else:
        if status == 0:
            return False, "expected a failing (non-zero) exit, got 0"
    # An exact status, where the payload encodes its own verdict in one.
    want_status = case.get("expect_status")
    if want_status is not None and status != want_status:
        return False, f"expected exit status {want_status}, got {status}"
    return True, ""


def _take_differ_line(out, prefix):
    """Split a transcript at its `differ` line: returns (the transcript
    without it, the line, None), or (out, None, why) when it does not hold
    exactly one line starting with `prefix`."""
    if isinstance(out, bytes):
        out = out.decode(errors="replace")
    kept, found = [], []
    for line in out.splitlines(keepends=True):
        (found if line.startswith(prefix) else kept).append(line)
    if len(found) != 1:
        return out, None, (f"the boot printed {len(found)} lines starting "
                           f"{prefix!r}, not one (got {out!r})")
    return "".join(kept), found[0].rstrip("\r\n"), None


def _judge_boots(case, arch, boot):
    """Boot a case `case.get("boots", 1)` times and judge each boot.

    `boot()` runs one fresh boot and returns (status, out, timed_out, peer),
    `peer` being None unless the case has a `net`. A case with `differ_peer`
    does the same with the lines of the peer's log that start `peer: ` and
    the prefix: each boot must log at least one, and no two boots' sets of
    them may be equal. A case with `differ` names
    the prefix of one console line per boot (a drawn value the case cannot
    know): the line is taken out of the transcript before `_check` holds the
    rest to the case's expectations, each boot must print exactly one, and no
    two boots' lines may be equal. The case asserts that the boots differ,
    never what they printed.

    Returns (ok, reason, out), `out` the first boot's transcript, for the
    stack report.
    """
    prefix = case.get("differ")
    peer_prefix = case.get("differ_peer")
    lines = []
    peer_sets = []
    first = None
    for n in range(case.get("boots", 1)):
        status, out, timed_out, peer = boot()
        unmet = ""
        if isinstance(out, str) and DIALOGUE_UNMET in out:
            at = out.index(DIALOGUE_UNMET)
            out, unmet = out[:at], out[at:].strip("\n\0")
            if unmet.endswith(NEVER_PRINTED):
                return False, unmet, first if first is not None else out
        status, out = _console_exit(arch, status, out, timed_out)
        if first is None:
            first = out
        judged = out
        if prefix is not None and not timed_out:
            judged, line, why = _take_differ_line(out, prefix)
            if why is not None:
                return False, f"boot {n + 1}: {why}", first
            lines.append(line)
        ok, reason = _check(case, arch, status, judged, timed_out)
        if ok and case.get("net"):
            if peer_prefix is not None:
                peer, found, why = _take_differ_peer(peer, peer_prefix)
                if why is not None:
                    return False, f"boot {n + 1}: {why}", first
                peer_sets.append(frozenset(found))
            ok, reason = _check_peer(case, peer)
        elif not ok and peer is not None:
            reason += f"; the peer logged {peer[1]!r}"
        if unmet:
            ok, reason = False, unmet if ok else f"{unmet}; {reason}"
        if not ok:
            return False, (f"boot {n + 1}: {reason}"
                           if case.get("boots", 1) > 1 else reason), first
    if len(set(lines)) != len(lines):
        return False, (f"the boots printed the same {prefix!r} line "
                       f"({lines[0]!r}): their sources did not differ"), first
    if len(set(peer_sets)) != len(peer_sets):
        return False, (f"the boots' peer logs held the same {peer_prefix!r} "
                       f"lines ({sorted(peer_sets[0])!r}): their sources did "
                       f"not differ"), first
    return True, "", first


_STACK_PEAK_LINE = re.compile(
    re.escape(STACK_PEAK_PREFIX) + r"0x([0-9a-f]+) size=0x([0-9a-f]+)")

# Each core's entry stack's peak, printed after the kernel stack's, in core
# order (`kcore.stackdepth.report_stack_peak`).
_ENTRY_PEAK_LINE = re.compile(
    r"SOS: entry stack peak=0x([0-9a-f]+) size=0x([0-9a-f]+)")


def _stack_peak_lines(case, out):
    """The kernel stack's peak a `stack_peak` case printed, and each core's
    entry stack's, as a row's detail lines. They are reported, never matched:
    the numbers move with the kernel."""
    if not case.get("stack_peak"):
        return []
    if isinstance(out, bytes):
        out = out.decode(errors="replace")
    found = _STACK_PEAK_LINE.search(out)
    if found is None:
        return ["    kernel stack peak: not reported"]
    peak, size = int(found.group(1), 16), int(found.group(2), 16)
    lines = [f"    kernel stack peak {peak} of {size} bytes"]
    for core, entry in enumerate(_ENTRY_PEAK_LINE.finditer(out)):
        peak, size = int(entry.group(1), 16), int(entry.group(2), 16)
        lines.append(f"    core {core}'s entry stack peak {peak} of {size} bytes")
    return lines


def _say_file(case, suites):
    """Print the file that holds a case that failed."""
    rel = _tree_cases().file_of(case["name"], suites)
    if rel is not None:
        print(f"    {case['name']} is in {rel}")


def _run_arch(arch, qemu, lld, clang, blade_bin, builder, packager,
              selected_cases, jobs, smoke=None):
    """Build and run every case for one architecture. Returns (passed, failed).

    `smoke` is the set of case names this profile boots, or None to boot
    every case. A case outside it is built and linked all the same (its
    packages, its kernel, its image, the checks on the linked image) and is
    not booted; a build failure is that case's failure. A case that asserts
    the build's refusal ends at the build whatever `smoke` says, so it runs.

    `builder` is the image builder's binary, or None for the runner's own
    image build (`SOS_IMAGE_BUILDER=python`). `packager` is the image
    builder's binary either way: it builds every process's package.

    The architectures stay sequential. Two of them at once would build the
    same Blade package for two triples concurrently, and a package's `.build/`
    tree is per-package with the target only one level down: the artifacts
    would not collide, but the lock Blade writes beside the package's manifest
    is one file for both. `jobs` buys its parallelism inside an architecture, where every
    unit of work already has a name of its own, and an arch block's report
    stays contiguous.
    """
    dirs = arch_dirs(arch)
    print(f"{BOLD}{_profile_name(arch)}{RESET}  ({arch['triple']}, {os.path.basename(qemu)} `virt`)")
    _set_group(arch["name"])
    _lap_restart()

    # A case may name the architectures it applies to. The default is every
    # architecture; an arch list is a claim that the case is about something
    # arch-specific, or that it is blocked on one, and each one says which in a
    # comment beside it. It is decided first, so every "this whole architecture
    # failed" count below is the number of cases that would have run here.
    cases = [c for c in selected_cases
             if arch["name"] in c.get("arches", (arch["name"],))]

    # A case may name the tier it needs. The default is every tier: the object
    # model (pipes, waiters, events, timers, stats, quotas, handles, donation,
    # the allocator) is exercised through syscalls, where handles, rights,
    # quotas and lifetimes are checked identically on every tier, so most of
    # this table carries no `tier` key and runs unchanged on every profile. A
    # `tier` key is a claim that the case's assertion is denial by the
    # hardware, which is the one thing a flat platform cannot do.
    #
    # Nothing is skipped silently. Every excluded case is named, with its
    # reason, in the report below, so a green line means the same in each
    # section. That is why this is a two-list partition rather than one
    # comprehension.
    #
    # Partitioned in one pass and by identity rather than by filtering twice: a
    # case is a plain dict, so `in` would compare contents, and two cases that
    # happened to agree field for field would take each other's place in the
    # split.
    runnable, excluded = [], []
    for case in cases:
        need = case.get("tier")
        (runnable if need is None or need == arch["tier"] else excluded).append(case)
    cases = runnable

    # The spawner-based POSIX cases link into their own regions
    # (`POSIX_REGIONS`); everything else, the kernel and the profile's setup
    # included, is the profile's. `arch_of` is the placement a case's processes,
    # its region rows and its expectations are made against.
    region_cases = [c for c in cases if _posix_region_case(c)]
    placed_arch = None
    if region_cases and arch["name"] in POSIX_REGIONS:
        try:
            placed_arch = _arch_with_region(
                arch, POSIX_REGIONS,
                max(len(c.get("children", ())) for c in region_cases))
        except ToolError as e:
            print(f"{CROSS} {e}", file=sys.stderr)
            return 0, len(cases)

    def arch_of(case):
        if placed_arch is not None and _posix_region_case(case):
            return placed_arch
        return arch

    # A profile may also name cases it cannot run, each with its reason
    # (`ARM64_HVF`'s `exclude`). They are printed with the rows, never dropped
    # silently.
    def excluded_here(case):
        """Why this profile cannot run `case`, or None."""
        if case["name"] in arch.get("exclude", {}):
            return arch["exclude"][case["name"]]
        if arch.get("exclude_icount") and "-icount" in case.get("qemu_args", ()):
            return arch["exclude_icount"]
        return None

    unrunnable = [c for c in cases if excluded_here(c) is not None]
    cases = [c for c in cases if excluded_here(c) is None]

    def boots(case):
        """Whether the case is booted here (`_gate_boots`)."""
        return _gate_boots(case, smoke)

    try:
        if packager is not None:
            profile = _gate_profile(arch, clang, lld, blade_bin)
        if builder is None:
            shared_objs = _build_shared(arch, clang)
        else:
            _run_sosimage(builder, ["native", profile])
    except ToolError as e:
        print(f"{CROSS} failed to build the {arch['name']} kernel HAL / runtime support\n{e}",
              file=sys.stderr)
        return 0, len(cases)

    # The board's description (`hal/<profile>/board.toml`), held to this
    # profile and to the HAL it names, compiled: its triple, C flags, modules
    # and directory, its console window and device grain, its kernel range's
    # base and end, each process range's top and root's region in its process
    # range fail the profile here when they disagree, naming both values
    # (`tools/sosimage/src/boardcheck.saw`).
    if builder is not None:
        try:
            _run_sosimage(builder, [
                "board", profile, REPO_ROOT,
                os.path.join(HAL_DIR, arch["name"], "board.toml"),
                os.path.join(arch_dirs(arch)["build"], "board")])
        except ToolError as e:
            print(f"{CROSS} the {arch['name']} board description disagrees "
                  f"with its profile or its HAL\n{e}", file=sys.stderr)
            return 0, len(cases)
    _lap("profile and board")

    # Every process's package is built by Blade, per architecture, through a
    # script the image builder writes from where the process is linked
    # (`_process_placement`), so build them first, but only those some case
    # that runs here needs. The arch filter is applied first because some
    # packages are per-device: a driver names its device, so each echo package
    # has a `[sos.<triple>]` section for one machine only and building it for
    # the other is a refusal rather than wasted work.
    #
    # A package is built once for each role a case gives it: root, or child i,
    # whose region is the i-th from `child_region_base`. A child is not a root
    # server (nothing loads one at boot) but it goes through the pipeline every
    # SOS process goes through; what differs is only where it is linked.
    # A case a hand-written description also states (`FROM_FILES`) is built
    # from the description first, and the case takes the images the builder
    # made and the regions it placed them in. The two share those images and
    # their placements, so what the comparison after the case holds is the
    # rest of the image: the kernel, the region table's rows, the limits and
    # the link.
    from_files = {}
    for case in cases:
        image = FROM_FILES.get((arch["name"], case["name"]))
        if image is None:
            continue
        from_files[case["name"]] = _place_from_files(packager, profile, arch,
                                                     case, image,
                                                     _blade_env(clang))
    # What each case's `devices` and `inputs` name, read before anything is
    # built; a refused case builds nothing and reports the refusal.
    if from_files:
        _lap("from-files placement")
    refused = {}
    if packager is not None:
        for placement in (arch, placed_arch):
            if placement is None:
                continue
            refused.update(_resolve_cases(
                [c for c in cases if arch_of(c) is placement], placement,
                packager, jobs, trees=False))
    _lap("case resolution")

    # The network peer, built once for the cases that boot one: its digest is
    # a part of their verdicts', which the next step asks of the cases the
    # table knows.
    netpeer = None
    if any(case.get("net") for case in cases if boots(case)):
        try:
            netpeer = _netpeer_binary(blade_bin)
        except ToolError as e:
            print(f"{CROSS} failed to build the network peer\n{e}",
                  file=sys.stderr)
            return 0, len(cases)
        _lap("network peer build")

    # Which cases are built at all is decided before anything of them is
    # built, and only those are given to the builds of the packages and the
    # kernels below. A case whose build the table knows and whose verdict is
    # kept is neither built nor linked.
    build_cases = (_decide_builds(cases, arch_of, lambda _case: profile, qemu,
                                  netpeer, boots, refused)
                   if packager is not None else cases)
    _lap("decision of the builds")
    if packager is not None:
        _resolve_built(build_cases, arch_of, packager, refused, jobs)
        _lap("copies of the tree")

    def processes_of(of):
        found = []
        for case in of:
            if case["name"] in from_files or case["name"] in refused:
                continue
            for process in _case_processes(case):
                if process not in found:
                    found.append(process)
        return found
    processes = processes_of(build_cases)
    if processes_of(cases):
        # Each (package, role) is a separate Blade invocation into a directory
        # of its own, and one package's roles are built in one job, in order,
        # since Blade writes the package's lock beside its manifest; the only
        # thing the pool has to preserve is the order these lines print in,
        # which `_map_ordered` does. The failure arm keeps the serial shape
        # too: the first package to fail in list order is the one reported,
        # and the run gives up on this architecture there.
        packages = []
        for pkg, _role in processes:
            if pkg not in packages:
                packages.append(pkg)
        env = _blade_env_under(clang, build_cases)
        _check_blade_freshness(packager, profile, arch, env)
        # A stock root's plan and a child's inputs, by the role it is built
        # as.
        builds = _case_builds(build_cases)

        unshared = _unshared_roles(build_cases)

        # The placement each package is built for: a package is one kind of
        # case's alone, or the two kinds would want two builds of one role.
        package_arch = {}
        for case in cases:
            for pkg, _role in _case_processes(case):
                if package_arch.setdefault(pkg, arch_of(case)) is not arch_of(case):
                    print(f"{CROSS} {pkg} is a process of cases placed in "
                          "different regions", file=sys.stderr)
                    return 0, len(cases)

        def build_pkg(pkg):
            built = []
            shared = {}
            for owner, role in processes:
                if owner != pkg:
                    continue
                plan, inputs, input_env = builds.get(role, (None, None, None))
                try:
                    with _unit("package builds"):
                        image = _build_or_share(
                            shared, packager, profile, package_arch[pkg], pkg, role, env,
                            plan, inputs, input_env, unshared)
                except ToolError as e:
                    # A build every case that owns it expects to be refused
                    # is recorded, and the package's other roles are still
                    # built.
                    if _expected_build_failure(build_cases, pkg, role, e,
                                               refused):
                        continue
                    return built, (pkg, role, e)
                built.append((os.path.relpath(image, REPO_ROOT),
                              os.path.getsize(image)))
            return built, None

        build_error = None
        for built, err in _map_ordered(jobs, packages, build_pkg,
                                    "package builds"):
            for rel, size in built:
                print(f"  {rel}  ({size} bytes)")
            if err is not None:
                pkg, role, e = err
                if _expected_build_failure(build_cases, pkg, role, e,
                                           refused):
                    continue
                build_error = e
                break
        if build_error is not None:
            print(f"{CROSS} failed to build a {arch['name']} process image"
                  f"\n{build_error}", file=sys.stderr)
            return 0, len(cases)
        # On this thread, before any case starts: the case dictionaries are the
        # one table every worker reads, so the only writes into them happen
        # here, where there is exactly one writer.
        for case in build_cases:
            if case["name"] in from_files or case["name"] in refused:
                continue
            images = [_process_image(pkg, role, arch_of(case))
                      for pkg, role in _case_processes(case)]
            if case.get("root_pkg"):
                holder = case.setdefault("_root_image", {})
                holder[arch["name"]] = images.pop(0)
            if case.get("children"):
                holder = case.setdefault("_child_images", {})
                holder[arch["name"]] = images
        _lap("package builds")

    # Each kernel entry the cases boot is compiled once, here, before any case
    # links one.
    # The shipping kernel is among them whatever the cases are: the board's
    # `[limits.default]` is planned against it below.
    main_src = os.path.join(KERNEL_DIR, "main.saw")
    kernel_failures = {}
    if builder is not None:
        try:
            # Two mutants that name one kernel and differ are refused whether
            # or not either is built.
            _kernel_entries(cases)
            kernel_failures = _build_kernels(
                builder, profile, arch, [*build_cases, {"src": main_src}],
                jobs)
        except ToolError as e:
            print(f"{CROSS} the {arch['name']} kernels cannot be built\n{e}",
                  file=sys.stderr)
            return 0, len(cases)
        _lap("kernel compiles")

    # The board's `[limits.default]`, planned against the shipping kernel as
    # an image that states no limits is: a default below its floor, past a
    # bound or below a derivation fails the profile here, naming the file,
    # whether or not a case asks for the defaults. A kernel that did not
    # compile is reported by each case that boots it.
    if builder is not None and kernel_failures[main_src] is None:
        try:
            _board_defaults(builder, arch, _kernel_object(arch, main_src))
        except ToolError as e:
            print(f"{CROSS} the {arch['name']} board's [limits.default] is "
                  f"refused\n{e}", file=sys.stderr)
            return 0, len(cases)
        # The tree's descriptions, held to this board and its kernel.
        try:
            _check_tree(builder, profile, arch["name"],
                        _kernel_object(arch, main_src),
                        os.path.join(dirs["build"], "check-tree"))
        except ToolError as e:
            print(f"{CROSS} the tree's descriptions are refused on the "
                  f"{arch['name']} board\n{e}", file=sys.stderr)
            return 0, len(cases)
        _lap("board defaults and check-tree")

    # One case = one unit of work: link it, boot it, judge it. A worker
    # returns its verdict and the lines it owns and prints nothing, so the
    # console is written by one thread walking `cases` in order and a parallel
    # run's report is the serial run's report.
    def run_case(case):
        with _CaseTimer(arch["name"], case["name"]) as rec:
            result = run_case_untimed(case)
            refusal = _note_timeout(case, rec)
            if refusal and result[0]:
                result = (False, f"{CROSS} {case['name']}  ({refusal})",
                          result[2])
            before = _note_verdict(rec, case, result[0], refusal, result[2])
            if before:
                result = (*result[:2], [*result[2], f"    {before}"])
            if case.get("expect_build_error"):
                rec["kind"] = "refusal"
            elif rec.get("kept"):
                rec["kind"] = "kept"
            elif rec.get("skipped"):
                rec["kind"] = "not-built"
            elif rec["booted"]:
                rec["kind"] = "net" if case.get("net") else "booted"
            else:
                rec["kind"] = "link-only"
            if result[0]:
                _case_passed(case, arch_of(case))
            return result

    def run_case_untimed(case):
        name = case["name"]
        carch = arch_of(case)
        refusal = case.get("expect_build_error")
        sizes = []
        try:
            skipped = _skipped(case, carch)
            if skipped is not None:
                return skipped
            _build_asked(case, carch, profile)
            if name in refused:
                raise refused[name]
            placed = from_files.get(name)
            if placed is not None and placed["error"] is not None:
                raise placed["error"]
            if case.get("image_file"):
                # A mutant of a described image builds its kernel from the
                # changed copy of the core.
                use = (_mutant_profile(carch, profile, case)
                       if _kernel_mutate(case) else profile)
                elf, printed = _build_image_file(packager, use, carch, case,
                                                 _blade_env(clang))
                # The size of each program built over the standard library's
                # runtime, which the builder says as it builds it: a detail of
                # the row, and of no mutant's.
                if not case.get("expect_red"):
                    sizes = [f"    {line}" for line in printed.splitlines()
                             if line.startswith("std ")]
            elif builder is None:
                elf = _build_elf(case, carch, shared_objs, lld, clang)
            else:
                failure = kernel_failures[_case_kernel_key(case)]
                if failure is not None:
                    raise failure
                elf = os.path.join(dirs["build"], f"{name}.elf")
                _link_image(builder, profile, case, carch, elf)
                if carch.get("kernel_fp_free"):
                    _check_kernel_fp_free(elf, clang)
            _built(case, elf)
            frames = list(sizes)
            if case.get("startup_frame"):
                frames += [f"    {line}" for line in _startup_frame_lines(
                    case, carch, dirs["build"], clang)]
        except ToolError as e:
            # A case that asserts the build's refusal passes on it, and only
            # on it: its text must be in what the build said.
            # `expect_error_absent` lists text the refusal must not hold: a
            # refusal about a secret names the rule and never the value.
            if refusal is not None and all(
                    part in str(e) for part in
                    ([refusal] if isinstance(refusal, str) else refusal)):
                leaked = [part for part in case.get("expect_error_absent", ())
                          if part in str(e)]
                if leaked:
                    return (False, f"{CROSS} {name}  (the refusal holds "
                                   f"{leaked[0]!r}, which it must not)", [])
                return True, f"{CHECK} {name}  (the build refused it)", []
            return (False, f"{CROSS} {name}  (build error)",
                    [f"    {line}" for line in str(e).splitlines()])
        if refusal is not None:
            return (False, f"{CROSS} {name}  (the build succeeded; it must "
                           f"refuse: {refusal})", [])
        wrong = _builder_said_wrong(case)
        if wrong:
            return (False, f"{CROSS} {name}  ({wrong})", [])
        if case.get("split_check"):
            return _run_split_case(case, carch)
        if not boots(case):
            # Linked and checked; the headline is None, which the report
            # counts and does not print.
            return True, None, []
        try:
            before = _passed_before(case, carch, qemu, elf, netpeer)
        except ToolError as e:
            return False, f"{CROSS} {name}  ({e})", []
        if before is not None:
            red = "red, as it must be; " if case.get("expect_red") else ""
            return (True, f"{CHECK} {name}  ({red}passed before: "
                          f"{before['date']}, {before['run']})",
                    before["detail"])
        if case.get("net"):
            def boot():
                return _run_net_qemu(qemu, carch, elf, case["net"], netpeer,
                                     _net_bus(case, carch), case)
        else:
            def boot():
                status, out, timed_out = _run_qemu(
                    qemu, carch, elf, case.get("stdin"),
                    case.get("stdin_at_once", False), case)
                return status, out, timed_out, None
        try:
            ok, reason, out = _judge_boots(case, carch, boot)
        except ToolError as e:
            return (False, f"{CROSS} {name}  "
                           f"({'network start-up' if case.get('net') else 'QEMU start'})",
                    [f"    {line}" for line in str(e).splitlines()])
        if case.get("expect_red"):
            # A mutant: the kernel was changed (`mutate`), and the
            # expectations, the clean case's, must see it.
            if ok:
                return (False, f"{CROSS} {name}  (the mutant passed: the "
                               f"expectations do not see its change)", frames)
            # And red for the reason the mutant was made for: `red_by`
            # lists text the transcript the judge refused must hold.
            fmt = expectations(carch)
            for text in case.get("red_by", ()):
                if text.format(**fmt) not in reason:
                    return (False, f"{CROSS} {name}  (red, but not by "
                                   f"{text!r}: {reason[:200]})", frames)
            return True, f"{CHECK} {name}  (red, as it must be)", frames
        if ok:
            return True, f"{CHECK} {name}", frames + _stack_peak_lines(case, out)
        return False, f"{CROSS} {name}  ({reason})", frames

    # The excluded cases, by name, with the reason. Printed here rather than
    # folded into the numbered rows because these cases did not run and did not
    # pass, and a `[i/N]` line saying either would be a lie. It sits immediately
    # above the rows so the relationship between this list and that `N` is on
    # the screen at once.
    #
    # The block is skipped entirely when the list is empty, which keeps the
    # riscv32 and arm64 sections free of it: on an isolated profile every
    # `tier` key matches and nothing is excluded. Only the flat profile's
    # section grows it.
    if unrunnable:
        print(f"  {_profile_name(arch)}: {len(unrunnable)} "
              f"{'case' if len(unrunnable) == 1 else 'cases'} excluded "
              f"(this profile cannot run them, and says so)")
        for case in unrunnable:
            print(f"    - {case['name']}: {excluded_here(case)}")
    if excluded:
        print(f"  tier {arch['tier']}: {len(excluded)} isolation "
              f"{'proof' if len(excluded) == 1 else 'proofs'} excluded "
              f"(this platform cannot deny, and says so)")
        for case in excluded:
            print(f"    - {case['name']}: {case['tier_reason']}")

    passed = 0
    failed = 0
    green = set()
    linked, linked_names, failed_names = 0, set(), set()
    passed_names = set()
    rows = sum(1 for case in cases if boots(case))
    if rows < len(cases):
        print(f"  smoke: {rows} of {len(cases)} cases boot; the other "
              f"{len(cases) - rows} are built and linked only "
              f"(`--case NAME` boots one, `--full` every case)")
    row = 0
    for i, (ok, headline, detail) in enumerate(
            _map_ordered(jobs, cases, run_case, "cases"), 1):
        if headline is None:
            linked += 1
            linked_names.add(cases[i - 1]["name"])
            continue
        if boots(cases[i - 1]):
            row += 1
            print(f"[{row}/{rows}] {headline}")
        else:
            # Only a failed build prints for a case that is not booted.
            print(f"[built] {headline}")
        for line in detail:
            print(line)
        if ok:
            passed += 1
            passed_names.add(cases[i - 1]["name"])
            green.add(cases[i - 1]["name"])
        else:
            failed += 1
            failed_names.add(cases[i - 1]["name"])
            _say_file(cases[i - 1], ("gate",))
    if linked:
        not_built = sum(1 for case in cases
                        if _DECIDED.get((_profile_name(arch), case["name"]),
                                        {}).get("verdict", 1) is None)
        print(f"  {linked} cases built and linked, not booted"
              + (f" ({not_built} of them not built: the table knows them)"
                 if not_built else ""))
    wrong = _ended_wrong([c["name"] for c in cases], passed_names,
                         failed_names, linked_names,
                         _gate_linked_names(cases, smoke))
    if wrong:
        print(f"{CROSS} {_profile_name(arch)}: {wrong}")
        failed += 1
    if builder is not None:
        for (profile_name, name), image in FROM_FILES.items():
            if profile_name != arch["name"] or name not in green:
                continue
            problem = _built_from_files(arch, name)
            if problem is not None:
                print(f"{CROSS} {name} from tests/images/{image}  ({problem})")
                failed += 1
    failed += _check_reads()
    _ENDED.add(_profile_name(arch))
    _lap("cases")
    print()
    return passed, failed


# The gate cases a hand-written description in `tests/images/` also states,
# by profile and case name. Before the case is linked, `sosimage build` builds
# the description from its files, and the case takes its process images and
# their regions (`_place_from_files`); after the case passes, the image the
# description links must be the case's, byte for byte, which holds the rows,
# the limits and the link the two make apart. A match prints nothing.
FROM_FILES = {
    ("riscv32", "child_echo_ns16550"): "child_echo_ns16550.toml",
    ("riscv32-flat", "child_echo_ns16550"): "child_echo_ns16550_flat.toml",
    ("riscv32", "process_walk"): "process_walk.toml",
    ("riscv32-flat", "process_walk"): "process_walk_flat.toml",
}


# A line `sosimage build` prints for each process it placed.
PLACED_PROCESS = re.compile(r"^process (\S+) region=(0x[0-9a-f]+)\+(0x[0-9a-f]+)",
                            re.M)


def _place_from_files(packager, profile, arch, case, image, env):
    """Build `tests/images/<image>` with `sosimage build`, before the case
    `case` it also states is linked, and give the case the images the builder
    made and the regions it printed for them (`_destinations`). Returns
    `{"error": ...}`, the build's failure or None; a failure is the case's
    build error."""
    out = os.path.join(arch_dirs(arch)["build"], "fromfiles", case["name"])
    try:
        printed = _run_sosimage(packager, [
            "build", profile, REPO_ROOT, REPO_ROOT,
            os.path.join(TESTS_DIR, "images", image), out],
            env=env)
    except ToolError as e:
        return {"error": ToolError(f"tests/images/{image}: {e}")}
    placed = PLACED_PROCESS.findall(printed)
    if os.path.isdir(os.path.join(out, "stats.page")):
        case.setdefault("_stats_page", {})[arch["name"]] = \
            os.path.join(out, "stats.page")
    case.setdefault("_root_image", {})[arch["name"]] = \
        os.path.join(out, "root.sosimg")
    case.setdefault("_child_images", {})[arch["name"]] = \
        [os.path.join(out, f"{p[0]}.sosimg") for p in placed]
    case.setdefault("_destinations", {})[arch["name"]] = \
        [(int(p[1], 16), int(p[2], 16)) for p in placed]
    return {"error": None}


def _built_from_files(arch, name):
    """Compare the ELF `sosimage build` made of the case `name`'s description
    (`_place_from_files`) with the case's own; return what differed, or
    None."""
    build = arch_dirs(arch)["build"]
    out = os.path.join(build, "fromfiles", name)
    with open(os.path.join(build, f"{name}.elf"), "rb") as f:
        case = f.read()
    with open(os.path.join(out, f"{name}.elf"), "rb") as f:
        built = f.read()
    if case != built:
        return (f"its ELF is {len(built)} bytes and differs from the case's, "
                f"{len(case)} bytes")
    return None


# A line `sosimage build` prints for each pool it placed.
PLACED_POOL = re.compile(r"^pool (\S+) region=(0x[0-9a-f]+)\+(0x[0-9a-f]+)",
                         re.M)

# The line `sosimage build` prints for a root whose region follows its need.
PLACED_ROOT = re.compile(r"^root region=(0x[0-9a-f]+)\+(0x[0-9a-f]+)$", re.M)


def _check_root_region(case, arch, printed):
    """Hold a case with `expect_root_region` to the builder's line: root's
    region begins at the board's root base, is shorter than the HAL's fixed
    one (`arch["root_region"]`), and the first process after it begins where
    it ends. A builder that keeps the HAL's region says no line at all."""
    if not case.get("expect_root_region"):
        return
    name = case["name"]
    found = PLACED_ROOT.search(printed)
    if not found:
        raise ToolError(f"{name}: the image builder printed no `root region=` "
                        f"line: root's region does not follow its need:\n"
                        f"{printed}")
    base, length = int(found.group(1), 16), int(found.group(2), 16)
    fixed_base, fixed_len = arch["root_region"]
    if base != fixed_base or not 0 < length < fixed_len:
        raise ToolError(f"{name}: root's region is {hex(base)}+{hex(length)}, "
                        f"not shorter than the HAL's {hex(fixed_base)}+"
                        f"{hex(fixed_len)}")
    # The first process begins where root's region ends, or, in a case with
    # `expect_gap` (the radio's guard's gap, `unused = true`), the gap does
    # and the process begins where the gap ends: the gap is no part of root's
    # region, so the radio's guard watches memory nobody writes.
    first_at = base + length
    if case.get("expect_gap"):
        gap = PLACED_POOL.search(printed)
        if not gap or gap.group(1) != "gap" or \
                int(gap.group(2), 16) != first_at or \
                int(gap.group(3), 16) != 0x1000:
            raise ToolError(f"{name}: the pool `gap` does not lie directly "
                            f"after root's region, {hex(first_at)}, with "
                            f"4 KiB:\n{printed}")
        first_at = int(gap.group(2), 16) + int(gap.group(3), 16)
    first = PLACED_PROCESS.search(printed)
    if not first or int(first.group(2), 16) != first_at:
        raise ToolError(f"{name}: the first process does not begin where "
                        f"the memory before it ends, {hex(first_at)}:\n"
                        f"{printed}")


def _build_image_file(packager, profile, arch, case, env, board=False):
    """Build the case's hand-written description, `tests/images/<file>`, its
    `image_file` for this profile, with `sosimage build`, which places every
    process and builds every package itself, or as a board image with
    `sosimage flash`, which links it with the profile's `board_link_args`;
    return the ELF it linked and what the builder printed. A flash board's
    flash image is beside the ELF (`<name>.flash.bin`); the description's
    image is named for the case. A mutant's description is its tree's copy, so
    a package row may edit it (`_case_tree`).

    A build key is stated in one place: a description that states `[keys]`
    for a case that names a key too (`"clock"`, `"flash_key"` or
    `"console"` or `"console_stall"`, which `--emit-flash CASE --clock KEY`,
    `--flash KEY` and `--console KEY` set) is refused, naming both, rather than built at one of them
    (hal/xtensa-esp32s3/ABI.md §14d)."""
    import tomllib

    if case.get("needs_espressif"):
        # The case's package reads Espressif's pinned files through
        # `.espressif`.
        _radio_espressif()
    tree = _case_tree(case)
    if (case.get("suite") or {}).get("programs"):
        _sawlang_prepare(case, tree)
    description = _in_tree(os.path.join(TESTS_DIR, "images",
                                        case["image_file"][arch["name"]]),
                           tree)
    named = [k for k in ("clock", "flash_key", "console", "console_stall",
                         "prof", "hot", "stats")
             if k in case]
    if named:
        with open(description, "rb") as f:
            stated = tomllib.load(f).get("keys")
        if stated:
            raise ToolError(
                f"{description} states the build keys "
                f"{', '.join(sorted(stated))} in [keys], and the case "
                f"{case['name']} names {', '.join(named)} too: a key is "
                "stated in the description or by the case, not both")
    out = os.path.join(arch_dirs(arch)["build"], "images", case["name"])
    # A case that names a harness kernel of its own builds its image with
    # that kernel (`SOSIMAGE_KERNEL`, `kernel_entry` of `sosimage.product`).
    src = case.get("src")
    if src and os.path.realpath(src) != os.path.realpath(
            os.path.join(KERNEL_DIR, "main.saw")):
        env = dict(env, SOSIMAGE_KERNEL=os.path.relpath(src, REPO_ROOT))
    if tree != REPO_ROOT:
        profile = _profile_in_tree(profile, tree, case)
    if arch["name"] == ESP32_ARCH["name"]:
        env = _env_with_ir(env)
    printed = _run_sosimage(packager, [
        "flash" if board else "build", profile, tree, tree,
        description, out], env=env)
    if arch["name"] == ESP32_ARCH["name"]:
        for elf in sorted(glob.glob(os.path.join(out, "*", "*.elf"))):
            _check_xtensa_process_cpu(elf, f"{case['name']}:"
                                           f"{os.path.basename(elf)}")
    elf = os.path.join(out, f"{case['name']}.elf")
    if not os.path.exists(elf):
        # A mutant of a described image is a case of its own, over the
        # description of the case it mutates: the image is named for that.
        with open(description, "rb") as f:
            elf = os.path.join(out, f"{tomllib.load(f)['image']['name']}.elf")
    _check_process_symbols(case, out)
    return elf, printed


def _check_process_symbols(case, out):
    """Hold a described image's processes to the case's
    `process_symbols_absent`, a list of `(process, text)`: the process's ELF
    in the image's build directory `out` has no symbol that contains `text`.
    Code a build input leaves out is shown absent by its symbols."""
    for process, text in case.get("process_symbols_absent", ()):
        found = glob.glob(os.path.join(out, process, "*.elf"))
        if len(found) != 1:
            raise ToolError(f"{case['name']}: expected one ELF of the process "
                            f"{process} in {out}, found {found}")
        nm = _llvm_tool("llvm-nm", _split_sawc_clang())
        names = set()
        for line in _run([nm, found[0]]).stdout.splitlines():
            fields = line.split(None, 2)
            if len(fields) == 3:
                names.add(fields[2])
        has = sorted(name for name in names if text in name)
        if has:
            raise ToolError(f"{case['name']}: the process {process} has "
                            f"symbols containing {text!r}: {', '.join(has)}")


def _process_image(pkg, role, arch):
    """The image `_build_process` made of `pkg` as the process `role`."""
    return os.path.join(pkg, ".build", arch["triple"], f"{role}.sosimg")


# The imports every read-only probe holds, and the only ones but a pure
# module's (`check_pure_module`): the console it prints on, and the HAL by its
# module name, so that every call into the HAL is spelled `hal.NAME` and the
# check below sees it.
READ_ONLY_PROBE_IMPORTS = ["import kcore.{console}", "import hal"]

# A read-only probe's one accessor, as it must be written: a register is a
# struct whose one field is `ReadOnly`, and the only unsafe value the file
# makes is a `Device` view of that struct, read once. Compared after
# comments are dropped and each line's trailing space is trimmed.
READ_ONLY_PROBE_ACCESSOR = (
    "struct Reg {\n"
    "    v: ReadOnly<UInt32>,\n"
    "}",
    "func load(addr: UInt) unsafe -> UInt32 {\n"
    "    UnsafeMemory<Reg, Device>(addr).v.read()\n"
    "}",
)


def check_pure_module(name, directory):
    """Refuse a module a read-only probe imports unless every source file in
    `directory` is plain computation: no `unsafe`, no unsafe type, no
    `extern`, no `asm`, no `@export` and no import, so it reaches no address
    and no code but its own. Comments are not read."""
    files = sorted(f for f in os.listdir(directory) if f.endswith(".saw"))
    if not files:
        raise ToolError(f"{name} ({directory}) holds no source")
    for file in files:
        with open(os.path.join(directory, file)) as f:
            code = "\n".join(line.split("//", 1)[0]
                             for line in f.read().splitlines())
        for word in (r"\bunsafe\b", r"\bUnsafe\w*", r"\bextern\b",
                     r"\basm\b", r"@export\b", r"\bimport\b"):
            found = re.search(word, code)
            if found:
                raise ToolError(f"{name}'s {file} is imported by a read-only "
                                f"probe and names `{found.group(0)}`")


def check_read_only_probe(path, pure_modules):
    """Refuse a read-only probe's source if it takes one of the direct routes
    to a store to a peripheral: a store through its view, a second view, an
    unsafe type named outside the accessor, a call into the HAL other than the
    one that halts, a call through `kcore.`, an import beyond
    `READ_ONLY_PROBE_IMPORTS` and the modules `pure_modules` names (name to
    directory, each held to `check_pure_module`), `extern` or `asm`. The
    accessor is held to its text (`READ_ONLY_PROBE_ACCESSOR`). Comments are
    not read.

    This guards against an honest mistake; it does not show that the file
    can store nothing, since a raw pointer from a safe name (an allocator's,
    say) and an index reach any address. What holds that for an image is the
    compiler's refusal of a store through the one `ReadOnly` view, and a trace
    of the built image's device writes under the emulator before it is
    flashed."""
    with open(path) as f:
        code = [line.split("//", 1)[0] for line in f.read().splitlines()]
    name = os.path.basename(path)
    imports = [line.strip() for line in code
               if re.match(r"\s*(public\s+)?import\b", line)]
    # A pure module's import may select names, over as many lines as it
    # takes; its first line is the one read here.
    imported = [m.group(1) for m in
                (re.fullmatch(r"import (\w+)(\.\{.*)?", line)
                 for line in imports[len(READ_ONLY_PROBE_IMPORTS):])
                if m]
    if (imports[:len(READ_ONLY_PROBE_IMPORTS)] != READ_ONLY_PROBE_IMPORTS or
            len(imported) != len(imports) - len(READ_ONLY_PROBE_IMPORTS) or
            any(module not in pure_modules for module in imported)):
        raise ToolError(f"{name} is a read-only probe; its imports must be "
                        f"exactly {READ_ONLY_PROBE_IMPORTS}, then any of "
                        f"{sorted(pure_modules)}, and they are {imports}")
    for module in imported:
        check_pure_module(module, pure_modules[module])
    code = "\n".join(line.rstrip() for line in code)
    rest = code
    for part in READ_ONLY_PROBE_ACCESSOR:
        if rest.count(part) != 1:
            raise ToolError(f"{name} is a read-only probe and must hold its "
                            f"accessor exactly as written:\n{part}")
        rest = rest.replace(part, "", 1)
    for word in (r"\bUnsafe\w*", r"\bReadOnly\b", r"\bReg\b", r"\.ptr\("):
        found = re.search(word, rest)
        if found:
            raise ToolError(f"{name} is a read-only probe and names "
                            f"`{found.group(0)}` outside its accessor")
    for word in ("extern", "asm"):
        if re.search(rf"\b{word}\b", code):
            raise ToolError(f"{name} is a read-only probe and names `{word}`")
    if re.search(r"\bkcore\.\w+\s*\(", code):
        raise ToolError(f"{name} is a read-only probe and calls into the "
                        "kernel through `kcore.`")
    unsafe = sorted(set(re.findall(r"\bUnsafe\w*", code)))
    if unsafe != ["UnsafeMemory"]:
        raise ToolError(f"{name} is a read-only probe; the only unsafe type "
                        f"it may name is UnsafeMemory, and it names {unsafe}")
    views = len(re.findall(r"\bUnsafeMemory\b", code))
    if views != 1:
        raise ToolError(f"{name} is a read-only probe and holds {views} "
                        "UnsafeMemory views; it may hold exactly one, the "
                        "ReadOnly view its `load` reads through")
    if "ReadOnly<UInt32>" not in code:
        raise ToolError(f"{name} is a read-only probe: its one view must "
                        "be a ReadOnly<UInt32> field")
    if re.search(r"\.write\(", code):
        raise ToolError(f"{name} is a read-only probe and names `.write(`")
    calls = sorted(set(re.findall(r"\bhal\.(\w+)", code)))
    if calls != ["exit_pass"]:
        raise ToolError(f"{name} is a read-only probe; the only HAL entry it "
                        f"may call is exit_pass, and it calls {calls}")


# The S3 kernel's two SRAM ranges, `esp32s3.ld`'s MEMORY: IRAM, where the
# vectors and the memory-SPI command layer run, and DRAM, the kernel's
# `.data` and `.bss`. Nothing in either is fetched through the flash cache.
S3_IRAM = (0x40378000, 0x40378000 + 16 * 1024)
S3_DRAM = (0x3FC8C000, 0x3FC8C000 + 144 * 1024)

# The sections the memory-SPI command layer may have: its code and literal
# pool in IRAM, its data in DRAM (`esp32s3.ld` places each by name).
IRAM_CHECK_SECTIONS = (".text.iram", ".literal.iram", ".data", ".bss")


def _elf32_sections(data):
    """An ELF32's sections: (name, type, flags, offset, size, link, entsize)."""
    shoff, = struct.unpack_from("<I", data, 32)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 46)
    raw = [struct.unpack_from("<10I", data, shoff + shentsize * i)
           for i in range(shnum)]
    names = raw[shstrndx][4]

    def name(off):
        return data[names + off:data.index(b"\0", names + off)].decode()
    return [(name(s[0]), s[1], s[2], s[4], s[5], s[6], s[9]) for s in raw]


def _elf32_symbols(data, sections):
    """An ELF32's symbols: (name, value, type, section index)."""
    out = []
    for _name, kind, _flags, offset, size, link, entsize in sections:
        if kind != 2:                           # SHT_SYMTAB
            continue
        strtab = sections[link][3]
        for at in range(offset, offset + size, entsize):
            st_name, value, _size, info, _other, shndx = struct.unpack_from(
                "<IIIBBH", data, at)
            name = data[strtab + st_name:data.index(b"\0", strtab + st_name)]
            out.append((name.decode(), value, info & 15, shndx))
    return out


def _elf32_functions(data):
    """An ELF32's sized function symbols: (name, start, end)."""
    out = []
    sections = _elf32_sections(data)
    for _name, kind, _flags, offset, size, link, entsize in sections:
        if kind != 2:                           # SHT_SYMTAB
            continue
        strtab = sections[link][3]
        for at in range(offset, offset + size, entsize):
            st_name, value, length, info, _other, _shndx = \
                struct.unpack_from("<IIIBBH", data, at)
            if info & 15 == 2 and length:
                name = data[strtab + st_name:data.index(b"\0",
                                                        strtab + st_name)]
                out.append((name.decode(), value, value + length))
    return out


def _elf32_function_range(path, name):
    """The (start, end) of the sized function symbol `name` in the ELF32 at
    `path`."""
    with open(path, "rb") as f:
        data = f.read()
    for found, start, end in _elf32_functions(data):
        if found == name:
            return start, end
    raise ToolError(f"{path} has no sized function symbol {name}")


def _elf32_symbol_names(path):
    """Every symbol name in the ELF32 at `path`."""
    with open(path, "rb") as f:
        data = f.read()
    sections = _elf32_sections(data)
    return {name for name, *_rest in _elf32_symbols(data, sections)}


def _elf32_symbol_sizes(path):
    """Every symbol of the ELF32 at `path` that has a size, as (name, size)."""
    with open(path, "rb") as f:
        data = f.read()
    out = []
    sections = _elf32_sections(data)
    for _name, kind, _flags, offset, size, link, entsize in sections:
        if kind != 2:                           # SHT_SYMTAB
            continue
        strtab = sections[link][3]
        for at in range(offset, offset + size, entsize):
            st_name, _value, length, _info, _other, _shndx = \
                struct.unpack_from("<IIIBBH", data, at)
            name = data[strtab + st_name:data.index(b"\0", strtab + st_name)]
            out.append((name.decode(), length))
    return out


def _check_case_symbols(case, elf):
    """Hold a case's linked kernel `elf` to its symbol claims: a name that
    contains each `symbols_present` text, and none that contains a
    `symbols_absent` text. A build the claim fails is the case's build
    error."""
    names = _elf32_symbol_names(elf)
    for text in case.get("symbols_present", ()):
        if not any(text in name for name in names):
            raise ToolError(f"{case['name']}: the kernel has no symbol "
                            f"containing {text!r}")
    for text in case.get("symbols_absent", ()):
        found = sorted(name for name in names if text in name)
        if found:
            raise ToolError(f"{case['name']}: the kernel has symbols "
                            f"containing {text!r}: {', '.join(found)}")
    sizes = _elf32_symbol_sizes(elf) if case.get("symbol_size_at_most") else ()
    for text, most in case.get("symbol_size_at_most", ()):
        found = [(name, size) for name, size in sizes if text in name]
        if not found:
            raise ToolError(f"{case['name']}: the kernel has no symbol "
                            f"containing {text!r} to hold to {most} bytes")
        for name, size in found:
            if size > most:
                raise ToolError(f"{case['name']}: the kernel's {name} is "
                                f"{size} bytes, more than the {most} the "
                                "case allows")


# Where a spin's call tree is not followed: the failure path, which ends the
# process, so that no sampler line comes from it.
SAMPLER_STOP = "__saw_fail"


def _xtensa_calls(read, start, end, functions):
    """The addresses among `functions` that the Xtensa code at `start`..`end`
    calls or jumps to: by `call0`, by a `j` out of the function, or by a
    literal that holds the address (`l32r`), which is how compiled code reaches
    a function in flash. `read(at, n)` answers `n` bytes of the image."""
    out, at = set(), start
    while at < end:
        first = read(at, 1)[0]
        if first & 15 >= 8:                     # a two-byte instruction
            at += 2
            continue
        word = int.from_bytes(read(at, 3), "little")
        target = None
        if first & 15 == 1:                     # l32r: words below here
            literal = (at + 3 & ~3) + ((word >> 8) - 0x10000 << 2)
            target = int.from_bytes(read(literal, 4), "little")
        elif first & 0x3F in (5, 6):            # call0, j: a signed 18 bits
            offset = (word >> 6) - (word >> 23 << 18)
            target = ((at & ~3) + 4 + (offset << 2) if first & 0x3F == 5
                      else at + 4 + offset)
        if target in functions and target != start:
            out.add(target)
        at += 3
    return out


def _call_tree(read, functions, name, calls=_xtensa_calls):
    """The names of the function `name` and of all it reaches, short of
    `SAMPLER_STOP`. `functions` maps a start to its (name, end)."""
    todo = [at for at, (known, _end) in functions.items() if known == name]
    found = {}
    while todo:
        at = todo.pop()
        known, end = functions[at]
        if at in found or known == SAMPLER_STOP:
            continue
        found[at] = known
        todo += calls(read, at, end, functions)
    return found


def _check_call_tree(calls=_xtensa_calls):
    """Hold `_call_tree` to code of a few instructions that reaches a function
    by each of the three ways, after an instruction of each length, and one
    more behind the stop."""
    image = {0x1000: "00200000",                # the literal: `by_literal`
             0x1010: "0c00" "81fbff" "c00800" "450200" "0df0",
             0x1040: "060700" "c50300",         # j `by_jump`; call0 the stop
             0x1060: "0df0",
             0x1080: "450700",                  # call0 `behind`
             0x10A0: "0df0",
             0x2000: "0df0"}
    functions = {0x1010: ("spin", 0x101D), 0x1040: ("by_call", 0x1046),
                 0x1060: ("by_jump", 0x1062), 0x1080: (SAMPLER_STOP, 0x1083),
                 0x10A0: ("behind", 0x10A2), 0x2000: ("by_literal", 0x2002)}

    def read(at, n):
        for base, text in image.items():
            code = bytes.fromhex(text)
            if base <= at and at + n <= base + len(code):
                return code[at - base:at - base + n]
        return bytes(n)
    found = sorted(_call_tree(read, functions, "spin", calls).values())
    want = ["by_call", "by_jump", "by_literal", "spin"]
    if found != want:
        raise ToolError(f"the call tree of the check's code is {found}, "
                        f"not {want}")


def _check_call_tree_red():
    """`_check_call_tree`'s red cases: a reader of the code that takes no
    literal for a call, and one that takes every instruction for three
    bytes."""
    def no_literal(read, start, end, functions):
        return {at for at in _xtensa_calls(read, start, end, functions)
                if at != 0x2000}

    def all_three(read, start, end, functions):
        def long(at, n):
            code = read(at, n)
            return bytes([code[0] & 0xF7]) + code[1:] if n == 1 else code
        return _xtensa_calls(long, start, end, functions)
    for broken in (no_literal, all_three):
        try:
            _check_call_tree(broken)
        except ToolError:
            continue
        raise ToolError(f"_check_call_tree passed {broken.__name__}")


def _sampler_pc_range(case, elf):
    """The address ranges of the function a `sampler_pc_in` case spins in and
    of every function it reaches, read from the ELF of the package it names,
    which the image builder wrote beside the image's own. The spin makes calls
    between its bursts, and a tick that came due in one is taken at the first
    instruction after it, so the spin's whole call tree is where a line's `pc`
    may lie. The case names one function that the tree must hold, the deepest
    of its calls, so that a tree read short is the build's error."""
    package, function, deepest = case["sampler_pc_in"]
    found = glob.glob(os.path.join(os.path.dirname(elf), "*", f"{package}.elf"))
    if len(found) != 1:
        raise ToolError(f"{case['name']}: expected one {package}.elf beside "
                        f"{elf}, found {found}")
    with open(found[0], "rb") as f:
        data = f.read()
    phoff, = struct.unpack_from("<I", data, 28)
    phentsize, phnum = struct.unpack_from("<HH", data, 42)
    segments = [struct.unpack_from("<5I", data, phoff + phentsize * i)
                for i in range(phnum)]

    def read(at, n):
        for kind, offset, vaddr, _paddr, filesz in segments:
            if kind == 1 and vaddr <= at and at + n <= vaddr + filesz:
                return data[offset + at - vaddr:offset + at - vaddr + n]
        return bytes(n)
    functions = {low: (name, high)
                 for name, low, high in _elf32_functions(data)}
    tree = _call_tree(read, functions, function)
    for name in (function, deepest):
        if name not in tree.values():
            raise ToolError(f"{case['name']}: the calls of {function} in "
                            f"{found[0]} do not reach {name}: "
                            f"{sorted(tree.values())}")
    return [(low, functions[low][1]) for low in sorted(tree)]


def _elf_function_range(path, name):
    """The (start, end) of the sized function symbol `name` in the ELF at
    `path`, of either width."""
    with open(path, "rb") as f:
        data = f.read()
    if data[4] == 1:
        return _elf32_function_range(path, name)
    shoff, = struct.unpack_from("<Q", data, 40)
    shentsize, shnum = struct.unpack_from("<HH", data, 58)
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + shentsize * i)
                for i in range(shnum)]
    for _n, kind, _flags, _addr, offset, size, link, _info, _al, entsize \
            in sections:
        if kind != 2:                           # SHT_SYMTAB
            continue
        strtab = sections[link][4]
        for at in range(offset, offset + size, entsize):
            st_name, info, _other, _shndx, value, length = \
                struct.unpack_from("<IBBHQQ", data, at)
            found = data[strtab + st_name:data.index(b"\0", strtab + st_name)]
            if found.decode() == name and info & 15 == 2 and length:
                return value, value + length
    raise ToolError(f"{path} has no sized function symbol {name}")


def _fault_pc_range(case, arch):
    """The address range of the function a `fault_pc_in` case calls through
    null from, read from the ELF of the package it names (`(package,
    function, field)`), which the process build left under the package."""
    package, function, _field = case["fault_pc_in"]
    found = []
    for pkg, role in _case_processes(case):
        if os.path.basename(pkg) == package:
            found += glob.glob(os.path.join(pkg, ".build", arch["triple"],
                                            role, "*.elf"))
    if len(found) != 1:
        raise ToolError(f"{case['name']}: expected one ELF of {package}, "
                        f"found {found}")
    return _elf_function_range(found[0], function)


_FAULT_LINE = re.compile(
    r"SOS: fault \S+ cause=0x[0-9a-f]+ epc=0x([0-9a-f]+) tval=0x[0-9a-f]+"
    r" ra=0x([0-9a-f]+) sp=0x([0-9a-f]+)(?: caller=0x([0-9a-f]+))?\n")


def _mutate_fault_line(out, how):
    """A transcript with its fault line damaged the way `how` says, for the
    cases that hold the checks above to a fault line that is wrong."""
    if how == "no_ra":
        return re.sub(r" ra=0x[0-9a-f]+ sp=0x[0-9a-f]+", "", out)
    if how == "no_caller":
        return re.sub(r" caller=0x[0-9a-f]+", "", out)
    if how == "caller_top":
        # The call-increment bits of the PC's region, flipped.
        return re.sub(r" caller=0x([0-9a-f]+)",
                      lambda m: f" caller={int(m.group(1), 16) ^ 0x80000000:#010x}",
                      out)
    raise ToolError(f"unknown transcript mutant {how!r}")


_SAMPLER_LINE = re.compile(r"SOS: sampler thread=\d+ process=\d+ level=\d+ "
                           r"pc=0x([0-9a-f]+) ")


def check_iram(obj, elf=None):
    """Refuse the memory-SPI command layer, `obj` (`mspi.c`'s object), if
    any of it can be fetched through the flash cache while SPI1 holds the
    gate or a command is under way (ABI.md §16d, §18b). Every finding is
    named, one per line, when the object
      * has an allocated section of non-zero size outside
        `IRAM_CHECK_SECTIONS` (a `.rodata` table, a switch's jump table, a
        string, a function that lost its section);
      * references a symbol it does not define (a compiler helper, `memset`,
        any kernel function);
      * or, in the linked image `elf`, defines a symbol that lies outside
        `S3_IRAM` and `S3_DRAM`.
    An image that does not link the layer has none of its symbols, and so
    no third kind of finding."""
    with open(obj, "rb") as f:
        data = f.read()
    sections = _elf32_sections(data)
    symbols = _elf32_symbols(data, sections)
    findings = []
    for name, _kind, flags, _offset, size, _link, _entsize in sections:
        if flags & 2 and size and not name.startswith(IRAM_CHECK_SECTIONS):
            findings.append(f"{os.path.basename(obj)}: section {name} "
                            f"({size} bytes) is not IRAM code or DRAM data")
    for name, _value, _kind, shndx in symbols:
        if name and shndx == 0:
            findings.append(f"{os.path.basename(obj)}: references {name}, "
                            "which it does not define")
    if elf is not None:
        defined = {name for name, _value, kind, shndx in symbols
                   if name and shndx != 0 and kind in (1, 2)}
        with open(elf, "rb") as f:
            linked = f.read()
        for name, value, kind, _shndx in _elf32_symbols(
                linked, _elf32_sections(linked)):
            if name in defined and kind in (1, 2) and not (
                    S3_IRAM[0] <= value < S3_IRAM[1]
                    or S3_DRAM[0] <= value < S3_DRAM[1]):
                findings.append(f"{os.path.basename(elf)}: {name} is at "
                                f"{value:#010x}, outside IRAM and DRAM")
    if findings:
        raise ToolError("the memory-SPI command layer can be fetched from "
                        "flash:\n" + "\n".join(findings))


# What `clock.c`'s object may refer to without being fetched through the
# flash cache: the windowed-call stub, which is IRAM.
E32_CLOCK_EXTERNAL = ("sos_windowed_call",)


def check_esp32_clock_iram(obj, elf=None):
    """Refuse the ESP32's PLL switch, `obj` (`hal/xtensa-esp32/kernel/clock.c`'s
    object), if any of it can be fetched through the flash cache while APB
    changes under the flash (ABI.md section 1c). Every finding is named, one
    per line, when the object
      * has an allocated section of non-zero size outside
        `IRAM_CHECK_SECTIONS` (a `.rodata` table, a switch's jump table, a
        string, a function that lost its section);
      * references a symbol outside `E32_CLOCK_EXTERNAL` that it does not
        define (a compiler helper, `memset`, any kernel function);
      * or, in the linked image `elf`, a symbol the object defines, or one of
        `E32_CLOCK_EXTERNAL` that the image defines, lies outside the IRAM
        the stub copies from the esptool image.
    An image that does not link the switch has none of its symbols, and so no
    third kind of finding."""
    with open(obj, "rb") as f:
        data = f.read()
    sections = _elf32_sections(data)
    symbols = _elf32_symbols(data, sections)
    findings = []
    for name, _kind, flags, _offset, size, _link, _entsize in sections:
        if flags & 2 and size and not name.startswith(IRAM_CHECK_SECTIONS):
            findings.append(f"{os.path.basename(obj)}: section {name} "
                            f"({size} bytes) is not IRAM code")
    for name, _value, _kind, shndx in symbols:
        if name and shndx == 0 and name not in E32_CLOCK_EXTERNAL:
            findings.append(f"{os.path.basename(obj)}: references {name}, "
                            "which it does not define")
    if elf is not None:
        defined = {name for name, _value, kind, shndx in symbols
                   if name and shndx != 0 and kind in (1, 2)}
        defined.update(E32_CLOCK_EXTERNAL)
        with open(elf, "rb") as f:
            linked = f.read()
        for name, value, kind, _shndx in _elf32_symbols(
                linked, _elf32_sections(linked)):
            if name in defined and kind in (1, 2) and not (
                    ESP32_IRAM_BASE <= value < ESP32_IRAM_LIMIT):
                findings.append(f"{os.path.basename(elf)}: {name} is at "
                                f"{value:#010x}, outside IRAM")
    if findings:
        raise ToolError("the PLL switch can be fetched from flash:\n"
                        + "\n".join(findings))


# The registers that set the S3's system clock and its memory-SPI core clock,
# and so the PSRAM's bus (ABI.md §16b, §17): SYSTEM_SYSCLK_CONF,
# SYSTEM_CPU_PER_CONF and SPI_MEM_CORE_CLK_SEL, by address and by every name
# the S3's sources give them.
CLOCK_REGISTER_ADDRESSES = (0x600C0060, 0x600C0010, 0x600030EC)
CLOCK_REGISTER_NAME = re.compile(
    r"\b(?:SYSTEM_|SPI0_|SPI_MEM_)?(?:SYSCLK_CONF|CPU_PER_CONF|CORE_CLK_SEL)"
    r"(?:_REG)?\b")
# The HAL directories whose sources are held to them, and the files of
# `clock_init`, which may name them freely: each clock key's module, and
# `boot.S`, whose BBPLL bring-up the PLL keys call.
CLOCK_REGISTER_DIRS = ("hal/xtensa-esp32s3", "hal/xtensa-esp32s3-r8",
                       "hal/xtensa-common")
CLOCK_INIT_FILES = re.compile(r"^hal/xtensa-esp32s3/(?:keys/clock-[^/]+/"
                              r"lib\.saw|kernel/boot\.S)$")
# The PSRAM's command layer, which reads them (S0.3) and writes none.
CLOCK_REGISTER_READER = "hal/xtensa-esp32s3/kernel/mspi.c"


def _code_of(text):
    """`text` with its comments and its string and character literals blanked
    to spaces, newlines kept: what a C, Saw or assembly source says in code."""
    literal = (r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\""
               r"|'(?:\\.|[^'\\\n])'")
    return re.sub(literal, lambda m: re.sub(r"[^\n]", " ", m.group(0)), text,
                  flags=re.S)


# A hex literal as C, Saw and assembly write one: digits and underscores, and
# C's integer suffixes.
_HEX_LITERAL = re.compile(r"\b0[xX]([0-9a-fA-F_]+)[uUlL]*\b")


def _clock_register_uses(code):
    """Each place `code` names a clock register: a hex literal whose value is
    one of `CLOCK_REGISTER_ADDRESSES`, or a `CLOCK_REGISTER_NAME`; as (start,
    the name or the address)."""
    uses = []
    for m in _HEX_LITERAL.finditer(code):
        value = int(m.group(1).replace("_", ""), 16)
        if value in CLOCK_REGISTER_ADDRESSES:
            uses.append((m.start(), f"{value:#010x}"))
    for m in CLOCK_REGISTER_NAME.finditer(code):
        uses.append((m.start(), m.group(0)))
    return sorted(uses)


def _reader_allows(code):
    """The places in the command layer's `code` where it may name a clock
    register: the name a `#define` defines and the address it is defined as,
    `#define NAME 0x...`; and the address argument of a read,
    `rd(STEP_..., NAME)`, use by use."""
    allowed = set()
    for m in re.finditer(r"^[ \t]*#define[ \t]+(\w+)[ \t]+(0[xX][0-9a-fA-F_]+"
                         r"[uUlL]*)[ \t]*$", code, re.M):
        if CLOCK_REGISTER_NAME.fullmatch(m.group(1)):
            allowed.update((m.start(1), m.start(2)))
    for m in re.finditer(r"\brd\(\s*STEP_\w+\s*,\s*(\w+)\s*\)", code):
        allowed.add(m.start(1))
    return allowed


def check_clock_registers(overrides=None):
    """Refuse, naming each finding, a source of the S3 HALs (C, Saw, assembly
    or a link script under `CLOCK_REGISTER_DIRS`) that names a clock register
    in code, comments and string literals aside, unless it is one of
    `clock_init`'s files (`CLOCK_INIT_FILES`) or the command layer naming one
    in a place `_reader_allows`: its `#define`, and each read of it; and a
    `kmain` that does not call `hal.clock_init()` and then
    `hal.memory_init()`. Any clock change is `clock_init`'s and comes first,
    and nothing after `memory_init` moves the clock the PSRAM was brought up
    for (ABI.md §17, spec §5b).

    It reads text, so it finds a register named by a hex literal of its
    address in any case and with underscores or C's suffixes, or by a name
    of `CLOCK_REGISTER_NAME`'s. It does not find one reached another way: a
    base plus an offset, a decimal or a computed address, another name, or a
    pointer handed in from elsewhere; review is what holds those.
    `overrides` maps a path from the tree's top to the text to read in its
    place."""
    overrides = overrides or {}

    def text_of(rel):
        if rel in overrides:
            return overrides[rel]
        with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as f:
            return f.read()

    findings = []
    for top in CLOCK_REGISTER_DIRS:
        for folder, _dirs, files in os.walk(os.path.join(REPO_ROOT, top)):
            for file in sorted(files):
                if not file.endswith((".saw", ".c", ".h", ".S", ".ld")):
                    continue
                rel = os.path.relpath(os.path.join(folder, file), REPO_ROOT)
                if ".build" in rel.split(os.sep) or CLOCK_INIT_FILES.match(rel):
                    continue
                code = _code_of(text_of(rel))
                allowed = (_reader_allows(code)
                           if rel == CLOCK_REGISTER_READER else set())
                for at, what in _clock_register_uses(code):
                    if at in allowed:
                        continue
                    line = code.count("\n", 0, at) + 1
                    findings.append(f"{os.path.basename(rel)}: {what} named "
                                    f"at line {line} of {rel}, which is not "
                                    "clock_init's")
    main = _code_of(text_of("kernel/main.saw"))
    clock = main.find("hal.clock_init()")
    memory = main.find("hal.memory_init()")
    if clock < 0 or memory < 0 or memory < clock:
        findings.append("kernel/main.saw calls hal.memory_init() before "
                        "hal.clock_init(), or not both")
    if findings:
        raise ToolError("a clock register outside clock_init:\n"
                        + "\n".join(findings))


# The fault record `mspi.c` defines in its fault build. Only the fault
# harnesses' emulator images may hold it, the PSRAM bring-up's, the flash
# read's and the flash switch's: a board image, or any other kernel, is
# refused.
PSRAM_FAULT_SYMBOL = "sos_psram_fault"
PSRAM_FAULT_HARNESSES = (
    os.path.join(TESTS_DIR, "xtensa", "psram_fault.saw"),
    os.path.join(TESTS_DIR, "xtensa", "flash_fault.saw"),
    os.path.join(TESTS_DIR, "xtensa", "flash_switch.saw"),
    os.path.join(TESTS_DIR, "xtensa", "flash_key_halt.saw"),
)


def check_psram_fault(name, symbols, src, board):
    """Refuse an image that defines `mspi.c`'s fault record unless it is a
    fault harness's emulator image."""
    if PSRAM_FAULT_SYMBOL not in symbols:
        return
    if board:
        raise ToolError(f"{name}: a board image defines {PSRAM_FAULT_SYMBOL}, "
                        "the command layer's fault record, which only a "
                        "harness image for the emulator may hold")
    if os.path.abspath(src) not in PSRAM_FAULT_HARNESSES:
        raise ToolError(f"{name}: {os.path.relpath(src, REPO_ROOT)} is not a "
                        f"fault harness of the command layer and defines "
                        f"{PSRAM_FAULT_SYMBOL}, its fault record")


# The mask ROM's routines that send the flash chip anything but a read: that
# write its status registers or its array, set or clear its write-enable
# latch, protect it, wake it, resume it, change its mode (quad, octal,
# continuous read, a reset), or send a command they are given, which may be
# any of those (ABI.md §18b). They are every such routine of
# `esp32s3.rom.ld`'s flash groups (opi_flash, spiflash_legacy, hal_soc,
# spi_flash_chips, memspi_host, esp_flash), the attaches, whose read-mode
# setting may call `Disable_QMode`, and three the table does not export that
# those call. `Enable_QMode` and `Disable_QMode` write QE themselves, and
# `esp_rom_spiflash_config_readmode` calls them; `SPILock` sets the
# block-protect bits. The check looks for addresses, so a routine is listed
# even when every routine it calls is. Each is (name, its jump-table entry
# in ESP-IDF v5.4.1's `components/esp_rom/esp32s3/ld/esp32s3.rom.ld` or
# None, its body's address in the ROM's ELF, `esp32s3_rev0_rom.elf`). A
# kernel image that holds either address of any of them as a word is
# refused (`check_rom_flash_references`).
ROM_FLASH_WRITERS = (
    ("esp_rom_spi_cmd_config", 0x4000087C, 0x4004DD9C),
    ("esp_rom_spi_cmd_start", 0x40000888, 0x4004E0D0),
    ("esp_rom_opiflash_mode_reset", 0x400008AC, 0x4004D628),
    ("esp_rom_opiflash_exec_cmd", 0x400008B8, 0x4004E058),
    ("esp_rom_opiflash_soft_reset", 0x400008C4, 0x4004D5B4),
    ("esp_rom_opiflash_wren", 0x400008F4, 0x4004D85C),
    ("esp_rom_opiflash_erase_sector", 0x40000900, 0x4004D8C0),
    ("esp_rom_opiflash_erase_block_64k", 0x4000090C, 0x4004D910),
    ("esp_rom_opiflash_erase_area", 0x40000918, 0x4004D960),
    ("esp_rom_opiflash_write", 0x40000930, 0x4004DB58),
    ("esp_rom_opiflash_exit_continuous_read_mode", 0x40000948, 0x4004D52C),
    ("esp_rom_opiflash_legacy_driver_init", 0x40000954, 0x4004D65C),
    ("esp_rom_spiflash_write_encrypted", 0x4000096C, 0x4004C520),
    ("esp_rom_spiflash_write_encrypted_dest", 0x40000978, 0x4004C3DC),
    ("esp_rom_spiflash_erase_chip", 0x4000099C, 0x4004A9F0),
    ("_esp_rom_spiflash_erase_sector", 0x400009A8, 0x4004AA80),
    ("_esp_rom_spiflash_erase_block", 0x400009B4, 0x4004AA10),
    ("_esp_rom_spiflash_write", 0x400009C0, 0x4004AAF0),
    ("_esp_rom_spiflash_unlock", 0x400009D8, 0x4004A76C),
    ("_SPIEraseArea", 0x400009E4, 0x4004ADD8),
    ("_SPI_write_enable", 0x400009F0, 0x40049F14),
    ("esp_rom_spiflash_erase_sector", 0x400009FC, 0x4004AAD4),
    ("esp_rom_spiflash_erase_block", 0x40000A08, 0x4004AA64),
    ("esp_rom_spiflash_write", 0x40000A14, 0x4004ABBC),
    ("esp_rom_spiflash_unlock", 0x40000A2C, 0x4004A7B8),
    ("SPIEraseArea", 0x40000A38, 0x4004AE7C),
    ("SPI_write_enable", 0x40000A44, 0x40049F60),
    ("esp_rom_spiflash_read_user_cmd", 0x40000A5C, 0x400499B4),
    ("esp_rom_spi_flash_send_resume", 0x40000A80, 0x4004AF28),
    ("esp_rom_spiflash_config_readmode", 0x40000AA4, 0x4004A820),
    ("esp_rom_spiflash_write_status", 0x40000AC8, 0x40049C40),
    ("spi_flash_attach", 0x40000AEC, 0x4004A928),
    ("spi_flash_unlock", 0x40000B40, 0x4004CD5C),
    ("spi_flash_erase_range", 0x40000B4C, 0x4004CDF4),
    ("spi_flash_erase_sector", 0x40000B58, 0x4004CEF8),
    ("spi_flash_write", 0x40000B64, 0x4004CF10),
    ("spi_flash_write_encrypted", 0x40000B7C, 0x4004D2D4),
    ("SPILock", 0x40000C78, 0x4004A7D4),
    ("SPI_Common_Command", 0x40000C90, 0x40049C9C),
    ("SPI_WakeUp", 0x40000C9C, 0x40049B10),
    ("SPI_block_erase", 0x40000CA8, 0x40049BE0),
    ("SPI_chip_erase", 0x40000CB4, 0x40049B60),
    ("SPI_page_program", 0x40000CCC, 0x40049F84),
    ("SPI_sector_erase", 0x40000CE4, 0x40049B98),
    ("Disable_QMode", 0x40000D20, 0x4004A128),
    ("Enable_QMode", 0x40000D2C, 0x4004A0D4),
    ("spi_flash_hal_common_command", 0x40000D5C, 0x40046EE8),
    ("spi_flash_hal_erase_chip", 0x40000D74, 0x4004707C),
    ("spi_flash_hal_erase_sector", 0x40000D80, 0x400470A8),
    ("spi_flash_hal_erase_block", 0x40000D8C, 0x40047100),
    ("spi_flash_hal_program_page", 0x40000D98, 0x4004714C),
    ("spi_flash_hal_set_write_protect", 0x40000DA4, 0x400471C0),
    ("spi_flash_chip_generic_write", 0x40000EE8, 0x4004BEFC),
    ("spi_flash_chip_generic_write_encrypted", 0x40000EF4, 0x4004BF98),
    ("spi_flash_chip_generic_set_write_protect", 0x40000F00, 0x4004BFA0),
    ("spi_flash_common_write_status_16b_wrsr", 0x40000F0C, 0x4004BC3C),
    ("spi_flash_chip_generic_reset", 0x40000F18, 0x4004BCBC),
    ("spi_flash_chip_generic_erase_chip", 0x40000F24, 0x4004BD48),
    ("spi_flash_chip_generic_erase_sector", 0x40000F30, 0x4004BDB4),
    ("spi_flash_chip_generic_erase_block", 0x40000F3C, 0x4004BE24),
    ("spi_flash_chip_generic_page_program", 0x40000F48, 0x4004BE94),
    ("spi_flash_common_write_status_8b_wrsr", 0x40000FD8, 0x4004C2BC),
    ("spi_flash_common_write_status_8b_wrsr2", 0x40000FE4, 0x4004C2D0),
    ("spi_flash_common_set_io_mode", 0x40000FF0, 0x4004C2E4),
    ("spi_flash_chip_generic_set_io_mode", 0x40000FFC, 0x4004C36C),
    ("spi_flash_chip_gd_set_io_mode", 0x40001020, 0x4004BBB4),
    ("memspi_host_erase_chip", 0x40001050, 0x40049398),
    ("memspi_host_erase_sector", 0x4000105C, 0x400493B8),
    ("memspi_host_erase_block", 0x40001068, 0x400493E0),
    ("memspi_host_program_page", 0x40001074, 0x40049408),
    ("memspi_host_set_write_protect", 0x4000108C, 0x40049460),
    ("esp_flash_erase_chip", 0x400010E0, 0x4004B248),
    # Its body's symbol is `esp_flash_erase_region`.
    ("rom_esp_flash_erase_region", 0x400010EC, 0x4004B2E4),
    ("esp_flash_set_chip_write_protect", 0x40001104, 0x4004B510),
    ("esp_flash_set_protected_region", 0x40001128, 0x4004B634),
    ("esp_flash_write", 0x40001140, 0x4004B7D4),
    ("esp_flash_write_encrypted", 0x4000114C, 0x4004B8FC),
    ("esp_flash_set_io_mode", 0x40001170, 0x4004B9A8),
    ("spi_flash_boot_attach", 0x4000117C, 0x4004A8CC),
    ("esp_rom_spiflash_write_disable", 0x400011D0, 0x40049AF8),
    # Routines with no jump-table entry, which the ones above call.
    ("opi_flash_erase_internal", None, 0x4004D874),
    ("opi_flash_page_program_internal", None, 0x4004DA7C),
    ("spi_flash_common_write_qe_sr", None, 0x4004BC0C),
)

# The kernel's own sections of a linked S3 image (`esp32s3.ld`): its entry,
# IRAM code, flash code, `.data` and read-only data. Root's and each child's
# images are a process's, not the kernel's.
ROM_REFERENCE_SECTIONS = (".entry", ".iram", ".text", ".data", ".drom")


def check_rom_flash_references(name, elf):
    """Refuse a linked S3 image whose kernel holds, as an aligned word in one
    of `ROM_REFERENCE_SECTIONS`, the jump-table entry or the body's address
    of any routine of `ROM_FLASH_WRITERS`: a call of one, through the
    windowed-call stub or otherwise, loads its address from such a word,
    since no instruction of this core carries a 32-bit immediate. Every
    finding is named, one per line."""
    with open(elf, "rb") as f:
        data = f.read()
    named = {}
    for routine, entry, body in ROM_FLASH_WRITERS:
        if entry is not None:
            named[entry] = f"{routine}'s jump-table entry {entry:#010x}"
        named[body] = f"{routine} at {body:#010x}"
    findings = []
    for sec, kind, _flags, offset, size, _link, _entsize in \
            _elf32_sections(data):
        if sec not in ROM_REFERENCE_SECTIONS or kind != 1:   # SHT_PROGBITS
            continue
        for at in range(0, size - size % 4, 4):
            word, = struct.unpack_from("<I", data, offset + at)
            if word in named:
                findings.append(f"{sec} holds {named[word]} (at +{at:#x})")
    if findings:
        raise ToolError(f"{name}: the kernel refers to a ROM routine that can "
                        "write the flash:\n" + "\n".join(findings))


# What the S3 part's in-package PSRAM is (ABI.md §16a): the eFuse's codes
# (PSRAM_CAP 1, 8 MiB; PSRAM_VENDOR 1, AP at 3.3 V), the chip's MR1 vendor
# (0x0D, AP Memory) and MR2 density (3, 8 MiB), and the divider word for the
# commands and the cache fills: divide by 4, `0x00030103` as IDF's
# `mspi_timing_ll_set_psram_clock(_, 4)` encodes it. Under every clock key
# the memory-SPI core clock is at most 80 MHz (ABI.md §16b), so the bus runs
# at 20 MHz or less. This is the command layer's harnesses' description,
# stages P1 and P2 and the fault build; the `esp32s3-r8` board's own is its
# facade's, whose divider follows the image's clock key (ABI.md §17b).
PSRAM_DESCRIPTION = {"efuse_cap": 1, "efuse_vendor": 1, "vendor": 0x0D,
                     "density": 3, "divider": 0x00030103}

# The clock words S0.3 compares, SYSCLK_CONF & 0x80FFF, CPU_PER_CONF & 7 and
# CORE_CLK_SEL & 3, as each clock key leaves them on the part (ABI.md §14h,
# §16b). A board image's description is its key's.
PSRAM_PART_CLOCK = {
    "rom": (0x00080001, 0x4, 0x0),
    "xtal40": (0x00080000, 0x4, 0x0),
    "pll80": (0x00080400, 0x4, 0x0),
    "pll160": (0x00080400, 0x5, 0x0),
    "pll240": (0x00080400, 0x6, 0x0),
}

# The emulator's, under every key: it answers SYSCLK_CONF with the PLL
# selected whatever is stored, CPU_PER_CONF with 0 and SPI0 with 0 (ABI.md
# §14e). The smoke's description is this.
PSRAM_EMULATOR_CLOCK = (0x00080401, 0x0, 0x0)

# The S3 emulator's instruction-counted clock for a run that reads a span off
# SYSTIMER (`expect_counter_span`): each instruction is 2^5 = 32 ns of
# virtual time, half a SYSTIMER count. A smaller shift steps finer and makes
# the boot slower.
ICOUNT_SHIFT = 5

# `mspi.c`'s `last_step` values.
PSRAM_THROUGH_S8 = 0x80
PSRAM_THROUGH_S9 = 0x90

# The fault harness's words, after the description, in `psram_fault.saw`'s
# `CaseHarness` order.
PSRAM_HARNESS_WORDS = ("step", "command", "addr", "value", "count",
                       "expect_at", "record_at", "last_step", "time_which")

# The record's size, `mspi.c`'s `struct sos_psram_record`.
PSRAM_RECORD_BYTES = 84


def _psram_case_asm(case, clock, board):
    """A PSRAM harness's case block, as assembly: the description at the
    block's start, the fault harness's words, then room for the record, all
    in `.data` (DRAM); and `sos_psram_case`, which answers the block's
    address. The description is `PSRAM_DESCRIPTION` with the clock words of
    the image's target, the part's at `clock` for a board image and the
    emulator's otherwise, and the case's `psram["expect"]` over both."""
    spec = case["psram"]
    if board:
        if clock not in PSRAM_PART_CLOCK:
            raise ToolError(f"{case['name']}: no PSRAM description for the "
                            f"clock key {clock!r}; the part's clock words are "
                            f"known for {', '.join(PSRAM_PART_CLOCK)}")
        words = PSRAM_PART_CLOCK[clock]
    else:
        words = PSRAM_EMULATOR_CLOCK
    expect = dict(PSRAM_DESCRIPTION, sysclk=words[0], cpu_per=words[1],
                  core_clk_sel=words[2])
    expect.update(spec.get("expect", {}))
    order = ("efuse_cap", "efuse_vendor", "vendor", "density", "divider",
             "sysclk", "cpu_per", "core_clk_sel")
    harness = dict(spec.get("fault", {}), last_step=PSRAM_THROUGH_S8)
    for key in ("expect_at", "record_at", "last_step", "time_which"):
        if key in spec:
            harness[key] = spec[key]
    lines = ["/* Written by tools/sos_runner.py: a PSRAM harness's case block "
             "(ABI.md §16e). */",
             '    .section .data.sos_psram_case_block, "aw"',
             "    .balign 4",
             "sos_psram_case_block:"]
    lines += [f"    .word {expect[k]:#x}" for k in order]
    lines += [f"    .word {harness.get(k, 0):#x}" for k in PSRAM_HARNESS_WORDS]
    lines += [f"    .space {PSRAM_RECORD_BYTES}",
              '    .section .text.sos_psram_case, "ax"',
              "    .literal .Lsos_psram_case_lit, sos_psram_case_block",
              "    .align 4",
              "    .global sos_psram_case",
              "    .type sos_psram_case, @function",
              "sos_psram_case:",
              "    l32r a2, .Lsos_psram_case_lit",
              "    ret", ""]
    return "\n".join(lines)


# The commands any run of the smoke may have the flash model decode
# (`m25p80_command_decoded`, ABI.md §18b): the ROM's wake at boot (ABh), the
# five reads `mspi.c` sends (9Fh, 05h, 35h, 15h, 5Ah), and 00h, which the
# model decodes from the byte clocked in after 35h, a command its GigaDevice
# part does not answer. Anything else, a write above all, fails the run.
FLASH_COMMANDS_HEARD = ("0xab", "0x9f", "0x5", "0x35", "0x15", "0x5a", "0x0")

# The flash harnesses' words (`s3_flash_probe.saw`, `flash_fault.saw`), in
# `flash_fault.saw`'s `CaseHarness` order, then room for the record,
# `mspi.c`'s `struct sos_flash_record`.
FLASH_HARNESS_WORDS = ("step", "command", "addr", "value", "count",
                       "record_at", "opcode", "address", "sweep", "jedec")
FLASH_RECORD_BYTES = 32

# The JEDEC ID the probe reads past (ABI.md §18c): the part's, which every
# board image carries, and the emulator's flash model's, which an emulator
# image carries unless its case names another.
FLASH_PART_JEDEC = 0x0020_4017
FLASH_EMULATOR_JEDEC = 0x00C8_4016

# SPI1's registers (DR_REG_SPI1_BASE, one 1 KiB page); SPI_MEM_MISC_REG(1),
# and the word the ROM leaves in it on the part (ABI.md §15c): chip select
# 0, the flash's, enabled alone.
SPI1_BLOCK = (0x6000_2000, 0x6000_2400)
SPI1_MISC = 0x6000_2034
MISC_FLASH = 0x2

# What the flash switch may store to (ABI.md §18e): SPI0's registers
# (DR_REG_SPI0_BASE, one 1 KiB page), pads 27 and 28 (IO_MUX_GPIO27_REG,
# IO_MUX_GPIO28_REG) and the input selects of signals 2 and 3
# (GPIO_FUNC2_IN_SEL_CFG_REG, GPIO_FUNC3_IN_SEL_CFG_REG); and the two
# caches' freeze words, EXTMEM_ICACHE_FREEZE_REG and EXTMEM_DCACHE_FREEZE_REG.
SPI0_BLOCK = (0x6000_3000, 0x6000_3400)
SWITCH_PADS = (0x6000_9070, 0x6000_9074, 0x6000_415C, 0x6000_4160)
SWITCH_FREEZE = (0x600C_4154, 0x600C_4150)
# The stores to those words the caches' mode setting makes (`sos_icache_config`,
# `hal/xtensa-esp32s3/kernel/sink.c`, first in `clock_init`): the ROM's
# suspend of each cache freezes it, which is FREEZE_ENA cleared, set, and
# FREEZE_DONE read back as 4 (ABI.md §14j). Every image begins with them.
S3_CACHE_CONFIG_STORES = [(0x600C_4154, 0), (0x600C_4154, 1),
                          (0x600C_4154, 4), (0x600C_4150, 0),
                          (0x600C_4150, 1), (0x600C_4150, 4)]

# What the console key may store to (ABI.md §14i): UART0's registers (one page
# in the emulator's map), of which the FIFO at +0x00 is the console's own
# every byte; UART_CLKDIV, the divisor the key stores; and the two words the
# drain reads, UART_STATUS (the FIFO's occupancy) and UART_FSM_STATUS (the
# transmitter's state).
UART0_BLOCK = (0x6000_0000, 0x6000_0100)
UART0_FIFO = 0x6000_0000
UART0_CLKDIV = 0x6000_0014
UART0_STATUS = 0x6000_001C
UART0_FSM_STATUS = 0x6000_006C


def _flash_case_asm(case, board):
    """A flash harness's case block, as assembly: the fault harness's words
    and room for the record, in `.data` (DRAM), `sos_flash_case`, which
    answers the block's address, and `sos_flash_case_setup`. In an emulator
    image the setup stores the case's `flash["misc"]` (`MISC_FLASH` unless
    the case says otherwise; None stores nothing) to SPI_MEM_MISC(1), whose
    word the emulator does not take from its ROM's boot (ABI.md §18b); in a
    board image it stores nothing, whatever the case says. The block's
    `jedec` is the ID the probe reads past: `FLASH_PART_JEDEC` in a board
    image, whatever the case says, and the case's `flash["jedec"]` or
    `FLASH_EMULATOR_JEDEC` in an emulator image."""
    spec = case["flash"]
    misc = None if board else spec.get("misc", MISC_FLASH)
    harness = dict(spec.get("fault", {}))
    for key in ("record_at", "opcode", "address", "sweep"):
        if key in spec:
            harness[key] = spec[key]
    harness["jedec"] = (FLASH_PART_JEDEC if board
                        else spec.get("jedec", FLASH_EMULATOR_JEDEC))
    lines = ["/* Written by tools/sos_runner.py: a flash harness's case block "
             "(ABI.md §18b). */",
             '    .section .data.sos_flash_case_block, "aw"',
             "    .balign 4",
             "sos_flash_case_block:"]
    lines += [f"    .word {harness.get(k, 0):#x}" for k in FLASH_HARNESS_WORDS]
    lines += [f"    .space {FLASH_RECORD_BYTES}",
              '    .section .text.sos_flash_case, "ax"',
              "    .literal .Lsos_flash_case_lit, sos_flash_case_block",
              "    .align 4",
              "    .global sos_flash_case",
              "    .type sos_flash_case, @function",
              "sos_flash_case:",
              "    l32r a2, .Lsos_flash_case_lit",
              "    ret",
              '    .section .text.sos_flash_case_setup, "ax"']
    if misc is not None:
        lines += [f"    .literal .Lsos_flash_misc_addr, {SPI1_MISC:#x}",
                  f"    .literal .Lsos_flash_misc_word, {misc:#x}"]
    lines += ["    .align 4",
              "    .global sos_flash_case_setup",
              "    .type sos_flash_case_setup, @function",
              "sos_flash_case_setup:"]
    if misc is not None:
        lines += ["    l32r a2, .Lsos_flash_misc_addr",
                  "    l32r a3, .Lsos_flash_misc_word",
                  "    s32i a3, a2, 0",
                  "    memw"]
    lines += ["    ret", ""]
    return "\n".join(lines)


# The flash switch harness's block (`flash_switch.saw`'s `CaseBlock`, ABI.md
# §18f): the switch's mode by its key's name (`mspi.c`'s MODE_QUAD bit 0,
# MODE_HALF bit 1); the description's words, in `s3flashkit`'s `FlashExpect`
# order, any of which a case replaces; the table of lies' room; and the
# room for the description and the record after the block.
FLASH_SWITCH_MODES = {"dio80": 0, "qio80": 1, "dio40": 2, "qio40": 3}
FLASH_SWITCH_EXPECT = ("sysclk", "cpu_per", "core_clk_sel", "jedec", "clock",
                       "ctrl", "user1", "user2")
FLASH_SWITCH_FAULT_WORDS = 16
FLASH_SWITCH_EXPECT_BYTES = 32
FLASH_SWITCH_RECORD_BYTES = 224


def _flash_switch_case_asm(case, board):
    """The flash switch harness's case block, as assembly, in `.data`
    (DRAM): the case's `flash_switch` spec as `flash_switch.saw`'s
    `CaseBlock` lays it out, room for the description and the record, and
    `sos_flash_switch_case`, which answers the block's address; and
    `sos_flash_case_setup`, which stores the spec's `misc` (`MISC_FLASH`
    unless it says otherwise; None stores nothing) to SPI_MEM_MISC(1) as
    `_flash_case_asm`'s does. The spec names its `mode` by key, the part's
    description with `part`, replaced words by name in `expect`, the
    description's and the record's addresses in `expect_at` and
    `record_at`, and its lies in `faults`, each a `step`, `command`, `addr`
    and `value` (an absent one: any, or 0; an `addr` of 0xCA0000NN, the
    canary's byte NN, which the harness places)."""
    spec = case["flash_switch"]
    misc = None if board else spec.get("misc", MISC_FLASH)
    replaced = spec.get("expect", {})
    faults = spec.get("faults", [])
    if len(faults) > FLASH_SWITCH_FAULT_WORDS:
        raise ToolError(f"{case['name']}: {len(faults)} lies, more than the "
                        f"table's {FLASH_SWITCH_FAULT_WORDS}")
    unknown = [k for k in replaced if k not in FLASH_SWITCH_EXPECT]
    if unknown:
        raise ToolError(f"{case['name']}: no description word {unknown}")
    words = [FLASH_SWITCH_MODES[spec["mode"]], 1 if spec.get("part") else 0,
             sum(1 << i for i, k in enumerate(FLASH_SWITCH_EXPECT)
                 if k in replaced)]
    words += [replaced.get(k, 0) for k in FLASH_SWITCH_EXPECT]
    words += [spec.get("expect_at", 0), spec.get("record_at", 0), len(faults)]
    for i in range(FLASH_SWITCH_FAULT_WORDS):
        lie = faults[i] if i < len(faults) else {}
        words += [lie.get(k, 0) for k in ("step", "command", "addr", "value")]
    lines = ["/* Written by tools/sos_runner.py: the flash switch harness's "
             "case block (ABI.md §18f). */",
             '    .section .data.sos_flash_switch_case_block, "aw"',
             "    .balign 4",
             "sos_flash_switch_case_block:"]
    lines += [f"    .word {w:#x}" for w in words]
    lines += [f"    .space {FLASH_SWITCH_EXPECT_BYTES}",
              f"    .space {FLASH_SWITCH_RECORD_BYTES}",
              '    .section .text.sos_flash_switch_case, "ax"',
              "    .literal .Lsos_flash_switch_case_lit, "
              "sos_flash_switch_case_block",
              "    .align 4",
              "    .global sos_flash_switch_case",
              "    .type sos_flash_switch_case, @function",
              "sos_flash_switch_case:",
              "    l32r a2, .Lsos_flash_switch_case_lit",
              "    ret",
              '    .section .text.sos_flash_case_setup, "ax"']
    if misc is not None:
        lines += [f"    .literal .Lsos_flash_misc_addr, {SPI1_MISC:#x}",
                  f"    .literal .Lsos_flash_misc_word, {misc:#x}"]
    lines += ["    .align 4",
              "    .global sos_flash_case_setup",
              "    .type sos_flash_case_setup, @function",
              "sos_flash_case_setup:"]
    if misc is not None:
        lines += ["    l32r a2, .Lsos_flash_misc_addr",
                  "    l32r a3, .Lsos_flash_misc_word",
                  "    s32i a3, a2, 0",
                  "    memw"]
    lines += ["    ret", ""]
    return "\n".join(lines)


# The eFuse words the emulator's model reads from a file (ABI.md §16e): its
# read registers in order from EFUSE_RD_WR_DIS_REG (0x6000_702C), six words
# of block 0, then block 1, whose word 4 is EFUSE_RD_MAC_SPI_SYS_4, with
# PSRAM_CAP [4:3] and PSRAM_VENDOR [8:7].
EFUSE_FILE_BYTES = 1024
EFUSE_RD_BASE = 0x6000702C
EFUSE_SYS_4_OFFSET = 40
EFUSE_SYS_4 = {
    "8M": (1 << 3) | (1 << 7),          # 8 MiB, AP at 3.3 V: the part's
    "16M": (3 << 3) | (1 << 7),         # 16 MiB, AP at 3.3 V
    "AP_1V8": (1 << 3) | (2 << 7),      # 8 MiB, AP at 1.8 V
}


def _efuse_file(path, which):
    """Write a fresh eFuse file for one run, so nothing one run's emulator
    does to it reaches another's. `which` names a SYS_4 word
    (`EFUSE_SYS_4`), or maps read registers' addresses to their words."""
    image = bytearray(EFUSE_FILE_BYTES)
    if isinstance(which, str):
        which = {EFUSE_RD_BASE + EFUSE_SYS_4_OFFSET: EFUSE_SYS_4[which]}
    for addr, word in which.items():
        at = addr - EFUSE_RD_BASE
        if not 0 <= at <= EFUSE_FILE_BYTES - 4 or at % 4:
            raise ToolError(f"eFuse address {addr:#x} is not a read "
                            "register's")
        struct.pack_into("<I", image, at, word)
    with open(path, "wb") as f:
        f.write(image)

# The ESP32-S3's flash, as its profile describes it: 4 MiB, the windows
# mapping it for instructions and for data and how much of the address space
# each maps, and the direct-boot magic the mask ROM reads twice at its offset
# (hal/xtensa-esp32s3/ABI.md §1e).
ESP32S3_FLASH_BYTES = 4 * 1024 * 1024
ESP32S3_FLASH_IBUS = 0x42000000
ESP32S3_FLASH_DBUS = 0x3C000000
ESP32S3_FLASH_WINDOW = 16 * 1024 * 1024
ESP32S3_MAGIC_OFFSET = 0x400
ESP32S3_MAGIC = 0xAEDB041D

# The S3's default build keys: the ROM's clock, the console's stall count
# off, the PSRAM command layer's own build, not its fault build, the
# `esp32s3` board, not `esp32s3-r8`, the flash as the ROM reads it, the
# console at the ROM's baud rate, and the kernel stamping nothing. A key set
# may add an eighth, the `hot` key's value; without one the board's default
# stands (`[hot] default`).
ESP32S3_DEFAULT_KEYS = ("rom", False, False, False, "rom", "rom", "off")

# The keys a product image on the S3 boards builds at when it states none:
# the runner's own, but the 80 MHz PLL clock, at which the 1 ms tick takes a
# fraction of the CPU it takes at the ROM's 20 MHz. `rom` stays a value an
# image may choose, and the runner's smoke profiles keep `rom`.
ESP32S3_PRODUCT_KEYS = ("pll80",) + ESP32S3_DEFAULT_KEYS[1:]

# The ESP32's default build keys: the 80 MHz PLL clock, with the S3's other
# slots unused and the console at the ROM's baud rate and the kernel stamping
# nothing. `rom` stays a value an image may choose.
ESP32_DEFAULT_KEYS = ("pll80", False, False, False, "rom", "rom", "off")


def _key_hot(key):
    """The `hot` key's value a set of build keys states, or None when it
    states none and the board's default stands."""
    return key[7] if len(key) > 7 else None


def _key_stats(key):
    """The `stats` key's value a set of build keys states, a ninth, or `off`,
    which these boards keep when an image states none: only a case that
    reads the page asks for `rows`."""
    return key[8] if len(key) > 8 else "off"

# The `xtal40` clock line as the emulator prints it, in two parts around
# its two measured speeds, which follow host time and are not asserted.
# The emulator answers SYSCLK_CONF with one fixed word whatever is
# stored (the PLL selected, the pre-divider at 2), reads 0 for
# CPU_PER_CONF, the memory-SPI words and the RTC word, and has a read-only
# date word where UART0's clock register is (ABI.md §14).
ESP32S3_CLOCK_XTAL40_LINES = [
    "SOS-S3: clock xtal40 sysclk=0x000a8401->0x000a8401 "
    "cpu_per=0x00000000->0x00000000 mhz=",
    " uart_clk=0x15122500 mspi_core=0x00000000 mspi_clock=0x00000000 "
    "rtc_date=0x00000000\n"]

# The `pll80` clock line as the emulator prints it, in two parts around the
# measured speed, which follows host time and is not asserted. The emulator's
# word has the CPU on the PLL already, so the key keeps it and brings nothing
# up (`bbpll=kept`); its three clock stores are dropped, and RTC_CNTL_OPTIONS0
# and the analog master read 0 (ABI.md §14e).
ESP32S3_CLOCK_PLL80_LINES = [
    "SOS-S3: clock pll80 sysclk=0x000a8401->0x000a8401 "
    "cpu_per=0x00000000->0x00000000 options0=0x00000000->0x00000000 "
    "bbpll=kept ana_conf0=0x00000000 mhz=",
    " uart_clk=0x15122500 mspi_core=0x00000000 mspi_clock=0x00000000 "
    "rtc_date=0x00000000\n"]


def console_baud(value):
    """The rate, in baud, of the S3's console key value `value`: `rom` is the
    mask ROM's 115200 and `bN` is N (hal/xtensa-esp32s3/ABI.md §14i)."""
    return "115200" if value == "rom" else value[1:]


def _board_key_values(hal, key):
    """The values the board in `hal/<hal>/board.toml` gives its build key
    `key` (`[keys.<key>] values`), in its order."""
    import tomllib

    with open(os.path.join(HAL_DIR, hal, "board.toml"), "rb") as f:
        return tuple(tomllib.load(f)["keys"][key]["values"])


# How long an S3 image may run under the emulator before it is killed, unless
# its case gives `timeout_s` (`QEMU_TIMEOUT_S` says how it is set).
ESP32S3_TIMEOUT_S = 90

# How long a board image booted under the emulator runs before it is killed:
# its stops end in a quiet loop, so the deadline is its end (`quiet_halt`).
QUIET_HALT_S = 5

# What a board image of the S3 is linked with besides: no `simcall` in its
# stops, which no debugger answers on a part (ABI.md §10).
ESP32S3_BOARD_LINK_ARGS = ["--defsym=_sos_semihosting=0"]


def _espressif_tool(pattern, what, hint):
    """Find a machine-local Espressif tool, newest version first; print the
    hint and exit 2 when there is none."""
    import glob

    hits = sorted(glob.glob(os.path.expanduser(pattern)), reverse=True)
    if not hits:
        print(f"{RED}no {what} found at {pattern}{RESET}", file=sys.stderr)
        print(f"  {hint}", file=sys.stderr)
        sys.exit(2)
    return hits[0]


def _esp32s3_tools():
    """The Espressif QEMU, esp-clang and the ld.lld beside it, as (qemu,
    clang, lld); a missing one is named, with its hint, and exits 2."""
    qemu = _espressif_tool(
        "~/.espressif/tools/qemu-xtensa/*/qemu/bin/qemu-system-xtensa",
        "Espressif QEMU for Xtensa",
        "install it with the ESP-IDF tools installer; the `qemu-system-xtensa`"
        " a package manager installs has no esp32s3 machine")
    clang = _espressif_tool(
        "~/.espressif/tools/esp-clang/*/esp-clang/bin/clang",
        "esp-clang",
        "the S3 build needs Espressif's clang and the ld.lld beside it, which "
        "can link Xtensa; see hal/xtensa-esp32s3/ABI.md §1")
    lld = os.path.join(os.path.dirname(clang), "ld.lld")
    if not os.access(lld, os.X_OK):
        print(f"{RED}no ld.lld beside {clang}{RESET}", file=sys.stderr)
        print("  the S3 build links with the ld.lld esp-clang ships, which "
              "can link Xtensa; see hal/xtensa-esp32s3/ABI.md §1",
              file=sys.stderr)
        sys.exit(2)
    return qemu, clang, lld


def _esp32s3_module_paths(key):
    """The S3 kernel's module paths at the build keys `key`, (clock, whether
    the console counts its stalls, whether the PSRAM's command layer is its
    fault build, whether the board is `esp32s3-r8`, the flash key, the
    console key and the profile key, and the hot key, which is no module's):
    `_xtensa_smoke` says what each is. The `esp32s3-r8` board's `hal` is its
    facade, which reaches the S3 HAL as `s3hal`."""
    clock, stall, r8, flash, console, prof = (key[0], key[1], key[3], key[4],
                                              key[5], key[6])
    s3_hal = os.path.join(HAL_DIR, "xtensa-esp32s3")
    keys_dir = os.path.join(s3_hal, "keys")
    hal = [f"hal={os.path.join(s3_hal, 'kernel')}"]
    if r8:
        facade = os.path.join(HAL_DIR, ESP32S3_R8_ARCH["name"], "kernel")
        hal = [f"hal={facade}",
               f"s3hal={os.path.join(s3_hal, 'kernel')}"]
    return [CORE_MODULE, *hal,
            f"xtcore={os.path.join(XTENSA_COMMON_DIR, 'kernel')}",
            tc().module_path_arg("imgformat"), SOSRT_MODULE,
            SOSABI_MODULE, SOSSTATSPAGE_MODULE,
            f"s3clock={os.path.join(keys_dir, 'clock-' + clock)}",
            f"s3flash={os.path.join(keys_dir, 'flash-' + flash)}",
            f"s3clockkit={os.path.join(keys_dir, 'clock-common')}",
            f"s3flashkit={os.path.join(keys_dir, 'flash-common')}",
            f"s3console={os.path.join(keys_dir, 'console-' + console)}",
            f"s3consolekit={os.path.join(keys_dir, 'console-common')}",
            f"s3dbias={os.path.join(s3_hal, 'dbias', 'src')}",
            f"s3root={os.path.join(s3_hal, 'rootregion')}",
            _kstats_module(_key_stats(key)),
            "s3stall=" + os.path.join(
                keys_dir, "stall-diag" if stall == "diag" else
                "stall-on" if stall else "stall-off"),
            "xtprof=" + os.path.join(XTENSA_COMMON_DIR, "keys",
                                     "prof-" + prof)]


def _esp32s3_native(build):
    """The S3 kernel's native units, each with the object it compiles to, in
    link order: the trap path before the reset path, since the script lists
    the `.iram.text.*` sections in the order the objects are linked, and the
    shared leaves ahead of the board's own."""
    s3_hal = os.path.join(HAL_DIR, "xtensa-esp32s3")
    return [(os.path.join(XTENSA_COMMON_DIR, "kernel", "trap.S"),
             os.path.join(build, "trap.o")),
            (os.path.join(s3_hal, "kernel", "boot.S"),
             os.path.join(build, "boot.o")),
            (os.path.join(XTENSA_COMMON_DIR, "kernel", "sink.c"),
             os.path.join(build, "xtsink.o")),
            (os.path.join(s3_hal, "kernel", "sink.c"),
             os.path.join(build, "sink.o")),
            (os.path.join(s3_hal, "kernel", "mspi.c"),
             os.path.join(build, "mspi.o")),
            (os.path.join(RT_COMMON_C_DIR, "support.c"),
             os.path.join(build, "support.o"))]


def _esp32s3_profile(clang, lld, blade, key, build):
    """The S3's profile description at the build keys `key`, written into
    `build` with its native units' objects beside it; returns its path."""
    # The R8's profile differs from the S3's in its flash slots alone.
    arch = ESP32S3_R8_ARCH if key[3] else ESP32S3_ARCH
    s3_hal = os.path.join(HAL_DIR, "xtensa-esp32s3")
    native = _esp32s3_native(build)
    path = os.path.join(build, "sosimage.profile.json")
    profile = _profile_description(
        arch, clang, lld, native,
        os.path.join(s3_hal, "kernel", "esp32s3.ld"),
        _esp32s3_module_paths(key),
        kernel_c_args=["-DSOS_PSRAM_FAULT"] if key[2] else [],
        flash={"bytes": ESP32S3_FLASH_BYTES,
               "instruction_window": ESP32S3_FLASH_IBUS,
               "data_window": ESP32S3_FLASH_DBUS,
               "instruction_bytes": ESP32S3_FLASH_WINDOW,
               "data_bytes": ESP32S3_FLASH_WINDOW,
               "boot": {"format": "direct",
                        "magic_offset": ESP32S3_MAGIC_OFFSET,
                        "magic": ESP32S3_MAGIC},
               "root_slot": {"base": arch["root_slot"][0],
                             "len": arch["root_slot"][1]},
               "slots": {"base": arch["slots"][0],
                         "len": arch["slots"][1]},
               "page": arch["flash_page"]},
        blade=blade)
    profile["board_link_args"] = list(ESP32S3_BOARD_LINK_ARGS)
    hal = ESP32S3_R8_ARCH["name"] if key[3] else "xtensa-esp32s3"
    profile["hot"] = {"board": os.path.join(HAL_DIR, hal, "board.toml")}
    if _key_hot(key) is not None:
        profile["hot"]["value"] = _key_hot(key)
    _write_json(path, profile)
    return path


# The plain ESP32's flash, as its profile describes it: 4 MiB, the instruction
# window's 51 pages of 64 KiB and the data window's 64, and the esptool image
# the mask ROM loads, written at flash 0x1000 with the header's chip, flash
# mode and speed (hal/xtensa-esp32/ABI.md §1, `board.toml`).
ESP32_FLASH_BYTES = 4 * 1024 * 1024
ESP32_FLASH_IBUS = 0x400D0000
ESP32_FLASH_DBUS = 0x3F400000
ESP32_FLASH_IBUS_BYTES = 0x330000
ESP32_FLASH_DBUS_BYTES = 0x400000
ESP32_BOOT_AT = 0x1000

# The RAM ranges the ROM's loader may load an esptool image's segments into:
# the kernel's DRAM range and the whole of IRAM `[hot]` may grow into.
ESP32_BOOT_RAM = [{"base": 0x3FFB0000, "len": 0x1A000},
                  {"base": 0x40080000, "len": 0x20000}]

# What the emulator's ROM prints of the esptool boot, the first line the
# smoke holds the console to.
ESP32_IRAM_BASE = 0x40080000
ESP32_IRAM_LIMIT = 0x400A0000

ESP32_ROM_LINE = "rst:0x1 (POWERON_RESET),boot:0x12 (SPI_FAST_FLASH_BOOT)"


def _esp32_module_paths(key):
    """The ESP32 kernel's module paths at the build keys `key`, the same
    tuple the S3's are (`_esp32s3_module_paths`) with the keys the board has:
    the clock key `key[0]`, the console key `key[5]` and the profile key
    `key[6]`."""
    hal_dir = os.path.join(HAL_DIR, "xtensa-esp32")
    keys_dir = os.path.join(hal_dir, "keys")
    # The `spurious` profile key's `hal` is the facade over the board's, which
    # is then the module `e32hal`; every other key maps the board's as `hal`
    # and nothing else.
    spurious = key[6] == "spurious"
    hal = (os.path.join(HAL_DIR, "xtensa-esp32-spurious", "kernel")
           if spurious else os.path.join(hal_dir, "kernel"))
    return [CORE_MODULE, f"hal={hal}",
            *([f"e32hal={os.path.join(hal_dir, 'kernel')}"] if spurious
              else []),
            f"xtcore={os.path.join(XTENSA_COMMON_DIR, 'kernel')}",
            tc().module_path_arg("imgformat"), SOSRT_MODULE, SOSABI_MODULE,
            SOSSTATSPAGE_MODULE,
            f"e32clock={os.path.join(keys_dir, 'clock-' + key[0])}",
            f"e32clockkit={os.path.join(keys_dir, 'clock-common')}",
            f"e32console={os.path.join(keys_dir, 'console-' + key[5])}",
            "xtprof=" + os.path.join(XTENSA_COMMON_DIR, "keys",
                                     "prof-" + key[6]),
            _kstats_module(_key_stats(key))]


def _esp32_native(build):
    """The ESP32 kernel's native units, each with the object it compiles to,
    in link order: the trap path before the reset path, since the script
    lists the `.iram.text.*` sections in the order the objects are linked, and
    the shared leaves ahead of the board's own."""
    hal_dir = os.path.join(HAL_DIR, "xtensa-esp32")
    return [(os.path.join(XTENSA_COMMON_DIR, "kernel", "trap.S"),
             os.path.join(build, "trap.o")),
            (os.path.join(hal_dir, "kernel", "boot.S"),
             os.path.join(build, "boot.o")),
            (os.path.join(XTENSA_COMMON_DIR, "kernel", "sink.c"),
             os.path.join(build, "xtsink.o")),
            (os.path.join(hal_dir, "kernel", "sink.c"),
             os.path.join(build, "sink.o")),
            (os.path.join(hal_dir, "kernel", "clock.c"),
             os.path.join(build, "clock.o")),
            (os.path.join(RT_COMMON_C_DIR, "support.c"),
             os.path.join(build, "support.o"))]


def _esp32_profile(clang, lld, blade, key, build):
    """The ESP32's profile description at the build keys `key`, written into
    `build` with its native units' objects beside it; returns its path."""
    arch = ESP32_ARCH
    hal_dir = os.path.join(HAL_DIR, "xtensa-esp32")
    path = os.path.join(build, "sosimage.profile.json")
    profile = _profile_description(
        arch, clang, lld, _esp32_native(build),
        os.path.join(hal_dir, "kernel", "esp32.ld"), _esp32_module_paths(key),
        flash={"bytes": ESP32_FLASH_BYTES,
               "instruction_window": ESP32_FLASH_IBUS,
               "data_window": ESP32_FLASH_DBUS,
               "instruction_bytes": ESP32_FLASH_IBUS_BYTES,
               "data_bytes": ESP32_FLASH_DBUS_BYTES,
               "boot": {"format": "esptool", "at": ESP32_BOOT_AT,
                        "chip_id": 0, "mode": "dio", "speed": "40m",
                        "ram": ESP32_BOOT_RAM},
               "root_slot": {"base": arch["root_slot"][0],
                             "len": arch["root_slot"][1]},
               "slots": {"base": arch["slots"][0],
                         "len": arch["slots"][1]},
               "page": arch["flash_page"]},
        blade=blade)
    profile["board_link_args"] = list(ESP32S3_BOARD_LINK_ARGS)
    profile["hot"] = {"board": os.path.join(hal_dir, "board.toml")}
    if _key_hot(key) is not None:
        profile["hot"]["value"] = _key_hot(key)
    _write_json(path, profile)
    return path


def _esp32s3_qemu_command(qemu, flash, extra=(), machine="esp32s3"):
    """The command line that boots the flash image `flash` under the
    Espressif QEMU `qemu` as its machine `machine`, its kernel's stops ending
    it through semihosting, with `extra` after the board's own arguments."""
    return [qemu, "-machine", machine, "-nographic", "-semihosting",
            "-drive", f"file={flash},if=mtd,format=raw", *extra]


@_boot_timed
def _boot_esp32s3(qemu, flash, timeout_s, extra=(), feed=None, at_once=False,
                  feed_after=None, machine="esp32s3", dialogue=None):
    """Boot the flash image `flash` under the Espressif QEMU `qemu` as its
    machine `machine`, with `extra` after the board's own arguments; collect
    the console until the emulator exits, for at most `timeout_s` seconds.

    Returns the transcript and the exit status, or None for a run killed
    at the deadline. Stderr is discarded: QEMU writes `Adding SPI flash
    device` there on every run, which is noise a diff should never see.

    Serial input: with `feed`, its bytes are typed at UART0 as `_run_qemu`
    types them at the gate's boards, one at a time behind
    `SERIAL_TYPE_DELAY_S`, or all at once with `at_once`, from a pipe this
    process holds. With `feed_after`, typing starts only once the console
    has printed that text, for a case whose bytes must not reach the FIFO
    before the program that reads them is up. With no `feed` the emulator's
    stdin is closed, as it always was. A `dialogue` (`_Dialogue`) types
    its steps instead, each once the console has printed its text; a run
    that ends short of one adds `DIALOGUE_UNMET`'s line to the transcript.
    """
    import select

    if any(_is_qemu_seed(a) for a in extra):
        raise ToolError("QEMU's -seed is refused: it makes a boot's "
                        "entropy sources repeat")
    stdin = subprocess.DEVNULL
    write_fd = None
    if dialogue and feed is not None:
        raise ToolError("a case holds a dialogue or a stdin, not both")
    if feed is not None or dialogue:
        stdin, write_fd = os.pipe()
    proc = subprocess.Popen(
        _esp32s3_qemu_command(qemu, flash, extra, machine),
        stdin=stdin, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env=verdicts.EMULATOR_ENV)
    seen = threading.Event()
    typist_of = None
    if dialogue:
        os.close(stdin)
        typist_of = _Dialogue(dialogue, write_fd, at_once)
    elif feed is not None:
        os.close(stdin)
        if feed_after is None:
            seen.set()

        def typist():
            # Owns the write end for its whole life, including the closing,
            # as `_run_qemu`'s does. It waits for `feed_after` no longer than
            # the run's deadline.
            try:
                if seen.wait(timeout_s):
                    for ch in feed:
                        if not at_once:
                            time.sleep(SERIAL_TYPE_DELAY_S)
                        os.write(write_fd, ch.encode())
            except OSError:
                pass                # the guest stopped first; nothing to say
            finally:
                os.close(write_fd)

        threading.Thread(target=typist, daemon=True).start()
    out = b""
    deadline = time.time() + timeout_s
    status = None
    try:
        while time.time() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 0.2)
            if ready:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if chunk:
                    out += chunk
                    if typist_of is not None:
                        typist_of.note(chunk)
                    if (feed_after is not None and not seen.is_set()
                            and feed_after.encode() in out):
                        seen.set()
                    continue
                # End of output: the emulator is exiting, so wait for its
                # status, but never past the deadline.
                try:
                    status = proc.wait(
                        timeout=max(0.0, deadline - time.time()))
                except subprocess.TimeoutExpired:
                    pass
                break
            if proc.poll() is not None:
                # Exited: whatever it wrote is already in the pipe.
                while True:
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    out += chunk
                    if typist_of is not None:
                        typist_of.note(chunk)
                status = proc.returncode
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
    text = out.decode("utf-8", "replace")
    if typist_of is not None:
        unmet = typist_of.finish()
        if unmet and status is not None:
            text += unmet
    return text, status


# The radio package's link (`drivers/svc-radio-esp32s3`, `tools/radiolink.py`),
# built and checked by cases that boot nothing: `radio_link` on the S3,
# `radio_link_r8` on the R8, and a fixture case for each check, which links a
# modified input set and must be refused with the check's finding.
RADIO_PKG = os.path.join(DRIVERS_DIR, "svc-radio-esp32s3")
RADIO_FIXTURES = os.path.join(TESTS_DIR, "radio-link")
# The radio's `radioconfig` build input, the package's own Canadian one.
RADIO_CONFIG = os.path.join(RADIO_PKG, "config", "canada.saw")
# Its `wificred` when the build has no credentials: the stub.
RADIO_STUB = os.path.join(RADIO_PKG, "config", "stub.saw")
# Its `radiostage`: what the radio runs. The default is the PHY's bring-up
# (board stage B3); `scan.saw` is the scan (B4), and `radio-stage/` holds the
# files the build must refuse.
RADIO_STAGE = os.path.join(RADIO_PKG, "config", "bringup.saw")
RADIO_STAGE_SCAN = os.path.join(RADIO_PKG, "config", "scan.saw")

# The radio is linked at scratch addresses, since nothing places it yet: a
# 2 MiB flash slot (its code not moved up in it: process 0 of 1), and a
# 256 KiB region in internal SRAM or, on the R8, in
# its PSRAM.
RADIO_SLOT = {"base": 0x20_0000, "len": 0x20_0000}
RADIO_REGIONS = {"s3": 0x3FC8_0000, "r8": 0x3D00_0000}
RADIO_REGION_LEN = 0x4_0000

_RADIO_LOCK = threading.Lock()
_RADIO_BUILD_LOCK = threading.Lock()
_RADIO_BUILT = {}
_RADIO_LINKED = []


def _radio_espressif():
    """Point `.espressif` at the pinned files, fetching what the cache lacks
    (`tools/espressif.py`); the directory it names."""
    with _RADIO_LOCK:
        if not _RADIO_LINKED:
            try:
                _RADIO_LINKED.append(espressif.link(REPO_ROOT))
            except espressif.EspressifError as e:
                raise ToolError(f"espressif.pin: {e}")
        return _RADIO_LINKED[0]


# A pin each case of `espressif_pin_refused` reads, and its refusal.
_PIN_REFUSALS = [
    (None, "no espressif.pin at"),
    ('idf_tag v5.4.1\n', 'not `key = "value"`'),
    ('colour = "x"\n', "unknown key"),
    ('idf_tag = "t"\nidf_commit = "c"\nrepo = "a b"\n', "a repo is"),
    ('idf_tag = "t"\nidf_commit = "c"\nfile = "a b c"\n', "a file is"),
    ('repo = "a b c"\n', "names no idf_tag"),
    ('idf_tag = "t"\nidf_commit = "c"\n'
     'file = "zz p ' + "0" * 64 + ' 1"\n', "which no repo line names"),
]


def _espressif_server(good, tamper=None, hide=None):
    """Serve the pinned files from `good` on a local port, by the path
    `/<owner>/<repository>/<commit>/<path>`; `tamper` names a path served with
    a byte changed and `hide` one served as missing. Answers (server, URL
    template)."""
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parts = self.path.lstrip("/").split("/", 3)
            path = parts[3] if len(parts) == 4 else ""
            full = os.path.join(good, parts[1] if len(parts) > 1 else "", path)
            if hide and path == hide or not os.path.isfile(full):
                self.send_error(404)
                return
            with open(full, "rb") as f:
                data = bytearray(f.read())
            if tamper and path == tamper:
                data[30] ^= 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(bytes(data))

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    return server, f"http://127.0.0.1:{port}/{{slug}}/{{commit}}/{{path}}"


def _flip(path, at=30):
    with open(path, "r+b") as f:
        f.seek(at)
        byte = f.read(1)
        f.seek(at)
        f.write(bytes([byte[0] ^ 1]))


def _xtensa_object(sections, machine=94, little=True):
    """A 32-bit ELF relocatable of `sections`, a list of (name, type, flags,
    data, link, info, entsize) after the null section, which the fold's
    fixtures read. Enough ELF to hold sections and relocations."""
    order = "<" if little else ">"
    names = b"\0"
    offsets = []
    for section in sections:
        offsets.append(len(names))
        names += section[0].encode() + b"\0"
    shstr = len(names)
    names += b".shstrtab\0"
    body = b""
    placed = []
    for section in sections:
        placed.append(52 + len(body))
        body += section[3] + b"\0" * (-len(section[3]) % 4)
    names_at = 52 + len(body)
    body += names + b"\0" * (-len(names) % 4)
    shoff = 52 + len(body)
    headers = struct.pack(order + "10I", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    for number, (name, kind, flags, data, link, info, entsize) in \
            enumerate(sections):
        headers += struct.pack(order + "10I", offsets[number], kind, flags, 0,
                               placed[number], len(data), link, info, 4,
                               entsize)
    headers += struct.pack(order + "10I", shstr, 3, 0, 0, names_at,
                           len(names), 0, 0, 1, 0)
    ident = b"\x7fELF" + bytes([1, 1 if little else 2, 1, 0]) + b"\0" * 8
    header = ident + struct.pack(order + "HHIIIIIHHHHHH", 1, machine, 1, 0, 0,
                                 shoff, 0, 52, 0, 0, 40,
                                 len(sections) + 2, len(sections) + 1)
    return header + body + headers


def _ar(members):
    """An `ar` archive of (name, bytes) members."""
    out = b"!<arch>\n"
    for name, data in members:
        out += (f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}"
                "`\n").encode() + data + (b"\n" if len(data) & 1 else b"")
    return out


def _espressif_fold_case(good, pin, fold=None):
    """What `espressif.fold_archive` does, held three ways: a made object
    with each case of a relocation (a word and an addend that add, one that
    wraps, a word of zero, a type the fold leaves, a section of no bytes) is
    folded as written; every pinned archive, folded, keeps its length and
    member layout and, in each of its relocations, the sum of the addend and
    the word (`radiolink`'s own reader, apart from the fold's); and the
    archives' own `get_phy_version_str`, which prints the PHY's version, has
    four relocations to four different strings, most with their offsets in
    place, which are the addends after. Answers (ok, reason,
    report)."""
    rela = lambda *entries: b"".join(  # noqa: E731
        struct.pack("<IIi", offset, (symbol << 8) | kind, addend)
        for offset, kind, symbol, addend in entries)
    data = struct.pack("<5I", 0x10, 0, 0xFFFFFFFC, 0x7FFFFFFF, 0x55)
    entries = [(0, 1, 1, 0x20), (4, 1, 1, 0x44), (8, 1, 1, 8),
               (12, 1, 1, 1), (16, 11, 1, 7)]
    made = _xtensa_object([
        (".data", 1, 3, data, 0, 0, 0),
        (".rela.data", 4, 0x40, rela(*entries), 0, 1, 12),
        (".bss", 8, 3, b"", 0, 0, 0)])
    fold = fold or espressif.fold_archive
    folded, moved = fold(_ar([("o.o", made)]))
    want = [(0, 1, 1, 0x30), (4, 1, 1, 0x44), (8, 1, 1, 4),
            (12, 1, 1, -(1 << 31)), (16, 11, 1, 7)]
    sections, _syms = radiolink._object(folded[8 + 60:])
    got_rela = folded[8 + 60 + sections[2]["off"]:][:sections[2]["size"]]
    got_data = folded[8 + 60 + sections[1]["off"]:][:20]
    if got_rela != rela(*want) or moved != 3 \
            or got_data != struct.pack("<5I", 0, 0, 0, 0, 0x55):
        return False, (f"a made object was folded to {got_rela.hex()} and "
                       f"{got_data.hex()} ({moved} moved), not as written"), []
    lines = ["a made object: three words moved, the zero word, the other "
             "type and the wrap as written"]
    total = 0
    for name, path, _sha, _size in pin.files:
        if not path.endswith(".a"):
            continue
        with open(os.path.join(good, name, path), "rb") as f:
            before = f.read()
        after, moved = fold(before, path)
        again, more = fold(after, path)
        if len(after) != len(before) or more or again != after:
            return False, (f"{path}: the fold changed the archive's length "
                           "or is not a fixed point"), []
        old = radiolink.archive_members(os.path.join(good, name, path))
        new = [m for m in _ar_members(after)]
        if [n for n, _b in old] != [n for n, _b in new]:
            return False, f"{path}: the fold changed the member names", []
        count = 0
        for (member, a), (_n, b) in zip(old, new):
            if a[:4] != b"\x7fELF":
                if a != b:
                    return False, (f"{path}({member}) is not an object and "
                                   "changed"), []
                continue
            secs_a, _ = radiolink._object(a)
            secs_b, _ = radiolink._object(b)
            for k, section in enumerate(secs_a):
                if section["type"] != 4 or secs_a[section["info"]]["type"] == 8:
                    continue
                for at in range(0, section["size"], 12):
                    offset, info, addend = struct.unpack_from(
                        "<IIi", a, section["off"] + at)
                    _o, info_b, add_b = struct.unpack_from(
                        "<IIi", b, secs_b[k]["off"] + at)
                    target = secs_a[section["info"]]
                    word_a, = struct.unpack_from("<I", a,
                                                 target["off"] + offset) \
                        if info & 0xFF == 1 else (0,)
                    word_b, = struct.unpack_from("<I", b,
                                                 target["off"] + offset) \
                        if info & 0xFF == 1 else (0,)
                    if info != info_b or word_b != 0 \
                            or (addend + word_a - add_b) & 0xFFFFFFFF:
                        return False, (f"{path}({member}) relocation {at // 12}"
                                       f" of {section['name']} is not the sum "
                                       "of the addend and the word"), []
                    count += word_a != 0
        if count != moved:
            return False, f"{path}: {moved} words moved, {count} counted", []
        total += moved
        lines.append(f"{path}: {moved} words moved, the length and members "
                     "as they were, a fixed point")
    # The string the PHY prints its version from.
    members = dict(radiolink.archive_members(
        os.path.join(good, "esp-phy-lib", "esp32s3", "libphy.a")))
    after = dict(_ar_members(fold(
        open(os.path.join(good, "esp-phy-lib", "esp32s3", "libphy.a"),
             "rb").read(), "libphy.a")[0]))
    obj, now = members["phy_debug.o"], after["phy_debug.o"]
    secs, syms = radiolink._object(obj)
    now_secs, _ = radiolink._object(now)
    pieces = []
    for k, section in enumerate(secs):
        if section["type"] != 4:
            continue
        target = secs[section["info"]]
        if not target["name"].endswith("get_phy_version_str"):
            continue
        for at in range(0, section["size"], 12):
            offset, info, addend = struct.unpack_from(
                "<IIi", obj, section["off"] + at)
            word, = struct.unpack_from("<I", obj, target["off"] + offset)
            _o, _i, add_after = struct.unpack_from(
                "<IIi", now, now_secs[k]["off"] + at)
            symbol = syms[info >> 8]
            if info & 0xFF != 1 or symbol[2] & 0xF != 3:
                continue
            home = secs[symbol[3]]
            if home["flags"] & radiolink.SHF_STRINGS:
                text = obj[home["off"] + add_after:].split(b"\0", 1)[0]
                pieces.append((word, text.decode()))
    texts = [t for _w, t in pieces]
    if len(texts) < 4 or len(set(texts)) != len(texts) \
            or sum(w != 0 for w, _t in pieces) < 3:
        return False, ("get_phy_version_str's string relocations are not "
                       "four distinct strings, most with an offset in place "
                       f"before: {pieces}"), []
    lines.append("get_phy_version_str: four string relocations, most with "
                 f"their offsets in place, naming {', '.join(map(repr, texts))}"
                 " once folded")
    return True, "", lines


def _ar_members(data):
    """(name, bytes) of an archive held in memory, as
    `radiolink.archive_members` reads a file."""
    import tempfile
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        return radiolink.archive_members(f.name)


def _espressif_fold_refused():
    """Each input the fold refuses, with the text of its refusal. Answers
    (ok, reason, report)."""
    ok_object = _xtensa_object([
        (".data", 1, 3, b"\0" * 8, 0, 0, 0),
        (".rela.data", 4, 0x40, struct.pack("<IIi", 0, 0x101, 0), 0, 1, 12)])
    past = _xtensa_object([
        (".data", 1, 3, b"\0" * 8, 0, 0, 0),
        (".rela.data", 4, 0x40, struct.pack("<IIi", 8, 0x101, 0), 0, 1, 12)])
    rel = _xtensa_object([
        (".data", 1, 3, b"\0" * 8, 0, 0, 0),
        (".rel.data", 9, 0x40, struct.pack("<II", 0, 0x101), 0, 1, 8)])
    packed = _xtensa_object([
        (".data", 1, 0x803, b"\0" * 8, 0, 0, 0),
        (".rela.data", 4, 0x40, struct.pack("<IIi", 0, 0x101, 0), 0, 1, 12)])
    damaged = bytearray(_ar([("o.o", ok_object)]))
    damaged[8 + 58] = ord("x")
    cut = _ar([("o.o", ok_object)])[:-9]
    rows = [
        ("not an archive", b"not an archive at all", "is not an ar archive"),
        ("a member header damaged", bytes(damaged), "a damaged member header"),
        ("a member past the end", cut, "a member past its end"),
        ("a big-endian object", _ar([("o.o", _xtensa_object(
            [(".data", 1, 3, b"\0" * 8, 0, 0, 0)], 94, False))]),
         "is not a 32-bit little-endian Xtensa object"),
        ("another machine", _ar([("o.o", _xtensa_object(
            [(".data", 1, 3, b"\0" * 8, 0, 0, 0)], 243))]),
         "is not a 32-bit little-endian Xtensa object"),
        ("a REL section", _ar([("o.o", rel)]), "has a REL section"),
        ("a relocation past its section", _ar([("o.o", past)]),
         "past its section"),
        ("a compressed section", _ar([("o.o", packed)]),
         "compressed section"),
    ]
    for what, data, text in rows:
        try:
            espressif.fold_archive(data, "x.a")
        except espressif.EspressifError as e:
            if text not in str(e):
                return False, (f"{what}: refused with {str(e)!r}, not "
                               f"{text!r}"), []
            continue
        return False, f"{what}: the fold made something of it", []
    # An archive of an unrelated kind of member passes through.
    kept, moved = espressif.fold_archive(_ar([("a.txt", b"hello")]), "x.a")
    if moved or kept != _ar([("a.txt", b"hello")]):
        return False, "a member that is no object was changed", []
    return True, "", [f"{len(rows)} inputs refused, each with its reason"]


# The checks that hold many refusals or none, and so look for no one text.
ESPRESSIF_WHOLE = ("espressif_pin_refused", "espressif_fetch_ok",
                   "espressif_fold", "espressif_fold_refused")


def _espressif_case(case, scratch):
    """Run the refusal `case["espressif"]` makes. Answers (ok, reason,
    report)."""
    which = case["espressif"]
    want = case.get("expect_text")
    if (want is None) != (which in ESPRESSIF_WHOLE):
        return False, ("`expect-text` is for the checks of one refusal, and "
                       "each of them has it"), []
    good = _radio_espressif()
    pin = espressif.read_pin(REPO_ROOT)
    if os.path.exists(scratch):
        shutil.rmtree(scratch)
    os.makedirs(scratch)
    nowhere = "http://127.0.0.1:9/{slug}/{commit}/{path}"
    phy = os.path.join("esp-phy-lib", "esp32s3", "libphy.a")
    server = None

    def copy_of(name):
        where = os.path.join(scratch, name)
        shutil.copytree(good, where)
        return where

    def refused(call):
        """The refusal `call` makes, or None when it makes none."""
        try:
            call()
        except espressif.EspressifError as e:
            return str(e)
        return None

    try:
        if which == "espressif_pin_refused":
            for number, (text, expect) in enumerate(_PIN_REFUSALS):
                root = os.path.join(scratch, f"pin{number}")
                os.makedirs(root)
                if text is not None:
                    with open(os.path.join(root, "espressif.pin"), "w") as f:
                        f.write(text)
                got = refused(lambda: espressif.read_pin(root))
                if got is None or expect not in got:
                    return False, (f"pin {number}: refused with {got!r}, not "
                                   f"{expect!r}"), []
            return True, "", [f"{len(_PIN_REFUSALS)} unreadable pins refused"]
        if which == "espressif_fold":
            return _espressif_fold_case(good, pin)
        if which == "espressif_fold_refused":
            return _espressif_fold_refused()
        if which.startswith("espressif_fold_mutant"):
            # The same checks over a fold that does nothing, and over one that
            # skips libpp: each must be refused.
            if which.endswith("noop"):
                def wrong(data, what="archive"):
                    return data, 0
            else:
                def wrong(data, what="archive"):
                    return ((data, 0) if "libpp" in what
                            else espressif.fold_archive(data, what))
            ok, reason, _lines = _espressif_fold_case(good, pin, wrong)
            if ok:
                return False, "the fold's checks passed a wrong fold", []
            if want not in reason:
                return False, f"refused with {reason!r}, not {want!r}", []
            return True, "", [f"refused: {reason[:100]}"]
        if which == "espressif_link_file":
            root = os.path.join(scratch, "tree")
            os.makedirs(root)
            shutil.copy(os.path.join(REPO_ROOT, "espressif.pin"), root)
            open(os.path.join(root, ".espressif"), "w").close()
            env = {espressif.ROOT_ENV: good,
                   espressif.CACHE_ENV: os.path.join(scratch, "cache")}
            got = refused(lambda: espressif.link(root, env))
            if got is None or want not in got:
                return False, f"refused with {got!r}, not {want!r}", []
            os.remove(os.path.join(root, ".espressif"))
            espressif.link(root, env)
            linked = espressif.linked_dir(pin, env)
            if os.readlink(os.path.join(root, ".espressif")) != linked:
                return False, ("the link is not at the directory of the "
                               "files the tree links"), []
            other = copy_of("other")
            other_env = dict(env, **{espressif.ROOT_ENV: other})
            if espressif.link(root, other_env) != other:
                return False, "the pinned directory is not the one named", []
            espressif.verify_linked(linked, other, pin)
            # A file of the linked directory made wrong is made again.
            victim = os.path.join(linked, "esp-phy-lib", "esp32s3", "libphy.a")
            _flip(victim, 100)
            espressif.link(root, env)
            espressif.verify_linked(linked, good, pin)
            return True, "", [f"refused: {got.splitlines()[0][:100]}"]
        if which == "espressif_fetch_ok":
            server, template = _espressif_server(good)
            cache = os.path.join(scratch, "cache")
            env = {espressif.CACHE_ENV: cache, espressif.URL_ENV: template}
            directory = espressif.resolve(REPO_ROOT, env)
            espressif.verify(directory, pin)
            return True, "", [f"{len(pin.files)} files fetched and held"]

        env = {}
        if which == "espressif_mismatch":
            env[espressif.ROOT_ENV] = copy_of("root")
            _flip(os.path.join(env[espressif.ROOT_ENV], phy))
        elif which == "espressif_missing":
            env[espressif.ROOT_ENV] = copy_of("root")
            os.remove(os.path.join(env[espressif.ROOT_ENV], "esp-idf",
                                   "components", "bt", "controller",
                                   "esp32c3", "bt.c"))
        elif which == "espressif_size":
            env[espressif.ROOT_ENV] = good
            root = os.path.join(scratch, "pin")
            os.makedirs(root)
            with open(os.path.join(REPO_ROOT, "espressif.pin")) as f:
                text = f.read()
            first = pin.files[0]
            with open(os.path.join(root, "espressif.pin"), "w") as f:
                f.write(text.replace(f"{first[2]} {first[3]}\"",
                                     f"{first[2]} {first[3] + 1}\""))
            return _espressif_expect(root, env, want)
        elif which == "espressif_root_missing":
            env[espressif.ROOT_ENV] = os.path.join(scratch, "nowhere")
        elif which == "espressif_root_not_dir":
            env[espressif.ROOT_ENV] = os.path.join(scratch, "file")
            open(env[espressif.ROOT_ENV], "w").close()
        elif which == "espressif_cache_corrupt":
            cache = os.path.join(scratch, "cache")
            os.makedirs(cache)
            shutil.copytree(good, os.path.join(cache, pin.commit))
            victim = os.path.join(cache, pin.commit, phy)
            _flip(victim)
            with open(victim, "rb") as f:
                before = f.read()
            env = {espressif.CACHE_ENV: cache, espressif.URL_ENV: nowhere}
            result = _espressif_expect(REPO_ROOT, env, want)
            with open(victim, "rb") as f:
                if f.read() != before:
                    return False, "the corrupt cached file was replaced", []
            return result
        elif which == "espressif_offline":
            env = {espressif.CACHE_ENV: os.path.join(scratch, "cache"),
                   espressif.URL_ENV: nowhere}
        elif which in ("espressif_fetch_mismatch", "espressif_fetch_missing"):
            lib = "esp32s3/libcore.a"
            server, template = _espressif_server(
                good, tamper=lib if which.endswith("mismatch") else None,
                hide=lib if which.endswith("missing") else None)
            env = {espressif.CACHE_ENV: os.path.join(scratch, "cache"),
                   espressif.URL_ENV: template}
        else:
            raise ToolError(f"no espressif fixture {which!r}")
        return _espressif_expect(REPO_ROOT, env, want)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


def _espressif_expect(root, env, want):
    """Resolve at `root` in `env`; it must be refused with `want`."""
    try:
        espressif.resolve(root, env)
    except espressif.EspressifError as e:
        if want not in str(e):
            return False, f"refused with {str(e)[:300]!r}, not {want!r}", []
        return True, "", [f"refused: {str(e).splitlines()[0][:110]}"]
    return False, f"it was not refused; it must be, with {want!r}", []


def _radio_inputs(packager, profile, clang, lld, board_build, board):
    """Build the radio package as the process `radio` (`radio-r8` on the R8)
    through the image builder and answer the link's inputs for the checks.
    One build per board in a run, whichever cases ask: the builds are one at
    a time, since both boards build the one package, and Blade writes its
    lock beside the manifest."""
    with _RADIO_BUILD_LOCK:
        return _radio_built(packager, profile, clang, lld, board_build, board)


def _radio_built(packager, profile, clang, lld, board_build, board):
    built = _RADIO_BUILT.get(board)
    if built is not None:
        if isinstance(built, Exception):
            raise built
        return built
    espressif_dir = _radio_espressif()
    role = "radio" if board == "s3" else "radio-r8"
    out = os.path.join(RADIO_PKG, ".build", "xtensa-esp-unknown-elf")
    description = dict(
        version=SOSIMAGE_SCHEMA_VERSION, name=role, package=RADIO_PKG,
        out=out, region={"base": RADIO_REGIONS[board],
                         "len": RADIO_REGION_LEN},
        stack=STACK_LEN, slot=RADIO_SLOT,
        stagger={"index": 0, "processes": 1},
        inputs=[{"name": "radioconfig", "path": RADIO_CONFIG},
                {"name": "wificred", "path": RADIO_STUB},
                {"name": "radiostage", "path": RADIO_STAGE_SCAN}])
    path = os.path.join(out, f"{role}.process.json")
    _write_json(path, description)
    env = _blade_env(clang, lld)
    try:
        _run_sosimage(packager, ["package", profile, path], env=env)
        with open(os.path.join(RADIO_PKG, "Saw.toml"), "rb") as f:
            manifest = tomllib.load(f)
        native = manifest["native"]["xtensa-esp-unknown-elf"]
        built_dir = os.path.join(out, role)
        objects = [os.path.join(built_dir, "svc-radio-esp32s3.o")]
        objects += sorted(glob.glob(os.path.join(
            built_dir, "svc-radio-esp32s3.native*.o")))
        for source in native["c-sources"]:
            stem = os.path.splitext(os.path.basename(source))[0]
            objects += glob.glob(os.path.join(
                built_dir, "native", "svc-radio-esp32s3", f"*-{stem}.o"))
        archives = [os.path.normpath(os.path.join(RADIO_PKG, a))
                    for a in native["archives"]]
        bindir = os.path.dirname(clang)
        inputs = radiolink.Inputs(
            RADIO_PKG, os.path.join(out, f"{role}.ld"), objects, archives,
            espressif_dir, os.path.join(board_build, "radio", role), bindir,
            radiolink.read_list(os.path.join(RADIO_PKG,
                                             "provide_overrides.txt")),
            radiolink.entry_names(os.path.join(RADIO_PKG, "src", "entries.c")),
            list(radiolink.FLOOR),
            elf=os.path.join(built_dir, "svc-radio-esp32s3.elf"),
            limits=(RADIO_SLOT["len"], RADIO_REGION_LEN),
            tables_c=os.path.join(RADIO_PKG, "src", "tables.c"),
            linked=os.path.realpath(os.path.join(REPO_ROOT, ".espressif")),
            supplicant=radiolink.supplicant_stems(RADIO_PKG))
        built = inputs
    except Exception as e:
        built = e
    _RADIO_BUILT[board] = built
    if isinstance(built, Exception):
        raise built
    return built


def _radio_config_refused(packager, profile, clang, lld, name, path,
                          stage=None):
    """Build the radio package as the process `radio-config-NAME` with
    `radioconfig` the file at `path` (or, when `stage` is given, with
    `radiostage` that file and `radioconfig` the Canadian one), which must be
    refused: answers the
    builder's message, or None when the package built. The build goes where
    the radio's own does, one at a time (Blade writes its lock beside the
    manifest), under a role of its own, so it leaves the radio's image alone."""
    with _RADIO_BUILD_LOCK:
        _radio_espressif()
        role = f"radio-config-{name}"
        out = os.path.join(RADIO_PKG, ".build", "xtensa-esp-unknown-elf")
        description = dict(
            version=SOSIMAGE_SCHEMA_VERSION, name=role, package=RADIO_PKG,
            out=out, region={"base": RADIO_REGIONS["s3"],
                             "len": RADIO_REGION_LEN},
            stack=STACK_LEN, slot=RADIO_SLOT,
            stagger={"index": 0, "processes": 1},
            inputs=[{"name": "radioconfig",
                     "path": RADIO_CONFIG if stage else path},
                    {"name": "wificred", "path": RADIO_STUB},
                    {"name": "radiostage", "path": stage or RADIO_STAGE}])
        _write_json(os.path.join(out, f"{role}.process.json"), description)
        env = _blade_env(clang, lld)
        try:
            _run_sosimage(packager, ["package", profile,
                                     os.path.join(out, f"{role}.process.json")],
                          env=env)
        except ToolError as e:
            return str(e)
        return None


def _radio_env_build(packager, profile, clang, lld, name, variables):
    """Build the radio package as the process `radio-env-NAME` with its
    `wificred` taken from the environment `variables` give (a build of the
    radio's own, with the credentials of those variables when it holds them),
    and answer what is wrong with it as a sentence, or None: the builder must
    say where the input came from and print no value, no file it wrote may hold
    a value but the input's own module (0600), the compiler's cache and
    Blade's store of objects, which the build gets directories of its own for,
    may hold none, and the linked ELF holds none, since nothing reads them
    yet."""
    secrets = [v for k, v in variables.items()
               if k in ("SAWOS_WIFI_SSID", "SAWOS_WIFI_PASSPHRASE")]
    with _RADIO_BUILD_LOCK:
        _radio_espressif()
        role = f"radio-env-{name}"
        out = os.path.join(RADIO_PKG, ".build", "xtensa-esp-unknown-elf")
        cache = os.path.join(REPO_ROOT, ".build", "wifi-sawc-cache", role)
        description = dict(
            version=SOSIMAGE_SCHEMA_VERSION, name=role, package=RADIO_PKG,
            out=out, region={"base": RADIO_REGIONS["s3"],
                             "len": RADIO_REGION_LEN},
            stack=STACK_LEN, slot=RADIO_SLOT,
            stagger={"index": 0, "processes": 1},
            inputs=[{"name": "radioconfig", "path": RADIO_CONFIG},
                    {"name": "wificred", "path": RADIO_STUB, "env": "wifi"},
                    {"name": "radiostage", "path": RADIO_STAGE}])
        path = os.path.join(out, f"{role}.process.json")
        _write_json(path, description)
        env = _apart(_blade_env(clang, lld))
        env.update(_wifi_caches(cache))
        env.update(variables)
        shutil.rmtree(os.path.join(out, f"{role}.inputs"), ignore_errors=True)
        stdout, stderr = _run_sosimage_said(packager, ["package", profile, path],
                                            env=env)
        want = (f"{role}: input wificred from the environment" if secrets
                else f"{role}: input wificred is the stub "
                     "(SAWOS_WIFI_SSID not set)")
        if want not in stdout.splitlines():
            return f"the builder did not print {want!r}; it printed {stdout!r}"
        kept = os.path.join(out, f"{role}.inputs", "wificred", "lib.saw")
        for text, stream in ((stdout, "standard output"),
                             (stderr, "standard error")):
            if any(x in text for x in secrets):
                return f"the builder printed a secret on its {stream}"
        held = _cached_secret(cache, secrets)
        if held:
            return held
        for entry in sorted(os.listdir(out)):
            if not entry.startswith(f"{role}."):
                continue
            where = os.path.join(out, entry)
            files = [where] if os.path.isfile(where) else [
                os.path.join(d, f) for d, _s, fs in os.walk(where)
                for f in fs]
            for file in files:
                if file == kept:
                    continue
                with open(file, "rb") as fh:
                    data = fh.read()
                if any(x.encode() in data for x in secrets):
                    return (f"the build wrote a secret to "
                            f"{os.path.relpath(file, REPO_ROOT)}")
        if secrets:
            if not os.path.isfile(kept):
                return "the builder wrote no module wificred"
            if os.stat(kept).st_mode & 0o777 != 0o600:
                return f"the module wificred is not 0600"
            with open(kept, "rb") as fh:
                if secrets[0].encode() not in fh.read():
                    return "the module wificred does not hold the SSID"
        elf = os.path.join(out, role, "svc-radio-esp32s3.elf")
        with open(elf, "rb") as fh:
            data = fh.read()
        if any(x.encode() in data for x in secrets):
            return "the radio's ELF holds a secret, which nothing reads yet"
        # The radio is built at -Oz, so only the line of the branch this
        # build takes survives: the configured one when the environment gave
        # credentials, the stub's otherwise.
        line = (b"radio: credentials configured" if secrets
                else b"radio: credentials stub")
        if line not in data:
            return f"the radio's ELF lacks {line.decode()!r}"
        return None


def _radio_compile(clang, src, obj, windowed):
    """Compile a fixture as the image builder compiles a package's C: the
    board's chip and features, windowed or not."""
    features = ["-windowed" if not windowed else "+windowed", "-fp", "-loop",
                "-mac16", "-bool"]
    cmd = [clang, "--target=xtensa-esp-unknown-elf", "-mcpu=esp32s3"]
    for feature in features:
        cmd += ["-Xclang", "-target-feature", "-Xclang", feature]
    cmd += ["-ffreestanding", "-fno-builtin", "-ffunction-sections",
            "-fdata-sections", "-nostdlib", "-O2", "-c", src, "-o", obj]
    _run(cmd)
    return obj


def _radio_replace(objects, stem, new):
    """`objects` with the one whose name ends `-STEM.o` replaced by `new`."""
    out = [new if o.endswith(f"-{stem}.o") else o for o in objects]
    if out == objects:
        raise ToolError(f"the radio link has no object -{stem}.o")
    return out


def _radio_script(mutant, base, scratch, edit_radio, script=None,
                  edit_script=None):
    """Give `mutant` a script chain of its own: the radio's `radio.ld` as
    `edit_radio` changes its text, and, when `script` is a ROM script's name,
    that script as `edit_script` changes the pinned text, INCLUDEd from its
    copy by an absolute path."""
    with open(os.path.join(RADIO_PKG, "radio.ld")) as f:
        text = f.read()
    if script is not None:
        pinned = os.path.join(base.espressif, "esp-idf", "components",
                              "esp_rom", "esp32s3", "ld", script)
        with open(pinned) as f:
            changed = edit_script(f.read())
        copy = os.path.join(scratch, script)
        with open(copy, "w") as f:
            f.write(changed)
        text = re.sub(r'(?m)^INCLUDE "[^"]*/' + re.escape(script) + '"$',
                      lambda m: f'INCLUDE "{copy}"', text)
    if edit_radio is not None:
        text = edit_radio(text)
    radio_ld = os.path.join(scratch, "radio.ld")
    with open(radio_ld, "w") as f:
        f.write(text)
    with open(base.script) as f:
        process = f.read()
    mutant.script = os.path.join(scratch, "radio-process.ld")
    with open(mutant.script, "w") as f:
        f.write(process.replace(os.path.join(RADIO_PKG, "radio.ld"),
                                radio_ld))


def _radio_mutant(which, base, clang, scratch):
    """The inputs of the fixture `which`: the radio's own with one slip, so
    that one check of `radiolink.check` must refuse them."""
    os.makedirs(scratch, exist_ok=True)
    bindir = base.bindir
    mutant = base.copy(elf=None, scratch=os.path.join(scratch, "check"))
    if which in ("undefined_live", "undefined_dead"):
        # A stub the link needs left out: its symbol made local to the unit.
        # `puts` is called by live code; the other is named by a function
        # nothing reaches, which only the link without --gc-sections reports.
        name = ("puts" if which == "undefined_live"
                else "ieee80211_vnd_mesh_quick_get")
        obj = os.path.join(scratch, "stubs.o")
        stubs = [o for o in base.objects if o.endswith("-stubs.o")][0]
        _run([os.path.join(bindir, "llvm-objcopy"),
              f"--localize-symbol={name}", stubs, obj])
        mutant.objects = _radio_replace(base.objects, "stubs", obj)
    elif which == "floor":
        obj = _radio_compile(clang, os.path.join(RADIO_FIXTURES,
                                                 "no_entries.c"),
                             os.path.join(scratch, "no_entries.o"), True)
        mutant.objects = _radio_replace(base.objects, "entries", obj)
    elif which == "putc_late":
        # An entries unit that makes a library call before it installs the
        # ROM's character output: only the order of its calls is read.
        mutant.entries = radiolink.entry_names(
            os.path.join(RADIO_FIXTURES, "putc_late.c"))
    elif which == "ble_script":
        ble = os.path.join(RADIO_FIXTURES, "esp32s3.rom.ble_50.ld")
        _radio_script(mutant, base, scratch,
                      lambda text: text + f'INCLUDE "{ble}"\n')
    elif which == "script_missing":
        _radio_script(mutant, base, scratch, lambda text: "".join(
            line for line in text.splitlines(True)
            if "esp32s3.rom.version.ld" not in line))
    elif which in ("script_edited", "script_unread", "table_word"):
        # A pinned script copied and changed: by a blank line (still the same
        # statements), by a line no pattern reads, and by a table word at
        # another address than the ROM's, which the script and the ELF agree
        # on.
        name, edit = {
            "script_edited": ("esp32s3.rom.api.ld", lambda t: t + "\n"),
            "script_unread": ("esp32s3.rom.bt_funcs.ld",
                              lambda t: t + 'ASSERT(1, "unread");\n'),
            "table_word": ("esp32s3.rom.ld", lambda t: t.replace(
                "g_osi_funcs_p = 0x3fcef940;",
                "g_osi_funcs_p = 0x3fcef944;")),
        }[which]
        _radio_script(mutant, base, scratch, None, name, edit)
    elif which == "floor_outside":
        mutant.elf_patch = ("ppTask", 0x3FC8_0000)
    elif which == "knocked":
        mutant.elf_patch = ("ieee80211_add_rates", 0x4000_0000)
    elif which == "elf_differs":
        other = os.path.join(scratch, "other.elf")
        with open(base.elf, "rb") as f:
            data = bytearray(f.read())
        data[-1] ^= 1
        with open(other, "wb") as f:
            f.write(data)
        mutant.elf = other
    elif which == "member_abi":
        # An archive member LLVM built call0: no `.xtensa.info` at all.
        obj = _radio_compile(clang, os.path.join(RADIO_FIXTURES, "call0.c"),
                             os.path.join(scratch, "call0.o"), False)
        archive = os.path.join(scratch, "call0.a")
        if os.path.exists(archive):
            os.remove(archive)
        _run([os.path.join(bindir, "llvm-ar"), "rcs", archive, obj])
        mutant.archives = base.archives + [archive]
    elif which == "not_entry":
        obj = _radio_compile(clang, os.path.join(RADIO_FIXTURES, "naked.c"),
                             os.path.join(scratch, "naked.o"), True)
        mutant.objects = base.objects + [obj]
    elif which == "archive_outside":
        copy = os.path.join(scratch, "libcoexist.a")
        shutil.copyfile([a for a in base.archives
                         if a.endswith("libcoexist.a")][0], copy)
        mutant.archives = [copy if a.endswith("libcoexist.a") else a
                           for a in base.archives]
    elif which == "pin_unreadable":
        pin_root = os.path.join(scratch, "pin")
        os.makedirs(pin_root, exist_ok=True)
        with open(os.path.join(pin_root, "espressif.pin"), "w") as f:
            f.write("idf_tag v5.4.1\n")
        mutant.pin_root = pin_root
    elif which == "table_missing":
        with open(base.tables_c) as f:
            text = f.read()
        mutant.tables_c = os.path.join(scratch, "tables.c")
        with open(mutant.tables_c, "w") as f:
            f.write(text.replace("_env_is_chip;", "_env_is_not;"))
    elif which == "provide":
        obj = _radio_compile(clang, os.path.join(RADIO_FIXTURES, "provide.c"),
                             os.path.join(scratch, "provide.o"), True)
        mutant.objects = base.objects + [obj]
    elif which == "rom_value":
        mutant.elf_patch = ("ppEnqueueRxq", 0x4000_5599)
    elif which == "call0":
        obj = _radio_compile(clang, os.path.join(RADIO_FIXTURES, "call0.c"),
                             os.path.join(scratch, "call0.o"), False)
        mutant.objects = base.objects + [obj]
    elif which == "orphan":
        obj = _radio_compile(clang, os.path.join(RADIO_FIXTURES, "orphan.c"),
                             os.path.join(scratch, "orphan.o"), True)
        mutant.objects = base.objects + [obj]
    elif which in ("no_fragments", "misplaced"):
        # The link run where the fragments the builder writes are empty, or
        # send the `.iram1` inputs to `.rodata`: a directory with the
        # package's relative neighbours, so the scripts' paths still resolve.
        iram = ".wifi0iram .wifi0iram.* .wifirxiram.* .wifislprxiram.* " \
               ".wifislpiram.* .wifiorslpiram.* .wifiextrairam.* .coexiram.*"
        fragments_for = {
            "no_fragments": ("", "", ""),
            "misplaced": (f"*({iram})", "*(.rodata_wlog_* .iram1 .iram1.*)",
                          "*(.dram1 .dram1.*)"),
        }[which]
        top = os.path.join(scratch, "tree")
        package = os.path.join(top, "a", "b")
        fragments = os.path.join(package, ".build", "sos-fragments")
        os.makedirs(fragments, exist_ok=True)
        for part, lines in zip(("text", "rodata", "data"), fragments_for):
            with open(os.path.join(fragments, f"{part}.ld"), "w") as f:
                f.write(lines + "\n" if lines else "")
        for link, target in ((".espressif", base.linked or base.espressif),
                             ("hal", os.path.join(REPO_ROOT, "hal"))):
            at = os.path.join(top, link)
            if not os.path.islink(at):
                os.symlink(target, at)
        mutant.package = package
    elif which == "log_rule_misses":
        # The filter's rule asked for a longer run of conversions than a MAC
        # address has, so the archives' formats pass.
        mutant.log_flags = ["-DRADIO_LOG_MAC_RUN=7"]
    elif which == "log_format_missed":
        # A library format that prints a MAC address with more between the
        # conversions than the rule reads across.
        mutant.log_formats = ["peer " + "%02x,,,,,," * 5 + "%02x"]
    elif which in ("fold_missing", "fold_missing_link", "fold_missed"):
        # The files the link reads, made by a fold that does nothing (the
        # archives as Espressif ships them) or by one that skips libphy: a
        # tree the way `misplaced` makes one, whose `.espressif` is that
        # directory, and the archives of it. The skipping fold is the
        # check's own too, so check 6 holds the files to it and check 8, which
        # reads GNU ld's meaning off the pinned archives, is what finds the
        # words left in place.
        pin = espressif.read_pin(REPO_ROOT)
        if which == "fold_missed":
            def fold(data, what):
                return data if "libphy" in what \
                    else espressif.folded(data, what)
            mutant.fold = fold
        else:
            def fold(data, what):
                return data
        linked = os.path.join(scratch, "linked")
        espressif.derive(base.espressif, pin, linked, fold)
        top = os.path.join(scratch, "tree")
        package = os.path.join(top, "a", "b")
        os.makedirs(os.path.join(package, ".build"), exist_ok=True)
        fragments = os.path.join(package, ".build", "sos-fragments")
        if not os.path.isdir(fragments):
            shutil.copytree(os.path.join(base.package, ".build",
                                         "sos-fragments"), fragments)
        for link, target in ((".espressif", linked),
                             ("hal", os.path.join(REPO_ROOT, "hal"))):
            at = os.path.join(top, link)
            if not os.path.islink(at):
                os.symlink(target, at)
        home = os.path.realpath(base.linked)
        mutant.package = package
        mutant.linked = linked
        mutant.archives = [
            os.path.join(linked, os.path.relpath(os.path.realpath(a), home))
            for a in base.archives]
    elif which == "table_member":
        mutant.table_patch = ("g_coex_adapter_funcs", "_env_is_chip",
                              0x4200_0000)
    elif which == "table_entry":
        mutant.table_patch = ("g_wifi_osi_funcs", "_semphr_take", 0x4200_0000)
    elif which == "table_stub":
        mutant.table_patch = ("g_wifi_osi_funcs", "_env_is_chip", 0x4200_0000)
    elif which == "pin_byte":
        copy = os.path.join(scratch, "espressif")
        if os.path.exists(copy):
            shutil.rmtree(copy)
        shutil.copytree(base.espressif, copy)
        victim = os.path.join(copy, "esp32-wifi-lib", "esp32s3", "libpp.a")
        # One bit of the first member header's date field: the archive reads
        # the same, and its digest does not.
        with open(victim, "r+b") as f:
            f.seek(8 + 16)
            byte = f.read(1)
            f.seek(8 + 16)
            f.write(bytes([byte[0] ^ 0x01]))
        mutant.espressif = copy
        mutant.archives = [victim if a.endswith("libpp.a") else a
                           for a in base.archives]
    else:
        raise ToolError(f"no radio fixture {which!r}")
    return mutant


# The first line the ESP32-S3's mask ROM prints.
ESP32S3_ROM_LINE = "ESP-ROM:esp32s3-20210327"

# What the kernel of the PSRAM board prints once its memory is up, and what the
# ROM sends the flash on every boot, the one command it is to see.
PSRAM_UP_LINE = ("SOS-S3: psram 8 MiB at 0x3d000000, MR0=0x28 MR1=0x0d "
                 "MR2=0x93 MR3=0x20, read-back ok")
FLASH_ROM_COMMANDS = ["0xab"]


def _on_r8(case):
    """A case of the ESP32-S3 again on the PSRAM board: the same image, under
    a kernel whose `memory_init` brings the PSRAM up before the banner's next
    line, so it asserts that line first. A harness kernel of a case's own calls
    no `memory_init` and prints none. The flash decodes the ROM's one command
    and nothing the kernel sends."""
    out = list(case.get("expect_out", ()))
    if case.get("src") in (os.path.join(KERNEL_DIR, "main.saw"),
                       os.path.join(TESTS_DIR, "stack_peak.saw")):
        at = out.index("{banner}") + 1 if "{banner}" in out else 0
        out.insert(at, PSRAM_UP_LINE)
    return dict(case, name=case["name"] + casefiles.R8_SUFFIX, board="r8",
                expect_out=out, flash_commands=FLASH_ROM_COMMANDS)


def _on_esp32(case):
    """A case as the ESP32 prints it. One that states no clock key boots at the
    default one, and a kernel that calls `clock_init` prints the switch's line
    first, after the ROM's. The shipping kernel (`main.saw`) then also seeds,
    so its unseeded line is held absent."""
    src = case.get("src")
    if "clock" in case or not src or not os.path.isfile(src):
        return case
    with open(src) as f:
        if "clock_init" not in f.read():
            return case
    want = case.get("expect_out", [])
    at = 1 if want and want[0] == "{rom}" else 0
    lines = _esp32_clock_lines(ESP32_DEFAULT_KEYS[0], 0)
    case = dict(case, expect_out=want[:at] + lines + want[at:])
    if os.path.basename(src) == "main.saw":
        case["expect_regex"] = [*case.get("expect_regex", ()),
                                r"(?s)\A(?:(?!SOS: random unseeded).)*\Z"]
    return case


def _board_cases(target):
    """The cases of an Xtensa smoke, each as its board runs it: the ESP32's,
    or the ESP32-S3's and then its PSRAM board's. A case both S3 boards have
    runs on the second as `_on_r8` makes it."""
    cases = _tree_cases()
    if target == "esp32":
        return [_on_esp32(c) for c in cases.board_rows("esp32")]
    own = cases.board_rows("esp32s3")
    names = {c["name"] for c in own}
    return own + [_on_r8(c) if c["name"] in names else dict(c, board="r8")
                  for c in cases.board_rows("esp32s3-r8")]


def _s3_boots(name):
    """Whether the ESP32-S3 smoke boots the case. The gate's cases and the
    PSRAM board's copies are the thinned ones; every other case exists for the
    board alone."""
    cases = _tree_cases()
    thinned = name in cases.rows["gate"] or name.endswith(casefiles.R8_SUFFIX)
    return (not thinned or name in cases.boots["esp32s3"]
            or name in cases.boots["esp32s3-r8"])


def _xtensa_checks_only(case):
    """Whether the board smoke makes no image of the case: it is the check of
    a table, a fixture or the radio's link, or is built by `--emit-flash`
    alone."""
    return bool(case.get("board_only") or case.get("espressif")
                or case.get("radio_link") or case.get("iram_mutant")
                or case.get("isa_mutant") or case.get("clock_mutant")
                or case.get("esptool_refusals") or "clock_registers" in case)


def _xtensa_smoke(target, wanted, emit=None, emit_out=None, emit_clock=None,
                  emit_flash=None, emit_console=None, emit_prof=None,
                  emit_hot=None, full=False, jobs=1):
    """The Xtensa board smoke: call0, the `Flat` tier, on the board `target`,
    `esp32s3` (with its `esp32s3-r8` variant) or `esp32`. Returns the
    process exit status. `wanted` is the `--case` names (underscored), or
    empty for the smoke's own (what `tests/cases/smoke.toml` names, and every
    case that exists for the board alone); `full` boots every case. A case that
    is not booted is built and linked, and its image checked. `emit`, a case
    name, builds that case's board image into `emit_out` instead of running anything, at the clock key
    `emit_clock` when one is given (`--clock`) and at the case's own
    otherwise, and the same way at the flash key `emit_flash` (`--flash`)
    and the console key `emit_console` (`--console`), the profile key
    `emit_prof` (`--prof`) and `emit_hot` (`--hot`), the groups of the kernel's
    hot path linked in IRAM.

    It is not part of `make sos-test`: `make sos-smoke-esp32s3` runs it
    against the Espressif QEMU, beside the C3's smoke and on the same terms.
    What it shares with the gate: the gate's cases that `smoke.toml` has the
    board build, the image builder and the descriptions it reads,
    the `boot_flags`/`needs_region_table` predicates, `_build_blade` and
    `_check`. What it does not: its build directory, `.build/esp32s3/sos`,
    and its run path, a flash image booted through the ROM under Espressif's
    QEMU, one case at a time. The builder writes the flash image and holds
    every resident image in it to its slot; `--emit-flash`'s last step,
    trimming the board image to its length and printing its checksum and the
    `esptool` line, stays here.

    Two kinds of case, one list:
      * the kernel on its own: boot to the banner, a fault taken in kernel
        mode, and harness kernels that enter user mode on a hand-assembled
        payload from `tests/xtensa/` (a syscall round trip; the tick taken from
        user mode, pending in the kernel, and polled at a preemption point; a
        device line through the interrupt matrix), and one kernel driving the
        HAL's CPU interrupt table directly;
      * real processes: the gate's own cases, and the board's own, whose root and child packages Blade builds for this board's triple and
        the image builder stitches in as it does on the gate. Their kernel
        source, packages and assertions are the gate's, formatted for this
        board by `expectations(ESP32S3_ARCH)` and judged by `_check`. Two
        more are this board's own, on the shipping kernel the same way.

    The verdict is read twice. The kernel ends the emulator through
    semihosting with its status (`hal.exit_pass`/`exit_fail`, `kernel_fault`),
    so the exit status is asserted; and it prints a verdict line first, so the
    transcript is asserted in order as well. A run that never reaches the
    door is killed at the deadline and fails.

    Each image is built at its build keys: three modules the HAL imports and
    the runner maps to a directory under `hal/xtensa-esp32s3/keys/`, the CPU
    clock (`"clock"`, `rom` unless a case says otherwise; ABI.md §14), how
    the cache reads the flash (`"flash_key"`, `rom` unless a case says
    otherwise; ABI.md §18d) and the console's stall count
    (`"console_stall"`, off unless a case asks); and
    the PSRAM command layer's fault build (`"psram_fault"`, `mspi.c` with
    `-DSOS_PSRAM_FAULT`; ABI.md §16e). A key changes the kernel's compile, so
    each combination the cases use is its own profile, with its own build
    directory; `rom` with the rest off is `.build/esp32s3/sos`, and its
    images are the bytes they are without the keys.

    A PSRAM harness's case (`"psram"`) gets its description written beside
    its image (`_psram_case_asm`) and boots with the part's PSRAM, an eFuse
    file and the flash model's trace (`boot_args`); every image is held to
    `check_iram` and `check_psram_fault` once linked. A case with
    `"iram_mutant"` boots nothing: it runs `check_iram` on the command layer
    with one slip added (`iram_mutant`).

    A case marked `"board_only"` (with its reason) is built only by
    `--emit-flash`: the smoke prints the reason and runs nothing for it. A
    case marked `"read_only_probe"` has its source held to
    `check_read_only_probe` before it is built.

    Every board fact below was derived from the running emulator and is
    recorded with its probe in hal/xtensa-esp32s3/ABI.md.
    """
    import glob
    import hashlib

    esp32 = target == "esp32"
    arch = ESP32_ARCH if esp32 else ESP32S3_ARCH
    dirs = arch_dirs(arch)
    hal_name = "xtensa-esp32" if esp32 else "xtensa-esp32s3"
    board_hal = os.path.join(HAL_DIR, hal_name)
    board_build = dirs["build"]
    board_tests = dirs["tests"]
    board_triple = arch["triple"]
    flash_bytes = ESP32_FLASH_BYTES if esp32 else ESP32S3_FLASH_BYTES
    flash_ibus = ESP32_FLASH_IBUS if esp32 else ESP32S3_FLASH_IBUS
    flash_dbus = ESP32_FLASH_DBUS if esp32 else ESP32S3_FLASH_DBUS
    flash_window = ESP32S3_FLASH_WINDOW
    magic_offset = ESP32S3_MAGIC_OFFSET
    magic = ESP32S3_MAGIC
    timeout_s = ESP32S3_TIMEOUT_S
    linker_script = "esp32.ld" if esp32 else "esp32s3.ld"
    # The machine the emulator is asked for, and the board's own words in
    # what it prints: the ROM's first line, the kernel's banner and the
    # prefix of its stops and faults.
    machine = target
    stop_prefix = "SOS-E32:" if esp32 else "SOS-S3:"

    qemu, clang, lld = _esp32s3_tools()

    os.makedirs(board_build, exist_ok=True)

    def cc(src, obj, extra=()):
        _run([clang, f"--target={board_triple}", *arch["cc_args"], "-nostdlib",
              *extra, "-c", src, "-o", obj])
        return obj

    # The build keys. Each names a module the HAL imports, and each value a
    # directory under `keys/` holding that module for the value; the board's
    # `[keys]` lists them. The clock keys that write share `s3clockkit`
    # (`keys/clock-common`), mapped for every image and compiled only into
    # one whose key imports it (`_esp32s3_module_paths`).
    clock_keys = _board_key_values(hal_name, "clock")
    # The ESP32's harness kernels that move a timer limit map a clock key of
    # their own (`hal/xtensa-esp32/keys/clock-test-*`), which no image chooses.
    harness_clocks = (("test-far", "test-behind", "test-far-pll80",
                       "test-far-pll160", "test-far-pll240", "test-bad-ratio",
                       "test-bad-speed", "test-slow-found", "test-slow-bbpll",
                       "test-slow-final")
                      if esp32 else ())
    # The ESP32 has no flash key: the ROM's header sets how the flash is read.
    flash_keys = ("rom",) if esp32 else _board_key_values(hal_name, "flash")
    # The clock key an image that states none is built at.
    default_clock = ESP32_DEFAULT_KEYS[0] if esp32 else ESP32S3_DEFAULT_KEYS[0]
    console_keys = _board_key_values(hal_name, "console")
    prof_keys = _board_key_values(hal_name, "prof")
    stats_keys = _board_key_values(hal_name, "stats")
    # The LDO settings from the eFuse, for every image: plain Saw that only
    # an image whose source imports it compiles.
    s3_dbias_dir = os.path.join(board_hal, "dbias", "src")

    def variant(case):
        """A case's build keys: its clock, whether the console counts its
        stalls, whether the PSRAM's command layer is its fault build
        (`psram_fault`, `mspi.c` compiled with `-DSOS_PSRAM_FAULT`), whether
        its board is `esp32s3-r8` (`board`, `"r8"`), its flash key
        (`flash_key`, `rom` unless a case says otherwise) and its console
        key (`console`, `rom` unless a case says otherwise), its profile key
        (`prof`, `off`), its hot key (`hot`: None, the board's default,
        for a kernel that is the shipping one or boots like it, and `none` for
        a harness kernel, which does not hold the functions the lists name)
        and its stats key (`stats`, `off`)."""
        hot = case.get("hot")
        if hot is None and os.path.basename(case.get("src", "")) not in (
                "main.saw", "stack_peak.saw", "psram_stress.saw",
                "tick_cost.saw", "tick_stages.saw", "syscall_stages.saw"):
            hot = "none"
        return (case.get("clock", default_clock), case.get("console_stall") or False,
                bool(case.get("psram_fault")), case.get("board") == "r8",
                case.get("flash_key", "rom"), case.get("console", "rom"),
                case.get("prof", "off"), hot, case.get("stats", "off"))

    def variant_arch(key):
        """The arch entry an image at these keys builds under: its board's,
        with a build directory of the keys' own unless they are the
        board's defaults."""
        clock, stall, fault, r8, flash, console, prof, hot, stats = key
        board = ESP32S3_R8_ARCH if r8 else arch
        if (clock, stall, fault, flash, console, prof, hot, stats) == (
                default_clock, False, False, "rom", "rom", "off", None, "off"):
            return board
        tag = (f"{board['build_tag']}-{clock}" + ("-stalldiag" if stall == "diag" else "-stall" if stall else "")
               + ("-fault" if fault else "")
               + (f"-flash-{flash}" if flash != "rom" else "")
               + (f"-console-{console}" if console != "rom" else "")
               + (f"-prof-{prof}" if prof != "off" else "")
               + (f"-hot-{hot}" if hot is not None else "")
               + (f"-stats-{stats}" if stats != "off" else ""))
        return dict(board, build_tag=tag)

    def case_arch(case):
        """The arch entry a case's image is built and judged under."""
        return variant_arch(variant(case))

    def mspi_object(key):
        """The PSRAM command layer's object for an image at these keys."""
        if python_path:
            return os.path.join(board_build, "mspi.o")
        return os.path.join(arch_dirs(variant_arch(key))["build"], "mspi.o")

    module_paths = _esp32_module_paths if esp32 else _esp32s3_module_paths

    def kernel_obj(name, src, key):
        obj = os.path.join(board_build, f"{name}.kernel.o")
        paths = []
        for path in module_paths(key):
            paths += ["--module-path", path]
        _run(tc().sawc() + [src, "-o", obj, "-Oz",
                            "--freestanding", "--no-hidden-alloc",
                            "--runtime-provider",
                            "--target", board_triple, *paths])
        return obj

    def elf_symbols(data):
        """Every named symbol in a linked ELF32's symbol table, by value: the
        kernel's linker symbols that bound the images it carries."""
        shoff, = struct.unpack_from("<I", data, 32)
        shentsize, shnum = struct.unpack_from("<HH", data, 46)
        symbols = {}
        for i in range(shnum):
            sh = struct.unpack_from("<10I", data, shoff + shentsize * i)
            if sh[1] != 2:                      # SHT_SYMTAB
                continue
            strtab = struct.unpack_from("<10I", data,
                                        shoff + shentsize * sh[6])[4]
            for at in range(sh[4], sh[4] + sh[5], sh[9]):
                st_name, st_value = struct.unpack_from("<II", data, at)
                start = strtab + st_name
                symbols[data[start:data.index(b"\0", start)].decode()] = \
                    st_value
        return symbols

    def check_in_place(name, data, image):
        """The build's own check that every resident image is linked where
        its bytes sit (spec §5.6): read each image back out of the flash image
        by the kernel's symbols bounding it, and require each executable
        segment linked at the instruction-window address of its own flash
        bytes, each other segment linked in flash at their data-window address
        and not writable, and nothing else linked in flash, a segment with no
        bytes in the image included. A segment linked outside both windows is
        copied into RAM, and the loader judges it. An image the kernel would
        not read through the data window is refused too.
        `user/user.ld` says how the script makes it so; a mismatch names both
        numbers, since the loader would refuse the image at boot."""
        symbols = elf_symbols(data)
        images = []
        if symbols["_payload_data_end"] > symbols["_payload_data_start"]:
            images.append(("root's image", symbols["_payload_data_start"],
                           symbols["_payload_data_end"]))
        i = 0
        while f"_sos_child{i}_start" in symbols:
            images.append((f"child {i}'s image",
                           symbols[f"_sos_child{i}_start"],
                           symbols[f"_sos_child{i}_end"]))
            i += 1
        window = flash_window
        for what, start, end in images:
            if not flash_dbus <= start <= end <= flash_dbus + flash_bytes:
                raise ToolError(
                    f"{name}: {what} is held at {start:#x}..{end:#x}, outside "
                    "the flash data window, where the kernel reads every "
                    "image")
            at = start - flash_dbus
            blob = bytes(image[at:at + (end - start)])
            if len(blob) < 24:
                raise ToolError(f"{name}: {what} at flash {at:#x} is "
                                f"{len(blob)} bytes, shorter than a sosimg "
                                "header")
            magic, _version, count = struct.unpack_from("<IHB", blob, 0)
            if magic != 0x49534F53:             # 'S','O','S','I'
                raise ToolError(f"{name}: {what} at flash {at:#x} is not a "
                                "sosimg")
            hint = ("" if count == 3 else
                    f"; it has {count} segments, and the board's user "
                    "linker scripts link an image for three")
            if len(blob) < 24 + 24 * count:
                raise ToolError(f"{name}: {what}'s segment table runs past "
                                "its end")
            for k in range(count):
                load, off, flen, mlen, flags = struct.unpack_from(
                    "<QIIIB", blob, 24 + 24 * k)
                in_flash = (flash_ibus <= load < flash_ibus + window
                            or flash_dbus <= load < flash_dbus + window)
                if flags & 8:                   # SegFlag.Device: no bytes
                    continue
                if flen == 0 and in_flash:
                    raise ToolError(
                        f"{name}: {what}'s segment {k} has no bytes in the "
                        f"image and is linked in flash, at {load:#x}: its "
                        f"{mlen} bytes are zero-filled at load, which flash "
                        "cannot take, so it must be linked in DRAM")
                if not (flags & 4 or in_flash):
                    continue
                bytes_at = at + off
                if flags & 4:                   # SegFlag.Execute
                    want, where = flash_ibus + bytes_at, "instruction"
                else:
                    want, where = flash_dbus + bytes_at, "data"
                if load != want:
                    raise ToolError(
                        f"{name}: {what}'s segment {k} is linked at "
                        f"{load:#x}, but its bytes sit at flash "
                        f"{bytes_at:#x}, whose {where}-window address is "
                        f"{want:#x}{hint}")
                if flags & 2:                   # SegFlag.Write
                    raise ToolError(f"{name}: {what}'s segment {k} is "
                                    f"writable and linked in flash, at "
                                    f"{load:#x}")

    def flash_image(name, objs, children, board=False, check=True,
                    hot=None, r8=False):
        """Link, then write each loadable segment into a 4 MiB flash image at
        its load address's flash offset (ABI.md §1e), and check the
        direct-boot magic is really there and byte 0 is not an esptool
        header's. Returns the image, the bytes placed, and the offset one past
        the last of them, which is the length a board needs written.

        Every resident image is then held to its slot (`check_in_place`),
        unless `check` is off: a case whose image is a fixture the loader must
        refuse turns it off, and nothing else does.

        A board image is linked with no `simcall` in its stops (`board`), and
        is never booted here: QEMU's runs are the emulator's image."""
        tag = "board" if board else "flash"
        elf = os.path.join(board_build, f"{name}.{tag}.elf")
        flash = os.path.join(board_build, f"{name}.{tag}.bin")
        board_args = ["--defsym=_sos_semihosting=0"] if board else []
        slots = _write_image_slots(arch, children,
                                   os.path.join(board_build, f"{name}.slots"))
        hal = ESP32S3_R8_ARCH["name"] if r8 else "xtensa-esp32s3"
        _write_hot_pieces(packager, hal, hot, slots, objs)
        _run([lld, "-T", os.path.join(board_hal, "kernel", "esp32s3.ld"),
              "--gc-sections", "-L", slots, *board_args, "-o", elf, *objs])
        hot_printed[name] = _run_sosimage(
            packager, ["hot-check", os.path.join(HAL_DIR, hal, "board.toml"),
                       hot or "", elf])
        with open(elf, "rb") as f:
            data = f.read()
        phoff, = struct.unpack_from("<I", data, 28)
        phnum, = struct.unpack_from("<H", data, 44)
        image = bytearray(b"\xff" * flash_bytes)
        used = 0
        end = 0
        for i in range(phnum):
            p_type, offset, _vaddr, paddr, filesz = struct.unpack_from(
                "<5I", data, phoff + 32 * i)
            if p_type != 1 or filesz == 0:      # PT_LOAD with bytes to place
                continue
            if not flash_ibus <= paddr <= flash_ibus + flash_bytes - filesz:
                raise ToolError(f"{name}: a segment loads at {paddr:#x}, "
                                "outside the flash window")
            at = paddr - flash_ibus
            image[at:at + filesz] = data[offset:offset + filesz]
            used += filesz
            end = max(end, at + filesz)
        # Without these two words the mask ROM never enters the image and the
        # run is a silent timeout; checking here turns that into a sentence.
        m0, m1 = struct.unpack_from("<II", image, magic_offset)
        if m0 != magic or m1 != magic:
            raise ToolError(
                f"{name}: flash image lacks the direct-boot magic (read "
                f"{m0:#010x} {m1:#010x}, want {magic:#010x} twice) — check "
                ".magic in hal/xtensa-esp32s3/kernel/esp32s3.ld")
        # 0xE9 at byte 0 is an esptool image header: the ROM would take the
        # image for one and never reach the direct-boot check (ABI.md §2a).
        if image[0] == 0xE9:
            raise ToolError(f"{name}: flash byte 0 is 0xE9, an esptool "
                            "image header; the ROM would not direct-boot it")
        if check:
            check_in_place(name, data, image)
        with open(flash, "wb") as f:
            f.write(image)
        return flash, used, end

    def traced_accesses(path):
        """The device accesses a traced run made, in order, each as (kind,
        address, value), kind "w" for a store and "r" for a load: what QEMU's
        `memory_region_ops_write` and `memory_region_ops_read` events
        report, which is every access to a modelled or unmodelled device
        region and none to RAM. A run traces loads only when its case asks
        (`expect_counter_span`)."""
        found = re.compile(r"memory_region_ops_(write|read) .*addr "
                           r"(0x[0-9a-f]+) value (0x[0-9a-f]+)")
        accesses = []
        with open(path) as f:
            for line in f:
                m = found.search(line)
                if m:
                    accesses.append(("w" if m.group(1) == "write" else "r",
                                     int(m.group(2), 16), int(m.group(3), 16)))
        return accesses

    def traced_stores(path):
        """The device stores a traced run made, in order, each as (address,
        value)."""
        return [(a, v) for kind, a, v in traced_accesses(path) if kind == "w"]

    def check_counter_span(case, accesses):
        """Hold a traced run to its case's `expect_counter_span`: between
        the store `after` and the first store `before` that follows it, the
        loads of the counter register `counter` must span at least
        `at_least` of its counts, the last value read less the first,
        modulo 2^32, and no two loads in a row may be more than
        `step_at_most` counts apart. A wait on a free-running counter makes
        such loads. The run is on the emulator's instruction-counted clock
        (`boot_args`), so neither number moves with the host. Returns (ok,
        reason)."""
        span = case["expect_counter_span"]
        after = ("w", *span["after"])
        before = ("w", *span["before"])
        start = next((i for i, x in enumerate(accesses) if x == after), None)
        if start is None:
            return False, (f"no store of {span['after'][1]:#010x} to "
                           f"{span['after'][0]:#010x}")
        end = next((i for i in range(start, len(accesses))
                    if accesses[i] == before), None)
        if end is None:
            return False, (f"no store of {span['before'][1]:#010x} to "
                           f"{span['before'][0]:#010x} after it")
        read = [v for kind, a, v in accesses[start:end]
                if kind == "r" and a == span["counter"]]
        spanned = (read[-1] - read[0]) % (1 << 32) if read else 0
        if spanned < span["at_least"]:
            return False, (f"the loads of {span['counter']:#010x} between "
                           f"the two stores span {spanned} counts, under "
                           f"{span['at_least']}")
        # The span bounds the wait's threshold from above only to within
        # one pass of its loop: a wait for t counts spans less than t plus
        # the largest step between two loads. So the steps are held too,
        # and a wait shorter than `at_least` less `step_at_most` is red.
        steps = [(b - a) % (1 << 32) for a, b in zip(read, read[1:])]
        if steps and max(steps) > span["step_at_most"]:
            return False, (f"the loads of {span['counter']:#010x} between "
                           f"the two stores step {max(steps)} counts at "
                           f"most, over {span['step_at_most']}")
        return True, ""

    def check_number(want, out):
        """Hold the decimal that follows `want["after"]` in the console to
        `want["at_least"]` .. `want["at_most"]`. With `want["past"]`, a text,
        it is the decimal after the first of those behind `after`, to reach a
        later number on the line. Returns (ok, reason)."""
        at = out.find(want["after"])
        if at >= 0:
            at += len(want["after"])
            if "past" in want:
                at = out.find(want["past"], at)
                at += len(want["past"]) if at >= 0 else 0
        m = re.compile(r"(\d+)").match(out, at) if at >= 0 else None
        if not m:
            return False, f"no decimal after {want['after']!r}"
        v = int(m.group(1))
        if not want["at_least"] <= v <= want["at_most"]:
            return False, (f"{want['after']!r} is followed by {v}, outside "
                           f"{want['at_least']} to {want['at_most']}")
        return True, ""

    def check_spi1_stores(case, stores):
        """Hold a traced run to its case's `expect_spi1_stores`, the whole
        list of (address, value) stores to SPI1's registers (`SPI1_BLOCK`)
        from the kernel's first store on, in order: for a flash read, its
        setup, its one start and the words it puts back, and no store to
        MISC(1) or of a built-in command bit. Returns (ok, reason)."""
        first = next((i for i, x in enumerate(stores)
                      if x == kernel_first_store), None)
        if first is None:
            return False, ("no store of the kernel's: the watchdog key "
                           "`_start` writes first is missing")
        made = [(a, v) for a, v in stores[first:]
                if SPI1_BLOCK[0] <= a < SPI1_BLOCK[1]]
        want = case["expect_spi1_stores"]
        if made == want:
            return True, ""
        at = next((i for i, (x, y) in enumerate(zip(made, want)) if x != y),
                  min(len(made), len(want)))

        def show(pairs):
            return [f"{a:#010x}={v:#010x}" for a, v in pairs]
        return False, (f"the kernel's stores to SPI1 differ from the "
                       f"expected at store {at}: made {show(made[at:at + 4])}"
                       f", expected {show(want[at:at + 4])} ({len(made)} "
                       f"made, {len(want)} expected)")

    def check_uart_stores(case, stores):
        """Hold a traced run to its case's `expect_uart_stores`, the whole
        list of (address, value) stores the kernel made, from its first
        store on and in order, to UART0's registers (`UART0_BLOCK`) other
        than its FIFO, which every console byte stores to: the console key's
        one store of the divisor, and a clock key's put-back of the ROM's
        words. Returns (ok, reason)."""
        first = next((i for i, x in enumerate(stores)
                      if x == kernel_first_store), None)
        if first is None:
            return False, ("no store of the kernel's: the watchdog key "
                           "`_start` writes first is missing")
        made = [(a, v) for a, v in stores[first:]
                if UART0_BLOCK[0] <= a < UART0_BLOCK[1] and a != UART0_FIFO]
        want = case["expect_uart_stores"]
        if made == want:
            return True, ""

        def show(pairs):
            return [f"{a:#010x}={v:#010x}" for a, v in pairs]
        return False, (f"the kernel's stores to UART0 (its FIFO aside) were "
                       f"{show(made)}, not {show(want)}")

    def check_uart_drain(accesses):
        """Hold a traced run's stores to UART_CLKDIV from the kernel's first
        store on each to the drain: after the last console byte before it,
        UART_STATUS and UART_FSM_STATUS were both read, the test the ROM's
        `uart_tx_wait_idle` makes. Returns (ok, reason)."""
        first = next((i for i, (kind, a, v) in enumerate(accesses)
                      if (a, v) == kernel_first_store and kind == "w"), None)
        if first is None:
            return False, ("no store of the kernel's: the watchdog key "
                           "`_start` writes first is missing")
        stores = [i for i, (kind, a, _v) in enumerate(accesses)
                  if i > first and kind == "w" and a == UART0_CLKDIV]
        if not stores:
            return False, "no store to UART_CLKDIV, to hold to a drain"
        for at in stores:
            last = max((i for i in range(at) if accesses[i][0] == "w"
                        and accesses[i][1] == UART0_FIFO), default=-1)
            read = {a for kind, a, _v in accesses[last + 1:at]
                    if kind == "r"}
            missing = [f"{a:#010x}" for a in (UART0_STATUS, UART0_FSM_STATUS)
                       if a not in read]
            if missing:
                return False, (f"UART_CLKDIV was stored with {missing} not "
                               "read since the last console byte: the "
                               "transmitter was not drained first")
        return True, ""

    def check_switch_stores(case, stores):
        """Hold a traced run to its case's `expect_switch_stores`, the whole
        list of (address, value) stores the kernel made, from its first
        store on and in order, to SPI0's registers (`SPI0_BLOCK`), pads 27
        and 28 and their input selects (`SWITCH_PADS`) and the caches'
        freeze words (`SWITCH_FREEZE`): the flash switch's stores between
        its freeze and its unfreeze, and any put-back. Returns (ok,
        reason). The list follows the stores of the caches' mode setting
        (`S3_CACHE_CONFIG_STORES`), which every image makes first."""
        first = next((i for i, x in enumerate(stores)
                      if x == kernel_first_store), None)
        if first is None:
            return False, ("no store of the kernel's: the watchdog key "
                           "`_start` writes first is missing")
        made = [(a, v) for a, v in stores[first:]
                if SPI0_BLOCK[0] <= a < SPI0_BLOCK[1] or a in SWITCH_PADS
                or a in SWITCH_FREEZE]
        lead = len(S3_CACHE_CONFIG_STORES)
        if made[:lead] != S3_CACHE_CONFIG_STORES:
            return False, ("the kernel's first stores to the caches' freeze "
                           "words are not the caches' mode setting's: made "
                           f"{[f'{a:#x}={v:#x}' for a, v in made[:lead]]}")
        made = made[lead:]
        want = case["expect_switch_stores"]
        if made == want:
            return True, ""
        at = next((i for i, (x, y) in enumerate(zip(made, want)) if x != y),
                  min(len(made), len(want)))

        def show(pairs):
            return [f"{a:#010x}={v:#010x}" for a, v in pairs]
        return False, (f"the kernel's stores to SPI0 and the flash's pads "
                       f"differ from the expected at store {at}: made "
                       f"{show(made[at:at + 4])}, expected "
                       f"{show(want[at:at + 4])} ({len(made)} made, "
                       f"{len(want)} expected)")

    def check_stores(case, stores):
        """Hold a traced run to its case's `expect_stores`, (address, value)
        pairs that must appear in this order among the run's stores, others
        between them. Returns (ok, reason)."""
        want = case.get("expect_stores", [])
        at = 0
        for store in stores:
            if at < len(want) and store == want[at]:
                at += 1
        if at < len(want):
            addr, value = want[at]
            return False, (f"no store of {value:#010x} to {addr:#010x} "
                           f"followed the {at} expected before it")
        return True, ""

    def boot(flash, extra=(), case=None):
        # A case's `stdin` is typed at UART0 (`_boot_esp32s3`), as the
        # gate's boards are typed at; `stdin_after` holds the typing back
        # until the console has printed that text.
        case = case or {}
        if case.get("net"):
            # The peer, and the machine paused until its netdev connects: the
            # gate's `_run_net_qemu`, over this machine's command line. It
            # answers the peer's log too, which `_judge_boots` holds to
            # `expect_peer`.
            status, out, timed_out, peer = _run_net_qemu(
                qemu, None, None, case["net"], netpeer, None, case,
                command=lambda port, fd: _net_command_esp32s3(
                    qemu, flash, extra, machine, port, fd))
            return out, (None if timed_out else status), peer
        out, status = _boot_esp32s3(qemu, flash,
                                    _case_timeout(case, timeout_s), extra,
                                    feed=case.get("stdin"),
                                    at_once=case.get("stdin_at_once", False),
                                    feed_after=case.get("stdin_after"),
                                    machine=machine,
                                    dialogue=case.get("dialogue"))
        return out, status, None

    # Whether the smoke boots the case: the ESP32's builds what it boots.
    boots = (lambda name: True) if esp32 else _s3_boots
    cases = _board_cases(target)
    # The ones with processes to build, which the image builder is asked about.
    process_cases = [c for c in cases
                     if any(c.get(key) for key in ("root_pkg", "children",
                                                   "image_file"))]
    for case in cases:
        if case.get("tier", arch["tier"]) != arch["tier"]:
            print(f"{RED}{case['name']} is isolated-only: "
                  f"{case['tier_reason']}{RESET}", file=sys.stderr)
            return 1

    # `--case` narrows the run, as on the gate, and only the named cases'
    # packages are built. `--emit-flash` names exactly one.
    if emit is not None:
        wanted = [emit]
    # `--case product` names the product phase (`_product_rows_xtensa`),
    # which a run that builds a board image leaves out. The phase builds the
    # template's image for the board.
    run_product = (emit is None
                   and (not wanted or PRODUCT_PHASE in wanted))
    only_product = (bool(wanted)
                    and all(w == PRODUCT_PHASE for w in wanted))
    wanted = [w for w in wanted if w != PRODUCT_PHASE]
    if only_product:
        cases = []
        process_cases = []
    if wanted:
        names = [c["name"] for c in cases]
        unknown = [w for w in wanted if w not in names]
        if unknown:
            print(f"{RED}unknown --case for --board {target}: "
                  f"{', '.join(unknown)}; known: {', '.join(names)}{RESET}",
                  file=sys.stderr)
            return 2
        cases = [c for c in cases if c["name"] in wanted]
        process_cases = [c for c in process_cases if c["name"] in wanted]
    # `--clock`, `--flash`, `--console`, `--prof` and `--hot` give the one
    # emitted image its clock, flash, console, profile and hot keys. The
    # ESP32's header sets how its flash is read, so it has no flash key.
    if esp32 and emit_flash is not None:
        print(f"{RED}--flash: the ESP32 has no flash key; the ROM reads its "
              f"flash as the image's header says{RESET}", file=sys.stderr)
        return 2
    if (emit_clock is not None or emit_flash is not None
            or emit_console is not None or emit_prof is not None
            or emit_hot is not None):
        keyed = dict(cases[0])
        if emit_clock is not None:
            keyed["clock"] = emit_clock
        if emit_flash is not None:
            keyed["flash_key"] = emit_flash
        if emit_console is not None:
            keyed["console"] = emit_console
        if emit_prof is not None:
            keyed["prof"] = emit_prof
        if emit_hot is not None:
            keyed["hot"] = emit_hot
        cases = [keyed]
        process_cases = [keyed] if process_cases else []
    for case in cases:
        if variant(case)[0] not in (*clock_keys, *harness_clocks):
            print(f"{RED}{case['name']}: unknown clock key "
                  f"{variant(case)[0]!r}; known: {', '.join(clock_keys)}"
                  f"{RESET}", file=sys.stderr)
            return 2
        if variant(case)[4] not in flash_keys:
            print(f"{RED}{case['name']}: unknown flash key "
                  f"{variant(case)[4]!r}; known: {', '.join(flash_keys)}"
                  f"{RESET}", file=sys.stderr)
            return 2
        if variant(case)[5] not in console_keys:
            print(f"{RED}{case['name']}: unknown console key "
                  f"{variant(case)[5]!r}; known: {', '.join(console_keys)}"
                  f"{RESET}", file=sys.stderr)
            return 2
        if variant(case)[6] not in prof_keys:
            print(f"{RED}{case['name']}: unknown profile key "
                  f"{variant(case)[6]!r}; known: {', '.join(prof_keys)}"
                  f"{RESET}", file=sys.stderr)
            return 2
        if variant(case)[8] not in stats_keys:
            print(f"{RED}{case['name']}: unknown stats key "
                  f"{variant(case)[8]!r}; known: {', '.join(stats_keys)}"
                  f"{RESET}", file=sys.stderr)
            return 2
    # A smoke run builds nothing for a board-only case; its row says why.
    if emit is None:
        built = [c for c in cases if not c.get("board_only")]
        process_cases = [c for c in process_cases if not c.get("board_only")]
    else:
        built = cases

    chip = "ESP32" if esp32 else "ESP32-S3"
    chip_name = target                  # esptool's `--chip`
    _timing_reset()
    _set_group(target)
    print(f"{BOLD}SOS {chip} board smoke{RESET}")
    print(f"  qemu   {qemu}")
    print(f"  clang  {clang}")
    print(f"  target {board_triple} (a call0 kernel; the Flat tier)")
    if not esp32:
        print("  esp32s3-r8 runs the esp32s3's cases that "
              f"`{casefiles.SMOKE_FILE}` does not leave out and those that "
              "name it")
    print(f"  sawlang: {tc().source}  {tc().root or tc().sawc_env_value()}")
    if emit is None:
        _start_verdicts(f"smoke-{target}", bool(wanted) or only_product,
                        [qemu], clang, lld, [arch["triple"]])
    if not wanted and not only_product:
        _say_cases(("xtensa",))
    _lap("startup")

    # Blade builds the packages and the image builder, which builds every
    # process's package (`packager`) on the runner's own image path too.
    python_path = _python_builder()
    if esp32 and python_path:
        print(f"{RED}SOS_IMAGE_BUILDER=python builds no ESP32 image: the "
              f"esptool image is the image builder's{RESET}", file=sys.stderr)
        return 2
    builder = None
    # What the image builder printed for each case's image, which carries the
    # hot path's regions (`_hot_lines`).
    hot_printed = {}
    try:
        blade_bin = _build_blade(board_build)
        _link_sawlang()
        packager = _build_sosimage(blade_bin)
        if not python_path:
            builder = packager
    except ToolError as e:
        print(f"{CROSS} failed to build blade or the image builder\n{e}",
              file=sys.stderr)
        return 1
    _lap("blade and image builder")

    # The cases that run alone take this gate alone; the product phase's
    # commands are shared holders of it.
    gate = _SharedOrAlone()
    # The product phase works in a copy of the tree on a thread of its own,
    # beside the builds and the cases (`_BesidePhase`). The copy is made
    # first, before anything more is written in the tree; a run that ends
    # early ends the phase's commands (`_end_beside`).
    beside = None
    if run_product:
        _pristine_tree()
        beside = _BesidePhase(_product_rows_esp32 if esp32
                              else _product_rows_esp32s3, jobs, gate=gate)
        _BESIDE_LIVE.append(beside)

    # The native half is one compile for every case at one set of keys.
    # `boot.S` holds the vectors and the trap entry; `mspi.c` is the PSRAM's
    # command layer, which the link drops from every image that does not
    # call it; `support.c` is the shared C floor, whose word atomics nothing
    # references here (the compiler inlines `s32c1i`). Each set of keys the
    # cases use is a profile of its own, since the keys are module paths of
    # the kernel's compile or, for the fault build, its C flags.
    keys_used = []
    for case in built:
        if variant(case) not in keys_used:
            keys_used.append(variant(case))
    profiles = {}
    try:
        if python_path:
            shared = [cc(src, obj,
                         extra=("-O2",) if src.endswith(".c") else ())
                      for src, obj in _esp32s3_native(board_build)]
        for key in keys_used:
            profiles[key] = (_esp32_profile if esp32 else _esp32s3_profile)(
                clang, lld, blade_bin, key,
                arch_dirs(variant_arch(key))["build"])
            if not python_path:
                _run_sosimage(builder, ["native", profiles[key]])
    except ToolError as e:
        print(f"{CROSS} failed to build the native half\n{e}", file=sys.stderr)
        return 1
    _lap("profiles and native half")

    # Every root and child package, once for each role a case gives it,
    # through Blade, with this board's compiler and linker and a script the
    # image builder writes for the role's slot and region
    # (`_process_placement`). The images land under each package's
    # `.build/<triple>/`, so nothing collides with the gate's builds. The
    # profile is the first set of keys': a package's build reads no key.
    # What each case's `devices` and `inputs` name, read before anything is
    # built; a refused case builds nothing and reports the refusal. A stock
    # root's plan and a child's inputs are the role's it is built as.
    refused = {}
    for case in process_cases:
        refused.update(_resolve_cases([case], case_arch(case), packager,
                                      trees=False))
    _lap("case resolution")

    # The cases the smoke links and does not boot.
    skips = {c["name"] for c in cases if not full and not wanted
             and not _xtensa_checks_only(c)
             and not c.get("expect_build_error") and not boots(c["name"])}
    # The network peer, built once for the cases that boot one: its digest is
    # a part of their verdicts'.
    netpeer = None
    if any(c.get("net") for c in cases if c["name"] not in skips):
        netpeer = _netpeer_binary(blade_bin)
        _lap("network peer build")
    # Which cases are built at all is decided before anything of them is
    # built, as the gate's are (`_decide_builds`).
    imaged = [c for c in built if not _xtensa_checks_only(c)]
    unbuilt = {c["name"] for c in imaged} - {c["name"] for c in _decide_builds(
        imaged, case_arch, lambda c: profiles[variant(c)], qemu, netpeer,
        lambda c: c["name"] not in skips, refused)}
    process_cases = [c for c in process_cases if c["name"] not in unbuilt]
    built_cases = [c for c in built if c["name"] not in unbuilt]
    _lap("decision of the builds")
    _resolve_built(process_cases, case_arch, packager, refused)
    _lap("copies of the tree")
    builds = _case_builds(process_cases)
    processes = []
    for case in process_cases:
        if case["name"] in refused:
            continue
        for process in _case_processes(case):
            if process not in processes:
                processes.append(process)
    env = _blade_env(clang, lld)
    if esp32:
        env = _env_with_ir(env)
    # One package's roles are built in one job, in order, since Blade writes
    # the package's lock beside its manifest; the report is in package order
    # (`_map_ordered`), and the first failure in that order ends the run.
    packages = []
    for pkg, _role in processes:
        if pkg not in packages:
            packages.append(pkg)

    def build_pkg(pkg):
        built = []
        for owner, role in processes:
            if owner != pkg:
                continue
            plan, inputs, input_env = builds.get(role, (None, None, None))
            try:
                with _unit("package builds"):
                    image = _build_process(packager, profiles[keys_used[0]],
                                           arch, pkg, role, env, plan,
                                           inputs, input_env)
                # Every process is held to its board's ISA (a refused image
                # is deleted, so nothing refused is stitched into an image).
                try:
                    for elf in glob.glob(os.path.join(
                            os.path.splitext(image)[0], "*.elf")):
                        _check_xtensa_process_isa(elf, clang, f"{pkg}:{role}",
                                                  esp32)
                        if esp32:
                            _check_xtensa_process_cpu(elf, f"{pkg}:{role}")
                except ToolError:
                    os.remove(image)
                    raise
            except ToolError as e:
                if _expected_build_failure(process_cases, pkg, role, e,
                                           refused):
                    continue
                return built, e
            built.append((os.path.relpath(image, REPO_ROOT),
                          os.path.getsize(image)))
        return built, None

    for built_images, err in _map_ordered(jobs, packages, build_pkg,
                                                "package builds"):
        for rel, size in built_images:
            print(f"  {rel}  ({size} bytes)")
        if err is not None:
            print(f"{CROSS} failed to build an image\n{err}", file=sys.stderr)
            return 1
    _lap("package builds")
    # The image descriptions read a case's images by arch name, as on the
    # gate. Both boards' processes are placed alike and share their images.
    for case in process_cases:
        if not case.get("root_pkg") or case["name"] in refused:
            continue
        images = [_process_image(pkg, role, arch)
                  for pkg, role in _case_processes(case)]
        board = case_arch(case)["name"]
        case.setdefault("_root_image", {})[board] = images.pop(0)
        if case.get("children"):
            case.setdefault("_child_images", {})[board] = images

    # Each kernel entry the cases boot is compiled once per set of keys,
    # before any case links one; an entry that fails is reported by each case
    # that boots it.
    kernel_failures = {}
    # The first set of keys of each board the cases use also compiles the
    # shipping kernel, which the board's descriptions are held to below: the
    # first whose cases build, since a set whose every case must be refused
    # (a flash key with no clock key on the PLL) compiles no kernel. No case
    # holds the skip: a full run's first set is the defaults', which build.
    # It is for a run narrowed to refused cases (`--case
    # flash_key_dio80_at_rom_refused`), which without it fails at the
    # shipping kernel's compile instead of reporting the refusal.
    main_src = os.path.join(KERNEL_DIR, "main.saw")
    firsts = {}
    for key in keys_used:
        # A harness clock key is no value of the board's clock key, so a
        # board description is not held to a profile that maps one, nor to
        # the ESP32's `spurious` key's, whose `hal` is a facade over the
        # board's.
        if key[0] in harness_clocks or (esp32 and key[6] == "spurious") or all(
                c.get("expect_build_error") for c in built
                if variant(c) == key):
            continue
        firsts.setdefault(key[3], key)
    # Every set of keys' entries are compiled in one pool: a pool for each
    # set, one after another, has the cores wait for the slowest entry of
    # each of them.
    kernel_sets = []
    for key in ([] if python_path else keys_used):
        entries = [c for c in built_cases
                   if variant(c) == key and "src" in c]
        if key in firsts.values():
            entries.append({"src": main_src})
        kernel_sets.append((key, profiles[key], variant_arch(key), entries))
    try:
        failures = _build_kernel_sets(builder, kernel_sets, jobs)
    except ToolError as e:
        print(f"{CROSS} the smoke's kernels cannot be built\n{e}",
              file=sys.stderr)
        sys.exit(1)
    for key, failed_entries in failures.items():
        for src, failure in failed_entries.items():
            kernel_failures[(src, key)] = failure
    _lap("kernel compiles")

    # Each board's description, held to its profile and to its HAL's
    # numbers, compiled (`sosimage board`); and the tree's descriptions, held
    # to the board and its kernel (`sosimage check-tree`).
    for first in ([] if python_path else firsts.values()):
        board_arch = variant_arch(first)
        board_dir = board_arch["name"]
        failure = kernel_failures[(main_src, first)]
        try:
            if failure is not None:
                raise failure
            _run_sosimage(builder, [
                "board", profiles[first], REPO_ROOT,
                os.path.join(HAL_DIR, board_dir, "board.toml"),
                os.path.join(arch_dirs(board_arch)["build"], "board")])
            _check_tree(builder, profiles[first], board_dir,
                        _kernel_object(board_arch, main_src),
                        os.path.join(arch_dirs(board_arch)["build"],
                                     "check-tree"))
        except ToolError as e:
            print(f"{CROSS} the descriptions are refused on the "
                  f"{board_dir} board\n{e}", file=sys.stderr)
            return 1
    _lap("board descriptions and check-tree")

    def check_iram_hot(elf, name):
        """Hold a linked ESP32 kernel's `hot = all` to its place: the IRAM
        segment ends inside the part's instruction RAM, and the core group's
        copies, which the link gathers first, lie inside it."""
        with open(elf, "rb") as f:
            symbols = elf_symbols(f.read())
        start, end = symbols["_iram_start"], symbols["_iram_end"]
        if not ESP32_IRAM_BASE <= start < end <= ESP32_IRAM_LIMIT:
            raise ToolError(f"{name}: IRAM runs {start:#x} to {end:#x}, not "
                            f"inside {ESP32_IRAM_BASE:#x} to "
                            f"{ESP32_IRAM_LIMIT:#x}")
        for func in ("memcpy", "memmove", "memset"):
            # A kernel that moves no overlapping bytes links no `memmove`
            # (the hot list marks it `?` for the same reason).
            if func == "memmove" and func not in symbols:
                continue
            if not start <= symbols[func] < end:
                raise ToolError(f"{name}: {func} is at {symbols[func]:#x}, "
                                f"outside IRAM ({start:#x} to {end:#x})")

    def build_flash(case, board=False, check=True):
        """`flash_image` over one case's image, through the builder or the
        runner's own path, with the kernel's read-only data held to the end
        of the board's slot range (`_check_drom`). A board image is linked
        with no `simcall` in its stops."""
        made, elf = link_flash(case, board, check)
        _check_drom(elf, case["name"], case_arch(case))
        # The memory-SPI command layer is linked into every image and kept
        # only where it is called; where it is, none of it may be in flash,
        # and its fault record only in a fault harness's emulator image. No
        # kernel may refer to a ROM routine that can write the flash, and
        # none may execute an FP or boolean instruction outside the FP
        # state's save and load. A refused image is deleted, so nothing
        # refused can be written to a board from the build directory. The
        # ESP32 has no PSRAM command layer and no flash switch, so its image
        # is held to the ISA and to the PLL switch's rules.
        try:
            _check_s3_kernel_fp_free(elf, clang, case["name"])
            if case.get("iram_hot"):
                check_iram_hot(elf, case["name"])
            if case.get("image_file"):
                _check_image_isa(os.path.dirname(elf), case["name"], clang,
                                 esp32, kernel=False)
            if esp32:
                clock_obj = os.path.join(
                    arch_dirs(variant_arch(variant(case)))["build"], "clock.o")
                check_esp32_clock_iram(clock_obj, elf)
            if not esp32:
                check_iram(mspi_object(variant(case)), elf)
                with open(elf, "rb") as f:
                    check_psram_fault(case["name"], elf_symbols(f.read()),
                                      case.get("src", ""), board)
                check_rom_flash_references(case["name"], elf)
        except ToolError:
            for path in (made[0], elf):
                if os.path.exists(path):
                    os.remove(path)
            raise
        return made

    def link_flash(case, board, check):
        """`build_flash`'s image, and the ELF it was made from."""
        name = case["name"]
        tag = "board" if board else "flash"
        if name in refused:
            raise refused[name]
        if case.get("read_only_probe"):
            check_read_only_probe(case["src"], case.get("pure_modules", {}))
        if case.get("image_file"):
            use = profiles[variant(case)]
            if _kernel_mutate(case):
                use = _mutant_profile(variant_arch(variant(case)), use, case)
            elf, printed = _build_image_file(
                packager, use, variant_arch(variant(case)),
                case, _blade_env(clang, lld), board)
            _check_root_region(case, variant_arch(variant(case)), printed)
            _check_case_symbols(case, elf)
            if case.get("sampler_pc_in"):
                case["sampler_range"] = _sampler_pc_range(case, elf)
            found = re.search(r"^flash used=(\d+) end=(\d+)$", printed, re.M)
            if not found:
                raise ToolError(f"{name}: the image builder did not say how "
                                f"much of the flash image it placed:\n{printed}")
            hot_printed[name] = printed
            return (elf[:-len(".elf")] + ".flash.bin", int(found.group(1)),
                    int(found.group(2))), elf
        elf = os.path.join(board_build, f"{name}.{tag}.elf")
        if python_path:
            return flash_image(name, case_objs(case), _child_count(case),
                               board=board, check=check,
                               hot=variant(case)[7], r8=variant(case)[3]), elf
        key = variant(case)
        failure = kernel_failures[(case["src"], key)]
        if failure is not None:
            raise failure
        flash = os.path.join(board_build, f"{name}.{tag}.bin")
        payload = None
        if "psram" in case:
            payload = _psram_case_asm(case, key[0], board)
        if "flash" in case:
            payload = _flash_case_asm(case, board)
        if "flash_switch" in case:
            payload = _flash_switch_case_asm(case, board)
        printed = _link_image(
            builder, profiles[key], case, variant_arch(key), elf,
            flash={"output": flash, "check": check},
            link_args=["--defsym=_sos_semihosting=0"] if board else [],
            payload=payload)
        found = re.search(r"^flash used=(\d+) end=(\d+)$", printed, re.M)
        if not found:
            raise ToolError(f"{name}: the image builder did not say how much "
                            f"of the flash image it placed:\n{printed}")
        hot_printed[name] = printed
        return (flash, int(found.group(1)), int(found.group(2))), elf

    def case_objs(case):
        """Every object one case's image links: the native half, its kernel,
        and what is appended to it."""
        name = case["name"]
        _builder_only(case)
        objs = list(shared) + [kernel_obj(name, case["src"], variant(case))]
        if case.get("asm"):
            objs.append(cc(os.path.join(board_tests, case["asm"]),
                           os.path.join(board_build, f"{name}.payload.o"),
                           extra=(f"-DSOS_FLASH_IBUS={flash_ibus}",
                                  f"-DSOS_FLASH_DBUS={flash_dbus}")))
        if case.get("child_asm"):
            objs.append(_child_asm_obj(case, arch, clang))
        if case.get("root_pkg"):
            objs.append(_stitch_root_image(
                case["_root_image"][arch["name"]], arch, clang, name))
        if needs_region_table(case):
            objs.append(_stitch_regions(case, arch, clang))
        return objs

    if emit is not None:
        # A board image: the case's own image, linked without `simcall`,
        # trimmed to its last byte, never booted here. The first run on a
        # board is hal/xtensa-esp32s3/README.md's "First run on a board".
        case = cases[0]
        try:
            _flash, used, end = build_flash(
                case, board=True, check=not case.get("loader_fixture"))
        except ToolError as e:
            print(f"{CROSS} {case['name']}: {e}", file=sys.stderr)
            return 1
        # The board image begins where the ROM reads it: flash 0 on the
        # S3, whose bytes below the loader's are the direct-boot image's own,
        # and the esptool image's header, flash 0x1000, on the ESP32.
        start = ESP32_BOOT_AT if esp32 else 0
        with open(_flash, "rb") as f:
            image = f.read(end)[start:]
        with open(emit_out, "wb") as f:
            f.write(image)
        if esp32 and image[:1] != b"\xe9":
            print(f"{CROSS} {case['name']}: the board image's first byte is "
                  f"{image[:1].hex()}, not the esptool header's 0xe9",
                  file=sys.stderr)
            return 1
        written = (f"written at flash offset {start:#x}; byte 0 is the "
                   f"esptool header's 0xe9" if esp32 else
                   "written at flash offset 0x0; magic checked at 0x400")
        print(f"{CHECK} {case['name']}: {emit_out}  ({len(image)} bytes, "
              f"{written})")
        print(f"  clock key {variant(case)[0]}")
        if not esp32:
            print(f"  flash key {variant(case)[4]}")
        print(f"  console key {variant(case)[5]}")
        print(f"  profile key {variant(case)[6]}")
        stated = variant(case)[7]
        for region, used, window, dram_left in _hot_lines(
                hot_printed.get(case["name"], "")):
            hal = ESP32S3_R8_ARCH["name"] if variant(case)[3] else arch["name"]
            print(f"  hot key {stated or _board_hot_default(hal)}: "
                  f"{region.upper()} {used} of {window} bytes"
                  + (f", kernel DRAM {dram_left} bytes left"
                     if dram_left is not None else ""))
        for line in _cache_lines(hot_printed.get(case["name"], "")):
            print(f"  {line}")
        print(f"  sha256 {hashlib.sha256(image).hexdigest()}")
        print(f"  console {console_baud(variant(case)[5])} baud 8N1: open "
              "the capture at this rate")
        print("  write it with:")
        print(f"    python3 -m esptool --chip {chip_name} --port PORT "
              f"write-flash {start:#x} {emit_out}")
        return 0

    def watches_devices(case):
        """Whether a case holds the run's stores to device registers
        (`device_writes`, `kernel_writes`, `device_stores`,
        `device_untouched`)."""
        return bool(case.get("device_writes") or case.get("kernel_writes")
                    or case.get("device_stores")
                    or case.get("device_untouched"))

    def watches_stores(case):
        """Whether a case holds the run's stores in order (`expect_stores`,
        `expect_spi1_stores`, `expect_switch_stores`,
        `expect_uart_stores`)."""
        return bool(case.get("expect_stores")
                    or case.get("expect_spi1_stores") is not None
                    or case.get("expect_switch_stores") is not None
                    or case.get("expect_uart_stores") is not None)

    def boot_args(case):
        """The emulator's extra arguments for one run, and the file its
        trace goes to. A PSRAM harness's run, and every run on the
        `esp32s3-r8` board, gets the part's PSRAM (`psram_qemu_args`) unless
        the case names its own `qemu_args`. A run gets a fresh eFuse file
        holding the case's `efuse` words (`_efuse_file`; a PSRAM run the
        part's, `8M`, unless it says otherwise; None, and any other case that
        names none, gives the model no file, and every word reads 0); and,
        for a case that watches devices (`watches_devices`) or stores
        (`watches_stores`) or names `expect_counter_span`, the trace of every
        store to a device register, and for the last, of every load. Every run traces the commands the flash model decodes
        (`flash_commands`). A case with `icount` runs on the emulator's
        instruction-counted clock."""
        psram = "psram" in case or variant(case)[3]
        args = list(case.get("qemu_args", arch["psram_qemu_args"])) \
            if psram else []
        if case.get("icount"):
            # Each instruction advances the virtual clock, which CCOUNT and
            # SYSTIMER's model both count, by 2^ICOUNT_SHIFT ns, and nothing
            # syncs it to the host's: their ratio is the same on every run.
            args += ["-icount", f"shift={ICOUNT_SHIFT},align=off,sleep=off"]
        which = case.get("efuse", "8M" if psram else None)
        if which is not None:
            efuse = os.path.join(board_build, f"{case['name']}.efuse.bin")
            _efuse_file(efuse, which)
            args += ["-drive", f"file={efuse},if=none,format=raw,id=efuse",
                     "-global",
                     "driver=nvram.esp32s3.efuse,property=drive,value=efuse"]
        stores = (watches_devices(case) or watches_stores(case)
                  or case.get("expect_counter_span"))
        loads = (case.get("expect_counter_span")
                 or case.get("expect_uart_drain"))
        trace = os.path.join(board_build, f"{case['name']}.trace.txt")
        if os.path.exists(trace):
            os.remove(trace)
        if case.get("nic") == "none":
            # The machine makes its Ethernet MAC for the default NIC too, so
            # a run with no MAC at its window says so.
            args += ["-nic", "none"]
        elif case.get("nic"):
            args += ["-nic", f"{case['nic']},model=open_eth"]
        args += ["-trace", "m25p80_command_decoded"]
        if stores:
            args += ["-trace", "memory_region_ops_write"]
        if loads:
            # A span is read on the instruction-counted clock: each
            # instruction advances the emulator's virtual clock, which
            # SYSTIMER's model counts, by 2^ICOUNT_SHIFT ns, and nothing
            # syncs it to the host's. One pass of a wait's loop then spans
            # a few of SYSTIMER's counts, the same on every run, where on
            # the host's clock one load alone can take hundreds.
            args += ["-icount", f"shift={ICOUNT_SHIFT},align=off,sleep=off",
                     "-trace", "memory_region_ops_read"]
        args += ["-D", trace]
        return args, trace

    def flash_commands(trace):
        """The commands the flash model decoded in one run, in order."""
        if not os.path.exists(trace):
            raise ToolError(f"the emulator wrote no trace at {trace}")
        with open(trace) as f:
            return re.findall(
                r"m25p80_command_decoded .*new command:(0x[0-9a-f]+)",
                f.read())

    # The kernel's first store, `_start`'s RTC watchdog key to
    # RTC_CNTL_WDTWPROTECT (ABI.md §2e): every store the trace shows before
    # it is the ROM's. The ESP32's RTC_CNTL is at 0x3FF4_8000.
    kernel_first_store = ((0x3FF4_80A4, 0x50D8_3AA1) if esp32
                          else (0x6000_80B0, 0x50D8_3AA1))

    def device_writes(trace):
        """Every value the run stored to each device address, in order, from
        `memory_region_ops_write`'s lines, which give the address whole; and
        the set of addresses stored to from the kernel's first store on."""
        stores = {}
        kernel = None
        with open(trace) as f:
            for found in re.finditer(
                    r"memory_region_ops_write .*addr (0x[0-9a-f]+) value "
                    r"(0x[0-9a-f]+) size", f.read()):
                addr = int(found.group(1), 16)
                value = int(found.group(2), 16)
                if kernel is None and (addr, value) == kernel_first_store:
                    kernel = set()
                if kernel is not None:
                    kernel.add(addr)
                stores.setdefault(addr, []).append(value)
        if kernel is None:
            raise ToolError(f"{trace}: no store of the kernel's: the "
                            "watchdog key `_start` writes first is missing")
        return stores, kernel

    def iram_mutant(case):
        """Run `check_iram` on the PSRAM command layer with one slip added
        (`tests/xtensa/iram_mutants.c`, `MUT_<name>`), or with its link
        script's IRAM line removed (`SCRIPT`), and answer (ok, reason): the
        check must refuse it with the case's finding, or, for `NONE`, pass.
        The object is linked alone, rooted at the four entries and the
        mutant, with the board's script, as a kernel would link it."""
        which = case["iram_mutant"]
        name = case["name"]
        obj = os.path.join(board_build, f"{name}.o")
        elf = os.path.join(board_build, f"{name}.elf")
        script = os.path.join(board_hal, "kernel", "esp32s3.ld")
        define = "MUT_NONE" if which in ("NONE", "SCRIPT") else f"MUT_{which}"
        if which == "SCRIPT":
            line = "        *(.literal.iram .text.iram)\n"
            with open(script) as f:
                text = f.read()
            if text.count(line) != 1:
                return False, f"esp32s3.ld has no one line {line.strip()!r}"
            script = os.path.join(board_build, f"{name}.ld")
            with open(script, "w") as f:
                f.write(text.replace(line, ""))
        try:
            cc(os.path.join(board_tests, "iram_mutants.c"), obj,
               extra=("-O2", f"-D{define}"))
        except ToolError as e:
            return False, f"the mutant did not build: {e}"
        try:
            check_iram(obj)
            roots = ["-u", "sos_psram_bringup", "-u", "sos_psram_time_reads",
                     "-u", "sos_flash_read", "-u", "sos_flash_switch"]
            if define not in ("MUT_NONE",):
                roots += ["-u", "sos_psram_mutant"]
            slots = _write_image_slots(
                arch, 0, os.path.join(board_build, f"{name}.slots"))
            _write_hot_pieces(packager, "xtensa-esp32s3", "none", slots,
                              [obj])
            _run([lld, "-T", script, "--gc-sections", "-L", slots, *roots,
                  "--entry=sos_psram_bringup", "-o", elf, obj])
            check_iram(obj, elf)
        except ToolError as e:
            want = case.get("expect_finding")
            if want is not None and want in str(e):
                return True, ""
            return False, f"refused, but not with {want!r}: {e}"
        if case.get("expect_finding") is None:
            return True, ""
        return False, (f"check_iram passed it; it must find "
                       f"{case['expect_finding']!r}")

    def clock_registers(case):
        """Run `check_clock_registers` on the tree, or on it with one file's
        text changed (`clock_registers`: the path, a line of it, and the text
        that replaces the line), and answer (ok, reason): the check must
        refuse it with the case's finding, or, with none, pass."""
        overrides = {}
        if case["clock_registers"] is not None:
            rel, line, text = case["clock_registers"]
            with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as f:
                source = f.read()
            if source.count(line) != 1:
                return False, f"{rel} has no one line {line.strip()!r}"
            overrides[rel] = source.replace(line, text)
        try:
            check_clock_registers(overrides)
        except ToolError as e:
            want = case.get("expect_finding")
            if want is not None and want in str(e):
                return True, ""
            return False, f"refused, but not with {want!r}: {e}"
        if case.get("expect_finding") is None:
            return True, ""
        return False, (f"check_clock_registers passed it; it must find "
                       f"{case['expect_finding']!r}")

    def isa_mutant(case):
        """Hold the ISA checks to a fixture of one opcode: assemble
        `tests/xtensa-esp32/isa_mutants.S` with the mutant's name defined (for
        the S3's core when it holds a PIE instruction, which the ESP32's
        assembler refuses, and for the ESP32's otherwise), link it alone, and
        run each check of the case's `isa_checks`, each (kind, board, finding):
        the kernel's check or the process check of the ESP32 or the S3, which
        must refuse the image with the finding, or, with none, pass it. Answers
        (ok, reason)."""
        which = case["isa_mutant"]
        name = case["name"]
        fixtures = os.path.join(TESTS_DIR, "xtensa-esp32")
        obj = os.path.join(board_build, f"{name}.o")
        elf = os.path.join(board_build, f"{name}.elf")
        cpu = "esp32s3" if which == "PIE" else "esp32"
        try:
            cc(os.path.join(fixtures, "isa_mutants.S"), obj,
               extra=(f"-mcpu={cpu}", f"-DMUT_{which}"))
            _run([lld, "-T", os.path.join(fixtures, "isa_mutants.ld"),
                  "-o", elf, obj])
        except ToolError as e:
            return False, f"the mutant did not build: {e}"
        for kind, on_esp32, want in case["isa_checks"]:
            who = ("the kernel check" if kind == "kernel" else
                   f"the {'ESP32' if on_esp32 else 'S3'} process check")
            try:
                if kind == "kernel":
                    _check_s3_kernel_fp_free(elf, clang, name)
                else:
                    _check_xtensa_process_isa(elf, clang, name, on_esp32)
            except ToolError as e:
                if want is not None and want in str(e):
                    continue
                return False, f"{who} refused, but not with {want!r}: {e}"
            if want is not None:
                return False, f"{who} passed it; it must find {want!r}"
        return True, ""

    def clock_mutant(case):
        """Hold `check_esp32_clock_iram` to a fixture: compile
        `tests/xtensa-esp32/clock_mutants.c`, which is `clock.c` with the
        mutant's one slip added, and check its object, which must be refused
        with the case's `expect_finding` or, with none, pass. Answers
        (ok, reason)."""
        fixtures = os.path.join(TESTS_DIR, "xtensa-esp32")
        name = case["name"]
        obj = os.path.join(board_build, f"{name}.o")
        elf = None
        try:
            cc(os.path.join(fixtures, "clock_mutants.c"), obj,
               extra=("-O2", f"-DMUT_{case['clock_mutant']}"))
            if case.get("link"):
                # An image of the object and a stub for the windowed-call
                # stub, each section where the case puts it.
                clock_at, stub_at = case["link"]
                stub = os.path.join(board_build, f"{name}.stub.o")
                elf = os.path.join(board_build, f"{name}.elf")
                cc(os.path.join(fixtures, "clock_mutants.c"), stub,
                   extra=("-O2", "-DSTUB_ONLY"))
                _run([lld, "-T", os.path.join(fixtures, "clock_mutants.ld"),
                      f"--defsym=CLOCK_AT={clock_at:#x}",
                      f"--defsym=STUB_AT={stub_at:#x}",
                      "--entry=sos_clock_pll", "-o", elf, obj, stub])
        except ToolError as e:
            return False, f"the mutant did not build: {e}"
        try:
            check_esp32_clock_iram(obj, elf)
        except ToolError as e:
            want = case.get("expect_finding")
            if want is not None and want in str(e):
                return True, ""
            return False, f"refused, but not with {want!r}: {e}"
        if case.get("expect_finding") is None:
            return True, ""
        return False, ("check_esp32_clock_iram passed it; it must find "
                       f"{case['expect_finding']!r}")

    def esptool_refusals(case):
        """Link the shipping kernel's image for the ESP32 once as the board
        describes it, which must pass, then through a copy of the profile for
        each of the case's `esptool_refusals`, an edit of its `flash` table,
        which the builder must refuse with the words the case names and leave
        no flash image. Answers (ok, reason)."""
        name = case["name"]
        key = variant(case)
        kernel_failure = kernel_failures[(case["src"], key)]
        if kernel_failure is not None:
            return False, str(kernel_failure)
        staging = os.path.join(board_build, f"{name}.refusals")
        os.makedirs(staging, exist_ok=True)

        def link(profile, label):
            elf = os.path.join(staging, f"{label}.elf")
            flash = os.path.join(staging, f"{label}.bin")
            # The directory outlives the run, so a file an earlier run left
            # would read as this link's image.
            for old in (elf, flash):
                if os.path.exists(old):
                    os.remove(old)
            _link_image(builder, profile, case, variant_arch(key), elf,
                        flash={"output": flash, "check": True})
            return flash

        try:
            link(profiles[key], "control")
        except ToolError as e:
            return False, f"the unedited profile was refused: {e}"
        for at, (what, edit, want) in enumerate(case["esptool_refusals"]):
            with open(profiles[key]) as f:
                description = json.load(f)
            edit(description["flash"])
            path = os.path.join(staging, f"profile{at}.json")
            _write_json(path, description)
            try:
                made = link(path, f"refused{at}")
            except ToolError as e:
                if want not in str(e):
                    return False, (f"{what}: refused, but not with "
                                   f"{want!r}: {e}")
                if os.path.exists(os.path.join(staging, f"refused{at}.bin")):
                    return False, f"{what}: refused, and left its image"
                continue
            return False, f"{what}: the link passed it; it must refuse {want!r}"
        return True, ""

    def radio_efuse_window():
        """The radio's eFuse window record, held to what it is for: the
        declaration's window record names a device type that both S3 boards
        have a row of, at the address `mac.c` reads the MAC through (the
        base `RADIO_EFUSE_BASE`), and the tag is the one `main.saw` takes
        from the boot set. Answers (ok, reason, report)."""
        with open(os.path.join(RADIO_PKG, "process.toml"), "rb") as f:
            records = tomllib.load(f)["boot"]
        windows = [r for r in records if r["kind"] == "window"]
        if len(windows) != 1:
            return False, (f"the radio declares {len(windows)} window "
                           "records; it reads the eFuse block through one"), []
        window = windows[0]
        with open(os.path.join(RADIO_PKG, "src", "platform.h")) as f:
            header = f.read()
        m = re.search(r"#define RADIO_EFUSE_BASE (0x[0-9A-Fa-f_]+)u", header)
        with open(os.path.join(RADIO_PKG, "src", "main.saw")) as f:
            main_saw = f.read()
        t = re.search(r"static TAG_EFUSE: UInt = (\d+)", main_saw)
        if m is None or t is None:
            return False, "the base or the tag is not where the case reads it", []
        base = int(m.group(1), 16)
        if int(t.group(1)) != window["tag"]:
            return False, (f"main.saw takes tag {t.group(1)}, the declaration "
                           f"gives the window tag {window['tag']}"), []
        lines = []
        for board in ("xtensa-esp32s3", "xtensa-esp32s3-r8"):
            out = _run_sosimage(packager, [
                "devices", os.path.join(HAL_DIR, board, "board.toml")])
            row = [l for l in out.splitlines()
                   if l.startswith("EFUSE ")]
            if not row:
                return False, f"{board} has no EFUSE row", []
            fields = dict(f.split("=", 1) for f in row[0].split()[1:])
            if fields["type"] != window["type"]:
                return False, (f"{board}'s EFUSE is {fields['type']}, the "
                               f"radio's window is {window['type']}"), []
            lo = int(fields["base"], 16)
            hi = lo + int(fields["len"], 16)
            if not lo <= base + 0x48 < hi:
                return False, (f"{board}'s EFUSE spans {lo:#x} to {hi:#x}, "
                               f"which does not hold {base + 0x48:#x}, the "
                               "last register the adapter reads"), []
            lines.append(f"{board}: EFUSE {fields['type']} at "
                         f"{fields['base']}")
        return True, "", lines + [
            f"the radio's window record: tag {window['tag']}, "
            f"{window['type']}; the adapter reads from {base:#x}"]

    def radio_link(case):
        """Link the radio and run its checks (`radiolink.check`), or for a
        fixture case link one modified input set and require the check named
        to refuse it with its finding. Answers (ok, reason, report)."""
        if case.get("radio_efuse"):
            return radio_efuse_window()
        if "radio_env" in case:
            try:
                wrong = _radio_env_build(
                    packager, profiles[variant(case)], clang, lld,
                    case["name"], case["radio_env"])
            except (ToolError, OSError) as e:
                return False, f"the radio did not build: {e}", []
            if wrong:
                return False, wrong, []
            return True, "", ["wificred "
                              + ("from the environment" if case["radio_env"]
                                 else "the stub")
                              + ", no value in any file but its module"]
        if case.get("radio_config") or case.get("radio_stage"):
            # A `radioconfig` the build must refuse, with the text it says.
            try:
                refusal = _radio_config_refused(
                    packager, profiles[variant(case)], clang, lld,
                    case["name"], case.get("radio_config"),
                    stage=case.get("radio_stage"))
            except (ToolError, OSError) as e:
                return False, f"the radio's build did not run: {e}", []
            if refusal is None:
                return False, ("the radio built with "
                               f"{os.path.relpath(case.get('radio_config') or case['radio_stage'], REPO_ROOT)}"
                               f"; it must be refused with "
                               f"{case['expect_text']!r}"), []
            if case["expect_text"] not in refusal:
                return False, (f"the build was refused, but not with "
                               f"{case['expect_text']!r}: "
                               f"{refusal[-600:]}"), []
            return True, "", [f"refused: {case['expect_text']}"]
        try:
            base = _radio_inputs(
                packager, profiles[variant(case)], clang, lld, board_build,
                case["radio_link"])
        except (ToolError, OSError) as e:
            return False, f"the radio did not build: {e}", []
        which = case.get("radio_mutant")
        if which is None:
            lines, findings = radiolink.check(base)
            if findings:
                return False, "\n    ".join(findings), lines
            return True, "", lines
        try:
            mutant = _radio_mutant(
                which, base, clang,
                os.path.join(board_build, "radio", case["name"]))
            lines, findings = radiolink.check(mutant)
        except (ToolError, OSError, radiolink.RadioLinkError) as e:
            return False, f"the fixture did not run: {e}", []
        absent = case.get("expect_absent")
        if absent and any(absent in f for f in findings):
            return False, (f"the check found {absent!r}, which this fixture "
                           f"must not trigger: {findings}"), []
        want = f"{case['expect_check']}: "
        hit = [f for f in findings
               if f.startswith(want) and case["expect_text"] in f]
        if not hit:
            return False, (f"the check did not refuse it with "
                           f"{case['expect_check']} ({case['expect_text']!r}); "
                           f"it found {findings or 'nothing'}"), []
        return True, "", [f"refused: {hit[0].splitlines()[0]}"]

    failed = 0
    rows = len(cases) - len(skips)
    if skips:
        print(f"  smoke: {rows} of {len(cases)} cases boot; the other "
              f"{len(skips)} are built and linked only "
              f"(`--case NAME` boots one, `--full` every case)")
    # One case's unit of work: link it, boot it, judge it. It returns whether
    # it failed, whether it was only linked, and the lines it owns; the
    # console is written by one thread walking the cases in order, so a
    # parallel run's report is the serial run's. Each case's files are named
    # by the case (its image, flash file, eFuse file and trace), and its boot
    # is one emulator on a pipe of its own.
    def run_case(case, tag, place):
        name = case["name"]
        lines = []
        emit = lines.append
        bad = 0
        only = 0
        if case.get("board_only"):
            emit(f"{tag} - {name}  (board only, built by "
                  f"--emit-flash: {case['board_only']})")
            return bad, only, lines
        if case.get("espressif"):
            try:
                ok, reason, report = _espressif_case(
                    case, os.path.join(board_build, "espressif", name))
            except Exception as e:
                ok, reason, report = False, f"{type(e).__name__}: {e}", []
            if ok:
                emit(f"{tag} {CHECK} {name}")
                for line in report:
                    emit(f"    {line}")
            else:
                emit(f"{tag} {CROSS} {name}")
                emit(f"    {reason}")
                bad = 1
            return bad, only, lines
        if case.get("radio_link"):
            ok, reason, report = radio_link(case)
            if ok:
                emit(f"{tag} {CHECK} {name}")
                for line in report:
                    emit(f"    {line}")
            else:
                emit(f"{tag} {CROSS} {name}")
                emit(f"    {reason}")
                bad = 1
            return bad, only, lines
        if (case.get("iram_mutant") or case.get("isa_mutant")
                or case.get("clock_mutant")
                or case.get("esptool_refusals") or "clock_registers" in case):
            if case.get("iram_mutant"):
                ok, reason = iram_mutant(case)
            elif case.get("clock_mutant"):
                ok, reason = clock_mutant(case)
            elif case.get("esptool_refusals"):
                ok, reason = esptool_refusals(case)
            elif case.get("isa_mutant"):
                ok, reason = isa_mutant(case)
            else:
                ok, reason = clock_registers(case)
            if ok:
                emit(f"{tag} {CHECK} {name}")
            else:
                emit(f"{tag} {CROSS} {name}")
                emit(f"    {reason}")
                bad = 1
            return bad, only, lines
        try:
            skipped = _skipped(case, case_arch(case))
            if skipped is not None:
                _ok, headline, detail = skipped
                if headline is None:
                    only = 1
                else:
                    emit(f"{tag} {headline}")
                    lines += detail
                return bad, only, lines
            _build_asked(case, case_arch(case), profiles[variant(case)])
            flash, size, _end = build_flash(
                case, board=bool(case.get("board_image")),
                check=not case.get("loader_fixture"))
            _built(case, flash)
            frames = []
            if case.get("startup_frame"):
                frames = _startup_frame_lines(
                    case, arch, arch_dirs(variant_arch(variant(case)))["build"],
                    clang)
            if case.get("expect_build_error"):
                emit(f"{tag} {CROSS} {name}")
                emit(f"    the build succeeded; it must refuse: "
                      f"{case['expect_build_error']}")
                bad = 1
                return bad, only, lines
            if name in skips:
                only = 1
                return bad, only, lines
            before = _passed_before(case, case_arch(case), qemu, flash,
                                    netpeer)
            if before is not None:
                red = "red, as it must be; " if case.get("expect_red") else ""
                emit(f"{tag} {CHECK} {name}  ({red}passed before: "
                     f"{before['date']}, {before['run']})")
                lines += before["detail"]
                return bad, only, lines
            place.boot()
            extra, trace = boot_args(case)
            if case.get("quiet_halt"):
                # A board image halts in a quiet loop and never ends the
                # emulator: its run is its transcript up to the deadline,
                # judged as a pass that ended there.
                out, status = _boot_esp32s3(qemu, flash, QUIET_HALT_S, extra,
                                            machine=machine)
                peer = None
                if status is None:
                    status = 0
            else:
                out, status, peer = boot(flash, extra, case)
        except ToolError as e:
            refusal = case.get("expect_build_error", [])
            refusal = [refusal] if isinstance(refusal, str) else refusal
            if refusal and all(text in str(e) for text in refusal):
                left = [p for p in glob.glob(
                            os.path.join(board_build, f"{name}.*.bin"))
                        if case.get("board_image")]
                if left:
                    emit(f"{tag} {CROSS} {name}")
                    emit(f"    refused, and its image is still at {left}")
                    bad = 1
                    return bad, only, lines
                emit(f"{tag} {CHECK} {name}  (the build "
                      "refused it)")
                return bad, only, lines
            emit(f"{tag} {CROSS} {name}")
            emit(f"    {e}")
            bad = 1
            return bad, only, lines

        if status is None and not case.get("hangs"):
            ok, reason = False, f"the emulator was still running after " \
                                f"{_case_timeout(case, timeout_s)}s"
        else:
            # The first boot is already run; a case with `boots` boots again
            # (`_judge_boots`), each a fresh emulator on the same image.
            first_boot = [(out, status, peer)]

            def boot_again():
                o, st, pr = first_boot.pop() if first_boot else \
                    boot(flash, extra, case)
                return st, o, st is None, pr
            ok, reason, _first = _judge_boots(case, case_arch(case),
                                              boot_again)
        if case.get("expect_red"):
            # A mutant: the kernel was changed (`mutate`), and the
            # expectations, the clean case's, must see it, by the text
            # `red_by` names the refusal to hold.
            if ok:
                ok, reason = False, ("the mutant passed: the expectations "
                                     "do not see its change")
            elif all(text in reason for text in case.get("red_by", ())):
                emit(f"{tag} {CHECK} {name}  (red, as it must be)")
                return bad, only, lines
            else:
                reason = (f"red, but not by {case.get('red_by')!r}: "
                          f"{reason[:200]}")
        # The flash's own view of the run: every command it decoded. In
        # every run each is the ROM's wake at boot or one of the reads
        # (`FLASH_COMMANDS_HEARD`), so no image of the smoke sends the flash
        # a write; and a case's `flash_commands` is the whole list, in
        # order: for a PSRAM harness the ROM's one and nothing the bring-up
        # sent, for a flash harness the reads it sent. A case whose eFuse
        # has the ROM's boot send the flash more names those commands
        # (`flash_rom_commands`): the list must begin with them, and the
        # rest is held as any run's.
        if ok:
            try:
                heard = flash_commands(trace)
            except ToolError as e:
                ok, reason = False, str(e)
            else:
                booted = case.get("flash_rom_commands", [])
                after = heard[len(booted):]
                foreign = [c for c in after if c not in FLASH_COMMANDS_HEARD]
                want = case.get("flash_commands")
                if heard[:len(booted)] != booted:
                    ok, reason = False, (f"the flash decoded {heard}, which "
                                         f"does not begin with the ROM's "
                                         f"{booted}")
                elif foreign:
                    ok, reason = False, (f"the flash decoded {foreign}, "
                                         "which no image may send it, in "
                                         f"{heard}")
                elif want is not None and heard != want:
                    ok, reason = False, (f"the flash decoded {heard}, not "
                                         f"{want}")
        # The words the run left in registers the emulator does not read
        # back (the IO MUX): the last store to each address must be the
        # case's (`device_writes`), and for `kernel_writes` one the kernel's
        # side made as well.
        # `device_stores` names a value that must be among the stores to an
        # address, for a word a later step puts back; `device_untouched`, an
        # address the kernel must not store to at all.
        if ok and watches_devices(case):
            try:
                stored, by_kernel = device_writes(trace)
            except ToolError as e:
                stored, by_kernel = {}, set()
                ok, reason = False, str(e)
            last = {**case.get("device_writes", {}),
                    **case.get("kernel_writes", {})}
            wrong = {f"{a:#010x}": (f"{stored[a][-1]:#010x}" if a in stored
                                    else "no store")
                     for a, v in last.items()
                     if stored.get(a, [None])[-1] != v}
            if ok and wrong:
                ok, reason = False, (f"the last stores were {wrong}, not "
                                     + str({f"{a:#010x}": f"{v:#010x}"
                                            for a, v in last.items()}))
            # `kernel_writes` rows must also be stored to from the kernel's
            # first store on: a word the ROM left at the expected value
            # would otherwise pass for one the image wrote.
            unwritten = [f"{a:#010x}" for a in case.get("kernel_writes", {})
                         if a not in by_kernel]
            if ok and unwritten:
                ok, reason = False, (f"the kernel's side never stored to "
                                     f"{unwritten}")
            missing = {f"{a:#010x}": [f"{x:#010x}" for x in stored.get(a, [])]
                       for a, v in case.get("device_stores", {}).items()
                       if v not in stored.get(a, [])}
            if ok and missing:
                ok, reason = False, (f"the stores were {missing}, without "
                                     + str({f"{a:#010x}": f"{v:#010x}"
                                            for a, v in
                                            case["device_stores"].items()}))
            touched = [f"{a:#010x}" for a in case.get("device_untouched", ())
                       if a in by_kernel]
            if ok and touched:
                ok, reason = False, (f"the kernel stored to {touched}, which "
                                     "it must not touch")
        # Stores the run must make in order (`expect_stores`), for writes
        # the emulator drops and never reads back.
        if ok and case.get("expect_stores"):
            ok, reason = check_stores(case, traced_stores(trace))
        # Every store the kernel's side made to SPI1, in order
        # (`expect_spi1_stores`).
        if ok and case.get("expect_spi1_stores") is not None:
            ok, reason = check_spi1_stores(case, traced_stores(trace))
        # Every store the kernel made to SPI0 and the flash's pads, in order
        # (`expect_switch_stores`).
        if ok and case.get("expect_switch_stores") is not None:
            ok, reason = check_switch_stores(case, traced_stores(trace))
        # Every store the kernel made to UART0 but its FIFO, in order
        # (`expect_uart_stores`), and each of the console key's to its divisor
        # preceded by a drain (`expect_uart_drain`).
        if ok and case.get("expect_uart_stores") is not None:
            ok, reason = check_uart_stores(case, traced_stores(trace))
        if ok and case.get("expect_uart_drain"):
            ok, reason = check_uart_drain(traced_accesses(trace))
        # A wait the run must make (`expect_counter_span`), read off the
        # counter's loads.
        if ok and case.get("expect_counter_span"):
            ok, reason = check_counter_span(case, traced_accesses(trace))
        # Decimals the console prints (`expect_number`, a list): the first
        # after `after`, between `at_least` and `at_most`.
        for want in case.get("expect_number", ()) if ok else ():
            ok, reason = check_number(want, out)
            if not ok:
                break
        if ok:
            emit(f"{tag} {CHECK} {name}  "
                  f"({size} bytes of flash)")
            for line in frames:
                emit(f"    {line}")
            for line in _stack_peak_lines(case, out):
                emit(line)
            return bad, only, lines
        bad = 1
        # `_check`'s reason quotes the whole console; the console is printed
        # below line by line instead, so only its first line is kept.
        emit(f"{tag} {CROSS} {name}")
        emit(f"    {reason.split(' (got ')[0]}")
        emit("    --- console ---")
        for line in out.splitlines():
            emit(f"    {line}")
        emit("    --- end ---")
        return bad, only, lines

    tags = {}
    row = 0
    for case in cases:
        if case["name"] in skips:
            tags[case["name"]] = "[built]"
        else:
            row += 1
            tags[case["name"]] = f"[{row}/{rows}]"
    linked = 0

    def runs_alone(case):
        return (_s3_runs_alone(variant(case)[0], variant(case)[5])
                and case["name"] not in skips
                and (_profile_name(case_arch(case)), case["name"])
                not in _DECIDED)

    def run_guarded(case):
        alone = runs_alone(case)
        with _Place(gate, alone) as place:
            with _CaseTimer(target, case["name"]) as rec:
                result = run_case(case, tags[case["name"]], place)
                refusal = _note_timeout(case, rec)
                if refusal and result[0]:
                    refusal = None      # already red for another reason
                if refusal:
                    result = (1, result[1], result[2] + [
                        f"{CROSS} {case['name']}", f"    {refusal}"])
                before = _note_verdict(rec, case, not result[0], refusal,
                                       result[2][1:])
                if before:
                    result = (*result[:2], [*result[2], f"    {before}"])
                if case.get("board_only"):
                    rec["kind"] = "board-only"
                elif (case.get("espressif") or case.get("radio_link")
                      or case.get("iram_mutant") or case.get("isa_mutant")
                      or case.get("clock_mutant")
                      or case.get("esptool_refusals")
                      or "clock_registers" in case):
                    rec["kind"] = "check"
                elif case.get("expect_build_error"):
                    rec["kind"] = "refusal"
                elif rec.get("kept"):
                    rec["kind"] = "kept"
                elif rec.get("skipped"):
                    rec["kind"] = "not-built"
                elif rec["booted"]:
                    rec["kind"] = ("alone" if alone else
                                   "net" if case.get("net") else "booted")
                else:
                    rec["kind"] = "link-only"
                if not result[0] and emit is None:
                    _case_passed(case, variant_arch(variant(case)))
                return result

    passed_names, failed_names, linked_names = set(), set(), set()
    order = _start_order(cases, runs_alone,
                         lambda c: bool(c.get("hangs"))
                         and c["name"] not in skips)
    for case, (bad, only, lines) in zip(
            cases, _map_ordered(jobs, cases, run_guarded, "cases", order)):
        for line in lines:
            print(line)
        if bad:
            _say_file(case, ("xtensa", "gate"))
        failed += bad
        linked += only
        (failed_names if bad else linked_names if only
         else passed_names).add(case["name"])
    wrong = _ended_wrong([c["name"] for c in cases], passed_names,
                         failed_names, linked_names,
                         _smoke_linked_names(cases, full, wanted, esp32))
    if wrong:
        print(f"{CROSS} {target}: {wrong}")
        failed += 1
    failed += _check_reads()
    _ENDED.add(target)
    _lap("cases")

    ran = len(built) - linked
    skipped = len(cases) - len(built)
    board_only = f", {skipped} board-only not run" if skipped else ""
    if linked:
        board_only += f", {linked} built and linked only"
        not_built = sum(1 for c in cases if _DECIDED.get(
            (_profile_name(case_arch(c)), c["name"]),
            {}).get("verdict", 1) is None)
        if not_built:
            board_only += f" ({not_built} of them not built)"
    print()
    if run_product:
        passed, product_failed = beside.finish()
        _BESIDE_LIVE.remove(beside)
        ran += passed + product_failed
        failed += product_failed
    if not _end_verdicts([target], bool(wanted) or only_product):
        failed += 1
    print("=" * 60)
    if failed:
        print(f"{RED}SOS {chip} SMOKE FAILED{RESET} "
              f"({failed} of {ran}{board_only})")
    else:
        print(f"{GREEN}{chip} SMOKE PASSED{RESET} ({ran} cases"
              f"{_kept_words()}{board_only})")
    print("=" * 60)
    _print_timing_summary(f"smoke-{target}", jobs,
                          bool(wanted) or only_product)
    return 1 if failed else 0


# The product phase: the gate's scratch product. `tools/product.py new` makes
# a product from `templates/product/` in a directory of its own outside the
# tree, the fixture `tests/product/` (a package that exits with 3, and its
# image) is copied into it, and the product's own `tools/sawos.py` builds,
# boots and tests its images against this tree, named by `SAWOS_ROOT`, as a
# product does, so a change here that breaks a product is red here first.
# Every refusal of `tools/sawos.py` and `tools/product.py` has a row
# (`product_pinned_from_cache` takes the pinned path through a cache that
# already holds the tree). Nothing the phase runs can reach the network,
# whatever the tools do: every run has a `SAWOS_CACHE` of its own in the
# scratch directory, and a git that takes only `file` transports
# (`_product_run`). The directory is removed whether the phase passes or
# fails.
#
# The gate's phase works in a copy of the tree (`_phase_tree`), on a thread of
# its own beside the profiles' cases (`_BesidePhase`): `tools/sawos.py`
# builds the image builder in place, in `tools/sosimage/`, as any product's
# does, and a case could be linking with it, so the copy has Blade, the
# builder and `.sawlang` of its own. The builder the cases read must be the one
# the run built, byte for byte, and no file of the tree beside it written
# (`product_builder_unchanged`). A smoke's phase works so too, from the first
# lap on, and its commands are shared holders of the gate its cases that run
# alone take alone (`_SharedOrAlone`), so that none runs beside one.
#
# `--case product` runs the phase alone; a run narrowed to other cases, or to
# a profile that is not riscv32, leaves it out.
PRODUCT_PHASE = "product"
PRODUCT_FIXTURE = os.path.join(TESTS_DIR, "product")
PRODUCT_TOOL = os.path.join(REPO_ROOT, "tools", "product.py")
SOSIMAGE_BINARY = os.path.join(SOSIMAGE_DIR, ".build", "host", "sosimage")

# The harness's deadline on one `tools/sawos.py` command, which may build
# Blade, the image builder and every image before it boots one.
PRODUCT_TIMEOUT_S = 1800

# What `test hello-riscv32` prints, in order: the kernel's banner, the
# greeting the driver wrote for `hello`'s own client, `hello`'s line printed
# over the console, which is the same driver, and root's line for its end.
PRODUCT_HELLO = ["{banner}",
                 "hello from a product",
                 "hello: the driver has written the greeting",
                 "root: hello ended status=65536"]


# The scratch directory of the product phase that is running, which every
# run it makes keeps its sawos cache in (`_product_run`).
_PRODUCT_SCRATCH = None

# How long each row of the last product phase took, for the timing file.
_PRODUCT_ROWS = []


def _product_run(argv, env=None, base=None):
    """Run `argv` with the environment this run has, less `SAWOS_ROOT`, plus
    the phase's fence, plus `env`; answer the finished process. `base` is the
    environment to start from in place of this process's.

    The fence: a `SAWOS_CACHE` of the run's own, an empty directory in the
    phase's scratch directory, so no run finds or fills the user's cache;
    and `GIT_ALLOW_PROTOCOL=file`, so a git any tool runs refuses every
    transport but a local one. Standard input is an empty pipe this process
    holds open, so an emulator's console sees no byte and no end of file
    (`_run_qemu`)."""
    import tempfile

    full = {k: v for k, v in _environ(base).items() if k != "SAWOS_ROOT"}
    full["SAWOS_CACHE"] = tempfile.mkdtemp(prefix="cache-",
                                           dir=_PRODUCT_SCRATCH)
    full["GIT_ALLOW_PROTOCOL"] = "file"
    if _PRODUCT_TREE[0]:
        # A phase in a copy of the tree builds where it is asked to, beside
        # the run's store, whose log of what builds read (`_check_reads`)
        # is of the tree itself.
        full[buildstore.STORE_ENV] = "off"
    full.update(env or {})
    read_fd, write_fd = os.pipe()
    try:
        return _run_ended(argv, read_fd, timeout=PRODUCT_TIMEOUT_S, env=full)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def _sawos_py(product, args, env=None):
    return _product_run([sys.executable,
                         os.path.join(product, "tools", "sawos.py"), *args],
                        env)


def _refused(proc, status, text):
    """Whether `proc` exited with `status` and said `text` on standard
    error; the reason when not."""
    if proc.returncode == status and text in proc.stderr:
        return None
    return (f"expected exit {status} and {text!r} on stderr; got exit "
            f"{proc.returncode}, stdout {proc.stdout!r}, stderr "
            f"{proc.stderr!r}")


def _head_commit():
    return subprocess.run(["git", "-C", REPO_ROOT, "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _file_sha256(path):
    import hashlib
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _builder_unchanged(builder_before, root):
    """The phase builds in its copy `root`: the builder the cases link with is
    the run's own, byte for byte, and nothing else of the tree they read was
    written, while the copy has the builder the phase built."""
    after = _file_sha256(SOSIMAGE_BINARY)
    if after != builder_before:
        return (f"{SOSIMAGE_BINARY} is not the builder this run built "
                f"(sha256 {after}, was {builder_before})")
    written = _tree_written(_PRODUCT_STAMP[0], _tree_stamp(REPO_ROOT))
    if written:
        return ("written in the tree the cases read while the phase ran: "
                + ", ".join(written[:8]))
    if not os.path.isfile(os.path.join(
            root, "tools", "sosimage", ".build", "host", "sosimage")):
        return "the phase's copy of the tree built no image builder"
    return None


def _product_rows(scratch, builder_before):
    """The phase's rows, in order, as (name, check); a check answers None
    when it holds and its reason when not."""
    import product as tool

    product = os.path.join(scratch, "product")
    root = _ptree()
    tool_py = os.path.join(root, "tools", "product.py")
    tree = {"SAWOS_ROOT": root}
    head = _head_commit()

    # A tree reached through a pin is looked for in a cache of the row's own,
    # with no `git` to fetch it by, so no row and no mutation of the tools
    # can reach the network.
    empty = os.path.join(scratch, "empty-path")
    os.makedirs(empty)

    def offline(name):
        return {"SAWOS_CACHE": os.path.join(scratch, f"{name}-cache"),
                "PATH": empty}

    def bare(name, pin=None):
        """A product of `tools/sawos.py` alone, with `pin` as its pin."""
        path = os.path.join(scratch, name)
        os.makedirs(os.path.join(path, "tools"))
        shutil.copy(os.path.join(product, "tools", "sawos.py"),
                    os.path.join(path, "tools", "sawos.py"))
        if pin is not None:
            with open(os.path.join(path, "sawos.pin"), "w") as f:
                f.write(pin)
        return path

    def image(name, text):
        with open(os.path.join(product, "images", f"{name}.toml"), "w") as f:
            f.write(text)

    def made():
        r = _product_run([sys.executable, tool_py, "new", product])
        if r.returncode != 0:
            return f"new failed ({r.returncode}): {r.stdout}{r.stderr}"
        with open(os.path.join(product, "sawos.pin")) as f:
            if f'sha = "{head}"' not in f.read():
                return f"its sawos.pin does not pin {head}"
        for rel in ("tools/sawos.py", "images/hello-riscv32.toml",
                    "hello/Saw.toml", "box/Saw.toml", "images/box-arm64.toml",
                    "data/motd.txt"):
            if not os.path.isfile(os.path.join(product, rel)):
                return f"it has no {rel}"
        for _root, dirs, files in os.walk(product):
            for name in [*dirs, *files]:
                if name in tool.LEFT_BEHIND:
                    return f"it carries {name}"
        return None

    def made_twice():
        r = _product_run([sys.executable, tool_py, "new", product])
        return _refused(r, 1, "exists; a product is made in a new directory")

    def not_a_checkout(env=None):
        # A tree inside this checkout, so a search for a repository that
        # went past the tree's top would find this one.
        fixture = os.path.join(root, ".build", "product-fixture")
        shutil.rmtree(fixture, ignore_errors=True)
        try:
            os.makedirs(os.path.join(fixture, "tools"))
            shutil.copy(tool_py, os.path.join(fixture, "tools"))
            shutil.copytree(tool.TEMPLATE,
                            os.path.join(fixture, "templates", "product"))
            out = os.path.join(fixture, "made")
            r = _product_run([sys.executable,
                              os.path.join(fixture, "tools", "product.py"),
                              "new", out], env)
            if os.path.exists(out):
                return f"it made {out}: {r.stdout}{r.stderr}"
            return _refused(r, 1, "is not a git checkout")
        finally:
            shutil.rmtree(fixture, ignore_errors=True)

    def under_another_repository():
        # Git named this checkout's repository outright, which the search
        # for the tree's own must not take.
        git_dir = subprocess.run(
            ["git", "-C", root, "rev-parse", "--absolute-git-dir"],
            capture_output=True, text=True, check=True).stdout.strip()
        return not_a_checkout({"GIT_DIR": git_dir, "GIT_WORK_TREE": root})

    def leaves_build_state():
        source = os.path.join(scratch, "copy-source")
        dest = os.path.join(scratch, "copy-dest")
        for rel in ("keep.txt", "pkg/src/main.saw", "pkg/Saw.lock",
                    "pkg/.build/x", "build/x", "pkg/__pycache__/x"):
            os.makedirs(os.path.dirname(os.path.join(source, rel)),
                        exist_ok=True)
            with open(os.path.join(source, rel), "w") as f:
                f.write("x\n")
        os.symlink(root, os.path.join(source, ".sawos"))
        tool.copy_template(source, dest)
        for rel in ("keep.txt", "pkg/src/main.saw"):
            if not os.path.isfile(os.path.join(dest, rel)):
                return f"the copy has no {rel}"
        for rel in ("pkg/Saw.lock", "pkg/.build", "build", "pkg/__pycache__",
                    ".sawos"):
            if os.path.lexists(os.path.join(dest, rel)):
                return f"the copy carries {rel}"
        return None

    def usages():
        for args in ([], ["new"], ["build"]):
            r = _product_run([sys.executable, tool_py, *args])
            why = _refused(r, 2, "usage: python3 tools/product.py")
            if why is not None:
                return f"product.py {' '.join(args)}: {why}"
        return _refused(_sawos_py(product, []), 2,
                        "usage: python3 tools/sawos.py")

    def pin_refused(name, pin, text):
        return lambda: _refused(_sawos_py(bare(name, pin), ["build"],
                                          offline(name)), 1, text)

    def root_not_sawos():
        path = bare("not-sawos")
        return _refused(_sawos_py(path, ["build"], {"SAWOS_ROOT": path}), 1,
                        "is not a sawos tree")

    def link_not_a_link():
        path = bare("not-a-link")
        os.makedirs(os.path.join(path, ".sawos"))
        return _refused(_sawos_py(path, ["build"], tree), 1,
                        "exists and is not a link")

    def fenced():
        # What a run of the phase is given, read back from a run: a sawos
        # cache of its own, empty and in the scratch directory, and a git
        # that takes only local transports.
        probe = ("import os\nfor k in ('SAWOS_CACHE', 'GIT_ALLOW_PROTOCOL'):\n"
                 "    print(os.environ.get(k, ''))\n")
        first = _product_run([sys.executable, "-c", probe]).stdout.splitlines()
        second = _product_run([sys.executable, "-c", probe]).stdout.splitlines()
        if len(first) != 2 or len(second) != 2:
            return f"the probe printed {first!r} and {second!r}"
        cache, protocols = first
        if protocols != "file":
            return f"a run's GIT_ALLOW_PROTOCOL is {protocols!r}, not 'file'"
        if (not cache or os.path.dirname(cache) != scratch
                or not os.path.isdir(cache) or os.listdir(cache)):
            return (f"a run's SAWOS_CACHE is {cache!r}, not an empty "
                    f"directory of its own in {scratch}")
        if second[0] == cache:
            return f"two runs share the SAWOS_CACHE {cache}"
        return None

    def wifi_stripped():
        # The phase's runs, `tools/product.py` among them, are started
        # without the Wi-Fi variables even when this run holds them: the gate
        # builds stubs.
        probe = ("import os\nfor k in %r:\n"
                 "    print(k, os.environ.get(k, ''))\n" % (WIFI_VARIABLES,))
        # The variables are in the environment the run is given, never in
        # this process's own, which the cases' threads read.
        held = {**os.environ, **{k: "sawos-test-" + k.lower()
                                 for k in WIFI_VARIABLES}}
        said = _product_run([sys.executable, "-c", probe], base=held).stdout
        if "sawos-test" in said:
            return f"a run of the phase holds the Wi-Fi variables: {said!r}"
        if len(said.splitlines()) != len(WIFI_VARIABLES):
            return f"the probe printed {said!r}"
        return None

    def root_wins_over_pin():
        path = bare("root-and-pin", f'sha = "{head}"\n')
        env = offline("root-and-pin")
        env.update(tree)
        why = _refused(_sawos_py(path, ["frobnicate"], env), 2,
                       "unknown command `frobnicate`")
        if why is not None:
            return why
        if os.readlink(os.path.join(path, ".sawos")) != root:
            return "its .sawos does not name the tree SAWOS_ROOT names"
        return None

    def fetch_publishes():
        # The fetch's own steps, without a fetch: each fetch of one pin
        # checks out into a directory of its own, and one that finds a tree
        # already published takes it.
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "product_sawos", os.path.join(product, "tools", "sawos.py"))
        sawos = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sawos)
        cache = os.path.join(scratch, "publish-cache")
        first, second = sawos.partial(cache, head), sawos.partial(cache, head)
        if first == second or not (os.path.isdir(first)
                                   and os.path.isdir(second)):
            return f"two fetches share a partial directory: {first}"
        for tmp in (first, second):
            os.makedirs(os.path.join(tmp, "tools"))
            with open(os.path.join(tmp, "tools", "product.py"), "w") as f:
                f.write("\n")
        dest = os.path.join(cache, head)
        if sawos.publish(first, dest) != dest or not sawos.is_sawos(dest):
            return "the first fetch's tree was not published"
        if sawos.publish(second, dest) != dest or os.path.exists(second):
            return "the second fetch did not take the published tree"
        if os.path.exists(first):
            return "the first fetch's directory is still there"
        junk = os.path.join(cache, "junk")
        os.makedirs(os.path.join(junk, "x"))
        third = sawos.partial(cache, head)
        try:
            sawos.publish(third, junk)
        except sawos.Refusal as e:
            if "is not a sawos tree" not in str(e) or os.path.exists(third):
                return f"publishing over a non-tree: {e}"
            return None
        return "a checkout was published over a directory that is no tree"

    def flash_no_flash():
        # Refused before anything is built: no board image's directory.
        why = _refused(_sawos_py(product, ["flash", "hello-riscv32"], tree), 1,
                       "the board riscv32-virt has no [flash], so an image for "
                       "it is not written to a part")
        out = os.path.join(product, "build", "hello-riscv32.board")
        if why is None and os.path.exists(out):
            return f"the refusal came after a build: {out} exists"
        return why

    def builder_refuses():
        image("x-refused", '[image]\nname = "x"\nboard = "riscv32-virt"\n'
              'tick = false\n')
        try:
            r = _sawos_py(product, ["build", "x-refused"], tree)
        finally:
            os.remove(os.path.join(product, "images", "x-refused.toml"))
        why = _refused(r, 1, "error: ")
        if why is None and ("Traceback" in r.stderr
                            or "x-refused.toml" not in r.stderr):
            return f"the builder's refusal is not the tool's: {r.stderr!r}"
        return why

    def relinks():
        path = bare("relinked")
        os.symlink(scratch, os.path.join(path, ".sawos"))
        why = _refused(_sawos_py(path, ["frobnicate"], tree), 2,
                       "unknown command `frobnicate`")
        if why is not None:
            return why
        if os.readlink(os.path.join(path, ".sawos")) != root:
            return "its .sawos does not name the tree SAWOS_ROOT names"
        return None

    def pinned_from_cache():
        path = bare("pinned", f'sha = "{head}"\n')
        cache = os.path.join(scratch, "cache")
        os.makedirs(cache)
        os.symlink(root, os.path.join(cache, head))
        why = _refused(_sawos_py(path, ["frobnicate"],
                                 {"SAWOS_CACHE": cache, "PATH": empty}),
                       2, "unknown command `frobnicate`")
        if why is None and (os.readlink(os.path.join(path, ".sawos"))
                            != os.path.join(cache, head)):
            return "its .sawos does not name the cached tree"
        return why

    def cache_not_sawos():
        path = bare("cached-junk", f'sha = "{head}"\n')
        cache = os.path.join(scratch, "junk-cache")
        os.makedirs(os.path.join(cache, head))
        return _refused(_sawos_py(path, ["build"],
                                  {"SAWOS_CACHE": cache, "PATH": empty}), 1,
                        "is in the sawos cache and is not a sawos tree")

    def fetch_of(name, settings, hook=False, index=False, variables=None):
        """Run a copy of `tools/sawos.py` that fetches a commit of a repository
        of the row's own, named by the person's global configuration in place
        of the real upstream, with `settings` in that configuration, a
        `post-checkout` hook that fails when `hook`, the index of another
        repository named by `GIT_INDEX_FILE` when `index`, and `variables` in
        its environment. The commit has a file its own attributes mark as text
        and a link beside the tree's entry. Answer why the fetch failed, or
        the caller's index or the fetched bytes were not as they must be."""
        local = subprocess.run(["git", "rev-parse", "--local-env-vars"],
                               check=True, capture_output=True,
                               text=True).stdout.split()
        env = {k: v for k, v in os.environ.items() if k not in local}
        with open(os.path.join(product, "tools", "sawos.py")) as f:
            url = re.search(r'^UPSTREAM_URL = "([^"]*)"', f.read(),
                            re.M).group(1)

        def git(repo, *args):
            return subprocess.run(
                ["git", "-c", "user.name=sawos", "-c", "user.email=s@localhost",
                 "-c", "commit.gpgsign=false", *args], cwd=repo, check=True,
                env=env, capture_output=True, text=True).stdout.strip()

        def repo_of(rel, files, link=None):
            repo = os.path.join(scratch, f"{name}-{rel}")
            os.makedirs(repo)
            for file, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(repo, file)),
                            exist_ok=True)
                with open(os.path.join(repo, file), "w") as f:
                    f.write(text)
            if link is not None:
                os.symlink(link[1], os.path.join(repo, link[0]))
            git(repo, "init", "-q")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "one")
            return repo, git(repo, "rev-parse", "HEAD")

        text = "import sys\nsys.exit(0)\n"
        upstream, sha = repo_of("up", {"tools/product.py": text,
                                       ".gitattributes": "marked.txt text\n",
                                       "marked.txt": "one\ntwo\n"},
                                link=("link", "marked.txt"))
        theirs, _ = repo_of("theirs", {"mine.txt": "mine\n"})
        their_index = os.path.join(theirs, ".git", "index")
        with open(their_index, "rb") as f:
            whole = f.read()
        config = os.path.join(scratch, f"{name}-config")
        lines = [f'[url "file://{upstream}"]\n\tinsteadOf = {url}\n',
                 *settings]
        if hook:
            hooks = os.path.join(scratch, f"{name}-hooks")
            os.makedirs(hooks)
            with open(os.path.join(hooks, "post-checkout"), "w") as f:
                f.write("#!/bin/sh\nexit 1\n")
            os.chmod(os.path.join(hooks, "post-checkout"), 0o755)
            lines.append(f"[core]\n\thooksPath = {hooks}\n")
        with open(config, "w") as f:
            f.writelines(lines)
        path = bare(name, f'sha = "{sha}"\n')
        cache = os.path.join(scratch, f"{name}-cache")
        more = {"SAWOS_CACHE": cache, "GIT_CONFIG_GLOBAL": config}
        if index:
            more["GIT_INDEX_FILE"] = their_index
        more.update(variables or {})
        r = _sawos_py(path, ["frobnicate"], more)
        if r.returncode != 0:
            return f"the fetch did not reach the tree: {r.stderr}"
        with open(os.path.join(cache, sha, "tools", "product.py"), "rb") as f:
            if f.read() != text.encode():
                return "the cached commit's bytes are not the commit's"
        with open(os.path.join(cache, sha, "marked.txt"), "rb") as f:
            if f.read() != b"one\ntwo\n":
                return "the bytes of a file marked as text are not the commit's"
        if not os.path.islink(os.path.join(cache, sha, "link")):
            return "the commit's link is no link"
        with open(their_index, "rb") as f:
            if f.read() != whole:
                return "the caller's index was written"
        return None

    def fetch_leaves_index():
        return fetch_of("fetch-index", [], index=True)

    def fetch_keeps_bytes():
        # Each of a person's ways to other bytes, by itself: the settings of
        # line ends, an attributes file of theirs and one their template puts
        # into every repository they make, by its setting and by its variable,
        # links written as files, and a default object format that has none of
        # the commits of ours.
        crlf = "* text eol=crlf\n"
        mine = os.path.join(scratch, "their-attributes")
        with open(mine, "w") as f:
            f.write(crlf)
        template = os.path.join(scratch, "their-template")
        os.makedirs(os.path.join(template, "info"))
        with open(os.path.join(template, "info", "attributes"), "w") as f:
            f.write(crlf)
        for name, setting, variables in (
                ("fetch-crlf", "[core]\n\tautocrlf = true\n", None),
                ("fetch-eol", "[core]\n\teol = crlf\n", None),
                ("fetch-attributes", f"[core]\n\tattributesFile = {mine}\n",
                 None),
                ("fetch-template", f"[init]\n\ttemplateDir = {template}\n",
                 None),
                ("fetch-template-variable", "",
                 {"GIT_TEMPLATE_DIR": template}),
                ("fetch-links", "[core]\n\tsymlinks = false\n", None),
                ("fetch-format", "[init]\n\tdefaultObjectFormat = sha256\n",
                 None)):
            why = fetch_of(name, [setting], variables=variables)
            if why is not None:
                return f"{name}: {why}"
        return None

    def fetch_runs_no_hook():
        return fetch_of("fetch-hook", [], hook=True)

    def fetch_needs_git():
        path = bare("no-git", f'sha = "{head}"\n')
        return _refused(_sawos_py(path, ["build"], offline("no-git")), 1,
                        "needs `git`")

    def product_refused(args, text, status=1):
        return lambda: _refused(_sawos_py(product, args, tree), status, text)

    def image_refused(name, text, refusal):
        def check():
            image(name, text)
            try:
                return _refused(_sawos_py(product, ["build", name], tree), 1,
                                refusal)
            finally:
                os.remove(os.path.join(product, "images", f"{name}.toml"))
        return check

    def no_images():
        path = bare("no-images")
        return _refused(_sawos_py(path, ["build"], tree), 1,
                        "there is no image description in")

    def builds():
        # The ESP32-S3's image is the S3 smoke's to build, with Espressif's
        # tools, which this run does not need.
        os.remove(os.path.join(product, "images", "hello-esp32s3.toml"))
        shutil.copytree(PRODUCT_FIXTURE, product, dirs_exist_ok=True)
        # The arm64 images are built by the `test` that boots them.
        r = _sawos_py(product, ["build", "hello-riscv32", "fails"], tree)
        if r.returncode != 0:
            return f"build failed ({r.returncode}): {r.stdout}{r.stderr}"
        for rel in ("hello-riscv32/hello-riscv32.elf", "fails/fails.elf",
                    "riscv32/sosimage.profile.json"):
            if not os.path.isfile(os.path.join(product, "build", rel)):
                return f"it built no build/{rel}"
        return None

    def tests_pass():
        r = _sawos_py(product, ["test", "hello-riscv32"], tree)
        ok, reason = _check({"expect_out": [*PRODUCT_HELLO,
                                            "test hello-riscv32: passed"],
                             "expect_clean_exit": True},
                            ARCHES[0], r.returncode, r.stdout, False)
        return None if ok else f"{reason}; stderr {r.stderr!r}"

    def tests_fail():
        r = _sawos_py(product, ["test", "fails", "hello-riscv32"], tree)
        ok, reason = _check({"expect_out": [
                                "test fails: failed (the kernel's exit "
                                "status is 3)",
                                *PRODUCT_HELLO,
                                "test hello-riscv32: passed"],
                             "expect_clean_exit": False, "expect_status": 1},
                            ARCHES[0], r.returncode, r.stdout, False)
        return None if ok else f"{reason}; stderr {r.stderr!r}"

    arm64 = next(a for a in ARCHES if a["name"] == "arm64")
    box = os.path.join(product, "box")
    box_images = ("box-arm64", "box-fails-arm64")
    boxed = {}

    def box_tested():
        # One run of `test` for the three images: each row below judges its
        # part of the transcript.
        if "run" not in boxed:
            # The failing image is the template's with its file left out of
            # the archive: `box cat` cannot open it and `box run` ends with
            # that status. Its `[[launch]]` is the template's, so `procd`, whose
            # build input it is, is built once for both.
            with open(os.path.join(product, "images",
                                   "box-arm64.toml")) as f:
                text = f.read()
            motd = '  { path = "/etc/motd", file = "data/motd.txt" },\n'
            if motd not in text:
                raise ToolError("the template's image has no /etc/motd")
            with open(os.path.join(product, "images",
                                   "box-fails-arm64.toml"), "w") as f:
                f.write(text.replace(motd, "").replace(
                    'name = "box-arm64"', 'name = "box-fails-arm64"'))
            boxed["run"] = _sawos_py(product, ["test", *box_images], tree)
        return boxed["run"]

    def box_part(name):
        """What `test` printed up to the verdict of one image, after the
        verdict of the one before it: `(text, all)`, text None without one."""
        out = box_tested().stdout
        at = 0
        for image in box_images:
            end = out.find(f"test {image}: ", at)
            if end < 0:
                continue
            end = out.find("\n", end) + 1
            if image == name:
                return out[at:end], out
            at = end
        return None, out

    def box_hosted():
        # The package builds and tests on the host with nothing of ours: its
        # own `blade test`, in its own directory.
        env = _environ()
        env["SAWC"] = tc().sawc_env_value()
        blade = _build_blade(os.path.join(product, "build", "host"))
        r = _blade_test(blade, box, env)
        if r.returncode != 0 or "1 passed" not in r.stdout:
            return (f"blade test in box/ exited {r.returncode}: "
                    f"{r.stdout}{r.stderr}")
        return None

    def box_ordinary():
        found = tool.sawos_lines(box)
        return None if not found else "box/ says: " + "; ".join(found)

    def box_names(file, text, why):
        """The package with `text` added to `file` is found to say `why`."""
        def check():
            copy = os.path.join(scratch, "box-names")
            shutil.rmtree(copy, ignore_errors=True)
            shutil.copytree(box, copy,
                            ignore=shutil.ignore_patterns(".build", "Saw.lock"))
            with open(os.path.join(copy, file), "a") as f:
                f.write(text)
            found = tool.sawos_lines(copy)
            if not any(why in line for line in found):
                return f"{file} with {text!r} added is found {found!r}, not {why!r}"
            return None
        return check

    def box_passes():
        part, out = box_part("box-arm64")
        if part is None:
            return f"no verdict for box-arm64: {out}"
        if not os.path.isfile(os.path.join(product, "build", "box-arm64",
                                           "box-arm64.elf")):
            return "`test` built no build/box-arm64/box-arm64.elf"
        ok, reason = _check({"expect_out": [
            "{banner}",
            "SOS procd: first program /bin/box: pid 1",
            "a banner from the environment",
            "a file the product put in the image",
            "typed on standard input",
            "root: procd ended status=65536",
            "test box-arm64: passed"],
            "expect_clean_exit": True}, arm64, 0, part, False)
        return None if ok else f"{reason}; stderr {box_tested().stderr!r}"

    def box_ends_with(name, status, line):
        def check():
            part, out = box_part(name)
            if part is None:
                return f"no verdict for {name}: {out}"
            want = (f"test {name}: failed (the kernel's exit status is "
                    f"{status})")
            if want not in part:
                return f"{name}: {line}: expected {want!r} in {part!r}"
            if box_tested().returncode != 1:
                return (f"test exited {box_tested().returncode}, not 1, "
                        "with an image failing")
            return None
        return check

    # Parts and other products: a product that includes a part of another,
    # which is fetched from a local repository (the fence allows no other
    # transport) and copied under `.products/`.
    util_files = {
        "images/util.toml": (
            'format = 1\n[part]\nname = "util"\n[archive]\nfiles = [\n'
            '  { path = "/bin/box", package = "box", std = true },\n'
            '  { path = "/bin/b-cat", link = "/bin/box" },\n'
            '  { path = "/bin/b-other", link = "/bin/box" },\n]\n'
            # The part launches a program of its own, which an image that
            # includes it runs beside its own.
            '[[launch]]\nname = "helper"\n'
            'args = ["/bin/b-cat", "run", "/bin/b-other"]\n'
            'env = ["PATH=/bin"]\n')}
    uses = {}

    def commit(repo, files, message):
        """Commit `files` (path -> text) to the repository `repo`, made when
        it is not there; answer the commit."""
        env = {k: v for k, v in os.environ.items()
               if k not in ("GIT_DIR", "GIT_WORK_TREE")}
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(repo, rel)),
                        exist_ok=True)
            with open(os.path.join(repo, rel), "w") as f:
                f.write(text)
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=sawos", "-c", "user.email=s@localhost",
                      "-c", "commit.gpgsign=false", "commit", "-q",
                      "-m", message]):
            subprocess.run(["git", *args], cwd=repo, check=True, env=env,
                           capture_output=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                              check=True, env=env, capture_output=True,
                              text=True).stdout.strip()

    def util_repo():
        if "util" not in uses:
            repo = os.path.join(scratch, "util-repo")
            shutil.copytree(os.path.join(root, "templates", "product", "box"),
                            os.path.join(repo, "box"))
            uses["util"] = (repo, commit(repo, util_files, "one"))
        return uses["util"]

    def uses_product(name, image_text, sha=None, extra=None):
        """A product that names the util repository's commit as `util` and
        has the image `image_text` as `app-arm64`, and a package `own`."""
        repo, first = util_repo()
        path = os.path.join(scratch, name)
        os.makedirs(os.path.join(path, "tools"))
        os.makedirs(os.path.join(path, "images"))
        shutil.copy(os.path.join(product, "tools", "sawos.py"),
                    os.path.join(path, "tools", "sawos.py"))
        files = {"products.toml": f'[util]\nurl = "{repo}"\nsha = "{sha or first}"\n',
                 "own/Saw.toml": '[package]\nname = "own"\nversion = "0.1.0"\n',
                 "own/src/main.saw": 'func main() {\n    print("the image\'s '
                                     'own program ran")\n}\n',
                 "images/app-arm64.toml": image_text, **(extra or {})}
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(path, rel)),
                        exist_ok=True)
            with open(os.path.join(path, rel), "w") as f:
                f.write(text)
        return path

    def app_image(first, skip='skip = ["/bin/b-other"]', own=True,
                  include='util:images/util.toml'):
        files = ('files = [ { path = "/bin/b-other", package = "own", '
                 'std = true } ]\n') if own else ""
        skipped = f", {skip}" if skip else ""
        return ('format = 1\n[image]\nname = "app-arm64"\n'
                'extends = "sawos:images/std-arm64.toml"\n[[launch]]\n'
                f'name = "app"\nargs = [{first}]\nenv = ["PATH=/bin"]\n'
                'terminal = true\non-exit = "shutdown"\n[archive]\n'
                f'include = [ {{ file = "{include}"{skipped} }} ]\n{files}')

    run_first = '"/bin/b-cat", "run", "/bin/b-other"'

    def uses_app():
        if "app" not in uses:
            # The pool the programs are loaded into is stated far too short:
            # the one that boots runs them out of the pool the builder raised,
            # `box` and the program it starts, both at once.
            uses["app"] = uses_product(
                "app", app_image(run_first)
                + '[[pool]]\nname = "images"\nlen = 0x1000\n')
        return uses["app"]

    def uses_tested():
        # One boot: a program of the other product runs through a link of its
        # part, and runs the image's own program, which took the place of the
        # one the include skipped.
        if "run" not in uses:
            uses["run"] = _sawos_py(uses_app(), ["test", "app-arm64"], tree)
        return uses["run"]

    def parts_boot():
        r = uses_tested()
        ok, reason = _check({"expect_out": [
            "{banner}",
            "SOS procd: first program /bin/b-cat: pid 1",
            "SOS procd: first program /bin/b-cat: pid 2",
            "the image's own program ran",
            "root: procd ended status=65536",
            "test app-arm64: passed"], "expect_clean_exit": True},
            arm64, r.returncode, r.stdout, False)
        return None if ok else f"{reason}; stderr {r.stderr!r}"

    def parts_said():
        app = uses_app()
        r = uses_tested()
        want = (f"part util {os.path.join(app, '.products', 'util', 'images', 'util.toml')}"
                f", included by {os.path.join(app, 'images', 'app-arm64.toml')}")
        if want not in r.stdout:
            return f"the builder does not say {want!r}: {r.stdout[:3000]}"
        copy = os.path.join(app, ".products", "util")
        if os.readlink(os.path.join(copy, ".sawos")) != os.path.realpath(root):
            return "the copy's .sawos is not the tree in use"
        if os.path.lexists(os.path.join(copy, ".toolchain")):
            return "a .toolchain was made for a product no manifest of which names it"
        with open(os.path.join(copy, tool.STAMP)) as f:
            if f.read() != f"{util_repo()[0]} {util_repo()[1]}\n":
                return "the copy does not say which commit it is"
        return None

    def parts_variant(name, text, refusal):
        def check():
            app = uses_app()
            file = os.path.join(app, "images", f"{name}.toml")
            with open(file, "w") as f:
                f.write(text)
            try:
                return _refused(_sawos_py(app, ["build", name], tree), 1,
                                refusal)
            finally:
                os.remove(file)
        return check

    def parts_pool():
        # An image that extends a base has the pool its programs are loaded
        # into as long as they need, whatever it states: a pool of 4 KiB is
        # raised; and one that cannot be raised is refused with the need.
        app = uses_app()
        text = app_image(run_first) + '[[pool]]\nname = "images"\nlen = 0x1000\n'
        with open(os.path.join(app, "images", "pool.toml"), "w") as f:
            f.write(text)
        try:
            r = _sawos_py(app, ["build", "pool"], tree)
            if r.returncode != 0:
                return f"build failed ({r.returncode}): {r.stdout}{r.stderr}"
            found = re.search(r"pool images region=0x[0-9a-f]+\+0x([0-9a-f]+)",
                              r.stdout)
            if not found or int(found.group(1), 16) <= 0x1000:
                return f"the pool was not raised: {r.stdout[-1500:]}"
            with open(os.path.join(app, "images", "pool.toml"), "w") as f:
                f.write(text + '[[pool]]\nname = "users"\nlen = 0x1DC00000\n')
            return _refused(_sawos_py(app, ["build", "pool"], tree), 1,
                            "the archive's programs need ")
        finally:
            os.remove(os.path.join(app, "images", "pool.toml"))

    def parts_foreign_dir():
        # What is at `.products/NAME` and is not a link or a copy this tool
        # made is someone's: left as it is, and refused, for a copy and for
        # a checkout alike.
        repo = util_repo()[0]
        app = uses_product("app-foreign", app_image(run_first))
        there = os.path.join(app, ".products", "util")
        os.makedirs(os.path.join(there, "images"))
        shutil.copy(os.path.join(repo, "images", "util.toml"),
                    os.path.join(there, "images", "util.toml"))
        work = os.path.join(there, "work.txt")
        with open(work, "w") as f:
            f.write("work in progress\n")
        checkout = os.path.join(scratch, "util-foreign-checkout")
        shutil.copytree(repo, checkout, ignore=shutil.ignore_patterns(".git"))
        os.symlink(root, os.path.join(checkout, ".sawos"))
        for env in (tree, {**tree, "UTIL_ROOT": checkout}):
            why = _refused(_sawos_py(app, ["build"], env), 1,
                           "is not a copy this tool made")
            if why is not None:
                return why
            if not os.path.isfile(work):
                return "the directory was removed"
        return None

    def parts_named_refused():
        app = uses_app()
        with open(os.path.join(app, "images", "some-part.toml"), "w") as f:
            f.write(util_files["images/util.toml"])
        try:
            if "some-part" in [n for n, _p in tool.image_files(app, [])]:
                return "`build` with no names takes a part"
            return _refused(_sawos_py(app, ["build", "some-part"], tree), 1,
                            "is a part, which images include")
        finally:
            os.remove(os.path.join(app, "images", "some-part.toml"))

    def parts_checkout():
        # NAME_ROOT: a checkout is linked, needs the links its owner makes,
        # and has nothing written into it but what a build writes.
        repo = util_repo()[0]
        checkout = os.path.join(scratch, "util-checkout")
        shutil.copytree(repo, checkout, ignore=shutil.ignore_patterns(".git"))
        app = uses_product("app-checkout", app_image(run_first))
        env = {**tree, "UTIL_ROOT": checkout}
        why = _refused(_sawos_py(app, ["build"], env), 1,
                       f"the checkout {checkout} of the product util has no "
                       f"`.sawos`: `ln -s {os.path.realpath(root)} "
                       f"{checkout}/.sawos`")
        if why is not None:
            return why
        os.symlink(root, os.path.join(checkout, ".sawos"))
        before = sorted(os.listdir(checkout))
        r = _sawos_py(app, ["build"], env)
        if r.returncode != 0:
            return f"build failed ({r.returncode}): {r.stdout}{r.stderr}"
        link = os.path.join(app, ".products", "util")
        if not os.path.islink(link) or os.readlink(link) != checkout:
            return f"{link} is not a link to the checkout"
        if sorted(os.listdir(checkout)) != before:
            return f"something was written into the checkout: {os.listdir(checkout)}"
        if "included by" not in r.stdout:
            return f"no line for the part: {r.stdout[:2000]}"
        return None

    def parts_new_sha():
        # A changed sha makes the copy anew; the old one is gone.
        repo, _first = util_repo()
        more = dict(util_files)
        more["images/util.toml"] = util_files["images/util.toml"].replace(
            ' link = "/bin/box" },\n]\n', ' link = "/bin/box" },\n'
            '  { path = "/bin/b-more", link = "/bin/box" },\n]\n')
        second = commit(repo, more, "two")
        uses["second"] = second
        app = uses_app()
        with open(os.path.join(app, "products.toml"), "w") as f:
            f.write(f'[util]\nurl = "{repo}"\nsha = "{second}"\n')
        r = _sawos_py(app, ["build", "app-arm64"], tree)
        if r.returncode != 0:
            return f"build failed ({r.returncode}): {r.stdout}{r.stderr}"
        with open(os.path.join(app, ".products", "util", "images",
                               "util.toml")) as f:
            if "/bin/b-more" not in f.read():
                return "the copy is not the new commit's"
        with open(os.path.join(app, ".products", "util", tool.STAMP)) as f:
            if second not in f.read():
                return "the copy does not say the new commit"
        return None

    def parts_lang_pin():
        repo, _first = util_repo()
        bad = commit(repo, {"sawlang.pin": 'version = "0.1.0"\nsha = "' + "a" * 40
                            + '"\n'}, "three")
        app = uses_product("app-pin", app_image(run_first), sha=bad)
        r = _sawos_py(app, ["build"], tree)
        return _refused(r, 1, "the product util's ") or (
            None if "sawlang.pin pins sawlang 0.1.0 (" + "a" * 40 + ")"
            in r.stderr and "name a commit of util that pins" in r.stderr
            else f"the line does not say the pin and the mend: {r.stderr!r}")

    def parts_two_versions():
        # Two products name `z` at two commits, and the image's own file says
        # nothing of it: refused with both, and what to do.
        z_repo = os.path.join(scratch, "z-repo")
        z1 = commit(z_repo, {"images/z.toml": 'format = 1\n[part]\nname = "z"\n'
                             '[archive]\nfiles = [ { path = "/z", dir = true } ]\n'},
                    "one")
        z2 = commit(z_repo, {"README": "two\n"}, "two")
        names = {}
        for x, z in (("x", z1), ("y", z2)):
            repo = os.path.join(scratch, f"{x}-repo")
            names[x] = (repo, commit(repo, {
                "products.toml": f'[z]\nurl = "{z_repo}"\nsha = "{z}"\n',
                f"images/{x}.toml": f'format = 1\n[part]\nname = "{x}"\n'
                                    '[archive]\ninclude = [ { file = '
                                    '"z:images/z.toml" } ]\n'}, "one"))
        path = os.path.join(scratch, "two-versions")
        os.makedirs(os.path.join(path, "images"))
        os.makedirs(os.path.join(path, "tools"))
        shutil.copy(os.path.join(product, "tools", "sawos.py"),
                    os.path.join(path, "tools", "sawos.py"))
        with open(os.path.join(path, "products.toml"), "w") as f:
            for x, (repo, sha) in names.items():
                f.write(f'[{x}]\nurl = "{repo}"\nsha = "{sha}"\n')
        with open(os.path.join(path, "images", "i.toml"), "w") as f:
            f.write('format = 1\n[image]\nname = "i"\n'
                    'extends = "sawos:images/std-arm64.toml"\n[[launch]]\n'
                    'name = "x"\nargs = ["/bin/x"]\n[archive]\n'
                    'include = [ { file = "x:images/x.toml" }, '
                    '{ file = "y:images/y.toml" } ]\n')
        r = _sawos_py(path, ["build"], tree)
        why = _refused(r, 1, "name another version of the product z each")
        if why is None and ("state one there" not in r.stderr
                            or "the products x and y" not in r.stderr):
            return f"the refusal does not name both and the mend: {r.stderr!r}"
        return why

    def parts_equal_inline():
        # An include is the entries stated where it is: an image that includes
        # a part of its product and one that states the same entries build the
        # same image, byte for byte.
        entries = ('  { path = "/bin/b-other", package = "own", std = true },\n'
                   '  { path = "/bin/b-two", link = "/bin/b-other" },\n')
        elfs = []
        for name, archive, extra in (
                ("with-part", 'include = [ { file = "images/mine.toml" } ]\n',
                 {"images/mine.toml": 'format = 1\n[part]\nname = "mine"\n'
                                      f'[archive]\nfiles = [\n{entries}]\n'}),
                ("inline", f"files = [\n{entries}]\n", {})):
            path = os.path.join(scratch, f"equal-{name}")
            os.makedirs(os.path.join(path, "tools"))
            os.makedirs(os.path.join(path, "images"))
            shutil.copy(os.path.join(product, "tools", "sawos.py"),
                        os.path.join(path, "tools", "sawos.py"))
            for rel, text in {
                    "own/Saw.toml": '[package]\nname = "own"\nversion = "0.1.0"\n',
                    "own/src/main.saw": 'func main() {\n    print("own")\n}\n',
                    "images/same-arm64.toml":
                        'format = 1\n[image]\nname = "same-arm64"\n'
                        'extends = "sawos:images/std-arm64.toml"\n[[launch]]\n'
                        'name = "b"\nargs = ["/bin/b-other"]\n[archive]\n' + archive,
                    **extra}.items():
                os.makedirs(os.path.dirname(os.path.join(path, rel)),
                            exist_ok=True)
                with open(os.path.join(path, rel), "w") as f:
                    f.write(text)
            r = _sawos_py(path, ["build", "same-arm64"], tree)
            if r.returncode != 0:
                return f"build of {name} failed ({r.returncode}): {r.stdout}{r.stderr}"
            if (name == "with-part") != ("part mine " in r.stdout):
                return f"the builder's lines for {name}: {r.stdout[:1500]}"
            elfs.append(_file_sha256(os.path.join(
                path, "build", "same-arm64", "same-arm64.elf")))
        if elfs[0] != elfs[1]:
            return f"the two images differ: {elfs}"
        return None

    def parts_helpers():
        # The words the builder prints are read as they are written, and
        # a product's variable is its name in upper case.
        needs, found = tool.reached("need a\nproduct a - /r aaaa\n"
                                    "product b p /r2 cccc\n\n")
        if needs != ["a"] or found != {"a": [("-", "/r", "aaaa")],
                                       "b": [("p", "/r2", "cccc")]}:
            return f"reached read {needs!r} and {found!r}"
        if tool.decide("/p", "a", [("-", "u", "1"), ("q", "v", "2")]) != ("u", "1"):
            return "the image's own file does not decide"
        if tool.decide("/p", "a", [("q", "u", "1"), ("r", "u", "1")]) != ("u", "1"):
            return "two products that agree are refused"
        try:
            tool.decide("/p", "a", [("q", "u", "1"), ("r", "u", "2")])
        except tool.Refusal as e:
            if "the products q and r" not in str(e):
                return str(e)
        else:
            return "two versions of one product are taken"
        if tool.root_variable("saw-box") != "SAW_BOX_ROOT":
            return f"root_variable gives {tool.root_variable('saw-box')}"
        # A line that is none of the builder's is refused, and so is a name
        # nobody states.
        for said in ("product a - /r with space aaaa\n", "need\n", "huh\n"):
            try:
                tool.reached(said)
            except tool.Refusal as e:
                if "does not understand" not in str(e):
                    return str(e)
            else:
                return f"{said!r} is taken"
        try:
            tool.decide("/p", "a", [])
        except tool.Refusal as e:
            if "no products.toml states the product a" not in str(e):
                return str(e)
        else:
            return "a product nobody states is decided"
        return parts_rounds()

    def parts_rounds():
        # The image includes A and B. A names C at 1, B names D, and D names C
        # at 2: C is made in the second round from A's word alone, and D's
        # comes in the third, with C made. The refusal is the third round's.
        rounds = iter([
            "need a\nneed b\nproduct a - /a 1\nproduct b - /b 1\n",
            "need c\nneed d\nproduct c a /c 1\nproduct d b /d 1\n",
            "product c a /c 1\nproduct c d /c 2\nproduct d b /d 1\n"])
        made = []
        path = os.path.join(scratch, "rounds")
        saved = tool.make_product, tool.check_lang_pin
        tool.make_product = lambda product, name, *rest: made.append(name)
        tool.check_lang_pin = lambda *args: None
        try:
            try:
                tool.make_products(lambda made: next(rounds), path, None, {})
            except tool.Refusal as e:
                if "name another version of the product c" not in str(e):
                    return str(e)
            else:
                return "a word that comes late, about a product already made, is taken"
        finally:
            tool.make_product, tool.check_lang_pin = saved
        if made != ["a", "b", "c", "d"]:
            return f"the rounds made {made!r}"
        return None

    # A process of its own that makes the product `util` at a commit, for what
    # a command does that is killed, that waits or that has another's
    # environment. It dies, as a killed one does, at the DIE-th step that
    # changes a name or a tree, with the tree half copied or half removed.
    maker = '''
import os
import shutil
import sys
tools, product, url, sha, die = sys.argv[1:]
sys.path.insert(0, tools)
import product as tool
left = int(die)

def step(real, half):
    def call(*args, **more):
        global left
        if left == 0:
            half(*args)
            os._exit(9)
        left -= 1
        return real(*args, **more)
    return call

def half_removed(path, *_rest):
    for name in (tool.STAMP, "products.toml"):
        if os.path.exists(os.path.join(path, name)):
            os.remove(os.path.join(path, name))

os.rename = step(os.rename, lambda *a: None)
shutil.copytree = step(shutil.copytree, lambda _a, to, *r: os.makedirs(to))
shutil.rmtree = step(shutil.rmtree, half_removed)
held = tool.make_products(
    lambda made: "product util - %s %s\\n" % (url, sha), product, None,
    os.environ)
'''

    def maker_command(app, sha, die=-1):
        file = os.path.join(scratch, "maker.py")
        with open(file, "w") as f:
            f.write(maker)
        return [sys.executable, "-B", file, os.path.join(root, "tools"), app,
                util_repo()[0], sha, str(die)]

    def maker_env(**more):
        return {**os.environ, "SAWOS_PRODUCTS_CACHE":
                os.path.join(scratch, "maker-cache"), **more}

    def second_commit():
        if "other" not in uses:
            uses["other"] = commit(util_repo()[0], {"which.txt": "other\n"},
                                   "another")
        return uses["other"]

    def parts_pin_moves():
        # A copy of the commit before is not read: a pin that moves to a commit
        # with a new part, or to the one that mends a fault, is taken, as is
        # one whose new commit names another commit of a third product, and a
        # checkout's fault goes with the checkout.
        uses_tested()
        builder = os.path.join(root, "tools", "sosimage", ".build", "host",
                               "sosimage")
        part = ('format = 1\n[part]\nname = "{0}"\n[archive]\n{1}files = [ '
                '{{ path = "/{0}", dir = true }} ]\n')
        third = os.path.join(scratch, "moves-third")
        t1 = commit(third, {"images/t.toml": part.format("t", "")}, "one")
        t2 = commit(third, {"README": "two\n"}, "two")
        used = os.path.join(scratch, "moves-used")
        brings = 'include = [ { file = "third:images/t.toml" } ]\n'
        names = '[third]\nurl = "{}"\nsha = "{}"\n'
        shas = [commit(used, files, "a commit") for files in (
            {"images/u.toml": part.format("u", ""), "README": "0\n"},
            {"images/new.toml": part.format("new", "")},
            {"images/new.toml": part.format("new", "") + "[wrong]\nx = 1\n"},
            {"images/new.toml": part.format("new", "")},
            {"products.toml": names.format(third, t1),
             "images/u.toml": part.format("u", brings)},
            {"products.toml": names.format(third, t2)})]
        path = os.path.join(scratch, "moves")
        os.makedirs(os.path.join(path, "images"))
        file = os.path.join(path, "images", "i.toml")
        checkout = os.path.join(scratch, "moves-checkout")
        shutil.copytree(used, checkout, ignore=shutil.ignore_patterns(".git"))
        os.symlink(root, os.path.join(checkout, ".sawos"))
        with open(os.path.join(checkout, "images", "u.toml"), "a") as f:
            f.write("[half_typed]\n")

        def make(sha, include, **env):
            with open(os.path.join(path, "products.toml"), "w") as f:
                f.write(f'[util]\nurl = "{used}"\nsha = "{sha}"\n')
            with open(file, "w") as f:
                f.write(app_image(run_first, skip="", own=False,
                                  include=include))

            def ask(made):
                r = _product_run([builder, "products", root, path,
                                  ",".join(made) or "-", file])
                if r.returncode != 0:
                    raise tool.Refusal(r.stdout + r.stderr)
                return r.stdout
            try:
                tool.make_products(ask, path, None, maker_env(**env)).close()
            except tool.Refusal as e:
                return str(e)
            return "ok"

        old, new = "util:images/u.toml", "util:images/new.toml"
        for what, sha, include, env, want in (
                ("the first commit", 0, old, {}, "ok"),
                ("a commit with a new part", 1, new, {}, "ok"),
                ("a commit with a fault", 2, new, {}, "wrong"),
                ("the commit that mends it", 3, new, {}, "ok"),
                ("a commit that names a third product", 4, old, {}, "ok"),
                ("one that names another commit of it", 5, old, {}, "ok"),
                ("a checkout with a fault", 5, old, {"UTIL_ROOT": checkout},
                 "half_typed"),
                ("the commit again", 5, old, {}, "ok")):
            said = make(shas[sha], include, **env)
            if want not in said or (want != "ok" and said == "ok"):
                return f"{what}: {said}"
        if not os.path.isfile(os.path.join(checkout, "images", "u.toml")):
            return "the checkout was emptied"
        return None

    def parts_killed():
        # A command that is killed at any step of replacing a copy leaves
        # nothing that the next one refuses, and the next one's copy is whole.
        app = uses_product("app-killed", app_image(run_first))
        shas = [util_repo()[1], second_commit()]
        there = os.path.join(app, ".products", "util")

        def run(sha, die=-1):
            return subprocess.run(maker_command(app, sha, die),
                                  capture_output=True, text=True,
                                  env=maker_env())
        for sha in shas:
            r = run(sha)
            if r.returncode != 0:
                return f"a copy is not made: {r.stderr}"
        die = 0
        while True:
            sha = shas[die % 2]
            r = run(sha, die)
            if r.returncode == 0:
                break
            if r.returncode != 9:
                return f"step {die}: {r.stderr}"
            r = run(sha)
            if r.returncode != 0:
                return f"after a death at step {die}: {r.stderr}"
            if (os.path.isfile(os.path.join(there, "which.txt"))
                    != (sha == shas[1])
                    or not os.path.isfile(os.path.join(there, tool.STAMP))):
                return f"after a death at step {die} the copy is not whole"
            die += 1
        if die < 4:
            return f"replacing a copy took {die} steps, which is too few to be right"
        left = [n for n in os.listdir(os.path.dirname(there))
                if n.endswith(".partial")]
        return f"left behind: {left}" if left else None

    def parts_lock():
        # One command at a time makes the copies and builds from them. The
        # other says that it waits, changes nothing meanwhile and goes on
        # once the first is done; a build keeps the lock until its images are
        # built.
        app = uses_product("app-lock", app_image(run_first))
        held = tool.hold_products(app)
        other = subprocess.Popen(maker_command(app, util_repo()[1]),
                                 stderr=subprocess.PIPE, text=True,
                                 env=maker_env())
        said = other.stderr.readline()
        made = os.path.lexists(os.path.join(app, ".products", "util"))
        held.close()
        rest = other.communicate()[1]
        if "waiting for another command that uses" not in said or made:
            return (f"with the lock held the other said {said!r}, and its copy "
                    f"is {'there' if made else 'not there'}")
        if other.returncode != 0:
            return f"once the lock is free: {rest}"
        seen = []

        class Watched:
            def __init__(self, *_args):
                self.lock = open(os.path.join(app, "lock"), "w")

            def products(self, _files):
                return self.lock

            def image(self, *_args):
                seen.append(self.lock.closed)

        saved, tool.Session = tool.Session, Watched
        try:
            tool.product_command("build", app, ["app-arm64"])
        finally:
            tool.Session = saved
        if seen != [False]:
            return "an image is built without the lock of its products"
        return None

    def parts_root_in_place():
        # NAME_ROOT that names the place of the copy is refused, by whatever
        # spelling the disk takes for it, and what lies there, a copy with
        # somebody's work in it, is as it was. A link this tool put there is
        # no way to name it either, and the checkout it leads to is.
        app = uses_product("app-in-place", app_image(run_first))
        there = os.path.join(app, ".products", "util")
        link = os.path.join(scratch, "way-to-the-copy")
        os.symlink(there, link)
        r = subprocess.run(maker_command(app, util_repo()[1]),
                           capture_output=True, text=True, env=maker_env())
        if r.returncode != 0:
            return r.stderr
        work = os.path.join(there, "work.txt")
        with open(work, "w") as f:
            f.write("a day's work\n")
        named_so = [there, link, os.path.join(there, "box")]
        # Where the disk folds the letters of a name.
        folded = os.path.join(app, ".Products", "Util")
        if os.path.exists(folded):
            named_so.append(folded)
        for named in named_so:
            r = subprocess.run(maker_command(app, util_repo()[1]),
                               capture_output=True, text=True,
                               env=maker_env(UTIL_ROOT=named))
            if r.returncode == 0 or "nothing is changed" not in r.stderr:
                return f"UTIL_ROOT={named}: exit {r.returncode}, {r.stderr}"
            if os.path.islink(there) or not os.path.isfile(work):
                return f"UTIL_ROOT={named} removed the work in the copy"
        elsewhere = os.path.join(scratch, "util-elsewhere")
        os.rename(there, elsewhere)
        for named, taken in ((elsewhere, True), (elsewhere, True),
                             (there, False), (link, False)):
            r = subprocess.run(maker_command(app, util_repo()[1]),
                               capture_output=True, text=True,
                               env=maker_env(UTIL_ROOT=named))
            if (r.returncode == 0) != taken:
                return (f"a link in place, UTIL_ROOT={named}: "
                        f"exit {r.returncode}, {r.stderr}")
            if os.readlink(there) != elsewhere:
                return f"UTIL_ROOT={named} changed the link in place"
        return None

    def parts_git_settings():
        # The fetch touches no repository of the caller's, whose git hook can
        # have named its index and its objects, and the cached commit has the
        # commit's bytes, whatever the person's own settings are.
        first = util_repo()[1]
        theirs = os.path.join(scratch, "their-repo")
        commit(theirs, {"mine.txt": "mine\n"}, "theirs")
        index = os.path.join(theirs, ".git", "index")
        with open(index, "rb") as f:
            whole = f.read()
        hooks = os.path.join(scratch, "their-hooks")
        os.makedirs(hooks)
        with open(os.path.join(hooks, "post-checkout"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(hooks, "post-checkout"), 0o755)
        config = os.path.join(scratch, "their-config")
        with open(config, "w") as f:
            f.write(f"[core]\n\tautocrlf = true\n\thooksPath = {hooks}\n"
                    f"\tattributesFile = {config}-attributes\n")
        with open(f"{config}-attributes", "w") as f:
            f.write("* text eol=crlf\n")
        app = uses_product("app-git", app_image(run_first))
        r = subprocess.run(
            maker_command(app, first), capture_output=True, text=True,
            env=maker_env(
                SAWOS_PRODUCTS_CACHE=os.path.join(scratch, "git-cache"),
                GIT_INDEX_FILE=index, GIT_CONFIG_GLOBAL=config,
                GIT_OBJECT_DIRECTORY=os.path.join(theirs, ".git", "objects")))
        if r.returncode != 0:
            return f"the fetch failed: {r.stderr}"
        with open(index, "rb") as f:
            if f.read() != whole:
                return "the caller's index was written"
        with open(os.path.join(app, ".products", "util", "images",
                               "util.toml"), "rb") as f:
            if f.read() != util_files["images/util.toml"].encode():
                return "the copy's bytes are not the commit's"
        return None

    def refusal_notes():
        for message, want in (
                ("note\nnote two\nerror: reason", "note\nnote two\nerror: reason"),
                ("error: reason", "error: reason"),
                ("reason", "error: reason"),
                ("note\nerror: a\nerror: b", "note\nerror: a\nerror: b")):
            got = tool.refusal_text(message)
            if got != want:
                return f"refusal_text({message!r}) is {got!r}, not {want!r}"
        return None

    def bases_passed_over():
        # A product's own base is no image: `build` and `test` with no names
        # pass over it, and a name that is a base's is still taken, for the
        # builder to refuse.
        path = os.path.join(scratch, "own-base")
        folder = os.path.join(path, "images")
        os.makedirs(folder)
        for name, extra in (("base", "base = true\n"), ("image", "")):
            with open(os.path.join(folder, f"{name}.toml"), "w") as f:
                f.write(f'format = 1\n[image]\nname = "{name}"\n'
                        f'board = "arm64-virt"\n{extra}')
        every = [n for n, _p in tool.image_files(path, [])]
        named = [n for n, _p in tool.image_files(path, ["base"])]
        if every != ["image"] or named != ["base"]:
            return f"with no names {every!r}, named {named!r}"
        os.remove(os.path.join(folder, "image.toml"))
        try:
            tool.image_files(path, [])
        except tool.Refusal as e:
            return None if "is a base" in str(e) else str(e)
        return "a product of bases alone is taken"

    def chain_refused():
        # An image whose base extends another gets the builder's refusal,
        # and not the tool's for a board it cannot tell.
        path = bare("chain")
        folder = os.path.join(path, "images")
        os.makedirs(folder)
        for name, lines in (
                ("a", 'name = "a"\nextends = "images/b.toml"\n'),
                ("b", 'name = "b"\nbase = true\nextends = "images/c.toml"\n'),
                ("c", 'name = "c"\nbase = true\nboard = "arm64-virt"\n')):
            with open(os.path.join(folder, f"{name}.toml"), "w") as f:
                f.write(f"format = 1\n[image]\n{lines}")
        return _refused(_sawos_py(path, ["build", "a"], tree), 1,
                        "which extends images/c.toml itself: a base extends "
                        "none")

    def lang_pin(name, text):
        path = bare(name)
        with open(os.path.join(path, "sawlang.pin"), "w") as f:
            f.write(text)
        return path

    def lang_pin_differs():
        path = lang_pin("lang-other", 'version = "0.1.0"\nsha = "' + "a" * 40
                        + '"\n')
        r = _sawos_py(path, ["build"], tree)
        return _refused(r, 1, "sawlang.pin pins sawlang 0.1.0 ("
                        + "a" * 40 + ")") or (
            None if "cp .sawos/sawlang.pin sawlang.pin" in r.stderr
            and "builds with sawlang " in r.stderr
            else f"the line does not name the mend and our release: "
                 f"{r.stderr!r}")

    def lang_pin_same():
        with open(os.path.join(root, "sawlang.pin")) as f:
            ours = f.read()
        path = lang_pin("lang-same", ours)
        return _refused(_sawos_py(path, ["build"], tree), 1,
                        "there is no image description in")

    def run_forwards_status():
        # `run`'s way of boot: an emulator that writes the kernel's last line
        # and exits 0 ends `attached` with the line's number, and a board
        # that has no such line keeps the emulator's own status.
        import io
        said = ("import sys\nsys.stdout.write('console\\n"
                "SOS exit status 6\\n')\n")
        arm = next(a for a in ARCHES if a["name"] == "arm64")
        rv = next(a for a in ARCHES if a["name"] == "riscv32")
        out = os.path.join(scratch, "forwarded")
        with open(out, "wb") as sink:
            kernel = tool.forward(sys.modules[__name__], arm,
                                  [sys.executable, "-c", said], sink.fileno())
            own = tool.forward(sys.modules[__name__], rv,
                               [sys.executable, "-c", said + "sys.exit(3)\n"],
                               sink.fileno())
        with open(out) as f:
            printed = f.read()
        if kernel != 6 or own != 3 or printed.count("SOS exit status 6") != 2:
            return (f"attached ended with {kernel} and {own}, not 6 and 3; "
                    f"it passed on {printed!r}")
        return None

    def runs():
        r = _sawos_py(product, ["run", "fails"], tree)
        if r.returncode != 3:
            return (f"run fails exited {r.returncode}, not the kernel's 3: "
                    f"{r.stdout}{r.stderr}")
        return None

    def verdicts():
        for args, want in (
                (("x", 0, False, 10), (True, "test x: passed")),
                (("x", 3, False, 10),
                 (False, "test x: failed (the kernel's exit status is 3)")),
                (("x", 0, True, 10),
                 (False, "test x: failed (still running after 10 s)"))):
            got = tool.verdict(*args)
            if got != want:
                return f"verdict{args} is {got!r}, not {want!r}"
        return None

    return [
        ("product_new", made),
        ("product_new_exists", made_twice),
        ("product_new_not_a_checkout", not_a_checkout),
        ("product_new_under_another_repository", under_another_repository),
        ("product_copy_leaves_build_state", leaves_build_state),
        ("product_usage", usages),
        ("sawos_no_tree", pin_refused(
            "no-pin", None, "SAWOS_ROOT is unset, and there is no sawos.pin")),
        ("sawos_pin_no_sha", pin_refused(
            "pin-no-sha", "# no sha\n", "names no `sha`")),
        ("sawos_pin_bad_sha", pin_refused(
            "pin-bad-sha", 'sha = "abc"\n', "not a commit's 40")),
        ("sawos_pin_unknown_key", pin_refused(
            "pin-unknown-key", f'sha = "{head}"\nversion = "1"\n',
            "unknown key `version`")),
        ("sawos_pin_malformed", pin_refused(
            "pin-malformed", "sha abc\n", 'expected `key = "value"`')),
        ("sawos_pin_long_sha", pin_refused(
            "pin-long-sha", f'sha = "{head}0"\n', "not a commit's 40")),
        ("sawos_pin_uppercase_sha", pin_refused(
            "pin-uppercase-sha", f'sha = "{"A" * 40}"\n',
            "not a commit's 40")),
        ("sawos_root_not_sawos", root_not_sawos),
        ("sawos_link_not_a_link", link_not_a_link),
        ("sawos_relinks", relinks),
        ("sawos_root_wins_over_pin", root_wins_over_pin),
        ("product_runs_fenced", fenced),
        ("product_wifi_stripped", wifi_stripped),
        ("sawos_pinned_from_cache", pinned_from_cache),
        ("sawos_cache_not_sawos", cache_not_sawos),
        ("sawos_fetch_needs_git", fetch_needs_git),
        ("sawos_fetch_leaves_index", fetch_leaves_index),
        ("sawos_fetch_keeps_bytes", fetch_keeps_bytes),
        ("sawos_fetch_runs_no_hook", fetch_runs_no_hook),
        ("sawos_fetch_publishes", fetch_publishes),
        ("product_unknown_image", product_refused(
            ["test", "nosuch"], "there is no image `nosuch`")),
        ("product_no_images", no_images),
        ("product_run_takes_one", product_refused(
            ["run"], "run takes one image")),
        ("product_run_takes_only_one", product_refused(
            ["run", "hello-riscv32", "hello-riscv32"], "run takes one image")),
        ("product_flash_takes_one", product_refused(
            ["flash"], "flash takes one image")),
        ("product_flash_no_flash", flash_no_flash),
        ("product_image_unreadable", image_refused(
            "x-unreadable", "[image\n", "cannot read")),
        ("product_image_names_no_board", image_refused(
            "x-no-board", '[image]\nname = "x"\n',
            "names no image and board in `[image]`")),
        ("product_image_names_no_name", image_refused(
            "x-no-name", '[image]\nboard = "riscv32-virt"\n',
            "names no image and board in `[image]`")),
        ("product_board_unknown", image_refused(
            "x-unknown-board", '[image]\nname = "x"\nboard = "nosuch"\n',
            "names the board nosuch")),
        ("product_board_without_profile", image_refused(
            "x-c3", '[image]\nname = "x"\nboard = "esp32c3"\n',
            "a product cannot build for the board esp32c3")),
        ("product_builder_refuses", builder_refuses),
        ("product_build", builds),
        ("product_test_passes", tests_pass),
        ("product_test_fails", tests_fail),
        ("product_run_status", runs),
        ("product_box_hosted", box_hosted),
        ("product_box_is_ordinary", box_ordinary),
        ("product_box_sawos_import", box_names(
            "src/main.saw", "import sos.{SosStatus}\n",
            "imports a module of the system's runtime")),
        ("product_box_sawos_runtime", box_names(
            "src/commands.saw", "import sosmain\n",
            "imports a module of the system's runtime")),
        ("product_box_sawos_foreign", box_names(
            "src/commands.saw", "extern func puts(s: UInt) -> Int\n",
            "declares a foreign name")),
        ("product_box_sawos_word", box_names(
            "src/main.saw", "// runs on SawOS\n", "names sawos")),
        ("product_box_sawos_table", box_names(
            "Saw.toml", '[sos]\nemit = "sosimg"\n', "has an [sos] table")),
        ("product_box_sawos_key", box_names(
            "Saw.toml", 'runtime = true\n', "has a `runtime` key")),
        ("product_box_sawos_public", box_names(
            "src/main.saw", "public import sosmain\n",
            "imports a module of the system's runtime")),
        ("product_box_sawos_same_line", box_names(
            "src/main.saw", "import std.data.{Data}; import sosmain\n",
            "imports a module of the system's runtime")),
        ("product_box_sawos_climbing_path", box_names(
            "Saw.toml", '[dependencies]\nx = { path = "a/../../x" }\n',
            "depends on x by a path outside the package")),
        ("product_box_sawos_path", box_names(
            "Saw.toml", '[dependencies]\nleaf = { path = "../leaf" }\n',
            "depends on leaf by a path outside the package")),
        ("product_box_test_passes", box_passes),
        ("product_box_test_status", box_ends_with(
            "box-fails-arm64", 1, "a program that ends with code 1")),
        ("product_run_forwards_status", run_forwards_status),
        ("product_parts_boot", parts_boot),
        ("product_parts_say", parts_said),
        ("product_parts_skipped_is_gone", parts_variant(
            "gone", app_image('"/bin/b-other"', own=False),
            "the program `/bin/b-other` of [[launch]] `app` is no entry of the archive")),
        ("product_parts_duplicate", parts_variant(
            "dup", app_image(run_first, skip=""),
            "is given twice, here and at")),
        ("product_parts_prefix_unnamed", parts_variant(
            "unnamed", app_image(run_first, include="other:images/util.toml"),
            "begins with `other:`, which the product's own products.toml does "
            "not name")),
        ("product_parts_named_refused", parts_named_refused),
        ("product_parts_pool", parts_pool),
        ("product_parts_foreign_dir", parts_foreign_dir),
        ("product_parts_pin_moves", parts_pin_moves),
        ("product_parts_killed", parts_killed),
        ("product_parts_lock", parts_lock),
        ("product_parts_root_in_place", parts_root_in_place),
        ("product_parts_git_settings", parts_git_settings),
        ("product_parts_one_spelling", parts_variant(
            "spelling", app_image(run_first, own=False)
            + 'files = [ { path = "/bin/mine", package = "util:box", '
              'std = true, stack = 0x20000 } ]\n',
            "is given at")),
        ("product_parts_checkout", parts_checkout),
        ("product_parts_new_sha", parts_new_sha),
        ("product_parts_lang_pin", parts_lang_pin),
        ("product_parts_two_versions", parts_two_versions),
        ("product_parts_equal_inline", parts_equal_inline),
        ("product_parts_helpers", parts_helpers),
        ("product_refusal_notes", refusal_notes),
        ("product_own_base_passed_over", bases_passed_over),
        ("product_base_chain_refused", chain_refused),
        ("product_sawlang_pin_differs", lang_pin_differs),
        ("product_sawlang_pin_same", lang_pin_same),
        ("product_verdict", verdicts),
        ("product_builder_unchanged",
         lambda: _builder_unchanged(builder_before, root)),
    ]


# What `test hello-esp32s3` prints, in order: the kernel's banner, the
# greeter's line, which the console driver writes, and root's line for its
# end.
PRODUCT_GREETER = ["{banner}",
                   "greeter: hello from a product",
                   "root: greeter ended status=65536"]


def _esp32_clock_lines(pll, cpu_per):
    """The ESP32's `pll` clock key's line as the emulator prints it, in the
    parts around its measured values, which follow host time and are not
    asserted: the registers are the emulator's own, whose RTC_CNTL_REG and
    analog bus read zero, and what is asserted is the clock source,
    CPUPERIOD_SEL (`cpu_per`) and the console's divisor for the 80 MHz APB."""
    return [f"SOS-E32: clock {pll} clk_conf=0x20000000->0x28000000 "
            f"cpu_per=0x00000000->0x{cpu_per:08x} options0=0x",
            " clkdiv=0x", "->0x007002b6 bbpll lref=0x",
            " cycles_per_1000_counts="]


# What differs between the Xtensa boards' product phases: the template's
# image, the board's profile and kernel modules, esptool's `--chip` and the
# flash offset its command writes at (where the board image begins in the
# flash image), the clock key the keyed rows build at with the line the
# emulator prints for it and the code only that key's kernel holds, the
# build keys the board lists in its own words, and whether the board has the
# S3's console and flash keys. The keyed clock is one that is not the board's
# default, and `default_lines` the lines the default's clock prints before the
# banner.
_PRODUCT_XTENSA = {
    "esp32s3": {
        "image": "hello-esp32s3", "arch": ESP32S3_ARCH,
        "chip": "esp32s3", "at": 0x0,
        "module_paths": _esp32s3_module_paths,
        "default_keys": ESP32S3_PRODUCT_KEYS,
        "modules": ("s3clock=", "s3flash=", "s3stall=", "s3console=",
                    "xtprof="),
        "clock": "xtal40", "keyed": "hello-xtal40",
        "clock_lines": ESP32S3_CLOCK_XTAL40_LINES,
        "default_lines": ESP32S3_CLOCK_PLL80_LINES,
        "code": b"SOS-S3: clock xtal40 sysclk=0x",
        "keys": "`clock`, `flash`, `stall`, `console`, `prof`",
        "clocks": '"rom", "xtal40", "pll80", "pll160", "pll240"',
        "console_keys": True},
    "esp32": {
        "image": "hello-esp32", "arch": ESP32_ARCH,
        "chip": "esp32", "at": ESP32_BOOT_AT,
        "module_paths": _esp32_module_paths,
        "default_keys": ESP32_DEFAULT_KEYS,
        "modules": ("e32clock=", "e32console=", "xtprof="),
        "clock": "pll160", "keyed": "hello-pll160",
        "clock_lines": _esp32_clock_lines("pll160", 1),
        "default_lines": _esp32_clock_lines("pll80", 0),
        "code": b"pll160",
        "keys": "`clock`, `console`, `prof`",
        "clocks": '"rom", "pll80", "pll160", "pll240"',
        "console_keys": False},
}


def _product_rows_esp32s3(scratch, builder_before):
    return _product_rows_xtensa("esp32s3", scratch, builder_before)


def _product_rows_esp32(scratch, builder_before):
    return _product_rows_xtensa("esp32", scratch, builder_before)


def _product_rows_xtensa(board, scratch, builder_before):
    """A smoke's product phase's rows, as `_product_rows`' are: the
    template's image for `board` (`_PRODUCT_XTENSA`) tested, and written as a
    board image by `flash`, whose four lines are held to the file, the
    SHA-256 recomputed here, and the image to one linked for a part rather
    than the emulator; and its build, which states no keys, printing no
    `keys` line.
    Then the same image with a `[keys]` of its own (`keyed_image`): tested at
    the board's keyed clock, whose line it boots with, and written as a board
    image holding that key's code; and a key and a value the board does not
    list, each refused by the builder. The S3's rows go on with its console
    and flash keys, which the ESP32 has none of beyond `rom`."""
    spec = _PRODUCT_XTENSA[board]
    arch = spec["arch"]
    chip = spec["chip"]
    at = spec["at"]
    clock = spec["clock"]
    product = os.path.join(scratch, "product")
    root = _ptree()
    tool_py = os.path.join(root, "tools", "product.py")
    tree = {"SAWOS_ROOT": root}
    image = spec["image"]
    keyed = spec["keyed"]
    # What only an image at the keyed clock carries: its clock line's text.
    clock_code = spec["code"]

    def made():
        r = _product_run([sys.executable, tool_py, "new", product])
        if r.returncode != 0:
            return f"new failed ({r.returncode}): {r.stdout}{r.stderr}"
        return None

    def tests_pass():
        r = _sawos_py(product, ["test", image], tree)
        ok, reason = _check({"expect_out": [*spec["default_lines"],
                                            *PRODUCT_GREETER,
                                            f"test {image}: passed"],
                             "expect_clean_exit": True},
                            arch, r.returncode, r.stdout, False)
        return None if ok else f"{reason}; stderr {r.stderr!r}"

    def flashes():
        r = _sawos_py(product, ["flash", image], tree)
        if r.returncode != 0:
            return f"flash failed ({r.returncode}): {r.stdout}{r.stderr}"
        lines = r.stdout.splitlines()[-4:]
        placed = re.search(r"^flash used=(\d+) end=(\d+)$", r.stdout, re.M)
        if not placed:
            return f"it did not say where its placed bytes end: {r.stdout}"
        out = os.path.join(product, "build", f"{image}.board")
        board_bin = os.path.join(out, f"{image}.board.bin")
        if not os.path.isfile(board_bin):
            return f"flash wrote no board image at {board_bin}: {r.stdout}"
        want = flash_lines(board_bin, "115200")
        if lines != want:
            return f"its last four lines are {lines!r}, not {want!r}"
        with open(board_bin, "rb") as f:
            board = f.read()
        with open(os.path.join(out, f"{image}.flash.bin"), "rb") as f:
            whole = f.read()
        end = int(placed.group(2))
        # The board image is the flash image from where esptool writes it to
        # the last byte placed; every other byte of the flash image is erased.
        if len(board) != end - at or whole[at:end] != board or \
                whole[:at] != b"\xff" * at or \
                whole[end:] != b"\xff" * (len(whole) - end):
            return (f"{board_bin} ({len(board)} bytes) is not its flash "
                    f"image from {at:#x} to the last byte placed in it "
                    f"({end:#x})")
        with open(os.path.join(product, "build", image,
                               f"{image}.flash.bin"), "rb") as f:
            emulated = f.read()
        if emulated[at:at + len(board)] == board:
            return (f"{board_bin} is the emulator's image: it was not linked "
                    "for a part")
        # Built at the board's product keys (the 80 MHz PLL clock on both, the
        # flash as the ROM reads it, the console uncounted), held to
        # a literal so that `ESP32S3_PRODUCT_KEYS` and `ESP32_DEFAULT_KEYS`,
        # which product.py writes the profile at, cannot drift unseen.
        with open(os.path.join(product, "build", arch["name"],
                               "sosimage.profile.json")) as f:
            built = json.load(f)
        keys = sorted(os.path.relpath(path.split("=", 1)[1],
                                      os.path.join(product, ".sawos"))
                      for path in built["module_paths"]
                      if path.startswith(spec["modules"]))
        want = sorted(os.path.relpath(path.split("=", 1)[1], REPO_ROOT)
                      for path in spec["module_paths"](spec["default_keys"])
                      if path.startswith(spec["modules"]))
        if "value" in built.get("hot", {}):
            return (f"the product's {chip} profile states the hot key "
                    f"{built['hot']['value']!r}: the board's default stands")
        if keys != want or built.get("kernel_c_args"):
            return (f"the product's {chip} profile is at the keys {keys} with "
                    f"{built.get('kernel_c_args')!r}, not the default's "
                    f"{want} with none")
        return None

    def flash_lines(board_bin, baud):
        """The four lines `flash` ends with for the board image
        `board_bin`, its console at `baud`."""
        return [f"sha256 {_file_sha256(board_bin)}  {board_bin}",
                f"board {chip}", f"console {baud} baud 8N1",
                f"python3 -m esptool --chip {chip} --port PORT write-flash "
                f"{at:#x} {board_bin}"]

    def keys_line(printed):
        """The `keys ...` line in what a build printed, or None."""
        return next((line for line in printed.splitlines()
                     if line == "keys" or line.startswith("keys ")), None)

    def unkeyed_prints_no_keys():
        # An image that states no keys builds as it did, so its build prints
        # no `keys` line.
        r = _sawos_py(product, ["build", image], tree)
        if r.returncode != 0:
            return f"build failed ({r.returncode}): {r.stdout}{r.stderr}"
        line = keys_line(r.stdout)
        if line is not None:
            return f"{image} states no keys, and its build printed {line!r}"
        return None

    def keyed_image(name, keys):
        """Write the template's image as the image `name`, with `keys` as its
        `[keys]`; answer its path."""
        with open(os.path.join(product, "images", f"{image}.toml")) as f:
            text = f.read()
        text = text.replace(f'name = "{image}"', f'name = "{name}"')
        text = text.replace("[root]", f"[keys]\n{keys}\n\n[root]")
        path = os.path.join(product, "images", f"{name}.toml")
        with open(path, "w") as f:
            f.write(text)
        return path

    def keyed_tests_pass():
        keyed_image(keyed, f'clock = "{clock}"')
        r = _sawos_py(product, ["test", keyed], tree)
        ok, reason = _check({"expect_out": [f"keys clock={clock}",
                                            *spec["clock_lines"],
                                            *PRODUCT_GREETER,
                                            f"test {keyed}: passed"],
                             "expect_clean_exit": True},
                            arch, r.returncode, r.stdout, False)
        return None if ok else f"{reason}; stderr {r.stderr!r}"

    def rom_tests_pass():
        # The ROM's clock stays a value an image may choose: it boots with
        # no clock line, as the S3's kernel prints one for a PLL key alone.
        name = "hello-rom"
        keyed_image(name, 'clock = "rom"')
        r = _sawos_py(product, ["test", name], tree)
        ok, reason = _check({"expect_out": ["keys clock=rom", *PRODUCT_GREETER,
                                            f"test {name}: passed"],
                             "expect_clean_exit": True},
                            arch, r.returncode, r.stdout, False)
        if not ok:
            return f"{reason}; stderr {r.stderr!r}"
        if "SOS-S3: clock" in r.stdout:
            return f"a `rom` clock printed a clock line: {r.stdout}"
        return None

    def keyed_flashes():
        keyed_image(keyed, f'clock = "{clock}"')
        r = _sawos_py(product, ["flash", keyed], tree)
        if r.returncode != 0:
            return f"flash failed ({r.returncode}): {r.stdout}{r.stderr}"
        if f"keys clock={clock}" not in r.stdout.splitlines():
            return f"it did not print the keys it built at: {r.stdout}"
        board_bin = os.path.join(product, "build", f"{keyed}.board",
                                 f"{keyed}.board.bin")
        if not os.path.isfile(board_bin):
            return f"flash wrote no board image at {board_bin}: {r.stdout}"
        want = flash_lines(board_bin, "115200")
        lines = r.stdout.splitlines()[-4:]
        if lines != want:
            return f"its last four lines are {lines!r}, not {want!r}"
        with open(board_bin, "rb") as f:
            if clock_code not in f.read():
                return (f"{board_bin} has no {clock_code!r}: it was not "
                        f"built at the `{clock}` key")
        unkeyed = os.path.join(product, "build", f"{image}.board",
                               f"{image}.board.bin")
        with open(unkeyed, "rb") as f:
            if clock_code in f.read():
                return (f"{unkeyed}, built at the default keys, has "
                        f"{clock_code!r} too")
        return None

    def console_flashes():
        name = "x-console"
        path = keyed_image(name, 'console = "b921600"')
        try:
            r = _sawos_py(product, ["flash", name], tree)
        finally:
            os.remove(path)
        if r.returncode != 0:
            return f"flash failed ({r.returncode}): {r.stdout}{r.stderr}"
        if "keys console=b921600" not in r.stdout.splitlines():
            return f"it did not print the keys it built at: {r.stdout}"
        board_bin = os.path.join(product, "build", f"{name}.board",
                                 f"{name}.board.bin")
        if not os.path.isfile(board_bin):
            return f"flash wrote no board image at {board_bin}: {r.stdout}"
        want = flash_lines(board_bin, "921600")
        lines = r.stdout.splitlines()[-4:]
        if lines != want:
            return f"its last four lines are {lines!r}, not {want!r}"
        return None

    def key_refused(name, keys, text):
        def check():
            path = keyed_image(name, keys)
            try:
                return _refused(_sawos_py(product, ["build", name], tree), 1,
                                text)
            finally:
                os.remove(path)
        return check

    def isa_refused():
        """A product image whose process holds an opcode the board's core
        does not save (a copy of `tests/child-isa-mutant`, whose paths reach
        the sawos tree through `.sawos`) is refused by `flash`, with the
        ISA check's finding and no flash image left."""
        name = "x-isa"
        pkg = os.path.join(product, "mutant")
        source = os.path.join(TESTS_DIR, "child-isa-mutant")
        shutil.copytree(source, pkg)
        os.remove(os.path.join(pkg, "Saw.lock"))
        for rel in ("Saw.toml", "mutant.xtensa.ld"):
            path = os.path.join(pkg, rel)
            with open(path) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text.replace("../../", "../.sawos/"))
        shutil.copy(os.path.join(product, "greeter", "process.toml"),
                    os.path.join(pkg, "process.toml"))
        with open(os.path.join(pkg, "process.toml")) as f:
            text = f.read()
        with open(os.path.join(pkg, "process.toml"), "w") as f:
            f.write(text.split("[build]")[0])
        with open(os.path.join(product, "images", f"{image}.toml")) as f:
            text = f.read()
        text = text.replace(f'name = "{image}"', f'name = "{name}"')
        text = text.replace('package = "greeter"', 'package = "mutant"')
        text = re.sub(r"^inputs = .*\n", "", text, flags=re.M)
        path = os.path.join(product, "images", f"{name}.toml")
        with open(path, "w") as f:
            f.write(text)
        try:
            r = _sawos_py(product, ["flash", name], tree)
        finally:
            os.remove(path)
            shutil.rmtree(pkg)
        wrong = _refused(r, 1, f"{name}: child-isa-mutant.elf holds an "
                               "opcode its board's core lacks or its "
                               "switch does not save")
        if wrong:
            return wrong
        left = glob.glob(os.path.join(product, "build", "*", f"{name}*"))
        left = [f for f in left if f.endswith(".bin")]
        if left:
            return f"the refused image left {left}"
        return None

    rows = [
        ("product_new", made),
        ("product_test_passes", tests_pass),
        ("product_flash", flashes),
        ("product_isa_refused", isa_refused),
        ("product_unkeyed_prints_no_keys", unkeyed_prints_no_keys),
        *([("product_rom_test_passes", rom_tests_pass)]
          if spec["console_keys"] else []),
        ("product_keyed_test_passes", keyed_tests_pass),
        ("product_keyed_flash", keyed_flashes),
        ("product_key_unknown", key_refused(
            "x-speed", 'speed = "fast"',
            f"`speed` in [keys] is no build key of the board {chip}; its "
            f"keys are {spec['keys']}")),
    ]
    if spec["console_keys"]:
        rows += [
            ("product_console_flash", console_flashes),
            ("product_console_value_unknown", key_refused(
                "x-b115200", 'console = "b115200"',
                '`console` in [keys] is "b115200", which is not one of the '
                f'board {chip}\'s values for it, "rom", "b921600", '
                '"b2000000", "b3000000"'))]
    rows.append(("product_key_value_unknown", key_refused(
        "x-pll320", 'clock = "pll320"',
        '`clock` in [keys] is "pll320", which is not one of the board '
        f'{chip}\'s values for it, {spec["clocks"]}')))
    if spec["console_keys"]:
        # A flash key but `rom` needs a clock key on the PLL: at a `rom`
        # clock, stated here since the product's default is on the PLL, the
        # kernel's compile refuses it, by the key's assertion
        # (hal/xtensa-esp32s3/ABI.md §18d).
        rows.append(("product_flash_key_needs_pll", key_refused(
            "x-dio80", 'clock = "rom"\nflash = "dio80"',
            "dio80 needs a clock key on the PLL: pll80, pll160 or pll240")))
    rows.append(("product_builder_unchanged",
                 lambda: _builder_unchanged(builder_before, root)))
    return rows


# What `_tree_stamp` leaves out: the locks, which a build in the tree may write
# again.
_STAMP_SKIP_FILES = ("Saw.lock",)

# The stamp of the tree before the product phase in a copy of it, and the copy
# the phase's rows work in (the tree itself for a smoke's phase).
_PRODUCT_STAMP = [None]
_PRODUCT_TREE = [None]


def _ptree():
    """The tree the product phase that is running builds in."""
    return _PRODUCT_TREE[0] or REPO_ROOT


def _tree_stamp(root):
    """Every file of the tree `root` that git tracks, by its place, with its
    size and the time it was last written, and a link by what it names: what a
    command that reached the tree beside its copy would have changed. A file
    git does not track is anybody's: a build's, or the run's own log."""
    stamp = {}
    listed = subprocess.run(["git", "-C", root, "ls-files", "-z"],
                            capture_output=True, text=True, check=True).stdout
    for place in listed.split("\0"):
        if not place or os.path.basename(place) in _STAMP_SKIP_FILES:
            continue
        path = os.path.join(root, place)
        try:
            seen = os.lstat(path)
        except OSError:
            continue
        stamp[place] = (seen.st_size, seen.st_mtime_ns,
                        os.readlink(path) if os.path.islink(path) else "")
    return stamp


def _tree_written(before, after):
    """The places `after` has that `before` has not, has otherwise, or lacks."""
    return sorted(path for path in before.keys() | after.keys()
                  if before.get(path) != after.get(path))


def _phase_tree(scratch):
    """The copy of the tree the product phase builds in: a clone of the run's
    pristine copy (`_pristine_tree`), which has no build output, with a
    `.git` that names this checkout's repository, so that the copy's
    `tools/product.py` reads the commit this tree is at. Its Blade, image
    builder and `.sawlang` are its own. The tree's stamp (`_tree_stamp`) is
    taken first, for the phase's last row."""
    tree = os.path.join(scratch, "tree")
    _PRODUCT_STAMP[0] = _tree_stamp(REPO_ROOT)
    buildstore.clone(_pristine_tree(), tree)
    git_dir = subprocess.run(
        ["git", "-C", REPO_ROOT, "rev-parse", "--absolute-git-dir"],
        capture_output=True, text=True, check=True).stdout.strip()
    with open(os.path.join(tree, ".git"), "w") as f:
        f.write(f"gitdir: {git_dir}\n")
    return tree


def _product_phase(rows_of, emit=print, tree_for=None,
                   builder=SOSIMAGE_BINARY):
    """Run a product phase whose rows `rows_of(scratch, builder)` makes, in
    a scratch directory of its own, given the sha256 of the image builder
    `builder` before the phase, and each line it reports given to `emit`;
    returns (passed, failed). With `tree_for` (`_phase_tree`) the phase works
    in the copy of the tree it makes in the scratch directory, which a run
    that has cases going at the same time needs: the builder is built in
    place, and a case reads it."""
    import tempfile

    emit(f"{BOLD}product{RESET}  (templates/product, made by "
         f"tools/product.py new outside the tree)")
    global _PRODUCT_SCRATCH
    builder_before = _file_sha256(builder)
    scratch = tempfile.mkdtemp(prefix="sawos-product-")
    _PRODUCT_SCRATCH = scratch
    passed = failed = 0
    try:
        if tree_for is not None:
            _PRODUCT_TREE[0] = tree_for(scratch)
        rows = rows_of(scratch, builder_before)
        _PRODUCT_ROWS.clear()
        for i, (name, check) in enumerate(rows, 1):
            began = time.monotonic()
            try:
                why = check()
            except (OSError, subprocess.SubprocessError, ToolError) as e:
                why = f"{type(e).__name__}: {e}"
            _PRODUCT_ROWS.append({"name": name,
                                  "seconds": time.monotonic() - began})
            if why is None:
                passed += 1
                emit(f"[{i}/{len(rows)}] {CHECK} {name}")
            else:
                failed += 1
                emit(f"[{i}/{len(rows)}] {CROSS} {name}")
                for line in why.splitlines():
                    emit(f"    {line}")
                if tree_for is not None:
                    print(f"{CROSS} product row {name} failed (reported "
                          f"with the phase's rows at the end)", flush=True)
    finally:
        _PRODUCT_SCRATCH = None
        _PRODUCT_TREE[0] = None
        shutil.rmtree(scratch, ignore_errors=True)
    emit("")
    return passed, failed


def _wait_or_end(thread):
    """Wait for `thread`, whose commands `_CANCEL` ends. What interrupts the
    wait has them ended, and is raised once the thread has cleared up: the
    run may have nothing left to do but this wait."""
    try:
        thread.join()
    except BaseException:
        _CANCEL.set()
        thread.join()
        raise


class _BesidePhase:
    """The product phase run on a thread of its own while the cases go: its
    commands hold a job slot each (`_SLOTS`, `_SLOT_LOCAL.per_command`), its
    lines are kept and printed when the cases' have been, as they came last
    before, and its time is a lap of its own, not one of the main thread's.
    An exception that ends the run or an interrupt of it has the thread end
    its commands (`finish` with `cancel`) and wait for it."""

    def __init__(self, rows_of, jobs, tree_for=_phase_tree,
                 builder=SOSIMAGE_BINARY, gate=None):
        self.lines = []
        self.gate = gate
        self.tree_for, self.builder = tree_for, builder
        self.result = None
        self.began = time.monotonic()
        self.seconds = 0.0
        _SLOTS.configure(jobs)
        self.thread = threading.Thread(target=self._work, args=(rows_of,),
                                       name="product", daemon=True)
        self.thread.start()

    def _work(self, rows_of):
        _SLOT_LOCAL.per_command = True
        _SLOT_LOCAL.gate = self.gate
        try:
            self.result = _product_phase(rows_of, self.lines.append,
                                         self.tree_for, self.builder)
        except BaseException as e:
            self.lines.append(f"{CROSS} the product phase stopped: "
                              f"{type(e).__name__}: {e}")
            self.result = (0, 1)
        finally:
            # The work's own time, whatever it is waited for beside.
            self.seconds = time.monotonic() - self.began

    def finish(self, cancel=False):
        """Wait for the phase, ending its commands first with `cancel`;
        print its lines, record its lap and answer (passed, failed)."""
        if cancel:
            _CANCEL.set()
        _wait_or_end(self.thread)
        _CANCEL.clear()
        _SLOTS.configure(None)
        seconds = self.seconds
        for line in self.lines:
            print(line)
        with _TIMING_LOCK:
            _PHASES.append({"group": "", "name": "product (beside the cases)",
                            "seconds": seconds, "work_seconds": None,
                            "detail": list(_PRODUCT_ROWS), "cpu_seconds": 0.0})
        print(f"time: product (beside the cases) {_fmt_secs(seconds)}",
              flush=True)
        return self.result


# The product phases of the smokes that are running, which a run that ends
# early ends (`_end_beside`).
_BESIDE_LIVE = []


def _end_beside():
    """End the commands of every product phase still running beside a smoke
    that has stopped, and wait for them."""
    while _BESIDE_LIVE:
        _BESIDE_LIVE.pop().finish(cancel=True)


def _wipe_and_seed_checks(blade_bin, jobs):
    """The checks of the runner's own rules and of what it holds the tree to,
    which the gate runs once, one after another, beside the hosted tests
    (`_BesideChecks`): none of them reads what a case builds or boots."""
    _check_layouts(blade_bin)
    _check_layouts(blade_bin, mutant=LAYOUTS_MUTANT)
    _check_regcomp_alloc()
    _check_regcomp_alloc(mutant=True)
    _check_wipe_volatile()
    _check_vendored_musl(blade_bin)
    _check_vendored_compilerrt(blade_bin)
    _check_vendored_toybox(blade_bin)
    _check_zone_file(blade_bin)
    _check_seam_tags()
    _check_vendored_libctest(blade_bin)
    _check_libctest(jobs)
    _check_binary128_vectors()
    _check_case_files()
    _check_verdicts()
    _check_build_keys()
    _check_suite_parser()
    _check_suite_parser_red()
    _check_signal_reaches_children()
    _check_signal_reaches_children_red()
    _check_command_ends_whole()
    _check_command_ends_whole_red()
    _check_product_beside()
    _check_product_beside_red()
    _check_memory_bound()
    _check_memory_bound_red()
    _check_bounds_given()
    _check_bounds_given_red()
    _check_suite_lock()
    _check_suite_lock_red()
    _check_gate_choice()
    _check_seed_refusal()
    _check_timeout_guard()
    _check_timeout_guard_red()
    _check_stage_compiler()
    _check_stage_compiler_red()
    _check_dialogue_gone()
    _check_dialogue_gone_red()
    _check_dialogue_judged()
    _check_dialogue_judged_red()
    _check_case_timeout()
    _check_timing_unwritable()
    _check_blade_dir()
    _check_build_sharing()
    _check_split_build_dir()
    _check_freshness_judge()
    _check_kernel_entries()
    _check_kernel_entries_red()
    _check_smoke_order()
    _check_smoke_order_red()
    _check_call_tree()
    _check_call_tree_red()
    _check_arch_regions()
    _check_command_profile()


class _BesideChecks:
    """`_wipe_and_seed_checks` in a process of its own, this script with
    `--beside-checks` (started by `_run_started`, so the command tree's rules
    hold it: ended with all it started on a timeout, and when the run ends
    early, `_CANCEL`). The checks patch this module and `os.environ` for a
    moment, which a thread beside the builds could not bear; here they patch
    their own. `finish` waits for it, records its time as a phase of its own,
    prints what it said, and raises its failure. What its commands counted
    (`_COMMANDS`) stays in it and is not in this run's summary."""

    def __init__(self, blade_bin, jobs, command=None):
        self.error = None
        self.said = ""
        self.began = time.monotonic()
        self.seconds = 0.0
        self.command = command or [
            sys.executable, "-B", os.path.abspath(__file__),
            "--beside-checks", blade_bin, "-j", str(jobs)]
        self.thread = threading.Thread(target=self._work, name="checks",
                                       daemon=True)
        self.thread.start()

    def _work(self):
        env = _environ()
        env.pop(buildstore.STORE_ENV, None)
        try:
            done = _run_started(self.command, subprocess.DEVNULL,
                                timeout=BESIDE_CHECKS_TIMEOUT_S, env=env)
        except ToolError as e:
            self.error = e
            return
        finally:
            # The checks' own time, whatever they are waited for beside.
            self.seconds = time.monotonic() - self.began
        self.said = done.stdout
        if done.returncode != 0:
            self.error = ToolError((done.stdout + done.stderr).strip()
                                   or f"the checks ended {done.returncode}")

    def finish(self, raising=True):
        if not raising:
            _CANCEL.set()
        _wait_or_end(self.thread)
        seconds = self.seconds
        with _TIMING_LOCK:
            _PHASES.append({"group": "", "name": "wipe and seed checks "
                            "(beside the hosted tests)", "seconds": seconds,
                            "work_seconds": None, "detail": None,
                            "cpu_seconds": 0.0})
        if self.said.strip():
            print(self.said.rstrip())
        print(f"time: wipe and seed checks (beside the hosted tests) "
              f"{_fmt_secs(seconds)}", flush=True)
        if raising and self.error is not None:
            raise self.error


# The most the process of the runner's own checks may take.
BESIDE_CHECKS_TIMEOUT_S = 1800


def own_table_problems(source, path):
    """Mistakes in this file's own tables, found from its syntax tree.

    Python keeps the last value of a key a dict literal names twice and says
    nothing, so two case entries joined into one literal (a `},` and a `{`
    lost in an edit) leave one case where two were written, with no error.
    Two findings, each as `PATH:LINE: message`:

      - a dict literal naming a key twice, wherever it is;
      - two cases of one list sharing a `name`. A case is a dict literal with
        a string `name`; a list is one list or tuple literal, so the board
        sections' own lists may repeat a name another list uses.
    """
    problems = []
    for node in ast.walk(ast.parse(source, filename=path)):
        if isinstance(node, ast.Dict):
            seen = {}
            for key in node.keys:
                if not isinstance(key, ast.Constant):
                    continue
                if key.value in seen:
                    problems.append(
                        f"{path}:{key.lineno}: a dict literal names the key "
                        f"{key.value!r} twice (first at line "
                        f"{seen[key.value]}); two entries joined into one?")
                else:
                    seen[key.value] = key.lineno
        elif isinstance(node, (ast.List, ast.Tuple)):
            named = {}
            for entry in node.elts:
                if not isinstance(entry, ast.Dict):
                    continue
                for key, value in zip(entry.keys, entry.values):
                    if (isinstance(key, ast.Constant) and key.value == "name"
                            and isinstance(value, ast.Constant)
                            and isinstance(value.value, str)):
                        if value.value in named:
                            problems.append(
                                f"{path}:{value.lineno}: the case name "
                                f"{value.value!r} is used twice in one list "
                                f"(first at line {named[value.value]})")
                        else:
                            named[value.value] = value.lineno
    return problems


def smoke_list_problems():
    """The cases a gate profile's smoke names that do not run on it."""
    cases = _tree_cases()
    problems = []
    for arch in ARCHES:
        for name in cases.boots.get(arch["name"], ()):
            case = cases.rows["gate"][name]
            if arch["name"] not in case.get("arches", (arch["name"],)):
                problems.append(f"the {arch['name']} smoke names {name}, "
                                "which does not run on it")
            elif case.get("tier", arch["tier"]) != arch["tier"]:
                problems.append(f"the {arch['name']} smoke names {name}, "
                                f"which is {case['tier']}-only")
    return problems


def check_own_tables():
    """Stop, before anything is built, if this file's tables are malformed."""
    path = os.path.abspath(__file__)
    with open(path, encoding="utf-8") as f:
        problems = own_table_problems(f.read(), path)
    if problems:
        for line in problems:
            print(f"{RED}{line}{RESET}", file=sys.stderr)
        sys.exit(2)


def main():
    global _GATE
    _GATE = True
    check_own_tables()
    try:
        _tree_cases()
        for problem in smoke_list_problems():
            raise casekinds.CaseError(problem)
    except casekinds.CaseError as e:
        print(f"{RED}{e}{RESET}", file=sys.stderr)
        sys.exit(2)
    parser = argparse.ArgumentParser(description="SOS QEMU test harness")
    parser.add_argument("--arch", metavar="NAME",
                        help="run one architecture (default: every one — the GATE is every one)")
    parser.add_argument("--case", metavar="NAME", action="append", dest="cases",
                        help="run only the named case(s) — repeatable, or one "
                             "comma-separated list; hyphens and underscores are "
                             "interchangeable. A DEVELOPMENT convenience: the "
                             "GATE is every case on every architecture")
    parser.add_argument("--test", metavar="NAME", action="append",
                        dest="tests",
                        help="run only the named tests of the suite shards "
                             "(`--case` names them; without it, the suite "
                             "cases that hold them): the shard is booted "
                             "once and the names are typed at its ready line "
                             "(repeatable, or one comma-separated list)")
    parser.add_argument("--mutant", metavar="NAME", action="append",
                        dest="mutants",
                        help="run only the named hosted mutant(s), or `all`: "
                             "repeatable, or one comma-separated list. Each "
                             "must turn its test red (`mutants.toml` beside "
                             "each package). "
                             "`layouts` and `layouts_mutant` are the "
                             "layout check and its red case, "
                             "`regcomp_alloc` and `regcomp_alloc_mutant` "
                             "regcomp's failed allocations and its red case, "
                             "`vendored_musl`, `vendored_compilerrt`, "
                             "`vendored_toybox` and `vendored_libctest` the "
                             "checks of the vendored packages and their "
                             "refusals, `libctest` the check of libc-test's "
                             "lists and header tests, `zone_file` that of "
                             "the seam suite's time zone, `seam_tags` that of "
                             "the runtime's exports answering failures with a raw code, "
                             "`shadow` and `shadow_red` the Saw tools "
                             "beside the Python they replace and its red "
                             "cases, "
                             "`build_store` "
                             "the build store's checks, `suite_lock` "
                             "those of `tools/suite_lock.sh`, "
                             "`case_files` those of the case files' "
                             "reader, `gate_choice` those of "
                             "`tools/gate.py`, `verdicts` those of the "
                             "verdicts a gate keeps, `build_keys` those of "
                             "the key of a build's inputs, `command_tree`, "
                             "`memory_bound` and `bounds_given` those of "
                             "how a command is ended for its time and its "
                             "memory, `signal_reaches_children`, and "
                             "`product_beside`, that of the product phase "
                             "that runs beside the cases, each of "
                             "these five with a `_red` of its own, and "
                             "`documents`, which `all` "
                             "leaves out, all that `make sos-docs` runs. A "
                             "DEVELOPMENT convenience: the GATE runs them "
                             "all, with the hosted tests")
    parser.add_argument("--beside-checks", metavar="BLADE",
                        help="run the runner's own checks (`_wipe_and_seed_"
                             "checks`) with the Blade at BLADE and nothing "
                             "else: the entry of the process the gate starts "
                             "for them beside the hosted tests")
    parser.add_argument("--full", action="store_true",
                        help="boot every case on every platform. The "
                             "default boots every case on riscv32 and arm64 "
                             "and a smoke list on riscv32-flat, the "
                             "ESP32-S3 and its R8 board; the rest of a "
                             "smoke platform's cases are built and linked "
                             "only. A `--case` names the cases it boots, "
                             "on any platform")
    parser.add_argument("-j", "--jobs", metavar="N", type=int, default=None,
                        help="run N package builds, and then N cases, at a "
                             "time (default: this host's performance-core "
                             "count, or SOS_JOBS when set; `-j 1` is the "
                             "serial harness)")
    parser.add_argument("--board", metavar="NAME", default="virt",
                        help="board profile (default: virt, the GATE's). "
                             "`esp32s3` is the gating smoke target, run "
                             "after the suite: it needs the Espressif "
                             "toolchain on the gate's machine. `esp32c3` "
                             "is the C3 board's smoke, which does not "
                             "gate")
    parser.add_argument("--emit-flash", metavar="CASE",
                        help="with --board esp32s3 or esp32: build CASE's image for a "
                             "real board (no semihosting exit), write it to "
                             "--out trimmed to its length, and run nothing")
    parser.add_argument("--out", metavar="PATH",
                        help="where --emit-flash writes the image")
    parser.add_argument("--clock", metavar="KEY",
                        help="with --emit-flash: the CPU clock key the image "
                             "is built with, in place of the case's own "
                             "(`rom`, the default, `xtal40`, `pll80`, "
                             "`pll160` or `pll240`; "
                             "hal/xtensa-esp32s3/ABI.md §14)")
    parser.add_argument("--console", metavar="KEY",
                        help="with --emit-flash: the console key the image "
                             "is built with, in place of the case's own "
                             "(`rom`, the default, which leaves the console "
                             "at 115200, `b921600`, `b2000000` or "
                             "`b3000000`, the baud rate the capture opens; "
                             "hal/xtensa-esp32s3/ABI.md §14i)")
    parser.add_argument("--flash", metavar="KEY",
                        help="with --emit-flash: the flash key the image is "
                             "built with, in place of the case's own "
                             "(`rom`, the default, `dio80`, `qio80`, "
                             "`dio40` or `qio40`, each but `rom` with a "
                             "clock key on the PLL; "
                             "hal/xtensa-esp32s3/ABI.md §18d)")
    parser.add_argument("--prof", metavar="KEY",
                        help="with --emit-flash: the profile key the image "
                             "is built with, in place of the case's own "
                             "(`off`, the default, `stamps`, `sampler`, or on the ESP32 "
                             "`spurious`; "
                             "hal/xtensa-esp32s3/ABI.md §14j)")
    parser.add_argument("--hot", metavar="VALUE",
                        help="with --emit-flash: the hot key the image is "
                             "built with, in place of the case's own: "
                             "the board's default (`core`), `none`, `all`, or "
                             "groups of kernel/hot.txt joined by `-` "
                             "(hal/xtensa-esp32s3/ABI.md §14j)")
    parser.add_argument("--emit-set", metavar="NAME", choices=sorted(EMIT_SETS),
                        help="with --board esp32s3: build every image of the "
                             "named set (`EMIT_SETS`) into --out-dir, each at "
                             "its own keys, with a SHA256SUMS file beside "
                             "them, and run nothing")
    parser.add_argument("--out-dir", metavar="DIR",
                        help="where --emit-set writes its images")
    args = parser.parse_args()
    # A board image for a part (`--emit-flash`) is built to be flashed and
    # runs nothing: it is not the gate, and an image that says `env` for a
    # `wificred` input has its network from the variables, as a product's
    # does. Every other run is the gate and builds stubs.
    if args.beside_checks is not None:
        # The process the gate starts for the runner's own checks: it builds
        # nothing, resolves the toolchain for itself, and has no store.
        try:
            _wipe_and_seed_checks(args.beside_checks, args.jobs
                                  if args.jobs is not None
                                  else _default_jobs())
        except ToolError as e:
            print(f"{CROSS} {e}", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    if args.emit_flash is not None:
        _GATE = False
    elif args.emit_set is None:
        _start_store()

    if args.emit_set is not None:
        if args.board != "esp32s3" or args.out_dir is None:
            print(f"{RED}--emit-set needs --board esp32s3 and --out-dir "
                  f"DIR{RESET}", file=sys.stderr)
            sys.exit(2)
        os.makedirs(args.out_dir, exist_ok=True)
        jobs = args.jobs if args.jobs is not None else _default_jobs()
        sums = []
        for name, clock, flash in EMIT_SETS[args.emit_set]:
            path = os.path.join(args.out_dir, f"{name}.bin")
            status = _xtensa_smoke(args.board, [name], name, path, clock,
                                   flash, None, None, None, False,
                                   1 if _python_builder() else jobs)
            if status != 0:
                sys.exit(status)
            sums.append(f"{_file_sha256(path)}  {name}.bin\n")
        with open(os.path.join(args.out_dir, "SHA256SUMS"), "w") as f:
            f.writelines(sums)
        sys.exit(0)

    if args.full and args.board == "esp32c3":
        print(f"{RED}--full has no meaning for --board esp32c3{RESET}",
              file=sys.stderr)
        sys.exit(2)
    if args.emit_flash is not None and (
            args.board not in ("esp32s3", "esp32") or args.out is None):
        print(f"{RED}--emit-flash needs --board esp32s3 or esp32 and --out "
              f"PATH{RESET}", file=sys.stderr)
        sys.exit(2)
    if args.clock is not None and args.emit_flash is None:
        print(f"{RED}--clock needs --emit-flash{RESET}", file=sys.stderr)
        sys.exit(2)
    if args.flash is not None and args.emit_flash is None:
        print(f"{RED}--flash needs --emit-flash{RESET}", file=sys.stderr)
        sys.exit(2)
    if args.prof is not None and args.emit_flash is None:
        print(f"{RED}--prof needs --emit-flash{RESET}", file=sys.stderr)
        sys.exit(2)
    if args.hot is not None and args.emit_flash is None:
        print(f"{RED}--hot needs --emit-flash{RESET}", file=sys.stderr)
        sys.exit(2)
    if args.console is not None and args.emit_flash is None:
        print(f"{RED}--console needs --emit-flash{RESET}", file=sys.stderr)
        sys.exit(2)

    if args.board in ("esp32s3", "esp32"):
        # Board section: esp32s3 and esp32, all of it in `_xtensa_smoke`.
        # `--case` takes the same spellings as on the gate.
        wanted = [w.strip().replace("-", "_")
                  for value in (args.cases or ()) for w in value.split(",")
                  if w.strip()]
        emit = (args.emit_flash.strip().replace("-", "_")
                if args.emit_flash is not None else None)
        jobs = args.jobs if args.jobs is not None else _default_jobs()
        if jobs < 1:
            print(f"{RED}-j must be at least 1 (got {jobs}){RESET}",
                  file=sys.stderr)
            sys.exit(2)
        try:
            status = _xtensa_smoke(args.board, wanted, emit, args.out,
                                   args.clock, args.flash, args.console,
                                   args.prof, args.hot, args.full,
                                   1 if _python_builder() else jobs)
        finally:
            _end_beside()
        sys.exit(status)

    if args.board != "virt":
        # ------------------------------------------------------------------
        # Board section: esp32c3. Everything board-specific lands here and only
        # here.
        # ------------------------------------------------------------------
        if args.board != "esp32c3":
            print(f"{RED}unknown --board {args.board!r}; known: virt, "
                  f"esp32c3, esp32, esp32s3{RESET}", file=sys.stderr)
            sys.exit(2)

        # ------------------------------------------------------------------
        # The ESP32-C3 smoke. Not gating: the C3 has no atomic instructions,
        # which the runtime's locks need, so the server does not run it. It
        # runs against the Espressif QEMU, and stops at its first kernel
        # compile: `sosrt` takes std's `SpinLock`, which sawlang refuses on a
        # target without the A extension.
        #
        # It shares no table, no build directory and no run path with the gate
        # above. The board is different in every way that matters (direct boot
        # from a flash image rather than `-kernel`, XIP text, no exit door).
        # The build directory has to differ even though the target triple does
        # not: both profiles are `riscv32-unknown-none-elf`, so a shared
        # `.build/<triple>/` would let `make sos-smoke-esp32c3` silently
        # clobber the objects `make sos-test` is about to link. And the verdict
        # is read differently: this part has no sifive_test finisher and
        # Espressif QEMU gives a guest no shutdown door, so the emulator never
        # exits on its own and its exit status carries nothing; the transcript
        # is the whole of the result, and the kernel's `exit_pass`/`exit_fail`
        # say which it was in words.
        #
        # Serial, not `-j`: a few cases, and a smoke whose job is to be
        # diffable has nothing to gain from overlapping them.
        #
        # Everything below was derived from the running emulator and is
        # recorded with its probe in hal/riscv32-esp32c3/ABI.md.
        #
        # The three imports are local on purpose: this section is the only
        # thing in the file that needs them.
        # ------------------------------------------------------------------
        import glob
        import select
        import struct

        C3_HAL = os.path.join(HAL_DIR, "riscv32-esp32c3")
        C3_BUILD = os.path.join(REPO_ROOT, ".build", "esp32c3", "sos")
        C3_TRIPLE = "riscv32-unknown-none-elf"      # what sawc/blade are told
        C3_FEATURES = "+m,+c"                       # RV32IMC — NO `+a`
        C3_ESP_TRIPLE = "riscv32-esp-unknown-elf"   # esp-clang's own row
        C3_MARCH = "-march=rv32imc_zicsr_zifencei"
        C3_MABI = "-mabi=ilp32"
        C3_FLASH_BYTES = 4 * 1024 * 1024
        C3_MAGIC = 0xAEDB041D
        C3_CHILD_BASE = 0x403C5000
        C3_CHILD_LEN = 0x17000
        C3_HALT = "SOS-C3: halt"
        C3_TIMEOUT_S = 20

        def c3_tool(pattern, what, hint):
            """Find a machine-local Espressif tool, newest version first."""
            hits = sorted(glob.glob(os.path.expanduser(pattern)), reverse=True)
            if not hits:
                print(f"{RED}no {what} found at {pattern}{RESET}",
                      file=sys.stderr)
                print(f"  {hint}", file=sys.stderr)
                sys.exit(2)
            return hits[0]

        qemu = c3_tool(
            "~/.espressif/tools/qemu-riscv32/*/qemu/bin/qemu-system-riscv32",
            "Espressif QEMU",
            "install it with the ESP-IDF tools installer; the gate "
            "needs it, so its absence fails the gate")
        clang = c3_tool(
            "~/.espressif/tools/esp-clang/*/esp-clang/bin/clang",
            "esp-clang",
            "the C3 build needs the no-A multilib row "
            "(rv32imc_zicsr_zifencei); see hal/riscv32-esp32c3/ABI.md §3")
        lld = os.path.join(os.path.dirname(clang), "ld.lld")
        objcopy = os.path.join(os.path.dirname(clang), "llvm-objcopy")

        os.makedirs(C3_BUILD, exist_ok=True)

        # The arch dict `_build_process` wants. Its `triple` is what blade
        # and sawc are told; a package's own artifacts live under
        # `<package>/.build/<triple>/`, and the C3 packages are distinct
        # packages, so nothing collides with the gate there. Root's region is
        # the HAL's; child i's is the i-th from `C3_CHILD_BASE`, shorter than
        # root's because this part's SRAM is small.
        c3_arch = {"name": "riscv32-esp32c3", "triple": C3_TRIPLE,
                   "root_region": (0x403A6000, 0x1F000),
                   "child_region_base": C3_CHILD_BASE,
                   "child_region_len": C3_CHILD_LEN}

        def c3_cc(src, obj, extra=()):
            _run([clang, f"--target={C3_ESP_TRIPLE}", C3_MARCH, C3_MABI,
                  "-nostdlib", "-ffreestanding", *extra, "-c", src, "-o", obj])
            return obj

        def c3_payload_stub(name, sosimg):
            """The `.incbin` stub that pulls a root sosimg into `.payload`."""
            stub_s = os.path.join(C3_BUILD, f"{name}.rootimg.S")
            with open(stub_s, "w") as f:
                f.write("/* GENERATED by tools/sos_runner.py --board esp32c3 */\n"
                        "    .section .payload, \"ax\", @progbits\n"
                        "    .balign 16\n"
                        f"    .incbin \"{sosimg}\"\n")
            return c3_cc(stub_s, os.path.join(C3_BUILD, f"{name}.rootimg.o"))

        def c3_regions_stub(name, child_images, flags):
            """The child blobs and the boot region table that names them.

            This board assembles its own stub, with its own compiler row and
            child layout; the table itself comes from the shared
            `_region_table_section`. Row order is the same contract (every
            blob, then every destination) because root's config reads it as
            tags.
            """
            lines = ["/* GENERATED by tools/sos_runner.py --board esp32c3 */",
                     "    .section .childimg, \"a\", @progbits",
                     "    .balign 16"]
            for i, img in enumerate(child_images):
                lines += [f"_sos_child{i}_start:",
                          f"    .incbin \"{img}\"",
                          f"_sos_child{i}_end:",
                          "    .balign 16"]
            rows = [(f"child {i}'s image blob (linker-resolved)",
                     f"_sos_child{i}_start",
                     f"_sos_child{i}_end - _sos_child{i}_start",
                     REGION_KIND_RAM) for i in range(len(child_images))]
            rows += [(f"child {i}'s destination RAM",
                      f"{C3_CHILD_BASE + i * C3_CHILD_LEN:#x}",
                      f"{C3_CHILD_LEN:#x}", REGION_KIND_RAM)
                     for i in range(len(child_images))]
            # The shared writer, with this board's word width: 64-bit fields
            # as a low half and a zero high half.
            lines += [""] + _region_table_section(
                dict(c3_arch, hex_width=8), rows, flags)
            stub_s = os.path.join(C3_BUILD, f"{name}.regions.S")
            with open(stub_s, "w") as f:
                f.write("\n".join(lines) + "\n")
            return c3_cc(stub_s, os.path.join(C3_BUILD, f"{name}.regions.o"))

        def c3_flash_image(name, objs):
            """Link, flatten, and check the direct-boot magic is really there."""
            elf = os.path.join(C3_BUILD, f"{name}.elf")
            raw = os.path.join(C3_BUILD, f"{name}.bin")
            flash = os.path.join(C3_BUILD, f"{name}.flash.bin")
            _run([lld, "-T", os.path.join(C3_HAL, "kernel", "esp32c3.ld"),
                  "--gc-sections", "-o", elf, *objs])
            _run([objcopy, "-O", "binary", elf, raw])
            with open(raw, "rb") as f:
                image = f.read()
            # The one invariant the harness checks itself. Without these two
            # words the mask ROM does not enter the image at all and the run
            # fails as a silent timeout with no output, a failure mode that
            # says nothing. Checking here turns it into a sentence.
            m0, m1 = struct.unpack_from("<II", image, 0)
            if m0 != C3_MAGIC or m1 != C3_MAGIC:
                raise ToolError(
                    f"{name}: flash image lacks the direct-boot magic "
                    f"(read {m0:#010x} {m1:#010x}, want {C3_MAGIC:#010x} twice)"
                    " — check .magic in hal/riscv32-esp32c3/kernel/esp32c3.ld")
            if len(image) > C3_FLASH_BYTES:
                raise ToolError(f"{name}: image is {len(image)} bytes, "
                                f"flash is {C3_FLASH_BYTES}")
            with open(flash, "wb") as f:
                f.write(image + b"\xff" * (C3_FLASH_BYTES - len(image)))
            return flash, len(image)

        def c3_run(flash):
            """Boot the image and collect the console until it halts.

            The machine never exits on its own (there is no finisher and no
            shutdown door), so the run ends at the kernel's own halt line or at
            the timeout, and QEMU is killed either way. Stderr is discarded
            rather than mixed into the transcript: QEMU writes
            `Adding SPI flash device` there on every run, which is noise a
            diff should never see.
            """
            proc = subprocess.Popen(
                [qemu, "-machine", "esp32c3", "-nographic",
                 "-drive", f"file={flash},if=mtd,format=raw"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
            out = b""
            deadline = time.time() + C3_TIMEOUT_S
            halted = False
            try:
                while time.time() < deadline:
                    ready, _, _ = select.select([proc.stdout], [], [], 0.2)
                    if ready:
                        chunk = os.read(proc.stdout.fileno(), 4096)
                        if not chunk:
                            break
                        out += chunk
                        if C3_HALT.encode() in out:
                            # Drain what is still in flight, polling rather
                            # than reading: the halt line is usually the last
                            # thing the machine ever writes, so a blocking read
                            # here waits on a guest that has stopped talking,
                            # which is a hang, not a timeout, because the
                            # deadline above is no longer being consulted.
                            drain_until = time.time() + 0.3
                            while time.time() < drain_until:
                                more_ready, _, _ = select.select(
                                    [proc.stdout], [], [], 0.05)
                                if not more_ready:
                                    continue
                                more = os.read(proc.stdout.fileno(), 4096)
                                if not more:
                                    break
                                out += more
                            halted = True
                            break
                    elif proc.poll() is not None:
                        break
            finally:
                proc.kill()
                proc.wait()
                proc.stdout.close()
            return out.decode("utf-8", "replace"), halted

        # The smoke list, in the order it is reported. `boot` needs no package
        # at all: a kernel with no root image appended must say so, which
        # proves direct boot, the XIP linker layout and the Espressif console
        # sink in one.
        C3_BANNER = "SOS M1: kernel up on riscv32 (ESP32-C3)"
        C3_ROM = "ESP-ROM:esp32c3-api1-20210207"
        c3_cases = [
            {
                "name": "boot",
                "root_pkg": None,
                "children": [],
                "expect": [C3_ROM, C3_BANNER,
                           "SOS: bad root image: no root image appended",
                           "SOS-C3: halt fail code=0x00000004"],
            },
            {
                "name": "timer",
                "root_pkg": os.path.join(TESTS_DIR, "c3-timer"),
                "children": [],
                "expect": [C3_ROM, C3_BANNER,
                           "SOS c3timer: arming",
                           "SOS c3timer: tick 1 key=37 fires=1",
                           "SOS c3timer: tick 2 key=37 fires=1",
                           "SOS c3timer: tick 3 key=37 fires=1",
                           "SOS c3timer: tick 4 key=37 fires=1",
                           "SOS c3timer: tick 5 key=37 fires=1",
                           "SOS c3timer: done ticks=5 slept=1",
                           "SOS-C3: halt pass"],
            },
            {
                "name": "isolation",
                "root_pkg": os.path.join(TESTS_DIR, "c3-isolation"),
                "children": [os.path.join(TESTS_DIR, "c3-child-poke")],
                "expect": [C3_ROM, C3_BANNER,
                           "SOS c3iso: started",
                           "SOS: fault ",
                           "SOS c3iso: root survived child status=131072",
                           "SOS c3iso: child syscalls=0 faults=1",
                           "SOS c3iso: done",
                           "SOS-C3: halt pass"],
            },
            {
                "name": "irq_timer_source_refused",
                "root_pkg": os.path.join(TESTS_DIR, "c3-irq-kernel-timer"),
                "children": [],
                "expect": [C3_ROM, C3_BANNER,
                           "SOS c3irq: binding the kernel timer's source",
                           "SOS: process fault: argument outside its domain"],
            },
            {
                "name": "cas",
                "root_pkg": os.path.join(TESTS_DIR, "c3-cas"),
                "children": [],
                "expect": [C3_ROM, C3_BANNER,
                           "SOS c3cas: start value=5",
                           "SOS c3cas: swap 5->9 ok=true value=9",
                           "SOS c3cas: swap 5->7 ok=false value=9",
                           "SOS c3cas: done",
                           "SOS-C3: halt pass"],
            },
            {
                # An area linked into the kernel's slab region, taken at
                # boot. The case holds the board script's gathering of
                # `.bss.sos_slab*`: without it the area lies outside the
                # region and the kernel refuses it. The block is hand-made
                # (`_slab_block_asm`), so no root image follows.
                "name": "slab_area",
                "root_pkg": None,
                "children": [],
                "slab_block": {"areas": [{"kind": "waiters"}]},
                "expect": [C3_ROM, C3_BANNER,
                           "SOS: slab area kind=0x00000001 slots=0x00000001",
                           "SOS: bad root image: no root image appended",
                           "SOS-C3: halt fail code=0x00000004"],
            },
            {
                # The tick armed on the board. This case boots the
                # `isolation` case's images with the tick on (`"tick": True`)
                # and holds that the kernel gets through the load and the
                # first entry with it armed, with the same transcript. The
                # kernel masks interrupts at entry (`boot.S`; ABI.md §7d), so
                # nothing armed can fault it. This case does not pin that
                # clear: with it removed the case still passes, because the
                # fault it prevents is intermittent and needs a short period.
                # The pin is the stress run ABI.md §7d describes, not this
                # smoke. The emulator never delivers the interrupt to user
                # mode, so nothing here shows preemption; `tick_spinner` on
                # the virt profiles does.
                "name": "tick_armed",
                "tick": True,
                "root_pkg": os.path.join(TESTS_DIR, "c3-isolation"),
                "children": [os.path.join(TESTS_DIR, "c3-child-poke")],
                "expect": [C3_ROM, C3_BANNER,
                           "SOS c3iso: started",
                           "SOS: fault ",
                           "SOS c3iso: root survived child status=131072",
                           "SOS c3iso: child syscalls=0 faults=1",
                           "SOS c3iso: done",
                           "SOS-C3: halt pass"],
            },
        ]

        print(f"{BOLD}SOS ESP32-C3 board smoke{RESET} (not gating)")
        print(f"  qemu   {qemu}")
        print(f"  clang  {clang}")
        print(f"  target {C3_TRIPLE} --target-features {C3_FEATURES} "
              f"({C3_MARCH[len('-march='):]} — no A extension)")

        blade_bin = _build_blade(C3_BUILD)

        # The kernel is one compile for every case: they differ in what is
        # appended to it, never in the kernel itself. `boot.S` is this board's;
        # `trap.S` and `sink.c` are the shared riscv32 ones, out of
        # `hal/riscv32-common/kernel/`.
        shared = [c3_cc(os.path.join(C3_HAL, "kernel", "boot.S"),
                        os.path.join(C3_BUILD, "boot.o")),
                  c3_cc(os.path.join(RV32_COMMON_DIR, "kernel", "trap.S"),
                        os.path.join(C3_BUILD, "trap.o")),
                  c3_cc(os.path.join(RV32_COMMON_DIR, "kernel", "sink.c"),
                        os.path.join(C3_BUILD, "sink.o"), extra=("-O2",)),
                  c3_cc(os.path.join(RT_COMMON_C_DIR, "support.c"),
                        os.path.join(C3_BUILD, "support.o"), extra=("-O2",))]
        kobj = os.path.join(C3_BUILD, "kernel.o")
        # The smoke's first compile of `sosrt`, and where sawlang refuses its
        # `SpinLock` on a part without the A extension: the refusal is named
        # and the smoke stops, rather than a traceback.
        try:
            _run(tc().sawc() + [os.path.join(KERNEL_DIR, "main.saw"),
                                "-o", kobj,
                                "-Oz",
                                "--freestanding", "--no-hidden-alloc",
                                "--runtime-provider",
                                "--target", C3_TRIPLE,
                                "--target-features", C3_FEATURES,
                                "--module-path", CORE_MODULE,
                                "--module-path",
                                f"hal={os.path.join(C3_HAL, 'kernel')}",
                                # This board's `hal` re-exports the shared
                                # riscv32 core, so `rv32core` rides beside it
                                # exactly as it does on the virt path.
                                "--module-path", RV32_CORE_MODULE,
                                "--module-path",
                                tc().module_path_arg("imgformat"),
                                "--module-path", SOSRT_MODULE,
                                "--module-path", SOSABI_MODULE,
                                "--module-path", SOSSTATSPAGE_MODULE,
                                "--module-path", _kstats_module()])
        except ToolError as e:
            if "atomics.target" not in str(e):
                raise
            said = [line for line in str(e).splitlines()
                    if line.startswith("ERROR")]
            print(f"{RED}the ESP32-C3 builds no image while the runtime's "
                  f"lock needs atomic instructions; sawlang:{RESET}",
                  file=sys.stderr)
            print("\n".join(said) if said else str(e), file=sys.stderr)
            sys.exit(2)

        # The builder builds every process's package and reads the kernel's
        # slab sizes for a hand-made block. Its profile is this board's, as
        # far as a package's build reads one: the triple and the tools.
        try:
            _link_sawlang()
            builder = _build_sosimage(blade_bin)
        except ToolError as e:
            print(f"{CROSS} failed to build the image builder\n{e}",
                  file=sys.stderr)
            sys.exit(1)
        c3_profile = os.path.join(C3_BUILD, "sosimage.profile.json")
        _write_json(c3_profile, {
            "version": SOSIMAGE_SCHEMA_VERSION, "triple": C3_TRIPLE,
            "word_bytes": 4, "sawc": tc().sawc(), "clang": clang, "lld": lld,
            "cc_args": [C3_MARCH, C3_MABI], "features": C3_FEATURES,
            "module_paths": [CORE_MODULE,
                             f"hal={os.path.join(C3_HAL, 'kernel')}",
                             RV32_CORE_MODULE, tc().module_path_arg("imgformat"),
                             SOSRT_MODULE, SOSABI_MODULE, SOSSTATSPAGE_MODULE,
                             _kstats_module()],
            "linker_script": os.path.join(C3_HAL, "kernel", "esp32c3.ld"),
            "blade": blade_bin})
        c3_env = _blade_env(clang)

        # The board's `[limits.default]`, planned against this kernel as an
        # image that states no limits is, as the gate plans each of its
        # boards': a refused default fails the smoke, naming the file.
        try:
            _board_defaults(builder, c3_arch, kobj)
        except ToolError as e:
            print(f"{CROSS} the ESP32-C3 board's [limits.default] is "
                  f"refused\n{e}", file=sys.stderr)
            sys.exit(1)
        # The tree's descriptions, held to this board and its kernel.
        try:
            _check_tree(builder, c3_profile, c3_arch["name"], kobj,
                        os.path.join(C3_BUILD, "check-tree"))
        except ToolError as e:
            print(f"{CROSS} the tree's descriptions are refused on the "
                  f"ESP32-C3 board\n{e}", file=sys.stderr)
            sys.exit(1)

        failed = 0
        for i, case in enumerate(c3_cases, 1):
            name = case["name"]
            try:
                objs = list(shared) + [kobj]
                if case.get("slab_block"):
                    stub_s = os.path.join(C3_BUILD, f"{name}.slabs.S")
                    with open(stub_s, "w") as f:
                        f.write(_slab_block_asm(
                            dict(case, name=name),
                            dict(c3_arch, hex_width=8),
                            _slab_facts(builder, kobj)))
                    objs.append(c3_cc(
                        stub_s, os.path.join(C3_BUILD, f"{name}.slabs.o")))
                if case["root_pkg"]:
                    objs.append(c3_payload_stub(
                        name, _build_process(builder, c3_profile, c3_arch,
                                             case["root_pkg"], "root",
                                             c3_env)))
                # Every image but the tick's carries a table, whatever its
                # rows, because the boot flags live in its header.
                if needs_region_table(case):
                    objs.append(c3_regions_stub(
                        name, [_build_process(builder, c3_profile, c3_arch,
                                              pkg, f"child{i}", c3_env)
                               for i, pkg in enumerate(case["children"])],
                        boot_flags(case)))
                flash, size = c3_flash_image(name, objs)
                out, halted = c3_run(flash)
            except ToolError as e:
                print(f"[{i}/{len(c3_cases)}] {CROSS} {name}")
                print(f"    {e}")
                failed += 1
                continue

            missing = None
            cursor = 0
            for want in case["expect"]:
                at = out.find(want, cursor)
                if at < 0:
                    missing = want
                    break
                cursor = at + len(want)
            if missing is None and halted:
                print(f"[{i}/{len(c3_cases)}] {CHECK} {name}  "
                      f"({size} bytes of flash)")
            else:
                failed += 1
                print(f"[{i}/{len(c3_cases)}] {CROSS} {name}")
                if not halted:
                    print(f"    the kernel never halted within "
                          f"{C3_TIMEOUT_S}s")
                if missing is not None:
                    print(f"    expected and not found, in order: {missing!r}")
                print("    --- console ---")
                for line in out.splitlines():
                    print(f"    {line}")
                print("    --- end ---")

        print()
        print("=" * 60)
        if failed:
            print(f"{RED}SOS ESP32-C3 SMOKE FAILED{RESET} "
                  f"({failed} of {len(c3_cases)})")
        else:
            print(f"{GREEN}ESP32-C3 SMOKE PASSED{RESET} "
                  f"({len(c3_cases)} cases)")
        print("=" * 60)
        sys.exit(1 if failed else 0)

    python_path = _python_builder()
    if args.jobs is None:
        args.jobs = _default_jobs()
    elif args.jobs < 1:
        print(f"{RED}-j must be at least 1 (got {args.jobs}){RESET}",
              file=sys.stderr)
        sys.exit(2)

    arches = ARCHES
    if args.arch:
        arches = [a for a in [*ARCHES, *EXTRA_PROFILES]
                  if _profile_name(a) == args.arch]
        if not arches:
            names = ", ".join(_profile_name(a)
                              for a in [*ARCHES, *EXTRA_PROFILES])
            print(f"{RED}unknown --arch {args.arch!r}; known: {names}{RESET}",
                  file=sys.stderr)
            sys.exit(2)

    # The selection is applied to the one table everything downstream reads,
    # so a narrowed run builds only what the named cases need: the blade build
    # below and the per-arch package list both see the narrowed list.
    try:
        selected_cases, run_product = _select_cases(args.cases, args.tests)
        _check_suite_shards()
    except ToolError as e:
        print(f"{RED}{e}{RESET}", file=sys.stderr)
        sys.exit(2)
    run_product = run_product and any(arch["name"] == "riscv32"
                                      for arch in arches)

    # The gate's timing begins here, with the run's selection made.
    _timing_reset()
    qemus, lld, clang = _probe_tools(arches)
    if not _check_arch_free():
        sys.exit(1)

    # Resolve the toolchain HERE, on this thread, before anything else touches
    # it. `tc()` is a lazy global with a one-time print, and a lazy global
    # first touched by several workers at once is two resolutions and a note
    # printed into the middle of the report. After this line every worker
    # reads a value that is already there.
    sawlang = tc()

    print(f"{BOLD}SOS QEMU tests{RESET}")
    print(f"  clang: {clang}")
    print(f"  lld  : {lld}")
    # One line per distinct emulator, in first-use order. This header names the
    # tools a run used, and two profiles of one architecture use one binary:
    # riscv32 and riscv32-flat are the same `qemu-system-riscv32`. Printing it
    # twice would say there were two.
    seen_qemus = []
    for arch in arches:
        binary = qemus[arch["name"]]
        if binary not in seen_qemus:
            seen_qemus.append(binary)
            print(f"  qemu : {binary}")
    # Which resolution step answered and what it pointed at. A build against
    # the pinned fetch names the fetch step; an env step (SAWLANG_ROOT, SAWC,
    # BLADE) builds against whatever it names and ignores the pin, so the
    # transcript has to show it.
    print(f"  sawlang: {sawlang.source}  "
          f"{sawlang.root or sawlang.sawc_env_value()}")
    narrowed = bool(args.cases or args.arch or args.tests)
    if not args.mutants:
        _start_verdicts("sos-test", narrowed, seen_qemus, clang, lld,
                        [arch["triple"] for arch in arches])
    if not args.cases and not args.arch and not args.mutants:
        _say_cases(("gate",))
    print()
    _lap("tools and toolchain")

    if args.mutants:
        wanted = [n for item in args.mutants for n in item.split(",") if n]
        shared_build = os.path.join(REPO_ROOT, ".build", "sos-host")
        os.makedirs(shared_build, exist_ok=True)
        try:
            # A mutant's package may reach the sawlang checkout through
            # `.sawlang`, which a run of mutants alone must make as a full run
            # does before its hosted phase.
            _link_sawlang()
            blade_bin = _build_blade(shared_build)
            checks = [n for n in wanted
                      if n in ("layouts", "layouts_mutant", "regcomp_alloc",
                               "regcomp_alloc_mutant", "vendored_musl",
                               "vendored_compilerrt", "vendored_toybox",
                               "vendored_libctest", "libctest", "zone_file",
                               "seam_tags", "suite_parser", "suite_parser_red",
                               "build_store", "suite_lock", "case_files",
                               "gate_choice", "documents", "verdicts",
                               "command_tree", "command_tree_red",
                               "memory_bound", "memory_bound_red",
                               "bounds_given", "bounds_given_red",
                               "signal_reaches_children",
                               "signal_reaches_children_red", "build_keys",
                               "product_beside", "product_beside_red",
                               "smoke_order", "smoke_order_red", "shadow",
                               "shadow_red")]
            if "all" in wanted:
                checks = ["layouts", "layouts_mutant", "regcomp_alloc",
                          "regcomp_alloc_mutant", "vendored_musl",
                          "vendored_compilerrt", "vendored_toybox",
                          "vendored_libctest", "libctest", "zone_file",
                          "seam_tags", "suite_parser", "suite_parser_red", "build_store",
                          "suite_lock", "case_files", "gate_choice",
                          "verdicts", "command_tree", "command_tree_red",
                          "memory_bound", "memory_bound_red", "bounds_given",
                          "bounds_given_red", "signal_reaches_children",
                          "signal_reaches_children_red", "build_keys",
                          "product_beside", "product_beside_red",
                          "smoke_order", "smoke_order_red", "shadow",
                          "shadow_red"]
            if "suite_lock" in checks:
                _check_suite_lock()
                _check_suite_lock_red()
            for name, check in (
                    ("command_tree", _check_command_ends_whole),
                    ("command_tree_red", _check_command_ends_whole_red),
                    ("memory_bound", _check_memory_bound),
                    ("memory_bound_red", _check_memory_bound_red),
                    ("bounds_given", _check_bounds_given),
                    ("bounds_given_red", _check_bounds_given_red),
                    ("signal_reaches_children",
                     _check_signal_reaches_children),
                    ("signal_reaches_children_red",
                     _check_signal_reaches_children_red),
                    ("product_beside", _check_product_beside),
                    ("product_beside_red", _check_product_beside_red),
                    ("smoke_order", _check_smoke_order),
                    ("smoke_order_red", _check_smoke_order_red)):
                if name in checks:
                    check()
            if "gate_choice" in checks:
                _check_gate_choice()
            wanted = [n for n in wanted if n not in checks]
            if "case_files" in checks:
                _check_case_files()
            if "verdicts" in checks:
                _check_verdicts()
            if "build_keys" in checks:
                _check_build_keys()
            if "documents" in checks:
                _check_documents(blade_bin)
            if "suite_parser" in checks:
                _check_suite_parser()
            if "suite_parser_red" in checks:
                _check_suite_parser_red()
            if "layouts" in checks:
                _check_layouts(blade_bin)
            if "layouts_mutant" in checks:
                _check_layouts(blade_bin, mutant=LAYOUTS_MUTANT)
            if "regcomp_alloc" in checks:
                _check_regcomp_alloc()
            if "regcomp_alloc_mutant" in checks:
                _check_regcomp_alloc(mutant=True)
            if "vendored_musl" in checks:
                _check_vendored_musl(blade_bin)
            if "vendored_compilerrt" in checks:
                _check_vendored_compilerrt(blade_bin)
            if "vendored_toybox" in checks:
                _check_vendored_toybox(blade_bin)
            if "zone_file" in checks:
                _check_zone_file(blade_bin)
            if "seam_tags" in checks:
                _check_seam_tags()
            if "vendored_libctest" in checks:
                _check_vendored_libctest(blade_bin)
            if "libctest" in checks:
                _check_libctest(args.jobs)
            if "shadow" in checks:
                _check_shadow(blade_bin, args.jobs)
            if "shadow_red" in checks:
                _check_shadow(blade_bin, args.jobs, red=True)
            if "build_store" in checks and _STORE is not None:
                _check_blade_dir()
                _check_build_sharing()
                _check_build_store()
                _check_build_store_red()
                _check_store_images(blade_bin, _build_sosimage(blade_bin),
                                    args.jobs)
            if checks:
                _lap("named checks")
            if wanted or not checks:
                _test_hosted_mutants(
                    blade_bin, None if "all" in wanted else wanted,
                    args.jobs)
        except ToolError as e:
            print(f"{CROSS} {e}", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)

    # Blade is architecture-neutral (a host binary), so it is built once and
    # driven per target. It builds the image builder too, which is why it is
    # built whenever the builder is used, whatever the cases need; only a run
    # that builds packages says so. The builder builds every process's package
    # (`packager`), on the runner's own image path too.
    blade_bin = None
    builder = None
    packager = None
    packages = any(case.get("root_pkg") or case.get("children")
                   for case in selected_cases)
    if packages or not python_path or run_product:
        shared_build = os.path.join(REPO_ROOT, ".build", "sos-host")
        os.makedirs(shared_build, exist_ok=True)
        try:
            if packages:
                print(f"{BOLD}building blade{RESET}")
            blade_bin = _build_blade(shared_build)
            _HOST_BLADE[0] = blade_bin
            _lap("blade build")
        except ToolError as e:
            print(f"{CROSS} failed to build blade\n{e}", file=sys.stderr)
            sys.exit(1)
        # The builder's own tests run in the gate, which is every case on
        # every profile; a run narrowed to some is a development run.
        try:
            _link_sawlang()
            packager = _build_sosimage(blade_bin)
            _lap("image builder build")
            if not python_path:
                builder = packager
                if not args.cases and not args.arch:
                    # The checks of the runner's own rules, one after
                    # another on a thread of their own, beside the hosted
                    # tests, which are the long part; the tree's pristine
                    # copy is made first, so that no file a check writes for
                    # a moment is in it.
                    _pristine_tree()
                    checks = _BesideChecks(blade_bin, args.jobs)
                    try:
                        _test_hosted(blade_bin, packager, args.jobs)
                    except BaseException:
                        checks.finish(raising=False)
                        raise
                    checks.finish()
        except ToolError as e:
            print(f"{CROSS} failed to build or test the image builder, or "
                  f"to test a hosted package\n{e}", file=sys.stderr)
            sys.exit(1)
        if packages:
            print()

    total_passed = 0
    total_failed = 0
    # The product phase works in a copy of the tree on a thread of its own,
    # from the first profile on, beside the cases (`_BesidePhase`); a run that
    # ends early ends its commands.
    beside = None
    ran = list(arches) if selected_cases else []
    try:
        for n, arch in enumerate(ran):
            if run_product and n == 0:
                beside = _BesidePhase(_product_rows, args.jobs)
            smoke = _tree_cases().boots.get(arch["name"])
            passed, failed = _run_arch(
                arch, qemus[arch["name"]], lld, clang, blade_bin, builder,
                packager, selected_cases, args.jobs,
                None if args.cases or args.full or smoke is None
                else set(smoke))
            total_passed += passed
            total_failed += failed
        if run_product and beside is None:
            beside = _BesidePhase(_product_rows, args.jobs)
    except BaseException:
        if beside is not None:
            beside.finish(cancel=True)
        raise
    if beside is not None:
        _set_group("")
        passed, failed = beside.finish()
        total_passed += passed
        total_failed += failed
    if not _end_verdicts([_profile_name(a) for a in arches], narrowed):
        total_failed += 1

    print("=" * 60)
    if total_failed == 0:
        names = " + ".join([*(_profile_name(a) for a in arches
                              if selected_cases),
                            *([PRODUCT_PHASE] if run_product else [])])
        print(f"{GREEN}{BOLD}ALL SOS TESTS PASSED{RESET} "
              f"({total_passed} passed across {names}{_kept_words()})")
        print("=" * 60)
    else:
        print(f"{RED}{BOLD}SOS TESTS FAILED{RESET} "
              f"({total_passed} passed, {total_failed} failed)")
        print("=" * 60)
    _print_timing_summary("sos-test", args.jobs, bool(args.cases or args.arch))
    sys.exit(0 if total_failed == 0 else 1)


if __name__ == "__main__":
    main()
