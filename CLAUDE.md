# sawos — Development Guide

The SOS microkernel, written in Saw, split out of the sawlang repository.
**spec.md is authoritative** for kernel behavior. This file covers how to
develop here.

## Repo map
```
kernel/            # main.saw (the kernel entry) + rootimg.S (the root-image
                   # stub of the runner's own image build, for
                   # `SOS_IMAGE_BUILDER=python`) + core/ (`kcore`, the
                   # arch-free kernel every image shares: console, ktrap,
                   # object-op dispatch, the sosimg loader; core/lib.saw is
                   # its facade) + hot.txt (the kernel functions of the hot
                   # path in groups, which every board shares; each HAL
                   # adds a list of its own)
kernel/abi/        # kernel-internal: every op number/right/status, one place
kernel/sysapi/     # the public `sos` module exported to userspace (vDSO
                   # discipline: numbers are not ABI)
hal/arm64/         # one directory, arch + board: kernel/ (boot.S with the
                   # vectors, sink.c, lib.saw, virt.ld) + user/ (the svc stub
                   # + user.ld, one script for every image), ABI.md each
hal/riscv32-common/  # split arch/board — the arch half both riscv32 boards
                   # import as the `rv32core` module: kernel/ (trap.S, sink.c,
                   # lib.saw = trap frame, PMP, ktrap seam) + user/ (the ecall
                   # stub); see its README.md
hal/riscv32/       # the riscv32 `virt` board: kernel/ (boot.S, lib.saw =
                   # the `hal` facade re-exporting rv32core, virt.ld, ABI.md)
                   # + user/ (user.ld, the one script every process is
                   # linked through, at addresses the image builder assigns
                   # each process, because an address is the same number in
                   # every process; ABI.md)
hal/riscv32-flat/  # the flat build profile of that board: a facade, not a
                   # fork — it re-exports rv32core and the virt board (mapped
                   # a second time as `rv32virt`) and overrides the protection
                   # seam. The gate runs this profile
hal/riscv32-esp32c3/ # the ESP32-C3 board, same shape — reached only by
                   # `make sos-smoke-esp32c3`, which is not gating
hal/xtensa-common/ # the arch half every Xtensa board imports as the `xtcore`
                   # module, as riscv32-common is rv32core's: kernel/ (trap.S,
                   # the vectors, trap entry, restore path, window handlers
                   # and FP save and load; start.inc, the two macros of a
                   # board's `_start` that are the core's; sink.c and sink.h,
                   # the special-register and linker-symbol leaves;
                   # lib.saw = trap frame, FP state, cause and syscall
                   # decoding, the Flat protection seam, the flash-window
                   # rules and the matrix's routing, each over a board's
                   # constants) + keys/ (`xtprof`, the profile's stamps) +
                   # user/ (the syscall stub and user.ld, the one script every
                   # Xtensa process is linked through, its flash windows
                   # from the process script); see its README.md
hal/xtensa-esp32s3/  # the ESP32-S3 board, Xtensa (call0): kernel/ (boot.S,
                   # the direct-boot entry and reset path, built round
                   # xtensa-common's start macros; sink.c, the fault report
                   # and the caches' mode; mspi.c the PSRAM's command
                   # layer in IRAM, lib.saw = the `hal` facade re-exporting
                   # xtcore plus the board, hot.txt this
                   # HAL's part of the hot path's function list,
                   # esp32s3.ld, which INCLUDEs each image's generated
                   # flash slots and hot-path pieces, sosimage's, among them
                   # the gather of the flash-resident part)
                   # + keys/ (an image's build keys, one module
                   # directory per value: the CPU clock, the console's stall
                   # count; the `hot` key, which
                   # groups of the kernel functions an IPC round trip runs
                   # the link places in IRAM and gathers the rest of at the
                   # head of `.text`, is board.toml's `[hot]`, and its
                   # `[cache.icache]` is the cache the gather is held to) +
                   # dbias/ (`s3dbias`, the LDO settings from the
                   # eFuse) + ABI.md, the board facts. Reached by
                   # `make sos-smoke-esp32s3`
hal/xtensa-esp32s3-r8/ # the same part with its 8 MiB PSRAM: a facade over
                   # the S3 HAL whose `memory_init` brings the PSRAM up,
                   # tests it and publishes it, or stops the machine; its
                   # board.toml adds the PSRAM range. The S3 smoke runs both
hal/xtensa-esp32/  # the plain ESP32 (two LX6 cores, no PSRAM), on the PRO CPU
                   # alone, as a kernel/ (boot.S, which the ROM's loader enters
                   # and which maps the flash for both CPUs, sink.c, clock.c
                   # (the PLL keys' switch, in IRAM), lib.saw on the Flat tier
                   # with its timer on TIMG0 and CCOMPARE0, esp32.ld) + keys/
                   # (the CPU clock, the crystal or the BBPLL at 80, 160 or
                   # 240 MHz, and the console) + ABI.md, the board facts.
                   # Reached by `make sos-smoke-esp32`
hal/xtensa-esp32-spurious/ # the ESP32's HAL as a facade over itself (`e32hal`)
                   # with a claim that reports the first interrupt it cannot
                   # name; mapped as `hal` only for the `spurious` profile
                   # key (`--prof spurious`), so no other image changes
hal/*/board.toml   # each board's description, one complete file per HAL
                   # directory (the flat profile's too): the TOML an image is
                   # built against; docs/formats.md states it
drivers/           # userspace device drivers and the protocol packages their
                   # clients share (`uartproto`), each an ordinary package like
                   # those in `tests/`; a process's `process.toml` beside its
                   # Saw.toml says what a stock root gives it
                   # (docs/formats.md). esp32s3io/ is the
                   # ESP32-S3's GPIO, IO MUX and LEDC as its drivers use
                   # them, with hosted tests a full run `blade test`s;
                   # gpioproto/ is the GPIO driver's wire and
                   # svc-gpio-esp32s3/ the driver, whose pins are its build
                   # input `gpioconfig`; pwmproto/ is the PWM driver's wire
                   # and svc-pwm-esp32s3/ the driver, whose servos are its
                   # build input `pwmconfig`. Networking's packages: pktring/
                   # is the shared-memory packet ring and its read-once
                   # accessors; netdevproto/ (frames), hciproto/ (H4
                   # packets) and sockproto/ (sockets) are the protocols
                   # that carry their bulk data in one, wlanproto/ the radio's
                   # join control, and wlanserve/ the radio's hosted serving
                   # core for it (scan, the held WaitEvent, the event queue,
                   # over a `Radio` trait; tests/wlan-manager is a client);
                   # netdevserve/ is the hosted core of a `netdevproto` driver
                   # that moves frames by copy, as the radio does (the
                   # requests, the events, the ring's frames and every way one
                   # is dropped), over a fake ring for its tests;
                   # netstack/ is the TCP/IP stack's first
                   # layer (Ethernet, ARP, IPv4, ICMP, UDP, TCP, and a DHCP
                   # client and a DNS stub over UDP) over byte buffers, with
                   # no device and no clock of its own;
                   # virtio/ is the virtio-mmio transport and split queues
                   # behind `Registers` and `Dma` traits, with a fake device
                   # for its hosted tests, and svc-virtio-net/ the network
                   # driver over it, serving netdevproto from memory it pins;
                   # openeth/ is the ESP32-S3 emulator's OpenCores Ethernet MAC
                   # (a device no part has) behind `Registers` and `Dma`
                   # traits, its descriptors the device's own and only the
                   # frames' buffers pinned, with a fake device for its
                   # hosted tests, and svc-openeth/ the network driver over
                   # it, on the interrupt matrix's source 0;
                   # netserve/ is the network server's hosted core: one
                   # netstack on a driver's ring, served to applications as
                   # sockproto, over a `Link` trait, with fake rings and a
                   # model of the process's loop (a second stack the peer)
                   # for its hosted tests, whose `_settled` events settle a
                   # `sockserve` core after every frame, timer and change of
                   # the address, and svc-net/ the process around
                   # it, which serves `sockproto` and also `/net` (below),
                   # and whose interface setup is its build input
                   # `netconfig`, whose give-up limits are its build input
                   # `nettiming`, and which draws its key through seeddraw/,
                   # the draw that waits for the kernel's seed. sockserve/ is
                   # the socket server's hosted core, for TCP: a stream socket
                   # as a description's connection, over `nscore`'s `Port` and
                   # one `netstack` stack (the ops, the calls held until the
                   # stack can answer them, the share of the stack's places and
                   # a listener's promise of four, and bytes or an accepted
                   # connection given out only once the answer has landed),
                   # with a second stack as the peer in its hosted tests;
                   # netfs/ is `/net` for it: the tree (`tcp`, whose opens
                   # are handed over as sockets, and `status` and
                   # `resolv.conf`, texts made at the open) and the routing of
                   # a connection between `nscore`'s descriptions and
                   # `sockserve`'s sockets, over `netserve`'s server, which
                   # svc-net reaches by the mount handle of an image that
                   # mounts it, or by a connection an image binds to it, and
                   # serves before the interface has an address.
                   # uartcore/ is
                   # the UART drivers' hosted core: the receive and transmit
                   # rings, gap marks, held reads and writes, sync marks and the
                   # serve state machine, over a `UartDevice` trait, with a fake
                   # UART and a model of a driver's loop for its hosted tests;
                   # svc-uart-esp32s3/ is the ESP32-S3's UART0 driver on it,
                   # interrupt-driven both ways, which holds the console claim
                   # while it serves and whose rings and thresholds are its
                   # build input `uartconfig`, and svc-uart-ns16550/ and
                   # svc-uart-pl011/ are the same for the riscv32 and arm64
                   # `virt` boards' UARTs; uartpipe/ is `uartproto`'s client
                   # transport over a pipe; svc-console/ serves `uartproto`'s
                   # output through the kernel's debug print, for an image with
                   # no UART driver, its answers decided by the hosted
                   # consolecore/; nsproto/ is the namespace
                   # protocol's wire (the path ops, the description ops, the
                   # mount handle's) and nscore/ the namespace servers' hosted
                   # core: path reading from the forwarded offset and the
                   # canonical check, the mount table, forwarding, covered
                   # names, the descriptions, the area copies, and one table of
                   # everything held for later (lookups, transfers, reads),
                   # indexed by obligation, from which each file's
                   # readers-writer lock is read; `share` is the rule both
                   # tables are shared by: half of a table is kept for clients
                   # that hold nothing, and a client takes a place while it
                   # holds fewer than are left; all over a `Port` trait and an
                   # `NsTree` trait, with a fake
                   # transport that models areas and both outcomes of a bad
                   # one; pipeserve/ is the pipe service's hosted core (the
                   # rings, the ends, the held reads, writes and polls, copy
                   # before commit) over that `Port`, and svc-pipe/ the
                   # process around it, serving pipes through message areas
                   # (`MakePipe` in nsproto, then the description ops), its
                   # rings in a pool of the image and its tables as long as
                   # its rows;
                   # ttycore/ is the terminal's hosted core: the line
                   # discipline (`ICRNL`, canonical lines with erase, kill
                   # and end of file, echo, `^C` and `^\`, non-canonical
                   # `VMIN` and `VTIME`, `OPOST` with `ONLCR`) over fixed
                   # rings, a `Link` for the console's output and a `Sink`
                   # for a read's bytes, whose bytes are consumed only once
                   # every one is put, with a fake UART and reader's area, and
                   # a read's answer over `nscore`'s `Port`, which takes the
                   # line only once the reply has landed;
                   # nsport/ is a namespace server's access to the kernel
                   # (`nscore`'s `Port` over `sos`, the admission of a
                   # delivered message, the processes' own connections
                   # that `procd` hands over with `Serve`, a host's mount
                   # handles, a mounted
                   # server's `Mount` and `Covers`, and `rows`, the lengths of a
                   # server's tables from its quota rows, which stops a server
                   # whose row is too short and names the row), and
                   # svc-namespace/ the
                   # root namespace server `namespaced` on it, hosting the
                   # image's mounts; imagefs/ is the image file server's
                   # hosted core (the index of the archive's `cpio` newc
                   # bytes, read through a `Bytes` trait, and the tree of
                   # files it makes as an `NsTree`, every change `EROFS`),
                   # and svc-imagefs/ the process around it, which maps the
                   # archive and mounts into its host; tmpfs/ is tmpfs's
                   # hosted tree (`NsTree` over inode, name and block tables
                   # in one run of memory, names found by hash, the write
                   # generation its images are kept by)
                   # and svc-tmpfs/ the process around it, mounted at
                   # `/tmp`, which builds each executable's `Memory` in its
                   # own pool, keeps the files in another, whose length is
                   # what `/tmp` holds, and stamps changes from its clock;
                   # svc-devfs/
                   # is devfs (`null`, `zero`, `urandom`, an empty `term`
                   # for ttyd's mount, and the `console` and `tty` aliases
                   # nscore forwards to `/term/0` with the path inline);
                   # svc-radio-esp32s3/ is the
                   # ESP32-S3's radio, serving wlanproto and netdevproto:
                   # Espressif's Wi-Fi, PHY, coexistence and BLE archives and
                   # ESP-IDF's WPA supplicant, linked windowed behind the
                   # adapter's tables, against the mask ROM's scripts (its
                   # README says how it is built and held), and radiothread/
                   # what the adapter's C takes of Saw's typed layer (threads,
                   # the interrupt threads, the frames heap, random words);
                   # procproto/ is the
                   # process server's wire (the ops, errno values, the spawn's
                   # bounds, the spawn block's writer and parser, Linux's
                   # status words) and procserve/ its hosted core: pids, the
                   # tree, half-built spawns, exec, wait, signal routing, the
                   # zombies' table and each parent's share of the processes,
                   # over a `Host` trait of the kernel and a fake of it;
                   # svc-proc/ is `procd`, the process server around it;
                   # svc-tty/ is `ttyd`, the terminal: a UART client and a
                   # namespace server mounted on devfs at `/term`, which
                   # sends a terminal's signal characters to its foreground
                   # group through `procd`
rt/common/         # `sosrt`: the SOS runtime, arch-free + role-free Saw, and
                   # the generator's crypto: `chacha`, `blake2s`, `drbg` (a
                   # ChaCha20 generator over a BLAKE2s pool) and `wipe`; the
                   # heaps (`heap`, the one-region TLSF; `chunks`, the heap
                   # that grows by chunks for a pool others grow in too, a
                   # table of chunks in its first one, a block too large for
                   # the next chunk given the first length of the doubling
                   # that holds it, and a chunk of its own, unmapped with the
                   # block, past `CHUNK_LIMIT`, over a `ChunkSource` trait,
                   # which `sos.rt` implements over the kernel and the tests
                   # over a fake pool; a process opts in with
                   # `sos.adopt_shared_pool`); its tests and `mutants.toml`
                   # are hosted
rt/std/            # `sosstd`: the core of Saw's standard library on sawos,
                   # hosted with no `sos` dependency: the table of
                   # descriptors, paths as bytes, files, directories and the
                   # working directory, as a client of the namespace servers
                   # (`nsproto`) over a `Kernel` trait, which `sosstdport`
                   # implements and the tests implement over `nscore`'s fake
                   # servers (`fake`); `terminal` is the terminal's seams (size,
                   # name, group, and a raw mode held on a description of its
                   # own that ttyd puts back when it closes); `gate` is the lock
                   # whose table the panic path may ask about without waiting;
                   # its tests are in
                   # `tests/`, `tests/paths.txt` the table of paths that
                   # `posix/rt`'s test reads too
rt/stdstart/       # `sosstdstart`: what the start of a Saw program works out,
                   # hosted: the arguments and the environment laid out on its
                   # stack from the spawn record, the environment's table, the
                   # signals `procd` ends it by, its exit word
rt/stdreactor/     # `sosstdreactor`: what a Saw program's tasks wait on,
                   # hosted: the table of the questions asked of the servers
                   # (a `Poll` for each descriptor and direction), who is
                   # marked and woken when one is answered, a refused
                   # question's pauses, over a `Questions` trait of the
                   # Waiter and the post, with a fake that faults as the
                   # kernel does; its steps are called through a `Between`
                   # so that the tests run another thread's operation at each
rt/stdproc/        # `sosstdproc`: a Saw program's client of `procd`, hosted:
                   # every request under the one lock, a spawn from
                   # `SpawnBegin` to `SpawnGo` (the plan's block made first,
                   # the request that clears a half-built one when this side
                   # fails), the list of children a `SIGCHLD` marks (listed
                   # first, asked after), the set `Default` sends and the
                   # signals a watch takes out of it, over a `ProcLine` trait,
                   # with a line onto `procserve`'s core for its tests; its
                   # steps are called through a `Between` so that the tests
                   # run another thread's request at each
rt/stdport/        # `sosstdport`: the runtime an ordinary Saw program, which
                   # has no word of sawos in it, is built over (`std = true` in
                   # an image, `blade build --image`), arm64 only: `_start`,
                   # its stack with a guard below it, its heap in its pool,
                   # `print` and a panic's text over descriptors 1 and 2,
                   # `sosstd`'s `Kernel` over `sos` and the seams of std that
                   # sawos has, among them the processes' (`procs`: a launch,
                   # its children, its signals, over `sosstdproc`; `virtuals`:
                   # the descriptors of a child's end, a signal's watch and
                   # one for several, which no server holds; `pipes`;
                   # `signals`); process.toml is the one declaration of such a
                   # program that root starts
rt/common_c/       # support.c — the arena accessors + word atomics, one copy
rt/main/           # `sosmain`: the `_start` of a program written with `main`
                   # and the boot context `main` reads; a package opts in by
                   # depending on it and importing it
posix/             # the POSIX userspace's C and its backend, arm64 only:
                   # musl/ (musl vendored as a Blade package: upstream/ the
                   # release's subset byte for byte, patches/ upstream's own
                   # later changes and patched/ the files they change,
                   # generated/, the overlay sos/; VENDOR.toml and
                   # upstream.sha256 are its pin, its README says how it is
                   # taken and linked), compiler-rt/
                   # (the 24 binary128 helpers aarch64's `long double` needs,
                   # from compiler-rt's builtins: upstream/ byte for byte,
                   # patches/ that make each round by FPCR and raise IEEE's
                   # flags in FPSR, builtins/ the patched tree it compiles,
                   # overlay/ the rounding and flag raising the patches
                   # share; VENDOR.toml and upstream.sha256 are its pin),
                   # toybox/ (toybox 0.8.15, the program of the M6 image:
                   # upstream/ byte for byte, patches/spawn.patch that
                   # replaces its vfork sites with `posix_spawn` and mends
                   # toysh's background jobs, patched/ the tree it
                   # compiles, `miniconfig` and the headers
                   # toybox's scripts make of it in generated/;
                   # VENDOR.toml and upstream.sha256 are its pin, its README
                   # says how it is taken; tests/m6.sh is the script
                   # `toybox_script` runs in it, tests/jobs.sh the one
                   # `toybox_jobs` runs and tests/limits.sh the one
                   # `posix_limits` runs),
                   # libc-test/ (musl's own test suite: upstream/ byte for
                   # byte, patches/ and patched/ for the tests it changes,
                   # general/ and math/ the two programs that hold the tests,
                   # which the archive links at every test's own path, the
                   # `*.list` shards, `expected.toml` the tests that fail and
                   # why, `not-run.toml` what no shard runs and why;
                   # VENDOR.toml and upstream.sha256 are its pin, its README
                   # says what is left out for its licence),
                   # rt/ (`sosposix`, the backend, hosted with no `sos`
                   # dependency: core/ (the process's POSIX state, the
                   # start-up that builds it from a spawn record, `finish`,
                   # `exit`, `write` over the one `nsproto` client every
                   # fd's writes go through, the fd table's operations (table),
                   # the client's paths made absolute and its calls (ns), the
                   # file operations (files, whose reads and writes over 8 KiB
                   # are a transfer, a posted `Begin` and its pieces, over the
                   # transport in io), the name operations and the
                   # working directory (names), `ioctl` (control), `pipe2`
                   # (pipes), `poll` (poll, over one `Port.poll` that waits
                   # on every request at once), a private map of a file
                   # (memory), and the answers that are fixed
                   # or come from the record, the pool and the clock), cabi/
                   # (the C convention's errors and its views of C memory),
                   # linux/ (the generated table of Linux system call
                   # numbers, the layouts of the Linux structs as tables of
                   # fields and the header they are written out as, the
                   # decoder `__sos_syscall`, `__sos_posix_spawn`, which the
                   # musl overlay's `posix_spawn` calls) and the C that goes
                   # with each
                   # (glue/, linux/start.c); posix.ld is the link script of a
                   # POSIX image), port/ (`posixport`, the core on the kernel:
                   # `_start`, which makes the process's stack from the spawn
                   # record, and the core's calls into the kernel, a transfer's
                   # kept claim among them, and the signal thread's) and tests/
                   # (C programs of its cases: musl-smoke, binary128 with the
                   # vectors `tools/binary128_vectors.py` writes, start,
                   # hello, answers, malloc, ttyposix (the terminal's ioctls
                   # and a line typed, as `procd`'s first program, and `^C` at a
                   # read that waits for a key), files (the
                   # files through musl, run
                   # by `procd`), procs (processes through musl: spawn, wait,
                   # kill, the file actions and what a child inherits, which
                   # spawns itself in its `child-` modes, and in signals.c
                   # the signals: `sig-` modes, and in jumps.c handlers that
                   # jump out of a call: `jump-` modes), nativeread (a
                   # native `read` in Saw, linked
                   # ahead of musl's archive, beside `fread` on one fd),
                   # beside (a program that opens, spawns and pipes beside
                   # two that fill their connections);
                   # layouts.c, the layout check's C;
                   # core/, corefiles/, coreprocs/ and ipccosts/, Saw programs
                   # under musl's start-up that call the core's operations
                   # directly
                   # (the last reads its own trap count around each);
                   # spawner/, the test
                   # root that launches one POSIX program with a spawn record,
                   # its arguments and fds the build input `spawnconfig`, and
                   # prints what the program writes to fds 1 and 2;
                   # depth/, a program at another depth in the tree, for the
                   # link's paths; split-check/, the fixture trees of
                   # `posix_split`'s red cases; regcomp-alloc/, the host
                   # program that fails each allocation of musl's regcomp in
                   # turn (`_check_regcomp_alloc`); suite/, the small suite
                   # the single-boot runner's own case runs, with its list and
                   # `expected.toml`; and seam/, the seam suite: C programs
                   # against the POSIX API alone that hold the C library where
                   # it meets the backend, a file to a family (stdio, dirent,
                   # malloc, start-up, spawn, signals, time, passwd, errno, and
                   # what the library works out by itself),
                   # one image whose first argument names the test, with the
                   # archive's `passwd` and time zone (zone/)), and runner/
                   # (`posixrun`, the
                   # single-boot runner's guest side: pid 1 of a suite image,
                   # it runs each test its list names and prints the results
                   # `tools/posixsuite.py` judges)
root/              # the stock root: it launches an image's processes as
                   # the plan the image builder writes for the image
                   # (`imageplan`) says; bootplan/ holds the plan's types.
                   # It builds only with a plan (tools/sosimage/src/plan.saw)
docs/              # formats.md: every key of the board, process and image
                   # formats; userspace.md: a guide to the processes of an
                   # image, what each serves and how a POSIX program reaches
                   # them
templates/product/ # the product template `tools/product.py new` copies: a
                   # product's tools/sawos.py, a process package and an image
                   # (its README says how a product builds)
tests/             # kernel entries, test packages, hand-assembled payloads
                   # (posix-run/ and posix-driver/ run a POSIX program of an
                   # image's archive through `procd` and print its lines and
                   # its status word, for the `posix_files` family; hog/ is a
                   # client that takes every place a file server gives it,
                   # hog-neighbour/ the program beside it that must still be
                   # served, serve-client/ a client that hands
                   # `namespaced` and `piped` connections of its own,
                   # serve-refuser/ and serve-refused/ a service that
                   # refuses `procd`'s and the launcher that meets it, and
                   # hogkit/ what these share);
                   # cases/ holds the runner's cases, one TOML file for each
                   # family (docs/formats.md, "Case files"): gate/, xtensa/
                   # and smoke.toml, what each smoke builds and boots;
                   # case-files/ holds the fixtures of that format's
                   # refusals, one mistake each;
                   # images/ holds hand-written image descriptions (TOML,
                   # docs/formats.md); product/ the gate's
                   # product fixture; xtensa-esp32/probe/ the plain ESP32's
                   # boot probes, hand-written images run by their own
                   # script, not cases of the suite (its README);
                   # radio-link/ the radio link's fixtures, one slip each
tools/             # sos_runner.py (the harness: how a case is built, booted
                   # and judged, on every profile) + casefiles.py and
                   # casekinds.py (the reader of the cases' files, and the
                   # keys and what each takes) + buildstore.py (the run's
                   # build store: what Blade and sawc are run through, each
                   # distinct build once) + verdicts.py (the verdicts kept
                   # from one gate to the next) and verdictcheck.py (its
                   # check) + buildkey.py (the key of a build's inputs) and
                   # buildkeycheck.py (its check) + toolchain.py (the sawlang
                   # resolver) + gate.py (the server's run of a patch: the
                   # short run for documents alone, else the whole suite)
                   # and gatecheck.py (its check) +
                   # product.py (a product's commands, run through its
                   # `.sawos` link, and `new`) + sosimg_dump.py +
                   # espressif.py (the fetch of Espressif's files by
                   # `espressif.pin`, as toolchain.py is of sawlang's) +
                   # hosted.txt (the packages whose tests run on the host) +
                   # radiolink.py (the radio link's checks) +
                   # libctest.py (libc-test's lists held to its tests) +
                   # posixsuite.py (the host side of a `suite` case: the
                   # transcript of a single-boot run held to its
                   # `expected.toml` and shard lists, with its fixtures) +
                   # sawtests.py (the host side of sawlang's own programs
                   # run here: the list held to the toolchain's tree by
                   # names, each program's header read and its run judged by
                   # it, the packages and image of a shard, with its
                   # fixtures)
tools/vendor/      # the re-import tool for vendored C, a hosted Saw package:
                   # `vendor musl pin|import|check` holds a release or the
                   # vendored tree to the pin and writes what is generated
                   # from it; `vendor compilerrt pin|import|check` does so
                   # for compiler-rt and applies its patches with the host's
                   # `patch`, no fuzz; `vendor toybox pin|import|check` does
                   # so for toybox, whose one patch it holds by its digest and
                   # the files it changes, and whose headers it makes by
                   # toybox's own scripts; `vendor libctest` for libc-test.
                   # Each refuses a vendored file whose terms do not fit
                   # Apache-2.0 (src/terms.saw); `vendor zone write|check`
                   # makes a time-zone file from a text and holds it to that
                   # text; hosted tests in tests/
tools/sawsort/     # sorts the programs of sawlang's own tests (the
                   # toolchain's `tests/corpus` and `compiler/tests/run`, none
                   # copied here) into the gate's shard, the whole set and
                   # what does not run here, each with the rule that put it
                   # there, by their headers, their text, the toolchain's own
                   # `corpus_diff.tsv` and the seams their objects ask for
                   # against the ones this tree serves; a hosted Saw package
                   # that writes `tests/sawlang/programs.toml`, with hosted
                   # tests. `tests/sawlang/` holds that list, the expected
                   # failures (each with its reason, and its issue or
                   # `by-design`) and the gate's generated `gate.list`
tools/sostools/    # the build and test tools in Saw, one hosted package and
                   # one program, `sostools COMMAND TREE`, with a command for
                   # each tool (`seam-tags`, `libctest`) and the library they
                   # share (text cut as Python cuts it, a tree's files read
                   # with every failure named by its path, one report of
                   # findings); its tests run over the fixture recipes of
                   # tests/fixtures/ (`.fx`: a tree made of files, and the
                   # words the tool must say of it), and its `mutants.toml`
                   # has a row for each rule of each command
tools/shadow.py    # the shadow run: ROWS is the one table of a tool's Python
                   # call and its `sostools` command, each run on the tree
                   # and on every fixture of its directory, and a difference
                   # in the exit status or the words fails the run with both
                   # texts; a Saw tool that does not build is a failure, and
                   # the time of both sides is printed and asserted nowhere
                   # (`--mutant shadow,shadow_red`). A tool's Python goes by
                   # removing its row and its file
tools/netpeer/     # the network peer a `net` case boots beside QEMU: a hosted
                   # Saw package that answers the guest's frames over a
                   # loopback stream (ARP, ICMP echo, the scripts of
                   # src/peer.saw: among them a peer that never answers
                   # DHCP, one whose short leases it refuses to renew, and a
                   # connection it dials to the guest's listener), with
                   # hosted tests in tests/ and a `mutants.toml`
tools/sosimage/    # the image builder, a hosted Saw package Blade builds: it
                   # builds each process's package through a script of the
                   # process's own (its region and flash slot, the runner's
                   # for a test image, its own for a described one, where it
                   # measures and places them: a board's `[flash] slots` is a
                   # range the builder divides among the image's children, a
                   # slot as long as the child's linked image rounded up to
                   # the flash MMU's `page`; on a board with
                   # `[cache.icache]` a process begins a per-process number of
                   # cache lines into its slot, `stagger_offset`), compiles
                   # a kernel, stitches
                   # root's image, the child images, the boot region table
                   # and the slab areas an image's limits raise into it and
                   # links it, and on a board with a flash writes the flash
                   # image, a board whose ROM boots an esptool image getting
                   # the loader image too (src/flash.saw); it
                   # reads the board, process and image descriptions and
                   # builds an image from a hand-written one, with the
                   # parts it includes (src/parts.saw: archive entries stated
                   # in other files, of the product or of another one a
                   # `products.toml` names, which tools/product.py makes at
                   # `.products/NAME`); src/main.saw
                   # lists its commands, tests/ its own tests
espressif.pin      # the Espressif files the radio package links, each by
                   # repository, commit, path and SHA-256 (tools/espressif.py)
.sawlang           # (git-ignored) the runner's link to the sawlang checkout
                   # the toolchain resolved; the builder's manifest reaches
                   # `imgformat` and `toml` through it
.espressif         # (git-ignored) the runner's link to the directory that
                   # holds the pin's files; the radio package's manifest and
                   # script reach the archives and ROM scripts through it
```

