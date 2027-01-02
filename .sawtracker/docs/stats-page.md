# The stats page: what a `ps` and a `top` need

The design of the stats page (SO-380). **Approved by the owner on Dec 30, 2026,
with the changes of the section "Decided on Dec 30"**, which stand in place of what
is said of the same things after it. When it was written nothing in the tree was
built or changed. Written against sawos main at `244940478`, the toolchain pinned by
`sawlang.pin` (checkout `48744f2`), and sawbox as checked out on Dec 29.

## For the owner

**What is proposed.** The kernel already has the two things you asked for:
`ProcessNext` walks the processes, and `StatsRegionMap` maps a read-only page
the kernel keeps. The page is too thin for a `top`. It has each process's trap
counts and pid and nothing else: no run time, no threads, no word on who is
alive, no memory, no name. I propose to fill the page, keep it **small**, give
it a rule a reader can follow while the kernel writes, and hand the right to
read it to the programs an image names.

What `ps` and `top` would show on sawos (the numbers are made up; every column
is one the page or `procd` can fill):

```text
$ ps
  PID  PPID  S  THR  MAPPED     TIME  NAME
    1     0  S    3    212K  0:00.04  root
    2     1  S    2     96K  0:00.01  namespaced
    3     1  S    1     64K  0:00.00  piped
    4     1  S    2    128K  0:00.02  procd
    6     4  S    1     88K  0:00.31  svc-net
   11     4  S    1    420K  0:00.52  sh
   19    11  R    1    140K  0:07.90  sort /tmp/big
   20    11  R    1     52K  0:00.01  ps

$ top
top - up 0:12:41   2 cores   8 processes (2 running)
cpu0  94%   cpu1  41%                            (sampled every 10 ms)
  PID  S  THR  %CPU     TIME  MAPPED  NAME
   19  R    1  93.0  0:07.90    140K  sort /tmp/big
    6  S    1   3.0  0:00.31     88K  svc-net
   20  R    1   1.0  0:00.01     52K  top
```

There is no user/system split (the kernel does not keep one), no owner (there
are no accounts), and "mapped" is what a process has mapped, not what it
touches. Servers have a short name they were given, and a POSIX program has
its command line.

**How.** One read-only region, a few pages for a big image and under 2 KiB for
a small one. It holds a header, a table of cores, a table of processes and a
table of threads. Each row says what it describes and whether it is alive. A
program reads a row between two looks at the row's sequence word, and tries
again if they differ, which is ten lines (Section 4). Run time is **sampled at
the scheduler's tick** (the thread running at the tick is charged the tick), so
the path of an IPC round trip does not change. `procd` hands the right to map
the page to the programs an image lists (`ps`, `top`), and answers for names,
parents and groups. A library of ours, `sosprocs`, which sawbox may name,
reads both.

**What it costs.** Nothing on the IPC path. About a dozen instructions at each
10 ms tick. A smaller region than today's on every board: the page now is
16 KiB of the S3's 144 KiB of kernel RAM whatever the image runs
(`STATS_STORAGE`, measured), and a board can leave the whole thing out. Seven
patches on our side, then `ps` and `top` in sawbox.

**Decided, as recommended but for 1 and 4 (below)**

1. **How exact is run time?** *Sampled at the tick.* Exact charging at every
   switch costs 0.8 to 0.9 % of an IPC round trip on arm64 and riscv32 and about
   twice that in instructions on the S3, with bus waits; it also makes the page
   a fine timing signal. See question 1.
2. **Who may read the page?** *Only programs the image names, through the right
   that exists today.* The page shows when every process is busy. See question 8.
3. **Who tells the names of servers?** *The creator gives each process a
   16-byte label, which sits in its row.* This breaks "the kernel records no
   name", and is the only change to a spec sentence. See question 7.
4. **What may a board leave out?** *A key, `stats`, with four values: `off`,
   `rows`, `time`, `threads`.* A board with 320 KiB of RAM sets `off` and pays
   nothing. See question 9.
5. **Does `ps` show memory?** *Yes, as one number, "mapped", kept in the row.*
   See question 6.

**Left out on purpose:** a `/proc` (you ruled none); a user/system split;
resident size (there is no paging, so mapped is the honest number); per-process
open files; a history of any number; a way for a program to write the page;
and exact run time (a later level, the format has room for it).

