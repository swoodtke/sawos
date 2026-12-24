# Sockets for the programs that run on sawos

A design for the owner's decision (SO-346). Nothing in the tree is built or
changed. Written against sawos main at `88402295f` and sawlang v0.36.0
(`dd1ee54c`).

## For the owner

**What is proposed.** C programs, through the POSIX backend, and Saw programs,
through `std.net`, get TCP sockets on arm64. C programs get UDP too. The first
use is a shell over the network, to end a program that has taken the console:

```text
at the guest's prompt        setsid netcat -E -L -p 2323 sh &
at the Mac, later            nc 127.0.0.1 2323
                             kill -9 12
```

**How.** `svc-net`, the network server we have, also serves sockets as open
files. A socket is then what a file, a pipe and the terminal are: a connection
that speaks `nsproto`. So `read`, `write`, `dup`, `poll`, close-on-exec and a
child's inherited descriptors work with the code that is there.

**What it costs.** The kernel does not change. It is eight patches to the
shell above, and five more for names, sizes, Saw programs, local pairs and the
end of the old protocol. A TCP socket holds about 11.5 KB on arm64 with today's
buffers, and 38 KB with the buffers I propose.

**Yours to decide**

1. **How is a socket a descriptor?** *As an open file that `svc-net` serves.*
   A ring of its own cannot be shared with a child, and it is also the slower
   of the two as our code stands. This is the choice that is dearest to change.
2. **What becomes of the ring protocol, `sockproto`?** *It stays as it is, and
   goes once the new form is measured on the ESP32-S3.* Its only clients in
   this tree are test programs. This would reverse one of your rulings of
   Nov 24 (question 2).
3. **How does a program reach the network?** *By a path, `/net`.* An image that
   does not mount the server there has no network.
4. **`netcat` for the first shell, or a listener of our own?** *`netcat`, with
   one more change in toybox's patch.* Two other things are needed. `^C` at the
   console must stop ending every program, which it does today. And the command
   needs `-E`, or errors go to the console, and `setsid`, or `^C` ends it.
5. **Who looks names up?** *musl for C programs, the server for Saw programs.*
6. **Does `127.0.0.1` work?** *Yes, and a listener there cannot be reached from
   outside.* Saw's listeners use it unless told otherwise.
7. **What is refused?** *IPv6, Unix-domain sockets by name, and raw sockets,*
   each with the error a program expects.

**One gap that is not this design's:** the shell can end a program only by its
number, and the image has no `ps`. Until sawbox has one, the number must be
known before the console is lost.

I am least sure of how a real network behaves with this stack, and of what
`netcat` does once it runs here (Section 7).

## 1. What was run, read and supposed

**(ran)**: I built it or ran it here. **(read)**: it is in the source or in a
document I name. **(supposed)**: my judgement. Nothing was booted.

What I built, in a scratch directory, all of it hosted on the Mac:

- **A prototype of the server's side**, 247 lines of Saw: TCP sockets as
  descriptions over `nscore`'s `Port` and our own `netstack`, against
  `nscore`'s fake transport and a second stack as the peer. It opens a socket,
  binds, listens, holds a `poll` until a peer connects, accepts, holds two
  reads of one socket (a shell's and its child's), writes 8 KiB to a slow peer
  in order, shuts down its sending side, goes on reading, and closes. All of
  that passes (ran). It has no UDP, no share rule and no process around it.
- **A timing of 8 KiB** through the ring and through lent areas (question 1).
- **musl's address ordering**, its own `lookup_name.c` over stand-ins for three
  system calls (question 5).

What reading showed, which the rest rests on:

- **`^C` at the console reaches every process but the shell at the prompt.**
  ttyd's foreground group is 1, and `Kill` spells group 1 as -1, which means
  "everyone" (`kill_group` in `drivers/svc-tty`, `kill_op` in `procserve`). A
  listener in the background dies with the first `^C`, in its own session or
  not. It cannot ignore the signal, since every toybox command sets all signals
  to their default as it starts (`main.c`).
- **`netcat -L sh` leaves the shell's standard error where it was.** Only `-E`
  sends it to the socket. The comment on SO-346 has it otherwise.
- **`netcat` starts its child with `vfork`,** which our toybox patch does not
  cover there, and it never waits for a child.
