# Using the ESP32-S3's second core: a design

Revision 4, Dec 4. Written against main at `76460836`, with SO-148's
inheritance lock taken as landed; revision 4's changes are against main at
`5ef5ef71`. Revisions 1 and 2 are kept in scratch.

**Changes in revision 4**, from the owner's ruling (Dec 4): **the thread is the
unit of placement.**

- **A launcher grants a process a set of cores** (`ProcessOp.Cores`, a mask
  and the main thread's core), in place of revision 3's one core per process.
  Unset, the set is the launcher's own core alone, which is today's machine.
- **Each thread runs on one core of its process's set,** chosen at its start
  (`ThreadOp.Start`'s core); unset, its starter's core. A thread's core is
  fixed for its life in this stage; moving a started thread is on the later
  list (§11).
- **Two threads of one process can run at once from the first two-core
  stage,** so §3's hardening (U4, U5) is no longer beside U2: it lands
  before U2 (§10). The core set is the boundary a launcher controls; which core of the
  set a thread runs on is the process's own choice, and not a protection.

**Changes in revision 3**, from the owner's rulings (SO-170):

- **Nothing may rely on the limits of the first stage.** Placing a process on
  one core is policy, not a guarantee: no kernel, runtime or driver code may
  assume two threads of one process never run at once. §3 says what each
  mechanism promises on full SMP, and what changes so it holds.
- **The first stage is trimmed** to: core 1 up on the S3 and two harts on
  riscv32 in the gate; one big lock and one shared kernel stack; per-core
  ready lists, tick and idle, and the reschedule IPI; processes placed by
  their launcher; core 0 serving every Timer and every device line; the
  panic stop. Everything else is the "later" list (§11).
- **One shared kernel stack, and a small entry stack per core** (the owner's
  proposal). It holds against the code, with two changes it needs: the idle
  loop leaves `pick_next`'s call chain, and a teardown whose process is
  running on the other core is never waited for with frames live (§2).

Markers. **[read F:L]** is taken from that file and those lines (paths from
the sawos root; `IDF/` is ESP-IDF tag v5.4.1, `EQ/` is espressif/qemu tag
`esp-develop-9.2.2-20250817`, the build installed here, both fetched into
scratch; `ROM` is the mask ROM's ELF, `esp32s3_rev0_rom.elf` from
esp-rom-elfs 20241011, by address; `PS:` is the tracker doc
`SO:priority-scheduler`). **[probed]** is something I ran. **UNVERIFIED** is
neither.

---

## 0. The first stage

- **One kernel image on both cores, under one big kernel lock.** Every
  kernel entry takes it; the user-return and the idle sleep give it back.
- **One full kernel stack**, used only by the lock holder, and **an entry
  stack per core** for saving the user context, spinning for the lock,
  idling and stopping (§2).
- **Per core:** ready lists (the eight levels and the bitmap), the running
  thread, the tick, idle, and a reschedule IPI.
- **Placement is per thread, within a set the launcher grants:**
  `ProcessOp.Cores(mask, main)` between the create and the start gives the
  process its cores and its main thread's core; each later thread is placed
  on a core of the set at its start (§8). Unset, the set is the core of the
  thread that makes the child's `ProcessOp.Start`, alone, and every thread
  runs there, so an image that places nothing is today's machine with core 1
  idle. Two threads of one process may run at
  once, and nothing relies on them not (§3).
- **Core 0 serves every Timer and every device line;** a wake for a thread on
  core 1 is an IPI.
- **The panic stops the other core first** (§6).

What it gives the projects: separate programs on separate cores, and one
program's threads spread over both.

---

## 1. Locking

**One lock**, a ticket (`next`, `serving`) in kernel DRAM, taken at every
kernel entry and given back at every exit. The kernel is not preemptible,
its sections are short but for a child's load, a teardown and a console
line, and the object graph is one web (one wake walks a Waiter, an
attachment, a thread, a ready list and a process's memory [read
kernel/core/preempt.saw:11-14]). One lock turns each `unsafe static var`'s
"uniprocessor" argument [read kernel/core/threads.saw:252-253,
kernel/core/irq.saw:110-120] into "under the kernel lock" and nothing else.
Its cost is that a core waits for the other core's longest section; that is
measured later (§11). A preemption point keeps the lock: it delivers this
core's lines and asserts nothing about another core's syscall [read
spec.md:4633-4635].

**Per core, written by its own core only:** `CURRENT_THREAD`, `SLICE_LEFT`,
`SLICE_ENDED`, `PENDING_FREE`, `LAST_PROT_PROCESS` [read
kernel/core/threads.saw], the tick's `NEXT_TICK_NS` [read
kernel/core/time.saw], `RUNNING_PROCESS` (§2.3), and the HAL's per-core
register shadows (the S3's `INTENABLE_SHADOW`, `LINE_CPU_INT` [read
hal/xtensa-esp32s3/kernel/lib.saw]; riscv's PMP shadows).
**Per core, written by either under the lock:** `READY_HEAD`, `READY_TAIL`,
`READY_BITS`, `NEED_RESCHED`. **Shared, under the lock:** every slab, the
pending-death lists, the stats region, the Timer comparator and its shadows,
the console. `IN_DELIVERY` [read kernel/core/irq.saw:162-168] stays one
flag: only the holder delivers.