**What I am least sure of:** the 32-bit boards' half of the reader's rule (I
tried it on the Mac's weak memory, not on a riscv32 or Xtensa core), and what
the thread rows cost in the wake path, which I counted and did not boot
(Section 2).

## Decided on Dec 30, 2026

The owner approved this design with the changes of this section, which stand in
place of what the later sections say of the same things (question 1 and 2 of
Section 3, the levels of question 9, the thread and core rows of Section 4, units
P4 and P5 of Section 6). The other recommendations stand as written.

**Run time is exact, and nothing is sampled.** Each thread's row says what state
it is in and since when, and what it had run when it last stopped. A reader makes
the rest: a running thread has run `run + (now - since)`, and a blocked one has
waited `now - since`. No tick is charged, so an image with no tick has run times
too, and a thread that runs in short bursts is counted whole.

**The unit is the board's raw counter.** The kernel stores what the counter reads
and converts nothing; the header has the counter's rate, and the reader converts.
On arm64 the counter is one register (`CNTVCT_EL0`), and what made the prototype
of Section 2 dear is `units_to_ns`: the rate's register, a remainder, the
divisions and their checks. On riscv32 the three loads of `mtime` stay and a
multiply goes. It is the counter and not the processor's cycles: those change
their rate and stop with the core. **The 128 and 186 instructions of Section 2
have the conversion in them; P4 measures again, and stops to ask if a round trip
costs more than 1 % with everything of P4 in it.**

A process may not read arm64's counter itself (`CNTKCTL_EL0_OFF`), so a reader
takes `now` from its Clock and converts it by the header's rate. A rounding that
gives less than `since` counts as 0.

**The thread row** (kind 3), 40 bytes, indexed by slot:

| off | size | field |
|---|---|---|
| 0 | 8 | `id` |
| 8 | 8 | `pid` (0 when the process has gone) |
| 16 | 8 | `run`: counter units it had run when it last stopped |
| 24 | 8 | `stint`: the counter when its state began, shifted left by 3, and the state in the low three bits (0 free, 1 runnable, 2 running, 3 blocked, 4 ended, 5 suspended, 7 being changed) |
| 32 | 4 | `seq`, for `id` and `pid` |
| 36 | 1 | `level` |
| 37 | 1 | `core` |
| 38 | 2 | `flags` (0) |

State and time are one word, so a reader never pairs a new state with an old
start. `run` changes only when a thread stops running, and then the writer stores
`stint` with state 7, `run`, and `stint` with the new state and time, the last by
release. A reader takes `stint`, `run` and `stint` again, and has a true pair when
both looks agree and are not 7: a value of `stint` does not come back, since time
goes on. Every other change of state is one store. On a 32-bit board `stint` is
two words: the low one is stored first with state 7 and last with the new state,
and the reader compares both words.

**The core row** (kind 1), 16 bytes, has the same two words for the core: `idle`,
the units it had been idle, and `stint` with state 3 for idle and 2 for busy.

**The process row** has `run_ended` in the place of `run`: what its ended threads
had run, added under the row's `seq` with the thread's end. A process's time is
that and its threads'. A reader that finds the process's `seq` changed after it
went through the threads goes through them again.

**The kernel keeps its own thread state.** The scheduler needs it in an image
that has no page, and the page is written where that state is.

**The levels** are three: `off`, `rows` (the process and core tables without
times) and `threads` (everything). The boards with memory to spare, arm64 and
riscv32, have `rows`; **the ESP32 boards have `off`, and an image asks for another
level by its key.** `off` leaves no byte and no instruction. (The owner's rulings
of Jan 1 and Jan 2, 2027, SO-488 c5 and c9: P4 measured 1.41 % of a round trip on
arm64, over the limit of 1 %, and the last word is "Only for images that ask, on
every board".)
On the ESP32-S3 the raw counter at level `threads` is the system timer's; `CCOUNT`
is one instruction, but 32 bits (18 s at 240 MHz) and each core's own, so it would
serve for a stint between ticks alone. That is for the day somebody needs it.

**The label has an op of its own** (the owner's ruling of Jan 1, 2027, SO-487 c12). Section 3.7 gives it to `ProcessCreate` as an
optional buffer, and that op has no argument left: the image, the memory and the
source of the ceilings are the three a call carries. So `ProcessOp.Label` gives it,
once, before the process starts. What Section 3.7 decides stands: the creator names
the process before it runs, in at most fifteen bytes, and a label gives no
authority. Root names its children and `procd` its programs in the same unit.

**Who is an observer is decided by the path as it was said** (the owner's ruling of
Jan 2, 2027, SO-489 c3: "Keep the exact path; C programs say theirs next"). Section
8 has `procd` resolve the path and compare what it leads to. Instead the client
says the absolute path it opened the program at, as it stood before links were
followed; when that is a listed path byte for byte, `procd` runs the image it opened
there itself at its start, whatever the client handed over. So no start of a
program waits for a file server, and a link somebody makes gives nothing. A link to
`/bin/ps` and `./ps` start a `ps` without the right.

## 1. What I ran, read and supposed

**(ran)**: I built it or ran it here. **(read)**: it is in the source or in a
document I name. **(supposed)**: my judgement.

**What I ran**

- **The cost of exact run time, arm64 and riscv32.** A throwaway copy of
  `kernel/core/sched.saw` that reads the monotonic clock at each switch and
  adds the difference to the outgoing thread's total (or to its core's idle
  total, with the idle edge handled), and the `armprof_ipc` and
  `armprof_syscall` images (`tests/armprof-*`), which the emulator runs with
  `-icount shift=0`, so a figure is instructions. For riscv32 I made the same
  two images from the arm64 descriptions (`board = "riscv32-virt"`, not
  kept). Figures in Section 3, question 1 (ran).
- **The same change for the ESP32-S3, counted.** I built the throwaway kernel
  for the S3 (`--emit-flash pipe_pingpong_hot`), disassembled it with
  Espressif's objdump and counted what a switch runs, and built the IRAM and
  DRAM it adds with the functions in the hot list and without. Booted nothing
  (ran, counted).
- **The reader's rule.** A hosted Saw program with a writer thread that makes
  and replaces rows and counts 64-bit counters as two 32-bit words (starting
  near the carry), and a reader thread that copies rows by the rule. Twenty
  million row copies a run, on the Mac (arm64, weak memory), three runs:
  no torn row. The two red cases, the sequence check left out and the carry
  check left out, are each torn within the run (Section 4) (ran).
- **The size of what is there.** `nm -S` on the S3 kernel: `STATS_STORAGE` is
  0x4000 bytes (ran).

**What I read, and file and function**

- The page today: `kernel/core/stats.saw` (`STATS_STORAGE`, `stats_publish`,
  `stats_bump_at`, `stats_clear`, `stats_name`), its layout `StatsRow` and
  `StatsRegionHeader` in `kernel/abi/src/records.saw`, the op's reader in
  `kernel/sysapi/src/system.saw` (`System.stats_region_map`), spec §2.7 and
  §2.8.
- The page is sized by the ceiling of bodies, not by the image:
  `STATS_ROWS = hal.PROT_DOMAIN_SLOTS` (`stats.saw`), which is 80 on arm64
  (`hal/arm64/kernel/lib.saw`) and 256 on riscv32 and Xtensa
  (`hal/riscv32-common`, `hal/xtensa-common`). With `REGION_ALIGN` at 4096 the
  static is 8 KiB on arm64 and 16 KiB on the flat boards.
- Where a trap is counted: `count_trap` in `kernel/core/dispatch.saw`, which
  adds to the row the entry found once (`e.stats_at`). Where a row is made and
  named: `stats_clear` and `stats_name` at `dispatch.saw` (ProcessCreate) and
  `process.saw` (root's reification). Where a death copies it:
  `teardown_process` in `sched.saw` into `ProcessRecord.final_stats`.
- The switch: `pick_next`, `switch_to`, `run_thread`, `take_next` and
  `idle_turn` in `kernel/core/sched.saw`; every switch and every idle turn
  goes through `switch_to`. A thread's core is fixed from its start
  (`ThreadSlot.core`, `kernel/core/threads.saw`). A thread has an ID that is
  its slot and a generation (`thread_id`, `threads.saw`).
- The tick: `on_timer_interrupt` and `on_timer_tick` in `kernel/core/irq.saw`.
  The tick is 10 ms (`TICK_PERIOD_US`, `threads.saw`) and a slice is one tick
  (`SLICE_TICKS`). `on_timer_tick` already knows the core, whether a thread was
  running (`a_thread_is_running`) and, from its argument, whether the core was
  idle (`IDLE_PC`).
- The clock: `timer_now_ns` in each HAL. On arm64 it is the counter register
  and a division (`units_to_ns`); on riscv32 three loads of `mtime` and a
  multiply; on the ESP32-S3 a write to the system timer, a poll of its valid
  bit and two loads, then a multiply by 125 and a shift (`Systimer.now`,
  `timer_now_ns`); on the ESP32 a handshake with the timer group
  (`Timg.now`, `hal/xtensa-esp32/kernel/lib.saw`). `sos_ccount_read`
  (`hal/xtensa-esp32s3/kernel/hot.txt`) is a one-instruction leaf.
- The hot path is a list of functions (`kernel/hot.txt`, each HAL's
  `kernel/hot.txt`) which the S3 links into 48 KiB of IRAM.
- The right: `SystemRight.StatsRegionMap` and `ProcessObserve` in
  `kernel/abi/src/rights.saw`; the comment there says why they are in the root
  set and not in the child mask. `procd` (`drivers/svc-proc/src/main.saw`)
  holds both (its `process.toml`), gives each child `CHILD_SYSTEM` (ProcessSelf,
  ClockGet, Random, Transfer) minted in `hand_over` and capped by `narrow`.
- `procserve`/`procproto` keep the pid, parent, group and session of a POSIX
  program; `procproto` has no request that lists or describes a process
  (`drivers/procproto/src/wire.saw`).
- The mapping of a page on a board with no protection: spec §2.7 and the
  comment in `records.saw` (a protection row installed, read only on the
  isolated tiers).
- std: `std.process` has `Process.id`, `exists` and `signal`, no list and no
  numbers; its seams are `extern "C"` names (`std/process.saw`).
  `.sawtracker/docs/std-on-sawos.md` says `ps` and `top` are ours, in a package
  `sosprocs`, and sawbox's `sawbox.md` says they "may name" a library of SO-380.

**What I only suppose**

- That 32-bit atomics and `fence` on riscv32 and Xtensa behave as the Saw
  `std.atomic` orders say, which the prototype could not try.
- The Xtensa figure for a CCOUNT-based exact charge, and what the
  `memw` barriers of a sequence word cost on real silicon.
- That `sosstdport` can give `sosprocs` the process's one line to `procd`
  (Section 5; a unit has to find out).
- That a Mac adapter over `libproc` can fill the same fields.

## 2. The numbers

All instruction counts are the emulator's with `-icount shift=0` (arm64,
riscv32), or counted from the disassembly (S3).

**Exact run time at each switch, the throwaway kernel (ran).** The unit of a
figure is instructions per call: `-icount shift=0` makes the emulator's clock
one nanosecond to an instruction, and the images print picoseconds. Each figure
is the same in every batch (min, median and max agree), since the emulator is
deterministic.

| image | without | with a clock read at each switch | added |
|---|---|---|---|
| arm64, IPC round trip | 15,174 | 15,302 | **128** (0.84 %) |
| arm64, trivial syscall | 486 | 486 | 0 |
| riscv32, IPC round trip | 20,605 | 20,791 | **186** (0.90 %) |
| riscv32, trivial syscall | 878 | 878 | 0 |

A round trip is two switches, so a switch costs about 64 instructions on arm64
and 93 on riscv32 (whose 64-bit clock is three loads, a compare and 64-bit
adds on 32-bit words, with the overflow checks Saw keeps). A call that does not
switch pays nothing. The riscv32 images were made for this from the arm64
descriptions, with the server's quota lowered to fit riscv32's handle table, so
the idle-connection part of the profile did not run there (the first figure
does, and it is the one used). The prototype charges the outgoing thread alone;
a process total as well is a second 64-bit add, about a third more.

**The same on the ESP32-S3, counted (ran: built, disassembled, not booted).**
The S3's `timer_now_ns` writes the system timer's update register, polls its
valid bit, reads two words and multiplies by 125 over 8 (`Systimer.now`,
`timer_now_ns`): about 49 instructions, seven of them accesses to the timer's
registers, each behind a `memw` that waits for the bus. The charge around it
is about 70 more. **About 120 instructions per switch, 240 per round trip**,
and what the bus waits add. With the three functions in the hot lists
(`kernel/hot.txt`, `hal/xtensa-esp32s3/kernel/hot.txt`) the S3 build reports
IRAM 34,984 bytes against 34,392 without (**+592**), and kernel DRAM left
20,832 against 23,936 (the prototype's static arrays, not what the design
keeps). A charge from `CCOUNT` (`sos_ccount_read`, a one-instruction leaf) in
place of the timer would be about half the instructions and no bus access
(supposed, not built); it is a 32-bit count of this core's cycles, valid
between switches that come within 18 seconds at 240 MHz, which an idle core
asleep for longer does not give.

**What is there now (ran).** `nm -S` on the S3 kernel: `STATS_STORAGE`,
16,384 bytes of the 144 KiB of kernel RAM, in every image, whether or not it
runs a process that looks.

**The reader's rule (ran).** The hosted prototype, three runs of 20 million
row copies each on the Mac, against a writer that replaces rows and counts
through the 32-bit carry all the time (about 3,000 bumps between replacements,
the counters starting 4,096 below a carry):

| reader | torn rows | torn counters |
|---|---|---|
| the rule (`seq` and `carry`) | 0, 0, 0 | 0, 0, 0 |
| `seq` left out | 55 to 73 | 130 to 152 (a reused row mixed in) |
| `carry` left out | 0 to 2 | 100 to 110 |

The rule retried 3,000 to 116,000 times in a run (the writer is as busy as it
can be). The prototype is not in the tree: P2's hosted test is it.

## 3. The questions of the issue

### 1. Run time

**The choice.** Run time is **sampled at the tick**. In `on_timer_tick`, the
thread running when the tick arrives, and its process, are charged one tick
(`TICK_PERIOD_US`), and the core's own row counts the tick, and counts it idle
when the tick found the core idle. A reader's percent is a ratio of two
counts: a row's ticks over the core's ticks, over any interval, with no clock.

**The other way.** Exact: read the clock at each switch and add the difference
(what I built). Measured in Section 2. It is the one path every IPC round trip
runs twice. On arm64 and riscv32 it adds 128 and 186 instructions to a trip of
15,174 and 20,605, under 1 %, which is small; a system that wants exact times
is not wrong to pay it there. On the S3 it is a handshake
with the system timer and a 64-bit multiply, about 120 instructions a switch
and 592 bytes of IRAM. It also changes what a reader learns:
with exact charging and a core's "since" word, every observer sees the instant
each thread was switched in, which is a timing signal for the other processes
(question 8). Sampling shows only what 10 ms of the machine did.

**Why sampling, when exact is under 1 % where it is cheap.** The cost argues
for sampling on the S3 and the ESP32 only. Three other things argue for it
everywhere in the first version: one rule for every board; a page with no
live stint to add, so a reader needs no clock; and the timing signal. If you
weigh accuracy over those, the exact level is a patch that can be written on
the numbers above.

**Why sampling is not wrong.** A thread woken by the tick's own comparator and
gone before the next tick is under-counted (the tick sees the thread it
interrupted); a periodic sleeper at the tick's period is the extreme. I
suppose the error is a fraction of a percent for such a thread and that a
`top` refreshed each second has a hundred samples per core, so its error is
five points at the worst, and one at the typical. If that is not enough, the
exact level below is the way.

**Can a system leave it out?** Yes: the key `stats` (question 9). `off` and
`rows` have no tick charge.

**Idle.** A core's row counts ticks and idle ticks, so a `top` has the whole to
divide by. A core that is idle and has no tick (an image with `tick = false`,
which arms none) counts nothing: the header says so in `tick_ns = 0`, and a
reader shows "no run time". An image that wants run time arms the tick.

**To change later.** The header's `accounting` field is 0, 1 (sampled) or 2
(exact), `tick_ns` is the unit of every run column, and the core row has two
words, `current` and `stint_start`, that are zero while sampled. Exact adds a
level to the key and fills them; a reader that divides by the unit works
unchanged, and one that wants a live stint adds `now - stint_start` to the
thread `current` names. No row moves.

### 2. A row for each thread

**The choice.** One table, indexed by the thread's slot, of 32-byte rows:
`id` (the thread's ID, its slot and generation, `thread_id`), `pid` of its
process (0 once disowned), `run` (ticks), `seq`, `state`, `level`, `core`,
`flags`. A reader holds a row number and the `id` it read there; the thread
lives while the row's `id` is that one and its `state` is not `ended`.

**Who writes `state`.** Four places, all one-byte stores, none under the
sequence: `ready_push` and `ready_push_head` (Runnable; every wake goes
through them), `run_thread` (Running, and the core), `pick_next` after the
outgoing thread's state is known (Blocked, Exited), and the thread's start and
exit (the row's identity, under `seq`). This is the cost I did not boot: three
stores on the IPC path (arm64: three `strb`; Xtensa: three `s8i` and the
functions into IRAM), which I counted and did not run. They are on only at the
level `threads` (question 9).

**The other way.** No thread rows; a process row has a thread count and a
state of its main thread. A `top -H` and a thread's run time are then not
there; `ps` is the same. This is the cheap choice, and it is the level
`time`. I recommend `threads` as the default on arm64 and riscv32 `virt` and
`time` or less on the small boards, and the page says which level it has.

**How many rows.** The image's thread limit, written by the builder into the
kernel the image links, as it writes the slab areas (`ROOT_REGION_TOP` is the
precedent). A thread slot past that (a donation raised the slab at run time)
has no row and is counted in the header as `threads_unseen`, and its time is
charged to a spare row so that no store goes wrong.

### 3. Who is alive

A process row has `life`: 0 never used, 1 live, 2 ended, and `status`, the
word `GetStatus` answers, written at the teardown with the other final
numbers. An ended row keeps its numbers until the body is reused (that is
today's rule, spec §2.7), and a create replaces it under the sequence word. A
thread row has `state` 4, ended, on the same terms. `ps` shows live rows and,
with a flag, ended ones; a reader that tracked a row sees it end instead of
reading the next owner's numbers, because the next owner has another `id`.

### 4. Reading while the kernel writes

**The choice.** Two words and one rule (Section 4):

- Each row has a 32-bit `seq`, odd while the kernel changes **which thing the
  row describes** (a create, a start, an exit, a label), even otherwise. The
  reader copies the row between two looks at it.
- The header has a 32-bit `carry`, odd while the kernel writes the **high half
  of a 64-bit counter** on a board whose words are 32 bits. A counter bump
  that does not wrap its low half is one store and touches neither word, as it
  does today; the wrap path takes `carry` odd, stores both halves, and takes
  it even. The reader looks at `carry` before and after the whole pass. On
  arm64 the 64-bit store is whole, the wrap path does not exist and the word
  stays even.

Counters (`syscalls`, ticks, `pinned` ...) and the one-byte `state` are not
under `seq`: a number that is a moment old is what a `top` shows.

**The other way, and why not.** (a) The pid read before and after, as today:
works for a row's identity and not for a 64-bit half on a 32-bit board, and
needs a second source of "who" for a thread. (b) A sequence word around every
counter bump: two stores and a barrier at each trap, which the comment in
`records.saw` says not to add, and I agree. (c) One sequence word for the
whole page, bumped at each kernel entry: the kernel is in a trap most of the
time on a busy machine, so a reader would never finish a pass.

**A correction to the comment in `records.saw`.** It says a torn read of a
counter "yields a value between two true readings". On a 32-bit board a read
that meets the wrap sees the new low half with the old high half, which is
2^32 less than the counter ever was. The error is a thing that happens once in
4 billion bumps, but the claim is not right as written. The carry word is what
makes it right, at a branch that is already taken one time in 2^32.

**To change later.** A row that needs more fields under the sequence word puts
them after `seq` (it is already a rule of Section 4). A 64-bit board never
needs `carry`.

### 5. More than one page

The region is a header, then a directory of tables, then the tables, each at
an offset the header gives, in whole pages from the first (the mapping already
covers a length, `stats_region_len`). Sizes (arm64's 80 bodies are one case):

| image | processes | threads | cores | region |
|---|---|---|---|---|
| S3, six processes | 6 | 12 | 2 | about 1.3 KiB (one granule) |
| arm64 shell image | 64 | 128 | 2 | about 10 KiB (three pages) |
| today, arm64 | 80 | 0 | 0 | 8 KiB (4 KiB used) |
| today, S3 / ESP32 | 256 | 0 | 0 | 16 KiB |

The reader's offsets come from the header (Section 4), so a reader built
earlier skips a table it does not know.

### 6. Memory

**The choice.** A column in the process row, `mapped`, the bytes of the
protection rows the process holds, kept at the three places that change a
process's rows: `record_grant`, `remove_grant` and `grow_grant`
(`kernel/core/process.saw`), cleared at the create and kept in the final copy.
It counts every mapping, shared pools included (a pool two processes map is in
both), and the stack, the heap and the device windows; it says "mapped".

**The other way.** A call, `ProcessOp.Footprint`, that walks the process's rows
when asked. It cannot drift, and a `top` over sixty processes would make sixty
calls, each on a Process handle that `ProcessNext` mints (and charges to the
caller's handle quota). The page is a store at three sites that already run
under the kernel lock and are not hot. The risk is the drift of a running
total, the reason `stats_pin_lower` stops the kernel on an underflow; the same
check goes at the same place, and a red case holds it.

### 7. The names

The kernel has none (spec §2.8, "records no name, image, argument or parent").
Three ways:

- **A. A 16-byte label in the process row,** given by the creator. The kernel
  copies it at `ProcessCreate` (a new, optional buffer of the op) and `procd`
  sets a POSIX program's from its path's last 15 bytes. Servers, which are not
  POSIX, are named by root's plan from the image's `name`.
- **B. Root tells `procd`,** which answers by pid. No change to the kernel; one
  more request, one more place that must stay true, and a board with no `procd`
  has no names.
- **C. Nobody:** pids only for servers.

I recommend A. The text of a label is information and gives no authority; it is
a break of one spec sentence, which is yours. `procd` still answers the rest
for a POSIX program, by pid: its parent, group, session and arguments, a new
request `Info`. The label is written at the create, under `seq`, and is fifteen
bytes and a zero.

### 8. The right, and the side channel

**What leaks.** Whoever maps the page can see, for every process, how many
syscalls it makes, how busy it is, when it runs (at 10 ms), what it has
mapped, and which core. That is a `top`, and it is also a coarse timing signal
on a server that handles another process's secrets. The exact level would make
it a fine one (question 1), which is the reason the first level is sampled.

**The choice.** The right stays what it is: `SystemRight.StatsRegionMap`,
alone, in the root set and not in the child mask, with `ProcessObserve` for the
walk. A program gets it only if the image says so. In an image description:

```toml
[posix]
observers = ["/bin/ps", "/bin/top"]
```

and `procd` gives a spawn of one of those paths a System handle of
`CHILD_SYSTEM | StatsRegionMap | ProcessObserve` where it mints the child's
(`hand_over`, `main.saw`), with the ceiling `narrow` sets widened by the same
two. A path is matched after `procd` has resolved it, not a name the caller
gave. A program that is not listed and maps the page gets `AccessDenied`, the
fault for a handle without the right (spec §5.7). Everyone can read its own
numbers through `ProcessOp.Stats`, as now.

**The other ways.** (a) Give the right to every POSIX program: no. (b) Have
`procd` read the page and answer: one more server on the path of a `top`, and
the page is no longer the cheap thing you asked for. (c) A shell that holds
the right and passes it on: the shell is then as strong as the page, and a
`top` from a script gets the shell's. I recommend the list: the image says what
may look.

**To change later.** A second right, `StatsSelf`, for a program that wants only
its own row, is possible without changing the page; the row index the op answers
is already the caller's.

### 9. A board with no protection, and a board with little RAM

On the flat tiers the page is mapped as any memory is, readable and, since
nothing protects memory there, writable by every process. The kernel's own use
of the page is the reason to say so: `stats_pin_lower` stops the machine on an
underflow, and `ProcessOp.Stats` reads from the page ("one storage, no
mirror"). That is the flat tier's disclaimer already (a process there can
overwrite the kernel's tables as well), and nothing is added to it.

**Leaving it all out.** A build key, `stats`, in the board's `[keys]` like
`clock` and `hot` (a module chosen per image, `kstats`, whose constants fold
the code away), at four levels, each the one before and more:

| level | adds | cost |
|---|---|---|
| `off` | nothing: no region, no counters, no `e.stats_at`, no row writes. `StatsRegionMap` and `ProcessOp.Stats` answer `NoResource` | none, in bytes or instructions |
| `rows` | the process table (today's five columns, `life`, `status`, `mapped`, label) and the cores table | what is there today, in a region sized to the image |
| `time` | ticks charged in `on_timer_tick` | about a dozen instructions a tick |
| `threads` | the thread table and the state stores | three stores on the IPC path |

The proof that `off` leaves nothing is by symbols, not by byte identity:
`STATS_STORAGE` and `stats_bump_at` are absent from the linked kernel (`nm`),
and the S3's "kernel DRAM left" rises by the region's size (16 KiB, today,
for an image that states `off`). `STATS_STORAGE` is today 16384 bytes of the
S3's kernel DRAM and of the plain ESP32's whatever the image does, and
nothing says "off" today, which is why the unit that shrinks the region by the
image's limits is also the first one.

## 4. The layout

All fields little-endian, aligned to their size, every table at an 8-byte
boundary. A 64-bit field is two 32-bit words on a 32-bit board and is read as
such. Unused bytes are zero. "Seq" is a 32-bit word.

**Header** (at offset 0, 256 bytes):

| off | size | field | meaning |
|---|---|---|---|
| 0 | 8 | `version` | 3. Changes when a field's place or meaning changes; a reader refuses another |
| 8 | 8 | `revision` | 0. Rises when something is added; a reader may ignore it |
| 16 | 8 | `header_bytes` | 256; the first table begins at or after it |
| 24 | 8 | `accounting` | 0 none, 1 sampled, 2 exact |
| 32 | 8 | `tick_ns` | the unit of every `run` and tick column; 0 with no tick |
| 40 | 4 | `carry` | even normally; odd while a 64-bit counter's high half is written (32-bit boards) |
| 44 | 4 | `tables` | entries in the directory (at most 6) |
| 48 | 8 | `threads_unseen` | threads the page has no row for |
| 56 | 8 | `now_at_start` | reserved, 0 |
| 64 | 6 x 32 | directory | one entry per table, below |

**A directory entry** (32 bytes): `kind` (u32: 1 cores, 2 processes,
3 threads), `row_bytes` (u32), `rows` (u32), `live` (u32: rows that have ever
been used), `offset` (u64, from the region's base), 8 bytes zero.

**Process row** (kind 2), 96 bytes, indexed by body:

| off | size | field |
|---|---|---|
| 0 | 8 | `syscalls` |
| 8 | 8 | `interrupts` |
| 16 | 8 | `faults` |
| 24 | 8 | `pid` |
| 32 | 8 | `pinned` (a level) |
| 40 | 8 | `mapped` (a level, bytes) |
| 48 | 8 | `run` (ticks) |
| 56 | 4 | `seq` |
| 60 | 4 | `life` (0, 1, 2) |
| 64 | 4 | `threads` (live) |
| 68 | 4 | `status` |
| 72 | 8 | `started` (monotonic ns at the create) |
| 80 | 16 | `label`, zero-padded |

The first five fields are `StatsRow` as it is today, at the same offsets, and
`PROCESS_STATS_*` slots stay the writer's names for them.

**Thread row** (kind 3), 32 bytes, indexed by slot:

| off | size | field |
|---|---|---|
| 0 | 8 | `id` |
| 8 | 8 | `pid` (0 when the process has gone) |
| 16 | 8 | `run` (ticks) |
| 24 | 4 | `seq` |
| 28 | 1 | `state` (0 free, 1 runnable, 2 running, 3 blocked, 4 ended) |
| 29 | 1 | `level` (0 to 7, the system level) |
| 30 | 1 | `core` |
| 31 | 1 | `flags` (0) |

**Core row** (kind 1), 32 bytes, indexed by core: `ticks` (8), `idle` (8),
`current` (8, 0), `stint_start` (8, 0). The last two are the exact level's, and
are zero until it exists.

**The reader's rule** (the prototype's, in Saw; `load` is an acquire load of a
32-bit word of the page, `get` a plain load of any field):

```saw
func read_row(page: &Page, at: Int) -> Row {
    while true {
        let carry1 = page.load(CARRY)           // acquire
        let seq1 = page.load(at + SEQ)          // acquire
        let row = page.copy(at)                 // plain loads of every field
        fence(order: .Acquire)
        let seq2 = page.load_relaxed(at + SEQ)
        let carry2 = page.load_relaxed(CARRY)
        if seq1 == seq2 && (seq1 & 1) == 0 && carry1 == carry2 && (carry1 & 1) == 0 {
            return row
        }
    }
    unreachable()
}
```

The writer, in the kernel under its lock, for a row that changes identity:
`seq += 1` (odd), a release fence, the stores, `seq += 1` with release. For a
wrap of a counter's low half on a 32-bit board: `carry += 1`, release fence, low
and high stores, `carry += 1` with release. The loop is bounded in practice by
the rarity of the writes; the unit makes it bounded by a count (say 64 tries,
then an error `Busy`), since a reader may not spin for ever on a board whose
writer is stopped odd.

**How the version grows.** A row gets a field at its end and a larger
`row_bytes`; a table is added with a new `kind`; the header grows at its end
with a larger `header_bytes`; each raises `revision`. A reader takes `row_bytes`
and `rows` from the directory, reads the fields it knows (those below its
`row_bytes`), and ignores the rest. `version` changes only for a break, and a
reader that finds another refuses with an error, not a panic (the reader in
`sos` panics today, `System.stats_region_map`; it becomes an error `Version`
in the first unit).

## 5. How it reaches an ordinary program

An ordinary Saw program on sawos names nothing of sawos, and a `ps` has to.
sawbox already may: its guide says `ps` and `top` "will use a small library of
its own (designed in SO-380) and may name it".

**What `std` offers.** `std.process` has no list, no state and no times
(`Process.id`, `exists`, `signal`). I recommend **asking sawlang for nothing**.
A std API would have to be the least of macOS, Linux and sawos, and fields like
ours (levels of 8 bands, ticks, a label) are not in the other two. The cost
of not asking is that sawbox has two inputs for these two commands, which is
true of any command that shows the machine.

**What I propose: `sosprocs`, built as `std` is.** Two layers.

- `sosprocs` (hosted, no `sos` dependency, like `sosstd`): the types of a
  snapshot (`Process`, `Thread`, `Core`, deltas between two snapshots, the
  percent arithmetic) and the reader's rule over a `Page` trait; its tests run
  on the Mac against a fake page. It names its two inputs as C seams, as `std`
  names its own: `__sosprocs_page`, which answers the base and length of the
  mapped page or a refusal, and `__sosprocs_info`, which asks `procd` for a pid's
  parent, group, session and arguments.
- The sawos side defines them: `sosstdport` (the runtime of a `std = true`
  program) holds the System handle of the spawn record and the process's one
  line to `procd` (`rt/stdproc`, one lock for every call), so it can map the
  page and ask `Info` through the line that is there, without a second
  connection. I suppose this works as written; unit 7 finds out.

**On a Mac.** The same two seams are defined in a few lines of C in sawbox's
own tree, over `libproc` (`proc_listallpids`, `proc_pidinfo`), which fill the
same `Process` (pid, parent, name, state, threads, cpu time, memory). The
commands are the same source. A seam nobody defines stops the build with its
name, so a program on a system that has none cannot be built by mistake.
`ps` and `top` need not know which system: their code is `sosprocs`'
types and formatting.

**Other ways.** (a) Blade per-target dependencies: I found none in
`blade/README.md`. (b) A `sos` import in the command: ties sawbox's `ps` to
sawos, and the build of the Mac. (c) `ps` and `top` as native programs of the
image: they would not be spawnable from the shell, which `procd` serves.

**To change later.** If sawlang later wants a `std` listing, `sosprocs` becomes
a thin layer over it, and the commands do not change.

## 6. The units

In order; each is one patch and can be tested when built. "Red" is a change to
the code that a test must notice. No test asserts a time or a count that
accrues with time: a run time test waits for an observable (a count of ticks the
core row shows) and asserts an order, never a number.

**P1. The key, and the page sized by the image.** `stats` in the board files
with the level `rows` as the default (`off` on the ESP32 boards; `threads` where P4
makes it); the builder writes `kstats` (levels, the
number of processes and threads from the image's limits, the core count);
`STATS_ROWS` and the storage follow it, with `REGION_ALIGN` taken from the
grain; `off` folds away every write and the two ops answer `NoResource`.
*Tests:* a hosted test of `kstats`' arithmetic; a gate image at `off` (its
transcript is the same without the stats lines) and at `rows`; the S3 and ESP32
smoke images at `off`: `nm` finds no `STATS_STORAGE` and no `stats_bump_at`,
"kernel DRAM left" is larger by the region's size. *Red:* a trap site left
unguarded (the symbol stays); a size that ignores the image's limit (a case
whose image has more processes than the page's rows is refused by the builder);
`REGION_ALIGN` kept (the size case). *Rests on:* nothing.

**P2. The page's v3 and the reader's rule.** The header and the directory,
`StatsRow` moved to the process row, `seq` and `carry` written at create and
exit and at a wrap, the reader in `sos` (`System.stats_region_map`) as a
`Version` error, and a hosted package `sosstatspage` with the layout, the
rule and a writer model. *Tests:* the hosted test is the prototype: a writer
thread makes and replaces rows and wraps counters, a reader copies, no torn
row in some millions of reads. *Red:* the sequence check out (a torn row),
the carry check out (a torn counter), a header with the wrong `row_bytes`
(read by a reader that skips), a `version` of 4 (an error, not a panic); on the
board, `tests/stats-region` gets the new fields, and a case reads its own row
and a row that is reused (a process is made and ended under a reader: the
reader does not see the new owner's pid with the old owner's numbers). *Rests
on:* P1.

**P3. Life, the label, the start and the memory.** `life`, `status`,
`started`, `label` (given by `ProcessOp.Label`), `mapped` at
`record_grant`, `remove_grant`, `grow_grant`. *Tests:* a process that ends and
a row read after it; a label read; mapped rises by a map and falls by an unmap
(exact: it is a byte count). *Red:* an unmap that does not lower it (the
underflow check stops the kernel, naming the row); a death that does not write
`status`. *Rests on:* P2.

**P4. The threads, and exact run time.** The thread and core tables as "Decided on
Dec 30" has them, `run_ended` in the process row, the counter's rate in the
header, the level `threads`. *First:* the cost on a throwaway kernel, as in
Section 2: the instructions of an IPC round trip on arm64 and riscv32 with
everything of this unit in it, and what of that is the counter's read. Over 1 %
it stops there and the owner is asked. *Tests:* hosted, in P2's package: a
writer that runs, stops and wakes threads and a reader that adds up, on weak
memory: the time of a thread never goes back, and the sum of all threads and of
a core's idle time is never more than the cores had. On the boards: a thread that
computes and one that waits, where the case waits for a count the program itself
keeps and asserts an order, never a number; a blocked thread reads blocked and
since before the reader began; a runnable one behind a higher level reads
runnable; a thread that ends (its time is in `run_ended`, and its `id` does not
come back under its row until the slot is reused); an image with no tick has run
times; a donation past the limit counts in `threads_unseen`. *Red:* `run` stored
after the new `stint` without the 7 (time goes back); a wake that does not store
(a runnable thread reads blocked); an exit that leaves `run_ended`; the state and
the time in two stores. *Before it merges:* the S3 at `off` is as before by its
symbols, `pipe_pingpong_hot` and `iram_check_clean`; the S3 at `threads` builds and
runs one case. *Rests on:* P2, P3.

**P6. `procd`: observers and `Info`.** The image's `observers` list, the
widened System handle and ceiling for a listed path, `Info(pid)` and
`Next(after)` in `procproto`. *Tests:* the hosted `procserve` core over its
fake; on the board, a listed program maps the page and a program that is not
listed is refused `AccessDenied` (the reader without the right); a path
reached through a link. *Red:* a listed path that is matched by name before
resolution; a list that gives the right to a child of the listed program.
*Rests on:* P2.

**P7. `sosprocs` and its port.** The hosted layer and the sawos side (`sosstdport`
defines the two seams). *Tests:* hosted: snapshots, deltas, a row that ended,
a row reused, over a fake page; on the board, a `std = true` program prints
what it reads of itself and of `procd`. *Red:* the percent of a core with no
ticks (a refusal, not a zero or a crash). *Rests on:* P3, P4, P6.

**P8. `ps` and `top` in sawbox.** Not ours; they are written in ordinary Saw
over `sosprocs`, and the Mac adapter is theirs. *Rests on:* P7.

**Later, if asked: exact run time.** A level `exact`, the clock read at the
switch, `current` and `stint_start`. Measure it again on the day.

## 7. What could be wrong

- **Sampling.** If a `top` over a few seconds is too coarse for what you want to
  see, the answer is the exact level, not a faster tick (the tick sets the
  timeslice too).
- **The 32-bit half of the rule.** The prototype ran on arm64 hardware, whose
  memory is weak, and has the fences the rule needs. It did not run on a riscv32
  or Xtensa core, where an acquire load and a fence are what the compiler makes
  of them; P2's unit has the hosted test and a booted case on both boards.
- **A reader that spins.** A writer stopped with `seq` odd (a core halted in the
  kernel) would hold a reader. The rule's count bounds it and names the error.
- **Thread rows on the hot path.** Three stores I did not run; on the S3 the
  functions that make them have to be in the IRAM list, which costs IRAM
  (the prototype's `acct_switch` cost 592 bytes of the 48 KiB with its callees).
- **A donation past the table.** The rows are the image's; a run-time donation
  of more threads than that is shown as unseen. If an image donates often, its
  limits are the thing to raise.
- **The label breaks a sentence of the spec** that says the kernel records no
  name, and gives a name to a process the creator chose. It is data, not
  authority.
- **The page is a window on the whole machine** for whoever the image names;
  the image's list is then a thing to review (`docs/formats.md`'s `[posix]`
  has to say so).
- **`ProcessNext` mints a handle.** A `ps` walk by handles costs a handle each;
  the page avoids it for the numbers, and `ps` uses the page and `Info` and
  walks no handles. A debugger that wants more still has the walk.
- **The Mac adapter** is sawbox's, and I did not try `libproc`. What it cannot
  fill (a label, a level) is shown as absent, as the sawos side shows a field
  that is missing.