## The toolchain
sawos builds against a sawlang checkout. `tools/toolchain.py`, a verbatim copy
of sawlang's resolver, locates one in this order:
1. What the environment names: `SAWLANG_ROOT=/path/to/sawlang` (the everyday
   spelling), or `SAWC`/`BLADE` directly. A checkout is recognised by its
   `bin/sawc`.
2. A `sawc` (and `blade`) on `$PATH`. Its `--version` must match
   `sawlang.pin`'s `version`; a mismatch is a refusal naming both, not a
   fall-through to the fetch.
3. A fetch of the pin's `sha`, cached by SHA in `~/.cache/saw-toolchain/<sha>/`
   (`SAW_TOOLCHAIN_CACHE` moves the cache).

Otherwise the refusal names all three. A kernel build needs a checkout
(`SAWLANG_ROOT` or the fetch): the `imgformat` package the kernel compiles
against, and Blade's sources when no `blade` binary is supplied, live inside
one, and a `$PATH` toolchain supplies executables only.

The runner runs a fetched toolchain's compiler without its `bin/sawc` shim: it
calls the shim once, which brings the stages up to date, and then runs
`.build/sawc-stage2` directly (`_use_stage_compiler`), since the shim checks
the stages on every call and a run calls the compiler for every compile and
every up-to-date check. A fetched tree is the pin's and cannot change during
the run. A checkout `SAWLANG_ROOT` names may be a live tree, so it keeps the
shim, as do a compiler named by `SAWC` and a checkout whose shim fails or
leaves no stage-2 binary.