**`IntrSpinLock` grows** [read spec.md:4739-4760]: a failed acquire spins
when the other core holds it and still panics when this core does (the word
holds the holder's core plus one); the spin polls the stop word (§6). The
kernel lock is not closure-scoped, because it is given back on paths that do
not return to the taker (`hal.resume_frame` is `Never`); the save-and-mask
half is the identity, since the kernel always runs masked [read
spec.md:4008-4009, 4617-4622].

**Atomics.** The S3's word atomic is `s32c1i`, inline in compiled code [read
hal/xtensa-esp32s3/ABI.md:269-270], working under `ATOMCTL` 0x15 on DRAM on
silicon [read ABI.md:1380-1410]. The ROM's reset handler writes 0x15 on both
CPUs [read ROM 0x4000_0484-0x4000_048C]. Two cores contending `s32c1i` on
internal SRAM is what IDF's own spinlock does [read
IDF/components/esp_hw_support/include/spinlock.h:123,132]; on PSRAM IDF
refuses the native compare-and-swap [read
IDF/components/esp_hw_support/cpu.c:203-218], and two cores on one PSRAM word
are unproven (board stage P8 is one core [read ABI.md:1925-1930]), so a word
two cores contend stays in SRAM until a board stage shows otherwise.
Ordering is `memw` on the S3, `fence` on riscv [read hal/riscv32/board.toml:13,
`rv32imac`].

---

## 2. One full kernel stack, an entry stack per core

### 2.1 The shape

Each HAL's trap entry saves the user context into the thread's frame with no
stack (the frame address is the save area: `EXCSAVE1` on the S3 [read
hal/xtensa-esp32s3/kernel/boot.S:49-56,585-650], `mscratch` on riscv [read
hal/riscv32-common/kernel/trap.S:50-108], `SP_EL1` on arm64 [read
hal/arm64/kernel/boot.S:295-311]), then loads the one kernel stack and calls
`ktrap` [read boot.S:664; trap.S:112]. The new entry, after the save:

1. switch to this core's entry stack; clear this core's `RUNNING_PROCESS`
   (§2.3);
2. take the lock, spinning on the entry stack, polling the stop word;
3. switch to the full stack (`_stack_top`, as today) and call `ktrap`;
4. `ktrap` returns a frame, or the idle sentinel (§2.2), or the retry
   sentinel (§2.3);
5. for a frame: set `RUNNING_PROCESS`, give the lock back, restore the frame,
   return to user mode.

Step 5 gives the lock back before the restore reads the frame, which is safe
because nothing but a thread's own core writes a running thread's frame: a
blocked thread's result is written by its wake, and a running one is never
blocked [read kernel/core/dispatch.saw:5577-5586]. The full stack is used by
nothing after `ktrap` returns, so it is empty at every release.

`resume_after_death` and `start_process` enter user mode through
`hal.resume_frame` with frames still on the full stack [read
kernel/core/sched.saw:343-347; kernel/core/process.saw:1540-1542]; those
frames are abandoned there today, and the next holder starts the full stack
from its top, so they stay abandoned. The restore path gives the lock back
in all three ways in.

At boot core 0 holds the lock from `kmain` on the full stack, which is
today's boot stack [read boot.S:183,308], until root's first entry. Core 1
starts on its entry stack, spins for the lock, and gets it at that first
release.

### 2.2 The idle loop leaves `pick_next`

Today the idle loop runs deep in `ktrap` → `pick_next` → `take_next` →
`idle_until_runnable` → `idle_once` [read kernel/core/sched.saw:209-330], and
`resume_after_death` reaches it too. Under the proposal that wait is a release
with frames live, so it moves:

- `take_next` with nothing ready makes the deadlock check (§4) and returns
  no thread; `pick_next` then marks the core idle and `ktrap` returns the
  idle sentinel. `resume_after_death` does the same.
- The entry stub gives the lock back and runs the idle loop on the entry
  stack: `hal.wait_for_irq()`, then take the lock, switch to the full stack
  and call `kidle()`: the poll, `drain_deaths`, the deadlock check and
  `take_next`; it returns a frame or the idle sentinel again.
- `wait_for_irq` runs without the lock, so it may touch only this core's
  registers and HAL state. The S3's reads its comparator's raw state and
  sleeps in `waiti` [read hal/xtensa-esp32s3/kernel/lib.saw:1361-1372]; the
  interrupt that ends the sleep returns to the poll using no stack [read
  ABI.md:914-925]. riscv's and arm64's are `wfi`.

### 2.3 No wait for the other core with frames live

The waits the design has, each settled:

- **A teardown of a process whose thread is running on the other core**
  (`Kill`, and a doomed process drained by `drain_deaths` [read
  kernel/core/sched.saw:1413-1497]). Each core publishes `RUNNING_PROCESS`,
  the process whose user code it is executing: set under the lock just
  before the release that returns to user mode, cleared by the entry stub
  after the save, before the spin. A teardown may proceed whenever no core's
  `RUNNING_PROCESS` names the process. Otherwise:
  - `drain_deaths` leaves that process doomed and IPIs the core; it is ended
    at the next drain after that core's entry.
  - `Kill` must answer `Ok` "once the teardown is done" [read
    spec.md:4437-4438]. It dooms the process, IPIs the core and answers the
    retry sentinel, writing nothing else. The doom is what makes the wait
    end: the other core never returns to a doomed process's user code, so
    at its next entry or user-return it ends the process itself (the drain
    deferred dooms already take [read kernel/core/sched.saw `drain_doomed`])
    and clears `RUNNING_PROCESS`. Without the doom, that core could be
    served the lock first and republish the process before the killer's
    retry runs, every time. The stub gives the lock back, spins on the entry
    stack until that core's `RUNNING_PROCESS` no longer names the process (or
    the stop word is set), takes the lock, and calls `ktrap` again on the same
    frame with the trap not counted a second time (the `syscalls` column stays
    exact [read spec.md:2203-2206]). `dispatch` reads its arguments from the
    frame [read kernel/core/dispatch.saw:5570-5574], so the op decides again
    from scratch, and finds the target gone if someone else ended it.
  - **Two cores killing each other's processes do not deadlock:** a core in
    the retry spin has cleared its `RUNNING_PROCESS`, so the other's kill
    proceeds; the first core then finds its own thread dead (below).
