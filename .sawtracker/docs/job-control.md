# Job control: ^Z, fg, bg, and a terminal that only the front reads

The design of job control (SO-366). **Approved by the owner on Dec 30, 2026, with
its recommendations**; of question 2 they said: no special handling for a
program that takes `^Z` as a byte, a second terminal is fine. Section 8's units
are the work. When it was written nothing in the tree was built or changed:
it was written against sawos main at `3e2876c1f`, the toolchain pinned by
`sawlang.pin` (0.40.0, checkout `48744f2`), and sawbox as checked out on
Dec 29.

## For the owner

**What you would see.** At sawbox's prompt, once its shell does its half:

```text
$ ./spin                      a program that computes for ever
^Z
[1]+  Stopped                 ./spin
$ kill -9 %1
[1]+  Killed                  ./spin
$ ./stubborn                  a program that ignores ^Z
^Z                            nothing happens
^Z
[1]+  Stopped                 ./stubborn
$ cat &                       a background program that reads the terminal
[1]+  Stopped (tty input)     cat
$ fg
```

No key is added: `^Z` is the ordinary job-control key, and the shell ends
what it stopped with `kill -9`, as you ruled on Dec 22. A program in the
background that reads the terminal is stopped on its first read, so it holds
no place in the terminal's ring and the prompt stays yours. That closes the
hole of question 7 of `SO:server-limits`.

**What is proposed.** The kernel learns to **suspend** a process (every
thread of it, wherever it is) and to let it go on, as two more operations on
a process handle. `procd` does the rest through the signals it already
carries: `SIGSTOP`, `SIGTSTP`, `SIGTTIN`, `SIGTTOU` and `SIGCONT` get their
meaning, a `Wait` can report a child that stopped or went on, and a group
whose shell has gone is told to hang up. `ttyd` sends `^Z`, asks `procd`
whether a reader or a poller is in front, and answers a reader that is not
by stopping it. The shell's half stays in sawbox's shell, in ordinary Saw;
four small calls are asked of sawlang (Section 6).

**What it costs.**

- **On the IPC path, about 18 instructions in 15,174 (0.12 %)** on arm64,
  measured with `armprof_ipc`, for the one test the wake path needs
  (Section 2.5). The kernel text grows by under a hundred bytes for it, and
  a few hundred more for the two operations (supposed).
- **On a small board without `procd`, the same 18 instructions and nothing
  else**: the operations are two more entries in a table the kernel has, and
  no server is added (Section 7).
- **A program stopped in the middle of writing a file** does not keep the
  shell from that file: whoever asks for it next is let through, and the
  stopped program writes the rest when it goes on (Section 2.4).
- **Seven patches and a document** on our side, in a chain (Section 8), then
  sawlang's four calls and sawbox's shell.

**Decided, as recommended**

1. **What does `^Z` send?** *`SIGTSTP`, and a second `^Z` while a member of
   the group has not stopped sends `SIGSTOP`.* The first is what every
   editor and shell expects (they catch it to put the terminal back). The
   second cannot be caught, so a program that ignores the first is stopped by
   the second. Counted, not timed. The other ways: `SIGTSTP` only, which a
   program can ignore for ever; or `SIGSTOP` always, which stops an editor
   with the terminal still in raw mode (Section 5.2).
2. **Is a program that switches `ISIG` off a hole you accept?** *Yes.* It
   gets `^Z` as a byte and nothing can stop it from the keyboard. You ruled
   out an emergency key, and I add none. The program has to do three
   things (switch `ISIG` off, hold the front and not read the keys) to be
   out of reach; a reset ends it, and so does any second terminal. Section
   5.3 says what is left.
3. **A kernel stop, or a stop by signal that the program's own signal thread
   obeys?** *The kernel's.* The other cannot stop a program that computes
   (nothing in a process can stop its other threads), a Saw program has no
   signal thread to obey it, and a program that has hung its own thread
   cannot be reached. It costs the 18 instructions above. Section 3.
4. **What may a program in the background do?** *Write: yes, unless
   `TOSTOP` is on (it is off). Read: it is stopped (`SIGTTIN`), or, when it
   ignores that or its group has lost its shell, it gets an error and
   nothing is held.* A background poll is answered at once as ready, so it
   holds nothing either, and the read that follows is the one that stops.
   Taking the terminal: only as Linux has it, so that a background program
   cannot take it from the shell. This is Linux's rule, with those two
   simplifications, and it is the part that protects the ring.
5. **May a program in another session read the terminal?** *No: it gets
   `EIO`.* Today any process that opens the console can. A program started by
   `setsid` is out of reach of `^C` and `^Z` (they go to the front group
   alone), so if it may read, nothing stops it filling the ring. `setsid -c`
   is how a program is given the terminal. This changes what a `setsid`
   program may do; no case in the tree reads the console from one.
6. **Four calls from sawlang now.** *Yes.* A wait that reports a child that
   stopped or went on; a way for a program to ignore a signal itself; the
   terminal's settings as a value to put back; and a child started in the
   front, which can come later. Each makes sense on macOS and Linux, and
   sawlang's and sawbox's leads tried them on a Mac. Section 6.

**Left out on purpose:** `SIGTTOU` for a change of the terminal's settings
from the background (Linux stops the program, we let it); a signal that is
blocked holding back a stop (Section 4.4); `ptrace`; an emergency key; a
stop that a program can refuse.

## 1. What I ran, read and supposed

**(ran)** I built it or ran it here. **(read)** it is in the source or in a
document I name. **(supposed)** my judgement.

**What I ran**

- **The cost of the one test a stop adds to the wake path (ran).** A
  throwaway change to `kernel/core/threads.saw` and `kernel/core/pslot.saw`:
  a `Bool` in the process record and, at the top of `ready_push`, a load of
  it and a return. Built as the `armprof_ipc` image through the runner, and
  booted three times beside the unchanged one with `-icount shift=0` (the
  figure is instructions per round trip). Section 2.5.
- **The size of that change** with `llvm-size` on the two images (ran).
- Nothing else. The kernel operations, `procd`, `ttyd` and the runtimes are
  not built, and no case was written. The toolchain's std was read, not
  run. I did not boot the S3, the ESP32 or riscv32.

**What I read, and where**

- The kernel: `kernel/core/threads.saw` (`ThreadState`, `ThreadSlot`,
  `ready_push`, `ready_remove_process`, `set_level`), `kernel/core/sched.saw`
  (`pick_next`, `stays_running`, `section_keeps`, `teardown_process`,
  `end_begins`, `settle_doom`), `kernel/core/cpu.saw` (`running_elsewhere`,
  `set_retry_process`, `retry_wait`), `kernel/core/dispatch.saw` (`Kill`,
  `thread_named`, the lock and park ops), `kernel/core/refs.saw` (every wake),
  `kernel/abi/src/ops.saw` and `rights.saw`, spec §7 and §8.
- `procd`: `drivers/procserve/src/core.saw` (`kill_op`, `deliver`, `default_op`,
  `answer_wait`, `kill_group_op`, `set_pgid`), `sigset.saw`
  (`default_ends`), `drivers/procproto/src/wire.saw`, `signal.saw`,
  `drivers/svc-proc/src/main.saw` (`Host.kill`).
- `ttyd`: `drivers/svc-tty/src/main.saw`, `drivers/ttycore/src/tty.saw`,
  `termios.saw`.