**A new pin sorts sawlang's programs again.** `tests/sawlang/programs.toml`
names every program of the toolchain's tests, and the gate refuses a toolchain
with one the list lacks. Build `tools/sawsort` and run `sawsort sort TOOLCHAIN
SAWOS SAWC SCRATCH OUT`, then `python3 tools/sawtests.py write`, which makes the
gate's list and image, and read what the difference says.

Bump `sawlang.pin`'s two lines together, rigorously. A `$PATH` sawc is checked
by version only, while a fetch is checked by SHA, so a version line that
doesn't belong to its sha lets a `$PATH` compiler pass that the pin never
named.

## Testing
```bash
make sos-test        # tools/sos_runner.py: builds the kernel and root,
                     # stitches them, and runs three profiles under QEMU —
                     # riscv32, arm64 and riscv32-flat. Every case boots on
                     # riscv32 and arm64; riscv32-flat boots its smoke list.
make sos-test-full   # the same with every case booted on riscv32-flat too
```

**The suite's shape.** The full suite is riscv32 (the 32-bit target) and
arm64 (the 64-bit one): every case boots on both. Each boots on two cores
(`-smp 2`, the board's `cores`; multi-threaded TCG is this QEMU's default for
both targets, so each core is a host thread of its own): riscv32's second hart
is released by its software interrupt, arm64's second core by PSCI `CPU_ON`
over `hvc`. A case that places nothing runs every process on core 0, as on one
core, and its transcript is the same; the `core_*` cases, which place
processes and threads on both cores, boot on both in the gate, and the
ESP32-S3 smoke, whose two boards run two cores too, builds those that fit it.
arm64 is the one board with page tables, so
`core_unmap`, `core_unmap_own` and `core_asid_reuse` hold that a revocation
made on one core reaches the translations the other has cached. The other
platforms run a
smoke, the cases `tests/cases/smoke.toml` names for it, in groups that each say
what they are there for: one case through each
hardware-specific path (boot, trap entry, a syscall on each object kind, IPC,
the timer and preemption, interrupts, each fault kind, process create and
kill, the stack peak, the board's devices), the cases that exist for that
platform alone, and a case for each failure only that platform's run has
caught. Every other case is built and linked for the smoke platform (its
packages, its kernel, its image and the checks on the linked image) and not
booted, so a compile error, a code-generation failure or an image that does
not fit still stops the run there; the report says how many were linked only.
`--case NAME` boots the named cases on any platform, in or out of its list,
and `--full` (`make sos-test-full`, `make sos-smoke-esp32s3-full`) boots every
case everywhere. A case that exists for a smoke platform alone is on its list
by being outside the gate's case names (`_s3_boots`); a new S3-only case boots
without being listed, and a gate case belongs on a list only when it is the
one that covers a hardware path there.

**Adding a case.** The cases are TOML files the runner finds, one for each
family, named for what it tests: `tests/cases/gate/FAMILY.toml`, and
`tests/cases/xtensa/FAMILY.toml` for the ones the ESP32 boards have of their
own. Add a `[[case]]` with its `name`, a comment that says why it is as it is,
what it builds (`root-pkg`, `children`, or `image-file`) and what it must show
(`expect-out`). A mutant is a `[[case]]` that is `like` another, with
`[[case.mutate]]` edits and `red-by`. `docs/formats.md`, "Case files", states
every key. A `-` in a key is an `_` in the runner, so `expect-out` is
`expect_out` there. A file, a key or a value the reader does not know is
refused by name, as is a name used twice; an unnarrowed run prints the number
of cases by family and names each case `main` has and the tree has not; and a
case that fails names its file. A key that needs another beside it (`NEEDS`
and `INSTEAD` in `tools/casekinds.py`) is refused without it. `--mutant
case_files` holds the reader to its fixtures in `tests/case-files/`, each place
of it that refuses to having one, the document to its keys, and the names it
finds to those sawlang's `toml` package finds.

**The arm64-hvf profile.** `--arch arm64-hvf` boots the arm64 cases on the
host's own cores, `-accel hvf -cpu host` (Apple Silicon, QEMU's
Hypervisor.framework), with the images of `arm64` and no build of its own: the
kernel's controller (a GICv3), tick (the virtual timer), seed (`FEAT_RNG`, else
the device tree's) and exit are the same on both, which is what lets one image
run on either. It is not in the gate's default profiles. The cases that count
guest instructions (`armprof_*`, `-icount`) are excluded by name, with the
reason printed above the rows. The kernel stops the machine with PSCI, which
exits the emulator with status 0, and says its status on the console's last
line (`SOS exit status N`); on both arm64 profiles the runner takes the status
from that line and the line out of the transcript, and a run without it is a
failure. QEMU ignores SIGALRM, so a hung emulator is ended with SIGKILL.