- **netstack is short of five things** a socket needs (unit N1). The worst: a
  connection that has closed its sending side is dropped after 60 seconds
  (`FIN_WAIT_2_MS`), whatever is still arriving.
- **`svc-net` serves nobody until the interface has an address.** With no DHCP
  server a program would wait in `socket()` for good.

## 2. The questions

### 1. How a socket is a descriptor

**The options**

- **A. The fd speaks `nsproto`,** and `svc-net` serves it. Bytes cross in the
  areas a request lends, as a file's do.
- **B. The fd keeps a ring.** The backend becomes a client of `sockproto`: one
  connection and one shared ring for the process, or one of each per socket.
- **C. One form for both kinds of client:** A, and native programs move to it
  too, so that `sockproto` ends.

A and C differ only in what native programs do, which is question 2. Here it
is A against B.

| | A: `nsproto` | B: a ring |
|---|---|---|
| `read`, `write` | the code that is there | a second path in the backend, and in Saw's runtime |
| `dup` | free: two entries, one connection | free within a process |
| a spawned child | gets a sibling of the connection, as for a file | **not possible** as the ring is |
| close-on-exec | the spawn leaves it out | the same, for one process |
| the last close, anywhere | the server is told, and sends the FIN | only the process that attached is known |
| `poll` of sockets and pipes at once | the same `Poll` to each | `sockproto` has none |
| how many calls wait at once | the server's table, by the share rule | 4 for a process (`MAX_HELD`) |
| works in Saw's reactor | as a pipe does | needs an entry of its own |

(All read. A's reads, writes, polls and last close also ran in the prototype.
`dup`, a spawn and a pipe beside a socket did not.)

**Why a child rules B out.** The ring has one writer and one reader for each
direction, and each keeps its own place in private memory (`pktring`).
`netcat -L sh` gives one socket to a shell, and the shell gives it to each
command. Three processes would write one ring. A lock in shared memory could
order them, but one killed while it holds the lock stops the others, and any
could spoil the others' bytes. A ring for each process would mean that a child
attaches to a socket it was handed, and that the server decides whose ring the
next byte goes to, which is what A does with no ring.

**What 8 KiB costs**

| | A | B |
|---|---|---|
| client's kernel calls, a write | 1, when the send buffer has room | 1 |
| client's kernel calls, a read | 1 for what has arrived | the same |
| server's kernel calls, a write | 5: wait, clock, two areas, answer | 3 |
| server's kernel calls, a read | 5: wait, clock, two areas, answer | 4: wait, clock, a watch, answer |
| copies until it is in the send buffer | 2 | 4 |
| copies from the receive buffer | 2 | 4 |
| user code for the crossing, at `-O2` | 0.1 to 0.2 µs | 5.4 to 5.9 µs |
| the same at `-Oz` | 0.3 to 0.7 µs | 31 to 34 µs |

The calls are counted from the code and the design, with buffers of 16 KiB. The
times are what I ran on this Mac, with the kernel's traps left out. For scale,
the stack's own work for those 8 KiB, segments and checksums, took 17 to 19 µs
at `-O2` and 62 to 110 at `-Oz`.

So the ring does not win where it was meant to. It saves two calls in a write
and one in a read, and pays with two more copies, made a word at a time through
memory that must be read once. That loop could be made faster. I would not
expect it to pass two plain copies.

**What a socket holds, on arm64**

| | A | B |
|---|---|---|
| in the kernel | 4.6 KB for each socket | 4.6 KB for the process |
| in the client | nothing | 20 KB of ring for the process, at four slots each way |
| in the server | about 0.4 KB for each socket | 10.8 KB for the process |
| for either, a TCP connection's state | 6.6 KB with today's buffers | the same |
| a call that waits | 0.3 KB and a handle | the same |