- **Every end of a process waits the same way, not only `Kill`.** A process
  also ends itself: `ProcessOp.Exit`, every fault the kernel raises against
  it (`fault_process`, `end_with_fault`), and a hardware fault. Each reaches
  `end_process`, and a teardown there while a sibling runs user code on the
  other core would free memory that core can still reach. So one mechanism
  serves every end:
  - **The doom carries the whole end:** its kind (exited, faulted, killed),
    the code, and the status root reads.
  - **`end_process` that finds the process running elsewhere** dooms it with
    that end, IPIs the other core, and leaves through the retry, as `Kill`
    does.
  - **Every entry under the lock** (`ktrap` and the retry, just after the
    dead-current check) pays a pending doom first, so whichever core next
    holds the lock with the process off every other core ends it; a thread
    whose core loses that race finds itself torn down. On one core this is
    a no-op. The same check keeps the other core out of a doomed process's
    user code, including the returns that skip `pick_next` (an FP trap, a
    stale-domain fault).
  - **The first doom wins.** A doom is set once, under the lock; a later end
    of a process already doomed records nothing. So root's status and the
    death line are the first end's.
  - **A killer's retry** answers `Ok` when its own doom ended the target, and
    `Revoked` when another end came first (an earlier fault, a second
    killer); the killing thread's slot records the doom it set.
  - Cases: `core_exit_sibling` and `core_fault_sibling` (a process's thread
    on core 0 exits it, or faults it, while its sibling spins on core 1; the
    process ends once, with that end's status, and a second child given the
    freed range never sees the first's pattern), and `core_two_ends` (two
    siblings, one on each core, end the process with different exit codes
    at once: it ends once, and root's status and the death line name the
    same end, whichever it was; which one is printed and not asserted).
- **A core's current thread can die while the core waits for the lock** (a
  teardown made by the other core after this core cleared `RUNNING_PROCESS`).
  So every lock acquisition, in `ktrap`, the retry and `kidle`, first asks
  whether its current thread is still alive, and if not runs
  `resume_after_death`'s choice instead of the trap. The dead thread's slot
  is not freed while it is any core's current thread: the teardown leaves it
  for that core's `PENDING_FREE`, as `exit_thread` already does for its own
  core [read kernel/core/threads.saw `PENDING_FREE`]. Every branch of
  `teardown_process` that frees a slot asks `spared()` first; today the
  branch for a thread that has not exited does not [read
  kernel/core/sched.saw:1342-1347, against the `Exited` branch at :1337].
  Since a trapping core publishes no process before it waits for the lock,
  a kill finds `running_elsewhere` clear for exactly the thread that is about
  to become that core's current one.
- **Bring-up:** core 0 waits for core 1's up word while holding the lock;
  core 1 writes the word before it spins, so nothing deadlocks and nothing is
  released with frames live.
- **The stop** waits for an acknowledgement; it is §6's.

Nothing else waits for the other core: an IPI is sent, never answered.

### 2.4 Preemption points

They keep the lock and stay on the full stack: a point polls this core's
lines through the same delivery [read kernel/core/irq.saw idle and preempt
paths]; a delivery may wake a thread on the other core, which is an IPI and
no wait.

### 2.5 The entry stubs, per architecture

- **S3 (call0).** The kernel runs with `PS.WOE` = 0 and the whole register
  file saved into the frame before `PS` drops `EXCM` [read boot.S:585-660;
  ABI.md:1258-1300], so changing `a1` raises no window exception and spills
  nothing: the switch is one `rsr a1, misc0` for the entry stack and today's
  `l32r a1, .Lkstack` for the full one. The only windowed code the kernel
  runs is a ROM call through `sos_windowed_call`, before the loader [read
  ABI.md:1317-1340], which is before core 1 starts, on the boot stack. The
  user Alloca path runs on the frame, not a stack [read boot.S:545-556].
  `vec_fatal` loads the kernel stack today [read boot.S:451-457]; it loads
  this core's entry stack instead, since the other core may hold the full
  one (§6).
- **riscv32.** The save uses the frame as `sp` and `mscratch` as the mode
  witness [read trap.S:50-108]; the entry stack's top is found by `mhartid`
  in a table, as there is one scratch register. A trap during the spin has
  the witness at zero and goes to `kernel_fault` [read trap.S:56-62], which
  needs no stack.
- **arm64** is later (§11); `TPIDR_EL1` would hold the entry stack.

### 2.6 The entry stack's size

On it run: the lock spin and the retry spin (leaves, no frames worth
counting), the idle loop with `hal.wait_for_irq` (a few frames of Saw and a
C leaf), and the first half of a stop (§6: the claim, the signal, the bounded
wait, the hold, a few frames reading the clock). Nothing nests on it: every
interrupt is masked there, the S3's idle wake and stop NMI use no stack, and
a fault there goes to `vec_fatal` or `kernel_fault`, which restart the entry
stack from its top. **1 KiB per core**, held by U0's paint extended to the
entry stacks; the worst case is the stop's first half on top of a spin's
frame, which the restart removes.

---

## 3. What holds on full SMP

Threads of one process run on two cores at once whenever their process's
set holds both and its threads are placed apart, from the first two-core
stage. The spec says so (§9). Each mechanism, held to that:

- **The section word is per thread, and is preemption deferral, never
  mutual exclusion.** Today it is one word per process [read
  kernel/abi/src/ops.saw:534, `ProcessOp.SectionWord`], and the kernel
  takes whichever thread is running as its holder [read
  kernel/core/sched.saw:466-470, 545-621]. On two cores that is wrong: a
  thread that parks while a sibling on the other core is inside a window
  would be faulted `SectionHeld` [read kernel/core/dispatch.saw:6625-6627,
  2394], and `section_displaces` could re-record a sibling as the holder or
  move a ready holder to the other core. So:
  - **Each thread registers its own section pair** (the depth and the
    pending flag), as it registers its wait word [read
    kernel/abi/src/ops.saw:209]: a no-handle op of the calling thread
    replaces `ProcessOp.SectionWord`, and `sos`'s registration and the
    runtime's `window_open` use the running thread's pair.
  - **Deferral is per thread:** a preemption of a thread whose own depth is
    nonzero is deferred to its leave, and the scheduler starts no sibling in
    its place on its core; a sibling running on the other core runs on.
  - **`SectionHeld` keeps its meaning:** a park or an exit is faulted when
    the parking or exiting thread's own depth is nonzero, never a
    sibling's.
  - **Every thread the runtime starts registers its pair at its start,**
    in the runtime's thread entry before any user code, as the main
    thread's is registered today. Deferral is a correctness need, not a
    speed-up: under strict priority a sibling above a preempted window
    holder spins on its lock for good, because a yield never reaches a
    lower level [read rt/common/src/lib.saw's ARENA comment]. A thread
    started without the runtime (a hand-assembled payload) runs no runtime
    window. A registration that fails stops the thread's start rather
    than run it unregistered.
  - The spec says data a section covers is under a real lock as well. The
    runtime already does that: its heap windows are `SpinLock` windows
    inside the section [read rt/common/src/lib.saw:371-387; PS:844-847].
    The comment's claim that no in-process contention is left to spin on,
    true only on one core, goes.
- **The inheritance lock, two threads of one process on two cores.** The
  lock is one word, the holder's ID with `LOCK_WAITERS_BIT` [read spec.md
  §7's lock text], and both sides change it only by a sequentially
  consistent compare-and-swap:
  - **The wait** sets the waiters bit by a compare-and-swap that expects the
    holder it read [read kernel/core/dispatch.saw:2509-2525,
    kernel/core/process.saw:1015-1024]; a failed swap re-reads the word.
    It parks naming that holder, under the big lock.
  - **The give** swaps the giver's own ID, without the bit, to 0 [read
    kernel/sysapi/src/exec.saw:719-753; rt/common/src/lib.saw:621-626];
    a failed swap means the bit is set, and the giver traps to
    `LOCK_HAND_OFF_OP`, which needs the big lock and so finds the waiter
    parked.
  - **No wake is lost:** both are read-modify-writes of one location, so
    the word's coherence orders them, and no fence is needed. Either the
    bit was set first, and the give's swap fails, or the give came first,
    and the wait's swap fails on the changed word. The code is already in
    this form on every architecture; the spec's text and the comments say
    so.
  - **Step 4's `Running` holder** [read PS:630-634] is today always the
    caller; on two cores it can be a sibling running elsewhere, and it is
    raised like a ready one. A raise or a lowering of a thread on the other
    core goes through §4's level-change check, so the raised holder runs.
  - `LOCK_HAND_OFF_OP`'s writes of the word stay under the big lock, as
    every kernel write of it is; only the user's swaps race, and they are
    the swaps above.
- **The runtime and drivers.** Code written for one core, found by reading
  for the assumption:
  - `drivers/pktring`: "the kernel is uniprocessor and every shared access is
    volatile, so the peer sees the stores in program order" [read
    drivers/pktring/src/lib.saw:42-45]. Two processes on two cores share a
    ring even in this stage, so the head and tail advances become release
    stores and their reads acquire loads. Saw's one atomic is
    `Atomic<Int>`, the machine word, sequentially consistent, which is
    both. So the four index words widen to the machine word, each an
    `Atomic<Int>`: the layout's offsets follow the word size, which both
    sides of a ring share (they run on one machine), and the `Shared` trait
    gains an index load and store that the hosted fakes implement.
  - `kernel/sysapi/src/floor.saw`'s `SYSTEM_HANDLE` rests on "spec §7's
    uniprocessor argument" [read kernel/sysapi/src/floor.saw:1530-1533]; it
    is written before any second thread exists, and the kernel lock orders
    that write before the new thread runs on either core. The comment
    changes.
  - `rt/common_c/support.c`'s plain atomics serve only targets with no atomic
    instruction and say SMP voids them [read rt/common_c/support.c:7-11,
    21-28]; no two-core board uses them.
  - The audit is U4 (§10): every comment in `rt/`, `drivers/` and the kernel
    that argues from one core.
- **The kernel** keeps a thread's core in its slot, set at its start from the
  start's core argument or the starter's core, and held to its process's set;
  the ready lists, the wake's preemption check and the IPI key on the
  thread's core, never on a process's. A process's set is read only when one
  of its threads is placed.

---

## 4. The scheduler

- **A thread's core** is fixed from its start to its exit in this stage.
  A process running on two cores is two threads on two lists; nothing in the
  scheduler keys on a process's core.
- **Per-core lists**: today's eight lists and bitmap, one set per core;
  `ready_push`, `ready_pop`, `ready_remove`, `ready_rotate` and
  `ready_remove_process` take the thread's core [read
  kernel/core/threads.saw:385-540]. Strict priority holds per core.
- **Preemption on a wake or a level change** compares against the target
  core's running thread [read kernel/core/threads.saw:385-404]. For the other
  core, when the thread is above that core's running level or the core is
  idle, the kernel raises that core's `NEED_RESCHED` and sends its IPI; the
  core switches at its own user-return. The IPI's service only clears it.
  - **The funnel.** The check lives where every such change passes:
    `ready_push` for a wake, and `set_level` for a level change [read
    kernel/core/threads.saw:687-708, `set_level` and `ready_move`]. Today
    `set_level` only moves a ready thread between lists, which is enough on
    one core, where the waiter parks and the same core reschedules; on two,
    the inheritance lock's raise of a holder ready on the other core
    (`lock_raise`) would otherwise wait behind that core's running thread
    until its tick, or forever with the tick off.
  - **A lowered running thread** (`lock_recompute` when a waiter leaves, or
    any `set_level` of a thread running on the other core) is checked
    against the best ready level on its core, with the same signal.
  - **An idle core** gets the IPI for any thread made ready on it:
    `ready_push` today raises `NEED_RESCHED` only for a running core.