The runner does not build images itself: `tools/sosimage/` does. The runner
builds Blade, points `.sawlang` at the resolved checkout, builds the builder
(`blade build --force` in `tools/sosimage/`), and in an unnarrowed
`make sos-test`
runs its own tests (`blade test` there: the description readers' refusals, the
region table's and slab block's bytes, an image's limits and each refusal of
them, the in-place check, the slab-region check, and every board, process
and image description in the tree read clean) and the hosted packages'
(`tools/hosted.txt`, one directory a line; a new package with tests of its own
goes there, and not into the runner, whose text is in the key of every build),
which need no emulator and print nothing when they pass. A hosted package
shows that a check it makes can fail through the `mutants.toml` beside its
`Saw.toml`, not through a test-only branch in its code: each `[[mutant]]` names
a file of the package, an exact text edit that breaks one rule (it must match
once) and the test that must go red. The runner clones the package and what it
reaches by path to a scratch directory, applies the edit, keeps only that test,
and fails the run, naming the mutant, unless `blade test` reports the test
failed (a mutant that passes, that does not compile, or whose edit matches no or
several places is a failure); a mutant red as it must be prints nothing. They
run with
the packages' tests in an unnarrowed `make sos-test`, `-j N` at a time in one
pool (`_test_hosted`), the first failure in the rows' order ending the run,
with the runner's own checks (`_wipe_and_seed_checks`, one after another) in a
process of their own beside them (`_BesideChecks`: this script with
`--beside-checks BLADE`, since the checks patch the runner's module and
`os.environ` for a moment, which no thread beside the builds may see). It is
ended with all it started when the run ends early; its time is a phase of its
own, and what its commands counted is not in the summary; a failure of
theirs, its text, is the run's once the hosted tests have ended;
`--mutant NAME` (repeatable,
comma-separated, or `all`) runs some alone. A package's scenarios are tests
that pass on its real code, and each rule one holds gets a row.

