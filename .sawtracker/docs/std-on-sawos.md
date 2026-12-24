# Saw's standard library on sawos

A design for the owner's decision (SO-381). Nothing in the tree is built or
changed. Written against sawos main at `083c5e73b` and sawlang v0.36.0
(`dd1ee54c`), the compiler SO-389 moves this repository to.

## For the owner

**What is proposed.** An ordinary Saw program, written and tested on a Mac,
runs on sawos from the same source. It imports `std` and nothing of ours:

```saw
import std.console
import std.file.{File}
import std.path.{Path}
import std.systemerror.{SystemError}

func main() -> Result<Void, SystemError> {
    while let name = try console.read_line() {
        var file = try File.open(Path(s: name))
        print("{}: {} bytes", name, (try file.read()).len())
    }
    return
}
```

This one runs on the Mac. For arm64 it links into an image of 74 KB over a
prototype, and has not been booted.

**How.** The library reaches a system through a set of functions, the seam. A
new package, `sosstd`, writes them over our servers' protocols, with no musl
and nothing of the POSIX backend. Saw's own task executor stays as it is.

**What it costs.** A program that prints is 29 KB, one that reads a file 37 KB,
and Blade, 10,534 lines of Saw, 492 KB (linked prototypes, with parts still
missing). The kernel does not change. Two protocols and `sos` gain a little.
It is eleven patches, after two changes in Blade and `sawc` that we need first.

**Yours to decide**

1. **Over the servers directly, or over the POSIX backend's core?**
   *Directly.* The core costs every program about 40 KB and a second thread,
   and it is written for one thread and C's signal handlers.
2. **What does a waiting task hold?** *A question, never a read.* It asks "tell
   me when there is something" and reads once told, so a cancelled task cannot
   lose a byte. Each wait costs about three more kernel calls. This is the
   choice that is dearest to change later.
3. **May a program's package be free of any word about sawos?** *Yes.* The
   image says `std = true` beside it. Blade must learn that.
4. **May `procd` end a Saw program at `^C` itself?** *Yes.* Otherwise every
   program carries a thread for it, as the POSIX ones do.
5. **Sockets, until SO-346 is built?** *Refused when the program is built,* not
   when it runs.
6. **arm64 alone for now?** *Yes.* Question 7 says what other boards lack.
7. **How many of sawlang's library tests run on every patch?** *About sixty.*
   The 1,232 that need only the seam run on demand.

I am least sure of the reactor under load (question 3) and of the two changes
that another project must make (Section 9).

## 1. What was run, read and supposed

Each claim that matters is marked. **(ran)**: I built it or ran it here.
**(read)**: it is in the source or a document I name. **(supposed)**: my
judgement, with nothing behind it but reasoning. Nothing was booted.

What was built, all in a scratch directory, compiled at `-Oz`:

- **A prototype of the runtime over the servers**, 374 lines of Saw: the
  start from a spawn record, files, directories, the working directory,
  standard input, output, and the reactor.
- **The same seams over `sosposix` and `posixport`**, unchanged but for a
  start-up without musl.
- **The programs of Appendix A over each,** linked with `hal/arm64/user`'s
  script, and Blade over the first, with stubs for the seams I had not
  written. Each is the Mac's source with one line added, `import brt`, the
  prototype's name; question 8 is how that line goes away.
- **sawlang's own run tests**, compiled as arm64 objects to see what each one
  asks of a system (Appendix A).

Four things this showed, which the rest rests on:

- **`sawc` compiles a hosted program for bare arm64 today (ran).**
  `sawc build -c --runtime --target aarch64-unknown-none-elf`, without
  `--freestanding`, accepts `std.file`, `std.process` and the rest, and leaves
  the seams for the link. No new target or profile is needed to start.
- **The `sos` module compiles in that mode but for two lines (ran):** the
  declarations of `__saw_background_drive` and `__saw_background_close` in
  `kernel/sysapi/src/floor.saw`, which `sawc` refuses in a hosted program
  (`extern.entry-hosted`).
- **Four of `sos.exec`'s seams collide with a runtime that writes its own
  (ran):** the reactor's create, poll, wake and destroy (`export.duplicate`).
- **Blade always builds an image freestanding (read).**
  `add_image_arguments` in `blade/src/builder.saw` passes `--freestanding`,
  and there `import std.file` is refused (`import.hosted-only`, ran). So
  nothing can start without a change in Blade.

## 2. The nine questions

### 1. Over which layer

| | over the POSIX core | over the servers' clients |
|---|---|---|
| `print` a line: code | 49 KB, and 9 KB of data | 22 KB |
| with a file read | 57 KB | 28 KB |
| lines, directories, files | 93 KB | 64 KB |
| a spawn adds | 12 KB | about the same (supposed) |
| threads in every process | 2 | 1 |
| waits at once | 1 claim, 1 `poll` | any number |
| hosted tests it brings | many | the protocols' and `nscore`'s fakes |

