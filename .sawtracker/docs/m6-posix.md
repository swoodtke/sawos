# M6: a POSIX-lite userspace on arm64 (toybox and a real shell)

Design for the owner's review, revision 3. Nothing here is built; nothing in
the tree was changed. Section 8 lists the questions that need a ruling, each
with a recommendation.

This revision adopts the owner's namespace architecture: a root namespace
server, `namespaced`, into which namespace servers (imagefs, tmpfs, devfs,
later others) are mounted, with opens forwarded down the chain with the
mounted prefix stripped, and servers that host mounts of their own (ttyd on
devfs). It replaces revision 1's single file server `fsd`. Sections 0, 1, 3,
5, 6, 7 and 8 changed; Sections 2, 4 and the appendices changed only where
they named `fsd`.

Revision 3 carries two owner rulings. **No `vfork` and no `fork` in M6:**
`posix_spawn` is one request to `procd`, `vfork` and `clone` answer `ENOSYS`,
and toybox, still built for no-MMU, carries a small patch that turns its
vfork-then-exec sites into `posix_spawn` calls (Sections 3.6 and 6.4). Child
mode, its shadow state, pid reservations and the register-saving `vfork` are
gone. **Interval timers** (`alarm`, `setitimer`) are added to the signal
thread, with the reason the signal thread is a thread (Section 3.8). Sections
0, 2, 3.1, 3.6, 3.8, 3.9, 6.2, 6.4, 6.6, 7, 8 and Appendix B changed.

> **Review findings accepted by the lead (Dec 11), carried into the unit
> briefs.** Each is now placed with the server it belongs to:
> 1. **The execute bit is enforced by the file's server, not the parent
>    (t1).** imagefs and tmpfs refuse `Image` for a file without an execute
>    bit, or through a description not opened `O_EXEC`; `procd` relies on
>    that. Case: a spawn through an `O_RDONLY` connection on a mode-644
>    tmpfs file is `EACCES`. (Section 3.3, units U7 and U8.)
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
>    `procproto` connection: if the parent dies or sends anything else first,
>    `procd` releases every handle the spawn held and no pid was ever shown,
>    with a case. (Section 3.6, units U11 and U12.)
> 5. **The signal state the signal thread reads is atomic (t5).** One atomic
>    word per signal for its disposition kind, one atomic blocked set,
>    release stores in `sigaction` and `sigprocmask`, acquire loads in the
>    signal thread, and an atomic pending set re-checked after the mask
>    store. Case: a two-core toggle-under-kill-storm case with a racy
>    mutant that must fail. (Section 3.8, unit U16.)
> 6. **`Cover` rides a host-only channel (t6, revision 2).** `Cover` goes in `nsproto`'s op tables on the mount handle's connection (or a host link made with the mount), never on a namespace connection, so a process holding a namespace connection directly (per-process namespaces later) can't cover names. Hosted `nscore` tests: `Cover` on a namespace connection is refused, and a covered name's `Lookup` answers `EXDEV`; a mutant accepting `Cover` from any connection must fail them. (Section 3.3, unit U4.)
> 8. **A mount that never comes answers `ENXIO` (t9, revision 2).** Before `Mount`, the host also watches the mount handle's peer-gone level; if the would-be mounter dies or exits without mounting, every lookup held under that point answers `ENXIO` instead of hanging. Case: the boot plan gives a mount handle to a process that exits without mounting, and a lookup under the point answers `ENXIO`. (Section 3.3, units U4 and U6.)
> 7. **Servers accept only canonical paths (t7, revision 2).** `nscore` refuses any path with a `.`, `..` or empty component (and a trailing `/`) with `EINVAL`, so no server depends on the backend's lexical resolution and none can be walked above its root. Hosted `nscore` tests for each refused shape at a server's root and under a mount point, with a mutant that lets `..` through. (Section 3.3, unit U4.)

Versions this design was checked against (fetched into the designer's scratch
directory only, to read and to probe-build):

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
  behind it is two layers: a typed Saw POSIX core (fd table, files,
  processes, signals), which a later native Saw libc would call directly,
  and a thin Linux-ABI decoder over it, which only musl uses. A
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
  bulk data crosses a per-process I/O window registered once with each server
  that moves bulk data.
- **Mounting is a capability.** A mount handle is a connection to a host
  server bound to one mount point. The boot plan makes M6's mounts and hands
  ttyd its handle on devfs; no server can mount where it holds no handle.
- **Pipes are not paths**, so they leave the namespace: a small pipe service,
  `piped`, serves POSIX pipes through the same file ops.
- **`procd`** is the process server: POSIX pids, `posix_spawn`, exec,
  `waitpid`, `kill`, signal routing. It holds `SystemRight.ProcessCreate`,
  delegated by root. **`ttyd`** is the terminal: a line discipline over the
  existing UART driver, minimal termios, Ctrl-C.
- **No fork and no vfork.** `posix_spawn` is one request to `procd`: the
  backend turns the file actions and attributes into the child's initial fd
  set and state and sends them with the executable; nothing returns twice and
  no pid exists before the process does. `fork`, `vfork` and `clone` answer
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
- **Kernel changes** are policy numbers on arm64: a 64 MiB user window
  instead of 4 MiB, 64 process bodies instead of 16, 64 grant rows per
  process instead of 16, a larger kernel region and board RAM, and longer
  handle tables (Section 5). Raising the message body from 128 to 248 bytes,
  which doubles the longest path a lookup carries, is a question.
- **Build.** musl and toybox are vendored Blade packages compiled by the
  clang `sawc tools` names, with the generated headers committed. One gap
  needs a ruling: aarch64's `long double` needs 15 binary128 soft-float
  helpers that neither musl nor sawc's std provides.
- **Seventeen units**, in dependency order, four of them parallel from the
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
| procd | namespaced, imagefs, tmpfs | a lookup of the first program; `Image` on an executable's connection |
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

**Recommendation: (a), with six overlay files and one upstream substitution.**
The deciding facts:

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

