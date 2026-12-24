# M6: a POSIX-lite userspace on arm64 (toybox and a real shell)

Design for the owner's review. Nothing here is built; nothing in the tree was
changed. The owner has ruled on every question; Section 8 records the
rulings.

This design adopts the owner's namespace architecture: a root namespace
server, `namespaced`, into which namespace servers (imagefs, tmpfs, devfs,
later others) are mounted, with opens forwarded down the chain with the
mounted prefix stripped, and servers that host mounts of their own (ttyd on
devfs).

Three of the owner's rulings shape it throughout:

- **No `vfork` and no `fork` in M6.** `posix_spawn` is one exchange with
  `procd`, `vfork` and `clone` answer `ENOSYS`, and toybox, still built for
  no-MMU, carries a small patch that turns its vfork-then-exec sites into
  `posix_spawn` calls (Sections 3.6 and 6.4).
- **Interval timers** (`alarm`, `setitimer`) live on the signal thread
  (Section 3.8).
- **Message areas** (SO:msg-areas, SO-265, built by SO-269 to SO-274) carry
  paths and file data. A request lends at most two areas, each `Read` or
  `Write` and each at most 4 KiB, and a longer one is refused at the send. A
  client whose lent memory is bad, at the send or when a server's copy finds
  it, is ended; the server's op answers `NoArea` (Sections 3.3 to 3.6).

And two of the owner's requirements: **the backend's core must be reusable
by a native libc** that replaces musl a family at a time, so the core is
shaped by POSIX operations and every front end only converts (Sections 3.1
and 6.2); and **tests in four layers, each as deep as the code is ours**,
with the guest suites run many to a boot by a single-boot runner (Sections
6.7 and 6.8).

> **Review findings accepted by the lead, carried into the unit briefs.**
> Each is placed with the server it belongs to:
> 1. **The execute bit is enforced by the file's server, not the parent
>    (t1).** imagefs and tmpfs refuse `Image` for a file without an execute
>    bit, or through a description not opened `O_EXEC`; the spawning parent
>    asks for the image and passes it to `procd`, and both rely on that.
>    Case: `Image` through an `O_RDONLY` description of a mode-644 tmpfs
>    file is `EACCES`, asked by a raw client, since the backend always
>    opens `O_EXEC`. (Section 3.3, units U7, U8 and U12.)
> 2. **The image cache is keyed by a write generation (t2).** tmpfs keeps a
>    per-vnode write generation, bumped on every `Write` and `Truncate`,
>    which no client can set, and drops a cached `Memory` when it moves.
>    imagefs's files never change, so its cache is keyed by file alone.
>    Case: write a program to `/tmp`, spawn it, rewrite it, restore the
>    mtime with `utimens`, spawn again; the new code runs. (Section 3.3,
>    units U7 and U8.)
> 3. **Signal exits cannot collide with `_exit` (t3).** The backend's
>    `_exit` and `exit` mask the code with `0xff` before `ProcessOp.Exit`,
>    so only the signal thread produces codes of 256 and up. Case:
>    `_exit(258)` reports exited 2. (Sections 3.6 and 3.8, unit U16.)
> 4. **`procd` is part of the POSIX trusted base (t4)** (Section 6.5). No pid
>    is reserved before a spawn, so no reservation can outlive a request:
>    `procd` gives a pid only to a process it has created. What remains is the
>    half-built spawn between `SpawnBegin` and `SpawnGo`, at most one per
>    `procproto` connection, released with every handle and the record it
>    holds if the parent dies, misuses the sequence or breaks the memory it
>    lent, with cases. (Section 3.6, units U11 and U12.)
> 5. **The signal state the signal thread reads is atomic (t5).** One atomic
>    word per signal for its disposition kind, one atomic blocked set,
>    release stores in `sigaction` and `sigprocmask`, acquire loads in the
>    signal thread, and an atomic pending set re-checked after the mask
>    store. Case: a two-core toggle-under-kill-storm case with a racy
>    mutant that must fail. (Section 3.8, unit U16.)
> 6. **`Cover` rides a host-only channel (t6).** `Cover` is the answer to a
>    `Covers` request the mounted server holds open on its own mount handle,
>    never an op on a namespace connection, so a process holding a namespace
>    connection directly (per-process namespaces later) can't cover names.
>    Hosted `nscore` tests: `Covers` on a namespace connection is refused, and
>    a covered name's `Lookup` answers `EXDEV`; a mutant accepting `Covers`
>    from any connection must fail them. (Section 3.3, unit U4.)
> 7. **Servers accept only canonical paths (t7).** `nscore` refuses any path
>    with a `.`, `..` or empty component, or a trailing `/`, with `EINVAL`,
>    so no server depends on the backend's lexical resolution and none can be
>    walked above its root. Hosted `nscore` tests for each refused shape at a
>    server's root and under a mount point, with a mutant that lets `..`
>    through. (Section 3.3, unit U4.)
> 8. **A mount that never comes answers `ENXIO` (t9).** Before `Mount`, the
>    host also watches the mount handle's peer-gone level; if the would-be
>    mounter dies or exits without mounting, every lookup held under that
>    point answers `ENXIO` instead of hanging. Case: the boot plan gives a
>    mount handle to a process that exits without mounting, and a lookup
>    under the point answers `ENXIO`. (Section 3.3, units U4 and U6.)
> 9. **The executable is found after the file actions (t10).** The fd and
>    cwd plan comes first, and a relative path or `PATH` entry is resolved
>    against the plan's cwd, as musl's child resolves it after the actions.
>    Case: `addchdir_np("/bin")` then `./ls` runs `/bin/ls`. (Section 3.6,
>    unit U16.)
> 10. **The plan is built once per call (t11).** Every `PATH` candidate
>    reuses it; only the executable changes. Case: an
>    `addopen(O_CREAT|O_EXCL)` with a mode-644 copy first on `PATH` succeeds
>    with the next entry. (Section 3.6, unit U16.)
> 11. **argv and envp have a stated bound (t12).** The backend accepts
>    exactly musl's `_SC_ARG_MAX`, counted as toybox counts, and answers
>    `E2BIG` past it; `procd` holds a raw client to the same bound. Case in
>    `posix_spawn_fail`. (Section 3.6, units U11 and U16.)
> 12. **No server keeps a per-client window (t13).** Bulk data rides message
>    areas, which need no setup and no grant row on either side. (Section
>    3.4.)
> 13. **A disarm or re-arm keeps a due `SIGALRM` (t14).** The kernel's
>    Timer `Arm` and `Disarm` answer the fire count they clear (K5), so each
>    fire has one owner under the kernel lock: the main thread raises
>    `SIGALRM` for the fires its re-arm or disarm cleared, the signal thread
>    for those its wait returned. Cases: `posix_alarm_race` and its two-core
>    variant. (Section 3.8, units U1 and U16.)
> 14. **The signal pipe is scanned before the Timer (t15).** The Timer is
>    attached first and the pipe last; a wait delivers the first ready
>    attachment and `Add` prepends. Case: a 1 µs interval, then `kill
>    -TERM` ends the process. (Section 3.8, unit U16.)
> 15. **`procd` ends the old image at an exec (t16).** At a successful exec
>    `SpawnGo`, `procd` kills the caller's kernel process and stops serving
>    its connection; that death never triggers pid 1's rule. Cases in
>    `procd_*`. (Section 3.6, units U11 and U12.)
> 16. **Pending signals and `it_interval` cross exec (t17).** The exec carries
>    them, and `procd` holds signals for the pid from the exec's
>    `SpawnBegin` until the new image starts. Case in `posix_signals`.
>    (Sections 3.6 and 3.8, units U12 and U16.)
> 17. **The spawn record has one layout, owned by `procproto` (i1).** A
>    header of `procd`'s part (a version word, the pids, the umask, the
>    signal sets, the timer, the clock offset) followed by the spawn block
>    byte for byte, with a writer `procd` and the test spawner use and a
>    reader that allocates nothing, which the child's start-up uses; and one
>    table of the tags each handle is given under. (Section 3.6, units U12,
>    U14a and U14b.)
> 18. **Before `procd` exists, a test spawner launches POSIX programs
>    (i2).** A test root, `posix/tests/spawner`, does for one program what
>    `procd` does: it writes a spawn record with `procproto`'s writer, gives
>    the handles under the record's tags, starts the program and reads its
>    death. Its fds 1 and 2 are connections the spawner serves itself, a sink
>    that answers `nsproto`'s `Write` and prints each line; the backend
>    writes to them through the `nsproto` client every fd uses (Section
>    3.2). U14c builds that client's write path; U15 adds the regular file's
>    transfer and every other operation. (Sections 3.6 and 6.6, units U14b
>    and U14c.)
> 19. **Each of `posix_core`'s handler points is held by the unit that
>    builds it (i3).** A handler at an operation's return needs only the
>    signal state and `finish`'s handler step (U14g); one at `EINTR` and
>    before an `SA_RESTART` resume needs a blocked call that a signal wakes:
>    the signal thread, its Waiter and the wakeable calls (U16). `posix_core`
>    holds the first with `posix_core_mutant_finish`, and `posix_core_procs`
>    the second with `posix_core_procs_mutant_woken`. (Sections 3.1 and 6.6,
>    units U14g and U16.)
> 20. **The backend's base is seven units (i4).** The record (U14a), the
>    start-up (U14b), the first write (U14c), the C side's layouts and fixed
>    answers (U14d), memory (U14e), `posix_split` (U14f), and the signal
>    state with `finish`'s handlers (U14g), each one patch with its own cases
>    and red cases. (Section 7.)

Versions this design was checked against (fetched outside the tree, to read
and to probe-build):

| what | version | SHA-256 of the release tarball |
|---|---|---|
| musl | 1.2.6 (latest release) | `d585fd3b613c66151fc3249e8ed44f77020cb5e6c1e635a616d3f9f82460512a` |
| toybox | 0.8.15 (2026-10-06, latest) | `44e2bab43dfe2c171743297631ce558c6d9ed38b87a66fd751cef617574b375e` |

## 0. Summary

A POSIX program on SOS is one ordinary process image: the program (toybox),
musl, and a Saw backend underneath musl, linked statically at
`hal.USER_IMAGE_BASE` and stored as an sosimg in a read-only image archive.
POSIX lives in that backend and in userspace servers. No new kernel call is
needed; the kernel changes are raised limits on arm64.

- **The musl boundary is musl's own syscall layer.** musl reaches the kernel
  through six arm64 files that hold an `svc` (Section 2). The vendored musl
  replaces five of them, plus `posix_spawn.c`, with glue that calls one
  exported Saw function, `__sos_syscall(n, a..f)`, which decodes Linux syscall
  numbers; the sixth, `vfork.s`, gives way to musl's own generic `vfork.c`,
  which reaches `clone` through that glue and answers `ENOSYS`. The backend
  behind it is a typed Saw POSIX core, one function per POSIX operation and
  every piece of POSIX-visible state (fd table, cwd, signals), with front
  ends that only convert: the Linux-ABI decoder, which only musl uses, and
  later native Saw exports, each of which displaces musl's object for that
  function at the link while sharing the core's state (Sections 3.1 and
  6.2). A
  probe build of toybox 0.8.15 (sh plus 55 commands) against musl 1.2.6
  reaches **80 distinct syscall numbers**. M6 implements about 55 of them and
  gives the rest designed refusals that musl and toybox already fall back
  from.
- **The namespace is a chain of mounts.** Every POSIX process holds a
  connection to `namespaced`, the root namespace server, which holds nothing
  but mounts: imagefs (the read-only archive) at `/`, tmpfs at `/tmp`, devfs
  at `/dev`. Every namespace server speaks one protocol, `nsproto`, and may
  host mounts of its own: ttyd is mounted on devfs. An open walks the chain
  by longest mounted prefix, each hop stripping its prefix and **forwarding
  the client's reply obligation**, so the last server answers the client
  directly with a connection of its own. Only lookups walk the chain; reads,
  writes and closes go straight to the server that holds the file.
- **An open file is a kernel pipe connection.** Every open file description
  is its own connection to the server that holds it. An fd is a handle;
  inheritance is `give`; sharing an offset across processes is sharing a
  connection; `close` is releasing a handle, and the server learns the last
  close from the peer-gone level. Small data rides the 128-byte message body;
  paths and bulk data ride **message areas** (SO-265): a request lends up to
  two ranges of the client's own buffer, each at most 4 KiB, and the server
  has the kernel copy to or from them through the request's obligation. A
  pointer the process does not own ends the process, which its parent reads
  as `SIGSEGV`; M6 has no `EFAULT`.
- **Mounting is a capability.** A mount handle is a connection to a host
  server bound to one mount point. The boot plan makes M6's mounts and hands
  ttyd its handle on devfs; no server can mount where it holds no handle.
- **Pipes are not paths**, so they leave the namespace: a small pipe service,
  `piped`, serves POSIX pipes through the same file ops.
- **`procd`** is the process server: POSIX pids, `posix_spawn`, exec,
  `waitpid`, `kill`, signal routing, and which process may spawn. It holds
  the spawner's System rights, `ProcessCreate` and `Mint` among them,
  delegated by root. **`ttyd`** is the terminal: a line discipline over the
  existing UART driver, minimal termios, Ctrl-C.
- **No fork and no vfork.** `posix_spawn` is one exchange with `procd`: the
  backend turns the file actions and attributes into the child's initial fd
  set and state and sends them with the executable, the argument block 8 KiB
  a message; nothing returns twice and no pid exists before the process
  does. `fork`, `vfork` and `clone` answer
  `ENOSYS`. toybox is built for no-MMU (`TOYBOX_FORCE_NOMMU`), whose every
  child is vfork-then-exec, and carries a small patch, kept in its package,
  that makes those sites `posix_spawn` calls computed in the parent
  (Section 6.4).
- **Signals** go through `procd` to a per-process signal pipe, drained by a
  small floor-only signal thread in the backend, which reads the signal
  state through atomics. Default actions end the process at once; caught
  signals run at syscall boundaries, and a blocked call is interrupted
  through the kernel's existing wakeable parks (`THREAD_WAKE_OP`), which
  gives `EINTR` with no new kernel op. `SIGKILL` is `ProcessOp.Kill`. The
  same thread delivers `alarm` and `setitimer` (`ITIMER_REAL`) from a Timer
  on its Waiter.
- **Kernel changes**: one kernel addition, message areas, which M6 depends
  on, SO-265 designs and SO-269 to SO-271 build; a Timer's `Arm` and
  `Disarm` answering the fire count they clear (K5); `SCTLR_EL1.DZE` set
  explicitly, for musl's `memset` (K6); and policy numbers on
  arm64: a 64 MiB user window instead of 4 MiB, 64 process bodies instead of
  16, 64 grant rows per process instead of 16, a larger kernel region and
  board RAM, and longer handle tables (Section 5). The message body stays
  128 bytes.
- **Build.** musl and toybox are vendored Blade packages compiled by the
  clang `sawc tools` names, with the generated headers committed. Two gaps
  are SL requests, both ruled: aarch64's `long double` needs 24 binary128
  and complex-multiply helpers that neither musl nor sawc's std provides
  (Section 6.3), and musl must be linked as an archive, which Blade does not
  yet make of compiled C (SL-1286; Section 6.2).
- **Tests in four layers** (Section 6.7): the Saw core as thoroughly as
  possible, mostly hosted; the Linux decoder for every syscall number and
  every struct layout; musl tested at its seam with the backend by C
  programs against the POSIX API, plus a subset of musl's libc-test; and
  toybox's own tests as the acceptance. The last two run in one boot per
  shard through a single-boot runner (Section 6.8), at home on the
  `arm64-hvf` profile.
- **Twenty-seven units**, in dependency order, four of them parallel from the
  start (Section 7). The first transcript is a shell session on the arm64
  QEMU board: prompt, `ls /bin`, `echo hi | cat`, a file written to `/tmp`
  and read back, a pipeline, exit statuses and Ctrl-C (Section 6.6).

## 1. The shape of the system

```text
                       QEMU arm64 virt (tier 1, Isolated)
  +--------------------------------------------------------------------+
  | kernel (unchanged surface; raised limits)                          |
  +--------------------------------------------------------------------+
     root (stock root, plan)  launches the servers below, wires the
       |                      mounts, supervises
       +-- svc-uart-pl011    UART driver, the image's console (exists)
       +-- namespaced        the root namespace: mounts only
       +-- imagefs           the read-only image archive   mounted at /
       +-- tmpfs             files in RAM                  mounted at /tmp
       +-- devfs             null, zero, urandom, aliases  mounted at /dev
       +-- ttyd              terminals                     mounted on devfs
       +-- piped             POSIX pipes                   (no path)
       +-- procd             POSIX processes; holds ProcessCreate
             |
             +-- /bin/sh (toybox, pid 1)       POSIX processes, spawned
                   +-- /bin/ls, /bin/cat ...   from the archive by procd

  every POSIX process = toybox (C) + musl (C) + sosposix (Saw backend)
```

The namespace as M6 boots it:

```text
  namespaced           /       -> imagefs
                       /tmp    -> tmpfs      (covers imagefs's empty /tmp)
                       /dev    -> devfs      (covers imagefs's empty /dev)
  devfs                /term   -> ttyd       (covers devfs's empty /term)
                       /console, /tty        aliases forwarded to ttyd's /0
```

Who talks to whom:

| client | server | over |
|---|---|---|
| a POSIX process | namespaced | its namespace connection: every path lookup |
| a POSIX process | imagefs, tmpfs, devfs, ttyd | one connection per open file description, made by the server that holds the file |
| a POSIX process | piped | a shared connection for `pipe2`, then one connection per pipe end |
| a POSIX process | procd | its own `procproto` connection, made at its spawn |
| procd | a POSIX process | the process's signal pipe (procd posts, the process serves) |
| procd | namespaced, imagefs, tmpfs | a lookup of each first program and its `Image`; never a server a client chose |
| namespaced | imagefs, tmpfs, devfs | each mounted server's namespace connection, for forwarded lookups |
| devfs | ttyd | ttyd's namespace connection, mounted at `/term` |
| a mounted server | its host | its mount handle, a connection to the host bound to its mount point |
| ttyd | procd | signal requests (Ctrl-C) |
| ttyd | UART driver | `uartproto`, as every console client does today |

The servers are ordinary Saw processes built the house way: hosted cores with
fake transports and hosted tests (`netserve`, `uartcore`), and processes
around them (`svc-net`, `svc-uart-*`). Every namespace server is built on one
shared hosted library, `nscore` (Section 3.3). They are arch-free, so their
Saw-client cases run on all three gate profiles. Only the POSIX userland
(musl, the backend and toybox) is arm64-only in M6.

## 2. The musl boundary

### 2.1 The two shapes

**(a) Below musl's syscall layer.** musl's every kernel entry is
`__syscall0..6` (static inlines in `arch/aarch64/syscall_arch.h`) plus a
handful of assembly files. Replace those, keep the rest of musl as released,
and implement the Linux syscalls in the backend.

**(b) Above musl's POSIX functions.** Replace `open`, `read`, `stat`,
`posix_spawn` and the rest at the function level.

**The design is (a), with a few overlay files and one upstream substitution**
(ruled, question 1). The deciding facts:

- musl's syscall surface is small and documented by the kernel ABI; its
  function surface is large and full of internal coupling. `stdio` reaches
  the kernel only through `readv`, `writev`, `lseek`, `ioctl` and `close`;
  `opendir`/`readdir` only through `openat` and `getdents64`; `mallocng`
  only through `brk`, `mmap`, `munmap` and `mremap`. Under (a) all of that
  musl code, the bulk of what toybox calls, runs unmodified. Under (b) each
  of those families must be reimplemented, and their bugs are ours.
- The functions that cannot work at the syscall level are few and are all
  process or thread creation: `fork`/`vfork`/`posix_spawn` and
  `pthread_create` use `clone`, and signal return uses `rt_sigreturn`.
  `posix_spawn` is overridden; the rest are refused (`fork`, `vfork`,
  `pthread_create`) or unreachable (`rt_sigreturn`).
- It keeps musl replaceable, as the owner wants, a family at a time. The
  backend's real interface is the typed Saw core (Section 3.1), shaped by
  POSIX operations, not by the Linux numbers. The Linux decoder is a thin
  front end used only by musl. A native Saw libc exports functions over the
  same core, each linked ahead of musl so that musl's object for it is never
  pulled in (Section 6.2), and while the two coexist they share one fd table
  and one signal state, the core's. The decoder goes when the last musl
  function that makes a syscall does; nothing else moves.

**What exactly changes in musl.** A search of musl 1.2.6 for `svc` under
`src/`, `crt/` and `arch/aarch64/` finds six places, and they are the whole
seam:

| musl file | what it does | M6 replacement (in the overlay, Section 6.2) |
|---|---|---|
| `arch/aarch64/syscall_arch.h` | `__syscall0..6` as inline `svc` | the same names as calls of `__sos_syscall(n, a, b, c, d, e, f)` |
| `src/process/aarch64/vfork.s` | `clone(CLONE_VM\|CLONE_VFORK)` | left out; musl's generic `src/process/vfork.c` is kept in its place, which calls `clone` through `syscall_arch.h` and so answers `ENOSYS` (no overlay file) |
| `src/thread/aarch64/clone.s` | `__clone` | answers `-ENOSYS` (no threads in M6) |
| `src/thread/aarch64/syscall_cp.s` | cancellable syscall | a plain `__sos_syscall` call (no cancellation) |
| `src/thread/aarch64/__unmapself.s` | detached thread exit | unreachable in M6; traps |
| `src/signal/aarch64/restore.s` | `__restore_rt`, `rt_sigreturn` | unreachable: the backend runs handlers itself; traps |

The sixth overlay file replaces `src/process/posix_spawn.c`, which spawns
through `__clone` with `CLONE_VM` and runs the file actions in the child. Its
replacement reads musl's file-action list and attribute block into a plain
array and calls the backend's spawn, one request to `procd` (Section 3.6).
`posix_spawnp` stays musl's: it sets the attribute block's `__fn` to
`__execvpe`, which the replacement reads as "search `PATH`". `system`, `popen`
and the `exec*` family stay musl's and work on top. `fork` and `vfork` stay
musl's and answer `ENOSYS` from the syscall layer; the patched toybox calls
neither (Section 6.4). `pthread_create` answers `EAGAIN`.

Two more overlay files stand in for musl's own C.
`posix_spawnattr_setflags.c` admits `POSIX_SPAWN_NOSPAWN_NP` (Section 3.6).
`map_file.c` replaces `src/time/__map_file.c`, through which musl reads a
time-zone file, a locale and a message catalogue: musl's own maps the file
`MAP_SHARED`, which Section 4.3 refuses, and musl then goes on without the
file and says nothing, so that `localtime` answers UTC. The replacement maps
it `MAP_PRIVATE`, which is the same to a reader.

No upstream file is edited. The overlay directory comes first on the include
path, so its `syscall_arch.h` is the one musl's `src/internal/syscall.h`
includes. Four of the excluded assembly files and the C files the overlay stands in for
are left out of the source list and defined by the overlay instead; `vfork.s` is left out
and musl's generic `vfork.c`, which musl's rule would drop, is kept, the one
inversion of that rule, which the pin file records.

### 2.2 What toybox and the shell actually call

**The probe.** musl 1.2.6 built for `aarch64` with Homebrew clang 23
(`--target=aarch64-linux-musl`), and toybox 0.8.15 configured with
`allnoconfig` plus the miniconfig below, compiled against musl's headers,
linked statically with `ld.lld --gc-sections`, then disassembled. Every
`svc` site was traced back to the constant loaded into `x8`, and every call
of `__syscall_cp` and `syscall()` to the constant in `x0`. With
`--gc-sections` only code reachable from `_start` survives, so the list is
what this configuration can reach.

The configuration (69 config symbols): `toybox` (the multiplexer),
`TOYBOX_FORCE_NOMMU`, `sh` with its builtins (`cd`, `declare`, `eval`,
`exec`, `exit`, `export`, `jobs`, `local`, `return`, `set`, `shift`,
`source`, `trap`, `unset`, `wait`), and `basename cat chmod clear cmp cp cut
date dirname echo env false find grep egrep fgrep head kill ln ls md5sum
mkdir mv od printenv printf pwd readlink realpath rm rmdir sed seq sha1sum
sleep sort stat tail tee test touch tr true tty uname uniq wc which xargs
yes`. `stty` was left out because it includes `<linux/tty.h>`. The
configuration lacked `TOYBOX_FLOAT`, which `seq` depends on, so the probe
built no `seq`; M6's configuration sets it (Section 6.4), which adds
`seq`'s floating-point formatting and no syscall.

The result: 297,036 bytes of text, 6,552 of data and 16,872 of bss for the
whole image, toybox (at its default `-Os`) and musl (at its default `-O2`)
together, and **80 distinct syscall numbers**.
The link left 15 symbols undefined, all binary128 soft-float helpers
(`__addtf3`, `__multf3`, `__extenddftf2` and friends), needed by musl's
`printf` and `strtold` because `long double` on aarch64 is IEEE quad
(Section 6.3).

The probe is of toybox as released. With the spawn patch (Section 6.4) the
same link has no `vfork` and no `xvforkwrap`, and reaches `posix_spawn` and
`posix_spawnp` instead; text grows by about 2.6 KiB, musl's own
`posix_spawn` included, which the overlay replaces. U17 runs the probe again
on the patched build for its syscall list.

### 2.3 The M6 subset

Every number below is the probe's. "Served" means the backend does the real
thing; "answered" means a fixed, designed answer; "refused" means an error
that musl or toybox already handles by falling back or reporting.

