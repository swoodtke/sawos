# Sockets for the programs that run on sawos

A design for the owner's decision (SO-346). Nothing in the tree is built or
changed. Written against sawos main at `2b42cdeb3` and sawlang v0.36.0
(`dd1ee54c`).

*Revision 2* answers the review. New: what happens after the last `close`, after
a reset and after a lost address (question 10); no byte goes to TCP before its
answer has landed (question 1); a listener's places are promised, so the shell
can still be reached when other programs have gone wrong (question 4); the way
out of the guest is closed while the way in is open (question 4); a segment
waits for the driver's room (question 9). The units are split and ordered again,
and keep their names.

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

**What it costs.** The kernel does not change. It is eleven patches to the shell
above, beside SO-395, and five more for names, sizes, Saw programs, local pairs
and the end of the old protocol. A TCP socket holds about 11.5 KB on arm64 with
today's buffers, and 38 KB with the buffers I propose.

**Ruled, Dec 24:** the owner approved all seven as recommended, the guest's way
out closed while the way in is open among them. Question 2 stands in place of
the ruling of Nov 24 once the new form is measured on the ESP32-S3.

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
   console must stop ending every program, which it does today (SO-395). And the
   command needs `-E`, or errors go to the console, and `setsid`, or `^C` ends
   it. The way in has no password, so **the guest's way out is closed while it
   is open,** unless a second option says otherwise. If it were not, whoever
   gets the shell would also reach everything that listens on the Mac's
   `127.0.0.1`.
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
  that passes (ran). It has no UDP, no share rule and no process around it, and
  it takes and gives bytes before its answer has landed, which question 1 now
  forbids.
- **A timing of 8 KiB** through the ring and through lent areas (question 1).
- **musl's address ordering**, its own `lookup_name.c` over stand-ins for three
  system calls (question 5).
- **Today's `netstack` against itself,** for what the review found: what comes
  after a close, a table of closed connections, the order of `accept`, a reset,
  and larger buffers over eight slots (questions 9 and 10). Each finding holds.

What reading showed, which the rest rests on:

- **`^C` at the console reaches every process but the shell at the prompt.**
  ttyd's foreground group is 1, and `Kill` spells group 1 as -1, which means
  "everyone" (`kill_group` in `drivers/svc-tty`, `kill_op` in `procserve`). This
  is SO-395 now. A listener in the background dies with the first `^C`, in its
  own session or not. It cannot ignore the signal, since every toybox command
  sets all signals to their default as it starts (`main.c`).
- **`netcat -L sh` leaves the shell's standard error where it was.** Only `-E`
  sends it to the socket. The comment on SO-346 has it otherwise.
- **`netcat` starts its child with `vfork`,** which our toybox patch does not
  cover there, and it never waits for a child.
- **netstack is short of a dozen things** a socket needs (units N1a and N1b).
  Two of the worst: a connection that has closed its sending side is dropped
  after 60 seconds (`FIN_WAIT_2_MS`), whatever is still arriving; and one whose
  owner is gone can stay for ever (question 10).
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

**Four rules that go with it:**

- **Nothing moves until the answer has landed.** For a `Write` or a `Send` the
  server copies the bytes to a buffer of its own, answers with the count, and
  gives them to TCP only if the answer landed. For a `Read` it looks at the
  bytes without taking them, copies them out, answers, and takes them only then.
  Otherwise a signal that wakes the client just before the answer leaves the
  bytes sent and the call unanswered, and under `SA_RESTART` the backend sends
  the same write again. I ran that against `pipeserve`: one write of 1,000 bytes
  left 2,000 in the pipe. Pipes are safe only because no signal wakes their
  writes, and a socket's must be woken.
- **A write that waits has taken nothing.** When there is room it takes what
  fits and says how much, and the backend sends the rest. In the prototype 8 KiB
  into a send buffer of 2 KiB took five calls.
- **An accepted connection whose answer does not land goes back** to the head of
  the queue. `sockproto` resets it instead. A listener with an alarm would
  otherwise lose a client now and then. There is no queue today: `accept` takes
  the lowest place in the table, and gave me the later of two clients first
  (ran). N1a makes one, in the order the handshakes ended.
- **A cut-short `connect` goes on by itself,** as POSIX has it, and a second
  `connect` waits for the same one.