No upstream file is edited. The overlay directory comes first on the include
path, so its `syscall_arch.h` is the one musl's `src/internal/syscall.h`
includes. Four of the excluded assembly files and `posix_spawn.c` are left out
of the source list and defined by the overlay instead; `vfork.s` is left out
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
yes`. `stty` was left out because it includes `<linux/tty.h>`.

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
| names | `mkdirat unlinkat linkat renameat faccessat faccessat2 fchmod fchmodat fchmodat2 utimensat statfs` | served (tmpfs; imagefs answers `EROFS` to writes; `EXDEV` across mounts) |
| names | `symlinkat` | `EPERM`: M6 has no symbolic links (Section 3.3) |
| names | `readlinkat` | `EINVAL`: M6 has no symbolic links (Section 3.3) |
| names | `renameat2` | served for flags 0; other flags `EINVAL` |
| cwd | `getcwd chdir fchdir umask` | served |
| process | `execve wait4 kill exit exit_group getpid getppid` | served |
| process | `clone` | `ENOSYS`: no `fork`, `vfork` or threads in M6; process creation is `posix_spawn` (Section 3.6) |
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

- `musl`: the vendored C library, C and assembly (Section 6.2).
- `sosposix`: the backend, Saw, with a small C glue for what Saw cannot
  spell (a call through a C function pointer, a thread-local variable). It
  has two layers:
  - **the core** (`sosposix.core`): typed Saw. An fd table, file operations
    over `nsproto`, the I/O windows, spawn, wait, signals, timers, time,
    identity. Its functions answer `Result<T, Errno>`.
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
   pids, the realtime clock offset, and for an exec the real-time timer's time
   left), copy what must outlive it onto the new stack and into static
   storage, then unmap and release the record.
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
   enters the Saw runtime's thread block, creates the signal thread's Waiter
   and Timer (Section 3.8), and starts the signal thread.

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
thread (Section 3.8), which runs only floor ops, never enters musl, and also
serves the interval timer.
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

**The table is the backend's.** An fd is an index into a table in the core: each
entry holds a handle onto a `PipeInlet` (the open file description's
connection), the description's kind as the server reported it at open (regular,
directory, terminal, pipe, character device), its server, the fd's own
`FD_CLOEXEC` flag, and for a directory its absolute path, which `openat` and
`fchdir` need (Section 3.3). Two fds that `dup` made share one entry's handle
through a reference count in the table, so `dup` and `dup2` cost no syscall.

**What an fd is in SOS terms:** a client end of a kernel pipe connection
whose server, the one that holds the file and never `namespaced`, keeps
the open file description: the file, the offset, the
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
server:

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
the stripped path, the op's words and, as a carried handle, the
`PipeRequest` obligation it received from its client. The last server in the
chain answers through that obligation, so the reply lands at the client's
original claim and travels back along no chain. This is §2.1's delegation
primitive, used for the purpose the spec names. The forwarder holds nothing
afterwards: it posts the message and releases its own claim on it (a tell).
Three consequences:

- **Only lookups walk the chain.** An `Open`'s answer is a connection to the
  server that holds the file, so `read`, `write`, `fstat`, `readdir` and
  `close` go straight there and never pass through `namespaced` or a host.
- **The last server knows the client.** The obligation names its exchange,
  not its holder, so `PipeRequestOp.Sender` on a forwarded obligation names
  the original client (§2.1), which is how a server keys a client's window
  or, later, its credentials. The pid stamped on the forwarded message names
  the forwarder, and servers do not use it for forwarded requests.
- **A hop costs two traps in the forwarder** (the post and the release; its
  wait is the trap it was already in), one message copied by the kernel, and
  a switch. Section 3.10 counts the chains.

**`nsproto`**, one protocol for every namespace server, a hosted package with
no dependency whose tests hold the wire's bytes, as `uartproto` and
`sockproto` do. A request is one message (the kernel's 128-byte body): byte 0
the op, a small fixed header, then a path, inline data or a window reference.
A reply's byte 0 is a status (0 or an errno), then the op's answer.

Path ops, sent to a server's namespace connection (by a client to
`namespaced`, by a forwarder to the next server), with the path relative to
that server's root:

| op | carries | answers |
|---|---|---|
| `Open` | flags, mode, path | kind, size, the new connection's inlet |
| `Stat` | flags, path | the stat record |
| `Mkdir`, `Unlink` (with `AT_REMOVEDIR`), `Access`, `Chmod`, `Utimens` | path and the op's words | status |
| `Rename`, `Link` | two paths | status; `EXDEV` across mounts (below) |
| `Statfs` | path | counts |

Ops sent on a connection an `Open` made (an open file description):

| op | carries | answers |
|---|---|---|
| `Lookup` | a plain name (no `/`, not `.` or `..`) and the `Open` words | as `Open`, relative to this directory |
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

Ops on a mount handle (below): `Mount`, carrying the mounted server's
namespace inlet; `Unmount`, reserved.

**Paths in the backend.** No server ever resolves a path above its own mount
root: a server sees only paths relative to its root, and `..` never reaches
one. The backend keeps the cwd as an absolute path string and makes every
relative path absolute before it is sent, resolving `.` and `..` lexically.
That is sound only because **M6 has no symbolic links**: with none, `a/b/..`
is always `a`. imagefs's applet names are hard links (`cpio` newc carries
them), tmpfs refuses `symlink` with `EPERM`, and `readlink` answers `EINVAL`.
Symbolic links come with a resolver that can
restart a lookup from the root, a later design.

**`openat` with a directory fd.** A plain name (one component, not `.` or
`..`) goes straight to the directory's own server as `Lookup` on the
directory's connection: one server, no chain, which is what `find`, `ls -R`
and `rm -r` do in toybox's `dirtree`. Anything else (a name with `/`, or
`..`) is made absolute from the path the fd table keeps for the directory
and goes to `namespaced`. A server answers a `Lookup` of a name that is a
mount point on its tree with `EXDEV`, and the backend retries it as an
absolute path through `namespaced`; a server knows its covered names because
every mount on its tree is made through a mount handle it serves, or, for a
mount held by a parent (`namespaced`'s `/tmp` over imagefs's tree), because
the parent tells it with `Cover` when the mount is made.

**Mount points cover an existing directory**, the Unix rule. imagefs ships
empty `/tmp` and `/dev`, and devfs an empty `/term`; a mount over a name that
is not a directory of the host's tree is refused. A listing of `/` comes from
imagefs and so shows `tmp` and `dev`; a listing of `/dev` comes from devfs,
because opening `/dev` reaches devfs's root. `stat` of a mount point is the
mounted root's.

**`rename` and `link` across mounts answer `EXDEV`**, decided by the first
server in the chain whose mount table separates the two paths: `namespaced`
for `/tmp/a` to `/b`. Both paths ride one message, so each is at most half of
the inline room (Section 5, the path-length question).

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
mount arrives, so start-up order needs no care. Dynamic mounts later are the
same op on handles a running server hands out.

**One global namespace in M6.** Every POSIX process holds a sibling of one
inlet to `namespaced`. Per-process namespaces (Plan 9's, or `chroot`'s) are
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

**The servers.**

- **`namespaced`**: mounts only, no tree of its own beyond the mount points.
  It never sees file data and maps no windows.
- **imagefs**: the read-only image archive (Section 6.4), given by root as a
  `Memory` and mapped once read-only; indexed at start-up. Writes answer
  `EROFS`. It answers `Image` from a cache keyed by file alone, since its
  files never change.
- **tmpfs**: files and directories in its own memory (its heap pool), with
  hard links. A file unlinked while open lives until its last description
  closes: toysh keeps here-documents exactly so (`mkstemp`, `unlink`, write,
  `lseek`). It keeps a per-file write generation, bumped on every `Write`
  and `Truncate` and settable by no client, and its `Image` cache drops a
  file's `Memory` when the generation moves (finding 2).
- **devfs**: `null`, `zero` and `urandom` (through `RandomFill`), an empty
  `/term` for ttyd's mount, and `console` and `tty`, alias nodes it forwards
  to ttyd's `/0` (Section 3.7, and question 7).
- **ttyd** (Section 3.7) is a namespace server too: its tree is its
  terminals, `/0` in M6.

**`Image` and the execute bit** (finding 1). `procd` asks a file's own server
for its image through the connection the parent opened. imagefs and tmpfs
refuse `Image` with `EACCES` for a file whose mode has no execute bit, or
through a description not opened `O_EXEC`, so `procd`, which reads no mode
bits itself, relies on the file's server for the check.

**Permissions.** M6 is single-user: every process is uid 0. Modes are stored
and reported, and enforced only where a program would notice their absence:
the execute bit at `Image`, `EROFS` on imagefs, directory-ness. A permission
model is a later milestone.

**The shared core.** Path splitting, the mount table and longest-prefix
match, forwarding, covered names, the description connections and their
Waiter attachments, the windows and the reply framing are the same in every
namespace server, so they are one hosted library, `nscore`, with a fake
transport and hosted tests; each server adds its tree.

### 3.4 Bulk data: the I/O window

A message body is 128 bytes, so a 4 KiB read cannot ride one. The
established answer (`pktring`) is shared memory carried at an `Attach`.
M6 uses the simplest form of it:

- Each POSIX process allocates one **window** per server that moves file data
  for it (imagefs, tmpfs, devfs, ttyd and piped; never `namespaced`, which moves
  none) (64 KiB by default) from its user pool, maps it, and gives a minted
  sibling to the server with `Attach` on any of its connections to that server.
  It does so lazily: the first window op to a server that answers `NoWindow`
  attaches and retries.
- The server maps the window once and keys it by the **sender pid** the kernel
  stamps on every message, so it needs no id on the wire and a client cannot use
  another's window. Window ops travel only on description connections, which a
  client reaches directly, so the stamped pid is the client's; forwarded lookups
  carry their paths inline and use no window. It takes the sender's Process
  handle (`PipeRequestOp.Sender`, the observe set) and attaches it, so it unmaps
  the window when the client dies.
- A request names a range of the window. A single-threaded process has one
  request in flight per server, so the whole window is that request's; a
  later multi-threaded backend divides it.
- The window is input on both sides, under `pktring`'s rules: every length
  and offset is read once, checked, and used only as copied.

Data up to about 120 bytes never touches the window: a short `write` to the
terminal, a `read` of a typed line, a `stat`, a path. A path is always
inline, because it may cross several servers (Section 5, the path-length
question).

Cost of the window: one grant row per client in each server it uses, and one
in the client per server. That is why the grant-row budget rises (Section 5).

### 3.5 Pipes: `piped`

**A POSIX pipe has no name, so it is not the namespace's.** M6 serves pipes
from a small service of their own, `piped`, through the same description ops
a file has (`Read`, `Write`, `Fstat`, `SetFlags`, `Poll`, `Attach`), so the
backend treats a pipe end as any other fd. Every POSIX process holds a
sibling of one inlet to `piped`, given at spawn. `pipe2()` is one `MakePipe`
call on it; `piped` makes two connections, the read end's and the write
end's, and replies with both inlets. The pipe's buffer (64 KiB) is in
`piped`.

- A `read` of an empty pipe is held: `piped` keeps the obligation and answers
  when data arrives, as the UART driver holds a `Read` today.
- A `write` to a full pipe is held the same way. A write of at most
  `PIPE_BUF` (4096 bytes) is copied into the buffer whole or not at all, so
  writes from several writers never interleave below that size.
- **End of file is the kernel's.** When every holder of the write end has
  closed, in any process, the write end's inlet column reaches zero, and
  `piped`'s attachment on its outlet delivers peer-gone; held reads are then
  answered with what is left, then 0. When every reader has gone, writes
  answer `EPIPE` and the backend raises `SIGPIPE` in its own process.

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
for 4 KiB against about 4 through `piped`. A byte ring in shared memory per
pipe would be fast but needs a reader's Waiter on a doorbell Event, and an
object can be attached to one Waiter only, which breaks for a pipe end two
processes hold. `piped` keeps POSIX semantics whole (`PIPE_BUF` atomicity,
several readers and writers, `poll`) for four copies of the data per
transfer: into and out of the writer's window, the buffer, and the reader's.

### 3.6 The process server `procd`

**What it holds.** The System right `ProcessCreate`, delegated by root
(Section 6.5); a user RAM pool; the RTC's window; inlets to `namespaced`
(to open the first program and its terminal, `/dev/console`) and to
`piped`, which it hands on to every child; the Process handle of
every POSIX process it made, each attached to its Waiter so it learns every
death; and, per process, the inlet of the process's signal pipe and the
outlet of its `procproto` connection.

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
`procd` reaps orphan zombies itself. When pid 1 ends, `procd` ends with its
status, and root's plan stops the machine (`on-exit = "shutdown"`).

**`procproto`**, on each process's own connection:

| op | carries | answers |
|---|---|---|
| `SpawnBegin` | the executable's file connection and a sibling of the parent's `namespaced` inlet (carried handles), flags (exec or spawn), the child's state (process group, new session, blocked set, ignored set, umask, and for an exec the real-time timer's time left), the argv/envp sizes; argv, envp and the cwd path in the window | status |
| `SpawnFds` | up to four fd inlets per message with their fd numbers | status |
| `SpawnGo` | - | the pid, or an errno |
| `Wait` | a pid or group, `WNOHANG` | held until a matching child has ended: its pid and Linux status word |
| `Kill` | pid, process group or `-1`, signal | status |
| `SetPgid`, `SetSid`, `GetPgid` | the words | status, or the id |

Each process has its own connection because `Wait` is held: a held exchange
occupies a ring slot until a child dies, and a shared ring would let one
waiting process starve another's requests.

**`posix_spawn` is one request to `procd`.** Nothing runs on the child's
behalf in the parent's image, nothing returns twice, and no state outlives
the call. The overlay's `posix_spawn.c` reads musl's file-action list and
attribute block (the internal layouts of `src/process/fdop.h` and
`include/spawn.h`) into an array in the order the actions were added, and
calls the core's spawn with the path, a search flag (set when `__fn` is
musl's `__execvpe`, as musl's own `posix_spawnp` sets it), the actions, the
attributes, argv and envp. The core then:

1. **Finds the executable.** A path with a `/`, or any path without the
   search flag, is opened through `namespaced` with `O_EXEC`: the lookup
   walks the chain to imagefs or tmpfs, which answers the file's
   connection. With the search flag, the `PATH` of the parent's environment
   (musl's `__execvpe` reads `getenv("PATH")`, never `envp`) is tried entry
   by entry, a whole spawn per candidate: `ENOENT` and `ENOTDIR` go on to the
   next, `EACCES` (at the open, or at `procd`'s `Image`) is remembered and
   goes on, and any other error ends the search. The answer is the first
   success, else `EACCES` if an entry gave it, else the last error.
2. **Plans the child's fds**, in a value local to the call: a copy of the
   parent's fd table, each entry with its `FD_CLOEXEC` flag, which the
   actions then edit in order. `addclose` drops an entry (an fd that is not
   open is ignored, as musl's child ignores that `close`'s error);
   `adddup2` copies an entry to the target number with `FD_CLOEXEC` clear
   (onto itself, it only clears the flag), and `EBADF` if the source is not
   open; `addopen` opens the path in the parent, through `namespaced`,
   relative to the cwd the plan holds at that point, and puts the new
   description at the number; `addchdir_np` and `addfchdir_np` set the
   plan's cwd, checked with a `Stat` as `chdir` is. Then the entries still
   marked `FD_CLOEXEC` are dropped, as an exec drops them. The parent's own
   table never changes; a description opened for the plan is released when
   the call ends, so the child holds the only reference. An action that
   fails ends the spawn with its errno before `procd` hears of it.
3. **Computes the child's state from the attributes.** The blocked set is
   `SETSIGMASK`'s mask, else the parent's current set. A caught signal
   becomes default, as at any exec; an ignored one stays ignored unless
   `SETSIGDEF` names it. The process group is the parent's, or with
   `SETPGROUP` the group named (0 makes a new group the child leads, and a
   group outside the parent's session is `EPERM`); `SETSID` makes a new
   session and group the child leads. The umask is the parent's.
   `RESETIDS` holds trivially, every process being uid 0; the scheduling
   attributes cannot be set, since musl's own setters for them answer
   `ENOSYS`; `USEVFORK` is a hint and ignored.
4. **Sends the request**: `SpawnBegin` with the executable's connection, a
   minted sibling of the parent's `namespaced` inlet (the child's
   namespace), the state and the window's argv, envp and cwd; `SpawnFds`
   with a minted sibling of each planned inlet at its child-side number,
   four to a message; `SpawnGo`, whose reply is the pid or the errno. The
   three ops are one request split only because a message carries at most
   four handles (`PIPE_MSG_HANDLES`); the backend sends them back to back
   from the one function.

`posix_spawn` then answers 0 and the pid, or the errno: `ENOENT`, `EACCES`
(finding 1's execute-bit check), `ENOEXEC` (a file that is not an sosimg),
`ENOMEM`, `EBADF`, or what an `addopen` answered. A failed spawn leaves no
child, so nothing is left to reap. M6's backend supports every file action
musl defines, `addopen` and the two `chdir` ones included, because each is a
few lines over what the backend already does for `open` and `chdir`; the
patched toybox uses `addclose`, `adddup2` and `addopen` (Section 6.4).

**What `procd` does with it:**

1. `Image` on the file's connection, straight to the file's server
   (imagefs or tmpfs), which checks the execute bit and the `O_EXEC` open
   (finding 1) and answers a `Memory` holding the file's bytes, cached, so
   spawning `toybox` again costs one round trip and no copy (Section 4.1).
2. Size the destination from the sosimg header (`imgformat`), allocate it
   from the user pool, and `ProcessCreate(image, destination)` with no
   ceiling source; assign the pid.
3. Set the child's quota rows (a `Timer` row of one among them, for the
   backend's interval timer), narrow its ceilings, set its band map (Normal
   below every server's), record its group and session, create its
   `procproto` connection and its signal pipe (`PipeCreate` twice), give its
   System sibling (`Debug` left out, `ProcessSelf`, `ClockGet`, `Random`,
   `Transfer`), a sibling of `procd`'s own `piped` inlet, a sibling of the
   user pool (`Allocate | Map | Transfer | Mint`, no `MapExecute`, no
   `Physical`), the spawn record (a small `Memory`: argv, envp, cwd, umask,
   the signal state, pids, the clock offset), and every handle the parent
   sent, under fixed tags.
4. Attach the child's Process handle to its Waiter, `Start` it, and answer
   `SpawnGo` with the pid.

A failure at any step answers `SpawnGo` with the errno; a process already
created is killed and released before the answer, and its pid is never
shown. The half-built spawn, from `SpawnBegin` to `SpawnGo`, is the only
spawn state `procd` keeps between messages: one per connection, released
with every handle it holds if the parent dies or sends any other op first
(finding 4).

**`exec`** (the shell's `exec` builtin, `env`, or `execvp` from a program's
main path) is the same flow with the exec flag and no file actions: the
child's fds are the caller's minus the close-on-exec ones, and its state the
caller's under the exec rule above, with the real-time timer's time left
carried (POSIX keeps an `alarm` across exec). The new process takes the
caller's pid, parent and group, and once `procd` has started it the caller's
backend ends its own process. `procd` does not report the replaced process's
death to anyone. A failed exec returns -1 with the errno, and the caller goes
on.

**`fork`, `vfork` and `clone` answer `ENOSYS`.** toybox's no-MMU build runs
every child as `vfork()` and then, in the child, a few fd changes, a signal
reset and an exec; its patch computes the same things in the parent as file
actions, attributes, argv and envp, and calls `posix_spawn` (Section 6.4).

**The toybox image for a subshell's re-exec is `/bin/toybox`.** toysh runs a
subshell on no-MMU by re-executing its own program, upstream through
`/proc/self/exe`, with its state sent down a pipe on fd 254. M6 names the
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

**`waitpid` and exit status.** `wait4` is a `Wait` call, held by `procd`
until a matching child ends. `procd` turns the kernel's status word into
Linux's:

| kernel status | Linux status |
|---|---|
| `Exited`, code below 256 | exited with that code; the backend's `_exit` and `exit` mask their code with `0xff`, so `_exit(258)` reports exited 2 (finding 3) |
| `Exited`, code `0x100 \| sig` (the backend's convention for a default-action signal, which only the signal thread produces) | killed by `sig` |
| `Killed`, code `sig` (`procd`'s own `Kill`) | killed by `sig` |
| `Faulted`, a memory fault | killed by `SIGSEGV`; an illegal instruction `SIGILL`; a panic `SIGABRT` |

`SIGCHLD` is posted to the parent's signal pipe at each child's death.

### 3.7 The terminal `ttyd`

`ttyd` owns the console's input and output. It is a client of the UART driver
(`uartproto`), as root and every console client already are, and a namespace
server: its tree is its terminals, `/0` in M6, and it is mounted on devfs
through the mount handle the boot plan gives it. An open of `/dev/term/0`
walks `namespaced`, then devfs, then ttyd, which answers with the
description's connection; from then on the terminal's reads and writes go
straight to ttyd.

**Where it is mounted.** The owner's example mounts ttyd at `/tty` on devfs,
so the console is `/dev/tty/0`. This design mounts it at `/term` instead
(`/dev/term/0`) and asks (question 7): POSIX gives `/dev/tty` a fixed meaning,
the calling process's controlling terminal as a file, which `getpass` and
toybox's `xvdaemon` open, and a directory there breaks them. devfs keeps
`/dev/tty` and `/dev/console` as alias nodes, which it answers by forwarding
the `Open` to ttyd as `/0`: the "forward to the next server" answer the
model already allows. With ttyd at `/tty` everything else here stands; only
the two aliases go.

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
signal pipe and the interval timer (below) and does only floor ops (no lock,
no allocation, no musl). For each signal it reads the disposition and the
blocked set, which the main thread writes, so the two threads share that
state, and it is atomic
(finding 5):

- one atomic word per signal holds its disposition's kind (default, ignore,
  caught), stored with release by `sigaction` after the handler and its
  flags are in place, and loaded with acquire by the signal thread;
- one atomic word holds the blocked set, stored with release by
  `sigprocmask` (and by the handler epilogue and `uc_sigmask`), loaded with
  acquire by the signal thread;
- one atomic word holds the pending set. The signal thread sets a signal
  pending before it reads the blocked set; `sigprocmask`, after its release
  store of a narrower mask, reads the pending set again and delivers
  anything now unblocked, so a signal that arrives while the mask is being
  lowered is delivered by one side or the other and never lost.

The order is the whole argument, so it has a case that tries to break it: a
toggle-under-kill-storm case, one thread flipping `sigprocmask` and `sigaction`
in a loop while `procd` posts a storm of signals, which asserts that none is
lost (each signal posted is handled at least once after its last post, as
standard signals coalesce) and that no signal ends the process or runs its
handler while it is blocked. It runs as a hosted test of the signal-state module
on two host threads, which are truly parallel, and on arm64 under QEMU, where M6
has one core and the threads interleave by preemption, so the QEMU run gains its
second core when arm64's is built (§11). A mutant with plain stores and loads in
place of the atomics must fail the hosted run.

For each signal it reads:

- **default action terminate** (most signals), not blocked: end the process
  at once with `ProcessOp.Exit(0x100 | sig)`. Only this thread makes a code
  of 256 or more: the backend's `_exit` and `exit` mask theirs with `0xff`
  (finding 3). A process in a compute loop
  dies on `^C` as it should; nothing waits for the main thread.
- **default ignore** (`SIGCHLD`, `SIGWINCH`) or **ignored**: drop it.
- **caught**: set the signal pending, and wake the main thread with
  `THREAD_WAKE_OP`.
- **blocked**: set it pending; `sigprocmask` delivers it when unblocked.

`SIGKILL` and `SIGSTOP` never reach the process: `procd` uses
`ProcessOp.Kill(sig)` for `SIGKILL`, and refuses `SIGSTOP`, `SIGTSTP` and
`SIGCONT` with `EINVAL` in M6 (no job control).

**Why a thread, and not a task on Saw's executor.** Saw's executor is
cooperative and per thread, and runs a thread's tasks only around that
thread's parks (`kernel/sysapi/src/exec.saw`); toybox and musl are C and
never park through Saw, so a task on the main thread could not run while a
compute loop spins, and `^C` could not end it. Having `procd` apply default
actions itself would need each process's blocked set, which `sigprocmask`
changes far too often to send to `procd` at every change.

**Interval timers.** `alarm` and `setitimer(ITIMER_REAL)` deliver `SIGALRM`
from the signal thread. It waits on one Waiter with two attachments: the
signal pipe's outlet, and a Timer the backend creates from the process's
Clock at start-up, disarmed (`procd` gives each POSIX process a `Timer`
quota row of one). Two sources on one Waiter is the kernel's own
multi-source wait, so the second job needs no executor and no new mechanism.

- `setitimer` arms the Timer from the main thread (`arm(after_ns:)`, or
  `arm(after_ns:interval_ns:)` for an `it_interval`, whose kernel re-arm is
  drift-free); a zero `it_value` disarms it. The parked signal thread needs
  no wake to learn a new deadline: the Timer is attached to its Waiter.
- A fire is `SIGALRM`, taken through the same disposition and blocked-set
  reads as a signal from the pipe: pending if blocked, the main thread woken
  if caught, the process ended with `0x100 | SIGALRM` if default. A fire count
  above one is one `SIGALRM`, as standard signals coalesce.
- `getitimer` is computed by the main thread from what it armed (the first
  expiry on the monotonic clock, and the interval) and the clock: the time to
  the next expiry, zero once a one-shot has passed, and the interval. Nothing
  is shared with the signal thread.
- `alarm` is musl's, over `setitimer`: `alarm(s)` answers the seconds left on
  the previous timer, rounded up, and `alarm(0)` disarms and answers the
  same.
- `ITIMER_VIRTUAL` and `ITIMER_PROF` answer `EINVAL`: the process's CPU time
  is not kept as a clock to drive them, and `EINVAL` is POSIX's answer to a
  `which` the system does not support, where `ENOSYS` would deny `setitimer`
  as a whole. `timer_create` and the rest of the POSIX timer calls answer
  `ENOSYS` in M6.
- A spawned child starts with no timer; an exec carries the time left
  (Section 3.6).

Nothing in the M6 configuration calls `alarm`, `setitimer` or `timer_create`:
in toybox 0.8.15 the callers are `login`, `getty`, `sulogin`, `netcat` and
`arping`, none of them configured, and `lib/portability.c`'s wrappers, which
only those reach; toysh calls none. They are served for programs beyond
toybox, and held by `posix_alarm`.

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
| `poll`/`ppoll` | one `Poll` call per fd that is not ready at once, each claim attached to a backend Waiter, then one wait, with the timeout as the wait word |
| interval timers | `alarm`, `setitimer` and `getitimer` for `ITIMER_REAL`, on the signal thread's Timer (Section 3.8) |
| `/proc` | none; toybox's self re-exec names `/bin/toybox` (Section 3.6) |

### 3.10 What the common operations cost

Traps are syscalls, counted the way `ProcessOp.Stats` counts them. A
server's loop is the one-trap shape: outlets attached consuming, so a wait
delivers the message and its obligation, and `ReplyWait` answers and waits
again in one trap. A server that forwards spends two traps more per request
(the post to the next server and the release of its claim), and every hop
adds a kernel message copy and a switch. Counts are design estimates; the
cases in Section 6.6 pin the client-side ones exactly.

**Per hop of a lookup:** 2 traps in the forwarding server, 1 message copy,
1 switch. **The answering server:** 3 traps for an `Open` (`PipeCreate`,
`Waiter.give`, `ReplyWait`), 1 for any other path op. **The client:** 1 trap
whatever the chain's length, because the answer comes straight back to its
claim.

| operation | chain | client traps | server traps | data copies |
|---|---|---|---|---|
| `open("/bin/ls")` (imagefs) | namespaced, imagefs | 1 (`Call`) | namespaced 2, imagefs 3 | path inline |
| `open("/tmp/x")` (tmpfs) | namespaced, tmpfs | 1 | namespaced 2, tmpfs 3 | path inline |
| `open("/dev/null")` | namespaced, devfs | 1 | namespaced 2, devfs 3 | path inline |
| `open("/dev/term/0")` or `/dev/console` | namespaced, devfs, ttyd | 1 | namespaced 2, devfs 2, ttyd 3 | path inline |
| `openat(dirfd, "name")` | the directory's server only | 1 | 3 | name inline |
| `stat("/tmp/x")` | namespaced, tmpfs | 1 | namespaced 2, tmpfs 1 | path inline |
| `read` of 4 KiB from a file, window attached | direct | 1 | 1 | 2 of 4 KiB (server to window, window to buffer) |
| first window op to a server, once per process | direct | +4 (allocate, map, mint, `Call`) | +4 (map, release, sender handle, attach it) | - |
| `write` of up to 120 bytes to the terminal | direct | 1 | ttyd 3 (`ReplyWait`, the driver's post, release) | inline |
| `close` of the last fd on a description | direct | 1 (release) | 1 (the peer-gone delivery) | - |
| `dup`, `dup2`, `fcntl(F_SETFD)` | none | 0 | 0 | - |
| `chdir`, `getcwd` | a `Stat` chain; none | 1; 0 | as `stat`; - | - |
| `pipe2` | piped | 1 | 5 | - |
| 4 KiB through a pipe, writer and reader | direct | 1 + 1 | piped 2 | 4 of 4 KiB |
| `posix_spawn` of toybox with 3 fds, image cached | open: namespaced, imagefs; then `SpawnBegin`, `SpawnFds`, `SpawnGo` to procd | about 11 (open, 4 mints, 3 calls, window use) | namespaced 2, imagefs 3 + 1 (`Image`), procd about 40 | argv and envp twice; the kernel copies the image's segments |
| the child's start-up, before `main` | none | about 28 (drain, map, stack, wait word, the signal thread, its Waiter and Timer) | - | - |
| `waitpid` | direct to procd | 1 | 1 at the death | - |
| `^C` to a foreground command | - | - | driver 1, ttyd 3, procd 2 per member, the child's signal thread 3 | - |

What the chain costs, and what it does not: a lookup costs 2 traps and a
switch per hop above the answering server, so `/bin/ls` costs 2 more than
revision 1's single server and `/dev/term/0` 4 more; every later op on the
file costs nothing extra, because the description is a direct connection.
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
execute bit first (finding 1). `ProcessCreate` only reads its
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
kernel stack, 1 on the big stack, one per window (imagefs, tmpfs, ttyd,
piped, procd: up to 5), and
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
| K4 | `PIPE_BODY_BYTES` 128 to 248 (a multiple of 8 below the length byte's 255), if the owner rules so (question 8) | a path rides one message across every hop of a chain, so the body bounds the longest path |

Not in M6, marked for the owner as the kernel calls POSIX will want later,
each with the reason it is deferred:

- **A thread divert op** for asynchronous signal handlers (Section 3.8).
- **Level-3 tables on demand** instead of a static pool (Section 4.2).
- **Sub-pools** (`Pool.split`, reserved) for a per-process memory budget
  (Section 4.3).
- **A ready order in Waiter delivery.** A wait scans its attachments in list
  order and delivers the first ready one, with interrupts masked. A server
  with hundreds of connections (tmpfs, `piped`) pays that scan per message,
  and an early busy connection is always served first. M6's scale is tens
  of connections; the cases measure it before anything changes.

**Not needed, contrary to first guesses:**

- **Process and System handles in messages** (§11): `procd` keeps every
  Process handle; clients name processes by pid.
- **A per-process stack length** (§11): the backend switches stacks.

**Paths and the message body (K4).** A lookup's path must ride one
message, because each hop forwards it on and only the client's own server
could read the client's window. With a 128-byte body a path is at most
about 112 bytes after the header, and the two of a `rename` about 54 each;
with K4, about 232 and 114. A longer path answers `ENAMETOOLONG` in M6.
The later form for any length is a path page: a small `Memory` the client
sends with the request, forwarded hop by hop beside the obligation and
mapped read-only by the server that reads it. Costing a map per long path,
it is not M6's.

## 6. Build

### 6.1 Where things go

| path | what |
|---|---|
| `posix/musl/` | the vendored musl, a Blade package (`musl`) |
| `posix/rt/` | `sosposix`, the backend: Saw core, Linux decoder, glue |
| `posix/toybox/` | the vendored toybox, a Blade package building the image |
| `posix/tests/` | C test programs for the backend's cases |
| `drivers/nsproto/` | the namespace protocol, every namespace server's wire |
| `drivers/nscore/` | the hosted library every namespace server is built on: mount table, forwarding, descriptions, windows |
| `drivers/svc-namespace/` | `namespaced` |
| `drivers/imagefs/`, `drivers/svc-imagefs/` | the archive's hosted tree and its server |
| `drivers/tmpfs/`, `drivers/svc-tmpfs/` | tmpfs's hosted tree and its server |
| `drivers/svc-devfs/` | devfs (its tree is small enough to live in the process) |
| `drivers/pipeserve/`, `drivers/svc-pipe/` | `piped`'s hosted core and its process |
| `drivers/procproto/`, `drivers/procserve/`, `drivers/svc-proc/` | `procd`'s protocol, hosted core and process |
| `drivers/ttycore/`, `drivers/svc-tty/` | `ttyd`'s line discipline and its process (`nsproto` is its protocol) |
| `tools/vendor/` | the re-import tool for musl and toybox |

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
  `unmapself.c`, `restore.c`, `posix_spawn.c`. `vfork.s` has no overlay file:
  the import leaves it out and keeps musl's generic `src/process/vfork.c`
  (Section 2.1). Each file says why it exists (it holds an instruction Saw
  has no spelling for, or it reads musl's internal structures). The backend
  they call is Saw.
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
-fno-strict-aliasing -nostdinc`, `-DTOYBOX_VERSION="0.8.15"`,
`-DTOYBOX_SELF="/bin/toybox"`, the include directories of `generated/`, `.`
and musl). The configuration is the probe's plus `stty` once a `linux/tty.h`
stand-in exists.

