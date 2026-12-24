# The servers' limits and fairness

Approved by the owner on Dec 22, but for question 7 (Section 9). It answers
SO-345 and carries out ruling 21 of SO:m6-posix (Section 8), and is to be
built before M6's U21. Written against main at `2132f2fd7`. SO-337 and SO-338
are taken as done. A server that dies, and restarting one, are out of scope
(ruling 20).

The issue's seven questions are answered in Sections 3 and 5 (what scripts
need), 4.1 and 4.3 (what a client is owed), 4.2 (the namespace connection), 6
(where limits live), 4.4 (turns), 7 (the kernel), and 8 and 9 (units and
rulings).

*Revision 2* answers the review of r1: the share rule keeps places back for
newcomers (4.3), a full mount connection holds a lookup and does not fail it
(4.2), a refused `Serve` fails the spawn (4.2), K8 is written out to be built
from (Section 7), and the terminal is a question (Section 9).

The case for the design is Sections 1, 4 and 9. Sections 5 to 8 and the
appendices are what the units are built from.

## 1. Summary

**What is wrong.** One client can stall every path lookup, fill a file
server's tables, or, on two cores, keep a server from ever looking at anyone
else. All of the issue's findings hold (Section 2). Two things are worse than
it says:

- **Bounding what a server holds cannot save the shared namespace
  connection.** A ring slot is taken until its client has let go of the
  answer. A client that posts sixteen `stat`s and never collects the answers
  fills the ring though every server answered at once.
- **An ordinary script meets a limit no attack is needed for.** toysh leaves
  the shells of `$( )` unreaped for as long as a `for` loop runs, and `procd`
  counts zombies as processes, so a loop with about fifty substitutions ends
  in `EAGAIN`. Copying a directory of 100 files overruns tmpfs's inodes.

**What I recommend.**

1. **Every POSIX process gets a connection of its own to `namespaced` and to
   `piped`.** `procd` makes both when it makes the process, as it already
   makes the process's connection to `procd`. An `open`, a `read` and a
   `stat` cost no trap more. A spawn costs its parent one trap less and the
   servers thirteen more.
2. **One rule shares every table: half of it is kept for clients that hold
   nothing there, and the other half goes to whoever holds fewer than are left
   of it.** One greedy process stops at a quarter, however many there are every
   living process can have one place, and the rule is one comparison with no
   number to choose.