**How the server knows.** `reply` itself says so. It answers `Ok`, or
`PeerClosed` when the client had let its claim go. The client that gives up
looks and lets go in one step (`Resolve` with `GiveUp`), so an answer is either
delivered to it or refused to the server, and never both (read, spec §2.1).
`pipeserve`'s reads rest on this already (`reply_landed`). **It costs no kernel
call**, and no copy, since the bytes pass through a buffer of the server's in
any case. What must be decided before the answer is whether TCP will take the
bytes: the room, the state and, for a datagram, its address and length. One
thread serves everything, so nothing changes between the look and the taking. A
datagram the driver then has no room for is lost and counted, as datagrams may
be.

**To change later:** the protocol's words are ours alone, and can change with
one patch. The form cannot. From A to B, every server of descriptors, the spawn
and both runtimes would change. A faster path for one process that shares its
socket with nobody could be added beside A and nothing taken back.

### 2. What becomes of `sockproto`

You ruled on Nov 24 that an application has one `sockproto` connection with its
sockets named inside, because a connection costs kernel memory that the ESP32-S3
is short of. **That reason holds.** There a connection is 3.7 KB of the kernel's
own memory. Eight sockets are one connection by `sockproto`, and 30 KB as open
files, and use up most of that board's pipes. What the new form saves is other
memory: 16 KB of ring in the program and some 10 KB in `svc-net`, which can lie
in PSRAM. So for that board the question is which memory is the scarcer, and
whether its programs want eight sockets or two.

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
piece in `posix/toybox/patches/spawn.patch`, of about 25 lines (supposed):

- where it forks, a `posix_spawn` with the socket as fds 0, 1 and, with `-E`, 2,
  and a look for children that have ended;
- after an `accept` or a spawn that fails, a line, a pause of a second and the
  next turn, so that an error that stays does not spin. Today any
  error there ends `netcat` (`perror_exit`, read), and with it the way in;
- keep-alive on each connection.

The other way, a listener of our own in Saw, waits for `std` on sawos and would
come with sawbox.

**The command.** `setsid netcat -E -L -p 2323 sh &`

- **`-E`**: without it every error, and `sh`'s own complaints, go to the
  console.
- **`setsid`**: toysh gives a background command no group of its own, so it is
  in the shell's group, which `^C` is for. The `setsid` of toybox needs no
  change here, since a background command leads no group (read).
- **`&`**: the prompt comes back.

**`^C` must reach one group.** That is SO-395: a request that names a group by
its number, which `Kill` cannot do for group 1. Then `setsid` keeps the listener
out.

**And pid 1, which leads group 1?** Today it is spared by name. *Recommended,
for SO-395 to settle: as on Linux, a signal that pid 1 has not asked for does
nothing to it.* It gets the signals it has a handler for, and one whose default
would end it is dropped by its own backend, which knows both facts. Then `^C` at
a script or a program that is the first process does not end the machine's
session, a shell there still sees it, and `kill -9 1` still ends it. The case:
`^C` at a first process with a handler, and at one without, which lives on.

**What the shell needs once it is there:** `svc-net`, the driver, `procd`,
`namespaced` and imagefs. Not the console, ttyd or its ring. `kill` is one of
the commands toysh runs itself (`TOYFLAG_MAYFORK`, read), so a shell that is
already connected can end a program even when no process can be made. A new
connection needs one.

**The way in must hold when a few programs have gone wrong,** since that is what
it is for. By the share rule alone it would not. Four programs that take all
they are granted hold 30 of 64 places, and the listener is then refused its next
connection (counted with the rule). So:

- **A listener takes two places when it is made:** its own, and one set aside
  for the next connection, with an open socket for it. `listen` says so if it
  cannot.
- **A process that listens is promised four places,** and as many open sockets,
  while any are left: the listener, the one set aside and two connections. The
  others can then no longer shut it out by taking more. It would need some
  thirty processes with a socket each, or nine that listen.
- **An `accept` that finds no place waits** for one, as it waits for a client.
  Only one that asked not to wait is told `EAGAIN`.
- **A connection whose peer has vanished ends in a minute.** Keep-alive is two
  hours by default. `netcat` sets 30 seconds, then three probes 10 seconds apart
  (`TCP_KEEPIDLE` and its two companions, which N1b adds).

What it does not cover: a full process table or no memory left, where the spawn
of the new shell is refused. SO-369 keeps four places for the children of pid 1,
and these are `netcat`'s children. A shell opened beforehand can still `kill`.

**What it does not have:** a prompt (use `sh -i`), line editing, `^C`, and an
end to what runs there when the connection drops. Those are SO-373's.

**Who can reach it.** No image starts it. The guest sees only what QEMU passes
on, and I propose two options for a product's `run`:

