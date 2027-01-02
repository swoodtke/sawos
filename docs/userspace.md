# The userspace

The kernel knows processes, memory, interrupts and pipes. Files, terminals,
networks, and POSIX's processes and signals are what processes serve to one
another. This guide says which processes an image is made of, what each one
serves, and how a POSIX program reaches them. `spec.md` specifies the kernel and
`docs/formats.md` the description files. Each protocol is specified in its
package, starting from the header of `src/lib.saw`, which this guide points at.

## How an image starts

An image is a kernel, a root process and the processes its description lists
(`tests/images/`, or a product's `images/`). The image builder,
`tools/sosimage`, builds each package, places it, and writes the plan root
follows.

The kernel starts one process by itself, root. The stock root (`root/`) creates
every process of the image, gives each one the handles its `process.toml`
declares (and, in an image with a console, gives each of the others a client end
of it, below), starts them all, and then supervises: it reports a process that
ends, and stops the machine when one marked `on-exit = "shutdown"` does or when
none is left. It serves nothing. Nothing restarts a server, so in an image that
runs POSIX programs every server is marked, and one that ends while they run
stops the machine with a status that is not success (`on-exit` in
`docs/formats.md`).

What a process can do is decided by the handles it holds, and it starts with:

- a **System** handle, cut down to the rights its declaration names;
- the **serving end** of each connection it serves, and the **client end** of
  each it uses;
- the **device windows** and **interrupt lines** a driver drives;
- **pools** of memory, and for a file server the image's archive.

An image's description decides which client is connected to which server
(`clients = { uart = "console.uart" }`). A process that holds no client end of a
connection cannot ask the server behind it for anything.

A server's work is one loop. It takes a request with the obligation to answer
it, and answers now or keeps the obligation until it can. A read of an empty
pipe and a wait for a child are both an obligation somebody is holding. Data too
large for a message is not copied through one: the client lends the server a
range of its memory for the length of the request (`spec.md` §2.1, areas), or
the two share a ring.

## The servers

Most servers are in two halves. The `svc-` package is the process: its handles,
its Waiter, its loop. The other half is its decisions, a library with no kernel
in it, whose tests run on the host. To learn what a server does, read the
library; to learn what it is given and why, read its `process.toml`.

| process | package | serves | protocol | decisions in |
|---|---|---|---|---|
| `namespaced` | `drivers/svc-namespace` | the root of the namespace: it passes each path to the server mounted there | `nsproto` | `nscore` |
| imagefs | `drivers/svc-imagefs` | the image's archive, read-only | `nsproto` | `nscore`, `imagefs` |
| tmpfs | `drivers/svc-tmpfs` | files kept in memory | `nsproto` | `nscore`, `tmpfs` |
| devfs | `drivers/svc-devfs` | `null`, `zero`, `urandom`, and the names `console` and `tty` | `nsproto` | `nscore`, and its own `src/tree.saw` |
| `ttyd` | `drivers/svc-tty` | the terminal, over a UART driver | `nsproto` | `nscore`, `ttycore` |
| `piped` | `drivers/svc-pipe` | POSIX pipes | `nsproto` | `pipeserve` |
| `procd` | `drivers/svc-proc` | processes: spawn, exec, wait, signals, groups, sessions | `procproto` | `procserve` |
| UART driver | `drivers/svc-uart-pl011`, `-ns16550`, `-esp32s3` | a UART's bytes, both ways | `uartproto` | `uartcore` |
| `svc-console` | `drivers/svc-console` | output through the kernel's console, for a board or image with no UART driver | `uartproto` | `consolecore` |
| network driver | `drivers/svc-virtio-net`, `svc-openeth`, `svc-radio-esp32s3` | Ethernet frames, in a shared ring | `netdevproto` | `virtio`, `openeth`, `netdevserve` |
| network server | `drivers/svc-net` | TCP and UDP sockets, and name lookups by DNS, in a ring; TCP and UDP sockets as files under `/net` | `sockproto`, `nsproto` | `netserve`, `netstack`, `netfs`, `sockserve`, `nscore` |

The libraries and protocol packages are all under `drivers/`. The names in the
first column are the usual ones; an image names its processes itself.

### Files and names

The namespace is a tree of servers. `namespaced` has no files: it holds the
image's mount table, and its clients hold the client end of a connection to it:
one the image makes, or for a process that `procd` started, one of its own. The
image says what is mounted where, and the usual layout is:

| path | server |
|---|---|
| `/` | imagefs |
| `/tmp` | tmpfs |
| `/dev` | devfs |
| `/dev/term` | `ttyd`, mounted into devfs |

An open goes to `namespaced` as a request carrying the path. `namespaced` finds
the longest mount point that begins the path and forwards the request, with its
obligation, to the server mounted there; devfs does the same for what is mounted
into it. The server that has the file answers the client directly, and its
answer carries the client end of a new connection: the open file. From then on
every read and write goes to that server, and `namespaced` is not involved.
The file is closed when the last handle on that end is let go.

A mounted server joins the namespace itself. Root gives it a mount handle, the
client end of a connection its host serves, and it sends `Mount` with the client
end of its own service. A path under a mount whose server has not arrived yet
waits; one whose server is gone answers `ENXIO`. Everybody's requests for a mount
go to its server over that one connection, and one that finds no room in it
waits at `namespaced`, in the order it came, and goes on when there is some.

What each file server holds:

- **imagefs** has the archive, a read-only region of memory the builder filled
  with the description's `[archive]` entries, and a pool. An executable is
  answered as a `Memory` holding its image, which is what a process is made
  from. A file, a directory and a link are dated what the archive says: the
  `time` of its entry, else the archive's `time` (`docs/formats.md`), else 0
  (1970 in a listing, as an image that states none has always been). It is the
  modification, change and access time alike, with 0 nanoseconds. The root has
  no entry: it is dated the newest time of the names in it.
- **tmpfs** has a pool for the same purpose, one for its files, and a clock for
  its timestamps. The length of the files' pool is what `/tmp` holds: a file or
  directory for each 16 KiB, two names for each of those, and the bytes in what
  the tables of both leave. `statfs` counts the pool whole.

  Its timestamps are wall-clock time by the offset `procd` holds, the one
  every program's `CLOCK_REALTIME` is the monotonic clock plus. An image that
  binds tmpfs's optional `proc` client to `procd` has tmpfs ask for it once,
  before it mounts, so no change is stamped before the offset is known: the
  namespace server holds any lookup under `/tmp` until the mount. `procd`
  answers once it has launched its first programs, which open their own path,
  `/` and the console. `procd` refuses a first program whose path is `/tmp` or
  under it (`/tmp is empty at the start`), which would wait for the mount while
  the mount waited for the answer; a tmpfs mounted elsewhere than `/tmp` is not
  covered, and a first program under its mount would stand still.
  A first program starts with the working directory `/`, a creation mask of
  022 (`FIRST_UMASK` in `procd`: what Linux gives its first process, so a file
  made with 0666 is 0644), no signal ignored or blocked, and its descriptors 0,
  1 and 2 on the console or the terminal the image gives it. What it starts has
  its mask, as it has its signals' state, since a spawn carries the parent's. A
  Saw program takes the mask from its spawn record as a C program does.
  An image that leaves `proc` unbound, or a board with no RTC, times a file
  from the boot (1970 in a listing), as does an answer that is an error.
  A time a program sets itself (`utimensat`, `touch -d`) is kept as it is
  given.
- **devfs** has the right to draw random numbers, for `urandom`. `console` and
  `tty` are names for the first terminal, which it forwards to `ttyd`.

  Its names (`null`, `zero`, `urandom`, the directory `term` and `/dev`
  itself) are dated its own start, as Linux dates a device from the boot, by
  the same offset tmpfs's times are: the clock's reading at its start plus the
  offset `procd` holds, as the modification, change and access time with 0
  nanoseconds. An image that binds devfs's optional `proc` client to `procd`
  has devfs post `ClockOffset` once its mount is made, and the answer is one
  more delivery of its loop. It does not wait for it, since `procd` answers
  after it has launched its first programs, each of which opens the console
  through devfs: the names are dated 0 until the answer lands, and stay 0 when
  the image binds no `proc` and when the answer is an error. A board with
  no RTC has offset 0, and its names count from the boot, as tmpfs's times do.
  A program that stats a device before then sees 1970. `console` and `tty` are `ttyd`'s to answer (they are `/dev/term/0`),
  and `ttyd` dates `/dev/term/0` 0 still.

**What one process may have of a server.** An open file takes a place in its
server's table of descriptions, and a request the server cannot answer yet (a
read of the terminal with no line typed, a write behind another's transfer)
one in its table of held requests. Half of each table is kept for processes
that have nothing in it, and of the other half a process may take a place while
it holds fewer than are left, so one process alone stops at a quarter. An open
past that is `EMFILE`, a held request `ENOMEM`, and an open when the whole table
is taken `ENFILE`. The pipes `piped` holds are shared out in the same way. The
rule is `drivers/nscore/src/share.saw`.

**A request that is not held.** A `Read` or `Write` that carries `FLAG_NOWAIT`
(`nsproto`) is answered at once and takes no place in a table of held requests:
with its bytes or its count, with the end of the file, with `EPIPE`, or with
`EAGAIN` where the same request would have waited, and the request that follows,
without the flag, waits as it always did. It is the request's own, where
`O_NONBLOCK` is the description's, which another process may share; a request is
not held when either says so. A pipe takes what fits of a flagged write and
answers `EAGAIN` only when it took nothing, and a write of up to `PIPE_BUF` goes
in whole or is `EAGAIN`. A terminal answers a flagged read with a line or an end
of file, or without canonical mode with the bytes there are, fewer than `VMIN`
or not; with no bytes at all when `VMIN` and `VTIME` are 0; and with `EAGAIN`
when there is nothing it could have. So a poll that says there is something to
read is followed by a read that has it, unless another process has taken it in
between. A regular file whose lock another's transfer holds answers a flagged
read or write `EAGAIN`; the devices and a directory answer as without the flag.
A `Lock` carries it as `LOCK_NB`. A request with the flag on any other op, or
on a piece of a transfer, is `EINVAL`.

**File locks.** `flock` is a `Lock` request on an open file description: shared,
exclusive or let go, by Linux's numbers. The lock is the description's and
covers the whole file, so every descriptor of the description (`dup`, one a
child inherited) holds it together, a second request of the kind held changes
nothing, and the lock ends with the description's last holder, whether the
holders close it or are killed. It is advisory: it stops another description's
`Lock` and no read, write, truncate or transfer, which keep their own readers-
writer lock of the file (above) and neither wait for it nor hold it off. The
file servers on `nscore` serve it on every kind of file they keep: `tmpfs` and
the archive's `imagefs`, whose files any number of descriptions lock shared,
`devfs`'s nodes and `ttyd`'s terminals, a directory included, by the file's
number, so hard links and a file unlinked while open are the one lock. The pipe
service has none: a pipe's end answers `Lock` `ENOSYS`, so `flock` of a pipe is
`ENOSYS`, which Linux's is not.

A request that must wait is held with its claim, in the held table beside the
reads, each in the place its client's share allows (`ENOMEM` past it, and the
lock untouched), and is granted in the order the requests came: one that
arrives is granted at once only when nothing waits for its file before it and no
other description holds the lock against it, so a stream of shared requests
cannot hold an exclusive one off (Linux grants a shared request past a waiting
exclusive one; this does not). When a lock is let go the head of the queue is
granted, and each request after it that can be, so shared requests that wait
together are granted together. A request whose claim is dropped (a signal ends
the call, a task is cancelled, the client is killed) leaves the queue and is
granted nothing, and a grant whose answer does not land (the claim was dropped
as it was answered) is taken back, so no lock is held for a request nobody can
let go of. A description that asks for the other kind of lock lets the one it
holds go first, as Linux does, and holds nothing while it waits or when the
request is refused. So two descriptions that hold a shared lock and both ask
for an exclusive one do not wait on each other: the one that asked first is
granted when the other's request has let its shared lock go, and the other waits
behind it; no table of the server can fill by it, since a waiter takes one place
of its client's share and a holder none. `fcntl`'s record locks (`F_SETLK`,
`F_SETLKW`, `F_GETLK`, and the open file description locks beside them) are
`EINVAL`: there are none.