- **The tick is per core**: one period [read kernel/core/threads.saw:327], each
  core's own `NEXT_TICK_NS`, charging only its own running thread [read
  kernel/core/irq.saw:224-245]. Core 0's is armed before root's first entry
  as today, core 1's when it first enters its scheduler, both only when the
  image asks for a tick.
- **Idle per core** (§2.2). **Deadlock is machine-wide**: every core's lists
  empty, no core running a thread, no bound line and no armed Timer [read
  kernel/core/sched.saw:291-301 for today's one-core form; spec.md:4054-4063].
- **Kill and doom across cores**: §2.3.
- **Domain edits** on riscv's replay tier: an edit to a process installed on
  the other core marks that core's domain stale and IPIs it [read
  kernel/core/process.saw:809]. The IPI is asynchronous, and no core waits
  for another with frames live (§2.3), so each kind of edit is made safe on
  its own terms:
  - **Each core counts its replays** (`DOMAIN_REPLAYS[c]`, written only by
    core c under the kernel lock, read by any): it rises each time the core
    replays its domain, which every entry does before it returns to user
    mode when its domain is stale.
  - **A grant** (a map, a heap's growth) widens what the process may touch.
    The other core may fault on the new row before its domain is replayed.
    So a protection fault taken while the faulting core's domain is stale,
    a test made under the kernel lock, replays the domain and returns to
    the faulting instruction without counting a fault; only a fault on a
    fresh domain is the process's. Nothing waits.
  - **A removal** (an unmap, a revocation, a give-back to a pool) narrows it,
    and the row's memory may go to another process at once, so it is made
    in two passes, and the memory is released only by the second:
    - **The first pass** decides the op as today and makes every edit of the
      process's own state: the row leaves its grants and its domain, so no
      replay on any core includes it. It marks the domain stale on every
      other core whose `RUNNING_PROCESS` names the process and records each
      such core's `DOMAIN_REPLAYS` value. If there is none, it releases the
      memory and answers at once. Otherwise it holds the memory: the row's
      range, what it goes back to, the op's answer and the recorded counts
      go in the calling thread's **pending removal** (one per thread, in
      its slot). It IPIs those cores, answers the retry sentinel, and spins
      on its entry stack with no frames live (as `Kill`'s retry does) until
      each recorded core's count has risen past the value recorded or the
      core no longer names the process.
    - **The second pass** runs from the frame, as every retry does, but
      decides nothing: a thread with a pending removal completes it, which
      releases the held memory and answers what the first pass decided,
      then clears the record. Deciding the op again would find the row gone
      (a refusal) or a new row mapped there since.
    - **A thread torn down** with a pending removal has its memory released
      by the teardown, which runs only once no core runs the process.
    - The count rises at the other core's next entry, which the IPI forces,
      so the wait ends however often that core returns to the same process;
      waiting on `RUNNING_PROCESS` alone could last for ever (§2.3). The
      op's answer is unchanged; its latency is the other core's next entry.
  - Cases: `core_map_grow` (a thread on core 1 touches the bytes of a heap
    growth that its sibling on core 0 made, in a loop for a fixed count,
    with no fault) and `core_unmap` (core 0 unmaps a row a core-1 sibling is
    spinning on reads of; the unmap answers, then the sibling's next read
    faults; the freed range is reused by a second child whose pattern the
    first never sees). `core_unmap`'s spinner returns to user mode at once
    after every entry, so it is the starvation case the replay count ends.
    `core_unmap_remap`: the unmapping thread's sibling on core 1 maps a new
    row at the freed address. Whether its map lands between the unmap's two
    passes or after them is a race nothing can order (§10.1), so the case
    checks what holds either way, that the unmap answers `Ok` and the new
    row stays mapped, and prints the order without asserting it. A retry
    that decided the op again is caught by `core_unmap` deterministically
    (the first pass leaves the Mapping without its row, so a second decision
    is a fault).
- **The latency record** carries across: the claim is stamped where the line
  is taken, the stamp at the woken thread's return to user mode on its own
  core [read kernel/core/irq.saw:273-284; kernel/core/sched.saw:173-199]; one
  clock serves both (SYSTIMER's UNIT0, riscv's `mtime`).

---

## 5. Interrupts, Timers and the IPI

- **Every device line and every Timer is core 0's.** Lines are routed in the
  PRO map only, as today; a fire for a driver on core 1 is a cross-core wake.
  Core 0's comparator (SYSTIMER TARGET0, source 57 [read ABI.md:766-770];
  riscv hart 0's `mtimecmp` [read hal/riscv32/kernel/lib.saw:145]) carries
  core 0's tick and the whole Timer schedule, today's funnel [read
  kernel/core/time.saw:455-480]. A core-1 process arming a Timer reprograms
  it under the lock (SYSTIMER and the CLINT are memory-mapped).
- **Core 1's tick**: SYSTIMER TARGET1 (source 58 [read
  IDF/components/soc/esp32s3/include/soc/interrupts.h:73-75]), IDF's own
  per-core tick alarm [read IDF/components/esp_hw_support/include/
  esp_private/systimer.h:14-16]; the emulator models three comparators [read
  EQ/include/hw/timer/esp_systimer.h:56,66; EQ/hw/xtensa/esp32s3.c:740-742].
  riscv hart 1's `mtimecmp` at `+8`, UNVERIFIED.