- **`--forward 2323`** passes one port of the Mac's `127.0.0.1` to the guest.
  Without it the image has no way in. The guest's own way out is closed: QEMU's
  `restrict=on`, which by its manual leaves a forwarded port open (not run).
- **`--outward`** opens the way out, for a guest that is to call a server. With
  both, the shell is reachable and can call out, and you have said so twice.

While the way in is open, any program on the Mac can use that shell, a web
page's request included, if the browser lets it reach that port (supposed).
There is no password. The guest holds nothing of yours. But with its way out
open it reaches, at `10.0.2.2`, everything that listens on the Mac's
`127.0.0.1`, and the local network beyond. That is why the two are apart.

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
| `accept`, `accept4` | the client that has waited longest; held until there is one and a place for it. It can be cut short by a signal, and gives the peer's address |
| `connect` | held until it is made or fails: `ECONNREFUSED`, `EHOSTUNREACH`, `ETIMEDOUT`, `ENETUNREACH`, or `ENOBUFS` with no place left. Non-blocking: `EINPROGRESS`, then `POLLOUT`. On UDP it sets the peer |
| `read`, `write`, `readv`, `writev` | as a pipe's. 0 at the peer's end; `EPIPE` and `SIGPIPE` once we have closed our side. After a reset, question 10 |
| `send`, `recv`, `sendto`, `recvfrom`, `sendmsg`, `recvmsg` | `MSG_PEEK`, `MSG_DONTWAIT`, `MSG_NOSIGNAL`, `MSG_TRUNC`, `MSG_WAITALL`. Another flag, or control data to send, `EOPNOTSUPP` |
| `shutdown` | sending, receiving, or both |
| `getsockname`, `getpeername` | from the server |
| `getsockopt` | `SO_ERROR` (read and cleared), `SO_TYPE`, `SO_ACCEPTCONN`, buffer sizes, and what can be set |
| `setsockopt` | acts: `SO_KEEPALIVE`, `TCP_NODELAY`, `SO_RCVTIMEO`, `SO_SNDTIMEO`, `TCP_KEEPIDLE`, `TCP_KEEPINTVL`, `TCP_KEEPCNT`. Accepted, since it is always so here: `SO_REUSEADDR`. Another: `ENOPROTOOPT` |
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
one each. A cancelled wait leaves its question at the server until something
comes or the socket is closed, so a socket can hold two with nobody waiting.
Question 9's table has room for that.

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
network) once the image is run with `--outward`, and a slow model's answer is a
held `Poll`. TLS is its own matter.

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
| calls that wait | 4 for a connection | 512 | the `attachments` and `handles` rows |
| slots to and from the driver | 8 | 32 | the same build input |

(the proposed numbers are supposed)

That is 2 MB for the buffers, about 0.6 MB in the kernel, 0.2 MB for the waiting
calls and 128 KB for the driver's ring. One program alone may have 16 places for
connections, two of them for a listener, and 32 sockets. One that opens sockets
in a loop is refused `EMFILE` while others still get theirs. A connection that
waits to be accepted counts against the process whose listener it is.

**Calls that wait** are 512 and not 256, since a Saw program can leave two
questions with each socket. All 128 sockets could do so and half the table be
left. One program with its 32 sockets then holds 64 of the 128 it may have.

**Why larger buffers.** With 2 KiB to send from, the second segment is a short
one, and TCP holds a short one back until the first is acknowledged. A peer that
delays its acknowledgment then sets the pace. The window goes to 64 KiB at most
until netstack learns window scaling, which I leave out.

**Larger buffers alone would be slower.** A burst of 16 KiB is 11 segments, the
driver has 8 slots, a frame that finds none is dropped, and TCP waits a second
to send it again. I ran the review's model, 800,000 bytes asked for 16,000 at a
time, with the driver taking one turn a millisecond:

| buffers | slots | time | dropped |
|---|---|---|---|
| today's | 8 | 0.5 s | 0 |
| 16 KiB | 8 | 10.2 s | 20 |
| 16 KiB | 32 | 0.15 s | 0 |
| 16 KiB, a segment waits for a slot | 8 | 0.15 s | 0 |

So a segment that has no slot stays with its connection until the driver gives
one back. It is a few lines, since netstack keeps what its outbox refuses
already. The ring grows as well, for what arrives: there it is the driver that
drops, and the peer that waits.

**A small board** keeps today's numbers by stating them.

### 10. How a connection ends