A booted case shows the same of code it runs through `mutate`, the edits that
make the case a mutant, which also states `red-by` (text the judge's reason
must hold). An edit is of the kernel (its core, or a `module`, compiled again
from a changed copy) or of a `package` of the tree, by its directory, or of an
image description (the package is then `tests/images`).
A case with package rows is built against a copy of the whole tree made under
`.build/pkg-mutants/NAME/`, a clone of the one copy the run makes of the tree
(`_pristine_tree`) and deleted when the case passes, as a described image's
build directory is (`_case_passed`; a case that fails keeps both), so every
process that reaches the package by a
`path` dependency builds the changed copy, for a described image (`image-file`)
and for a case built by the runner (`root-pkg`, `children`) alike; the tree
itself is never touched. Each edit must match once, or the case fails naming
the row (`ns_mutant_edit_none` and `ns_mutant_edit_twice` hold that). Cases
that make the same kernel edits share one compiled kernel, a `[[kernel]]` of
their file, by naming it in `mutant-kernel`. A full run
also compiles `tests/wipe_volatile.saw` to IR (`_check_wipe_volatile`) and fails
unless `sosrt.wipe.wipe` holds `store volatile`, which no test of a buffer's
value can tell from a plain store. It also runs `vendor musl check`
(`_check_vendored_musl`), which holds the vendored musl and its patches to
their pin, `patched/` to what the patches make, each generated file to what the
import writes and the manifest to one compile of each source; a copy with an
edited upstream file, patch or patched file, a patch the pin does not name, a
patched file no patch makes, or a source gone from the lists must be refused by
name.
`_check_vendored_compilerrt` does the same
for compiler-rt (`vendor compilerrt check`: upstream/ to its digests, each patch
to its digest and the files it changes, builtins/ to what the patches make, with
an edited upstream file, an edited patched file, an edited patch, a patch whose
context is not the file's, one that changes a file its `touches` does not list
and a `touches` that lists a file it does not change each refused by name),
`_check_vendored_toybox` for toybox (`vendor toybox check`: upstream/ to its
digests, the patch to its digest and the files it changes, patched/ to what the
patch makes and generated/ to what toybox's scripts make on the host, with an
edited upstream file, patched file and header and a hunk that does not fit
each refused by name; `--mutant vendored_toybox` runs it alone),
`_check_zone_file` holds the seam suite's time zone to its text (`vendor zone
check`) and a copy one bit off must be refused (`--mutant zone_file`),
`_check_vendored_libctest` for libc-test (`vendor libctest check`, with an
edited file of each kind and one from a directory left out for its licence),
`_check_libctest` holds libc-test's shards, `expected.toml` and `not-run.toml`
to the vendored tests (`tools/libctest.py`: each test is in one shard or listed
with its reason, and a shard's list, its program's sources and its image's
links are the same tests) and compiles its header tests; `--mutant` takes
`vendored_musl`, `vendored_compilerrt`, `vendored_libctest` and `libctest` too,
`_check_signal_reaches_children` holds that a TERM sent to the runner's process
group ends the commands `_run` started (a `sleep` under a driver in a session
of its own, watched with `pgrep`; a runner whose commands start in sessions of
their own must fail it, `_check_signal_reaches_children_red`),
`_check_command_ends_whole` that a command past its time (a hosted test's,
or `_product_run`'s) is ended with every process it started, one whose parent
has gone included, `_check_memory_bound` that a hosted test whose grandchild
passes its bound of memory is ended and named, and `_check_bounds_given` that
every run of a package's `blade test` goes through `_blade_test`, which gives
`HOSTED_TEST_MEMORY_BYTES` and the time (`HOSTED_MUTANT_TIMEOUT_S` for a
mutant, which would otherwise loop and keep what it makes until the machine
had none), with the bound itself held to a range. A command is ended by
`_run_ended`, which looks at its tree every quarter of a second and ends it
whole, SIGSTOP first. No check turns on the host's speed: the checks count
the runner's looks and stop the runner's clock until the programs say that
they are up. Each has red cases (`--mutant command_tree,command_tree_red,
memory_bound,memory_bound_red,bounds_given,bounds_given_red`), and
`_check_binary128_vectors` holds the vector file of `posix/tests/binary128` to
what `tools/binary128_vectors.py` writes. The `binary128` case runs the helpers
in each rounding mode against those vectors, and each `binary128_mutant_*` case
takes one patch or overlay rule out and must be red. The `posix_split` case
runs `_check_posix_split` after the arm64 build of `posix_start`'s image: only
`posix/rt/src/linux/` names Linux numbers and layouts or imports
`sosposix.linux`, no `src/core/` file declares a foreign function musl
defines, no `src/linux/` file holds `unsafe` (a raw pointer forces it),
`src/core/` and `src/linux/` each hold a Saw file, and `llvm-nm` on the glue's
objects shows `glue/core.c` and `glue/support.c` leaving no musl symbol
undefined and `glue/cabi.c` leaving `__errno_location` alone. Each
`posix_split_mutant_*` case reads one fixture tree of
`posix/tests/split-check/` and must see it refused by file and name.
`_check_layouts` holds the Linux layout tables to musl's own structs: the
hosted test of `posix/rt` (`tests/layouts.saw`) writes them as a C header, and
`posix/tests/layouts.c` is compiled for aarch64 against it and musl's headers,
its `_Static_assert`s holding every struct's size and every field's offset and
width; `layouts_mutant` is the same check on a copy with one field of
`LinuxStat` moved, which must stop at the assertion that names it. Both run
with the hosted tests, and `--mutant layouts,layouts_mutant` runs them alone.
`_check_regcomp_alloc` compiles musl's `regcomp.c` and `tre-mem.c` on the host
against musl's headers with the allocator renamed to `oom.c`'s, which fails one
numbered call, and runs `regcomp` over a set of patterns once for each of their
allocations failing: each compile must say `REG_ESPACE` or succeed.
`regcomp_alloc_mutant` is the same on the release's own `regcomp.c`, which must
end the program by a signal; `--mutant regcomp_alloc,regcomp_alloc_mutant` runs
them alone. (The host's `clang` is the one `sawc tools` names.)
Per profile it writes
a profile description (JSON) and calls `sosimage native`, then `sosimage board`
on the profile's `hal/<profile>/board.toml`,
then `sosimage package` once for
each package and role (root, or child i) the cases give it, which writes the
process's script (its region, and on the S3 its flash slot and which process
of how many it is, from `_process_placement`) and has Blade link the package
through it into `<package>/.build/<triple>/<role>.sosimg`, then `sosimage
kernel` once for
each kernel entry the cases use and for the shipping kernel, then
`sosimage defaults`, then `sosimage check-tree`, which reads every
description in the tree, the products `templates/product/` and
`tests/product/` read as products, and holds each process's declaration to
every board it runs on and to this board's kernel, each image to a board of
the tree, and each image for this board to the board (`src/tree.saw`; a
refusal fails
the profile, and the S3 smoke runs it for its board); per case it
writes an image
description into the case's staging directory and calls `sosimage link`,
which refuses an image whose slab areas lie outside the board's slab region
(a script that does not gather `.bss.sos_slab*`). A case with an
`image-file` is built from its description instead (`sosimage build`, which
measures and places every process itself), and `FROM_FILES` cases take the
images and regions their description's build placed. `src/profile.saw`,
`src/image.saw` and `src/package.saw` state the three schemas. A builder
failure is the case's build error, with the builder's message.

**Process builds are not forced.** Blade's own freshness check decides what a
process build does: it compiles the package when a compile input changed
(sources, generated modules, flags, target, an INCLUDEd script, the compiler),
links the objects again when only the linker script did, and leaves it alone
when nothing did. The runner builds each role under the name of its compile key
(`_compile_key`: the profile's process facts, the plan and the input files'
bytes; not the placement), so the roles of one package that differ only in
placement, and the profiles that run one after another, share one output
directory: one compile, a link for each placement, and the image and ELFs
copied to the role's own paths (`_build_process`'s `into`). A package's roles
are built one after another, as before, and different packages in parallel. The
first such link of each profile phase is held to a build of the role in a
directory of its own (`-linkcheck`, as the sharing check's is `-sharecheck`),
emptied first and held to have compiled (`_build_apart`), and the image of the
link must be the one it made. `_check_blade_freshness` builds one package at a
placement, at another, at the other again and with another input, and holds
what Blade said of each (`_judge_freshness`, with its own red cases in
`_check_freshness_judge`); it also holds that a check build whose directory is
not emptied is refused. A build that compiles nothing may also take its objects
from Blade's own store: `Linking NAME (object from the store)`. The runner keeps
it in `~/.cache/sawos-blade` (`BLADE_STORE_DIR`; an environment that sets
`BLADE_CACHE_DIR` names another), which every sawos checkout of the machine's
user shares: the server's runs, local ones, `--emit-flash`, and a product's own
runs of `tools/product.py`. It is not Blade's default, `~/.cache/blade`: a build
drops entries by its own bound, so any other Blade at the default bound would
empty the store, and the runner refuses to start a Blade or an image builder
that would use it (`_hold_blade_dir`, held by `_check_blade_dir`). It has room
for what two gates build, `BLADE_STORE_ENTRIES` entries of each kind, which is
about 5 GB when full, nearly all of it Saw objects of a third of a megabyte.
It can be deleted at any time; the next run compiles again. A build others are
held to never takes from it:
`BLADE_OBJECT_CACHE=off` is set for the builds made apart (`_apart`, and
`hold`'s `compile_all` in `tools/buildstore.py`), the freshness check and every
ESP32 process (`_env_with_ir`), whose check of the CPU reads the `PKG.o.ll`
that only a compile leaves. `sosimage` prints those lines as
`blade: NAME: LINE`. The runner calls the compiler's stage-2 binary, not the
`bin/sawc` shim, which has the compiler's builder check its stages on every
call (`_use_stage_compiler`). `--force` stays on the builds of the image
builder, the vendor tool and the network peer: tools whose verdicts the whole
run rests on, a few seconds each.

**A run makes each thing once.** Every process and kernel the image builder
builds, for a case, a described image or a mutant alike, goes through the run's
build store (`tools/buildstore.py`): a profile names it where it would name
Blade and sawc, so it sees each build's whole command, its directory and its
environment, and `SOS_BUILD_STORE` in the builder's environment names the
store. What a build is known by is taken from that command and never from a
list of files kept by hand: for a process the package's directory, Blade's
arguments (the script and each `--module-path` directory by their bytes, the
output directory left out) and the environment, and for a kernel sawc's
arguments with the Saw below the entry's directory and each module's by their
bytes. A process asked for again is given the first one's output directory, and
a kernel its object. A process that differs in anything is Blade's to make, and
Blade's own store of objects makes it a link where nothing it compiles differs:
at another placement, in a mutant's tree, or with the C of a package others
depend on (musl).
- A process in a mutant's tree is the tree's own when its build read none of
  the files the mutant changed (`edits.json` beside the copy): none in a
  package it is made of, by the manifests' `path` dependencies, no C source
  they name, and none that a depfile of its C compiles or its link names, or
  the `.inputs` list of an object from Blade's own store, which has no depfile
  (`what_was_read`). Any other is built in the mutant's tree. C with neither
  a depfile nor a list, or with a list of another form, is refused. The
  packages the runner makes of the sawlang programs, under
  `.build/sawlang/SHARD/pkgs`, are the tree's own in a mutant's copy too (the
  one place under a `.build` the store knows, `package_place`), so a mutant of
  the shard's image builds only what its edit reaches.
- One build of a kind compiles and the others wait until Blade's store has its
  objects (`one_compiles`): of the builds of one process that differ in its
  script, and of the processes that share a package's C. The locks are
  `flock`'s, which a killed build cannot leave held, and a build is published
  by a rename, so one that is killed or fails leaves nothing. The store is one
  run's: it is made empty (`_start_store`) and removed at the end.
- Some answers are held, byte for byte, to a build made apart, and a difference
  fails the case. The first process taken for each set of Blade's flags and of
  packages whose C it shares is held to a build that compiles everything, which
  also holds what Blade's store gave the run. The first taken by a mutant for
  each package is held to a build in the mutant's tree that may take its
  objects from Blade's store, which knows them by the mutant's files: a link.
  The first kernel taken for each set of sawc's flags is held to a compile.
- A build that takes credentials from the environment, runs the compiler with
  its caches off or has variables of its own (`input-env`) goes to the tools
  directly and is not kept, as do the builds other builds are held to
  (`_apart`). `SOS_BUILD_STORE=off` in the runner's environment builds
  everything where it is asked for, as a product's build and `--emit-flash` do.

`_check_build_store` holds the store's rules in a small tree of its own with a
stand-in for the two tools: each thing that must make another build and each
that must not, four askers at once, a failed and a killed build, a secret, an
input nothing names (which the first answer must refuse), two builds that must
not compile one thing at once, and mutants whose edits lie in a leaf reached
through another package, in a header only a depfile or a list names, in another
package's C, in nothing the process reads and in a header nothing says was
read, and the tree and two mutants asking in every order. What the store's log
must say of them (`_judge_answers`) holds in each: which of them builds the
tree's own process is a matter of who asks first. `_check_build_store_red` runs
the part of it that must go red on copies of the tool that each break one rule
(`BUILD_STORE_BROKEN`).
`_check_store_images` builds a described image of the tree and of two mutants
of a leaf package side by side: with the store and an empty Blade's store of
the check's own, again with a new store once Blade's has every object, and
with neither. It holds the three byte for byte, Blade's compiles to the
processes the edit reaches, and the last answers to what a mutant may be given
(`_judge_answers`). `--mutant build_store` runs all three alone.

`sosimage board` holds a board file to the tree (`hal` is the file's own
directory), to the profile (triple, C flags, the processor and the target
features, every module but the kernel's own both ways, the flash's length,
each window and its length, how the ROM boots the image, root's slot, the
slot range and the page),
to the board's linker script on an in-place board (the flash's base, length
and windows; the slots are each image's, which the builder writes),
and to the HAL's numbers, read by compiling a module that exports them (the
console window, the device grain, the kernel range beginning at
`KERNEL_RAM_BASE` and ending where root's region begins, each process range
ending by `RAM_TOP`, root's region inside the default process range).
`src/boardcheck.saw` is the list. A keyed module, chosen
per image (the ESP32-S3's clock and stall keys), is written
`NAME=DIR/PREFIX*`, and the board's `[keys]` lists its values, which a
hand-written image chooses from in its own `[keys]` (`sosimage build` maps
the module to the value's directory). The gate runs it on the three gate
profiles. The
builder's tests hold the S3 file to profiles shaped as the smoke's and to its
linker script, with the HAL's numbers given rather than compiled; the C3 file
is held to no profile or HAL, and only its `[limits.default]` is planned
(below).

`sosimage build` builds an image from a hand-written description
(`tests/images/`). It builds each process's package itself, once where the
process would go first, to measure it, then where the regions put it
(`tools/sosimage/src/layout.saw`). Before `child_echo_ns16550` (one child
and a device row) and `process_walk` (two children) are linked on riscv32
and on riscv32-flat, the runner builds each one's description and gives the
case the images and regions it placed; after the case passes, it fails the
profile unless the description's ELF is the case's, byte for byte
(`FROM_FILES`), which holds the rows, the limits and the link the two make
apart, the images and their placements being shared; a match prints nothing.

A case with a `net` key boots with a network peer (`_run_net_qemu`): the runner
builds `tools/netpeer` once, starts one peer per case on a loopback port the
system picks, and starts QEMU paused (`-S`) with QMP on a socketpair it
passes by descriptor. It resumes the guest only once the netdev reports it is
connected, so the guest's first frame reaches the peer whatever the host's
speed. `net` names the peer's script, and `device` (`none` leaves the
transport empty), `props` and `legacy` for QEMU's `-device`; the case's
`expect_peer` is the peer's log, line for line. The case table's `net_bus` is
the virtio-mmio bus QEMU places the device at.
The ESP32-S3 smoke boots a `net` case the same way (`_net_command_esp32s3`):
its device is the machine's own OpenCores Ethernet MAC, which takes the NIC
`-net nic,model=open_eth,netdev=net0` of the stream netdev (this QEMU has no
`monitor-qmp` object, so QMP is `-mon`), and the peer's log is held as on the
gate. A case's `nic` key gives the NIC of one that has no peer: `none` makes a
machine with no MAC at all (`-nic none`; any other run has one, for QEMU makes
a default NIC), and a model's backend, `user`, one on QEMU's user network.

A case may name devices of its board (`devices`), each a device row of its
table in the case's order, read with `sosimage devices`, and give the build
inputs its children declare (`inputs`, read with `sosimage declared`), each
file the module of its name in that child's build; a name the board does
not have, an input a child declares and the case does not give, one no child
declares and a file that is not there are the case's build errors
(`_resolve_case`). With `root-plan` they make a stock-root case whose plan
the builder would refuse, on the gate and on the ESP32-S3.

**Wi-Fi credentials come from the environment, never from the tree.** A
process declaration lists the inputs an image may take from the build
environment (`[build] env = { wificred = "wifi" }`, each with a default, the
stub), and an image gives such an input the value `env` in place of a path.
The builder then writes the input's module from `SAWOS_WIFI_SSID` and
`SAWOS_WIFI_PASSPHRASE` (`tools/sosimage/src/envinput.saw`) into the
process's build directory, 0600, and prints `PROCESS: input NAME from the
environment` or `PROCESS: input NAME is the stub (SAWOS_WIFI_SSID not set)`:
never a value, and the values go nowhere else: the builder turns the
compiler's caches and Blade's store of objects off for that process's build
(`Extras.uncached`), since they would keep the object the values are compiled
into. A case with `sawc_cache` builds with ones of its own, which `_wifi_leaks`
reads, and `wifi_env_caches_on` takes the builder's `off` back (`caches_on`)
and must find the values there (`expect_leak`). The gate always builds stubs:
`_environ` leaves both variables out of every builder, Blade and product-phase
environment once `main` has made the run the gate (a product's own
`tools/product.py` run keeps them, and so does `--emit-flash`, which builds a
board image to flash and runs nothing: its image's `env` inputs take the
variables). A case gives `env` as an input's value and
sets the variables for its own build alone with `input-env`; `secrets` and
`wifi-module` hold that build's outputs to the leak rules (`_wifi_leaks`),
`expect-builder-says` holds the lines the builder printed, and
`ambient-env` makes the runner's own environment hold them while the gate's
environment is made, to hold the strip. Use only made-up values
(`sawos-test-ssid`) in a case.

A case may state `limits`, which the image description carries and the
builder turns into linked slab areas and the block after the table's rows, or
carry a hand-made `slab-block` the runner writes from the slab sizes
`sosimage slabs` reads out of the kernel object. A case with no `limits`
boots at the kernel's floors and compiled quota defaults on every board; one
whose `limits` is `"board"` gets its board's `[limits.default]`, as a
hand-written image that states none does (`board_limits`, and
`child_echo_ns16550`, whose description states none). Per profile the
runner plans the board's `[limits.default]` against the shipping kernel
(`sosimage defaults`) whether or not a case asks, and a refused default fails
the profile. The C3 smoke would plan its board's against its own kernel,
but stops before it has one (below). The builder's tests plan every board's
against numbers given there.
`SOS_IMAGE_BUILDER=python` builds every image through the runner's own code
instead, so the two can be compared, except those kinds of case, which
that path refuses by name.

A product is a repository of its own whose images build against a pinned
sawos (`templates/product/README.md`). Its `tools/sawos.py` links `.sawos`
to the tree `SAWOS_ROOT` names, or to the commit its `sawos.pin` names,
fetched into `~/.cache/sawos/<sha>/`, and runs the tree's `tools/product.py`
through the link, which builds Blade and the builder as the runner does and
boots with the runner's own code; its `flash` has `sosimage flash` build a
board image (the profile's `board_link_args`) and print its SHA-256, board
and `esptool` line, and runs nothing. `make sos-test` runs the product phase
(`_product_phase`) beside the profiles' cases, from the first profile on, on a thread of its own
(`_BesidePhase`): `tools/product.py new` makes a scratch product outside the
tree, `tests/product/` is copied in, and its `tools/sawos.py` builds, tests
and runs its images on riscv32 with `SAWOS_ROOT` naming a copy of the tree
(`_phase_tree`, a clone of the pristine copy with a `.git` that names this
checkout's repository), beside a row for each refusal of the two tools. The
copy has Blade, `.sawlang` and the image builder of its own, since the
builder is built in place and a case reads the tree's;
`product_builder_unchanged` holds the tree's builder to the digest it had and
the files that git tracks to the stamp taken before (`_tree_stamp`). Each
command of the phase holds one of the run's `-j N` job slots (`_SLOTS`), as each
item of a case pool does. Its rows are printed after the cases', a failing one
is also named when it fails, and the run is red; a run that ends early, by an
interrupt of a mere wait too (`_wait_or_end`), ends its commands (`_CANCEL`).
Its time is a lap of its own, `product (beside the cases)`. `--mutant
product_beside,product_beside_red` holds these rules, and that a smoke's phase is
never at work beside a case that runs alone: its commands are shared holders of
the gate which such a case takes alone. Its `product_parts_*` rows make scratch
products, one that uses another (`products.toml`, `[archive] include`), fetched
from a repository of the phase's own. Nothing reaches the network: every run
has a sawos cache of its own, a products cache beside it, and a git limited to
local transports (`_product_run`). The S3 and ESP32 smokes each run the same
phase, from their first lap, beside their builds and cases, for the template's
image of their board
(`hello-esp32s3`, `hello-esp32`): `test`, `flash`'s lines held to the board
image it wrote, a build at `rom` and one at another clock key (a product
image that states no clock key builds at `pll80` on both boards), and the
refusals of a key and a value it does not list. A smoke's phase runs after
its cases and rebuilds the builder in place, as a product does, and fails
unless it is the same binary. `--case product` runs a phase alone.

Implementers run targeted tests while implementing: the cases the change
affects, selected with `--case a,b` (comma-separated or repeated) and, for one
profile, `--arch NAME`:
```bash
SAWLANG_ROOT=/path/to/sawlang python3 tools/sos_runner.py \
    --case thread_basics,tier_word --arch riscv32