**The toybox patch.** toybox is built with `TOYBOX_FORCE_NOMMU`, so every
child it makes is `vfork()` and then child-side code; M6 has no `vfork`, so
the package carries one patch that computes that code's effect in the parent
and calls `posix_spawn`. Callbacks that ran in the child become data: file
actions, attributes, argv and envp. A draft was written and probe-built
against musl 1.2.6 for aarch64 (Appendix A): five files, about 170 lines
added and 90 removed, and the linked image has no `vfork` and no
`xvforkwrap`.

| file | change |
|---|---|
| `toys.h` | includes `<spawn.h>` |
| `lib/lib.h` | `xpopen_setup`'s callback becomes a spawn function; `xspawn` declared |
| `lib/xwrap.c` | `xpopen_setup` builds the file actions and spawns; new `xspawn`; `xwaitpid` of a negative pid |
| `toys/pending/sh.c` | `sh_spawn` in place of `sh_exec` as `run_command`'s callback; `subshell_spawn` in place of `subshell_callback`; `nommu_reentry`'s check |
| `toys/posix/xargs.c` | its direct `XVFORK()` becomes `xspawn` with file actions |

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
| `signify(SIGINT, 0)`, since `getpid() != TT.pid`: SIGINT ignored if interactive, default if not | a non-interactive shell sets `SETSIGDEF` with `SIGINT`; an interactive one adds nothing, so the child inherits the shell's ignored `SIGINT`, or default where a trap's handler was set (exec resets it). That last case is the one change of behaviour: upstream's child ignored `SIGINT` under a trap, and the patched child takes it by default, as bash's does |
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