**Which file is which.** A stat of a file (`NsStat`) has the number of the
server that answers, `dev`, and the file's number in that server, `ino`: two
names are one file when both are the same. Each server counts its files from its
own start, so `ino` alone says nothing between two servers. The server's number
is its process's pid in the kernel, which is never 0 and never used again; the
server's core puts it in every record, and no tree has to. All pipes are files
of the pipe service. `rdev` is a device's own number, major and minor as Linux
has them for the devices it has too.

**A connection for each process.** A connection holds a few requests at once
(`PIPE_INFLIGHT`), and each has its slot until its client has collected the
answer. So a program that collects none fills a connection, and nobody can ask
anything over it. `procd` therefore makes each process a connection of its own to
`namespaced` and to `piped`, and hands the serving ends over with a `Serve`
(`nsproto`) on the connection the image gave it; what a process does to its own
stops no other. A process's connection takes no `Serve`, so it cannot be used to
make more. A server that has no place for one more refuses it, and the spawn is
`EAGAIN`.

The tables are as long as the server's quota rows in the image make them:
`pipes` for descriptions, and `attachments` for those and the held requests
(`drivers/nsport/src/rows.saw`). A longer table needs a longer `handles` row and
a larger `arena` too, and a server whose rows are too short to serve with says
which one at its start and ends. A pipe is two of `piped`'s `pipes` row, and its
bytes are in the pool `rings`, which has 64 KiB for each; a pool too short is
named in the same way.