- **The S3's IPIs** are `FROM_CPU_INTR0..3`, sources 79 to 82 (counted from
  [read IDF/components/soc/esp32s3/include/soc/interrupts.h:17-101], which
  gives UART0 27 and SYSTIMER 57 as probed), raised and lowered by bit 0 of
  `0x600C_0030 + 4n` [read IDF/components/soc/esp32s3/register/soc/
  system_reg.h:681-708], wired in the emulator [read EQ/hw/xtensa/
  esp32s3.c:698-703]. 79 and 80, in the PRO and APP maps (the APP map is at
  `+0x800` [read ABI.md:760-762]), at a level-1 CPU interrupt, reschedule
  core 0 and core 1; 81 and 82 at CPU interrupt 14, the NMI, stop them.
  Routing a source to 14 took the NMI vector at once [read ABI.md:780]; that
  the APP CPU takes it at `INTLEVEL` 15 is UNVERIFIED (§12's probe).
- **riscv**: each hart's CLINT `msip`; no NMI.

---

## 6. The panic stop

Every machine stop (`fatal`, `fatal_kernel`, `fatal_deadlock`, `fatal_image`
[read kernel/core/diag.saw:150-206], a kernel panic, root's end and kill, the
S3's `kernel_fault` [read hal/xtensa-esp32s3/kernel/sink.c:207-211]) stops
the other core before it prints or takes a device back; SO-165's console
reclaim comes after [read .leadwork/SO-165/design.md:446-450].

1. **Claim** the stop word by compare-and-swap; a loser acknowledges and
   parks.
2. **Signal**: on the S3 the other core's NMI. Its vector, `vec_fatal` today
   [read boot.S:425-427], writes the acknowledgement with `EPC7`, the stopped
   core's PC, and loops, using no stack. On riscv the reschedule IPI with the
   stop word set; the target acknowledges at its next entry, idle poll,
   preemption point or spin.
3. **Wait**, bounded by the clock (one millisecond).
4. **Hold**, on the S3: the RTC software stall [read
   IDF/components/hal/esp32s3/include/hal/cpu_utility_ll.h:29-48], as IDF's
   panic does [read IDF/components/esp_system/port/panic_handler.c:181-189];
   a core 1 that did not acknowledge is also held in reset (`RESETING`, and
   the `SW_APPCPU_RST` pulse [read IDF/components/soc/esp32s3/register/soc/
   rtc_cntl_reg.h:137-139]). The emulator's stall is a no-op [read
   EQ/hw/xtensa/esp32s3.c:226-228]; its `SW_APPCPU_RST` resets core 1 to the
   ROM [read EQ/hw/misc/esp32s3_rtc_cntl.c:91-94].
5. **Print**, on the full stack.

**Every take of the lock polls the stop word once,** whether the lock was
served at once or after a spin: a core woken from idle while the other stops
without the lock would otherwise take the free lock and run on.

**With the shared stack.** A core that stops while holding the lock is on the
full stack already and keeps it. One that stops without it (a fault in its
spin or idle, a stop raised there) runs steps 1 to 4 on its entry stack, then
takes the full stack from its top, abandoning whatever frames the stopped
core had there. **What the stop may read** after that: its own registers and
its own thread's frame; the stop and acknowledgement words, the stopped
core's PC among them; and the constants of its line. Not the kernel's slabs
or lists, which the stopped core may have left mid-update, and not the
abandoned frames. Every stop line already prints only its own cause and
registers [read kernel/core/diag.saw:150-206].

---

## 7. Bring-up

**Order in `kmain`**: `clock_init` (the flash switch inside), the banner,
`memory_init`, `intc_init`, **`start_cores`**, `load_root_and_enter` [read
kernel/main.saw:22-52]. Core 1 starts after the flash switch and the PSRAM
bring-up, so the switch's cache freeze needs nothing from it; the switch and
the PSRAM bring-up stop the machine if core 1 is out of reset.

**The S3**, core 0, in IDF's order [read
IDF/components/esp_system/port/cpu_start.c:293,307-311,322]:

1. core 1's cache buses opened to core 0's mask, from IRAM with both caches
   frozen by the flash switch's freeze [read
   IDF/components/hal/esp32s3/include/hal/cache_ll.h:559-579;
   cpu_start.c:365-372]: the two cores share one instruction and one data
   cache, each through its own bus;
2. core 1 unstalled; `SYSTEM_CORE_1_CONTROL_0`: `CLKGATE_EN` set, `RUNSTALL`
   cleared, `RESETING` set then cleared [read system_reg.h:15-30], which on
   this part is what releases the core (`SOC_APPCPU_HAS_CLOCK_GATING_BUG`
   [read IDF/components/soc/esp32s3/include/soc/soc_caps.h:91]);
3. the entry written to `0x600C_0004`: the ROM's `main` on `PRID` 0xABAB
   polls it and `callx8`s it [read ROM 0x4004_3A2F-0x4004_3A43; ABI.md:246-249],
   and `ets_set_appcpu_boot_addr` is one store to it [read ROM
   0x4004_3664-0x4004_366F]; the emulator keeps that word and nothing of
   `CONTROL_0` [read EQ/hw/xtensa/esp32s3_clk.c:55-57,88-90];
