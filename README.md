# SawOS

SawOS (SOS) is a capability-based microkernel for embedded systems. It runs
on three architectures: riscv32 and arm64, on QEMU's `virt` boards, and Xtensa,
on the ESP32-S3 and the plain ESP32, under Espressif's emulator and on the
parts. The two ESP32s run on the flat tier, since neither has protection
hardware the kernel uses. Every change of the code is gated on `make sos-test`,
which runs the `virt` boards and a flat build profile of the riscv32 one that
turns its protection off, and on a smoke suite for each of the two ESP32s.

The runs of `make sos-test` are the system's protection tiers, one story told on
each: arm64 translates (per-process page tables, and a mapping's address is the
kernel's answer), riscv32 does not (numbered protection regions, and an address
is the same number in every process), and the flat profile cannot deny an access
at all. The platform advertises which it is — `Isolated` or `Flat`, two words —
so a program that needs isolation asks once and refuses to run; everything else
is written against one idiom set. On the flat profile a process can read and
write any address, the kernel's own memory included, so handles, rights, quotas
and lifetimes hold only for a process that reaches the kernel through syscalls:
the checks on that path are identical on all three tiers, and the isolated tiers
also protect memory, the kernel's included, from a process. The object-model
cases reach the kernel through syscalls, so one case can run unchanged on each
tier (`spec.md` §5b.1).

Every kernel resource is an object reached through a handle that carries
rights: processes, threads, memory regions and their mappings, events, IRQ
lines, clocks, timers, and the two ends of a pipe. A process holds handles,
not addresses; the kernel checks the rights on every operation. Processes
talk over pipes — bounded synchronous messages with request/reply built in,
carrying handles as well as bytes, so a capability can be sent. Userspace
enters through a typed `sos` module rather than raw syscall numbers, so for a
Saw program the numbers are not ABI and can change without breaking it; a C
image that writes op numbers itself is the exception (`spec.md` §5.7).

The kernel is written in Saw, and two properties of the language are
properties of the system: destruction is deterministic (a dropped object is
reclaimed at a known point, with no garbage collector to pause the kernel),
and bounds, overflow, and shift checks stay on in kernel code. The kernel
builds with `--no-hidden-alloc`, which rejects any allocation the source
does not name.

## Building and running

The build resolves a Saw toolchain in this order: a `SAWLANG_ROOT`
environment variable naming a sawlang checkout, a `sawc` on `$PATH` whose
`--version` matches `sawlang.pin`, then a cached fetch of the pinned
commit. Building the kernel needs a checkout (the first or third option):
the `imgformat` package is compiled from source, and so is Blade when no
`blade` binary is supplied. The runtime (`sosrt`) is in this tree, under
`rt/common/`.

Host tools: `clang`, `ld.lld`, `qemu-system-riscv32`, `qemu-system-aarch64`.
The harness probes for them and prints install hints if one is missing.

```sh
SAWLANG_ROOT=/path/to/sawlang make sos-test
```

This builds each case's kernel, processes and boot image and boots it under
QEMU, asserting its console transcript and exit status. On riscv32 and on arm64
it runs every case that applies there. On the flat profile it boots a smoke list
and only builds and links the other cases that apply, all of which
`make sos-test-full` boots; a case whose assertion is that the hardware denied
something does not apply there, and is named with its reason. The runner prints
the totals.

`make sos-smoke-esp32s3` and `make sos-smoke-esp32` run the ESP32 boards' smokes
and need Espressif's QEMU and esp-clang under `~/.espressif`.

An image of your own is built from a repository of its own, which
`python3 tools/product.py new ../my-product` makes
(`templates/product/README.md`).

## Layout

```
kernel/     the arch-free kernel (core/) and its entry, main.saw
kernel/abi/     op numbers, rights, statuses (kernel-internal)
kernel/sysapi/  the public `sos` module userspace compiles against
hal/arm64/      the arm64 architecture and board: boot, trap entry, linking
hal/riscv32-common/  the riscv32 architecture, shared by its boards
hal/riscv32/         the riscv32 `virt` board
hal/riscv32-flat/    the flat build profile of that board (a facade, not a fork)
hal/riscv32-esp32c3/ the ESP32-C3 board (nothing builds for it: it has no
                     atomic instructions)
hal/xtensa-common/   the Xtensa architecture, shared by its boards
hal/xtensa-esp32s3/  the ESP32-S3 board
hal/xtensa-esp32s3-r8/  the ESP32-S3 with 8 MiB of PSRAM (a facade)
hal/xtensa-esp32/    the plain ESP32 board
hal/xtensa-esp32-spurious/  a test facade over it
rt/         the runtime the kernel and every process share
root/       the stock root server, which launches an image's processes as
            the image builder's plan for it says (bootplan/: the plan's
            types)
drivers/    the userspace servers and device drivers (svc-*), the protocol
            packages their clients share, and the libraries they decide with
posix/      the POSIX backend a C program links: musl, vendored, and the
            two packages that answer its system calls (rt/, port/)
docs/       the description files' formats, and a guide to the userspace
templates/  the product template `tools/product.py new` copies
tests/      kernel test entries, test processes, image descriptions
tools/      the QEMU harness, the toolchain resolver, the image builder
            (sosimage/) and a product's commands
```

## The POSIX userspace

On arm64 an image can run POSIX programs: C programs linked with musl, whose
system calls become messages to processes that serve files, pipes, a terminal
and the process tree. None of these is in the kernel, whose own pipes carry the
messages. The programs have files in the image and in memory, `/dev`, pipes,
`posix_spawn`, `exec`, `wait`, signals and a terminal; they have no `fork`, no
threads and no sockets.

`docs/userspace.md` says which processes make up such an image, what each one
serves and how a program reaches them. `tests/images/posix_tty_arm64.toml` is an
image with a program at a terminal. The file servers, the pipe service, the
network stack and the drivers serve native Saw programs too, and most of them
run on the other boards as well.

## Documentation

- `spec.md` is the authoritative specification: the object model, rights,
  syscall surface, memory layout, and the scheduling and interrupt rules.
- `docs/userspace.md` is a guide to the processes of an image.
- `docs/formats.md` lists every key of the files that describe a board, a
  process and an image.
- The `ABI.md` and `README.md` files under `hal/` hold each board's facts.

## License

Apache-2.0 WITH LLVM-exception. See `LICENSE`.