#### Symbolic links

imagefs and tmpfs have symbolic links; devfs, `/net` and `ttyd` have none and
refuse to make one as they refuse a file. A link is a file of its own kind
whose bytes are its text, 1 to 4096 of them, any bytes but read by nothing
that holds them: the archive's `symlink = "TEXT"` entry (`docs/formats.md`) is
one, and a client of tmpfs makes one with `Symlink`. In tmpfs a link takes an
inode, a name and the block its text is in, and gives them back with the
name; `statfs` counts them with the rest.

No server follows a link. A path that comes to one in the middle, or as the
last name of a call that goes on to what the name is, is answered with the
link's words (`nsproto`, "Symbolic links"): its text, or its length when the
text is too long to ride the answer, and how much of the client's path is
left after the link's name, counted from the path's end whichever servers
forwarded it. The client makes the new path from the text (a relative text is
from the directory the link is in) and asks again from the top, through
`namespaced` as ever, so a link may lead into another server's tree, down into
a mount or up out of one. The calls that are about the name itself do not
follow it: `lstat`, `unlink`, `rename`, `link`, `readlink`, `symlink`, an
`mkdir` of the name and an exclusive create. A client that does not know the
answer takes it for `ELOOP`, which is the error a path with too many links in it
has: no file, no wait, no end of the program.

### The terminal and the console

A UART driver is given its device's window and interrupt line, and knows bytes
only. `ttyd` is its client, and knows lines: it echoes, edits, turns `^C` into a
signal, and serves the result as a file. It asks `procd` to signal the
terminal's foreground group, which is group 1 until a program sets another. A
program that leads a session of its own is in another group, and `^C` does not
reach it.

A program that wants a raw mode opens the terminal once more (`/dev/term/0`),
for itself, and asks `TCSETSHELD` on that description: `TCSETS` for as long as
the description lives. When its last holder is gone, by `exit`, a signal or a
fault, `ttyd` sets the settings from before the first such request, as an
ordinary `TCSETS` sets them. A second description that asks meanwhile is
refused with `EBUSY`; an ordinary `TCSETS` by anybody is taken at once, and is
replaced when the holder's description ends; the holder asking again replaces
its mode and the settings to come back stay those from before its first. A
description opened close-on-exec ends at an exec as any other does. `TIOCGNAME`
answers the terminal's name in `ttyd`'s tree (`0`), 16 bytes, and musl's
`ttyname` puts `/dev/term/` in front of it, since there is no `/proc/self/fd`
to read it from.

An image may also name one `uartproto` server as its console, with
`[image] console`. Every other process of the image is then given a client end
of it, and the output of `print` in a Saw program written with `main` goes
there. One driver can serve both: in `tests/images/posix_tty_arm64.toml` the
PL011 driver is the image's console and `ttyd`'s UART.

### Processes

`procd` turns kernel processes into POSIX ones. It keeps the process tree: pids,
parents, groups, sessions, zombies and who is waiting for whom. The image names
it as its spawner (`[image] spawner`), which makes it the one process of the
image that root gives the right to create processes. It also holds the pool that
its children's memory comes from, and a client end of `piped` and of
`namespaced`, through which it hands each child's own connection to them over.

A process may make no kernel connection for itself, unless the image's build
input `childpipes` says how many: the kernel has a fixed number, and the servers
take theirs from them too.

Its build input `launches` names the programs it starts by itself, in order,
and none waits for another. Each entry says whether it has the terminal and
what its end does.

- **The descriptors.** The entry that has the terminal gets `/dev/console` as
  fds 0, 1 and 2, one description, when the image has one, and leads the
  terminal's foreground group; at most one entry has it. The others get
  `/dev/null` as fd 0 and the console, opened for writing, as fds 1 and 2.