Two other differences: a spawn that fails for want of resources reports as
an exec failure (126, or 127 in toysh), where `XVFORK` ended the program; and
toysh's subshell marker carries one pid where it carried two.

**The sites, against the M6 configuration.** Converted: `xpopen_setup` and
its callers (`find -exec` through `xrun`; `xvdaemon`, `xpopen` and
`xrunread` need no change), toysh's two callbacks, and `xargs`. Excluded,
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
name = "namespaced"
package = "sawos:drivers/svc-namespace"

[[process]]
name = "imagefs"
package = "sawos:drivers/svc-imagefs"

[[process]]
name = "tmpfs"
package = "sawos:drivers/svc-tmpfs"

[[process]]
name = "devfs"
package = "sawos:drivers/svc-devfs"

[[process]]
name = "piped"
package = "sawos:drivers/svc-pipe"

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
- **Namespace authority is the connection.** A process can name only what
  the namespace connection it holds reaches; in M6 every POSIX process holds
  a sibling of one `namespaced` inlet, so there is one namespace. Per-process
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
| `ns_*` | `namespaced` with test servers mounted: longest-prefix forwarding, prefix stripping, a chain of three, a lookup held until its mount arrives, `EXDEV` across mounts, a mounted server killed mid-chain (the client's call answers `PeerClosed`, later lookups `ENXIO`), a mount refused without a handle |
| `imagefs_*`, `tmpfs_*`, `devfs_*`, `pipe_*` | each server driven by a Saw client through `namespaced`: open, read, write, stat, readdir, `Lookup` on a directory and `EXDEV` at a covered name, rename and unlink while open, hard links, `Image` and its execute-bit refusal (finding 1), tmpfs's write generation (finding 2); pipes and end of file, `PIPE_BUF` |
| `procd_*`, `ttyd_*` | spawn of a Saw child from the archive, wait, kill, zombies, orphans, a parent killed between `SpawnBegin` and `SpawnGo` leaving no process, pid or handle behind (finding 4); typed lines, erase, `^C` reaching `procd`, `/dev/console` reached through devfs's alias |
| `posix_hello` | a C program through musl and the backend: `printf` (including `%Lf`), `exit(3)` read back by root |
| `posix_malloc` | `mallocng` over the chunk allocator: many sizes, frees, a chunk returned to the pool (the pool's `Available` before and after) |
| `posix_files` | `open`, `read`, `write`, `lseek`, `stat`, `getdents64`, `unlink` while open, `rename`, on `/tmp` and the archive |
| `posix_spawn_wait` | `posix_spawn`, `waitpid` statuses: exit codes, `_exit(258)` reporting exited 2 (finding 3), killed by signal, faulted; spawn through an `O_RDONLY` connection on a mode-644 tmpfs file is `EACCES` (finding 1); write, spawn, rewrite, restore the mtime, spawn again runs the new code (finding 2) |
| `posix_spawn_actions` | file actions applied in order: `addclose` (and of an fd not open, ignored), `adddup2` (onto itself clearing `FD_CLOEXEC`; `0` to `1` before a pipe to `0`, the swap `xpopen_setup` makes), `addopen` with `O_CREAT` in `/tmp` relative to an `addchdir_np`, close-on-exec fds not inherited, the parent's table unchanged after; attributes: `SETPGROUP` (a `kill` of the new group reaches the child alone), `SETSID`, `SETSIGMASK` (a signal sent before the child unblocks it is delivered at the unblock), `SETSIGDEF` (an ignored `SIGTERM` defaulted in the child; a caught one is default in any case) |
| `posix_spawn_fail` | `posix_spawn` answers `ENOENT`, `ENOEXEC` (a text file), `EBADF` (an `adddup2` from a closed fd) and leaves no child (`waitpid` answers `ECHILD`); `posix_spawnp` goes past an `EACCES` entry of `PATH` to a later one; `fork` and `vfork` answer `ENOSYS` |
| `posix_alarm` | a caught `SIGALRM`: `alarm(1)`, then `pause()` until the handler's flag is set, each `pause` answering `EINTR` once the handler has run, whether the signal came before the park or during it (the case waits on the handler, never on the clock); `alarm(1000)` then `alarm(0)` answers more than 0 and at most 1000, and `getitimer` then reads zero (a stall long enough to break the lower bound outlasts the harness's timeout first); `setitimer` with an interval: the handler's count reaches 2, waited on; `ITIMER_VIRTUAL` is `EINVAL`; default `SIGALRM` ends a child, which its parent reads as killed by `SIGALRM` |
| `posix_signals` | a caught `SIGUSR1` interrupting a blocked pipe read (`EINTR`, and `SA_RESTART`), default `SIGTERM`, `SIGKILL`, `SIGPIPE` |
| `posix_signal_storm` | the toggle-under-kill-storm case (finding 5): on arm64, and as a hosted test on two host threads with a racy mutant that must fail |
| `posix_ipc_costs` | the client's exact syscall counts for each row of Section 3.10's table, from `ProcessOp.Stats` before and after |
| `toybox_script` | `sh /etc/m6.sh`: the commands of the transcript below, non-interactive, output asserted line for line, plus the spawn patch's paths: `( ... )` and `$( ... )` (the re-exec of `/bin/toybox`, with a variable set before it read inside), a missing command (127), a script without `#!` run through `sh --`, a file without its execute bit run through `find -exec` (126), and `xargs` running a command with `/dev/null` as its stdin |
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
Revision 1's two file-server units (`fileproto` with `fsserve`, and `svc-fs`)
are now U4 and U6 to U10.

| # | unit | depends on | test plan | owner |
|---|---|---|---|---|
| U1 | **arm64 limits (K1, K2, K3, and K4 if ruled).** Window, bodies, grant rows, kernel region, board RAM, handle blocks, extents, the message body; root's physical base apart from `USER_IMAGE_BASE`; board.toml and the builder's numbers. | - | a case mapping and touching 48 MiB in a process; a destination over 2 MiB loads; a 200-entry handle table; the whole suite unchanged on every profile | Q5, Q8 |
| U2 | **musl package.** `tools/vendor` for musl, the subset, `generated/`, the overlay with `__sos_syscall` as a stub answering `-ENOSYS`, Blade package. | - | builds for aarch64; a C test (`strlen`, `qsort`, `snprintf` of integers, `strtol`) printing through a raw debug-print stub, on arm64 | Q1, Q15 |
| U3 | **binary128 helpers**, by SL request or vendored compiler-rt. | - | the helpers' own tests; `posix_hello`'s `%Lf` line | Q6 |
| U4 | **`nsproto` and `nscore`.** The wire; path splitting; the mount table and longest-prefix match; forwarding with the obligation; covered names and `Cover`; `EXDEV` across mounts; held lookups under an unmounted point; `ENXIO` after a mounted server's death; description connections and their attachments; windows keyed by sender; the server-side reply framing. Hosted, over a fake transport. | - | hosted tests for every op and refusal, a three-server chain, a death mid-chain; added to `HOSTED_TESTS` | Q2, Q3 |
| U5 | **The archive and mounts in `sosimage`.** `[archive]` (packages, hard links, directories, files), the newc writer, the row, the `blob` record; `[[mount]]` entries, their connections in the plan, the hosts' `mountconfig`, and their refusals. | U2 (a POSIX package to build) | builder tests (an archive's bytes, every refusal); a case where a Saw process given the blob lists it | Q9, Q10 |
| U6 | **`namespaced`** (`svc-namespace`) on `nscore`, hosting the plan's mounts. | U4, U5 | `ns_*` cases with small Saw test servers mounted, on the three gate profiles | Q4 |
| U7 | **imagefs**: the archive's tree on `nscore`, `Image` from a cache keyed by file, the execute-bit check (finding 1). | U5, U6 | `imagefs_*` cases through `namespaced`, on the three gate profiles; hosted tests of the newc index | - |
| U8 | **tmpfs**: files, directories, hard links, unlink while open, rename, the write generation and its `Image` cache (finding 2), the execute-bit check (finding 1). | U6 | hosted tests of the tree; `tmpfs_*` cases through `namespaced` | Q12 |
| U9 | **devfs**: `null`, `zero`, `urandom`, the `/term` mount point and the `console` and `tty` aliases. | U6 | `devfs_*` cases; an alias forwarding to a test server mounted at `/term` | Q7 |
| U10 | **`piped`**: pipes over the description ops; held reads and writes, `PIPE_BUF`, end of file and `EPIPE`. Hosted core and process. | U4 | hosted tests; `pipe_*` cases on the three gate profiles | - |
| U11 | **`procproto` and `procserve`.** Pids given at creation, the half-built spawn and its release (finding 4), tree, groups and sessions from the spawn's attributes, spawn state, wait matching, status words (finding 3's table), signal routing and coalescing; hosted, over a fake kernel. | - | hosted tests for every op, zombies, orphans, a spawn abandoned between `SpawnBegin` and `SpawnGo`, a failed spawn showing no pid, exec replacement | Q11 |
| U12 | **`procd`** (`svc-proc`) and the `process-create` right with `[image] spawner`. Opens through `namespaced`, `Image` from the file's server, destination sizing, gives, signal pipes, the RTC offset. | U1, U7, U8, U11 | `procd_*` cases: spawn a Saw child from the archive, wait, kill, zombie, a parent killed mid-request leaving nothing behind | Q4 |
| U13 | **`ttycore` and `ttyd`** (`svc-tty`), mounted on devfs, and the runner's `dialogue`. | U9, U12 | hosted tests of the line discipline over a fake UART; `ttyd_*` cases typing lines, erase, `^C`, `/dev/console` through the alias | Q7 |
| U14 | **The backend's base** (`sosposix`): `_start`, the spawn record, the stack switch, the auxiliary vector, TLS and the thread word, `__libc_start_main`, the decoder's skeleton, identity, time, `mmap` chunks, `exit` and its `0xff` mask (finding 3). | U1, U2, U3 | `posix_hello`, `posix_malloc` | Q13 |
| U15 | **The backend's files.** The fd table, the cwd string and lexical `..`, `nsproto` client, `Lookup` for plain names and the `EXDEV` retry, windows, every file and name syscall, `ioctl`, `poll`, pipes. | U7, U8, U9, U10, U13, U14 | `posix_files`; the file rows of `posix_ipc_costs` | - |
| U16 | **The backend's processes and signals.** The `posix_spawn` overlay and the core's spawn (the `PATH` search, the fd plan, every file action, the attributes, the request), `execve`, `wait4`, `kill`, the signal thread on its Waiter and its atomic state (finding 5), wakeable calls, handlers, and `alarm`/`setitimer` on the thread's Timer. | U12, U15 | `posix_spawn_wait`, `posix_spawn_actions`, `posix_spawn_fail`, `posix_signals`, `posix_signal_storm` with its mutant, `posix_alarm`; the rest of `posix_ipc_costs` | Q11 |
| U17 | **toybox and the M6 image.** `tools/vendor` for toybox with the spawn patch (applied with exact context, its refusal of a hunk that does not apply), the patch itself (`xpopen_setup`, toysh's two spawns, `xargs`; Section 6.4), the package with `TOYBOX_SELF`, the probe run again on the patched build, the image description, `/etc/m6.sh`, the transcript cases. | U5, U16 | `toybox_script` with the patch's paths, `toybox_shell`; the import tool's refusal of a changed hunk | Q14 |

U2, U3, U4 and U11 can start at once; U1 and U5 soon after. Once U6 lands,
U7 to U10 are four independent units. The protocol and server cores (U4,
U10's and U11's cores, U13's line discipline) are hosted and need no board.

## 8. Questions for the owner

Each with the recommendation. Revision 1's questions 3 (one file server) and
4 (pipes in the file server) are settled by the owner's namespace
architecture and are gone; questions 3, 4, 7, 8 and 16 are new or rewritten
for it. Revision 3 rewrites questions 1, 11 and 14 for the owner's rulings
(no `vfork`; the signal thread with interval timers), and adds none.

1. **The musl boundary.** Implement below musl's syscall layer (five of the
   six assembly and header files replaced, `vfork.s` dropped for musl's
   generic `vfork.c`, which answers `ENOSYS`, and `posix_spawn.c` replaced
   by one request to `procd`), with the backend split into a typed Saw core
   and a Linux decoder only musl uses. *Recommend yes* (Section 2).
2. **One kernel connection per open file description**, rather than ids
   inside one connection per client, accepting one Pipe slab slot and one
   server attachment per open description. *Recommend yes* (Section 3.2).
3. **The namespace's working rules**, the lead's proposals, all adopted:
   lookups forward the client's reply obligation so the last server answers
   directly, and only lookups walk the chain; no server resolves above its
   own root, the backend keeps the cwd as a string and resolves `..`
   lexically, which is sound because M6 has no symbolic links (command names
   are hard links, `symlink` answers `EPERM`); `openat` with a plain name
   goes straight to the directory's server, which answers `EXDEV` at a
   covered name and the backend retries through `namespaced`; a mount covers
   an existing directory; `rename` and `link` across mounts answer `EXDEV`;
   a server dying mid-chain gives the client `EIO`, and a mount whose server
   died answers `ENXIO`; one global namespace in M6, per-process namespaces
   later by which connection a process holds. *Recommend yes* (Section 3.3).
   The one addition the design needed is `Cover`: a host that mounts over
   another server's directory tells that server, so its plain-name lookups
   know where its tree is covered.
4. **The two grants of authority.** Root delegates `ProcessCreate` to
   `procd` (the builder's `process-create` right, given only to the image's
   `[image] spawner`), and mount handles are made only by the boot plan, from
   the image's `[[mount]]` entries, each bound to one point. *Recommend yes*
   (Section 6.5).
5. **arm64 memory: raise the static limits** (64 MiB window, 64 bodies, 64
   rows, 32 MiB kernel region, 512 MiB RAM) rather than build level-3 tables
   on demand. *Recommend the static raise for M6*, and on-demand tables as
   the first "dynamic object counts" step after it (Section 4.2).
6. **binary128 soft-float helpers**: an SL request for Saw ones in
   `std/builtins`, or a vendored compiler-rt subset. *Recommend the SL
   request*, compiler-rt only if it cannot land in time (Section 6.3).
7. **Where ttyd is mounted.** The owner's example puts it at `/tty` on
   devfs (`/dev/tty/0`), but POSIX's `/dev/tty` is a file, the controlling
   terminal, which `getpass` and toybox's `xvdaemon` open. *Recommend
   mounting ttyd at `/term` (`/dev/term/0`)* and keeping `/dev/tty` and
   `/dev/console` as devfs aliases that forward to ttyd's `/0`. With `/tty`,
   only the two aliases change (Section 3.7).
8. **The longest path.** A lookup's path rides one message across every hop,
   so a 128-byte body allows paths of about 112 bytes (and two of about 54
   for `rename`); longer ones answer `ENAMETOOLONG`. *Recommend raising
   `PIPE_BODY_BYTES` to 248* (K4: about 232 bytes, and 114 for `rename`; the
   cost is about 2 KiB more staging per connection), with a path page for any
   length later (Section 5).
9. **The archive holds sosimg images, not ELF**, and `procd` reads the
   sosimg header to size a destination. *Recommend yes*; an ELF-to-sosimg
   converter in `procd` can come when a binary arrives from outside the
   build (Section 4.1).
10. **The archive format is `cpio` newc, with hard links and no symbolic
    links.** *Recommend yes* (Section 6.4).
11. **Signals**: a floor-only signal thread per process reading atomic
    signal state, default actions at once, caught handlers at syscall
    boundaries with `EINTR` through wakeable parks; `alarm` and
    `setitimer(ITIMER_REAL)` on the same thread, through a Timer beside the
    signal pipe on its Waiter, with `ITIMER_VIRTUAL` and `ITIMER_PROF`
    `EINVAL`; asynchronous handlers deferred until a thread divert op is
    designed. *Recommend yes for M6*, and record the divert op as the later
    kernel call (Section 3.8). A note, not a question: with two jobs the
    thread still makes one kernel wait on one Waiter, so it needs no
    executor; running it as an executor with one task per job is the option
    to revisit if it gains more.
12. **Single user**: every process uid 0; modes stored, enforced only for
    execute and the read-only archive. *Recommend yes* (Section 3.3).
13. **Memory policy**: one shared user pool for every POSIX process, no
    per-process byte budget until sub-pools exist. *Recommend accepting it
    for M6* (Section 4.3).
14. **toysh is the shell.** It lives in toybox's `pending` and has no job
    control in 0.8.15. *Recommend accepting it*, with job control
    (`setpgid`, `tcsetpgrp`, `SIGTSTP`) out of M6 (Section 3.7). The owner
    has ruled that toybox is built for no-MMU and carries the spawn patch
    (Section 6.4); the patch's one change of behaviour, an interactive
    shell's child taking `SIGINT` by default under an `INT` trap, follows
    bash.
15. **Tree layout and tools**: `posix/musl`, `posix/rt`, `posix/toybox`,
    servers in `drivers/`, and the re-import tool in Saw with fetching by
    hand and the Saw gaps (SHA-256, gzip, tar) filed as SL items.
    *Recommend yes* (Sections 6.1, 6.2).
16. **Pipes in a service of their own, `piped`**, not in tmpfs: pipes are
    the hottest data path in a pipeline and should not queue behind file
    I/O, their connections are charged to their own server's row, and named
    FIFOs later are tmpfs nodes forwarded to `piped`. *Recommend `piped`*
    (Section 3.5).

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
  and musl share a register. U14's first test is a lock taken before and
  after `main`.
- **The toybox patch is ours to carry.** toysh is in `pending` and changes
  upstream, often in exactly `sh_exec` and the subshell code the patch
  touches; each re-import reapplies it with exact context, and a hunk that
  no longer applies stops the import rather than drifting. The patch's
  mapping tables (Section 6.4) are what a re-port checks against.
- **Waiter scan order** (Section 5) under tmpfs's and `piped`'s connection
  counts; `posix_ipc_costs` and a many-files case measure it.
- **Lookups held for a mount** (Section 3.3) must stay bounded: a host holds
  them in its ring until the mount arrives, and the case that kills a
  mounter before it mounts holds that they are then answered `ENXIO`.
- **The chain's depth.** Each hop is a switch at the same band; `ns_*`
  measures a three-server chain and `posix_ipc_costs` pins the client's one
  trap, so a later deeper namespace has its numbers.
- **Gate time.** musl is about 1,500 C files; Blade compiles them once per
  build directory and in parallel. The gate's fresh checkout pays it every
  run.
- **toysh is unfinished code** (`pending`). Its no-MMU subshell path
  (re-executing itself, here through `posix_spawn` of `/bin/toybox`, and
  piping its state on fd 254) is the least-used path in toybox and the one
  M6 leans on for `( ... )` and `$( ... )`.