(sizes from the compiler, ran; the kernel's from `SO:server-limits`)

A is the smaller for a process with up to about seven sockets.

**Recommended: A.**

**Three rules that go with it.** Writing the prototype led to them, and it has
the first:

- **A write that waits has taken nothing.** When there is room it takes what
  fits and says how much, and the backend sends the rest. So a signal that cuts
  a waiting write short loses no count, and a write can at last be cut short.
  Writes to pipes are not, today. In the prototype 8 KiB into a send buffer of
  2 KiB took five calls.
- **An accepted connection whose answer does not land goes back** to the head of
  the queue. `sockproto` resets it instead. A listener with an alarm would
  otherwise lose a client now and then.
- **A cut-short `connect` goes on by itself,** as POSIX has it, and a second
  `connect` waits for the same one.

**To change later:** the protocol's words are ours alone, and can change with
one patch. The form cannot. From A to B, every server of descriptors, the spawn
and both runtimes would change. A faster path for one process that shares its
socket with nobody could be added beside A and nothing taken back.

### 2. What becomes of `sockproto`

You ruled on Nov 24 that an application has one `sockproto` connection with its
sockets named inside, because a connection costs kernel memory that the
ESP32-S3 is short of. The table above does not bear that out for a program with
a few sockets. On that part a connection is 3.7 KB, where a ring of four slots
each way is 16 KB of the process's own memory, and `svc-net` keeps some 10 KB
beside.

**The options**

- **Keep both for good.** Two front ends over one stack, each tested.
- **Keep it, freeze it, retire it later.** New work goes to the new form.
- **Retire it first.** The network cases that the ESP32-S3's smoke boots would
  then rest on something not yet measured there.

*Recommended: the second.* Its only clients in this tree are `tests/sock-client`
and `tests/net-sealed` (read). Retiring it takes out its 955 lines and about
half of `netserve`'s server. It costs a small board the namespace code, 25 KB in
flash (ran, from ttyd's image, which has the same), and native programs change
their calls. Unit N13 decides by numbers.

A native program can open sockets with no `namespaced` in the image. Its client
end leads straight to `svc-net`, and it opens `/tcp` there.

**To change later:** nothing is lost by waiting.

### 3. How a program reaches the network, and how an image withholds it

**The options**

| | by path | a connection from `procd` |
|---|---|---|
| how | `svc-net` is mounted at `/net`. `socket()` opens `/net/tcp` or `/net/udp` | as for `piped`: a client end for every child, under a tag |
| a spawn | costs nothing more | one more connection: `procd` about 2 calls, `svc-net` 5 |
| memory for each process | none | 4.6 KB |
| a Saw program that root starts | works with the namespace it has | needs a client record |
| `socket()` | 1 call, passed on once by `namespaced` | 1 call |
| withheld from an image | no `[[mount]]` | no client in the image |

(counted from `SO:server-limits` §4.2, whose unit L4 gives each process a
connection of its own to `namespaced`. A third such connection would be needed
here for the same reason.)

*Recommended: by path.* It uses the fair queueing that L4 builds, and the
server knows who asks by the pid that the forward carries.

**What `/net` holds**

| name | what an open gives |
|---|---|
| `tcp`, `udp` | a new socket. A `stat` says it is a character device |
| `dns` | a description that answers `Resolve` (question 5) |
| `resolv.conf` | text: `nameserver` and the address in use now |
| `status` | text: the interface, its addresses, and each socket with its state |

`status` stands in for `ifconfig` and `netstat`, whose toybox forms read
`/proc` and a dozen `ioctl`s we do not have.

**Withholding it.** An image without the mount: the open says `ENOENT`, and
`socket()` answers `EAFNOSUPPORT`, as today. Within an image with a network,
every program has it, as every program has `/tmp`. Withholding it from one
program would come with a namespace for each process, which SO:m6-posix §3.3
leaves room for.

**Before there is an address,** the server answers all the same. A listener
listens, `127.0.0.1` works, and a `connect` elsewhere says `ENETUNREACH`.

**To change later:** the paths are named in one place in each runtime.

### 4. The first shell

**The listener.** *Recommended: `netcat`, as you named it.* It needs one more
piece in `posix/toybox/patches/spawn.patch`, of about 15 lines (supposed):
where it forks, a `posix_spawn` with the socket as fds 0, 1 and, with `-E`, 2,
and a look for children that have ended. The other way, a listener of our own in
Saw, waits for `std` on sawos and would come with sawbox.

**The command.** `setsid netcat -E -L -p 2323 sh &`

- **`-E`**: without it every error, and `sh`'s own complaints, go to the
  console.
- **`setsid`**: toysh gives a background command no group of its own, so it is
  in the shell's group, which `^C` is for. The `setsid` of toybox needs no
  change here, since a background command leads no group (read).
- **`&`**: the prompt comes back.

**`^C` must reach one group.** `procproto` gains a request that names a group by
its number, which `Kill` cannot do for group 1, and ttyd uses it. Then
`setsid` keeps the listener out. SO-366 touches the same lines, and whichever is
built first can carry this.

**What the shell needs once it is there:** `svc-net`, the driver, `procd`,
`namespaced` and imagefs. Not the console, ttyd or its ring. `kill` is one of
the commands toysh runs itself (`TOYFLAG_MAYFORK`, read), so a shell that is
already connected can end a program even when no process can be made. A new
connection needs one.

**What it does not have:** a prompt (use `sh -i`), line editing, `^C`, and an
end to what runs there when the connection drops. Those are SO-373's.

**Who can reach it.** No image starts it. The driver of an emulator sees only
what QEMU passes on, and I propose that a product's `run` gains an option,
`--forward 2323`. It passes one port of the Mac's `127.0.0.1` to the guest and
nothing else. Without the option the image has no way in. While it is on, any
program on the Mac can use that shell, a web page's request included, if the
browser lets it reach that port (supposed). There is no password. The guest has
nothing of yours in it, but this is the reason that it stays off by default.

**To change later:** nothing depends on `netcat`.

### 5. Names

**What musl asks of a system** (read): `/etc/hosts`, `/etc/resolv.conf`, one
UDP socket for all queries with `sendto`, `poll` and `recvmsg`, and a TCP
socket when an answer is cut off. With no `resolv.conf` it asks `127.0.0.1`.

**The options for C programs**

- **musl's resolver as it is,** told where to ask. One overlay file,
  `sos/resolvconf.c`, reads `/net/resolv.conf` in place of `/etc/resolv.conf`.
  A file in the archive would be simpler, but the address comes from DHCP.
- **The server's resolver,** through an overlay of musl's lookup. One request
  for each name in place of about twenty calls (counted), but toybox's `host`
  and anything that calls `res_query` need musl's all the same.

*Recommended: the first.* `/etc/hosts` is a file an image puts in its archive.

**Saw programs** have no libc. `std` asks for up to `max` IPv4 addresses in one
call that may block, on a thread of its own. The runtime reads `/etc/hosts` and
then sends one `Resolve` to `/net/dns`. The server's resolver exists, retries,
and draws its ids and ports at random. It returns one address today and would
return all that the answer holds, up to 16. `localhost` is `127.0.0.1` with no
query.

**One trap, found by running it.** `netcat` asks for the addresses to listen on
in either family. musl returns IPv4's and IPv6's, and orders them by whether a
UDP `connect` to each succeeds. If `connect` to `0.0.0.0` is refused, IPv6 comes
first, `socket` refuses it, and `netcat` ends. So a UDP `connect` to `0.0.0.0`
must succeed, as on Linux. A plausible "that is no address" there would have
cost a day.

**To change later:** each runtime's choice is its own.

### 6. `127.0.0.1`

netstack has no loopback, and drops a datagram that claims its own address.

**The options:** refuse it, or carry it inside the stack. *Recommended: carry
it.* `TcpListener.listen` binds `127.0.0.1` unless told otherwise, and some
twenty calls in sawlang's tests connect there. musl's own test of sockets, which
fails today by design (`functional.socket` in `posix/libc-test/expected.toml`),
needs it too. It is a queue in netstack from its output back to its input. A
local TCP connection takes two places in the table, one for each end.

**A listener on `127.0.0.1` must refuse the network.** netstack's listeners have
a port and no address. Without that check a Saw program that asked for a private
listener would have a public one, and nothing would show it.

**To change later:** nothing.

### 7. The calls

| call | answer |
|---|---|
| `socket` | `AF_INET` with `SOCK_STREAM` or `SOCK_DGRAM`, `SOCK_CLOEXEC`, `SOCK_NONBLOCK`. `AF_INET6`, `AF_UNIX` and the rest `EAFNOSUPPORT`. Raw and ICMP sockets `EPROTONOSUPPORT` |
| `bind` | an address of ours, `127.0.0.1` or any; port 0 chooses one. `EADDRINUSE`, `EADDRNOTAVAIL` |
| `listen` | the backlog, at most what the table can hold; past it a SYN is dropped |
| `accept`, `accept4` | held until there is one. It can be cut short by a signal, and gives the peer's address |
| `connect` | held until it is made or fails: `ECONNREFUSED`, `ETIMEDOUT`, `ENETUNREACH`. Non-blocking: `EINPROGRESS`, then `POLLOUT`. On UDP it sets the peer |
| `read`, `write`, `readv`, `writev` | as a pipe's. 0 at the peer's end; `EPIPE` and `SIGPIPE` once we have closed our side |
| `send`, `recv`, `sendto`, `recvfrom`, `sendmsg`, `recvmsg` | `MSG_PEEK`, `MSG_DONTWAIT`, `MSG_NOSIGNAL`, `MSG_TRUNC`, `MSG_WAITALL`. Another flag, or control data to send, `EOPNOTSUPP` |
| `shutdown` | sending, receiving, or both |
| `getsockname`, `getpeername` | from the server |
| `getsockopt` | `SO_ERROR` (read and cleared), `SO_TYPE`, `SO_ACCEPTCONN`, buffer sizes, and what can be set |
| `setsockopt` | acts: `SO_KEEPALIVE`, `TCP_NODELAY`, `SO_RCVTIMEO`, `SO_SNDTIMEO`. Accepted, since it is always so here: `SO_REUSEADDR`. Another: `ENOPROTOOPT` |
| `poll`, `ppoll` | with pipes and the terminal in one call |
| `select`, `pselect6` | new, over the same `poll`. Dropbear uses it |
| `fcntl`, `dup`, `close` | the code that is there |
| `fstat` | `S_IFSOCK` |
| `ioctl` | `FIONREAD`, `FIONBIO`. The interface's: `ENOTTY` |
| `lseek`, `pread`, `ftruncate` | `ESPIPE`, `ESPIPE`, `EINVAL` |
| `socketpair` | `AF_UNIX` streams, from `piped`, in unit N12. Until then `EAFNOSUPPORT` |

An option that would do nothing is refused and never accepted in silence, but
for the one marked.

**IPv6** is left out, and the wire leaves room: an address travels as a record
of 24 bytes that fits either family. One wart: when a name has addresses of both
families and IPv4's fails, toybox reports the IPv6 refusal and not the failure.

**`AF_UNIX`** must go on answering `EAFNOSUPPORT`, since musl's user lookup
tries one after `/etc/passwd` and takes that answer for "no such service".

**toybox's own commands** (read). They would work: `netcat`, `wget` over plain
HTTP, `httpd` under `netcat -L`, `host`, `sntp` as a client. They would not:
`ping` (an ICMP socket), `ifconfig`, `netstat`. I did not judge `ftpget`. Of
these the image takes `netcat`, with `setsid`, and `wget` and `host` as tests.

### 8. Saw's standard library

`SO:std-on-sawos` leaves a row for sockets in its reactor's table and refuses
them until this is built. It is not decided yet. What rests on it here: that
the runtime is over the servers' clients, and that a waiting task holds a `Poll`
and never a read (its questions 1 and 2).

**The row is the pipe's.** To `register` a socket is to post a `Poll` on its
connection, and the server's answer marks the task. That document expected
sockets to have a ring of their own. They have none, so they count against
`svc-net`'s table of held requests: a task that reads and one that writes hold
one each.

| seam | here |
|---|---|
| `tcp_listen`, `_on`, `_with` | open, `Bind`, `Listen` |
| `tcp_local_port` | `SockName` |
| `tcp_accept` | `Accept`, not to be held |
| `tcp_connect_start` | open, `Connect`, not to be held: `EINPROGRESS` is success |
| `tcp_connect_check` | the peer's name, and then `SO_ERROR` |
| `tcp_read`, `tcp_write` | `Read` and `Write`, not to be held |
| `socket_set_option` | `SockOpt`: no-delay, keep-alive, reuse |
| `tcp_socketpair` | `MakePair`, from `piped` |
| `resolve_ipv4` | `/etc/hosts`, then `Resolve`, on an offloaded thread |

"Not to be held" is the flag `FLAG_NOWAIT` of that document's unit S5, which
here also covers `Accept` and `Connect`. Its `EAGAIN` and `EPIPE` carry over. No
task ever has bytes taken for it that it may not want.

*If its question 2 went the other way,* a held read would serve sockets as well,
with no change in the server.

**`std` has no UDP,** so Saw programs have none.

**The agent (SO-374)** then needs nothing more for its first step. A program in
QEMU reaches a server on the Mac at `10.0.2.2` (supposed, from QEMU's user
network), and a slow model's answer is a held `Poll`. TLS is its own matter.

### 9. Limits

By the rules of `SO:server-limits`: a table is as long as a row the image
states, half of it is kept for clients that hold nothing, and a refusal comes
before anything has changed.

| limit | today | for the shell's image | from |
|---|---|---|---|
| open sockets | 16 for a connection, two connections | 128 | the `pipes` row |
| TCP connections, listeners among them | 8 | 64 | the pool `buffers` |
| receive and send buffers for each | 4 KiB and 2 KiB | 16 KiB and 16 KiB | the build input that sets the timing |
| UDP sockets | 16 | 32 | the arena |
| calls that wait | 4 for a connection | 256 | the `attachments` row |

(the proposed numbers are supposed)

That is 2 MB for the buffers and about 0.6 MB in the kernel. One program alone
may have 16 connections, and one that opens sockets in a loop is refused
`EMFILE` while others still get theirs. A connection that waits to be accepted
counts against the process whose listener it is.

**Why larger buffers.** With 2 KiB to send from, the second segment is a short
one, and TCP holds a short one back until the first is acknowledged. A peer that
delays its acknowledgment then sets the pace. The window goes to 64 KiB at most
until netstack learns window scaling, which I leave out.

**A small board** keeps today's numbers by stating them.

## 3. How the pieces fit

```text
  a C program              a Saw program           a native program
     musl                      std
  sosposix core              sosstd                     sos
        \                       |                        /
         \    Open "/net/tcp", by namespaced            /  (or straight)
          \                     |                      /
           `---- one connection for each socket ------'
                                |
                 svc-net:  nscore     paths, descriptions, held table
                           sockserve  sockets over nscore's Port    (new)
                           netserve   the interface: DHCP, names, the driver
                           netstack   TCP, UDP, loopback
                                |
                         a network driver
```

`sockserve` is a library with no kernel in it. ttyd is built this way: the core
answers for paths and descriptions, and the process answers `Read`, `Write` and
`Poll` itself.

**The wire.** `nsproto` gains nine ops on a description: `Bind`, `Listen`,
`Accept`, `Connect`, `Shutdown`, `SockName`, `SockOpt`, `Send` and `Recv` (the
two with an address), and `Resolve` on `/net/dns`. It gains the network's error
numbers, by Linux's values, and a kind, `Socket`, which `procproto` takes too.
The backend keeps nothing of a socket but its kind and its flags, so a child is
told nothing more.

**In the backend** three things are new beside the calls: `connect` and `accept`
must be waits that a signal can end, and today such a wait cannot also take the
connection an answer carries (`call_wakeable_conn`, read); a write to a socket
goes on after a short count; and `select`.

## 4. The units

In order. Each is one patch that one person builds and one reviewer reads.
"Red" is a change to the code that a test must notice. N1 to N8 lead to the
shell. No case reaches a network: the peer is the runner's own
(`tools/netpeer`).

**N1. netstack: what a socket asks of TCP.** A listener with an address, a
backlog and a chosen port; a connection whose sending side is closed lives
until its owner closes it; a finished connection with bytes unread, or that a
socket still holds, keeps its place in the table; an accepted connection handed
back; no-delay; a look without taking.
*Tests:* hosted, against a second stack, with the clock given.
*Red:* a SYN from outside to a listener on `127.0.0.1` answered; the 60 seconds
counted from `shutdown`; a place in TIME-WAIT taken over unread bytes; a SYN
past the backlog taken.
*Rests on:* nothing.

**N2. netstack: loopback.** `127.0.0.0/8` and the stack's own address, with and
without an interface.
*Tests:* hosted: TCP and UDP to itself, both ends in one table, a full table, a
large transfer both ways that does not grow the queue without end.
*Red:* a loopback datagram put on the wire; one from the wire that claims
`127.0.0.1` taken.
*Rests on:* N1.

**N3. The wire.** The ops, the address record, the errors and the kind, in
`nsproto` and `procproto`.
*Tests:* hosted: each op both ways, each malformed shape, a kind that crosses a
spawn.
*Red:* an address record cut short that decodes; a port in the wrong byte order.
*Rests on:* nothing.

**N4. `sockserve`.** The hosted core: every op, held calls, the share rule, UDP
with its queue for each socket.
*Tests:* hosted, over `nscore`'s fake: my prototype's scene; every held call
with its claim dropped before, at and after the answer; two clients that read
one socket; each op in each state of a connection; a greedy client beside a new
one; a reset while a read, a write and a poll are held.
*Red:* a held write that took bytes and was dropped; an accepted connection
lost with its answer; a `connect` that a dropped claim aborts; an error reported
twice or never; a UDP `connect` to `0.0.0.0` refused.
*Rests on:* N1, N3.

**N5. `svc-net` serves `/net`.** The mount, `status` and `resolv.conf`, and
serving before there is an address. `sockproto` as before.
*Tests:* a native client on riscv32, arm64 and the flat profile that listens
while the peer connects, in an image whose peer never answers DHCP too; the
stacks and arena measured. The network cases there are, unchanged.
*Red:* a server that waits for its address; the process that ends while the
mount stands.
*Rests on:* N4.

**N6. The backend.** The calls of question 7, the wakeable `connect` and
`accept`, `select`.
*Tests:* hosted over the fake server. In a guest a C program, `posix/tests/net`,
against the peer: a client, a listener, a socket passed to a child and used by
both, `dup`, close-on-exec, a `poll` of a socket and a pipe where either may
come first, an alarm that cuts each waiting call short, `shutdown` and the rest
read to its end. The trap counts in `posix_ipc_costs`.
*Red:* a signal that loses an accepted connection; the listener left open in a
child; `SIGPIPE` with `MSG_NOSIGNAL`; a `poll` that asks only the pipe.
*Rests on:* N5.

**N7. A signal to one group.** The request in `procproto`, `procd` and ttyd.
*Tests:* hosted in `procserve`. In a guest: `^C` ends the front command and not
one in another session; the terminal's cases as before.
*Red:* the group read as everyone.
*Rests on:* nothing.

**N8. The shell over the network.** The change to `netcat`, the two commands in
an image, `--forward` for `product.py run`, and a peer script that connects to
the guest, types lines and logs what comes back, whatever segments it came in.
*Tests:* **the owner's case.** A script starts the listener, says its pid and
becomes a program that reads the console for ever and refuses `SIGINT`. The peer
connects, runs `echo`, a pipeline and a missing command whose error it must
see, and then `kill -9`. The case ends when `procd` says that program has ended.
A second case makes two connections at once, and one makes forty, one after
another, with no zombie left at the end but the last.
*Red:* `-E` left out; the child's `posix_spawn` that keeps the listener; `^C`
that reaches the listener.
*By hand:* the command of the first page from the Mac's `nc`.
*Rests on:* N6, N7.

**N9. Names.** The overlay of `resolvconf.c`, `/net/dns`, `/etc/hosts` in the
image, `wget` and `host` as tests.
*Tests:* the peer's DNS server: a name, one that does not exist, one in
`/etc/hosts`, a server that never answers. musl's order for a listener's two
addresses. `functional.socket` turns green.
*Red:* the static address used after DHCP gave another.
*Rests on:* N2, N6.

**N10. Sizes.** Tables by rows and buffers from a pool (question 9).
*Tests:* hosted at 8 and at 64 connections; an image whose row is too short
stops by its name; a greedy program beside another in a guest. 1 MB each way
through the peer.
*Red:* the buffer length assumed in one place.
*Rests on:* N5.

**N11. `std.net`.** The seams of question 8 in `sosstd`.
*Tests:* one program built for the host and for arm64, with the same output:
two tasks on two connections, a cancelled read whose byte the next one gets, a
connect that times out. sawlang's network tests in the shard on demand.
*Red:* a refused `Poll` reported as ready; a cancelled connect left open.
*Rests on:* N2, N9, and units S6 and S8 of `SO:std-on-sawos`.

**N12. Local pairs.** `MakePair` in `piped`: two ends, each both read and
written. For `socketpair` and `TcpStream.pair`, which 53 files of sawlang's
tests use.
*Tests:* hosted in `pipeserve`; the pair across a spawn.
*Red:* an end that reads its own bytes; the end of one direction that ends both.
*Rests on:* nothing. It needs no network.

**N13. `sockproto` retired,** if you decide so. The test clients move, and the
ESP32-S3's memory and speed are measured before and after. If they are worse,
the unit ends there.
*Rests on:* N5, N10.

**At once:** N1, N3, N7 and N12 rest on nothing and touch different files. N2
can come at any time before N9.

## 5. By hand, on a real network

What the gate's peer cannot show, to be run once after N9 and again after N10:

- the Mac's `nc` and a browser against the guest, by QEMU's user network;
- `wget` of a file of some megabytes from the Mac, its checksum compared;
- a transfer left idle for an hour;
- the Mac's network going away in the middle, and coming back;
- the same from the ESP32-S3's radio, if N13 goes ahead.

## 6. Left out on purpose

- **IPv6, window scaling, selective acknowledgment.** Each is netstack's own
  matter, and nothing above it changes.
- **Named Unix-domain sockets, and passing descriptors through a socket.**
- **Raw and ICMP sockets, `ping` and multicast.**
- **`epoll`.** Nothing we run asks for it.
- **TLS, ssh and pseudo-terminals.** SO-374 and SO-373.
- **A firewall, or ports that only some programs may take.** There is one user.
- **A second network interface.**
- **A network server that is restarted.** Its end stops the machine, as every
  server's does.

## 7. What could be wrong

- **The prototype met only a fake transport and our own stack.** In the gate our
  TCP speaks to the runner's peer, for short exchanges. It has met the real
  internet once that I found: a small HTTP request over the ESP32-S3's radio
  (SO-250). I found no long transfer, and none through QEMU's user network.
- **`netcat` was read and not run here.** So were toysh reading its script from
  a socket, and `setsid` under it. I expect one or two more surprises such as
  that of question 5.
- **The timing is this Mac's** and has no kernel in it. A call into the kernel
  costs more under an emulator that translates code. Since A makes one or two
  more for each 8 KiB, the balance there could be closer. It would not change
  the recommendation, which rests on the child.
- **A program that computes without end** shares the processor with the
  listener, by turns. The shell answers late, but it answers (supposed). A
  program that takes all memory keeps new connections from getting a shell.
- **`svc-net` grows** by the namespace code and `sockserve`, some 35 KB
  (supposed: 25 KB is ttyd's, and the prototype's core is 6 KB without UDP). On
  the ESP32-S3 that is flash, and it stays unused until a mount or N13.
- **N4 is the largest unit.** If it cannot be read in one sitting, UDP is the
  part to take out into a patch of its own.
- **The order with `SO:std-on-sawos`.** Its S5 and N3 both add to `nsproto`.
  Whichever comes second rebases.

## Appendix A. How the numbers were made

- **Compiler:** the tree's pin, sawc 0.32.4 (`6151c447`), hosted, on this Mac.
  The packages are copies of the tree's. netstack has one function added, which
  says whether a listener has a connection waiting, and `nsproto` has the ops.
- **8 KiB:** 20,000 rounds, three runs. *Ring:* four slots of 2,048 bytes
  through `pktring`'s `send`, `publish`, `receive` and `release`, with the
  copies `sock-client` and `netserve` make at each end. *Areas:* two copies of
  4,096 bytes by words, as the kernel's, then `nscore`'s `copy_bytes` into one
  buffer (the larger number), or straight into it (the smaller). *Stack:*
  the sender's `tcp_write` and its handling of acknowledgments, over 2,000
  rounds.
- **Sizes** by `sizeof` on a 64-bit target, in bytes: a TCP connection 6,568, of
  which 6,144 are buffers; `netserve`'s state for one `sockproto` connection
  3,288 and 7,488; a description 296; a held request 320. The kernel's
  connection, 4,536, and attachment, 72, are from `SO:server-limits`. A ring of
  four slots each way is 16 KiB of slots and a page for its header.
- **Code** at `-Oz` for arm64: `sockcore` 5,696 bytes, `netstack` 26,964,
  `netserve`'s server, `sockproto`'s front end included, 17,168. `nscore` is
  25,060 in ttyd's linked image.
- **musl's order:** `lookup_name.c` with `socket` refusing IPv6 and `connect` to
  `0.0.0.0` first refused and then allowed. Refused, IPv6 comes first; allowed,
  IPv4.