4. a bounded wait for core 1's up word; none stops the boot, `SOS: core 1
   did not start`.

**Core 1's entry**, in IRAM: PS `0x0F`, then `WINDOWSTART` and `WINDOWBASE`
as core 0's `_start` [read ABI.md:221-224]; `VECBASE` to the one table;
`MISC0` and `a1` to its entry stack; `INTENABLE` 0; every APP map register
to 6; the entry word cleared, so a reset leaves it in the ROM's loop; then
`secondary_main(1)`: its IPI and tick sources, the up word, the spin for
the lock, its tick, and idle. It prints `SOS: core 1 up`, a boot line.

**riscv32 `virt`**, `-bios none`: every hart enters the ELF entry (UNVERIFIED,
§12); a hart other than 0 parks in `wfi` with only `MSIE` set until core 0's
release, then `secondary_main`.

---

## 8. The API and the image

- **`ProcessOp.Cores(mask, main)`**, between the create and the start, on
  `ProcessRight.BandMap`: the process's core set (bit n is core n) and its
  main thread's core. Answers in order: no right is `AccessDenied`; a child
  not `Created` is the `BadState` fault; an empty mask, a bit for a core the
  board does not have, or a `main` outside the mask is the `BadArg` fault.
  The last call wins. Unset, the set is the core of the thread that makes
  the child's `ProcessOp.Start`, alone, and the main thread runs there: the
  same rule as `ThreadOp.Start`'s, whose default is the starter's core.
- **`ThreadOp.Start`'s core.** The start's second argument is the thread's
  core plus one; zero is the starting thread's core. In `sos`,
  `Thread.start(band:, core:)`, with `core` an optional core number. The
  rights are the start's, `ThreadRight.Start`: placing a thread is part of
  starting it. A core outside the thread's process's set is the `BadArg`
  fault, and a starter whose own core is outside the target's set (a launcher
  starting a thread in a child placed elsewhere) must name a core. Once
  started, a thread's core does not change.
  **Every caller passes the second argument,** because the register is
  read on every board from the stage that gives it meaning: `sos`'s two
  starts move to a two-argument syscall [read
  kernel/sysapi/src/floor.saw:413, :422; each arch's `sos_syscall1` loads
  one argument], and every hand-assembled payload that starts a thread sets
  it (`tests/xtensa-windowed-regs/regs.S` fills its registers with a
  pattern, so it needs `movi a4, 0`). The sweep is every `ThreadOp.Start`,
  payloads included.
- **`CORE_OP`**, a no-handle op as `THREAD_ID_OP` is [read PS:603-606],
  answers the core the caller is running on at that trap. It grants nothing;
  if a later stage moves started threads, it stays true for the moment it
  answers.
- **The builder**: `board.toml` `cores` (2 on both S3 boards and riscv32, 1
  on riscv32-flat, arm64 and the C3), held to the HAL's `CORES`;
  `process.toml` `cores = [0, 1]` and `core = N` (the main thread's, which
  must be in `cores`; with `cores` alone, its lowest), each refused past the
  board's `cores`; `bootplan.Child.cores` and `.core`; the stock root's
  `child.cores(...)` after `band_map` [read PS:943-951]. A process's own
  threads choose their cores in its code.

---

## 9. Spec text that changes

- §7: "Uniprocessor kernel in v1" [read spec.md:4206-4208] becomes the
  model: one kernel, a lock, per-core lists, tick and idle, the IPI, the
  machine-wide deadlock; **a launcher grants a process its cores, each thread
  runs on one of them, and threads of one process may run at once**; nothing
  above relies on them not.
- §7's section word: per thread; preemption deferral, not mutual exclusion;
  data it covers is under a real lock too (§3).
- §7's inheritance lock: one compare-and-swap on each side, so no fence
  (§3).
- §8: kill and doom across cores (§2.3). §9: the IPI and the stop. §9b: the
  lock. §2.6: core 0's comparator carries every Timer, each core its tick.
  §2.7: `ProcessOp.Cores`, `ThreadOp.Start`'s core, `CORE_OP`. §11: the
  later list. §12: root's core and the plan's step.
- CLAUDE.md: riscv32's two harts, and the cross-core construction rule
  (§10.1).

---

## 10. Gate, tests and units

**The gate.** riscv32 runs every case on two harts (`-smp 2`,
`-accel tcg,thread=multi`; whether multi-threaded TCG is this QEMU's default
is UNVERIFIED). Existing cases place nothing, so their transcripts do not
change. riscv32-flat stays on one hart, keeping a one-core build on the gate.
The S3 smoke runs the SMP cases with the emulator's two CPUs [read
EQ/hw/xtensa/esp32s3.c:956-957].

**10.1 Construction.** A cross-core ordering is made true by waiting on what
the other side does (a word in a shared Memory, an Event, a death), never by
the clock; spinners run with the tick off, so on one core a case that needs
both to progress times out.

| case | shows |
|---|---|
| `smp_up` | `SOS: core 1 up`, before the handover |
| `core_place` | children whose sets are {0} and {1} read their main thread's core with `CORE_OP`; an unplaced one, started from a launcher thread on core 1, reads 1; a child with {0, 1} and `main` 1 reads 1 |
| `core_refused` | `ProcessOp.Cores`' refusals in order, and `ThreadOp.Start`'s: a core outside the set, and a starter outside the set naming none |
| `core_threads` | one process with {0, 1} starts a thread on each core, tick off; each reads its core and spins until the other's counter moves |
| `core_thread_default` | a thread started with no core runs on its starter's core, in a process whose set holds both |
| `core_heap` | two threads of one process on two cores allocate and free for a fixed count through the runtime's heap; every count exact and the heap's checks clean |
| `core_parallel` | two children on two cores, tick off, each spins until the other's counter moves |
| `core_wake` | a core-1 child's `High` thread, parked on an Event, preempts its own `Normal` spinner when root signals: the IPI; and the same with core 1 idle |
| `core_inherit` | tick off: a `High` thread on core 0 parks on an inheritance lock whose holder, a sibling, is ready on core 1 behind a `Normal` spinner; the raised holder runs and gives, and the waiter takes the lock |
| `core_timer` | a core-1 child's Timer fires through core 0's comparator and wakes it |
| `core_kill` | root kills a core-1 child spinning in user mode: `Ok`, `Killed` (the retry); and two children on two cores killing each other's siblings: both kills answer, nothing deadlocks |
| `core_kill_trap` | root kills, for a fixed count, a core-1 child that loops on a syscall, so its thread is often between its entry and the lock: every kill answers `Ok`, and no core dispatches a freed slot (the dead-current check's stop line would end the case) |
| `core_kill_busy` | root kills a core-1 child whose thread traps and returns in a tight loop: the kill answers `Ok` (the doom ends it, however often that core wins the lock) |
| `core_kill_exit` | a kill racing the victim's own exit: a core-1 child's thread blocks on an Event, root signals it and kills at once; once signalled the thread exits. Whichever ends the process first, the other finds it gone: the teardown runs once (one teardown line) and nothing deadlocks. The kill's answer (`Ok` or already dead) depends on which core wins, so it is printed and left out of the expected text |
| `core_deadlock`, `core_not_deadlock` | one deadlock line when both cores block; none while core 1 still runs |
| `core_stop` | a harness kernel stops from core 0 with core 1 spinning masked, and from core 1 without the lock, and from core 1 without the lock while core 0 is idle (core 0 takes the free lock and stops rather than run on); the acknowledgement and the line; and each core's entry stack's paint is intact after the stop paths |
| `core_lock_churn` | both cores hammer shared objects for a fixed count; every count exact (a net for a missing lock, never a flaky pass) |
| `core_section`, `core_lock`, `pktring` | SO-148's section and lock cases with the two threads of one process on two cores, and a ring between processes on two cores |

**Board stages** (U3): core 1 comes up (its handover state, its cache buses,
a core-1 process in place from flash); the stop holds it (a word core 1
increments stays put after the stall and after the reset hold).

**Units.**

```
U0  S  Sonnet  The full kernel stack's depth: paint at boot, report the
               deepest word after the heaviest paths, per profile; the
               entry stacks painted too. First, independent.
