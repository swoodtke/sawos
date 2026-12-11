# M6: a POSIX-lite userspace on arm64 (toybox and a real shell)

> **Review findings accepted by the lead (Dec 11), to be carried into the unit briefs:**
> 1. **Execute bit enforced by fsd, not the parent (t1).** `fsd` refuses `Image` for a file without an execute bit (or a description not opened `O_EXEC`); `procd` relies on that. Case: spawn through an `O_RDONLY` connection on a mode-644 file is `EACCES`.
> 2. **Image cache keyed by a write generation (t2).** `fsd` keeps a per-vnode write generation, bumped on every `Write` and `Truncate`, which no client can set; the cached `Memory` is dropped when it moves. Case: write, spawn, rewrite, restore the mtime with `utimens`, spawn again; the new code runs.
> 3. **Signal exits can't collide with `_exit` (t3).** The backend's `_exit` and `exit` mask the code with `0xff` before `ProcessOp.Exit`, so only the signal thread produces 256 and up (or a status form `_exit` can't produce, if the exit code allows). Case: `_exit(258)` reports exited 2.
> 4. **Signal state the signal thread reads is atomic (t5).** One atomic word per signal for the disposition kind (default, ignore, caught) and one atomic word for the blocked set of the 64 real signals, stored with release in `sigaction` and `sigprocmask` and loaded with acquire in the signal thread; the full `struct sigaction` stays the main thread's. The pending set is atomic too, and the main thread re-checks pending after the mask store. Case on two cores: a `sigaction`/`sigprocmask` toggle loop under a `kill` storm, no ignored signal kills and no unblocked signal stays pending, paired with a racy mutant.
> 5. **From the authority check (t4):** §6.5 names `procd` as part of the POSIX trusted base. `procd` releases a child-mode pid reservation when the reserving process dies without `SpawnGo` or `Zombie` (killed mid-vfork), with a case.


Design for the owner's review. Nothing here is built; nothing in the tree was
changed. Section 8 lists the questions that need a ruling, each with a
recommendation.

Versions this design was checked against (fetched into the designer's scratch
directory only, to read and to probe-build):

| what | version | SHA-256 of the release tarball |
|---|---|---|
| musl | 1.2.6 (latest release) | `d585fd3b613c66151fc3249e8ed44f77020cb5e6c1e635a616d3f9f82460512a` |
| toybox | 0.8.15 (2026-10-06, latest) | `44e2bab43dfe2c171743297631ce558c6d9ed38b87a66fd751cef617574b375e` |

## 0. Summary

A POSIX program on SOS is one ordinary process image: the program (toybox),
musl, and a Saw backend underneath musl, linked statically at
`hal.USER_IMAGE_BASE` and stored as an sosimg in a read-only archive. POSIX
lives in that backend and in three new userspace servers. No new kernel call
is needed; the kernel changes are raised limits on arm64.

- **The musl boundary is musl's own syscall layer.** musl reaches the kernel
  through six arm64 files that hold an `svc` (Section 2). The vendored musl
  replaces exactly those, plus `posix_spawn.c`, with glue that calls one
  exported Saw function, `__sos_syscall(n, a..f)`, which decodes Linux syscall
  numbers. The backend behind it is two layers: a typed Saw POSIX core (fd
  table, files, processes, signals), which a later native Saw libc would call
  directly, and a thin Linux-ABI decoder over it, which only musl uses. A
  probe build of toybox 0.8.15 (sh plus 55 commands) against musl 1.2.6
  reaches **80 distinct syscall numbers**. M6 implements about 55 of them and
  gives the rest designed refusals that musl and toybox already fall back
  from.
- **Three servers.** `fsd` serves the namespace: the read-only archive,
  a tmpfs, POSIX pipes and the small `/dev` nodes, through one protocol,
  `fileproto`. `ttyd` is the terminal: a line discipline over the existing
  UART driver, minimal termios, Ctrl-C. `procd` is the process server: POSIX
  pids, `posix_spawn`, exec, `waitpid`, `kill`, signal routing. It holds
  `SystemRight.ProcessCreate`, delegated by root.
- **An open file is a kernel pipe connection.** Every open file description
  is its own connection to the server that serves it. An fd is a handle;
  inheritance is `give`; sharing an offset across processes is sharing a
  connection; `close` is releasing a handle, and the server learns the last
  close from the peer-gone level. Small data rides the 128-byte message body;
  bulk data crosses a per-process I/O window (shared memory) registered once
  with each server.
- **No fork.** `posix_spawn` and `vfork` both become one backend mechanism,
  "child mode": the process records fd, cwd and signal changes in a shadow
  state until `execve` or `_exit`, then asks `procd` to spawn. `vfork`
  returns twice through a small register-saving assembly file. toybox's
  no-MMU path (`TOYBOX_FORCE_NOMMU`) is exactly vfork-then-exec.
- **Signals** go through `procd` to a per-process signal pipe, drained by a
  small floor-only signal thread in the backend. Default actions end the
  process at once; caught signals run at syscall boundaries, and a blocked
  call is interrupted through the kernel's existing wakeable parks
  (`THREAD_WAKE_OP`), which gives `EINTR` with no new kernel op. `SIGKILL` is
  `ProcessOp.Kill`.
- **Kernel changes** are policy numbers on arm64: a 64 MiB user window
  instead of 4 MiB, 64 process bodies instead of 16, 64 grant rows per
  process instead of 16, a larger kernel region and board RAM, and longer
  handle tables (Section 5).
- **Build.** musl and toybox are vendored Blade packages compiled by the
  clang `sawc tools` names, with the generated headers committed. One gap
  needs a ruling: aarch64's `long double` needs 15 binary128 soft-float
  helpers that neither musl nor sawc's std provides.
- **Thirteen units**, in dependency order, three of them parallel from the
  start (Section 7). The first transcript is a shell session on the arm64
  QEMU board: prompt, `ls /bin`, `echo hi | cat`, a file written to `/tmp`
  and read back, a pipeline, exit statuses and Ctrl-C (Section 6.6).

## 1. The shape of the system

```text
                       QEMU arm64 virt (tier 1, Isolated)
  +--------------------------------------------------------------------+
  | kernel (unchanged surface; raised limits)                          |
  +--------------------------------------------------------------------+
     root (stock root, plan)  launches the servers below, supervises
       |
       +-- svc-uart-pl011    UART driver, the image's console (exists)
       +-- ttyd              terminal: line discipline over uartproto
       +-- fsd               namespace: archive + tmpfs + pipes + /dev
       +-- procd             POSIX processes; holds ProcessCreate
             |
             +-- /bin/sh (toybox, pid 1)       POSIX processes, spawned
                   +-- /bin/ls, /bin/cat ...   from the archive by procd

  every POSIX process = toybox (C) + musl (C) + sosposix (Saw backend)
```

Who talks to whom:

| client | server | over |
|---|---|---|
| a POSIX process | fsd | its root and cwd connections, one connection per open file |
| a POSIX process | ttyd | the connection of an open terminal (its stdio) |
| a POSIX process | procd | its own `procproto` connection, made at its spawn |
| procd | a POSIX process | the process's signal pipe (procd posts, the process serves) |
| procd | fsd | its root connection, and the `Image` op on a file's connection |
| fsd | ttyd | a forwarding connection for opens of `/dev/console` and `/dev/tty` |
| ttyd | procd | signal requests (Ctrl-C) |
| ttyd | UART driver | `uartproto`, as every console client does today |

The servers are ordinary Saw processes built the house way: a hosted core
with fake transports and hosted tests (`netserve`, `uartcore`), and a process
around it (`svc-net`, `svc-uart-*`). They are arch-free, so their Saw-client
cases run on all three gate profiles. Only the POSIX userland (musl, the
backend and toybox) is arm64-only in M6.

## 2. The musl boundary

### 2.1 The two shapes

**(a) Below musl's syscall layer.** musl's every kernel entry is
`__syscall0..6` (static inlines in `arch/aarch64/syscall_arch.h`) plus a
handful of assembly files. Replace those, keep the rest of musl as released,
and implement the Linux syscalls in the backend.

**(b) Above musl's POSIX functions.** Replace `open`, `read`, `stat`,
`posix_spawn` and the rest at the function level.

**Recommendation: (a), with seven named function-level overrides.** The
deciding facts:

- musl's syscall surface is small and documented by the kernel ABI; its
  function surface is large and full of internal coupling. `stdio` reaches
  the kernel only through `readv`, `writev`, `lseek`, `ioctl` and `close`;
  `opendir`/`readdir` only through `openat` and `getdents64`; `mallocng`
  only through `brk`, `mmap`, `munmap` and `mremap`. Under (a) all of that
  musl code, the bulk of what toybox calls, runs unmodified. Under (b) each
  of those families must be reimplemented, and their bugs are ours.
- The functions that cannot work at the syscall level are few and are all
  process or thread creation: `fork`/`vfork`/`posix_spawn` and
  `pthread_create` use `clone`, and signal return uses `rt_sigreturn`. Those
  are the overrides.
- It keeps musl replaceable, as the owner wants. The backend's real
  interface is the typed Saw core (Section 3.1), not the Linux numbers. The
  Linux decoder is a thin shim used only by musl. A native Saw libc later
  calls the core and deletes the shim; nothing else moves.

**What exactly changes in musl.** A search of musl 1.2.6 for `svc` under
`src/`, `crt/` and `arch/aarch64/` finds six places, and they are the whole
seam:

| musl file | what it does | M6 replacement (in the overlay, Section 6.2) |
|---|---|---|
| `arch/aarch64/syscall_arch.h` | `__syscall0..6` as inline `svc` | the same names as calls of `__sos_syscall(n, a, b, c, d, e, f)` |
| `src/process/aarch64/vfork.s` | `clone(CLONE_VM\|CLONE_VFORK)` | register save and the backend's child mode (Section 3.6) |
| `src/thread/aarch64/clone.s` | `__clone` | answers `-ENOSYS` (no threads in M6) |
| `src/thread/aarch64/syscall_cp.s` | cancellable syscall | a plain `__sos_syscall` call (no cancellation) |
| `src/thread/aarch64/__unmapself.s` | detached thread exit | unreachable in M6; traps |
| `src/signal/aarch64/restore.s` | `__restore_rt`, `rt_sigreturn` | unreachable: the backend runs handlers itself; traps |

The seventh override is `src/process/posix_spawn.c`, which spawns through
`__clone` with `CLONE_VM`; its replacement walks musl's file actions and
calls the backend's child mode (Section 3.6). `posix_spawnp`, `system`,
`popen` and the `exec*` family stay musl's and work on top. `fork` stays
musl's and answers `ENOSYS` from the syscall layer, which toybox never calls
in its no-MMU configuration. `pthread_create` answers `EAGAIN`.

No upstream file is edited. The overlay directory comes first on the include
path, so its `syscall_arch.h` is the one musl's `src/internal/syscall.h`
includes, and the five excluded assembly files and `posix_spawn.c` are left
out of the source list and defined by the overlay instead.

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
yes`. `stty` was left out because it includes `<linux/tty.h>`.

The result: 297,036 bytes of text, 6,552 of data and 16,872 of bss for the
whole image, toybox (at its default `-Os`) and musl (at its default `-O2`)
together, and **80 distinct syscall numbers**.
The link left 15 symbols undefined, all binary128 soft-float helpers
(`__addtf3`, `__multf3`, `__extenddftf2` and friends), needed by musl's
`printf` and `strtold` because `long double` on aarch64 is IEEE quad
(Section 6.3).

### 2.3 The M6 subset

Every number below is the probe's. "Served" means the backend does the real
thing; "answered" means a fixed, designed answer; "refused" means an error
that musl or toybox already handles by falling back or reporting.

| group | syscalls | M6 |
|---|---|---|
| files | `openat close read write readv writev lseek fstat newfstatat getdents64 pipe2 dup dup3 fcntl ioctl` | served |
| names | `mkdirat unlinkat symlinkat linkat renameat readlinkat faccessat faccessat2 fchmod fchmodat fchmodat2 utimensat statfs` | served (tmpfs; the archive answers `EROFS` to writes) |
| names | `renameat2` | served for flags 0; other flags `EINVAL` |
| cwd | `getcwd chdir fchdir umask` | served |
| process | `execve wait4 kill exit exit_group getpid getppid` | served |
| process | `clone` | `vfork` only, through the override; otherwise `ENOSYS` |
| signals | `rt_sigaction rt_sigprocmask` | served (Section 3.8) |
| memory | `mmap munmap mprotect` | served: anonymous, and private file maps by copy; `PROT_EXEC` refused `EACCES` |
| memory | `brk` | answered: the break never moves, so `mallocng` uses `mmap` |
| memory | `mremap` | refused `ENOMEM`; `mallocng` falls back to copy |
| time | `clock_gettime gettimeofday nanosleep` | served |
| identity | `getuid geteuid getgid getegid` | answered 0 |
| identity | `setreuid setregid` | `EPERM` unless a no-op |
| system | `uname sysinfo sched_getaffinity getrlimit prlimit64 set_tid_address` | answered (fixed values) |
| time | `clock_settime` | `EPERM` |
| owners | `fchown fchownat` | answered for uid and gid 0, else `EPERM` |
| nodes | `mknodat` | `EPERM` |
| xattrs | `fgetxattr fsetxattr flistxattr` | `ENOTSUP` (`cp -a` goes on) |
| watch | `inotify_init1 inotify_add_watch` | `ENOSYS` (`tail -f` polls) |
| copy | `copy_file_range sendfile` | `ENOSYS` (toybox falls back to read and write) |
| net | `socket connect sendmsg` | `EAFNOSUPPORT` (musl's `nscd` lookup, after `/etc/passwd`) |
| sync | `futex` | single-threaded: wake answers 0, wait `EAGAIN` |
| poll | `ppoll` | served for timeouts and readiness (Section 3.9) |
| signals | `rt_sigreturn` | unreachable (`restore.s` is replaced) |

Absent from the list, and so out of M6 without loss: `setpgid`, `setsid`,
`getpgid` and `tcsetpgrp`. toysh 0.8.15 does no job control (its source
marks it TODO), so neither does M6.

## 3. The servers and protocols

### 3.1 How a POSIX process is put together

**Packages.** A POSIX image links three packages:

- `musl`: the vendored C library, C and assembly (Section 6.2).
- `sosposix`: the backend, Saw, with a small C and assembly glue for what
  Saw cannot spell (a call through a C function pointer, the `vfork`
  register save, a thread-local variable). It has two layers:
  - **the core** (`sosposix.core`): typed Saw. An fd table, file operations
    over `fileproto`, the I/O windows, child mode, spawn, wait, signals,
    time, identity. Its functions answer `Result<T, Errno>`.
  - **the Linux decoder** (`sosposix.linux`): `__sos_syscall` and the Linux
    struct layouts (`struct stat`, `linux_dirent64`, `termios`, the auxiliary
    vector). Nothing else in the tree uses it.
- the program: toybox, or a test program in C.

The decoder's shape, to make the boundary concrete (a sketch; the unit
writes the real one):

```saw
/// musl's one entry into the backend: a Linux syscall by its number, with
/// its six argument words. It answers the value, or a negated errno, as
/// the kernel ABI musl was written against does.
@export("__sos_syscall")
func sos_syscall(n: Int, a: Int, b: Int, c: Int, d: Int, e: Int,
                 f: Int) -> Int {
    guard let call = LinuxSyscall.from(raw: n) else {
        return -Errno.ENOSYS.code()
    }
    let value = try run(call, [a, b, c, d, e, f]) catch {
        return -error.code()
    }
    value
}
```

**Start-up.** The backend exports `_start`, as `sosmain` does for a Saw
program, and never imports `sosmain`. In order:

1. Adopt the System handle in the first argument register, derive the
   Process handle, drain the boot set into static storage (no allocation, no
   lock, as `sosmain` already does).
2. Allocate and map the main stack (Section 4.3). Map the spawn record
   `procd` gave (argv, envp, cwd path, umask, signal dispositions and mask,
   pids, the realtime clock offset, the executable's path), copy what must
   outlive it onto the new stack and into static storage, then unmap and
   release the record.
3. Switch to the new stack, and lay out a Linux initial stack block on it:
   `argc`, `argv`, `envp`, and an auxiliary
   vector with `AT_PAGESZ`, `AT_RANDOM` (16 bytes from `RandomFill`),
   `AT_UID`/`AT_EUID`/`AT_GID`/`AT_EGID` all 0, `AT_SECURE` 0 (so musl's
   `__init_libc` skips its `ppoll` of fds 0 to 2), and `AT_PHDR`/`AT_PHNUM`
   naming a one-entry program header table the backend builds from linker
   symbols, a `PT_TLS` entry, so musl's `static_init_tls` finds the
   thread-local image.
4. Call musl's `__libc_start_main(main, argc, argv, ...)` from the C glue.
   musl sets up TLS and `TPIDR_EL0`, runs `.init_array`, then `main`.
5. The backend's own constructor (in `.init_array`, so after TLS exists)
   enters the Saw runtime's thread block and starts the signal thread.

**The thread register.** In a POSIX image `TPIDR_EL0` belongs to musl: it is
musl's thread pointer, and errno lives behind it. The Saw runtime keeps its
own per-thread word in the thread register today (`sos_thread_word` in the
user HAL, read by the lock-owner hook and the executor). A POSIX image
therefore links its own two accessors in place of the user HAL's: the Saw
word becomes a `_Thread_local` variable in the backend's glue, reached
through musl's thread pointer; a thread with no thread pointer (the signal
thread, which runs only floor ops) uses one static slot of its own. Before
step 4 the backend takes no lock and allocates nothing, so nothing reads the
word before musl has made it readable. The unit holds this with a test: a
lock taken in a constructor and in `main` sees the same owner word.

**Threads.** M6 POSIX processes are single-threaded as far as musl knows.
Two kernel threads run in each: the main thread, and the backend's signal
thread (Section 3.8), which runs only floor ops and never enters musl.
Real pthreads come later; the path is clear and needs no kernel call: a
futex is a process-local wait queue keyed by address over `PARK_OP` and
`THREAD_WAKE_OP`, which act only on the caller's own threads, and
`pthread_create` becomes `ThreadCreate` with a musl TLS block.

**Errors.** The core maps kernel statuses to errno once: `PeerClosed` to
`EPIPE` (writes) or end of file (reads), `NoResource` and `QuotaExceeded` to
`EMFILE` for a handle table and `ENOMEM` for memory, `NoMemory` to `ENOMEM`,
`WouldBlock` to `EAGAIN`, `Woken` to `EINTR`, `TimedOut` to `ETIMEDOUT`,
`BadImage` to `ENOEXEC`, `Revoked` to `ESRCH` or `ECHILD` by the call. A
server's own refusal arrives as an errno in its reply.

### 3.2 File descriptors

**The table is the backend's.** An fd is an index into a table in the core:
each entry holds a handle onto a `PipeInlet` (the open file description's
connection), the description's kind as the server reported it at open
(regular, directory, terminal, pipe, character device), its server, and the
fd's own `FD_CLOEXEC` flag. Two fds that `dup` made share one entry's handle
through a reference count in the table, so `dup` and `dup2` cost no syscall.

**What an fd is in SOS terms:** a client end of a kernel pipe connection
whose server keeps the open file description: the file, the offset, the
status flags (`O_APPEND`, `O_NONBLOCK`). Everything POSIX says about sharing
falls out of the kernel's existing rules:

| POSIX | SOS |
|---|---|
| `open` makes a description | the server makes a connection (`PipeCreate`) and replies with its inlet |
| `dup` shares a description in one process | the table shares one handle |
| a spawned child inherits fds | `procd` gives the child a minted sibling of each inlet; parent and child share the connection, so the offset is shared |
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

### 3.3 The namespace: `fileproto` and `fsd`

**One protocol, `fileproto`**, for every file-like server: `fsd` and `ttyd`
in M6. A request is one message (the kernel's 128-byte body): byte 0 the op,
then a small fixed header, then inline data or a window reference. A reply's
byte 0 is a status (0 or an errno), then the op's answer. It follows
`uartproto` and `sockproto`: a hosted package with no dependency, whose
tests hold the wire's bytes.

Ops sent on a **directory's** connection (the root, a cwd, any open
directory), with the path relative to that directory, as `openat` has it:

| op | carries | answers |
|---|---|---|
| `Open` | flags, mode, path | kind, size, the new connection's inlet |
| `Stat` | flags (no-follow), path | the stat record |
| `Mkdir`, `Unlink` (with `AT_REMOVEDIR`), `Symlink`, `Readlink`, `Access`, `Chmod`, `Utimens` | path and the op's words | status, or the link text |
| `Rename`, `Link` | old path, new path, and a token for the new path's directory when it is another fd | status |
| `Token` | - | a nonce naming this connection's directory, for one `Rename` or `Link` |
| `MakePipe` | - | two inlets, the read end and the write end |
| `Statfs` | - | counts |

Ops sent on **any open** description:

| op | carries | answers |
|---|---|---|
| `Read` | length, or a window range | the bytes inline (up to about 120), or a count in the window |
| `Write` | the bytes inline, or a window range | the count |
| `Seek` | offset, whence | the new offset |
| `Fstat` | - | the stat record |
| `Readdir` | a cookie, a window range | entries in the window, the next cookie |
| `Truncate` | length | status |
| `SetFlags` | `O_APPEND`, `O_NONBLOCK` | status |
| `Ioctl` | command, argument inline | the result inline; `ENOTTY` from a server that is not a terminal |
| `Poll` | the events asked | held until one is ready (Section 3.9) |
| `Attach` | the client's window, as a carried `Memory` | status (Section 3.4) |
| `Image` | - | a `Memory` holding the file, for `procd` (Section 4.1) |

Paths longer than the inline room travel in the window. Absolute paths go on
the root connection with the leading `/` stripped, relative ones on the cwd
connection, `openat(dirfd)` on the fd's connection. `..` is resolved by the
server within its tree, so a relative lookup can climb above the directory
it was sent on, as POSIX requires.

A server cannot tell which of its own connections an inlet it receives
names: a handle's info says its kind and rights, not its object. So an op
that names two directories (`renameat` with two different dirfds) takes the
second as a `Token` the client fetched on that directory's connection first,
one more round trip, and only then. `rename(old, new)` from the cwd, what
`mv` does, is one call.

**`fsd` is one process with four back ends behind one vnode layer:**

- **the archive**: the read-only image archive (Section 6.4), given by root
  as a `Memory`, mapped once read-only. `fsd` indexes it at start-up.
  Writes answer `EROFS`.
- **tmpfs**: files, directories and symlinks in `fsd`'s own memory (its heap
  pool), at `/tmp`. A file unlinked while open lives until its last
  description closes: toysh keeps here-documents exactly so
  (`mkstemp`, `unlink`, write, `lseek`). Hard links are allowed within tmpfs.
- **pipes**: Section 3.5.
- **`/dev`**: a synthetic directory with `null`, `zero` and `urandom` served
  by `fsd` itself (`urandom` through `RandomFill`), and `console` and `tty`
  as forwarding entries to `ttyd`.

**Forwarding is the kernel's delegation primitive.** An `Open` that resolves
to `/dev/console` is not answered by `fsd`: `fsd` sends the obligation it
received (`PipeRequest`, transferable) to `ttyd` in a message, and `ttyd`
makes the description and replies through it straight to the client.
`fsd` never sees the terminal's traffic. This is §2.1's canonical zero-copy
example, used for the purpose the spec names, and it is the path for any
later server mounted into the tree (a block filesystem, `/proc`).

**One process or several.** The archive, tmpfs and pipes could each be a
process; M6 puts them in one, because path walking, `..`, rename across
directories and mount points are then one data structure, and an `open`
never costs a forwarding hop except to `ttyd`. Splitting later needs no
kernel change: a mount is a forwarding entry, as `/dev/console` already is.
That is §12's design test applied to the namespace.

**Permissions.** M6 is single-user: every process is uid 0. Modes are stored
and reported, and enforced only where a program would notice their absence:
the execute bit at spawn, `EROFS` on the archive, directory-ness. A
permission model is a later milestone.

### 3.4 Bulk data: the I/O window

A message body is 128 bytes, so a 4 KiB read cannot ride one. The
established answer (`pktring`) is shared memory carried at an `Attach`.
M6 uses the simplest form of it:

- Each POSIX process allocates one **window** per server it uses (64 KiB by
  default) from its user pool, maps it, and gives a minted sibling to the
  server with `Attach` on any of its connections to that server. It does so
  lazily: the first window op to a server that answers `NoWindow` attaches
  and retries.
- The server maps the window once and keys it by the **sender pid** the
  kernel stamps on every message, so it needs no id on the wire and a
  client cannot use another's window. It takes the sender's Process handle
  (`PipeRequestOp.Sender`, the observe set) and attaches it, so it unmaps the
  window when the client dies.
- A request names a range of the window. A single-threaded process has one
  request in flight per server, so the whole window is that request's; a
  later multi-threaded backend divides it.
- The window is input on both sides, under `pktring`'s rules: every length
  and offset is read once, checked, and used only as copied.

Data up to about 120 bytes never touches the window: a short `write` to the
terminal, a `read` of a typed line, a `stat`, a path.

Cost of the window: one grant row per client in each server it uses, and one
in the client per server. That is why the grant-row budget rises (Section 5).

### 3.5 Pipes

**A POSIX pipe is served by `fsd`**, through the same protocol as a file.
`pipe2()` is one `MakePipe` call on the root connection; `fsd` makes two
connections, the read end's and the write end's, and replies with both
inlets. The pipe's buffer (64 KiB) is in `fsd`.

- A `read` of an empty pipe is held: `fsd` keeps the obligation and answers
  when data arrives, as the UART driver holds a `Read` today.
- A `write` to a full pipe is held the same way. A write of at most
  `PIPE_BUF` (4096 bytes) is copied into the buffer whole or not at all, so
  writes from several writers never interleave below that size.
- **End of file is the kernel's.** When every holder of the write end has
  closed, in any process, the write end's inlet column reaches zero, and
  `fsd`'s attachment on its outlet delivers peer-gone; held reads are then
  answered with what is left, then 0. When every reader has gone, writes
  answer `EPIPE` and the backend raises `SIGPIPE` in its own process.

**Why not a raw kernel pipe per POSIX pipe.** A kernel connection already
has the right close semantics, but its messages are 128 bytes and its ring
16 slots: a 4 KiB write would be 32 posts, each followed by a release of the
claim, and the reader would take and release 32 obligations, about 128 traps
for 4 KiB against about 6 through `fsd`. A byte ring in shared memory per
pipe would be fast but needs a reader's Waiter on a doorbell Event, and an
object can be attached to one Waiter only, which breaks for a pipe end two
processes hold. `fsd` keeps POSIX semantics whole (`PIPE_BUF` atomicity,
several readers and writers, `poll`) for two copies per transfer.

### 3.6 The process server `procd`

**What it holds.** The System right `ProcessCreate`, delegated by root
(Section 6.5); a user RAM pool; the RTC's window; the Process handle of
every POSIX process it made, each attached to its Waiter so it learns every
death; and, per process, the inlet of the process's signal pipe and the
outlet of its `procproto` connection.

**Pids.** `procd` assigns POSIX pids from its own counter, starting at 1 for
the first program it runs, and maps each to the kernel's pid. Kernel pids
are unique forever but assigned only at `ProcessCreate`; a POSIX pid has to
exist sooner, because a `vfork` child calls `getpid` before its `exec`
(toysh compares `getpid()` with the shell's pid in the child). Child mode's
`getpid` reserves a pid from `procd` on first use, and the spawn takes it.
`pid_t` is 32 bits, so the counter refuses to wrap rather than reuse a pid
while a process or zombie holds it. Servers go on keying clients by the
kernel pid every message carries; `procd` alone translates.

**The tree.** `procd` records each process's parent, process group and
session (all inherited; `setpgid` and `setsid` are recorded as asked, though
toysh does not ask). A process whose parent dies is re-parented to pid 1, and
`procd` reaps orphan zombies itself. When pid 1 ends, `procd` ends with its
status, and root's plan stops the machine (`on-exit = "shutdown"`).

**`procproto`**, on each process's own connection:

| op | carries | answers |
|---|---|---|
| `SpawnBegin` | the executable's file connection, root and cwd inlets (carried handles), flags (exec or spawn), the argv/envp sizes; argv and envp in the window | a spawn id |
| `SpawnFds` | up to four fd inlets per message with their fd numbers | status |
| `SpawnGo` | pgid and signal state from child mode | the pid |
| `Reserve` | - | a pid, for child mode's `getpid` |
| `Zombie` | a status | a pid already dead (child mode's `_exit`) |
| `Wait` | a pid or group, `WNOHANG` | held until a matching child has ended: its pid and Linux status word |
| `Kill` | pid, process group or `-1`, signal | status |
| `SetPgid`, `SetSid`, `GetPgid` | the words | status, or the id |

Each process has its own connection because `Wait` is held: a held exchange
occupies a ring slot until a child dies, and a shared ring would let one
waiting process starve another's requests.

**`posix_spawn`, as the parent's backend runs it.**

1. Open the executable through the namespace (`Open` with `O_EXEC`
   semantics: the server checks it is a regular file with an execute bit):
   the file's connection.
2. `SpawnBegin` with that connection, minted siblings of the root and cwd
   inlets, and argv and envp in the window.
3. `SpawnFds` with a minted sibling of each fd that is not close-on-exec, at
   its child-side number.
4. `SpawnGo`; the reply is the pid.

**What `procd` does in between:**

1. `Image` on the file's connection: `fsd` answers a `Memory` holding the
   file's bytes, cached per file, so spawning `toybox` again costs one round
   trip and no copy (Section 4.1).
2. Size the destination from the sosimg header (`imgformat`), allocate it
   from the user pool, and `ProcessCreate(image, destination)` with no
   ceiling source.
3. Set the child's quota rows, narrow its ceilings, set its band map
   (Normal below every server's), create its `procproto` connection and its
   signal pipe (`PipeCreate` twice), give its System sibling (`Debug` left
   out, `ProcessSelf`, `ClockGet`, `Random`, `Transfer`), a sibling of the
   user pool (`Allocate | Map | Transfer | Mint`, no `MapExecute`, no
   `Physical`), the spawn record (a small `Memory`), and every handle the
   parent sent, under fixed tags.
4. Attach the child's Process handle to its Waiter, and `Start` it.

**`exec` without `vfork`** (the shell's `exec` builtin, or `execvp` from a
program's main path) is the same flow with the exec flag: the new process
takes the caller's pid, parent and group, and once `procd` has started it
the caller's backend ends its own process. `procd` does not report the
replaced process's death to anyone.

**Child mode: `vfork` and `posix_spawn` mapped.** toybox's no-MMU build runs
every external command as `vfork()`, then in the child a few fd changes
(`close`, `dup2`, `open`), a signal reset, and `execvp` or `_exit`
(`xpopen_setup` in `lib/xwrap.c`; `sh_exec` in toysh). The child shares the
parent's memory until then, so nothing it does in memory needs undoing. The
backend runs that child in the same process:

- `vfork()` (the overlay's assembly) saves the callee-saved registers, the
  stack pointer and the return address, enters child mode, and returns 0.
- In child mode, fd changes, `chdir`, `umask`, `sigaction`, `sigprocmask`,
  `setpgid` and `setsid` act on a **shadow** of the parent's state. A
  `close` in child mode hides the parent's fd from the shadow and releases
  nothing; an `open` makes a description the child will own.
- `execve` in child mode spawns, with the shadow as the child's state. On
  success the backend discards the shadow and returns from `vfork` a second
  time, in the parent, with the pid, by restoring the saved registers. A
  failed `execve` returns -1 in child mode, as a real one does, and toybox
  goes on to its next `PATH` entry or to `_exit(127)`.
- `_exit` in child mode asks `procd` for a `Zombie` with that status and
  returns from `vfork` with its pid, so the parent's `waitpid` finds it.
- `getpid` in child mode is the reserved pid; a nested `vfork` in child mode
  answers `EAGAIN`.

This is exactly vfork's contract (the parent resumes when the child execs or
exits; memory is shared until then), because the "child" never had memory
of its own. `posix_spawn` is the same mechanism without the second return:
its overlay enters child mode, applies the file actions and attributes,
calls the exec function (`execve`, or `__execvpe` for `posix_spawnp`), and
returns the pid or the error.

toysh's subshells on no-MMU re-execute `/proc/self/exe` and send their state
down a pipe on fd 254. M6 has no `/proc`; the backend recognises
`/proc/self/exe` in `execve` and `readlink` and answers with its own
executable's path from the spawn record.

**`waitpid` and exit status.** `wait4` is a `Wait` call, held by `procd`
until a matching child ends. `procd` turns the kernel's status word into
Linux's:

| kernel status | Linux status |
|---|---|
| `Exited`, code below 256 | exited with that code |
| `Exited`, code `0x100 \| sig` (the backend's convention for a default-action signal) | killed by `sig` |
| `Killed`, code `sig` (`procd`'s own `Kill`) | killed by `sig` |
| `Faulted`, a memory fault | killed by `SIGSEGV`; an illegal instruction `SIGILL`; a panic `SIGABRT` |

`SIGCHLD` is posted to the parent's signal pipe at each child's death.

### 3.7 The terminal `ttyd`

`ttyd` owns the console's input and output. It is a client of the UART driver
(`uartproto`), as root and every console client already are, and a server of
`fileproto`. It serves one terminal in M6, reached as `/dev/console` and
`/dev/tty` through `fsd`'s forwarding.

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
  shell and its foreground command; an interactive toysh ignores `SIGINT`,
  and the command dies. That is Linux's behaviour for a shell without job
  control.
- **A blocked read** is a held obligation, as in the UART driver. A reader
  whose call is ended by a signal drops its claim; `ttyd` sees the abandoned
  level and forgets the read.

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

**The signal thread.** The backend runs a second thread that waits on the
signal pipe and does only floor ops (no lock, no allocation, no musl). For
each signal it reads the disposition and the blocked mask, which the main
thread keeps in static memory:

- **default action terminate** (most signals), not blocked: end the process
  at once with `ProcessOp.Exit(0x100 | sig)`. A process in a compute loop
  dies on `^C` as it should; nothing waits for the main thread.
- **default ignore** (`SIGCHLD`, `SIGWINCH`) or **ignored**: drop it.
- **caught**: set the signal pending, and wake the main thread with
  `THREAD_WAKE_OP`.
- **blocked**: set it pending; `sigprocmask` delivers it when unblocked.

`SIGKILL` and `SIGSTOP` never reach the process: `procd` uses
`ProcessOp.Kill(sig)` for `SIGKILL`, and refuses `SIGSTOP`, `SIGTSTP` and
`SIGCONT` with `EINVAL` in M6 (no job control).

**Handlers run at syscall boundaries.** A caught signal's handler runs when
the main thread is next in the backend: on return from any syscall, or when
a blocked call is interrupted. Blocking calls (a terminal or pipe `read`,
`wait4`, `nanosleep`, `pause`, `poll`) set the main thread's wait word
wakeable around their park, which the kernel already offers on every park
(§7). The signal thread's wake ends the park with `Woken`:

- a wakeable `Call` hands back its claim, so the backend either resolves the
  same claim again after the handler (`SA_RESTART`: the request was already
  staged, so nothing is sent twice) or drops it and answers `EINTR`, and the
  server sees the abandoned level and cancels the held read;
- a `PARK_OP` sleep answers `EINTR` with the time left.

The handler gets a `siginfo_t` and a `ucontext_t` the backend builds; the
backend applies the `uc_sigmask` the handler leaves, which toysh's trap
handler edits. Writes stay plain, non-wakeable calls in M6, so a write is
never cut short by a signal.

**What M6 does not do:** run a handler asynchronously in a thread that is
computing without syscalls. That needs a way to divert a running thread to a
handler and back, which no kernel op offers. **A later handler design** fits
here unchanged: the signal thread would ask the kernel to divert the main
thread (a new `ThreadOp`, gated by a thread right, acting only within the
caller's process), and the backend would push a signal frame. It is marked
for the owner as the one kernel call POSIX would eventually want (Section 8).

### 3.9 Environment, cwd, time and the rest

| facility | M6 |
|---|---|
| argv, envp | from the spawn record; `environ` is musl's |
| cwd | the cwd connection; `chdir` opens the directory and swaps; `getcwd` asks `fsd` for the directory's path, and the backend caches it |
| umask | the backend's word, given to the child at spawn |
| monotonic time | `ClockOp.Now` on the process's Clock |
| wall-clock time | monotonic plus an offset `procd` computes once from the board's PL031 RTC at start, given in every spawn record |
| `nanosleep` | `PARK_OP` with a finite wait word (one trap); `EINTR` with the remainder |
| `getrandom`, `/dev/urandom`, `AT_RANDOM` | `SystemOp.RandomFill` |
| `uname` | `sysname` `SOS`, `machine` `aarch64`, the tree's version |
| uids and gids | all 0 |
| `getrlimit` | the real numbers: fd table room, the main stack's length |
| `sysinfo` | totals from the user pool's `Available` |
| `poll`/`ppoll` | one `Poll` call per fd that is not ready at once, each claim attached to a backend Waiter, then one wait, with the timeout as the wait word |
| `/proc` | none; only `/proc/self/exe` in `execve` and `readlink` |

### 3.10 What the common operations cost

Traps are syscalls, counted the way `ProcessOp.Stats` counts them. A
server's loop is the one-trap shape: outlets attached consuming, so a wait
delivers the message and its obligation, and `ReplyWait` answers and waits
again in one trap. Counts are design estimates; the cases in Section 6.6
pin the client-side ones exactly.

| operation | round trips | client traps | server traps | data copies |
|---|---|---|---|---|
| `open` of a tmpfs or archive file | 1 | 1 (`Call`) | 3 (`PipeCreate`, `Waiter.give`, `ReplyWait`) | path inline |
| `open("/dev/console")` | 1 | 1 | fsd 2 (forward post, release); ttyd 3 | path inline |
| `read` of 4 KiB from a file, window attached | 1 | 1 | 1 | 2 of 4 KiB (server to window, window to buffer) |
| first window op to a server, once per process | +1 | +4 (allocate, map, mint, `Call`) | +4 (map, release, sender handle, attach it) | - |
| `write` of up to 120 bytes to the terminal | 1 | 1 | ttyd 3 (`ReplyWait`, the driver's post, release) | inline |
| `close` of the last fd on a description | 0 | 1 (release) | 1 (the peer-gone delivery) | - |
| `dup`, `dup2`, `fcntl(F_SETFD)` | 0 | 0 | 0 | - |
| `pipe2` | 1 | 1 | 5 | - |
| 4 KiB through a pipe, writer and reader | 2 | 1 + 1 | 2 | 4 of 4 KiB (in and out of each window and the pipe's buffer) |
| `posix_spawn` of toybox with 3 fds, image cached | 4 (open, 3 to procd) | about 12 (open, 5 mints, 3 calls, window use) | procd about 40; fsd 4 | argv and envp twice; the kernel copies the image's segments |
| the child's start-up, before `main` | 0 | about 25 (drain, map, stack, wait word, signal thread) | - | - |
| `waitpid` | 1 | 1 | 1 at the death | - |
| `^C` to a foreground command | - | - | driver 1, ttyd 3, procd 2 per member, the child's signal thread 3 | - |

The dominant cost of a spawn is the kernel copying the image's segments
(about 330 KiB for the probe's toybox) into the destination, not IPC. A
cached image in `fsd` makes every later spawn of `toybox` a copy and no read.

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

The `Image` op makes the image a `Memory`: `fsd` copies the file into a
fresh allocation once and keeps it, keyed by file and modification time, and
answers each `Image` with a minted sibling. `ProcessCreate` only reads its
image, so one `Memory` serves every spawn of `toybox`.

### 4.2 What is in the way, and what grows

Today on arm64 a process's RAM rows must lie in a 4 MiB window
(`GRANT_PAGES` = 1024 pages), the image links 2 MiB into it, so the image,
its stack and every mapping must fit in 2 MiB; a domain holds 16 grant rows;
the machine holds 16 process bodies; the kernel's own region is 2 MiB of a
128 MiB board.

A POSIX process needs: its image (about 330 KiB for toybox), a real stack
(256 KiB, Section 4.3), a heap that grows with the work (`sort` and `grep`
of real input, the shell's own state), and one window per server. A server
needs one row per client window. So, by the owner's "raise the limit"
preference, every one of these is a policy number to raise, not a mechanism
to build:

| limit | today | M6 | cost |
|---|---|---|---|
| user window (`GRANT_PAGES`, `USER_RAM_TOP`) | 4 MiB | 64 MiB | 32 level-3 tables per process: 148 KiB of tables per body instead of 28 KiB |
| process bodies (`PROT_DOMAIN_SLOTS`) | 16 | 64 | the table pool, about 9.3 MiB of kernel `.bss` |
| grant rows per domain (`GRANT_ROW_BUDGET`, `MAX_GRANT_ROWS`) | 16 | 64 | 48 more rows per body, about 2.3 KiB each body |
| kernel region (board `ram.kernel`, `ROOT_LOAD_BASE`) | 2 MiB | 32 MiB | root's physical region moves up; its virtual base stays `USER_IMAGE_BASE` |
| board RAM (QEMU `-m`) | 128 MiB | 512 MiB | none in the guest |

The table pool grows because it is static: a body's tables come out of a HAL
pool donation cannot reach (§2.7). The alternative is a shared pool of
level-3 tables taken on demand as rows are installed, which would give a
1 GiB window for less memory, and is a mechanism rather than a number. It is
the natural form of "dynamic object counts" for page tables; this design
recommends the static raise for M6 and asks the owner (Section 8).

### 4.3 The stack, the heap, `brk` and `mmap`

**The stack.** The kernel grants every process a 16 KiB stack at its
destination's top (`ROOT_STACK_LEN`), the same for every child. toysh's
recursive parser needs more, so the backend's start-up allocates a 256 KiB
stack from the user pool, maps it, and switches to it before musl runs. An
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
pool up. Sub-pools are the later answer; the owner is asked (Section 8).

**Rows in practice.** A process spends 4 grant rows on its image, 1 on the
kernel stack, 1 on the big stack, one per window (fsd, ttyd, procd: 3), and
one per chunk: with doubling chunks, 64 rows cover far more than the 64 MiB
window.

## 5. Kernel changes

**No new kernel call is needed for M6.** Every mechanism the design uses is
built: connections with handles in messages, delegation of obligations,
consuming attachments and `ReplyWait`, the sender pid and sender handle,
wakeable parks with `THREAD_WAKE_OP` and `PARK_OP`, `ProcessCreate`/`Give`/
`Start`/`Kill`/`Death`, process waitability, `RandomFill`, and per-thread FP
and `TPIDR_EL0` state on arm64. The changes are numbers:

| # | change | why |
|---|---|---|
| K1 | arm64: user window 4 MiB to 64 MiB, process bodies 16 to 64, grant rows 16 to 64, kernel region 2 MiB to 32 MiB, board RAM 128 MiB to 512 MiB | Section 4.2 |
| K2 | `MAX_TABLE_BLOCKS` 6 to 13 (the longest table 128 to 240 entries; the 8-bit index field allows 255) | every fd is a handle (Section 3.2) |
| K3 | `MAX_SLAB_EXTENTS` 4 to 8 | room for run-time donation on top of an image's areas; optional in M6, whose image sizes its slabs at build time |

Not in M6, marked for the owner as the kernel calls POSIX will want later,
each with the reason it is deferred:

- **A thread divert op** for asynchronous signal handlers (Section 3.8).
- **Level-3 tables on demand** instead of a static pool (Section 4.2).
- **Sub-pools** (`Pool.split`, reserved) for a per-process memory budget
  (Section 4.3).
- **A ready order in Waiter delivery.** A wait scans its attachments in list
  order and delivers the first ready one, with interrupts masked. A server
  with hundreds of connections (`fsd`) pays that scan per message, and an
  early busy connection is always served first. M6's scale is tens of
  connections; the cases measure it before anything changes.

**Not needed, contrary to first guesses:**

- **Process and System handles in messages** (§11): `procd` keeps every
  Process handle; clients name processes by pid.
- **A per-process stack length** (§11): the backend switches stacks.
- **A larger `PIPE_BODY_BYTES`.** It could go from 128 to 248 (the length
  byte bounds it at 255), which would double what rides inline. M6 does not
  need it; the cost cases decide.

## 6. Build

### 6.1 Where things go

| path | what |
|---|---|
| `posix/musl/` | the vendored musl, a Blade package (`musl`) |
| `posix/rt/` | `sosposix`, the backend: Saw core, Linux decoder, glue |
| `posix/toybox/` | the vendored toybox, a Blade package building the image |
| `posix/tests/` | C test programs for the backend's cases |
| `drivers/fileproto/`, `drivers/fsserve/`, `drivers/svc-fs/` | the protocol, `fsd`'s hosted core and its process |
| `drivers/procproto/`, `drivers/procserve/`, `drivers/svc-proc/` | the same for `procd` |
| `drivers/ttycore/`, `drivers/svc-tty/` | `ttyd`'s line discipline and its process (`fileproto` is its protocol) |
| `tools/vendor/` | the re-import tool for musl and toybox |

The servers go in `drivers/`, following `svc-net` and `netserve`. A new
top-level `posix/` holds what is C and what exists only for POSIX.

### 6.2 musl as a Blade package

**Upstream and licence.** musl 1.2.6, MIT (its `COPYRIGHT` file is kept
whole). The pin file `posix/musl/VENDOR.toml` records the version, the
release URL, the tarball's SHA-256, the subset taken and every exclusion
with its reason, and any upstream security patch applied (none apply to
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
- `sos/`: the overlay: `syscall_arch.h`, `vfork.s`, `clone.c`,
  `syscall_cp.c`, `unmapself.c`, `restore.c`, `posix_spawn.c`. Each file says
  why it exists (it holds an instruction Saw has no spelling for, or it reads
  musl's internal structures). The backend they call is Saw.
- `Saw.toml`: `[native] c-sources` as directory globs; `include-dirs` in
  musl's order with `sos/` first; `c-flags` musl's own (`-std=c99
  -nostdinc -D_XOPEN_SOURCE=700 -fno-strict-aliasing -fexcess-precision=standard
  -frounding-math`); `optimize = "size"`.

**What Blade gives it.** Blade compiles a package's `[native] c-sources`
with the clang `sawc tools` names (`/usr/bin/clang` for
`aarch64-unknown-none-elf` on this machine), adding `-ffreestanding
-fno-builtin -ffunction-sections -fdata-sections`, which musl's own build
also uses but for `-fno-builtin`. It links the objects as objects, not an
archive, under `--gc-sections`. That is sound for musl: its shared library
links all its objects together the same way, and its weak defaults resolve
to the strong definitions when both are present. Blade keys each object by
compiler, arguments and sources, so musl compiles once per build directory.

**The re-import.** `tools/vendor` (Saw) works on an extracted release: it
checks every file against the pin, copies the subset, drops the overridden
sources, writes `generated/` and the Saw.toml lists. Fetching and unpacking
the tarball are three commands in the package's README (a person runs them;
nothing in the gate reaches the network). Hashing and unpacking in Saw would
let the tool do all of it; the missing pieces (SHA-256, gzip, tar in std)
are filed as SL gaps rather than written in Python.

### 6.3 The binary128 helpers

aarch64's `long double` is IEEE binary128 in software. musl's `printf`,
`strtold` and the `long double` math need 15 helpers (`__addtf3`,
`__subtf3`, `__multf3`, `__divtf3`, `__eqtf2`, `__netf2`, `__getf2`,
`__letf2`, `__extendsftf2`, `__extenddftf2`, `__trunctfsf2`,
`__trunctfdf2`, `__fixtfsi`, `__fixunstfsi`, `__floatsitf`,
`__floatunsitf`) that a hosted toolchain gets from `libgcc` or compiler-rt.
sawc's std defines the double-precision helpers in Saw
(`std/builtins/float.saw`), weak, but no binary128 ones. Two ways:

- an **SL request** for binary128 helpers in `std/builtins`, as the double
  ones are: Saw, weak, freestanding, nothing vendored; or
- a **vendored subset of compiler-rt's builtins** (Apache-2.0 with the LLVM
  exception), a second vendored package.

The recommendation is the SL request, with the compiler-rt subset as the
fallback if it cannot land before the backend's first unit needs `printf`.

### 6.4 The archive and the images

**The archive format: `cpio` "newc"**, the format of Linux's initramfs. It
carries paths, modes, sizes, times, symlinks and hard links; every host has
tools that list it; it is trivial to write and to index. `fsd` scans it once
at start-up into an index in its own memory. A custom format with a sorted
table would save that scan; at M6's size (one binary and a few dozen links
and files) it is not worth a format of our own.

**`sosimage` grows three things:**

- an `[archive]` table in an image description: entries that are a built
  package's sosimg (`{ path = "/bin/toybox", package = "sawos:posix/toybox"
  }`), a link (`{ path = "/bin/ls", link = "toybox" }`), or a host file
  (`{ path = "/etc/profile", file = "..." }`), with modes. The builder builds
  each package for the board's `USER_IMAGE_BASE` through the POSIX link
  script, writes the archive, and makes it one more region row;
- a `blob` record kind, through which root gives that row to `fsd` as a
  read-only `Memory` (rights `Map`, no `MapExecute`, no `Transfer`);
- a `process-create` System right name, which the builder grants only to the
  process an image names as its `[image] spawner`, as `console` is granted
  only to the image's console.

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
-fno-strict-aliasing -nostdinc`, `-DTOYBOX_VERSION="0.8.15"`, the include
directories of `generated/`, `.` and musl). The configuration is the probe's
plus `stty` once a `linux/tty.h` stand-in exists.