- **`report`**: the console says `NAME (PID): exited with 3` or `NAME (PID):
  ended by signal 9` and everything goes on. **`shutdown`**: `procd` ends with the program's status
  word and says nothing of its own, so the machine ends with it when root's
  `on-exit` for `procd` is `shutdown`. **`restart`**: the console says so, and
  the program is launched again after a pause that is one second the first
  time and doubles for each end that follows a run shorter than a minute, up to
  32 seconds; a run of a minute or more starts it over. Nothing waits for the
  pause (it runs on a Timer of `procd`'s loop), and the new launch gives the
  program what it had at the start, the terminal included, with a new pid.
  A program that cannot be launched (it does not open, its spawn is refused)
  is that entry's end, with status 1, and the console says why: `report` goes
  on with the next entry, `restart` tries again after the pause, and `shutdown`
  ends `procd`. What stops `procd` is a failure of its own: its clock, its
  Timer, its Events.
- **The line of an end** reads `NAME (PID): exited with 3` or `NAME (PID): ended
  by signal 9`, with `; launched again in 4 s` for a restart.
- **At rest.** `procd` ends with status 0 when every entry has been started,
  none is running or waiting to restart, and no process is left. Until then it
  goes on, and an image whose programs all say `report` ends when the last
  process has.

No program's end is `procd`'s own, so `procd` is the init in what it does and
not in what it is: it has no pid, and it holds every process that has no
parent.

- **pid 1** is the first program launched at boot, so the first entry; the
  numbers after it are given as they are made, and a restart has a new one.
  It is the init only when its entry says `shutdown`, the program the image is
  there for (a shell, a test runner). The init keeps what Linux's does: a
  process whose parent ends is its own, and is sent `SIGCHLD` for it as before;
  a signal it has no handler for does nothing to it, `kill(1)` included,
  whoever sends it, and `SIGKILL` ends it; `kill(-1)` spares it. Any other
  first program, a daemon that reports or restarts, is a process like the
  others, with none of this.
- **The parents and the orphans.** A launched program has no parent, and
  `getppid` says 0, as pid 1's always has. It leads a session and a group of
  its own, its pid: it is no child of the first, and its end leaves no zombie
  for anyone to wait for. A process whose parent ends is `procd`'s unless the
  init is there to take it: it has no parent, its end leaves no zombie and
  nobody is told, and `getppid` says 1 of it either way, as on Linux and macOS,
  where init and launchd are 1. When the init is not pid 1 the number is nobody's
  and `kill(1)` is whatever that process does with it.
- **The foreground group.** The terminal's first foreground group is the
  group of the first program launched at boot, 1. An entry with the terminal
  that is not the first, and a restart, are given the terminal's foreground
  as soon as they have their pid, which is a moment after they start, since
  the pid is known when the spawn is done; the spawn's own flag for the
  foreground closes that window (job control).

A child has 12 threads and 56 mappings to its name (`QUOTA_THREADS` and
`QUOTA_MAPPINGS` in `procd`), and `procd` itself has 12 threads: the kernel ends
a launcher that sets a row above its own, mappings apart. The 56 are 12 threads'
stacks with their guards and what a program has of its own. The program's own
threads are `main` and 7 of its own, and the rest are for the workers of
offloaded calls, 4 at most. A row costs nothing until a thread uses a place:
the kernel's thread and its saved context, and a stack of 512 KiB from the
process's pool with its guard, are made at the thread's first use.

A program that is no POSIX one asks for more than a POSIX program is served,
and one that does not ask is served as before:

- `Default` hands `procd` the signals whose default action ends a process: it
  ends the process by that signal and posts none of them, so a program that
  computes is ended at `^C` without a thread to read its signal pipe. A signal
  whose default is to be dropped (`SIGCHLD`, `SIGURG`, `SIGWINCH`, the stops)
  is dropped, and pid 1 is never ended by it. The request replaces the set
  before it, and so the signals a full pipe had kept are judged by the new one;
  a spawned child starts with none and an exec ends it. It carries the place of
  the main stack's guard as well, so that `procd` can say a stack overflowed:
  `NAME (PID): stack overflow on the main thread (N KiB)` on the console, when
  the program is ended by a data abort at an address of the guard, and no
  other. The same line form says a panic the kernel held back while a driver
  had the console: `NAME (PID): panicked: TEXT`. `NAME` is the program's first
  argument, cut at 32 bytes.
- `Wait` with `WNOWAIT` answers as it does without, and leaves the child a
  zombie: its pid, its place and its group stay until a wait reaps it.
- `GroupRuns` says whether a process that has not ended is in a group. The ended
  that are not waited for are not, though a group of nothing else can still be
  joined by `SetPgid` or a spawn until the last of them is waited for.

It holds a fixed number of processes (`PROCS_MAX` in `procproto`), and a spawn
it has no room for is `EAGAIN`. One program cannot take them all: a parent may
have another child while it has fewer running than there are places left, and the
last few places are for the children of pid 1, so a shell at the prompt can
still start a command. A child that has ended and is not yet waited for is no
longer one of them. It is kept in a table of its own (`ZOMBIES_MAX`), shared out
by the rule that shares a file server's tables.

### The network

The driver owns the device and moves frames through a ring it shares with
`svc-net`. `svc-net` runs the TCP/IP stack, gets the interface an address by
DHCP unless its build input `netconfig` sets one, and serves sockets to
applications, whose data crosses in a ring each application shares with it.
`svc-virtio-net` drives QEMU's network card on the `virt` boards, `svc-openeth`
the one in the ESP32-S3's emulator, and `svc-radio-esp32s3` the ESP32-S3's Wi-Fi
(its README says which build inputs make it serve). The radio serves a second
protocol, `wlanproto`, through which a network manager chooses the network to
join.

The clients of `svc-net` are native programs. The POSIX backend has no sockets:
`socket` answers `EAFNOSUPPORT`.

`svc-net` also serves a tree, `/net`, to an image that mounts it (a `[[mount]]`,
which `svc-net`'s `mount` record takes) or binds a client to its `net`
connection. `tcp` opens a TCP socket, which is a file whose connection takes
`Bind`, `Listen`, `Accept`, `Connect`, `Shutdown`, `SockName`, `SockOpt`,
`Read`, `Write` and `Poll`; an `Accept` brings the new socket.

`udp` opens a UDP socket, whose connection takes `Bind`, `Connect` (which names
the peer it sends to and hears from, and waits for nothing), `Send` (to the
address it names, or the peer), `Write`, `Recv` (the sender's address, and how
long the datagram was when it is cut to the buffer), `Read`, `Shutdown`,
`SockName`, `SockOpt` and `Poll`. A datagram is one datagram: a send is refused
`EMSGSIZE` past 1,472 bytes, `EDESTADDRREQ` with no peer, `ENETUNREACH` with no
way to the address (no address of the interface, or one off the subnet with no
gateway); a datagram sent to 127.0.0.0/8 or to the interface's own address is
handed to the socket bound there without reaching the wire.

The server keeps the datagrams that have come for its sockets in one pool
(`UDP_DATAGRAMS` of `svc-net`, at most half of it for one socket, and for a
client at most what one socket may keep, and more only while half the pool is
free for clients that hold nothing): one that comes to a full pool or share is
lost, as on a wire. Each client is promised one socket's share, so with
`svc-net`'s 8 and 4 the promise holds for two clients at once; a pool of the
share times the ports the stack leaves for sockets holds it for every client the
stack's ports allow. A datagram from a socket bound to a loopback address comes
from that address.

`status` is a text of the interface (up or down, its address, mask, gateway,
name server, MAC address and MTU) and of each socket, one to a line (a datagram
socket says `udp` or `udp-connected` and how many datagrams it has queued), and
`resolv.conf` names the name server in use. Both are made when they are opened
and read-only. A client may own 32 sockets of both kinds together. The tree is
served before the interface has an address: a listener listens, a connect is
`ENETUNREACH`, and datagrams between sockets of the server go on; when a lease
is lost the connections made from its address end with `ENETDOWN` and the
listeners and datagram sockets stay.

A socket bound to the interface's address does not connect to 127.0.0.1 here,
nor one bound to 127.0.0.1 to an address on the wire (`EINVAL` both ways); macOS
lets both. A socket bound to every address does either. The
stack's table of UDP ports is everybody's: a client may take a quarter of what
the server leaves for sockets (`UDP_RESERVED` of `sockserve` are kept for the
server's own users), and the rest by the share rule of the TCP table.

An image that neither mounts `svc-net` nor binds its `net` connection has no
`/net`, and `svc-net` serves `sockproto` alone.

### Other drivers

`svc-gpio-esp32s3` (`gpioproto`) and `svc-pwm-esp32s3` (`pwmproto`) serve the
ESP32-S3's pins and servo outputs. Their declarations name no other server.

## How a POSIX program reaches them

A POSIX program is a C program linked with musl (`posix/musl`) and the POSIX
backend. The backend is two packages: `posix/rt` (`sosposix`), which decides
what each call does, and `posix/port` (`posixport`), which makes the calls into
the kernel. There is no system call for `open` or `fork` to trap into: the
backend runs in the program's own process, and turns each call it cannot answer
itself into a message to a server.

**It starts from a spawn record.** `procd` creates the process and gives it:

- a System handle with the few rights a program needs;
- the spawn record, which holds its arguments, environment, pid, umask, working
  directory and signal state;
- a handle on the pool its memory comes from;
- the client end of a connection of its own to `namespaced`, to `piped` and to
  `procd`;
- the serving end of its signal pipe, on which `procd` posts its signals;
- a client end of the open file behind each fd.

The backend's `_start` reads the record, makes the program's stack, builds the
fd table and calls musl's start-up, which calls `main`.
`drivers/procproto/src/record.saw` is the record's layout and the tag of each
handle.

**A system call is a function call.** Where musl would trap into Linux it calls
`__sos_syscall` (`posix/rt/src/linux/decode.saw`), with Linux's numbers and
structs. What happens next depends on the call:

| calls | who answers |
|---|---|
| `open`, `stat`, `mkdir`, `rename`, `unlink` | the namespace, by path |
| `read`, `write`, `lseek`, `fstat`, `getdents`, `ioctl` | the server behind the fd: a file server, `piped` or `ttyd` |
| `pipe` | `piped`, which answers two client ends, one for each end |
| `poll` | the servers behind the fds, asked at once; a file or a directory is always ready, which the program answers itself |
| `posix_spawn`, `exec`, `wait`, `kill` | `procd` |
| `mmap`, `munmap` | the program itself, from its pool; a private map of a file is read in from the file's server |
| `getpid`, `umask`, `sigaction`, `dup`, `close` | the program itself, from the state it keeps |

`dup`'s fds and a child's inherited ones lead to the same open file, so they
share its offset, as POSIX has it.

**Symbolic links** are followed by the POSIX core as by a Saw program's
(below, "Symbolic links"), over its own static buffers: the path sent is in one
of the two path buffers, and the text of a link, the directory a path is taken
from and the rest of a path that a text makes are in buffers of the walk's own,
which no request lends while it is written. A signal's handler runs after a
core call and never between two requests of one (a request a wake may end is
a read of a description, which a walk is not), so a handler that opens a file of
its own finds the buffers free. `readlink`, `symlink`, `lstat`, `O_NOFOLLOW`,
`AT_SYMLINK_NOFOLLOW` and `AT_SYMLINK_FOLLOW`, `realpath`, `getcwd` and `chdir`
take links as POSIX has it; `fchmodat`, `faccessat`, `fchownat` and
`utimensat` that say not to follow are `EOPNOTSUPP` for a name that is a link,
and work as before on any other. A program started by the path of a link, or
through a directory that is one, is the file's, and its `argv[0]` is the name it
was called by.

**A process is spawned, not forked.** There is no `fork`. The parent opens the
executable, asks its server for its image, works out the child's fds and
directory, and sends `procd` the image, the arguments and the fds. `procd`
creates the process and answers its pid. `exec` is the same exchange with the
caller replaced.

**A program is an observer by the path it is started from.** An image that
lists observers (`observers` in `docs/formats.md`) gives the right to see the
machine, the stats page and `Next`, `Info` and `InfoOf`, to a program started from a
listed path and to no other. A C program started by `posix_spawn` or `exec`
does not have it yet: the backend has to say the absolute path it opened the
program at, as it stood before links were followed, in a `SpawnPath` message
(`procproto`, op 20: one length byte and the path, at most 72 bytes) sent once,
after the last `SpawnArgs` and before `SpawnFds`, and only when its own record
carries `RECORD_OBSERVERS`, which says its `procd` lists some. A backend that
says none, as every one does today, gives its programs none of it, and a script's
interpreter says none.

**A script is run by the interpreter its first line names.** `procd` knows an
image and no file, so when it answers that a file is none (`ENOEXEC`), the
parent reads the file's first 256 bytes and, for a `#!` line, sends the exchange
again for the interpreter: its arguments are the interpreter, the line's one
argument with the spaces in it, the script's path and the caller's from the
second on. A Saw program's `Command` does the same (`procproto.script_line` reads
the line for both). A chain may have five scripts (`ELOOP` past them); a file
with no such line is refused, for a shell to run it itself.

**A signal is a message.** `kill` goes to `procd`, which posts the signal on the
target's signal pipe. A thread the backend runs beside the program's reads it
and marks it pending, and the handler runs on the program's thread as its next
call ends, or cuts short a call that is waiting. `SIGKILL` is `procd` killing
the process.

## How a Saw program reaches them

A program written in Saw against its standard library is built for sawos as it
is, with no `[sos]` table and no word of this system in it: an image names its
package with `std = true` (`docs/formats.md`), and the builder compiles it over
a runtime, `rt/stdport`, in which std's calls to its host are calls to these
servers. It has no musl and none of the POSIX backend. arm64 alone has it.

**It starts from the same spawn record** as a POSIX program, or from root with
one argument and no environment. The start makes the main stack from the
process's pool, 1 MiB unless the image says otherwise, with a guard below it: a
program that runs over its stack ends by `SIGSEGV`, and `procd` says on the
console that it did. The heap grows in the same pool, by chunks, beside the
other processes'.

**What its parent gave it, it takes by number.** `File.inherited(number: n)`
takes descriptor `n` (3 or above) as a `File`, and says what its open file is
open for: the spawn record's flags, reading, writing or both. The record's
descriptors are the inherited ones, each until the program takes it: a second
`inherited` of the number, a number the program opened, duplicated or put a
description on itself, one it closed and used again, and a copy of an inherited
descriptor are `InvalidDescriptor`; 0, 1 and 2 are `InvalidArgument`, and are
`File.stdin()`, `stdout()` and `stderr()`. A read of a descriptor open for
writing only, and a write of one open for reading only, are refused at once as
`InvalidDescriptor`, in a task as in a thread. `File.pipe()` makes a pipe whose
ends a child is given by `redirect_stdin`, `redirect_stdout` and `pass`; its
writing end raises no signal in the program that made it, and a write to a pipe
nobody reads ends the program that was given the end by `SIGPIPE`.

**What it says goes to its descriptors.** `print` writes to descriptor 1, and a
write to a pipe nobody reads ends the program as `SIGPIPE` would. A panic's text
goes to descriptor 2 in a bounded time, and the process ends by `SIGABRT`; when
there is no descriptor 2, or it takes nothing, the text is in the kernel's line
on the console. It tells `procd` at its start which signals end it, `^C`'s
among them, and a signal it watches is taken out of them.

**Its files are the namespace's.** Std's `File`, `Directory` and `Path` reach
the servers through `rt/stdport/src/files.saw`, each seam a call of `sosstd`'s
`Core`, which keeps the table of descriptors, makes a path absolute from the
working directory and speaks `nsproto` to `namespaced`. A failure is the
server's Linux errno as the portable tag std reads it, so `ENOTDIR`, `EISDIR`,
`ENOTEMPTY` and `EROFS` are kinds of their own. A path that ends in `/`, or in a
component `.`, has to name a directory, as on a Mac: a file there is
`ENOTDIR`, and an open that would make the name is `EISDIR`; a final `..` is
resolved with the name before it, which is not looked at. `/dev/stdin`,
`/dev/stdout` and `/dev/stderr` are copies of descriptors 0, 1 and 2, which no
server serves. `File.lock`, `try_lock` and `unlock` are `flock`'s exclusive
lock on the file's description (std has no shared one), served by the servers
that serve locks (`Lock` above): `lock` waits on a thread of the offloaded calls
while its task parks, and a file closed is `InvalidArgument` as on a Mac. There
are symbolic links where a server has them (below), and no owner. `tests/std-files` is a program
that works on files, built for the host and for arm64, and the case that runs
both holds the two outputs equal.

**Symbolic links.** A server answers a path that comes to a link with the link's
text and what is left of the path (`nsproto`), and the core asks again from the
top with the path the text makes: a relative text from the directory the link is
in, an absolute one from the root, so a link may lead into another server's
tree. The 41st link of one path is `ELOOP`. A path with no link is the one
request it always was. `lstat`, `unlink`, `rmdir`, `rename`, `link`, `readlink`
and `symlink` do not follow the last name, nor does `O_NOFOLLOW` (`ELOOP`) or an
exclusive create (`EEXIST`); a name with a `/` after it does, and is the
directory the link leads to. A `..` after a name asks for the path before it
first, since the name may be a link (`a/..` is the directory above `a`'s target);
a path with no such `..` is made as before. The working directory and
`realpath` are the path with the links followed. A name in a directory a
descriptor holds that is a link is followed by the directory's own path
(`ELOOP` for a directory that has none), and a walk that holds directories open
and does not follow (`remove_all`) takes a link for no directory and removes the
name. A `rename` or `link` the namespace refuses `EXDEV` because two paths were
in two servers as they were sent asks for the directories that hold the two names
with their links followed, and goes again once with the paths those make. What a
server says of a link is checked before it is used: a word that is no cut of
the path is `EIO`.

**Its tasks wait on descriptors through one reactor.** A task that waits for a
pipe, the terminal or a device asks the server one `Poll`, which the server holds
until the descriptor is ready; the claim of the question goes to the process's one
Waiter, and the thread that polls waits on the Waiter, takes the answer and marks
the task (`rt/stdreactor`, `rt/stdport/src/reactor.saw`). A task that is
cancelled leaves its question with the server, and the next task that waits on the
descriptor finds it asked. A regular file or a directory is ready at once. A read
of descriptor 0 and a read or write of a descriptor the program marked
non-blocking is sent flagged to be answered now (`FLAG_NOWAIT`) and is `EAGAIN`
where it would be held, so a task never holds the thread in the server; the mark
is the program's own table's and no server or other process sees it. A server
that has no room for the question answers it `ENOMEM`, and the question is asked
again after a pause that doubles to 32 ms. A read of a terminal with `VMIN` and
`VTIME` both 0 answers 0 when nothing is typed, as it does on a host, and std
takes that for the end of the file. A close forgets what the reactor keeps of
the number before the number can be had again (`Kernel.closing`), so that another
thread's new descriptor of the same number keeps its question. A process whose
tasks only sleep makes no Waiter, and parks, by the table's own deadline, as a
native program does.

**It starts programs and watches signals.** `Command` and `Child` are `procd`'s
spawn, as a POSIX program's `posix_spawn` is: the program is found as `execvp`
finds it, with the file server's image fetched before anything is held, and a
launch is `SpawnBegin`, the arguments, a sibling of each descriptor the child is
given, and `SpawnGo`. One lock holds the process's one connection to `procd` from
the first of those to the answer of the last, and every other request (a look at
a child, a signal, a group's look, the set of signals `procd` ends the process
by) is made under the same lock, since a request in the middle of a spawn is
answered `EINVAL` and abandons it. A spawn that fails on this side after
`SpawnBegin` sends one request more, whose `EINVAL` leaves nothing half built. A
child is given the descriptors it is told of and no other, each a lease of its
description taken before the lock and kept until the answer, so that no number is
read after its descriptor has been closed and another opened under it. A child
starts with every signal at its default and none blocked, whatever its parent
ignores, catches or watches, but those `Command.ignore_signal` names, which it
starts ignoring. One that names none is ended by `SIGHUP` as any program is.

**It becomes another program.** `Command.exec` is the same exchange with
`FLAG_EXEC` in `SpawnBegin`, so the pid, parent, group and session stay and the
files, directory and signals are a plan that a refusal changes nothing of. A
group, a session or a pipe in the command is refused before anything is asked.
From `SpawnBegin` `procd` holds the signals that arrive and posts a fence into
the signal pipe behind those already there; the client reads the pipe up to the
fence, whichever thread takes it (a batch that began before the fence is waited
for), so each signal ahead of it is counted for its watch, and sends `SpawnGo`
with no pending set. A refusal gives the held signals back to the old pipe, once,
and the spawn is cleared like a failed one; the connection's lock is held from
`SpawnBegin` to the answer and given back on every way out. `SpawnGo` is the
point of no return: `procd` kills the old image once the new one is made, which
returns once it is torn down whole, so a raw terminal's description is closed
before the new image starts, and a served exec is answered nothing. A script
with no `#!` line is not executable; one with it is followed as for a spawn.

A task waits for a child by a descriptor of its own (`rt/stdport/src/virtuals.saw`),
which no server holds: the reactor's question is answered when the `SIGCHLD`
that `procd` posts comes off the signal pipe, and a task that asks after the
death has begun finds it by a look that is made after it was listed. A watch on a
signal takes it out of the set `procd` ends the process by, and what comes of it
off the signal pipe is counted for the signal and marks the tasks that wait; the
pipe is taken off before a watch begins, so that nothing of an earlier watch is
the next one's. The thread that polls makes no call to `procd` and takes neither
the connection's lock nor a spawn's.

**A descriptor for several** (a child's three pipes, which std asks for as one) holds
no question of its own: its pairs are entries of the reactor's table as a task's
wait on them is, with the descriptor in place of a token, and the table answers
it when it answers one of them. A wait that is made again, as std does with a new
descriptor each time, finds the questions of the wait before it asked, so a pipe
that says nothing is asked once and not once for each wait; closing the descriptor
takes its entries off and leaves the questions with their servers.

**Directories held open.** A name opened, made, removed, renamed or looked at in a
directory a descriptor holds goes to that directory's own description with the
name alone (`Lookup`, and the path ops on a description), so the directory is the
same one after it was moved, and one that was removed has no names. `..` is the
directory that holds it now. A listing of one keeps its place in the stream, so
two listings of one directory have two. A name the server's namespace holds apart
(a mount point, an alias) answers `EXDEV`; the description of a directory opened by
a path keeps that path, and the name is asked again by it, for a stat, an open or
the path ops, once `fstat` of the description and `stat` of the path agree on the
device and the number. A directory with no path, one the path no longer leads to,
and a `rename` between two servers are `DifferentFileSystem`; at the root of a
server `..` goes by the path the same way. The path costs its bytes, at most
`PATH_MAX`, for each directory a program holds, until the description is closed.

**The signals of a Saw program, and who it is.** `Process.identity` answers the
pid the spawn record gave, and its parent, group and session as `procd` has them
when it is asked (`GetPpid`, `GetPgid`, `GetSid`): a parent that has ended has
given the process to pid 1, and a parent may have placed it in a group. Its four
users are 0, as there are none. `Process.lead_group` is a `SetPgid` of the caller,
and nothing for one that leads a group already, as a session's leader does.
`Process.signal`, `signal_group` and `exists` are `Kill` and `KillGroup`, the
requests a POSIX program's `kill` makes, and `procd` rules what they reach: a
process that has ended and is not waited for is still somebody (`exists` is
true, a signal to it does nothing), nobody is `NotFound`, a signal to the sender
or to a group it is in is posted before the answer, and a signal to pid 1 is
what it is for any program. A number below 1, or a signal past 64, is `Invalid`
and nothing is asked.

A signal is ignored here when the program's parent left it so (the spawn
record's set, which is also what `procd` leaves out of the signals that end the
process), unless a watch holds it: `Signal.is_ignored` is false while the watch
lasts and the parent's choice again once it ends. A child is started with the
signals `Command.ignore_signal` names ignored and no other, whatever its parent
ignores, which is what `nohup` needs: the flag's set goes to `procd` in the
spawn's first request, and the child's record and its `Default` leave them out.
A set with bit 0, `SIGKILL`, `SIGSTOP` or a word below 0 is `Invalid`.

`Child.memory` is `Unsupported`: `procd` knows the members of a group, but the
kernel's statistics of a process (`ProcessStats`) count calls, interrupts, faults
and pinned bytes and say nothing of the memory it holds, and no request of `procd`
adds a group's up.

**The system and its accounts.** `Env.system()` says `SOS` for the system, the
package's version (`0.1.0`) for the release and for the version, `aarch64` for the
machine and `sos` for the host: the words of the POSIX backend's `uname`. Nothing
reads the clock. There are no accounts: `Account.user_name`, `group_name`,
`user_id` and `group_id` are `Unsupported`, for `root` and number 0 too, since
there is nobody to ask, and "nobody has this number" would be another answer. The
0 of the four users of a process is only a number. `Env.variables()` lists the
process's own table, every entry as it is, one that is no text too.

**How many files a program can count on.** In an image over `images/std-arm64.toml`,
one program that is alone holds 64 files open at once in `/tmp` and 32 in the
archive and in `/dev`. A server's table of open descriptions is 256 places in
`tmpfs` and 128 in the others (its `pipes` row less one), and a client is granted a
place while it holds fewer than are left less half the table (`nscore`'s `share`):
alone, a quarter of the table, and a program that starts after it half of what is
left of the shared half, a second the half of that, so that every program has its
first whatever the others hold. The next file is `ResourcesExhausted`. Starting a
program opens its file in the archive for a moment, so a program that holds all 32
there has to give one back before it can start another. A program's own
descriptors are 256 (`sosstd`'s table), which is not the first bound it meets.
An image that states its own rows has the counts they make.

**The terminal** (`std.terminal`). A program asks the terminal behind a descriptor
its path (`/dev/term/0`), its size and its foreground group, and anything else
behind it is no terminal, as on any system. The size is 0 by 0 until something
sets one with `TIOCSWINSZ`, since a serial line has none: a program that needs a
width picks its own. Raw mode is held on a description that the process opens for
itself, so the terminal is as it was before as soon as that is gone, however the
program ends: by a return, an exit, a panic or a signal, `SIGKILL` among them. One terminal is raw at a time in a process, and while one process holds
the terminal raw another is refused (`EBUSY`). Three limits: the terminal is looked
for under `/dev/term`, so in an image that mounts `ttyd` elsewhere there is no raw
mode; there are no sessions, so whoever has a terminal's descriptor may set its
foreground group; and a group that nobody has is taken.

**What it does not have.** A lock on the file of a
server that keeps no locks (a pipe) is `Unsupported`. Sockets are not served: the
runtime's `Saw.toml` names every group of the ABI's it serves and leaves
`network` out, so a program that names a socket is refused by the build at its
own line, with the group's name. A file's change descriptor and its extended
attributes, the memory of a group, a signal ignored (`IgnoredSignal`) and a
terminal's settings are `Unsupported`, each in the form the ABI gives it (a
negative tag; `rt/stdport/src/unsupported.saw`). What a Saw program cannot do
here is that file's answers and the `network` group, and `tools/seamtags.py`
holds each export of the runtime to answering a failure with the raw code
stamped. No child stops here, so `Child.wait_change` answers its end alone, and
`Command.in_foreground` is refused (`InvalidArgument`): a shell starts its job
and calls `set_foreground_group`.

**Its threads** (`Thread.spawn`, `join` and `detach`, a `Mutex` and a `Channel`
between them) are kernel threads of the process, each on a stack of 512 KiB from
the process's pool with a guard below it, as the main stack has: a page mapped
read-only for the process's life, with a room of unmapped addresses above it that
no later mapping may take, placed where the stack begins at the room's end
(`rt/stdstart/src/placing.saw`). A stack that was made is kept, and the next
thread takes the stack of one that has finished: at its join, or, for a detached
thread, at the next spawn. A program has `main` and 7 threads of its own
(`USER_THREADS`), so the eighth is refused as `ResourcesExhausted`, as at a limit on a Mac, and it has
its 7 whatever its calls do; the row is 12 threads and 56 mappings (a stack
takes two), and the places beyond the 7 are for the workers of offloaded calls
(below). Each thread has the raw code of its last failure and its budget of
operations that never wait to itself. A thread that runs over its stack ends the
process by `SIGSEGV`, and `procd` says it by the address, `box (12): fault at
0x7f0000`, as it says any data or instruction abort that the kernel's own line
does not (the main stack's overflow keeps its own line). The output lock of a
panic is waited for by one bound, one second in all, from the instant a claim of
it began, and a panic goes on without the lock when a thread holds it in a line
that nothing reads. Only the runtime's own `__saw_rt_output_lock` and the
panic's end are claims (runtime/ABI.md): a claim waits for the bound, going
round again at a wake that was latched, and goes on without the lock past it,
and the thread then has a failed claim, which is its own (a row for each thread
a process may have) and which its next `__saw_rt_output_unlock` ends. A plain
`print` is not a claim and waits for as long as it takes. A write of the error
stream after a failed claim is the writer's bounded send (`STREAM_REPORT`, which
never ends the process, as the panic's text, `STREAM_PANIC`, does): it has what
is left of the second, and never less than 250 ms; a send that the writer
refuses is not tried again by that claim, and the first is kept, a copy, for the
panic's end of that thread, whose sink is handed no text after a report. The
claim's end drops it. The instants are 64 bits. A panic with a writer installed
syncs the console only once it holds the lock, and not at all when it did not get
it or is not the first. The text's look at the connection of descriptor 2 does
not wait for the table's lock either: it answers none while a window of the table
is open, whoever's it is, and the text goes by the kernel's op
(`sosstd.gate.Inlets.conn_address`). The mutex and the condition std
makes for a blocked thread are the one-word lock of spec §7 and a list of the
threads that wait, woken by their IDs (`rt/stdport/src/gates.saw`).

**Its offloaded calls** (`rt/stdport/src/offload.saw`, over the hosted
`rt/stdreactor/src/offload.saw`): a call that blocks (an `extern blocking`
function, as `File.lock` and a name lookup are on a Mac) runs on a thread of
the process while its task waits, and there is no pipe: the call's end is a
word of its job that the executor asks at every look, and the thread that made
the call wakes the reactor after it sets it. A call is put at the tail of a
queue and the process asks for a thread to take its head, from the same stacks
as the program's own but within `WORKER_THREADS` (4) workers, which
`OFFLOAD_THREADS` (`USER_THREADS` and `WORKER_THREADS`) adds to the program's
own places: a pool that holds every thread the program may have leaves the
calls their four, and calls that never stop leave the program its seven. That
thread, a worker, runs the call at the head of the queue and then the next, and
leaves when it finds the queue empty, so a call that finds no thread while a
worker runs is held and the worker comes to it. A call that finds
none while no worker runs is a real shortage (memory, a mapping), which the
compiler's lowering ends the program for, naming the cause. A call that waits
for another offloaded call that is held can wait for good, as at any limit.
A worker takes a place of its own kind while it runs, so a program has all
seven of its own beside every worker that may run. A worker that has left
keeps its stack until the next start of a call or the next spawn of the
program's own joins it, so a program that made four calls at once and none
after keeps four stacks. Today a blocking extern is what makes an offloaded
call: `File.lock` is one, which holds its worker until the server grants the
lock (a task that is cancelled leaves its worker to the end of the wait, and the
lock, once granted, belongs to the file it was asked of), and a name lookup has
no sockets behind it.
`__saw_rt_offload_pipe_fd` answers 0x7FFF_FFFF, the largest number a descriptor
can have, which no descriptor is: the reactor's registration of it arms nothing,
and `close` and the rest refuse it as not open.

**Its descriptors' seams** (`rt/stdport/src/descriptors.saw`): a duplicate numbered at
or above the number asked for, one open file with the first (`dup_from`), and a
thread's wait for a descriptor, which is no task's: it asks the descriptor's
server one `Poll`, and waits for the claim's answer in the thread's own wait word
(`claims.saw`, which the panic's text and an error line's send use too), so it
takes no Timer and no Waiter, and leaves the word as it found it. A regular file
and a directory are ready at once; a negative count has no deadline; a server
with no room for the question is answered 0 after a short wait; the wake that
comes during the wait is made again for the thread when it ends.

**Its file seams** (`rt/stdport/src/status.saw` and `change.saw`, whose answers
are `sosstd.seams`, hosted): the record of a status, which is 19 words with no
users (owner and group 0) and no creation time (its nanoseconds are -1); what
may be done with a file, its mode, its times (keep, now or an instant for each),
a second name, which a path and a name in a held directory may make a pair of
(the directory that holds the path's name is opened for the call), the creation
mask, which is read without being set, and the kind of a descriptor, which is a
terminal when its server says so. A system with no users takes owner 0 and -1.
The output lock's try
(`__saw_rt_output_try_lock`) is refused while another thread holds the lock or a
claim or a panic is outstanding.

## Where it runs

The POSIX userspace is for boards whose hardware translates addresses, since a
program in an archive is linked once and runs wherever it is loaded. It runs on
arm64: `procd` and `ttyd` name that board in their declarations, and imagefs
serves an archive, which only such a board's image has.

`namespaced`, tmpfs, devfs and `piped` need no translation, and the gate builds
images of them for riscv32 and its flat profile too. The UART drivers, the
network drivers and `svc-net` run on the boards that have their devices.

## Where to read on

- An image with a terminal: `tests/images/posix_tty_arm64.toml`. One with files
  and pipes: `tests/images/posix_files_arm64.toml`.
- A server from the outside in: `drivers/svc-pipe/process.toml`,
  `drivers/svc-pipe/src/main.saw`, then `drivers/pipeserve/src/core.saw`.
- What a path request goes through: `drivers/nscore/src/serve.saw`.
- What a spawn carries: `drivers/procproto/src/wire.saw` and
  `posix/rt/src/core/spawn.saw`.
- A POSIX program's package: `posix/tests/hello`; how musl is vendored and
  linked: `posix/musl/README.md`.
- Many POSIX programs in one boot, and musl's own tests run that way:
  `posix/runner/main.c` and `posix/libc-test/README.md`.
- An image of your own: `templates/product/README.md`.