| group | syscalls | M6 |
|---|---|---|
| files | `openat close read write readv writev lseek fstat newfstatat getdents64 pipe2 dup dup3 fcntl ioctl` | served |
| names | `mkdirat unlinkat linkat renameat faccessat faccessat2 fchmodat fchmodat2 utimensat statfs` | served (tmpfs; imagefs answers `EROFS` to writes; `EXDEV` across mounts) |
| names | `fchmod`, and `utimensat` with no path (musl's `futimens`) | `ENOTSUP`: `nsproto` carries a mode or time change by path only, never on an open description; toybox's `chmod` and `touch` use the path forms (owner ruling, Dec 17) |
| names | `symlinkat` | `EPERM`: M6 has no symbolic links (Section 3.3) |
| names | `readlinkat` | `EINVAL`: M6 has no symbolic links (Section 3.3) |
| names | `renameat2` | served for flags 0; other flags `EINVAL` |
| cwd | `getcwd chdir fchdir umask` | served |
| process | `execve wait4 kill exit exit_group getpid getppid` | served |
| process | `clone` | `ENOSYS`: no `fork`, `vfork` or threads in M6; process creation is `posix_spawn` (Section 3.6) |
| signals | `rt_sigaction rt_sigprocmask` | served (Section 3.8) |
| signals | `tkill` | served for the calling process: `raise` and `abort` reach it (musl's `raise` is `tkill` of its own thread id with application signals blocked). The core raises the signal through its own pending set (Section 3.8); any other thread id answers `ESRCH`. Not in the toybox probe; libc-test reaches it (SO-276) |
| process | `gettid` | served: the caller's pid, which is its one thread's id in a single-threaded process. Not in the toybox probe; libc-test reaches it (SO-276) |
| memory | `mmap munmap mprotect` | served: anonymous, and private file maps by copy; `PROT_EXEC` refused `EACCES` |
| memory | `brk` | answered: the break never moves, so `mallocng` uses `mmap` |
| memory | `mremap` | refused `ENOMEM`; `mallocng` falls back to copy |
| time | `clock_gettime gettimeofday nanosleep` | served. `clock_gettime` serves every clock Linux always has: `CLOCK_REALTIME` and `CLOCK_REALTIME_COARSE` read the realtime clock, and `CLOCK_MONOTONIC`, `CLOCK_MONOTONIC_RAW`, `CLOCK_MONOTONIC_COARSE` and `CLOCK_BOOTTIME` the monotonic one. So do the CPU-time clocks, `CLOCK_PROCESS_CPUTIME_ID` (musl's `clock()`) and `CLOCK_THREAD_CPUTIME_ID`, as a stand-in for a single-threaded process (owner ruling). Any other id is `EINVAL`. `gettimeofday` zeroes a given `tz` |
| identity | `getuid geteuid getgid getegid` | answered 0 |
| identity | `setreuid setregid` | `EPERM` unless a no-op |
| system | `uname sysinfo sched_getaffinity getrlimit prlimit64` | answered (fixed values) |
| system | `set_tid_address` | answered with the caller's pid, the same thread id `gettid` answers, which musl keeps as its thread's `tid` and hands to `tkill` |
| time | `clock_settime` | `EPERM` |
| owners | `fchown fchownat` | answered for uid and gid 0, else `EPERM` |
| nodes | `mknodat` | `EPERM` |
| xattrs | `fgetxattr fsetxattr flistxattr` | `ENOTSUP` (`cp -a` goes on) |
| watch | `inotify_init1 inotify_add_watch` | `ENOSYS` (`tail -f` polls) |
| copy | `copy_file_range sendfile` | `ENOSYS` (toybox falls back to read and write) |
| net | `socket connect sendmsg` | `EAFNOSUPPORT` (musl's `nscd` lookup, after `/etc/passwd`) |
| sync | `futex` | single-threaded: wake answers 0, wait `EAGAIN` |
| poll | `ppoll` | served for timeouts and readiness (Section 3.9) |
| timers | `setitimer getitimer` | served for `ITIMER_REAL` (Section 3.8); `ITIMER_VIRTUAL` and `ITIMER_PROF` `EINVAL`. Not in the probe: no configured toybox code calls them |
| timers | `timer_create timer_settime timer_gettime timer_delete` | `ENOSYS`; not in the probe |
| signals | `rt_sigreturn` | unreachable (`restore.s` is replaced) |

Absent from the list, and so out of M6 without loss: `setpgid`, `setsid`,
`getpgid` and `tcsetpgrp`. toysh 0.8.15 does no job control (its source
marks it TODO), so neither does M6. A spawn's own group and session ride
`posix_spawn`'s `SETPGROUP` and `SETSID` attributes instead (Section 3.6).

## 3. The servers and protocols

### 3.1 How a POSIX process is put together

**Packages.** A POSIX image links three packages:

- `musl`: the vendored C library, C and assembly (Section 6.2), linked last
  and lazily, as an archive is.
- `sosposix`: the backend, Saw, with a small C glue for what Saw cannot
  spell (a call through a C function pointer, a thread-local variable). Its
  modules, under the rules below:
  - **the core** (`sosposix.core`): typed Saw. All of POSIX's visible state
    and one function per POSIX operation, over `nsproto`, `procproto` and
    message areas. Its functions answer `Result<T, Errno>`. Its glue,
    `glue/core.c`, holds the call through a C function pointer and the
    thread word, and names no musl symbol.
  - **the C boundary** (`sosposix.cabi`): the one place a C argument becomes
    a Saw value, shared by every front end. Its glue, `glue/cabi.c`, holds
    the errno table and the TLS accessor for `errno`.
  - **the Linux front end** (`sosposix.linux`): `__sos_syscall` and its
    decoder from Linux syscall numbers to core operations; the Linux struct
    layouts (`struct stat`, `linux_dirent64`, `termios`, the kernel's
    `sigaction` and sigset, `siginfo_t`, `ucontext_t`, `utsname`, `sysinfo`,
    `rlimit`, the auxiliary vector); `__sos_posix_spawn`, which the musl
    overlay's `posix_spawn.c` calls with the file actions and attributes it
    read; and its glue, `linux/start.c`, the hand-off to musl's start-up.
    Nothing but musl uses it.
- the program: toybox, or a test program in C.

**The rules of the split.** musl will be replaced by a native libc a family
at a time (the patched toybox link reaches 191 libc entry points and about
80 syscalls, and musl's code is about 122 KB against toybox's 144 KB), so
whatever underlies `__syscall(SYS_read, ...)` must be what a Saw
`@export("read")` calls. Six rules keep the core that:

1. **The core is shaped by POSIX operations, not Linux numbers.** It has one
   function per POSIX operation, in its most general form, and a front end
   only converts arguments and results. `dir` below is `Dir.Cwd` or
   `Dir.Fd(fd)` (each front end decodes its own `AT_FDCWD`), `path` a `Path`
   and `buf` a buffer view (rule 2):

   | core operation | the Linux front end decodes | a native export would be |
   |---|---|---|
   | `open_at(dir, path, flags, mode)` | `openat` | `open` (`Dir.Cwd`), `openat`, `creat` |
   | `close(fd)` | `close` | `close` |
   | `read(fd, buf)`, `read_at(fd, buf, offset)`, `read_vec(fd, bufs)` | `read`, `pread64`, `readv` | `read`, `pread`, `readv` |
   | `write(fd, buf)`, `write_at(fd, buf, offset)`, `write_vec(fd, bufs)` | `write`, `pwrite64`, `writev` | `write`, `pwrite`, `writev` |
   | `seek(fd, offset, whence)` | `lseek` | `lseek` |
   | `stat_at(dir, path, follow)` | `newfstatat`; with `AT_EMPTY_PATH` and `""`, `stat_fd` | `stat(path)` is `stat_at(Dir.Cwd, path, follow: true)`, `lstat` the same with `follow: false` |
   | `stat_fd(fd)` | `fstat` | `fstat` |
   | `read_dir(fd, buf)`, answering `DirEntry`s | `getdents64` | `readdir`, over its own `DIR` |
   | `make_dir_at`, `unlink_at`, `rename_at`, `link_at`, `access_at`, `chmod_at`, `times_at` | `mkdirat`, `unlinkat`, `renameat`, `renameat2`, `linkat`, `faccessat`, `faccessat2`, `fchmodat`, `fchmodat2`, `utimensat` | `mkdir`, `unlink`, `rmdir`, `rename`, `link`, `access`, `chmod`, `utimensat` and their `*at` forms |
   | `dup(fd)`, `dup_to(fd, to, cloexec)`, `fd_flags`, `set_fd_flags`, `status_flags`, `set_status_flags` | `dup`, `dup3`, `fcntl` | `dup`, `dup2`, `fcntl` |
   | `pipe(flags)` | `pipe2` | `pipe`, `pipe2` |
   | `chdir(path)`, `chdir_fd(fd)`, `cwd()`, `umask(mask)` | `chdir`, `fchdir`, `getcwd`, `umask` | the same |
   | `spawn(path, search, actions, attrs, argv, envp)`, `exec(path, argv, envp)` | `__sos_posix_spawn` (the overlay's `posix_spawn.c`), `execve` | `posix_spawn`, `posix_spawnp`, `execve` |
   | `wait(who, options)`, `kill(who, sig)`, `raise_self(sig)`, `thread_id()` | `wait4`, `kill`, `tkill` (of the caller's own id), `gettid` | `waitpid`, `kill`, `raise`, `gettid` |
   | `sigaction(sig, action)`, `sigmask(how, set)` | `rt_sigaction`, `rt_sigprocmask` | `sigaction`, `sigprocmask` |
   | `set_timer(value, interval)`, `timer()` | `setitimer`, `getitimer` | the same |
   | `exit(code)` | `exit_group`, `exit` | `_exit` |

   No core function takes a syscall number, a C struct or a C flag word:
   flags arrive as the core's own types (`OpenFlags`, `Mode`, `SigSet`),
   which each front end builds from its C bits.
2. **One C-boundary module.** `sosposix.cabi` turns a pointer and a length
   into a buffer view (`CBytes` to read from, `CBytesMut` to write into), a
   NUL-terminated string into a `Path` (scanning at most `PATH_MAX` bytes
   for the NUL; none is `ENAMETOOLONG`), an `iovec` array into a list of
   views, and a C `int` into an `Fd`. Both front ends use it, and neither
   checks an argument of its own. It does not ask whether a pointer is the
   process's: a buffer it does not own ends the process at the kernel's
   send, and a string it does not own at the scan's first load (Section
   3.4).
3. **One helper per error convention.** The core answers `Errno`, a Saw enum
   that names POSIX's errors and carries no C number. The Linux front end
   returns through `linux.ret`, which answers the value or `-errno` by
   Linux's numbers. A native export returns through `cabi.c_ret`, which on
   an error stores the C value of the `Errno` in `errno` and answers -1; its
   C values come from a table `glue/cabi.c` compiles from the `<errno.h>` it
   is built against, so no Saw file spells one. `errno` lives in musl's
   thread descriptor today, and `c_ret` writes it through the TLS accessor
   in the same file, `sos_errno_slot()`, which answers musl's
   `__errno_location()`: the descriptor's `errno_val`, reached through
   `TPIDR_EL0`.
4. **Everything POSIX-visible is in the core.** The fd table, the cwd, the
   umask, the signal masks and dispositions, the pending set and the
   interval timer are the core's module state, one instance in a process.
   So while musl and native functions coexist they share one fd table and
   one signal state: a musl `fread` (through `readv` and the decoder) and a
   native `read` on one fd reach one description, and a handler installed
   through either runs for a signal sent to the process. Every core
   operation returns through one epilogue, `core.finish`, and the front ends
   reach it only by calling the operation:
   - before any operation returns, `finish` runs the handlers of every
     caught signal that is pending and unblocked (Section 3.8), one atomic
     load when none is;
   - an operation whose park ended with `Woken` (Section 3.8) ends its
     request before any handler runs: it takes the answer if one has come,
     and lets the claim go otherwise. Then the handlers run. With no answer
     taken, it makes the request again when every handler it ran was
     installed with `SA_RESTART`, and answers `EINTR` otherwise.

   **A call is over once its results are in the program's memory,** and the
   handlers of what is pending run then and not before. A front end has work
   after its operation returns: it writes a status, a struct or a listing in
   its own layout, and frees what it held for that. A handler that jumps would
   end the call before it, and what the core had been given, a child's status
   among them, would be in nobody's memory. So a front end makes its call inside
   one bracket of the core's:
   - inside it, `finish` delivers nothing. The bracket's end does, after the
     front end has written its results and freed its memory, once, by the same
     step. A wait inside a bracket therefore asks for a deliverable signal
     before it parks, and does not rely on the wake that the signal latched: an
     operation before it in the same bracket may have used that wake up, and a
     signal that was blocked until now woke nobody;
   - every way out of a front end passes the bracket's end: a refusal it makes
     before it calls an operation and an answer that is a constant among them.
     `errno` alone is written after it, by a native export as by musl's
     wrappers, or a handler whose own call fails would change what the
     interrupted call told its caller;
   - the bracket is the core's, one for `__sos_syscall`, `__sos_posix_spawn` and
     every native export, so that all of them deliver at the same point. An
     operation called with no bracket open, as a Saw program calls it, delivers
     at its own return;
   - only a call that is made again has its handlers in the middle (above). A
     sleep and a `poll` never are, whatever `SA_RESTART` says: ended by a signal
     that has a handler, they are over, with a result, `EINTR` and a sleep's
     time left, which is worked out and written before the handler runs;
   - no bracket is open while handlers run. One that a wake runs in the middle
     of a call may jump and never come back, and the calls it makes are calls of
     their own. A handler that returns finds the bracket as it was;
   - so what a front end or a core operation holds across a request that a wake
     can end is nothing that a jump would lose: no memory of the heap, no lock,
     and nothing half made at a server. A request of an operation that makes
     several, as a spawn does, is not one a wake can end.

   Nothing else that POSIX can see happens in a front end's epilogue: each
   converts, calls one core operation and converts the answer.
5. **Structs are Saw types in the core**: `Stat`, `DirEntry`, `TimeSpec`,
   `SigSet`, `SigAction`, `SigInfo`, `Termios`, `WinSize`, `UtsName`,
   `RLimit`, and the spawn's `SpawnAction` and `SpawnAttrs`. Each front end
   writes its own C layout from them, and the Linux layouts are
   `sosposix.linux`'s alone. A handler's frame is a C layout too, so a
   `SigAction` carries, beside the handler, its flags and its mask, the
   frame writer of the front end that installed it, a C function pointer;
   the core builds a `SigInfo` and calls the writer, which lays out its
   `siginfo_t` and `ucontext_t`, calls the handler, and hands back the mask
   the handler left as a `SigSet` (Section 3.8).
6. **The core never calls musl.** Its own allocations (a directory fd's
   path, the spawn plan) come from the Saw runtime's heap, never from musl's
   `malloc`, it never reads or writes `errno`, and neither its Saw nor its
   glue (`glue/core.c`) names a musl symbol. The thread word needs only the
   TLS block the C runtime installed (below). The one musl symbol the
   backend's shared modules name is `__errno_location`, in the C boundary's
   glue (`glue/cabi.c`), reached only by `cabi.c_ret`; a native libc that
   takes `errno` over defines that symbol itself.

The decoder and a native export, to make the boundary concrete (a sketch;
the units write the real ones):

```saw
/// musl's one entry into the backend: a Linux syscall by its number, with
/// its six argument words. It converts the words, calls one core operation
/// and converts the answer: the value, or a negated errno by Linux's
/// numbers, as the kernel ABI musl was written against does.
@export("__sos_syscall")
func sos_syscall(n: Int, a: Int, b: Int, c: Int, d: Int, e: Int,
                 f: Int) -> Int {
    guard let call = LinuxSyscall.from(raw: n) else {
        return ret_errno(Errno.ENOSYS)
    }
    match call {
        case Read -> ret(core.read(cabi.fd(a), cabi.bytes_mut(b, c))),
        case Newfstatat -> {
            let path = try cabi.path(b) catch { return ret_errno(error) }
            let stat = try core.stat_at(at_dir(a), path,
                                        follow: (d & AT_SYMLINK_NOFOLLOW) == 0)
                catch { return ret_errno(error) }
            write_linux_stat(c, &stat)
            0
        },
        // ... one arm per number of Section 2.3
    }
}

/// A native `read` (the test fixture of Section 6.6, or a later libc):
/// the same core call, the C convention on the way out.
@export("read")
func native_read(fd: Int32, buf: UInt, count: UInt) -> Int {
    cabi.c_ret(core.read(cabi.fd(fd as Int), cabi.bytes_mut(buf, count)))
}
```

**How the split is held** (units U14b to U14g, U15 and U16, cases in Section
6.6). Each rule has a check that goes red when the rule is broken, except
where this list says plainly that none can:

- **Rule 1, and rule 4 through it: a Saw test calls the core directly**
  (`posix_core`, `posix_core_files` and `posix_core_procs`). Each is a
  POSIX image whose program is Saw under musl's start-up (a C `main` of
  one call into the program's export, since Saw reserves the name `main`),
  which calls `sosposix.core` and no front end and names no syscall number;
  it links the Linux decoder only because musl's own start-up calls
  through it. Each installs a handler through `core.sigaction`, with a
  frame writer of its own (a Saw function, by its address, that counts its
  calls and hands the mask back unchanged), and the three hold, between
  them, every point at which `finish` runs a handler:
  - `posix_core` (U14g) writes through `core.write`, and holds that a
    signal the program raises itself (`core.raise_self`) runs the handler
    once at that operation's return, and one raised while blocked runs once
    at the `core.sigmask` that unblocks it. Red case:
    `posix_core_mutant_finish`, the core built with `finish`'s handler step
    taken out (as if it had moved into the decoder's epilogue), in which the
    handler never runs and the case fails.
  - `posix_core_files` (U15) opens, reads, writes, stats, lists, renames and
    makes pipes through core operations alone.
  - `posix_core_procs` (U16) spawns a child and waits for it through core
    operations, and holds that a blocked core `read` of a pipe interrupted
    by a signal the child sends answers `EINTR` with the handler run, and
    that with `SA_RESTART` the read is made again and answers the bytes
    written after the handler. Red case: `posix_core_procs_mutant_woken`,
    the core built with `finish`'s `Woken` step taken out (the operation
    answers `EINTR` at once, running no handler and resolving nothing
    again), in which the `EINTR` row's handler never runs and the
    `SA_RESTART` row answers `EINTR`.
- **Rules 1 and 5, and rule 6 on the Saw side: only `sosposix.linux` holds
  Linux numbers and layouts, and the core names no musl symbol**
  (`posix_split`). The syscall numbers are one table, `LinuxSyscall`, which
  `tools/vendor` generates from musl's `generated/bits/syscall.h`, and every
  Linux layout is a type of `sosposix.linux` whose name begins `Linux`. The
  check is a runner check after the arm64 build of `posix_start`'s image, as
  `_check_wipe_volatile` is after its compile, and it reads three things:
  - `posix/rt/src/` and `posix/port/src/`: it fails, naming the file and the
    line, when a file outside `posix/rt/src/linux/` imports
    `sosposix.linux`, names `LinuxSyscall` or a
    `Linux` type, or names a `SYS_` or `__NR_` constant; and when a file
    under `src/core/` declares a foreign C function whose name musl
    defines;
  - the C glue: the symbols `glue/core.c`'s object leaves undefined must
    include none that musl defines, and those of `glue/cabi.c`'s object
    exactly one, `__errno_location`; `linux/` may name any;
  - musl's defined symbols, read with `llvm-nm --defined-only` from the
    musl objects of the same build, which is the list both tests above use.

  Its red cases are fixture trees beside it, each holding only the file of
  its one slip, which the check reads as it reads the backend's (a glue
  fixture compiled to an object by the clang `sawc tools` names, with the
  glue's flags), and must refuse by file and name: a core file that
  imports `sosposix.linux`, one that names `LinuxSyscall.Openat`, one that
  declares a `LinuxStat`, a core file that declares `malloc` as a foreign
  function, and a `glue/core.c` that calls `getenv`.
- **Rule 2, in part: every C memory access goes through `sosposix.cabi`.**
  The same check fails when a file under `src/linux/`, or a native export's
  module, holds the `unsafe` keyword (an `unsafe` effect, an `unsafe
  struct`, an `unsafe static var`). Saw requires the marker on every
  function whose own body or signature names, binds, receives or returns an
  unsafe-typed value, however the value was reached (a spelled
  `UnsafePointer`, an alias, `Atomic.pointer()`, a helper's return), and
  unsafety is not transitive, so a decoder arm that calls an `unsafe` core
  operation stays safe. A front end with no `unsafe` makes no raw pointer
  and reads or writes C memory only through `cabi`'s views; the Linux
  struct writers write through `cabi`'s output views too. The refusal names
  the unsafe type it finds on the line, when there is one. Red cases: a
  decoder arm that walks a path's bytes with a pointer of its own, and an
  `unsafe` arm that binds an `Atomic.pointer()` without naming its type.
  Whether a front end adds an argument check of its own beside `cabi`'s (an
  early `EINVAL` for a length, say) is not something a check can tell from
  conversion; review holds that part. The check also requires `src/core/`
  and `src/linux/` to hold Saw files, so renaming either fails it rather
  than leaving its rules with nothing to read, and it holds
  `glue/support.c`'s object as it holds `glue/core.c`'s.
- **Rule 1's literals.** A bare integer literal is not something a check can
  tell from any other, so no check holds that the core never spells a Linux
  number as a literal; rule 1 leaves the core no function that takes a
  syscall number to use one in, and review holds the rest.
- **Rule 4 for two front ends at once: a native export shares the core's
  state** (`posix_native_read`). A test fixture, built for this case and
  shipped in no image, exports `read` from Saw as above, linked ahead of
  musl (Section 6.2), and counts its own calls in a C-visible word,
  `native_read_calls`. A C program opens a file with musl's `open`, calls
  `read` for its first bytes, then `fdopen` and musl's `fread` on the same
  fd, then `read` again after an `lseek`. It holds every answer to the
  file's bytes (one fd table and one description serve both), and it holds
  `native_read_calls` to exactly its own two `read` calls, so the `read`
  that ran is known to be the fixture's and `fread`, which reaches the
  kernel through `readv` and the decoder, never counted. Red cases:
  - `posix_native_read_mutant_table`: the export with a fd table of its
    own, which answers `EBADF` for the fd musl opened;
  - `posix_native_read_mutant_noexport`: the fixture built without its
    `@export("read")`, so musl's `read` runs and the counter stays 0;
  - `posix_native_read_mutant_wholemusl`: musl's package built without
    `[native] archive = true`, so its objects link whole, `read.o` among
    them, and the link fails on a duplicate `read`.

**Start-up.** The core's kernel side, `posixport` (Section 6.1), exports
`_start`, as `sosmain` does for a Saw program, and never imports `sosmain`.
In order:

1. Adopt the System handle in the first argument register, derive the
   Process handle, drain the boot set into static storage (no allocation, no
   lock, as `sosmain` already does).
2. Take the spawn record from the boot set (`TAG_RECORD`, Section 3.6), map
   it, and read it with `procproto`'s record reader, which holds the header
   to its version and its fields' ranges and the block to its layout and
   allocates nothing: the pids, the umask, the blocked and ignored sets, the
   realtime clock offset, and for an exec the pending set and the real-time
   timer's time left and interval; then the block's argv, envp, cwd and each
   inherited fd's number, kind and, for a directory, path. Take the user
   pool (`TAG_POOL`) and allocate and map the main stack from it, sized from
   the record's argv and envp and the block's paths so the arguments never
   eat the program's own stack (Section 4.3). Lay argv's and envp's strings
   and vectors, the cwd and each directory fd's path above the program's
   part of the new stack; build the fd table from the block's fd records,
   each with the inlet under its tag (`TAG_FD` plus its number); keep the
   other handles the tags name. Then unmap and release the record: nothing
   the process keeps points into it.
3. Switch to the new stack and call the C runtime's entry,
   `__sos_crt_entry(argc, argv, envp)`, which the front end that owns
   start-up defines; in M6 that is `sosposix.linux`'s `linux/start.c`. It
   lays out a Linux initial stack block: `argc`, `argv`, `envp`, and an
   auxiliary vector with `AT_PAGESZ`, `AT_RANDOM` (16 bytes the core draws
   with `RandomFill`), `AT_UID`/`AT_EUID`/`AT_GID`/`AT_EGID` all 0,
   `AT_SECURE` 0 (so musl's `__init_libc` skips its `ppoll` of fds 0 to 2),
   and `AT_PHDR`/`AT_PHNUM` naming a one-entry program header table built
   from linker symbols, a `PT_TLS` entry, so musl's `static_init_tls` finds
   the thread-local image. It then calls musl's
   `__libc_start_main(main, argc, argv, ...)`, which sets up TLS and
   `TPIDR_EL0`, runs `.init_array`, then `main`.
4. The core's initialiser, `sosposix_init`, runs from an `.init_array`
   entry that `linux/start.c` places at priority 100, below every program
   constructor's (101 and up, and those with no priority), and the POSIX
   link script sorts `.init_array` by priority, so it runs after TLS exists
   and before any constructor of the program: it enters the Saw runtime's
   thread block, creates the signal thread's Waiter and Timer (Section
   3.8), and starts the signal thread.

**The thread register.** In a POSIX image `TPIDR_EL0` belongs to musl: it is
musl's thread pointer, and errno lives behind it. The Saw runtime keeps its
own per-thread word in the thread register today (`sos_thread_word` in the
user HAL, read by the lock-owner hook and the executor). A POSIX image
therefore links its own two accessors in place of the user HAL's, in
`glue/core.c`: the Saw word becomes a `_Thread_local` variable, reached
through the thread pointer the C runtime installed; a thread whose thread
pointer is zero (the signal thread, which runs only floor ops) uses one
static slot of its own. Before step 3 the backend takes no lock and
allocates nothing, so nothing reads the word before musl has made it
readable. `posix_thread_word` holds this: a lock taken in a constructor of
the program and in `main` records the same owner word, and not zero.

**Threads.** M6 POSIX processes are single-threaded as far as musl knows.
Two kernel threads run in each: the main thread, and the core's signal
thread (Section 3.8), which runs only floor ops, never enters musl, and also
serves the interval timer.
Real pthreads come later; the path is clear and needs no kernel call: a
futex is a process-local wait queue keyed by address over `PARK_OP` and
`THREAD_WAKE_OP`, which act only on the caller's own threads, and
`pthread_create` becomes `ThreadCreate` with a musl TLS block.

**Errors.** The core maps kernel statuses to `Errno` once: `PeerClosed` to
`EIO` (the server itself is gone: a pipe's gone reader is `piped`'s `EPIPE`
answer and its gone writers its end of file, Section 3.5), `NoResource` and `QuotaExceeded` to
`EMFILE` for a handle table and `ENOMEM` for memory, `NoMemory` to `ENOMEM`,
`WouldBlock` to `EAGAIN`, `Woken` to `EINTR` (through `finish`, rule 4),
`TimedOut` to `ETIMEDOUT`, `BadImage` to `ENOEXEC`, `Revoked` to `ESRCH` or
`ECHILD` by the call. A server's own refusal arrives as an errno in its
reply. A buffer or path the process does not own never becomes an `Errno`:
the kernel ends the process (Section 3.4).

### 3.2 File descriptors

**The table is the core's.** An fd is an index into a table that is the
core's module state, one in a process, which every front end reaches through
core operations (Section 3.1, rule 4). Each entry holds a handle onto a
`PipeInlet` (the open file description's connection), the description's kind
as the server reported it at open (regular, directory, terminal, pipe,
character device), the fd's own `FD_CLOEXEC` flag, and for a directory its
absolute path, which `openat` and `fchdir` need (Section 3.3). Two fds that
`dup` made share one entry's handle through a reference count in the table,
so `dup` and `dup2` cost no syscall. The kind also decides how a long
`read` loops (Section 3.4).

**What an fd is in SOS terms:** a client end of a kernel pipe connection
whose server, the one that holds the file and never `namespaced`, keeps
the open file description: the file, the offset, the
status flags (`O_APPEND`, `O_NONBLOCK`). Everything POSIX says about sharing
falls out of the kernel's existing rules:

| POSIX | SOS |
|---|---|
| `open` makes a description | the server makes a connection (`PipeCreate`) and replies with its inlet |
| `dup` shares a description in one process | the table shares one handle |
| a spawned child inherits fds | `procd` gives the child a minted sibling of each inlet, and the spawn record each fd's kind and a directory's path (Section 3.6); parent and child share the connection, so the offset and status flags are shared |
| `close` | release the handle when the table's count reaches zero |
| last close of a description, anywhere | the inlet column reaches zero; the server's attachment delivers peer-gone; it frees the description |
| an fd passed to another process | a handle carried in a message (`SCM_RIGHTS` is the same act; not in M6's surface) |
| `FD_CLOEXEC` | the backend does not give that fd at spawn |

**Why a connection per description, and not ids inside one connection.** The
house pattern for a protocol with many objects is one connection per client
and objects named by small ids inside it (`sockproto`). POSIX breaks it: a
description is shared by processes, survives its opener, and is handed
across a spawn. With ids, the server would track which processes share
which id and run a three-party handshake at every spawn for every fd. With
a connection per description the kernel's handle movement does all of it,
and close detection is the peer-gone doctrine. The price is one Pipe slab
slot per open description, with its staging ring, charged to the server
that creates it (creator-pays), and one Waiter attachment in that server.
Root raises the servers' `Pipe` rows and the image raises the Pipe and
Attachment slabs (Section 5).

**The limit.** A handle word's index field is 8 bits, so a table holds at
most 255 entries; the longest table today is 128 (`MAX_HANDLES` 32 plus 6
blocks of 16). M6 raises `MAX_TABLE_BLOCKS` to 13, a 240-entry table, so a
POSIX process may hold about 200 open descriptions beside its own handles.
`RLIMIT_NOFILE` answers the table's real room.

### 3.3 The namespace: `nsproto`, `namespaced` and the mounted servers

**The model** (the owner's). A namespace is a tree of names served by
namespace servers. Every namespace server speaks one protocol, `nsproto`,
has a tree of its own (possibly empty) and a mount table of its own, and
answers every path relative to its own root. `namespaced` is the root
namespace: its tree is empty and its mount table holds `/`, `/tmp` and
`/dev`. A server may host mounts on its own tree, as devfs hosts ttyd at
`/term`.

**A lookup walks the chain.** Every path op (`Open`, `Stat`, `Mkdir`, and the
rest below) goes to a server with a path relative to that server's root. The
path rides the request as a `Read` area (Section 3.4), lent by the client and
read by each server through the request's obligation. The server:

1. finds the **longest mount point in its own mount table** that is a prefix
   of the path, on whole components (`/dev` matches `/dev/null` and `/dev`,
   never `/devices`);
2. if there is one, **forwards** the request to the mounted server with the
   prefix stripped (`/dev/null` reaches devfs as `/null`; `/dev` itself
   reaches it as `/`), and is done with it;
3. otherwise resolves the path in its own tree and answers: a connection to
   the resource, a status, or `ENOENT`.

**Forwarding carries the reply obligation.** A server that forwards sends the
mounted server one message on that server's namespace connection, carrying
the op's words, the number of the path's bytes the chain has consumed so far
(the stripped prefixes), and, as a carried handle, the `PipeRequest`
obligation it received from its client. The path is not copied on: it stays
in the client's area, and the next server reads it from that offset through
the forwarded obligation, since areas belong to the exchange and a forward
names the same exchange (SO-265, Section 8). The last server in the chain
answers through that obligation, so the reply lands at the client's original
claim and travels back along no chain. This is §2.1's delegation primitive,
used for the purpose the spec names. The forwarder holds nothing afterwards:
it posts the message and releases its own claim on it (a tell).

**A server holds every area op to what was lent.** An op that names bytes an
area does not hold, for the op's direction, ends the server that made it
(`BadArg`), whoever told it the numbers. A server that took the request
itself has the request's meta (each area's access and length) and checks
its offsets and lengths against it. A server that was forwarded the
obligation never saw the meta and does not trust the forwarder's skip: its
first op is a `ReadArea` of no bytes on the path's area (on both, for
`Rename` and `Link`), which answers the area's length and never faults on
what was lent, and it answers `EINVAL` to the client, copying nothing, when a
skip lies past that length. The forwarded
obligation keeps the rights it was minted with, `PipeRequestRight.Area`
included: spec §2.7's exception for a handle received in a message stands,
so the receiving server's own ceiling does not cap it (Section 6.5). A
forwarder that rewrites the path rather than stripping a prefix (devfs's
aliases, Section 3.7) sends the new path inline in the forwarded message, in
place of a skip, when it fits the body; the far server then reads no area for
the path. Three consequences of forwarding:

- **Only lookups walk the chain.** An `Open`'s answer is a connection to the
  server that holds the file, so `read`, `write`, `fstat`, `readdir` and
  `close` go straight there and never pass through `namespaced` or a host.
- **The last server knows the client.** The obligation names its exchange,
  not its holder, so `PipeRequestOp.Sender` on a forwarded obligation names
  the original client (§2.1), which is how a server will key a client's
  credentials later. The pid stamped on the forwarded message names the
  forwarder, and servers do not use it for forwarded requests.
- **A hop costs three traps in a forwarder that took the request itself**
  (the path's `ReadArea`, the post and the release; its wait is the trap it
  was already in), four in one that was forwarded it (the length query
  first), one message copied by the kernel, and a switch; the answering
  server of a forwarded request pays the query too. Section 3.10 counts the
  chains.

**`nsproto`**, one protocol for every namespace server, a hosted package with
no dependency whose tests hold the wire's bytes, as `uartproto` and
`sockproto` do. A request is one message (the kernel's 128-byte body): byte 0
the op, a small fixed header, then inline data; a path rides as `Read` area
0 (a second path as area 1), and bulk data as one or two areas of its
direction, each at most `PIPE_AREA_LEN_MAX` (4096) bytes, so a request moves
at most 8 KiB. A reply's byte 0 is a status (0 or an errno), then the op's
answer.

Path ops, sent to a server's namespace connection (by a client to
`namespaced`, by a forwarder to the next server), with the path relative to
that server's root:

| op | carries | answers |
|---|---|---|
| `Open` | flags, mode; the path as area 0 | kind, size, the new connection's inlet |
| `Stat` | flags; the path as area 0 | the stat record, inline |
| `Mkdir`, `Unlink` (with `AT_REMOVEDIR`), `Access`, `Chmod`, `Utimens` | the op's words; the path as area 0 | status |
| `Rename`, `Link` | the two paths as areas 0 and 1 | status; `EXDEV` across mounts (below) |
| `Statfs` | the path as area 0 | counts |

Ops sent on a connection an `Open` made (an open file description):

| op | carries | answers |
|---|---|---|
| `Lookup` | a plain name (no `/`, not `.` or `..`) as area 0, and the `Open` words | as `Open`, relative to this directory |
| `Read` | length, and the buffer as one `Write` area, or two adjacent halves for more than 4 KiB; optionally an explicit offset (`pread`), which moves no shared offset; or, as a piece of a transfer, the transfer's token (below) | the count; the bytes written into the areas, or inline when the request lends none and they fit (about 120); for a piece whose key names no transfer, `EINVAL` |
| `Write` | the bytes inline, or as one or two `Read` areas; an explicit offset or a transfer's token, as for `Read` | the count; for a piece whose key names no transfer, `EINVAL` |
| `Begin` | a direction, read or write; a total length; a token; for `pread` and `pwrite` an explicit start. Posted, its claim kept by the client | held open for the transfer's life and answered at its end: the count moved, or an errno. `EINVAL` from a server whose description is not a regular file, or for a key (the stamped pid and the token) already held on the description; `EBADF` for a direction the description was not opened for |
| `Seek` | offset, whence | the new offset |
| `Fstat` | - | the stat record, inline |
| `Readdir` | a cookie, and one `Write` area, or two adjacent halves for more than 4 KiB | entries in the areas, filled as one buffer (an entry across the boundary is written by two ops), and the next cookie |
| `Truncate` | length | status |
| `SetFlags` | `O_APPEND`, `O_NONBLOCK` | status |
| `Ioctl` | command, argument inline | the result inline; `ENOTTY` from a server that is not a terminal |
| `Poll` | the events asked, and a wait: 0 or not | a wait of 0 is answered at once with the events ready at that moment, none included; any other wait is held until one is ready (Section 3.9). The wait is a timeout's field, and a server today treats every nonzero value as "until ready" |
| `Image` | - | a `Memory` holding the file, with `Map` and `Transfer`, which a spawning parent passes to `procd` (Section 4.1) |

Ops on a mount handle (below): `Mount`, carrying the mounted server's
namespace inlet; `Covers`, the mounted server's held request for the names
mounted over its tree; `Unmount`, reserved.

**Servers accept only canonical paths** (finding 7). `nscore` refuses, with
`EINVAL`, a path (from the forwarded offset on) with a `.`, `..` or empty
component, or a trailing `/`; the one path that is only `/` is a server's
root. So no server depends on the backend's resolution for safety, and none
can be walked above its root by a client that writes its own requests.

**Paths in the backend.** The backend keeps the cwd as an absolute path
string and makes every relative path absolute before it is sent, resolving
`.` and `..` lexically, so what it sends is canonical. That is sound only
because **M6 has no symbolic links**: with none, `a/b/..` is always `a`.
imagefs's applet names are hard links (`cpio` newc carries them), tmpfs
refuses `symlink` with `EPERM`, and `readlink` answers `EINVAL`. Symbolic
links come with a resolver that can restart a lookup from the root, a later
design. A path is at most `PATH_MAX` (4096) bytes, one area copy op; a longer
one answers `ENAMETOOLONG` at the backend.

**`openat` with a directory fd.** A plain name (one component, not `.` or
`..`) goes straight to the directory's own server as `Lookup` on the
directory's connection: one server, no chain, which is what `find`, `ls -R`
and `rm -r` do in toybox's `dirtree`. Anything else (a name with `/`, or
`..`) is made absolute from the path the fd table keeps for the directory
and goes to `namespaced`. A server answers a `Lookup` of a name that is a
mount point on its tree with `EXDEV`, and the backend retries it as an
absolute path through `namespaced`. A server knows its covered names because
every mount on its tree is made through a mount handle it serves, or, for a
mount held by its host (`namespaced`'s `/tmp` over imagefs's tree), because
the host answers its `Covers` request (below).

**How `Cover` travels** (finding 6). Once its `Mount` is answered, and before
it serves anything, the mounted server calls `Covers` on its own mount
handle, lending a `Write` area. The host answers with every point it hosts
below that mount, declared or already mounted, relative to the mounted
server's root (imagefs at `/` learns `tmp` and `dev`). The server then calls
`Covers` again, and the host holds that request and answers it, one `Cover`
at a time, when a mount is made below the point later (dynamic mounts; none
after boot in M6). A host answers `Covers` only on the mount handle it serves
for that point, and `nscore` refuses `Covers` on a namespace connection with
`EINVAL`. The channel is a held request on the mount handle rather than a
host link the boot plan makes because the mount handle already joins exactly
these two: only the host serves it, only the mounted server holds its inlet,
and both already watch its peer-gone level. A host link would be a second
connection per mount, made by the plan, for one message kind. The held
request costs one ring slot of the mount handle's connection for the mount's
life. Since a host forwards nothing to a server before its `Mount` and the
server reads its covers before serving, no `Lookup` is ever answered from a
covered directory.

**Mount points cover an existing directory**, the Unix rule. imagefs ships
empty `/tmp` and `/dev`, and devfs an empty `/term`; a mount over a name that
is not a directory of the host's tree is refused. A listing of `/` comes from
imagefs and so shows `tmp` and `dev`; a listing of `/dev` comes from devfs,
because opening `/dev` reaches devfs's root. `stat` of a mount point is the
mounted root's.

**`rename` and `link` across mounts answer `EXDEV`**, decided by the first
server in the chain whose mount table separates the two paths: `namespaced`
for `/tmp/a` to `/b`. The two paths ride as two areas, each up to
`PATH_MAX`.

**Mounting is a capability.** A mount handle is the inlet of a connection
whose outlet the host server serves, bound by the host to one mount point
when the connection is made. Sending `Mount` on it, with the mounted
server's own namespace inlet as a carried handle, installs the mount; the
host then forwards lookups under that point through the carried inlet. A
server can mount only where it holds a handle, and a handle names exactly one
point, so no server mounts anywhere it was not given. In M6 the boot plan
makes every mount handle (Section 6.5): `namespaced` hosts `/`, `/tmp` and
`/dev` for imagefs, tmpfs and devfs, and devfs hosts `/term` for ttyd. A
lookup under a declared point that is not mounted yet is held until the
mount arrives, so start-up order needs no care. **A mount that never comes
answers `ENXIO`** (finding 8): from the start the host watches each mount
handle's peer-gone level, so if the process holding it dies or exits without
mounting, the lookups held under that point, and every later one, answer
`ENXIO`. Dynamic mounts later are the same op on handles a running server
hands out.

**One global namespace in M6.** Every POSIX process has a connection of its
own to one `namespaced`, which `procd` makes and hands over with a `Serve`
(Section 3.6), so what a process leaves uncollected in its ring keeps no other
from the namespace (`SO:server-limits` §4.2). A lookup that finds the connection
to a mounted server full waits in the forwarder's held table, in order, until
there is room. Per-process namespaces (Plan 9's, or `chroot`'s) are
later, and need no new mechanism: a process's namespace is whichever
namespace connection it holds, so `procd` would give a child a connection to
a different `namespaced`, or to a namespace server mounted elsewhere.

**Failure.** A server that dies drops every obligation it held, a forwarded
one included, and the kernel answers each waiting client `PeerClosed`; the
backend reports `EIO`. A request still staged in a dead server's ring is
dropped with the ring, with the same answer. A host learns that a mounted
server died from the mount handle's peer-gone level (the handle was the
mounted server's), and from then on answers lookups under that point
`ENXIO` until something mounts there again. Descriptions the dead server
held answer `EIO` at their next op.

**Each file has a readers-writer lock, and a transfer longer than one
request holds it for its whole length** (ruled, question 18). A request of
at most 8 KiB is atomic already, because a file server handles one request
at a time. A transfer that needs more (a `read`, `write`, `readv`, `writev`,
`pread` or `pwrite` of more than 8 KiB on a regular file) is several
requests, and the file server keeps it whole against everything else on
**that file**, whatever description or path the rest comes by. The lock is
per file, not per description: two separate `>>` opens append to one file
through two descriptions, and a truncate arrives through another
description or by path.

**The two sides.**
- **Shared: reads.** `Read`, a read `Begin`, `Fstat`, `Seek` and a path
  `Stat` of the file take the shared side. Any number of reads, single or
  multi-request and from any description, run together. A read's range is
  fixed when it starts (at its `Begin`, or with its single request): from
  the description's offset (or a `pread`'s explicit start), its length cut
  at the file's size as it is then, and the description's offset moves past
  it at once, so two readers sharing one description get disjoint,
  contiguous ranges.
- **Exclusive: everything that changes the file.** `Write`, a write
  `Begin`, `Truncate`, and an `Open` of the file with `O_TRUNC` take the
  exclusive side. A write waits for every read in progress to finish, since
  otherwise a reader would see a range half-written, which POSIX forbids,
  and while it runs it holds every other request on the file, reads
  included. A write's range is fixed when it starts: from the description's
  offset, a `pwrite`'s explicit start, or on an `O_APPEND` description the
  file's end. A single-request write is atomic on its own, but it still
  takes the exclusive side, so it never lands inside a multi-request read.
  An op that names the file by a path takes the lock of the file that the path
  named when the request arrived, waits for that file and runs on it, whatever
  the path names by then, as Linux's `open` finds the inode first.
- **Neither.** Requests that touch no bytes, size or offset (`Chmod`,
  `Utimens`, `Rename`, `Unlink`, `Link`) are served at once. So is
  `Image`, because a spawn must never wait on another client's transfer:
  with a write in progress on the file it answers `ETXTBSY`, as Linux
  answers an exec of a file open for writing, and otherwise it is served,
  as a read that changes nothing.

**No writer starves, and the order is arrival order.** Each file keeps one
queue of held requests in the order they arrived. A request is admitted at
once only when nothing is queued ahead of it and its side is free: a read
when no write is running, a write when nothing at all is running. Otherwise
it joins the queue. So once a write is waiting, a new read queues behind it
instead of joining the reads already in, and a stream of readers cannot hold
a writer off. When the lock is released, the server admits from the head of
the queue: a write alone, or else every read up to the next queued write,
which then run together. The pieces of a transfer already admitted are
never held; they belong to the side it holds.

**A transfer's messages.** Two transfers can be in flight on one
description at once (two processes that share it after a spawn, as
`{ a & b; } > file` does, or later two threads of one process), and the
core posts `Begin` and sends its pieces without waiting, so every piece
names its transfer. A transfer is named by its **key**: the sender's kernel
pid, which the kernel stamps on every message and no process can forge,
together with a one-byte **token** the client chooses, which only has to
be unique among its own transfers in flight. The pid makes keys unique
across every process sharing the connection without their coordinating,
and the token lets one process have several (the core uses token 0 while
M6's I/O runs on one thread; with threads, each thread's index).
- **`Begin`.** The core opens a transfer with `Begin(direction, total,
  token)`, and for `pread` and `pwrite` an explicit start, which it posts
  and keeps the claim of. The direction is the client's to say, since an
  `O_RDWR` description can do both and the two take different sides of the
  lock. The server refuses, with `EINVAL`, a `Begin` whose key is already
  held by a transfer open or queued on that description. When `Begin` is
  admitted the server fixes the transfer's range as above, keeps `Begin`'s
  obligation open for the transfer's life, and answers it at the end with
  the count moved.
- **Pieces.** The core then sends the pieces back to back, each a plain
  `Call` of up to 8 KiB, a `Read` or `Write` that carries the transfer's
  token, with no offset of its own. The server looks the piece up by its
  key (the stamped pid and the token): a piece whose transfer is admitted is
  placed after the transfer's last, inside its range; a piece whose
  transfer is still queued waits with it, in order behind it; a piece whose
  key names no transfer open or queued on that description (never begun,
  already ended, abandoned, or another process's token, which under its own
  pid is a key it does not hold) answers `EINVAL` and moves nothing. A
  piece that answers short (end of file, `ENOSPC`) ends the transfer.
- **Release.** A transfer releases its side of the lock, and its key, at its
  last piece, at a piece that answers short, and when the client abandons
  it: the server watches `Begin`'s claim, so the client's death, or a client
  that drops the claim, ends the transfer at once (the abandoned level that
  ends a held read in `ttyd`). The bytes a dying writer's pieces placed
  stay, as a write cut short by a fatal signal stays on Linux.
- **Bounds and reuse.** A key is free again the moment its transfer is
  released, and the core's next transfer reuses token 0. Kernel pids are
  never reused, so a key can never name a transfer of a process that has
  ended. The transfers a server tracks on one description are bounded by
  the posted `Begin`s holding them, each of which keeps one slot of its
  client's ring until it is answered, so by the connection's ring
  (`PIPE_INFLIGHT`); a token is one byte, so one process can have at most
  256 keys on a description.

Why the key is the client's and not an id the server answers at admission:
an admission id would need `Begin` answered when it is admitted, but the
server keeps `Begin`'s obligation open for the transfer's life to see the
client abandon it, and one request has one answer. A second, posted request
to hold the claim after the id came back would leave a window in which a
client that died held nothing the server could watch, and the transfer
would never be released. It would also cost a round trip before the first
piece. The stamped pid gives the uniqueness across processes that a token
alone could not, and makes a piece unforgeable: no process can place bytes
in another's transfer.

So reads and writes over 8 KiB are whole against everything else on the
file, appends and truncates are ordered with them, and reads never see a
range half-written.

**Why a stall is a small risk.** Every M6 POSIX process transfers through
the core, which sends the pieces back to back and parks between them only
for the server's own reply. The pieces are plain calls, as writes are, so no
signal ends one, and the core takes signals in `finish`, after the transfer
(and M6 has no stop signals, Section 3.8). A process killed mid-transfer
releases the file at its death. What remains is a client that writes its own
requests, posts `Begin` and stops: any process that holds a description of
the file can, a POSIX process included, since its C code can trap into the
kernel directly. A stalled read holds off the file's writers, and a stalled
write holds off everything on the file. What bounds it in M6:
- it stalls only a file it holds a description of, and only that file's
  byte traffic: `Image`, the namespace and every other file go on;
- it ends when the client dies, so `kill -9` of the holder frees the file;
- M6 is single-user, and every POSIX process already has the authority to
  end every other (the permissions paragraph below), so a stall gives it no
  power it lacked.

M6 accepts that risk. A permission model, when it comes, brings the bound
with it: a hold the server ends after a limit of its own, which no case
asserts.

**The cost**: per-file state in tmpfs and imagefs (the reads running, the
write running, each open transfer's range, position and `Begin`
obligation, and the queue of held requests, each in its own client's ring
slot and so bounded by the clients' rings), and two pieces of `nsproto`:
the `Begin` op and the token on a piece's `Read` or `Write`. A long transfer
costs one request more than its pieces (`Begin`), and one trap more in the
client, which resolves `Begin`'s claim at the end.

**The servers.**

- **`namespaced`**: mounts only, no tree of its own beyond the mount points.
  It reads a path's area to match it, and never sees file data.
- **imagefs**: the read-only image archive (Section 6.4), given by root as a
  `Memory` and mapped once read-only; indexed at start-up. Writes answer
  `EROFS`. It answers `Image` from a cache keyed by file alone, since its
  files never change. Every request on it takes the shared side of the
  file's lock, so its lock only fixes each read's range as it starts, which
  keeps two readers of one description disjoint; a write `Begin` answers
  `EBADF`, since no description of it is open for writing.
  Its `Statfs` answers the archive's real block and file counts, never
  zeros.
- **tmpfs**: files and directories in its own memory (its heap pool), with
  hard links. A file unlinked while open lives until its last description
  closes: toysh keeps here-documents exactly so (`mkstemp`, `unlink`, write,
  `lseek`). It keeps a per-file write generation, bumped on every `Write`
  and `Truncate` and settable by no client, and its `Image` cache drops a
  file's `Memory` when the generation moves (finding 2). It keeps each
  file's readers-writer lock as above: the reads running, the write running,
  the open transfers and the queue held behind them; and `Image` of a file
  with a write in progress answers `ETXTBSY`.
- **devfs**: `null`, `zero` and `urandom` (through `RandomFill`), an empty
  `/term` for ttyd's mount, and `console` and `tty`, alias nodes it forwards
  to ttyd's `/0` (Section 3.7, and question 7). A path that continues past a
  node that is not a directory (`/dev/null/x`) answers `ENOTDIR`, as
  `nscore`'s resolution answers it in every server. Its nodes are not
  regular files, so `Begin` answers `EINVAL`, as it does in `ttyd` and
  `piped`.
- **ttyd** (Section 3.7) is a namespace server too: its tree is its
  terminals, `/0` in M6.

**`Image` and the execute bit** (finding 1). A spawning parent asks a
file's own server for its image through the description it opened, and
passes the `Memory` to `procd` (Section 3.6). imagefs and tmpfs refuse
`Image` with `EACCES` for a file whose mode has no execute bit, or through
a description not opened `O_EXEC`, so the parent, which reads no mode bits
itself, relies on the file's server for the check. The backend always
opens an executable `O_EXEC`, so the second refusal is reached only by a
client that writes its own requests, which is how its case reaches it.

**Permissions.** M6 is single-user: every process is uid 0. Modes are stored
and reported, and enforced only where a program would notice their absence:
the execute bit at `Image`, `EROFS` on imagefs, directory-ness. A permission
model is a later milestone.

**The shared core.** Path reading and splitting, the canonical-path check,
the mount table and longest-prefix match, forwarding with its offset,
covered names and the `Covers` exchange, held lookups and `ENXIO`, the
description connections and their Waiter attachments, the area copies with
the length query and the offset checks, `NoArea` as "drop the request", and
the reply framing are the same in every namespace server, so they are one
hosted library, `nscore`, with a fake transport that models areas and hosted
tests; each server adds its tree. The fake transport models both outcomes
of a bad area, as the kernel decides them: a server's op outside what was
lent fails the test (the kernel would end the server), and a client's
broken area answers the server `NoArea` with the client marked ended.

### 3.4 Bulk data: message areas

A message body is 128 bytes, so a 4 KiB read cannot ride one. M6 moves paths
and file data by **message areas** (SO-265): a request lends up to
`PIPE_MSG_AREAS` (2) ranges of the client's own memory, each `Read` (the
server may read it) or `Write` (the server may write it) and each at most
`PIPE_AREA_LEN_MAX` (4096) bytes; a longer area is refused at the send. The
server, holding the request's obligation, has the kernel copy between an
area and its own memory, one op lying inside one area. The kernel stages
nothing and copies once, from one process's memory to the other's. So a
request moves at most 8 KiB, and anything longer is a loop in the core. The
count of areas is one constant, `PIPE_MSG_AREAS`: the core sizes every lend
and every split below by it, so raising it changes how many pieces a request
carries and nothing else in M6.

| call | areas the backend lends |
|---|---|
| `read`, `pread` | the caller's buffer, one `Write` area up to 4 KiB, two adjacent halves up to 8 KiB (`pread`'s offset in the body); a longer `read` is one request per 8 KiB |
| `getdents64` | as `read`, with the count clamped to 8 KiB: one request, which POSIX allows to answer short |
| `write`, `pwrite` | the caller's bytes, one `Read` area up to 4 KiB, two up to 8 KiB; a longer `write` is one request per 8 KiB |
| `readv`, `writev` | `PIPE_MSG_AREAS` vectors a request, one direction, each at most 4 KiB; a longer vector is lent in 4 KiB pieces, as `read` and `write` split their buffers. A `writev` of at most `PIPE_BUF` bytes is gathered into one buffer first, so a pipe write that must be atomic is one area |
| a path op | the path, one `Read` area (`PATH_MAX` is 4096, so a path is never split); `rename` and `link` two |
| `stat` and `fstat` | none: the stat record fits the reply's body |
| `posix_spawn` | the spawn block (argv, envp, the cwd and the fd metadata), 8 KiB a message in two `Read` areas: `SpawnBegin`'s, then `SpawnArgs` continuations (Section 3.6) |

**How a long transfer loops.** By the kind the fd table keeps (Section 3.2):
- a `read` of a regular file loops until the count is met or a request
  answers short (end of file), as one transfer when it is longer than
  8 KiB (below);
- a `read` of a pipe, a terminal or a character device stops after the
  first request that answers anything, so a reader is never held for bytes
  nobody has written. **M6 differs from Linux here:** a pipe `read` of 64
  KiB on Linux answers everything the pipe holds, up to the count, while M6
  answers at most 8 KiB, one request's worth, even when more is waiting.
  POSIX allows it: `read` may answer fewer bytes than asked whenever fewer
  are available in one go, and every reader of a pipe already loops on a
  short count (musl's `fread` does, and so does toybox's `readall`);
- a `write` loops until every byte is written or a request answers short
  (`ENOSPC`, a non-blocking pipe that filled), and the count so far is the
  answer; to a regular file, one longer than 8 KiB is one transfer
  (below).

**Regular-file transfers over 8 KiB hold the file's lock** (ruled, question
18). POSIX requires a regular file's `read`, `write`, `readv`,
`writev`, `truncate` and the rest to be atomic with respect to each other,
shared offsets included (XSH 2.9.7), and an `O_APPEND` write to have no
intervening file modification between setting the offset and writing. A
transfer of at most 8 KiB is one request, which the server handles whole. A
longer one on a regular file is a transfer of Section 3.3:

1. The core posts `Begin(direction, total, token)` on the description,
   with the explicit start for a `pread` or `pwrite`, and keeps its claim;
   the token is 0, the one I/O thread's.
2. It sends the pieces back to back, 8 KiB a plain `Call`, each carrying
   the token; the server finds the transfer by the token and the pid the
   kernel stamped, and places each piece after the transfer's last, from
   the start it fixed when it admitted `Begin` (the offset, the explicit
   start, or under `O_APPEND` the file's end). A piece whose `Begin` is
   still queued waits with it, so another process's transfer on the same
   description never takes it. A piece that answers short ends the loop
   with the count so far.
3. It resolves `Begin`'s claim, whose answer is the count moved, or the
   errno that refused the transfer (`EBADF`, `EINVAL`).

The file's readers-writer lock (Section 3.3) keeps it whole: reads share
the file, each with its range fixed when it starts, and a write waits for
the reads in progress and then holds everything else on the file, from any
description or by path, until it ends. So `{ a & b; } > file`, whose two
commands share stdout's description after the spawn, two `>>` opens
appending to one file, a truncate by another description or by path, and
two readers of a shared description each see the other's transfer whole,
before or after, and no read sees a write half done. Such transfers are
ordinary: musl's `fwrite` hands a write longer than the room in its buffer
to `__stdio_write` as one `writev` of the whole of it (`__fwritex`,
`src/stdio/fwrite.c`), and toybox's `sort` writes each line whole. Pipes,
terminals and devices take no transfer (their servers answer `Begin` with
`EINVAL`), and `PIPE_BUF` (4096, one area) keeps the pipe rule.

**What remains** is narrow: a client that writes its own requests can post
`Begin` and stop, stalling the byte traffic of a file it holds a
description of until it dies (Section 3.3 says what bounds it, and that M6
accepts it). The answer that removes multi-request transfers altogether is
larger areas through SO-268's restartable copy, which would carry a whole
transfer in one request; it is not on M6's path.

Data of at most about 120 bytes may ride the body instead, which saves the
server a trap: a short `write` to the terminal, a `read` of a typed line.

What this gives M6, against a window per server: no per-process setup, no
grant rows for areas on either side, any number of requests in flight to a
server, and no time-of-check gap, because an area copy is the server's
private copy and nothing is read twice from memory the client can still
write. The kernel keeps each lent area in the exchange as a `UserAddr`, a
length and an access, never a translation; each copy op translates the
client's range afresh against its grant record (`GrantRecord.checked`, into
a `KernelSpan`) and copies through the cross door, `copy_across`, which
holds each span to its record's map generation (`map_gen`), all inside one
hold of the kernel lock.

**Lifetime.** The lent bytes are the caller's buffer, which the backend's
call holds until the exchange ends: a blocking `Call` returns only then (the
kernel holds its reply buffer as a `HeldSpan`, `ThreadSlot.wait_buf`, and
asks it for its current form at the reply), and a call ended by a signal
(Section 3.8) takes its answer or drops its claim before a handler runs, after
which the server's next copy answers `PeerClosed` and the buffer is the
caller's again. So no lend stands while a handler runs, and a handler that
leaves by a jump leaves none behind. The backend never gives a claim away, so its
lends end only by the reply or the drop.

**Bad memory ends the client; M6 has no `EFAULT`.** A pointer handed to
`read`, `write` or any call that lends it is lent as is, and the kernel
judges it:

- **At the send**: an area the process's grants do not cover for its
  access (unmapped, read-only for a `Write` area, executable, or running
  out of its row) ends the process there with `BadBuffer`, and no request is
  made. A path the process does not own ends it earlier, at the C boundary's
  scan for the NUL (a memory fault).
- **Later**: memory the process breaks while a request is out ends the
  process with `BadBuffer` when a server's copy finds it gone. No handler
  runs while one is out (Section 3.8), so in M6 only a mistake of the
  backend's own does that. The server's op
  answers `NoArea`, and so does every later op on that process's requests
  until its end is made.

POSIX leaves an invalid buffer undefined (`EFAULT` is a "may"), and `procd`
reports either death as `SIGSEGV` (Section 3.6), as Linux does for a bad
pointer a program dereferences itself. The end is the kernel's doom, not a
signal: a `SIGSEGV` the process catches or ignores changes nothing, its
handler never runs, and the same holds for a memory fault the process makes
itself. Linux would run such a handler; no program M6 carries installs
one. The backend's own lends must stay
within `PIPE_AREA_LEN_MAX` and use the access the call needs: a mistake
there is the process's `BadArg` or `BadBuffer` too, and its cases hold each
call shape's lends (Section 6.6).

**A server's side.** `NoArea` means the client's lend is over through
nothing the server did: the client gave its claim away, or broke its memory
and is being ended. The server drops the request: it stops copying,
releases what it set aside for it (a `piped` write's reserved room, a
`procd` spawn's record and handles, an `Open`'s new connection), answers
the obligation `EIO` (a client being ended never reads it), and does not
count or log it as a failure of its own. `PeerClosed` and `Revoked` at a
copy mean the same "drop it". Because a server's own bad offset or length
now ends the server, every server checks its area ops against the lengths
it was given or asked (Section 3.3), and every server copies before it
commits: a `Readdir` cookie, a `Read`'s offset or a pipe's ring advances
only after the copy that delivers it succeeded.

### 3.5 Pipes: `piped`

**A POSIX pipe has no name, so it is not the namespace's.** M6 serves pipes
from a small service of their own, `piped`, through the same description ops
a file has (`Read`, `Write`, `Fstat`, `SetFlags`, `Poll`), so the backend
treats a pipe end as any other fd. Every POSIX process has a connection of its
own to `piped`, which `procd` makes at the spawn as it does the one to
`namespaced`. `pipe2()` is one `MakePipe` call on it;
`piped` makes two connections, the read end's and the write end's, and
replies with both inlets. The pipe's buffer (64 KiB) is in `piped`.

- A `read` of an empty pipe is held: `piped` keeps the obligation and answers
  when data arrives, as the UART driver holds a `Read` today.
- A `write` to a full pipe is held the same way. A write of at most
  `PIPE_BUF` (4096 bytes) is one area, copied into the buffer whole or not
  at all in one area op, so writes from several writers never interleave
  below that size. A longer request (up to 8 KiB, two areas) may be taken
  in part: `piped` answers the count it took, and the core's loop sends the
  rest (Section 3.4).
- **Copy, then commit.** `piped` copies a writer's area into the free part
  of its buffer and only then advances the ring, and copies out to a
  reader's area before it consumes the bytes. A copy that answers `NoArea`
  (the client broke its memory, and is being ended) or `PeerClosed` leaves
  the pipe exactly as it was: the request is dropped, its reserved room
  released, and the bytes stay for the next reader. A held request is the
  case to watch: the client can break its memory while `piped` holds the
  obligation, and the held copy, when room or data arrives, is what finds
  it.
- Every area op is held to the lengths the request's meta gave, so no
  client's numbers can make `piped` fault itself.
- **End of file is the kernel's.** When every holder of the write end has
  closed, in any process, the write end's inlet column reaches zero, and
  `piped`'s attachment on its outlet delivers peer-gone; held reads are then
  answered with what is left, then 0. When every reader has gone, writes
  answer `EPIPE` and the core raises `SIGPIPE` in its own process.

**Why a service of its own, and not tmpfs.** Both would work: tmpfs already
has memory and descriptions. A separate `piped` wins on three counts. A
shell makes a pipe for every `|`, and a pipe's traffic is the hottest data
path in a pipeline, so it should not queue behind file I/O in tmpfs's one
serve loop. Its accounting is its own: each pipe is two connections charged
to `piped`'s `Pipe` row, which root sizes for pipes alone. And it is small
and has no tree, so it is easy to test exhaustively. Named FIFOs, later,
are tmpfs nodes whose `Open` tmpfs forwards to `piped` with the FIFO's id,
the same forwarding a mount uses, so the two designs meet without either
growing the other's job.

**Why not a raw kernel pipe per POSIX pipe.** A kernel connection already has
the right close semantics, but its messages are 128 bytes and its ring 16
slots: a 4 KiB write would be 32 posts, each followed by a release of the
claim, and the reader would take and release 32 obligations, about 128 traps
for 4 KiB against about 6 through `piped`. A byte ring in shared memory per
pipe would be fast but needs a reader's Waiter on a doorbell Event, and an
object can be attached to one Waiter only, which breaks for a pipe end two
processes hold. `piped` keeps POSIX semantics whole (`PIPE_BUF` atomicity,
several readers and writers, `poll`) for two copies of the data per
transfer, both the kernel's: the writer's buffer into `piped`'s, and that
into the reader's.

### 3.6 The process server `procd`

**What it holds.** The spawner's System rights, delegated by root (Section
6.5): root's System set less `Shutdown`, `Console` and `EntropyAdd`,
`ProcessCreate` and `Mint` among them; a user RAM pool, whose allocations
carry no `Physical`; the RTC's window, until it has read the clock offset;
inlets to `namespaced` (to open the first programs and their terminal,
`/dev/console`, and to hand each process's own connection over) and to
`piped` (for the latter); the Process handle of every POSIX process it made, each
attached to its Waiter before its start so it learns every death; and, per
process, the inlet of the process's signal pipe, the outlet of its
`procproto` connection and its spawn right (below). How many of each it
holds, and its quota rows, is `procd`'s budget, below.

**Pids.** `procd` assigns POSIX pids from its own counter, starting at 1 for
the first program it runs, and maps each to the kernel's pid. A pid is
assigned once `ProcessCreate` has made the process, and the parent learns it
only once the child has started; a spawn that fails before then shows none,
and nothing reserves a pid in advance (finding 4).
`pid_t` is 32 bits, so the counter refuses to wrap rather than reuse a pid
while a process or zombie holds it. Servers go on keying clients by the
kernel pid every message carries; `procd` alone translates.

**The tree.** `procd` records each process's parent, process group and
session: inherited, or set by a spawn's `SETPGROUP` and `SETSID` attributes
(the `setpgid` and `setsid` calls, recorded as asked, are made by nothing in
M6's toybox). A process whose parent dies is re-parented to pid 1, and
`procd` reaps orphan zombies itself. A `Wait` reaps the child it answers only
once its reply has landed: one that went to a claim already let go, by a
caught signal (Section 3.8), leaves the child a zombie, with its status, for
the next `Wait` that matches it. When pid 1 ends, `procd` ends with its
status, and root's plan stops the machine (`on-exit = "shutdown"`). An exec
in pid 1 is not pid 1 ending (below).

**The spawn right.** `procd` keeps one bit more for each process: whether
it may spawn. A `SpawnBegin`, of a spawn or an exec, from a process without
it answers `EPERM` with its carried handles released, before its meta is
judged or anything is allocated; the bit never comes back, so such a
connection never holds a half-built spawn. A child takes its parent's bit
unless the parent drops it for that child with `SpawnBegin`'s
`FLAG_NOSPAWN`, so no child gets a bit its parent lacks, and the child's
own children inherit the drop. An exec keeps the caller's bit, and
`FLAG_NOSPAWN` beside `FLAG_EXEC` is `EINVAL`. The image decides where the
bit starts: the programs `procd`'s build input names (Section 6.4), which
it launches at its start, the shell among them, start with it, and so does
a child spawned on a connection no process owns, which the image gave a
launcher. So everything launched from the shell may spawn unless an
ancestor dropped the bit.

The backend sets `FLAG_NOSPAWN` from `posix_spawnattr`: the overlay's
`posix_spawnattr_setflags` stands in for musl's and admits
`POSIX_SPAWN_NOSPAWN_NP` (256, past musl's eight flags, declared in the
overlay's `sos_spawn.h`), and its `posix_spawn.c` carries the flag into the
core's `SpawnAttrs.no_spawn`, which a native caller sets directly; no
environment is involved. The spawn record tells a process its own bit
(`RECORD_NOSPAWN`), so the core answers `EPERM` to its spawn or exec before
it plans anything (an `addopen` opens in the parent, and can create or
truncate a file), and `procd` refuses a client that writes its own requests
all the same.

The answer is `EPERM` and not `EACCES` because the refusal is about the
caller, not the file. `EACCES` is the file's answer (its execute bit, a
directory's search), which the core's `PATH` search remembers and goes past
(step 3 below), so every entry would be opened and tried and the caller
told the file is not executable; `EPERM` says the operation is not
permitted.

**`procproto`**, on each process's own connection:

| op | carries | answers |
|---|---|---|
| `SpawnBegin` | the executable's image, the `Memory` its file's server answered the parent's `Image` with (a carried handle); flags (exec or spawn, and `FLAG_NOSPAWN`: the child starts without the spawn right); the child's state (process group, new session, blocked set, ignored set, umask, and for an exec the real-time timer's time left and interval); the spawn block's length, argv and envp count and fd count; the block's first 8 KiB as one or two `Read` areas. The block holds argv, envp, the cwd and each planned fd's number, kind and, for a directory, its absolute path | status |
| `SpawnArgs` | the block offset it continues at; the block's next 8 KiB as one or two `Read` areas | status |
| `SpawnFds` | up to four fd inlets per message with their fd numbers | status |
| `SpawnGo` | for an exec, the caller's pending set | the pid, or an errno; nothing to a successful exec, whose caller `procd` ends |
| `Wait` | a pid or group, `WNOHANG` | held until a matching child has ended: its pid and Linux status word |
| `Kill` | pid, process group or `-1` (every POSIX process but the caller, as on Linux), signal | status |
| `SetPgid`, `SetSid`, `GetPgid` | the words | status, or the id |

Each process has its own connection because `Wait` is held: a held exchange
occupies a ring slot until a child dies, and a shared ring would let one
waiting process starve another's requests.

**`posix_spawn` is one exchange with `procd`.** Nothing runs on the child's
behalf in the parent's image, nothing returns twice, and no state outlives
the call. The overlay's `posix_spawn.c` reads musl's file-action list and
attribute block (the internal layouts of `src/process/fdop.h` and
`include/spawn.h`) into an array in the order the actions were added, and
calls `sosposix.linux`'s `__sos_posix_spawn` with the path, a search flag
(set when `__fn` is musl's `__execvpe`, as musl's own `posix_spawnp` sets
it), the `PATH` of the parent's environment (read with musl's `getenv`, as
`__execvpe` reads it), the array, the attributes, argv and envp. The front
end turns the array and the attributes into the core's `SpawnAction`s and
`SpawnAttrs` and calls the core's `spawn`, which reads no `environ` of its
own. A process without the spawn right (its record's `RECORD_NOSPAWN`)
answers `EPERM` there, before step 1, so a refused spawn opens, creates
and truncates nothing. Otherwise the core, in this order:

1. **Bounds argv and envp.** Each string counts its bytes, its NUL and one
   pointer (8 bytes), and each vector one pointer more for its terminator,
   which is how toybox counts (`environ_bytes`, `xargs`, `find -exec +`).
   The sum may be at most `ARG_MAX`, 131072, which is exactly what musl's
   `sysconf(_SC_ARG_MAX)` answers, so a program that sizes its commands from
   `sysconf` is told the backend's real bound. Past it the spawn answers
   `E2BIG`, before anything else happens.
2. **Plans the child's fds and cwd, once for the call** (findings 9 and 10).
   The plan is a value local to the call: a copy of the parent's fd table,
   each entry with its `FD_CLOEXEC` flag, and the parent's cwd, which the
   actions then edit in order. `addclose` drops an entry (an fd that is not
   open is ignored, as musl's child ignores that `close`'s error);
   `adddup2` copies an entry to the target number with `FD_CLOEXEC` clear
   (onto itself, it only clears the flag), and `EBADF` if the source is not
   open; `addopen` opens the path in the parent, through `namespaced`,
   relative to the plan's cwd at that point, and puts the new description at
   the number; `addchdir_np` and `addfchdir_np` set the plan's cwd, checked
   with a `Stat` as `chdir` is. Then the entries still marked `FD_CLOEXEC`
   are dropped, as an exec drops them. The parent's own table never changes.
   An action that fails ends the spawn with its errno before `procd` hears
   of it. The plan's cwd and its fd records, with each directory's path,
   must fit `SPAWN_META_MAX` (64 KiB), and a plan that does not answers
   `ENOMEM` before anything is sent.
3. **Finds the executable, relative to the plan's cwd, and asks for its
   image.** A path with a `/`, or any path without the search flag, is
   opened through `namespaced` with `O_EXEC`, a relative one against the
   plan's cwd, as musl's child resolves it after the actions; the lookup
   walks the chain to imagefs or tmpfs, which answers the file's
   connection. The core sends `Image` on it, and the file's server answers
   a `Memory` holding the file (Section 4.1) once its execute-bit check has
   passed (finding 1), or `ETXTBSY` while a write to the file is in
   progress; the description is released once `Image` has answered. With
   the search flag, the `PATH` the front end passed (the parent's
   environment's, never `envp`'s) is tried entry by entry, a relative entry
   against the plan's cwd: `ENOENT` and `ENOTDIR` go on to the next,
   `EACCES` (at the open or at `Image`) is remembered and goes on, and any
   other error ends the search. The first entry whose `Image` answers a
   `Memory` is the executable, and the request is sent once, with that
   image and the one plan; if no entry does, the answer is `EACCES` if an
   entry gave it, else the last error.
4. **Computes the child's state from the attributes.** The blocked set is
   `SETSIGMASK`'s mask, else the parent's current set. A caught signal
   becomes default, as at any exec; an ignored one stays ignored unless
   `SETSIGDEF` names it. The process group is the parent's, or with
   `SETPGROUP` the group named (0 makes a new group the child leads, and a
   group outside the parent's session is `EPERM`); `SETSID` makes a new
   session and group the child leads. The umask is the parent's. `RESETIDS`
   holds trivially, every process being uid 0. `SETSCHEDPARAM` and
   `SETSCHEDULER` are accepted and ignored, as `USEVFORK` is (musl's setters
   for the scheduling values themselves answer `ENOSYS`).
   `POSIX_SPAWN_NOSPAWN_NP` starts the child without the spawn right
   (`SpawnAttrs.no_spawn`, above).
5. **Sends the request**: `SpawnBegin` with the executable's image, the
   state and the spawn block's first 8 KiB; a `SpawnArgs`
   for each further 8 KiB of the block; `SpawnFds` with a minted sibling of
   each planned inlet at its child-side number, four to a message;
   `SpawnGo`, whose reply is the pid or the errno. The ops are one request
   split only because a message lends at most two 4 KiB areas
   (`PIPE_MSG_AREAS`, `PIPE_AREA_LEN_MAX`) and carries at most four handles
   (`PIPE_MSG_HANDLES`); the core sends them back to back from the one
   function, in the order below.

When the call ends, whatever its answer, the descriptions opened for the
plan are released, so a child holds the only reference to each.

**What the child's fd table gets** (the review's question 2). `SpawnFds`
gives the inlets, and the spawn block gives, per fd, its number, its kind as
the server reported it at open, and for a directory its absolute path, which
nothing else could recover and `openat` and `fchdir` need (Section 3.2).
`procd` copies the block into the spawn record as its pieces come, and the
child's start-up builds its table from the two. Every inherited fd's
`FD_CLOEXEC` is clear, since an exec drops the ones that were set; the
status flags (`O_APPEND`, `O_NONBLOCK`) and the offset are the
description's, kept by its server, so the child shares them by holding the
connection.

`posix_spawn` then answers 0 and the pid, or the errno: `EPERM` (the caller
may not spawn), `E2BIG`, `ENOENT`, `EACCES` (finding 1's execute-bit
check), `ETXTBSY` (a write to the file in progress), `ENOEXEC` (a file that
is not an sosimg), `ENOMEM`, `EBADF`, `EAGAIN` (evicted at `procd`'s cap,
or `procd` answering for `PROCS_MAX` processes, both below), or what an
`addopen` answered. A failed spawn
leaves no child, so nothing is left to reap. M6's backend supports every file
action musl defines, `addopen` and the two `chdir` ones included, because
each is a few lines over what the backend already does for `open` and
`chdir`; the patched toybox uses `addclose`, `adddup2` and `addopen`
(Section 6.4).

**What `procd` does with it**, once `SpawnGo` has found it answering for
fewer than `PROCS_MAX` processes (its budget, below; `EAGAIN` otherwise):

1. Take the executable's image: the `Memory` `SpawnBegin` carried, which
   the parent had from the file's server, cached there, so spawning
   `toybox` again costs the parent one round trip and no copy (Section
   4.1). `procd` held it to its kind and rights when it arrived (a `Memory`
   with `Map` and `Transfer`, read from the handle's word; the misuse table
   below), so no map or `ProcessCreate` through it can be the
   `AccessDenied` fault in `procd` (spec §2.7). `procd` makes no call to a
   server a client chose: a connection a client names could lead to a
   server that never answers, and `procd` serves every process on one
   thread. A client that writes its own requests may pass any `Memory` it
   can map, which gains it nothing: it could write the same bytes to a
   tmpfs file, mark it executable and spawn that.
2. Size the destination from the sosimg header (`imgformat`), allocate it
   from the user pool, and `ProcessCreate(image, destination)` with no
   ceiling source; assign the pid. A header that sizes no destination is
   `ENOEXEC`, and so is the create's `BadImage`; the create judges the
   image from its own copy of the header (spec §8), so bytes changed under
   `procd` after it read them cost only the spawn. `procd` holds the pool
   with `Map` and `MapWrite`, so the destination carries the `MapWrite` the
   create asks of it (spec §2.7); an allocation reads zero (spec §2.5), so
   `procd` clears nothing it allocates.
3. Set the child's quota rows (`procd`'s budget, below: a `Timer` row of
   two among them, for the backend's interval timer and a timed `poll`'s
   Timer, which can be live at once, and an `Attachment` row for its signal
   thread and a `poll` of every fd with its Timer), narrow its
   ceilings, set its band map (Normal below every server's), record its
   group and session, create its `procproto` connection and its signal pipe
   (`PipeCreate` twice), give its System sibling with an ordinary child's
   rights, never `procd`'s own (`CHILD_SYSTEM`, the tags below), its own
   connections to `namespaced` and `piped` (`PipeCreate` twice more, through
   the child's Process and charged to it, each serving end handed over with a
   `Serve` on the image's connection to that server; one refused is the
   spawn's `EAGAIN`, with nothing started), a sibling of the
   user pool (`Allocate | Map | MapWrite | Transfer | Mint`, no `MapExecute`, no
   `Physical`), the spawn record (the half-built spawn's `Memory`, which
   holds the block the parent's messages filled, completed with the signal
   state, pids and the clock offset), the fd inlets the parent sent, the inlet of its `procproto` connection and the outlet
   of its signal pipe, each under its tag (below). The executable's image
   is released once `ProcessCreate` has answered.
4. Attach the child's Process handle to its Waiter, then `Start` it, and
   answer `SpawnGo` with the pid. A launcher attaches a child before it
   starts it (spec §2.2), and only the handle `ProcessCreate` answered
   carries `ProcessRight.Wait` (spec §2.7), so no other holder can attach
   the child; `procd` reads its end through the same handle's `Death`.

A failure at any step answers `SpawnGo` with the errno; a process already
created is killed and released before the answer, and its pid is never
shown.

**The spawn record** (finding 17) is one `Memory` from the user pool, which
`procd` allocates at `SpawnBegin` at `RECORD_HEADER_BYTES` plus the block's
declared length, fills as the block's pieces come, completes at `SpawnGo` and
gives the child. Its layout is `procproto`'s, beside the block's:
`procproto.record` holds the header's writer and reader and the table of
tags, and `procproto.block` the block's, with a reader that allocates nothing
(`BlockView`) beside `parse_block`, so the child's start-up, which may not
allocate, reads the record with the code `procd` and the tests use.
Little-endian, as the block is:

```text
offset  bytes      field
 0      4          version u32: RECORD_VERSION
 4      4          flags u32: RECORD_EXEC when the image replaces a caller;
                   RECORD_NOSPAWN when the process may not spawn
 8      4          pid i32: the process's POSIX pid
12      4          ppid i32: its parent's pid, 0 for none
16      4          pgid i32
20      4          sid i32
24      4          umask u32, at most 0o777
28      4          block_len u32: the block's bytes, at most BLOCK_MAX
32      8          blocked u64: the blocked set
40      8          ignored u64: the signals whose disposition is ignore
48      8          pending u64: with RECORD_EXEC, the caller's pending set
56      8          timer_left u64: with RECORD_EXEC, nanoseconds to the
                   real-time timer's next expiry; 0 for none
64      8          timer_interval u64: with RECORD_EXEC, its interval in
                   nanoseconds; 0 for a one-shot
72      8          clock_offset i64: nanoseconds from the monotonic clock to
                   the realtime one
80      block_len  the spawn block, byte for byte as the parent sent it
```

`RECORD_HEADER_BYTES` is 80, so a record is at most 80 bytes more than
`BLOCK_MAX`. A signal set holds signal n at bit n - 1, as `SpawnBegin`'s
words and Linux's sigset do. The dispositions cross as the ignored set alone:
a caught signal becomes default at every spawn and exec (step 4 of the
core's spawn, above), so every signal the set does not name starts at its
default. Without `RECORD_EXEC`, `procd` writes the pending set and both timer
words as zero and the start-up reads none of them. The realtime clock is the
monotonic one plus `clock_offset`, which `procd` computes once from the RTC
at its own start (Section 3.9).

`procd` copies each piece of the block to `RECORD_HEADER_BYTES` plus the
piece's offset, and writes the header at `SpawnGo`, once the pid, the group
and the session are known, so the block is never moved or rewritten. The
record is an allocation, so every byte `procd` does not write, the last
page's tail past the block among them, reads zero (spec §2.5): it holds
nothing an earlier holder of the memory left, and `procd` clears none of
it.

**The version word.** `RECORD_VERSION` changes with any change to the header
or to the block's layout. The reader refuses, each by its field, a record of
another version, a `block_len` past the bytes or above `BLOCK_MAX`, a pid,
group or session below 1, a parent below 0, a umask above `0o777`, a flag it
does not know, and a blocked or ignored set that holds `SIGKILL` or
`SIGSTOP`; then it holds the block to its layout as `parse_block` does.
`procd` and the backend are built from one tree into one image, so a refused
record is a skew between the two, and the start-up panics, naming the field,
rather than guess.

**The tags.** `procd` gives a child its handles under these tags, which
`procproto.record` names, and starts it with `TAG_SYSTEM`, so the System
sibling's word is the child's boot word:

| tag | name | the handle | rights it keeps | the start-up |
|---|---|---|---|---|
| 1 | `TAG_SYSTEM` | the System sibling, an ordinary child's (`CHILD_SYSTEM`) | `ProcessSelf`, `ClockGet`, `Random`, `Transfer` | needs it |
| 2 | `TAG_RECORD` | the spawn record | `Map` | needs it |
| 3 | `TAG_POOL` | a sibling of the user pool | `Allocate`, `Map`, `MapWrite`, `Transfer`, `Mint` | needs it |
| 4 | `TAG_NAMESPACE` | the inlet of the process's own `namespaced` connection | `Post`, `Wait` | keeps it |
| 5 | `TAG_PIPED` | the inlet of the process's own `piped` connection | `Post`, `Wait` | keeps it |
| 6 | `TAG_PROC` | the inlet of the process's own `procproto` connection | `Post`, `Wait` | keeps it |
| 7 | `TAG_SIGNALS` | the outlet of the process's signal pipe | `Take`, `Wait` | keeps it |
| 256 + n | `TAG_FD` + n | fd n's inlet, for each fd record of the block (n below `FD_ROOM`) | as carried | needs each the block names |

`TAG_FD` is 256. `CHILD_SYSTEM` is the System set the stock root gives an
ordinary child in an image that names a console, and the backend spends
each right of it but `Transfer`: `ProcessSelf` for its Process handle at
start-up, `ClockGet` for the realtime clock and the signal thread's Timer,
`Random` for `AT_RANDOM` and `getrandom`. `Transfer` is inert without
`ProcessCreate`, and `Debug` is left out, since the backend prints through
its fds. The fd inlets keep the rights they were carried with, `Mint` and
`Transfer` among them, since the core mints siblings of them for its own
spawns. Every fd inlet descends from the server that opened its description,
which makes the connection with every right and gives the inlet whole. The
namespace and `piped` inlets have neither right, so no process can give its
connection to another. `procd` stops at its start if its own inlet to either
server lacks `Post`, or the one to `namespaced` `Mint`, by which it gives its
launching thread one. Every tag lies below
`bootplan.RESERVED_TAG_FIRST`, which the backend holds with a static assert
(`procproto` depends on nothing). A record the start-up needs that is
missing, or an fd record with no inlet under its tag, is a skew between the
launcher and the backend, and the start-up panics, naming the tag. A handle
the start-up keeps may be absent: the facility is then absent too, and an
operation that needs it answers `ENOSYS`. `procd` gives every one; the test
spawner of U14's cases (finding 18) gives the three the start-up needs and
the fds its case names. A record under a tag the table does not name is
released with the boot set.

**The spawn's messages.** The spawn block, up to `ARG_MAX` of argv and envp
with the cwd and the fd metadata, is longer than one request can lend (two
areas of 4 KiB), so it rides in pieces of 8 KiB, and the spawn is a short
sequence of calls on the process's `procproto` connection, always in this
order:

1. **`SpawnBegin`**, once: the carried handles and the state, the block's
   total length, its argv and envp count (by step 1's count above) and its fd
   count, and the block's first `min(8192, length)` bytes, lent as one `Read`
   area when that is at most 4 KiB and as two otherwise, the first of
   4 KiB.
2. **`SpawnArgs`**, as many as the rest of the block needs, in block order:
   each says the offset it continues at, which must be the count of bytes
   `procd` has taken so far, and lends the next `min(8192, what remains)`
   bytes in the same shape. The common spawn's block is far below 8 KiB, so
   it sends none; a block of length `L` sends `ceil((L - 8192) / 8192)`.
3. **`SpawnFds`**, zero or more, once the block is whole: up to four fd
   inlets a message with their child-side numbers.
4. **`SpawnGo`**, once: the reply is the pid or the errno, or nothing to a
   successful exec.

Each is a plain `Call`, which `procd` answers once it has copied the
request's areas, so the parent's lends end at each reply and the core's spawn
is never cut short by a signal (a write is plain for the same reason,
Section 3.8).

**Where the block lives in the parent: nowhere whole.** argv and envp lie
scattered in the caller's memory, and an area is one range, so the block is
made in pieces. The core keeps one fixed 8 KiB staging buffer in its static
storage, never in the Saw arena (64 KiB, Section 6.4) and never in a chunk
of its own. Step 1's count has already given the block's length and the
header's numbers, so the core writes the header and then walks the block's
parts in order with a cursor (argv's strings, envp's strings, the cwd, each
planned fd's record with a directory's path), copying from the caller's
memory into the staging buffer until it is full or the block ends; it lends
the buffer's two halves with `SpawnBegin` or a `SpawnArgs`, and refills it
once the plain `Call` has returned, which is after `procd` copied it. The
main thread is the only one that spawns, so one buffer serves every spawn.
A string the caller does not own faults the process at the copy (Section
3.4).

`procd` copies each request's areas straight into the spawn
record at the request's offset, one kernel copy from the parent's memory to
the record, and holds every area op to the lengths the request's meta gave.
SO-268, a restartable area copy that would let `PIPE_AREA_LEN_MAX` grow past
the preemption stride, would let `SpawnArgs` and the core's 8 KiB loops go if
it lands; nothing here depends on it.

**What `procd` holds between them** is the half-built spawn, the only spawn
state it keeps between messages, one per connection: the executable's
image `SpawnBegin` carried, the state words,
the declared lengths and the count of block bytes taken, the spawn record (a
`Memory` from the user pool, allocated and mapped in `procd` at
`SpawnBegin` at the declared length plus its own part, and filled as the
pieces come), the fd inlets and numbers taken so far, and, for an exec, the
signals it is holding for the caller's pid (below). No process exists until
`SpawnGo`.

**How many `procd` holds.** A raw client can send `SpawnBegin` and stop, and
nothing else ends that spawn while the client lives, so half-built spawns
are bounded three ways:
- **A cap.** `procd` holds at most `SPAWN_PENDING_MAX` (8) half-built
  spawns at once, across all its connections. A `SpawnBegin` that finds the
  cap reached abandons the half-built spawn that has waited longest for its
  next message, counted in `procd`'s own sequence of spawn messages and not
  by any clock, and goes on; that client's next message on the spawn
  answers `EAGAIN`. A spawn in progress sends its messages back to back, so
  the one evicted is a stalled one unless more than the cap begin while it
  is between two messages; then it fails with `EAGAIN`, a resource error
  `posix_spawn` may answer, and the core does not retry it.
- **Rows.** A record is the only grant row a spawn takes in `procd`, so
  half-built spawns hold at most `SPAWN_PENDING_MAX` of `procd`'s 64 rows,
  and its image, heap and own mappings keep the rest whatever its clients
  do.
- **Handles.** A half-built spawn holds the image `SpawnBegin` carried, its
  record's `Memory` and `Mapping`, and an inlet
  for each fd it names, at most `FD_ROOM`: `BEGIN_HANDLES` + 2 + `FD_ROOM`
  (131) at most, and the half-built spawns at most `SPAWN_PENDING_MAX`
  times that (1048) of `procd`'s table, for which its budget (below) holds
  room.
- **Bytes.** The block's bound is `ARG_MAX` for argv and envp plus
  `SPAWN_META_MAX` (64 KiB) for the cwd and the fd records with their
  directory paths, so a record is at most about 192 KiB and the half-built
  spawns at most about 1.5 MiB of the user pool, charged to `procd`. A spawn
  whose cwd and inherited directory paths exceed `SPAWN_META_MAX` answers
  `ENOMEM` at the core's count, before anything is sent.

The case `procd_spawn_stall` holds it: `SPAWN_PENDING_MAX` + 2 raw clients
each send `SpawnBegin` and `SpawnFds` with `FD_ROOM` inlets and stop; a
spawn of a Saw child from the archive then succeeds, and each evicted
client's next message answers `EAGAIN`.

**`procd`'s budget.** A delivery that finds the receiver's handle table
full leaves the message staged and answers the wait `QuotaExceeded` (spec
§2.9), and a wait delivers the first ready attachment in its list (Section
5), so a full table would stop `procd` at that one message, where no
eviction, death or disconnect could reach it. So nothing `procd` holds is
left unbounded, and each of its rows is a sum of bounds its code names.
Two caps bound what its clients make:

- **Processes.** `procd` answers for at most `PROCS_MAX` (64) processes: a
  POSIX process counts from its create until it is reaped, a zombie
  included, and an exec's old image until its death is read. A `SpawnGo`,
  of a spawn or an exec, that finds `PROCS_MAX` answers `EAGAIN` before it
  maps the image, as Linux's `fork` and `execve` answer it at
  `RLIMIT_NPROC`, which counts zombies too. The one cap bounds the kernel
  processes whose handles `procd` holds, their attachments and its own
  tables.
- **Held `Wait`s.** A connection holds at most `WAITS_HELD_MAX` (4, the
  child's `Thread` row) `Wait`s. `procd` attaches each held obligation to
  its Waiter for its abandoned level and drops the `Wait` when the claim is
  let go (a `wait4` cut by a signal, Section 3.8), so a program's held
  `Wait`s are its threads blocked in `wait4`. A `Wait` that finds
  `WAITS_HELD_MAX` held answers the oldest of them `EINTR` and is held in
  its place; only a client that writes its own requests, or one whose
  abandoned claims `procd` has not yet read, meets it. A connection no
  process owns holds none: its `Wait` answers `ECHILD`.

Its `Handle` row is the sum of:

- at rest (`PROCD_BASE`, 10): its System and Process; three Thread
  handles, its main thread's, its worker's and the Control-only one
  `thread_create` makes for the worker itself; the Waiter, the user pool,
  its `namespaced` and `piped` inlets and the console's inlet its runtime
  prints through, which an image with no console does not give it (9
  there). The RTC's window and its mapping go once the clock offset is
  read;
- in flight (`PROCD_RESERVE`, 7): one delivery's `PIPE_MSG_HANDLES` + 1, or
  `SpawnGo`'s create (its obligation, the new Process, its two
  connections' four ends and the sibling being given), whichever is more;
- the half-built spawns: `SPAWN_PENDING_MAX` x (`BEGIN_HANDLES` + 2 +
  `FD_ROOM`), 1048;
- two for each kernel process, its Process handle and its signal pipe's
  inlet, until its death is read: 2 x `PROCS_MAX`, 128;
- one for each held `Wait`'s obligation: `WAITS_HELD_MAX` x `PROCS_MAX`,
  256;
- the serving end of each connection it keeps, so that it can take
  messages from each in turn and no connection's stream starves another's
  or a death (the external one and one per process: 1 + `PROCS_MAX`, 65).

The sum is 1514. The row is 1600, room for growth past the sum (owner
ruling, Dec 16), inside arm64's longest table of 2032 (Section 5, K7). Its
`Attachment` row (SO-317: an attachment is charged to the process that
makes the `Add`) is the sum of one for each serving end its declaration
names (`EXTERNAL`, the connections no process owns, 12); for each process
its connection's serving end, its Process, and the watch on its signal
pipe's room while the ring is full (3 x `PROCS_MAX`, 192); and one for each
held `Wait`'s claim (`WAITS_HELD_MAX` x `PROCS_MAX`, 256): 460.

**Its other rows.** A row `procd` sets on a child may not exceed its own
for any kind but `Mapping`, the attachment kind included (spec §2.7: the
excess is the `BadArg` fault; SO-317), so each of `procd`'s rows is the
larger of its own use and the child's row (step 3 above):

| kind | the child's row | `procd`'s own use | `procd`'s row |
|---|---|---|---|
| `threads` | 4 | 2 | 4 |
| `events` | 4 | none | 4 |
| `waiters` | 4 | 1 | 4 |
| `timers` | 2: the interval timer and a timed `poll`'s | none | 2 |
| `memories` | 64 | a record per half-built spawn; for each process its destination, for its life, and its record, until its start-up releases it: `SPAWN_PENDING_MAX` + 2 x `PROCS_MAX` | 136 |
| `mappings` | 32 | a record per half-built spawn, an image's header, the RTC's window, its runtime's | 16 (a `Mapping` row is not capped by the setter's) |
| `handles` | 192 | the sum above, 1514 | 1600 |
| `pipes` | 4, and what the image's build input `childpipes` lets a program make for itself, none unless it says so | none: the four connections it makes for a process are made through that process's handle and charged to it (spec §2.7) | the child's |
| `attachments` | 3 + `FD_ROOM`: the signal thread's two, and a `poll` of every fd with its Timer | the sum above | 460 |

`procd`'s declaration states each row, its terms in a comment. Its start-up
reads its own rows (`QuotaGet` through its own Process handle) and stops,
naming the kind and both numbers, if any is below what its constants need,
or if its `Handle` use once its start is done is above `PROCD_BASE`; an
image may raise a row and never lower one, so the declaration's rows hold
in every image. It stops too, naming what is short, if its System handle
lacks `ProcessCreate` or `Mint`, its pool lacks `Allocate`, `Map`,
`MapWrite` or `Mint`, or its `namespaced` or `piped` inlet lacks `Mint`.

**When a bound is met anyway.** A wait that answers `QuotaExceeded` or
`NoResource`, and an `Add` that answers `QuotaExceeded`, are then faults in
these bounds, and `procd` stops, printing its counts, rather than retry. An
`Add` that answers `NoResource` met the machine's attachment slab, which
every process shares: the create it was part of is undone and answers
`EAGAIN`, a held `Wait` whose watch it was is answered `EINTR`, and a
signal ring's room watch is tried again at the next post to that process.
The M6 image sizes the slab so that none of these happens (Section 6.4).

**An abandoned spawn releases all of it**: the record, unmapped and released
to the pool; every carried handle; and, for an exec, the held signals,
posted to the old signal pipe if the caller is still alive (as a failed
exec's are) and dropped with it if not. A spawn is abandoned when the parent
dies (its Process death, or its connection's peer-gone level), when the
sequence is misused (below), when a copy answers `NoArea` (the parent broke
the memory it lent and the kernel is ending it, Section 3.4) or `PeerClosed`
(a raw client dropped its claim), and on `E2BIG`. An abandoned request is
answered with its errno (`EIO` for `NoArea` and `PeerClosed`, which a dying
or departed parent never reads), and a parent the kernel ends for its memory
reaches its own parent's `wait4` as killed by `SIGSEGV`.

**`E2BIG` at `ARG_MAX`.** The core counts argv and envp before it sends
anything (step 1). `procd` holds a raw client to the same bound twice: at
`SpawnBegin`, a declared argv and envp count above `ARG_MAX`, or a declared
length above the block's bound (`ARG_MAX` plus `SPAWN_META_MAX`), answers
`E2BIG` and abandons the spawn before anything is allocated or copied; at
`SpawnGo`, the block it parses must count exactly what was declared, and one
that does not is `E2BIG` too.

**Misuse** of the sequence is possible only for a client that writes its own
requests (finding 4); each kind is answered as below and abandons the spawn
as above:

| misuse | answer |
|---|---|
| a `SpawnBegin` from a process without the spawn right | `EPERM`; its handles released, no spawn begun |
| a `SpawnBegin` flag `procproto` does not define, or `FLAG_SETPGROUP`, `FLAG_SETSID` or `FLAG_NOSPAWN` beside `FLAG_EXEC` | `EINVAL`; its handles released |
| a second `SpawnBegin` while one is half-built | `EINVAL`; both spawns released |
| `SpawnArgs`, `SpawnFds` or `SpawnGo` with no `SpawnBegin` | `EINVAL`; the message's handles released |
| a `SpawnArgs` whose offset is not the count of block bytes taken, or that comes after the block is whole (it would lend 0 bytes and pass as a no-op) or after `SpawnFds` | `EINVAL`; the spawn released |
| any message on a spawn `procd` evicted at the cap | `EAGAIN`; its handles released |
| a `SpawnBegin` or `SpawnArgs` whose areas are not the shape above (`Read` areas, one of up to 4 KiB or two of which the first is 4 KiB, together exactly `min(8192, what remains)`), judged from the request's meta before any copy, so `procd` never faults itself | `EINVAL`; the spawn released |
| `SpawnFds` or `SpawnGo` before the block is whole | `EINVAL`; the spawn released |
| a declared argv and envp count above `ARG_MAX`, a declared length above the block's bound, or a parsed block that does not count what was declared | `E2BIG`; the spawn released |
| an fd number repeated (in one `SpawnFds` or across them), negative, or not below the child's handle-table room | `EBADF`; the spawn released |
| a carried handle that is not a `PipeInlet` (the kernel's kind byte says), in `SpawnFds`, or a `SpawnBegin` image that is not a `Memory` holding `Map` and `Transfer` (its kind and rights read from its word before any use) | `EINVAL`; the spawn released |
| inlets and numbers that disagree in count, or a `SpawnGo` whose inlets and the block's fd metadata name different numbers | `EINVAL`; the spawn released |
| any other op while a spawn is half-built (`Wait`, `Kill`, ...) | `EINVAL`, the op not performed; the spawn released |

**`exec`** (the shell's `exec` builtin, `env`, or `execvp` from a program's
main path) is the same flow with the exec flag and no file actions: the
child's fds are the caller's minus the close-on-exec ones, and its state the
caller's under the exec rule above. The new image takes the caller's pid,
parent, group, children and spawn right. What crosses the exec, and how
(finding 16):

- **The timer.** `SpawnBegin` carries the real-time timer's time left and
  its interval, and the new image's start-up arms its Timer with both, as
  Linux keeps both of `ITIMER_REAL`'s fields across exec.
- **Pending signals.** From the exec's `SpawnBegin`, `procd` holds every
  signal for that pid in a set of its own instead of posting it, and posts
  one `Fence` message to the old signal pipe, behind any signal already in
  its ring (a pending bit `procd` kept for a full ring joins the held set).
  The caller's backend waits until its signal thread has read the fence,
  so every signal posted before `SpawnBegin` is in its pending set, and
  sends that set in `SpawnGo`. The new image starts with it pending, and
  `procd` posts the held set to the new pipe once the new image has
  started. A signal blocked in the old image stays blocked and pending, and
  is delivered when the new image unblocks it.
- **The old image ends by `procd`'s hand** (finding 15). At a successful
  exec `SpawnGo`, `procd` creates the new process, kills the caller's kernel
  process with `ProcessOp.Kill` (it holds the handle), drops the caller's
  `procproto` outlet and signal-pipe inlet, attaches the new process to its
  Waiter and then starts it, and answers nothing. Two kernel processes never
  stand behind one pid at once, and a caller that wrote its own requests and
  kept running is ended all the same; requests it had staged after `SpawnGo` are dropped with its
  connection. That death is not reported: no `SIGCHLD`, no `Wait` answer,
  and, in pid 1, not pid 1's end.

A failed exec answers `SpawnGo` with the errno, `procd` posts the held
signals to the old pipe, and `execve` returns -1 with the errno; the caller
goes on.

**`fork`, `vfork` and `clone` answer `ENOSYS`.** toybox's no-MMU build runs
every child as `vfork()` and then, in the child, a few fd changes, a signal
reset and an exec; its patch computes the same things in the parent as file
actions, attributes, argv and envp, and calls `posix_spawn` (Section 6.4).

**The toybox image for a subshell's re-exec is `/bin/toybox`.** toysh runs a
subshell on no-MMU by re-executing its own program, upstream through
`/proc/self/exe`, with its state sent down a pipe on fd 254. A process here
has `FD_ROOM` fds, so the patch's `SUBSHELL_FD` is `FD_ROOM` - 1, 127, and
upstream's 254 is not used (owner ruling, Dec 21). M6 names the
image with a fixed path in the archive instead: the patch spawns
`TOYBOX_SELF`, which the package defines as `/bin/toybox` (upstream's
default stays `/proc/self/exe`). Three places could have served the name:

- a devfs alias, which cannot work as a plain node: the answer differs per
  caller, and devfs knows a caller only by kernel pid, with no map from it
  to an executable, which only `procd` has;
- `procd` mounted at `/proc`, answering `self/exe` by the obligation's
  sender: the right form once M6 wants a `/proc` (for `ps`), but it would make
  `procd` a namespace server and keep each process's executable connection
  for its life, for one name;
- a fixed path, which needs no server and no per-process state, because the
  re-exec always wants toybox's own image and the archive has exactly one,
  built with the image.

So M6 takes the fixed path, the backend recognises no `/proc` name, and
`readlinkat` answers `EINVAL` for every path. A toybox copied elsewhere still
re-executes `/bin/toybox`, the same build. toysh's `$BASH`, which upstream
reads from `/proc/self/exe`, falls back to `$_` as upstream does on a system
without `/proc`.

**Where toybox here differs from upstream.** The patch makes these changes:

- A failed spawn is a status, not a dead child. `xspawn` returns minus the
  status the child would have ended with (126, or 127 for a missing command
  or a failed re-run), and `xwaitpid` of that negative pid hands it back as
  the wait's answer; upstream's vfork child ended with `_exit` instead.
- A subshell knows it is one by the `@PPID` marker in its environment, where
  upstream's is `@PID,PPID`; the child no longer closes the script sources
  it inherited and relies on their `FD_CLOEXEC`.
- `find -exec ... {} +` keeps 4096 bytes of `ARG_MAX` back for the
  command's own words, which it does not count, as `xargs` does; a batch
  over `ARG_MAX` would be `E2BIG`.
- Every child takes `SIGINT` by default (the table below).
- A block in the background is listed as `( ... )`, and a wait for a job by
  name passes over a job with no words; upstream reads through a null
  pointer and the shell ends. `jobs` prints the whole line, and `Done` for a
  job that ended with status 0.
- A command's redirections are undone in the shell once the command has run
  or its process has started. Upstream undoes them when the process is
  reaped, so a background command's file took the shell's own output, and
  `cmd > file | cat` never ended.
- The shell of a `$( )` is waited for as it ends, and its status is `$?`
  after a command that is only assignments and redirections; upstream leaves
  a zombie and 0.
- A script's background job that ends before the script waits for it keeps
  its status in the job table until `wait` takes it, so a script that starts
  jobs without end and never waits grows its table. An interactive shell
  reports the job and lets it go, as upstream does.

Upstream behaviour that a script here meets, unchanged:

- toysh never sets `$!`, so `wait $!` does not work; `wait -n` waits for
  the background job.
- `wait %1` answers "bad pid/job".
- `for ... done &` and `while ... done | cat` are syntax errors in the
  re-executed shell, which is sent the block's body alone. A build with
  `fork` runs both.
- `<( )` names `/proc/self/fd/N`, which M6 does not have, so it fails with
  `ENOENT`.
- `[` is an applet; the image links `/bin/[` to `/bin/toybox`, as every
  command is, since M6 has no symlinks.

**`waitpid` and exit status.** `wait4` is a `Wait` call, held by `procd`
until a matching child ends. `procd` turns the kernel's status word into
Linux's, reading the child's `Process.Death` record (`DeathRecord`) for a
fault: its `cause` says which kind of end it was, and for a hardware fault
(`DeathCause.Trap`, whose status code is 0) its `trap_cause` holds the HAL's
cause word, on arm64 the `ESR_EL1` the trap was taken with, whose exception
class tells a memory fault from an illegal instruction:

| kernel status (`DeathRecord.cause`) | Linux status |
|---|---|
| `Exited`, code below 256 | exited with that code; the backend's `_exit` and `exit` mask their code with `0xff`, so `_exit(258)` reports exited 2 (finding 3) |
| `Exited`, code `0x100 \| sig` (the backend's convention for a default-action signal, which only the signal thread produces) | killed by `sig` |
| `Killed`, code `sig` (`procd`'s own `Kill`) | killed by `sig` |
| `Trap`, `trap_cause` an instruction or data abort (a memory fault) | killed by `SIGSEGV` |
| `Trap`, `trap_cause` an undefined instruction | killed by `SIGILL` |
| `Trap`, `trap_cause` a PC or SP alignment fault | killed by `SIGBUS` |
| `Fault`, code `BadBuffer` (the death of Section 3.4's bad pointer, at the send or at a server's copy) or `BadArg` (a backend bug) | killed by `SIGSEGV` |
| `Panic` | killed by `SIGABRT` |
| any other cause or code the kernel ends a process for (a backend bug) | killed by `SIGSEGV` |

These are the kernel's ends, not signal deliveries: a process that has
caught or ignored `SIGSEGV`, `SIGILL` or `SIGBUS` is ended all the same,
and its handler never runs, because SOS delivers no fault to the faulting
process (Section 3.4).

`SIGCHLD` is posted to the parent's signal pipe at each child's death.

### 3.7 The terminal `ttyd`

`ttyd` owns the console's input and output. It is a client of the UART driver
(`uartproto`), as root and every console client already are, and a namespace
server: its tree is its terminals, `/0` in M6, and it is mounted on devfs
through the mount handle the boot plan gives it. An open of `/dev/term/0`
walks `namespaced`, then devfs, then ttyd, which answers with the
description's connection; from then on the terminal's reads and writes go
straight to ttyd.

**Where it is mounted** (ruled, question 7): at `/term` on devfs, so the
console is `/dev/term/0`. POSIX gives `/dev/tty` a fixed meaning, the calling
process's controlling terminal as a file, which `getpass` and toybox's
`xvdaemon` open, and a directory there would break them. devfs keeps
`/dev/tty` and `/dev/console` as alias nodes, which it answers by forwarding
the `Open` to ttyd as `/0`: the "forward to the next server" answer the
model already allows. The client's area holds `/dev/tty`, not `/0`, so devfs
forwards an alias with the target path inline in the message in place of a
skip (Section 3.3), and ttyd reads it from there.

- **Input.** `ttyd` keeps a `Read` outstanding on the driver (the driver
  holds it until a byte arrives) and runs each byte through the line
  discipline.
- **Line discipline**, Linux's `n_tty` semantics for what M6 needs: `ICRNL`;
  canonical mode with `VERASE` (DEL and `^H`), `VKILL` (`^U`), `VEOF`
  (`^D`); `ECHO`, `ECHOE`, `ECHOCTL`; non-canonical reads with `VMIN` and
  `VTIME` 0 or 1, enough for a program that sets raw mode; `ISIG` with
  `VINTR` (`^C`) and `VQUIT` (`^\`): flush the line, echo the character
  as `^C`, and ask `procd` to signal the foreground process group.
- **Output.** `OPOST` with `ONLCR`; written through the driver as
  `uartproto` `Write` tells.
- **termios.** `Ioctl` serves `TCGETS`, `TCSETS`, `TCSETSW`, `TCSETSF`,
  `TIOCGWINSZ`/`TIOCSWINSZ` (80 by 24 until set), `TIOCGPGRP`/`TIOCSPGRP`,
  `TIOCSCTTY`, `TIOCNOTTY`, `FIONREAD`. musl's `isatty` is `TIOCGWINSZ`, so
  `ttyd` answering it is what makes toysh interactive.
- **The foreground group** is the group of the process that first opened the
  terminal (pid 1, the shell) until `TIOCSPGRP` changes it. Without job
  control every process on the console is in that group, so `^C` reaches the
  shell and its foreground command; an interactive toysh ignores `SIGINT`
  (it installs no handler for it unless a `trap` asks), and the command,
  which the spawn patch gives `SIGINT` by default (Section 6.4), dies. That
  is Linux's behaviour for a shell without job control.
- **A blocked read** is a held obligation, as in the UART driver. A reader
  whose call is ended by a signal drops its claim; `ttyd` sees the abandoned
  level and forgets the read. A line typed for a reader is consumed only
  after the copy into the reader's area succeeds, so a copy that answers
  `NoArea` (the reader broke its memory while the read was held, and is
  being ended) leaves the line for the next reader.

Why a separate process and not a mode of the UART driver: the driver stays
the generic `uartproto` device every board's console uses, and `ttyd` stays
the one place terminal semantics live, as `netserve` is apart from the NIC
drivers. A `ReadMany` op in `uartproto` would save a round trip per typed
byte; typing speed does not need it in M6.

### 3.8 Signals

**Delivery.** Every POSIX process has a **signal pipe**: a connection
`procd` creates at spawn, whose outlet the process holds and whose inlet
`procd` keeps. `kill()` and `^C` reach `procd`, which posts one small
message (the signal, the sender's pid) per target. Standard signals are a
set, so `procd` coalesces: a post that finds the ring full sets a pending
bit and is retried when the inlet has room.

**All of it is the core's** (Section 3.1, rule 4): the signal thread, the
dispositions, the blocked and pending sets, the interval timer and the
running of handlers. The front ends only convert: the Linux one decodes
`rt_sigaction`'s kernel `sigaction` and `rt_sigprocmask`'s 8-byte sigset
into a `SigAction` and a `SigSet`, and writes them back for the old values.

**The signal thread.** The core runs a second thread that waits on the
signal pipe and the interval timer (below) and does only floor ops (no lock,
no allocation, no musl). For each signal it reads the disposition and the
blocked set, which the main thread writes, so the two threads share that
state, and it is atomic (finding 5):

- one atomic word per signal holds its disposition's kind (default, ignore,
  caught), stored with release by `sigaction` after the handler and its
  flags are in place, and loaded with acquire by the signal thread;
- one atomic word holds the blocked set, stored by `sigprocmask` (and by
  `finish` when it applies the mask a handler left) and read by the signal
  thread;
- one atomic word holds the pending set. The signal thread sets a signal
  pending before it reads the blocked set; `sigprocmask`, after its store
  of a narrower mask, reads the pending set again and delivers anything now
  unblocked. Each side writes one word and then reads the other, so every
  access to the two words is sequentially consistent: under release and
  acquire alone both reads may see the old values, since neither reads the
  other side's store, and the arrival would hold the signal while the
  lowering missed it. With one total order over both words, a signal that
  arrives while the mask is being lowered is delivered by one side or the
  other and never lost.

The order is the whole argument, so it has a case that tries to break it: a
toggle-under-kill-storm case, one thread flipping `sigprocmask` and
`sigaction` in a loop while `procd` posts a storm of signals, which asserts
that none is lost (each signal posted is handled at least once after its last
post, as standard signals coalesce) and that no signal ends the process or
runs its handler while it is blocked. It runs as a hosted test of the
signal-state module on two host threads, which are truly parallel, and on
arm64 under QEMU on both of the board's cores.

A storm finds an ordering bug only when the threads happen to meet in the
window, so its mutants are not relied on to go red:
- **The ordering is held deterministically.** The signal-state module's
  two sides are written as steps (set pending, read the mask; store the
  mask, re-read pending), and a hosted test runs every interleaving of one
  signal's arrival against one `sigprocmask` lowering, step by step on one
  thread. Its mutant, a `sigprocmask` that does not re-read the pending set
  after its store, loses the signal in the interleaving where the arrival
  reads the old mask, and goes red every run.
- **The atomics are a review-time mutant.** A mutant with plain stores and
  loads in place of the atomics is wrong on a weakly ordered core, but a
  storm on a coherent host or under QEMU's TCG need not show it in any
  number of runs, so it is not a case; the atomics are held by review and by
  the interleaving test's step boundaries, each of which is one atomic
  access.

For each signal it reads:

- **default action terminate** (most signals), not blocked: end the process
  at once with `ProcessOp.Exit(0x100 | sig)`. Only this thread makes a code
  of 256 or more: the core's `exit` masks its code with `0xff` (finding 3).
  A process in a compute loop dies on `^C` as it should; nothing waits for
  the main thread.
- **default ignore** (`SIGCHLD`, `SIGWINCH`) or **ignored**: drop it.
- **caught**: set the signal pending, and wake the main thread with
  `THREAD_WAKE_OP`.
- **blocked**: set it pending; `sigprocmask` delivers it when unblocked.

`SIGKILL` and `SIGSTOP` never reach the process: `procd` uses
`ProcessOp.Kill(sig)` for `SIGKILL`, and refuses `SIGSTOP`, `SIGTSTP` and
`SIGCONT` with `EINVAL` in M6 (no job control), and `core.raise_self`
refuses the same three.

**Why a thread, and not a task on Saw's executor.** Saw's executor is
cooperative and per thread, and runs a thread's tasks only around that
thread's parks (`kernel/sysapi/src/exec.saw`); toybox and musl are C and
never park through Saw, so a task on the main thread could not run while a
compute loop spins, and `^C` could not end it. Having `procd` apply default
actions itself would need each process's blocked set, which `sigprocmask`
changes far too often to send to `procd` at every change.

**A process signalling itself.** `raise` and `abort` reach the core as
`tkill` of the caller's own thread id (`gettid`, the pid in a single-threaded
process). The core serves it without `procd`: it takes the signal through
the same disposition and blocked-set reads the signal thread makes, on the
main thread, so a default-terminate signal ends the process at once with
`0x100 | sig`, a caught one is set pending and runs at `finish` before
`tkill` returns, and a blocked one is set pending and runs when unblocked.
musl's `raise` blocks the application's signals around its `tkill`, so the
handler runs at the `rt_sigprocmask` that restores them, as on Linux; its
`abort` resets `SIGABRT` to default, sends it with `tkill` while every
signal is blocked, and unblocks it, which ends the process killed by
`SIGABRT`. `kill(getpid(), sig)` goes through `procd` like any `kill`.

**Interval timers.** `alarm` and `setitimer(ITIMER_REAL)` deliver `SIGALRM`
from the signal thread. It waits on one Waiter with two attachments: the
signal pipe's outlet, and a Timer the core creates from the process's
Clock at start-up, disarmed (`procd` gives each POSIX process a `Timer`
quota row of two: this one and a timed `poll`'s). Two sources on one Waiter
is the kernel's own multi-source wait, so the second job needs no executor
and no new mechanism.

- **The pipe is looked at first** (finding 14). The Timer is attached first
  and the pipe last: `Waiter.Add` puts a new attachment at the head of the
  list, and a wait delivers the first ready attachment in list order
  (`waiter_ready_attachment`). So a Timer with an interval shorter than one
  turn of the thread's loop, ready at every wait, cannot starve the pipe, and
  `^C` and `kill` still act; the Timer's fires coalesce into its count
  meanwhile and none is lost.
- `setitimer` arms the Timer from the main thread (`arm(after_ns:)`, or
  `arm(after_ns:interval_ns:)` for an `it_interval`, whose kernel re-arm is
  drift-free); a zero `it_value` disarms it. The parked signal thread needs
  no wake to learn a new deadline: the Timer is attached to its Waiter.
- **Values** (the review's question 3). A `tv_usec` outside [0, 10^6) or a
  negative `tv_sec`, in either field, is `EINVAL`. The conversion to
  nanoseconds saturates at the largest `UInt64`, so no value a program
  chooses can trip Saw's overflow check and end the main thread; the kernel
  already saturates `now + after`, and a saturated deadline never comes.
- A fire is `SIGALRM`, taken through the same disposition and blocked-set
  reads as a signal from the pipe: pending if blocked, the main thread woken
  if caught, the process ended with `0x100 | SIGALRM` if default. A fire count
  above one is one `SIGALRM`, as standard signals coalesce. The thread
  delivers exactly the fires its wait returned.
- **A disarm or re-arm keeps a due `SIGALRM`** (finding 13). Arming and
  disarming a Timer clear its fire count, and the signal thread, at the main
  thread's level, may not have run since a fire: a wake does not preempt. The
  kernel therefore brings the Timer up to now and answers `TimerOp.Arm` and
  `TimerOp.Disarm` with the fire count they cleared (K5). Each fire then has
  exactly one owner, decided under the kernel lock: the signal thread's wait
  takes the fires it returns, and a re-arm or disarm takes the ones it cleared.
  When the main thread's re-arm or disarm answers a count above zero, it raises
  `SIGALRM` itself through the atomic pending set and the disposition rules, as
  the signal thread would. No fire is raised by both sides and none is lost, so
  the handler runs once per expiry, and the idiom `alarm(n); blocking op;
  alarm(0)` never loses a timeout that expired as the op returned.
- `getitimer` is computed by the main thread from what it armed (the first
  expiry on the monotonic clock, and the interval) and the clock: the time to
  the next expiry, zero once a one-shot has passed, and the interval.
- `alarm` is musl's, over `setitimer`: `alarm(s)` answers the seconds left on
  the previous timer, rounded up, and `alarm(0)` disarms and answers the
  same.
- `ITIMER_VIRTUAL` and `ITIMER_PROF` answer `EINVAL`: the process's CPU time
  is not kept as a clock to drive them, and `EINVAL` is POSIX's answer to a
  `which` the system does not support, where `ENOSYS` would deny `setitimer`
  as a whole. `timer_create` and the rest of the POSIX timer calls answer
  `ENOSYS` in M6.
- A spawned child starts with no timer; an exec carries the time left and the
  interval (Section 3.6).

The signal pipe also carries `procd`'s `Fence` at an exec (Section 3.6): the
thread answers it by setting an atomic flag and waking the main thread, which
then reads a pending set that holds every signal posted before the exec.

Nothing in the M6 configuration calls `alarm`, `setitimer` or `timer_create`:
in toybox 0.8.15 the callers are `login`, `getty`, `sulogin`, `netcat` and
`arping`, none of them configured, and `lib/portability.c`'s wrappers, which
only those reach; toysh calls none. They are served for programs beyond
toybox, and held by `posix_alarm`.

**Handlers run at the core's boundaries.** A caught signal's handler runs
when the main thread next leaves a call, once the call's results are in the
program's memory (Section 3.1, rule 4), whichever front end made it, or when a
blocked one is interrupted. A musl
function and a native export therefore see the same handlers run at the same
points. Blocking operations (a terminal or pipe `read`, `wait`, `nanosleep`,
`pause`, `poll`) set the main thread's wait word wakeable around their park,
which the kernel already offers on every park (§7; the kernel holds the word
as a `HeldSpan`, `ThreadSlot.wait_word`). The signal thread's wake ends the
park with `Woken`. With a signal to deliver:

- **A wakeable `Call`,** which hands back its claim, is over before the first
  handler runs. The core stops waiting: it takes the answer if one has come
  and lets the claim go if none has, both in one trap (`Resolve` asked to give
  up, spec §2.1). The server then sees the abandoned level and cancels the
  held read, or its reply does not land and it puts back what it took. Then
  `finish` runs the handlers. An answer that was taken is the call's result.
  With none taken, the call has consumed nothing: it answers `EINTR`, or, when
  every handler that ran has `SA_RESTART`, makes the request again from the
  start.
- **A `PARK_OP` sleep** is over when a signal that has a handler ends it: it
  answers `EINTR` with the time left at that moment, and the handlers run at the
  call's end (Section 3.1, rule 4). A signal whose action is to be ignored ends
  nothing, and the sleep goes on.
- **`poll`** is neither: it posts a request to each server and parks on a
  Waiter. That Waiter ends, and every claim with it, before the first handler
  runs. Then `poll` answers `EINTR`, whether or not the handlers have
  `SA_RESTART`, and they run at the call's end as a sleep's do.

Nothing waits for data here: a signal that finds none ends the wait at once.

**No request is out while a handler runs,** since a handler need not come back.
It may leave by `siglongjmp` or `longjmp`, to anywhere, nested or not, with the
mask saved or not, and the core is not told. A request left out would be
answered later, into memory the program has by then for something else, and
what it was answered with, bytes or a child's status, would be lost to the
next call. What a server has when a handler runs stays the server's, and the
next call gets it. What had been answered by then is in the program's memory,
as the call was asked to put it there, and a handler that jumps loses the
return value alone.

A request made again takes its place behind those that came meanwhile, and one
that signals interrupt faster than its server can answer is made again each
time. A server with an answer ready gives it at the request, so a restarted
call ends once its data is there.

The core builds a `SigInfo` and calls the frame writer that came with the
handler's `SigAction` (Section 3.1, rule 5). The Linux front end's writer
lays out musl's `siginfo_t` and `ucontext_t` (Linux layouts), calls the
handler through the glue's call through a pointer, and hands back the
`uc_sigmask` the handler left, which toysh's trap handler edits, as a
`SigSet`; `finish` applies it. Writes and the spawn's calls stay plain,
non-wakeable calls in M6, so neither is cut short by a signal.

A handler may break memory that a restarted call names (it can `munmap` the
read's buffer): the request made again then ends the process with `BadBuffer`,
which its parent reads as `SIGSEGV` (Section 3.4).

**What M6 does not do:** run a handler asynchronously in a thread that is
computing without syscalls. That needs a way to divert a running thread to a
handler and back, which no kernel op offers. **A later handler design** fits
here unchanged: the signal thread would ask the kernel to divert the main
thread (a new `ThreadOp`, gated by a thread right, acting only within the
caller's process), and the core would push a signal frame through the same
frame writer. It is recorded as the one kernel call POSIX will eventually
want (Section 5).

### 3.9 Environment, cwd, time and the rest

| facility | M6 |
|---|---|
| argv, envp | from the spawn record; `environ` is musl's |
| cwd | an absolute path string in the backend (Section 3.3); `chdir` checks the target with a `Stat` through `namespaced` and stores the lexically resolved path; `getcwd` answers the string; `fchdir` takes the path the fd table keeps for the directory |
| umask | the backend's word, given to the child at spawn |
| monotonic time | `ClockOp.Now` on the process's Clock |
| wall-clock time | monotonic plus an offset `procd` computes once from the board's PL031 RTC at start, given in every spawn record |
| `nanosleep` | `PARK_OP` with a finite wait word (one trap); `EINTR` with the remainder |
| `getrandom`, `/dev/urandom`, `AT_RANDOM` | `SystemOp.RandomFill` |
| `uname` | `sysname` `SOS`, `machine` `aarch64`, the tree's version |
| uids and gids | all 0 |
| `getrlimit` | the real numbers: fd table room, the main stack's length |
| `sysinfo` | totals from the user pool's `Available` |
| `poll`/`ppoll` | one `Poll` call per fd that is not ready at once, each claim attached to a backend Waiter, then one wait; a timeout above 0 arms a Timer attached to the same Waiter, and a negative one waits with no Timer; a zero timeout sends each `Poll` with a wait of 0 and waits for every answer, with no Timer, so it is exact whatever the host's speed (owner ruling, Dec 18) |
| interval timers | `alarm`, `setitimer` and `getitimer` for `ITIMER_REAL`, on the signal thread's Timer (Section 3.8) |
| `/proc` | none; toybox's self re-exec names `/bin/toybox` (Section 3.6) |

### 3.10 What the common operations cost

Traps are syscalls, counted the way `ProcessOp.Stats` counts them. A
server's loop is the one-trap shape: outlets attached consuming, so a wait
delivers the message and its obligation, and `ReplyWait` answers and waits
again in one trap. Each area copy op is one trap in the server and one kernel
copy of at most 4 KiB, one area. A server that forwards spends three traps
per request (the path's `ReadArea`, the post to the next server and the
release of its claim), and a server that was itself forwarded the request
spends one more first, the length query of Section 3.3; every hop adds a
kernel message copy and a switch. Counts are design estimates; the cases in
Section 6.6 pin the client-side ones exactly, with one restriction:
`ProcessOp.Stats` counts every trap the process takes, its signal thread's
included, and a child's death posts `SIGCHLD`, which the signal thread takes
and drops on whichever core and at whatever moment it runs. So the case
asserts exact counts only on rows whose window holds no signal post (it
keeps the spawn row's child alive until after its second read), and prints
the `waitpid` and `^C` rows without asserting them. Waiting on a count the
signal thread keeps would not do: the thread's next wait is a trap it takes
after it has counted, so a read can fall between the two.

**Per hop of a lookup:** 3 traps in the first forwarding server, 4 in a
later one, 1 message copy, 1 switch. **The answering server:** 4 traps for
an `Open` it took itself (the path's `ReadArea`, `PipeCreate`,
`Waiter.give`, `ReplyWait`) and 5 for a forwarded one (the query first); 2
for any other path op, 3 forwarded. **The client:** 1 trap whatever the
chain's length, because the answer comes straight back to its claim.

| operation | chain | client traps | server traps | data copies |
|---|---|---|---|---|
| `open("/bin/ls")` (imagefs) | namespaced, imagefs | 1 (`Call`) | namespaced 3, imagefs 5 | the path read from its area twice, by the kernel |
| `open("/tmp/x")` (tmpfs) | namespaced, tmpfs | 1 | namespaced 3, tmpfs 5 | as above |
| `open("/dev/null")` | namespaced, devfs | 1 | namespaced 3, devfs 5 | as above |
| `open("/dev/term/0")` | namespaced, devfs, ttyd | 1 | namespaced 3, devfs 4, ttyd 5 | the path read three times |
| `open("/dev/console")` | namespaced, devfs (alias), ttyd | 1 | namespaced 3, devfs 4, ttyd 3 (the path inline) | the path read twice |
| `openat(dirfd, "name")` | the directory's server only | 1 | 4 | the name, once |
| `stat("/tmp/x")` | namespaced, tmpfs | 1 | namespaced 3, tmpfs 3 | the path twice; the record inline |
| `read` of 4 KiB from a file | direct | 1 | 2 (`WriteArea`, `ReplyWait`) | 1 of 4 KiB, by the kernel |
| `read` of 8 KiB from a file | direct | 1 | 3 (2 `WriteArea`, `ReplyWait`) | 1 of 8 KiB, in 2 ops |
| `read` of 64 KiB from a file | direct, a transfer: `Begin` and 8 pieces | 10 (`Begin`'s post, 8 `Call`s, the resolve of `Begin`'s claim) | about 27 (16 `WriteArea`, 8 `ReplyWait`; for `Begin`, a wait after taking it, the attachment that watches its claim and the `Reply` at the end); 9 switches each way | 1 of 64 KiB, in 16 ops |
| `write` of 16 KiB to a file | direct, a transfer: `Begin` and 2 pieces | 4 | about 9 (4 `ReadArea`, 2 `ReplyWait`, and `Begin`'s three) | 1 of 16 KiB, in 4 ops |
| `write` of up to 120 bytes to the terminal | direct | 1 | ttyd 3 (`ReplyWait`, the driver's post, release) | inline |
| `close` of the last fd on a description | direct | 1 (release) | 1 (the peer-gone delivery) | - |
| `dup`, `dup2`, `fcntl(F_SETFD)` | none | 0 | 0 | - |
| `chdir`, `getcwd` | a `Stat` chain; none | 1; 0 | as `stat`; - | - |
| `pipe2` | piped | 1 | 5 | - |
| 4 KiB through a pipe, writer and reader | direct | 1 + 1 | piped 4 (`ReadArea`, `WriteArea`, two `ReplyWait`) | 2 of 4 KiB, by the kernel |
| `posix_spawn` of toybox with 3 fds, image cached, block under 8 KiB | open: namespaced, imagefs; `Image`: imagefs; then `SpawnBegin`, `SpawnFds`, `SpawnGo` to procd | about 10 (open, `Image`, 3 mints, 3 calls) | namespaced 3 and 3 more for its `Serve`, piped 3, imagefs 5 + 1 (`Image`), procd about 43, the block's one or two `ReadArea` among them | the spawn block once, by the kernel, into the spawn record; the kernel copies the image's segments |
| each further 8 KiB of the spawn block | a `SpawnArgs` to procd | 1 | procd 3 (2 `ReadArea`, `ReplyWait`) | 8 KiB into the record |
| the child's start-up, before `main` | none | about 28 (drain, map, stack, wait word, the signal thread, its Waiter and Timer) | - | - |
| `waitpid` | direct to procd | 1 | 1 at the death | - |
| `^C` to a foreground command | - | - | driver 1, ttyd 3, procd 2 per member, the child's signal thread 3 | - |

What the chain costs, and what it does not: a lookup costs 3 or 4 traps and
a switch per hop above the answering server, and 1 more in the answering
server for its query, so `/bin/ls` costs 4 more than a single server would
and `/dev/term/0` 8 more; every later op on the file costs nothing extra,
because the description is a direct connection.
toybox opens few paths per command and moves its data through descriptions,
so the chain is paid once per file.

The dominant cost of a spawn is the kernel copying the image's segments
(about 330 KiB for the probe's toybox) into the destination, not IPC. A
cached image in imagefs makes every later spawn of `toybox` a copy and no
read.

## 4. The loader and memory

### 4.1 The executable format

**Static, non-PIE, linked at `hal.USER_IMAGE_BASE`, and stored as an
sosimg.** On tier 1 every process links at one base, so a static executable
needs no relocation, and static-PIE would buy nothing on arm64 (it would be
the path for the identity-tier boards, which are not M6). The build already
turns an ELF into an sosimg (Blade's `emit = "sosimg"`), so the archive
holds sosimg images and the kernel's one loader stays the only thing that
reads a segment table. Nothing on the target parses ELF.

`procd` reads one thing of an image: its header and segment table through
`imgformat`, to size the destination (the highest segment end above the link
base, plus the stack grant). The kernel validates the image in full anyway.
This is a launcher reading a header to size memory, not computing a load
address, so §12's "root never parses" is untouched; `procd` is a different
launcher with a different job.

The `Image` op makes the image a `Memory`: the file's server (imagefs or
tmpfs) copies the file into a fresh allocation once and keeps it, and
answers each `Image` with a minted sibling. imagefs keys its cache by file
alone, since its files never change; tmpfs keys it by file and write
generation, never by a time a client can set (finding 2). Each checks the
execute bit first (finding 1). The sibling carries `Map` and `Transfer`
(`nsport`'s `IMAGE_RIGHTS`, which both servers answer through) but not
`MemoryRight.MapWrite` (spec §2.5), so a receiver can map it to read and
hand it on, never write it, and nothing it does changes what a later spawn
loads. The spawning parent's backend asks for it and passes it to `procd`
in `SpawnBegin` (Section 3.6). `ProcessCreate` only reads its image, asking
`Map` of it and `MapWrite` of the destination it writes (spec §2.7), so one
`Memory` serves every spawn of `toybox`.

### 4.2 What is in the way, and what grows

Today on arm64 a process's RAM rows must lie in a 4 MiB window
(`GRANT_PAGES` = 1024 pages), the image links 2 MiB into it, so the image,
its stack and every mapping must fit in 2 MiB; a domain holds 16 grant rows;
the machine holds 16 process bodies; the kernel's own region is 2 MiB of a
128 MiB board.

A POSIX process needs: its image (about 330 KiB for toybox), a real stack
(256 KiB, Section 4.3), a heap that grows with the work (`sort` and `grep`
of real input, the shell's own state). So, by the owner's "raise the
limit" preference, every one of these is a policy number to raise, not a
mechanism to build:

| limit | today | M6 | cost |
|---|---|---|---|
| user window (`GRANT_PAGES`, `USER_RAM_TOP`) | 4 MiB | 64 MiB | 32 level-3 tables per process: 148 KiB of tables per body instead of 28 KiB |
| process bodies (`PROT_DOMAIN_SLOTS`) | 16 | 64 | the table pool, about 9.3 MiB of kernel `.bss` |
| grant rows per domain (`GRANT_ROW_BUDGET`, `MAX_GRANT_ROWS`) | 16 | 64 | 48 more rows per body, about 2.3 KiB each body; the buffer rule's walk (`GrantRecord.buffer_row`, which `checked` and every area op run) covers up to 64 rows, a few hundred instructions at most beside a 4 KiB copy, which `posix_ipc_costs` measures |
| kernel region (board `ram.kernel`, `ROOT_LOAD_BASE`) | 2 MiB | 32 MiB | root's physical region moves up; its virtual base stays `USER_IMAGE_BASE` |
| board RAM (QEMU `-m`) | 128 MiB | 512 MiB | none in the guest |
| the kernel's executable block (`KERNEL_IMAGE_BLOCK`) | every byte the kernel image loads, root's image, every child image and the archive included, in the one 2 MiB block executable at EL1 | the kernel's own code and data alone; root's image (`.payload`), the region table's child images and the archive (`.regions`) in a section after `.bss` that the linear map holds read-only and never executable at EL1 | none: the images move within the kernel's 32 MiB region, and no process's bytes are executable to the kernel (owner ruling, Dec 17) |

The table pool grows because it is static: a body's tables come out of a HAL
pool donation cannot reach (§2.7). The alternative is a shared pool of
level-3 tables taken on demand as rows are installed, which would give a
1 GiB window for less memory, and is a mechanism rather than a number. It is
the natural form of "dynamic object counts" for page tables; the owner has
ruled the static raise for M6, with on-demand tables the first step after
it (Section 8, question 5).

### 4.3 The stack, the heap, `brk` and `mmap`

**The stack.** The kernel grants every process a 16 KiB stack at its
destination's top (`ROOT_STACK_LEN`), the same for every child. toysh's
recursive parser needs more, so the backend's start-up allocates a stack
from the user pool, maps it, and switches to it before musl runs. Its
length is `POSIX_STACK_LEN` (256 KiB) plus the argument block the start-up
lays on it (argv's and envp's strings and pointers, the auxiliary vector,
and the cwd and each directory fd's path, which outlive the spawn record
there), rounded up to whole pages, so the program has 256 KiB of stack
below its arguments whatever they are: about 260 KiB for a common command,
and at `ARG_MAX` (128 KiB of argv and envp, counted as toybox counts) about
388 KiB, of which the arguments take 128 KiB and the program keeps 256 KiB;
a block whose paths also reach `SPAWN_META_MAX` adds at most 64 KiB more.
A fixed 256 KiB would have left toysh half its stack at `ARG_MAX`, which no
measurement says is enough. An
overflow must fault, so the stack needs a page below it that no row grants:
the unit places it so (as the first mapping, directly above the kernel's own
stack grant, whose guard page then lies below both, is one way), and a case
overflows it on purpose. This needs no kernel change; a per-process stack
length (§11 "reserved") is not needed for M6.

**`brk`** never moves: the backend answers the current break, which
`mallocng` reads as failure, and it falls back to `mmap` for its metadata,
as it does on any kernel that refuses `brk`.

**`mmap`** of anonymous memory is a chunk allocator in the core:

- A **chunk** is one `Memory` allocated from the process's user pool and
  mapped once. Chunks start at 256 KiB and double as the process grows, so
  the rows a process spends grow with the logarithm of its memory; a request
  larger than a chunk gets a chunk of its own.
- `mmap` hands out page runs inside chunks, first fit; `munmap` gives them
  back. A chunk that is wholly free is unmapped and released, so its bytes
  go home to the pool and another process can have them.
- An anonymous map reads zero. A run in a fresh chunk does already, since
  an allocation reads zero (spec §2.5); a run handed out again inside a
  chunk the core kept holds what the process wrote there, so the core
  clears it before it answers the map.
- `MAP_PRIVATE` of a file is an anonymous map filled by a read; `MAP_SHARED`
  of a file is refused `ENODEV` in M6. `mprotect` accepts read and write and
  refuses `PROT_EXEC` (`EACCES`): the pool sibling a POSIX process holds has
  no `MapExecute`, so no POSIX process can make executable memory.

**Why one shared pool.** A growing allocation (`extend`) works only from the
front of a pool's frontier, so two processes growing in one pool would block
each other; chunks avoid growth altogether. A per-process byte budget would
need a pool per process, and splitting a pool is reserved, not built
(§2.5). So in M6 every POSIX process allocates from one user pool, bounded
by the pool and by its `Memory` quota row, and a greedy process can use the
pool up. Sub-pools are the later answer (Section 8, question 13).

**Rows in practice.** A process spends 4 grant rows on its image, 1 on the
kernel stack, 1 on the big stack, and one per chunk: with doubling chunks,
64 rows cover far more than the 64 MiB window. Message areas take no row on
either side, so a server's rows are its own.

## 5. Kernel changes

**M6 depends on one kernel addition: message areas** (SO-265, posted as
SO:msg-areas, with the owner's rulings in its Section 16; its units SO-269,
SO-270 and SO-271 before M6's U6, on SO-260's typed spans, which have
landed). A request lends up to two ranges of the client's memory
(`PIPE_MSG_AREAS`), each read or written by the server through the
obligation and each at most `PIPE_AREA_LEN_MAX` (4096) bytes, refused at the
send; the exchange keeps each as a `UserAddr`, a length and an access, and
each copy op translates it afresh into a `KernelSpan` and copies through
`copy_across`, held to both records' map generations. A bad area at the send
ends the sender; a copy that finds the client's memory gone ends the client
with `BadBuffer` and answers the server `NoArea`; a server's own op outside
what was lent ends the server. A forwarded obligation keeps its `Area` right
(spec §2.7's exception). Paths, file data, pipe data and the spawn block ride
them (Sections 3.3 to 3.6). Every other mechanism
the design uses is built: connections with handles in messages, delegation
of obligations, consuming attachments and `ReplyWait`, the sender pid and
sender handle, wakeable parks with `THREAD_WAKE_OP` and `PARK_OP`,
`ProcessCreate`/`Give`/`Start`/`Kill`/`Death`, process waitability,
`RandomFill`, and per-thread FP and `TPIDR_EL0` state on arm64. The other
changes are numbers, one answer word (K5) and one control bit (K6):

| # | change | why |
|---|---|---|
| K1 | arm64: user window 4 MiB to 64 MiB, process bodies 16 to 64, grant rows 16 to 64, kernel region 2 MiB to 32 MiB, board RAM 128 MiB to 512 MiB | Section 4.2 |
| K2 | `MAX_TABLE_BLOCKS` 6 to 13 (the longest table 128 to 240 entries) | every fd is a handle (Section 3.2) |
| K3 | `MAX_SLAB_EXTENTS` 4 to 8 | room for run-time donation on top of an image's areas; optional in M6, whose image sizes its slabs at build time |
| K5 | `TimerOp.Arm` and `TimerOp.Disarm` first bring the Timer up to now (`catch_up_timer`, as a wait's scan does), then answer the fire count they clear (today both clear it silently). A one-shot whose deadline has passed with its interrupt not yet serviced must count. Kernel case: on an image with no tick and interrupts masked across the expiry, the deadline passes, then `Disarm` answers 1; its mutant drops the catch-up and answers 0 | each `SIGALRM` has one owner under the kernel lock (Section 3.8, finding 13) |
| K6 | arm64: the kernel sets `SCTLR_EL1.DZE` explicitly, in both of `boot.S`'s writes of `SCTLR_EL1` (the boot core's and the secondary's), where today each is a read-modify-write that sets `M`, `C` and `I` and leaves `DZE` at its reset value, which the board does not promise and which TCG's and hvf's vCPUs need not share | musl's aarch64 `memset` reads `DCZID_EL0` and uses `dc zva` when the field reads a 64-byte block with `DZP` clear (below) |
| K7 | `HANDLE_INDEX_BITS` 8 to 11 (an index up to 2047, a generation of 21 bits); `MAX_TABLE_BLOCKS` a board's number (`hal.MAX_TABLE_BLOCKS`, as `MAX_HANDLES` is), arm64's 13 to 125, so arm64's longest table is 2032 entries and every other board's stays 240 | `procd`'s handle table (Section 3.6's budget); owner ruling |

**K6 in full.** musl's `src/string/aarch64/memset.S` reads `DCZID_EL0` and
zeroes 64-byte blocks with `dc zva` when the register's low five bits read
exactly 4: block size 64 bytes and `DZP` (zeroing prohibited) clear. At EL0
`DZP` reads 1 when `SCTLR_EL1.DZE` is 0, so with `DZE` clear musl's check
fails and `memset` falls back on its store loop, which is correct; with
`DZE` set, `dc zva` is a store through the process's own translation, judged
by its rows as any store is. Either is safe; what M6 cannot have is the bit
left to the reset value, so that one profile zeroes by `dc zva` and the
other by stores, and a `dc zva` that some other code issues with `DZE`
clear traps and ends the process. M6 sets it: `memset`'s fast path is
musl's own, and no EL0 instruction is left to trap. U1's case reads
`DCZID_EL0` from EL0 and holds `DZP` clear, and a POSIX case `memset`s a
64 KiB buffer, misaligned at both ends, over a non-zero pattern and checks
every byte, on TCG arm64 and on `arm64-hvf`.

Not in M6, recorded as the kernel calls POSIX will want later, each with the
reason it is deferred:

- **A thread divert op** for asynchronous signal handlers (Section 3.8).
- **Level-3 tables on demand** instead of a static pool (Section 4.2).
- **Sub-pools** (`Pool.split`, reserved) for a per-process memory budget
  (Section 4.3).
- **A ready order in Waiter delivery.** A wait scans its attachments in list
  order and delivers the first ready one, with interrupts masked. A server
  with hundreds of connections (tmpfs, `piped`) pays that scan per message,
  and an early busy connection is always served first. M6's scale is tens
  of connections; the cases measure it before anything changes.

**Not needed:**

- **Process and System handles in messages** (§11): `procd` keeps every
  Process handle; clients name processes by pid.
- **A per-process stack length** (§11): the backend switches stacks.
- **A restartable area copy** (SO-268), which would let an area grow past
  the preemption stride: M6 loops in 8 KiB requests instead (Section 3.4).

**Paths.** A path rides as a `Read` area of up to `PATH_MAX` (4096) bytes,
one area and one copy op, read by each server of a chain at its own offset
through the forwarded obligation; `rename` and `link` lend two. A longer
path answers `ENAMETOOLONG` at the C boundary. The message body stays 128
bytes on every board.

## 6. Build

### 6.1 Where things go

| path | what |
|---|---|
| `posix/musl/` | the vendored musl, a Blade package (`musl`) |
| `posix/rt/` | `sosposix`, the backend: `src/core/` (the core), `src/cabi/` (the C boundary), `src/linux/` (the Linux front end, its generated `LinuxSyscall` table among it), `glue/` (the core's and the C boundary's C), `linux/` (the Linux front end's C); a hosted package with no `sos` dependency, whose kernel-facing calls go through the core's two traits (Section 6.7). A trait here is a table of functions in one module of the core, which `posixport` fills before the stack switch and a hosted test fills with its fakes: `__sos_syscall` is a non-generic export, called from C, of a package that cannot name `posixport`'s types, so it reaches the kernel side only through a static; an `any Trait` existential stored there would be a `Box`, which allocates, and the table is filled before the stack switch, when the backend allocates nothing (Section 3.1) |
| `posix/port/` | `posixport`, the core's kernel side, as `nsport` is `nscore`'s: the `sos` forms of the core's two traits, and `_start` with the start-up's kernel calls; every POSIX image links it |
| `posix/toybox/` | the vendored toybox, a Blade package building the image, with toybox's own `tests/` for the configured commands (Section 6.7) |
| `posix/tests/` | the C programs of the backend's guest cases and of the seam suite (Section 6.7), each a POSIX program written against the POSIX API alone; `layouts.c`, the decoder's layout asserts; `native-read/`, the native-export fixture (Section 3.1), shipped in no image; `split-check/`, the fixture trees of `posix_split`'s red cases; `spawner/`, the test root that launches one POSIX program with a spawn record and serves its fds 1 and 2 as a sink, for the cases that run without `procd` (finding 18) |
| `posix/libc-test/` | the vendored subset of musl's libc-test, with its expected-failure list (Section 6.7) |
| `posix/runner/` | `posixrun`, the single-boot runner's guest process (Section 6.8) |
| `drivers/nsproto/` | the namespace protocol, every namespace server's wire |
| `drivers/nscore/` | the hosted library every namespace server is built on: mount table, forwarding, covers, descriptions, area copies |
| `drivers/svc-namespace/` | `namespaced` |
| `drivers/imagefs/`, `drivers/svc-imagefs/` | the archive's hosted tree and its server |
| `drivers/tmpfs/`, `drivers/svc-tmpfs/` | tmpfs's hosted tree and its server |
| `drivers/svc-devfs/` | devfs (its tree is small enough to live in the process) |
| `drivers/pipeserve/`, `drivers/svc-pipe/` | `piped`'s hosted core and its process |
| `drivers/procproto/`, `drivers/procserve/`, `drivers/svc-proc/` | `procd`'s protocol, hosted core and process |
| `drivers/ttycore/`, `drivers/svc-tty/` | `ttyd`'s line discipline and its process (`nsproto` is its protocol) |
| `tools/vendor/` | the re-import tool for musl, toybox and libc-test |

The servers go in `drivers/`, following `svc-net` and `netserve`. A new
top-level `posix/` holds what is C and what exists only for POSIX.

### 6.2 musl as a Blade package

**Upstream and licence.** musl 1.2.6, MIT (its `COPYRIGHT` file is kept
whole). The pin file `posix/musl/VENDOR.toml` records the version, the
release URL, the tarball's SHA-256, the subset taken and every exclusion
with its reason (and the one generic source kept against musl's rule,
`vfork.c`), and any upstream security patch applied (none apply to
1.2.6 on aarch64: CVE-2026-40200 is 32-bit `qsort`, CVE-2026-6042 is the
`iconv` GB18030 decoder, which M6 does not reach; the pin records both as
reviewed).

**Layout**, with no upstream file edited:

- `upstream/`: the taken subset, byte for byte: `include/`, `src/` for every
  directory but `ldso`'s dynamic linker, `arch/aarch64/`, `arch/generic/`.
  Generic sources that an `arch/aarch64` source overrides (musl's own rule:
  `src/X/aarch64/Y.s` replaces `src/X/Y.c`) are left out, so every directory
  can be listed with Blade's `*` glob.
- `generated/`: the headers musl's build generates (`bits/alltypes.h`,
  `bits/syscall.h`, `version.h`), written by the import tool with musl's own
  `sed` rules.
- `sos/`: the overlay: `syscall_arch.h`, `clone.c`, `syscall_cp.c`,
  `unmapself.c`, `restore.c`, `posix_spawn.c`, `posix_spawnattr_setflags.c`
  and `map_file.c`. `vfork.s` has no overlay file:
  the import leaves it out and keeps musl's generic `src/process/vfork.c`
  (Section 2.1). Each file says why it exists (it holds an instruction Saw
  has no spelling for, or it reads musl's internal structures, or it asks the backend for what the
  backend offers). The backend
  they call is Saw.
- `Saw.toml`: `[native] c-sources` as directory globs; `include-dirs` in
  musl's order with `sos/` first; `c-flags` musl's own (`-std=c99
  -nostdinc -D_XOPEN_SOURCE=700 -fno-strict-aliasing -fexcess-precision=standard
  -frounding-math`); `optimize = "size"`; and `archive = true`, which has
  Blade link musl's compiled C as an archive (SL-1286, below).

**What Blade gives it.** Blade compiles a package's `[native] c-sources`
with the clang `sawc tools` names (`/usr/bin/clang` for
`aarch64-unknown-none-elf` on this machine), adding `-ffreestanding
-fno-builtin -ffunction-sections -fdata-sections`, which musl's own build
also uses but for `-fno-builtin`. Blade keys each object by compiler,
arguments and sources, so musl compiles once per build directory.

**musl is linked lazily, as an archive is.** That is how musl's own static
library is meant to link (`libc.a`, each object a member pulled in only for
a symbol something needs, its weak defaults standing where no strong
definition is pulled), and it is what lets a native libc replace musl a
family at a time with no edit to musl. The link order is:

1. the image's Saw object, into which sawc compiles every Saw package of the
   image: the core, the C boundary and the Linux front end, and any native
   export (`@export("read")`);
2. each package's compiled C in plan order, as objects: the program's
   (toybox's, or a test's), then `sosposix`'s glue;
3. musl's compiled C, as the archive Blade makes of it, after every object.

A symbol the first two define is never looked for in musl, so a native
`read` displaces musl's `src/unistd/read.c` member, which is never pulled
in, while musl's own callers of `read` reach the native one, and musl's
`stdio`, which reaches the kernel through `__syscall` and not through `read`,
still goes through the decoder to the same core. musl keeps roughly one
function per file, so a member is about one function. A native family must
define every global symbol of each member it displaces (`__errno_location.c`
defines `__errno_location` and the alias `___errno_location`): if a member
is still pulled for a symbol the family left out, its second definition is a
link error, never a silent choice of one.

A package's compiled C is linked as objects, whole, unless the package asks
otherwise, and musl's linked whole would make a native `read` a duplicate
definition. The archive link is SL-1286, "Blade: link a package's compiled C
as an archive" (question 17, ruled), which sawlang is building as an opt-in
key: a package that sets `[native] archive = true` has Blade archive its
compiled C with `llvm-ar` (the one `sawc tools` names) and pass the archive
to sawc with `--link-archive`, after the objects, in place of one
`--link-object` per object; a package without the key links its objects
whole, as before. The musl package sets it, and no other package of M6
does. M6's images
ship no native export, so only the `posix_native_read` fixture needs it, and
the shipped images link the same code either way: `--gc-sections` already
drops what nothing reaches, and the lazy link only stops pulling it in. The
pull rule differs in one respect the unit checks: musl's weak references
(`weak_alias` dummies that a strong definition replaces when its member is
linked) resolve to the dummy when nothing else pulls the member, which is
the behaviour musl's static library was written for; `posix_hello` and the
seam suite run on the lazily linked musl.

**The re-import.** `tools/vendor` (Saw) works on an extracted release: it
checks every file against the pin, copies the subset, drops the overridden
sources, writes `generated/` and the Saw.toml lists. Fetching and unpacking
the tarball are three commands in the package's README (a person runs them;
nothing in the gate reaches the network). Hashing and unpacking in Saw would
let the tool do all of it; the missing pieces (SHA-256, gzip, tar in std)
are filed as SL gaps rather than written in Python.

### 6.3 The binary128 helpers

aarch64's `long double` is IEEE binary128 in software, and a hosted
toolchain gets its arithmetic from `libgcc` or compiler-rt. sawc's std
defines the double-precision helpers in Saw (`std/builtins/float.saw`),
weak, but no binary128 ones. The set M6 needs is 24 symbols:

- the 16 that musl's `printf`, `strtold` and toybox's link reach (the
  toybox probe's link leaves 15 of them undefined): `__addtf3`, `__subtf3`,
  `__multf3`, `__divtf3`, `__eqtf2`, `__netf2`, `__getf2`, `__letf2`,
  `__extendsftf2`, `__extenddftf2`, `__trunctfsf2`, `__trunctfdf2`,
  `__fixtfsi`, `__fixunstfsi`, `__floatsitf`, `__floatunsitf`;
- 8 more that libc-test's links reach (SO-276): the comparisons `__gttf2`,
  `__lttf2` and `__unordtf2`, the 64-bit conversions `__fixtfdi` and
  `__floatditf`, and the complex multiplies `__mulsc3`, `__muldc3` and
  `__multc3` (C's `*` on `float complex`, `double complex` and
  `long double complex`).

They must honour the floating-point environment, because libc-test's math
tests change it: 198 of its 199 math tests set the rounding mode or test
the exception flags (SO-276). So each helper rounds by `FPCR`'s rounding
mode and raises its exceptions in `FPSR`, as compiler-rt's do through
`fp_mode.c`'s `__fe_getround` and `__fe_raise_inexact`.

They come from an **SL request** for binary128 helpers in `std/builtins`, as
the double ones are: Saw, weak, freestanding, nothing vendored (ruled,
question 6), reading and raising `FPCR` and `FPSR` as above. If it cannot
land before the backend's first unit needs `printf`, a **vendored subset of
compiler-rt's builtins** (Apache-2.0 with the LLVM exception), a second
vendored package, stands in until it does: the 24 sources and `fp_mode.c`,
which brings `__fe_getround` and `__fe_raise_inexact` with it.
libc-test's floating-point tests exercise them beyond `printf` (Section
6.7).

### 6.4 The archive and the images

**The archive format: `cpio` "newc"**, the format of Linux's initramfs. It
carries paths, modes, sizes, times and hard links; every host has tools that
list it; it is trivial to write and to index. imagefs scans it once at start-up
into an index in its own memory. Its symbolic links are not used: M6 has none
(Section 3.3), so toybox's command names are hard links. A custom format with a
sorted table would save that scan; at M6's size (one binary and a few dozen
links and files) it is not worth a format of our own.

**`sosimage` grows four things:**

- an `[archive]` table in an image description: entries that are a built
  package's sosimg (`{ path = "/bin/toybox", package = "sawos:posix/toybox" }`),
  a hard link (`{ path = "/bin/ls", link = "/bin/toybox" }`), an empty directory
  (`{ path = "/tmp", dir = true }`, the mount points), or a host file (`{ path =
  "/etc/profile", file = "..." }`), with modes. The builder builds each package
  for the board's `USER_IMAGE_BASE` through the POSIX link script, writes the
  archive, and makes it one more region row;
- a `blob` record kind, through which root gives that row to imagefs as a
  read-only `Memory` (rights `Map`, no `MapExecute`, no `Transfer`);
- `[[mount]]` entries in an image description, each naming a host process,
  a mount point and the mounted process (`{ host = "namespaced", at =
  "/tmp", server = "tmpfs" }`). For each, the builder makes one connection
  in the plan, gives its outlet to the host and its inlet to the mounted
  server, each under a tag their declarations reserve for mounts, and writes
  the host's mount points (tag to path) into the host's build input
  `mountconfig`, as `netconfig` is written for `svc-net`. The builder
  refuses a mount point the host's tree does not have as a directory (for
  imagefs, an archive `dir` entry; for devfs, a directory its declaration
  lists), two mounts at one point, and a mount
  whose host is not a namespace server;
- the spawner's System right names, which with the launch convention's
  five (`debug`, `process-self`, `clock-get`, `transfer`, `random`) make
  root's System set less `shutdown`, `console` and `entropy-add`:
  `process-create`, `mint`, `slab-donate`, `tier-get`, `stats-region-map`,
  `interrupt-bind` and `process-observe`. A declaration names the ones its
  process keeps, and the stock root mints its System sibling with exactly
  those; the builder grants them only to the process an image names as its
  `[image] spawner`, as `console` is granted only to the image's console,
  and refuses each by name in any other declaration and in an image with a
  hand-written root. `console` stays the console's and `entropy-add` stays
  refused in every declaration. `procd`'s declaration names the whole set.

**The toybox package.** `posix/toybox/` holds the vendored 0.8.15 subset:
`main.c`, `lib/`, the `toys/*/*.c` files the configuration enables, and
`generated/` (`config.h`, `newtoys.h`, `flags.h`, `globals.h`, `help.h`,
`tags.h`), produced by toybox's own scripts for the committed `.config`. The
import was proven on this machine without GNU `sed`: toybox's
`scripts/prereq/build.sh` builds a host toybox whose `sed` runs the header
generation. Licence 0BSD. Its `Saw.toml` has `[sos] emit = "sosimg"`,
`[sos.aarch64-unknown-none-elf]` with the POSIX link script, dependencies on
`musl` and `sosposix`, `runtime = true` (the backend carries the Saw
runtime's seams), and `[native]` with toybox's flags (`-funsigned-char
-fno-strict-aliasing -nostdinc`, `-DTOYBOX_VERSION="0.8.15"`,
`-DTOYBOX_SELF="/bin/toybox"`, the include directories of `generated/`, `.`
and musl). The configuration is the probe's plus `CONFIG_TOYBOX_FLOAT=y`,
which `seq` needs and the probe lacked, plus `stty` once a `linux/tty.h`
stand-in exists.

**The toybox patch.** toybox is built with `TOYBOX_FORCE_NOMMU`, so every
child it makes is `vfork()` and then child-side code; M6 has no `vfork`, so
the package carries one patch that computes that code's effect in the parent
and calls `posix_spawn`. Callbacks that ran in the child become data: file
actions, attributes, argv and envp. A draft was written and probe-built
against musl 1.2.6 for aarch64 (Appendix A): six files, about 170 lines
added and 90 removed, and the linked image has no `vfork` and no
`xvforkwrap`.

| file | change |
|---|---|
| `toys.h` | includes `<spawn.h>` |
| `lib/lib.h` | `xpopen_setup`'s callback becomes a spawn function; `xspawn` declared |
| `lib/xwrap.c` | `xpopen_setup` builds the file actions and spawns; new `xspawn`; `xwaitpid` of a negative pid |
| `toys/pending/sh.c` | `sh_spawn` in place of `sh_exec` as `run_command`'s callback; `subshell_spawn` in place of `subshell_callback`; `nommu_reentry`'s check |
| `toys/posix/xargs.c` | its direct `XVFORK()` becomes `xspawn` with file actions |
| `toys/posix/find.c` | `-exec ... +` keeps 4096 bytes of `ARG_MAX` for the command's own words, which it does not count, as `xargs` keeps them (Section 3.6's bound) |

*`xpopen_setup`* keeps its arguments but for the callback, now
`pid_t (*spawn)(char **argv, posix_spawn_file_actions_t *fa)`, and makes the
child's pipe wiring file actions, in the child-side code's order:

| child-side code (vfork) | file action (parent) |
|---|---|
| `close` the parent's end of each pipe it made | `addclose` of the same fd |
| stdin from the input pipe or `pipes[0]`: `dup2` to 0, `close` | `adddup2(in, 0)`, `addclose(in)` |
| stdout to the output pipe or `pipes[1]`: `dup2` to 1, `close` | `adddup2(out, 1)`, `addclose(out)` |
| swapping stdin and stdout (`pipes[1]` 0): `dup(0)` first | the parent makes that `dup(0)` itself, uses it as `out`, and closes it after the spawn |

It then calls `spawn`, or `xspawn` when there is none. `xspawn(argv, fa,
attr, envp)` is `xexec` turned into a spawn: `posix_spawnp` of `argv` (the
vfork child never ran a builtin in-process, since `toys.stacktop` was 0, and
neither does a spawn), or for a NULL `argv`, `posix_spawn` of `TOYBOX_SELF`
with a copy of `toys.argv` whose `argv[0][0]` has the high bit set, so the
parent's own argv is never written. Its failure is `xexec`'s: the message
`exec NAME`, and the status 126, or 127 for `ENOENT` (127 for a self
re-exec, as the vfork child's `_exit(127)`), returned negated, since there
is no child. `xpopen_setup` returns that negative status in place of a pid,
and `xwaitpid` of a negative pid returns the status, so `xrun`, `xpclose`
and `xrunread` callers (`find -exec` in M6) see what a child that failed to
exec would have reported.

*`sh_exec` as the callback of `run_command`* becomes `sh_spawn`, which does in
the parent what the child did:

| `sh_exec` in the vfork child | `sh_spawn` in the parent |
|---|---|
| `signify(SIGINT, 0)`, since `getpid() != TT.pid`: `SIGINT` ignored if the shell is interactive (the child reads the shell's own flag in the memory it shares), default if not | `SETSIGDEF` with `SIGINT`, always: every child takes `SIGINT` by default. The one deliberate change of behaviour, below |
| the `PATH` search with `access(X_OK)`; no builtin, `toy_shfind` being off with `toys.stacktop` 0 | the same search, in the parent, never a builtin |
| `fclose` of the script sources | nothing: a source with an fd came from `fpathopen`, which marks it `FD_CLOEXEC`, and an `fmemopen` one holds no fd |
| `environ` = the exported variables with `_=PATH` | the same vector, built the same way, as `envp`; `environ` points at it for the call and is restored |
| `execve(path)` | `posix_spawn(path)` |
| on `ENOEXEC`, `xexec("sh", "--", path, args)` | `xspawn` of the same argv; its `posix_spawnp` searches the exported `$PATH`, because `environ` is that vector during the call, as it was in the child; failure: `exec sh`, 126, or 127 for `ENOENT` |
| any other failure, or not found: `sherror_msg(name)`, `_exit(127)` | `sherror_msg(name)`, status 127 |

`run_command` stores a negative return as the command's exit status with no
pid, as it does for a builtin, so `$?`, pipelines and `wait_pipeline` see 126
or 127 as before. `sh_exec` itself stays for the `exec` builtin, which execs
in-process (Section 3.6).

*`subshell_callback`* becomes `subshell_spawn`, and the pipe on fd 254 is made
as before:

| `subshell_callback` in the vfork child | in the parent |
|---|---|
| `fclose` of the script sources | nothing, as above |
| `environ[1]` = `@PID,PPID` (the child's pid and its parent's) | `envp[1]` = `@PPID`, the shell's own `getpid()`; `nommu_reentry` checks it against `getppid()` alone. The child's pid cannot be known before the spawn and needs no check: fd 254's write end is held only by the shell that spawned it |
| `environ[2]` = `$=TT.pid` | the same string |
| `execv("/proc/self/exe")`, then `$_`, with `argv[0][0]` marked in the shared argv | `xspawn` with a NULL argv: `TOYBOX_SELF` with a marked copy; the `$_` fallback goes, as the child's environment never held `_`; failure: 127 |

*`xargs`*'s child closed fd 0 and opened `/dev/null` (or `/dev/tty` for `-o`)
there, set `--process-slot-var` in the environment, and called `xexec`. The
patch adds `addopen(0, path, O_RDONLY)` without `-a`; with `-a` the child's
open landed on a spare fd the command never names, and the patch drops it.
The environment variable is set by the parent, which the vfork child already
did by writing the shared `environ`. A failed spawn takes the status a child's
`waitchild` would have recorded (126 or 127; `xargs` goes on), and is not
counted as running.

**Changes of behaviour.** One is deliberate: **`SIGINT` in an interactive
shell's children.** toysh 0.8.15 ignores `SIGINT` when it is interactive
(`signify` installs `SIG_IGN` for it, and no handler unless a `trap` asks),
and a non-interactive toysh sets it to default at start-up. Its vfork child
calls `signify(SIGINT, 0)` before the exec, which, reading the interactive
shell's flag, installs `SIG_IGN` again, so upstream on no-MMU gives every
command typed at an interactive prompt an ignored `SIGINT`, and `^C` cannot
end it. The patch gives every child `SIGINT` by default instead, as bash
does and as Section 3.7's foreground rule and the transcript's `cat` line
need. Two more follow from having no child to run code: a spawn that fails
for want of resources reports as an exec failure (126, or 127 in toysh),
where `XVFORK` ended the program; and toysh's subshell marker carries one
pid where it carried two.

**The shell's features without fork** (the review's question 4). A
background command (`cmd &`) is a spawn like any other, its pid in the jobs
table, and `wait` reaps it with `waitpid`. A subshell `( ... )`, a command
substitution `$( ... )`, a backgrounded block and a compound command in a
non-last pipeline segment (`{ ...; } | cat`) all take toysh's no-MMU
subshell path: a spawn of `/bin/toybox` with the state sent on fd 254. A
here-document is an unlinked file in `$TMPDIR` or `/tmp` (`mkstemp`,
`unlink`, write, `lseek`), which tmpfs serves. **Process substitution is
cut.** toysh does support `<( ... )` and `>( ... )`, but passes the command
the path `/proc/self/fd/N` (its source says it produces that directly where
bash would use `/dev/fd`), and M6 has no `/proc`, so the command's open
answers `ENOENT`. It comes back with a `/proc` (Section 3.6's later form)
or `/dev/fd` nodes in devfs.

**The sites, against the M6 configuration.** Converted: `xpopen_setup` and
its callers (`find -exec` through `xrun`; `xvdaemon`, `xpopen` and
`xrunread` need no change), toysh's two callbacks, and `xargs`; `find`
keeps its `ARG_MAX` reserve. Excluded,
because the configuration does not build them: the direct `XVFORK()` callers
`time`, `setsid`, `netcat`, `openvt` and `oneit`; `timeout`, the other
`xpopen_setup` callback; and the raw `vfork()` callers in `pending/`
(`crond`, `dhcp`, `dhcpd`, `dhcp6`, `init`). `XVFORK` and `xvforkwrap` stay in
the library for them, unreferenced and dropped by `--gc-sections`; a later
configuration that enables one unconverted fails at its first run, because
`vfork` answers `ENOSYS` and `XVFORK` exits with that error. `setsid`'s
conversion, when it comes, is `POSIX_SPAWN_SETSID`, which the backend serves.

**Vendoring the patch.** The patch lives in the package beside the vendored
sources, `posix/toybox/patches/spawn.patch`, a unified diff against the
pinned release. `VENDOR.toml` records its SHA-256 and the files it touches.
`tools/vendor` applies it after checking the release against the pin, with
exact context and no fuzz, and refuses a hunk that does not apply, so the
vendored files are the release's with the patch applied, and a re-import of
the pinned release with the pinned patch reproduces them byte for byte. The
package's `c-flags` define `TOYBOX_SELF` as `"/bin/toybox"`, and the image's
archive puts toybox at that path; the subshell lines of `toybox_script`
fail if the two disagree.

**The POSIX link script** (`posix/rt/posix.ld`) is the board's user script
plus `.tdata`/`.tbss` with the symbols the backend's program header needs,
and `.init_array`/`.fini_array` kept. Its arena (the Saw runtime's) is small,
64 KiB, and serves the core's own small allocations (Section 3.1, rule 6):
the spawn plan, a directory fd's path. A spawn's argument block never lives
there: it is made 8 KiB at a time in a fixed staging buffer in the core's
static storage (Section 3.6). musl's `malloc` serves the program.

**The image.** One hand-written description,
`tests/images/posix_shell_arm64.toml`:

```toml
format = 1

[image]
name = "posix_shell"
board = "arm64-virt"
console = "uart.uart"
spawner = "procd"

[root]
package = "stock"

[[process]]
name = "uart"
package = "sawos:drivers/svc-uart-pl011"
on-exit = "shutdown"

[[process]]
name = "ttyd"
package = "sawos:drivers/svc-tty"
on-exit = "shutdown"

[[process]]
name = "namespaced"
package = "sawos:drivers/svc-namespace"
on-exit = "shutdown"

[[process]]
name = "imagefs"
package = "sawos:drivers/svc-imagefs"
on-exit = "shutdown"

[[process]]
name = "tmpfs"
package = "sawos:drivers/svc-tmpfs"
on-exit = "shutdown"

[[process]]
name = "devfs"
package = "sawos:drivers/svc-devfs"
on-exit = "shutdown"

[[process]]
name = "piped"
package = "sawos:drivers/svc-pipe"
on-exit = "shutdown"

[[process]]
name = "procd"
package = "sawos:drivers/svc-proc"
on-exit = "shutdown"

[[mount]]
host = "namespaced"
at = "/"
server = "imagefs"

[[mount]]
host = "namespaced"
at = "/tmp"
server = "tmpfs"

[[mount]]
host = "namespaced"
at = "/dev"
server = "devfs"

[[mount]]
host = "devfs"
at = "/term"
server = "ttyd"

[archive]
files = [
  { path = "/bin/toybox", package = "sawos:posix/toybox", mode = 0o755 },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/bin/ls", link = "/bin/toybox" },
  # ... one link per command
  { path = "/tmp", dir = true, mode = 0o755 },
  { path = "/dev", dir = true, mode = 0o755 },
  { path = "/etc/m6.sh", file = "posix/tests/m6.sh", mode = 0o644 },
]
```

with the limits it needs (Section 5's numbers, a `Pipe` slab of 256, and
slabs that back every row they can be asked for: attachments for the
servers' rows, `procd`'s and `PROCS_MAX` children's at `2 + FD_ROOM` each,
and handle blocks for the servers' tables, `procd`'s and `PROCS_MAX`
children's `Handle` rows, since `procd` sets those rows where the builder
sees none of them and the kernel attaches a row's blocks when the row is
set), and `procd`'s build input naming the first programs, here `/bin/sh`
alone, each with its argv and environment (`PATH=/bin`, `HOME=/`,
`TERM=vt100`), which `procd` launches at its start with the spawn right,
opening each and asking its `Image` through its own `namespaced` inlet
(Section 3.6).

### 6.5 Authority, rights and bands

- **Root delegates the spawner's System rights to `procd`.** §7 already
  says ordinary processes "ask the launcher service over a pipe", and §12's
  design test says splitting the launcher out of root must need no kernel
  change. It does not: `procd` is that split, holding a System sibling with
  root's set less `Shutdown`, `Console` and `EntropyAdd`: `ProcessCreate`
  to make processes, `Mint` to give each one a System sibling (Section 3.6,
  step 3), and the rest so that a launcher may give a process it makes what
  root could give a child, short of stopping the machine, claiming the
  console or crediting the generator with entropy. Physical memory stays
  out of its reach: `Physical` is an opt-in right of a pool and an
  allocation, which `procd`'s declaration does not ask. The builder grants
  the rights beyond an ordinary child's only to the image's `[image]
  spawner` (Section 6.4), and `procd` gives each process an ordinary
  child's (Section 3.6's tags). It is the one new grant of authority in
  M6, ruled by the owner (questions 4 and 19).
- **A client inlet carries its record's rights.** The stock root mints the
  inlet of a client, mount or console record with the record's keep word
  and gives it with that word: a declaration's `rights`, or by default the
  kind's whole ceiling (`post`, `wait`, `transfer`, `mint`). So `procd`'s
  `namespaced` inlet may be minted from, which its launching thread's is. A sibling
  adds no reach, only another holder of the same connection, which matters
  to a server that keys a client by its connection: such a server's
  clients name their `rights` without `mint`. `procd` keys a process by its
  own connection and makes that inlet itself, with neither `Mint` nor
  `Transfer`.
- **`procd` is part of the POSIX trusted base** (finding 4). It holds
  `ProcessCreate`, the Process handle of every POSIX process and the kill
  right over each, so a fault in it is a fault of every POSIX process.
- **Mount authority is a capability.** A mount handle is a connection to a
  host server bound by the host to one mount point (Section 3.3). Only the
  boot plan makes them in M6, from the image's `[[mount]]` entries: root
  creates each connection, gives the outlet to the host and the inlet to the
  mounted server, so `namespaced` hosts `/`, `/tmp` and `/dev` and devfs hosts
  `/term`, and ttyd holds exactly one handle, for `/term` on devfs. A server
  holding no handle cannot mount, and a handle mounts at one point only.
  Holding a handle is also how the host learns the mounted server died (the
  handle's peer-gone level). Dynamic mounts later are hosts handing out new
  handles over the same connection kind, under whatever policy decides who
  may ask.
- **Client memory through a forwarded obligation.** A server copies a
  client's areas through the request's obligation, gated by
  `PipeRequestRight.Area`. An obligation minted at a take or a delivery is
  capped by the taker's `PipeRequest` ceiling, but one that arrives in a
  message keeps the rights it was minted with, `Area` included: spec §2.7's
  exception for a received handle stands, so the receiver's own ceiling does
  not cap it. A launcher that must keep a mounted server out of client
  memory therefore narrows every server that could forward to it, or gives
  it no connection on which forwarded obligations arrive; narrowing the
  mounted server's own ceiling keeps it out only of the requests it takes
  itself. In M6 `namespaced`, every mounted server and `procd` are the POSIX
  trusted base, and none is narrowed.
- **Namespace authority is the connection.** A process can name only what
  the namespace connection it holds reaches; in M6 every POSIX process has a
  connection to the one `namespaced`, so there is one namespace. Per-process
  namespaces later are `procd` giving a different connection.
- **Ceilings.** `procd` narrows every POSIX child's ceilings: no
  `MapExecute`, no `Physical`, no `ProcessCreate` (it holds no System right
  that could), and a Process ceiling without `Kill` on other processes'
  handles (it holds none anyway).
- **Bands.** The UART driver at `Rt0` (as today); `namespaced`, imagefs,
  tmpfs, devfs, ttyd, `piped` and `procd` at `High`; POSIX processes at
  `Normal`: a server never runs below a client. A forwarding server is the
  next server's client, and they share a band, which the builder's rule
  allows. The image arms the tick, so a compute loop is preempted and `^C`
  reaches it.

### 6.6 QEMU cases and the first transcript

**The runner needs two features:** the single-boot suites of Section 6.8,
and a typed dialogue. Today a case types its
`stdin` after one `stdin_after` text. A shell session must type each line
after the prompt that asks for it, or the terminal's echo of type-ahead
lands in the middle of a command's output, as on a real terminal. A case
gains `dialogue = [{ after = "$ ", type = "ls /bin\n" }, ...]`, each `after`
matched in the console output past the previous one. Control bytes (`\x03`
for `^C`) are typed as any other; the serial line passes them through.
Nothing waits on time: the Ctrl-C case waits for text the command printed.

**Cases**, all arm64-only except the server cases. These are the kernel-near
cases, one boot each as every gate case is; the POSIX suites that need no
boot of their own run through the single-boot runner (Sections 6.7 and
6.8):

| case | what it holds |
|---|---|
| `ns_*` | `namespaced` with test servers mounted: longest-prefix forwarding, prefix stripping by the forwarded offset into the client's path area, a chain of three, a lookup held until its mount arrives, a mount handle given to a process that exits without mounting, after which a lookup under the point answers `ENXIO` (finding 8), `EXDEV` across mounts, a mounted server killed mid-chain (the client's call answers `PeerClosed`, later lookups `ENXIO`), a mount refused without a handle, a mounted server's `Covers` answered with the points below it and a `Lookup` of a covered name answering `EXDEV` (finding 6), a raw client's path with `.`, `..`, an empty component or a trailing `/` answering `EINVAL` at a server's root and under a mount point (finding 7), a far server's length query before it reads the path, and a raw forwarder's skip past the path answered `EINVAL` to the client with no server ended; and in `nscore`'s hosted tests, `Covers` refused on a namespace connection and the two mutants (`Covers` from any connection, `..` let through) failing, and over the fake transport's two outcomes of a bad area: a server op outside what was lent failing the test, and a client's broken area answering `NoArea` with the request dropped and the server's state whole |
| `imagefs_*`, `tmpfs_*`, `devfs_*`, `pipe_*` | each server driven by a Saw client through `namespaced`: open, read and write through areas (4 KiB in one area, 8 KiB in two, 64 KiB in 8 requests, a short one inline), stat, readdir into two areas with an entry across their boundary, `Lookup` on a directory and `EXDEV` at a covered name, rename and unlink while open, hard links, `Image` and its execute-bit refusal (finding 1), tmpfs's write generation (finding 2); a client whose sibling thread unmaps a read's buffer while the request is out, which ends with `BadBuffer` while the server's op answers `NoArea` and the server serves the next client with its state whole; pipes and end of file, `PIPE_BUF` in one area, a write over 4 KiB taken in part, and a writer whose buffer is gone at a held write's copy, which ends while the pipe keeps nothing of it and a reader then reads the bytes written before |
| `procd_*`, `ttyd_*` | spawn of a Saw child from the archive, wait, kill, zombies, orphans, a child ended for a bad buffer read back as killed by `SIGSEGV`; a spawn block of over 8 KiB in `SpawnArgs` pieces; from a raw `procproto` client: a parent killed between `SpawnBegin` and `SpawnGo`, and one killed between two `SpawnArgs`, each leaving no process, pid, record or handle behind (finding 4), a parent whose lent block is unmapped before a `SpawnArgs` copy, which ends with `BadBuffer` while `procd` releases the spawn and serves on, `procd_spawn_stall` (`SPAWN_PENDING_MAX` + 2 raw clients stop after `SpawnBegin` and `SpawnFds` with `FD_ROOM` inlets, a normal spawn still succeeds, the evicted clients' next messages answer `EAGAIN`), each misuse of Section 3.6's table answered as it says, a raw client's own `Image` through an `O_RDONLY` description of a mode-644 tmpfs file answering `EACCES` (finding 1), a `SpawnBegin` whose image is not a `Memory` with `Map` and `Transfer` (an inlet, a `Memory` narrowed to `Map`) answering `EINVAL` with `procd` serving on, and an exec whose sender keeps running and posts a `Wait`: it is ended, its `Wait` reaps nothing and is never answered, and the new image runs as its pid (finding 15); an exec in pid 1 leaving the machine up; `procd`'s budget (Section 3.6): a spawn past `PROCS_MAX` answering `EAGAIN`, a zombie counted until it is reaped, a fifth held `Wait` answering the oldest `EINTR`, a held `Wait` dropped when its claim is let go, `procd` stopping at its start, naming what is short, on a row below its budget, a System right or a `piped` inlet's `Mint` missing; a raw client without the spawn right answered `EPERM`; typed lines, erase, `^C` reaching `procd`, `/dev/console` reached through devfs's alias |
| `posix_start` | a C program launched by the test spawner (finding 18) with an argv and an envp its build input names: `argc` and each argv string, `environ`, `getauxval(AT_PAGESZ)`, 16 bytes at `AT_RANDOM` that are not all zero, `AT_UID` to `AT_EGID` 0 and `AT_SECURE` 0, a `_Thread_local` in `.tdata` and one in `.tbss`, constructors run in priority order before `main`, an `atexit` handler run at `exit`, and a native export of the test's own package answering through `cabi.c_ret` (-1 and `errno` `ENOENT`, and `errno` unchanged by an `Ok`); the program exits 55 only when every check held, and the spawner reads it back as exited 55 |
| `posix_exit_mask` | `posix_start`'s program calling `_exit(258)`, which the spawner reads as exited 2 (finding 3); `posix_exit_mask_mutant`, `exit` built without the `0xff` mask, must fail |
| `posix_thread_word` | a lock taken in a constructor of the program, at priority 101, and in `main` records the same owner word, and not zero (Section 3.1's thread register); `posix_thread_word_mutant_late`, `sosposix_init` placed with no priority so the program's constructor runs first, must fail |
| `posix_stack_overflow` | unbounded recursion ends the program at the page below its stack, which the spawner reads as a data abort (`DeathCause.Trap`); with 120 KiB of argv, a recursion through 240 KiB of stack returns and the program exits 0. `posix_stack_overflow_mutant_fixed`, the stack sized at `POSIX_STACK_LEN` without the argument block, must fail the second run |
| `posix_hello` | a C program through musl and the backend, launched by the test spawner with fds 1 and 2 on its sink (finding 18): `printf` (including `%Lf`), its argv and an environment variable from the record, one `write` of 10 KiB (40 numbered lines of 256 bytes) arriving whole and in order across the 8 KiB boundary, a line on fd 2, and `exit(3)` read back by the spawner as exited 3 |
| `posix_answers` | the fixed answers of Section 2.3 and Section 3.9 through musl: `uname`, the ids 0, `getpid` and `getppid` as the record gives them, `setreuid` of the ids it has and `EPERM` past them, `getrlimit` and `prlimit64` alike, `sysinfo`'s totals from the user pool, `sched_getaffinity`, `clock_gettime` of the realtime clock between two monotonic reads plus the record's offset (an order, never a duration), `gettimeofday` the same in microseconds, `clock_settime` `EPERM`; and each designed refusal: `symlink` `EPERM`, `readlink` `EINVAL`, `mknod` `EPERM`, `fsetxattr` `ENOTSUP`, `inotify_init1`, `copy_file_range`, `sendfile` and `timer_create` `ENOSYS`, `socket` `EAFNOSUPPORT`, `fork` and `vfork` `ENOSYS` |
| `posix_malloc` | `mallocng` over the chunk allocator, launched by the test spawner: many sizes, frees, a chunk returned to the pool (the pool's `Available` before and after, read through `sysinfo`'s `freeram`), `mremap` refused and `realloc` going on by copy, `PROT_EXEC` refused `EACCES`, and K6's 64 KiB `memset` over a pattern, misaligned at both ends |
| `posix_files` | `open`, `read`, `write`, `readv` and `writev` of three vectors, one longer than 4 KiB, whole; a pipe's `read` that answers after its first request's bytes; `getdents64` with a 64 KiB buffer answering at most 8 KiB; `lseek`, `stat`, `unlink` while open, `rename`, on `/tmp` and the archive; two processes appending 4 KiB records with `O_APPEND`, and two appending 32 KiB records through two `>>` opens, each record whole and contiguous; two processes sharing stdout's description after a spawn (`{ a & b; } > file`'s shape) writing 32 KiB records, each whole; two readers sharing a description reading 32 KiB each, each answer one contiguous range of the file and the two disjoint; a 32 KiB read 8 KiB short of the end answering 8 KiB and leaving the offset at the end; a 64 KiB `read` of a file as one transfer, `Begin` and 8 pieces; a 32 KiB `pwrite` and `pread`; two processes sharing one description each writing 16 KiB at once, each landing whole and contiguous; a truncate by path while another process writes 32 KiB, after which the file is the write then the truncate, or the truncate then the write, and never a mix; a path of `PATH_MAX` bytes and one longer (`ENAMETOOLONG`) |
| `posix_bad_pointer` | each child dies and its parent's `waitpid` reads killed by `SIGSEGV`: `read` into an unmapped address, `read` into a string literal (read-only), `write` from an unmapped address, `stat` of a path pointer past the mapping, `posix_spawn` with an argv string past the mapping; and a caught `SIGUSR1` whose `SA_RESTART` handler unmaps the buffer of a blocked pipe `read`, after which the writer's bytes end the reader and stay in the pipe for the parent to read. No case expects `EFAULT` |
| `posix_spawn_wait` | `posix_spawn`, `waitpid` statuses: exit codes, `_exit(258)` reporting exited 2 (finding 3), killed by signal, faulted; a mode-644 tmpfs file is `EACCES` (finding 1; the `O_RDONLY` half is `procd_*`'s, since the backend always opens `O_EXEC`); write, spawn, rewrite, restore the mtime, spawn again runs the new code (finding 2) |
| `posix_spawn_actions` | file actions applied in order: `addclose` (and of an fd not open, ignored), `adddup2` (onto itself clearing `FD_CLOEXEC`; `0` to `1` before a pipe to `0`, the swap `xpopen_setup` makes), `addopen` with `O_CREAT` in `/tmp` relative to an `addchdir_np`, `addchdir_np("/bin")` then the path `./ls`, which runs `/bin/ls` (finding 9), `posix_spawnp` with an `addopen(O_CREAT\|O_EXCL)` and a `PATH` whose first entry holds a mode-644 copy of the program, which succeeds with the second entry and creates the file once (finding 10), close-on-exec fds not inherited, a directory fd inherited with its path (the child's `fchdir` to it and `openat` of a plain name under it), the parent's table unchanged after; attributes: `SETPGROUP` (a `kill` of the new group reaches the child alone), `SETSID`, `SETSIGMASK` (a signal sent before the child unblocks it is delivered at the unblock), `SETSIGDEF` (an ignored `SIGTERM` defaulted in the child; a caught one is default in any case) |
| `posix_spawn_fail` | `posix_spawn` answers `ENOENT`, `ENOEXEC` (a text file), `EBADF` (an `adddup2` from a closed fd) and leaves no child (`waitpid` answers `ECHILD`); argv and envp counted at exactly `sysconf(_SC_ARG_MAX)` spawn, in `SpawnBegin` and as many `SpawnArgs` as the block needs (the guest case asserts no count; layer 1's hosted spawn tests assert the count for fixed argv shapes), and the child sees them whole, and one byte more answers `E2BIG` before anything is sent (finding 11); `posix_spawnp` goes past an `EACCES` entry of `PATH` to a later one; `fork` and `vfork` answer `ENOSYS` |
| `posix_spawn_nospawn` | a child spawned with `POSIX_SPAWN_NOSPAWN_NP` answers `EPERM` to its own `posix_spawn`, `posix_spawnp` and `execve`, and the `addopen` with `O_CREAT` of its refused spawn creates no file; a child spawned without the flag spawns a grandchild; `posix_spawnattr_setflags` admits the flag and answers `EINVAL` for a bit past it; `posix_spawn_nospawn_mutant_late`, a core that leaves the refusal to `procd`, must fail at the file it creates |
| `posix_alarm` | a caught `SIGALRM`: `alarm(1)`, then `pause()` until the handler's flag is set, each `pause` answering `EINTR` once the handler has run, whether the signal came before the park or during it (the case waits on the handler, never on the clock); `alarm(1000)` then `alarm(0)` answers more than 0 and at most 1000, and `getitimer` then reads zero (a stall long enough to break the lower bound outlasts the harness's timeout first); `setitimer` with an interval: the handler's count reaches 2, waited on; `ITIMER_VIRTUAL` is `EINVAL`; a negative `tv_sec` and a `tv_usec` of 10^6 are `EINVAL`, and the largest `tv_sec` is accepted and never fires before the case ends; a 1 µs interval with a caught `SIGALRM`, after which the parent's `kill -TERM` ends the child, read as killed by `SIGTERM` (finding 14); default `SIGALRM` ends a child, which its parent reads as killed by `SIGALRM` |
| `posix_alarm_race` | in an image with no tick, on one core, so the signal thread cannot run while the main thread does: `alarm(1)`, a spin on `clock_gettime` (a syscall that never reschedules) until the deadline has passed, then `alarm(0)` answers 0 and the `SIGALRM` handler runs at its return (finding 13). A stalled host only lengthens the spin. Two-core variant: the signal thread on core 1 is held by a probe hook between its wait's return and its delivery, and released only once the main thread's `alarm(0)` has answered; the handler must run exactly once. A mutant whose disarm raises on the deadline alone, ignoring the count `Disarm` answered, runs it twice |
| `posix_signals` | a caught `SIGUSR1` interrupting a blocked pipe read (`EINTR`, and `SA_RESTART`), default `SIGTERM`, `SIGKILL`, `SIGPIPE`; `raise` of a caught signal running its handler before `raise` returns, of a blocked one at the unblock, `gettid` equal to `getpid`, and `abort` ending a child killed by `SIGABRT` though a `SIGABRT` handler returns; a blocked `SIGUSR1` left pending across `exec`, delivered when the new image unblocks it, and an interval timer still firing after the `exec` (finding 16) |
| `posix_signal_storm` | the toggle-under-kill-storm case (finding 5): on arm64, and as a hosted test on two host threads (Section 3.8); the signal-state module's interleaving test and its ordering mutant are its hosted tests (U14g) |
| `posix_ipc_costs` | the process's exact syscall counts for each row of Section 3.10's table that has no signal traffic in its window, from `ProcessOp.Stats` before and after; the spawn row's child is held alive (blocked on a pipe the case holds) until after the second read, so no `SIGCHLD` is posted inside the window; the `waitpid` and `^C` rows, whose windows hold a post the signal thread takes on either core, are printed and not asserted (Section 3.10) |
| `posix_core` | a Saw program under musl's start-up, launched by the test spawner, that calls the core's operations directly and names no syscall number: it writes through `core.write`, installs a handler through `core.sigaction` with a frame writer of its own, and a signal it raises itself runs the handler once at `core.raise_self`'s return, one raised while blocked runs once at the `core.sigmask` that unblocks it, an ignored one and a default-ignored one run nothing, and a default-terminate one raised last ends the program with `0x100 \| sig` (Section 3.1); `posix_core_mutant_finish` must fail |
| `posix_core_files` | `posix_core`'s shape over the files: opens, reads, writes, stats, lists, renames and pipes through core operations alone, on `/tmp` and the archive (Section 3.1) |
| `posix_core_procs` | `posix_core`'s shape over processes and wakes: spawns a child and waits for it through core operations; a blocked core `read` of a pipe interrupted by a `SIGUSR1` the child sends answers `EINTR` with the handler run once, and with `SA_RESTART` the read is made again and answers the bytes the child writes after (Section 3.1); `posix_core_procs_mutant_woken` must fail |
| `posix_split` | the runner check of Section 3.1 over `posix/rt/src/`, the glue's objects and musl's defined symbols, with its six mutant trees refused by file and name |
| `posix_native_read` | the native `read` fixture beside musl's `fread` on one fd, its call counter at exactly the program's own `read` calls (Section 3.1); `_mutant_table`, `_mutant_noexport` and `_mutant_wholemusl` must fail |
| `toybox_script` | `sh /etc/m6.sh`: the commands of the transcript below, non-interactive, output asserted line for line, plus the spawn patch's paths and the shell's features without fork: `( ... )` and `$( ... )` (the re-exec of `/bin/toybox`, with a variable set before it read inside); `sh -c 'exit 4' & wait -n; echo $?` printing 4, before any `$( )`; `{ echo a; echo b; } \| cat` (a compound command in a non-last segment, a subshell) printing `a` and `b`; a here-doc (`cat <<EOF`, kept by toysh in an unlinked `/tmp` file); a missing command (127); a script without `#!` run through `sh --`; a file without its execute bit run through `find -exec` (126); `xargs` running a command with `/dev/null` as its stdin, and splitting a long input into more than one command with none refused; process substitution (`cat <(echo x)`) failing with `ENOENT`, as M6 cuts it (Section 6.4) |
| `toybox_shell` | the interactive transcript below, typed as a dialogue |

**The first transcript** (`toybox_shell`; lines the case types follow the
`$ ` they wait for; the kernel's and root's boot lines above are as every
case's):

```text
$ ls /bin
basename  cut       egrep     grep      md5sum    printf    sh        tee
...
$ echo hi | cat
hi
$ echo hello > /tmp/greeting
$ cat /tmp/greeting
hello
$ seq 1 10 | grep 1 | wc -l
2
$ false; echo $?
1
$ sh -c 'exit 7'; echo $?
7
$ sh -c 'echo started; exec yes > /dev/null'
started
^C$ echo $?
130
$ cat
hi
hi
^C$ echo $?
130
$ exit 3
```

`^C$ ` on one line is what Linux shows for a shell without job control: the
terminal echoes `^C`, the killed command prints nothing, and toysh prints its
prompt. The case types `^C` only after `started` appears, so the command is
known to be running. The `cat` lines are a command the interactive shell
spawned directly: the case types `hi`, waits for the terminal's echo and
`cat`'s copy, and only then `^C`. That `^C` ends `cat` because the spawn
patch gives every child `SIGINT` by default (Section 6.4); the `sh -c` line
holds regardless, since a non-interactive toysh sets `SIGINT` to default
itself at start-up. After `exit 3`, pid 1 has ended, `procd` ends with its
status, and root's plan stops the machine; the case asserts the stop's
status. `ls /bin` prints in columns because its output is a terminal
(`TIOCGWINSZ` answers 80 columns); the exact layout is asserted, and `[`
is its first name.

### 6.7 Test strategy: four layers

M6's tests are four layers, each as deep as the code it tests is ours. The
Saw core is ours entirely, so it is tested hardest; the decoder only
converts, so it is tested everywhere and shallowly; musl is tested where it
meets the backend, not in itself; toybox's own suite is the acceptance.

**1. The Saw core: as thorough as possible.** The core's kernel-facing parts
sit behind traits, as `uartcore`'s and `netserve`'s do: its I/O goes through
a transport trait (calls that lend areas, claims a wake can end, resolving a
claim again, dropping one), and its clock, parks and signal wait through a
second. The transport's shipped form is `sos`'s pipes and its hosted form
`nscore`'s fake transport, with the hosted cores as its
servers (`nscore`'s test servers, `pipeserve`, `procserve` over its fake
kernel, `ttycore`). Most of the layer is hosted Saw tests in `posix/rt/`'s
package over that fake, which needs no board and no kernel; a smaller guest
set (`posix_core`, Section 6.6) runs the same operations against the real
servers. It covers:
- every core operation, and every `Errno` each can answer, each reached by
  the server answer or the argument that produces it;
- every server outcome a call can meet: an area op that answers `NoArea`
  (the core's request dropped, its state whole), `PeerClosed` from a server
  that died (`EIO`, as the errors of Section 3.1 say), a pipe's last writer
  gone (end of file) and its last reader gone (`EPIPE`, `piped`'s answer), `Woken`
  with and without `SA_RESTART` (`EINTR`, or the request made again), each
  with the claim let go before the handler runs, an answer that came with the
  wake, a handler that jumps out, and short answers at
  the 4 KiB and 8 KiB boundaries, which a regular file's `read` loops past
  and a pipe's `read` returns;
- the fd table under `dup`, `dup3`, `fcntl` (`F_DUPFD`, `F_DUPFD_CLOEXEC`,
  `F_SETFD`, `F_SETFL`), close-on-exec at an exec and at a spawn, the
  reference count across `dup`s and `close`, and `O_APPEND`;
- spawn's file actions in every order Section 3.6 names, the plan built
  once, the `PATH` search, the attributes, the `SpawnArgs` sequence and
  `E2BIG`;
- the signal state (the storm case's hosted run, Section 3.8), `finish`'s
  handler runs and the frame writer's mask round trip.

**2. The Linux decoder: complete coverage, shallow depth.** Hosted tests of
`sosposix.linux` over the core and the fake transport:
- every syscall number of the probe (Appendix A) has at least one test,
  which calls `__sos_syscall` with that number's words and checks the core
  operation it reached and the result it wrote back (the value, `-errno`,
  the Linux struct); a number with a designed refusal (Section 2.3) is
  tested for that refusal, and an unknown number answers `-ENOSYS`. One
  test walks the decoder's own list of the numbers it has an arm for and
  fails for one no test names, so an arm added without a test is red;
- **the layouts**: the decoder writes each Linux struct through a table of
  its fields (offset and width) in `sosposix.linux`, so the table is the
  layout. A hosted test writes the tables out as a C header of
  `#define`s, and `posix/tests/layouts.c`, compiled for aarch64 against
  musl's own headers, holds every struct's `sizeof` and every field's
  `offsetof` to it with `_Static_assert`s: `struct stat`,
  `linux_dirent64`, `struct termios`, `struct winsize`, the kernel's
  `sigaction`, `siginfo_t`, `ucontext_t`'s `uc_sigmask`, `struct
  utsname`, `struct sysinfo`, `struct rlimit`, `struct timespec`,
  `struct timeval`, `struct itimerval`, `struct statfs`, `struct iovec`
  and the auxiliary vector's entry. Red case: `layouts_mutant`, a table
  with one field moved, which must stop the C compile.

**3. musl on the backend: test the seam, not musl.** C programs in
`posix/tests/seam/`, written against the POSIX API only and never against
musl's internals, so that when a native libc replaces a family, the
family's programs are its conformance tests unchanged. They run in the
single-boot runner (Section 6.8):
- `stdio`: `fread`, `fgets`, `fwrite`, `fflush`, `fseek` over musl's
  two-area `readv` and `writev`, with short reads from a pipe, and buffers
  and files sized at and across 4 KiB and 8 KiB;
- `dirent`: `opendir`, `readdir`, `rewinddir`, `closedir` over
  `getdents64`, on a directory of more entries than one 8 KiB answer holds;
- `malloc`: `mallocng` over `mmap` with a `brk` that never moves, many
  sizes, `realloc` across chunks, and memory given back;
- start-up: `argc`, `argv`, `environ`, `getauxval(AT_PAGESZ)` and
  `AT_RANDOM`, a `_Thread_local` variable, `.init_array` and
  `__attribute__((constructor))` order, `atexit`;
- the `posix_spawn` overlay: every file action and attribute through
  musl's `posix_spawn_file_actions_*` and `posix_spawnattr_*`;
- `sigaction` with handlers the backend runs: `SA_RESTART`, `SA_SIGINFO`'s
  `si_signo` and `si_pid`, the mask inside the handler, `raise`;
- `time`: `localtime` reading a time-zone file the archive holds
  (`TZ=:/etc/zoneinfo/test`, with an offset and a rule), `strftime`,
  `gettimeofday` beside `clock_gettime`;
- `passwd`: `getpwnam` and `getpwuid` reading `/etc/passwd` from the
  archive, past musl's `nscd` attempt, which answers `EAFNOSUPPORT`;
- `errno`: set by a failing call and read through `__errno_location`, kept
  across a successful call, and distinct from the core's own state.

Beside them, a **subset of musl's libc-test**, vendored in
`posix/libc-test/` by `tools/vendor` and run through the same runner. The
probe that settled it is SO-276, whose closing comment holds the counts.

- **The pin.** libc-test has no releases, so `posix/libc-test/VENDOR.toml`
  pins a commit: repository `https://repo.or.cz/libc-test.git` (the mirror;
  upstream `git.musl-libc.org` was unreachable when the probe ran), commit
  `63e36e934e8f2bedf645303a90b64098e2af6c8f`, checked by the SHA-256 of
  the uncompressed tar of that commit,
  `e3130643a9207b6ad229fcbda94c9361dca8abdf926b641583b21706ba11139b`, since
  the bytes of a gzip of it vary from one tool to another.
- **What is left out.** Two directories of the math tests' vectors are not
  under libc-test's MIT licence: `src/math/crlibm/` is under the GPL and
  `src/math/ucb/` under a licence of Sun's that limits what may be charged
  for a copy. Neither enters the tree, whose history is public. The tests
  that read them run over libc-test's own vectors (`sanity/`, `special/`).
- **What runs.** Every test of `functional/`, `regression/` and `math/`,
  sorted by what it needs:

  | dir | pure | pure+mem | backend | fork | threads | other | total |
  |---|---|---|---|---|---|---|---|
  | functional | 27 | 8 | 16 | 6 | 10 | 10 | 77 |
  | regression | 18 | 14 | 18 | 3 | 11 | 7 | 71 |
  | math | 199 | 0 | 0 | 0 | 0 | 0 | 199 |
  | all | 244 | 22 | 34 | 9 | 21 | 17 | 347 |

  *As built (U20):* 237 pass, 25 fail as `expected.toml` lists them, and 84
  are in no shard, as `not-run.toml` lists them: 62 math tests that have no
  rows for a 113-bit `long double`, which would pass whatever musl did; 18
  thread tests that do nothing certain when a thread cannot be made; and four
  shared objects. `functional/fnmatch.c` is left out for its licence. The
  tests are two programs that the archive links at each test's own path, and
  not one program each. What follows is the estimate this was planned from.

  The first three columns, 300 tests, are expected to pass on M6; the last
  three, 47, are the expected-failure list's first contents (`fork`,
  threads, and other needs M6 does not meet, such as `dlopen`), each entry
  with its reason. `api/` is compile-only, and one of its tests,
  `unistd.c`, fails to compile against musl 1.2.6's headers
  (`_PC_TIMESTAMP_RESOLUTION`); it is listed with that reason.
- **Five cheap patches.** Five of the 47 come off the list with small
  changes, which U20 carries as `posix/libc-test/patches/`, applied by
  `tools/vendor` with exact context as toybox's patch is: `tls_align` by
  linking its DSO object into the test as a plain object; `sscanf_long` and
  `pthread_atfork-errno-clobber` by one line each; `fflush-exit` and
  `vfork` by about 20 to 25 lines each, their child made with
  `posix_spawn`. With them, 305 run and 42 are expected to fail.
- **The backend tests' environment.** The `backend` column's tests need
  `/tmp`, `/dev/null`, `/dev/zero`, `/bin/sh` and `echo`, a `statfs("/")`
  that answers non-zero counts (imagefs's), a time-zone file, and
  `ENOTDIR` for a path through a file (`/dev/null/x`, devfs's). The suite's
  image carries all of them (Section 3.3's servers, the archive's
  `/etc/zoneinfo/test`).
- **The floating-point environment.** 198 of the 199 math tests change the
  rounding mode or test the exception flags. The arm64 kernel already saves
  and loads `FPCR` and `FPSR` with each thread's FP area (`FP_AREA_BYTES` in
  `hal/arm64/kernel/lib.saw`, `FPCR` at 512 and `FPSR` at 520, saved and
  loaded by `boot.S`), so a mode one thread sets is its own across every
  switch, and the binary128 helpers honour it (Section 6.3).
- **libc-test's own runner is not used.** It forks each test, sets
  `RLIMIT_STACK` to 100 KiB and gives a test 5 s. `posixrun` stands in for
  it (Section 6.8): it spawns each test with `posix_spawn`, with `argv[0]`
  the test's real archive path; the hang guard replaces the 5 s limit and
  asserts no time; it judges by the exit status and captures fd 1 (and 2)
  into the test's output. A libc-test test prints nothing when it passes and
  `file:line:` lines when it fails, so the whole test is the unit, judged by
  its status, and its lines are the failure's report. M6's stack is the
  backend's (Section 4.3), and no test relies on the 100 KiB limit to pass.
- libc-test hardly tests the binary128 helpers of Section 6.3, since its
  `long double` tests have no rows for aarch64's format. The case `binary128`
  does.
- musl is compiled with `-ffp-contract=off`. clang fuses a multiply and an add
  where musl's functions are written for two roundings, and `yn` was over
  three units in the last place off for it.

**4. Acceptance: toybox's own tests.** toybox's `tests/*.test` for the
configured commands, vendored with toybox (Section 6.1) and run by toysh
through toybox's own `scripts/runtest.sh` functions, one `.test` file a
runner test, with an expected-failure list of the testcases M6 fails. **M6
is done when that list holds only things M6 chose not to support** (job
control, `/proc`, symbolic links, process substitution, a command left out
of the configuration), each with its reason.

**Where they run.** Layers 1 and 2 are hosted (`HOSTED_TESTS`) and run in
every unnarrowed `make sos-test`. Layers 3 and 4 are single-boot suites
whose home is the arm64 hvf profile, `arm64-hvf` (`-accel hvf -cpu host`,
the virt board on GICv3, powering off through PSCI, on the virtual timer and
seeded from the device tree; SO-275 builds it), and which TCG arm64
(`--arch arm64`) can still run, more slowly. The seam suite, the full
libc-test subset and the toybox suite run under `--full` and must be green
before M6's last unit lands; the gate carries one or two quick shards (the
seam suite's `stdio` and `dirent`, and one toybox shard) on the arm64
profile, so a change that breaks the seam is red at once.

**Where there is no hvf.** `arm64-hvf` needs the host's hypervisor. The
runner asks for it before the profile builds anything, as sawlang's
freestanding runner asks for its emulators: where it is known absent (a
host that is not an Apple arm64 Mac, or `sysctl kern.hv_support` answering
0), the profile is skipped by name with the reason printed, and nothing is
skipped silently; where it cannot be determined (the `sysctl` fails or
answers something else), the profile fails by name. The gate server runs on
an Apple M4 Max with `kern.hv_support` 1, so the server runs `arm64-hvf`,
and that machine is where U19 to U21 must go green; a run elsewhere without
hvf can still run the shards on TCG arm64 with `--arch arm64`.

### 6.8 The single-boot runner

Layers 3 and 4, and any guest suite that is not testing the kernel itself,
run many tests in one boot: build the image, boot it once, run every test,
stop the machine, parse the results. A boot per test would spend most of a
suite's time booting.

**The guest side: `posixrun`**, a C program against the POSIX API (so it is
itself a seam test), the first program `procd` runs in a suite image, pid 1.
Its tests are listed in an archive file the shard's image description
names, `/etc/posixrun.list`: each a name, the program and its argv (for a
toybox test, `sh` and the `.test` file).
The list is text, one directive to a line, with blank lines and lines that
start with `#` skipped: `shard NAME`, `guard SECONDS` (the hang guard of
step 3) and `test NAME PROGRAM [ARG...]`. So the list holds everything the
guest needs to know of its shard, and the host checks the same file (owner
ruling, Dec 21).
It reads one line from its stdin, the console, after printing its ready
line: the names to run, or `*` for all of the shard. So rerunning one test
types a different line into the same image and rebuilds nothing. For each
test, in list order:

1. It prints `START name`.
2. It makes a fresh working directory, `/tmp/run/name`, and spawns the test
   with `posix_spawn`: that directory as its cwd (`addchdir_np`), stdin
   `/dev/null`, stdout and stderr one file in the directory, a process group
   of its own (`SETPGROUP` 0), the default dispositions.
3. It waits for the test with a **hang guard**: an `alarm` of the suite's
   guard length. When it fires, the runner records the test as hung and
   goes on to step 4. The guard guards against hangs and asserts nothing
   about time: a test that finishes is judged by its status alone, however
   long it took, and a hung test is red as a harness timeout is (CLAUDE.md's
   timing rule). The guard is measured in guest time, which follows the
   host, and the same shards run on `arm64-hvf` and on TCG, which is many
   times slower, so the guard is sized for the slowest profile a suite runs
   on, TCG arm64, and is the same on every profile: a generous multiple of
   the slowest test's TCG run. A test that needs more than that on TCG is
   split, not given a longer guard.
4. It kills **every process but itself** with `SIGKILL` (`kill(-1,
   SIGKILL)`, which `procd` serves as every POSIX process but the caller),
   and then reaps every child until `waitpid(-1)` answers `ECHILD`; being
   pid 1, it is the parent of every orphan the test left. Killing only the
   test's process group would not do: a test may make groups and sessions
   of its own (`SETPGROUP`, `SETSID`, toybox's `setsid`), a survivor
   outside the group would be re-parented to pid 1, and `waitpid(-1)` would
   then block on it and lose every later test of the boot. No test's process
   outlives its turn.
5. It prints the test's output file, each line indented, then its result
   line, and removes the directory.

After the last test it prints the count line and exits 0, which ends the
machine through `procd` and root's plan.

**The results format.** Every line the runner itself prints begins with
`@posixrun`, which no test output can begin with, since the runner indents
every line of a test's output:

```text
@posixrun ready shard=example tests=4
@posixrun START stdio_short_reads
  (the test's output, indented)
@posixrun RESULT stdio_short_reads exit=0
@posixrun START dirent_large
@posixrun RESULT dirent_large signal=SIGSEGV
@posixrun START sleep_forever
@posixrun RESULT sleep_forever hung
@posixrun START sed
  PASS: sed s
  FAIL: sed regex backref
@posixrun SUB sed PASS sed s
@posixrun SUB sed FAIL sed regex backref
@posixrun RESULT sed exit=1
@posixrun END run=4
```

`RESULT` carries `exit=N` or `signal=NAME` from `waitpid`'s status, or
`hung`, or `error=WHAT` when the runner itself could not run the test:
`error=mkdir` (no working directory), `error=spawn:N` (`posix_spawn`'s
error number) or `error=wait`. The host judges an `error=` as a failure
(owner ruling, Dec 21).

Three more lines say what would otherwise go unseen. `@posixrun CUT` follows
the output of a test that printed more than the runner keeps, and the host
accepts it only for a test the suite's case names. `@posixrun UNKNOWN word`
answers a typed word that is neither `*` nor a test of the shard, and the
host counts it as a failure. `@posixrun LEFT NAME` follows a test whose files
the runner could not all remove, which take room from the tests after it, and
the host counts it as a failure too.

An entry of `expected.toml` is met only by a test that ends as the entry's
`end` says (`exit=N` or `signal=NAME`) and prints a line that holds its `line`
(`""` for a test that prints nothing). An `error=` meets no entry.

A test that reports parts of itself (toybox's `runtest.sh` prints
`PASS: name` and `FAIL: name` per testcase) has those lines lifted by the
runner into `SUB` lines under its name, which the expected-results file can
name one by one. A libc-test test reports no parts: it is judged whole, by
its status (Section 6.7).

**A kernel crash or a hang** loses the rest of the boot. The last `START`
line names the test that was running, the host's hard-kill timeout (the
harness's, as every case's) ends a run that never prints `END`, and either
way the case is red, with the tests after it reported as not run.

**The host side** (`tools/sos_runner.py`, a case kind `suite`):
- parses the console into one result per test (and per `SUB`), refusing a
  transcript whose `END` count disagrees with the `RESULT` lines;
- compares them with the suite's checked-in expected-results file
  (`expected.toml`: each test's or testcase's expected outcome, `pass` by
  default, or `fail` with the reason), so a test that newly passes is
  reported too and its entry must go. `hung` is allowed only for a test
  that blocks forever by construction (it waits on a pipe nothing writes,
  say), and its entry says what the construction is; a test that is merely
  slow may never be expected `hung`, since the same test can hang on TCG
  and pass on `arm64-hvf`, and an outcome that flips with the host's speed
  is no expectation.
  The file is an array of `[[test]]` entries, each a `name`, optionally a
  `sub` (one testcase of the test), an `outcome` of `fail` with its `reason`
  or `hung` with its `construction`. An entry that says `pass` is refused:
  every entry is an exception that says why (owner ruling, Dec 21);
- judges a test that reports testcases by them: `runtest.sh` exits 1 when any
  testcase fails, so the test may end with a nonzero `exit=N` when it has a
  failing testcase and every failing testcase is expected to fail. A
  `signal=`, `hung` or `error=` is never explained by testcases (owner
  ruling, Dec 21);
- reports each failure by name, with its output lines;
- takes a subset: `--case NAME --test T1,T2` boots the shard holding them
  and types their names, which is how one test is rerun.

**Shards.** A long suite is split into shards, each a single-boot case
(`libc_test_1`, `libc_test_2`, ..., `toybox_tests_1`, ...), which the
runner's parallel jobs run side by side like any cases. Each shard's list is
its own build input; the host checks that every test the expected-results
file names lies in exactly one shard, so no test is dropped by a split.

The runner is not used for the kernel's own cases or for the cases of
Section 6.6, which hold kernel and server behaviour one boot at a time as
every gate case does.

## 7. Units

In dependency order. Each is one agent's work, lands on its own and is
tested on its own. The last column names the rulings of Section 8 a unit
builds on. SO-269, SO-270 and SO-271 are message areas' units 1 to 3 (the
ABI and the send side; the receive ops and the client's end; the lend's end
and forwarding, the far server's length query among it). A unit whose cases
move a path or data through the kernel needs SO-270; one whose cases forward
a request with its areas needs SO-271 too.

| # | unit | depends on | test plan | rulings |
|---|---|---|---|---|
| U1 | **arm64 limits (K1, K2, K3), the Timer's cleared count (K5) and `SCTLR_EL1.DZE` (K6).** Window, bodies, grant rows, kernel region, board RAM, handle blocks, extents; root's physical base apart from `USER_IMAGE_BASE`; board.toml and the builder's numbers; `TimerOp.Arm` and `Disarm` answering the fire count they clear. | - | a case mapping and touching 48 MiB in a process; a destination over 2 MiB loads; a 200-entry handle table; a Timer disarmed after its deadline passed with the interrupt not yet serviced answers 1, with a mutant dropping the catch-up; `DCZID_EL0` read from EL0 with `DZP` clear (K6), red under a mutant that clears `DZE` instead; the whole suite unchanged on every profile | Q5, K5 |
| U2 | **musl package.** `tools/vendor` for musl, the subset, `generated/`, `LinuxSyscall` generated from `bits/syscall.h`, the overlay with `__sos_syscall` as a stub answering `-ENOSYS`, Blade package with `[native] archive = true`, linked as an archive once SL-1286 lands (objects until then). | - | builds for aarch64; a C test (`strlen`, `qsort`, `snprintf` of integers, `strtol`) printing through a raw debug-print stub, on arm64 | Q1, Q15, Q17 |
| U3 | **binary128 helpers**: the 24 of Section 6.3, rounding by `FPCR` and raising in `FPSR`, by SL request or vendored compiler-rt (with `fp_mode.c`). | - | the helpers' own tests, each rounding mode among them; `posix_hello`'s `%Lf` line | Q6 |
| U4 | **`nsproto` and `nscore`.** The wire; path reading from area 0 at the forwarded offset, after the far server's length query, and splitting; every area op held to the lengths given or asked; the canonical-path check (finding 7); the mount table and longest-prefix match; forwarding with the obligation and the skip offset, a skip past the path answered `EINVAL`; covered names and the `Covers` exchange on the mount handle (finding 6); `EXDEV` across mounts; held lookups under an unmounted point and `ENXIO` when the mounter dies or exits first (finding 8); `ENXIO` after a mounted server's death; description connections and their attachments; area copies of one or two areas, copy before commit, and `NoArea` as "drop the request and release its state"; the server-side reply framing; `Begin`'s wire (a direction, a total, a token, an explicit start) and `Read` and `Write` with an explicit offset or a token; transfers keyed by the stamped pid and the token, with their refusals; the readers-writer lock as a hosted library every file server uses (the two sides, the arrival-order queue with reads batched up to the next write, release at the last piece, a short piece or the abandoned claim of `Begin`), over the fake transport. Hosted, over a fake transport that models areas and both outcomes of a bad one. | - (no kernel) | hosted tests for every op and refusal, each refused path shape with the `..` mutant, `Covers` refused on a namespace connection with its mutant, a three-server chain reading one path at three offsets, a death mid-chain, a far server's query and a forwarder's bad skip, a server op outside what was lent failing the test, a client's broken area answering `NoArea` with the server's state whole; `Begin`'s and the piece ops' bytes; the transfer key: two processes sharing one description each write 16 KiB at once, B's `Begin` and first piece arriving between two of A's pieces, and each write lands whole and contiguous (red: pieces that carry no token and are matched to the open transfer, under which B's first piece lands in A's range and the two interleave), a piece naming no transfer, an ended one or another process's token answering `EINVAL` and moving nothing, a `Begin` reusing a held key answering `EINVAL`, and a key free again after its transfer ends; and the lock, each case driven step by step and ordered by what each side does, never by time, each with its red case: two multi-request reads run together, the second's first piece answered while the first is mid-transfer (red: a lock exclusive for reads, which holds the second until the first ends); a write arriving mid-read waits, the read's later pieces answer the old bytes and the write lands after (red: a write that does not wait for readers); a read arriving behind a waiting write is held until the write ends and sees its bytes (red: a read that joins the running readers past a waiting write, which also starves the write); two appenders through two descriptions each placed whole (red: no lock, so their pieces interleave); a truncate arriving mid-write held until the write ends (red: no lock, so it cuts the write and the later pieces leave a hole); two readers of one description given disjoint contiguous ranges (red: a read's range not fixed at its start, so the pieces split the ranges); a transfer abandoned by its client releasing the lock, and the queue served (red: no release on abandonment, so the queued request is never answered and the test fails at its harness timeout); added to `HOSTED_TESTS` | Q2, Q3, Q18 |
| U5 | **The archive and mounts in `sosimage`.** `[archive]` (packages, hard links, directories, files), the newc writer, the row, the `blob` record; `[[mount]]` entries, their connections in the plan, the hosts' `mountconfig`, and their refusals. | U2 (a POSIX package to build) | builder tests (an archive's bytes, every refusal); a case where a Saw process given the blob lists it | Q9, Q10 |
| U6 | **`namespaced`** (`svc-namespace`) on `nscore`, hosting the plan's mounts. | U4, U5; SO-270, SO-271 | `ns_*` cases with small Saw test servers mounted, on the three gate profiles | Q4 |
| U7 | **imagefs**: the archive's tree on `nscore`, `Image` from a cache keyed by file, the execute-bit check (finding 1), the file lock's shared side (every request on it a read), a write `Begin` answering `EBADF`, a `Statfs` of real counts. | U5, U6; SO-270, SO-271 | `imagefs_*` cases through `namespaced`, on the three gate profiles; hosted tests of the newc index and of its reads under the lock: two readers of one description given disjoint contiguous ranges, a multi-request read clamped at the file's size; `statfs("/")` non-zero | Q18 |
| U8 | **tmpfs**: files, directories, hard links, unlink while open, rename, the write generation and its `Image` cache (finding 2), the execute-bit check (finding 1), the per-file readers-writer lock with `O_APPEND`'s start fixed at the write's start, a truncate (by any description or by an `O_TRUNC` open) on the exclusive side, and `Image` answering `ETXTBSY` during a write. | U4, U6; SO-270, SO-271 | hosted tests of the tree, and of the lock in tmpfs's own terms: an `O_APPEND` transfer and a single-request append from two descriptions, each whole; a truncate by an `O_TRUNC` open held behind a write transfer; `Image` during a write `ETXTBSY` and during a read served, never held; each red under the no-lock mutant; `tmpfs_*` cases through `namespaced` | Q12, Q18 |
| U9 | **devfs**: `null`, `zero`, `urandom`, the `/term` mount point and the `console` and `tty` aliases; `ENOTDIR` for a path through a node (`/dev/null/x`); `Begin` answering `EINVAL`. | U6; SO-270, SO-271 | `devfs_*` cases; an alias forwarding to a test server mounted at `/term`; `/dev/null/x` answering `ENOTDIR` | Q7 |
| U10 | **`piped`**: pipes over the description ops; held reads and writes, `PIPE_BUF` in one area op, a longer write taken in part, copy before commit, `NoArea` at a held copy leaving the pipe whole, end of file and `EPIPE`. Hosted core and process. | U4; SO-270 | hosted tests, exhaustive over the ring, with a writer whose buffer is gone at the held copy; `pipe_*` cases on the three gate profiles | Q16 |
| U11 | **`procproto` and `procserve`.** Pids given at creation, the half-built spawn and its record, the `SpawnBegin`, `SpawnArgs`, `SpawnFds`, `SpawnGo` order, its release on every path (parent death, misuse, `NoArea` or `PeerClosed` at a copy, `E2BIG`, eviction at `SPAWN_PENDING_MAX`) and every misuse's answer (finding 4), the spawn block's layout and bound, tree, groups and sessions from the spawn's attributes, spawn state, the exec's held signals, fence and replacement (findings 15 and 16), wait matching, status words (Section 3.6's table, `BadBuffer` and `BadArg` as `SIGSEGV`), signal routing and coalescing; hosted, over a fake kernel. | - | hosted tests for every op and every misuse, zombies, orphans, a spawn abandoned between `SpawnBegin` and `SpawnGo` and between two `SpawnArgs`, the cap's eviction by message order with stalled spawns, a `SpawnArgs` after the block is whole, a `NoArea` mid-block leaving `procd`'s table whole, a failed spawn showing no pid, exec replacement with signals held and the old process ended, an exec in pid 1 | Q11 |
| U12a | **The spawn record in `procd`'s pool memory** (`procserve`, Section 3.6): the `Host` allocates a half-built spawn's record from the user pool at `SpawnBegin`, charged to `procd`; each piece of the block is copied from the client's areas straight into the record at `RECORD_HEADER_BYTES` plus its offset; at `SpawnGo` the block is held to its layout where it lies and the header is written with `procproto.record`'s writer, with a spawn's pending set and timer words zero; the record is the child's once `ProcessCreate` answers, and every other ending frees it. A raw client's blocked and ignored sets lose `SIGKILL` and `SIGSTOP` and its umask is cut to `0o777` before the header is written, as `sigprocmask` and `umask` cut them, so the child's reader never refuses a header `procd` wrote. Hosted. | U11, U14a | hosted tests over the fake host, whose pool bytes are not zero: the header read back with the child's reader, a later piece at its record offset, the clock offset, a spawn's exec words zero, the cut words, no record held after each ending; a `HOSTED_MUTANTS` row for each | Q4 |
| U12b | **The `process-create` right and `[image] spawner`** in the image builder (Section 6.4): the System right name, granted only to the process an image names as its spawner, as `console` is granted only to its console; the key in `docs/formats.md`; the builder's refusals of a spawner the image has no process of and of the right asked for by any other process. | U5 | the builder's tests: the right in the spawner's grant and in no other, each refusal by name; `check-tree` over every description | Q4 |
| U12d | **arm64's longer handle tables (K7).** `HANDLE_INDEX_BITS` 8 to 11; `MAX_TABLE_BLOCKS` moved to each HAL, arm64's 125 and every other board's 13; the comments that name the 8-bit split (`NO_HANDLE`'s "low byte"); the cases that write 240 in read the board's longest table instead. | U1 | on arm64 a child whose row is the longest table holds every entry and one more is refused (`child_blocks_fill`, `handle_blocks_past_longest` at 2032 and 2033); the same cases at 240 on the other boards; `handle_remint` and `handle_malformed_word` unchanged at the new split; the whole suite unchanged on every profile | - |
| U12e | **The spawner's System rights and client inlets' rights** (Sections 6.4 and 6.5). The builder's spawner set, root's System set less `shutdown`, `console` and `entropy-add`: the names `mint`, `slab-donate`, `tier-get`, `stats-region-map`, `interrupt-bind` and `process-observe` beside `process-create`, each granted only to the spawner and refused by name in any other declaration and under a hand-written root, as `process-create` is, with the rules for `console` and `entropy-add` as they are; `bootplan.RightName`'s cases and root's `system_right`, root minting the spawner's sibling with exactly the plan's set; the stock root minting a client, mount or console inlet with its record's keep word (and `Transfer` for its give) in place of a fixed `Post` and `Transfer`; every client record of the tree read for a server that keys its client by its connection, whose record then names its `rights` without `mint`; `docs/formats.md` (the `system` record's names, `[image] spawner`). | U12b | the builder's tests: each spawner name in the spawner's grant, refused by name in another declaration and under a hand-written root, and `console` and `entropy-add` refused in the spawner's as before; a client record without `rights` carrying the `pipe-inlet` ceiling's whole word in the plan, one with `rights` its own; `check-tree` over every description; stock-root cases: the spawner reads its System handle's rights word, root's set less `Shutdown`, `Console` and `EntropyAdd`; a client whose record names no `rights` reads `Post`, `Wait`, `Transfer` and `Mint` on its inlet and posts through a sibling it mints, and one whose record names `post` and `transfer` reads those alone; red: a root that mints every inlet with `Post` and `Transfer` | Q4, Q19 |
| U12f | **`procd`'s caps, the spawn right and the carried image in the core** (`procproto`, `procserve`; Section 3.6). `PROCS_MAX`: a process counts from its create until it is reaped, an exec's old image until its death is read, and a `SpawnGo` past it answers `EAGAIN` before the `Host` is asked for anything; `WAITS_HELD_MAX`: a `Wait` that finds it held answers the oldest `EINTR` and is held in its place, and the core drops a held `Wait` whose claim the host reports let go; the spawn right: a bit per process, a child taking its parent's (a connection no process owns counting as a parent that has it) less `SpawnBegin`'s `FLAG_NOSPAWN`, an exec keeping the caller's, `FLAG_NOSPAWN` beside `FLAG_EXEC` `EINVAL`, a `SpawnBegin` from a process without it `EPERM` with its handles released and nothing allocated; the header's `RECORD_NOSPAWN` with `RECORD_VERSION` 2, the reader admitting the flag; `SpawnBegin`'s first handle the executable's image: the core's `Handle` says a handle's kind and whether a `Memory` holds `Map` and `Transfer`, `spawn_begin` answers `EINVAL` otherwise, and `ChildSpec` carries the image where it carried the executable's connection, so the `Host` creates from it and asks no server. Hosted. | U11, U12a, U14a | hosted tests over the fake host: a `SpawnGo` past `PROCS_MAX` answering `EAGAIN` with the fake's create never called and the spawn released, a zombie counting until reaped and an exec's old image until its death; four held `Wait`s and a fifth answering the oldest `EINTR`, a held `Wait` dropped at its claim's end and never answered; a spawn from a process without the right answering `EPERM` with the fake's handles and records unchanged, the right inherited, dropped for a child and its grandchild, kept across an exec, `FLAG_NOSPAWN` beside `FLAG_EXEC` refused, a child of a connection no process owns holding it; the header's flag written exactly when the right is dropped and read back by the child's reader; a `SpawnBegin` whose first handle is an inlet, or a `Memory` without `Map` or without `Transfer`, answering `EINVAL`; a `HOSTED_MUTANTS` row for each rule | Q19 |
| U12c | **`procd`** (`svc-proc`). The executable's image `SpawnBegin` carried, its kind and rights read from its word before any use, and no call to a server a client chose; destination sizing, the spawn block copied by area ops into the record as its pieces come, the record's header written with `procproto.record`'s writer at `SpawnGo` (Section 3.6), gives under the record's tags (the System sibling an ordinary child's), signal pipes and the fence, each process attached before its start, ending the old image at an exec, the RTC offset with the window released after it; the first programs of its build input, each opened and its `Image` asked through `procd`'s own `namespaced` inlet, launched at its start with the spawn right; its budget (Section 3.6): U12f's caps over the kernel, each held `Wait`'s claim watched on the Waiter, its rows declared (`attachments` among them) and checked at its start with its System rights, its pool's rights and its inlets' `Mint`, each child's rows set (`attachments` among them), a full table or an `Attachment` row at its limit a stop. | U1, U7, U8, U12a, U12b, U12d, U12e, U12f; SO-270, SO-314, SO-316, SO-317, SO-318, SO-322 | `procd_*` cases: spawn a Saw child from the archive, which reads its record with `procproto.record`'s reader and prints its pids and its tags' kinds, wait, kill, zombie, a parent killed mid-request leaving nothing behind, a block over 8 KiB, a parent's block unmapped before a `SpawnArgs` copy, `procd_spawn_stall` with `FD_ROOM` inlets in each stalled spawn, each misuse, the raw exec, pid 1's exec, a raw client's own `Image` through an `O_RDONLY` description refused `EACCES`, a bad-buffer death read as `SIGSEGV`; a `SpawnBegin` whose image is not a `Memory` with `Map` and `Transfer` answered `EINVAL`, `procd` serving on; a spawn past `PROCS_MAX` answering `EAGAIN`; a held `Wait` dropped when its claim is let go, and the oldest answered `EINTR` past `WAITS_HELD_MAX`; a child spawning a grandchild through the namespace sibling `procd`'s chain gave it; the first program of the build input running as pid 1 with the spawn right; `procd` stopping at its start, naming what is short, on a row below its budget, a missing System right and a `piped` inlet without `Mint`; a raw client without the spawn right answered `EPERM`; each with its mutant | Q4, Q19 |
| U13 | **`ttycore` and `ttyd`** (`svc-tty`), mounted on devfs, and the runner's `dialogue`. | U9, U12; SO-270, SO-271 | hosted tests of the line discipline over a fake UART, a line kept for the next reader after a `NoArea`; `ttyd_*` cases typing lines, erase, `^C`, `/dev/console` through the alias | Q7 |
| U14a | **The spawn record** (`procproto.record`, Section 3.6, finding 17): the header's writer and reader with the version word and each field's refusal, the block's reader that allocates nothing (`BlockView`) with `parse_block` built over it, the table of tags; the unit of `SpawnBegin`'s timer words, nanoseconds, stated in `procproto`'s wire; `procproto.FdKind` given `nsproto.FileKind`'s numbering and its name `CharDevice` for a device, so a kind crosses the record, the block and `nsproto` as one number, with `procserve`'s tests moved with it. Hosted. | U11 | hosted tests: the header's bytes at each offset against a hand-written record, a round trip of every field, each refusal by its field, `BlockView` and `parse_block` agreeing on every block of the block's tests and refusing each bad one with the same error, the header's reader and `BlockView` read a record held in a fixed array, holding no `Vector` and answering none; `HOSTED_MUTANTS` rows: a reader that skips the version check, a writer that swaps two fields' offsets, a `BlockView` that does not hold an fd record's path inside the block | Q1, Q11 |
| U14b | **The backend's start-up** (`sosposix` and `posixport`): the core, C-boundary and Linux front-end modules under Section 3.1's six rules and their glue files; `_start` (the System, the Process, the boot set, the record read through U14a's reader, the stack sized from the arguments with its guard page, the switch), the fd table built from the record and the inlets under their tags, the record released; `linux/start.c` (`__sos_crt_entry`, the auxiliary vector, `sosposix_init` at its `.init_array` priority); the thread word in `glue/core.c`; `glue/cabi.c` (the errno table and `sos_errno_slot`) with `cabi.c_ret`; the POSIX link script; `finish` as the one epilogue, with nothing yet to run; `__sos_syscall` and `linux.ret` with the arms the start-up and the end reach (`set_tid_address`, `exit`, `exit_group`, the `0xff` mask: finding 3); the test spawner (finding 18), which writes a record and gives its handles as `procd` will, and reads the program's death. | U1, U2, U3, U14a | `posix_start`, `posix_exit_mask` and its mutant, `posix_thread_word` and its mutant, `posix_stack_overflow` and its mutant; layer 1's start-up tests (the record to the core's state and fd table, each missing tag's refusal, the stack's length for given arguments, the exit mask); layer 2's arms, an unknown number's `-ENOSYS` and the arm-walk test | Q1, Q13, Q15 |
| U14c | **The first write**: `cabi`'s views (buffer views, paths, iovecs, fds); the core's I/O transport trait with its `sos` form and its hosted form over `nscore`'s fake transport; `write` and `write_vec` on a description (the bytes inline when they fit, else one `Read` area or two, a request per 8 KiB, the loop to the count or a short answer, `PIPE_MSG_AREAS` vectors a request in 4 KiB pieces, a `writev` of at most `PIPE_BUF` gathered into one buffer first, `PeerClosed` as `EIO` and a server's `EPIPE` as `EPIPE`); the decoder's `write` and `writev` arms; the test spawner's sink for fds 1 and 2. | U3, U14b; SO-270 | `posix_hello`; layer 1's write tests over the fake transport with `pipeserve` as the server (each request shape at 104, 4096 and 8192 bytes and one past, a 20 KiB write in three requests, a short answer ending the loop with the count so far, a gathered `writev` of three vectors in one area, a 6 KiB vector lent in two pieces, the last reader gone as `EPIPE`), each held by a `HOSTED_MUTANTS` row; layer 2's two arms | Q1, Q2 |
| U14d | **The C side's layouts and the fixed answers**: the Linux layout tables of every struct Section 6.7 lists, the hosted test that writes them as a header, `posix/tests/layouts.c`; the arms whose answers are fixed or come from the record, the pool and the clock (identity, `getpid`, `getppid`, `uname`, `sysinfo`, `getrlimit`, `prlimit64`, `sched_getaffinity`, `clock_gettime`, `gettimeofday`, `clock_settime`) through the core's second trait (the clock and the pool), and every refusal of Section 2.3 that takes no file or path the backend must resolve. | U14c | `posix_answers`; `layouts.c` and `layouts_mutant`; layer 1's tests of the realtime offset and the ids; layer 2's numbers for its arms | Q1 |
| U14e | **Memory**: the chunk allocator of Section 4.3 (chunks from the user pool at 256 KiB, doubling, page runs first fit, a run handed out again inside a kept chunk cleared, a request larger than a chunk in a chunk of its own, a wholly free chunk unmapped and released) behind the core's second trait; anonymous `mmap`, `munmap`, `mprotect` (read and write, `PROT_EXEC` `EACCES`), `brk`'s break that never moves, `mremap`'s `ENOMEM`; a map of a file answers `ENODEV` until U15 fills a private one by a read. | U14d | `posix_malloc`; layer 1's allocator tests over the fake (first fit, the doubling, a chunk released whole and only whole, a request larger than a chunk, an `munmap` of part of a run giving back that part alone, a run handed out again inside a kept chunk reading zero and a fresh chunk's run left as the pool gave it), each held by a `HOSTED_MUTANTS` row; layer 2's memory numbers | Q13 |
| U14f | **`posix_split`**: the runner check of Section 3.1 over `posix/rt/src/`, the glue's objects and musl's defined symbols, after the arm64 build of `posix_start`'s image, and its fixture trees under `posix/tests/split-check/`. | U14b | `posix_split` green on the tree, and its six fixtures each refused by file and name: a core file importing `sosposix.linux`, one naming `LinuxSyscall.Openat`, one declaring a `LinuxStat`, a core file declaring `malloc` as a foreign function, a `glue/core.c` calling `getenv`, and a decoder arm walking a path's bytes with a pointer of its own | Q1 |
| U14g | **The signal state and `finish`'s handlers**: the signal-state module of Section 3.8 (one atomic disposition word per signal, the atomic blocked and pending sets, both sides written as steps: an arrival's set-pending-then-read-mask and `sigmask`'s store-then-re-read), set up from the record's blocked, ignored and pending sets; `sigaction`, `sigmask` and `raise_self`; `finish` running each caught, pending, unblocked signal's handler through the frame writer that came with its `SigAction` (the core calls the writer through a `FuncPointer` rebuilt from the address the action carries; the call through a pointer a front end's writer makes to the handler stays the glue's) and applying the mask the writer hands back. | U14c | `posix_core` and `posix_core_mutant_finish`; the interleaving test of one arrival against one lowering, every interleaving, with its ordering mutant (a `sigmask` that does not re-read the pending set after its store); layer 1's handler runs, the frame writer's mask round trip and `raise_self` of each disposition | Q11 |
| U15 | **The backend's files.** The fd table's operations (`close`, `dup`, `dup3`, `fcntl`), the cwd string and lexical `..`, the rest of the `nsproto` client, paths lent as areas, the reads and their 8 KiB loops by fd kind, a regular file's transfer over 8 KiB as a posted `Begin` of its direction on both paths (U14c's write loop gains it), pieces back to back and the resolve of `Begin`'s claim, `readv` in 4 KiB pieces, `getdents64`'s clamp, `Lookup` for plain names and the `EXDEV` retry, every file and name operation and its decoder arm, `fchown` and `fchownat`, `ioctl`, `poll`, pipes, a private map of a file filled by a read; the native `read` fixture. | U7, U8, U9, U10, U13, U14c, U14d, U14e; SO-270 | `posix_files`, `posix_bad_pointer`'s file rows; the file rows of `posix_ipc_costs`; layer 1's file, fd-table and short-answer tests; layer 2's file numbers; `posix_core_files`; `posix_native_read` and its three mutants (once SL-1286 lands); layer 1's transfer tests over the fake transport, which puts a second client's write between two of a transfer's pieces and must find it held until the transfer ends, red under a mutant core that sends a long transfer as plain requests with no `Begin` (a guest case cannot go red reliably on that mutant, since its interleaving needs two writers to meet between pieces, so the red case is the hosted one) | Q17, Q18 |
| U16 | **The backend's processes and signals.** The `posix_spawn` overlay, `__sos_posix_spawn` and the core's spawn (`EPERM` before anything else when the record says the process may not spawn, and for an exec too; `POSIX_SPAWN_NOSPAWN_NP` through the overlay's `posix_spawnattr_setflags` and `sos_spawn.h` to `SpawnAttrs.no_spawn` and `SpawnBegin`'s `FLAG_NOSPAWN`; the executable's `Image` on its own `O_EXEC` description before `SpawnBegin`, for a spawn and an exec, its `EACCES` moving the `PATH` search on, its `ETXTBSY` the call's answer, the description released and the `Memory` carried in `SpawnBegin`; the `ARG_MAX` bound and `E2BIG`, the fd and cwd plan built once, every file action, the `PATH` search against the plan's cwd, the attributes, the block made 8 KiB at a time in the static staging buffer and sent in `SpawnBegin` and `SpawnArgs`, `SPAWN_META_MAX`, the request), `execve` with the fence, the pending set and the timer carried, `wait4`, `kill`, the decoder's `tkill` of the caller's own id and `gettid` (Section 3.8), the signal thread on its Waiter (Timer first, pipe last), driving the arrival side of U14g's signal state (finding 5), wakeable calls, `finish`'s `Woken` step and `SA_RESTART`, the Linux front end's frame writer, the decoder's `rt_sigaction` and `rt_sigprocmask`, the record's timer armed at start-up, the start-up's refusal of a `TAG_NAMESPACE` inlet without `Mint` or `Transfer` (a skew, as a missing tag is), and `alarm`/`setitimer` on the thread's Timer with the value checks and the disarm's raise (findings 13 and 14). | U12, U14g, U15; SO-270 | `posix_spawn_wait` (a grandchild spawned through its parent's minted namespace opens a file), `posix_spawn_nospawn` and its mutant, `posix_spawn_actions`, `posix_spawn_fail`, `posix_signals`, `posix_signal_storm`, `posix_alarm`, `posix_alarm_race`, `posix_bad_pointer`'s spawn and handler rows; `posix_signals`' `raise` rows (a caught signal raised runs its handler before `raise` returns, a blocked one at the unblock, and `abort` ends the process killed by `SIGABRT` even with a `SIGABRT` handler that returns); `posix_core_procs` and `posix_core_procs_mutant_woken`; the rest of `posix_ipc_costs`; layer 1's spawn and signal tests; layer 2's remaining numbers | Q11 |
| U17 | **toybox and the M6 image.** `tools/vendor` for toybox with the spawn patch (applied with exact context, its refusal of a hunk that does not apply), the patch itself (`xpopen_setup`, toysh's two spawns, `xargs`, `find`'s reserve; Section 6.4), the package with `TOYBOX_SELF` and `TOYBOX_FLOAT`, toybox's `tests/` vendored beside it, the probe run again on the patched build, the image description, `/etc/m6.sh`, the transcript cases. | U5, U16 | `toybox_script` with the patch's paths and the shell's features, `toybox_shell`; the import tool's refusal of a changed hunk | Q14 |
| U18 | **The single-boot runner** (Section 6.8): `posixrun`, the `suite` case kind in the runner (parsing, the expected-results file, failures by name, `--test` subsets, shards and the check that every test lies in one shard), the results format. | U16 | the host parser's tests over fixture transcripts (a crash mid-test, a hung test, an `END` count that disagrees, a `SUB` line, a newly passing test); a small suite of C programs whose results it reports exactly, on `arm64-hvf` and TCG arm64: one passing, one failing, one that blocks forever by construction (a read of a pipe nothing writes) and is reported `hung`, and one that spawns a child with `SETSID` which sleeps forever and then exits, after which the next test still runs and the child is gone; red without the kill of every process (with only the test's group killed, the shard stops at the survivor) | - |
| U19 | **The seam suite** (layer 3's C programs, Section 6.7) in shards, with the archive's `/etc/passwd` and time-zone file, and the gate's quick shard. | U17, U18 | every program green on `arm64-hvf` and TCG arm64; the gate's shard | - |
| U20 | **libc-test's subset** (SO-276's findings, Section 6.7): `tools/vendor` for libc-test with its pin (the commit and the uncompressed tar's SHA-256), the 347 tests sorted as SO-276 sorted them, the five patches, the expected-failure list (42 with the patches, each with its reason, `api/unistd.c` among them), the suite image's environment (`/tmp`, `/dev/null`, `/dev/zero`, `/bin/sh`, `echo`, a time-zone file), its shards. The math tests' rounding modes and flags need no kernel work: the arm64 kernel saves `FPCR` and `FPSR` per thread in its FP area (`hal/arm64/kernel/lib.saw`, `FP_AREA_BYTES`), and U3's helpers honour them. | U3, U18 | the subset green against its list under `--full` on `arm64-hvf`: 305 pass, 42 fail as listed, none hung; each patch's test red without its patch | Q6 |
| U21 | **toybox's own tests** (layer 4): the `.test` files for the configured commands run by toysh through the runner, their `SUB` testcases, the expected-failure list, its shards and the gate's quick shard. M6's last unit: it lands when the list holds only what M6 chose not to support, with U19's and U20's suites green under `--full`. | U17, U18, U19, U20 | the toybox suite green against its list under `--full` on `arm64-hvf` | Q14 |

U2, U3, U4 and U11 can start at once; U1 and U5 soon after. Once U6 lands, U7
to U10 are four independent units. U12 is six units: U12a, U12b and U12d
are independent, U12e follows U12b and U12f follows U12a, U12c follows the
other five, and a row that builds on U12 builds on U12c.
U14a needs only U11 and lands before both U12a and U14b; after U14b, U14c and
U14f are independent, and after U14c, U14d and U14g; U14e follows U14d. The
protocol and server cores (U4, U10's and U11's cores, U13's line discipline)
are hosted and need no board and no kernel change. SO-269 to SO-271 must land
before U6; SO-272 to SO-274 (two cores and the boards, the `sos` API, the
profile case) are not on M6's path, though the servers use the typed API when
it is there. U18's host side can be built against fixture transcripts before
U16 lands; its guest side needs U16. The suites' home profile, `arm64-hvf`,
is SO-275's; until it lands, U18 to U21 run on TCG arm64.

## 8. The owner's rulings

The owner has ruled on every question: 1 to 17 and K5 as recommended, 18
as option (b) of those laid before him, and 19 as its entry states; each
entry states the ruled design. Where the message-area rulings (SO:msg-areas,
Section 16) or the reusable-core requirement change a question's premise,
the entry says so, and that ruling wins. Question 8 has no entry, so the
numbers the units cite stand.

1. **The musl boundary.** *Ruled as recommended.* M6 implements below musl's
   syscall layer: five of the six assembly and header files replaced,
   `vfork.s` dropped for musl's generic `vfork.c`, which answers `ENOSYS`,
   and `posix_spawn.c` replaced by an overlay that hands musl's file actions
   to the backend (Section 2). *Premise changed:* the backend is not two
   layers but a core with front ends under six rules, so that a native libc
   can replace musl a family at a time over the same core (Section 3.1);
   and the spawn is no longer one request but one exchange, `SpawnBegin`,
   `SpawnArgs` for each 8 KiB of the block past the first, `SpawnFds` and
   `SpawnGo`, because an area is at most 4 KiB (Section 3.6).
2. **One kernel connection per open file description**, rather than ids
   inside one connection per client, with one Pipe slab slot and one server
   attachment per open description. *Ruled as recommended* (Section 3.2).
3. **The namespace's working rules.** *Ruled as recommended.* Lookups
   forward the client's reply obligation so the last server answers
   directly, and only lookups walk the chain; no server resolves above its
   own root, and the backend keeps the cwd as a string and resolves `..`
   lexically, sound because M6 has no symbolic links (command names are hard
   links, `symlink` answers `EPERM`); `openat` with a plain name goes
   straight to the directory's server, which answers `EXDEV` at a covered
   name, and the backend retries through `namespaced`; a mount covers an
   existing directory; `rename` and `link` across mounts answer `EXDEV`; a
   server dying mid-chain gives the client `EIO`, and a mount whose server
   died answers `ENXIO`; one global namespace in M6, per-process namespaces
   later by which connection a process holds; and `Cover`, the answer to a
   `Covers` request a mounted server holds open on its own mount handle,
   tells a server where its tree is covered (Section 3.3). *Premise
   changed:* a forwarded obligation keeps its `Area` right, so the far
   server reads the client's path directly; it asks the area's length before
   it trusts the forwarder's skip, since an op outside what was lent now
   ends the server; and `NoArea` at a server means "drop the request", not
   `EFAULT` (Sections 3.3 and 3.4).
4. **The two grants of authority.** *Ruled as recommended.* Root delegates
   `ProcessCreate` to `procd` (the builder's `process-create` right, given
   only to the image's `[image] spawner`), and mount handles are made only by
   the boot plan, from the image's `[[mount]]` entries, each bound to one
   point (Section 6.5). *Premise changed:* a mounted server's reach into
   client memory through a forwarded obligation is bounded by the ceilings of
   the servers that forward to it, not by its own, so a launcher that must
   keep a mounted server out of client memory narrows every server that
   could forward to it (Section 6.5).
5. **arm64 memory: the static limits are raised** (64 MiB window, 64 bodies,
   64 rows, 32 MiB kernel region, 512 MiB RAM) rather than level-3 tables
   built on demand. *Ruled as recommended* for M6, with on-demand tables the
   first "dynamic object counts" step after it (Section 4.2).
6. **binary128 soft-float helpers** come from an SL request for Saw ones in
   `std/builtins`, with a vendored compiler-rt subset only if it cannot land
   in time. *Ruled as recommended* (Section 6.3). libc-test's floating-point
   tests exercise them (Section 6.7).
7. **Where ttyd is mounted.** *Ruled as recommended*: ttyd at `/term`
   (`/dev/term/0`), with `/dev/tty` and `/dev/console` as devfs aliases that
   forward to ttyd's `/0` (Section 3.7).
9. **The archive holds sosimg images, not ELF**, and `procd` reads the
   sosimg header to size a destination. *Ruled as recommended*; an
   ELF-to-sosimg converter in `procd` can come when a binary arrives from
   outside the build (Section 4.1).
10. **The archive format is `cpio` newc, with hard links and no symbolic
    links.** *Ruled as recommended* (Section 6.4).
11. **Signals.** *Ruled as recommended.* A floor-only signal thread per
    process reads atomic signal state; default actions happen at once;
    caught handlers run at the core's boundaries, with `EINTR` through
    wakeable parks; `alarm` and `setitimer(ITIMER_REAL)` run on the same
    thread, through a Timer beside the signal pipe on its Waiter, with
    `ITIMER_VIRTUAL` and `ITIMER_PROF` `EINVAL`; asynchronous handlers wait
    for a thread divert op, recorded as the later kernel call (Sections 3.8
    and 5). With two jobs the thread makes one kernel wait on one Waiter, so
    it needs no executor; an executor with one task per job is the form to
    revisit if it gains more. *Premise changed:* "syscall boundaries" are
    now the core's: every signal behaviour is in the core's one epilogue,
    whichever front end called it, so musl and native functions see the
    same handlers run at the same points (Section 3.1, rule 4).
12. **Single user.** *Ruled as recommended*: every process is uid 0, and
    modes are stored and enforced only for execute and the read-only
    archive (Section 3.3).
13. **Memory policy.** *Ruled as recommended*: one shared user pool for
    every POSIX process, with no per-process byte budget until sub-pools
    exist (Section 4.3).
14. **toysh is the shell.** *Ruled as recommended*, with job control
    (`setpgid`, `tcsetpgrp`, `SIGTSTP`) out of M6 (Section 3.7). toybox is
    built for no-MMU and carries the spawn patch (Section 6.4), whose one
    deliberate change of behaviour is that every child takes `SIGINT` by
    default, as bash does, where upstream's no-MMU child of an interactive
    toysh ignores it; process substitution is cut for want of `/proc`.
    toybox's own tests are M6's acceptance (Section 6.7).
15. **Tree layout and tools.** *Ruled as recommended*: `posix/musl`,
    `posix/rt`, `posix/toybox`, servers in `drivers/`, and the re-import
    tool in Saw with fetching by hand and the Saw gaps (SHA-256, gzip, tar)
    filed as SL items (Sections 6.1, 6.2). The tree gains `posix/libc-test`
    and `posix/runner` for the suites (Section 6.1).
16. **Pipes in a service of their own, `piped`**, not in tmpfs. *Ruled as
    recommended* (Section 3.5). *Premise changed:* the 4 KiB area keeps
    `PIPE_BUF` at one area, and `piped` copies before it commits, so a
    client's broken memory leaves the pipe whole.
- **K5: a Timer's `Arm` and `Disarm` answer the fire count they clear**,
  after bringing the Timer up to now, so each `SIGALRM` has one owner under
  the kernel lock. *Ruled as recommended* (Sections 3.8 and 5; unit U1).
17. **musl linked as an archive.** *Ruled as recommended*, filed as SL-1286
    ("Blade: link a package's compiled C as an archive"): Blade makes an
    archive of a package's compiled C (`llvm-ar` over the objects it already
    compiles) and passes it to sawc with `--link-archive` after the objects,
    for a package that sets `[native] archive = true`, as musl's does; a
    package without the key links its objects whole. So a native export
    displaces musl's member with no edit anywhere and a symbol a family left
    out is a link error (Section 6.2). Nothing M6 ships needs it;
    `posix_native_read` and its mutants wait on SL-1286, and U15 lands
    without them if it is late.
18. **Regular-file transfers over 8 KiB hold a per-file readers-writer lock.**
    *Ruled (c), refined by the owner.* A request of at most 8 KiB is atomic as
    the server handles it. A longer transfer opens with a posted
    `Begin(direction, total, token)`, continues with pieces back to back, each
    naming its transfer by the token and the kernel-stamped pid of its sender,
    and ends at its last piece; the lock is per file, since two `>>` opens
    append through two descriptions and a truncate arrives by another
    description or by path. Reads share the lock, each with its range fixed when
    it starts and the shared offset moved past it at once, so two readers of one
    description get disjoint ranges; writes, appends and truncates are
    exclusive, wait for the reads in progress, and hold every other request on
    the file while they run. Held requests are admitted in arrival order,
    consecutive reads together, so a waiting write is never starved by later
    reads. A transfer releases the lock at its last piece, at a short piece, or
    when its client abandons `Begin`'s claim, at its death included. Reads and
    writes over 8 KiB are then whole against everything on the file, and no
    reader sees a range half-written (Sections 3.3 and 3.4). The remaining risk,
    a client writing its own requests that opens a transfer and stops, is
    bounded and accepted for M6 (Section 3.3). SO-268's larger areas remain the
    later answer, which removes multi-request transfers altogether.
19. **`procd`'s bounds, its rights, the carried image and the spawn
    right.** *Ruled by the owner.* `procd` answers for at most `PROCS_MAX`
    (64) processes, zombies counting until reaped, a spawn or exec past it
    answering `EAGAIN`, and holds at most `WAITS_HELD_MAX` (4) `Wait`s on a
    connection, the oldest answered `EINTR` past it, each held `Wait`
    dropped when its claim is let go; arm64's longer handle table (K7)
    holds the sum, and a `QuotaSet` of the attachment kind is capped by
    the setter's own row. `procd` holds root's System set less `Shutdown`,
    `Console` and `EntropyAdd`, `ProcessCreate` and `Mint` among them, and
    no `Physical` on the memory it holds; the builder grants the spawner's
    names to the image's spawner alone, and `procd` gives each process an
    ordinary child's. A client inlet carries its record's rights, by
    default its kind's whole ceiling. `SpawnBegin` carries the executable
    as the `Memory` the parent's own `Image` answered, which `procd` holds
    to its kind and rights (`EINVAL` otherwise), so `procd` calls no server
    a client chose. `procd` keeps a spawn right per process, held by the
    first programs it launches, inherited unless a parent drops it for a
    child at the spawn, and refused with `EPERM`. The backend clears a page
    run it hands out again inside a chunk it kept (Sections 3.6, 4.3, 6.4
    and 6.5).
20. **A server's end stops the machine.** *Ruled by the owner, Dec 21.* There
    is one of each server, and nothing restarts one or mounts it again. So
    every server of a POSIX image is `on-exit = "shutdown"`: a server that
    faults or ends stops the machine with its report and a status that is not
    success, and the system never goes on without its files, its terminal or
    its pipes. An image whose subject is a server's death says `report` for
    that server. Restarting a server, and what its clients then see, is
    designed after M6 (Section 6.4).
21. **The servers' limits and fairness.** *Ruled by the owner, Dec 21:* one
    client must not be able to stall or fill a server for the others, and the
    limits must suit ordinary scripts. The design is its own document, and is
    built before U21.

## Appendix A. The probe, reproducibly

Outside the tree, against the releases pinned above:

```sh
# musl 1.2.6 for aarch64
CC="clang --target=aarch64-linux-musl" AR=llvm-ar RANLIB=llvm-ranlib \
    ./configure --target=aarch64 --disable-shared --prefix=$SYSROOT
make lib/libc.a && make install-headers

# toybox 0.8.15: a host sed first (macOS has no GNU sed)
sh scripts/prereq/build.sh            # builds toybox-prereq
SED=<toybox-prereq as sed> CC=clang HOSTCC=cc LDOPTIMIZE=-Wl,--gc-sections \
  CFLAGS="--target=aarch64-linux-musl -nostdinc -isystem $SYSROOT/include" \
  make allnoconfig KCONFIG_ALLCONFIG=<Section 2.2's configuration> && make
ld.lld -static --gc-sections crt1.o crti.o obj/*.o libc.a crtn.o
llvm-objdump -d   # then trace x8 before each svc, x0 before each
                  # __syscall_cp and syscall() call
```

The spawn patch's draft (Section 6.4) was applied to a copy of the five files
and the same build linked against musl 1.2.6's own `libc.a`; `llvm-nm`
shows no `vfork` and no `xvforkwrap`, and `posix_spawn`, `posix_spawnp` and
`xspawn` in their place.

The 80 numbers: 7 fsetxattr, 10 fgetxattr, 13 flistxattr, 17 getcwd, 23 dup,
24 dup3, 25 fcntl, 26 inotify_init1, 27 inotify_add_watch, 29 ioctl,
33 mknodat, 34 mkdirat, 35 unlinkat, 36 symlinkat, 37 linkat, 38 renameat,
43 statfs, 48 faccessat, 49 chdir, 50 fchdir, 52 fchmod, 53 fchmodat,
54 fchownat, 55 fchown, 56 openat, 57 close, 59 pipe2, 61 getdents64,
62 lseek, 63 read, 64 write, 65 readv, 66 writev, 71 sendfile, 73 ppoll,
78 readlinkat, 79 newfstatat, 80 fstat, 88 utimensat, 93 exit,
94 exit_group, 96 set_tid_address, 98 futex, 101 nanosleep,
112 clock_settime, 113 clock_gettime, 123 sched_getaffinity, 129 kill,
134 rt_sigaction, 135 rt_sigprocmask, 139 rt_sigreturn, 143 setregid,
145 setreuid, 160 uname, 163 getrlimit, 166 umask, 169 gettimeofday,
172 getpid, 173 getppid, 174 getuid, 175 geteuid, 176 getgid, 177 getegid,
179 sysinfo, 198 socket, 203 connect, 211 sendmsg, 214 brk, 215 munmap,
216 mremap, 220 clone, 221 execve, 222 mmap, 226 mprotect, 260 wait4,
261 prlimit64, 276 renameat2, 285 copy_file_range, 439 faccessat2,
452 fchmodat2.

## Appendix B. Risks the units should watch

- **The thread word in TLS** (Section 3.1) is the one place the Saw runtime
  and musl share a register. `posix_thread_word` (U14b) takes a lock before
  `main` and in it, and its mutant runs the program's constructor before
  `sosposix_init`.
- **The toybox patch is ours to carry.** toysh is in `pending` and changes
  upstream, often in exactly `sh_exec` and the subshell code the patch
  touches; each re-import reapplies it with exact context, and a hunk that
  no longer applies stops the import rather than drifting. The patch's
  mapping tables (Section 6.4) are what a re-port checks against.
- **Waiter scan order** (Section 5) under tmpfs's and `piped`'s connection
  counts; `posix_ipc_costs` and a many-files case measure it. The signal
  thread relies on the same order the other way (Section 3.8): its pipe is
  attached last so it is looked at first, and a change to `Waiter.Add`'s
  order would break `posix_alarm`'s 1 µs row before it broke a program.
- **Message areas are a dependency** (SO-269 to SO-271). Every case that
  moves a path or data waits on them; U4, U11 and the other hosted cores do
  not, and model areas, and both outcomes of a bad one, in their fake
  transports.
- **A server's bad area op ends the server.** Every server's offsets and
  lengths are held to the meta or the length query; a slip there is a
  server's death, not an error answer, so each server's hosted tests drive
  its area ops from hostile numbers through the fake transport, which fails
  the test where the kernel would end the server.
- **The split is easy to erode.** A convenience that reads a Linux flag in
  the core, or a signal step added to `__sos_syscall`, compiles and passes
  every musl test. `posix_split` holds the names and the symbols,
  `posix_core` the epilogue and `posix_native_read` the shared state; review
  holds the literals and any argument check a front end adds of its own.
- **Lookups held for a mount** (Section 3.3) must stay bounded: a host holds
  them in its ring until the mount arrives, and the case that kills a
  mounter before it mounts holds that they are then answered `ENXIO`.
- **The chain's depth.** Each hop is a switch at the same band; `ns_*`
  measures a three-server chain and `posix_ipc_costs` pins the client's one
  trap, so a later deeper namespace has its numbers.
- **Gate time.** musl is about 1,500 C files; Blade compiles them once per
  build directory and in parallel. The gate's fresh checkout pays it every
  run. The suites of Section 6.7 run under `--full` on `arm64-hvf`, and the
  gate carries only their quick shards.
- **A single-boot suite shares one machine.** A test that corrupts a server's
  state (a tmpfs full of leftovers, a pipe left open) can fail the tests
  after it. The runner removes each test's directory and reaps its every
  process, and a shard that fails in a way its tests alone do not explain
  is rerun one test at a time with `--test`.
- **toysh is unfinished code** (`pending`). Its no-MMU subshell path
  (re-executing itself, here through `posix_spawn` of `/bin/toybox`, and
  piping its state on fd 254) is the least-used path in toybox and the one
  M6 leans on for `( ... )` and `$( ... )`.