**The POSIX link script** (`posix/rt/posix.ld`) is the board's user script
plus `.tdata`/`.tbss` with the symbols the backend's program header needs,
and `.init_array`/`.fini_array` kept. Its arena (the Saw runtime's) is small,
64 KiB; musl's `malloc` serves the program.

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

[[process]]
name = "ttyd"
package = "sawos:drivers/svc-tty"

[[process]]
name = "fsd"
package = "sawos:drivers/svc-fs"

[[process]]
name = "procd"
package = "sawos:drivers/svc-proc"
on-exit = "shutdown"

[archive]
files = [
  { path = "/bin/toybox", package = "sawos:posix/toybox", mode = 0o755 },
  { path = "/bin/sh", link = "toybox" },
  { path = "/bin/ls", link = "toybox" },
  # ... one link per command
  { path = "/etc/m6.sh", file = "posix/tests/m6.sh", mode = 0o644 },
]
```

with the limits it needs (Section 5's numbers, a `Pipe` slab of 256, an
attachment slab above its derivation, handle blocks for 64 long tables), and
`procd`'s build input naming the first program (`/bin/sh`) and its argv and
environment (`PATH=/bin`, `HOME=/`, `TERM=vt100`).

### 6.5 Authority, rights and bands

- **Root delegates `ProcessCreate` to `procd`.** §7 already says ordinary
  processes "ask the launcher service over a pipe", and §12's design test
  says splitting the launcher out of root must need no kernel change. It
  does not: `procd` is that split, holding a System sibling with
  `ProcessCreate`. It is the one new grant of authority in M6, so it is
  marked for the owner.
- **Ceilings.** `procd` narrows every POSIX child's ceilings: no
  `MapExecute`, no `Physical`, no `ProcessCreate` (it holds no System right
  that could), and a Process ceiling without `Kill` on other processes'
  handles (it holds none anyway).
- **Bands.** The UART driver at `Rt0` (as today), `ttyd`, `fsd` and `procd`
  at `High`, POSIX processes at `Normal`: a server never runs below a
  client. The image arms the tick, so a compute loop is preempted and `^C`
  reaches it.

### 6.6 QEMU cases and the first transcript

**The runner needs one feature:** a typed dialogue. Today a case types its
`stdin` after one `stdin_after` text. A shell session must type each line
after the prompt that asks for it, or the terminal's echo of type-ahead
lands in the middle of a command's output, as on a real terminal. A case
gains `dialogue = [{ after = "$ ", type = "ls /bin\n" }, ...]`, each `after`
matched in the console output past the previous one. Control bytes (`\x03`
for `^C`) are typed as any other; the serial line passes them through.
Nothing waits on time: the Ctrl-C case waits for text the command printed.

**Cases**, all arm64-only except the server cases:

| case | what it holds |
|---|---|
| `fileproto_*`, `fsd_*`, `procd_*`, `ttyd_*` | each server driven by a Saw client: open, read, write, stat, readdir, pipes and end of file, rename and unlink-while-open; spawn of a Saw child from the archive, wait, kill, zombies, orphans; typed lines, erase, `^C` reaching `procd`. On riscv32, arm64 and riscv32-flat |
| `posix_hello` | a C program through musl and the backend: `printf` (including `%Lf`), `exit(3)` read back by root |
| `posix_malloc` | `mallocng` over the chunk allocator: many sizes, frees, a chunk returned to the pool (the pool's `Available` before and after) |
| `posix_files` | `open`, `read`, `write`, `lseek`, `stat`, `getdents64`, `unlink` while open, `rename`, on `/tmp` and the archive |
| `posix_spawn_wait` | `posix_spawn`, `waitpid` statuses: exit codes, killed by signal, faulted |
| `posix_vfork` | child mode: `dup2`, `close`, `exec`; `_exit(127)` after a failed exec; `getpid` in the child |
| `posix_signals` | a caught `SIGUSR1` interrupting a blocked pipe read (`EINTR`, and `SA_RESTART`), default `SIGTERM`, `SIGKILL`, `SIGPIPE` |
| `posix_ipc_costs` | the client's exact syscall counts for each row of Section 3.10's table, from `ProcessOp.Stats` before and after |
| `toybox_script` | `sh /etc/m6.sh`: the commands of the transcript below, non-interactive, output asserted line for line |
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
$ exit 3
```

`^C$ ` on one line is what Linux shows for a shell without job control: the
terminal echoes `^C`, the killed command prints nothing, and toysh prints its
prompt. The case types `^C` only after `started` appears, so the command is
known to be running. After `exit 3`, pid 1 has ended, `procd` ends with its
status, and root's plan stops the machine; the case asserts the stop's
status. `ls /bin` prints in columns because its output is a terminal
(`TIOCGWINSZ` answers 80 columns); the exact layout is asserted.

## 7. Units

In dependency order. Each is one agent's work, lands on its own and is
tested on its own. "Owner" marks a unit that waits on a ruling of Section 8.

| # | unit | depends on | test plan | owner |
|---|---|---|---|---|
| U1 | **arm64 limits (K1, K2, K3).** Window, bodies, grant rows, kernel region, board RAM, handle blocks, extents; root's physical base apart from `USER_IMAGE_BASE`; board.toml and the builder's numbers. | - | a case mapping and touching 48 MiB in a process; a destination over 2 MiB loads; a 200-entry handle table; the whole arm64 suite unchanged | Q6 |
| U2 | **musl package.** `tools/vendor` for musl, the subset, `generated/`, the overlay with `__sos_syscall` as a stub answering `-ENOSYS`, Blade package. | - | builds for aarch64; a C test (`strlen`, `qsort`, `snprintf` of integers, `strtol`) printing through a raw debug-print stub, on arm64 | Q1, Q14 |
| U3 | **binary128 helpers**, by SL request or vendored compiler-rt. | - | the helpers' own tests; `posix_hello`'s `%Lf` line | Q7 |
| U4 | **`fileproto` and `fsserve`.** The wire, the vnode layer, archive (newc), tmpfs, pipes, `/dev`, forwarding; hosted, over fake transports. | - | hosted tests: every op and refusal, end of file, `PIPE_BUF`, unlink while open, rename, `..`, window checks; added to `HOSTED_TESTS` | Q2, Q3, Q4, Q9 |
| U5 | **The archive in `sosimage`.** `[archive]`, the newc writer, the row, the `blob` record, POSIX packages built for the archive. | U2 (a POSIX package to build) | builder tests (bytes of an archive, refusals); a case where a Saw process given the blob lists it | Q8, Q9 |
| U6 | **`svc-fs` (`fsd`).** The process around `fsserve`; windows; sender-pid keying. | U4, U5 | `fsd_*` Saw-client cases on the three gate profiles | - |
| U7 | **`procproto` and `procserve`.** Pids, tree, groups, spawn state, wait matching, status words, signal routing and coalescing; hosted, over a fake kernel. | - | hosted tests for every op, zombies, orphans, reserved pids, exec replacement | Q10 |
| U8 | **`svc-proc` (`procd`)** and the `process-create` right with `[image] spawner`. Image from `fsd`, destination sizing, gives, signal pipes, the RTC offset. | U1, U6, U7 | `procd_*` cases: spawn a Saw child from the archive, wait, kill, zombie | Q5 |
| U9 | **`ttycore` and `svc-tty` (`ttyd`)**, and the runner's `dialogue`. | U6 (forwarding), U8 (signals) | hosted tests of the line discipline over a fake UART; `ttyd_*` cases typing lines, erase, `^C` | - |
| U10 | **The backend's base** (`sosposix`): `_start`, the spawn record, the stack switch, the auxiliary vector, TLS and the thread word, `__libc_start_main`, the decoder's skeleton, identity, time, `mmap` chunks, `exit`. | U1, U2, U3 | `posix_hello`, `posix_malloc` | Q11 |
| U11 | **The backend's files.** The fd table, `fileproto` client, windows, every file and name syscall, `ioctl`, `poll`, pipes. | U6, U9, U10 | `posix_files`; the file rows of `posix_ipc_costs` | - |
| U12 | **The backend's processes and signals.** Child mode, the `vfork` and `posix_spawn` overlays, `execve`, `wait4`, `kill`, the signal thread, wakeable calls, handlers. | U8, U11 | `posix_spawn_wait`, `posix_vfork`, `posix_signals`; the rest of `posix_ipc_costs` | Q10 |
| U13 | **toybox and the M6 image.** `tools/vendor` for toybox, the package, the image description, `/etc/m6.sh`, the transcript cases. | U5, U12 | `toybox_script`, `toybox_shell` | Q13 |

U2, U4 and U7 can start at once; U1 and U5 soon after. The protocol and
server cores (U4, U7, U9's core) are hosted and need no board.

## 8. Questions for the owner

Each with the recommendation.

1. **The musl boundary.** Implement below musl's syscall layer (six
   assembly and header files replaced, plus `posix_spawn.c`), with the
   backend split into a typed Saw core and a Linux decoder only musl uses.
   *Recommend yes* (Section 2).
2. **One kernel connection per open file description**, rather than ids
   inside one connection per client, accepting one Pipe slab slot and one
   server attachment per open description. *Recommend yes* (Section 3.2).
3. **One file server.** `fsd` serves the archive, tmpfs, pipes and `/dev` in
   one process, with `ttyd` reached by forwarding; split later by the same
   forwarding. *Recommend yes* (Section 3.3).
4. **POSIX pipes in `fsd`**, not raw kernel pipes or per-pipe shared rings.
   *Recommend yes* (Section 3.5).
5. **Delegating `ProcessCreate` to `procd`**, a userspace launcher service,
   with the builder's `process-create` right granted only to the image's
   `[image] spawner`. *Recommend yes*; it is the one new grant of authority
   (Section 6.5).
6. **arm64 memory: raise the static limits** (64 MiB window, 64 bodies, 64
   rows, 32 MiB kernel region, 512 MiB RAM) rather than build level-3 tables
   on demand. *Recommend the static raise for M6*, and on-demand tables as
   the first "dynamic object counts" step after it (Section 4.2).
7. **binary128 soft-float helpers**: an SL request for Saw ones in
   `std/builtins`, or a vendored compiler-rt subset. *Recommend the SL
   request*, compiler-rt only if it cannot land in time (Section 6.3).
8. **The archive holds sosimg images, not ELF**, and `procd` reads the
   sosimg header to size a destination. *Recommend yes*; an ELF-to-sosimg
   converter in `procd` can come when a binary arrives from outside the
   build (Section 4.1).
9. **The archive format is `cpio` newc.** *Recommend yes* (Section 6.4).
10. **Signals**: a floor-only signal thread per process, default actions at
    once, caught handlers at syscall boundaries with `EINTR` through
    wakeable parks; asynchronous handlers deferred until a thread divert op
    is designed. *Recommend yes for M6*, and record the divert op as the
    later kernel call (Section 3.8).
11. **Memory policy**: one shared user pool for every POSIX process, no
    per-process byte budget until sub-pools exist. *Recommend accepting it
    for M6* (Section 4.3).
12. **Single user**: every process uid 0; modes stored, enforced only for
    execute and the read-only archive. *Recommend yes* (Section 3.3).
13. **toysh is the shell.** It lives in toybox's `pending` and has no job
    control in 0.8.15. *Recommend accepting it*, with job control
    (`setpgid`, `tcsetpgrp`, `SIGTSTP`) out of M6 (Section 3.7).
14. **Tree layout and tools**: `posix/musl`, `posix/rt`, `posix/toybox`,
    servers in `drivers/`, and the re-import tool in Saw with fetching by
    hand and the Saw gaps (SHA-256, gzip, tar) filed as SL items.
    *Recommend yes* (Section 6.1, 6.2).

## Appendix A. The probe, reproducibly

In the designer's scratch directory, not the tree:

```sh
# musl 1.2.6 for aarch64
CC="clang --target=aarch64-linux-musl" AR=llvm-ar RANLIB=llvm-ranlib \
    ./configure --target=aarch64 --disable-shared --prefix=$SYSROOT
make lib/libc.a && make install-headers

# toybox 0.8.15: a host sed first (macOS has no GNU sed)
sh scripts/prereq/build.sh            # builds toybox-prereq
SED=<toybox-prereq as sed> CC=clang HOSTCC=cc LDOPTIMIZE=-Wl,--gc-sections \
  CFLAGS="--target=aarch64-linux-musl -nostdinc -isystem $SYSROOT/include" \
  make allnoconfig KCONFIG_ALLCONFIG=m6_miniconfig && make
ld.lld -static --gc-sections crt1.o crti.o obj/*.o libc.a crtn.o
llvm-objdump -d   # then trace x8 before each svc, x0 before each
                  # __syscall_cp and syscall() call
```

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
  and musl share a register. U10's first test is a lock taken before and
  after `main`.
- **Child mode's register restore** must save what the AAPCS64 calls
  callee-saved, `d8` to `d15` included, and the compiler must know `vfork`
  returns twice (musl declares it; clang treats `vfork` by name).
- **Waiter scan order** (Section 5) under `fsd`'s connection count;
  `posix_ipc_costs` and a many-files case measure it.
- **Gate time.** musl is about 1,500 C files; Blade compiles them once per
  build directory and in parallel. The gate's fresh checkout pays it every
  run.
- **toysh is unfinished code** (`pending`). Its no-MMU subshell path
  (re-executing itself and piping its state on fd 254) is the least-used
  path in toybox and the one M6 leans on for `( ... )` and `$( ... )`.