**After the last `close`.** Today (ran): bytes that come then are acknowledged
into a buffer nobody can read, so the sender believes they arrived. A connection
closed with bytes unsent, to a peer whose window stays shut, is still there a
day later. And seven connects, each closed at once, to a peer that does not
close fill the table beside one listener. No program holds these, so the share
rule does not see them. Instead:

- **Bytes that come after the last close are answered with a reset,** and so is
  a close that leaves bytes unread. The sender learns that nobody took them.
- **A closed connection has 60 seconds in all** to send what is left and be
  acknowledged, whatever its peer does. Then it is reset. Only 16 KiB can be
  left, so a peer that takes them at all has time. Shutting down one direction
  is no close: that connection lives as long as its socket.
- **It counts against nobody, and it is in nobody's way.** Its place counts as
  free, and a new connection that finds no other takes the one closed longest
  ago: first of those in TIME-WAIT, then of those whose every byte is
  acknowledged, for which nothing is lost, and last of those with bytes unsent.
  That last one can lose data, and is counted in `/net/status`. Linux does the
  same past a limit (supposed). Only a `connect` of our own may take that last
  kind. A SYN from outside is dropped then, which costs its sender a second, so
  that a stranger cannot cut short what we still have to send.

*The other way* was to count a closed connection against the process that closed
it. But a loop in a shell is a new process each time, which is gone by then, and
one program would be refused for a peer's slowness.

**After a reset.** What had arrived can still be read, as on the Mac (ran by
the reviewer) and on Linux (supposed). Today it is lost (ran). Then the reset is told once, as
`ECONNRESET`, to whichever comes first: a read, a write or `SO_ERROR`. After
that a read answers 0, and a write `EPIPE` with `SIGPIPE`. So `yes` in a shell
whose connection is gone ends. A connection given up for want of an answer does
the same with `ETIMEDOUT`. An error is spent only by an answer that landed. The
socket keeps the error itself and gives its place back, once nothing is left to
read.

**A `connect` that nobody answers.** Neither a machine that is off nor an ICMP
"unreachable" reaches TCP today, so it is the whole limit, three minutes.
Instead: an address on the local network that does not answer ARP is
`EHOSTUNREACH` after the three seconds that netstack asks for. An ICMP
"unreachable" ends a connection that is not made yet, a closed port's as
`ECONNREFUSED`. Once made, a connection is not ended by one, since anyone can
send it. A machine that is off beyond the router still takes the three minutes,
as it takes about two on Linux (supposed).

**When the interface loses its address,** or its driver, `svc-net` today aborts
every connection and every listener (`abort_all`, read). The listener of the
shell would end with a lease. Instead only the connections from the lost address
end, with `ENETDOWN`. Listeners stay, a held `accept` goes on waiting, and what
runs on `127.0.0.1` is not touched.

**To change later:** each is a rule inside netstack or `sockserve`. The numbers
are constants.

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
numbers, by Linux's values, a kind, `Socket`, which `procproto` takes too, and
the pipe service's `MakePair`. The backend keeps nothing of a socket but its
kind and its flags, so a child is told nothing more.

**In the backend** three things are new beside the calls: `connect` and `accept`
must be waits that a signal can end, and today such a wait cannot also take the
connection an answer carries (`call_wakeable_conn`, read); a write to a socket
can be ended by a signal, and goes on after a short count; and `select`.

## 4. The units

In the order to build them. The names are those of the first revision, since
other documents use them. Each is one patch that one person builds and one
reviewer reads. "Red" is a change to the code that a test must notice. The first
eleven, with SO-395, lead to the shell.

**N1a. netstack: how a connection begins.** A listener with an address, a
backlog that counts half-made connections, a chosen port, and a queue in order
of arrival; an accepted connection handed back to its head; `EHOSTUNREACH` from
ARP and from ICMP.
*Tests:* hosted, against a second stack, with the clock given.
*Red:* a SYN from outside to a listener on `127.0.0.1` answered; the later of
two clients first, once a lower place is free; a SYN past the backlog taken; an
ICMP that ends a connection already made.
*Rests on:* nothing.

**N1b. netstack: how it goes on and ends.** Question 10's rules for a close, a
reset and a lost address; a look at received bytes without taking them;
no-delay; the times of keep-alive.
*Tests:* hosted: bytes after the last close; a window that stays shut; a loop of
connect and close beside a listener, and a peer that never closes; a reset with
bytes unread; an address taken away under a listener.
*Red:* the 60 seconds counted from `shutdown`; a closed connection's place
refused to a new one; one with bytes unsent given up before one with none; bytes
lost with a reset.
*Rests on:* N1a.