3. **The limits are rows the image already states** (`pipes`, `attachments`,
   `handles`, a pool's `len`), and each server makes its tables that long at
   its start. The numbers go up (Section 5): 512 open files in tmpfs instead
   of 16, 128 pipes instead of 8, 16 MiB of `/tmp` instead of 1.
4. **The kernel's Waiter delivers what is ready in the order it became so.**
   Today a wait walks every attachment from the newest, at about 150
   instructions each, and delivers the first ready one. A ready list gives
   every server and every driver turns, for no trap, and a wait, an open, a
   close and a held request then cost nearly the same with 5 files open and with
   500. Without that the longer tables would be a way to slow everyone. I have
   built it in scratch, and every case I ran on it passes.
5. **Zombies are counted apart from processes**, in 16 bytes each, with room
   for 16,384.

**What it costs.** On the arm64 POSIX image, about 9 MB more of the kernel's
memory (2.4 MB of it page tables for more processes) and 25 MB of the 480 MB
that processes have, nearly all of it `/tmp` and pipe buffers. Small boards
pay about 2 KB of kernel memory, a declaration's rows stay as they are, and a
server's own memory there goes down (Section 6).

**What it asks.** One kernel change and one kernel number (Section 7), six
units of work and one of cases (Section 8), and seven rulings (Section 9).

## 2. The findings, checked

I read each at `94c31a748` and at main, and probed what a probe could settle
(Appendix A). All hold.

| finding | verdict |
|---|---|
| One client can stall every path lookup | **Holds, and does not need a server to hold anything.** `alloc_exchange` (`kernel/core/objects.saw`) finds a slot only once the exchange has settled, and an answered exchange settles when the client lets go of its claim. Probed: with sixteen posts each taken and answered as it came, the seventeenth is refused, and it goes once one claim is let go |
| One client can take a file server's tables | **Holds.** `OB_SLOTS` is 40; the core's tables can hold 80 (32 requests, 16 transfers, 16 pieces, 16 lookups). When the 40 are gone `SosPort.admit` drops the next request, whoever sent it, and its client reads `EIO`. Three descriptions are enough. Sixteen transfers opened on one description take the whole transfer table, and then every read or write over 8 KiB in the system answers `EAGAIN`. `MAX_GATES` (16 files locked at once) is a third such table |
| The limits are small and the system's | **Holds.** tmpfs and imagefs keep 16 open descriptions, devfs 7 (its `pipes` row is 8), `piped` 8 pipes. `MAX_DESCS` (32) can never be reached. A full server answers `EMFILE`, which tells a program that its own table is full |
| Failing late | **Holds**, for `O_CREAT` too: the file is made and the open answers `EMFILE`, so a second try with `O_EXCL` answers `EEXIST` |
| The Waiter delivers the newest first | **Holds, and reaches the drivers.** The UART, network and GPIO drivers attach their interrupt first and their clients' connection after it, so a client that never pauses is looked at before the device. `procd`'s case for it is `procd_fair` |
| `procd`'s cost for a message grows with the processes | **Holds.** `ended_kids` makes one `death()` trap for each live process, before every request |

**Found beside them.**

- **The shared connection to `piped` has the same fault.** Sixteen
  uncollected `MakePipe`s stop every `|` in the system.
- **A blocking `read` can answer `EAGAIN`.** `piped`, ttyd and the file
  servers answer it when a table of held requests is full, and a program that
  asked to block takes it for an error.
- **An image counts after it is dropped.** A server keeps 8 images and may
  own 10 or 12. A client that keeps the `Memory` of an image the server has
  replaced keeps it on the server's row, so one that rewrites and asks again
  a few times stops every exec from `/tmp` until it dies (question 5).
- **A read of `/dev/urandom` before the kernel has a seed** waits inside
  devfs, and all of `/dev` waits with it. arm64 is seeded at boot, so M6 does
  not meet it. It is noted here and not designed.

## 3. What scripts need

I raised every limit in a scratch build of the toybox image (commit
`619803908`), printed each table's high mark, and ran `m6.sh`, some ordinary
shell work and toybox's own tests in one boot on arm64. Appendix A has the
method and what it leaves out.

| | today's limit | the most at once | in what |
|---|---|---|---|
| open descriptions, tmpfs | 16 | **20** | 20 background commands, each writing a file |
| open descriptions, imagefs | 16 | 4 | toybox's tests |
| open descriptions, devfs and ttyd | 7 and 16 | 2 and 1 | |
| pipes | 8 | **14** | eight `a \| b \| c > file &` at once |
| held requests, any one server | 40, 32, 8 | 3 | the mounts' own at the start; 2 after |
| living processes | 55 | 15 | the eight pipelines |
| zombies | what is left of 64 | **over 265** | toybox's `chmod.test` |
| files and directories in tmpfs | 128 | **205** | `cp -r` of 100 files |
| names in tmpfs | 256 | 205 | the same |
| space in tmpfs | 1 MiB | 0.8 MiB | the same |
| images kept by a file server | 8 | 1 | |

Bold is over today's limit.

Three of today's limits fail ordinary work with nobody misbehaving:

- **Zombies.** The shells `$( )` starts stay zombies until the loop around
  them ends. With today's limit, a loop of three substitutions a turn filled
  `procd`'s 64 places in under twenty turns, and every command after that
  failed. Linux keeps such zombies too, and has room for them. U21 cannot pass
  as things are: one of toybox's own tests needs four times the table.
- **tmpfs's inodes and names.** `cp -r` of 100 small files needs 205 of
  each; there are 128 and 256.
- **Descriptions and pipes.** Seventeen background jobs with redirections, or
  five three-stage pipelines at once, are past them.

Scripts hold almost no requests, so that table is sized by what a process can
hold at worst: two for a `read` or `write` (a transfer and its piece), and one
for each fd of a `poll`.

## 4. The design

### 4.1 What a server owes a client

Whatever one other client does, and, but for the limits stated below,
whatever any number of them do:

1. **Its connections get turns.** Between two deliveries from one connection,
   every other connection with something ready is delivered from once (4.4). A
   turn is a connection's and not a client's: 4.4 says how long that can be.
2. **A held request takes room only from its own client**: a slot of that
   client's own connection, and a place of that client's share of the
   server's table.
3. **It can always take a first thing.** A living process that holds nothing
   in a table gets a place in it (4.3).
4. **A refusal comes before anything has changed** (4.5), and says whether
   the client or the server is full. No request that asked to wait fails
   because a queue on its way was full (4.2):

| what ran out | a program sees |
|---|---|
| the client's share of descriptions or pipes | `EMFILE` |
| the server's whole table | `ENFILE` |
| the client's share of held requests | `ENOMEM`. Through the backend only a `poll` of many pipes, while others hold much of `piped`'s table, can meet it |
| processes | `EAGAIN` from the spawn, as now |
| space in `/tmp` | `ENOSPC`, as now |

What this does not cover, and I propose to leave so for M6:

- **A description between the processes that inherited it.** They share its
  ring, so a child can fill it and stall its parent. For a file or a pipe that
  is a program harming its own parent. For the terminal it takes the prompt
  away, which is question 7.
- **A file under a stalled transfer.** Everything on that file waits, a
  `stat` included, as SO:m6-posix §3.3 accepted; what this design restores is
  the rest of that sentence, that every other file and the namespace go on.
- **Space**: the pool of `/tmp` and the users' memory pool (ruling 13). A
  process can fill either, as on Linux.
- **A tree of processes built to take places.** A description counts against
  the process that opened it. A process can open one, hand it to a child that
  lives, and end, and the next can do the same, so a table of T places fills
  after T such spawns. No count of processes can prevent it, since a server
  cannot see who holds a connection. It ends when the children are killed,
  which question 7's key can always do.

### 4.2 A connection for each process

`procd` makes a process's connection to itself and its signal pipe at
`SpawnGo`, through the child's own Process handle, so both are charged to the
child. It makes two more the same way, and hands the serving ends over:

- **The child's `Pipe` row** goes from 8 to 4, exactly what `procd` makes for
  it, so no program can use up the connections the servers count on.
- **`Serve`**, a new op of `nsproto`, carries a `PipeOutlet` and means "serve
  this connection as you serve the one it came on". `procd` calls
  `namespaced` and then `piped` with one each, waits for the answer, and gives
  the child the two inlets, under the tags it uses now.
- **A `Serve` that is refused fails the spawn** with `EAGAIN`, before the
  child is started, as any other step of `SpawnGo` does. `procd` may wait for
  these two because neither ever waits for `procd`, and no client can fill the
  connection it calls on. Such a wait lasts one round of the server's turns.
- **Only the shared connection takes `Serve`.** On a process's connection it
  answers `EINVAL`. The shared one stays with `procd` and the image's own
  clients, so a POSIX process cannot make connections.
- **A child has a connection of its own from its start**, and nothing a
  process does to its ring reaches another. When the process ends the server
  learns it as it learns a closed file.
- **`SpawnBegin` no longer carries a namespace inlet.** `procd` chooses the
  namespace server, which is where per-process namespaces wanted the choice
  (SO:m6-posix §3.3): `procd` would keep one inlet for each namespace and a
  process's record would say which is its.

**Why not have the client make the connection and send the serving end?** It
would charge the right process, but an object already attached to a Waiter
faults the next one to attach it (spec §2.2). A client could attach the end
to its own Waiter first, and the server's attach would end the server. Only
a sender the server trusts may hand one over, and `procd` is that.

**A full connection between servers holds a lookup; it does not fail it.** All
lookups under `/tmp` go through `namespaced`'s one connection to tmpfs, whose
ring has 16 slots. Today `SosPort.forward` answers the client `EAGAIN` when
that ring is full, which 16 shared slots never brought about and 64
connections would. Instead:

- `namespaced` keeps the lookup in its held table, watches its claim, and
  watches the connection's client end for room, which the kernel already
  reports (spec §2.2, `PipeInlet`);
- lookups for that mount that come after it join the queue, so none overtakes;
- when room comes it forwards the oldest and watches again if any are left.

One client has at most its own ring's 16 in the queue, so a lookup waits
behind no more than 16 of each other client's. `release_holds`, which forwards
everything that waited for a late mount, does the same and stops losing the
seventeenth. A lookup that finds room costs nothing more. One that is held
costs `namespaced` about three traps more: the two watches and the delivery.
It is `nsport`'s, so devfs's forwards to ttyd are held the same way.

**The prices**, against the shared connection with a bound on held requests:

| | shared, with a bound | one for each process |
|---|---|---|
| stops the attack | no: a client needs nothing held | yes, for any number of clients |
| a lookup (`open`, `stat`, exec) | 1 client trap, 3 in `namespaced` | the same |
| a spawn, in its parent | 8 traps | 7: the mint of the namespace inlet goes |
| a spawn, in the servers | - | 13 more: `procd` 3, `namespaced` and `piped` 3 each, and 2 each at the process's end |
| kernel memory for a process | 0 | two connections and their attachments, 9.2 KB; the connections are charged to the process |
| handles | 0 | 0: the servers give the outlets to their Waiters |
| attachment rows | 0 | one in each server for each process |

A spawn costs about sixty traps now, thirty more in the child's own start,
and a copy of the image (SO:m6-posix §3.10).

**A third way, a kernel rule that no sender may fill more than its part of a
ring,** would also protect shared descriptions and cost no memory. I do not
recommend it for these. A ring has 16 slots, so it cannot keep one for each
of 64 processes. "Is there room to post" would come to depend on who asks,
which the inlet's level and its attachment cannot say today. And every lone
client would lose half its ring.

### 4.3 One rule for every table

> Half of a table is kept for clients that hold nothing in it. Of the other
> half, a client may take a place while it holds fewer than are left.

As a test, with T places and `left` of them free, a client that holds `held`
may take one when `held == 0`, or when `held < left - T/2`.

- **Every living process can have one.** Nobody's second place is granted
  unless more than half the table is free, so half stays for first places, and
  64 processes need at most 64. A table of 128 or more keeps the promise
  whatever the others do and in whatever order they come.
- **One greedy client stops at T/4.** Those that come after it take half of
  what it left of the shared half, then half of that.
- **Nothing to choose and little to compute**: no reserve to state and no
  number of clients. It is a count over the table when something is opened or
  held.

| T | one alone | one after another | fewest any of 64 gets |
|---|---|---|---|
| 128 | 32 | 32, 16, 8, 4, 2, 1, 1, ... | 1 |
| 256 | 64 | 64, 32, 16, 8, 4, 2, 1, ... | 1 |
| 512 | 128 | 128, 64, 32, 16, 8, 4, 2, 1, ... | 1 |

Appendix A has the simulation, with clients that come together and that come
and go. r1's rule, "fewer than are left" of the whole table, let nine clients
one after another take all 256 places.

- **Who a client is.** The process the kernel stamped on the message. A
  lookup reaches its file server by a forward, whose stamp is the
  forwarder's, so the forwarder writes the client's pid in the frame
  (`client`, a word in a path op's head). A server believes it only on its
  own namespace connection, which only its host can send on. That costs no
  trap; asking the kernel (`PipeRequestOp.Sender`) would cost three.
- **A description counts against the process that opened it** until it
  closes, so a shell that opens twenty redirections holds twenty.
- **It covers** descriptions, held requests and pipes in the servers, and
  zombies in `procd`. In the table of held requests the first *two* are
  granted always (`held < 2`), since a `read` or `write` over 8 KiB holds two.
  Living processes need a rule of their own (4.6).
- **Table lengths follow from it.** 128 is the shortest that keeps the
  promise, 256 for held requests. For one program to reach its own `FD_ROOM`
  (128) in tmpfs, tmpfs needs 512, and for it to `poll` 128 pipes `piped` must
  be able to hold 512 requests.

**One held table in place of six.** Each held thing has exactly one
obligation, so the file servers' tables of requests, transfers, pieces,
lookups, queue entries and locked files become one, indexed by the
obligation's number, with the port's table of obligations the same length
plus the request being served. No table inside can fill before the one the
rule watches, and a request is never dropped for want of a place.

### 4.4 Turns

**What a wait does today.** It walks the Waiter's list from the newest
attachment until it finds a ready one, with interrupts masked. That has two
faults. Whoever is newest and always ready is served for ever. And the walk
is paid on every request, by everyone: beside 256 idle connections a call and
its answer cost three and a half times what they cost alone (the table below).
One program may hold 128 files of tmpfs's new table, so longer tables need a
wait that does not walk them.

**A ready list in the Waiter.** Whatever makes something ready already tells
its Waiter, since a thread may be parked there (`notify_ready`,
`kernel/core/refs.saw`). It now also puts the attachment at the end of the
Waiter's ready list. A wait takes the first, delivers it, and puts it back at
the end if it is still ready. Section 7 has the rules.

**And no walk to find an attachment.** An `Add` walks the list today to refuse
a key that is in use, and the slab to find a free slot. A `Remove` walks to
its key and again to unlink it, and an answer to a watched request walks to
its watch. So:

- the list is linked both ways, so what ends an attachment unlinks it at once;
- attachments are found by key through 64 buckets, so a duplicate, or the
  attachment to remove, is looked for among the few that share its bucket;
- freed slots are kept in a list.

I built this in scratch and measured both kernels:

| instructions, on arm64 | today, alone | today, beside 256 idle | ready list, alone | ready list, beside 256 idle |
|---|---|---|---|---|
| a call and its answer | 15,262 | 52,674 | 15,535 | 15,534 |
| `Remove`, of the oldest (a close) | 802 | 22,762 | 890 | 1,510 |
| `Add` (an open) | 992 | 12,566 | 1,010 | 1,422 |
| watching a held request | 976 | 12,595 | 994 | 1,458 |
| the answer that ends the watch | 1,970 | 2,676 | 2,024 | 2,783 |

A wait no longer depends on what is open. An open and a close still do a
little, by the four attachments that share a bucket at 256.

**One walk is left, of handles.** A delivery looks twice for the lowest free
entry of the server's handle table, at about 140 instructions for each handle
in the way. Open files cost no handle. Held requests cost one each, so 64
that one program holds at tmpfs would add 9,000 instructions to everyone's
request. The kernel can remember below which entry none is free, start both
walks there, and give out the same entries as now. It is a few lines in
`mint_handle`, `table_room` and `unbind_handle`, and part of L1. I have not
built that.

**How long a turn can take.** Anything ready is delivered after at most one
delivery from each other connection that has something ready. That is bounded,
where today it is not, and it is the number of busy connections and not of
clients:

- One process may hold 128 files of tmpfs. If it keeps a request of 8 KiB
  staged on every one, a neighbour's `read` waits for 128 of them. I measured
  a `read` of 8 KiB at 346,000 instructions, so that is 44 million, some 20 to
  40 ms on a core of one to two instructions a nanosecond.
- Every lookup under `/tmp` comes over the one connection from `namespaced`,
  which has one turn like any file's. With 16 of the busy client's own lookups
  ahead of it, an `open` waits seventeen rounds: 750 million, or 0.4 to 0.8 s.

The server copies each byte twice in loops of its own (`TmpTree.read` and
`scatter`), beside the kernel's one copy, and I expect most of the 346,000 is
there. L3 makes both copy by words, and measures it again.

With that I think the bound is good enough. A server that wanted turns by
client knows the pid of every request and could pass one over, at the price
of the trap in the table below, for every request of every client.

| where turns could live | traps a message | it reaches | the walk |
|---|---|---|---|
| **a ready list in the Waiter** | 0 | every server and every driver, the interrupts among them | gone |
| a Waiter that moves what it delivers to the end of its list | 0 | the same | stays |
| `nsport` | 1 more on every request: a server would have to borrow its connections and `take`, as `procd` does, instead of being handed the message | the servers over it, at a handle for each connection | stays |
| each server | the same | what each remembers to do | stays |

**What I ran.** On the first form 53 cases pass: 38 at main and 15 at U17's
commit, of waits, timers, interrupts, pipes, two cores, drivers and servers,
toybox's script and shell among them. They include the 49 that r1 rested on,
which had run on the second form, whose order is not the same. The mutant
`procd_fair_mutant_check`, which takes `procd`'s sweep out and is red today,
passes too, so the kernel's turns do the sweep's work. Three connections with
three messages each are delivered 1 2 3 1 2 3 1 2 3. I found no case with two
threads on one Waiter and a second message, or with a Timer always due beside
a message. L1 adds them.

**A driver's interrupt waits its turn too.** Today an interrupt that was
attached first is looked at last, behind any client that is always ready. With
the smaller form an attachment long idle stays near the front and is taken at
once. With the ready list it goes behind what is already queued, so an
interrupt waits for at most one request from each connection its driver
serves. That is one or two for the drivers there are.

**A full handle table no longer hides the rest.** A delivery the server has no
handles for is refused, and the wait answers the status, as today. But today
the same one is refused again at every wait. Now it goes to the end, so a
server that waits again is given what comes next, which may be the close or
the death that frees a handle. `namespaced`, imagefs and devfs wait again
already; L3 has the others do so. `procd` goes on stopping there, since its
budget says it cannot happen.

**`procd` stops asking.** Its `Turns`, `round` and the sweep before each
message go: a death is delivered in its turn, after at most one request from
each connection. The sweep stays in one place, a spawn that finds the process
table full, where an unread death is the difference between a child and
`EAGAIN`. A message then costs `procd` the same with 2 processes and with 64.

### 4.5 Refusing before changing

An `Open` or `Lookup` does its work in this order:

1. the client's share and the table, which ask the kernel nothing;
2. the path, without changing the tree;
3. the connection;
4. `O_CREAT` and `O_TRUNC`;
5. the reply.

Only step 3 can still fail with the table free, and the builder makes the
kernel's slab as long as the rows of every process together, so an image whose
`[limits]` counts `procd`'s children (Section 6) never sees it. The order costs
nothing but a changed split of `NsTree.open` into finding and changing.

An open with `O_TRUNC` of a file in use waits for its lock between steps 2 and
3. It keeps the file that step 2 found and does not read its path again, and
when it runs it asks step 1 again, since its client may have its share by then.

### 4.6 `procd`

- **Living processes** stay at most `PROCS_MAX` (64). Half cannot be kept for
  newcomers here, since every child is itself a process that may want a
  child. So the last four places are kept for the children of pid 1, the
  shell at the prompt. Any other parent may have another child while it has
  fewer living than are left beyond those four, so one stops at 29, since pid 1
  and it hold places themselves. pid 1 is held only to the table. A tree of processes can take the sixty, and other
  scripts then get `EAGAIN`, but the shell can still run `kill`, if it can
  still open it (4.1, question 7).
- **Zombies move to a table of their own**: pid, parent, group, session and
  status, 16 bytes. Today a zombie keeps a whole row of the process table, 1,112 bytes,
  most of it signal state. `ZOMBIES_MAX` is 16,384, 256 KiB of `procd`'s
  heap. A spawn also asks the share rule of this table, counting the parent's
  children living and dead, since each may come to need a place. A shell can
  leave 4096 unreaped. A zombie always has a living parent, since `procd`
  reaps those whose parent has ended, so here a tree gains nothing.
- **The patch to toysh should reap a substitution's shell as it ends** as
  well. That is U17's, and it does not replace the room: any program may
  reap late.

## 5. The numbers

For the POSIX images on arm64.

| limit | today | proposed | one program alone | memory |
|---|---|---|---|---|
| descriptions, tmpfs | 16 | 512 | 128 | 2.32 MB in the kernel, 156 KB of its own |
| descriptions, imagefs | 16 | 256 | 64 | 1.16 MB |
| descriptions, devfs and ttyd | 7 and 16 | 128 each | 32 | 0.58 MB each |
| pipes | 8 | 128 | 32 | 1.16 MB in the kernel, 8 MiB of rings |
| held requests, `piped` | 32 | 512 | 128 | 172 KB |
| held requests, the file servers and ttyd | 40 and 8 | 256 each | 64 | 86 KB each |
| held lookups, `namespaced` | 16 | 128 | 16, its ring | 43 KB |
| processes' connections, `namespaced` and `piped` | shared | one each | 1 | 9.2 KB a process |
| living processes | 64, of which 55 can exist | 64 | 29 children | 2.3 MiB (K9) |
| zombies | counted in the 64 | 16,384 | 4096 | 256 KiB |
| space in `/tmp` | 1 MiB | 16 MiB | all | itself |
| files and directories in `/tmp` | 128 | 1024 | all | in the 16 MiB |
| names in `/tmp` | 256 | 2048 | all | in the 16 MiB |

So one program alone runs out of its own fds before tmpfs refuses it, and with
every table full of greedy clients, each process can still have a file open at
each server and one pipe. A pipeline of three commands needs two pipes from
one shell, so it can fail then; with one greedy process it does not. 1024
files and 2048 names are five and ten times the measured need, and hold the
directory of some hundreds of entries that U19's `dirent` test makes.

Not raised, each with room to spare: 8 kept images, devfs's held table (40;
nothing there waits), `procd`'s four `Wait`s a connection and eight half-built
spawns, and a file's longest length (1 MiB; the longest file measured was 0.2).

**Processes.** With K9 the 64 are real. The measured work had 15 alive, and
twenty background commands with their shells would make 22, under the 29 one
parent may have and well under what the shell at the prompt may.

## 6. Where a limit lives

**In the rows the image states.** A limit is a quota row of the server or the
length of a pool it is given. The server reads its rows when it starts, as
`procd` does already, and makes its tables that long on its heap. A row too
short for the server's fixed part stops it with the row's name.

| limit | it is |
|---|---|
| open descriptions of a file server | its `pipes` row, less its own connection |
| held requests | its `attachments` row, less its connections and its fixed ones |
| pipes | half of what `piped`'s `pipes` row allows, one ring each in the pool `rings` |
| `/tmp`'s space, files and names | the length of the pool `files` |
| processes' connections to `namespaced` and `piped` | twice `PROCS_MAX`, which they share with `procd` (Appendix B) |

```toml
[[pool]]
name = "tmpfiles"
len = 0x1000000

[[process]]
name = "tmpfs"
package = "sawos:drivers/svc-tmpfs"
pools = { images = "tmpimages", files = "tmpfiles" }
quota = { pipes = 513, attachments = 770, handles = 290 }
arena = 0x60000
```

The builder already sums the rows of an image's processes into the kernel's
slabs. It does not see the processes `procd` makes, so the image's `[limits]`
goes on stating those (four connections each). The one addition to the
formats is `arena` on an image's `[[process]]`, with the name and meaning it
has in a declaration.

**Why not the others.** A constant is one number for every board. A build
input would be a second place to state what the row already states, and the
two would have to agree; today's do, by comments that add them up by hand.

**tmpfs's storage moves to a pool.** Its blocks are a static in the program's
data today, so the 1 MiB of empty blocks travels in the kernel image, and 16
would not fit there. In the pool, one inode for each 16 KiB and two names for
each inode take about 7%. With 2048 names a lookup must not read them all:
names are found by a hash of directory and name.

**A small board.** What a server costs there, from the sizes of today's
structures (Appendix B):

| a namespace server, 32-bit | today | with this design, at its declared rows |
|---|---|---|
| its tables | 38 KB | 23 KB |
| its stack | 256 KiB | some tens of KiB |
| the kernel's part, 16 descriptions open | 60 KB | 60 KB |
| tmpfs's files | 1 MiB, always | the pool the image gives it |

The stack is the surprise. Each server builds its core by value and gives its
thread 65,536 words to do it on, 256 KiB on a 32-bit part (imagefs four times
that, for its index). With the tables on the heap, the stack need hold only a
request's paths and buffers, 4 and 8 KiB each. L3 measures it. No small board
runs a namespace server today, and an ESP32-S3 without PSRAM could not: all its
processes share 252 KiB. None runs `procd` either, so the connections for each
process cost them nothing.

Two things do reach those boards. The share rule at the declared 16
descriptions gives one client 4 where it could take all 16, so an image or a
test with one busy client raises the row. And K8 adds 16 bytes to each
attachment and one table of 256 bytes, about 1.9 KB on a board that holds a
hundred.

## 7. The kernel changes

**K8. A Waiter delivers in the order things became ready** (spec §2.2). The
paragraph "Level-triggered is an absence", which says that nothing is recorded
and a wait scans, is replaced by this:

> **A ready attachment waits its turn.** A Waiter keeps a list of its ready
> attachments, and an attachment is on it at most once.
>
> - *Joining.* An attachment joins at the end when its object's level rises,
>   when it is made on an object already ready, when it is still ready after a
>   delivery of it, and when a delivery of it was refused. One already on the
>   list keeps its place.
> - *A wait* first brings each of the Waiter's Timers up to the clock, and one
>   that is due joins at the end like any other: it is never delivered ahead
>   of what was there. The wait then takes the first attachment. One that is no
>   longer ready is dropped from the list and the next is taken. With none
>   left the thread parks.
> - *A parked thread.* When a level rises, or an attachment is made on an
>   object already ready, the attachment joins, or keeps its place if it is on
>   the list, and in either case the first ready attachment on the list goes
>   to one parked thread, and further ones to further threads, until the one
>   whose level rose has been delivered or no thread is parked. So a level
>   that rises always reaches a thread while one is parked, whatever stays
>   ready ahead of it. A second message on a connection whose first is not
>   yet taken wakes a second thread, and so does another thread's attach of
>   something ready. A Timer that another thread's wait
>   finds due is a level that rises there, and wakes a parked thread as its
>   interrupt would. Joining after a delivery or a refusal wakes nobody.
> - *A refused delivery* (§2.9) answers the wait with its status and spends
>   nothing. The attachment goes to the end, so the next wait is offered what
>   follows it, and is offered it again only when its turn comes round.
> - *Leaving.* Whatever ends an attachment takes it off the list: a `Remove`,
>   a one-shot's delivery, an op that consumes its object, the Waiter's last
>   release and its owner's death. A Waiter that is invalid, or is being taken
>   apart, takes no attachment onto its list.
>
> So of the attachments that stay ready, each is delivered once before any is
> delivered again.

What a program may rely on today it still may: a signal before anyone waits
is not lost, a level still raised is delivered again, attaching something
ready reports it at once, and a level that rises is given to one thread. (What
stays ready ahead of it may wake others on the way: approved by the owner on
Dec 23, after SO-367's review.)

For the unit that builds it:

- `free_attachment` is where every attachment's slot goes back, so the unlink
  from the ready list and from the key's bucket belongs there and nowhere
  else.
- A Waiter's Timers are a list of their own, so a wait finds them without
  passing the rest.
- An attachment has five links where it has one. As 32-bit numbers on arm64
  and on the small boards alike they add 16 bytes, to 72 and 44. The key's 64
  buckets are one table for the kernel, 256 bytes.
- `Add` keeps its `DuplicateKey` fault, now a look in one bucket.

**K9. 80 process bodies on arm64** (`PROT_DOMAIN_SLOTS`, 64 today; spec §2.7
names it and gives no number). Ruling 19 gives `procd` 64 processes, but the
64 bodies are the machine's, and root and the image's eight servers take
nine. So 55 is what a script has. Sixteen more bodies make the 64 true, at
148 KiB of page tables each: 2.3 MiB (question 3).

A third, **K10**, is priced in question 5, and I do not recommend it now: a
way to ask whether a `Memory` is still held elsewhere.

SO:m6-posix changes in §3.2, §3.3, §3.5, §3.6 (the budget, `SpawnBegin`, the
tags), §3.8 (the signal thread no longer rests on the order of attaching) and
§6.4 (the image).

## 8. Units

In order. Each lands alone, with the suite green.

| # | unit | depends on | cases, and what turns each red |
|---|---|---|---|
| L1 | **The Waiter's ready list** (K8) with the handle table's lower bound (4.4), in the kernel and the spec, and K9; `procd` loses `Turns`, `round` and the sweep | SO-338 | Each rule of K8 has a case, and a mutant that drops it. `waiter_turns`: three connections with three messages each, delivered 1 2 3 1 2 3 1 2 3. `waiter_turns_stale`: a message taken by another thread before its turn. `waiter_turns_threads`: two threads parked and two messages on one connection, and both wake; a Timer one thread's wait finds due goes to the other. `waiter_turns_timer`: an interval Timer always due beside a message, which is delivered. `waiter_turns_refused`: a delivery the handle row refuses, then the death behind it. `waiter_turns_ends`: each way an attachment ends while it is queued. `driver_irq_turn`: an interrupt beside clients on core 1 that never pause, served after at most one request from each, counted. `procd_fair` green without the sweep. `armprof_ipc` prints a call, an open, a close and a held request, alone and beside 256 idle connections |
| L2 | **`procd`: zombies apart, children shared out** | L1, SO-338 | a script loop of 200 `$( )`; a chain of parents that spawn until refused, after which a child of pid 1 still starts; `ZOMBIES_MAX` met in a hosted test. Red: zombies counted as processes; the last four places given to anyone |
| L3 | **One held table, the share rule, tables sized by rows, refuse before changing, tmpfs's copies by words**: `nscore`, `nsport`, their servers, `ttycore`'s process; `client` in the forward; `arena` on `[[process]]` | SO-337 | hosted: the rule at every table, with clients that come in sequence, together, and come and go, each always able to take its first; each op of an open refused at each step with the tree unchanged. Guest: `hog_held` and `hog_open` (below). A server with a row too short stops by its name |
| L4 | **A connection for each process**: `Serve`, `namespaced`, `piped`, `procd`, the backend | L3 | `hog_ring`: a process with sixteen uncollected `stat`s and another with sixteen `MakePipe`s, beside which a program opens, execs and pipes. Its second half: forty lookups at once under a mount whose server is busy, and forty held under a mount that comes late, each answered. `Serve` on a process's own connection is `EINVAL`, and one that is refused is the spawn's `EAGAIN` with no child started. `posix_ipc_costs` holds the spawn rows at one trap less, and the open, read and stat rows as they are. Red: the shared inlet given in place of the child's own; a forward refused for room answered `EAGAIN`; a refused `Serve` ignored |
| L5 | **tmpfs's and `piped`'s storage in pools**, names by hash | L3 | the pool's length read back by `df`; a full `/tmp` in which `rm` works and a write then goes through; 1000 files made, listed and removed |
| L6 | Dropped: the terminal's key was not taken (Section 9, question 7) | - | - |
| L7 | **The POSIX images' limits, and the measured work as a case**: `posix_limits`, a script of the loops, pipelines and copies of Section 3 | L2, L4, L5 | the script's transcript; red at today's rows |

**The greedy clients** (`hog_*`) are one raw client that takes all it can,
says so on a pipe and waits; the second program starts only once it has read
that line. No case waits on a clock.

L1 and L2 touch the kernel and `svc-proc`, and L3 to L5 the namespace servers,
so two agents can work at once. L1 is the most delicate and L3 the largest.

## 9. Questions for the owner

**Ruled, Dec 22:** 1 to 6 as recommended. 7 is not: there is no such key. The
owner wants `^Z` to suspend the program in front, after which the shell can
end it with `kill -9`. That is job control, whose design is its own document
(SO-366), and unit L6 below is dropped. Until it is built, a program can still
take the terminal, which M6 accepts.

1. **A connection for each process to `namespaced` and `piped`, made by
   `procd`** (4.2). *Recommended.* Otherwise the namespace stays open to one
   client: no bound in a server helps, so the choice is this, the kernel rule
   of 4.2 that stops one greedy process and not several, or accepting the
   stall.
2. **The share rule, half kept for first places** (4.3). *Recommended.*
   Without the half that is kept, a few greedy programs one after another take
   everything. A fixed share for each client is the other way. 64 processes
   with 128 descriptions each cannot be backed by memory, so the share would
   have to be low, and a lone program would meet it.
3. **80 process bodies on arm64** (K9), so that the 64 processes of ruling 19
   exist. *Recommended.* Otherwise lower `PROCS_MAX` to 55, or a spawn can be
   refused by the kernel while `procd` still counts places. 96 bodies and a
   `PROCS_MAX` of 80 would give one parent 40 children, for 2.3 MiB more and a
   longer handle row for `procd`; I see no script that needs it before the
   page tables on demand that ruling 5 puts first after M6.
4. **A ready list in the Waiter** (4.4, K8). *Recommended.* It is built in
   scratch: about 250 lines in the kernel, and the cases of 4.4 pass on it.
   L1's own cases, for each rule of Section 7, are not written. The smaller
   form only moves what is delivered to the end of the list. It is ten lines
   and gives the turns, but every wait, open and close still walks the list, so
   I would then keep every table at 128 and one program would have 32 files
   open at a server. Leaving the Waiter as it is costs a trap on every request
   and leaves the drivers unfair.
5. **Images a client keeps** (Section 2). *I recommend accepting it for M6*:
   it stops only programs run from `/tmp`, until the client dies. A server
   cannot tell when a client has let go of an image, so a bound needs a
   kernel op that says whether a `Memory` has another holder (K10): one op on
   the object, one spec paragraph, and a share of the images in L3.
6. **How large `/tmp` is.** *I recommend 16 MiB*, sixteen times today's and
   twenty times what the measured work used. It is one number in the image,
   from the 480 MiB the board gives processes.
7. **A program that takes the terminal.** Every process of a session shares
   the terminal's one description, and so its ring of 16. A background program
   that ignores `^C` and posts 16 reads keeps the shell from its own prompt
   for as long as it runs, and there is no second terminal to `kill` it from.
   A program can also switch `^C` off, as one can on Linux. The choices:
   - **a key that ends everything but the shell**, whatever a program has set.
     ttyd looks for one byte before the line discipline does and asks `procd`
     to kill every process but pid 1, as Linux's SysRq-i does. The image names
     the byte, and none is taken unless it does. *Recommended.* It is a few
     lines in ttyd, and it ends every other abuse this design leaves open. It
     does not prevent the stall, so ruling 21 is kept in the remedy and not to
     the letter.
   - **a connection for each process to each description it inherits.** The
     parent asks the server for one more where it mints a sibling today, for
     no trap more; the server spends 3 and later 2 on each. A session of 64
     processes would hold about 200 connections for its terminal alone, 0.9 MB,
     and the tables of ttyd and `piped` would need to be four times as long.
     It keeps the ruling to the letter and touches every server and the spawn,
     so it is a unit as large as L4. I would do it after M6 if at all.
   - **the kernel rule of 4.2.** It stops one such program and not several,
     for no memory, and halves the ring of every client that is alone.

## Appendix A. What was measured

All on TCG arm64 (`--arch arm64`), in a scratch copy of commit `619803908`
(U17's image, on U16) or of main. Nothing was committed.

**The high marks (Section 3).** Every table was made longer than its use (128
descriptions, 200 obligations, 32 pipes, 2048 blocks, 512 files, and a cap on
living processes only). Each server printed a line when a count rose. One boot
ran `posix/tests/m6.sh` and then:

- a pipeline of seven commands, and `$( )` nested three deep;
- 100 files made in a loop, listed, copied with `cp -r`, found and removed;
- twenty background commands that each sleep and then write a file, by their
  own redirection and by the shell's;
- eight background pipelines of three commands;
- toybox's own `.test` files over its `runtest.sh`.

What it leaves out:

- **Most of toybox's tests did not pass**, so their counts are of commands
  run and not of tests met: the image has no `diff`, and toysh refuses the
  `for ((` of `runtest.sh`, a line I took out. `basename`, `cat`, `chmod`,
  `cp`, `cut` and `head` ran to their end; `cmp` hung, `sort` was cut off by
  the harness, and the rest were not reached.
- **The background jobs ran under `sh -c`.** After `command > file &`, toysh
  leaves its own output on the file, and the rest of the script goes there
  too. That is U17's to look at.
- **How many jobs overlap depends on the emulator's speed.** The background
  rows are what I saw. By construction twenty redirected jobs can hold 20
  descriptions and eight three-stage pipelines 16 pipes.
- **The seam suite and libc-test are not written.** U18's runner runs one
  test at a time, so their needs are one test's, and those named in
  SO:m6-posix §6.7 fit the numbers.

With today's `PROCS_MAX`, counting zombies, the same script lost every command
from the nineteenth turn of a loop with three `$( )`.

**The ring held by answered requests (Section 2).** One process, both ends of
a connection: post, take and answer until a post is refused. Sixteen posts
went, all answered. The next was refused, and one went as soon as a claim was
dropped.

**The walks (Section 4.4).** `armprof_ipc` under `-icount shift=0`, so a
nanosecond of the guest's clock is one instruction, on main's kernel and on the
ready list's. Its server times 64 of each `Add` and `Remove`, always of the
oldest of its idle connections, and 64 of each watch and answer of a held
request. It then keeps no handle for the idle connections while the client's
calls are timed. r1 gave 88,551 for the call beside 256 of them. That server
held a handle for each, and 36,000 of it was the walk of the handle table.

**A `read` of 8 KiB (Section 4.4)**: 64 of them from a file in tmpfs, with an
`lseek` before each whose own cost is taken off, in `posix_ipc_costs` under the
same clock. It is the whole trip, the client's part included. A `stat` by path
is 88,000.

**The ready list (Section 4.4)** is Section 7's rules in full, with 64-bit
links in place of 32-bit ones. The second form, which r1 measured, moves what
it delivers to the end of the list and adds 2 instructions to a call.

**The share rule (Section 4.3), simulated** with 64 clients: one that takes
all it can and then the next; all taking one at a time in turn; and twenty
runs of 20,000 steps in which clients at random take, let go, and end, each
ended one replaced by another. In all of them, for tables of 128, 256 and 512,
a client that held nothing was never refused, and with two promised (held
requests, 256 and 512) none that held fewer than two was.

| T | one after another | left | together | left | fewest left, coming and going |
|---|---|---|---|---|---|
| 128 | 32, 16, 8, 4, 2, then 1 each | 7 | 1 each | 64 | 48 |
| 256 | 64, 32, 16, 8, 4, 2, then 1 each | 72 | 1 or 2 each | 129 | 122 |
| 512 | 128, 64, 32, 16, 8, 4, 2, then 1 each | 201 | 3 or 4 each | 259 | 253 |

A chain that opens one, hands it to a child that lives and ends fills a table
of 128 after 128 spawns. In `procd`, parents one after another get 30, 15, 7,
4, 2 and 1 children, and four places are left for pid 1.

**Not measured:** the length of a server's stack once its tables are on the
heap, and anything on a board.

## Appendix B. The arithmetic

Sizes are the compiler's: the kernel's from `sosimage slabs` on the arm64
kernel, the servers' from `sizeof` for each target.

| thing | arm64 | 32-bit |
|---|---|---|
| a connection with its 16 ring slots | 4536 | 3740 |
| an attachment today | 56 | 28 |
| 16 handles (a handle block) | 904 | 516 |
| an open description in `nscore` | 304, 264 of it a directory's path | 296 |
| a held request today | 392 | 344 |
| an entry of the one held table | 336: the message 216, a transfer's words 96, the queue's 24 | 280 |
| `NsCore` today | 41,600 | 37,800 |
| a namespace server's stack today (imagefs's is four times this) | 524,288 | 262,144 |
| a row of `procd`'s process table | 1,112 | - |

**Rows** (fixed parts, then what the image chooses):

- tmpfs: `pipes` 1 + 512; `attachments` 2 + 512 + 256; `handles` 256 held, 1
  being served, 5 in a delivery, about 25 of its own.
- imagefs: `pipes` 1 + 256; `attachments` 2 + 256 + 256.
- devfs: `pipes` 1 + 128; `attachments` 11 + 128 + 40.
- ttyd: `pipes` 1 + 128; `attachments` 3 + 128 + 256.
- `piped`: `pipes` 256; `attachments` 1 + 128 + 256 + 512.
- `namespaced`: `attachments` 9 + 128 + 128, and one for each mount's room.

Of the 128 for processes' connections, 64 are for the living. A dead client's
connection goes once its staged messages, 16 at most, and then its end have
had their turns, 17 in all. The shared connection has one turn a round, so 17
new `Serve`s can come meanwhile: 81 at the worst.

**Connections in the kernel**: tmpfs 513, imagefs 257, devfs 129, ttyd 129,
`piped` 256, four for each of 64 processes and as many again for 16 on their
way out 320, the image's own 16: 1620, at 4536 bytes 7.3 MB, where the image
states 256 today (1.2 MB). The servers' longer rows of attachments and handles,
and the longer attachment, add about 0.3 MB.

**The servers' own memory**: tmpfs 512 descriptions and 257 held entries, 156
and 86 KB; `piped` 172 KB of held entries; the others less than tmpfs. `/tmp`
16 MiB, `piped`'s rings 128 at 64 KiB, 8 MiB, zombies 256 KiB.

**tmpfs's pool of 16 MiB**: 1024 inodes at 608 bytes and 2048 names at 288
take 1.2 MB, 7%.

**`procd`'s handles.** `SpawnBegin` carries one handle in place of two, so its
sum (SO:m6-posix §3.6) falls by 8, to 1514, inside its row of 1600.

**The traps of a spawn.** `procd`: two `PipeCreate`s and two calls, and one
mint fewer (of its `piped` inlet): 3. `namespaced` and `piped`: the delivery,
the `give` to the Waiter and the answer, 3 each, and at the process's end the
delivery and the `remove`, 2 each. The parent: one mint fewer.

**The servers' traps for a request** are one more today than SO:m6-posix §3.10
counts: `nsport` answers and then waits, where the table has `ReplyWait` do
both. This design leaves that as it is.