- The runtimes: `rt/stdport/src/lib.saw` (`default_signals`),
  `rt/stdproc/src/procs.saw`, `rt/std/src/terminal.saw`, and
  `SO:std-on-sawos` §5 on signals.
- The toolchain's `std/process.saw`, `std/signal.saw`, `std/terminal.saw`,
  `runtime/ABI.md` and sawlang's `SL:posix-std`.
- sawbox's `sawbox.md` and `.sawtracker/docs/shell.md`, for what its shell
  asks of the system.
- The vendored toysh (`posix/toybox/patched/toys/pending/sh.c`).

## 2. The kernel's suspend

Two operations on a process handle, `ProcessOp.Suspend` and
`ProcessOp.Resume` (numbers 21 and 22; 17 is unused), gated by
`ProcessRight.Kill`, which every holder of a child's handle that may end it
has already. A right of its own costs one bit of twenty-five, and nobody
needs to give the one without the other. The name is not "stop" because
`kcore.cpu` has a machine stop already (`STOP`, `stop_poll`, `core_stopped`).

### 2.1 The mechanism

Every wake in the kernel goes through one function. I read each of the ten
places that make a parked thread runnable (`refs.saw` 733, 792, 2188, 2423,
2578, 2593; `sched.saw` 700, 838, 889; `dispatch.saw` 2485, the thread's
start): each writes `ThreadState.Runnable` and then calls `ready_push`. So:

- The process record gets `suspended: Bool`.
- **`ready_push` of a thread whose process is suspended does not link the
  thread.** It writes the new state `ThreadState.Suspended` and returns. The
  thread's answer was already written into its frame and its buffer by the
  waker, so nothing is lost: a reply, a timer's `TimedOut`, a lock's `Ok` all
  land, and the thread simply does not run.
- **`Suspend` of a process:** sets the flag; takes every thread of it off the
  ready lists of every core (`ready_remove_process`, which exists, walks all
  cores' lists) and marks each `Suspended`; and for a thread running on
  another core sets that core's reschedule flag and sends its interrupt
  (`wake_core`, which exists). Threads parked stay parked: they are
  `Blocked`, on a Waiter's list or a joiner's, and are not touched.
- **`pick_next`, in its `case Running` arm, before `section_keeps`**: a
  running thread whose process is suspended becomes `Suspended` and is not
  requeued. That is where the thread on the other core goes, at its next
  return to user mode (the interrupt brings it into the kernel; the flag
  makes `stays_current` false, so it takes the full path).
- **`Resume`** clears the flag and walks the thread slab (as `live_threads`
  and `ready_remove_process` do: bounded, no preemption point), and for each
  `Suspended` thread of the process writes `Runnable` and calls `ready_push`,
  which now links it and asks a core to switch if its level is above the
  running one's.
- **`Suspend` waits as `Kill` does.** If another core is running the process
  (`running_elsewhere`), the call sends that core the interrupt and answers
  `op_retry`, which waits without the lock until the core has left the process
  and makes the call again. The call is idempotent, so the second try
  finds the flag set, the lists empty and no core on the process, and
  answers `Ok`. When `Suspend` has answered, no instruction of the process
  runs until `Resume`. `Resume` does not wait.
- **A syscall of a suspended process is not begun** (`enter`, beside the check
  for a doomed one): the thread leaves the core with its frame as it is and
  makes the call after `Resume`. Without it two processes that suspend each
  other on two cores wait for ever (Section 9).
- The answers, in `Kill`'s order: the right (`AccessDenied` fault); the
  caller's own process (`NotSelf` fault; a process cannot suspend itself, and
  needs no way to: Section 4.3); a `Gone` process or one owed an end is
  `Revoked`; a `Created` process is a `BadState` fault, as for `Kill`, since
  it never ran. A process that is suspended already answers `Ok`, and so does
  a `Resume` of one that is not.
- `thread_named` (`dispatch.saw` 2748) lists the states a thread an op may
  name can be in; `Suspended` joins `Runnable`, `Running` and `Blocked`
  there. It is the only place that matches `Runnable` among the thread states
  (read: `grep` of `case Runnable`, and `set_level`'s `case _` writes the
  level of a thread on no list, which is right for `Suspended` too: its
  `Resume` pushes it at the level it has then).

### 2.2 Every state a thread can be in

Read from the source, one row for each, with what the suspended process still
owes and what it is owed.

