# The servers' limits and fairness

For the owner's review; nothing is built from it before then. It answers
SO-345 and carries out ruling 21 of SO:m6-posix (Section 8), and is to be
built before M6's U21. Written against main at `2132f2fd7`. SO-337 and SO-338
are taken as done. A server that dies, and restarting one, are out of scope
(ruling 20).

The issue's seven questions are answered in Sections 3 and 5 (what scripts
need), 4.1 and 4.3 (what a client is owed), 4.2 (the namespace connection), 6
(where limits live), 4.4 (turns), 7 (the kernel), and 8 and 9 (units and
rulings).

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
   servers fifteen more.
2. **One rule shares every table: a client may take a place while it holds
   fewer than are left.** One greedy process stops at half; a newcomer always
   finds room. The rule is one comparison and needs no reserve and no second
   limit.
3. **The limits are rows the image already states** (`pipes`, `attachments`,
   `handles`, a pool's `len`), and each server makes its tables that long at
   its start. The numbers go up (Section 5): 256 open files in tmpfs instead
   of 16, 64 pipes instead of 8, 16 MiB of `/tmp` instead of 1.
4. **The kernel's Waiter delivers what is ready in the order it became so.**
   Today a wait walks every attachment from the newest, at about 300
   instructions each, and delivers the first ready one. A ready list gives
   every server and every driver turns, for no trap, and makes a wait cost the
   same with 5 files open and with 500, without which the longer tables would
   be a way to slow everyone.
5. **Zombies are counted apart from processes**, in 16 bytes each, with room
   for 8192.

**What it costs.** On the arm64 POSIX image, about 5.5 MB more of the kernel's
memory (2.4 MB of it page tables for more processes) and 20 MB of the 480 MB
that processes have, nearly all of it `/tmp` and pipe buffers. Small boards
pay a few bytes for each attachment: a declaration's rows stay as they are,
and a server's own memory there goes down (Section 6).

**What it asks.** One kernel change and one kernel number (Section 7), five
units of work and one of cases (Section 8), and six rulings (Section 9).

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

Whatever the other clients do:

1. **Its requests are looked at in turn.** Between two looks at one client,
   every other client with something ready gets one (4.4).
2. **A held request takes room only from its own client**: a slot of that
   client's own connection, and a place of that client's share of the
   server's table.
3. **It can always take a first thing.** While a table has a free place, a
   client that holds none gets it (4.3).
4. **A refusal comes before anything has changed** (4.5), and says whether
   the client or the server is full:

| what ran out | a program sees |
|---|---|
| the client's share of descriptions or pipes | `EMFILE` |
| the server's whole table | `ENFILE` |
| the client's share of held requests | `ENOMEM`. Through the backend only a `poll` of a hundred pipes, while others do the same, can meet it |
| processes | `EAGAIN` from the spawn, as now |
| space in `/tmp` | `ENOSPC`, as now |

Three things stay shared, and I propose to leave them so:

- **A description between the processes that inherited it.** They share its
  ring, so a child can stall its parent's terminal reads. On Linux it could
  take the parent's input or move its offset just as well. `^C` ends it. A
  program that ignores `^C` can keep the terminal from its shell for as long
  as it runs; the kernel rule in 4.2 is what would stop that.
- **A file under a stalled transfer.** Everything on that file waits, a
  `stat` included, as SO:m6-posix §3.3 accepted; what this design restores is
  the rest of that sentence, that every other file and the namespace go on.
- **Space**: the pool of `/tmp` and the users' memory pool (ruling 13). A
  process can fill either, as on Linux; `rm` and `kill` still work.

### 4.2 A connection for each process

`procd` makes a process's connection to itself and its signal pipe at
`SpawnGo`, through the child's own Process handle, so both are charged to the
child. It makes two more the same way, and hands the serving ends over:

- **The child's `Pipe` row** goes from 8 to 4, exactly what `procd` makes for
  it, so no program can use up the connections the servers count on.
- **`Serve`**, a new op of `nsproto`, carries a `PipeOutlet` and means "serve
  this connection as you serve the one it came on". `procd` posts one to
  `namespaced` and one to `piped` and gives the child the two inlets, under
  the tags it uses now.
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

**The prices**, against the shared connection with a bound on held requests:

| | shared, with a bound | one for each process |
|---|---|---|
| stops the attack | no: a client needs nothing held | yes, for any number of clients |
| a lookup (`open`, `stat`, exec) | 1 client trap, 3 in `namespaced` | the same |
| a spawn, in its parent | 8 traps | 7: the mint of the namespace inlet goes |
| a spawn, in the servers | - | 15 more: `procd` 5, `namespaced` and `piped` 3 each, and 2 each at the process's end |
| kernel memory for a process | 0 | two connections and their attachments, 9.2 KB; the connections are charged to the process |
| handles | 0 | 0: the servers give the outlets to their Waiters |
| attachment rows | 0 | one in each server for each process |

A spawn costs about sixty traps now, thirty more in the child's own start,
and a copy of the image (SO:m6-posix §3.10).

**A third way, a kernel rule that no sender may fill more than its part of a
ring,** would also protect shared descriptions and cost no memory. I do not
recommend it. A ring has 16 slots, so it stops one greedy process and not a
tree of them. "Is there room to post" would come to depend on who asks,
which the inlet's level and its attachment cannot say today. And every lone
client would lose half its ring.

### 4.3 One rule for every table

> A client may take a place in a server's table while it holds fewer places
> than are left.

With T places, one client that takes all it can stops at T/2. Two stop at
T/3 each and leave T/3. Whoever comes next finds places free and holds none,
so it is served. There is no reserve to size and no second number per client.
The cost is a count over the table, made when something is opened or held.

- **Who a client is.** The process the kernel stamped on the message. A
  lookup reaches its file server by a forward, whose stamp is the
  forwarder's, so the forwarder writes the client's pid in the frame
  (`client`, a word in a path op's head). A server believes it only on its
  own namespace connection, which only its host can send on. That costs no
  trap; asking the kernel (`PipeRequestOp.Sender`) would cost three.
- **A description counts against the process that opened it** until it
  closes, so a shell that opens twenty redirections holds twenty.
- **It covers** descriptions, held requests and pipes in the servers, and
  living children in `procd` (4.6).
- **Table lengths follow from it.** For one process to reach its own
  `FD_ROOM` (128) in tmpfs, tmpfs needs 256 places. For the 64 processes to
  each hold two requests beside one that takes all it can, the held table
  needs 256: the greedy one stops at 128, and the others need 126.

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
is paid on every request: I measured a call and its answer against a server
with idle connections beside the busy one (Appendix A).

| idle attachments | instructions, call to answer |
|---|---|
| 0 | 15,127 |
| 16 | 17,022 |
| 64 | 29,799 |
| 128 | 49,383 |
| 256 | 88,551 |

So with today's Waiter, a client that takes its half of tmpfs's new tables
(128 files, 128 held requests) would make every other client's request cost
six times as much. Longer tables need a wait that does not walk them.

**A ready list in the Waiter.** Whatever makes something ready already tells
its Waiter, since a thread may be parked there (`notify_if_ready`,
`kernel/core/refs.saw`). It now also puts the attachment on the Waiter's
ready list, once, at the end. A wait takes the first:

- it delivers it, and if it is still ready (a second message, a death) puts
  it back at the end;
- one whose level has ended since, because another thread took the message, is
  dropped and the next one taken.

A Timer's readiness is a matter of the clock, so a Waiter's Timers are asked
at each wait, as now. Few Waiters have more than one.

Anything ready is then delivered after at most one delivery of each other
attachment, and a wait costs the same whatever is open.

| where turns could live | traps a message | it reaches | the walk |
|---|---|---|---|
| **a ready list in the Waiter** | 0 | every server and every driver, the interrupts among them | gone |
| a Waiter that moves what it delivers to the end of its list | 0, and 2 instructions | the same | stays |
| `nsport` | 1 more on every request: a server would have to borrow its connections and `take`, as `procd` does, instead of being handed the message | the servers over it, at a handle for each connection | stays |
| each server | the same | what each remembers to do | stays |

I built the second in a scratch tree to see what rests on the present order.
Nothing I ran does: 49 cases pass on it, the kernel's of waits, timers,
interrupts and pipes, the drivers', the servers', and toybox's script and
shell. The mutant `procd_fair_mutant_check`, which takes `procd`'s sweep out
and is red today, passes too: the kernel's turns do the sweep's work. The
first form gives the same order, so it should break no more. I have not built
it.

**A full handle table stops being a trap.** A delivery the server has no
handles for is refused and stays staged. Today the same one is offered again
at every wait. It now goes to the end, so the server hears of the death or
the close that frees a handle.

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

### 4.6 `procd`

- **Living processes** stay at most `PROCS_MAX` (64). A parent may have
  another child while it has fewer living children than there are places
  left. One parent stops at 32, and the shell at the prompt can still run
  `kill`.
- **Zombies move to a table of their own**: pid, parent, group and status, 16
  bytes. Today a zombie keeps a whole row of the process table, 1,112 bytes,
  most of it signal state. `ZOMBIES_MAX` is 8192, 128 KiB of `procd`'s heap.
  A spawn also asks the share rule of this table, counting the parent's
  children living and dead, since each may come to need a place. A shell can
  leave 4096 unreaped.
- **The patch to toysh should reap a substitution's shell as it ends** as
  well. That is U17's, and it does not replace the room: any program may
  reap late.

## 5. The numbers

For the POSIX images on arm64.

| limit | today | proposed | memory |
|---|---|---|---|
| descriptions, tmpfs | 16 | 256 | 1.17 MB in the kernel, 78 KB of its own |
| descriptions, imagefs | 16 | 128 | 0.59 MB |
| descriptions, devfs and ttyd | 7 and 16 | 64 each | 0.29 MB each |
| pipes | 8 | 64 | 0.58 MB in the kernel, 4 MiB of rings |
| held requests, tmpfs and `piped` | 40 and 32 | 256 each | 86 KB each |
| held requests, imagefs and ttyd | 40 and 8 | 128 each | 43 KB each |
| processes' connections, `namespaced` and `piped` | shared | one each | 9.2 KB a process |
| living processes | 64, of which 55 can exist | 64 | 2.3 MiB (K9) |
| zombies | counted in the 64 | 8192 | 128 KiB |
| space in `/tmp` | 1 MiB | 16 MiB | itself |
| files and directories in `/tmp` | 128 | 1024 | in the 16 MiB |
| names in `/tmp` | 256 | 2048 | in the 16 MiB |

Half of 256 is `FD_ROOM`, so one program alone runs out of its own fds before
tmpfs refuses it. 1024 files and 2048 names are five and ten times the
measured need, and hold the directory of some hundreds of entries that U19's
`dirent` test makes.

Not raised, each with room to spare: 8 kept images, devfs's and `namespaced`'s
held tables (40), `procd`'s four `Wait`s a connection and eight half-built
spawns, and a file's longest length (1 MiB; the longest file measured was 0.2).

**Processes.** With K9 the 64 are real, and by the share rule one parent may
have 32 children living at once. The measured work had 15 processes alive, and
twenty background commands with their shells would make 22.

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
| processes' connections to `namespaced` and `piped` | `PROCS_MAX`, which they share with `procd`, and some room (Appendix B) |

```toml
[[pool]]
name = "tmpfiles"
len = 0x1000000

[[process]]
name = "tmpfs"
package = "sawos:drivers/svc-tmpfs"
pools = { images = "tmpimages", files = "tmpfiles" }
quota = { pipes = 257, attachments = 514, handles = 290 }
arena = 0x40000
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
thread 65,536 words to do it on, 256 KiB on a 32-bit part. With the tables on
the heap, the stack need hold only a request's paths and buffers, 4 and 8 KiB
each. L3 measures it. No small board runs a namespace server today, and an
ESP32-S3 without PSRAM could not: all its processes share 252 KiB. None runs
`procd` either, so the connections for each process cost them nothing.

## 7. The kernel changes

**K8. A Waiter delivers in the order things became ready** (spec §2.2). The
paragraph "Level-triggered is an absence", which says that nothing is recorded
and a wait scans, is replaced: "A Waiter keeps its ready attachments in the
order they became ready. A wait delivers the first. An attachment still ready
after its delivery, or whose delivery was refused, goes to the end, so of
several that stay ready each is delivered once before any is delivered again.
One that is no longer ready when its turn comes is passed over. A wait asks
its Timers the time first." What a program may rely on stays: a signal before
anyone waits is not lost, a level still raised is delivered again, and
attaching something ready reports it at once.

It costs an attachment 8 bytes and a Waiter two words. `Add` and `Remove` go
on walking the list to find a key, once for an open or a held request.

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
| L1 | **The Waiter's ready list** (K8), in the kernel and the spec, and K9; `procd` loses `Turns`, `round` and the sweep | SO-338 | `waiter_turns`: three connections with three messages each, delivered 1 2 3 1 2 3 1 2 3; red when a delivered attachment goes to the front. `waiter_turns_stale`: a message taken by another thread before its turn. `waiter_turns_refused`: a delivery the handle row refuses, then the death behind it. `driver_irq_turn`: a client on core 1 that never pauses, and an interrupt still served. `procd_fair` green without the sweep. `armprof_ipc` with idle connections, printed |
| L2 | **`procd`: zombies apart, children shared out** | L1, SO-338 | a script loop of 200 `$( )`; a parent that spawns until refused, beside which another still spawns; `ZOMBIES_MAX` met in a hosted test. Red: zombies counted as processes; the rule always true |
| L3 | **One held table, the share rule, tables sized by rows, refuse before changing**: `nscore`, `nsport`, their servers, `ttycore`'s process; `client` in the forward; `arena` on `[[process]]` | SO-337 | hosted: the rule at every table, each op of an open refused at each step with the tree unchanged. Guest: `hog_held` and `hog_open` (below). A server with a row too short stops by its name |
| L4 | **A connection for each process**: `Serve`, `namespaced`, `piped`, `procd`, the backend | L3 | `hog_ring`: a process with sixteen uncollected `stat`s and another with sixteen `MakePipe`s, beside which a program opens, execs and pipes. `Serve` on a process's own connection is `EINVAL`. `posix_ipc_costs` holds the spawn rows at one trap less, and the open, read and stat rows as they are. Red: the shared inlet given in place of the child's own |
| L5 | **tmpfs's and `piped`'s storage in pools**, names by hash | L3 | the pool's length read back by `df`; a full `/tmp` in which `rm` works and a write then goes through; 1000 files made, listed and removed |
| L6 | **The POSIX images' limits, and the measured work as a case**: `posix_limits`, a script of the loops, pipelines and copies of Section 3 | L2, L4, L5 | the script's transcript; red at today's rows |

**The greedy clients** (`hog_*`) are one raw client that takes all it can,
says so on a pipe and waits; the second program starts only once it has read
that line. No case waits on a clock.

L1 and L2 touch the kernel and `svc-proc`, and L3 to L5 the namespace servers,
so two agents can work at once. L1 is the most delicate and L3 the largest.

## 9. Questions for the owner

1. **A connection for each process to `namespaced` and `piped`, made by
   `procd`** (4.2). *Recommended.* Otherwise the namespace stays open to one
   client: no bound in a server helps, so the choice is this, the kernel rule
   of 4.2 that stops one greedy process and not several, or accepting the
   stall.
2. **The share rule, "fewer than are left", for every table** (4.3).
   *Recommended.* A fixed share for each client is the alternative. It
   promises each its places whatever the rest do, but 64 processes with 128
   descriptions each cannot be backed by memory, so it needs a low share and
   a lone program would meet it.
3. **80 process bodies on arm64** (K9), so that the 64 processes of ruling 19
   exist. *Recommended.* Otherwise lower `PROCS_MAX` to 55, or a spawn can be
   refused by the kernel while `procd` still counts places. 96 bodies and a
   `PROCS_MAX` of 80 would give one parent 40 children, for 2.3 MiB more and a
   longer handle row for `procd`; I see no script that needs it before the
   page tables on demand that ruling 5 puts first after M6.
4. **A ready list in the Waiter** (4.4, K8). *Recommended.* The smaller form
   only moves what is delivered to the end of the list. It is ten lines, and I
   have run it; it gives the turns and keeps the walk, so I would then keep
   tmpfs at 64 descriptions and 128 held requests. Leaving the Waiter as it is
   costs a trap on every request and leaves the drivers unfair.
5. **Images a client keeps** (Section 2). *I recommend accepting it for M6*:
   it stops only programs run from `/tmp`, until the client dies. A server
   cannot tell when a client has let go of an image, so a bound needs a
   kernel op that says whether a `Memory` has another holder (K10): one op on
   the object, one spec paragraph, and a share of the images in L3.
6. **How large `/tmp` is.** *I recommend 16 MiB*, sixteen times today's and
   twenty times what the measured work used. It is one number in the image,
   from the 480 MiB the board gives processes.

## Appendix A. What was measured

All on TCG arm64 (`--arch arm64`), in a scratch copy of commit `619803908`
(U17's image, on U16). Nothing was committed.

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

**The walk (Section 4.4).** `armprof_ipc` under `-icount shift=0`, so a
nanosecond of the guest's clock is one instruction. Its server waits, takes
and replies; I gave its Waiter idle connections beside the client's. An idle
attachment costs about 120 instructions among the kernel's compiled slots
and about 300 past them.

**Turns (Section 4.4).** The second form of the table, `Add` at the end and a
delivery moved to the end, over the same servers. Three connections with
three messages each were delivered 1 2 3 1 2 3 1 2 3. A round trip cost 2
instructions more. The cases of Section 4.4 ran on that kernel.

**Not measured:** the ready list itself, the length of a server's stack once
its tables are on the heap, and anything on a board.

## Appendix B. The arithmetic

Sizes are the compiler's: the kernel's from `sosimage slabs` on the arm64
kernel, the servers' from `sizeof` for each target.

| thing | arm64 | 32-bit |
|---|---|---|
| a connection with its 16 ring slots | 4536 | 3740 |
| an attachment | 56 | 28 |
| 16 handles (a handle block) | 904 | 516 |
| an open description in `nscore` | 304, 264 of it a directory's path | 296 |
| a held request today | 392 | 344 |
| an entry of the one held table | 336: the message 216, a transfer's words 96, the queue's 24 | 280 |
| `NsCore` today | 41,600 | 37,800 |
| a namespace server's stack today | 524,288 | 262,144 |
| a row of `procd`'s process table | 1,112 | - |

**Rows** (fixed parts, then what the image chooses):

- tmpfs: `pipes` 1 + 256; `attachments` 2 + 256 + 256; `handles` 256 held, 1
  being served, 5 in a delivery, about 25 of its own.
- imagefs: `pipes` 1 + 128; `attachments` 2 + 128 + 128.
- devfs: `pipes` 1 + 64; `attachments` 11 + 64 + 40.
- ttyd: `pipes` 1 + 64; `attachments` 3 + 64 + 128.
- `piped`: `pipes` 128; `attachments` 1 + 80 + 128 + 256.
- `namespaced`: `attachments` 9 + 80 + 40.

The 80 are places for processes' connections: `PROCS_MAX` (64) and room for
those that have ended and whose turn has not come. All the closed ones are
seen in the pass that brings one new `Serve`, so the room is never used up.

**Connections in the kernel**: tmpfs 257, imagefs 129, devfs 65, ttyd 65,
`piped` 128, four for each of 64 processes 256, the image's own 16: 916, at
4536 bytes 4.2 MB, where the image states 256 today (1.2 MB). Attachments and
handle blocks for the servers' longer rows add about 0.1 MB.

**The servers' own memory**: tmpfs 256 descriptions and 257 held entries, 78
and 86 KB; the others less than half of that each. `/tmp` 16 MiB, `piped`'s
rings 64 at 64 KiB, 4 MiB, zombies 128 KiB.

**tmpfs's pool of 16 MiB**: 1024 inodes at 608 bytes and 2048 names at 288
take 1.2 MB, 7%.

**`procd`'s handles.** `SpawnBegin` carries one handle in place of two, so its
sum (SO:m6-posix §3.6) falls by 8, to 1514, inside its row of 1600.

**The traps of a spawn.** `procd`: two `PipeCreate`s, two posts, two claims
let go, and one mint fewer (of its `piped` inlet): 5. `namespaced` and
`piped`: the delivery, the `give` to the Waiter and the answer, 3 each, and at
the process's end the delivery and the `remove`, 2 each. The parent: one mint
fewer.

**The servers' traps for a request** are one more today than SO:m6-posix §3.10
counts: `nsport` answers and then waits, where the table has `ReplyWait` do
both. This design leaves that as it is.