U1  L  Opus    The lock, the shared stack and entry stacks, per-core state
               with CORES = 1 on every board: the stubs, the idle loop out
               of pick_next, RUNNING_PROCESS, the dead-current check, the
               retry, the stop word; spec §7, §9b. No transcript changes.
               After SO-148's lock and runtime-locks units.
U4  M  Opus    Full-SMP soundness: the inheritance lock's spec text and
               comments (the code already holds, §3), pktring's machine-
               word indices, and
               acquire, the runtime heap's locks under real contention, and
               the audit of one-core comments in rt/, drivers/ and the
               kernel, leaving the section's to U5. After U1, before U2:
               from U2 on, two threads of one process can run at once. Its
               two-core cases come with U2.
U5  M  Opus    The section word per thread (§3): the thread's registration
               op in place of ProcessOp.SectionWord, sos and the runtime's
               window_open on the running thread's pair, per-thread
               deferral and SectionHeld, every runtime-started thread's
               registration at its start, the section's spec text and
               comments; one-core cases for each (a park with a sibling's
               depth raised is not faulted; tick off, a High thread woken
               while a Normal sibling is inside a heap window does not
               displace it, and both finish). After U4, before U2.
U2a L  Opus    riscv32 on two harts, placement and scheduling: release,
               msip IPI, per-hart tick, per-core lists live, the wake's and
               the level change's other-core check, the machine-wide
               deadlock, ProcessOp.Cores, ThreadOp.Start's core and the
               sweep of its callers, CORE_OP, the builder's `cores` and
               `core` and the stock root's step, teardown's spared() and
               the stop poll on every take; cases smp_up, core_place,
               core_refused, core_threads, core_thread_default,
               core_parallel, core_wake, core_inherit, core_timer,
               core_deadlock, core_not_deadlock, core_heap; spec §2.6,
               §2.7, §8, §12. No case of it kills, stops or unmaps across
               cores, and every placed process ends by its own threads'
               exits. After U5. U2a's kernel lets a launcher place a
               process on core 1 before U2b makes a kill, a stop or a
               removal across cores safe, so **U2a and U2b merge as a
               pair**: U2a is reviewed and approved with its merge held,
               U2b is built on U2a's commit, and the two are armed together
               once U2b is approved. Main never holds U2a alone.
U2b L  Opus    Across cores: every end's doom and its retry, the riscv stop,
               the domain edits' stale replay and two-pass removal; cases
               core_kill, core_kill_trap, core_kill_busy, core_kill_exit,
               core_exit_sibling, core_fault_sibling, core_two_ends,
               core_stop,
               core_map_grow, core_unmap, core_unmap_remap,
               core_lock_churn, core_section, core_lock, pktring; spec §8,
               §9. After U2a.
U3  L  Opus    The S3: core 1's start, entry and entry stack, the FROM_CPU
               IPIs, TARGET1, the NMI stop, stall and reset hold, the switch
               and PSRAM guards; the smoke's cases; ABI.md's second-core
               section; the two board stages. After U0 and U2b.
```

---

## 11. Later

Not designed now; each gets a design when it is next.

- Per-core Timers, a Timer firing on its owner's core (revision 2's §4.3 has
  a sketch, in scratch).
- Device lines routed to their driver's core.
- Measuring the lock and the cross-core Timer path on the board, and what
  result would justify splitting the lock.
- Per-core stats rows.
- arm64 on two cores.
- Moving a started thread to another core of its set, by itself or by a
  holder of its handle, and placement the kernel chooses within the set.
- A grant cap on which cores a launcher may place on.

---

## 12. What was checked

- **ESP-IDF v5.4.1** and **Espressif QEMU** files, fetched into scratch, and
  the **mask ROM** disassembled, as cited above.
- **Probes**, built in scratch (`smp/probe/`): `s3core1.S` (the APP CPU
  started through `0x600C_0004`, its registers printed, source 80 raised at
  its CPU interrupt 2 and source 81 at its NMI while it spins at `INTLEVEL`
  15, then reset through `SW_APPCPU_RST` and started again) and `rv2.S` (two
  harts under `-smp 2 -bios none`, and `msip` ending hart 1's `wfi` with
  `MIE` clear). **Neither has run:** another run held the suite lock every
  time this work checked (pids 38850, 86081, then 63667, last at 18:09). Each
  is a few seconds of QEMU; the UNVERIFIED marks pointing here are what they
  settle.

---

## 13. Questions for the owner

None new from revision 4. The coordinator holds revision 2's three (the
budgets, when per-core Timers are built, the lock counters), which the trim
moves to the later list.