**N3. The wire.** The ops, `MakePair` among them, the address record, the errors
and the kind, in `nsproto` and `procproto`. A new kind and new errors do not
build without arms in the backend, which are here too: `stat_of`, `dtype_of`,
`errno_of`, the core's `Errno`, and its two tables of C numbers.
*Tests:* hosted: each op both ways, each malformed shape, a kind that crosses a
spawn, each new error to its Linux number.
*Red:* an address record cut short that decodes; a port in the wrong byte order.
*Rests on:* nothing. S5 of `SO:std-on-sawos` also edits `nsproto`, and whichever
comes second rebases.

**N4a. `sockserve`: TCP.** The hosted core: the ops, held calls, the share rule
with a listener's promise.
*Tests:* hosted, over `nscore`'s fake: my prototype's scene; every call with its
claim dropped before, at and after the answer; two clients that read one socket;
each op in each state of a connection; four greedy clients and then a listener's
first two connections; a reset while a read, a write and a poll are held.
*Red:* **a write that found room, whose answer did not land, sent all the
same;** the same of a held one; a read that took bytes nobody got; an accepted
connection lost with its answer; a `connect` that a dropped claim aborts; an
error told twice or never; an `accept` with no place that answers an error.
*Rests on:* N1b, N3.

**N5. `svc-net` serves `/net`.** The mount, `status` and `resolv.conf`, serving
before there is an address and after it is lost. `sockproto` as before.
*Tests:* a native client on riscv32, arm64 and the flat profile that listens
while the peer connects; the same in an image whose peer never answers DHCP, and
in one whose peer refuses to renew a short lease while an `accept` is held,
which the peer connects to after a new one; the stacks and arena measured. The
network cases there are, unchanged.
*Red:* a server that waits for its address; a lost lease that ends the listener;
the process that ends while the mount stands.
*Rests on:* N4a.

**N10. Sizes.** Tables by rows, buffers from a pool, the driver's slots, and the
segment that waits for one (question 9). It comes before any POSIX program: with
today's 8 places the share rule grants one program 2, and a listener with its
place and a client need 3.
*Tests:* hosted at 8 and at 64 connections; an image whose row is too short
stops by its name; the model of question 9, with **no frame dropped for want of
a slot**, by netstack's own count (`TxFull`) and not by time.
*Red:* the buffer length assumed in one place; a segment dropped where it could
wait; one that waits and is never sent, when the driver's slot comes back with
nothing else to do.
*Rests on:* N5.

**N6a. The backend: TCP and signals.** `socket` to `getpeername`, `read` and
`write`, `poll`, the options; the wakeable `connect`, `accept` and `write`.
*Tests:* hosted over the fake server. In a guest a C program, `posix/tests/net`,
against the peer: a client, a listener, a socket passed to a child and used by
both, `dup`, close-on-exec, a `poll` of a socket and a pipe where either may
come first, an alarm that cuts each waiting call short, with and without
`SA_RESTART`, `shutdown` and the rest read to its end. The trap counts in
`posix_ipc_costs`.
*Red:* a write sent twice under `SA_RESTART`; a signal that loses an accepted
connection; the listener left open in a child; a `poll` that asks only the pipe.
*Rests on:* N5, N10.

**N4b. `sockserve`: UDP.** Its ops, and a queue for each socket.
*Tests:* hosted, as N4a.
*Red:* a UDP `connect` to `0.0.0.0` refused; a datagram too long answered with a
count.
*Rests on:* N4a.

**N6b. The backend: UDP, the message calls and `select`.** `sendto`, `recvfrom`,
`sendmsg`, `recvmsg`, their flags, and `select`.
*Tests:* as N6a. musl's order for a listener's two addresses.
*Red:* `SIGPIPE` with `MSG_NOSIGNAL`; a cut datagram not said to be cut.
*Rests on:* N4b, N6a.

**N14. The runner's way in.** `tools/netpeer` serves one connection, dials one
and never sends a segment again. To teach it more would be to write a second
TCP. So a case can be given QEMU's user network in place of the peer, its way
out closed, with one port of `127.0.0.1` forwarded: the runner is the client,
over the Mac's own TCP. QEMU here has that backend (`-netdev help`, ran).
`product.py run` gains `--forward` and `--outward` on the same code. The peer
stays for what a well-behaved TCP never does: a refused lease, a reset at a
chosen moment, silence.
*Tests:* a native listener that echoes, two clients at once, and 1 MB each way,
its digest compared. The guest cannot reach a port the runner listens on, and
with `--outward` it can.
*Red:* the way out left open; a client that takes the first answer for the
whole.
*Rests on:* N10.