```
A `SAWLANG_ROOT` run skips the pin's version check, so it builds with whatever
compiler that checkout holds, which may not be the one the server's `fetch` run
uses.
The sawtracker server runs the suite, and a merge needs a green run. The
server rebases a patch onto current main before its run.
`.sawtracker/tests.json` runs `tools/gate.py` on every SO patch, which chooses
the run and makes it through `tools/suite_lock.sh`:
- **The short run**, `make sos-docs`, when documents alone differ from main. It
  runs the tests that read documents: the image builder's own tests and the
  case files' check, which hold `docs/formats.md` to its readers, and the
  check of the choice, since a patch runs its own `tools/gate.py`. It boots
  nothing. No test reads the other documents, `spec.md` and this file among
  them; the reviewer does.
- **The whole run**, `make sos-test sos-smoke-esp32s3 sos-smoke-esp32`, for
  anything else, for no difference and for one that cannot be read.

A document is a Markdown file at the tree's top or in `docs/`, or a `README.md`
or `ABI.md` beside code (`document` in `tools/gate.py`). One that is shipped,
copied or compared is none: `templates/`, `tests/product/`, the case files'
fixtures, the vendored trees and `.sawtracker/`. The files are those that
differ from the commit the patch left `main` at, so the tracker's own commits
on `main` are not among them. The log's first lines say which run it is, why,
and which files differ. **A new test that reads a document goes into `make
sos-docs` too** (`_check_documents`, and `READERS` in `tools/gatecheck.py`,
which names every program that reads one). `--mutant gate_choice` holds the
choice to scenes in repositories it makes (`tools/gatecheck.py`), with a script
broken in each rule as its red cases.

At night the server runs `main` by itself, when nobody holds the suite lock
(`periodic` in `.sawtracker/tests.json`, `tools/gate.py --night`), and boots
every case.

**A case that passed is not booted again.** The whole run of a patch builds
every image and boots the ones whose verdict is not known. `tools/verdicts.py`
keeps each verdict in `~/.cache/sawos-verdicts` under a key of all that has a
part in it: the files the emulator is given, by their bytes; the case's row;
the profile; the runner's own files that boot and judge, whole, and Python; the
emulator with every library it loads and all its firmware; the build of the
system and the processor's model. The row of such a case says `(passed before:
DATE, RUN)`, a mutant's that it was red, and the last line of the run how many
there were. A run also says how many cases it booted for which part that was
new.
- Only a pass is kept, and a mutant red for its stated reason, and only by a
  run that came to its end with its tools as they were at its start. A tool
  that changed fails the run by name, whether or not verdicts are kept.
- `SOS_VERDICTS` says what a run does: `gate` (a patch's, which `tools/gate.py`
  sets), `whole` (the run at night, which boots every case and keeps what
  passes) or `off`, which is every other run's: it boots every case and
  neither reads nor keeps a verdict. `SOS_VERDICTS=off tools/gate.py` is a
  whole run for one who doubts a verdict. A run narrowed with `--case`,
  `--test` or `--arch` is `off` too, unless `SOS_VERDICTS_DIR` names a store
  for it.
- No key can hold the host's load, the order the emulator's threads take turns
  in, the random words a guest is given or an input nobody thought of. Against
  those stand three things. A gate that finds the last run that booted every
  case more than two days old boots every one. In each gate some of the kept
  cases are booted all the same, others each time (`TURNS`), so that every one
  has its turn. And a case that fails with a key it had passed with is reported
  as that, loses its verdict and is booted in every run until it has passed
  `STEADY` of them.
- A file of the store that is cut short, changed, of another version or another
  case's is named in the summary and removed, and its case is booted.

What a case's boots or its judge read belongs in the key (`_verdict_parts`): a
new file, a variable of the environment, another module of the runner's
(`VERDICT_CODE`), and so does what the case reader keeps out of the row
(`timeout-red`, which the judge reads from a list of its own). The emulator and
the network peer are started with `EMULATOR_ENV` and nothing of the caller's
environment. Both runs that boot cases (the gate's and the boards') ask
`_passed_before` and note the result with `_note_verdict`. `_check_verdicts`
(`tools/verdictcheck.py`, `--mutant verdicts`) holds the store, the key and
those functions to their rules, and reads the two runs' text for their calls
of them, with a store, a key or a caller that breaks each as its red cases.

**The key of a build's inputs** (`tools/buildkey.py`) is made before a case is
built, in parts a run can name (`row`, `profile`, `packages`, `image`,
`kernel`, `tools`, `espressif`, `env`, `code`): every path in it is a path in
the tree, so two checkouts of one content have one key, and what cannot be told
(a path outside the tree, a package that is not there) is refused by name and
the case is built as it is. The store's second table (`Store.built`) maps the
key to the digest of the image the build made. A build whose key the table
has fails the run when its image is not the table's (an input the key does not
name), naming the case, both digests and what it is made of. The entry stays,
so such a case fails until its key changes: mend the key, or take the
directory `builds/` out of the store, or run with `SOS_VERDICTS=off`, which
asks neither table. The tools in it are the runner's and the ones `sawc` itself
runs for the target (`_sawc_programs`), whose clang may be another.

**A case whose build is known is not built.** Before any package or kernel is
built, `_decide_builds` asks `Store.skip` of each case that has a key: the table
knows its build, and the verdict of the image it has is kept (the case's
verdict key made of the table's digest, with the network peer's, which a run
builds first), or the case is not booted in this run and its entry says it was
built and its checks passed. Such a case is neither built nor linked: its row is
the kept one (`passed before: DATE, RUN`) or, for a case that is linked and not
booted, the count of "cases built and linked, not booted" with how many of them
were not built. Only the cases that are built go to the builds of the packages
and the kernels, and to `_check_reads`; the shipping kernel, `FROM_FILES`, the
freshness check and the tree's checks are made whatever the cases are. A case
is built all the same when its build is not known, when its key has changed,
when it is to boot and its verdict is not kept (new, unsteady, its turn), when
it is `ALWAYS_BUILT` or has no key, when the run is a `whole` or an `off` one,
and when it is the turn of its build (a second turn, `Store.build_again`, by
which each known build is made again once in `TURNS` runs, apart from the
verdicts' turn). A `whole` run builds every case and holds every image to the
table. A run that names cases skips as any, if it has a store of its own. The
run's last lines say how many cases with a key were not built, how many were
and for which part that was new or why they were made again, and how many
builds of known cases agreed with the table. `_check_reads`, the check after
a build, is for the cases that were built. What a case's checks on its linked
image read besides the image (`_check_kernel_fp_free`, the ESP32's disassembly
and IRAM checks, which read the objects of the profile's own native sources)
is the profile's, the tools' or the runner's, which the key holds.

Each process's build is also held to its
key by what it read (`buildstore.what_was_read`, written to the build store's
`reads.log`, `_check_reads`): a file of the tree, of the sawlang checkout or of
the pinned files that lies in no part of the key fails the run by its name; a
kernel has no such list, and its key is the whole of each directory it is made
of. The cases that are built whatever the table says are `ALWAYS_BUILT` and
`FROM_FILES`, each with a reason, and those whose own `mutate` changes what they
are made of (`_moves_inputs`: a manifest, a description, a linker script, a line
that brings in a file), since the key is read before the rows. Both runs that
build cases ask `_skipped`, then `_build_asked` before the build and `_built`
after it, and `_check_reads` at the end.
`_check_build_keys` (`tools/buildkeycheck.py`, `--mutant build_keys`) holds
the key, the table and those functions to their rules, with a key, a table or
a caller that breaks each as its red cases.

`sawtracker patch log PATCH` prints the run's transcript; the header's
`sawlang:` line names the resolution step that answered, and a run at the pin
reads `fetch`.

The acceptance oracle tradition: diff the console transcript, don't just read
"green".

The runner prints the totals. The flat profile excludes cases by name, with
the reason printed above the rows, because each one asserts a hardware denial
the tier disclaims; nothing is skipped silently. On that profile handles,
rights, quotas and lifetimes are checked identically on the syscall path, but
it disclaims protecting memory, the kernel's included, from a process. The
isolated profiles enforce both the syscall-path checks and memory protection.

`make sos-smoke-esp32c3` is the ESP32-C3 board smoke. It is not gating: the
C3 has no atomic instructions, which the runtime's locks need, and there is no
C3 board, so the smoke is kept for the day the C3 gets real support; how its
processes would get atomics then is not chosen. Nothing builds for it now:
the runtime takes std's `SpinLock`, which sawlang refuses on a target without
atomics, so the smoke stops at its first kernel compile. It needs the
Espressif toolchain (QEMU with the esp32c3 machine, esp-clang).

**Espressif's files.** The radio's archives, the mask ROM's linker scripts,
the headers the adapter tables follow and the units of ESP-IDF's WPA supplicant
the radio compiles, with the headers they read, are Espressif's and are not in
the tree; `espressif.pin` names
each (repository, commit, path, SHA-256) and `tools/espressif.py` puts them in
a directory, as `toolchain.py` does the toolchain. `SAWOS_ESPRESSIF_ROOT=/dir`
names a directory that holds each file at `NAME/PATH`; otherwise each file the
cache (`SAWOS_ESPRESSIF_CACHE`, by default `~/.cache/sawos-espressif/<idf
commit>/`) lacks is fetched by its commit over HTTPS. Every file is held to
its digest, and a mismatch is refused by file and both digests; a file that
cannot be fetched (no network, an empty cache) is refused by name and address,
never skipped. Each of those refusals has a runner case (`espressif_*`) that
builds its directories under its own scratch directory and serves or withholds
the files from a local port, so none reaches the network. The runner links
`.espressif` at the tree's root when a radio case runs, and only then, to a
second directory made from the pinned one that holds every pinned file with
the archives folded (`espressif.fold_archive`). The archives are GCC-built:
their `R_XTENSA_32` relocations keep the offset in the relocated word, GNU ld
adds it (`bfd/elf32-xtensa.c`, `elf_xtensa_relocate_section` moves it into the
addend first) and Espressif's `ld.lld` does not read it, so the fold moves each
word into its addend ahead of the link and nothing else changes: an archive
keeps its length, member offsets and symbol table. `espressif_fold` holds the
fold three ways, `espressif_fold_refused` each input it refuses and
`espressif_fold_mutant_*` a wrong fold the first must refuse.

**The radio link.** `radio_link` and `radio_link_r8` build
`drivers/svc-radio-esp32s3` through the image builder at scratch addresses (a
2 MiB slot, a 256 KiB region in SRAM or in the R8's PSRAM) and run
`tools/radiolink.py`'s checks, which print their report when they pass: no name
undefined (the link made again, and once without `--gc-sections`, with a floor
of names the libraries must supply), the ROM scripts by kind (exactly the
default six; plain assignments hold in the ELF; `PROVIDE`d names hold unless
the package lists them), every object windowed, the ELF's four sections with
the libraries' RAM-code, wlog strings and `.dram1` data inside them, the sizes,
the pin and the folded files the link reads, the table members ESP-IDF leaves
NULL staying NULL, and the in-place words: each `R_XTENSA_32` word of a kept
member, read off the pinned archives, holds the address GNU ld would put there
(the symbol, plus the addend, plus the word the object kept in place; a merged
string by the bytes it points at), and the log filter: every format in the
archives that prints a MAC address is withheld by the rule the radio runs
(`src/logfilter.h`, compiled for the host). Each check has a case that must
refuse one slip (`radio_link_mutant_*`, over `tests/radio-link/`). The cases
boot nothing and need the pin's files, so a run without them fails by name.

**The supplicant's tests.** `tests/radio-supp` runs ESP-IDF's supplicant units,
compiled from the pinned files as the radio compiles them, against the
standards' known-answer vectors, and the radio's OS port over the adapter:
`radio_supp` boots on riscv32 in the gate and `radio_supp_windowed` windowed in
the ESP32-S3 smoke, and each `radio_supp_mutant_*` corrupts one byte of one
group's expected answer and requires that group to fail. A case with
`needs_espressif` links `.espressif` before it builds, so the gate needs the
pin's files, from `SAWOS_ESPRESSIF_ROOT`, the cache or the fetch, as the radio
cases do.

`make sos-smoke-esp32s3` is the ESP32-S3 board smoke. It is gating: the server
runs it after `sos-test`, it needs the Espressif toolchain
on the gate's machine (QEMU with the esp32s3 machine, esp-clang and its
`ld.lld`), and it is not part of `sos-test`. Its cases are the gate's harness
kernels on hand-assembled payloads from `tests/xtensa/`, and gate cases with
real processes, whose packages carry a `[sos.xtensa-esp-unknown-elf]` section.
It boots every case that exists for the part alone (clock, PSRAM, flash and
keys, the console UART, GPIO, PWM, windowed and floating-point state, the
second core's stop and guards) and the
gate's cases that `smoke.toml` names, and on the R8 board the PSRAM family and
the ones it names there; the rest are built, linked and checked and not booted.
`--case` narrows it as it does the gate. A case's `stdin` is typed at UART0 as
the gate's typist types at its boards (`_boot_esp32s3`), and `stdin_after`
holds the typing until the console has printed that text. A case's
`dialogue = [{"after": A, "type": T}, ...]` (gate and ESP32-S3 alike, in place
of `stdin`, never with it) types each `T` once the console has printed its
`A`, matched past the previous step's, control bytes included; a run that ends
before a step's text appeared, or a step typed to a guest that has gone, fails
naming the step (`dialogue_unmet`) and not by the harness's timeout; a step
typed to a guest that has gone leaves the transcript judged as well, so a
mutant is red by its own line however fast the host types.

`make sos-smoke-esp32` is the plain ESP32's smoke, `_xtensa_smoke` with
`--board esp32` (the S3's machinery with the ESP32's profile and its own
cases), under the emulator's `esp32` machine and with the same toolchain.
It is gating: the server runs it after the S3's smoke. It is not part of
`sos-test`. Its images are esptool images, which the image
builder writes, and its kernel and every process image are held to the core's
instruction set by disassembly (no `ee.*` or DFP-assist register), each check
with a fixture that goes red (`isa_mutant_*`); the PLL switch's object is held
to IRAM code likewise, the linked image included (`clock_iram_*`), and each
stop of the switch is made by a harness key (`clock_stop_*`). An image that
states no `clock` key builds at `pll80`, so a kernel that calls `clock_init`
(the shipping kernel among them) prints the switch's line before the banner and
seeds through the entropy window; the cases about the crystal state `clock =
"rom"` (`flash_clock`, `entropy_probe`, `random_unseeded_rom`). It has
a case through each hardware path the board has (the gate's, as the S3's
are),
every harness kernel and loader refusal of the S3's that is not about its
clock, PSRAM or flash switch, and the board's own: `mmu_map` (both MMU tables,
read back), `esptool_refused` (the builder's refusals of an esptool image, on
the shipping kernel), `iram_full` (`hot = all` held to IRAM), `timer_far` and
`timer_behind` (the comparator's two recoveries), the PLL clock keys
(`boot_pll160` and `boot_pll240`, whose line before the banner shows each
switch, `boot` being the default key `pll80`'s, and `timer_tick_pll*` and
`timer_far_pll*`, the timer at each key's ratio of CCOUNT to TIMG0's counter,
4, 8 and 12, which no other case exercises), and the board stages' probes,
`bus_probe`, `cache_probe`, `flash_clock` and `console_burst`, which run to
their halt line here with their numbers printed and not asserted. `timer_rates` and `timer_rates_pll*`, the
stage that prints the ratio itself, are built for a board only.
`--board esp32 --emit-flash CASE --out PATH` builds a case's board image, the
file the ROM reads from flash 0x1000 (its first byte is the esptool header's
0xE9), and prints the `esptool` line that writes it there; the README's
"First run on a board" is the stages.

Each suite times itself with `time.monotonic()` and asserts nothing from it.
A `time: ...` line prints as each phase ends; a case is timed in the worker
that runs it, its boot (the emulator) apart from its build (the link and the
checks), and tagged with its kind (booted, net, alone, kept, link-only,
refusal, check, board-only). After the totals the runner prints a short summary
(phase walls, per-kind sums, the slowest cases, the case phase's parallel
efficiency) and writes every phase and case to `.build/timing/SUITE.json`
(`sos-test`, `smoke-esp32s3`, `smoke-esp32`). `tools/suite_lock.sh` prints
how long it waited for the lock and gives it to the run as
`SOS_LOCK_WAITED_S`, which the summary and the file carry.

The summary also profiles the builds: every command a build runs (`_command`
in `_run` and the builder's runner) is recorded with its kind, label, seconds
and the case that ran it, and the table gives each kind's count, seconds and
longest, the commands run again with identical inputs, the package builds
that were one build under two roles, the dearest commands, the time each pool
item waited for a job slot, the tree copies of package-row mutants and what the
build store answered (`taken` from an earlier build of the run, or made by
Blade: `linked` from an object Blade had or `compiled`, each counted apart
`for a mutant`); the
file's `commands` object carries the same. A phase's lap also records the CPU
its children used, and the summary prints it as busy cores beside the units'
sum. A package's roles whose placement, plan and input files are identical
share one build (`_build_or_share`): the later role takes the first's image,
the first sharing of each group is built again under a name of its own and
held to be byte for byte the copy, and roles whose cases observe the build
(an input from the environment, `input_env`, `sawc_cache`, `secrets`,
`expect_builder_says`, and `startup_frame` and `fault_pc_in`, which read the
role's own ELF) are never shared. `_check_build_sharing` holds the
key's rules, a case for each input that must change it.

The runner is parallel by default: one job per performance core, detected.
`SOS_JOBS` overrides the detection and `-j N` overrides both; the count is
printed only in the time summary. The report is printed in case order
(definition order, or the order `--case` names them) whatever the completion
order, so a parallel transcript reads the same as a serial one.
The ESP32-S3 smoke runs the same way: its package builds, kernel compiles and
cases (link, boot, judge) go `-j N` at a time, each case on files named by the
case, and `-j 1` is its serial run. The cases built at the 160 and 240 MHz
clock keys or at a console key other than `rom` (`_s3_runs_alone`) are built
beside the others and each booted alone, with no other case linking or booting,
since a boot that shares its cores misses the run's deadline (`_Place`); no
build, nor a command of the smoke's product phase (shared holders of the same
gate), is at work beside one. The kernels of every set of build keys are
compiled in one pool (`_build_kernel_sets`), and the cases are started in an
order that is a function of the cases alone (`_start_order`): the ones that
hang for their timeout first, the rest as listed, the ones that run alone last,
so that they find the other work done; the report stays in the list's order.
`-j 1` is the serial harness, kept reachable for exactly that comparison.
`--mutant smoke_order,smoke_order_red` holds the order and the pool.

**No case asserts a value that depends on host time (user ruling).** The
emulators' clocks follow host time, so a loaded host stretches every duration
and can delay an interrupt's delivery while the guest's clock runs on. A
time-based case asserts that some time passed, never how much:
- never an exact or upper-bounded duration, and never an exact count of
  something that accrues with time (a periodic Timer's fires, ticks,
  interrupts);
- a one-sided bound is the right shape (at least the delay elapsed, at least
  one fire arrived), but only if a stalled host can move the value in the
  passing direction alone. Work out the direction for each: a stall raises an
  elapsed time and lowers the number of interrupts delivered in a given
  stretch of guest time, so "a spin of several periods saw several fires" is
  not a safe bound and "the kernel took two interrupts, so two fires are
  pending" is;
- a property that needs an event to have happened is made true by
  construction: the program waits on an observable that says it happened
  (a count the kernel keeps, the other thread's progress) and not on the
  clock. That a wait finished at all is the harness timeout's job;
- a timing-dependent value may be printed for a reader and left out of the
  expected text. These do:
  `thread_preempt`'s `SOS: timer tick` lines and its `interrupts=` count;
  `timer_interval`'s `fires=` counters on the first two waits;
  `preempt_tick`'s `ticks taken=` count (the case asserts that the first tick
  was taken at a preemption point, and a delayed look at the counter can find
  more than one); and `process_stats`' `interrupts=` count (the column is
  printed and never asserted, because a tick lands where the host puts it).
  `timer_masked_in_kernel`'s `ticks taken=0` is asserted: interrupts are
  masked in the kernel, so no length of section can raise it.

A wake preempts the running thread only when the woken thread's level is
above it; at one level a wake never preempts (only a tick, a yield, a block
and a thread's exit request a reschedule). A wait answers at once for a Timer
whose expiry has passed, so parking a launcher on a Timer orders nothing under
a stalled host: the Timer can be expired at the wait, and the launcher never
parks. An ordering a case needs is made true by waiting on what the other side
does: attach the child's `Process` to the Waiter and wait for its death, wait
on an Event or a message it sends, or yield on an image with no tick.
**Across cores the rule is the same, and the clock orders nothing at all:** an
ordering between two cores waits on what the other core's side does (a word in
memory both share, an Event, a message, a death, a count the kernel keeps),
never on time, and a thread that spins does so with the tick off, so on one
core a case that needs both cores to progress times out rather than passes. A
property only a stall could hide (that one core parked while the other still
ran) may rest on a spin long enough to make it likely, so long as a stalled
host can only make the case pass without testing it, never fail. There is
one ready list per level, and every process is at one level unless its map
says otherwise (every case's is, but the priority cases'). At one level a
yield returns once every thread that was runnable at the yield has run until
it blocked, yielded or exited; a thread woken in those turns runs after the
yielder, and one that yields hands back early. A thread at a lower level does
not run while one above it is ready, so a yield never reaches it. The Timer
stays in a case that is about the Timer.
`thread_preempt` asserts `AB`, `BA`, `AB` as ordered adjacent pairs, which is
"the processor crossed between the two threads at least three times, whoever
went first". Each worker spins until the other has printed, so the crossings
are forced and no number of ticks changes them. The pairs are matched against
the letters-only projection of the console (the kernel's own `SOS: ` lines
stripped, since they land inside the workers' byte stream) and with
overlapping matches (three crossings can be consecutive): `strip_kernel_lines`
and `overlapping_matches` on that case, both documented at the site. None of
the printed-only values appears in the transcript at all on a passing run:
the report prints case rows, image sizes and totals, so a console line only
reaches the screen when a case goes red. Anything moving in a transcript diff
is a real finding.

## The suite lock (machine-wide, sawos's own)
QEMU-suite invocations serialize through a mkdir lock at
`/private/tmp/claude-<uid>/sawos-suite-lock` (uid = `id -u`) — a different
path from sawlang's `saw-suite-lock`, so the two repos' gates never queue
on each other. Same protocol as sawlang's: acquire + gate + release in
foreground steps, never background the wait or the gate, clear only
verified-dead. `tools/suite_lock.sh COMMAND...` takes the lock, runs the
command and releases it, unless its `owner` is by then another's. It clears the
lock only when no process has the pid its `owner` file names; an owner it may
not signal, as a sandboxed shell may not the server's, is alive. A lock with no
`owner` is waited on, and a person clears it once it is verified dead.
`tools/suite_lock.sh free` answers whether nobody holds it, which the server
asks before its run at night, and `release-if --run` gives back the lock of a
server's run that was KILLed, once its processes are gone, and no other's. The
run's name and its owner's pid are in a file beside the lock's directory, which
holds `owner` alone: every copy of the script on the machine, older ones too,
clears a dead owner's lock by removing that file and then the directory.
`_check_suite_lock` holds these rules on a lock of its own (`--lock DIR`), with
a script broken in each of several ways as its red cases (`--mutant
suite_lock`).
The server's run goes through it, the short one too (`tools/gate.py`), so a
local run and the server's queue on one lock.

## Workflow
- Each unit is a sawtracker issue that says what to change and how: the
  design it follows, what it builds on, its cases and red cases. It holds no
  instructions to an agent (user ruling); the lead's dispatch gives those and
  points the implementer at the issue, which it reads from
  `.sawtracker/issues/`.
- Implementers are subagents: Sonnet by default, Opus for units whose judgment
  warrants it (spec and API contracts). By default at most 2 run at once,
  whatever the model, unless the owner sets another number for a stretch of
  work (user ruling). An implementer never spawns subagents or forks, and
  never disables the sandbox.
- An implementer who finds an issue wrong or incomplete stops and returns a
  `CLARIFICATION REQUEST:` to the lead rather than guessing.
- The lead reviews the diff and uploads it (`sawtracker patch add`). Before it
  goes up, each new line that carries a rule has been taken out once and a test
  seen to go red, and every case that was there already and whose expected lines
  the diff changes has been run. The message says what was not tried and where a
  mistake would cost most.
- The reviewer (`claude-air-reviewer`) reviews, approves and merges. A patch
  that departs from an approved design needs the owner's own ruling on it; what
  an agent quotes of them is a reason to ask and no more.
- A decision of the owner stands on its issue: the sentence that decides, with
  where it was said, and nothing else that was said around it, since the
  repository is public.
- **A file format that a product writes does not change overnight** (images,
  parts, processes, a product's own files). The old form is read for one move of
  `sawos.pin` more, with a warning that says what to write in its place.
- sawos asks sawlang for a release only when a unit needs what is on its main,
  and moves its pin then. On a candidate that sawlang names, the whole gate is
  run and the result said on the issue that names it.

## Writing Saw here
Load the **saw-lang skill** before writing or reviewing any .saw file.
**Idiom (user ruling): the bind-or-bail shape on a Result is
an inline `let x = try f() catch { …; return }`** — the implicit
`error` is in scope, a diverging catch satisfies any type — never a
`match` whose Err arm just prints and exits. `match` stays for arms
doing genuinely different work and for negative tests asserting a
specific error value. Freestanding printing stays `{}` format args.
The statement-position form (`try f() catch {…}` on Result<Void, E>)
is legal — use the guard shape at every position. **The fold shape is
ruled in too (user ruling): a `match` whose Err arm just supplies a
fallback value (`case Err(_) -> v`) is `try f() catch { v }`** —
bind-or-default joins bind-or-bail. The `match` sites that stay are
real-work arms, negative tests, and success predicates
(`case Ok(_) -> true`, a shape try/catch cannot express since the catch
yields the payload's replacement, not a second value for the Ok path).
**Optional discipline (user ruling): an Optional in an API signature
is an antipattern unless the absence is a real domain value. A
transient condition ("not yet", "try again") rides the error channel
— error + retry — never `Ok(None)`/`Ok(false)`:** making every
common-path caller unwrap an Optional for a case that rarely happens
is the wrong trade. The saw-lang skill lives in a sawlang checkout at
`.claude/skills/saw-lang`; install it as a user-level symlink
(`~/.claude/skills/saw-lang -> <sawlang checkout>/.claude/skills/saw-lang`)
so there is one canonical copy and no drift, or copy the skill in.

## Comments and docs
Comments and docs say how the code works. No design, unit or issue
references, no history narration, and no volatile facts (test counts, sizes,
counts of sites or callers, timings, snapshots of current state): name the
constant, or say where the current value is printed. Explain why only when
it's interesting or prevents a real mistake. Prose wraps at 80 columns.

## Tracker and design records
Work is tracked in sawtracker, project `SO`, through `~/bin/sawtracker` with
`SAWTRACKER_TOKEN` set. The token lives in the git-ignored
`.claude/sawtracker.token`; never print it or commit it. A unit's issue
description says what to change and how, epics group units, and longer
design documents are sawtracker docs (`sawtracker doc`, readable in the tree
at `.sawtracker/docs/`). sawlang's archive is still cited as
`sawlang#NNN`.
An issue or a design cites only what every machine has: a tracker doc
(`SO:slug`), an issue, a commit or a path in the tree, never a private local
file such as a scratch directory or a git-ignored working file (user ruling).

`.sawtracker/` is sawtracker's own store: issues, events, docs and the
project description (`project.md`). Read it freely, but never edit it by hand;
changes go through the `sawtracker` CLI. The exception is server configuration
such as `.sawtracker/tests.json`, which lands as an ordinary patch (user
ruling).

The legacy `designs/` records are in git history.
`git log --diff-filter=D --oneline -- designs` names the commit that deleted
them; read them at its parent (`git show <commit>^:designs/todo.md`, or
`git ls-tree -r --name-only <commit>^ -- designs` for the list).

## Conduct
Same doctrine as sawlang (its CLAUDE.md is the fuller statement): never
hide errors; APIs do the expected thing; no attribution trailers in
commits; changes land as sawtracker patches (see Workflow).