| the thread is | what a suspend does to it | what is owed meanwhile |
|---|---|---|
| **running on the caller's core** | cannot be: the caller is the thread running here, and it is not of the target (`NotSelf`) | - |
| **running on the other core** | its core is sent the interrupt and the reschedule flag. The call answers `op_retry` until that core has switched away (`running_elsewhere`). At the switch `pick_next` marks it `Suspended`. A syscall it was making is finished first: the kernel lock orders it before or after the suspend, and a thread in a retry (`RETRY_ANSWER`) goes on when its wait ends, then switches | nothing |
| **ready** (on either core's lists) | removed by `ready_remove_process`, marked `Suspended` | nothing |
| **in its section** (`section_held`) | the section only keeps a thread on the processor against a sibling's preemption (`section_keeps`); the check for the suspend comes first in `pick_next`. The siblings are suspended too, so nothing waits for the section | nothing |
| **parked in a `Waiter.Wait`** | stays `Blocked` on the Waiter's list. A wake (an Event, an Interrupt, a message, a death, a Timer) writes the record into its buffer and calls `ready_push`, which marks it `Suspended`. The Timer keeps counting; its expiry is such a wake | the record is written and waits in the process's memory |
| **parked in a `Join`** | stays on the joined thread's list; the exit's wake is a `ready_push` | the exit code |
| **parked in a lock** (`LOCK_WAIT_OP`) | stays `Blocked`. A lock is **in-process**: `thread_named` faults a holder of another process, so holder and waiters are all of the suspended process and every one of them is suspended. Nothing outside is raised or held back by it; no priority inheritance crosses the boundary (`SO:priority-scheduler` §7), so a thread of another process never waits on a lock whose holder is suspended | nothing |
| **parked in `WAIT_WORD_OP` or `PARK_OP`** (a wakeable park, with a deadline) | stays `Blocked`; the deadline's expiry (`end_park`) and a `THREAD_WAKE_OP` are wakes. Only a thread of the same process can send the second, and none runs | the answer |
| **parked in a fused `Call`, waiting for room** (`call_pipe`) | stays `Blocked`. The room resume runs in the thread that frees the slot, reads the request from the suspended caller's memory and stages it: **the call goes out although its caller is suspended** | the reply |
| **parked in a `Call` or `Resolve`, waiting for the reply** (`call_claim`) | stays `Blocked`, tied to its exchange. The server's reply is copied into the caller's buffer (its held span) and the wake marks the thread `Suspended`. A server that never answers leaves it parked, as any server does; a server that dies answers `PeerClosed` | the reply, in the caller's buffer |
| **a server with a request open** (the process holds the obligation, `ReplyWait`) | the obligation stays open; its client stays parked. Nothing is answered while the server is suspended | **every client of that server waits until `Resume` or the server's death**: a death releases the obligation (`release_pending_calls`, `PeerClosed`) |
| **a client whose answer lands meanwhile** | the reply is written (the held span is asked for its current form, as for any parked thread) and the thread is `Suspended` with the answer already in its frame. `Resume` returns it | nothing is lost |
| **`Created`**: a thread made inert through a handle and started by another process after the suspend | `ThreadOp.Start` on it ends in `ready_push`, so it is `Suspended` as soon as it exists | - |
| **`Exited` or `Invalid`** | untouched | the exit code for a late join |

What a suspended process **owes** is therefore only what it owed before: a
reply to a client whose request it holds, an answer to a transfer it has
begun (Section 2.4), a console claim it holds (the teardown ends that) and
the interrupt line of a driver it is (the line stays as it was, and the
delivery's wake is held; a driver is not meant to be suspended, and the
holder of its handle can choose not to).

What it **is owed** arrives and waits: replies, timers' expiries, interrupts,
joins. `Resume` hands each over. A process can see that time has passed.

### 2.3 A kill of a suspended process

It works at once, and I checked each step in the source:

1. `Kill` (the arm of `process_op` in `dispatch.saw`):
   `running_elsewhere(target)` is -1, since `Suspend` answered only when no
   core runs it and none can start it; it is not doomed; so it goes to
   `kill_process`, as for a process whose threads are all parked. No retry,
   no wait on a core.
2. `teardown_process` takes the threads off the lists they could be on
   (`ready_remove_process`, `unjoin_process`, `unblock_process`: they walk by
   process, not by state) and its thread loop invalidates every slot that is
   not `Free`, `Invalid` or `Exited` (`case _`), so a `Suspended` thread is
   invalidated like a `Blocked` one. No state needs a new arm.
3. Calls parked on exchanges are released first (`release_pending_calls`), so
   a server answering a suspended client's request later finds
   `PeerClosed`, and a client of a suspended server that is killed is
   answered `PeerClosed`.
4. `procd` hears of it as of any death (the Waiter's `Process` attachment) and
   reports `SIGKILL` to the parent.

A suspend and a kill racing on two cores end in the kill: a kill that
arrives while a suspend still waits for a core finds the process running
elsewhere and takes the doom path it always takes, and the suspend's retry
then finds the process `Gone` and answers `Revoked`.

### 2.4 What a suspended program can hold elsewhere

The kernel holds nothing for a suspended process that it does not hold for a
parked one. The servers can:

- **A file under a transfer.** `SO:m6-posix` §3.3 says a read or write over
  8 KiB is whole against everything else on the file, that "a process killed
  mid-transfer releases the file at its death", and that the core "takes
  signals in `finish`, after the transfer (and M6 has no stop signals)". With
  job control a program can be suspended between two pieces of a transfer.
  The file would then stay held until `Resume` or the death: `cat big >
  /tmp/x`, `^Z`, and `echo a > /tmp/x` at the prompt has the shell itself wait
  behind the stopped program, where `^C` ends no call of a std program and
  `kill -9 %1` cannot be typed. So **a transfer of a suspended client gives way
  to whoever asks next**: a server that would hold a request behind a transfer
  asks the kernel, by the obligation of the transfer's `Begin`, which it has,
  whether that client is suspended (`ReplyOp.CallerSuspended`). If it is, the
  transfer ends there: its `Begin` is answered with the count moved so far, as
  a short one, or with `Restart` (5.4) when nothing was, since a read of 0 is
  the end of the file. The question is asked of every transfer that holds the
  file, since several reads may; a running client's is waited for as today.
  The client's runtime goes on with the rest in a new transfer
  when it runs again, an append at the end the file has by then. Nothing is
  written twice, and what is lost is that the whole was one piece to others. A
  request that waited already when the stop came waits on: it is no shell's,
  since the shell had a job in front, and `fg` or a kill ends it.
- **A held request at a server** (a pipe read, a poll, a `Wait` at `procd`):
  it stays held and its answer lands in the suspended program. For the
  terminal this is a real hazard, handled in Section 5.4: the line typed after
  `^Z` must not go to the reader that was just stopped.
- **A half-built spawn** (`SpawnBegin` without `SpawnGo`): one of `procd`'s
  `SPAWN_PENDING_MAX` places, evicted by the usual rule or released by the
  kill.

### 2.5 What it costs on the IPC path (ran)

`ready_push` runs on every wake, so the added load and branch is on the
round trip. I measured the cheapest honest form of it: a `Bool` on the
process record, read at the top of `ready_push` (the thread slot's `process`
is read there anyway, for `process_ending`). arm64, `-icount shift=0`, the
figure is instructions per round trip, the same in every batch of every boot:

| image | instructions per round trip |
|---|---|
| `armprof_ipc`, main | 15,174 |
| the same with the test in `ready_push` | 15,192 (**+18, 0.12 %**) |
| the unit as built (SO-477) | 15,218 (**+44, 0.29 %**) |

The round trip has two wakes, so about nine instructions a wake. `llvm-size`
on the two images: text +56 bytes, data +96 (the process record grew). The
test is on the path whether or not any process is ever suspended.

**As built, 44.** The figure of 18 was of the test in `ready_push` alone. The unit
also tests at each switch away from a running thread, at each trap (a call of a
suspended process is not begun) and at each return to user mode (a held call is
made again), with the bit kept in the thread's slot for the first two. The owner
took the 0.29 % on Dec 31, 2026.

Not measured, and what I suppose: riscv32's figure is somewhat larger (the
stats page's change cost 186 instructions there against arm64's 128); the
S3's `ready_push` is in the hot lists (`kernel/hot.txt`), so its IRAM grows
by a few words and `pipe_pingpong_hot`, `iram_check_clean` and `iram_full` on
the ESP32 must be run with the unit, as the rules say. **The
test can be made free** by folding the flag into the record's `state`
(`process_ending` already reads it and `ready_push` returns on `Gone`), at
the price of a `ProcessState.Suspended` that every `case Running` of the
process state must also list. I did not count those sites; I would take the
18 instructions and keep the field plain, and fold only if the S3's numbers
call for it.

## 3. Why in the kernel (the other way, weighed)

The other way: **`procd` and the runtime stop a process by a signal its own
signal thread obeys.** Then the kernel keeps nothing. What it would be, read
in the source:

- A **POSIX** process has a signal thread; a **std** program has none:
  `SO:std-on-sawos` §5 refused one ("no thread in every process") and made
  `procd` act on a program's behalf (`Default`). A stop by the program's own
  thread means a thread in every Saw program, 16 KB of stack each, or no stop
  for Saw programs.
- A thread cannot stop **another thread**. Nothing in the kernel suspends,
  lowers or parks a thread from outside: `ThreadOp` has no such operation,
  and `ProcessOp.BandMap` is for a process not yet started. The signal thread
  could set a flag its siblings read at their next call, which a loop that
  computes never makes: it cannot stop `./spin`. Nor can it take the
  processor by running at a higher level and spinning, which starves every
  other process on the core.
- A program that **ignores the signal, or never runs its signal thread** (it
  has blocked it, hung it, crashed its state, or is a raw program with none)
  is not stopped. The owner's purpose is the program that does not
  cooperate. `kill -9` is already independent of the program, since
  `procd` calls `ProcessOp.Kill`; a stop that depends on it is a stop for
  programs that do not need one.

With the kernel's suspend, what the program does does not matter: a
computing program, a program that ignores `SIGTSTP` (it is stopped by the
second `^Z`'s `SIGSTOP`), a program whose signal thread is blocked.

What it costs is Section 2.5: 18 instructions a round trip, a state, two
operations and a spec paragraph. Against it, nothing else in the system
needs to change on a board with no `procd` (Section 7).

## 4. `procd`: signals, waits and groups

### 4.1 What it does with each signal

`is_carried` refuses `SIGSTOP`, `SIGTSTP` and `SIGCONT` with `EINVAL`, and
`default_ends` drops `SIGTTIN` and `SIGTTOU` (read). `WAIT_IGNORED`
(`0x4000_000A`) contains `WUNTRACED` (2) and `WCONTINUED` (8), so a `Wait`
today accepts and ignores them. The new table:

| signal | `procd` |
|---|---|
| `SIGSTOP` | suspends the process at once. Never reaches it. Pid 1 is refused (`EPERM`), as `act_default` never ends it |
| `SIGCONT` | resumes it; discards any `SIGTSTP`, `SIGTTIN`, `SIGTTOU` pending for it (and a stop discards a pending `SIGCONT`); and, when the process watches it, posts it to its signal pipe as well, so a program can redraw |
| `SIGTSTP`, `SIGTTIN`, `SIGTTOU` | suspends it when its disposition is the default; posts it to the signal pipe when it is caught or watched; drops it when ignored (4.2) |
| a signal of another kind sent to a **suspended** process | held as pending until `Resume`, as Linux holds it, except `SIGKILL`, which ends it at once. `act_default` for a suspended process records the signal in the process's backlog set |

**A stop during an exec.** Between `SpawnBegin` and `SpawnGo` a process's
signals are held for the new image (`holding`), and a stop is held with them:
acted on earlier it would suspend the old image, which `SpawnGo` ends, and the
new one would run under a row that says stopped. It is made once the new image
has started. `KillGroup` counts such a process as one that still runs.

A suspended process's row (`Proc`) gets `stopped`, the signal that stopped
it, and two bits, **stop unreported** and **continue unreported**.

### 4.2 Who knows the disposition: the `Default` request grows

For a std program `procd` already acts for it: `Default` carries the set of
signals `procd` ends the process by (`rt/stdport` `default_signals`, from the
signals the parent left ignored less those a `SignalWatch` holds, and an exec
clears it). One more word, **`stops`**, names the signals of the three whose
default is to stop: the same derivation (a signal is in the set unless ignored
at start or watched). It is a field on the same request, so the wire grows by
eight bytes inside `BODY_BYTES`. A std program that does not call it is served
as today.

For a **POSIX** program the signal thread decides default actions and no
`Default` is sent today (read: `grep` of `ProcRequest.Default` finds only
`stdport` and `stdproc`). The core sends `Default` with an empty set and its
`stops`, at its start and when `sigaction` changes the disposition of one of
the three signals (a shell, an editor: rare, unlike `sigprocmask`, which
`SO:m6-posix` §3.8 rightly refuses to send). A program's own `raise(SIGTSTP)`
or `kill(getpid(), SIGSTOP)` is the ordinary `Kill` request on its own pid:
`procd` suspends the process while the calling thread waits for the answer,
and the reply lands in the suspended thread (Section 2.2), so the call
returns when the program is continued, as on Linux.

### 4.3 A process never suspends itself

It cannot (`NotSelf`), and needs no way to: every stop is asked of `procd`,
which holds the handle. A request made by a program for its own stop is held
by `procd` until the suspend has been made, as above.

### 4.4 A signal that is blocked

Linux holds a blocked `SIGTSTP` pending. `procd` does not see `sigprocmask`
(§3.8's reason), so a POSIX program that has blocked `SIGTSTP` is still
stopped by it. I know of no program that depends on holding one back; the one
that blocks it for a short critical section is stopped inside it, which
changes nothing it can see. Written down, and a case holds it.

### 4.5 `Wait` and `SIGCHLD`

- `WUNTRACED` and `WCONTINUED` become real options. A stop of a child is
  reported once, as the status word `(sig << 8) | 0x7F` (Linux's
  `WIFSTOPPED`), and a continue once, as `0xFFFF`; neither reaps the child.
  A wait without the option does not see them and keeps waiting. Of several
  changes the first born is answered, as for zombies. `WNOWAIT` looks without
  clearing the unreported bit.
- `SIGCHLD` is posted to the parent at a stop and at a continue as at an end
  (Linux does unless `SA_NOCLDSTOP`; the runtime's `SIGCHLD` only marks tasks
  to ask again, so it does no harm).
- A held `Wait` is a place of the parent's `WAITS_HELD_MAX`: unchanged.

### 4.6 Orphaned groups

A group is orphaned when no member's parent counts. A parent counts when it is
in another group of the same session and **started the member itself**.
`end_process` gives the children of a process that ended to pid 1, and on the
stock image pid 1 is a shell, in another group of the same session: without the
second half, the stopped job of a nested shell that ended would never be
orphaned. Linux leaves init out as a parent altogether, which would orphan
every job of a shell that is pid 1. So a row has a bit, set where a process is
given to pid 1. When the last such parent ends and a member of the group is stopped,
`procd` sends the group `SIGHUP` and then `SIGCONT` (POSIX, and Linux does).
Without it a shell that exits with a stopped job leaves a process nobody can
bring back. `procd` already ends a process through `end_process`, which has
the parent and group rows; the check is there. A read from an orphaned group
is `EIO` (Section 5.4).

### 4.7 One new request: `TtyCheck`

For `ttyd` (Section 5.4). `TtyCheck(kpid, front, op)` where `op` is read,
write or poll, answered **`Allowed`**, **`Stopped`** (the reader's group was
sent `SIGTTIN` or `SIGTTOU` and its default is to stop: the process has been
suspended, since `procd` suspends before it answers) or **`Refused`**
(`EIO`: ignored or watched, or the group is orphaned, or the process is in
another session than the terminal's), and with it the front group that
applies: `front` itself, or **home** (group 1, the terminal's first front)
when `front` has no live member. `procd` knows all of this: the pid of a
`kpid` (`find_kpid`), its group and session, `GroupRuns`, and its `stops`
set. A process that `procd` does not know (root started it: `find_kpid` has none)
is `Allowed`, as today. It answers at once from its tables, and suspends before it does when the
answer is `Stopped`.

## 5. The terminal

### 5.1 What exists (read)

`ttyd`'s foreground group is a field, `group`, set to the constant
`FOREGROUND = 1` at start and changed by `TIOCSPGRP` (any caller, no check);
`TIOCGPGRP` answers it. A signal character becomes a bit in `Tty.sigs`
(`take_signals`), and `kill_group` posts `KillGroup(group, sig)` to `procd` on
the connection it has to it, never waits (`procd` may be waiting on `ttyd`
while it launches its first programs), and drops the claim of the answer.
`VINTR` and `VQUIT` only: there is no `VSUSP`. A read is held in the one
table of held requests (`core.held`) with its obligation, tried in the order
they came after each byte. Every process of the session shares one
description of the terminal, so one connection and its ring of 16
(`SO:server-limits` §4.2, question 7). The first comment of the issue (the
shell's half is sawbox's) is taken as given.

### 5.2 `^Z`

`VSUSP` (0x1A) joins `VINTR` and `VQUIT` under `ISIG`. A typed `^Z` echoes
as `^Z` (`ECHOCTL`), flushes nothing, and raises `SIGTSTP` for the front
group. Three rules, none of them a time:

- **The home group is not stopped.** If the front group is **group 1**
  (every process of an image whose shell has no job control, toysh among
  them, and sawbox's shell at its prompt when it is pid 1), `^Z` is an
  ordinary byte as today. *Why this matters:* the vendored toysh sets
  `SIGINT` only (`sh.c` line 4776: "TODO Set up signal handlers and grab
  control of this tty"), it would be suspended by its own `^Z`, and a toysh
  that waits for a stopped child without `WUNTRACED` waits for ever. With the
  rule an image that does not use job control behaves exactly as today, and
  pid 1 is never suspended in any case (4.1).
- **A program that ignores it is stopped by the next.** `ttyd` waits for the
  answer to each `KillGroup` (it attaches the claim to the Waiter it has;
  today it drops it). The answer says how many members of the group were not
  stopped when `procd` had finished: a default-stop member is stopped (the
  suspend came before the answer), one that catches or ignores is not. A
  `^Z` that arrives while the last answer for this front group said
  *some are running* sends **`SIGSTOP`** to the group instead of `SIGTSTP`.
  The state is cleared when the front group changes. It counts answers and
  not seconds, so a loaded host changes nothing; at worst a program that was
  just about to stop itself (an editor that caught the first, restoring the
  terminal) is hit by the second and stopped with the terminal still in the
  mode it had, which the terminal's own rule restores (5.5).
- **An ended front falls to home.** `KillGroup` of a group with no member
  answers `ESRCH`. `ttyd` then makes the front **home**, sends the signal
  again once to it (not for `^Z`, which is then an ordinary byte), and goes
  on. That is the second comment of the issue: after `setsid -c true`, whose
  group has ended, `sleep 5` and `^C` reach the shell's group, even from a
  shell that never takes the terminal back; a shell that does take it back
  finds nothing to correct.

### 5.3 A program that ignores `^Z`, or has switched `ISIG` off

| the front program | the first `^Z` | the second |
|---|---|---|
| default disposition | stopped (`procd` suspends it before it answers) | the shell has the prompt back |
| catches or watches `SIGTSTP` | its handler runs; if it does not stop itself, the answer says it runs | `SIGSTOP`: stopped |
| ignores `SIGTSTP` | dropped; the answer says it runs | `SIGSTOP`: stopped |
| computes for ever, with the default | stopped: the kernel's suspend does not ask it | - |
| has its signal thread hung or its `Default` set absent | `SIGTSTP` is posted to a pipe nobody reads; the answer says it runs | `SIGSTOP`: stopped. This is what a signal stop alone could not do |
| **has switched `ISIG` off** | `^Z` is a byte for the program | a byte again |

The last row is the hole. Linux has it, with a second terminal and `kill`
to close it. What is left to the person here: **the program's own exit, a
second terminal if the board has one (there is none today), or a reset.**
A shell cannot be reached either, since the person cannot get to it. What I
considered and did not take:

- an emergency key `ttyd` honours whatever `ISIG` says: ruled out;
- honouring `^Z` with `ISIG` off while no read is waiting: it would eat the
  type-ahead of a raw-mode program that is busy drawing, and "no read is
  waiting" is a timing property in the program, not in ours;
- refusing a program's `ISIG` off unless the program reads in the front:
  `std`'s `Terminal.raw` sets it on a held mode (Section 5.5) and the program
  is in the front by then; it prevents nothing.

I recommend accepting it. The hole is narrow (the program must clear `ISIG`,
hold the front and not read or not let go), and it needs a program that
chose it.

### 5.4 Who reads: the background reader, the writer, the orphan

**The check.** On every terminal `Read` and `Poll` for input, `ttyd` asks
`procd` `TtyCheck(kpid, front, read)` and **holds the request only while it
waits for the answer**, by posting the check with a claim attached to its
Waiter, as it does for the driver. It never calls `procd` (a call would block
the line discipline and the echo while `procd` is in a long spawn; the
comment in `svc-tty` explains the cycle of the first programs' launch). A
check that cannot be posted because the ring is full is answered `EAGAIN` to
the client; no request waits on a check that was never made. Cost: one
`procd` round trip for a read, which is a typed line or a key, so none that a
person feels. The kernel pid is what `ttyd` has (`Incoming.pid`, stamped by
the kernel); the group is `procd`'s, so there is no cache to go stale.

| the answer | what `ttyd` does |
|---|---|
| `Allowed` | the read goes on as today |
| `Stopped` | the reader's group has been suspended. The request is **answered `Restart`**, a new nsproto errno, and holds no place. The reply lands in the suspended thread; the runtime's terminal read (`sosstd`'s and `sosposix`'s) issues the read again when the program is continued, which is checked again. On Linux a read is restarted in place in the same way |
| `Refused` | `EIO`; nothing held |

**A poll** for input from a program that is not in front is answered at once
as ready (`POLLIN`) and not held. A held poll takes a place of the shared ring
as a held read does, and a background program that polls is the same hole.
The program then reads, and that is where it stops. A program that ignores
`SIGTTIN` and loops on poll and read spins on `EIO` and holds nothing: its
own processor time, and it is a background program.

**The limit that is the point of the issue.** A program in the background
posts one read and the group is stopped. A program that has posted sixteen
before the check answered (a raw program) gets sixteen answers, and the
places are free again at once, since no read is held for a group that is not
in front. The ring is free whatever the background does.

**Writers.** `TOSTOP` joins `lflag` (default off). A write from a group not in
front with `TOSTOP` on is checked as a read is, with `SIGTTOU`; with it off
there is no check and no cost on the path that every `print` takes (the
check would double it). A program that ignores or watches `SIGTTOU` writes
anyway, as Linux has it. Changes of the terminal's settings (`TCSETS*`,
`TIOCSWINSZ`) are **not** checked: a shell's `tcsetattr` after a job would be.
This leaves a background program able to put the terminal in raw
mode, which the terminal's own rule undoes when the front changes (5.5).

**Taking the terminal** (`TIOCSPGRP`) is checked, by Linux's rule: the caller's
session is the terminal's and the new group is one of that session that has a
member; a caller that is not in front is stopped by `SIGTTOU`, unless it
ignores the signal, which a job-control shell does before its first prompt
(6.2). Unchecked, any background program could name its own group and hold
sixteen reads in front, and the shell's own read, whose `SIGTTIN` is ignored,
would be `EIO` at its prompt: the end of its input, and with a shell as pid 1
the end of the machine. A program that ignores the signal on purpose can still
do it, as on Linux. It is a `TtyCheck` of its own kind.

**The orphaned group.** `procd` answers `Refused` for a read from a group that
is orphaned (4.6), so a job whose shell has gone gets `EIO` and not a stop
nobody can answer. The front group itself is never "background".

**Another session.** `procd` answers `Refused` for a reader whose session is
not the terminal's. The terminal's session is the one of its first front
group (group 1's), and changes when a session leader asks `TIOCSCTTY`, which
today answers `Ok` and does nothing. `setsid -c` is that call. Today any
process that opens `/dev/console` reads; with this change one in another
session gets `EIO`.

**A held read or poll is asked about again when the front moves.** A program
waiting in `read` when `^Z` is typed has its read held at `ttyd`, the oldest in
the table, and the next line goes to the oldest. So would the reads of a helper
that a job in front left behind (`sh -c 'cat </dev/console & exit'`): they were
`Allowed` when they were made, are older than the shell's, and sixteen of them
leave the shell no place, with no key pressed. So every held read and every
held poll is marked **at each change of the front** (`TIOCSPGRP`, the fall to
home) and when `^Z` or `^C` is typed, and a marked one is checked again before
it is given anything: `ttyd` posts a `TtyCheck` for it, and while that is out
the line waits. `procd` handled the `KillGroup` before it handles the check
(one connection, in order), so a stopped program is `Stopped`, its read is
answered `Restart`, and the line goes on to the shell's read. The dialogue
cases hold both (Section 8, unit 7).

### 5.5 A stopped program's raw mode

`std`'s `Terminal.raw` puts the settings on a description of its own
(`TCSETSHELD`): a second description that asks while one holds is answered
`EBUSY` (`Tty.holder`), and the settings come back when the description's last
client has gone. A program suspended in raw mode still holds, so the shell's
editor (a second holder) would be refused while a job is stopped. The rule:
**the held mode follows the front.** `ttyd` records the holder's process
(`kpid`) with the hold. When `TIOCSPGRP` moves the front **away from the
holder's group**, the settings from before the hold are put back and the hold
is kept aside; when the front **returns** to the holder's group the held
settings are put in force again. The shell takes the terminal back after a
job stops; the job's `fg` gives it back. A shell does not save and restore
modes per job, which on Linux it must do by hand. This is the rule I am least
sure of (Section 9); the alternative is that the shell saves and restores
(`tcgetattr`, `tcsetattr`), which std has no call for.

## 6. What `std` must offer the shell

What is in the toolchain at the pin (read, 0.40.0):

| the shell needs | std has |
|---|---|
| a child in a group of its own | `Command.new_process_group()`; `spawn(in_group_of:)`; `new_session()` |
| the terminal's group | `Terminal.foreground_group()`, `set_foreground_group(group)` (ours since SO-463, `TIOCSPGRP`) |
| a signal to a process or a group | `Process.signal(id, SystemSignal)`, `signal_group(group, SystemSignal)`; `SystemSignal.named("CONT")` has `SIGCONT`, `named("TSTP")` and `"STOP"` too |
| its own group | `Process.lead_group()`, `Process.identity()` |
| a child's end | `Child.wait()`, `wait_first(children)`, `ExitStatus` with `Exited` and `Signaled` |
| a program that ignores a signal for its children | `Command.ignore_signal(SystemSignal)` |

What is **not** there, and the smallest call to ask for in each case. All four
must work on macOS and Linux, which is why each is the call those systems
make.

1. **A wait that reports a stop or a continue.** `ExitStatus` has no
   `Stopped`, `__saw_rt_proc_exit_status` reports a stopped child as "still
   running", and `SL:posix-std` lists this as "later, and
   wanted: `wait_change`". Ask for:
   `ChildChange { Ended(ExitStatus), Stopped(signal), Continued }`, a
   non-blocking `Child.change() -> Result<ChildChange?, SystemError>`, and
   `Child.wait_first_change(children) -> Result<(index, ChildChange), _>`,
   built on one seam, **`proc_change(pid) -> word`** (`waitid` of
   `WSTOPPED | WCONTINUED | WNOHANG` on a host; it consumes the report and
   not the child) and one wait descriptor, **`proc_change_fd() -> word`**,
   readable while any child has a change nobody looked at (a self-pipe fed
   by a `SIGCHLD` handler on a host; `procd`'s held `Wait` on sawos). Neither
   Linux's `pidfd` nor macOS's `EVFILT_PROC/NOTE_EXIT` says "stopped", so a
   descriptor per child cannot be the answer; a pipe fed by `SIGCHLD` is
   what a host has. A runtime without it can poll `proc_change`, as the
   exit status's contract allows.
2. **Ignoring a signal oneself.** The shell must ignore `SIGTSTP`, `SIGTTIN`
   and `SIGTTOU` before its first prompt, as every shell does. A watch that
   throws the signals away does not do: on a host a background read whose
   `SIGTTIN` is *caught* never returns `EIO`; it gets the signal again and
   again (93,190 times in 0.3 s on macOS, run by sawbox's lead; `EINTR` for
   each, by sawlang's), and `tcsetattr` with `SIGTTOU` caught fails with
   `EINTR`. Ignored, the read is `EIO` at once and `tcsetattr` works. So std
   gets an ignore for the program's own process, beside
   `Command.ignore_signal`, which is about a child; a child is at the default
   again whatever its parent ignores. `Signal.TerminalStop` and `Continue`
   are watched by a program that redraws; watching the other two is left out
   until somebody has a use for it. On sawos an ignored or watched signal
   leaves `procd`'s `stops` set (4.2).
3. **The terminal's settings by value.** A program that dies in raw mode, or
   is stopped hard in it, leaves a host's terminal raw. A shell takes the
   settings once at its start and puts them back when a job leaves the front.
   `Terminal.raw` gives back only what it found. Ask for `Terminal.settings()`,
   a value nobody looks into, and `Terminal.apply(&settings)`. On sawos the
   held mode follows the front (5.5), so there the call changes nothing in
   that case.
   **And a start in the front,** which can come later: the window between a
   start and `set_foreground_group` is harmless here (the child stops before it
   reads; the shell then sets the front and sends `SIGCONT`). For a start with
   no stop, `Command.in_foreground(&Terminal)`. macOS needs no other way for
   it: a `posix_spawn` that starts suspended, then `tcsetpgrp`, then `SIGCONT`,
   never stopped for `SIGTTIN` (run by sawlang's lead); on Linux the child does
   both calls before its `exec`. On sawos it is a flag of `SpawnBegin` that has
   the new process's runtime set `TIOCSPGRP` before `main`.
4. **`SIGCONT` to a group** needs nothing: `Process.signal_group` with
   `SystemSignal.named("CONT")` is it. A `fg` of a stopped job is
   `set_foreground_group`, `signal_group(CONT)`, then the wait of 1.

A pipeline whose first program has ended before the last one starts keeps its
group: `procd` counts a child that has ended and was not waited for
(`group_in_session`, read), as macOS does.

What the shell may rely on from sawos, in short: a child in a group of its
own that reads the terminal in the background is stopped before it holds a
place, `wait_first_change` says so, `signal_group(CONT)` lets it go on,
`kill -9` ends it whatever its state, and a group whose shell ends while
stopped is sent `SIGHUP` and `SIGCONT`. `tcsetpgrp` from the background does not
stop a caller that ignores `SIGTTOU`. What it must do itself: ignore the three signals, take the
terminal back after each job in front (the second comment of the issue), save
its own terminal settings if it wants them exact (5.5 gives it the held mode
back for `Terminal.raw`; it gives it no more).

## 7. What a small board without `procd` pays

A board with no `procd` has no POSIX processes, no `ttyd` and no shell:
nothing sends `Suspend`. It still pays for the kernel's part:

- **The test in `ready_push`:** 18 instructions per round trip on arm64
  (Section 2.5) and one `Bool` in each process record. Nothing is on a path
  that has no wake.
- **Code:** two more arms in `process_op`, one more arm in `thread_named`, a
  few lines in `pick_next` and the two walks. A few hundred bytes of flash
  (supposed, not counted). On the S3, `ready_push` is in the hot lists, so it
  is the few words of the test that go to IRAM, and `iram_full` on the ESP32
  is the case that says whether they fit.
- **A key to leave it out** is possible (`hot` already groups functions) but
  not worth adding: the test is a `Bool` and a branch.
- **A `ThreadState` value** (`Suspended`). A thread row in the stats page
  (`SO:stats-page` P5, not built) would read it as stopped; the column is
  there for it.

Nothing else: no server, no thread, no table, no change to a driver or
`root`. `procd`, `ttyd` and the runtimes pay only in images that have them,
and a std program that does not name `stops` pays one word in its start's
`Default`.

## 8. Units

In this order, each one patch that can be tested when built, ours apart from
sawlang's and sawbox's. No test asserts a time. Where one waits it waits on
what another thread does; where one asserts that something does not happen,
a stalled host can only make it pass (the direction the rules ask for).

**U1. The kernel's suspend** (`ProcessOp.Suspend`, `Resume`,
`ThreadState.Suspended`, the record's flag, `ready_push`, `pick_next`,
`thread_named`, `sos.Process.suspend` and `resume`, spec §7 and §8: the
paragraph that says a suspended process owes what it owed and that `Kill`
works on it). A new case family
`tests/cases/gate/suspend.toml`.

- *Tests:* each row of Section 2.2 on a thread that counts into memory the
  parent shares: **ready** (the count does not move while the parent yields a
  fixed number of times, and moves once the parent resumes and waits on it),
  **parked on a Waiter** whose Event the parent signals while it is suspended
  (it does not run; after `Resume` it does and sees the wake), **parked on
  a Timer** that expires meanwhile (the parent waits for its own Timer to
  have passed the child's, a one-sided bound), **a call whose reply lands**
  while suspended (a server in the image replies), **a server with a request
  open** whose client stays parked and answers `PeerClosed` when the server
  is killed, **a lock holder and its waiter**, **a thread started into a
  suspended process**, **a kill of a suspended process** with a thread in
  each of those states (the teardown line, the clients' `PeerClosed`, the
  `Process` waiter woken), an idempotent suspend and resume, `Created`
  (`BadState`), self (`NotSelf`), no right (`AccessDenied`). **Two cores**
  (`core_suspend`, with the `core_*` cases, on both boards): a process
  spinning on core 1 on a counter, suspended from core 0; after `Ok`
  the counter never moves while core 0 yields; its thread came off core 1
  (the core's row in the stats region or the child's own `running_elsewhere`
  probe). `core_suspend_kill` suspends and kills at once from two threads.
- *Red:* `ready_push` without the hold (a wake lands in a suspended process
  and the child runs); `pick_next` that requeues the suspended thread;
  `Suspend` answering `Ok` while the other core still runs the process (the
  two-core case, with the probe hook that holds the second core in user mode
  until the suspend has returned, so the red does not depend on the host's
  speed); a `Resume` that does not push; a `thread_named` without the arm
  (a `THREAD_WAKE_OP` of a thread that the process resumed); a teardown that
  skips a `Suspended` slot.
- *Before it merges:* `armprof_ipc` with and without it (Section 2.5), the
  S3's `pipe_pingpong_hot` and `iram_check_clean`, `iram_full` on the ESP32,
  the stack-peak cases, `core_unmap` and the cases beside `Kill`.

U1 also has `ReplyOp.CallerSuspended`, on an obligation the caller holds, with
its cases (a client that runs, is suspended, goes on, is gone), and its user in
`nscore`: a request that would wait behind a transfer whose client is suspended
ends the transfer. Hosted, over the fake `Port`; red without the question, and
red when a running client's transfer is given up. If U1 grows too large for one
sitting, this is a patch of its own after it.

**U2. `procproto` and `procserve`** (hosted, over the fake `Host`, which
gains `suspend` and `resume`): `SIGSTOP`, `SIGCONT`, `SIGTSTP`, `SIGTTIN` and
`SIGTTOU` as in 4.1; `Default`'s `stops` word; the status words `0x7F`
and `0xFFFF` and the wait options; the unreported bits; `SIGCHLD` at a
stop and a continue; pending signals of a suspended process; the orphan
rule's `SIGHUP` and `SIGCONT`; `TtyCheck` with every answer (front, background,
ignored, orphaned, another session, an ended front falling to home); pid 1
immune; a spawn half built when the signal arrives; a stop during an exec,
made once the new image has started; a reader that `procd` does not know; a
nested shell under pid 1 that ends with a stopped job, whose group is orphaned,
and a stopped job of pid 1 itself, which is not; `TIOCSPGRP`'s check from the
front, from the background with `SIGTTOU` ignored and not, from another
session, and for a group nobody is in.

- *Tests:* a hosted test for each row, in the existing `model.saw` style and
  the interleaving tests for the wait (a stop that comes between two waits).
- *Red:* `mutants.toml` rows: `WUNTRACED` ignored (a wait that never sees a
  stop); a stop reported twice; a `SIGCONT` that leaves the pending `SIGTSTP`;
  a suspended process that dies on `SIGTERM` at once; `TtyCheck` that
  answers `Allowed` for a background reader; an orphan that is not told.

**U3. `svc-proc` over the kernel** (`Host.suspend` and `resume`) and the
spawn flag of 6.3 on the `procd` side. *Tests:* boot cases `procd_stop`,
`procd_stop_wait`, `procd_cont`, `procd_kill_stopped` (`kill -9` of a child
computing for ever, after `SIGSTOP`, each reported by `Wait(WUNTRACED)`),
`procd_stop_orphan` (the shell ends with a stopped job; the job ends on
`SIGHUP`). *Red:* a `Host.suspend` that does nothing (the child runs on); a
resume that is not made.

**U4. The runtimes** (`sosstd`/`sosstdport`: the `stops` set, the new
seams as far as sawlang has made them, `Restart` retried in the terminal
read; `sosposix`: `wait4`'s flags and statuses, `kill` and `raise` of the
five signals, `sigaction`'s `Default`, `core.raise_self`'s refusal removed,
the status macros; the Linux numbers and layouts stay in `posix/rt/src/linux/`
as `posix_split` holds). *Tests:* hosted tests of the core and of `sosstdproc`
over the fake line (a `Restart` is read again, a stop's status word); the
`posix_*` cases for `waitpid(WUNTRACED)`, `raise(SIGSTOP)` returning after
`SIGCONT`, a handler for `SIGTSTP` that runs and one that does not;
`posix_limits` and `toybox_jobs` unchanged. *Red:* a `Restart` handed to the
program as an error; a `raise(SIGSTOP)` that returns at once.

**U5. `ttycore`** (hosted): `VSUSP`, `TOSTOP`, the escalation state (counts
and the front's change), the recheck mark on a held read, the rule for the
held mode that follows the front. *Tests:* each over the fake, in the style
of `signals.saw`. *Red:* a `^Z` with `ISIG` off that raises a signal; a
second `^Z` that sends `SIGTSTP` again; a held mode that is not put back when
the front moves; a line given to a read that is marked for a check.

**U6. `ttyd`**: `^Z` and the escalation through `KillGroup`'s answers, the
`TtyCheck` posts and their claims on the Waiter, the answers of 5.4, polls
answered ready, the ended front falling to home, the held mode, `TIOCSPGRP`
and the group of a `Restart`. *Tests:* the gate's terminal cases
(`terminal.toml`, `std_terminal.toml`, `procd_clients.toml`) all unchanged
(an image without job control behaves as today: the case that holds it types
`^Z` at toysh and sees the byte); then the cases of unit 7.
*Red:* a `KillGroup` that drops its answer (the second `^Z` never escalates); a
check that holds the read until the answer and never frees it; a poll held for
a background group (the ring fills: a case posts the places and a
neighbour must still be served, as `hog` and `hog-neighbour` do).

**U7. A shell in the tree and the cases at the prompt.** A C program,
`posix/tests/jobs/jobshell.c`, a minimal job-control shell over musl
(`setpgid`, `tcsetpgrp`, `waitpid(WUNTRACED)`, `kill`; it ignores the three
signals as 6.2 asks of a real one), with the programs the issue names:
`spin` (computes for ever), `stubborn` (ignores `SIGTSTP`), `ttyread` (reads
the terminal), `tstp` (catches `SIGTSTP` and stops itself). The cases, each a
`dialogue` (typed after what the console has printed, so the host's speed
changes nothing): **`^Z` of `spin`, the prompt, `kill -9`, the prompt**;
**the same for `stubborn`, two `^Z`**; **`fg` and `bg` of a pipeline of two**
(both stopped, both resumed, the count in memory moves after the resume);
**a background `ttyread`**, stopped at its first read, the shell's own prompt
still read; **the line typed after `^Z`** reaches the shell and not the
stopped reader; **`setsid -c true`, then `sleep 5` and `^C`**; **a program stopped in
the middle of a large write, and the same file written and read from the
prompt**; **a helper left behind with sixteen reads, and the shell's prompt**;
**a background program that takes the terminal**, which is stopped; **an orphaned
stopped job** ends on `SIGHUP`; **a background program that posts many
reads** while a neighbour is served; the same with `ISIG` off (it records
that `^Z` is a byte, and that a kill from a second process ends the program).
*Red:* each unit's own, run here end to end.

**U8. Documents.** `docs/userspace.md` (job control: what a shell may rely on),
`SO:m6-posix` §3.7 and §3.8's notes (superseded where they say "M6 has no stop
signals", "refuses `SIGSTOP`, `SIGTSTP` and `SIGCONT`", and that the foreground
group never changes), `SO:server-limits` question 7's last paragraph, and
`docs/formats.md` if a row is added. Not a patch of code; it lands with U6.

**Not ours:** sawlang's four calls of Section 6 (a release; sawbox develops
against main meanwhile), and sawbox's shell: groups, `fg`, `bg`, `jobs`,
`kill %1`, the line `[1]+ Stopped`, taking the terminal back, ignoring the
three signals, a warning when it exits with stopped jobs.

## 9. What could be wrong

- **Two processes that suspend each other, on two cores.** Two kills cannot
  wait on each other for ever: a kill dooms its target before it waits, and a
  doomed process is ended at its next entry to the kernel (`enter`,
  `settle_owed`), so the second kill is never made. A suspend dooms nobody.
  Without a rule, A's `Suspend` of B waits until B has left its core, while
  B's of A waits until A has left its own, and the machine stands still. The
  rule is `enter`'s: a syscall of a process that is suspended is not begun;
  its thread is switched away from first, and the call is made from its frame
  after `Resume`. U1 has the case, in which each of two processes holds the
  other's handle, and a suspend against a kill both ways round.
- **I measured arm64 only.** The riscv32 and Xtensa figures are supposed
  (Section 2.5), and the S3's hot path has less room than arm64's.
- **The held mode that follows the front** (5.5) is the largest thing in the
  terminal's part and the one I am least sure is right. Its edge: a program
  that sets raw mode, is suspended, and whose shell has put the settings back;
  on `fg` the settings return, but the program's own copy of what it set
  (a read of `TCGETS` meanwhile) differs. The alternative, that the shell
  saves and restores, needs a std call that does not exist.
- **The escalation counts answers.** If `procd` answers `KillGroup` for a
  member that catches `SIGTSTP` and stops itself a moment later, the next
  `^Z` is `SIGSTOP`. An editor whose first `^Z` is slow is stopped hard;
  the held mode (5.5) is what makes that harmless to the shell. I would watch
  for a program that treats the second as bad.
- **A background poll is answered as ready** (a deviation from Linux, whose
  poll says nothing of job control). A program that ignores `SIGTTIN` and
  loops on poll and read spins on `EIO`. It holds nothing; it uses its own
  time.
- **`Restart` is an errno of the wire** that every terminal reader's runtime
  must read again. `sosstd` and `sosposix` are ours; a program with its own
  client of `nsproto` gets the raw errno.
- **Another session's read is `EIO`**, a change for a program that opens the
  console from a `setsid`. Nothing in the tree does.
- **A blocked stop signal still stops** (4.4). A program that relies on
  holding one back is the case, and I know of none.
- **A large write that was stopped is no longer whole** to other programs when
  one of them asked for the file meanwhile (2.4). Linux promises no more for a
  write that a signal cut short.
- **A suspended server** keeps its clients waiting for as long as it holds
  their requests. A `top` that shows a state `T` would help.
- **`procd` serves one request at a time**, so a check made while `procd` is
  in the long step of a spawn waits for it: a typed line is delayed that much
  (as a `KillGroup` is today).
- **No run on sawos of any of it.** The tree has no job-control program, and
  the shell that will use it is in another repository; unit 7's `jobshell.c`
  is what stands in, and it is C over musl, which is a different client
  from sawbox's std shell. U4's std seams cannot be run until sawlang has
  made the calls of Section 6.

## 10. What the code or the older designs contradict

- **The issue says** ttyd "has one foreground group, the shell's own, that
  never changes". It is a field that `TIOCSPGRP` sets (`svc-tty`
  `main.saw`, and `std`'s `Terminal.set_foreground_group` calls it); what is
  missing is that anything uses it. It has no session, either: `TIOCSCTTY`
  answers `Ok` and changes nothing.
- **The issue says** `procd` refuses `SIGSTOP`, `SIGTSTP` and `SIGCONT`; also
  `SIGTTIN` and `SIGTTOU` are carried but never acted on (`default_ends`), and
  a `Wait`'s `WUNTRACED` and `WCONTINUED` are not refused: `WAIT_IGNORED`
  accepts and drops them.
- **`SO:m6-posix` §3.3** bounds a stalled transfer by "M6 has no stop
  signals". With this design it has them, and a suspended program can stall a
  file until `fg` or `kill -9` (2.4).
- **`SO:m6-posix` §3.7** says the foreground group is "the group of the
  process that first opened the terminal (pid 1)". The code has the constant
  `FOREGROUND = 1`, which is the same in an image where pid 1 is the first
  process.
- **The toysh we ship does not ignore `SIGTSTP`** (`sh.c` sets `SIGINT`
  only), so a `^Z` that stopped the front group would stop it and pid 1 with
  it. The rule that the home group is never stopped (5.2) is not in the
  issue; without it the toybox images lose their console at a stray `^Z`.
- **`std`'s docs already say** (`new_process_group`) that a child in a group
  of its own that reads the terminal "is stopped by the system with a
  `SIGTTIN` that nobody answers". That is true on a Mac and untrue on sawos
  today; with this design it is true on both.
- **sawbox's `shell.md`** takes "the seven signals `std` can watch" and
  `wait_change` as given for Ctrl-Z. Neither suffices: a job-control shell
  has to ignore `SIGTSTP`, `SIGTTIN` and `SIGTTOU`, which `Signal` cannot
  name (6.2), and `wait_change` is still "later, and wanted" in the
  `SL:posix-std`, not in 0.40.0's `std`.
- **`SO:server-limits` question 7** says a program that ignores `^C` and
  posts 16 reads "keeps the shell from its own prompt". With the rule of
  5.4 the 16 reads are answered, not held, so it does not; and it cannot
  then be said that "`^Z`" alone protects the ring: the stop is for the
  front, the check is for the background.