(ran, but for the last three rows, which are read, and the cell marked. Code
is the sum of the linked functions. Appendix A has the images' whole sizes.)

**The options.** Over the core; over the clients; or each family over
whichever suits it.

**Recommended: over the clients.** Size is the smaller reason. The core has
one record for the call being made, one kept claim, one transfer and one table
of state, all reached by the main thread alone
(`posix/rt/src/core/io.saw`, read). Its waits are built round a signal that
interrupts the main thread and a handler that may not come back. Saw has no
handlers, many tasks and several threads. To serve them the core would need a
lock held across calls that may wait for good, or a rewrite of what M6 has just
proved.

**Both by family is worse than either.** A process has one table of
descriptors and one connection to `procd`. Two layers that each keep a part of
that would have to agree on every open, spawn and close.

**What is shared all the same:** `nsproto` and `procproto` with their readers
and writers, the spawn record and block, and `nscore`'s fake servers for the
tests. The rule for turning a relative path into an absolute one is some sixty
lines and is written again in `sosstd`, since the core's works on C strings in
static storage. That is a rule in two places, and the same table of paths
should test both.

**What a program that uses only `print` and files then holds** (read, from
what the prototype's start does): its image, 64 KB of arena, a stack of 256 KB
from the shared pool, one thread, and the client ends `procd` gives every
process. No Waiter, no Timer and no second thread. It makes a Waiter when a
task first waits for something other than time.

**To change later:** nothing of `std` or of a program depends on this. The
seam stays, and the package behind it is ours alone. If M6's musl is ever
replaced, it could take `sosstd`'s pieces.

### 2. The start

`sosstdport`, the kernel's side of `sosstd`, exports `_start`. It enters the
main thread's block, takes the System and Process handles, drains the boot set,
and then looks for a spawn record.

**The options** were one start for both launchers, with root writing a spawn
record too, or a start that does without one. *Recommended: the second.* Root
knows no arguments, pids or descriptors, and would write a record that says
so.

**Started by `procd`:** the record is there. From it come the arguments, the
environment, the working directory, the umask, the clock's offset and each
descriptor's kind, and from the boot set each descriptor's client end. The
runtime makes a stack from the pool, as the POSIX start does, copies what it
keeps, and unmaps the record. This is all in `procproto` today. `procd` needs
nothing new to start a Saw program.

**Started by root:** there is no record. The program gets one argument, its
own name from the image, an empty environment, and `/` as its directory.
Standard output and error go to the image's console, which `sos.rt` already
does for `print`. Standard input is at its end. If the declaration gives it a
client end of the namespace under the record's tag, files work, and if not,
an open answers `NotFound`. It cannot start processes.

The compiler's C entry, `main(argc, argv)`, is in the program's object. Saw
code in the same object cannot declare it (ran: the module then defines `main`
twice), so a C leaf of a few lines calls it, beside the one that switches
stacks.

**The end.** `main`'s status goes to `ProcessOp.Exit`. A panic writes its text
to standard error and ends the process with `procd`'s code for `SIGABRT`, so a
shell says what it says on a Mac. With no standard error the kernel's own
panic op reports it, as now.

**The heap** needs work. The default heap grows one allocation from the front
of a pool of its own (read, `SO:heap-growth`), and `procd`'s children share one
pool, where the next allocation is somebody else's. So the default heap gains
a second way to grow, by chunks: a chunk is allocated and mapped, each about
twice the last, and a request too large for one gets its own and gives it back.
The POSIX core does the same for `mmap`. The fixed arena can then shrink from
the prototype's 64 KB to a few (supposed).

**To change later:** little. The record has a version.

### 3. Tasks, and what they wait on

**There are not two task systems.** Saw has one executor, in `std/taskgroup`.
A native process runs it too. What differs is the seam below it: `sos.exec`
gives it a reactor that can only be woken, and a hosted program needs one that
can wait on descriptors. The question is what that reactor waits on, and what
it asks of a server.

#### Why not run std's tasks as native programs run theirs

A native task that calls `PipeInlet.send` waits inside the call, and the call
runs the thread's other tasks while it waits (spec §10.1). A second task that
does the same is then on top of the first one's stack. The first cannot return
before the second does, whichever answer comes first. That is right for a
server with one loop and a few tasks. For a shell with a task for each of ten
children it is a trap: they would end in the reverse of the order they waited,
and the stack would hold them all.

#### The options

| | what waits | a cancel | cost of a wait | verdict |
|---|---|---|---|---|
| A. A held `Poll` | one Waiter, for every task | drops a question | 6 calls | recommended |
| B. A held `Read` | one Waiter | must take or give up an answer in one step | 3 calls | later, if measured |
| C. A thread for each wait | the kernel, in each | cannot end it | a thread and its stack | no |
| D. A thread that waits for all | that thread's Waiter | as A | A's, and two switches | no |

A and B are the serious two. **B is faster and is what a native design would
choose.** The task sends its read, and the answer is the data. But the server
has then taken the bytes for this task. When the task is cancelled the runtime
must ask in one step "is it there, and if not, forget it" (SO-343), and an
answer that is there belongs to a task that no longer wants it: a byte typed at
the terminal, or half a line of a pipe. `std` has no place to put it back. Its
seam has no operation for it either, since both of its systems tell a program
when it *may* read.

**A follows the seam as it is.** `register(fd, direction, token)` becomes a
`Poll` request on that descriptor's connection, which every one of our servers
already holds until something is ready (read, `nsproto`, `nscore`, `pipeserve`,
`ttycore`). A `Poll` takes nothing. So SO-343's rule, that a call which failed
has used up nothing, holds with no code for it.

#### How it works

- **One Waiter for a process,** made at the first `register`.
- **`register`** posts the `Poll`, gives its claim to the Waiter for one
  delivery, and writes the task's token in a table under the claim's key.
- **`poll`** waits on the Waiter, with the executor's deadline in the thread's
  wait word. A delivery names a key, and the runtime marks that task ready. A
  process whose tasks only sleep has no Waiter and parks as a native one does.
- **`wake`** is `sos.exec`'s, unchanged: it moves a count and ends the park of
  each thread that waits. The kernel ends a wait on a Waiter by the same call
  that ends a bare park (read, spec §2.2 and §7).
- **`unregister`** clears the token and removes the attachment, which drops the
  claim, which tells the server.
- **Marking and clearing are under one short lock.** Several threads may be in
  `poll`. One of them may have taken a delivery for a task that another thread
  is just cancelling, and that task's memory goes away. With the token read
  and marked inside the lock, a cancel that has returned is never followed by a
  write. The kernel's Waiter gives each delivery to one thread, so no delivery
  is seen twice.
- **A delivery for another thread's task** wakes that thread. `std` on a Mac
  leaves it to find out within 50 ms (read, `SHARED_POLL_CAP_MILLIS`); here the
  thread that took the delivery knows, and makes one call.

**What a descriptor is.** An entry in `sosstd`'s table, of one of these kinds:

| kind | `register` does | what marks it |
|---|---|---|
| pipe, terminal, device | posts a `Poll` | the server's answer |
| regular file, directory | nothing: marks it at once | - |
| a child's end | puts it on a list, then asks `procd` once | `SIGCHLD` on the signal pipe, then the question again |
| a watched signal | puts it on a list | the signal, taken off the signal pipe |
| an offloaded call | puts it on a list | the thread that made the call, as it ends |
| a socket (SO-346) | to be decided there | - |

The signal pipe is attached to the same Waiter at the first child or watch. A
child's end needs no held request: `procd` posts `SIGCHLD` at each death and
keeps it while a process's pipe is full (read, `procserve`). So a dozen
children cost what one does, and `procd`'s limit of four held waits for a
process never matters. The runtime puts the child on its list first and asks
after, so a death between the two is seen.

**The three reads the issue asks about**

- *A regular file* is read by a plain call. The server answers at once, except
  behind another process's long write to the same file. `std` treats files so
  on every system.
- *A pipe and the terminal.* `std.console` asks whether a read would wait
  (`fs_readable`, a `Poll` that is answered at once), and reads or parks.
- *A cancel* ends the park, the claim goes, and the next reader finds every
  byte.
- *In a thread with no tasks* `std` calls its other form of the same read. The
  `Poll` is then a plain call that holds that thread alone.

**One gap needs a server's help.** Between "there is something" and the read,
another process may take it. A shell and its child share the terminal, so this
is ordinary. The read would then hold the whole thread, tasks and all. On a Mac
the same can happen, and `std` cannot prevent it, since making the descriptor
non-blocking would make the shell's non-blocking too. We can prevent it: a
flag on one *request*, "answer `EAGAIN` and do not hold this", changes nothing
that is shared. `std.console` already treats that answer as "ask again" (read,
`console_step`). So `nsproto` gains `FLAG_NOWAIT` for `Read` and `Write`, and
`set_nonblocking` is a mark in `sosstd`'s own table, never on the description.
The flag goes with a read of standard input and of any descriptor so marked. In
v0.36.0 `File.read(size:)` on a pipe still waits in the read and holds its
thread, on every system. SL-900 mends that, and ask 6 is about how.

**What it costs** (counted from the design, not run; kernel calls by the
client):

| | calls |
|---|---|
| a line that has already been typed | 2 (ask, read) |
| a line that is typed later | 6 (ask, post, attach, wait, ask, read) |
| a cancelled wait | 1 more than what was made |
| a wait for a child | 5 (ask, ask once listed, wait, take the signal, ask) |
| `print` | 1 |
| a sleep in a task | 2 or 3 (the clock, the wait) |

A POSIX program reads a line in one call. For a person typing, the difference
is nothing. For a pipe between two busy programs the bytes are mostly there and
the price is one more call for each read, which can be won back later by reading
first and asking only on `EAGAIN`. That needs a change in `std`, not here.

**When a server refuses the question,** because its table of held requests has
no room for this client, the runtime must not report "ready": the task would
read, be told to wait, ask again and spin. It keeps the registration and asks
again after a pause that grows to 32 ms, as `std` does for a descriptor its
system cannot watch.

#### What it would cost to change later

If B were wanted, `std`'s seam would need an operation that starts a read into
memory the task owns and one that ends it, in both of its other systems too, and
every pipe and terminal read in `std` would change. Nothing in A stands in the
way: B would be a second kind of registration in the same table and the same
Waiter. Going the other way, from B to A, would mean finding every place that
came to rely on a read's answer surviving its cancel. That is why A comes
first.

**What I am least sure of here.** Whether a `Poll` held for each waiting task
strains the servers' tables. `ttyd` and each file server keep 256 held requests,
and `piped` 512, and one process may hold a quarter (read, `SO:server-limits`).
A program with 129 tasks, each waiting on a different pipe, would meet the
pause above. I think no such program comes before sockets, and sockets have a
ring of their own.

### 4. Threads

**The options:** refuse `Thread.spawn` at the build until somebody needs it, or
write the 17 seams. *Recommended: write them, last.* The kernel has threads,
`sos` starts them with a block of their own, and what is missing is small:

- **`Thread.spawn`:** a stack from the pool with a page below it that nothing
  grants, a record with the entry, and `thread_create`. A thread cannot unmap
  the stack it runs on, so a finished detached thread leaves its stack on a
  list, and the next spawn or join takes it back. A stack is 256 KB (supposed;
  a Mac's is 512 KB). It is one constant.
- **`join`** is the kernel's. **`detach`** is the ABI's handshake on one word,
  which `sos` can write in Saw.
- **The one-word locks** exist (`sos.exec`), and hand a lock to the highest
  waiter.
- **The mutex and condition variable** `std` uses for its pools: the mutex is
  the same one-word lock. The condition variable is a list of waiting threads,
  each parked wakeable and ended by `THREAD_WAKE_OP`. No kernel object.
- **Thread-local state** is two words, the operation budget and the last raw
  error code. Nothing needs a thread-local segment. `sosstd` makes a thread's
  block itself, so it puts its two words behind `sos`'s `ThreadBlock`, and
  native programs pay nothing.
- **An offloaded call** (`File.lock`, name lookup) is one thread for each call,
  as elsewhere. It marks its task and wakes the reactor, with no pipe.

**Limits.** `procd` lets a child have 4 threads and 32 mappings (read,
`svc-proc`). A Saw program with a pool of workers needs more. I propose 16 and
48 (supposed). `procd` also gives its children no second core, so all threads
of a process run on core 0, and `Env.core_count` answers 1. The answer must be
what the process may use, not what the machine has. Giving children both cores
is SO-357's ground.

**Pools of tasks** (`TaskGroup(threads:)`) then work with no further code.

**To change later:** nothing outside `sosstd`. A pool built on Events and
Waiters in place of parked threads would cost a kernel object for each lock,
and gains nothing I can see.

### 5. The seam, family by family

`sawlang`'s table has 100 seams (read, `runtimeabi.saw`). `sosrt` and
`sos.exec` supply 22 today. The unit that builds the rest is in brackets.

| family | seams | answer |
|---|---|---|
| memory | 3 | **served**: exists, with the heap's chunks (S3). `alloc_deny_after` too: sawlang's tests use it |
| output, panic | 6 | **served**: exists; a line goes to standard output whole, up to 4 KB in one request (S1, S4) |
| time | 3 | **served**: exists; the date is the record's offset and the monotonic clock (S4) |
| error codes | 2 | **served**: the raw code is the server's errno, by Linux's numbers, for each thread (S4) |
| arguments, environment, exit | 10 | **served** (S4). `executable_path` answers `NotFound`, as the ABI has it for a system with no such path. `core_count` as above |
| files, directories | 15 | **served** (S2, S4). `realpath` is the absolute path and one look that it exists: we have no symbolic links |
| file locks | 3 | **later**: `nsproto` has no lock. `Unsupported` until then, an error that ask 5 is for |
| processes | 12 | **served** (S7b): `proc_start`, its status and reap, `pipe_open`, `proc_exit_fd`. The seven older job seams are not written: sawlang is removing them (SL-1093) |
| the reactor and executor | 11 | **served** (S6) |
| one-word locks, yield | 5 | **served**: exists |
| threads, pools | 12 | **served** (S8) |
| offloaded calls | 5 | **served** (S8) |
| TCP, name lookup | 13 | **later, with SO-346**; refused at the build |
| signals (`std.signal`) | 5 helpers | **served** (S7b), once sawlang makes them seams: they are named `__saw_signal_*`, and `sawc` lets no provider define such a name (ran: `export.reserved`) |

Beside the seams, `std` names five C functions itself: `access`, `close`,
`closedir`, `free` and `readdir` (read; and the link asks for them). `sosstd`
exports these five. The compiler asks for `memcpy`, `memmove` and `memset`,
which `rt/common_c` has. A program that names other C functions does not link,
and should not.

**Two ways to refuse.** What a *program* cannot have at all, sockets, is a seam
nobody defines, and the build stops with its name. What depends on where it
runs is an error at run time: with no `procd`, a spawn is `Unsupported`. The
other option was an error at run time for both. It would let a program that
mentions a socket build, and fail in front of its user.

**`std.process` as SL-1093 has it.** I walked each seam it plans:

| planned | here |
|---|---|
| start, with directory, streams, passed descriptors, environment | the steps of the POSIX spawn: the image, `SpawnBegin`, `SpawnArgs`, `SpawnFds`, `SpawnGo` |
| a group, a session | `FLAG_SETPGROUP`, `FLAG_SETSID` |
| "the id is held until the reap" | held for good: `procd` never uses a pid twice (read, `PID_LIMIT`). So the runtime may collect a status at the first look and keep it, and `procd` changes in nothing |
| a deadline on the wait | the executor's |
| a signal to a child or its group | `Kill`; `SIGKILL` ends it in `procd` |
| whether a group still runs | `Kill` with signal 0 |
| one descriptor for several | an entry whose mark is any of theirs |
| wait on a descriptor with a time limit, in a thread | one `Poll` with the thread's deadline |
| a write that never raises `SIGPIPE` | the server's `EPIPE` as an error |

`std`'s other writes keep the meaning they have elsewhere: writing to a pipe
nobody reads ends the program as `SIGPIPE` would, so `yes | head` ends.

**Signals.** `SIGINT` must end a program that computes and never asks us
anything. The POSIX backend has a thread in every process for that, with a
16 KB stack, a Waiter and a Timer. It must, because C programs change what they
block at every turn. A Saw program does not: it watches a signal or it does
not. So `procproto` gains one request, `Default`, with a set of signals.
For a signal in the set `procd` does not post, but ends the process as that
signal would. `sosstd` sends every signal that ends a process, at its start,
less those its parent left ignored, and takes one out while a `SignalWatch` is
alive. After the first request is answered it looks at its signal pipe once,
for a signal that came before. A process that never sends the request is served
as today, and an exec clears the set. SO:m6-posix §3.8 weighed this for C
programs and refused it for the reason above, which does not hold here.

**To change later:** a family can be added at any time. Taking the request
`Default` back would mean a signal thread in `sosstd`, and no change to a
program.

### 6. What the seam should change

Little, and nothing that SL-1093 or SL-900 has not already in hand. The seam
speaks of descriptors and of readiness, and both fit here. Section 5 has the
list to file, in order.

**To change later:** the launch record and the names in `std.process` are what
grows dear. The record is open now.

### 7. Boards

**arm64 first.** Nothing in `sosstd` names a board. `sawc` compiles the same
programs for riscv32 and the ESP32-S3 (ran), and `std`'s own part of the line
and directory program is 50 KB there.

What rules a small board out today, in order:

1. **No place for a program that is linked once.** A program in an archive runs
   at any time and in any number. Without address translation each running copy
   needs its own addresses, so each would be linked for its place, or carry the
   list of words to change as it is loaded. That is a loader's work, not this
   design's, and it is why `procd` and the archive name arm64 alone (read).
2. **Memory.** The S3's processes share 252 KB without PSRAM (read,
   `SO:server-limits`). A stack of 256 KB does not fit, and the numbers here
   would have to come down by ten.

**What would run there:** a Saw program as a fixed process of an image, which
root starts, with a stack its declaration sizes, a client end of tmpfs and no
processes. This design makes that possible (question 2, "started by root")
and builds it for arm64 only. A unit for the S3's PSRAM board could follow when
something wants it.

**To change later:** the constants for stacks and chunks become the image's to
state. Nothing else here assumes address translation.

### 8. How a program outside this tree uses it

**The program** is an ordinary package. `blade build` and `blade test` on the
Mac need nothing of ours.

**The image** says how to run it:

```toml
[archive]
files = [
  { path = "/bin/box", package = "box", std = true },
  { path = "/bin/ls", link = "/bin/box" },
]
```

`std = true` on an archive's entry, or on a `[[process]]`, has the image
builder give Blade the runtime package, the link script and the target. The
same package is then built twice, for the host and for the image. Its
dependencies come from its own `Saw.toml` and are the same in both.

**Why not a table in the program's `Saw.toml`?** Blade makes an image of any
package that has an `[sos]` table (read), so such a package no longer builds
for the Mac. And each program would carry a path into our tree.

**What Blade must gain:** building an image from settings given outside the
package, and compiling it hosted, with a named module added to the program.
Today a program must `import` its runtime to have it compiled in (that is how
the prototype does it). If that is refused, the builder can write a small
package of its own around each program, with a copy of its entry file. It works
(ran, by hand, with Blade itself as the program), and I would rather not own it.

**Tests.** The program's tests are hosted and run with `blade test`. Beside
them a product's `tools/sawos.py test` boots its image, as today. The template
gains such a program and its image.

**To change later:** the key's name in an image description.

### 9. What stays native

Servers, drivers and root keep `sosrt` and `sos`. They hold handles, answer
requests and run where there is no `procd`, and `std` has no words for that.
A Saw program could import `sos` beside `std`, and a `top` will need to. This
design allows it and gives it no promise: such a program no longer runs on a
Mac.

**The other option,** servers on `std` too, would put the start, the
descriptors and the reactor's table into each of them for nothing they use.
**To change later:** each server on its own, whenever one would gain by it.

## 3. How the pieces fit

```text
   a program        std (sawlang's, unchanged), its executor
        |                      |
   the seam    ------------------------------------------------
        |
   sosstd      hosted core: descriptors, paths, files, directories,
        |      environment, spawn's plan, child list, signal set
   sosstdport  _start, the Waiter, threads, stacks, exit
        |
   sos, sosrt  floor calls, locks, heap, park and wake
        |
   namespaced, tmpfs, imagefs, devfs, piped, ttyd, procd
```

`sosstd` is a library with no kernel in it. It asks for what it needs through a
trait, and its tests run on the Mac over `nscore`'s fake servers, as the POSIX
core's do. `sosstdport` is the kernel's side of that trait. They live in
`rt/std` and `rt/stdport`.

## 4. What must change on our side

As small as I could find.

| where | what | why |
|---|---|---|
| kernel | nothing | a wait with a deadline that another thread can end, many threads on one Waiter, and claims that are waited on all exist |
| `sos.exec` | `reactor_poll` calls a wait the program installed, once there is one, in place of the bare park | one reactor for both worlds, and no duplicate seams |
| `sos.rt`, `sosrt` | a writer the program installed, given a line whole, and a panic that goes to it | `print` reaches descriptor 1 |
| `sosrt` | the default heap grows by chunks when its pool is shared | question 2 |
| `nsproto` and the servers that hold reads | `FLAG_NOWAIT` on `Read` and `Write` | question 3: no thread held by a read somebody else's process won |
| `procproto`, `procd` | `Default`, a set of signals `procd` acts on itself | question 5: no thread in every process |
| `procd` | 16 threads and 48 mappings for a child | question 4 |
| `sosimage` | `std = true` | question 8 |

**Left for later, each when a program needs it:** a lock on an open file in
`nsproto` (held like a read, let go with the description), and symbolic links.

## 5. What to ask of sawlang now

While SL-1093 and SL-900 are open. In order of how much waits on each.

**Nothing starts without the first two.**

1. **Blade: build an image from outside the package,** hosted, with a runtime
   module added (question 8). `sawc` needs a flag to compile a module in
   without an `import`.
2. **`sawc`: a hosted program for a bare triple.**
   - Allow `sos` in it: define the two background entries for a hosted
     provider, the drive answering `-1` and the close doing nothing. Today they
     are refused, though `sos` is right to declare them.
   - Give each function its own section in that object. Today they share one
     (ran), so the link can drop nothing, and the one-line program is 45 KB in
     place of 29.
   - Emit stack probes. A hosted target has them and a bare one has none
     (read, `stack_probe`), so a large frame can step over the page below a
     stack.

**Needed by a unit here.**

3. **`std.signal`'s five helpers become seams.** No provider but sawlang's own
   can define them (ran).
4. **`std`'s five C names become seams:** `close` above all, which cannot say
   why it failed.
5. **An error for "this system does not do that".** There is no tag or kind for
   it. A lock, a session or a socket pair here would answer `Unknown`.
6. **SL-900: do not assume the system's non-blocking mode.** Its rule, never set
   it on a `File`, is right on a Mac. Here it is private to the process. Two
   sentences in the ABI would do: that `set_nonblocking` may change only this
   process's reads, and that a stream's read may answer `WouldBlock` though it
   was ready, in which case the task parks again. The console does so already.
7. **SL-1093: the launch record, while it is open.** A new field needs a flag of
   its own, so these are cheap now:
   - *join a group that exists.* The second command of `a | b` must be in the
     first one's group, or `^C` ends only one of them. The record can only
     start a new group.
   - *a pipe between two children.* `redirect_stdin` takes a `File`. A shell
     needs to give one child's `PipeReader` to the next.
8. **SL-549, the groups of seams.** With it, sockets here are refused at the
   build by the name of the library call. Until then the build names the seam.

**For sawbox**, the next section.

## 6. What sawbox needs

The 52 commands of `tests/images/toybox_shell_arm64.toml`, against `std` in
v0.36.0 (read). "Pure" is Saw that needs no system.

| commands | have | lack, on every system |
|---|---|---|
| `basename` `dirname` `echo` `false` `printf` `seq` `sleep` `true` `yes` `[` `clear` | arguments, `print`, sleep | - |
| `cat` `head` `tail` `tee` `cut` `tr` `sort` `uniq` `sed` `grep` `egrep` `fgrep` `wc` `od` `cmp` | files, lines, bytes in | **bytes out** (a), a buffered writer (b), regular expressions (pure) |
| `pwd` `realpath` `mkdir` `rm` `rmdir` `mv` `cp` | directories, files | error kinds (c), a file's mode (d), file names that are not UTF-8 (e) |
| `ls` `stat` `find` `test` `which` | listing, size, kind, seconds | mode, owner, links, inode, the other times (d); (e) |
| `chmod` `touch` | - | set a mode, set times (d) |
| `ln` `readlink` | - | hard links, and make and read symbolic ones (d) |
| `date` `uname` `tty` | the time in seconds | the system's name (f), is it a terminal and which (g); the calendar is pure |
| `env` `printenv` | get, set, unset | every variable, listed (f) |
| `md5sum` `sha1sum` | - | the two hashes (pure; `libs/sha256` exists) |
| `kill` | - | a signal to any process, and every signal's number (h) |
| `xargs` | processes | - |
| `sh` | processes, with SL-1093 | (g), (h), the two asks of Section 5, own process id, exec, umask, wait for any child (i) |

**To ask of sawlang, in the order sawbox meets them:**

- **a. Write bytes to standard output.** `print` takes text only, and a `Data`
  cannot be printed (ran). `cat` of a picture cannot be written today.
- **b. A buffered writer** over output and `File`. Each `print` is one system
  call there and one request to a server here.
- **c. Error kinds** for: is a directory, is not one, not empty, on another file
  system, read-only. Each is `Unknown` with a raw number today. `mv` needs the
  fourth to know that it must copy.
- **d. The rest of a file's metadata, and setting it.** On sawos the servers
  answer all of it but an owner, which is always 0, and symbolic links, which
  we do not have.
- **e. Names as bytes.** One name that is not UTF-8 fails a whole
  `Directory.list`. SO-387 gave our POSIX side names as bytes for this reason.
- **f.** List the environment. The system's name, release and machine.
- **g. The terminal:** is it one, its size, raw mode and back, and the
  foreground group. `ttyd` has all four (read).
- **h. Signals to any process,** by number or name.
- **i. For a shell:** own process id (Blade itself declares C's `getpid` for
  it), exec in place, umask, and a wait for whichever child ends first.

`exec` could be left out: a shell can run the last command as a child.

**What is ours and not std's:** a package `sosprocs`, for `ps` and `top`. It
walks the processes and maps the kernel's page, as you have said, and is
SO-380's to design. On a Mac sawbox has no `ps`, or one of its own.

**A shell's job control** waits for SO-366, and its pipelines and `^C` do not.

## 7. The units

In order. Each is one patch that one person builds and one reviewer reads.
"Red" is a change to the code that a test must notice.

**S0. The asks of Section 5 are filed,** and the first two are in the pinned
toolchain. No patch of ours. *Rests on:* SO-389.

**S1. `sos`: a wait and a writer that a program installs.** The hook in
`reactor_poll`, the writer in `sos.rt` with whole lines, and the panic through
it.
*Tests:* a native case that installs both, and waits for an Event and a wake.
Every native image's transcript is as before.
*Red:* the installed wait is not called; a wake that comes between the look and
the wait is lost; a panic with a writer still goes to the kernel's line.

**S2. `sosstd`'s core: descriptors, paths, files, directories.** Hosted, over
`nscore`'s fakes: open in the three modes, read, write, seek, metadata, the
names, the working directory, and the listing.
*Tests:* hosted, by the operation, with a server that refuses, one that is gone
and one that answers short; a path of each shape.
*Red:* `..` that climbs past the root; a short write reported as whole; a
descriptor closed twice that closes another's; a listing that stops at the
first full answer.
*Rests on:* nothing.

**S3. The heap grows by chunks.** In `sosrt`, for a pool that is shared.
*Tests:* hosted, over a fake pool; and two processes growing in one pool, on
the gate's three profiles.
*Red:* a free in one chunk that goes to another; a chunk of its own that is not
given back; growth that needs the next address.

**S4. The start, and the first program.** `sosstdport`, the link script,
`std = true` in the builder, `docs/formats.md`. Arguments, environment, exit,
panic, `print`, files. From `procd` and from root.
*Tests:* a program built for the host and for arm64 from one source, with the
same arguments, input and files, whose two outputs are compared. This check is
the runner's and is used by every later unit. The sizes of a one-line program
and of a large one, Blade, are printed. Exit codes, a status past 255, and a
panic, as `procd` sees them. A stack that runs out ends that process alone.
*Red:* the two outputs differ by a line; a lost argument; an exit code of 256
that reads as a signal.
*Rests on:* S0, S1, S2, S3.

**S5. A request that is not held.** `FLAG_NOWAIT` in `nsproto`, `pipeserve`,
`ttycore`, `nscore` and devfs.
*Tests:* hosted in each core: an empty and a full pipe, no line typed, and a
read behind another's transfer.
*Red:* the flag kept for the next request; a write that takes part of its bytes
and answers `EAGAIN`.
*Rests on:* nothing.

**S6. The reactor.** Question 3, with standard input.
*Tests:* hosted, over a fake Waiter: every order of a delivery, a cancel and a
second registration. In a guest: a task that reads a pipe another task writes;
the terminal with a ticking sibling; a cancelled read whose byte the next one
gets; two threads with a group each.
*Red:* the claim kept after a cancel; the mark made outside the lock; a
delivery for another thread's task that wakes nobody; a refused question
reported as ready, which a count of questions shows and not time; a wait that
holds the thread, shown by the sibling that never runs.
*Rests on:* S1, S4, S5.

**S7a. `procd` acts on a set of signals.** `Default`, and the new rows for
threads and mappings.
*Tests:* hosted in `procserve`: each signal in and out of the set, a group, a
process that sent nothing, the set across an exec. A POSIX program is served as
before.
*Red:* a signal in the set that is also posted; a set that outlives an exec.
*Rests on:* nothing.

**S7b. Processes and signals.** Spawn, pipes, a child's end, `Command`,
`SignalWatch`. SL-1093's surface as far as the pinned sawlang has it.
*Tests:* a missing program, one that is none, one with no execute permission, a
missing directory. Twelve children at once. A child that ends before the first
wait. 1 MB through a child each way. `^C` at a program that computes, and at
one that watches. The same program on the host.
*Red:* the child listed after the question; a descriptor a child was not given
that it has; a status read twice from `procd`.
*Rests on:* S6, S7a, and ask 3 for the watch.

**S8. Threads.** Spawn, join, detach, pools, offloaded calls.
*Tests:* a pool that adds up a sum; a detached thread whose stack a later one
gets; a thread and a task that wait for each other's channel; an offloaded
sleep beside a ticking task.
*Red:* a stack freed under its thread; a broadcast that wakes one; two threads
that share an error code.
*Rests on:* S6.

**S9. sawlang's library tests, here.** The runner compiles the chosen programs
of the toolchain's own tree, puts them in one image for each shard, runs them
in one boot with the single-boot runner, and judges each by the directives in
its header.
*Tests:* itself, with the list of what does not apply and why (below).
*Red:* a test that prints one line less; one that is on no list.
*Rests on:* S7b, S8. A first shard, files and environment, can come with S4.

**S10. A program from outside.** The product template gains a hosted package
and its image, and the product phase builds it for both.
*Tests:* the scratch product's `blade test` on the host, and its image's boot.
*Red:* the package has a line about sawos.
*Rests on:* S7b.

After S10 sawbox can begin in its own repository. S2, S3, S5 and S7a rest on
nothing and can go first, side by side.

**Which of sawlang's tests apply** (ran: 3,291 of its programs are meant to
run, 1,309 of them use a system or tasks, and 1,291 of those compile for arm64
as they stand):

| by the hardest thing each needs | programs | when |
|---|---|---|
| tasks, sleep, channels | 683 | S6 |
| threads and pools | 365 | S8 |
| nothing past `print`, and the environment | 31 | S4 |
| files and directories | 62 | S4 |
| processes | 23 | S7b |
| TCP | 68 | with SO-346 |
| **need only the seam** | **1,232** | |
| name C functions of their own (`pipe`, `getpid`, `dup2`, `kill`, ...) or the signal helpers | 59 | not here, until rewritten |

Of the 1,232 some will still not apply: those that open `/dev/fd/N`, run
`/bin/sh` or `/usr/bin/true`, or read a clock closely. I have not counted them.
S9 lists each with its reason. 18 did not compile. The eight I looked at
want a module my script did not give, or are refused by a rule of the language
or by something `sawc` does not do yet. I did not compile them for the Mac to
compare.

**In the gate:** a shard of about sixty that takes each seam at least once, and
the 85 of files and processes if the time allows. All of them run on the
`arm64-hvf` profile on demand, and before a new pin.

## 8. Left out on purpose

- **Sockets.** SO-346. Its design should say what a socket's entry in the
  reactor waits on; the table of question 3 has the place.
- **A held read** (option B). Until a measurement asks for it.
- **musl or any C library under a Saw program,** and Saw programs that call C
  functions of their own.
- **`fork`.** `std` has none.
- **Memory filled in on demand.** Every stack and chunk is real memory from its
  first moment. SO-364 and SO-365 are about that.
- **`/proc`,** by your word.
- **A new target name,** `aarch64-unknown-sos`. The bare triple with a hosted
  build does everything that is needed. A name can come when sawlang wants one.
- **Moving the POSIX backend onto `sosstd`,** or the reverse.
- **Two programs in one process,** or loading a library at run time.

## 9. What could be wrong

- **The two changes in Blade and `sawc`** are asked of another project. If they
  come late, S4 waits. The way round it is in question 8 and is not pretty.
- **The prototype was not booted.** It shows what compiles, links and how large
  it is. That the reactor waits and wakes as question 3 says is read from the
  specification and the code.
- **The sizes leave things out:** transfers of long files, the chunked heap, the
  spawn, the signal set and threads. I expect 5 to 10 KB more for a small
  program, and 12 to 15 for one that spawns.
- **Memory for each process.** 256 KB of stack for each running program, and
  the same again for each thread, comes from the pool of 64 MB that the shell
  image shares. Twenty programs in a pipeline cost 5 MB, as POSIX programs do
  now. A pool of 16 threads is 4 MB.
- **SL-900's last patch is not merged** and rewrites how a `File` is read in a
  task. S6 is written for v0.36.0, and ask 6 is there so that the two agree.

## Appendix A. How the numbers were made

- **Compiler:** `.toolchains/dd1ee54c.../.build/sawc-stage2`, v0.36.0, at
  `-Oz`. Objects for arm64 with `-c --runtime --target
  aarch64-unknown-none-elf`. The IR was compiled again by Apple's clang 21 with
  `-ffunction-sections -fdata-sections`, so that the link drops what is not
  used (ask 2), and linked by `ld.lld --gc-sections` with
  `hal/arm64/user/user.ld`, `hal/arm64/user/syscall.c` and
  `rt/common_c/support.c`.
- **Copies of `kernel/sysapi` and `rt/common`** with three edits: the two
  background entries as plain functions, `sos.exec`'s four reactor exports
  taken off, and `sos_rt_write` sent to the prototype.
- **Image bytes** are `llvm-size`'s text and data, so read-only data, page
  rounding and `.data` are in them. **Code** is the sum of the function symbols
  in the linked file.

| program | code | image bytes | on the Mac |
|---|---|---|---|
| one line, servers | 21,972 | 28,705 | 67,032 |
| one line, POSIX core | 49,368 | 74,313 | |
| a file, servers | 27,564 | 36,897 | 89,848 |
| a file, POSIX core | 57,332 | 78,409 | |
| lines and directories, servers | 63,832 | 78,141 | 188,472 |
| lines and directories, POSIX core | 92,616 | 119,637 | |
| four sleeping tasks, servers | 45,180 | 61,574 | 153,336 |
| one line and a spawn, POSIX core | 61,100 | 82,505 | |
| the first page's program, servers | 58,600 | 74,043 | |
| Blade, servers, 18 seams and 2 C functions stubbed | 403,000 | 491,634 | |

  Each arm64 image has 70 KB of zeroed memory beside this (73 to 81 over the
  core), 64 KB of it the arena I chose. In the runs over the core, its reactor
  was a stub, so its largest program is smaller than it would be.
- **toybox:** 297,036 bytes of code with musl, from SO:m6-posix §2.2.
- **sawlang's tests:** every `.saw` under `tests/corpus` whose header expects
  success or a panic, and every one under `compiler/tests/run` outside a
  `refuse` path, less those marked `XFAIL` or with flags of their own. Each that
  names a system module, a task, a thread or `sleep` was compiled at `-O0` and
  its undefined symbols read. It took 70 seconds, ten at a time.