**N7** is SO-395, which carries it. It rests on nothing.

**N8. The shell over the network.** The change to `netcat`, and `netcat` and
`setsid` in an image.
*Tests:* **the owner's case.** A script starts the listener, says its pid and
becomes a program that reads the console for ever and refuses `SIGINT`. The
runner connects, runs `echo`, a pipeline and a missing command whose error it
must see, and then `kill -9`. The case ends when `procd` says that program has
ended. Others: two connections at once; forty, one after another, with no zombie
left at the end but the last; four programs that take every socket they can, and
then a connection; `^C` at the console, and then a connection.
*Red:* `-E` left out; the child's `posix_spawn` that keeps the listener; a
refused `accept` that ends `netcat`; the promise to a listener taken out.
*By hand:* the command of the first page from the Mac's `nc`.
*Rests on:* N6b, N14, SO-395.

**N2. netstack: loopback.** `127.0.0.0/8` and the stack's own address, with and
without an interface.
*Tests:* hosted: TCP and UDP to itself, both ends in one table, a full table, a
large transfer both ways that does not grow the queue without end, a lease lost
under a local connection.
*Red:* a loopback datagram put on the wire; one from the wire that claims
`127.0.0.1` taken.
*Rests on:* N1b.

**N9. Names.** The overlay of `resolvconf.c`, `/net/dns`, `/etc/hosts` in the
image, `wget` and `host` as tests.
*Tests:* the peer's DNS server: a name, one that does not exist, one in
`/etc/hosts`, a server that never answers. `functional.socket` turns green.
*Red:* the static address used after DHCP gave another.
*Rests on:* N2, N6b.

**N12. Local pairs.** `MakePair` in `piped`: two ends, each both read and
written. For `socketpair` and `TcpStream.pair`, which 53 files of sawlang's
tests use.
*Tests:* hosted in `pipeserve`; the pair across a spawn.
*Red:* an end that reads its own bytes; the end of one direction that ends both.
*Rests on:* N3. It needs no network.

**N11. `std.net`.** The seams of question 8 in `sosstd`.
*Tests:* one program built for the host and for arm64, with the same output:
two tasks on two connections, a cancelled read whose byte the next one gets, a
connect that times out; every one of a program's sockets with two questions left
at the server, and then one more wait. sawlang's network tests in the shard on
demand.
*Red:* a refused `Poll` reported as ready; a cancelled connect left open.
*Rests on:* N9, N12, and units S5, S6 and S8 of `SO:std-on-sawos`.

**N13. `sockproto` retired,** if you decide so. The test clients move, and the
ESP32-S3's memory, the kernel's and the processes' apart, and its speed are
measured before and after. If they are worse, the unit ends there.
*Rests on:* N10.

**Side by side:** N1a, N3 and SO-395 can start at once, in different files. N12
follows N3, and N2 follows N1b, at any time.

## 5. By hand, on a real network

What the gate cannot show, to be run once after N9, with `--outward`:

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
- **The rules of question 10 are not built.** That today's stack does what they
  mend was run, and of the mending only the segment that waits for a slot. N1b
  is where our TCP can be made worse, and its tests need the most care.
- **QEMU's `restrict=on` was not run.** N14's test that the guest cannot call
  out is what says it does what its manual says.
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
- **N1b, N4a and N6a are the large units.** If one cannot be read in one
  sitting, the options and the keep-alive times are what to take out.

## Appendix A. How the numbers were made

- **Compiler:** sawc 0.32.4 (`6151c447`), the tree's pin at the first revision,
  and 0.36.0 for what the second one ran. Hosted, on this Mac.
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
- **The stack's faults:** two of our stacks, frames carried between them in
  turns of a millisecond, each send of the driver's bounded by its slots. The
  larger buffers are the two constants changed to 16,384. For the segment that
  waits, the sink says how many frames it has room for, and `send_tcp` leaves
  its outbox alone when there is none.
- **The write sent twice:** `pipeserve`'s core over `nscore`'s fake, the claim
  dropped as the server replies, and the same request again.
- **musl's order:** `lookup_name.c` with `socket` refusing IPv6 and `connect` to
  `0.0.0.0` first refused and then allowed. Refused, IPv6 comes first; allowed,
  IPv4.
