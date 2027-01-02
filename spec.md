# SOS — a capability-based microkernel in Saw

SawOS ("SOS" for short) is a capability-based microkernel written in Saw. This
document specifies it: the object model, handles and rights, the ops and what
each answers, the invariants the kernel keeps, and the protocols built on
them. Where something is specified but not built, the text says so; §11
collects what is not built, the known limits, and the plan.

Two profiles run under QEMU, riscv32 with memory protection and arm64 with an
MMU (§5b). The first hardware targets are Espressif's Xtensa parts, the ESP32-S3
and the plain ESP32, on the flat tier (§5b.1). The ESP32-P4 (riscv32) is the
part the protection-region profile is designed for, and the design must not
preclude MMU-class targets.

## 1. Requirements

- **Capability-based microkernel.** The kernel implements only what is
  required to efficiently provide core OS resources:
  processes/address spaces, threads/tasks/scheduling, timers,
  interrupts, memory management. Everything else runs in userspace,
  with processes communicating via shared memory and pipes/events.
- **Handles.** Every kernel resource is referenced by a Handle: an
  opaque integer mapping to a kernel object through a per-process
  table lookup (fd-style). No ambient authority.
- **Derivation.** A Handle is ideally obtained via an operation on
  another Handle the process already holds, with the required
  capability enabled — authority flows only through held authority.
- **Pipes** send data synchronously, optionally carrying Handles,
  which are moved to the receiving process. Not every Handle is
  movable — transferability is a capability of the Handle itself.

## 2. Object model

The kernel's object kinds, each a slab-allocated kernel struct:

| Object | Role |
|---|---|
| `AddressSpace` | Isolation domain, defined abstractly. P4: PMP region set + APM/REE security context (see §5.5 — the P4's MMU is real but global and external-memory-only, not per-process). Paging targets: page-table root. There is no AddressSpace object: the domain is the process (see below). |
| `Thread` | Kernel-scheduled execution context bound to an AddressSpace. Saw's cooperative TaskGroups run *inside* a thread, in userspace — the kernel never sees tasks. Ops `Start`/`Join`/`Exit`/`Yield`; `Exit` releases the handle it is invoked through; every thread has an ID, and the in-process inheritance lock's two traps are made with no handle (§7); rights `ThreadRight.Start`/`.Join`/`.Control`. The saved trap frame is the context, so a switch is the trap handler returning a different frame (§7). Lifecycle: §8. |
| `Pool` | RAM not yet allocated: what a `MemoryObject` is allocated from. Two ops (`Allocate`, and `Available`, which reads how much it can allocate); rights `PoolRight.Allocate` and the bits it hands down to what it allocates, `.Map`/`.MapExecute`/`.Extend`/`.Physical`. It has two ends: an allocation is cut from its front or its back. Minted at boot from the region table. A pool is never mapped and holds no row. Splitting a pool into a smaller one and a revoke are reserved, not built. §2.5. |
| `MemoryObject` | An allocation: a range of RAM that can be mapped into AddressSpaces, used as a process's image or destination, given and donated; the kind is `Memory`. Four ops (`Map`; `Extend`, which grows it in place; `Pin`, which answers its physical range for a device and keeps it out of its pool until `Unpin`); rights `MemoryRight.Map`/`.MapWrite`/`.MapExecute`/`.Extend`/`.Physical`. Allocated from a `Pool`, or minted at boot from the region table. Never cut. §2.5. |
| `IoMemoryObject` | Physical memory-mapped device registers; the kind is `IoMemory`. A distinct kind rather than a flag on `MemoryObject`, so a driver cannot obtain a cacheable view of a register block by construction. Ops `Carve`/`Map`; rights `IoMemoryRight.Carve`/`.Map`. §2.5. |
| `Mapping` | One installed protection row, with its own handle. Ops `Unmap`/`Base`/`Len`/`Grow`; rights `MappingRight.Unmap`/`.Base`/`.Grow`. Not givable. §2.5. |
| `Pipe` | Synchronous message IPC with request/reply built in. Four kinds: `PipeInlet` and `PipeOutlet` (the client and server ends of a connection) and `PipeReply` and `PipeRequest` (the client's claim on one reply and the server's obligation to send it). §2.1. |
| `Event` | Accumulating non-blocking notification (OR / saturating-sum); a waitable. Ops `Signal`/`Receive`, the mode chosen by the caller at creation (`event_create(mode:)`). The word is consumed by whoever takes it, through either door — `receive` is the non-blocking poll, a `Waiter.wait` delivery is the blocking one, and both read and clear, so a value is reported exactly once. §2.2, §2.4. |
| `Clock` | A granted time source — time is a capability, not an ambient facility. §2.6. |
| `Timer` | Deadline object bound to the Clock that created it; directly waitable, so a Waiter's wait can end on time, once or on an interval. §2.6. |
| `Interrupt` | Binds an IRQ line to a waitable; userspace drivers wait on it and ack through the handle. Two ops (`Ack` and `Latency`), two rights (`InterruptRight.Wait`/`.Ack`), created by `SystemOp.InterruptBind` on `SystemRight.InterruptBind`, because a line is a machine-wide resource (§2.8). The binding is the object's existence (creation takes the line, there is no rebind), which stops one handle naming two devices over its life. It has one name, its handle, and releasing that handle destroys it (§2.10). A line the board does not have, the timer's line, and a line already bound are all faults. §9. |
| `Waiter` | Generic wait aggregator (epoll/Port-style). Ops `Add`/`Remove`/`Wait`; rights `WaiterRight.Attach`/`.Wait`; the wait answer is a copy-out record. §2.2. |
| `Process` | Two entries: a small record (the state, the status word, the pid, the quota ledger, the references naming it) that outlives the process, and a body (AddressSpace + handle table + threads) that the teardown frees. Handles name the record. No kernel Job or hierarchy. The kernel guarantees teardown on exit, fault or kill (§8) — invalidating the objects bound to it, releasing every handle it holds, clearing its domain and freeing its body (§2.10). Supervision (restart, kill-trees, launchd-style) is a userspace concern. §2.7, §8, §12. |
| `System` | Kernel singleton: the object behind system-scoped primitives, so that every syscall is an object op (§5.7). §2.8. |
The kinds are System, Process, Thread, Event, Waiter, Interrupt, Clock, Timer,
Pool, Memory, IoMemory, Mapping, PipeInlet, PipeOutlet, PipeReply and
PipeRequest (`ObjType`, `kernel/abi/`, the kernel-internal numbering §5.7's vDSO
discipline keeps renumberable). The `Pipe` row is four kinds rather than one: a
connection is a pair of counted endpoint kinds, and each in-flight message is a
second pair — the client's claim on a reply and the server's obligation to send
it — with "Pipe" the collective name.

**Every kind but Clock and System is counted.** Every countable kind's slab
slot carries the number of references naming it, and reaching zero frees the
slot synchronously, inside the syscall that dropped the last reference. The
column is enumerated per kind, so that a new kind fails to compile until
somebody says what references it:

| kind | counted references |
|---|---|
| Event | handle entries (any process) + its attachment |
| Waiter | handle entries |
| Interrupt | handle entries + its attachment. Only the one handle keeps it live: releasing it destroys the Interrupt, and an attachment then holds the invalid object until it is removed (§2.10). A give or a staged message moves that one name and is not a release |
| Timer | handle entries + its attachment |
| Pool | handle entries. The bytes it has allocated and not had back hold it too: a pool whose handles are all gone stays until its last allocation has come home (§2.5) |
| MemoryObject / IoMemoryObject | handle entries (an allocation's installed grant rows are a second count, §2.5) |
| Mapping | handle entries — not its row, which the Mapping owns rather than the reverse (§2.5) |
| Process | handle entries + its attachment, on the record. A shared object charged to the process holds no reference on it: the process's death disowns the object (§2.10). A live process is never freed by losing its last handle, and a `Gone` one's record is reclaimed when the count reaches zero (§2.7); its body went back at the teardown, whatever the count. The attachment column is what makes attach-after-death sound against that reclaim: a watched dead record cannot reach zero while somebody is watching it |
| PipeInlet | handle entries + its attachment, on the connection's inlet column. The two endpoint kinds share one `PIPES` row and count on separate columns, which is what makes "every client handle is gone" askable at all; a side reaching zero raises peer-gone on the other, and the slot frees only when both columns are zero. The attachment is per end, not per connection: a client waits for room and a server waits for a message, so §2.2's at-most-one-Waiter rule holds per column exactly as the count does |
| PipeOutlet | handle entries + its attachment — the same row's outlet column, mirrored. The two arms of `free_object` are one act written twice, because reaching it through either kind means both columns are already zero |
| PipeReply | handle entries + its attachment, on one ring slot's claim column. A delivery of this kind drops that attachment's reference — a claim is a one-shot, so its delivery is inherently consuming — which is the one place in the ledger where answering a wait is what frees an object. A one-shot exists for exactly as long as one in-flight message, so the pair is ring-slot state rather than a third slab: the object is an exchange (`connection * PIPE_INFLIGHT + ring slot`) and the claim counts on its reply column. The ring slot goes back when both of the exchange's columns are zero and nothing is owed — a staged message is still owed to a live outlet whatever became of its claim, which is §2.1's TELL idiom |
| PipeRequest | handle entries + its attachment — the same exchange's obligation column, mirrored. Reaching zero on one column is the abandonment transition, read off the counts by `reply` and `resolve` exactly as the connection's peer-gone is; and the connection cannot free while any exchange in it is live, which keeps a claim from being handed a recycled row |
| Thread | handle entries. A thread that has not exited is never freed by losing its last handle, as a live process is not: its slot is what it runs in, so a thread frees once it has exited or been invalidated and nothing names it. A thread that exited normally is not invalid: it is `Exited`, its slot keeps the exit code a late `Join` reads through any handle, even after its process is `Gone`, and it is freed when the count reaches zero. `Exit` releases the handle it is invoked through, so a thread that exits with no other handle naming it is freed at its exit, and any other handle keeps the `Exited` slot readable. Only a thread that has not exited when its process dies is invalidated, so its `Join` answers `Revoked` and its slot keeps nothing for one (§2.10) |
| Clock | exempt — kernel-eternal, owned by nobody (§2.6). Freeing a domain's slot on a release would take the machine's counter from everybody else |
| System | no slab: the singleton every System handle names |

**A staged message is a second kind of holder.** A handle riding in a staged
message is not a handle entry: the entry was unbound at the post and the
reference it held was parked in the ring slot, so what counts on the object's
column is the kernel rather than a table (§2.1). No column above is affected and
no kind has to know about messages; handle entries are simply not the only thing
that can hold a reference. That makes the delivery guarantee mechanical: an
object a message is carrying cannot reach zero while the message exists, so it
cannot be freed by its sender's teardown, and it is still there when the
receiver takes. The move is `Give`'s (§3), performed in two halves — unbind at
the post, bind at the take or delivery, rights verbatim, the count raised before
it is lowered at each half — so a transfer changes no count and a message in
flight changes none either. The price is the unwind: a message nobody will take
must release what it was holding, which every exchange does before it settles,
those the outlet's zero-arm drops included. The inlet's zero-arm must not,
because close-drains-first says the message is still owed to a live outlet. A
message's sender is not among what it holds: the pid it carries is a name, not a
reference (§2.1).

**A cascade is a loop, not a recursion.** What a dropped message or a freed
Waiter held can be the last handle onto another connection, whose own messages
then go, and so on for as long as programs have chained them. All of it is done
inside the syscall, or the release of a teardown, that began it, a step at a
time off a stack threaded through the objects themselves. So a cascade walks no
list while what is on it is released, and the kernel stack it takes does not
grow with the chain. A message's handles are released one a step, and those that
the call of a caller parked for room was to carry all in one. The number of
steps is bounded by what exists: the handles messages hold, the exchanges, the
attachments, the callers parked for room, the threads woken and the connections,
with interrupts masked throughout. The order in which one cascade wakes the
threads it reaches is not specified.

**Last rites.** Three kinds hold something outside their slab and act on it when
they are destroyed, whether by a free or by an invalidation (§2.10): an
Interrupt masks its line (and is then bindable again, mid-life), a Timer
reprograms the comparator, and a Waiter detaches its list — which may take a
waitable to zero in turn, a cascade that terminates because an attachment
references the waitable and never the Waiter that holds it. A Waiter's
destruction also wakes its parked threads (§2.2). An Interrupt's destruction
runs when its one handle is released, even while an attachment still holds its
slot (§2.10). Delivery and the ledger are mutually recursive — a delivery can
drop a counted reference (a one-shot attachment detaches at its copy-out) and a
dropped reference can deliver (a column reaching zero raises a peer-gone
level) — so both live in one module, `kcore.refs`.

**AddressSpace is implicit, deliberately.** Each process's protection rows (the
ones its loader recorded and the ones `map` installed) are recorded in its
process body and installed when the scheduler switches it in (§7). That record
is what an AddressSpace object would own if one existed, and a `Mapping` is a
handle onto one row of it. `map` names a target process, because §5b says the
domain is the process on every profile, so an AddressSpace object would be a
second name for a thing every op already has. Nothing above it would change if
it existed.

### 2.1 Pipes: bounded messages and built-in request/reply

**The model.**

- **`send(data?, handles?) -> PipeReplyHandle`.** Body bytes are copied
  from the sender's address space; handles travel with the message and are
  moved into the receiver's table (the transfer rule is below). Both are
  optional: data-only, handles-only, or both.
- **Bounded by design, kept simple on purpose:** a fixed maximum body size
  and a fixed maximum handle count per message, so the kernel stages messages
  in fixed slots with zero dynamic kernel allocation. Data larger than a body
  rides **areas** (below): a request lends its server up to `PIPE_MSG_AREAS`
  ranges of the sender's memory, each at most `PIPE_AREA_LEN_MAX` bytes. Data
  that outlives one exchange, or that both sides keep touching (a ring, a frame
  buffer), goes through shared memory (§2.5); the small message carries the
  MemoryObject handle.
- **Request/reply is a primitive, not a convention.** `send` returns a
  **PipeReplyHandle** — a single-use, one-shot "reply pipe" the sender
  waits on. `receive(...) -> (message, PipeRequestHandle)` returns a
  matching one-shot **PipeRequestHandle** the server replies through
  (`request.reply(data?, handles?)`). Properties:
  - The reply capability is unforgeable and **consumed on reply**
    (NoCopy in Saw — the type system enforces single use on top of the
    kernel's own check).
  - If the server drops its PipeRequestHandle without replying, the
    client's wait wakes with a **peer-closed error** — no hung
    clients, no timeout hacks. (seL4 call/reply + Zircon channel-call,
    fused.)
  - PipeReplyHandle/PipeRequestHandle **are transferable** — this is the
    delegation primitive, not a hazard. A server may move its
    PipeRequestHandle to a third party who replies directly to the
    original client. **Canonical example — zero-copy delegation:** the
    filesystem receives a read (a PipeRequestHandle) and forwards that
    handle over a pipe to the flash driver; the flash driver replies
    through it with the hardware bytes straight to the client — the
    payload never transits the fs address space. Single use is
    preserved through transfer: the handle is consumed on reply
    regardless of who holds it (transfer moves the reply *obligation*).
  - **Payload-free fire-and-forget is not a pipe concern** — use an Event
    (§2.4), the accumulating non-blocking notification object. The TELL
    idiom below is the payload-carrying one-way message.

**The name.** The object is a **Pipe**. Saw has its own `Channel` with different
semantics (any-holder close and fire-and-forget sends, where a Pipe is a bounded
request/reply connection whose ends close separately), and the Plan 9-style
namespace, which is userspace's (`drivers/svc-namespace` and the servers mounted
into it, over `drivers/nsproto`), resolves a path like `/dev/null` to a
server-owned object reached over a connection of its own, which is the
named-pipe model nearly verbatim (path-registered, message-framed,
transactional). `Pipe` names the per-client connection. A path-attached
acceptor, a kernel object a path would be registered on, is a separate object
and not built: the namespace's servers need none, since a server makes a
connection for each open and sends its client end in the reply. Handle types
follow the abi's object-kind convention: `PipeInletHandle` and
`PipeOutletHandle` for the two ends, and the auxiliary pair `PipeRequestHandle`
/ `PipeReplyHandle` (the prefix also reserves bare Request/Reply for a future
protocol layer's own message types). Rights and ops are per endpoint kind
(`PipeInletRight`/`PipeInletOp` and so on).

**The client API.** Blocking-ness is never a parameter — a runtime flag cannot
change a return type — so the blocking and split-phase forms are different
verbs. `send(msg)` (and `send_with`, carrying handles) suspends until the reply;
there is no `timeout:` overload. The split-phase form (send now, wait later;
returns the bare claim) is `post`, and it is what a client attaches to a Waiter
to multiplex outstanding requests. `send(msg, timeout:)` is the caller's own
composition (below); its contract is that a timeout leaves the still-live claim
in the caller's hands.

**Abandoned requests** (a client drop and a client crash are the same event to
the kernel): `reply()` to an abandoned request answers `Err(PeerClosed)`, never
a silent success — ignorable with `let _ =`, the std-Channel close precedent.
The obligation is discharged either way. The handles attached to such a reply
are not delivered, and they are not left with the replier either: a reply to an
abandoned request releases them (§3), so an object whose last handle one was
is freed. The `PipeRequestHandle` is waitable for "abandoned" (opt-in
early notice; state on the kernel object, so it travels with a delegated
handle). Dropping the last reference to a claim is thereby the cancellation
primitive — time out, then drop the pending claim; no `cancel()` verb, and
deterministic destruction makes the timing deterministic. A handle drop with a
live attachment is not abandonment: the subscription is the interested party,
and a client that gave its claim to one holds no handle at all, so what signals
cancellation is the last reference going — removing the attachment, or the
Waiter dying before delivery. Abandonment is information, not an imperative:
whether it cancels is the protocol's per-request-type decision (a tell-style
message ignores the signal; a cancellable read honors it). The TELL idiom is
sanctioned: send-then-drop carries data an Event cannot, the server discharging
with `let _ = request.reply()`; it is spelled on the split-phase form, since the
suspending `send` would wait for the very reply it is about to discard.

**The connection is a pair of counted endpoint kinds.** `PipeInlet` is the
client end — requests flow in — and `PipeOutlet` is the server end, where they
come out; "Pipe" is the pair's collective name. Roles are objects rather than
rights: a single symmetric object cannot express "the writers went to zero" (a
parked receiver is itself a holder — the socket-`shutdown()` hole), and a
rights-partitioned count would be a second ledger beside the reference count,
so the two kinds share one slab row with two reference columns, and which
column a handle counts on is decided by its kind — which §3's order
establishes before any right is read. The factory is `ProcessOp.PipeCreate` on
`ProcessRight.PipeCreate` — pipes are IPC and carry nothing system-shaped, so
the authority is per-process and attenuable — answering both ends through a
two-word copy-out record, because one op returns one word. Both ends carry
`Transfer`, so a launcher creates the pair and wires it outward with `give`,
and a child drains an end out of its boot set.

**The staging is a ring of fixed slots.** The body maximum is `PIPE_BODY_BYTES`
and the ring is `PIPE_INFLIGHT` slots per connection, both build defines.
`static_assert`s pin `PIPE_BODY_BYTES` to at least 8 (a body holds at least one
64-bit word), a multiple of 8 (a staging slot is doubleword-sized on both
profiles), at most 1024 (a body is copied with interrupts masked, so it stays
bounded), and — the binding bound — at most `UInt8.max`, because a delivery's
body length rides one byte of the packed meta (§2.2). `PIPE_INFLIGHT` is
`2 × MAX_THREADS` — two per thread, so a system in which every thread has a
request in flight and a reply outstanding still cannot fill the ring on the
sender's own account — and is pinned to 1..64, since the ring is inline per
connection. The ring delivers in post order (FIFO). The two defines live in two
places for one reason: the body maximum and `PIPE_MSG_HANDLES` are a published
contract a caller sizes buffers against, so they sit in `kernel/abi/` beside the
record layouts, while the ring depth is nobody's business but the kernel's and
sits in `kcore.limits` with the slab sizes. A ring rather than a single slot is
what lets a client post again before the server has taken the first; zero
dynamic kernel allocation is untouched. Body bytes are copied from the sender
through §2.2's copy-in funnel, and the `data?` optionality is real: a
zero-length body is a legal message, distinguishable at the typed tier from
nothing staged.

**Ops.** `PipeInletOp.Post` (`PipeInletRight.Post`) stages a message and
answers the claim; `PipeOutletOp.Take` (`PipeOutletRight.Take`) answers the
message together with the matching obligation, minted into the taker's table.
A full ring at `Post` and an empty one at `Take` both answer
`SosStatus.WouldBlock`, and `WouldBlock` is an error at the typed tier: `take`
and `post` carry no Optionals, and a genuine poller declares itself with a
`WouldBlock` arm. `PipeReplyOp.Resolve` and `PipeRequestOp.Reply` each spend
their own right (`PipeReplyRight.Resolve`, `PipeRequestRight.Reply`) and each
destroy the caller's handle entry, a wakeable `Resolve` only at the end that
answers it and never at an early end (below). `PipeInletOp.Call`,
`PipeRequestOp.ReplyWait`, `PipeReplyOp.Ready`, `PipeRequestOp.Sender`,
`PipeRequestOp.CallerSuspended` and the two area ops,
`PipeRequestOp.ReadArea` and `WriteArea`, are described below.

**The taken count.** A connection counts the messages its server has taken:
the kernel adds one each time a staged message is handed over, by a `Take` or
by a delivery under a consuming attach, which is the take (§2.2). The count
wraps, so a reader compares two readings for equality only.
`PipeInletOp.Taken`, on `PipeInletRight.Post`, answers it as its value: a
poster may learn how far the server has taken, and two equal readings say the
server took nothing between them, whether it was blocked, spinning or busy
with other work. It takes no argument and changes nothing.

**Peer-closed is read off the columns** — the peer-gone doctrine (§2.2). The
outlet column reaching zero drops what is staged, and every later `Post`
answers `SosStatus.PeerClosed`. The inlet column reaching zero drains first:
`Take` hands over everything already staged, and only once the inlet column is
zero and the ring is dry does it answer `PeerClosed`. The level is terminal:
nothing un-closes. Accounting is creator-pays: one `QuotaKind.Pipe` row
charged at create, credited when both columns reach zero and the slot goes back
(§2.9, §2.10).

**The one-shot pair is ring-slot state.** A one-shot exists for exactly as
long as one in-flight message, so the claim and the obligation are two more
reference columns on the staging slot that carried the request and now carries
the reply back — no third slab and no new quota row. A ring slot therefore
lives until the exchange settles rather than until its bytes are taken, so
`PIPE_INFLIGHT` bounds awaiting-reply exchanges (in-flight messages per
client, read literally).

**Single use is the ledger and the compiler both.** `Reply` and `Resolve`
destroy the caller's entry (a wakeable `Resolve` at the end that answers it,
below), so the kernel's check stands for a raw-altitude caller; above it
`PipeRequest.reply`, `reply_with`, `reply_wait`, `reply_wait_with`,
`PipeReply.resolve` and `resolve_or_drop` are all `consumes` methods whose
callers spell `(move …)`, so a second use is a compile error before the ledger
is ever asked. Both
one-shots are transferable — the delegation primitive — and the zero-copy
example runs end to end.

**A one-shot has one name.** `Mint` is absent from `pipe_reply_rights()` and
`pipe_request_rights()` (the enum bits stay declared, since §3's universal low
byte is pinned by assert in every kind), because a second name on an object one
op spends can only ever be told `PeerClosed`, and it would undermine the single
use the rest of this section makes structural. Delegation is untouched: it is
`Transfer` moving the one name.

**Abandonment is derived, not flagged.** A server that drops its obligation
makes the client's `resolve` answer `SosStatus.PeerClosed`; a client that drops
its claim makes the server's `reply()` answer `Err(PeerClosed)`, and the
obligation is discharged either way. A message still staged when the outlet
column reaches zero is abandoned on the same terms, because its obligation can
never be minted. Cancellation-by-drop and the TELL idiom both fall out of that.

**All four kinds are waitable** (§2.2's list). The outlet is readable while a
message is staged or the client end is gone (drain-then-terminal, so its
`PeerGone` payload waits for a dry ring); the inlet is postable while the ring
has room or the server end is gone — `post` never blocks, so a refused poster
parks here instead of polling, and the payload word says which of the two it was
woken for; the reply is ready once its answer is written or can never be; and
the request is ready once the claim behind it was abandoned, which is this
section's early notice. A server that does not attach still learns that fact at
its own `reply()`.

**A delivered reply is the resolve.** The wait record carries the reply's
bytes out of the ring slot that already holds them, so a client that waits
this way never calls `resolve` at all and a multiplexed RPC is post + attach +
wait. The delivery discharges the exchange — a claim the caller kept answers
`PeerClosed` at a later resolve, because a second copy of an answer must not
exist — and a one-shot kind's delivery detaches whatever mode was passed, since
a subscription to something that has happened for the last time is a promise
nothing can keep.

**`Resolve` parks, and consumes on every path that answers it.** A pending
exchange blocks the calling thread on the claim's ready level, so the op ends
the exchange whichever way it is answered; it is the waiter-free blocking
receive, and it is what lets `PipeReply.resolve` carry `consumes`. The
non-consuming poll is `PipeReplyOp.Ready`, gated on `PipeReplyRight.Wait`
because the level question is the same question attaching asks: `Ok(true)` means
the answer is there (readiness is monotonic, so check-then-act has no race),
`Ok(false)` means not yet and the exchange is live, and the terminal rides the
error channel — `Err(PeerClosed)` means no answer can arrive, at which point the
claim is dropped rather than resolved. A wakeable `Resolve` that ends early,
with `TimedOut` or `Woken`, is not answered: it consumes nothing and leaves the
claim bound under the same word (below). That is the only end of a `Resolve`
that does not consume its claim.

**`Resolve` can give up instead of parking.** Its third argument
(`ResolvePending`) says what a pending exchange does. `Park` (0) parks, as
above, wait word and all. `GiveUp` (1) never parks and does not read the wait
word: the claim is spent and an attachment of it detached, the exchange is
abandoned as a release of the claim abandons it, and the answer is `WouldBlock`,
which here says that no answer had come and none will. Any other value is the
`BadArg` fault. Every other state answers alike under both: a reply that is
there is delivered, with the same refusals, an exchange that can never be
answered or was answered through a wait is `PeerClosed`, and a claim that a
wakeable park holds is the `BadState` fault (below). The look and the drop are
one kernel entry, so a server's `reply()` comes before it, answers `Ok` and is
delivered, or comes after it and answers `Err(PeerClosed)`. A caller that must
stop waiting without losing an answer already sent ends its wait this way:
`Ready` and then a release are two entries, and a reply that lands between them
is told `Ok` and lost. The typed spelling is `PipeReply.resolve_or_drop`, a
`consumes` method as `resolve` is.

**`send(msg)` is one kernel call.** `PipeInletOp.Call` is post, park and
resolve behind one trap — the composition run without returning to userspace,
so every rule the composed path obeys applies verbatim (same ring, same body
maximum, same peer-gone answer), and it is gated by the existing
`PipeInletRight.Post`, because what it adds is a park and a park is mechanics
rather than authority. It never answers `WouldBlock`: a full ring parks on the
inlet's room-to-post level, reached from inside the op. It takes no duration
argument: a `Call` is bounded, when it is, by its caller's wait word (§7), as
every park is (below). The typed spelling is `PipeInlet.send`.

**`send(msg, timeout:)` is the caller's own composition, and there is
deliberately no library wrapper for it.** The shape is post + attach + wait plus
a Timer on the same Waiter, which `tests/pipe-send-manual` writes out inline. A
wrapper type would freeze a shape the fused call replaces with a single kernel
call, and the kernel's own bound on a call is the caller's wait word (§7)
rather than an argument or a method. `TimedOut(pending:)`'s substance holds
without a type to carry it: the composition uses the non-consuming attach, so
the claim is the caller's the whole time and is still in hand when the Timer's
key comes back.

**A plain fused call mints nothing.** The claim is kernel-internal and tied to
the parked thread — one reference on the exchange's claim column that no handle
table holds — so a blocking client spends no table row and no quota on it, and
its handle table does not bound a client blocked in calls. `post` keeps
minting the real handle for multiplexers. A wakeable call is the exception: it
mints its claim at the stage, so that an early end can hand it back (below).

**`PipeRequestOp.ReplyWait` is the server's half, and it lives on the
request:** a reply with a built-in wait, the reply being the act that consumes
the receiver and the wait the fused tail. It spends the existing
`PipeRequestRight.Reply`, plus `WaiterRight.Wait` on the waiter it is handed
(holding an obligation must not imply authority over somebody else's Waiter).
It discharges the obligation and then parks on a Waiter exactly as a plain
`wait` parks — never on the outlet directly, so the wake protocol stays
singular — and the waiter is required, because the first turn of a loop and
the dead-client recovery are both the existing `WaiterOp.Wait`, and
reply-without-wait is the existing `Reply`. The answer names its leg: a reply
that does not land returns `Err(Reply(...))` without parking, so one dead
client can never stall a server loop, and `Wait(_)` means the reply landed. The
request is consumed on every path. §2.2 has the record.

**Abandonment reaches a parked caller through one wake arm.** A claim is either
a subscription's or a parked thread's, and exactly one place in the kernel tells
them apart; a parked fused caller and a parked resolver are one shape to it, and
to `notify_claim`, `wake_call_reply` and `end_process`'s orphan arm
(`park_resolve` is `consume_entry` with the unref left out, so the entry's
reference becomes the parked thread's). `end_process` carries the mirror, so a
process dying with a thread parked in a call or a resolve has that claim
abandoned by its teardown, and the server's later `reply()` answers
`Err(PeerClosed)` by the rule above (`tests/pipe-resolve-park`,
`tests/pipe-resolve-orphan`).

**A pipe op's park can have a deadline, and can be woken.** `Call`, `Resolve`
and the wait leg of `ReplyWait` park as every op does, so each reads its
caller's wait word (§7). A word of 0 parks as this section describes. A
wakeable word lets the park end at the word's deadline, answering `TimedOut`,
or at another thread's wake, answering `Woken` (§5.7). Readiness comes first,
as at every park: a ring with room stages the message at once, and a settled
reply and a peer gone answer as they would with no word. The word is read once
per op, at its first park (§7), so a wakeable `Call` whose deadline has passed
still stages into a ring with room, then answers `TimedOut`, with its claim,
where the reply park would begin. A `Call` that room-parked read its word at
the room park, and the kernel recorded the park's deadline and wakeability in
the thread's slot. The stage at its resume, and the reply park that follows,
run in the trap of whichever thread freed the slot, so they carry the recorded
deadline and wakeability over and do not read the word again.
An early end takes the thread off what it is parked on, as the op's own wake
would, and leaves the exchange as follows.

- **`Call`'s room park.** Nothing was staged. The message is still in the
  caller's memory and was never posted, its carried handles are still the
  caller's, the call's parked state is cleared, and the value register is
  `NO_HANDLE`. No claim handle word is `NO_HANDLE`, so an early end reads the
  same way whichever park it came from.
- **`Call`'s reply park.** A wakeable `Call` is a `Post` and a wakeable
  `Resolve` made in one trap, because a park that can end early has to give
  the claim back:
  - At the stage it mints the claim into the caller's table as a `PipeReply`
    handle, as `Post` does, so it spends one `Handle` row (§2.9) while it
    waits. The table is checked before anything is staged, where the stage
    happens: at the op, or at the room park's resume.
  - A table with no row for the claim answers `QuotaExceeded` at the caller's
    `Handle` quota, or `NoResource` with the table full, as `Post` does, with
    `CALL_NOT_STAGED` (1) in the value register. The same two statuses at the
    reply's delivery, where the message was staged and the reply's handles
    found no room, leave 0 there, so a caller tells the halves by the value
    and not by the status.
    Nothing is staged and the carried handles stay the caller's: a transient
    refusal takes nothing, on `Post`'s terms. A thread resumed from the room
    park is answered the same way. A plain `Call` on the same table goes
    through, since it mints no claim.
  - It then parks on that claim as a wakeable `Resolve` does (below). On
    `TimedOut` or `Woken` the value register carries the claim's handle word:
    the request is staged, and the caller holds the claim and resolves it,
    waits on it or drops it later, as after a `Post`. So a wakeable `Call`
    never loses its reply to its deadline.
  - Every other end is a plain `Call`'s: the claim handle is spent, and the
    answer is the one a plain `Call` gives.
- **`Resolve`.** A wakeable `Resolve` borrows its claim and spends it only at
  the end that answers it. A plain `Resolve` unbinds the claim's handle at the
  park and hands its reference to the parked thread (above). A wakeable one
  instead takes a reference of its own for the parked thread and keeps the
  handle bound, recording which handle it is, so on `TimedOut` or `Woken` the
  claim is still the caller's under the same word. While it is parked:
  - the reply's arrival, or the exchange's abandonment, unbinds the handle if
    it still names the exchange (its index and generation agree), and answers
    as a plain `Resolve` does;
  - another thread's `Resolve` on that handle is the `BadState` fault: a claim
    has one resolver;
  - the claim is the parked thread's, so the handle can be neither attached
    nor transferred while the park holds it: attaching it to a Waiter,
    borrowing (`Waiter.add`) or consuming (`Waiter.give`), giving it
    (`ProcessOp.Give`) and carrying it in a message are each the `BadState`
    fault (§2.2, §3), since the parked thread's answer would otherwise land on
    a handle another process, or an attachment, now holds. It is a fault where
    attaching an object already attached is a status (§2.2): only a thread of
    the holder's own process parks on the claim, so the process could have
    known;
  - another thread may release it, which drops only the handle's reference.
    The parked thread's reference keeps the exchange alive, and an answer
    finds the handle gone and is delivered all the same. An early end after
    such a release drops the parked thread's reference too, so the exchange
    is abandoned, as a release of a claim's last handle abandons it, and a
    later `Resolve` on that word is the `BadHandle` fault, since the word
    names nothing.

  A wakeable `Resolve` of a claim that is attached detaches it at the park, as
  a plain `Resolve` does (§2.2). If it then ends early, the handle stays bound
  (unless another thread released it, above) and stays detached. Its at-once
  answers (§7: a latched wake, a deadline already passed) are not a park and
  change nothing, so a claim attached before them is attached after. Every
  `TimedOut` or `Woken` of a `Resolve`, at once or by an early end, carries
  the claim's handle word in the value register, as a wakeable `Call`'s does,
  so either op hands its caller the word it may resolve, wait on or drop
  later. All of this holds as well for the claim a wakeable `Call` parks on.
- **`ReplyWait`.** Its reply leg never parks, so the word changes nothing
  there. Its wait leg is a `WaiterOp.Wait` park and ends early as one does
  (§2.2): the reply was delivered, no record is written, and the value
  register reads `ReplyWaitLeg.Wait`.

**Messages carry handles.** A message carries up to `PIPE_MSG_HANDLES`
handles on `Post`, `Call`, `Reply` and `ReplyWait` alike — `send` is one
sentence, and the answering direction is not a different one — and all four
take the message through one argument record, because a body address, a length
and the handle words do not fit three registers. The answers come back
through two copy-out records, laid out in declaration order (§5.7):

- **The message record** is what `Resolve` and a fused `Call`'s reply write,
  and it lays a message out as §2.2's wait record does: the packed meta (one
  length byte, `PIPE_MSG_HANDLES` kind bytes and `PIPE_MSG_AREAS` area access
  bytes), then, aligned to a word, the `PIPE_MSG_HANDLES` handle words, then
  the `PIPE_MSG_AREAS` area lengths, then, aligned to a doubleword, the
  sender's pid (below), then `PIPE_BODY_BYTES` of body.
- **The take record** is what `Take` writes: the obligation's handle word
  first, then a message record aligned to a doubleword, since the message
  record holds a doubleword. On the 32-bit profile that leaves four bytes of
  padding after the obligation's word; on the 64-bit profile there are none.

Every gap the alignment leaves is padding, and the kernel writes every padding
byte as zero, so a record carries nothing of the kernel's own memory. `sosabi`
publishes each record's size and body offset, and a copy-out is the prefix
that ends at the message's length.

**Areas: a request lends its server memory.** A `Post` or a `Call` may lend up
to `PIPE_MSG_AREAS` areas, each an address and a length of at most
`PIPE_AREA_LEN_MAX` bytes in the sender's memory, with an access, `Read` (the
server may read it) or `Write` (the server may write it), named from the
server's side. A reply lends nothing.

- **The send record.** `Post` and `Call` take either the send record or
  `PipeSendAreasRecord`, which is the send record followed by the area slots
  (an address, a length and an access word each), and the length they are
  handed says which. `Reply` and `ReplyWait` take only the send record, so a
  record that lends areas handed to either is `BadArg`. An area is checked at
  the send, before anything is staged. An access word outside the three
  `PipeAreaAccess` values, an empty slot (access 0) naming an address or a
  length, and a length past `PIPE_AREA_LEN_MAX` are each `BadArg`, asked of
  every slot before any slot's memory is. Then the buffer rule (§2.2), asked
  with no alignment, since an area is bytes: a `Read` area must lie whole in
  one non-device row of the sender that permits read, a `Write` area in one
  that permits write, and no byte of either may be granted by a row that
  permits execute, else `BadBuffer`. Each refusal ends the sender, on this
  section's rule for every part of a send record, and nothing is delivered. An
  area of no bytes is legal at any address, which is not looked at. A `Call`
  that parks for room reads its record again at the resume, at the length it
  was given, and asks the area questions again after the body's, in the same
  order; a failure is owed to the caller at its next switch point (§8), `BadArg`
  for a record a sibling rewrote and `BadBuffer` for memory a row no longer
  grants.
- **What the server learns.** The record a request arrives in carries each
  area's access (a byte of the packed meta) and its length (a word of the area
  region, after the handle words). An absent slot, and every slot of a reply,
  reads access 0 and length 0, because the stage writes every slot of the
  exchange on every send and a reply is built with none.
- **The ops.** `PipeRequestOp.ReadArea` copies from an area into the caller's
  memory and `PipeRequestOp.WriteArea` from the caller's memory into an area,
  each gated by `PipeRequestRight.Area`, each taking the offset in the area,
  the caller's buffer, and a count word holding the area's index in its low
  `PIPE_AREA_INDEX_BITS` bits and the length above them (`pipe_area_count`),
  which the kernel decodes by a mask and a shift. Each answers the area's
  length for the op's direction, 0 for a slot that lends nothing in that
  direction. The caller's own mistakes end the caller: an index of
  `PIPE_MSG_AREAS` or more or a length above `PIPE_AREA_LEN_MAX` (`BadArg`),
  its buffer refused by the buffer rule with no alignment (`BadBuffer`), and a
  range the area does not hold for the op's direction (`BadArg`), which the
  record the request arrived in lets the caller check. An op of no bytes at
  offset 0 passes that last test whatever was lent, so it asks the length
  without risk, which a server holding a forwarded obligation, which never saw
  the record, does first. Then, in order, the op answers a status and ends no
  one: `PeerClosed` for an abandoned claim, `Revoked` for a dead sender,
  `NoArea` for a lend that has ended or a sender that is being ended. Last,
  the bytes: the area is
  translated against the sender's rows as they are at this op, and when the
  area and the caller's buffer name the same bytes the copy is a memmove, the
  destination ending with what the source held. The exchange itself is never
  in a state but awaiting its reply when an area op reaches it, which the
  kernel holds as an assertion: the obligation is minted as the exchange is
  taken and consumed by the reply, so a word kept past the reply is the
  `BadHandle` fault and names nothing.
- **Areas live with the exchange, while the sender can end the lend.** They
  are usable while the exchange awaits its reply with a live claim and a live
  sender owed no end, and while the sender can still let go of every name of
  the claim, and they end with no act of their own at the reply, at the claim's
  abandonment, or at the sender's death. A claim handle given
  (`ProcessOp.Give`) or carried in any message (`Post`, `Call`, `Reply`,
  `ReplyWait`, and a `Call` that parked for room, at its resume) ends its
  exchange's lend at the transfer, whether or not the message is ever taken. A
  claim attached to a Waiter keeps its lend only while that Waiter is one the
  sender created and still names in its own table with `WaiterRight.Attach`,
  which is what `Remove` needs, and every area op asks it: once it is not so,
  the lend is over for good, and a Waiter handed back later does not revive
  it. A Waiter the sender did not create never carries a lend. The claim goes
  on working either way, its holder resolves or waits for the reply as before,
  and later area ops answer `NoArea`; the sender is not at fault and nothing
  ends. A TELL therefore lends nothing a server can use.
- **The sender keeps an area's bytes mapped with the access it lent until the
  exchange ends**, as a buffer lent to a device is kept. The kernel holds
  nothing in place: each op translates the area again against the sender's rows
  as they are at that op, under the kernel lock, with no preemption point
  before the copy is done (§9b), so it copies only memory the sender holds at
  that moment and never memory an unmap has given to another process. Memory
  unmapped and mapped again at the same address is the sender's memory again
  and is copied. An area the sender's rows no longer grant for its access
  (unmapped, mapped again without the access, or also mapped executable at
  another address) is the sender's error, found at a late door (§2.2): the
  sender is owed the `BadBuffer` fault and ends at the next switch point, as a
  process whose parked buffer a delivery finds gone does (§8), and the op
  answers `NoArea`, as does every later area op on the sender's requests while
  it is owed that end. For root, the end stops the machine.
- **A forwarded obligation carries its areas.** They are kept on the
  exchange, which the obligation names wherever it goes, and the ops check the
  exchange's own sender, so a server down a chain reads the client's path or
  writes its buffer directly, and an op it makes on memory the client no longer
  holds ends the client as the first server's would. A server that received
  the obligation in a message did not receive the record the request arrived
  in, and asks each area's length with an op of no bytes before it trusts a
  forwarder's numbers. A forwarder cannot narrow the areas.

**Areas at the typed tier.** `sos` spells the send side with `PipeAreas`, a
value of `PIPE_MSG_AREAS` slots: `lend_read(at:, addr:, len:)` and
`lend_write(at:, addr:, len:)` fill a slot, and `PipeInlet.send_areas` and
`post_areas` are the fused call and the post that carry it (the plain `send`
and `post` lend nothing). The two lends are `unsafe`, because the promise that
the bytes stay mapped with the access lent until the exchange ends is the
caller's and the language has no lifetime to say it. `send_reading(from:)` and
`send_writing(into:)` are the safe forms: the call is the exchange, so the
slice is borrowed for exactly the time the areas are usable. A slice longer
than `PIPE_AREA_LEN_MAX` is lent as consecutive areas from slot 0, every one
but the last a full `PIPE_AREA_LEN_MAX` bytes, and one that needs more than
`PIPE_MSG_AREAS` of them answers `NoResource` before anything is sent: one
request cannot carry it, and a caller with more sends more requests. An empty
slice lends nothing. What a take says of the areas is `PipeMsg.areas`, a
`PipeAreaInfo` (access and length) a slot. The server's ops are
`PipeRequest.read_area(area:, offset:, into:)` and `write_area(area:, offset:,
from:)`, which copy all of the slice, answer the area's length for the
direction, and leave the obligation held. The C floor is `sos_pipe_inlet_post`
and `sos_pipe_inlet_call` handed a `PipeSendAreasRecord`, and
`sos_pipe_request_read_area` and `sos_pipe_request_write_area`.

**A send is half of a move — take-at-post.** The handles a message carries
leave the sender at the post: each entry is unbound, the reference it held is
parked in the ring note as a typed ref (object, target, rights), and the
sender's handle-quota row is credited. They are minted into the receiver at
the take or the delivery, where the taker is charged. It is `Give`'s single act
performed in two steps with the kernel holding the reference in between, and
each step keeps `Give`'s ordering — the count goes up before it goes down, per
handle — so no object can transiently reach zero and be freed mid-move. The
`Transfer` bit is checked at the sender exactly as `give` checks it. A reply
cannot carry the request handle it is invoked through (§3).

- **What it buys is a guarantee: a message the kernel accepted delivers what
  it was carrying, whatever becomes of the sender.** A capability handed over
  fire-and-forget does not race its sender's exit (`tests/pipe-send-exit`
  takes the message after the sender is `Gone` and posts through what
  arrived); the typed tier is honest, since `post_with` consumes the wrapper
  and a consumed wrapper must not come back; and `None` in a received slot
  means one thing: the sender left it empty.
- **A taker that cannot accept the batch refuses atomically**: if its table
  or its quota cannot take the handles, nothing is minted, and the message
  stays staged with its references still held and its level raised
  (`tests/pipe-table-full`).
- **The unwind arms are releases**: the outlet's zero-arm and every settle
  hand the held references back, while the inlet's zero-arm deliberately does
  not, because close-drains-first means a staged message is still owed to a
  live outlet. So "no orphaned handles if the send is abandoned" is true: a
  send nobody takes releases exactly what it took, at the arm that discovers
  nobody will.

**A handle arriving in a message is typed at the boundary** — the
`decode_boot_handle` precedent generalized: the record carries a kind byte per
slot beside the word, so a receiver matches a `PipeHandle` out instead of
holding a number. The kinds a message may carry are the givable ones the
receiving vocabulary can name: `Pool`, `Memory`, `IoMemory`, `PipeInlet`,
`PipeOutlet`, `PipeReply`, `PipeRequest`, `Event`, `Thread`, `Waiter`, `Timer`
and `Interrupt` — every kind a boot record can carry but two (`msg_kind_of` is
`boot_kind_of` less those two). `Process` and `System` are refused at the
sender, as a scope line rather than a rule: both wrappers live above `sos.pipe`
in the module order, so admitting them is a sysapi module split and a named
follow-up (§11).

**The delegation example is a protocol, across three real processes.** A
`PipeRequest` travelling in a message is the zero-copy example's own move made
at run time, about a request that did not exist when either process was
launched (`give` can only wire one before `start`). `tests/pipe-delegate-msg`
is that flow across a process boundary, with the replier holding no end of
the connection it answers on, and `tests/delegate-3p` is the canonical example
with the names filled in: root asks a middle process, the middle forwards the
obligation in a message and exits, and a far process answers it, the bytes
landing at root's original claim. The middle is a different principal from
both ends — its own table, its own quota, its own death — and the answer lands
after that death, which take-at-post makes irrelevant. The same shape carries
a request's areas (§2.1): in `tests/child-area-ops` (trial 22) a client lends
a path and a buffer, the middle process reads the path and forwards the
obligation with the bytes to skip, and the far process, which saw no record of
the request, asks each area's length, reads the path from the skip, writes the
client's buffer and answers it; the middle's word for the obligation is then
`BadHandle`. A far process whose ceiling lacks `PipeRequestRight.Area` still
copies through the obligation it was forwarded (trial 23), which a message
moves with its rights verbatim.

**Every message carries its sender's pid.** The kernel writes the pid (§2.7) of
the sending process into each message at the op that sends it, and the
receiver reads it in the record the message arrives in. No argument record has
a field for it, so a sender cannot write it and cannot claim to be another
process.

- **The sender is the process whose thread made the op**: `Post` and `Call`
  stamp the client, `Reply` and `ReplyWait` stamp the replier. A `Call` that
  parked for room is staged later, from whichever context freed the slot, and
  is stamped with the process that made the call.
- **It is the immediate sender.** A process that forwards what it received, or
  answers through an obligation it was handed, is what its receiver sees, and
  never the process that began the conversation: in `tests/delegate-3p` the
  middle's message to the far process carries the middle's pid, and the answer
  root receives carries the far process's.
- **Every door that hands a message over carries it**: the `Take` record, the
  reply record of a `Resolve` and of a fused `Call`, and a wait record that
  delivers a message (tag `Message`, or tag `Reply` carrying an answer, §2.2).
  A `PeerClosed` reply carries none, since no message arrived.
- **It outlives the sender.** A message staged by a process that has since died
  still carries that process's pid, and because no pid is ever assigned twice
  it names that process and no other.
- **It costs a ring slot two fields and no reference.** The slot keeps the
  sender's pid and the index of its record beside the message it holds: the
  request's sender, then the replier once the reply is written. Neither is a
  counted reference, so a staged message does not keep its sender's record
  alive, and a sender that dies with messages in flight is reclaimed on the
  ordinary rule (§2.7). The index alone could name a reused record, which is
  what the pid beside it rules out (below).

**The sender handle.** `PipeRequestOp.Sender`, gated by
`PipeRequestRight.Sender`, mints a Process handle onto the process that sent
the request an obligation answers. Holding the obligation is the authority: the
kernel minted it to whoever received the message, and it moves only as a
capability moves, so no System right is asked for.

- **What it mints.** One Process handle in the caller's table, naming the
  sender's record, carrying the observe set (`ProcessRight.Stats`, §2.7)
  intersected with the caller's Process ceiling, and
  charged to the caller's `Handle` row (§2.9). It takes no argument. Every call
  mints a fresh handle, as every getter does (§3). The observe set carries
  neither `Transfer` nor `Mint`, so the handle stays where it was minted; with
  `Stats` it reads the sender's pid (§2.7) and, through `GetStatus`, whether
  the sender has ended, so a server that caches it learns when the sender
  dies and can release it, since a cached handle holds the record once the
  sender is `Gone` (§2.10). It cannot be attached to a Waiter (§2.2).
- **Which messages it serves.** Every message a take or a delivery hands over
  comes with an obligation (§2.2), so the op serves every request: a post, a
  fused call, a delivery-as-take, and a tell, whose abandoned obligation the
  server holds until it releases it. It works for as long as the obligation
  exists: `Reply` and `ReplyWait` consume it and a release drops it.
- **It names the request's sender, wherever the obligation has gone.** The
  obligation names its exchange and not its holder, so a far process holding a
  forwarded obligation obtains the original client, while the obligation that
  arrived with the forwarding message names the middle. A server that forwards
  an obligation forwards the ability to name its client.
- **A reply has no obligation**, so its receiver learns the replier's pid from
  the record and obtains no handle through it.
- **A dead sender answers `Revoked`**, and nothing is minted. The sender is
  dead once it is `Gone`, whether or not its record has been reclaimed, so the
  answer does not depend on whether some other holder keeps the record, and the
  op never extends the life of a dead process's record. `Revoked` is the word
  every op acting on a `Gone` process answers (§2.10), and it is a status
  because the receiver could not have known.
- **How the kernel knows.** The op reads the record at the index the exchange
  kept and accepts it only if that record is live and holds the pid the
  exchange kept beside it. A reclaimed record holds no pid and a reused one
  holds another, so either answers `Revoked` exactly as a `Gone` one does.
- **Its answers, in the order they are decided.** A word that names nothing
  is the `BadHandle` fault, and a handle without `PipeRequestRight.Sender` is
  `AccessDenied`, both on §5.7's dispatch order. Then a dead sender answers
  `Revoked`. Then the mint: a caller at its handle budget answers
  `QuotaExceeded`, and one within it whose table is full answers `NoResource`
  (§2.9's policy first). So a caller at its budget learns that the sender is
  dead rather than that it must free a slot.
- **It leaves the exchange alone.** The obligation is not consumed and the
  reply is still owed; the exchange's state, its columns and its abandoned
  level are unchanged.
- **Whether the sender is suspended.** `PipeRequestOp.CallerSuspended`, gated
  by the same `PipeRequestRight.Sender`, takes no argument and answers `Ok`
  with 1 in the value register when the sender is suspended (§8) and 0 when it
  is not, and `Revoked` when it has died, by the rule above. It mints nothing
  and leaves the exchange alone. A server that would keep others waiting
  behind a transfer of one client's asks it of the obligation of the
  transfer's request, and gives way when the answer is 1.
- **Who can withhold it.** `PipeRequestRight.Sender` and
  `PipeRequestRight.Area` are in `pipe_request_rights()`, and an obligation
  minted at a take or a delivery is capped by the taker's ceiling for the
  `PipeRequest` kind (§2.7), so narrowing a server's ceiling stops it naming
  the senders of the requests it takes, and copying their areas. A forwarded
  obligation is a handle its holder received, so it is not capped again
  (§2.7): it carries `Sender` and `Area` if it did when its forwarder took
  it. A launcher that must keep a server out of its clients' memory narrows
  every server that could forward to it as well. A
  message moves a handle with its rights verbatim and a one-shot has no `Mint`
  to narrow it through, so a forwarder cannot strip the right from an obligation
  it sends on in a message, and only the forwarder's own ceiling withholds it
  from the process that receives the obligation. Narrowing the caller's Process
  ceiling instead narrows what the minted handle carries.

**The delivery can be the take.** A server that attaches its outlet consuming
and persistent is handed each message through `wait` itself, with the
obligation minted at the delivery (§2.2). It holds zero endpoint handles for
however many clients it serves, and hanging up is destroying the subscription.

**The trap ladder.** The multiplexed composition is three traps per RPC at the
client (post, attach, wait). The fused `Call` is one. A server is three per
message with take + reply + wait, and `ReplyWait` makes it two — a readable
level says "there is something" and never "here it is", so the `take` stays its
own op. Delivery-as-take makes it one, because the delivery is the take. The
one-per-message floor is for a message the server answers: a TELL costs the
server two, and the second is not overhead — nothing is owed back, so there is
nothing to reply to, and the obligation the delivery minted has to be released,
which is a syscall because a one-way message carries a real capability rather
than a datagram. `reply_wait` on an abandoned claim answers without parking, so
there is no cheaper spelling. Post + resolve is two traps. `ProcessOp.Stats`
counts them (`tests/pipe-pingpong`, `tests/pipe-cq`, `tests/pipe-send-manual`
and `tests/pipe-resolve-park` assert the ladder).

**Driver-as-service needs nothing beyond this section.** A UART driver whose
clients reach the device only through a pipe (§9) uses this object as built,
with no added op, kind, right or status:

- **A blocking read is composed, not built.** A client that wants the next
  byte spends a fused `Call` and parks. The driver, finding no input, holds
  the obligation — a transferable one-shot is state a server may simply keep —
  and answers it when its interrupt line delivers something. The kernel never
  learns what a UART is.
- **Cancellation is the drop, and the server is told by a level it was
  already watching.** A client that gives up composes its own deadline — a
  Waiter with the claim and a Timer on it — and drops the claim when the timer
  wins; the abandoned level fires at the driver, which discards the held
  obligation and serves the next request. There is no `Cancel` op and no
  cancel byte on the wire: a correlation the protocol would have had to carry
  is a reference count the kernel already maintains (`tests/uart-cancel`).
- **A TELL is the one-way write** — post-then-drop at the client, obligation
  discharged by being dropped at the server.
- **Multiple clients cost no new mechanism and no second connection.** Two
  processes are clients of one service over one connection through minted
  sibling inlets — per-client authority as a keep mask rather than as a session
  table — and each request carries its own reply obligation, so the server
  routes every answer to the claim that asked for it with nothing on the wire
  to correlate. `tests/uart-service` pins two
  outstanding reads in a fixed order — the ring delivers in post order, so its
  FIFO decides it — and each answer lands at its own claim in its own table.
- **A path is a server's to add, and nothing here.** A client finds this service
  by a boot tag its launcher chose. A namespace server gives a service a path in
  userspace, as `drivers/svc-tty` serves a terminal at `/dev/term/0` over a UART
  driver it is a client of; the kernel object that would resolve a path itself
  is the acceptor named above, not built.

**A spelling note.** The tree renders a §2 object name short at its typed tier
— `MemoryObject` is `Memory`, `PipeInlet`'s handle alias is `PipeInletHandle`
— so `sos`'s owning wrappers for the one-shot pair are `PipeReply` and
`PipeRequest`, with `PipeReplyHandle` / `PipeRequestHandle` the `sosabi`
aliases they wrap. The resolved reply value is **`PipeMsg`** — the same struct
a reply delivery carries, which is why there is one type and not two — and
`ReplyDelivery` is the wait record's name for the delivery that carries it.

### 2.2 Waiter: the generic wait aggregator

- epoll/Port-style. `waiter.add(handle, key)` attaches a waitable;
  `waiter.wait(buffer, capacity)` blocks until any attached handle is
  ready and **copies out a record** naming the **word-sized key the
  attacher supplied** (not just a bit — a word can directly encode the
  waiting Saw task's identity, so kernel wake sources dispatch to
  userspace tasks with no side-table lookup — the async-executor
  integration point) plus a per-kind payload.
- **The result is a record, not a register pair.** The record is a `key`
  word, a `tag` word and payload, with the sizes and offsets published as
  constants and the tag a raw-backed enum whose value space is
  extensible. Why: the key is universal and the payload
  is not — a Pipe's readiness is not a Timer's is not an Event's — so a fixed
  register pair would have had to be the union of every waitable's answer
  forever, and the register file is the one thing that cannot grow. The
  Event's payload is its accumulated word, which makes the common wait one
  syscall instead of two.
- **The answer consumes what it reports.** A delivery of an Event reads and
  clears the word into the wait record, in one interrupts-masked step — so
  the bits a record carries are bits nothing else will ever be told about,
  and a `receive` right after a wake answers zero. A signal landing after the
  take re-arms readiness with its own bits alone: nothing lost, nothing
  double-counted. The alternative — a snapshot the wait leaves behind —
  reports the same bits to the next wait as well, and a recipient cannot tell
  that duplicate from a real second signal. §2.4's `receive` keeps its exact
  semantics as the non-blocking poll; the two are doors onto one value, and a
  process picks by whether it wants to park.
- **The multiplexing rule, in one line:** many threads per Waiter is
  distribution (one wake per delivery, the worker-pool shape); one Waiter per
  waitable is ownership, and it is structural — an object is attached to at
  most one Waiter, whichever handle names it, so a delivered value has exactly
  one recipient by construction and no multi-watcher caveat exists.
- **A ready attachment waits its turn.** A Waiter delivers its ready
  attachments in the order they became ready: it keeps them in a queue, an
  attachment in it at most once. So of the attachments that stay ready, each is
  delivered once before any is delivered again, and a client that never pauses
  delays each other by one delivery a round and no more.
  - *Joining.* An attachment joins at the end when its object's level rises,
    when it is made on an object already ready, when it is still ready after a
    delivery of it, and when a delivery of it was refused. One already in the
    queue keeps its place.
  - *A wait* first brings each of the Waiter's Timers up to the clock (§2.6),
    and one that is due joins at the end like any other: it is never delivered
    ahead of what was there. The wait then takes the first attachment. One
    that is no longer ready leaves the queue undelivered, and the next is
    taken. With none left the thread parks.
  - *A parked thread.* When a level rises, or an attachment is made on an
    object already ready, the first ready attachment in the queue goes to one
    parked thread, if there is one, and further ones to further threads, until
    the one whose level rose has been delivered or no thread is parked. So what
    rises reaches a thread that is parked for it, whatever was ready before it.
    That is so whether the attachment joined or was in the queue already, so a
    second message on a connection whose first nobody has taken wakes a second
    thread. A Timer that another thread's wait finds due is a level that rises
    there, and goes to a parked thread as at its interrupt. A refused delivery
    counts as one here. Joining after a delivery or a refusal wakes nobody.
  - *A refused delivery* (below, and §2.9) answers the wait with its status and
    spends nothing. The attachment goes to the end, so the next wait is offered
    what follows it, and is offered it again when its turn comes round.
  - *Leaving.* Whatever ends an attachment takes it out of the queue: a
    `remove`, a one-shot's delivery, an op that consumes its object, the
    Waiter's last release and its owner's death.

  The queue says whose turn it is and never whether an object is ready, which
  is the object's own state: nothing records that a waiter has been told. So a
  signal before anyone waits is not lost, a level still raised is delivered
  again, and attaching something ready reports it at once. A level that rises is
  given to one thread, and wakes no other but for what was ready ahead of it.
  The order of two Timers that one wait finds due is not specified.

  An attachment is its own object — (waiter, kind, target, key) — rather than a
  field of the waitable, so that a Waiter's queue is one queue and not a matrix
  over kinds. A wait costs the same however many attachments are idle, but
  for the Waiter's Timers, each of which it looks at.
- **The Waiter itself can go, and a parked thread is told.** When a Waiter is
  destroyed — its last reference drops, or its owner dies (§2.10) — every
  thread on its blocked list is woken with `SosStatus.Revoked`. Three things
  make that one sentence:
  - **No record is written, and that is the contrast to hold onto.** A
    delivery copies a record into the caller's memory and then answers `Ok`,
    because something became ready and the record is what became ready.
    Nothing became ready here — no key, since a key names an attachment; no
    tag, since no waitable fired; no payload, since there is no value — so a
    revocation writes the status register and nothing else, and the woken
    `wait` returns with its buffer exactly as it left it. As a pair: a
    delivery copies out and answers `Ok`; a revocation answers `Revoked` and
    copies nothing. (The wake therefore lives beside the free rather than in
    the delivery path: it touches no process memory.)
  - **The walk is the whole list, not the pop a readiness does.** The
    distribution rule above is about a ready handle, of which there is one;
    here the thing every parked thread is waiting on is what ceased to exist,
    so every one of them is answered.
  - **On the release path the count is the gate, not the release.** A
    release with a minted sibling still live frees nothing and wakes nobody —
    the §2 reference ledger unchanged, and the difference between revocation
    and any-release. The owner's death is the other gate, and it needs no
    count (§2.10).

  The alternative of counting a parked thread as a reference, so the Waiter
  never reaches zero, does not work: it keeps the thread alive and makes the
  drop silent, turning an error a program can handle into a hang somebody has to
  infer. **This is the peer-gone doctrine, and the doctrine is the contract:
  nothing parked can be silently doomed** — every "what you are waiting for can
  no longer happen" is a delivered wake carrying a distinguishable status, never
  a strand. Its other instances are the one-shot reply pair (`PeerClosed`, both
  directions), a connection endpoint reaching zero references (§2.1), any object
  invalidated under a parked thread (`Revoked`, §2.10), and an attachment on a
  waitable that becomes invalid, which fires (§2.10).
  Terminal levels follow the Process precedent (§8): attaching after the fact
  still wakes, and nothing un-closes. The deadlock predicate has no arm for
  revocation: the wake is synchronous inside the act that destroyed the Waiter
  (the syscall that dropped the last reference, or the owner's teardown), so
  there is no idle-and-doomed state for it to see. The typed surface needs
  nothing new, since `Waiter.wait` already answers `Result<WaitResult,
  SosStatus>`.
- **A wait can have a deadline, and can be woken.** `Wait` reads its caller's
  wait word (§7) when it would park. Readiness comes first: a wait that finds
  a record to deliver delivers it whatever the word says, the Timers it looks
  at brought up to the clock first (§2.6). A word of 0 then parks as above. On
  a wakeable word, a latched wake answers `Woken` at once and clears the
  latch, and otherwise a deadline at or before the clock's reading answers
  `TimedOut` at once; neither is a park. Otherwise the thread parks with the
  deadline recorded, and the park ends at the first of a delivery, a
  revocation, the deadline (`TimedOut`) and another thread's wake (`Woken`).
  An early end has the revocation's shape: the thread is unlinked from the
  blocked list, no record is written and the buffer is as it was left, and
  nothing is consumed, so an attachment that becomes ready afterwards is
  delivered to the next wait as any ready attachment is. The wait leg of
  `ReplyWait` (below) is this park. The runtime's `Waiter.wait` makes the
  wakeable form only while the thread has tasks to run, and hands neither
  status to its caller (§10.1).
- **Copy-out is checked, and it is one door.** The destination must be a
  buffer the kernel may write (the buffer rule, below); one that is not
  terminates the process (§5.7's faults ruling — a process knows its own
  memory: the image it linked and the mappings it holds). A single kernel
  funnel performs that check for everything that copies out, §2.1's message
  body included: the grant record's check, whose answer, a span of kernel
  memory, is the only thing the copy door `copy_out` copies through. Its mirror
  `copy_in` is the same door inward, and the other doors to memory a process
  names (§5.7 lists them) take such a span too, which is what keeps a
  per-address-space mapping switch a one-place change. A buffer that was valid
  when a call parked and is not when the answer arrives (a mapping unmapped in
  between, or replaced by one that does not permit the access) ends its process
  as a bad buffer does: the delivery asks again before it spends anything, so
  what it was handing over is disposed of as for a receiver that died, and the
  process ends with `BadBuffer` at the next switch point rather than inside the
  delivery.
- **A third door copies between two processes.** `copy_across` moves the
  bytes of a span checked for reading into one checked for writing, which is
  how an area op (§2.1) reaches the sender's memory and the server's, or two
  places in one process's. Each span is held to the generation of its own
  record, as at `copy_out`, and a difference stops the machine. When the
  destination begins inside the source the copy runs from the top down (a word
  at a time where both addresses are word-aligned, a byte otherwise), so the
  destination ends with the bytes the source held. The kernel's addresses name
  each physical byte once (on the ESP32 boards each row's `pa` is the data-bus
  name), so two compares decide it.
- **What every copy door keeps true.** The kernel touches a process's memory
  only through a door that, at the moment of the touch and for that direction,
  finds a row of that process covering the whole range with the permission the
  touch needs: read for a source, write for a destination, never a row that
  permits execute (any such row covering a byte refuses the range; the buffer
  rule below says how rows are compared), never a device row. A refusal at any
  door, early or late, is that process's fault and ends that process, never the
  machine. An area (§2.1) is a buffer the sender hands the kernel at its send
  and the kernel uses later, at another process's op: each `ReadArea` or
  `WriteArea` is a late door onto it, asked for the area's direction at the
  moment of the copy. Its refusal is the sender's fault like any other, owed to
  the sender as a delivery's is and made at the next switch point, while the op
  that found it answers its own caller `NoArea`. Nothing the kernel learns
  about a process's memory is used past a
  point where another thread can run unless it is known to be current: a
  parked call keeps its buffer's user address, and the translation the call's
  check made only beside the process's map generation at that check, a count
  that every change to the process's rows moves on and that nothing sets back,
  a reused body's included. The late door uses the kept translation only while
  the generation is the one it was made at, when no row has changed and a
  translation made then would answer the same, and otherwise translates the
  address again, so a row unmapped and another mapped at the same addresses
  meanwhile (on arm64 a new mapping can be placed at an address an unmap freed,
  §2.5) is judged as the row it then is, for the permission the door needs: a
  row that grants it is used, as any buffer is, and one that does not ends the
  process. That is the program's error, and the kernel still writes only where
  the process may write at that moment. Bytes another process can also reach (an
  allocation mapped into both, §2.5) may be rewritten at any moment, during a
  call that names them included, and nothing the kernel decides depends on
  them staying still: a record the kernel reads out of a process is copied
  once and acted on as copied, and the one record read twice, a parked
  call's (§2.1), is asked at its second reading in the call's order (the
  record, its length, the body, then the connection's state) and held to the
  call's rules, but for a handle word the call would have faulted on, which
  arrives empty because the caller is not running to be faulted (a word
  naming a claim a wakeable park holds, §2.1, among them). A wake that
  writes a buffer asks it before anything else that could answer the thread with
  a status (room in its table, for one), so a process whose buffer is gone ends
  with `BadBuffer` whether or not that answer was owed. A wake that carries only
  a status (the peer closed) writes no buffer and asks about none: the process
  is answered and runs on. A row's access is fixed when it is installed (no
  op of a `Mapping`'s changes it, §2.5), so a change of access is an unmap and
  a map. An op that changes a row in place (`Grow`, which raises its top, and
  any future one, its permissions, say) must be, to every door, an unmap
  followed by a map: the grant record and the hardware change together with no
  preemption point between, the change moves the process's map generation on,
  nothing uses a row's permission or translation kept across a switch point
  without finding that generation unchanged, and the next door to look, late
  doors included, judges the new row.
- **`write_result` is the only function that writes an answer into a frame** —
  its callers are `ktrap` for an op that answered at once and the wake paths
  that answer a parked thread — which is what makes "exactly one write per
  syscall" checkable.
- The buffer is the caller's, because the kernel has no allocator and nowhere
  to put one that would outlive the call. The typed Saw wrapper supplies it
  out of its own frame, so a raw address never appears in that surface.
- **`remove` takes the key, and keys are unique per Waiter.** Detaching edits
  the Waiter's own attachment table and never touches the waitable, so the
  authority it spends is the Waiter handle plus the key that names the
  attachment — a waitable's handle would be authority the operation does not
  use. It is also the only form that survives handle close: a closed
  waitable's stale attachment has no handle left to name it with. The
  invariant that forces: `add` with a key the Waiter already uses is a fault
  (`DuplicateKey`), because a duplicate makes two questions ambiguous at once
  — which attachment a `remove` names, and which one an answer came from.
- **Waitables — the list is closed, and these are its members:**
  `PipeOutlet` (readable — a message is staged, or the client end is gone),
  `PipeInlet` (room-to-post), Event, Timer, Interrupt, Process (§8),
  `PipeReply` (reply-ready), and `PipeRequest` (abandoned, §2.1). Each pipe
  kind spends a `Wait` bit (`1 << 9`) in its own rights enum and default set.
  The inlet's room-to-post level is ready while the staging ring has a free
  slot or the server end is gone, with the payload word saying which, so a
  waker learns whether to post or to stop without a probe post. It is a plain
  level, not a terminal one: consume clears nothing, and the level's end is
  the poster's own next post. A Thread is not waitable (§8), and attaching one
  is a `NotWaitable` fault; so is attaching a MemoryObject or a Pool, neither
  of which has state that could become ready.

  A Timer's answer to "am I ready" is given as of the wait (§2.6): the wait
  brings every Timer attached to its Waiter up to the clock first.

  What stays per-kind is five questions — who is watching me, set who is
  watching me, am I ready, what does a record say, and a record was
  delivered — each an exhaustive match, and `waitable_slot` is the only place
  waitability is decided, so a further waitable cannot be added silently:
  adding a `WaitableKind` fails all five matrix arms, adding the `WaitTag` and
  `WaitPayload` cases fails every userspace match on a wait answer, and
  `waitable_slot` fails its own, so the compiler enumerates the work.

  The fifth question is the ack-free drain, and the kinds answer it
  differently. An Event's word and a Timer's fire count are both spent by the
  delivery. An Interrupt answers with nothing, because its readiness ends at
  the driver's ack — the line stays masked until the device has actually been
  serviced, so the kernel cannot know a record was enough. A Process's death
  also spends nothing, for the opposite reason — it is the terminal level, so
  there is nothing to end: a delivery reports the §8 status word and leaves
  it, so every later wait on that attachment answers the same word, and a
  waiter that attaches after the death is told at once. A readable outlet and
  a postable inlet spend nothing on the Interrupt's terms: their readiness has
  an end the kernel does not own — a take, and the poster's own next post. An
  abandoned claim spends nothing on the Process's terms: nothing un-abandons.
  The reply is the only one that is neither: its delivery discharges the
  exchange, because the record carried the reply itself and a second copy of
  an answer must not exist. One answer depends on the attachment and not only
  the kind: a readable outlet watched by a borrowing attach spends nothing —
  the take is a later op, and that is what "there is something" means — while
  under a consuming attach the delivery is the take, so it spends the staged
  message exactly as a reply delivery spends the exchange. Delivery is one
  funnel, so the drain cannot happen on the already-ready path and not on the
  wake path, whichever door the readiness came through.
- **The copy-in door is the copy-out funnel's mirror twin**, used by
  `Timer.Arm` and by §2.1's message body. It refuses what copy-out refuses,
  for the direction it copies in, and terminates the process on the same
  reasoning. A copy-in length is checked for equality rather than "at
  least": a capacity may be over-provisioned, but an inbound length is the
  caller's statement of what it is handing over.
- **The buffer rule: any memory a process's grant lets it reach is a
  buffer**, whichever row grants it — a row the loader recorded (a segment,
  copied or used in place, or the stack) or a row `map` installed (§2.5) —
  on every profile. The row decides, and both doors ask the same questions,
  each with the permission its direction needs:
  - **A buffer is word-aligned**; one that is not is `BadAlign`. A body of
    no bytes is an exception: it is legal at any address, and its address
    is not looked at, the alignment included. An area and an area op's buffer
    are the other: they are bytes, asked with no alignment, so `BadAlign` is
    never their answer.
  - **A source lies whole in one non-device row of the process that permits
    read, and a destination in one that permits write**; anything else is
    `BadBuffer`. A buffer that runs out of one row into another is `BadBuffer`
    even where the two are adjacent, because a row is the unit of one
    translation: arm64 can place two mappings side by side (§2.5), and a program
    that treats them as one array can hand the kernel no buffer across the seam.
  - **A device row is never a buffer.** The kernel does not copy through a
    register window, and a copy over device memory would break the access
    sizes a driver's own reads keep.
  - **Neither door copies through memory the process may execute**: a buffer
    any byte of which a row of the process that permits execute also grants
    is `BadBuffer`, whichever row the buffer lies in and whatever other rows
    cover it. The rows are compared by the bytes they grant and not by the
    addresses the process sees them at, because on arm64 one allocation can
    be mapped at two addresses of one process (§2.5): a buffer in a writable
    view of bytes the process may fetch from at another address is refused,
    as the same buffer in the executable view is. A string kept beside the code
    is no buffer, and a segment both writable and executable, which the loader
    accepts (§2.5), is none either. So every board links a program's read-only
    data as a segment of its own, readable and neither writable nor executable,
    which is where its string literals are. The segment costs one grant row,
    which every board's budget affords. On the isolated profiles it keeps a
    program's constants, its jump tables among them, unwritable by the program
    itself; on a flat one it keeps them out of executable memory, so they are a
    legal source, and nothing stops the process writing them where they sit in
    RAM (§5b.1). A read-only segment used in place (§5.6) is a row like any
    other, so a literal used in place is a source. On the ESP32-S3 the rule
    also keeps the kernel from a byte load in the flash instruction window,
    which the part refuses.
  - **The two directions guard different hazards**, which is why they ask
    for different permissions: the kernel must not store where the process
    may not store itself, and a record may legitimately come out of a
    process's own read-only data. So memory `map` installed read-only, the
    stats region's row among it (§2.7), is a source and never a destination.
- **Attach semantics:** **level-triggered** (keeps reporting ready until the
  waiter handles it — no lost edges); attachments are **persistent by
  default** with explicit `remove(key)` (by key, never by the waitable's
  handle); an object is attached to **at most one Waiter**, whichever handle
  names it, but **multiple threads/tasks may wait on the same Waiter** (a
  ready handle goes to one waiter — the shared readiness-queue shape). Attaching
  an object that is already attached, to the same Waiter or another, through any
  holder's handle, borrowing or consuming, answers `AlreadyAttached` and changes
  nothing. It is a status and not a fault because the first attach may be
  another holder's act, which the caller could not have checked: a server that
  watches the requests its clients hand it must not end for one its client
  attached first. The rule still binds every holder of the object, so holders
  agree which of them attaches it, and a giver that attaches an object itself
  withholds `Wait` when it gives the object on. A Process is the case
  that rule is built for: `ProcessRight.Wait` is on exactly one mint, the
  handle `ProcessCreate` answers its creator, so the creator alone attaches
  the process, and the process's own handles (`ProcessSelf`'s and root's) and
  the observe set (the sender handle, the walk and the lookup) are refused
  `AccessDenied`, as is any handle derived from one of them. A creator that
  wants another process to wait gives its handle on or mints a sibling that
  keeps `Wait`, and the holders agree by that act. A claim a wakeable
  park holds (§2.1) is the `BadState` fault, whether attached borrowing or
  consuming. `WaiterOp.Add` takes a target, a key and a flags word (§5.7). Its
  answers are decided in this order: the faults that ask nothing of the
  Waiter's attachments (a Waiter handle without `WaiterRight.Attach`, a flags
  word outside the published set, a target that names nothing, is not waitable
  or lacks its `Wait` right, a consuming flag on an Interrupt), then `Revoked`
  through an invalid Waiter, then `AlreadyAttached` for a target already
  attached, then the last two faults (a claim a wakeable park holds, a
  duplicate key), then `QuotaExceeded` for a caller at its `Attachment` row
  (§2.9), then `NoResource` for a full attachment slab. A refusal attaches
  nothing, consumes nothing and charges nothing.
- **One-shot is an opt-in property of the attachment.** `AttachMode.OneShot`
  detaches at delivery — when the record for its key is copied out, never at
  mere readiness — and the delivery is otherwise identical. It is the
  attacher's choice like the key, spelled as a defaulted trailing parameter.
  What it buys: a blocked poster's room-wait, a request-abandoned watcher and a
  wait-once death supervisor all stop owing a trailing `remove`. **The footgun
  is stated rather than guarded**: attach one-shot, take the delivery, and
  wait again on a Waiter with nothing left attached, and the thread parks
  forever — a deadlock (§7) when nothing else can wake it, as for any empty
  Waiter.
  **An op that consumes its object detaches it implicitly, and must**:
  `PipeReplyOp.Resolve` and `PipeRequestOp.Reply` destroy the caller's entry,
  and an attachment is a counted reference, so without the implicit detach the
  op could not free what it consumed, and refusing while attached would wedge
  the op ordering instead.
- **The consuming attach is a different verb, not a third mode.**
  `Waiter.give(...)` takes the wrapper by move: the op releases the caller's
  handle entry and the attachment owns the object from there, so a multiplexer
  holds zero handles however many things it is watching, and "hanging up" is
  destroying the subscription. It is a verb rather than a mode value because
  consuming is an effect change and a runtime flag may not make one — the reason
  §2.1 has no send-mode enum. The two axes are orthogonal: `add`/`give` crossed
  with `Persistent`/`OneShot` is a 2x2. A refused `give` hands the object back
  in its error payload, because a full attachment table is a resource condition,
  and an object already attached another holder's act, and the caller keeps what
  it had. An Interrupt is the one waitable that cannot
  be given to a Waiter: its handle is its one name and the only thing that can
  `Ack` it (§2.10), so a consuming attach of an Interrupt is a `BadArg` fault,
  the flags word asking for something the target's kind excludes, and
  `Waiter.add(interrupt:)` borrows; there is no `Waiter.give(interrupt:)`.
- **The buffer is max-sized and the copy is not.** A parked waiter cannot
  predict which arm fires, so the buffer holds the biggest answer its
  attachments could give, while the kernel copies only what the delivery
  needs. A larger record costs a Timer waiter buffer space and never copy time.
  `wait_record_bytes()` is written once and read once, since every typed
  caller's buffer comes out of the wrapper's own frame.
- **The record layout: fixed prefix, variable tail.** A delivery can carry a
  message, so the record is five regions in this order, and the order is the
  rule:
  1. a **header** of three words — key, tag, payload;
  2. the **packed meta**, one byte of body length followed by one kind byte
     per message handle slot (a `BootHandleKind` value, 0 = empty) and one
     access byte per area slot (a `PipeAreaAccess` value, 0 = absent);
  3. the **handle region**, one word per slot: the request slot first, then
     one per message slot;
  4. the **area region**, one word per area slot: the length of the area the
     request lends there, 0 for an absent slot and for every message that
     lends nothing (§2.1);
  5. the **sender**, one doubleword-aligned doubleword: the pid of the
     process that sent the message (§2.1), 64 bits on every profile because a
     pid is;
  6. the **body**, `PIPE_BODY_BYTES` of it, last because it is the only
     region whose used length varies.

  The published capacity a caller must supply is all six together. Bytes
  last is what makes every copy-out a contiguous prefix: a delivery carrying
  handles and no data writes up to the end of the sender and stops, rather
  than skipping the body region to reach a region behind it. There are
  exactly two copy lengths — a word-payload delivery ends at the meta (all
  meta bytes zero, so the decode reads no handle word, no sender and no body
  byte), and a message delivery (tag `Message`, or tag `Reply` carrying an
  answer) writes the whole fixed prefix plus the meta's `len`, so its sender
  is written whatever it carries, an empty answer included. The length is a
  byte and not a word, because a number bounded by `PIPE_BODY_BYTES` fits in a
  byte and has to travel beside the kind bytes anyway. The per-profile answer
  is the ABI's rather than anybody's arithmetic: declaration order is layout
  (§5.7), so the meta bytes sit in the padding the word-aligned handle region
  needs regardless — one machine word of it on the 64-bit profile, two on the
  32-bit one — and the fixed prefix stays a whole number of machine words on
  both, which is what makes "a prefix ending at the body's length" an
  arithmetic rather than a hope. The prefix's size is one formula of the
  dimensions, `align(align(header + 1 + H + A, w) + (1 + H + A) * w, 8) + 8`
  for `H` handle slots, `A` area slots and word `w`, so raising `PIPE_MSG_AREAS`
  restates it. `sosabi` publishes the region offsets and `static_assert`s all
  three facts.
- **The delivery may be the take.** A consuming, persistent attachment on a
  `PipeOutlet` is handed each message through `wait` itself: its own tag
  (`WaitTag.Message`, distinct from `Readable` because the two say different
  things about the record's shape), the message's bytes in the body, its handles
  in the message slots, its sender's pid in the sender region, and — minted
  at the delivery — the obligation to answer, in the request slot. A server
  built this way holds zero endpoint handles and spends one trap per message it
  answers, `wait` then `reply_wait` forever, and two for a message it discards
  (§2.1). **A delivery that mints can be refused, and the refusal is
  atomic.** The mints a message delivery needs — the obligation and one per
  carried handle — can meet a full handle table or a spent quota, and that is
  a resource condition rather than a protocol one. So
  the kernel pre-flights the whole batch: if it will not fit, nothing is copied,
  consumed or detached, the message stays staged with its readable level still
  raised, and the waiter is woken with the status and no record — the shape
  revocation established (a wake that hands nothing over is still a wake). The
  refused connection has had its turn, so the server's next wait is given what
  is ready behind it, which may be the close or the death that frees a slot,
  and the message again when its turn comes round.
- **A second door answers with the same record.** `PipeRequestOp.ReplyWait`
  (§2.1) discharges a request and then parks on a Waiter exactly as
  `WaiterOp.Wait` does, resuming with exactly this record into exactly this
  buffer — the wake protocol stays singular, and there is one decode because
  there is one record. What differs is only the refusal, and it is the shape a
  two-legged op needs: the answer carries a `ReplyWaitLeg` beside the status
  saying which half produced it. `Reply` means the reply did not land and the
  op did not park, so a server loop recovers by waiting afresh and one dead
  client cannot stall it; `Wait` means the reply landed and the wait itself
  broke. `Wait` is the zero value, which costs nothing to maintain: every path
  that answers a parked thread — a delivery, a revocation, a teardown —
  already writes a zero value register, so only the non-parking leg has to
  stamp anything. A plain `wait()` is unaffected by the second door.

### 2.4 Event: accumulating non-blocking notifications

- The fire-and-forget primitive. `event.signal(bits)` never blocks; the kernel
  accumulates into the Event's word. `event.receive() -> word` drains and resets
  to 0. Waitable (non-zero = ready → attach to a Waiter).
- **The word has two doors and both consume it.** `receive` is the
  non-blocking poll — drain-and-reset, 0 when empty, never parks — and a
  `Waiter.wait` delivery is the blocking one, whose record carries the same
  accumulated word and clears it in the same interrupts-masked step (§2.2). A
  value is therefore delivered exactly once, whichever door it came through,
  and the choice between them is only whether the caller wants to park. The
  recipient is unique by construction: an object is attached to at
  most one Waiter, so no second watcher can be deprived of a word a wait took.
- **Accumulation mode is a per-Event property:**
  - **bitwise-OR** — "which of these events occurred since last drain"
    (flag set; the signal use case).
  - **saturating-sum** — "how many times" (counting-semaphore use case;
    saturates rather than wrapping — a fast producer must not corrupt
    the count).
- Accumulation is a plain OR or saturating add on the Event word (`accumulate`).
  Multiple senders race harmlessly, because the kernel runs a syscall to
  completion and takes no interrupt in kernel mode (§9) on one processor (§7);
  one drain reads-and-clears.

### 2.5 Memory: Pool, MemoryObject and Mapping

**Names.** This section's design vocabulary is `MemoryObject`; the kinds the
kernel declares are **`Pool`** (RAM not yet allocated), **`Memory`** (an
allocation of RAM), **`IoMemory`** (device MMIO) and **`Mapping`** (one
installed row) — `ObjType` cases in `kernel/abi/`, under the numbering §5.7's
vDSO discipline keeps renumberable. The verbs are `allocate` (RAM: a new
`Memory` out of a pool, which no longer has those bytes), `carve` (device: the
parent stays whole), `map` (install a row, answer a `Mapping`) and `give` (§3's
move of a handle into a child's table). The longer spellings name the same
kinds wherever they appear.

**The model.**

- **`MemoryObject`** = authority over a physical page range, allocated
  **from a typed pool**. The pool's attribute governs three things at once:
  - **RAM pool** (cacheable, `Normal`): unique allocation — a range is
    allocated once and unavailable until freed; it returns to its pool when
    its last reference drops (see the refcount invariant below). Maps as
    `UnsafeMemory<_, Normal>`-class cacheable memory.
  - **Device pool** (uncacheable MMIO, `Device`): a fixed region may be
    handed out many times (multiple drivers can hold handles to the same
    peripheral window) and is **never freed** — MMIO is pinned. Maps as
    `UnsafeMemory<_, Device>` volatile memory.
  - The pool attribute is Saw's `UnsafeMemory` intent marker surfacing at the
    kernel layer — a Device MemoryObject can only produce Device mappings, so
    a driver physically cannot get a cached view of a register block. The
    attribute travels with the handle.
- Sendable over pipes — so the same physical memory can be mapped into
  multiple address spaces at multiple virtual locations (the shared-memory
  primitive). Allocated from a pool, or narrowed from another handle onto the
  same allocation; root's pools and allocations come from the region table at
  boot (§12).
- **Which bulk path to take.** A pipe moves data larger than its body two
  ways. A request's areas (§2.1) are for data one exchange carries, at most
  `PIPE_AREA_LEN_MAX` bytes an area and `PIPE_MSG_AREAS` areas a request: the
  kernel copies it once, straight between the two processes, and nothing stays
  shared afterwards. More is more requests. A `Memory` handle in a message is
  for memory both sides keep: a ring, a frame buffer, anything that outlives
  the exchange or that both touch while it runs. The kernel never splits a
  copy, so neither path makes one long kernel copy.
- **`map(aspace, ...) -> Mapping`.** Mapping is a distinct kernel object with
  its own handle, recording the virtual placement. **Only the Mapping handle
  can unmap** (`mapping.unmap()`).
- **Deliberate stance:** dropping a Mapping handle without unmapping means
  that mapping is permanent — safe-but-leaked, never a dangling-unmap hazard.
- **Refcount invariant:** a Mapping holds a reference to the physical pages
  (not merely to a MemoryObject handle). The pages are freed only when the
  last reference of either kind — any MemoryObject handle or any Mapping —
  drops, and the allocation is not pinned (`Pin`, below). This is what makes
  multi-mapping safe: no mapping can outlive its backing, and no device can
  be left holding the address of bytes handed to somebody else.

**The pool attribute is a kind.** RAM is a `Pool` or a `Memory` and device
memory is an `IoMemory`, decided by a kind column in the build-emitted region
table (§12). The intent marker is therefore not a flag anybody checks: an
IoMemory's `map` takes no access argument and installs a device-attribute row,
and there is no other op on the kind, so "a Device MemoryObject can only
produce Device mappings" holds by construction. The attribute travels with the
handle because the attribute is the handle's kind.

**A region is a capability, not a description.** One op on an allocation
reads its bounds, `MemoryOp.Pin`, for a driver that hands the bytes to a
device: it needs a right that root holds from boot and that any other process
holds only when its launcher grants it, it answers only for an allocation made
contiguous in memory the board can give a process, and it pins the
allocation, so the address it answers names that allocation for as long as
the pin holds, whoever else holds it. On a profile that translates it is the
only way to learn an allocation's address; where a row's address is its
memory's own, a mapping's `Base` answers it too (below). No op on a pool reads
its bounds: a process that holds one hands it to the kernel, and what it gets
back is another capability. The numbers a
holder learns are about its own rows, once it has mapped: a `Mapping` answers
where its row is and how long it is (`Base`, `Len`, below), which a program
needs to use the memory and a receiver needs to check memory it was given
before it touches it. Where a row's address is its memory's own, those two are
the allocation's physical range. What a process knows about where its memory
is before it maps, it knows from the config that gave it the region — which is
what root's tag-to-meaning config is, and where a driver's `UART_BASE` comes
from.

**Pools and allocations are two kinds, with disjoint ops.** A pool is memory
nobody uses yet, and what it does is hand out allocations and say how much it
can; an allocation is memory in use, and it is what is mapped, run in, given
and donated. Nothing that can have a grant row is ever cut, and nothing that
is cut can have a row. A program holding one knows which it holds: the
handle's kind says so (`INFO_OP`'s `Kind`, §3; a typed wrapper is one or the
other).

**`Pool`: two ops, `Allocate` and `Available`; rights `PoolRight.Allocate` and
five bits it hands down, `.Map`, `.MapWrite`, `.MapExecute`, `.Extend` and
`.Physical`**,
beside the universal `Transfer` and `Mint`. A pool cannot be mapped, passed to
`process_create` as an image or a destination, or attached to a Waiter, and no
grant row is ever counted on one. Root receives the build's pools at boot
(§12), and a pool, or a narrowed sibling of one, can be given to another process
like any handle; what that process then holds is a byte budget: it can allocate
no more than the pool holds, and what it releases it can allocate again.

- **`allocate(len, granularity, from) -> Memory`.** `PoolOp.Allocate` (op 0)
  takes the length in its first argument, the granularity in its second and
  `from` with its flags in its third, and answers a new `Memory` handle in the
  caller's table.
  The granularity is the unit the allocation is made of: its base and its
  length are multiples of it, it is recorded on the allocation for its life (a
  field of the Memory slot), and anything that later divides the allocation is
  held to it (§2.5's direction).
  The granularities a pool accepts are the set its `available` answers (below).
  Today that set is one value, the profile's protection grain (`hal.PROT_GRAIN`:
  a page on Profile B, four bytes on Profile A, §5.6). Zero spells the pool's
  finest accepted granularity, the set's lowest bit, which is the grain, so zero
  and the grain's own value are the only legal words. The typed
  `Pool.allocate(len:granularity:from:contiguous:)` takes it as a defaulted
  parameter, zero, as `mint` takes its keep mask, `from` as a defaulted one,
  `AllocateFrom.Any`, and `contiguous` as a defaulted trailing one, `false`.

  `allocate(len, granularity, from)`: the third word is `from | flags`. Its
  low byte, `from`, says where the bytes come from. `Any` (0) is the rule
  below. `Front` (1) takes the front of the pool's unspent frontier and
  nothing else. `Back` (2) takes the top of the highest free range that holds
  `len`, and only when none does the top of the frontier. Any other low byte is
  the `BadArg` fault. The bits above it are `AllocateFlag`s, and a bit no flag
  names is the `BadArg` fault. `AllocateFlag.Contiguous` (bit 8) promises that
  the allocation is one physical range, now and in any future kernel, and that
  its `extend` grows it in place or answers `NoMemory`. Every allocation is
  one range today, so the flag changes no placement; it is recorded on the
  allocation, and `Pin` (below) answers only for an allocation that has it. A
  `Front` allocation is minted with its pool handle's `Map`, `MapExecute` and
  `Extend` bits and never `Transfer`, `Mint` or `Physical`, so it stays in the
  process that allocated it and is never pinned; every other allocation is
  minted with the bits a `Memory` has, never `Extend`.

  Its answers, in the order they are decided, after §5.7's dispatch order has
  answered a word that names nothing:
  - a handle without `PoolRight.Allocate` is the `AccessDenied` fault;
  - a granularity that is neither zero nor in the pool's accepted set, a
    `from` that names none of the three, a flag bit that names no
    `AllocateFlag`, a `len` of zero, and a `len` that is not a multiple of the
    granularity asked are each the `BadArg` fault:
    `available` with a granularity of zero is legal through any handle that
    may allocate and answers the set, so the caller could have read which
    granularities it may name and the unit its `len` must be a multiple of;
  - a caller at its `Memory` quota answers `QuotaExceeded` (§2.9's policy
    first);
  - a `len` the pool cannot serve in one aligned run from where `from`
    allows (below) answers `NoMemory`: the pool holds fewer free bytes, or
    holds them only in ranges none of which has an aligned run that long, or,
    for `Front`, only in ranges other than its frontier;
  - a full Memory slab answers `NoResource`, as does a cut that would need a
    free-list node (below) when the node slab has none;
  - a caller at its handle budget answers `QuotaExceeded`, and one within it
    whose table is full `NoResource`.

  A refusal changes nothing: every test reads, and the bytes are cut and the
  allocation written only once every answer is behind the op. The order is
  §2.9's: the caller's own budget first, then the resource it named (its pool),
  then the machine's (the slab), and the mint last, as at every op that mints.
  The pool's refusal is a status and not a fault because the caller could not
  have checked it (§5.7): a holder can read a pool's free bytes only as a
  snapshot (`available`, below), and another holder of the same pool, or
  another thread of its own, can change them between any read and the call.
  So a pool shared between processes is shared state, and any allocation from
  it may answer that status whatever any holder knew a moment before. No other
  op answers it.
- **`available(granularity) -> (total, largest, granularities, pinned,
  quarantined)`.** `PoolOp.Available` (op 1) answers five words about the pool.
  The first two are for the granularity it is asked about, accepted and
  spelled as `allocate`'s, and count only what an `allocate` at that granularity could take
  at the moment of the call. A range's aligned run is the longest part of it
  that starts and ends on multiples of the granularity.
  - `total` is the bytes free: the aligned runs of the ranges on the pool's free
    list and of its unspent frontier, added up. Bytes lost for want of a
    free-list node (§5.9) are not free, and nothing out on loan, donations
    included, is.
  - `largest` is the longest of those aligned runs. That is its definition: if
    nothing changes in between, an `allocate` at the same granularity of exactly
    `largest` bytes, when it is not zero, does not answer `NoMemory`, and one of
    `largest` plus one unit of the granularity does, from a caller within its
    `Memory` quota (one at its quota is answered `QuotaExceeded` first, by the
    order above). A `largest` of zero means no allocation at that granularity
    can be served.
  - `granularities` is the set of granularities this pool accepts, as a bit set:
    bit `n` set means a granularity of `2^n` bytes is accepted, so one machine
    word names every power of two a granularity can be. It is never empty, so
    it always has a lowest set bit, and that bit is always the granularity zero
    spells. Today exactly one bit is set, the grain's (bit 12 on Profile B, bit
    2 on Profile A). It is the pool's answer and
    not the machine's: what the kernel will serve from this pool's memory, which
    today is the same for every pool of a profile and leaves room for a pool
    whose memory can be mapped in one unit only, or is too small or misaligned
    for a coarse one. It does not depend on the granularity asked, and it does
    not change over the pool's life.
  - `pinned` is the bytes of the pool's allocations that are pinned (`Pin`,
    below), and `quarantined` the part of them that no handle and no grant row
    names: the pinned allocations whose last name has gone, which stay out of
    the pool until a holder of a `Physical` handle unpins them, and none can
    be made. Both are the pool's own totals, the same at every granularity
    asked, kept on the pool: `Pin` raises `pinned`, the release that finds a
    pinned allocation with no name raises `quarantined`, and `Unpin` lowers
    both for that allocation's length. A quarantined allocation stays charged
    to its creator while the creator lives, and is disowned at its death
    (below); its bytes stay in both words.

  At the grain, with a pool whose base lies on it, every free range is a whole
  number of grains already, so the alignment drops only the frontier's tail,
  which no allocation is ever served from.

  It takes the granularity, then the address and capacity of a record in the
  caller's memory (three argument words), and writes the five words there,
  `total`, `largest`, `granularities`, `pinned` and `quarantined`, one machine
  word each (a pool's bytes lie in the machine's address space, so a word holds
  them). Five words do not fit the one value register, so the op answers
  through a record as `PipeCreate` does (§2.1), and `sosabi` publishes the
  record's size. The record is a destination under §2.2's buffer rule like any
  other. Its answers, in order: a
  handle without `PoolRight.Allocate` is the `AccessDenied` fault, a granularity
  not accepted and a capacity below the record's size the `BadArg` fault, and a
  destination the copy-out door refuses its fault (`BadAlign`, `BadBuffer`);
  then it answers `Ok`, having changed nothing in the pool.
  - **`total` and `largest` are a snapshot.** Another holder of the pool, or
    another thread of the caller, can change both before the caller acts on
    them, which is why `allocate` answers a status for a length the pool cannot
    serve and not a fault.
  - **It spends `PoolRight.Allocate`.** The answer is only of use to a holder
    that can allocate, and one that can allocate learns `total` and `largest`
    anyway by asking `allocate`; a handle narrowed without the right learns
    neither how much the pool holds nor how much a sibling's holder has taken. A
    pool has no observe set (only a Process does, §2.7).
  - **Cost.** `total` and `largest` come from one walk of the pool's free list,
    bounded by the free-list node slab's capacity (`SlabKind.FreeRanges`), the
    same walk `allocate` makes; it takes no preemption point, as the bounded
    slab scans take none (§9).
- **Where the bytes come from.** An `Any` allocation is the front of the
  aligned run of the lowest-addressed range on the pool's free list whose
  aligned run holds `len` (first fit), and, only when no free range's does,
  the front of the aligned run of the pool's unspent frontier. Taking the list
  first keeps the frontier whole for as long as possible. A `Front` allocation
  is the front of the frontier, and a `Back` allocation the top of the highest
  range on the list that holds `len` (last fit), else the top of the
  frontier; cutting a range's top only shortens it. The bytes leave the pool:
  none of them is handed out again until the allocation has come home. The
  caller passes no address and learns none. The bytes past a pool's last whole
  grain, and before its first grain boundary when its base is off the grain,
  are never handed out; the build puts pool rows on the grain (§12).
  A cut from an aligned run that does not begin where its range begins
  leaves a free range before the allocation as well as after it, and the one
  before needs a free-list node of its own (`SlabKind.FreeRanges`); one the
  node slab cannot give is the `NoResource` above, decided before anything
  is cut. None of that is reachable while the grain is the one granularity
  accepted: a pool on the grain hands out only grain multiples, so every
  free range and the frontier begin on the grain and a cut takes their
  front.

  A pool so has two ends: allocations from the front and from the back meet
  in its frontier, and a returned range that touches the frontier from
  either side folds into it. A boot pool's length is rounded down to the
  grain when it is minted, so the frontier's top is on the grain.
- **The bytes read zero.** Before the call answers, the kernel clears every
  byte of the allocation, whether another process held it, an earlier boot
  left it in RAM a reset kept, or the image put it there. Only bytes the board
  cannot give a process (flash an image is used from) are left as they are.
  The clear takes the kernel's preemption points every stride of bytes (§9),
  so a long allocation does not hold interrupts off for its length. It is done
  where a range is cut and not where one comes home, which a teardown or an
  interrupt delivery can reach where no point may be taken.
- **What it makes.** A new `Memory` over exactly `len` bytes, which records the
  pool it came from and its granularity. It is charged to the caller's
  `QuotaKind.Memory` row (§2.9), whoever's pool it is, and the bytes are charged
  to nobody: they are the pool's outstanding bytes until they come home.
- **An allocation's rights come from the pool handle it was allocated through.**
  The bits a `Memory` has are `Transfer`, `Mint`, `Map`, `MapWrite`,
  `MapExecute`, `Extend` and `Physical`. An allocation is minted with that
  handle's rights word intersected with all of them but `Extend`
  (`memory_rights()`), or, for a `Front` allocation, with `Map`, `MapWrite`,
  `MapExecute` and `Extend` alone (`front_allocation_rights()`), then capped by
  the caller's `Memory` ceiling (§2.7). So `Extend` reaches only a `Front`
  allocation, which can never be given, sent or minted out of the process that
  allocated it, and `Physical` never does: no allocation can both grow and be
  pinned. A pool handle carries those seven bits on behalf of what it allocates,
  at the bit numbers `MemoryRight` gives them, and its own `Allocate` is not
  among them. So narrowing a pool handle narrows everything allocated through
  it: a launcher that gives a child a pool sibling minted without `MapExecute`
  has given it memory it can allocate, map, read and write and never execute
  from, and one minted without `Transfer` has given it allocations it cannot
  give on. An allocation is never wider than the pool handle it came through,
  and no sequence of ops recovers a bit that handle lacked (§3).
- **The rights, bit by bit.** `PoolRight.Transfer` (bit 0) and `.Mint` (bit 1)
  are the universal pair (§3), and they are handed down as well. Bits 8 to 15
  are `MemoryRight`'s bits, carried for allocations and spent on nothing here:
  `.Map` (bit 9), `.MapExecute` (bit 10), `.Extend` (bit 11), `.Physical` (bit
  12) and `.MapWrite` (bit 13). A pool's own rights start at bit 16, so no bit
  of `MemoryRight`'s can ever be one of them: `.Allocate` (bit 16) gates
  `allocate` and `available`, and bits 17 and 18 are reserved for `Split` and
  `Revoke` (below). `pool_rights()`, the set a boot pool is minted with, is
  `Transfer | Mint | Allocate | Map | MapWrite | MapExecute | Extend |
  Physical`: every defined bit, because attenuation is monotonic and a bit not
  minted at boot could never appear later. It names `Extend` on its own, since
  `memory_rights()` does not hold it.
- **What holds a pool.** Its handles (and references in staged messages, §2)
  and its outstanding bytes, and nothing else. Its outstanding bytes are the
  lengths of its live allocations, a pinned one included whether or not
  anything still names it (`Pin`, below), plus the length of every allocation
  from it donated to the kernel (§2.8), which never comes back, so a pool from
  which anything was donated, or holding a quarantined allocation, never
  frees. When its last handle has gone and the
  last allocation from it has come home, its slot frees, its free
  list's nodes go back to their slab (`SlabKind.FreeRanges`), and its bytes go
  nowhere: a pool minted at boot has no pool above it. A pool whose handles
  are gone while allocations from it are out stays until the last one comes
  home.
- **Ceilings.** The kernel mints a pool only at boot, into root, whose
  ceilings are unrestricted, and a `MINT_OP` sibling and a pool received by a
  give or in a message are not capped (§2.7). So a process's `Pool` ceiling
  caps no handle any op mints; it is kept because ceilings are kept per kind
  (`HandleKind.Pool`, 15), it is read and narrowed as every kind's is, and a
  sub-pool's mint will be capped by it (below).

**`Memory`: four ops, `Map`, `Extend`, `Pin` and `Unpin`; rights
`MemoryRight.Map`, `.MapWrite`, `.MapExecute`, `.Extend` and `.Physical`**
beside the universal `Transfer` and `Mint`. A `Memory` is an allocation: it is
mapped, used as a process's image or destination (§8, §12), given, sent in a
message, minted and donated, and it is never cut. It comes from a pool's
`allocate`, or from a row of the region table typed as an allocation (§12).

- **It records its pool and goes back whole.** An allocation's range returns
  to the pool it was allocated from, all of it at once, when no handle and no
  grant row names it and it is not pinned (the refcount invariant, below);
  nothing returns part of one. An allocation minted at boot came from no pool,
  and when it frees its bytes go nowhere; its granularity is the profile's
  grain, and it is contiguous by construction, a row of the region table.
- **The rights, bit by bit.** `MemoryRight.Transfer` (bit 0) and `.Mint`
  (bit 1) are the universal pair; `.Map` (bit 9) gates `map`,
  `.MapWrite` (bit 13) gates a writable `map`, and `.MapExecute` (bit 10)
  gates an executable `map` (below). `.Extend` (bit 11)
  is the authority to grow the allocation in place over its pool's next bytes,
  and only a `Front` allocation carries it (above). `.Physical` (bit 12) is
  spent by `Pin` and `Unpin` and by nothing else. Bit 8 is not assigned.
  `memory_rights()`, the set a boot allocation is minted with, is every bit
  but `Extend`: a boot allocation came from no pool. It holds `Physical`
  because attenuation is monotonic and a bit not minted at boot could never
  appear later; leaving it out of a process that did not ask for it is the
  launcher's, by the launch convention (§12). An allocation from a pool
  carries what its pool handle handed down (above).
- **`map(process, access, room)` installs a protection row and answers with a
  `Mapping`.** It spends `MemoryRight.Map` on the allocation and
  `ProcessRight.Map` on the target, because possession of bytes must not
  imply authority over an address space. `aspace` is a process: §5b says the
  domain is the process on every profile, so the argument names the process
  rather than an object that would be a second name for it. A process may be
  given access without possession: a launcher that keeps an allocation and
  installs the child's row itself leaves the child holding no `Memory` handle
  at all (`tests/share-double-map`), while a driver child given an `IoMemory`
  installs its own row. Two installation directions, no mode flag. The row
  covers exactly the allocation: an allocation whose base or length is off
  the grain is refused, not rounded, so no row grants a byte outside its
  object. Only a boot allocation can be off the grain (a pool serves whole
  grains). Its answers, in the order they are decided: a handle without
  `MemoryRight.Map` is the `AccessDenied` fault; a target word that names no
  Process is `BadHandle`, and a target handle without `ProcessRight.Map`
  `AccessDenied`; an access word with a bit outside `MapAccess`, one asking
  for nothing, for write without read or for write with execute is `BadArg`;
  write asked through a handle without `MapWrite` is `AccessDenied`, and
  execute asked through a handle without `MapExecute` likewise; and
  a `room` off the grain is `BadArg`, the caller's own word. Then the
  statuses, the first of them about the region, which a caller may have been
  handed and could not check (a server maps its client's Memory, and a client
  must not be able to end it with one): an allocation that is empty, runs off
  the end of the address space, has its base or its length off the grain, or
  lies in memory the board cannot hand a process (flash, §5.6) is
  `NoResource` with nothing installed or charged (a destination of those
  shapes is `BadImage` to `ProcessCreate`, §2.7). Then a `Gone` target
  answers `Revoked` (§2.10), a target at its `Mapping` quota `QuotaExceeded`
  (§2.9), and a target whose address space has no room for the range and its
  `room`, or one of whose rows the range meets (below), `NoResource`, as a
  full Mapping slab does; the caller's handle budget and table answer last,
  as at every mint.
- **`room` is address space kept free above the row on a translating target,
  for the row to grow into; it is recorded as zero on an identity target.**
  The row records it, and placement treats a row's range and its room as
  claimed, so no later `map` into the target is placed in it, and a `Grow`
  within it cannot meet another row (`Mapping`, below). A `Grow` spends it as
  the row's top rises. On an identity target a row's next addresses are its
  allocation's next bytes, so there is nothing to keep, and a room of any
  length is no refusal there. The typed `Process.map(memory:access:room:)`
  takes it as a defaulted parameter, zero.
- **Access is a property of the mapping.** An allocation carries no R/W/X
  triple, and mapping one allocation read-only in one place and read-write in
  another is expressible and allowed, wherever the overlap rule below allows
  two rows over the same bytes. An access word asking for write without read
  is refused.
- **A mapping does not overlap a row its target already holds.** A `map`
  whose placed range meets any row of the target's grant answers `NoResource`
  and installs nothing, whatever the row: a segment the loader recorded,
  copied or used in place, the stack grant, a row an earlier `map`
  installed, a device row or the stats region's row. "Meets" compares user
  addresses: the range the new row would occupy in the target against the
  range each existing row occupies there. Every row holds at least one byte
  (a segment of no bytes records none, §5.6), and every row has both ends on
  the grain (a mapped allocation's base and length must be on it, a device
  window and the stats region's row are whole grains, and so are the
  loader's rows, §5.6), so two rows that meet share at least a grain.
  With the loader's own rule that no two rows of one image meet (§5.6), a
  process's rows never overlap on any profile, and which row grants an
  address never depends on which was installed first. (On the PMP boards the
  lowest-numbered matching region decides an access, so an overlap would
  have the first row's permissions and not the union, and an access running
  out of the overlap into the second row's own bytes would fault.) Per
  profile:
  - On the identity profiles a row's user address is its memory's own, so a
    second `map` of an allocation into a process that already maps it, a
    `map` of a child's destination into that child (its copied segments and
    its stack lie there), a `map` of a child's image into a child that runs
    segments of it in place, and a second `map` of one device window, or of
    two overlapping carves of one, into one process are each refused. The
    same bytes seen twice takes two processes.
  - On arm64 a RAM mapping is placed by the kernel at a fresh address, above
    the image region and clear of every RAM row the target holds (§5.5), so
    it meets none. A second view of the same bytes in one process is
    possible there, at a second address, and §2.2's execute test, which
    compares the bytes rows grant rather than their addresses, governs it. A
    device window is mapped at its own address on every profile, so a
    second `map` of one window into one process meets the first there too.

  It is a status and not a fault because the caller cannot always know what
  the target holds: the launcher that keeps a child's destination could not
  have known where the child's image lies, another holder may already have
  mapped the same memory into the target, and a call that is correct where a
  mapping takes an address of its own (arm64) is not a reason to end the
  caller on the profiles where it does not. `NoResource` because it is what
  `map` already answers when the target's address space has no room for the
  range.
- **Writable is a right.** `MemoryOp.Map` refuses `MapAccess.Write` unless the
  Memory handle carries **`MemoryRight.MapWrite`**, the same `AccessDenied`
  fault. A handle with `Map` alone maps read-only, so a holder of bytes it
  must not change (a file server's kept image, sent to every client that asks
  for it) is given a sibling minted without `MapWrite`: the receiver can map
  it and read it, and no sequence of ops gives it the bit back (§3).
  `memory_rights()`, `pool_rights()` and `front_allocation_rights()` carry it,
  so every handle that maps writable today still does.
- **Executable is a right.** `MemoryOp.Map` refuses `MapAccess.Execute`
  unless the Memory handle carries **`MemoryRight.MapExecute`** — the same
  refusal (`AccessDenied`, a fault) every unspent right answers. It is
  capability flow, not identity: "only root maps executable" holds because
  root never grants the bit, not because the kernel asks who is calling, and
  `memory_rights()` and `pool_rights()` therefore mint it at boot, of
  necessity — §3's attenuation is monotonic, so a bit not minted at boot could
  never appear later, and the narrowing is a holder's `MINT_OP` keep mask (a
  launcher writes "this child may map its RAM and may never map it
  executable" with `Memory.mint(rights:)` before an allocation travels, or
  with `Pool.mint(rights:)` before a pool does). An allocation carries the
  bits of the pool handle it came through, so a pool sibling minted without
  `MapExecute` allocates memory that cannot map executable either.
- **No row is both writable and executable.** `Write | Execute` in one access
  word is a caller-checkable `BadArg` fault, beside the write-without-read
  refusal. What it removes is only the single row a process could write and
  then fetch from: a writable view and an executable view of one allocation
  are still expressible, as two rows, wherever the overlap rule above allows
  two rows over the same bytes. Where both are in one process the writable
  view is no buffer (§2.2). So a launcher that maps a child's destination
  into that child for execute, which takes an address of its own on arm64,
  leaves the child no buffer anywhere in that region and no legal stack top
  in it for a new thread: a `ThreadCreate` with its stack top anywhere in the
  child's own stack is `BadEntry` (§2.7).
  Storing to bytes a process executes is a launcher's power, by capability
  flow and not by a check. The two views need a handle on the allocation,
  and the executable one needs `MapExecute` besides; a process holds neither
  for its own image unless its launcher gave it one. So `map` does not look
  for a writable view of bytes its target executes: a launcher that makes
  one, or gives the child the handle to make one, has chosen to, as it
  chose the image; a process given neither cannot store to its own code.
  In the process that executes the bytes, the kernel never stores through
  such a view itself (§2.2).
- **The boundary is the dynamic map.** Neither rule governs a process image's
  own executable segments: those arrive through `process_create`'s loader as
  `SegFlag` bits read out of the image, validated by `imgformat.has_sane_perms`
  (which refuses write-without-read and X-on-device and deliberately not W|X
  — an image's segments are kept apart by its linker script), under
  `SystemRight.ProcessCreate` authority that a driver child does not hold.
- **It is per handle, not per allocation.** A second handle that still
  carries the bit can map the same bytes executable. An allocation-level
  immutable flag would be a second mechanism doing overlapping work.
- **`extend(len)` grows an allocation in place.** It spends
  `MemoryRight.Extend` (bit 11, carried by a pool for its allocations) and
  takes the `len` bytes after the allocation from the front of its pool's
  frontier, answering `NoMemory` when they are not there. It makes no
  object and charges no quota; rows that grant the allocation keep their
  bounds. Only a `Front` allocation carries the right, and a boot
  allocation never does. Its answers, in order: a handle without `Extend` is
  the `AccessDenied` fault; a `len` of zero or off the allocation's
  granularity is `BadArg`; a pinned allocation is the `BadState` fault, a
  refusal no handle reaches, since an allocation that carries `Extend` never
  carries `Physical` and has no sibling to pin it through; bytes after the
  allocation that are not the front of the frontier (another `Front`
  allocation, or the back side, took them) or a frontier shorter than `len`
  is `NoMemory`. Then the `len` bytes are cleared, as an allocation's are,
  the allocation's length grows, the frontier's front
  moves up, and the pool's outstanding bytes grow by `len`, so the whole grown
  range goes home together. An allocation made contiguous grows in place or
  answers `NoMemory`, now and in any future kernel.
- **`pin()` answers the allocation's physical range and pins it.**
  `MemoryOp.Pin` (op 2) spends `MemoryRight.Physical`. It takes the address
  and capacity of a record in the caller's memory and writes two words there,
  the allocation's physical `base` and its `len`, machine words, as
  `available` answers through a record; `sosabi` publishes the record's size
  (`MEMORY_PIN_RECORD_WORDS`). It is the only op that reads an allocation's
  address, and it adds the allocation's one hardware reference: a pinned
  allocation does not return to its pool, whatever names it, until it is
  unpinned. A driver pins each allocation before any address in it reaches
  its device, and unpins it only after a reset of the device it has seen
  complete. Its answers, in order: a handle without `Physical` is the
  `AccessDenied` fault; a capacity below the record is `BadArg`; a
  destination the copy-out door refuses is its fault (`BadAlign`,
  `BadBuffer`); an allocation already pinned is the `BadState` fault, since
  there is one pin per allocation; an allocation not made contiguous (one
  allocated without `AllocateFlag.Contiguous`; a boot allocation is contiguous
  by construction), or in memory the board cannot give a process (a boot
  allocation in flash an image is used from in place, which `map` refuses
  too), is the `NoResource` status, with nothing pinned or written. Then the
  record is written and the pin taken.
- **`unpin()` drops the pin.** `MemoryOp.Unpin` (op 3) spends `Physical` too,
  and takes no argument. The pin is the allocation's, not a handle's: any
  handle carrying the right unpins it, whoever pinned. Its answers: a handle
  without `Physical` is the `AccessDenied` fault, and an allocation not
  pinned the `BadState` fault. Unpinned, an allocation goes home at the
  release of its last handle or row, as any other does.
- **Pinned, an allocation is still an allocation.** It may be mapped,
  unmapped, given, sent and minted, and the pin goes with it. It may not be
  extended (above) or donated (§2.8). Pin twice and unpin with no pin are
  faults rather than statuses, as an `Unmap` of an unmapped row is: the
  right is held only by a process whose launcher granted it, and a driver
  gives its clients siblings without it, so the pin's state is the caller's
  own to know.

**`IoMemory`: ops `Carve` and `Map`, rights `IoMemoryRight.Carve` and `.Map`**
beside the universal pair.

- It is pinned (never freed — MMIO is not reclaimable), carved
  non-exclusively — `carve(offset, len)` leaves the parent whole where a
  pool's `allocate` consumes, which is "a fixed region may be handed out many
  times" — and it has no contents.
- The machine's grain is checked at the carve against a per-profile
  HAL predicate (Profile A needs a naturally aligned power of two — one
  protection entry; Profile B needs whole pages), because a window that could
  never be installed anywhere is a capability that lies about itself.
- `IoMemoryOp.Map` takes no access argument at all, so execute-on-device is
  refused vocabulary and there is no `IoMemoryRight.MapExecute`; the
  executable gate does not apply to the kind, by construction.
- A carved window is minted with the rights of the handle the carve went
  through, not the kind's default set (§3): a window cut from a handle that
  dropped `Map` or `Transfer` cannot be mapped or given either.
- `iomemory_rights()` mints `Transfer`, so a launcher can `give` a driver
  child its device window (`give(iomemory:)`), and the child maps it into
  itself (§9). The kernel's `boot_kind_of` has its `IoMemory` arm for the
  same flow.

**`Mapping`: one installed protection row.** The object records which
process's domain carries the row and which row it is. A grant row carries both
halves — a user VA range and the physical base it translates to — so
"recording the virtual placement" is literal on tier 1, and the two halves are
asserted equal on the tiers that do not translate (§5.5): one mechanism with
one degree of freedom unspent on the MPU tier, not two mechanisms.

- **Four ops.** `Unmap` (on `MappingRight.Unmap`) and `Base` (on
  `MappingRight.Base`) — the address the kernel chose, asked for rather than
  assumed, which is the portable spelling every program should use
  (`tests/map-placed`). `Base` is a separate bit from `Unmap` because locating
  a row and revoking one are different authorities, so a launcher may hand a
  child a Mapping it can find and not take away (the ordinary shape — the
  child needs the address to use the memory) or one it can revoke and not
  locate. The answer is a user address on every tier, and on a tier that does
  not translate it is also the physical one.
  `Len` (also on `MappingRight.Base`) answers how many bytes the row grants
  from its base: the row's top less its base, read from the grant record, a
  whole number of grains on every row. Locating a row is knowing where it
  begins and where it ends, so it spends the right `Base` spends. It answers
  the row and not the allocation, because the row is what an access is held
  to: a `Grow` raises it, and an `extend` no `Grow` has followed does not. A
  row covers its whole allocation when it is made, so this is how a process
  given memory checks its length before it touches a byte: a shared ring
  shorter than its layout is a peer's bad value, refused by the receiver's
  protocol, never a fault of the receiver. It answers for every row a Mapping
  names, a device window's and the stats region's included. Its answers are
  `Base`'s, in `Base`'s order: a handle without `Base` is the `AccessDenied`
  fault, a Mapping its holder unmapped the `BadState` fault, and one whose
  target died `Revoked`.
  `Grow` (on `MappingRight.Grow`, bit 10) raises the row's top over its
  allocation's next bytes, which the allocation must already hold
  (`NoMemory` otherwise), and on a translating target into its room or other
  free addresses (`NoResource` otherwise). The row stays one row: the quota
  and the allocation's row count do not change. Its answers, in order: a
  handle without `Grow` is the `AccessDenied` fault; a Mapping its holder
  unmapped is `BadState`, as for `Unmap`; a `len` of zero or off the grain is
  `BadArg`; a Mapping whose target died is `Revoked`; a row that grants no
  allocation, a device window or the stats region, is `BadArg`; a new top
  past the allocation's end is `NoMemory`, a status because the holder of a
  Mapping need not hold the `Memory` and cannot read the allocation's bounds
  (`Len` answers the row's); and next
  addresses that meet another row or leave the grant window are
  `NoResource`, as `map` answers (only where the target translates: on an
  identity target they are the allocation's own bytes). Then the top rises by
  `len`, the room shrinks by as much, and the domain is reloaded when it is
  the installed one. Per tier: on the PMP boards the row's TOR pair's top
  moves, one numbered region whatever its size; on arm64 the allocation's
  next pages are mapped at the next virtual addresses, so the row stays one
  affine row; on a Flat board the record's top moves and no protection entry
  is spent. `mapping_rights()` mints `Unmap`, `Mint`, `Base` and `Grow`.
- **A mapping's address is the kernel's answer and is treated as data.** `map`
  takes no VA hint on any tier; `Mapping.base()` asks. On tier 1 `map` chooses
  the address, so two processes sharing one allocation hold two different
  numbers for the same bytes and `tests/map-placed` asserts both, and an
  address an unmap freed may be handed to a later mapping of other memory. On
  tiers 2 and 3 an allocation is shared at its own address and
  `share-double-map` reads one constant on both sides.
- **Releasing the handle is not an unmap.** Release destroys a table entry and
  never the object's state (§3), so "dropped without unmap = permanent,
  safe-but-leaked" falls out of existing doctrine rather than being a new rule.
  There is no unmapping `Deinit`: it would make the row's lifetime the
  wrapper's, and a launcher that maps a page into a child holds the Mapping in
  a local and drops it right after it hands the child its memory, so a
  scope-exit unmap would revoke the page before the child ever ran.
- **A Mapping owns its row; the row is not a counted reference back.** So a
  mapped-but-unreferenced Mapping — every handle released, the grant still
  installed — reaches zero, frees its slot and leaves the row: the
  safe-but-leaked stance as a line of kernel. The row is then unremovable until
  the target process's teardown, which is what "leaked" means and is the bound
  on it (`tests/mapping-slot-free` writes and reads through such a row). The
  mirror case is a husk of the other kind — unmapped but still referenced —
  whose `Unmap` is a `BadState` fault. The row being leaked does not leak the
  bytes past it: the allocation survives its own last handle because the row
  still counts against it, and the range returns when the row goes (below).
- **The live-domain rule.** Any edit to a grant record reloads immediately
  when that domain is the installed one, because `run_thread` skips equal
  domains and an unmap that waited for the next reschedule would be a
  revocation that did not revoke.
- Unmapping twice is `BadState`.
- **It is bound to its target.** A Mapping charges the target process's quota,
  not the caller's (§2.9), and the target is its owner in §2.10's sense: when
  the target dies its row goes with the whole domain and the Mapping is
  invalid, so `Unmap`, `Base`, `Len` and `Grow` answer `Revoked`. A Mapping its
  holder unmapped is not that state: it is the `BadState` above.
- **It is not givable** — `mapping_rights()` withholds `Transfer` — because a
  Mapping names a row in one specific domain.

**The refcount invariant, as built.** An allocation's own slab slot carries two
counts: `MemorySlot.refs` (handle entries naming it, and references held by a
staged pipe message) and `MemorySlot.maps` (installed grant rows naming it). A
row is counted on the allocation whose bytes it grants: a child's copied
segments and its stack on its destination, its segments used in place on its
image, and a mapping's row on the allocation mapped. Root's own rows, device
rows and the stats region's row are counted on nothing, because no allocation
owns those bytes.

- Reaching zero on `refs` frees the slot synchronously, inside the release
  that drops the last reference (§3) — no deferred reclamation, no cleanup
  queue.
- The range returns to its pool at the second zero, which is the invariant
  above executing as written: an allocation whose handles are all released
  but whose grant row is still installed stays out of the pool until that row
  dies. `maps` counts installed grant rows rather than `Mapping` objects,
  because a Mapping's slot and its row have different lifetimes (the husk
  above), and a row cannot die unwitnessed — `record_grant` makes one, and
  `remove_grant` and `clear_domain` are the only two things that take one
  away. The row leaves the record and the hardware before its count drops, so
  a range is never handed out again while a domain still grants it.
- A pin (`MemorySlot.pinned`) is a third hold: a pinned allocation goes back
  at neither zero, and an unpinned one at the later of the two, as before. A
  pinned allocation nothing names stays charged to its creator while its
  creator lives, so the `Memory` quota bounds how many a process can strand. A
  teardown does not unpin, so a pinned allocation whose last handle and last
  row a dying process takes with it stays as it is, a live slot nothing names,
  charged to nobody once its creator's death has disowned it, its range
  outstanding in its pool: quarantined, never handed out again. The pool's
  `Available` answer counts it in `pinned` and `quarantined`, and its pinner's
  `Stats` column counts it in `pinned` (§2.7).
- A pool has a count of its own besides `refs`: its outstanding bytes
  (`out_bytes`), what it has allocated and not had back, donations to the
  kernel included (above). It frees only when both are zero, so the pool
  every allocation records is always a live one.
- **A teardown releases memory in §2.10's order.** The dying process's handles
  go first, so an allocation it alone named and no row grants goes back to
  its pool there, crediting whichever ledger it is charged to. What survives
  and is still charged to the dying process is disowned. Then its domain is
  cleared, which drops its rows' counts, so an allocation whose last namer
  was a row of the dying domain (a child's destination whose launcher has
  released its handle, say) goes back to its pool then, crediting its
  creator, or nobody if its creator was the dying process. A pool goes when
  its last handle has gone and its last allocation has come home, whichever
  is later, which may be inside the same teardown.
- Where a returned range goes (the pool's free list, coalescing, first fit),
  how bytes are accounted, and why `IoMemory` is exempt are §5.9.

**Device grants.** A driver obtains its device window as an `IoMemory`
capability — from its boot set, or given by a launcher — and maps it into
itself; or a launcher that keeps the window maps it into the driver
(`Process.map(iomemory:)` on the child's handle, §12). Children cannot declare
windows in their images (`allow_device: false`). The image-declared device grant
(`SegFlag.Device` and the boot loader's `allow_device: true` door) still exists
but is dormant: no image in this tree uses it, and its emitter is sawlang-side
(`blade/src/sosimg.saw`), so deleting the flag is a toolchain-pin event (§11).

**A DMA-capable device's driver is inside the TCB.** On the isolated tiers, a
`map` bounds what a driver's CPU may reach. It bounds nothing a bus master may
reach — so a driver that can program a DMA engine can make that engine write any
physical address on the machine, and the window it was granted is a fence around
the driver, never around the device. Until an IOMMU exists, such a driver is a
TCB member and is trusted like one; isolating it is not something a rights mask
can do. The architecture is a userspace IOMMU driver that owns the IOMMU as an
ordinary device (a window and a line, granted by root) and to which a DMA driver
sends Memory handles over IPC, creator-pays charging composing unchanged. It has
two prerequisites. The first, process-death notifications (§8), is built, so the
IOMMU driver can stop a dead process's device operations and release its memory
deliberately rather than by teardown. The second is not: **critical processes**
— a process root marks at launch whose exit for any reason faults the system,
checked at the top of teardown ahead of any release, because the halt must
preempt the free or the window it exists to close reopens inside it.

What a DMA driver can be held to without an IOMMU is the memory it gives its
device. It takes each address it gives the device from `Pin`, the one op that
answers an allocation's physical bounds, which answers for an allocation made
contiguous and for a boot allocation, one range by construction. `Pin` spends
`Physical`, which root holds from boot and any other process only when its
launcher grants it (§2.7's opt-in right). The driver pins each allocation
before any address in it reaches the device, and unpins it only once a reset of
the device has read as complete, so the device has stopped using it; until
then the allocation returns to no pool, however its holders end.
`svc-virtio-net` on the QEMU `virt` boards is the suite's DMA driver, and a TCB
member. Every byte its device is given lies in an allocation it pinned first,
which returns to no pool until the driver unpins it after a confirmed reset, so
a driver that dies with its device live leaves those bytes quarantined, never
handed out again.

**The direction: sub-pools and revoke (reserved, not built).** The model is a
hierarchy of pools, and what is built is its first level. This paragraph says
where it goes and specifies nothing.

- **A sub-pool.** A pool will be splittable into a smaller pool
  (`Pool.split(len)`, `PoolOp.Split` on `PoolRight.Split`), so that a memory
  manager can hand a process, or another manager, a byte budget of its own. A
  sub-pool is an outstanding range of its parent, as an allocation is, and it
  returns to its parent whole: the range it was lent, whatever its own free list
  holds, once its last handle has gone and nothing it lent is out. While it is
  out its range is outstanding in its parent, so its parent's `available` counts
  none of it, free in the sub-pool or not. A fixed limit on the depth of pools
  bounds how far one release can climb.
- **A revoke.** A holder of a pool will be able to take back what was
  allocated from it (`PoolOp.Revoke` on `PoolRight.Revoke`), which is how a
  manager reclaims memory from clients it does not trust to let go. It will
  walk what the built model already records: every allocation names its pool,
  and every grant row names its allocation.
- **Coarser granularities, and a slice.** `allocate` and `available` take a
  granularity so that one coarser than the grain can be accepted later (a power
  of two, accepted once its bit is set in a pool's `granularities` word, which
  `available` answers). arm64's translation blocks of 2 MiB and 1 GiB are units
  above the protection grain, and so are the pages of 64 KiB in which the
  ESP32-S3's MMU maps flash and external memory. An allocation of such a
  granularity would be eligible to be mapped with those larger units where the
  hardware has them; it is not a promise that `map` uses them, and nothing about
  `map`, the overlap rule or the buffer rule depends on it. A view of part of an
  allocation (a slice), if one is added, will be held to the allocation's
  granularity: its offset and its length multiples of it.
- **What is reserved now.** `PoolOp` numbers 2 (`Split`) and 3 (`Revoke`)
  and `PoolRight` bits 17 (`Split`) and 18 (`Revoke`) belong to nothing else.
  No handle carries those rights, and none needs to: a right is minted when
  its op exists, and no handle survives a boot.

Both must be designed knowing that a pool can hold a range that never returns:
an allocation donated to the kernel stays among its pool's outstanding bytes
for good (§2.8), so a sub-pool with a donation in it can never return whole,
and no revoke can take a donation back. Until both exist, memory comes back to
a pool only from holders that let go or die (§11).

### 2.6 Clock and Timer

**Clock.** A granted time source: time is a capability, not an ambient
facility. Obtained through `SystemOp.ClockGet` on `SystemRight.ClockGet`; ops
`Now`/`TimerCreate`; rights `ClockRight.Read`/`.TimerCreate`.

- **A hardware-backed clock is one kernel-eternal object per `ClockType`**,
  existing from boot and owned by nobody: the machine has one monotonic
  counter, and a per-process object naming it would be a copy of a fact with a
  lifetime attached. So there is one slot per domain (the slot is the domain's
  ordinal), no allocation and no slab `NoResource`, and process teardown frees
  no clock — a dead process's clock handle is unbound like any other, and the
  object it named is not the process's to reclaim.
- **`ClockGet` is a getter that mints a handle onto a well-known object, and
  it mints on every ask.** Two asks are two capability instances naming the
  one Clock, each independently owned and independently released, which is
  what §4's owning wrapper is an owner of. It amplifies nothing (§3), and it
  makes the op fallible on repetition — a full handle table is `NoResource` —
  which is why it is subject to the handle quota (§2.9). The label is
  `clock_get(type:)`.
- `ClockType` declares `Monotonic` only (`Boot`/`Realtime` are future values
  of a raw-backed enum, undeclared because an unproducible case is dead
  surface), and `Now` dispatches on the clock's domain, so a second domain
  fails to compile until somebody says what its reading is. `Now` answers
  through a copy-out record, because a nanosecond count is 64 bits and one
  profile's registers are not.
- **The capability is enforced in hardware too.** Each core, as it boots,
  turns off every way user mode has to read a counter itself: on arm64 it
  writes `CNTKCTL_EL1` (no EL0 access to either counter or timer),
  `PMUSERENR_EL0` (no EL0 access to the performance monitors) and `MDSCR_EL1`
  (`TDCC` set: no EL0 access to the debug communications channel); on riscv32
  it writes `mcounteren`, and `scounteren` where there is a supervisor mode,
  to zero (no `cycle`, `time` or `instret` from U-mode). A process that
  executes such a read is ended as a fault, named `illegal-instruction`. The
  reset values of these registers are not promised by the architectures, so
  nothing relies on them. This is a promise of the isolated tiers only: the
  Xtensa boards run the Flat tier (§5b.1), which claims no protection from a
  process, and there `CCOUNT` is readable from a process.
- **The point of the capability:** strip the right from a child and hand it a
  virtual clock over IPC instead, with no code change on either side. A
  virtual clock is a different animal — separately created and stateful
  (offset, rate, owner) — so it gets its own creation op and its own lifetime
  rather than a row in this table. Not implemented: virtual clocks.

**Timer.** A deadline object bound to the Clock that created it, and directly
waitable: it is how a wait on a Waiter ends on time, once or on an interval,
beside whatever else the Waiter watches. A thread's own deadline on a park is
its wait word instead (below, §7). Ops `Arm`/`Disarm`; rights `TimerRight.Arm`
(gating both) and `.Wait`.

- `arm(after_ns, interval_ns)` arrives through the copy-in record (§2.2),
  because two 64-bit times exceed the argument registers on a 32-bit profile.
  `interval_ns == 0` is a one-shot, which disarms itself when it fires.
- **The re-arm is drift-free** (next = previous deadline + interval, the
  timerfd model), and missed expiries coalesce into a saturating fire count
  delivered as `WaitPayload.Timer(fires:)`. The count is computed by division
  rather than by a loop, so an interval far below what the machine can serve
  costs one divide; what keeps it from livelocking is a floor on how soon the
  hardware is ever programmed, which leaves the logical schedule untouched. The
  floor is a fixed lead counted from the clock reading at which the kernel
  programs the hardware afresh, and the hardware is programmed afresh only when
  its interrupt has been serviced or when what it waits on no longer serves:
  programming it again never delays what it is already waiting on. An instant
  the hardware waits on is kept while it is no later than the earliest deadline
  owed with the floor applied, and either no earlier than that deadline or with
  that deadline already due; a sooner deadline moves it earlier, and it moves
  later only when nothing owed is at or before it. So a thread that arms a
  Timer, or waits on one, more often than once a lead cannot hold off the tick
  or another Timer's fire. No minimum interval is imposed and nothing is
  refused.
- **A Timer is ready once its expiry has passed, as of its interrupt or of a
  wait or an attach that looked.** A wait (`Waiter.Wait`, and the wait leg of
  `ReplyWait`) reads the clock once and brings every Timer attached to its
  Waiter up to that reading before it asks what is ready: a Timer whose
  deadline has passed counts every period passed as of the wait, by the same
  division the interrupt uses, and a one-shot counts one and disarms. So the
  count a wait reports for a Timer it finds ready is as of the wait and does
  not lag the Timer's interrupt, and a Timer already expired is ready at the
  wait without waiting for its interrupt to be taken. An attach looks the same
  way at the Timer it attaches, before the level-triggered check that can hand
  a thread already parked on the Waiter its record (§2.2), so the count in
  that record is as of the attach. A thread already parked is also given a
  Timer that another thread's wait finds due, as of that wait, and one whose
  interrupt is taken, as of the interrupt's own reading. A Timer that was
  waiting its turn (§2.2) when a parked thread is given it carries the count of
  the last of these to look; what has passed since is counted at the next. A
  period is counted once, whichever saw it first: the look moves the deadline
  past the reading (or disarms the one-shot), and the hardware is programmed
  again for what is still owed, so it is not left waiting on a deadline a look
  has counted while nothing else is due. The kernel runs with interrupts masked,
  so the look and the interrupt never interleave, and the look is one slot's
  arithmetic per Timer and one pass over the schedule when it counts a fire,
  with no preemption point. Nothing else about waits changes: only a Timer is
  looked at against the clock.
- **There is no ack**: unlike §9's Interrupt there is no mask to release, so
  the wait that reports the fires is what consumes them.
- Arming an armed timer replaces its schedule and clears the count, including
  one a wait brought up to date and had not yet delivered; disarming clears it
  the same way, and disarming an unarmed one is a no-op, deliberately opposite
  to §9's ack-with-no-fire — a one-shot disarms itself, so cancelling a
  timeout that just expired is an ordinary race rather than a caller error.
- **`Arm` and `Disarm` answer the fire count they clear.** Each first brings
  the Timer up to the clock as a wait's look does (a one-shot whose deadline
  has passed with its interrupt not yet serviced counts one, and a periodic
  Timer every period passed), then clears the schedule and the count, and
  answers the count it cleared in the value word. So every fire has one owner
  under the kernel lock: the wait that delivered it, or the `Arm` or `Disarm`
  that cleared it, never both and never neither.

**One hardware timer, three customers.** Both machines have a single
comparator per core, and core 0's carries all three customers: core 0's
scheduler tick (§7), every armed Timer and every parked thread's deadline
(below), whichever core armed or parked them. Any core programs it, under the
kernel lock, and its fire is core 0's; a wake it makes for a thread on
another core reaches that core as any cross-core wake does (§7). Every other
core's comparator carries that core's tick and nothing else
(`hal.tick_set_deadline_ns`). The
per-arch seam is absolute (`timer_now_ns()` + `timer_set_deadline_ns(at)`) — a
periodic seam can express exactly one customer — and the tick's period lives
in the arch-free kernel, where scheduler policy belongs. The kernel keeps every
deadline it owes in nanoseconds and programs the earliest; a fire means
"something may be due", and one reading of the clock answers for every
customer with the tick asked first. The tick is inviolate by construction: a
Timer's or a parked thread's deadline can only ever move the hardware earlier,
never later. The two
re-arm rules are opposite, deliberately: the tick re-arms from now (a late tick
is one tick, never a burst of catch-up), a Timer from its own deadline — a
timeslice has no history to be faithful to and an interval does.

**Deadlines are on the Monotonic clock.** A thread's wait word (§7) holds an
instant in the Monotonic domain: nanoseconds of the machine counter
`timer_now_ns()` reads, the reading `ClockOp.Now` answers and the time every
Timer is armed in. A parked thread's deadline is the comparator's third customer
(above). The kernel keeps it beside the Timers' and the tick's and programs the
earliest of them by the rules above, the floor included, so a deadline, like a
Timer, can only move the hardware earlier. Each fire expires every parked thread
whose deadline is at or before its reading, answering it `TimedOut`, beside the
Timers it expires.

**A deadline is the Clock's capability too.** A thread that could park until
an instant it chose and see whether the park ended `TimedOut` could read the
clock by bisection. So a thread registers its wait word with a Monotonic
Clock handle carrying `ClockRight.Read`, or with none (§7), and only a thread
registered with a Clock may write a finite deadline. One registered with none
may write only `0` and `UInt64.max`, which name no instant, and a finite
deadline from it is the `AccessDenied` fault at the park. The right is
checked once, at the registration, so a bounded park still costs one trap.

### 2.7 Process

The Process object: an AddressSpace, a handle table and threads while it
lives, and a status word once it has died. Its lifecycle is §8 and its boot set
is §12.

**A process is a record and a body**, two entries in two tables, because what a
dead process has to keep is small and what a live one needs is not.

- **The record** holds what must outlive the process: its state and §8 status
  word (`exit_kind`, `exit_code`), its pid (below), the
  quota ledger (§2.9: its used counts are cleared at the teardown, its limits
  and peaks survive it), `refs` and the attachment (§2's counted-kinds table),
  and the final trap counters (`Stats`, below). It is where per-process
  identity lives. A Process handle names the record, an attachment on one
  names it, and so does every object charged to the process (its `process`
  field, or a Mapping's `target`, §2.9), so a handle to a `Gone` process stays
  valid and reads the status word.
- **The body** holds what only a live process needs: the handle table's first
  `MAX_HANDLES` entries and its links to the handle blocks it holds (§3), the
  boot set, the protection domain and its grant rows, the recorded entry and
  stack, and the thread bookkeeping. A live record names its body. The body is
  freed at the teardown (§2.10), which clears that link and frees the handle
  blocks with it, so a `Gone` process holds a record and no body.

- **`ProcessCreate`'s answers, in the order they are decided**, after §5.7's
  dispatch order (a System word that names nothing is the `BadHandle` fault,
  and a handle without `SystemRight.ProcessCreate` is `AccessDenied`):
  1. An image, a destination or a ceiling source word that names nothing, or
     names a kind other than the one asked for, is the `BadHandle` fault.
  2. An image handle without `MemoryRight.Map` and a destination handle
     without `MemoryRight.MapWrite` are the `AccessDenied` fault, the image
     first. The create reads the one and writes the other, so it asks what a
     holder of the handle may do. Executing the image's segments in place
     stays the create's own authority and asks no `MapExecute` (§2.5).
  3. A ceiling source that is `Gone` answers `Revoked`, with nothing created.
  4. A refused region or image answers `BadImage`, nothing written (§5.6).
  5. A full record or body table answers `NoResource`, and a caller at its
     handle budget answers `QuotaExceeded` (§2.9).

  The destination's state is not asked. A holder of `MapWrite` on it can map
  it and write every byte of it, so a create through the handle writes
  nothing its caller could not already write, whether the bytes are mapped
  elsewhere, pinned or named by other handles; overlap across separate
  creates is likewise not policed.

`ProcessCreate` takes one record and one body, and either table full answers
`NoResource`, a status with no quota asked first (§2.9); a create that finds one
and not the other takes neither. A destination whose rows the profile cannot
grant at the addresses the child would see them at is `BadImage` before either
is taken, as every refused destination is (§5.6): on arm64, one that reaches
past the page-granular window a process's RAM rows lie in (§5b.1). Root gets a
record and a body at boot as a child does at its create, the first of each
table, so "process 0" names both (§8, §12). Those numbers are the kernel's
indexes and not names: a process
sees one only as the index of its own stats row, which is keyed by its body
(below), and root's pid is 1 (below). An op that needs a
body answers through a `Gone` process's handle exactly as §2.10 rules for it,
since the body is gone: the creation ops and a `map` naming it answer
`Revoked`, `Start` and `Give` are `BadState` faults (below), and the self-only
ops are `NotSelf` faults.

**Every process has a pid**, a 64-bit number the kernel assigns when it takes
the process's record: root's at boot, a child's at `ProcessCreate`. Pids come
from one kernel counter that only increases, so they increase in creation order
and no pid is assigned twice for as long as the machine runs, whatever becomes
of the process or its record.

- **Root's pid is 1, and zero is never a pid**, so zero can stand for "no
  process": a stats row's pid reads zero exactly when no process has ever
  occupied its body (below). A create that is refused takes no record and
  assigns no pid.
- **It is a counter and not a slot.** A record is reused once nothing names it,
  and a record index paired with a generation would wrap as §3's handle
  generations do, so a server's pid-keyed table could confuse a new process
  with an old one. Sixty-four bits do not wrap within any uptime the create
  path can reach, and the kernel stops the machine rather than assign a pid a
  second time.
- **The pid lives in the record**, so a `Gone` process keeps it for as long as
  its record lives, and `Stats` reads it through any Process handle carrying
  `ProcessRight.Stats`, live or `Gone` (below).
- **A pid identifies and grants nothing.** Knowing one is no authority: every
  handle still comes from a held handle (§3). The one op that answers the
  process a given pid names is `SystemOp.ProcessByPid`, behind
  `SystemRight.ProcessObserve` on a System handle, and it answers nothing a
  walk of the processes with the same right would not (§2.8). Neither answers
  a process before its start (§2.8).
- **Where pids appear:** in every pipe message, as its sender (§2.1), in the
  stats record and the stats region's rows (below), and as the cursor of a
  process walk (§2.8). A server keys its clients by the pid
  each message carries, and matches a Process handle it got by another route,
  a sender handle (§2.1) or a launcher's, against that table by reading the
  handle's pid.

**Ops**, each on its own `ProcessRight`: the creation ops `ThreadCreate`,
`EventCreate`, `WaiterCreate` and `PipeCreate`, then `ThreadSelf`, `Exit`,
`GetStatus` (on `Stats`), `Death` (§8), `Start`, `BootHandleNext` (on
`BootHandles`), `Give`, `Kill` (§8), `Stats`, `RestrictRights` and `Ceiling` (on
`Stats`; both below), and `Suspend` and `Resume` (on `Kill`, §8). `QuotaSet` sets, and `QuotaGet` and `QuotaPeak` (on
`Stats`) read, the named process's quota rows (below). `BandMap` sets its band
map and `Cores` its cores (§7). `ProcessRight.Map` is the target-side right
`MemoryOp.Map` and `IoMemoryOp.Map` spend (§2.5). Creating a process is not an
op on this object: `ProcessCreate` is on System, because a process is a
machine-wide resource (§12), and binding an interrupt line is on System for the
same reason (§2.8).

**Which process an op acts on is part of its contract**, and the ops fall into
three groups:

- **The creation ops act on behalf of the process the handle names**, through
  any Process handle carrying the op's right. That process owns the new object
  and is charged for it: a thread created through a child's handle runs in the
  child and counts against the child's thread quota. The new handle — two, for
  `PipeCreate` — is placed in the caller's table, charged to the caller's
  `Handle` row as every mint is (§2.9), and the caller gives it on if the
  other process needs it: every kind these ops create is givable (§3). A
  caller error (a bad entry or stack, `BadEntry`; a bad mode, `BadArg`) faults
  the caller, so no creation op ends the named process. Through a `Gone`
  process's handle these ops answer `Revoked` (§2.10), after the rights and
  argument checks. `ThreadCreate` answers it before the entry and stack are
  checked, because that check reads the named process's address space and a
  `Gone` process has no body. A thread's entry must lie in a row of its
  grant that permits execute, which an in-place code segment outside the
  region is (§5.6). Its stack top must be one a stack can grow down from:
  the word below it lies in one non-device row of the process's grant that
  permits write, and no row that permits execute grants any of its bytes:
  §2.2's row tests for a destination, whichever kind of row it is, with no
  alignment asked. So a thread can run on memory `map` installed, and a
  stack unmapped under its thread ends the process by §8's fault rule at the
  thread's next access to it, on the isolated tiers. A
  thread created in a `Created` child is inert: `ThreadOp.Start` on it is a
  `BadState` fault until the child has been started, and the launcher starts it
  after `ProcessOp.Start`.
- **`Exit`, `ThreadSelf` and `BootHandleNext` are self-only**: through a
  handle naming another process the kernel faults the caller (`NotSelf`).
  `Exit` ends the calling process, `ThreadSelf` names the caller's running
  thread, and `BootHandleNext` drains the caller's own boot set. A `Gone`
  process's handle never names the live caller, so through one these are the
  same `NotSelf` fault. The right on the handle used is checked first, so a
  handle without it is `AccessDenied`.
- **`Start`, `Give`, `GetStatus`, `Death`, `Stats` and `Kill` act on the
  named process**, which is what supervision is; `Kill` naming the caller's own
  process or a `Created` one faults the caller (§8). `Start`
  and `Give` require a `Created` child, and naming one that is not, a `Gone`
  one included, is a `BadState` fault rather than `Revoked` (§2.10): a `Gone`
  child was always started, and the launcher that started it knows. No thread
  of a `Created` child can run (below), so none can end it; the loss of its
  last name does (below).

**The default set.** One Process default set serves the three minters of a
process's own or its creator's handle (root's, `ProcessSelf`'s and
`ProcessCreate`'s, which adds `Wait`; the sender handle, and the process
walk and the lookup by pid, mint the observe set, below), named for its ops
throughout: `ThreadCreate`, `ThreadSelf`, `Exit`, `EventCreate`,
`WaiterCreate`, `Start`, `BootHandles`, `Give`, `Map`,
`PipeCreate`, `Stats`, `RestrictRights`, `QuotaSet` (both below), `BandMap`
(below), `Kill` and `Death` (§8), plus the universal `Transfer | Mint`.
`ProcessRight.Wait`, which attaches the process to a Waiter (§2.2), is in no
set but the creator's: the handle `ProcessCreate` answers carries the default
set and `Wait`, and root's own handle and the one `ProcessSelf` mints carry
the default set alone. A launcher keeps
the child's handle — it is what supervises with — and the child derives its
own authority from the masked System handle it was given (§12), so supervision
and self-management are not alternatives.
`Process.mint(rights:)` makes each bit attenuable at the typed tier: a
supervisor may be handed a sibling that learns whether its child is alive and
may not watch it work.

**The observe set** is `ProcessRight.Stats`: enough to
learn that a process ended (`GetStatus`, gated by `Stats`), what it cost,
what its pid is, what its
rights ceilings are (`ProcessOp.Ceiling` is gated by `Stats`, below) and what
its quota rows are (`ProcessOp.QuotaGet`, below), and nothing that acts on
it or moves the handle on; it never carries `ProcessRight.Kill` (§8). The
kernel mints it for a Process handle that comes from no creation, no
`ProcessSelf` and no give: the
sender handle (§2.1), capped like every mint by the Process ceiling of the
table it lands in, which is the caller's (below). The process walk and the
lookup by pid on `SystemRight.ProcessObserve` (§2.8) mint it too, on the same
terms.

**Rights ceilings.** Every process carries one rights ceiling per object kind,
and **every handle the kernel mints into its table is capped by the ceiling for
the handle's kind**, with two exceptions. A capped handle's rights are the
rights the op would otherwise mint (a kind's default set, or what the op
derives), the ceiling and any keep mask the op takes, intersected. The rule is
stated by result: whatever a mint produces that the process does not already
hold is bounded by its ceiling. That covers:

- the getters (`ProcessSelf`, `ThreadSelf`, `ClockGet`);
- the creation ops, through any Process handle (the ceiling is the table the
  handle lands in, so a cross-process create is capped by the caller's);
- `SystemOp.ProcessCreate`'s handle on the new process, and
  `SystemOp.InterruptBind`;
- the ops that mint a new object from a held one: `Pool.Allocate`, capped by
  the `Memory` ceiling, the kind of what it mints, `IoMemory.Carve` and
  `Memory.Map`'s Mapping;
- the handles a pipe mints for the protocol: the claim `Post` returns and the
  obligation `Take` delivers;
- the sender handle `PipeRequestOp.Sender` mints (§2.1), by the Process
  ceiling, so the observe set it carries is the most it can carry;
- the handles `SystemOp.ProcessNext` and `SystemOp.ProcessByPid` mint (§2.8),
  by the Process ceiling, on the sender handle's terms;
- every later op that mints.

The two exceptions:

- **A handle the process receives** (a give, a message's carried handles, a
  boot record) arrives with the rights its sender chose. The sender narrowed
  it, so capping it again would only make a give lie about what it gave.
- **A sibling `MINT_OP` derives** from a handle the process holds is a subset
  of that handle already.

A ceiling therefore bounds what a process can obtain from the kernel, not what
it can be given.

**The opt-in right.** A launcher that follows §12's convention leaves
`MemoryRight.Physical` and `PoolRight.Physical` out of a child's ceilings and
records unless the child's declaration asks for them and its image grants them,
so a process that did not both ask and be granted can neither pin an allocation
nor obtain a handle that could. Root's own ceilings stay unrestricted.

**A ceiling may leave no rights.** If the intersection is empty, the op still
succeeds and the handle carries no rights. It names its object and nothing more.
A ceiling caps what a mint carries; it is not the authority to mint. That
authority is the op's own right on the handle used (`ProcessRight.EventCreate`
and the rest, §2.7's default set), and a launcher withdraws it by narrowing the
child's Process ceiling, which caps the Process handle the child derives through
`ProcessSelf`.

- **Narrowing.** `ProcessOp.RestrictRights(kind, mask)` sets the named
  process's ceiling for `kind` to the old ceiling intersected with `mask`. It
  is gated by `ProcessRight.RestrictRights` on the handle used.
  - It only narrows, so it is valid at any time, before or after `Start`. It
    changes future mints and never an existing handle.
  - A launcher applies it through its child's handle. A process may apply it to
    itself through its own, the privilege-drop shape `process_self`'s keep mask
    has for the Process kind alone.
  - Through a `Gone` process's handle it answers `Revoked` (§2.10).
  - A kind the op does not know is a `BadArg` fault.
- **Reading.** `ProcessOp.Ceiling(kind)` answers the named process's ceiling for
  `kind` as a rights word. It is gated by `ProcessRight.Stats` on the handle
  used: a ceiling is a fact about the process as a trap counter is, so the one
  observation right answers both. A process reads its own through its own
  handle and a supervisor reads its child's through the child's. Through a
  `Gone` process's handle it answers `Revoked`, and a kind the op does not know
  is a `BadArg` fault.
- **Inheritance.** A new process's ceilings are its creator's, intersected with
  those of an optional **ceiling source**: a Process handle passed to
  `ProcessCreate` (§2.8). The intersection means naming a source can only
  restrict, so any handle naming the source process serves, whatever its rights.
  A spawn service that creates a child on a client's behalf may name the client,
  and the child is then held to the client's ceilings as well as the service's;
  or it may name none and narrow the child's ceilings itself (`RestrictRights`).
  A client that hands its own Process handle to such a service should hand it a
  `MINT_OP` sibling narrowed to no rights: the handle serves as a ceiling source
  with none, and a full-rights one would also give the service `RestrictRights`,
  `Map`, `Give` and the rest over the client. A source naming a `Gone` process
  answers `Revoked`, with nothing created. Root's ceilings are unrestricted.
- **Where it lives.** The ceilings are part of the body, because only a live
  process mints. A `Gone` process has none to read, which is why a `Gone`
  source and a `RestrictRights` through a `Gone` handle answer `Revoked`.
- **No relation is recorded.** The kernel keeps no parent or child (§5.3):
  inheritance happens once, at the create, and a spawn service that wants a
  process tree records one itself, keyed by pid.

**Quota rows.** A launcher may set a child's quota rows (§2.9) after the
create and before the start, through its handle on the child. A process never
sets its own, and nobody sets a row once its process has started.

- **Setting.** `ProcessOp.QuotaSet(kind, limit)` sets the named process's
  limit for one `QuotaKind` and leaves what it has used as it is. It is gated
  by `ProcessRight.QuotaSet` on the handle used, which the default set
  carries, and it acts on the named process, which must be `Created`.
- **A row is a cap on one process, not a budget.** Nothing is taken from the
  caller's row and nothing comes back to it when the child dies, so a
  launcher may give every child it makes a row as large as its own. What
  bounds them together is the slab, which answers `NoResource` past its
  capacity (§2.9's policy first).
- **The bound.** A limit is a number below the unlimited sentinel
  (`QUOTA_UNLIMITED`, the largest value a row holds), which only root's rows
  carry (§2.9). For every kind but `Mapping`, a limit is at most the caller's
  own limit for that kind, and a `Handle` limit is at most the longest handle
  table, `MAX_HANDLES` + `MAX_TABLE_BLOCKS` × `HANDLE_BLOCK` (§3). A
  `Mapping` limit is not bounded by the caller's row, because a mapping row
  prices the target's own domain (§2.9's creator-pays exception); it is
  bounded by the child's free grant rows, the board's grant-row budget less
  the rows the child's image spent (§5b.1), which is the clamp its create
  already applied to its default. A limit is never below what the child
  already holds of its kind: what a launcher gave it or created or mapped
  through its handle before the start is charged to it (§2.9).
- **A `Handle` limit above `MAX_HANDLES` lengthens the table.** The set
  attaches to the child, before it sets the row, as many handle blocks as
  the limit needs beyond the body's `MAX_HANDLES` entries, from the
  `HandleBlocks` slab (§2.8), so a child's table is never shorter than its
  row. The blocks stay until the child's teardown, whatever its row is set
  to afterwards. Nobody's row is charged for them.
- **Its answers, in the order they are decided.** A word that names nothing
  is the `BadHandle` fault and a handle without `ProcessRight.QuotaSet` is
  `AccessDenied`, on §5.7's dispatch order. Then the kind: a number that is
  not a `QuotaKind` is the `BadArg` fault, whatever the process's state, as
  for `RestrictRights`. Then the process: one that is not `Created`, a
  running or `Gone` one included, is the `BadState` fault, as for `Start` and
  `Give`. Then the limit: the sentinel or any larger number, a limit above
  the caller's own for a kind other than `Mapping`, and a limit below what
  the child holds of its kind are each the `BadArg` fault: the caller chose
  the number and can read what bounds it. Then the machine's answer: a
  `Mapping` limit above the child's free grant rows, a `Handle` limit above
  the longest table, and a `Handle` limit needing more handle blocks than
  the slab has free each answer `NoResource`, and set and attach nothing.
  They are statuses because the caller could not have known the bound: how
  many rows an image spends is a fact of an image its launcher need not parse
  (§12), and no op reports the size of a board's handle table or the blocks the
  machine has free. Otherwise the row is set and the call answers `Ok`.
- **Reading.** `ProcessOp.QuotaGet(kind)` answers the named process's limit
  and use for one `QuotaKind` as one value word, the limit in bits 0 to 15
  and the use in bits 16 to 31. It is gated by `ProcessRight.Stats` on the
  handle used, as `Ceiling` is, so a process reads its own rows through its
  own handle and a launcher reads its child's, before the start and after.
  A row with no policy cap reads the sentinel as its limit. A kind that is
  not a `QuotaKind` is the `BadArg` fault, and through a `Gone` process's
  handle it answers `Revoked`, because the teardown clears the used counts
  (§2.9).
- **Peaks.** `ProcessOp.QuotaPeak(kind)` answers the named process's high
  water mark for one `QuotaKind` (§2.9) in `QuotaGet`'s word, with the peak
  in the use's place: the limit in bits 0 to 15 and the peak in bits 16 to 31.
  It is gated by `ProcessRight.Stats` on the handle used, so it is on the
  observe set with the other reads. A kind that is not a `QuotaKind` is the
  `BadArg` fault. Unlike `QuotaGet` it answers through a `Gone` process's
  handle, with the peaks and the limits the process had: the teardown keeps
  both, and the supervisor that set a child's rows reads what the child used
  after it ended. Its use is not there to read (the teardown spent it), so a
  reader of a `Gone` process takes it as zero. The typed call
  `Process.quota_peaks()` reads every kind and answers each row's limit, use
  and peak, the use as zero where `QuotaGet` answers `Revoked`. It is a
  separate op and not a column of `Stats`, whose record is five doublewords of
  trap counters and the pid; a quota row is read by kind, as `QuotaGet` and
  `Ceiling` are.

**`BandMap`.** `BandMap(map)` sets the band map of a `Created` process (§7),
on `ProcessRight.BandMap`, which the default set carries.

**`Cores`.** `Cores(mask, main)` sets the cores a `Created` process's threads
may run on, bit `n` of `mask` for core `n`, and the core its main thread runs
on (§7), on `ProcessRight.BandMap`: both ops place the process. Its answers,
in the order they are decided: a handle without the right is `AccessDenied`;
a process that is not `Created` is the `BadState` fault; an empty mask, a bit
for a core the board does not have, or a `main` outside the mask is the
`BadArg` fault, and sets nothing. The last call before the start wins. A
process started with no call runs on the core of the thread that makes its
`Start`, alone, and its main thread runs there.

**`Give` — the courier op.** `give(handle, tag:)` on the child's handle, gated
by `ProcessRight.Give` there plus the universal `Transfer` right on the handle
being given, moves a handle into a fresh slot of the child's table and returns
only its status: the child-side word is meaningless to the giver, which can
call no op through it. What crosses instead is the tag — the giver's own word,
handed back unread at the child's drain.

- It takes a keep mask: a third argument word, intersected with the entry's
  rights, `ALL_RIGHTS` spelling "the rights the giver held". It is `MINT_OP`'s
  mask reached through the courier: fail-closed (a bit the source lacks is
  ignored, never an error), structurally non-amplifying (the result is an
  intersection), and it leaves the move a move — no default set is consulted,
  and the caller's entry unbinds exactly as a release does, so the giver's word
  goes stale.
- Its faults and statuses are listed in full at §3 ("Which failures fault and
  which answer a status", beside the transfer-funnel contract). A caller error
  ends the caller — among them a child that has already been started (`BadState`
  — the boot set freezes at start, which is the launch flow's whole soundness
  argument) and a tag the child's set already carries (`DuplicateKey` — the tag
  is the identity, and one naming two handles would make the boot lookup
  ambiguous). A resource refusal is a status, and the give has not happened:
  the typed tier hands the object back in the error payload (§3).
- `Start` takes a `boot_tag`: the kernel resolves the tag to the child-side
  word, puts it in the child's first argument register and consumes the record
  it named (the register is the delivery, so a child can never be handed one
  word twice). The child's entry is `_start(boot_handle)`, and the launch flow
  never shows a launcher a child-relative word. Nor do the creation ops, which
  place their handles in the caller's table (above).
- `BootHandleNext` drains the caller's own per-process set, and only the
  caller's (above) — the kernel writes root's at boot and a launcher writes a
  child's with `give`, through one op with one exhaustion rule (§12).

**A Process handle is a waitable**, a member of §2.2's list. Readiness is
`state == Gone`; the payload is the §8 status word (`WaitTag.Process`,
`WaitPayload.Process(status:)`); the right it spends is `ProcessRight.Wait`,
which only the handle `ProcessCreate` answers carries (§2.7), so the creator
alone attaches a process and no process or observer can attach one ahead of
it. It is a terminal level — a delivery does not consume it — so a
waiter attaching after the death still wakes, a second wait answers the same
word, and supervision has no lost-edge race. The attachment is a counted
reference like every other waitable's, which keeps a dead child's record
readable for exactly as long as somebody is watching it. There is no
notification to anyone but a parked or attaching waiter: the Waiter is the
delivery system.

**The record of a dead process is reclaimed.** A `Gone` record holds its §8
status word and its final trap counters, and the only ways to read them are a
Process handle (`GetStatus`, `Stats`) and an attachment on one (a wait —
including an attachment that owns a reference to the object after
`Waiter.give(process:)`), so "no handle entry or attachment names this record"
is "no possible reader", exactly. A record is reclaimed when it is `Gone` and
its `refs` is zero, whoever drops the last reference. Any drop can be the last:
among them a release, a detach, a delivery that consumes the attachment, the
release of a staged message carrying a Process handle, and the teardown of a
process that held one, which drops its handles and its attachments.

A record is never reclaimed, and so never reused, before its own teardown has
ended, because that teardown still writes it: the notify that wakes its watchers
comes first and can consume the last attachment, and the counters are copied and
the ledger cleared after it. A record whose count reaches zero during its own
teardown is reclaimed when the teardown ends. `refs` is maintained at the same
sites as every other kind's count, so a `Gone` process is ordinary rather than
special. Two rules make the reuse safe, and a record carries no generation of
its own. The count covers the names that hold a reference, so none of them can
name a reclaimed record, and a released word fails its entry's generation (§3).
The teardown's disown (§2.10) covers the fields that hold none, so no object
that outlives a process still names its record, and a refund at a survivor's
later free is owed to nobody rather than to the record's next occupant. One name
of a record is neither: a message's sender (§2.1), which a
staged message keeps as a record index and a pid together. It is read only
through a test that the record is live and still holds that pid, which a
reclaimed record fails and a reused one fails too, since no pid is assigned
twice; so it needs no reference and no disown.

**A `Created` process that nothing names is torn down.** A child that was
created and never started has no thread to end it, so the loss of its last
name does. When its `refs` reaches zero (no Process handle, attachment or
staged message names it), the kernel runs the §2.10 teardown for it as if it
had exited, before the trap that dropped the reference returns to anyone: its
boot set is released, every object it owns is invalidated or freed as §2.10
rules, its body is freed, and its record is reclaimed at once, because no reader
of its status word can exist. A thread made through its handle is invalidated,
so a handle held on it answers `Revoked`; an Interrupt it was given is
destroyed, so its line is bindable again. The status word it is written is
`Exited` with code zero, which nothing can read. The teardown is not the
caller's own: the caller's thread keeps running, and nothing of the caller's is
ended or rescheduled. The reference can be dropped inside another process's
teardown (a launcher that dies holding the only handle to a child it never
started); the child's teardown then runs after the launcher's has ended, never
inside it.

**The body is reclaimed at the teardown**, whatever names the record: nothing
reads a dead process's handle table, boot set or domain, so none of them waits
on a reference. `clear_domain` invalidates `LAST_PROT_PROCESS` as the body goes,
so a later process landing in it cannot compare equal to a domain that is no
longer installed. The handle blocks go back to their slab with the body, each
keeping its entries' generations as a reused body does. A walk of one table is
bounded by the longest table, `MAX_HANDLES` + `MAX_TABLE_BLOCKS` ×
`HANDLE_BLOCK` (§3), and where the kernel walks every handle table, the walk is
over the body table's extent chain and is bounded by `process_slots_usable()` ×
the longest table.

**`Stats` — exact trap introspection, and the pid.** `ProcessOp.Stats` on
`ProcessRight.Stats` answers through a five-doubleword copy-out record:
`syscalls`, `interrupts` and `faults`, split by the cause class the trap entry
decides on, then `pid`, the named process's pid (below), then `pinned`.

- **`pinned` is a level, not a count:** the bytes still pinned by the `Pin`s
  this process made. `Pin` raises it by the allocation's length, and `Unpin`
  lowers it by the same, through whichever handle unpins, while the pinner
  still occupies its body. At the pinner's death the column is copied into its
  record with the others, so a supervisor reading a dead driver's `Stats` sees
  what it left pinned; an `Unpin` after the death lowers the pool's words (§2.5)
  and no column. Unlike the counts it is exact, and a test may assert it.

- **The quota peaks are not a column of this record.** `Stats` is the trap
  counters, the pid and `pinned`, five doublewords; the most a process held of
  each quota kind is read by kind through `ProcessOp.QuotaPeak`, on the same
  `ProcessRight.Stats` and through a `Gone` handle as `Stats` is (§2.7's quota
  rows, §2.9). The kernel also prints them on the console when a process ends
  (§2.10).

- **The pid rides the stats record** because reading it needs a doubleword
  copy-out on a 32-bit profile anyway, which this record already is, and
  because it is the same kind of fact: something an observer learns about a
  process without acting on it, which is what `ProcessRight.Stats` gates (the
  ceiling read, above, spends it on the same reasoning). So every handle
  carrying the observe set reads it, and a handle without `Stats` learns no
  pid. It reads the record, so it answers through a `Gone` process's handle as
  the counters do.
- The split is what makes the numbers usable: a single total would mix a
  quantity the program determines with one the machine determines, so nothing
  could be asserted about it. Separated, `syscalls` is exact for a given
  program path (one per syscall instruction, whatever the op, whatever the
  answer, and one for a call that parks for a millisecond), `interrupts` moves
  with the host, and `faults` is exact where a test provokes one.
- **A bad syscall counts as a syscall**: an unknown handle, an unknown op or a
  missing right ends the process (§5.7's faults ruling) but arrived through the
  syscall instruction, and keying on the outcome would make the assertable
  column unpredictable.
- **Attribution is to the process current at trap entry**, decided before any
  dispatch, so a syscall that switches processes is charged to the one that
  made it and an interrupt that preempts is charged to the one it interrupted.
  Traps taken through the boot door before any process exists are
  unattributed, and an interrupt taken while the kernel is idle or at a
  preemption point is not counted at all, because it is delivered through the
  poll rather than through `ktrap` and no process was current. (On the
  ESP32-S3 the vector that ends the idle sleep is taken, but it returns to
  the poll without entering `ktrap`; §9.)
- While the process lives, the columns are its body's row of the shared stats
  region (below), keyed by the body's index, and the row is zeroed and given the
  new process's pid at process create, on both doors, so a
  reused body never inherits its predecessor's traffic or name. They survive the
  death: the teardown copies them into the record as the body goes, and `Stats`
  through a `Gone` process's handle reads that copy, which is how a supervisor
  observes a fault column, since a faulting process is not around to ask about
  itself. Nothing is charged to a process once its teardown has begun, so the
  copy is final. A mapped stats-region reader can also see the dead process's
  row without any handle, until a create reuses the body and clears it. The
  reading includes the call that took it (the column is charged at trap entry,
  ahead of the op), so a delta between two readings carries the second reading's
  own trap.
- Per-process only: per-thread stats wait for a consumer that names one.

**The stats region.** `SystemOp.StatsRegionMap` on `SystemRight.StatsRegionMap`
installs a row, read-only on the isolated tiers, over the kernel's own counter
page in the caller's domain and answers a `Mapping` plus the caller's own row
index; the kernel writes each process's row at the same trap-entry sites that
maintain the columns above, so a reader's `top` costs no syscalls at all after
the map. `ProcessOp.Stats` is independent of it and is what a program uses for
another process's counters. Three things about the region:

- **No `Memory` handle is minted.** The caller is granted the access and
  nothing that owns it — a Memory onto kernel storage could be given, mapped
  elsewhere and donated. The row permits read only, so by §2.2's buffer
  rule it is a legal source and never a destination.
- **The build keeps the page, or not.** The build key `stats` has the levels
  `off` and `rows`. At `off` the kernel has no page, no counter and no store
  at a trap or a create, and `ProcessOp.Stats` and `SystemOp.StatsRegionMap`
  answer `NoResource`; the pinned bytes of a pool (§2.5) and every quota are
  kept without it. At `rows` the page has a row for each process body an
  image raises its limits to, or for each the board can hold when the image
  states no total of bodies; a body past them, which a donation at run time
  can reach, is counted in one spare row they share, which no process owns:
  `ProcessOp.Stats` answers `NoResource` for that process, alive and after its
  end (its record keeps that it had no row), and `StatsRegion.mine()` answers
  `NoResource` for its own row. A process's pid is no statistic and does not
  wait for the page: `ProcessOp.Death` answers a process that has not died with
  the `Running` word and its pid at every level, and `Process.pid()` reads it
  from that, with `ProcessRight.Death`, which the handle `ProcessSelf` mints
  carries unless a Process ceiling takes it away.
- **The page is self-describing, and versioned.** It begins with a header of
  256 bytes: `version` (3), `revision`, `header_bytes`, `accounting`, the rate
  of the counter the page's run and start columns are in (`counter_hz`, 0 where
  none is kept), `carry`, and a directory of up to six tables, each by `kind`
  (1 cores, 2 processes, 3 threads), `row_bytes`, `rows`, `live` and `offset`.
  A reader takes sizes and places from the directory, reads the fields it knows
  (those below the table's `row_bytes`) and ignores the rest. A row gets a field
  at its end, a table a new kind, the header a new field at its end, each with
  a larger `revision`; `version` changes only for a break, and a reader that
  finds another refuses it with the error `SosStatus.Version`, never a panic.
  A reader holds the directory to the length it mapped: a table whose rows end
  past it, that begins inside the header or off an 8-byte boundary, or whose
  rows are too short to hold the word a reader checks (`seq`) is refused with
  the same error, so a page that lies about itself cannot make a reader fault.
  `live` is an upper bound on the rows ever used, at most `rows`, and a build
  that does not follow it says `rows`. The tables of cores and of threads are
  in the directory with no rows until the build that keeps them. Every field is little-endian and aligned to its
  size, every table begins at an 8-byte boundary, and a 64-bit field is two
  words, the low first, on a 32-bit board. `rt/statspage` holds the layout, and
  the kernel and the `sos` reader take every offset from it.
- **A reader copies a row by a rule.** A process row's `seq` is odd while the
  row changes hands, and the header's `carry` is odd while a 64-bit counter's
  low word wraps on a 32-bit board. The writer, the kernel under its lock,
  adds one to the word, fences, stores the fields, fences, and adds one again;
  a trap's count is one store of the low word and touches neither word except
  once in 2^32 counts. A reader loads `carry` and `seq`, fences, copies the
  fields, fences, and loads both again: the copy is the row as it stood between
  two writes when both words are even and unchanged, and is otherwise tried
  again, a bounded number of times, after which `System.stats_region_map`'s
  `StatsRegion.row` answers `WouldBlock`. So a reader never pairs one owner's
  pid with another's counts, and never reads a counter that fell.
- **A process row's `threads` is the threads it has started and not ended.**
  It rises by one where a thread starts (a thread made and not started is not
  counted) and falls by one where a thread exits, each a single store of the
  kernel under its lock, on any core, and not under `seq`: like a counter it is
  taken as of some moment of the reader's copy. The row opens with 0 at the
  process's create, before any of its threads starts, and a process that has
  ended says 0 whatever its threads were doing, written with its `status` and
  `life`. A process body past the published rows has no count.
- **`rows` is a capacity, not a census.** There is a row for every body the
  build can hand out, not for every record. A row for an unoccupied body reads
  whatever its last occupant left until a create zeroes it; its `life` says
  whether the row was ever used and whether its process has ended.
- **A row says whether its process lives, and what it maps.** All but `mapped`
  are written under the row's `seq`, and so is the zero that `mapped` opens
  with, so a copy of a row has one owner's fields. `life` is 0 for a body no
  process has occupied, 1 from the create until the death and 2 after it.
  `status` is the status word of §8 (kind in the high bits, code in the low), 0
  while the process lives, written with `life` at every way a process ends and
  before its grants are taken away. `started` is the reading of the counter at
  the create, in the rate the header gives (`counter_hz`; the monotonic clock's
  nanoseconds until a build keeps a raw counter, which changes the rate and the
  unit together). `mapped` is the bytes of every grant row the process holds, a
  shared region counted for each process that maps it: its image's segments and
  stack, each mapping, each device window and the stats page's own row. It
  rises and falls at the three places a process's grant rows change and the
  teardown holds it to the sum of the rows it takes away, stopping the machine
  on a difference; an ended row keeps the level it ended with. `label` is 16
  bytes, zero-padded, that the process's launcher gave it before it started
  (`ProcessOp.Label`, §8) and is the empty label otherwise; the create clears
  it.
- **A row names its process by pid.** A process row is 96 bytes (`row_bytes`
  in the directory); its first five fields are the `Stats` record's, and its
  fourth is the pid of the process occupying the body, written by the create
  that zeroes the row and left in place at the death, and zero for a
  body no process has occupied. The op answers the caller's own row index; a
  general `top` finds any other process's row by matching the pid that
  process's handle reads through `Stats`. A row whose process has died keeps
  its pid until a create reuses the body, so a matching pid says whose counters
  a row holds and not that the process is alive. A create changes the row hands
  under its `seq`, so a copy that is taken pairs a pid with the counters of the
  same owner.

**Capacity.** Two tables, two floors, and a create needs room in both.

- **Bodies.** `MAX_PROCESSES` is the compiled number of bodies, the same on
  every board — the floor of the bound, not the whole of it. An image raises
  the number a machine boots with by linking an area for `SlabKind.Processes`
  (§2.8, §12). A deployment donates memory to back
  more (`SlabKind.Processes`, through `SystemOp.SlabDonate`, §2.8), and the
  running bound is `process_slots_usable()` =
  `min(processes().capacity(), hal.PROT_DOMAIN_SLOTS)`. The second term exists
  because a per-process translation-table set comes out of a static HAL pool
  (donation does not reach HAL-internal storage), so a translating tier has a
  lower ceiling than its slab does, and a create past it answers `NoResource` —
  a status, not a fault, because the caller could not have known a number the
  kernel does not publish. `kcore.limits`'
  `static_assert(MAX_PROCESSES <= hal.PROT_DOMAIN_SLOTS)` binds the floor at
  compile time.
- **Records.** `MAX_PROCESS_RECORDS` is the compiled number of records, defined
  as `PROCESS_RECORDS_PER_BODY` × `MAX_PROCESSES`, with
  `PROCESS_RECORDS_PER_BODY` greater than one and chosen generously. A body is
  spent again as soon as its process dies, and each death leaves a record
  behind for as long as a handle or attachment holds it. Every live process
  holds a record too, so the floor keeps `PROCESS_RECORDS_PER_BODY` − 1 dead,
  still-held processes per body answerable before a create is refused. It is a
  floor and not a guarantee: every handle entry and attachment in the machine
  could name a different dead process, and a table sized to that would outweigh
  the bodies. A supervisor that keeps its dead children's handles is what fills
  it, and releasing them is the remedy. The record table is its own donatable
  slab, `SlabKind.ProcessRecords`, because demand for records follows how long
  holders keep dead processes, not how many run, and on a tier whose
  protection-domain pool caps bodies, records still grow.

Per-process state is never a parallel `MAX_PROCESSES ×` array: the handle table,
the boot-handle queue and the grant record are fields of the body (the handle
blocks that lengthen the first two are slots of a slab of their own, which the
body links, §3), and the quota
ledger, the status word, the pid and the final trap counters
are fields of the record (`kcore.pslot`), because a table beside a slab would be
left behind by a donation. `MAX_ATTACHMENTS` derives from the waitable slabs an
attachment can name, pipes aside, and a Process attachment names a record:
`MAX_EVENTS + MAX_INTERRUPTS + MAX_TIMERS + MAX_PROCESS_RECORDS`. The
protection-row budget is per domain, so a process adds nothing to another's
(root's own grant record stays at `IMAGE_GRANT_ROWS` whatever it wires up,
because a launcher hands out capabilities and maps nothing).

### 2.8 System

The kernel singleton: the object behind system-scoped primitives, so that every
syscall is an object op (§5.7). Root receives its handle at boot; a child
receives a masked sibling of its launcher's when the launcher gives one and
names its tag at `start`, and a child started with no tag receives none in its
first argument register (§12). Each op names a machine-wide fact or resource,
which is why it lives here: System is the object that stands for the machine as
a whole.

| op | right | what it does |
|---|---|---|
| `DebugPrint` | `SystemRight.Debug` | places a byte on the console (§9a); `Claimed` while a process holds the console claim (below) |
| `Shutdown(status)` | `SystemRight.Shutdown` | stops the machine (QEMU: `sifive_test` on Profile A, PSCI `SYSTEM_OFF` on Profile B, with the status on the console's last line) |
| `ProcessSelf` | `SystemRight.ProcessSelf` | mints the caller's own Process handle, narrowed by a keep mask |
| `ClockGet` | `SystemRight.ClockGet` | mints a Clock handle (§2.6) |
| `ProcessCreate` | `SystemRight.ProcessCreate` | creates an inert process (§8, §12); the third argument is a Process handle naming a ceiling source the child's rights ceilings are intersected with, or `NO_HANDLE` for none (§2.7) |
| `InterruptBind(line)` | `SystemRight.InterruptBind` | binds an interrupt line to a new Interrupt (§9) |
| `SlabDonate` | `SystemRight.SlabDonate` | donates a `Pool` or a `Memory` to a kind's slab (below) |
| `TierGet` | `SystemRight.TierGet` | answers the protection tier (§5b.1) |
| `StatsRegionMap` | `SystemRight.StatsRegionMap` | maps the trap-counter page read-only, on the isolated tiers (§2.7) |
| `ProcessNext(address of cursor)` | `SystemRight.ProcessObserve` | reads the cursor from a doubleword in the caller's memory and answers the process with the smallest pid above it, as a Process handle carrying the observe set, and writes its pid back as the next cursor; `Drained` at the end (below) |
| `ProcessByPid(address of pid)` | `SystemRight.ProcessObserve` | reads a pid from a doubleword in the caller's memory and answers the process it names, as a Process handle carrying the observe set; `Revoked` for a pid the record table does not hold (below) |
| `ConsoleClaim` | `SystemRight.Console` | takes the console from the kernel for the calling process (below, §9a); `Claimed` while another process holds it |
| `ConsoleRelease` | none | gives the console back (below) |
| `RandomFill(address, len)` | `SystemRight.Random` | writes `len` random bytes, at most `RANDOM_FILL_MAX`, at `address`; `Unseeded` while the generator has no seed (below) |
| `EntropyAdd(address, len, credit)` | `SystemRight.EntropyAdd` | hashes `len` bytes, at most `ENTROPY_ADD_MAX`, into the generator's pool, credited `credit` bits (below) |

- **`exit` is not here**: process exit is `ProcessOp.Exit`, which ends the
  calling process, and faults a caller whose handle names another (§2.7).
- **Nor is a panic**: a process ends itself as a panic with `PANIC_OP`,
  which names no object (§8), so a process holding no System handle can
  still report one.
- **`process_self` is §3's derivation rule made real.** The boot register
  stays one handle wide, and a process obtains its Process object through the
  System handle rather than being handed it. Strip `SystemRight.ProcessSelf`
  and a child may print and tell the time and never derive authority over its
  own process: the other handles onto itself the kernel can mint it carry at
  most the observe set (§2.7), and they are the sender handle on a message it
  sent itself (§2.1) and, with `SystemRight.ProcessObserve`, the handle a walk
  or a lookup answers for its own pid (below). It takes a
  keep mask, intersected with the one Process default set (§2.7), so a
  process can narrow the Process handle it derives at the moment it derives it
  — a driver that has made its Waiter dropping the authority to make another,
  a plugin deriving a handle that cannot start children. The keep mask is the
  deriver's own: a process narrowing itself, the privilege-drop shape a
  capability system should have. The launcher's levers are its mask on the
  System handle it gives and the child's rights ceilings (§2.7), which cap
  what this op can mint whatever mask the child passes. It is fail-closed like
  every keep mask: a bit the default set lacks is ignored.
- **`root_system_rights()` includes `Transfer`**, so a launcher mints a masked
  sibling of its System handle (`MINT_OP`, §3) and gives that to a child. A
  child therefore bootstraps exactly as root does (§12): System in the first
  argument register, its own Process handle derived from it, its boot set
  drained from there. `Debug` in the mask is what lets a child print without
  owning a device; `Shutdown` left out is what stops it halting the machine
  through syscalls (a flat-tier process can write the finisher, §5b.1).
- **`SlabDonate`** consumes the donated capability and backs a named object
  kind's slab with it, permanently in v1. The build decides the capacity a
  machine boots with, and donation raises it at run time from there (the
  machine's limits, below).
  It takes a pool or an allocation, and the kernel never shares slab
  backing with user-reachable memory, so the handle
  must be the only reference to its object and nothing may reach its bytes:
  an allocation with no sibling reference and no grant row, or a pool with no
  sibling reference and nothing allocated from it outstanding (§2.5). Its
  answers, in order: a kind that is not a `SlabKind` is the `BadArg` fault; a
  word naming nothing, or naming neither a pool nor an allocation, is
  `BadHandle`; memory with bytes the board cannot give a process, such as
  flash, is `BadArg`; a sibling reference, an allocation's row, a pinned
  allocation (whose bytes a device may write) and a pool's outstanding
  allocation are each `BadState`. Then the machine's answers,
  each `NoResource` with nothing consumed: memory too small to hold one slot
  of the kind (an empty one included), and a slab with no room for another
  extent or at its ceiling. The bytes never come back: a donated pool's
  free-list nodes return to their slab, and a donated allocation's length stays
  among its pool's outstanding bytes for good, so that pool never frees.
- **`InterruptBind`** binds a line to a new Interrupt and places its one handle
  in the caller's table. A line is a machine-wide resource, which is why the op
  is here, and the bind has no Interrupt quota row (§2.9); its handle is
  charged to the caller's `Handle` row like any mint. What bounds Interrupt
  objects is the Interrupt slab (`MAX_INTERRUPTS`, a floor, since
  `SlabKind.Interrupts` is donatable), and a full slab answers `NoResource`.
  There is at most one live Interrupt per line, so the board's line count bounds
  the live ones; an invalid Interrupt an attachment still holds keeps its slot
  while its line is bound again (§2.10). A line the board does not have and the
  kernel's own timer line are `BadArg` faults, and a line already bound is a
  `LineBound` fault. Per-line authority is which bound handles go where: a
  privileged binder — a launcher holding the right — binds each line and gives
  the Interrupt to the driver that services it (§9), so a driver holds exactly
  the lines it was given and no authority to bind another. There is no per-line
  capability object. Its faults land on the caller.
- **`TierGet`** answers `Isolated` or `Flat` (§5b.1). It reads no state, spends
  no resource, takes no argument and cannot fail. Info queries of this kind
  belong on this object and are gated like any other op.

**The console claim.** A process that drives the console's device itself, a
console driver, claims the console with `ConsoleClaim`, and from then on the
kernel writes nothing to it but what a stop of the machine writes (§9a). The
claim is console-specific and interim: it names no device and no window, only
the claimant, and claiming devices in general belongs to a device object, a
separate design that is not built. Who can write the device's registers is
decided as before, by who is given its window.

- **What it is.** A fact about the console the kernel keeps: the claimant's
  record and its pid, so a reused record is never taken for the claimant.
  Neither op takes an argument, and each answers a status alone.
- **It belongs to the claimant process.** It ends at `ConsoleRelease` and at
  the claimant's teardown, whatever ended it, a kill included. A panic and
  every stop of the machine take the console back over it (§9a). Giving a
  System handle away neither moves nor strands it.
- **Their answers, in the order they are decided.** For `ConsoleClaim`: a word
  that names nothing is the `BadHandle` fault and a handle without
  `SystemRight.Console` is `AccessDenied`, on §5.7's dispatch order; a caller
  that already holds the claim is the `BadState` fault; a claim another process
  holds answers `Claimed`, a status because the caller could not have known.
  `ConsoleRelease` needs no right, because giving the console back is never
  authority: a word that names nothing is the `BadHandle` fault, and a caller
  that does not hold the claim is the `BadState` fault. So a claimant can
  always end its claim through whatever System handle it holds.
- **`Claimed` is one fact from two sides.** It answers a second claimant, and
  it answers every `DebugPrint` while the claim stands, the claimant's
  included: a driver prints its own lines through the device it drives, or
  through the debug print once it has released.
- **The right.** `root_system_rights()` carries `SystemRight.Console`: root is
  the launcher that decides which process writes the console. §12's
  convention mask leaves it out; a launcher gives it to its console's driver
  alone.

**The generator.** The kernel keeps one random generator, ChaCha20 with fast
key erasure over a BLAKE2s entropy pool, and `RandomFill` draws from it.

- **Their answers, in the order they are decided.** For `RandomFill`: a word
  that names nothing is the `BadHandle` fault and a handle without
  `SystemRight.Random` is `AccessDenied`; a `len` above `RANDOM_FILL_MAX` is
  the `BadArg` fault; when `len` is above 0, an `address` that is not
  word-aligned is the `BadAlign` fault and bytes outside the caller's writable
  memory the `BadBuffer` one. Only then does the generator answer: with no
  seed yet it answers `Unseeded`, a status because the caller could not have
  known, and writes nothing, and a fill of 0 bytes is answered the same way,
  so it asks whether a seed exists. Otherwise it answers `Ok` with `len` in
  the value register. For `EntropyAdd`: `BadHandle`, then `AccessDenied` for
  `SystemRight.EntropyAdd`; a `len` above `ENTROPY_ADD_MAX`, or a `credit`
  above eight bits a byte, is the `BadArg` fault; when `len` is above 0 the
  buffer is checked for reading (`BadAlign`, `BadBuffer`); then `Ok`. An add of
  0 bytes changes nothing.
- **The pool is seeded** once `SEED_BITS` (256) bits have been credited, by the
  board's source where the kernel reads one or by `EntropyAdd`; a board whose
  source is missing or fails runs unseeded and every fill answers `Unseeded`.
  Every fill also takes one sample of the board's source when there is one, so
  a retry brings the credit up on a live source.
- **What a fill promises.** Its bytes come from a generator whose pool was
  credited at least `SEED_BITS` bits, are not predictable by anyone who does
  not hold the kernel's state, and do not repeat across boots given a source
  that does not. They are backtracking-resistant on the isolated tiers: the
  key that made them is overwritten before they are copied out and every
  temporary that held key material is wiped. They are not promised
  prediction-resistant between reseeds, which come no sooner than a fixed
  interval apart.
- **On the Flat tier** a process can read and write any address, the
  generator's state included, so a fill's promises hold against remote
  parties only; the tier disclaims exactly this.
- **What `EntropyAdd` trusts.** The kernel takes the credit on the holder's
  word. Hashing cannot remove entropy already in the pool, but a holder that
  claims credit it does not have can seed an unseeded kernel on nothing, or let
  a reseed through on little. So `root_system_rights()` carries the right, no
  default gives it, and a launcher gives it only to a process it trusts as it
  trusts the board's source. `SystemRight.Random` is in the root set too and
  withholding it denies the kernel's generator.

**The machine's limits.** Every limit the kernel keeps is set or derived, and
raising a set number raises what is derived from it.

- **A board's numbers are set in its HAL:** its grant-row budget
  (`hal.GRANT_ROW_BUDGET`, §5b.1), the most segments an image may have
  (`hal.MAX_ROOT_SEGMENTS`) and its protection-domain pool
  (`hal.PROT_DOMAIN_SLOTS`, §2.7). Each is what the board's hardware allows
  where a hardware fact stands behind it, and the board's policy where none
  does. The grant record's length (`hal.MAX_GRANT_ROWS`) is the larger of
  the budget and every segment an image may have plus its stack, which the
  build asserts.
- **The handle table's length.** `MAX_HANDLES` is set in the HAL: the
  entries every body holds, at least five more than `MAX_MEMORIES` +
  `MAX_IOMEMORIES`, so root's table holds a region table filling those two
  floors beside its first handles (§12). A process's table is longer by the
  handle blocks it holds (§3), from the `HandleBlocks` slab, whose floor is
  zero: an image raises it with an area, and a donation adds to it.
  `HANDLE_BLOCK` is the kernel's, the same on every board; `MAX_TABLE_BLOCKS`
  is the board's (`hal.MAX_TABLE_BLOCKS`). The build asserts that the longest
  table, `MAX_HANDLES` + `MAX_TABLE_BLOCKS` × `HANDLE_BLOCK`, fits the handle
  word's index field.
- **The slab floors are the kernel's** (`kcore.limits`: `MAX_PROCESSES`,
  `MAX_THREADS` and the rest), compiled into every kernel and the same on
  every board. Each is extent 0 of its slab, what a kind holds before
  anything raises it. The floors keep their relations at compile time:
  `MAX_PROCESS_RECORDS` is `PROCESS_RECORDS_PER_BODY` × `MAX_PROCESSES`,
  `MAX_ATTACHMENTS` is the sum of the waitables an attachment can name
  (§2.7), the floor of bodies fits the domain pool, and each of the
  compiled quota defaults is below its slab (§2.9). `PIPE_INFLIGHT` is twice
  `MAX_THREADS` (§2.1), so the ring's property holds up to the threads floor;
  on a machine with more threads than that, a post into a full ring answers
  `WouldBlock` as any full ring does.
- **An image raises what a machine boots with.**
  Its region table may name, for each slab kind it raises, one area of the
  kernel's own memory that the build linked in, sized to the image's limits,
  and the kernel installs it as one more extent of that kind before the
  first process exists (§12). A kind's capacity at boot is its floor plus its
  area. The table also carries the quota defaults the image's children start
  with (§2.9). A board's description gives the capacities and defaults an
  image built for it gets, number by number, wherever the image's own
  description states none: the image builder takes the board's numbers, lays
  the image's over them, and writes the result into the image, so to the
  kernel they are the image's. (The test harness's images are described by
  their cases instead: a case that states no limits carries none, so it boots
  at the kernel's floors and compiled defaults; a case may state numbers of
  its own, or ask for its board's.)
  An image raises a limit and never lowers one: the floor stays extent 0,
  and a default stays at least the compiled one.
- **An image's totals keep the floors' relations.** At boot, records are at
  least `PROCESS_RECORDS_PER_BODY` × bodies, threads at least bodies (every
  live process has a main thread), attachments at least events + interrupts +
  timers + records, bodies within the domain pool, each quota default below
  its slab's capacity (the `Handle` default below `MAX_HANDLES`), and the
  `Mapping` default at most the grant-row budget less `IMAGE_GRANT_ROWS`
  (§5b.1). A pipe's staging
  rings follow its connections inside the kernel, `PIPE_INFLIGHT` each, as
  they do at a donation. The image builder computes each derived total from
  the numbers the image sets, and an image may state a derived total above
  its derivation and never below it. The kernel stops the boot on a table
  that breaks a relation it can check (§12).
- **Donation raises capacity at run time** (`SlabDonate`, above), from
  whatever the machine booted with.

**Observing processes.** `ProcessNext` walks the machine's processes and
`ProcessByPid` looks one up by pid, both gated by `SystemRight.ProcessObserve`,
and each answer is a Process handle carrying the observe set (§2.7). They are
for system tools, a `ps` or a debugger. An ordinary server needs neither: it
names its clients through the sender handle (§2.1), which asks no System right.

- **What they answer.** Every process the record table holds that has been
  started: a running process, and a `Gone` one for as long as something still
  names its record (§2.7). Held dead records are what fill the record table, so
  a tool accounting for the table has to be able to see them. A running process
  is answered whatever names it, since it is never reclaimed while it runs. A
  `Gone` record is reclaimed when nothing names it (§2.7), so neither op answers
  it once nothing does. A `Created` process is passed over as a free record is:
  neither op answers it before its start, and one torn down unstarted is never
  answered. So every process a tool lists has started, and none is one a kill
  would refuse as never started (§8), and a handle onto a never-started process
  is held only by its creator and by whoever a launcher gave one to. What the
  rule buys is the list, not a guard: the handle these ops mint carries the
  observe set, which never carries `ProcessRight.Kill`, so a tool that lists
  processes cannot kill what it lists. The caller's own process and root (pid
  1) are answered like any other.
- **The cursor is a pid.** `ProcessNext` takes the address of a doubleword
  holding a cursor. It answers the process with the smallest pid greater than
  the cursor, of those it answers (above), writing that pid over the cursor and
  answering the new handle in the value register. A walk starts from zero, which
  precedes every pid, and continues by passing the same doubleword back. Any
  value is a valid cursor, whether or not a walk answered it or any process ever
  held it. A pid is never reused and never moves, so a cursor marks a place in
  creation order and nothing else, and no kernel index reaches the caller. The
  pid written back is what lets a tool walk on even when its Process ceiling
  leaves the handles it is given no rights to read a pid with.
- **The end of a walk is `Drained`**: no process the walk answers has a pid
  greater than the cursor. Nothing is minted and the doubleword is left as it
  was. The kernel keeps no state between calls, so a walk is restarted by
  passing zero, and `Drained` is not final: the same cursor answers a process
  created after it, from its start. The
  boot-set drain's `Drained` stays exhausted because a boot set gains nothing
  once its process has started (§12), while the record table gains a process at
  every create.
- **What a walk guarantees.** A process is answered by the call that reaches its
  pid if it has started by then and its record is still held. So every process
  started before the walk began whose record the table holds for the whole walk
  is answered exactly once, in increasing pid order, and none is answered twice,
  since the cursor only rises. A pid is assigned at the create and a process is
  visible from its start, so whether a walk sees a process started during it
  depends on where the walk is: one created during the walk has a pid greater
  than every pid before it and is answered if it has started by the time the
  walk reaches it, and one created before the walk passed its pid and started
  after is missed by this walk and seen by the next. A record reclaimed before
  the walk reaches its pid is not answered. A walk is not a snapshot. Each
  answer reads the table as it stands at that call, so a process answered
  running may be `Gone` by the next.
- **`ProcessByPid` is the indexed form of the walk** and gives nothing a walk
  would not. It takes the address of a doubleword holding a pid and answers, as
  a new handle in the value register, the process a walk would answer for that
  pid, a `Gone` one that something still names included. A pid the record table
  does not hold answers `Revoked` and mints nothing: a pid whose record has been
  reclaimed, a pid never assigned, and zero, which is never a pid (§2.7). So
  does the pid of a process not yet started, which a walk would pass over; like
  a pid not yet assigned, it is answered later, once its process has started.
  Zero is answered as data rather than refused as a caller error, because a pid
  read out of the stats region or a record is data a tool passes on (an
  unoccupied stats row reads zero). The doubleword is only read.
- **A dead process is answered here and not by the sender handle**, which
  answers `Revoked` for a sender that is `Gone` (§2.1). The sender handle asks
  after the process that sent a message and must not hold a dead one's record
  for a server; these ops ask what the record table holds, and a held dead
  record is part of that.
- **The mint.** One Process handle in the caller's table naming the record,
  carrying the observe set intersected with the caller's Process ceiling (§2.7),
  and charged to the caller's `Handle` row (§2.9). Neither op takes a keep mask.
  Every answer mints a fresh handle, the caller's own process included, so a
  tool that holds a handle onto itself through `ProcessSelf` gets a second one
  carrying the observe set. The handle is an ordinary reference: while a tool
  holds it, a `Gone` record stays held (§2.7), so a tool releases what it has
  read. It stays valid whatever happens to the process later.
- **Their answers, in the order they are decided.** A System word that names
  nothing is the `BadHandle` fault and a handle without
  `SystemRight.ProcessObserve` is `AccessDenied`, on §5.7's dispatch order.
  Then the doubleword: an address that is not word-aligned, or one outside the
  caller's memory, terminates the caller as every copy door does (§2.2), and for
  `ProcessNext`, which writes the cursor back, the address must lie in the
  caller's writable memory. Then the op's own answer: `Drained` or `Revoked`.
  Then the mint: a caller at its handle budget answers `QuotaExceeded`, and one
  within it whose table is full answers `NoResource` (§2.9's policy first). A
  refused mint writes nothing, so the cursor stands and asking again answers
  the same process if the table still holds it.
- **What a tool reads through the handle.** Each read here is on `Stats`: the
  pid and the trap counters, live or final (§2.7), the §8 status word, through
  `GetStatus`, the quota peaks (`ProcessOp.QuotaPeak`), live or final, and,
  while the process lives, its rights ceilings (`ProcessOp.Ceiling`, which
  answers `Revoked` once it is `Gone`) and its quota rows (`ProcessOp.QuotaGet`,
  likewise). Nothing else: the observe set carries no `Wait`, so the handle
  cannot be attached to a Waiter and a tool that wants to know when a process
  ends asks again, and no right to map into, start, give to, create through,
  exit, restrict or kill the process (kill, §8), nor to read how it died (its
  death record, §8), and neither `Transfer` nor `Mint`. Like any handle naming a
  process, it can serve as a ceiling source to `ProcessCreate`, which only ever
  restricts (§2.7). The kernel records no image, argument or parent for a
  process, and the only name it keeps is the label its launcher gave it
  (`ProcessOp.Label`, §8), up to 15 bytes of whatever the launcher chose, a
  program's name and never its arguments, which the page shows to every holder
  of `SystemRight.StatsRegionMap`. A `ps` built on these ops shows each
  process's pid, whether it has ended and how, its counters and, while it
  lives, its ceilings, and anything else is recorded in userspace (a spawn
  service keeps its own tree, keyed by pid, §2.7). Everything these ops answer
  was started, so a status word that reads `Running` through their handle is a
  process that is running. A handle obtained another way can name a process
  not yet started, whose status word reads `Running` as a started one's does
  until it ends (§8): a launcher's own handle onto a child it has not started.
- **Cost.** Each call scans the record table, bounded by the record slab's
  capacity, for the smallest pid above the cursor or for the pid asked. A walk
  of every process therefore scans the table once per call, the `Drained` one
  included.
- **The right.** `root_system_rights()` carries `SystemRight.ProcessObserve`:
  root is the machine's first observer, and a right not minted at boot could
  never appear later (§3). A launcher gives it or withholds it in the keep mask
  it builds a child's System sibling with. §12's convention, whose mask is at
  most `Debug | ProcessSelf | ClockGet | Transfer | Random`, withholds it from
  every process but the image's spawner, whose declaration may name it, so any
  other process holds it only if a holder of the right gave it on.

### 2.9 Quotas

The factory capabilities (§12) decide whether a process may create an object;
the quota decides how many. The table is three per-process rows, used, limit
and peak, with one column per `QuotaKind` — `Thread`, `Event`, `Waiter`,
`Timer`, `Memory`, `IoMemory`, `Mapping`, `Handle`, `Pipe` and `Attachment` —
stored in the process record (`quota_used` / `quota_limit` / `quota_peak`,
§2.7), the entry a charged object's `process` field (a Mapping's `target`)
names, not in the body.
The `Handle` row is charged inside `mint_handle` and credited inside
`unbind_handle`. An Interrupt has no column: there is at most one live Interrupt
per line, and the Interrupt slab bounds the objects (§2.8). Pools and
allocations share the `Memory` column, as they share the Memory slab: an
`allocate` charges its caller one, and the boot charges root one for each
`Ram` and `Pool` row it mints.

- **Policy first.** A quota is checked at every allocation site that answers
  `NoResource`, ahead of the slab, so a process at its budget is told
  `SosStatus.QuotaExceeded` and only one still within it can meet the machine's
  edge (`NoResource`). The charge itself is made once every refusal is behind it
  (`quota_room` is the check, `quota_charge` the charge). The exceptions are
  the kinds with no column: `ProcessCreate` (a full record or body table,
  §2.7's capacity) and `InterruptBind` (§2.8) answer `NoResource` at a full
  slab with no quota asked first.
- **Creator-pays**, against the object's own `process` field, which names a
  process record and which a creation op sets to the process its handle names,
  not always the caller (§2.7). There is one exception: a Mapping charges the
  target, because what it consumes is that process's grant-row budget, and
  charging the caller would let a launcher's allowance gate another process's
  domain size.
- **Root's rows are unlimited** — root is init, and its policy cap is the
  machine, so the slab is what refuses it — except its mapping row, which is
  clamped to its own free grant rows and to the Mapping slab's capacity at
  boot. That clamp makes a `map()` meeting the
  physical wall with quota headroom left (which would be fatal) unreachable
  rather than merely unlikely.
- **A child's rows.** A child starts with the quota defaults its image carries
  (§2.8, §12), which replace `kcore.limits`' compiled defaults; an image that
  carries none gives its children the compiled defaults. Its launcher may then
  set any row before the start (`ProcessOp.QuotaSet`, §2.7). A row is a cap
  on one process, not a share of its launcher's. A child's mapping row is
  clamped at its create to the grant rows its domain has left after its
  image, as root's is. There is no per-create quota argument.
- **The compiled `Handle` default is 16**, below every board's `MAX_HANDLES`,
  so a child meets its own budget before the table. It leaves room for what
  the runtime's task executor spends (§10.1): one row per process for its
  Clock, and one for each bounded `send` in flight. A thread's bounded `send`
  holds its claim while it drives, so a task's own bounded `send` nested
  inside it adds another, and the rows grow with each thread's send-nesting
  depth. The default leaves room for the default four threads each to have
  one in flight; past that, `send` falls back to a plain `Call` and keeps
  working, losing only the bound.
- **`Pipe` counts a connection.** `ProcessOp.PipeCreate` charges it once, and
  the credit lands when both of the connection's reference columns reach zero
  and the slot goes back. Charging per endpoint would be wrong: two ends of
  one connection are two handle entries, which the `Handle` row already
  counts, so a launcher that keeps both ends would pay twice for one slot, and
  giving an end away would look like a refund. Creator-pays means a child
  given an end spends nothing here, which lets a server child hold many
  sessions under a small pipe budget.
- **A one-shot pair has no column.** It is ring-slot state inside a connection
  the creator was already charged for, so `QuotaKind.Pipe` covers the row and
  its whole staging ring. An exchange spends `QuotaKind.Handle` twice — one
  entry for the claim at the post and one for the obligation at the take —
  the ordinary rule that a capability costs a table row; a plain fused `Call`
  mints neither, a difference of handle traffic and of nothing else. A
  wakeable `Call` mints the claim at the stage, as a `Post` does, so a table
  with no row for it refuses the call before anything is staged (§2.1).
- **`Attachment` counts the attachments a process made.** `WaiterOp.Add` charges
  its caller, whoever holds the Waiter and whoever owns the target, and the
  attachment records whom it charged. The charge comes back when the attachment
  ends, however it ends: a `Remove`, a delivery that detaches it (a one-shot
  attachment's, or one whose delivery consumes its target, §2.2), an op that
  consumes its target and so detaches it implicitly, and the Waiter's end, its
  free or its owner's teardown. Each is the one place the attachment's slot goes
  back to the slab, so each attachment is credited once. An attachment made to a
  Waiter another process holds is that holder's to end as much as the maker's:
  until the holder removes it, or the Waiter ends, the maker's row carries it,
  and a maker that gives its Waiter handles away lends those holders that much
  of its row. A caller at its row is told `QuotaExceeded` and a full slab
  answers `NoResource`, in that order (§2.2). Neither of the other rows bounds
  an attachment: one Waiter holds any number of them, so the `Waiter` row does
  not, and a consuming attach releases the handle it spent, so the `Handle` row
  does not either. A client that gives its claim to a subscription spends no
  `Handle` row while the request is outstanding, so its handle table is not the
  bound on a client's in-flight depth, and this row is. Without it a child given
  a pipe or two can give its claims and its obligations, one attachment each and
  every one of them in flight, until the machine's slab is full, and its
  launcher's next attach is refused. The compiled default,
  `DEFAULT_QUOTA_ATTACHMENTS`, is half of `MAX_ATTACHMENTS`, so no child on it
  fills the floor's slab alone. A stock root's image is sized for every child at
  once: the image builder counts each child's whole `Attachment` row, its own or
  the image's default, and root's own attachments, and makes the Attachment slab
  at least their sum, so every child may fill its row together and root, whose
  row is unlimited, still has room to attach beside them. A service that holds
  more than the default states a row of its own, from its own bounds.
- **A handle in a staged message is charged to nobody.** The post unbinds the
  entry, which credits the sender at the one place a binding is destroyed, and
  the take or the delivery mints it, which charges the taker; the charge is
  written off at one end and raised at the other. The hole is bounded, which
  is why it is safe: a connection's ring is `PIPE_INFLIGHT` slots each
  carrying at most `PIPE_MSG_HANDLES` handles, a connection cost a `Pipe` row,
  and every object a staged reference names already occupies the slab slot it
  was charged for. Quota <= wall therefore holds, and the slab is still what
  refuses the next allocation.
- **The taker's budget refuses, atomically.** A delivery mints up to
  `PIPE_MSG_HANDLES` + 1 entries at once, so the whole batch is pre-flighted
  against the taker's table and its `Handle` row before anything is minted; a
  receiver at its budget is told `QuotaExceeded` and the message stays staged,
  references and all. A partial charge would leave a message half-delivered,
  which is the state the pre-flight makes unrepresentable. Creator-pays decides
  who pays for an object; a message only ever moves who pays for a name.
- **Refunds follow the lifecycle (§2.10).** A bound kind's charge comes back
  when the object is invalidated (an exited Thread's when its slot is freed),
  and a shared kind's when it is freed. A dying process's used counts are
  cleared at the end of its teardown, and a shared object that outlives the
  process it is charged to is disowned there: it is charged to nobody from
  then on, and its free credits nobody, so a refund never reaches the record's
  next occupant.
- **The peak row is the high water mark of the used row.** Each charge raises
  a kind's peak to the new use if it is above it, and nothing lowers it: not a
  refund, not the teardown's clear. It is the most the process has held of the
  kind at once, which is what a launcher trims a generous grant to: run the
  process, read its peaks, and set each limit to the peak (§2.7's `QuotaSet`).
  A creator-pays charge counts in the peak of the process charged, and a
  Mapping's in the target's. The create that makes a record installs the
  ledger and sets every peak to zero with the used counts, so a reused record
  starts at the new process's own use and not the last occupant's. The limits
  and the peaks survive the teardown with the record, until the record is
  reused, which is how a `Gone` process's handle still answers them
  (`ProcessOp.QuotaPeak`, §2.7), and the kernel prints them when the process
  ends (§2.10).
  The books balance and the machine stays bounded because quota <= wall: an
  object that outlives its charge still occupies the slab slot it was charged
  for. An attachment can outlive the process that made it too, on another
  process's Waiter, and is disowned with the shared kinds: the teardown
  clears the process the attachment records, and its end credits nobody.
- Quotas count objects, not bytes, in v1; bytes are the pool's ledger (§2.5).
  A pool held by a process is the byte bound: it can allocate no more than
  the pool holds, while its `Memory` row bounds how many allocations it holds
  at once, and neither bounds the other. A process allocating from a pool it
  was given pays a `Memory` row per allocation and nothing for the pool,
  which stays charged to whoever it was charged to.

### 2.10 Object lifecycle

Every kind that can be destroyed is in one of three states:

- **Live.**
- **Invalid:** the object is destroyed. Its working state is torn down, its
  quota charge (if it has one) is refunded, and anything parked on it is
  woken. Handles naming it still exist, and its slot is held for them; for a
  Process the slot held is its record, since its body goes at the teardown
  (§2.7).
- **Freed:** the last handle is released and the slot is reusable. A handle
  here is any counted reference (§2's table): an attachment or a message in
  flight holds a slot exactly as a table entry does.

**An op on an invalid object answers a status, not a fault.** Every op on an
invalid object answers `SosStatus.Revoked`, and a thread parked on an object
that becomes invalid is woken with it and handed no record. The holder did not
cause the invalidation and could not have checked for it, which is the
reasoning `PeerClosed` uses (§2.1). The word is §2.2's: a Waiter freed under a
parked thread is one instance of an object destroyed by somebody else, and a
caller is told the same fact the same way whichever kind it named. `PeerClosed`
stays a separate word, because a connection whose peer is gone is still there
and still the caller's, and what it reports is for the protocol to act on.

**What "every op" covers.** Dispatch keeps §5.7's order, so a handle that names
nothing, a missing right and a malformed argument fault exactly as they would
on a live object; `Revoked` only reports that the object is gone. The one
exception is `ThreadCreate` through a `Gone` process's handle, which answers
`Revoked` before it checks the entry and stack, since that check needs a body
(§2.7). Release works
on an invalid object as on any other (§3), since releasing is how an invalid
object reaches Freed. `MINT_OP` on an invalid object answers `Revoked`. The
self-only Process ops through a `Gone` process's handle are the `NotSelf` fault
they are through any other process's handle, because such a handle never names
the live caller (§2.7). The Process row below lists the ops that read a `Gone`
process's remnant and the two that stay faults.

**An attachment on an invalidated waitable fires.** Invalidation makes the
attachment ready, so a waiter is never stranded on something that can no longer
happen (§2.2's peer-gone doctrine). The delivery is an ordinary record of the
waitable's own kind, and no tag or payload case is added for it; a one-shot
attachment detaches at that delivery as usual. Nothing un-invalidates, so the
level is terminal, as a death is: a persistent attachment keeps reporting it
until it is removed (by key, with `Waiter.remove`). What the holder learns from
it comes at its next op on the object, which answers `Revoked`; an Interrupt is
the exception, below.

**An invalid Interrupt's record carries no line.** Its attachment fires as any
invalidated waitable's does, but the payload is the board's no-line value,
`hal.IRQ_NONE` (the value a HAL answers for "the controller had nothing to
give", never a real line), and never the line the Interrupt was bound to. That
line may already be bound to a new Interrupt, and a driver dispatching by line
(§9) must not act on a line that has since been rebound. The record is also how
the holder learns: an Interrupt destroyed by its handle's release leaves no
handle to make the op that would answer `Revoked`.

**Which kinds live how.**

| kind | lifetime |
|---|---|
| Thread, Timer, Waiter, Mapping | **Bound** to the process that owns it: invalidated when that process dies, freed when the last handle goes. A Mapping's owner is the process whose domain holds its row (the target of its `map`), not the process holding its handle. A Thread that exited before its process died is not invalidated: `Exited` wins, and a late `Join` through any handle reads its exit code from the slot, even after the process is `Gone`, the slot being held while a handle names it. `Exit` releases the handle it is invoked through: only that handle goes, every other one still reads the slot, and a Thread that exits with no other handle naming it is freed at its exit. A Thread that has not exited when its process dies is invalid, so `Join` answers `Revoked` and the slot keeps nothing for it. A Thread frees once it has exited or been invalidated and nothing names it |
| Interrupt | **One name, its handle.** No `Mint` in its default set, and attenuation is monotonic, so no handle can regain it (§3). Releasing the handle, explicitly or by its holder's teardown, destroys the Interrupt: it unbinds and masks the line. A give or a staged message moves the one name and is not a release. An attachment does not extend its life; it holds the invalid Interrupt until it is removed, and fires as an invalidated waitable does. A consuming attach of an Interrupt is refused as a caller error (`BadArg`, §2.2), so the driver keeps the one handle it acks with. Charged to no quota (§2.9) and bound to no process: nothing names its binder's record, so the teardown has nothing to disown |
| Event, Pipe, Pool, Memory, IoMemory | **Shared:** live until the last handle goes, whatever happens to the process charged for them; an allocation also until its last grant row goes and while it is pinned, and a pool until its last allocation comes home (§2.5) |
| Process | `Gone` is its invalid state (§8), and a `Gone` process is a record with no body. `GetStatus` and an attachment read the status word the record keeps, and `Stats` reads the final trap counters the teardown copied into it and the pid it keeps (§2.7). `Start` and `Give` naming a `Gone` child stay `BadState` faults, because a `Gone` child was always started and its launcher knows (§2.7), and so do `QuotaSet` (§2.7) and `BandMap` (§7). Every other op that acts on the process answers `Revoked`, a `map` naming it as the target included: the mapper did not cause the death. So does `PipeRequestOp.Sender` when the request's sender is `Gone` or its record reclaimed, minting nothing (§2.1). The process walk and the lookup by pid answer a `Gone` record for as long as something names it, and the handle they mint is one more name that holds it (§2.8); they answer no process before its start (§2.8). The teardown frees the body; the record is reclaimed when it is `Gone` and its count is zero (§2.7) |
| Clock, System | Never destroyed |

**A free of a live object runs its last rites.** The last handle going is a
destruction, so the kind's last rites (§3) do what an invalidation does: a
Waiter wakes its parked threads with `Revoked`, a Timer gives the comparator
back, an Interrupt masks its line, and any charge is refunded. A Mapping keeps
§2.5's shape: its row is not torn down by the free, and its charge, which
counts the row, comes back when the row goes. A Thread that has not exited is
not freed by losing its last handle (§2's table).

**The teardown.** Process teardown runs in this order:

1. Invalidate every bound object the dying process owns (a Thread only if it
   has not exited).
2. Release its handle table, where each release drops a reference and a count
   reaching zero frees.
3. Disown every object that survives the death and still names its record
   (below).
4. Copy the trap counters into the record, clear the domain, drop the boot set
   and clear the ledger's used counts (its limits and peaks stay, §2.9), then
   free the body for the next create.

Owned objects are found by sweeping the slabs by owner. The releases are
ordinary ones, so an Interrupt the process held is destroyed by its own handle's
release, and a shared object or another `Gone` process's record that the dying
process was the last to name, by a handle or an attachment, is freed by it. The
disown comes before the domain clear, which drops the grant rows' references
and can free an allocation (and then its pool), so that free finds both already
disowned. The
ledger's used counts are cleared after every step that can credit it. The dying
process's own record outlives the body, `Gone`, for as long as a handle or an
attachment names it, and the teardown reclaims it if nothing does (§2.7).

**No object outlives its owner's teardown still naming its record.** A record is
reused once nothing references it, but some fields name a record without
holding a reference, so the teardown disowns every object that survives the
death and names the dying record, writing no owner (`NO_PROCESS`) into that
field:

- the `process` field of a shared object still charged to the dying process (a
  Pool, a Memory, an IoMemory, a connection, an Event), of an `Exited` Thread,
  of any invalid bound object (a Thread, Timer or Waiter), whether another
  table, a staged message or an attachment holds it;
- the `target` of a Mapping whose target is the dying process, so the husk
  names nobody;
- the `charged` field of an attachment the dying process made that is on
  another process's Waiter, which the teardown does not take apart (§2.9);
- and the record's own link to its body, cleared as the body goes (§2.7).

Without it a reused record would inherit its predecessor's survivors: its
teardown's owner sweeps would match them, a free would refund it a charge
already written off, and a husk's check of its target would read a stranger's
state. A disowned object's free credits nobody, whatever its kind; an object
freed before its disown credits the dying ledger as any free does, and the
teardown clears that ledger. An Interrupt has no `process` field to disown: it
is charged to nobody and bound to no process, only to its one handle, so nothing
names the binder's record once it has bound.

A staged message's sender is the one name of a record that is neither a
reference nor disowned (§2.1). It names the record by index
and pid together and is read only through a test that the record is live and
holds that pid, which a reused record fails, so it never reaches the record's
next occupant.

The teardown reports itself on one console line, `SOS: process teardown`, and
the harness asserts the line. Its fields (`handles=`, `threads=`, `events=`,
`waiters=`, `interrupts=`, `timers=`, `process=`) count the handles the
close-all (step 2's release of the handle table) closed and the objects the
teardown freed through references the dying process held. `events=`,
`waiters=` and `timers=` count the dying process's own Events, Waiters and
Timers whose last reference was one the teardown dropped itself: a handle in
the dying table, or an attachment on one of its Waiters, which that Waiter's
invalidation releases. They do not count one freed by a cascade out of another
release or free inside the teardown (one only a staged message named, released
when the close-all dropped the connection's last outlet, or a Timer whose last
reference was an attachment on another process's Waiter, freed because the
dying process held that Waiter's last handle, say), nor one still named
elsewhere, which survives disowned (a Waiter or Timer invalid, an Event live),
nor another process's whose last name the dying process held. `threads=`
counts the dying process's own threads freed by the close-all's release of the
last handle naming them, and those nothing named when the invalidation reached
them: a thread that had not exited and had no handle, and an `Exited` thread
with no reference left (the thread whose own exit ended the process, or one
that exited earlier and whose slot had not yet been freed when the process
was ended). It does not count an `Exited` thread of its
own freed earlier, at its exit (`Exit` released the last handle naming it), nor
one freed by a cascade inside the close-all (one only a staged message named,
released when the close-all dropped the connection's last outlet, say), nor
one still named elsewhere, which survives disowned, nor another process's
thread whose last name the close-all dropped. `interrupts=` counts the
Interrupts the close-all destroyed: a handle onto an Interrupt is its one name,
so each such handle in the dying table is a destruction. It counts destructions
and not frees, because an Interrupt that an attachment on another process's
Waiter still holds stays, invalid. The Mappings that are invalidated or freed
have no field.

One line follows the teardown line on the console, whenever it is printed,
with the process's peaks against its limits (§2.9):
`SOS: process peak threads=N/L events=N/L waiters=N/L timers=N/L memories=N/L
iomemories=N/L mappings=N/L handles=N/L pipes=N/L attachments=N/L stack=N/L
process=N`,
written on one line, in `QuotaKind`'s order, each `N` the peak and each `L` the
limit, both in decimal (a row with no cap reads `QUOTA_UNLIMITED`), and
`process=` the record's number as the teardown line's is. The `stack=` field is
the bytes of the first thread's stack written over its length (§8), and is left
out for a process no loader placed. The rest is read from the record, whose
peaks and limits the teardown keeps, so a record the teardown reclaims prints
what it had.

**The refund rule.**

- **A bound kind's charge is refunded at invalidation.** Its owner is then
  either live or mid-teardown with its ledger about to be cleared, so a refund
  can never land on a reused process record, and the invalid object is
  disowned at the teardown (above). A thread that exits is never invalidated,
  so its charge comes back when its `Exited` slot is freed (at its exit, when
  `Exit` released the last handle naming it), and its process's Thread quota
  bounds the slots it holds, exited ones included. A slot freed
  after its owner's death has disowned it credits nobody.
- **A shared kind can outlive the process charged for it**, so that process's
  death disowns it (above). The teardown first frees the shared objects nothing
  else names, which credits the dying ledger as any free does; one freed after
  its disown (an allocation whose last namer is a grant row in the dying
  domain, a pool whose last allocation comes home after, or an object only a
  staged message named) credits nobody. Either way its charge
  ends with the ledger, which the teardown clears. A dead process's ledger has
  no consumer, since creation through a `Gone` process's handle is refused. The
  objects it was charged for do not hold the dead record, which is reclaimed on
  its handles and attachment alone.

## 3. Handles, rights, derivation

- **The handle table.** Each process has a table: index → (object ref, rights
  word). Handles are plain integers in the syscall ABI; the kernel validates
  index + generation (stale-handle detection) + rights on every use. An entry is
  (object type, rights, target, generation), and a handle word is
  `(generation << HANDLE_INDEX_BITS) | (index + 1)` — the index field's width is
  one named constant in `sosabi` (`HANDLE_INDEX_BITS`) with every mask and shift
  derived from it, and the remaining bits of a portable 32-bit budget are
  generation, identically on both profiles. Five properties:
  - **Generation 0 stamps nothing.** A slot's first-life word is the bare
    1-based index, so §12's boot order holds verbatim.
  - **"Names nothing" is the index field's zero, at every generation.** A
    malformed word carrying generation bits over a zero index is not equal
    to `NO_HANDLE` and must still resolve to nothing.
  - The generation survives an unbind and is incremented by it, so a
    released word fails the equality test and becomes the ordinary
    `BadHandle` fault.
  - **Best-effort detection of a bug, not a uniqueness guarantee.** A word
    held across a full wrap of one slot's generation aliases silently;
    tables are per-process, so such a collision crosses no boundary and
    grants nothing. This is not to be "fixed" into unbounded bookkeeping.
  - **Where an entry lives.** A table is the `MAX_HANDLES` entries of its
    process's body and, for a process whose `Handle` row was set above that
    (§2.7) or for root when its image gives it blocks (§12), up to
    `MAX_TABLE_BLOCKS` handle blocks of `HANDLE_BLOCK` entries, in the order
    they were attached: index `MAX_HANDLES` is the first entry of the first
    block. A table never shrinks while its process lives. A block also holds
    the boot-set records of its positions, so a process's boot set is as
    long as its table. A freed block keeps its entries'
    generations, as a body does.
- **Rights are a bitmask, scoped per object kind.** Each kind defines its own
  backed rights enum — `SystemRight: UInt32`, whose cases include
  `Transfer = 1`, `Mint = 2`, `Debug = 256` and `Shutdown = 512`, or
  `PipeInletRight`, whose cases include `Post` and `Wait` — spelled
  `SystemRight.Debug`, scoped by the enum (no flat name-mangling; exhaustive
  match and the raw-backed wire discipline come free). Kind-specific bits
  overlap freely across kinds: a rights word is only ever interpreted against
  its handle's kind, which dispatch establishes before the check (§3 order), so
  each kind owns 24 bits instead of sharing 32. Kernel-side, dispatch resolves a
  handle to a typed object view whose check takes only its own kind's enum
  (`SystemObject.allows(&self, right: SystemRight)`, and likewise per kind), so
  testing a pipe right against a System handle is a compile error. The
  exception: **universal rights own the pinned low byte — bits 0-7, identical in
  every kind's enum**, with room reserved because more shared operations are
  coming. Assigned: bit 0 = `Transfer` (may be moved to another process — the
  movability capability), bit 1 = `Mint` (may mint a sibling handle onto the
  same object); bits 2-7 reserved (candidates as they prove universal:
  wait/signal, revoke).
- **The doctrine: specific rights for specific operations, per object type;
  universal bits for universal ops; there is no generic authority.** Each
  right is named for the op it gates, so a launcher stripping one strips
  exactly one authority instead of an unpredictable bundle — which is why
  there is no `Manage`-style bit meaning "derive children": a bit general
  enough to be borrowed by several unrelated ops (`ProcessSelf`,
  `ThreadSelf`, `Give`, sibling derivation) is specific enough to gate none
  of them. `SystemRight.ProcessSelf`, `ProcessRight.ThreadSelf` and
  `ProcessRight.Give` are separate bits for that reason. What the doctrine
  does not mean is one bit per op number: `TimerRight.Arm` gates `Arm` and
  `Disarm`, and `WaiterRight.Attach` gates `Add` and `Remove`, because each
  pair is one capability and splitting it would produce a right that
  withholds nothing. The unit of a right is an authority. Generic kernel paths
  (handle transfer) check universal bits without knowing the kind; `sosabi`
  `static_assert`s each kind's enum against the pinned table so no kind can
  drift, and a kind-specific right below bit 8 is a spec violation the assert
  catches.
- **`Transfer` is read by the courier.** `ProcessOp.Give` checks it on the
  handle being given, at the one altitude that has the entry and has not yet
  branched on its kind — the same place `RELEASE_OP` is intercepted — and a
  pipe send checks it on each handle a message carries (§2.1).
  `rights_allow_transfer` is the one function that reads it. Which kinds'
  default sets mint it is a per-kind ruling: v1 mints it in
  `root_system_rights()`, `process_rights()`, `thread_rights()`,
  `event_rights()`, `waiter_rights()`, `timer_rights()`, `pool_rights()`,
  `memory_rights()`, `iomemory_rights()`,
  `interrupt_rights()`, `pipe_inlet_rights()`,
  `pipe_outlet_rights()`, `pipe_reply_rights()` and `pipe_request_rights()`,
  so a Clock handle cannot be given (nor a Mapping, §2.5). Root's System
  handle carries it, which is what lets a launcher hand a child a masked
  System sibling (§12). Thread, Event, Waiter and Timer carry it because a
  creation op places the new handle in the caller's table and the caller gives
  it on (§2.7), and an Interrupt carries it so that a launcher can hand a
  driver its line (§2.8). Each givable kind has a boot record kind
  (`BootHandleKind`), which is what lets `give` deliver it and a message carry
  it (§2.1).
- **The invariant is no amplification: no sequence of asks yields authority
  the asker did not already have.** A handle is a unique entry, which is the
  `NoCopy` correspondence §4 builds on — but uniqueness is the mechanism, and
  no amplification is the law. Three consequences of stating it that way:
  - **Asking twice gives two handles.** Every getter of an existing object
    mints a fresh one (`clock_get`, `process_self`, `thread_self`): no
    find-or-create, no handle-table search, no cached self-handle fact.
  - **There is no creator-holds-manage re-mint path**; rights are named for
    the operations they gate.
  - **Attenuation is an operation a holder performs**, not a property of what
    the kernel happened to mint at a creation — `MINT_OP`, below.

  Three facts hold the invariant, each a line of kernel rather than a
  discipline:
  - **A mint carries the kind's default set or a fixed part of it, or a subset
    of the source.** A getter mints the kind's default rights and nothing
    else, and the sender handle and the process walk and lookup mint the
    Process kind's observe set (§2.1, §2.7, §2.8); `MINT_OP` mints the
    source's rights intersected with a caller-supplied keep mask. Neither
    spelling can exceed what already exists.
  - **The authority to mint is itself rights-gated** — `SystemRight.ClockGet`,
    `SystemRight.ProcessSelf`, `SystemRight.ProcessCreate`,
    `ProcessRight.ThreadSelf`, `PipeRequestRight.Sender`,
    `SystemRight.ProcessObserve`, and the universal `Mint` for `MINT_OP`. A
    process that cannot spend the bit cannot perform the mint.
  - **A give moves rights verbatim, or narrower** — the same invariant read
    from the transfer side. `ProcessOp.Give` copies the entry's kind, target
    and rights word into the receiver's table, intersected with the giver's
    keep mask, and consults no default set at all, so what the giver
    attenuated stays attenuated and no handle is ever wider on the far side of
    a transfer than it was on the near one. The mask lets a giver narrow at
    the give without minting a sibling, narrowing it, giving that away and
    releasing the original; it has `MINT_OP`'s fail-closed polarity and
    no-amplification structure, and `ALL_RIGHTS` is the mask that gives
    everything the entry holds. The giver's entry is unbound by the same act —
    `unbind_handle`, generation bump included, the same function release and
    the teardown call — so exactly one process holds the capability at every
    instant and the giver's word is a diagnosed `BadHandle` afterwards rather
    than an alias. `SystemOp.ProcessSelf` takes a keep mask for the same reason
    at the derive side (§2.8).
    **Rendezvous is a third door onto this same move.** A handle arriving in
    a message is unbound from the sender and bound in the receiver by the same
    mechanism, rights verbatim — but the two halves are separated in time, so
    the kernel holds the reference in between and the unbind happens at the
    post rather than at the receive (§2.1). What differs from `Give` is when
    (a give happens before the child starts, a rendezvous at any time between
    two running processes), who consents (both ends, since one had to send and
    the other had to take), and that a rendezvous has a middle — during which
    the capability belongs to the message, which is what makes it survive its
    sender.

  **The Clock is the worked example, and it is why mint-per-call is not a
  hole in attenuation.** A Clock is kernel-eternal and owned by nobody
  (§2.6), so `SystemOp.ClockGet` is a getter onto a well-known object and
  every ask mints another handle to it. Read carelessly that sounds like a
  leak — if asking always works, what does attenuating a clock handle buy? It
  buys everything, because the ask is gated too. A process whose System
  handle carries `ClockGet` could always read the clock, and a second handle
  adds nothing to what it already had. A process whose System handle had
  `ClockGet` masked out at the mint cannot ask at all, so a narrowed Clock
  handle it was given is the only clock it will ever have, and narrowing that
  handle means exactly what it says. Attenuating a handle you give away is
  meaningful precisely when the receiver lacks its own minting authority —
  which is the launcher's ordinary case, since the keep mask that builds a
  child's System handle is where a launcher decides. What the extra instances
  buy is therefore ownership rather than authority: each is independently held
  and independently released, which is what makes §4's `NoCopy` wrapper an
  owner rather than a name, and it is what a same-handle model could not give
  (two values wrapping one word double-release).
- **`Mint` is the second universal bit, and `MINT_OP` is the second universal
  op.** A handle carrying it may mint a sibling onto the same object, in the
  caller's own table, whose rights are the source's intersected with a keep
  mask the caller supplies. It is the attenuate op. Four properties, and the
  first two are why it is safe to hand out:
  - **No-amplification is structural.** The result is a subset of the source
    by construction, not by a check that could be forgotten, so a garbage mask
    cannot widen anything.
  - **`Mint` is itself maskable.** A sibling minted through a mask that omits
    it cannot mint again, so proliferation stops where the mask says it does.
  - **The mask is a keep set, which fails closed.** A mask written before a
    kind gains a right is a whitelist that has never heard of it and therefore
    denies it. A removal mask would fail open: a launcher masking System
    handles for children would hand every future System capability to every
    child ever configured.
  - **It is total, and needs no introspection.** Naming a right the source
    lacks is a no-op, so nothing can be over-asked and nothing has to be read
    first. `INFO_OP`, below, answers what a handle carries for callers that
    want to know for their own reasons.

  It is what lets a launcher mint what it hands over and keep its own, so
  supervision and self-management are not alternatives (§12).

- **`INFO_OP` is the third universal op: it reads facts about the caller's own
  handle.** `sosabi.INFO_OP` sits beside `RELEASE_OP` and `MINT_OP` at the top
  of the number space, is intercepted by dispatch between the table lookup and
  the kind match, and takes a selector in its first argument. A syscall answers
  one value and a rights word can use all 32 bits, so the op answers one fact
  per call, named by a `HandleInfo` selector: `Rights` answers the handle's
  rights word and `Kind` answers a `HandleKind` number, a published numbering
  that covers every kind a handle can name and is not `ObjType`. A selector
  that is not a `HandleInfo` is a `BadArg` fault. The selector set has room for
  more facts.
  - **It is ungated, and takes no universal bit.** It describes the caller's
    own handle and not the object behind it, so there is nothing to protect
    that a right could gate, and every op on the object is still checked on
    use.
  - **It answers normally on a handle to an invalid object (§2.10).** The
    handle and its rights still exist; it reads the entry and never the
    object, and `Revoked` belongs to ops on the object.
  - A word that does not resolve (`NO_HANDLE`, a malformed word, a stale one,
    a released one) is the ordinary `BadHandle` fault.
  - **It makes "a missing right is a caller-checkable fault" literally
    checkable for a received handle.** The rights of a handle that arrived
    through a give or a message are the sender's choice, and a caller can now
    read them before using the handle instead of learning of a missing right
    as the fault. It also serves generic code, debuggers and tracing.
  - **The typed tier** has `rights() -> Result<UInt32, SosStatus>` on every
    handle wrapper, to test against the kind's public rights enum. The kind
    selector is for the C floor (`sos_handle_info`): a typed wrapper knows its
    own kind, so the typed API carries no kind number.

- **`PANIC_OP` sits below `INFO_OP`, at `0xFFFC`.** It is not a universal op:
  it names no object and is intercepted before the lookup, with `NO_HANDLE`
  in the handle register (§8). It takes its number from the band so that no
  per-kind table can grow into it, and every table stays below it.
  `THREAD_ID_OP` (`0xFFFB`), `LOCK_WAIT_OP` (`0xFFFA`), `LOCK_HAND_OFF_OP`
  (`0xFFF9`), `WAIT_WORD_OP` (`0xFFF8`), `THREAD_WAKE_OP` (`0xFFF7`),
  `PARK_OP` (`0xFFF6`), `SECTION_WORD_OP` (`0xFFF5`) and `CORE_OP`
  (`0xFFF4`) continue the band on the same terms (§7), and every table stays
  below the lowest of them.

  **The typed tier spells every mask.** Every kind's rights enum is public in
  the `sos` module, because a keep mask is assembled from its bits at a mint, a
  give or before a send. Every wrapper whose kind's default set carries `Mint`
  has a `mint(rights:)`, whose default is the all-ones mask. An Interrupt has
  no typed `mint`, because it has one name.

  **An Interrupt has one name.** `Mint` is absent from `interrupt_rights()`,
  and attenuation is monotonic, so no handle onto an Interrupt can regain it:
  authority over a line is exactly one handle, which moves by `Transfer` and is
  never copied, and releasing it unbinds the line (§2.10).
- **Attenuation is monotonic**: any derivation may only strip rights, never add.
  A process's rights ceilings (§2.7) are a second monotonic bound, on what the
  kernel mints into its table from nothing: they only narrow, and a child
  starts with its creator's. An op that derives a new object from a held
  handle mints it with no more than that handle's rights: `IoMemory.Carve`
  with the handle's own, so a carved window is never wider than its parent
  handle, and `Pool.Allocate` with the bits the pool handle hands down, so an
  allocation is never wider than the pool handle it came through (§2.5).
  The only rights source is the boot handle set given to the root server, so
  every rights word in the machine is a subset of one of those, reached by some
  path of mints and gives (a statement about the syscall path; a flat-tier
  process can write kernel memory, §5b.1). It is structural rather than a rule
  to obey — a sibling's rights are an intersection, so no sequence of mints
  recovers a masked bit — and it is performable, so a launcher narrows a
  capability itself instead of depending on what the kernel happened to mint.
  **Monotonicity is what makes a right a policy knob.** `MemoryRight.MapExecute`
  gates `MapAccess.Execute` on a `map` (§2.5), so "only root maps executable" is
  a fact about capability flow rather than about identity: `memory_rights()`
  and `pool_rights()` mint the bit at boot — of necessity, because a bit not
  minted at boot could never appear later — and root simply never grants it,
  narrowing a child's allocation or pool handle with a keep mask before it
  travels. The kernel asks no question about who is calling. The policy lives
  entirely in a mask a launcher writes, which is what a right named for its op
  buys and what a generic bit could not have expressed at all.
- **Release and close are different acts.** Handle close is explicit in ABI,
  automatic in Saw (`deinit`).
  - **Release** destroys the caller's handle: one universal op number
    (`sosabi.RELEASE_OP`, documented forever outside every per-object table,
    which is dense from 0), intercepted by dispatch between the table lookup
    and the kind match. It is ungated, since destroying your own capability
    instance harms nobody and identity lives in the object's slot. It unbinds
    the entry, bumps the generation and never touches the object's state.
  - **It does touch the object's reference count, and zero frees.** Every
    countable slab slot carries a count of the handle entries naming it, plus,
    for a waitable, its attachment (§2); a release
    decrements, and a count reaching zero frees synchronously, inside the very
    syscall that dropped the last reference — the kernel runs to completion, so
    there is no deferred reclamation and no cleanup queue. The kind's own last
    rites run there: an Interrupt masks its line and becomes re-bindable (its
    handle's release does that even while an attachment holds it, §2.10), a
    Timer gives the comparator back, a Waiter detaches its list
    (which may take a waitable to zero in turn — a cascade) and wakes its parked
    threads, a Memory returns its slot (and its range to its pool once no
    grant row names it, §2.5), a Pool returns its slot once nothing it
    allocated is out, and a `Gone` process's record
    is reclaimed, its body having
    gone at the teardown (§2.7). **The one exception is a Mapping**, whose row
    is not a reference back: it frees its slot and leaves the row installed
    (§2.5).
  - Releasing a word that does not resolve — `NO_HANDLE`, a malformed word, a
    stale one, a second release — is the ordinary `BadHandle` fault.
  - In Saw it is automatic: every `sos` wrapper is `NoCopy` with a `deinit`
    that releases, so drop is release and there is no typed `release()`
    method to write.
  - **Close** — ending the object for everyone — is not built, and the kinds
    that exist do not need it. A connection end is closed by releasing the last
    handle onto it, which is the reference column reaching zero — a fact the
    ledger already maintains at every bind and unbind. A `close` op beside it
    would be a second way to reach the same state, reachable while a sibling
    handle is still live, and would have to answer what a minted sibling then
    names. So drop-is-release is the close for these kinds, `let _ = move inlet`
    is how a program says it, and a per-kind close right has nothing to gate.
    Whether a later kind genuinely needs one is open on its own terms; such a
    close would be object protocol, existing only on kinds with an end state.
    Per-kind release rights (which would be a new universal bit) are not built.
  - A process's remaining handles are released by the teardown (§2.10, §8).
- Syscall ABI sketch (args in registers; §5.7 has the convention): every call
  is `(handle, op, args...) -> Result`. The kernel's dispatch is a table
  lookup + rights check + object-op — the fast path must stay tens of
  instructions.
- **Typed handles in the Saw API.** Each object kind gets a distinct handle
  type, declared in `sosabi` (`types.saw`) — `type SystemHandle = UInt`,
  `type PipeInletHandle = UInt`, … — and the Saw-facing `sos` wrapper holds the
  typed handle (`System` stores a `handle: SystemHandle`; its `shutdown` method
  passes it to the raw exported `sos_system_shutdown`). Saw's distinct-alias
  rule gives exactly the wanted asymmetry for free: the typed handle flows to
  `UInt` implicitly (one zero-cost lowering at the `sos_syscallN` stub), but a
  raw word or a different kind's handle cannot flow in — crossing into a handle
  type is an explicit construction, done at creation and, kernel-side, in
  dispatch after table/generation/rights validation (the type then means
  "validated as this kind", not just "a number"). The typing stops at the ABI
  boundary: `@export`ed vDSO symbols and the syscall stubs keep raw `UInt` words
  (C callers see words; the export whitelist is primitives), and the kernel
  handle table indexes by word. This is tier one (kind safety) of two. **Tier
  two is ownership**: every wrapper is a `NoCopy` struct over the aliases with a
  hand-written `deinit` that releases the word — the TcpStream pattern, the
  exact `NoCopy` correspondence of a unique handle entry. Release, generations,
  mint-per-call and owning wrappers exist together because three pairings are
  broken: release beside copyable (non-owning) wrappers is a stale-fault factory
  (copy, drop, and the sibling's next use is a manufactured `BadHandle`),
  mint-per-call without release is a leak by design, and release without
  generations is aliasing. Consequences:
  - The word field doubles as the disarm sentinel, since `NO_HANDLE` is
    unrepresentable as a live handle at any generation.
  - There is deliberately no typed `release()` method. Early release is
    dropping the value (`let _ = move w`), which is one concept rather than
    two spellings of it.
  - **The transfer-funnel contract.** When an op moves the word out of the
    caller's table, the sysapi funnel consumes the wrapper, reads the word, sets
    the field to `NO_HANDLE` before the syscall, and lets the disarmed value
    drop. User code never touches the sentinel; generations backstop the
    discipline, so a funnel bug that released after a transfer is a diagnosed
    `BadHandle`, not corruption. `Process.give(memory:tag:)`,
    `give(system:tag:)` and the other `Process.give` overloads take their
    wrapper by value and disarm it before the syscall, so a given capability is
    unreachable from the giver by construction rather than by discipline.
  - **Which failures fault and which answer a status.** A failed transfer is one
    of two kinds, and neither loses the kernel object. `ProcessOp.Give` faults
    the caller for a handle that names nothing (`BadHandle`), a caller handle
    without `ProcessRight.Give` or a given handle without `Transfer`
    (`AccessDenied`), a kind no boot record can carry (`BadArg`), a child
    already started or a given claim a wakeable park holds (`BadState`,
    §2.1) and a duplicate tag (`DuplicateKey`), and it checks every fault
    before touching either table. It answers a status —
    `NoResource` when the child's table or boot set is full, `QuotaExceeded`
    when the child is at its handle budget — and then the give has not happened:
    the child-side binding is made first, so a refusal leaves the caller's entry
    exactly as it was. `WaiterOp.Add` with the consuming flag (`Waiter.give`)
    faults for a Waiter handle without `WaiterRight.Attach` (`AccessDenied`), a
    flags word outside the published set or a consuming flag on an Interrupt
    target (`BadArg`, §2.2), a target that names
    nothing (`BadHandle`), is not waitable (`NotWaitable`) or lacks its `Wait`
    right (`AccessDenied`), a claim a wakeable park holds (`BadState`, §2.1)
    and a duplicate key (`DuplicateKey`), and answers `Revoked` through an
    invalid Waiter, `AlreadyAttached` when the target is attached to a Waiter
    already (§2.2), `QuotaExceeded` when the caller is at its `Attachment` row
    and `NoResource` when the attachment slab is full, having consumed nothing.
  - **What the typed tier does on a status.** A status refusal (`NoResource`,
    `QuotaExceeded`, and an attach's `AlreadyAttached`) is a condition and not a
    mistake, and the caller keeps what it had:
    the funnel disarms first, so no path can leave two owners of one word, and
    the refusal arm builds a fresh wrapper around the word the kernel provably
    did not consume and hands it back in the error payload. So no path leaves a
    disarmed-but-unsent word. The same rule covers the handles a pipe message
    carries, and the status decides it. A transient refusal of the send itself
    (`WouldBlock`, `NoResource`, `QuotaExceeded`, answered before the message is
    staged) leaves the carried handles in the caller's table, and the typed tier
    keeps the wrappers with the caller: `post_with` leaves its carrier
    untouched, so the caller may retry with it. Every other outcome consumes
    them. On success they travel with the message. On a terminal refusal
    (`PeerClosed`) the kernel releases them: each carried entry is unbound from
    the caller's table and its reference dropped, so an object whose last handle
    this was is destroyed (a pipe end reaching zero tells its peer, for
    example). The typed tier empties the carrier on those outcomes. A bad
    carried handle faults the caller before anything is taken, a claim a
    wakeable park holds among them (`BadState`, §2.1), and so does a
    carried word equal to the handle the op is invoked through when the op
    consumes that handle: `Reply` and `ReplyWait` consume the request handle,
    which therefore cannot travel in their own message (`BadArg`). Nor can
    `ReplyWait`'s message carry the Waiter word its wait leg parks on
    (`BadArg`): were it the Waiter's last handle, the reply could free the
    Waiter under the thread about to park on it. A `Post` or
    `Call` cannot carry an outlet of the connection it enters either (`BadArg`):
    the staged reference would hold the connection's outlet column above zero,
    so its exchange would never settle and, with the sender's inlet and claim
    gone, nothing could reach the connection to free it. A `Call` that parked
    for room is checked again when it resumes, from a record a sibling thread
    may have rewritten; there is no running caller to fault, so the slot naming
    such an outlet arrives empty and the outlet stays in the caller's table,
    as does a slot naming a claim a wakeable park holds. A
    reply is unaffected, since it carries handles back to the client and not
    into the request's own ring. No new status marks the difference; the status
    says which half applies. A plain fused `Call` never refuses the send
    itself transiently, since it parks for room and mints no claim, so its
    `PeerClosed` consumes the handles whether or not the message was staged.
    A wakeable `Call` refuses transiently only for its claim's row
    (`QuotaExceeded`, `NoResource`, §2.1), before anything is staged, and
    leaves the carried handles in the caller's table. A `NoResource`
    or `QuotaExceeded` answered at the reply's delivery comes after the carried
    handles were staged, so it consumes them too. A reply refuses nothing
    transiently either: `reply_with` and `reply_wait_with` consume their handles
    on every answer, by delivery or, for a reply to an abandoned request, by
    release. `Waiter.give` and every `Process.give` overload follow the keep
    rule: a refused give answers the status and the object together, as
    `Result<Void, (SosStatus, T)>`, since every status `ProcessOp.Give` answers
    leaves the giver's entry in place.
  - **The funnel has a second spelling, for receivers.** Where the op consumes
    the handle it is invoked through, the sysapi method carries `consumes` in
    its effect slot beside `&var self`, and the caller spells
    `(move w).op(...)`. The word is then read and passed, and nothing is
    disarmed: a consuming body substitutes for the wrapper's `deinit` body on
    that path, the handle field's synthesized drop is a no-op, and no release
    fires. What this buys over the sentinel is the diagnosis moving from run
    time to compile time — a second use is `use of moved variable`, not a
    `BadHandle` the kernel has to draw. `PipeRequest.reply`, `reply_with`,
    `reply_wait`, `reply_wait_with` and `PipeReply.resolve` carry it. One shape
    keeps the sentinel: a funnel taking its wrapper as a by-value parameter
    (`Process.give`, the `Waiter.give` overloads), because `consumes` is a
    receiver-position effect.

## 4. The Saw synergy (why this language, this kernel)

- **Handle lifecycle = ownership.** Userspace handles are
  `NoCopy + Deinit` wrappers: scope exit closes (capability leaks are
  a compile error class); `move` is transfer;
  `pipe.send(move h)` enforces at compile time that the sender no
  longer holds what it sent. Kernel-side transferability (`Transfer`
  right) is checked at runtime; the language makes the userspace
  discipline free. Distinct types (`type TimerHandle = ...`) make
  handle-kind confusion unrepresentable in the syscall wrappers.
- **`sync` effect = ISR discipline.** Interrupt entry paths and
  kernel critical sections are `sync` contexts — suspension-free,
  compiler-verified.
- **Slabs + statics**: kernel objects live in fixed-size per-type slabs over
  static regions — allocation-free after boot, exhaustion is an explicit
  Err.
- **UnsafeMemory**: userspace drivers get MMIO MemoryObjects mapped into
  their space and wrap them in `UnsafeMemory<Regs, Device>` register blocks —
  typed, volatile, access-mode-checked driver code with no kernel driver
  surface.
- **Cooperative tasks in userspace**: the kernel schedules threads only; Saw
  TaskGroups/channels give each process its own async runtime; kernel Events
  integrate as wake sources (the `__wake` protocol's externally-signaled
  variant — future design).
- **No-forced-destroy carries over**: thread/process teardown is
  cooperative-first (signal + join); the kill-tree question is §5.3.

## 5. Design decisions

The questions the kernel had to answer before it could be built, each with
its decision.

### 5.1 Pipe semantics

Decided by §2.1. Asynchronous payload-free notification is the Event's job
(§2.4). The send-and-wait form is `send` (`send_with` with handles), one kernel
call (`PipeInletOp.Call`); the split-phase form is `post`; there is no
`timeout:` overload (§2.1). Message limits — a maximum body and a maximum handle
count — apply per message (§2.1).

### 5.2 Duplicate handles

Decided by §3: there is no duplicate right, and the invariant is no
amplification. A second handle onto an object a process holds comes from a
getter (which mints the kind's default set) or from `MINT_OP` (a subset of
the source); a handle is a unique entry, which mirrors `NoCopy` exactly. The
sender handle (§2.1) and the process walk and lookup (§2.8) are getters in
this sense, minting a Process handle with the observe set (§2.7).

### 5.3 Process/Job hierarchy

Decided by §2: a flat Process, with kernel teardown on exit or fault, or on a
kill naming that one process (§8), and supervision in
userspace. The kill-tree question is answered in §8: `kill` is specified
process-granular only, with no kernel trees — supervision topology is
userspace's.

### 5.4 The async wait primitive

Decided by §2.2: the `Waiter` aggregator with word-sized keys. Attach
semantics: level-triggered, persistent by default with `remove` (and an
opt-in `AttachMode.OneShot`), one Waiter per object, a second attach answering
`AlreadyAttached`, many waiters per Waiter.

### 5.5 Memory hardware and the address story

**The ESP32-P4's memory hardware**, verified against Espressif's documents:
the P4 has an MMU with basic virtual memory — but it translates external
memory only (SPI flash + PSRAM), as a single global mapping (one system-wide
virtual pool, per-page R/W/X, no ASIDs); internal SRAM is physically
addressed and bypasses it. The cores implement Machine + User modes only — no
S-mode, hence no Sv32 per-process paging. Isolation = up to 16 PMP/PMA
regions (first-level check) + the APM/TEE module (bus-level permission
contexts; User-mode accesses tagged into one of 3 REE contexts). Kernel
consequences: AddressSpace on the P4 = PMP region set + APM/REE context; the
global MMU mapping is a kernel-managed resource (executable code / large data
mapped from flash/PSRAM with W^X — shared mapping, not per-process;
per-context remapping would cost cache flushes). Physical memory, no
overcommit/COW, small-N processes (PMP/REE context counts bound simultaneous
domains). This is a profile, not a limitation of the model.

**"An address is the same number in every process" is a fact about a tier,
not about SOS** (§5b.1):

- **On tier 1 an address is the kernel's answer.** arm64-virt runs each
  process under its own translation-table set with the kernel relocated into
  the upper half, so every user image links at one canonical base
  (`hal.USER_IMAGE_BASE`), loads at whatever physical frames the allocator
  supplied, and `map` chooses the virtual address it answers with. Two
  processes sharing one region see it at two different addresses, and
  `tests/map-placed` asserts exactly that. There is no VA hint on any tier —
  the address is the answer, never a request.
- **On tiers 2 and 3 an address is the same number in every process**,
  because those platforms do not translate: a grant row's input range is its
  output range, and two resident images therefore cannot share a link base.
  The build links each resident image on these tiers for its own region, for
  precisely that reason: one user linker script per board names no address,
  and a script of each process's own, which the build writes, assigns its
  region (and on the ESP32-S3 its flash slot) before it INCLUDEs the board's.
- **A segment can already be where it is linked.** An image that sits at a
  fixed place and is linked for that place needs no copy, and the loader uses
  such a segment in place (§5.6). `hal.same_bytes(link, at,
  len)` says whether the user address `link` names the bytes the kernel reads
  at `at`: the same number on the riscv32 boards; on the ESP32-S3 also an
  instruction-window address and the data-window address of the same flash
  byte, since the part maps its flash at both windows; and never on arm64,
  where a user address names what a translation table maps and the kernel
  maps no image page, so every segment there is copied.
  The rule holds on the ESP32-C3, but nothing in its build links a segment
  where its image sits: its kernel reads images in the flash instruction
  window and its processes are linked in SRAM, so they are copied (§11).
- **The kernel above the seam does not know which of those it is on.**
  `GrantRow` carries a user VA range and the physical base it translates to;
  on a non-translating profile the two are asserted equal, so the identity
  tier is the general mechanism with one degree of freedom unspent rather than
  a second mechanism. Addresses-as-data stay physical everywhere they are
  stored — Pool and Memory capabilities, the build-emitted region table,
  `sosimg` records — and only the moment of kernel dereference converts, through
  `hal.phys_to_virt`.

### 5.6 Boot protocol

**The kernel loads the root server** from a separate flash partition — real
separation from day one; independent updates. To keep the loader
microkernel-sized the image format is not ELF but a minimal flat **sosimg** (a
header carrying magic, version, segment count, arch tag, priority map and an
absolute entry address; then segments of {load_addr, file_off, file_len,
mem_len, flags}; `imgformat` owns the layout) that Blade emits as a build
target. Kernel: parse header → map/copy segments (PMP/APM per §5.5) → mint root
handles (the System handle in the entry register; root's `Pool`, `Memory` and
`IoMemory` regions for RAM and device ranges, by the kind of each row of the
region table, collected through the boot set; the root IRQ table is a right
rather than an object, §12) → enter U-mode at the entry.
Everything else derives from those handles.

- **The format.** A versioned flat header plus fixed-size segment records
  (the layout is `imgformat`'s), all
  fixed-width little-endian so 32- and 64-bit profiles interoperate, carrying
  an `arch` tag (a wrong-profile image is a clean load error) and the §7
  priority map. It is emitted by a Blade `emit = "sosimg"` build target reading
  the package's `[sos]` manifest section (with `[sos.<triple>]` sections, so
  one package builds for both profiles with `src/` unchanged), and appended to
  the kernel image as a `.payload` blob with linker-symbol bounds. The layout
  lives once, in the shared `libs/imgformat/` package (sawlang-side): Blade
  consumes it as a path dependency and emits bytes through it, the kernel
  consumes it through `--module-path` and reads images by overlaying the same
  structs as `UnsafeMemory` typed views, with `static_assert` pinning the sizes
  on both sides.
- **The kernel validates an image in full before placing a byte of it**, so a
  segment aimed at the kernel is refused rather than obeyed. A segment must be
  aligned to the target's grant grain (a page on Profile B, four bytes on
  Profile A) — without that, code could become writable because data started in
  the same unit. Blade reads ELF32 and ELF64. Image addresses are 64-bit fields
  on every profile, and a 32-bit kernel refuses an entry or segment address that
  does not fit its machine word (`fits_target_word`) rather than narrowing it.
- **No two rows of one image meet.** Two segments whose granted ranges (each
  rounded up to the grain, as its row will be) meet at the addresses the
  process sees them at make the image malformed: `BadImage` at
  `process_create`, a stopped boot for root's image. Segments that only
  touch, one ending where the other begins, do not meet, and a segment of no
  bytes, whose granted range holds no address, meets none, wherever it lies.
  **A segment of no bytes loads and records no row:** it grants nothing, so
  there is nothing to record, the grant record never holds a row of no bytes,
  and no grant row is spent on it, though it still counts against the
  image's segment limit. It is validated as every segment is (its address on
  the grain and inside the destination).
  Copied segments already lie below the stack grant and segments used in
  place lie in the image, which is disjoint from the destination, so the test
  is between the segments, every pair of them, bounded by the row budget.
  Every row the loader records has both ends on the grain: a segment's link
  address is on it and its row's top is rounded up to it, and the stack grant
  is the top of a destination on the grain (below). With §2.5's overlap rule
  for `map` it makes a process's rows disjoint on every profile. A single
  segment may still be both writable and executable (§2.5), which is why
  §2.2's execute test is still asked of the loader's rows.
- **A segment already where it is linked is used in place.** The loader asks
  `hal.same_bytes` (§5.5) whether a segment's link address names the
  segment's own bytes in the image. If it does, nothing is
  copied and the segment's grant names the image's bytes. Such a segment must
  be readable and not writable, its `mem_len` must equal its `file_len`, and
  its grant, rounded up to the grain, must stay inside the image; its bytes
  are inside the image already, because every segment's file range is held
  to the image before this is asked. Every other segment is copied into the
  destination region and judged against it, so a launcher's destination needs
  room only for what is copied and the stack, and the kernel still allocates
  nothing. A board may refuse a segment linked where its buses cannot serve
  it (`hal.segment_bus_ok`; every other board accepts every address). On the
  ESP32-S3 an executable segment must be in place in the flash instruction
  window and not writable, a read-only segment in place in the flash data
  window or copied to DRAM, and a writable one copied to DRAM. The entry is
  checked against the executable segments by its own address, and only so,
  since code in place lies outside the destination region. A destination
  must be memory the board can give a process (`hal.map_source_ok`), so a
  `Memory` over flash is an image source and never a destination:
  `ProcessCreate` answers a flash destination `BadImage`, a status as for
  its other refused destinations, because no op on a region reads its
  bounds (§2.5). A destination's base and length must both be whole
  multiples of the protection grain, so that the stack grant at its top
  begins on the grain and no copied segment's row, rounded up, reaches into
  it; one that is not is `BadImage` as well, and no process is made.
- **The build puts each resident image where it is linked.** On the
  ESP32-S3 the board describes root's slot in flash and a range for the
  other processes' slots, and the build divides the range among an image's
  children in order, each slot as long as its child's linked image rounded up
  to the flash's page, and writes them into the kernel's link script for each
  image, with the kernel's read-only data behind the end of the range. A user
  linker script links the code at its slot's instruction-window address plus the
  length of the image's header and
  segment table, and the read-only data directly behind the code, at the
  data-window address of the same flash bytes. The build reads each image
  back and fails when a segment's link address is not where its bytes sit in
  flash, and a mismatch the build missed is refused at load, never run.
- **The build sizes and places each region.** A process's region holds
  what the loader places in RAM, with the stack at its top: on a board that
  copies or translates an image, every segment; on one that runs code and
  read-only data in place, only the writable segment (its data, its zeroed
  data and its arena). An image the build assembles from a description has
  each region measured from a first link of its process, rounded up to the
  protection grain (to a page on a board that copies, and at least to a
  stack pointer's alignment), and placed after root's region in its range;
  a test image's regions are its harness's.
- **The build also emits a region table** (§12), the second boot input the
  kernel reads. Its header carries the boot flags: the build's options to the
  kernel, since no board hands a kernel a command line. After its rows it
  carries a block naming the image's linked slab areas, which the build
  links into the kernel's own memory, and its children's quota defaults
  (§12).

### 5.7 Syscall ABI

**A (status, value) pair, and every call is an object op.** Conceptually every
syscall is `object.method(args)` — there are no bare numbered syscalls. The
register convention, per profile:

| Role | Profile A (riscv32) | Profile B (arm64) | ESP32-S3 (Xtensa) |
|---|---|---|---|
| handle in / status out | `a0` | `x0` | `a2` |
| op (a method id on that object's table) | `a7` | `x8` | `a8` |
| arguments | `a1`-`a3` | `x1`-`x3` | `a3`-`a5` |
| value/handle out | `a1` | `x1` | `a3` |
| trap | `ecall` | `svc #0` | `syscall` |

They are the same shape one-to-one, deliberately: the op sits in a register
outside the argument run on each, so arguments are a clean sequence and no
profile has to shuffle. On Xtensa the run is call0's argument registers,
which begin at `a2`. `x8` is where AArch64 Linux puts a syscall number, so
every disassembler and every reader who has seen one arm64 syscall reads this
one correctly. One difference is not cosmetic and belongs to the HAL rather
than the kernel: `ecall` and Xtensa's `syscall` leave the saved PC pointing at
the instruction and `svc` leaves it pointing past, so advancing on return is a
per-profile decision (a kernel that advanced on Profile B would skip the
instruction after every syscall), and so is by how much (`syscall` is three
bytes).

**Statuses.** The status word is 0 for ok, else a small **`SosStatus`** enum
tag. An enum with an `Ok` case is a status, not an error (`SosStatus.Ok`,
`SosStatus.NoResource`, …), and the `Sos` prefix names whose status it is. The
hosted runtime's `SysError` in sawlang's runtime ABI (`runtime/ABI.md` at the
pinned toolchain) is a separate frozen contract (errno tags, machine-parsed) and
keeps its name; the two correspond and nothing more. An `Err(SosStatus.Ok)`
never arises by construction: the wrapper boundary splits on the status — `Ok` →
`Result.Ok(value)`, anything else → `Err(status)`.

**The faults ruling: a caller error faults, a condition the caller could not
have known answers with a status.** The area ops (§2.1) read the ruling by
whose mistake it is. The caller's own arguments are its own: the index, the
length, its buffer, and the range it names inside an area, which the record its
request arrived in describes. The sender's lent memory is the sender's: a range
its rows no longer grant ends the sender, at a late door (§2.2). The
exchange's state is no one's mistake: an abandoned claim, a dead sender and a
sender owed an end, or one that can no longer end its lend, answer
`PeerClosed`, `Revoked` and `NoArea`. A caller
error the process could have
checked — an invalid handle, a malformed op, a rights violation — terminates the
offending process, so `BadHandle`, `BadOp` and `AccessDenied` are `FaultReason`
tags rather than statuses, keeping their numbers — `SosStatus` leaves 1–3
unused. The kernel stays up, reports, and runs the teardown (§8). The rule is
uniform because it has to be: an unbound handle names no kind, so there is no op
table to ask which rule applies. The caller is the process that faults, through
whichever process's handle the op was made (§2.7). What is left in `SosStatus`
is what a caller could not have known — `NoResource` (no room for what
was asked: a full slab or table, a range a row already holds, or a region a
`map` cannot grant),
`QuotaExceeded` (§2.9), `NoMemory` (11: a pool that cannot serve the length
asked of it in one range, answered by `Pool.allocate` alone, §2.5),
`BadImage` (§8), `Drained` (§12, and the end of a
process walk, §2.8), `Revoked` (§2.2, every op on an invalid
object, §2.10, a sender handle asked of a dead sender, §2.1, and a lookup of a
pid the record table does not hold or holds for a process not yet started,
§2.8), `PeerClosed` and
`WouldBlock` (§2.1), `TimedOut` (12: a wakeable park's deadline came first, or
had passed at the op, §7), `Woken` (13: another thread of the process ended
a wakeable park, or a wake was latched at the op, §7) and `Claimed` (14: the
console held by a process, answering the debug print while a claim stands and
a second claimant, §2.8, §9a), `Unseeded` (15: the kernel's generator has no
seed yet, answering a `RandomFill`, §2.8), `NoArea` (16: the request no
longer lends its areas, because its sender can no longer end the lend or is
owed an end, §2.1) and `AlreadyAttached` (17: an attach of an object a Waiter
already watches, which another holder may have attached, §2.2) and
`Version` (18: the `sos` library's own answer, never the kernel's, when the
stats page it maps is of a layout it cannot read, §2.7) — with
`Unknown` the userspace mapping artifact.
A dynamic resource condition answers with a status; broken code faults.
`TimedOut` and `Woken` are statuses because the clock or another thread
decided, and neither consumes what the op waited for. They are not
`WouldBlock`, which is a poll op's "not now" with no park, nor `Revoked` (what
was waited on is gone), nor `PeerClosed` (the far end gone).

**Dispatch** is §3's shape verbatim: handle-table lookup → object type → op
table → rights check → op. The System object (§2.8) is minted to root at boot,
and `debug_print` / `shutdown(status)` are among its ops (§2.8 lists them),
rights-gated (`SystemRight.Debug`/`.Shutdown`) — a process without the System
handle cannot even print. Process exit is a Process op. A panic names no
object: `PANIC_OP` with `NO_HANDLE` in the handle register is intercepted
before the table lookup and ends the caller (§8). The thread ID op, the
lock's two ops and the wait word's three are intercepted the same way (§7).
Ops map 1:1 onto the `sos` module's typed wrappers (`system.debug_print(...)`,
`-> Result<T, SosStatus>`). Op tables and rights sets are named for the §2
object, spelled out (`SystemOp`, `ProcessOp`, `ThreadOp` beside `SystemRight`,
…).

**Rights-gated ops are the whole of the surface, and every gate is named for its
op.** There is no bare numbered syscall, no ambient facility, and no generic
authority anywhere in the ABI (§3): an op is reached through a handle of the
right kind and spends a bit named for that op. Binding an interrupt line is
`SystemRight.InterruptBind` on a System handle, not a root IRQ-table object or
a per-line capability: a right is the cheaper answer whenever an "object" would
have been a table with no state and one verb (§2.8). The one op that names no
object, `PANIC_OP` (§8), is not a facility: it ends its caller, which a process
can already do by naming a handle it does not hold, and it reaches nothing
else. Nor are the ops that name no object for the lock (§7): the thread ID op
answers the caller's own ID, which grants nothing, and the lock's wait and
wake act only on the calling thread and a lock of its own process. Nor are
the wait word's: `WAIT_WORD_OP` and `PARK_OP` act only on the calling thread,
and `THREAD_WAKE_OP` only on a thread of the caller's own process, whose
threads already share every byte. The one authority they touch is the
clock's: a finite deadline is a reading of time, so `WAIT_WORD_OP` takes a
Clock handle as an argument and spends its `ClockRight.Read` (§2.6, §7). Nor
is the section pair's: `SECTION_WORD_OP` acts only on the calling thread, and
orders nothing but that thread's own preemption against its siblings (§7).

**The no-handle band, in full.** Each of these ops is made with `NO_HANDLE` in
the handle register and intercepted before the lookup; made with any other
word it is looked up as every op is, and no kind's table reaches it.

| op | number | what it does |
|---|---|---|
| `PANIC_OP` | `0xFFFC` | ends the caller as a panic (§8) |
| `THREAD_ID_OP` | `0xFFFB` | answers the calling thread's ID (§7) |
| `LOCK_WAIT_OP` | `0xFFFA` | sets the waiters bit in the word of an in-process lock found held, and waits for it (§7) |
| `LOCK_HAND_OFF_OP` | `0xFFF9` | gives a lock the caller holds with its waiters bit set to the highest thread parked on it, the longest parked of those, and answers that thread alone (§7) |
| `WAIT_WORD_OP` | `0xFFF8` | registers, or with 0 unregisters, the calling thread's wait word, with a Monotonic Clock handle carrying `ClockRight.Read` or with none (§7) |
| `THREAD_WAKE_OP` | `0xFFF7` | wakes a thread of the caller's process by its ID (§7) |
| `PARK_OP` | `0xFFF6` | parks the caller on nothing, until its deadline or a wake (§7) |
| `SECTION_WORD_OP` | `0xFFF5` | registers the calling thread's section pair (§7) |
| `CORE_OP` | `0xFFF4` | answers the core the caller is running on (§7) |

`OP_BAND_FLOOR`, the number every per-object table stays below, is
`CORE_OP`'s. The numbers are not ABI (below).

**A park's bound is a word in memory, not an argument.** A deadline and a
wake apply to every park the kernel offers, and none of those ops takes a
deadline: the thread registers one wait word, and the kernel reads it at
each park (§7). An absolute 64-bit deadline is two registers on the 32-bit
profiles, and `Call` already fills its three, so an argument would have meant
a wide form of every parking op. As a word, no op changes shape, a bounded
wait is one trap (the deadline is a store to the thread's own memory, and
the Clock's right was checked once, at the registration), and a word of 0, or
none registered, is the unbounded park, so a caller of the other parking ops
that never writes a word sees neither new status. `PARK_OP` is the exception
by construction: it is always wakeable, so its caller always sees
`TimedOut` or `Woken`, word or no word.

**The boot set is one handle wide at the entry register.** A process enters user
mode with exactly one word in its first argument register — root's System
handle; for a child, the handle its start tag names (a System sibling, by the
§12 convention), or `NO_HANDLE` when it was started with no tag — and everything
else the kernel or a launcher minted for it drains through
`ProcessOp.BootHandleNext`, one `{tag, kind, handle}` record per call (§12). The
entry ABI is fixed and the furnishing is open-ended.

**API ownership: the vDSO discipline.** The `sos` module is U-mode library
code (never kernel-mode), but it is owned and exported by the kernel package:
syscall and method numbers are not ABI. They live in one kernel-internal
constants package (`kernel/abi/`) shared by the dispatch tables and the
wrappers (`kernel/sysapi/`), so the two can never skew and the kernel may
renumber freely; userspace links the exported module and never sees a raw
number. Delivery is static linking in v1 (the manifest/module-path
mechanism); a true mapped vDSO would change nothing about the shape and is not
built. The kernel package also exports a C-ABI surface for non-Saw languages
(`@export`, whitelist-clean — handles, statuses and ops are integers): per-op
functions (`sos_system_shutdown(handle, status)`) as the supported C
interface, over fixed-arity raw forms (`sos_syscall1(h, op, a)` — no varargs
across the trap boundary), over the per-arch HAL `ecall`/`svc` stub. One
implementation chain, three entry altitudes: typed Saw, typed C, raw.

**The discipline holds for Saw and does not yet hold for C, and the reason is
structural.** The typed-C altitude is real — the per-op `@export`s exist, are
linked, and run on every boot — but they are compiled from the `sos` Saw module,
which depends on `sosrt`, so reaching them makes an image a Saw image with a C
`main` in it, at the price of the runtime and an arena. A genuinely non-Saw
process therefore writes op numbers itself: `tests/c-child/sos.h` copies them
out of `kernel/abi/`, a module whose own header calls itself kernel-internal, on
`tests/riscv32/payload_sosimg.S`'s precedent. **So for a C image an op number is
ABI**, and a renumbering that costs a Saw caller a rebuild would cost that image
correctness. The claim is scoped to the altitude that can honour it. What is
missing is an `sos.h` this tree owns and keeps in step with
`kernel/abi/src/ops.saw`, and a way to link the exported floor without the Saw
runtime behind it (a `sos` build profile carrying the floor alone, or generated
numbers). The C-ABI surface itself is correct; it is the linkability, not the
exports, that is missing.

**The kernel reaches the memory a process names through four doors.** `copy_out`
(§2.2 — the wait record and every answer wider than the registers, including the
boot-set record), its mirror `copy_in` (`Timer.Arm`, the message records and
every other argument passed in memory), `copy_across` (the area ops, §2.1) and
`swap_word` (the compare-and-swap of a lock's word, §7) are in one module,
`kcore.span`, the only one that turns an address a process passed into one the
kernel uses, and each goes only through a span the grant record's check
answered. The check validates alignment and containment and terminates the
process on a violation, on the faults ruling above; the asymmetry between what
the two directions accept is deliberate and is stated at §2.2. That keeps "where
does the kernel follow a user address" an audit of one module rather than a
property of the whole dispatch table, and keeps a per-address-space mapping
switch a one-place change. One address outlives its check: a thread's section
pair is checked at its registration, and the scheduler then reads its depth and
writes its flag where that check found them, which is sound because an unmap of
its row unregisters it first (§7). Memory a process names by a handle and not by
an address is reached outside the doors, at the physical addresses its object
holds: the image and the destination of a create, which the loader reads and
writes, with the band it plants at the stack's bottom (§8), and an allocation or
donated memory as it is cleared. A handle word arriving through a door is data
until dispatch resolves it against the caller's table, which is the rule every
op follows for a handle in a register.

**Growing an op costs no register and no ABI.** Because the numbers are not ABI,
a new op takes the next value in its own table and displaces nothing, and each
table's assert below the band sits on its highest case — one assert per table,
on its top — which keeps a growing table from ever reaching a universal op
number or a no-handle op's, the lowest of the band. An op's argument list may grow the
same way, up to the three argument registers: the raw form is fixed-arity, so a
grown argument rides a register the raw form already passes, and the
convention does not move. An op that needs more than three argument words
passes an argument record in memory through the copy-in funnel (the pipe send
records below are the example). An op answers one value word (`a1`/`x1`); an
answer wider than that goes through the copy-out funnel.
And a contract may change where a number may not: an op can keep its number,
right and record while its semantics change, because nothing a Saw program links
against is a number (a C image is the exception stated above) — the vDSO
discipline read at the semantics rather than at the numbering. Surface is not
ops: a typed-tier change (such as `take` and `post` answering `WouldBlock`
through the error channel rather than an Optional) needs no dispatch arm at all.

**Declaration order is layout.** Records the ABI publishes are laid out in
declaration order. §2.2's wait record is the worked example: `sosabi` publishes
its region offsets and `static_assert`s them.

**`WaiterOp.Add` takes a target, a key and a flags word.** Bit 0 detaches the
attachment at delivery (`AttachMode.OneShot`), bit 1 releases the caller's
handle entry into the attachment's keeping (`Waiter.give`). **A flags word
outside the published set is a fault, not a status**: the two bits are
published in the module userspace links against, so a word carrying any other
is a mistake the caller could have checked. The typed surface cannot spell
one at all — `AttachMode` has two cases and the consuming half is a distinct
verb — so the four legal combinations are the only things a Saw caller can ask
for, and the kernel's check exists for the C altitude beneath it. One target
kind narrows them: an Interrupt takes only the two borrowing combinations, and
the consuming bit on an Interrupt target is the same `BadArg` fault (§2.2).

**The fused pipe ops add no right.** `PipeInletOp.Call` spends
`PipeInletRight.Post` and `PipeRequestOp.ReplyWait` spends
`PipeRequestRight.Reply`, because each does what its neighbour does and adds a
park — and a park is mechanics, not authority. `ReplyWait` additionally spends
`WaiterRight.Wait` on the waiter it is handed, which is the
two-rights-on-two-objects shape `MemoryOp.Map` has and for the same reason:
holding an obligation must not imply authority over somebody else's Waiter.
`PipeReplyOp.Ready` spends `PipeReplyRight.Wait`, because asking whether a
level is up is the same question attaching to a Waiter asks, and a second bit
would let a caller poll a readiness it may not be woken by — the
`ProcessRight.Wait` precedent.

**Pipe messages travel in records.** A message is a body address, a length
and up to `PIPE_MSG_HANDLES` handle words, which do not fit three registers on
any profile. So `Post`, `Call`, `Reply` and `ReplyWait` each take one argument
record through the copy-in funnel, and `Take` and `Resolve` answer through one
copy-out record. `Post` and `Call` take either of two record lengths, the
plain send record and the longer one that lends areas (§2.1); the length they
are handed says which, any other is `BadArg`, and `Reply` and `ReplyWait` take
the plain record alone:

- `Call` is (argument record, its length, reply buffer); the reply buffer
  carries no capacity of its own — it is checked against
  `pipe_msg_record_bytes()` of the caller's real memory, a stricter test than a
  number the caller types. (`Take`, by contrast, takes a capacity and checks it
  against `pipe_take_record_bytes()`.) `ReplyWait` has four things to say — a
  waiter, a reply body, its length, and where the delivery goes — so the small
  words travel through the copy-in funnel and a register carries the wait
  buffer. `ReplyWait`'s record contains the send record it shares with `Reply`,
  because the fused op is the composition and its arguments are the composed
  ones: one layout, declared once, read at two arities.
- **The copy-in funnel checks early.** A `Call` that meets a full ring parks
  with its message still in the caller's memory, so the copy happens at the
  resume, in whichever context freed the slot. So the record is checked at the
  call, while the caller is still the running process and a refusal can still
  terminate it, and the resume asks the late door (§2.2), since a mapped row
  can go while the caller is parked. That adds no door: it is the same one,
  asked its question a moment earlier.
- **Validation happens before anything is unbound.** A send's handle words are
  resolved, checked for `Transfer`, and checked against the kinds a message may
  carry, all before the ring slot is touched — and the unbinds that take the
  entries away from the sender are the last thing a submission op does, after
  the body copy and the claim mint have both succeeded. That ordering makes the
  batch atomic without an unwind: every step from the first unbind onward is
  infallible, so a half-staged message is unrepresentable rather than merely
  unlikely. A caller error ends the caller by the faults ruling. One path asks
  twice, and it has to: a `Call` that met a full ring re-reads its argument
  record at the resume, since a sibling thread may have rewritten it, at either
  of the two lengths a call may hand over, into a local that holds the longer
  and a held span whose length is checked to be one of the two before it is
  copied. The areas are asked again there too (§2.1). The three
  questions are asked again there, with a fourth, whether the word names a
  claim a wakeable park holds (§2.1), and a slot that fails one simply arrives
  empty — there is no honest fault to raise at a resume, because the caller is
  not the running process. The record's length is the exception, because it
  sizes the body copy: one past `PIPE_BODY_BYTES` at the resume is owed
  `BadArg` before anything is copied or staged, as a record gone by then is
  owed `BadBuffer` (§2.2), and the process ends at the next switch point.
- **`Resolve` parks rather than answering `WouldBlock`**: a pending exchange is
  not a status it returns, unless its caller asked it to give up on one (§2.1).

### 5.8 One-way send

Decided by §2.4: there is no `send_oneway`; the accumulating Event is the
payload-free one-way primitive, and the TELL idiom (§2.1) carries a payload.

### 5.9 Memory: the RAM/device distinction and the region refcount

Decided by §2.5's typed pools: RAM is a `Pool` (not yet allocated) or a
`Memory` (an allocation), and device MMIO is an `IoMemory`. The
per-physical-region refcount, and its reconciliation with device regions that
are never freed:

- **The counts live on the object's own slab slot**: §2.5's "refcount
  invariant, as built".
- **A pool is its own kind, and its ledger is its own slot**: the head of
  its free list and the bytes outstanding. Every allocation records the pool
  it came from and returns its whole range there;
  an allocation minted at boot came from no pool and returns nowhere. A
  returned range is inserted into the pool's free list,
  which is kept sorted by base; it coalesces with a free neighbour on either
  side, and a free range that touches the pool's unspent frontier folds back
  into it, so a pool whose every allocation has come home is whole again.
  The frontier is a free neighbour: a returned range that ends where the
  frontier begins joins it directly, without a free-list node.
  `allocate` serves first fit from the free list before it advances the
  frontier (§2.5).
- **The free list's nodes come from one slab** (`SlabKind.FreeRanges`,
  donatable), shared by every pool and charged to nobody. A range needs a node
  only when it touches neither a free neighbour nor the frontier, so a pool's
  list is as long as the pool is fragmented, not as long as it is busy, and a
  range beside either comes home even when the slab is full. A release is
  infallible, so a range that finds no node after coalescing is lost to its
  pool rather than refused: those bytes are on no list until the machine
  stops, which a holder sees as `available`'s total falling by their length
  (§2.5), and the pool's outstanding bytes still fall by their length, so the
  pool can free. Donating nodes is the remedy.
- **Byte accounting is that ledger**: `MemorySlot.out_bytes` (outstanding)
  beside the free list and the frontier (free). It is the pool's business and
  not a per-process authority — quotas stay object-counted in v1 (§2.9). The
  one op that fronts it is a pool's `available` (§2.5), which reports what is
  free to a holder that can allocate; nothing reports what is outstanding.
- **`IoMemory` is the carve-out.** `carve` leaves the parent whole, MMIO is
  pinned and never freed, and a device region's counts are therefore
  effectively pinned.

## 5b. Two machine profiles, two architectures

SOS targets two first-class profiles, both QEMU-runnable for a fast dev loop:

- **Profile A — MPU**: riscv32, QEMU `virt` first, ESP32-P4 hardware later (the
  P4 is this profile: M+U modes, PMP/APM, no per-process paging). Single
  multitask image, physical addresses, coarse protection, small-N domains.
  32-bit. M-mode kernel, U-mode processes, PMP with U-mode default-deny doing
  the work, so the kernel and the finisher are protected by never being granted,
  and a device such as the UART is reachable only through an `IoMemory` window a
  process was given (§2.5). QEMU runs it as
  `qemu-system-riscv32 -M virt -bios none -cpu rv32,zkr=on` at RAM base
  0x8000_0000, and the machine stops through `sifive_test` (0x5555 = exit 0).
- **Profile B — MMU**: arm64 (aarch64), QEMU `virt` (`-cpu neoverse-v1`).
  Kernel at EL1, processes at EL0, real per-process page-table address
  spaces (§5.5). 64-bit. (arm64 moots the RISC-V S-mode/SBI question: QEMU
  enters EL1 directly, and the only firmware calls are PSCI's, which release the
  second core and stop the machine.)

Beside the two, the kernel runs on two Espressif parts of a third architecture,
Xtensa: the ESP32-S3 and the plain ESP32, 32-bit, on the flat tier (§5b.1),
under Espressif's emulator and on the hardware.

Rationale: multi-arch and 32/64-bit awareness from day one. The
object/handle/pipe/syscall model is identical across profiles — divergence is
confined to a small per-arch HAL (boot, trap entry, context switch,
Mapping/AddressSpace implementation), selected at build time via the
module-path mechanism (`--module-path hal=hal/<target>/kernel` — Blade's
machinery). All wire and boot formats (sosimg, message headers) use fixed-width
fields so 32- and 64-bit profiles interoperate. AddressSpace on A = PMP region
set (+APM on the P4); on B = page-table root.

`make sos-test` runs on each of the two profiles every case that applies to it,
and on the flat build profile of §5b.1 it boots a smoke list of those that apply
there and builds and links the others; any run failing is red.
`make sos-test-full` boots those others too. The two Espressif parts have a
smoke each (§5b.1's table). A patch merges only when `sos-test` and both smokes
are green, or, when it changes documents alone, the tests that read documents
(`tools/gate.py`).

- **The kernel has no architecture in it.** `kernel/core/` names no register,
  no trap cause, no protection hardware and no board; it reaches all of it
  through one module it imports as `hal`, mapped per build to the target's
  `hal/<target>/kernel/`. The harness scans that directory for architecture
  names and fails the run on a hit, comments included — because a leaked
  constant still compiles and is only wrong on the profile nobody happened to
  be building. The riscv32 HAL is split into an architecture half
  (`hal/riscv32-common/`) and per-board halves.
- **The HAL is the whole of the difference**, and it is small: boot +
  vectors, the privilege transition, the protection primitive, a console byte
  sink, a way to stop the machine, the trap-frame accessors, the interrupt and
  timer seams (§9, §2.6), the board's memory map, and two seams `kmain` calls
  before anything else: `clock_init`, which sets the CPU clock the image is
  built for, and then, after the banner, `memory_init`, which brings up any
  RAM the board describes beyond what the boot left usable and proves it, or
  stops the machine with a line saying why. Any clock switch is
  `clock_init`'s and runs before `memory_init`, and nothing after
  `memory_init` changes the clock that RAM was brought up for; a board with
  no such RAM answers `memory_init` with nothing. `kmain` then calls
  `random_init`, which seeds the generator from the board's source before the
  loader runs (a board whose source is missing or fails prints one line and goes
  on unseeded). Everything else — dispatch, rights, the loader's order of
  checks, the console's formatting — is shared, and `kernel/core/` is shared by
  every kernel image, which keeps them all on the same trap path.
- **The same root server sources build for both.** `root/src/` is unchanged
  between profiles; only its manifest's `[sos.<triple>]` section differs.
- **Images are arch-tagged**: a wrong-profile image is a clean load error,
  tested on both.
- **The two profiles report the same fault names.** ESR's exception class
  plus the data-abort direction bit decode to `store-access-fault` and
  friends, so the harness asserts one string against both machines.
- **Profile A's trap entry** uses `mscratch` as the mode witness (0 in the
  kernel, the running thread's frame address in U-mode), which splits a syscall
  from a kernel bug in one branch. A U-mode trap saves 31 GPRs + `mepc` into a
  32-word frame (word `i` holds `x<i>`; word 0 holds `mepc`). A kernel-mode trap
  is `kernel_fault`, which reports and fails the run rather than hanging.
- **The ESP32-S3's trap entry** (Xtensa, a call0 kernel, call0 or windowed
  images) is the user vector: `syscall` and level-1 interrupts taken with
  PS.UM = 1 arrive there, and `EXCSAVE1` holds the running thread's frame
  address. An 87-word frame saves PC, PS, the whole 64-register file (the
  current window and the other 48 by their position from `WINDOWBASE`),
  `WINDOWBASE`, `WINDOWSTART`, `SAR`, the loop registers, `SCOMPARE1`,
  `THREADPTR`, and the registers no coprocessor gates: `BR`, MAC16's
  `ACCLO`, `ACCHI` and `M0..M3`, and `MISC0..3`; so each thread keeps its own
  and a new thread finds them zero. A windowed thread's window spill and fill
  handlers run in its
  own context without entering the kernel. The kernel runs with PS.UM = 0 and
  INTLEVEL 15, so a trap it
  takes arrives at another vector, which is `kernel_fault`, and no interrupt
  is ever delivered to it. Semihosting `SYS_exit` stops the machine.
- **The ESP32-S3's FP contract** is Profile B's, on coprocessor 0: the kernel
  executes no FP or PIE instruction (sawc emits none for the triple, the
  kernel's C is built with the `-fp` target feature, and the runner
  disassembles every S3 kernel image and rejects one outside the two
  user-state save and load routines), so a trap never disturbs a thread's
  f0..f15, `FCR` or `FSR`, and the trap frame carries `BR`. `CPENABLE` is 0
  for a thread until its first FP instruction, which traps with EXCCAUSE 32
  and loads the thread's zeroed state (never the previous thread's, whichever
  process it belonged to) and enables the coprocessor; a switch saves the
  outgoing thread's state and installs the incoming one's. §7 has the switch
  path, and what a process that writes `CPENABLE` itself gets.
- **Profile B's FP/SIMD contract:** the kernel executes no FP/SIMD instruction
  (sawc builds without them, the kernel's C is built with
  `-mgeneral-regs-only`, and the runner disassembles every arm64 kernel image
  and rejects one outside the two user-state save and load routines), so a trap
  never disturbs a thread's vector registers. A thread's V0-V31, `FPCR` and
  `FPSR` are its own: EL0 FP/SIMD traps until the thread's first use, which
  loads the thread's zeroed state (never the previous thread's, whichever
  process it belonged to) and enables access, and a switch saves the outgoing
  thread's state and installs the incoming one's. §7 has the switch path.
  PSCI `SYSTEM_OFF`, over the `hvc` conduit, stops the machine, under every
  accelerator. The emulator then exits with status 0 whatever the kernel meant,
  so the kernel first writes the status, `SOS exit status N`, as the console's
  last line, and the harness reads it from there. The kernel is built for
  ARMv8.0, which has no LSE atomics, so the `ldxr`/`stxr` exclusives cover
  everything the kernel and `SpinLock` need, whatever the CPU offers.
- The kernel's hex output follows the target's word width.

### 5b.1 The protection tier, and the word the platform advertises

**A profile is an architecture-and-board; a tier is what its protection
hardware can do.** The two are independent, and the tier is a thing a program
can ask about (`SystemOp.TierGet`, §2.8):

| tier | what the hardware does | address story (§5.5) | `TierGet` answers |
|---|---|---|---|
| 1 — MMU | per-process translation; a peer's memory is not mapped at all | the kernel's answer — `map` places, one link base | `Isolated` |
| 2 — MPU | numbered protection regions replayed per switch; a peer's memory is mapped and denied | identity — the same number in every process | `Isolated` |
| 3 — flat | nothing; every access lands | identity | `Flat` |

| target | tier | run by | notes |
|---|---|---|---|
| arm64 `virt` | 1 | `make sos-test`, every case that applies — Profile B | per-process table sets, higher-half kernel, `map` places. A process's RAM rows lie in a page-granular window of the first 64 MiB of RAM, and a child is linked at `hal.USER_IMAGE_BASE`, 2 MiB into it, so a destination longer than 62 MiB is one this profile cannot grant, and `ProcessCreate` answers it `BadImage` (§2.7) |
| riscv32 `virt` | 2 | `make sos-test`, every case that applies — Profile A | PMP regions replayed through the one seam; each resident image linked for its own region, the living identity-tier demonstration |
| riscv32 `virt`, flat build profile | 3 | `make sos-test`, a smoke list (every case that applies, under `make sos-test-full`) | a module swap over the same board: `prot_*` no-ops, PMP opened with one TOR entry, `prot_isolated()` false. No new toolchain, and the tier-3 story's test target |
| ESP32-C3 | 2, at the floor | `make sos-smoke-esp32c3`, not gating | 16 PMP entries exactly, 400 KB SRAM; XIP is the entry price. It has no atomic instructions, so no image builds for it (§11) and the smoke stops at its first kernel compile |
| ESP32-P4 | 2 | nothing — no QEMU machine and no HAL | 32 PMP + 16 PMA, 768 KB; the first real tier-2 part |
| ESP32-S3 (Xtensa LX7, call0) | 3, `Flat` | `make sos-smoke-esp32s3`, a gating smoke | the core has no privilege (PS.UM picks a vector, not a permission), so the `prot_*` seam installs nothing and `prot_isolated()` is false; the off-core WORLD0/1 controller is unused. Processes are Blade-built images at fixed link addresses, one per resident image as on riscv32, and run the gate's own programs from flash: code in place in the flash instruction window, read-only data in place in the data window, and only writable memory copied, to DRAM, where the kernel also grants the stack (§5.6). A `map` with execute succeeds and its row is recorded, but a region is at DRAM addresses, where the part fetches no instruction (§11). An interrupt line holds one of the board's nine device CPU interrupts (`DEVICE_CPU_INT_COUNT`) while it is unmasked and may lose it to another line once masked, so the limit is at most nine lines unmasked at once, never a count of lines ever bound; the Interrupt slab (`MAX_INTERRUPTS`) stays below it, so a bind meets the slab's `NoResource` first. The kernel runs on both cores, the PRO and APP CPUs (§7): every device line is routed to core 0, each core's tick is a SYSTIMER comparator of its own, and the cores signal each other through SYSTEM's software interrupts, a stop at the NMI. `hal/xtensa-esp32s3/`. The `esp32s3-r8` board is the same part with 8 MiB of octal PSRAM in its package, a facade over this HAL (`hal/xtensa-esp32s3-r8/`): its `memory_init` brings the PSRAM up at every boot, after the image's clock key's `clock_init`, at a bus divider chosen for that key's clock, maps it at 0x3D00_0000 and tests every byte before publishing it as process RAM beside the SRAM range, or stops the boot; nothing after it writes SYSTEM_SYSCLK_CONF, SYSTEM_CPU_PER_CONF or SPI_MEM_CORE_CLK_SEL. The flash windows the HAL takes are each bus's first 16 MiB, below the PSRAM's map |
| ESP32 (Xtensa LX6, call0) | 3, `Flat` | `make sos-smoke-esp32`, a gating smoke | the S3's core half (`hal/xtensa-common/`) under a board of its own, `hal/xtensa-esp32/`: the kernel runs on the PRO CPU alone and holds the APP CPU in reset, and there is no PSRAM. Processes run from flash in place, as on the S3, with writable memory in DRAM. The mask ROM loads the RAM segments of an esptool image and enters the kernel's start, which maps the flash itself. The clock is TIMG0's counter, and the tick and every deadline are the core's CCOMPARE0 |

**Two words and not three.** `Isolated` and `Flat`; MMU-vs-MPU is not
advertised, because slot pricing and the `map` answer are already the visible
difference and a third word would invite tier-sniffing. A program that relies
on isolation checks the word once and refuses to run; everything else is
written against the one idiom set and never asks.

**What the word disclaims is protecting memory from a process — the kernel's
included.** On `Flat`, `map`'s contract — "make this accessible with at least
these rights" — is trivially true and succeeds honestly; what a flat platform
cannot do is the other half, `unmap`'s revocation and peer isolation. Its
user-mode protection range is read/write/execute over the whole address space,
so a process can read and write any address, the kernel's memory and the test
finisher included, and a process that writes kernel memory directly bypasses
every check (`SystemRight.Shutdown` included). **The checks are identical on the
syscall path**: handles, rights, generations, quotas and lifetimes are checked
on every syscall on all three tiers, so a W^X refusal, a missing-right fault and
a full-slab `NoResource` read the same on a machine that cannot deny a single
load. The isolated tiers enforce both halves. The suite shows the syscall-path
half: the object-model cases reach the kernel through syscalls, so one case can
run unchanged on each tier. The gate runs on riscv32 and on arm64 every case
that applies there. On the flat build profile it boots the smoke list
(`tests/cases/smoke.toml`), which has a case through each hardware
path, and builds, links and checks the others that apply, which
`make sos-test-full` boots too. Two kinds of case do not apply to the flat
profile. One is a case whose assertion is a hardware denial
(`umode_access_fault` and `process_isolation`, for example): the runner marks it
isolated-only and prints its name with the reason. The other is a case that
names the profiles it is about and not this one, as the two-core cases name
riscv32 and arm64, since this profile has one core: the runner leaves it out
without a line.

**The grant-row budget is the board's.** A tier-2 part has few enough
protection slots that a mapping quota must be priced against them, and
TOR-costs-two / NAPOT-costs-one stays HAL-internal under a conservative quota,
so a budget never varies by allocation luck. Each board states its own budget
(`hal.GRANT_ROW_BUDGET`, §2.8): on a tier-2 board it is the rows its
protection hardware holds, and elsewhere it is the board's policy. A child's
mapping quota is priced against the budget of the board it runs on: its
default, the compiled one and the one a board's description gives an image
(§2.8), is at most that budget less the rows an image spends before it runs
(`IMAGE_GRANT_ROWS`), so a board with more rows gives its children more.
Whatever the default, a process's mapping row is
clamped to the rows its own domain has left after its image (§2.9), so a
`map` meets the quota before it can meet the hardware's wall.

## 5c. The native floor

SOS is written in Saw, and the exceptions are enumerated rather than tolerated.
The C the tree writes, but for its tests and tools, is there for one of the five
reasons below, with one exception (after them). Each `.c` file of the kernel's
HALs and of the runtime says why it is C. The first four reasons are theirs; the
first is also some processes', as a network driver's barrier instruction is, and
the fifth is a process's alone, as are the libraries that are not the tree's at
all (below). The HALs' assembly is the reset entries, the vectors, the trap
entry and restore path, the FP state's save and load, and what else runs where
compiled code cannot yet or must not; `kernel/rootimg.S` holds no code and
places the root image's bytes in a section.

1. **An instruction with no Saw spelling.** `ecall` / `svc`, `mret` / `eret`,
   the vector tables, `csrw` / `msr` / `mrs`, `dsb` / `isb` / `tlbi`, `wfi`,
   the PSCI `hvc`, and the register pinning each of them needs (so, for
   example, `sos_syscall3` and `sos_wait_for_irq` per profile, and the
   interrupt-mask and timer system registers). Inline asm in Saw is a separate
   design conversation.
2. **What only the environment can supply.**
   *A linker symbol's address.* Saw cannot name one — `extern` declares only
   functions, an extern function is not usable as a value, and `@export` on a
   static emits a definition rather than a reference. The accessors are the
   kernel HALs' `sos_payload_start`/`_end` and
   `sos_region_table_start`/`_end`, and `rt/common_c/support.c`'s
   `sos_arena_base`/`sos_arena_size`: a package's arena size is a
   linker-script knob (`ARENA_SIZE`, a `PROVIDE`d symbol bounding a reserved
   span of `.bss`), and `sosrt` reads those bounds back at run time with the
   same `extern unsigned char sym[]` idiom. That is what lets a C image set
   `ARENA_SIZE = 0` and link no arena at all, and a small board scale the arena
   per package rather than per tree. *The word atomics.* On a target whose word
   compare-and-swap is no instruction (the ESP32-C3, riscv32 without the A
   extension) the language leaves the `__atomic_*_4` routines to the
   environment; elsewhere the compiler inlines atomic instructions and nothing
   references them. The arena's heap is taken under std's `SpinLock`, which
   sawlang refuses on a target without atomic instructions, and every kernel
   and process links `sosrt`, so no image for such a part builds.

3. **Code that must never run from flash.** The ESP32-S3's `mspi.c` (the
   PSRAM's command layer and the switch of the flash's cache reads) and the
   plain ESP32's `clock.c` (the PLL keys' switch) change the flash or the clock
   the flash runs at, so no instruction or data of theirs may be fetched through
   the flash cache while they run, and Saw code runs in place from flash. The
   S3's `sos_icache_config` (`sink.c`) is here for the same reason: it suspends
   the caches themselves and sets their mode, so it runs from IRAM and calls
   nothing but its helpers beside it, the windowed-call stub, which is in IRAM
   too, and the mask ROM. The rule that holds the two whole files, in each one's
   header: every function is in `.text.iram`, with its literal pool in
   `.literal.iram`, and there is no `const` data, string, jump table,
   `memset`/`memcpy` or division, and no call out of the file but the mask
   ROM's. The smoke's checks hold each object to it (`check_iram`,
   `check_esp32_clock_iram`) and the linked image's symbols likewise, each with
   a red case.

4. **A report that must not depend on Saw.** On the three Espressif parts a trap
   the kernel took is reported by a `kernel_fault` that writes its line to the
   UART itself, with nothing compiled from Saw writing it, so the fault is
   reported even when the Saw side is what broke. It is C in the ESP32-S3's and
   the plain ESP32's `sink.c` and assembly in the ESP32-C3's `boot.S`. What it
   asks of Saw is outside the line: to stop the other core, and to end a console
   claim. (arm64's report is Saw, and riscv32 `virt`'s is a store to the test
   finisher and no line.)

5. **The other side of a C library's interface.** A library written in C states
   its interface in C headers, and the code that meets it is C where the header
   is what has to be read or matched: the POSIX backend's `errno` values, signal
   frames and hand-off to musl's start-up (`posix/rt/glue/cabi.c`,
   `posix/rt/linux/`), the files that stand in for musl's own
   (`posix/musl/sos/`), and the adapter Espressif's radio libraries call, its
   tables and the supplicant's operating-system port among it
   (`drivers/svc-radio-esp32s3/`).

**The exception.** arm64's `sink.c` holds two things its own comments give
another reason for: `sos_mmu_tables`, "a sequencing shim between two Saw
builders and one assembly caller", and the two translation-control words
`boot.S` loads before the MMU is on, one of which the shim checks against the
Saw value it copies.

**Libraries that are not the tree's.** `posix/musl` is musl and
`posix/compiler-rt` the binary128 helpers of LLVM's compiler-rt, vendored: the
files taken from the release, byte for byte, are under `upstream/`, held to a
pin of digests by `tools/vendor`, and the changes are beside them, as an overlay
or as patches. A POSIX program links both (`docs/userspace.md`), and two of the
tree's tests link them without the backend (`posix/tests/musl-smoke` and, for
compiler-rt alone, `posix/tests/binary128`). The radio's process links
Espressif's archives and compiles ESP-IDF's WPA supplicant, neither of which is
in the tree: `espressif.pin` names each file by commit and digest.

The first half of reason 2 is a language gap: it closes the day Saw can name a
linker symbol.

The compiler's own libcalls are mostly not part of the floor. `memset` /
`memcpy` / `memmove` and the 64-bit division helpers come from sawc's std,
written in Saw, on every profile.

**Where the floor is.** `rt/common_c/support.c` — one copy, shared by the kernel
and every process — is the arena accessors and the word atomics. Each user HAL is
its syscall instruction and its thread register's two accessors, and nothing
else. The arena's heap, taken under std's `SpinLock`, and the frozen
`__saw_rt_*` seams are Saw in `rt/common/src/`, one copy serving the
kernel and every process; the process side's hooks and its parked boot
handle are Saw in `kernel/sysapi/`, beside the System object whose authority
they spend. A free the heap can tell is bad (a block freed twice while its
header still says free, a pointer outside the arena, before its first block,
off the granule or behind no plausible header) panics through the ordinary
panic path, naming the address; one it cannot tell corrupts the heap. A request
the arena cannot serve answers a null pointer, as sawlang's allocator ABI has
it: the allocator never ends the run itself, and std turns the null into an
`AllocError` at the operation that asked. A process may also have heaps over
pools its launcher gives it, which the runtime holds for the process's life: a
default heap, which serves the global allocator ahead of the arena, and named
heaps a program allocates from explicitly. A heap grows up from its pool's
front, one allocation and one row extended in place, and never gives memory
back; the program takes shareable memory from the pool's back. A heap that
cannot grow answers null. The runtime allocates nothing before the program runs.
The third hook answers `SpinLock`'s question of which thread is asking: a
process keeps the answer in the thread's thread register, which the kernel
carries per thread on every profile, and the kernel, one context, answers one
constant. The register keeps the block's address, for a thread that has a block
(the main thread of a program written with `main`), which its start-up writes
there first, and for any other an odd number it is given on first ask, so no
number is a block's address. The answer is that word with its top bit made
clear, because std's `Mutex`, from the sawlang release with task-aware locks,
records a thread as `(answer << 1) | 1`, while `SpinLock` records the answer as
it is: a block's address shifted right by one, which stays even and distinct,
and an odd number masked to `((n mod 2^(w-2)) << 1) | 1`, which stays odd and so
never equals a block's. Every answer is nonzero with its top bit clear and
distinct between two threads of a process; the kernel's constant 1 qualifies.
The output lock's hooks answer the caller's thread ID (a process's block keeps
it, and a thread with none asks the kernel), a wait on the lock's words and a
wake of their waiters: a process makes the two kernel ops, and the kernel
refuses the wait and does nothing for the wake, never finding the lock held by
another. A section is the calling thread's pair, which its block holds, and the
kernel answers it none; its last leave yields through the thread's own Thread
handle, which the block holds too. `print`'s lines and a task dump are written
whole under the output lock, which is recursive and which a panic takes and
keeps (§7). A thread context is built in Saw (`frame_init`, and a
`resume_frame` that branches into the trap entry's own restore path), so no
register-clearing prologue is needed in assembly.

**An installed writer.** A program may install a writer (`sos.install`, once,
before its second thread): each line of `print` is then one request of up to
4096 bytes (`REQUEST_MAX`, the newline included) and a longer one a row of such
requests, all under the output lock and nothing else; the error stream and the
runtime's pieces are requests of their own stream, cut by the same bound. The
writer answers 0, or any other number to refuse, and a refused request is
written nowhere else and nothing after it in its line: the seam then panics,
once the lock is given back, but for an error write, which is dropped. A request
the thread inside the writer makes goes to the console as if none were
installed. The process's first panic offers its text once to the writer, whole,
on a stream of its own (`STREAM_PANIC`), after the console's sync and with only
the output lock held. The writer may end the process itself there, with an exit
of its own, and not return; if it answers 0 the panic op follows with no text,
and if not, with all of it. A panic inside the writer, a later panic of the same
thread and a panic of another thread while the first is under way never call the
writer, and the last one makes the panic op without waiting for the lock the
first holds. A second install answers `AlreadyInstalled` and changes nothing. A
program that installs none pays for one load in each writer.

**The panic path is check-free by construction.** The console writer the runtime
seams call is Saw, and it is check-free by construction rather than by
inspection: raw pointer reads, wrapping arithmetic, no indexing, no allocation.
That is what makes a panic raised inside the panic reporter unreachable instead
of merely unlikely: the whole call cone contains no bounds check, no overflow
trap and no call back into `__saw_rt_panic`. A harness case pins it on both
machines by taking a compiler-raised bounds check and asserting the message
arrives in three independent pieces. In the kernel, the panic seam writes its
message to the console and then fails the run; it never hangs. A process's
panic ends in `PANIC_OP` (§8): the runtime waits for its console's `Sync`, when
it has one (§12), then hands the kernel the message, the kernel writes it on its
fault line and ends the process `Faulted (Panic)`, root included, whatever
handles the process holds. Nothing of a panic goes through `DebugPrint`.
Sawlang's runtime ABI (`runtime/ABI.md`) freezes `__saw_rt_panic` as
`noreturn`; the Saw seam produces `Never` with a conditionless `while { }` that
has no `break`.

**Who declares the runtime.** `@export`ing a frozen `__saw_rt_*` name needs
the compile to say it implements the runtime ABI, so `tools/sos_runner.py`
passes `--runtime-provider` for kernel images (a kernel is not a Blade
package) and a process image carries `[package] runtime = true`. The seam
bodies arrive from a dependency in both cases, which is sound because the flag
describes the compile and a package build compiles its whole module graph into
one unit.

## 6. Explicitly not in the kernel

Drivers (userspace via Interrupt + MMIO MemoryObjects), filesystems,
network stacks, POSIX personality, dynamic linking/loading, package/
process management policy, time-of-day (a userspace service over the
Timer primitive). `docs/userspace.md` says which processes serve the ones the
tree has. The kernel knows objects, handles, rights, threads, memory words, and
nothing else, but for its random generator and the sources it reads itself: a
source that is a register or an instruction (RISC-V's `seed` CSR, arm64's
`RNDRRS`, the ESP32-S3's `RNG_DATA_REG`) is read by the board's HAL, which may
bring it up at boot, as the clock is; the ESP32-S3's boot-time bring-up opens
its SAR ADC for the boot's seed only. A source that needs a transport is a
driver that feeds the pool through `EntropyAdd`.

## 7. Scheduling

**What is built.** The kernel schedules by fixed priority over 8 system
levels, 0 the lowest, round-robin within a level on a one-tick slice. The
tick's period is kernel policy (§2.6); the tick re-arms from now, so a late
tick is one tick, never a burst of catch-up. The kernel arms the tick unless
the image's boot flags say not to (§12): `kernel/main.saw` passes
`TICK_PERIOD_US`, 10 ms, to the loader, which arms it as the last step before
root's first entry to user mode. Interrupts are masked in the kernel on every
board (§9), so the tick is taken from user mode only, but for the one
instruction of the ESP32-S3's idle sleep, whose interrupt is returned from and
left for the idle poll (§9). The harness kernels that test the tick and timers
arm their own.

- **The trap frame is the thread context**, so a context switch is `ktrap`
  returning a different frame than it was called with: one switch point, at the
  user-return boundary by construction, which enforces §9's
  no-interrupts-in-kernel-mode rule by shape rather than by promise, and leaves
  no half-saved state to protect. Root's first thread enters user mode through
  `hal.resume_frame`, called from `kcore.start_process`; after that a thread
  enters user mode when `ktrap` returns `pick_next`'s frame to the trap entry's
  restore path, and through `hal.resume_frame` again only from
  `resume_after_death`, after a teardown. `ktrap` may answer, instead of a
  frame, that the core has nothing to run, and the trap entry then idles the
  core (below and §9b). Every thread belongs to a Process: a kernel that could
  enter user mode without a Process would have syscalls no handle table
  answers.
- **User FP/SIMD state travels with the thread, on Profile B and the
  ESP32-S3.** Profile A has no FPU, so there is none to carry. On Profile B
  the trap frame holds general registers only, and the kernel executes no
  FP/SIMD instruction, so a trap that resumes the same thread (an interrupt
  included) saves nothing. Each thread's
  V0-V31, `FPCR` and `FPSR` live in an area after its frame, in its own slot,
  and a new thread's area is zero. The area also holds the thread's `TPIDR_EL0`,
  which the kernel never uses: every switch saves the outgoing thread's and
  loads the incoming one's, FP/SIMD or not, so each thread's thread register is
  its own and none reads a value another thread wrote. EL0 access to FP/SIMD is
  off for a thread that has not used it: the first instruction traps (§5b), the
  thread's own state is loaded and access is enabled, and the thread resumes at
  that instruction. A switch saves the outgoing thread's state if it has used
  FP/SIMD (before the processor idles and before the slot of an exited thread is
  released, so a teardown during the idle wait never meets a pending save) and
  loads the incoming thread's, enabling or disabling EL0 access to match; a
  thread that never uses FP/SIMD pays only the thread register's word, which
  every switch saves and loads. The first-use trap is not a
  syscall, interrupt or fault and no `Stats` column counts it.

  The ESP32-S3 keeps the same scheme for its FPU, coprocessor 0: a thread's
  f0..f15, `FCR` and `FSR` live in an area after its trap frame, within its
  512-byte slot, zero for a new thread; `BR`, which the FP compares write, is
  no coprocessor's and is in the trap frame. `CPENABLE` is 0 for a thread that has not used the FPU, so its
  first FP instruction traps (EXCCAUSE 32), and the kernel marks it active,
  loads its area and enables the coprocessor, and the thread resumes at that
  instruction. A switch saves an active outgoing thread's state, at the same
  point Profile B's does, and loads an active incoming thread's, or writes
  `CPENABLE` = 0 for an inactive one; a thread that never uses the FPU pays one
  compare and that write. The thread register is `THREADPTR`, in the trap
  frame. The tier is `Flat` and cannot stop a process writing `CPENABLE`. An
  active thread that clears it takes EXCCAUSE 32 at its next FP instruction;
  the kernel records whose state it last loaded into the FPU, finds it the
  thread's own, and enables the coprocessor again with nothing loaded, so
  the thread runs on with its values, as it would after a switch. The same
  trap from an active thread whose state the FPU does not hold is a kernel
  bug, which no switch leaves, and stops the machine. A thread that sets
  `CPENABLE` before its first use runs FP instructions without being active:
  it reads the last active thread's f0..f15, `FCR` and `FSR`, possibly
  another process's, and keeps none of its own across a switch, which the
  tier disclaims.
- **Protection is installed at the switch.** A process's rows are data in its
  body. On a replay tier (`hal.prot_replay_at_switch()` true: Profile A, which
  has a small fixed budget of numbered regions) the scheduler replays them when
  the incoming thread's process differs from the installed domain. On Profile B
  each process holds a persistent translation-table set, brought up to date when
  its grant record is edited, and the switch is one table-base write. A
  same-process switch reloads nothing. An edit to the record of a process
  whose domain another core holds marks that core's domain stale; the core
  replays it before it next returns to user mode, and a fault it takes while
  its domain is stale is retried after the replay and charged to nobody, so a
  grant another core made (a map, a heap's growth) is reached on this core no
  later than the first touch of its bytes. Nothing waits for the replay of a
  grant. A removal (an unmap) narrows the domain, and the row's memory may go
  to another process at once, so it is made in two passes. The first decides
  the op and takes the row out of the record; when another core is running
  the process's user code, the memory is held back in the calling thread's
  slot, that core is sent its reschedule interrupt, and the thread waits
  without the kernel lock (§9b) until each such core has installed a domain
  since, which each core counts, or has left the process. The second pass
  decides nothing: it gives the memory back and answers what the first
  decided, so a row mapped at the same address meanwhile stays mapped. A
  thread torn down while it waits gives the memory back in its teardown.
- **Nothing runnable is idle or deadlock.** A core with nothing ready idles
  while another core runs a thread or has one ready, since that thread can
  wake one of its; otherwise the machine is idle iff something outside the
  thread set can still wake somebody — a bound interrupt line, an
  armed Timer (an unarmed Timer is not one: it will never fire), or a thread
  parked with a deadline (below), which the clock will ready as it readies an
  armed Timer's waiter — and reports deadlock otherwise (§9). A thread parked
  wakeable with no deadline is no such source: only another thread can wake
  it. The tick is not such a source either: with every thread blocked and
  nothing bound, armed or due, the machine is deadlocked whether or not a
  tick is running. The test is made again whenever the idle finds nothing
  runnable after a delivery, so the last source going without waking anybody
  (a one-shot Timer that fires with nothing attached to it) is a deadlock at
  that moment, not a sleep for good. A deadlock is the machine's, so the core
  that finds it is the last one to have nothing to run. A core idles outside
  the switch's call
  chain: the switch answers that the core has nothing to run, and the trap
  entry gives the kernel lock back and sleeps on the core's entry stack until
  an interrupt is pending, then takes the lock and makes one turn of the idle
  loop, the poll, the deaths a delivery owes and the test, on the kernel stack
  from its top (§9b).
- **A deadlock stops the machine.** The kernel writes one console line,
  `SOS: deadlock: every thread is blocked and nothing can wake one`, and stops
  with its own failing exit status, distinct from a process fault's. It ends no
  process, tears nothing down and attempts no recovery: on a system this small
  a deadlock is a design error, and which process to end would be a guess,
  since which thread blocked last depends on when the tick fell. The line names
  no process for the same reason, so the outcome is the same with the tick
  armed and without it. A process blocked while others can still run is not a
  deadlock and is not touched. A supervisor that wants to outlive a child that
  never finishes waits with a Timer armed, which also keeps the state from
  being a deadlock, and, when the Timer fires first, ends the child with
  `kill` (§8).
- **The tick does not stop when the machine idles.** While nothing is runnable
  the kernel keeps taking the tick, at the same period. A tick taken then has no
  running thread to charge, so it raises no reschedule. **The tick is per
  core**, at one period: each core charges its own running thread from its own
  comparator, core 0's armed before root's first entry and another core's when
  it comes up, both only when the image asks for a tick (§2.6). Stopping the
  tick while idle is not built (§11).

- **A ready list per level and a one-byte ready bitmap.** Pick-next takes
  the head of the highest nonempty level: a table load and a pop, the
  same code on every profile. Idle is not a level: the idle loop runs
  when the bitmap is empty.
- **Round-robin within a level.** A thread whose slice ends or that
  yields goes to the tail of its level. A thread preempted by a higher one
  goes to the head of its level, so it resumes ahead of the peers it was
  ahead of. A lower level does not run while a higher one is ready: strict
  priority, no aging, and a thread starved that way is runnable, not
  deadlocked.
- **Preemption on wake.** Readying a thread above the running thread's
  level switches to it on the way out of the trap that readied it: at the
  syscall's return, at the interrupt's return, or, for a wake made at a
  preemption point, when the operation that polled returns. A wake at or
  below the running level never preempts. A wake of a thread whose process
  is suspended (§8) readies nothing: the thread is `Suspended`, on no list.
- **Bands, not levels.** A process names its threads' priorities by band,
  `enum Priority { Background, Low, Normal, High, Rt0, Rt1, Rt2, Rt3 }` in
  the `sos` module, wire tags 0 to 7. `ThreadOp.Start` carries the band, and
  the thread's core as its second argument (below); a tag past 7 is the
  `BadArg` fault, decided after the right and before the thread's state. A
  process's first thread runs at `Normal`. No syscall
  accepts a system level from the process that will run at it, and no op
  tells a process its map.
- **A band map per process, in the kernel.** Each process holds a map from
  its eight bands to system levels, one nibble each in one word. A thread's
  level is read from the map of the process it runs in when it is started,
  which need not be the starter's, and stored plain. The simple map, every
  process's until its launcher says otherwise, puts `Background`, `Low`,
  `Normal` and `High` at 0 to 3 and each realtime band at 3, so its cap is 3;
  full access puts band `b` at level `b`, and only it reaches levels 4 to 7. Root's
  map is its image header's, which Blade emits from `[sos] priorities`: its
  `prio_map` carries `Background` to `High`, and its `rt_map` `Rt0` to `Rt3`,
  a byte each. Blade writes all four `rt_map` bytes when the manifest names
  any realtime band, each unnamed one at `High`'s level; a word that comes to
  zero is the version-3 header of an image that names none, and any other
  word makes the image version 4. A zero `rt_map` puts `Rt0` to `Rt3` at
  `High`'s level. A level past 7 stops the boot naming the band. Only the
  boot reads `rt_map`: the create door refuses a version-4 image, since no
  child's header is read, and the image builder refuses a child whose header
  states a realtime band. The stock
  root names all eight bands, at their own ranks, so its console's watchdog
  (§12) runs at `Rt1`, above a driver's `Rt0`. A launcher sets a
  child's map with `ProcessOp.BandMap(map)`, on `ProcessRight.BandMap`,
  between the create and the start; the last map set wins. Its answers, in
  the order they are decided: a handle without the right is `AccessDenied`;
  a child that is not `Created` (started, or `Gone`, which was always
  started) is the `BadState` fault; a word with a bit past its eight nibbles
  is the `BadArg` fault; a level above the caller's cap is the `BadArg`
  fault and sets nothing. A child's cap is the highest level of the map its
  launcher set, and so the most it may grant in turn; root's is 7, whatever
  its own map says, so a nibble past 7 is above every caller's. The kernel
  reads no child's band field, root never reads an image, and the spawner reads
  of one only what sizes its destination (§12), so a child's request has no
  run-time reader.
- **The section word.** Each thread may register one pair of machine
  words in its process's memory with `SECTION_WORD_OP(addr)`, made with
  `NO_HANDLE`: a depth the thread writes and a pending flag the kernel
  writes. While the depth is nonzero the thread is inside its section, and
  a preemption of it is deferred to its leave. Where the scheduler would
  start a sibling, another thread of its process, in its place on its core,
  as the thread leaves the processor or as the sibling is taken off the
  core's list, it runs the thread instead, at the thread's level, and sets
  the thread's pending flag; the sibling keeps its place at the head of its
  level. A sibling below the thread's level is no deferral: the thread runs
  ahead of it anyway, and the flag is not set for it. A thread leaves by
  clearing its depth and, if its flag is set, yielding; the kernel clears
  the flag when it finds the depth zero.
- **Preemption deferral, never mutual exclusion.** Each check reads the
  depth of the thread it is about, never a sibling's, and acts on that
  thread's core alone: a sibling running on another core runs on, and any
  number of a process's threads may be inside their sections at once. So
  data a section covers is under a real lock too. What the section adds is
  that the lock's holder is not preempted for a sibling on its core that
  would spin on the lock, which a sibling above the holder would do for
  good, since a yield never reaches a lower level. A thread that registered
  no pair is in no section, and nothing is deferred for it.
- **The section holds back no other process.** A thread of another
  process above a thread inside its section takes the processor from it,
  and that thread, back at the head of its level and still inside, runs in
  place of whichever of its siblings is picked next on its core. At a
  slice's end the sibling it kept the processor in place of is charged
  that slice: it goes to the tail of its level, as it would have after a
  slice of its own, so a thread of another process at that level gets its
  turn, and takes the processor from the thread inside as it would from any
  other process's thread. A section held for good starves only its own
  process's threads on that core, and a supervisor at a level they share
  runs to kill it.
- **What a section forbids.** A thread that parks, or ends itself with
  `ThreadOp.Exit`, while its own depth is nonzero faults the process
  (`FaultReason.SectionHeld`, 15, the line `SOS: process fault: parked
  inside its critical section`): a section keeps its thread on the
  processor until its leave, a park gives the processor up inside it, and
  an exit never leaves it. A sibling's depth is no part of it: a thread
  parks and exits as it would whatever its siblings' sections. A print
  inside a section parks through a console driver whose ring is full, and
  when a sibling holds the runtime's output lock, which it waits for by
  parking: both fault the process. A print inside a section is safe only
  while no sibling holds the lock and the console does not park.
- **Its registration.** The answers to `SECTION_WORD_OP`, in the order
  they are decided: a caller with no thread, a harness kernel's, is the
  `BadState` fault; an address that is not word-aligned is the `BadAlign`
  fault; a pair that does not lie in one writable row of the process's (an
  image row or one `map` installed: the copy doors' destination test, no
  device and nothing the process may execute) is the `BadArg` fault; a
  second registration by the same thread is the `BadState` fault. The
  registration clears the pending flag.
- **A row's removal unregisters.** The kernel keeps the pair's address and
  reads it as it decides who runs, so an unmap of the row that holds a
  thread's pair unregisters the pair first, before the row's memory can go
  back to its pool. The thread is then in no section: nothing is deferred
  for it, and its park or exit is no `SectionHeld` fault. A thread whose
  pair goes this way has lost its stack too when the pair is in its block,
  and faults at its next use of it. The process's teardown takes every
  row and every thread at once.
- **A depth raised from outside.** A thread raises its own depth as it
  runs, but the pair is memory others can write: a wait record delivered
  into a buffer placed on the pair, a sibling's store, or a launcher
  writing through the memory it keeps. A thread whose depth is raised while
  it is not running is inside its section from the first check that reads
  it: a ready one runs in place of a sibling picked on its core, and a
  parked one wakes inside it.
- **Its cost, and what it grants.** Entering and leaving cost no trap, and
  leaving one trap when a sibling was held back, for a thread that holds
  its own Thread handle where the runtime keeps it (every thread a `main`
  program or `thread_create(run:)` makes). A thread with no such handle
  cannot yield, so its leave does not, and the sibling it held back runs
  at the next switch. It grants nothing: the thread runs at most at a
  level the launcher gave the process, so a thread that never leaves
  starves only its own process. The runtime keeps each thread's pair in the
  thread's block, which a program shares with it, and registers it as it
  starts the thread, before any of the thread's own code runs: a `main`
  program's main thread at its start-up, and a thread `thread_create(run:)`
  makes at its entry. A registration the kernel refuses ends the process,
  so no thread the runtime starts runs without its pair. The block is at
  the top of the thread's stack, which may be in memory `map` installed. A
  thread the runtime did not start (a hand-assembled payload, or a program's own
  entry) has no pair until it registers one, and runs the runtime's windows
  in no section. `sos.Section` enters and leaves the calling thread's
  section: a leave with the section not held panics, since the depth would
  go below zero, which reads as inside for good, and an enter on a thread
  with no pair panics, since it would hold nothing back. The floor exports
  `sos_section_enter`, `sos_section_leave` and `sos_section_word`.
- **Every thread has an ID.** A thread ID names a thread and grants
  nothing: its slot's index plus one in the low `THREAD_ID_INDEX_BITS` bits
  and the slot's generation in the `THREAD_ID_GENERATION_BITS` above them,
  each board's HAL choosing the split below a lock word's top bit, which is
  the lock's waiters bit (below): 12 and 19 on the 32-bit boards, and 12 and
  20 on arm64, so 4,095 threads everywhere. An ID is opaque: only the kernel
  decodes it, and it is never stored outside the machine or sent anywhere,
  so it needs no portable layout. The generation moves on when the slot is
  freed, so a freed thread's ID does not name the next thread in its slot
  until the slot has been reused 2^19 times on a 32-bit board (2^20 on
  arm64): the waiters bit costs the 32-bit boards one generation bit, and
  halves how often a slot may be reused before its ID repeats.
  `THREAD_ID_OP`, made with `NO_HANDLE` as `PANIC_OP` is, answers the
  caller's own ID; it needs no right and cannot fail. Each board's kernel
  asserts at compile time that the two fields fit below its word's top bit,
  so no ID has the waiters bit set, and that the thread slab's floor fits the
  index field; the slab never grows past the index field, by an image's
  areas or a donation, and the image builder refuses an image whose thread
  total would, naming the bound.
- **Inheritance inside a process: the lock.** Every lock in a process is one
  machine word in the process's memory: 0 while it is free, else the
  holder's thread ID, with the waiters bit, `LOCK_WAITERS_BIT`, the word's
  top bit, set once a thread has waited for it. Every lock works this way:
  `sos.Lock`, the runtime's output lock, and the runtime's lock seams
  (§10.1). The kernel keeps no record per lock: each parked waiter names the
  word's address and the holder it found there.
  - **Acquire** is a compare-and-swap of 0 to the caller's own ID, with no
    trap. One that fails makes `LOCK_WAIT_OP(addr)`. The wait's `Ok` has two
    meanings, and the word tells them apart, read again after the wait: the
    caller's own ID, the bit aside, means a hand-off (below) made it the
    holder, and the take is done; anything else means the wait answered
    without parking, the lock having been given back or taken by another
    meanwhile, and the caller swaps again. No thread but the caller writes
    its own ID, and the kernel writes it only in a hand-off to it.
  - **Release** is a compare-and-swap of the caller's own ID to 0, with no
    trap, when the waiters bit is clear. When the kernel has set it, the
    holder leaves the word as it is, its ID with the bit, and makes
    `LOCK_HAND_OFF_OP(addr)`. Only the kernel sets the bit, and only in a
    word naming the holder, so a first swap that fails finds either the
    holder's ID with the bit or a lock the caller does not hold.
  - **The wait** reads the word through the copy-in door in the same trap
    as the park. A word naming a live thread of the caller's process sets
    the waiters bit in the word with a compare-and-swap on the process's
    memory, retried while the word names the same holder, parks the caller
    and raises the holder to the caller's level, and the holder of whatever
    lock that holder is parked on, and so on along the chain, until it gives
    the lock back. The park records its place in the order of lock parks, a
    count the kernel keeps and stamps into the waiter's slot. A word that
    names another holder or none by then was given back meanwhile, and the
    wait answers `Ok`. A thread's level is the highest of the level its band
    gave it at its start and the levels of the threads parked naming it as
    their holder; a raised thread that is ready moves to its new level's
    list, and one raised while parked elsewhere is woken onto it.
  - **The hand-off** gives the lock to one waiter, in one trap: the read of the
    word, the choice, the write and the wake. It chooses among the threads of
    the caller's process parked on the word the one at the highest level, and of
    those the one that parked first, by the order the waits stamped. A thread
    whose park ended early, at its deadline or at a wake, or that has exited, is
    parked on the word no longer and is never chosen. The word becomes the
    chosen thread's ID, with the waiters bit while other threads stay parked on
    the word and without it once none does, written with a compare-and-swap that
    expects the caller's own ID with the bit; or 0, when no thread is parked
    there. The chosen thread alone is answered `Ok`, as the holder, and readied;
    the others stay parked, now naming it as their holder, so they raise it, and
    the giver is brought back to the highest of its base level and its waiters'
    on other locks. A give that lowers the giver below a ready thread gives the
    processor up at its return.
  - **No barging.** From the hand-off's trap on, the word names the new
    holder, so no thread can take the lock between a contended release and
    the new holder's run: a thread that finds the word nonzero waits, and
    one at the giver's level that gives and takes again at once parks behind
    the thread it handed the lock to. A waiter is never woken only to wait
    again.
  - **The order holds from the park on.** A taker whose swap failed is not
    yet in the order: the kernel, not the taker, sets the waiters bit, in the
    same trap as the park, so between the taker's swap and its trap the
    holder can give the lock back with a swap and take it again, and another
    thread can take it. The wait reads the word fresh, so the taker then
    swaps again, or parks behind whoever holds the lock now. Once it has
    parked, every hand-off chooses by level and then by park order, so its
    wait ends after the waiters above it and the ones at its level that
    parked before it.
  - **A lock is handed on where it is given back.** The waiters park on the
    lock's own word, so a lock given back while its holder holds others is
    handed on at once, and a lock order with no cycle never closes the
    kernel's chain, however the locks nest. A wait whose walk would pass
    `LOCK_CHAIN_MAX` holders is still the `LockChain` fault, cycle or not
    (below).
  - **Every holder can be raised.** Every thread has an ID, a thread with no
    block too (it asks the kernel with `THREAD_ID_OP`), so the holder of any
    lock is named in its word, and a waiter above it raises it.
  - **No give is lost, on one core or two.** The protocol changes the word only
    by sequentially consistent compare-and-swaps of the word itself: a take's of
    0 to the taker's ID, a give's of the giver's ID to 0, the wait's setting of
    the waiters bit, and the hand-off's. So the wait's two steps, making itself
    a waiter and reading the holder, are one atomic step, a swap that sets the
    bit and expects the holder it read; and so are the give's, clearing the
    holder and reading the bit, a swap that expects the giver's ID without the
    bit. Two read-modify-writes of one word are ordered by that word's
    coherence, on every architecture, so no fence is needed between them. Either
    the wait's swap comes first, and the give's swap fails on the bit and the
    giver traps to hand the lock off; or the give's comes first, and the wait's
    swap fails on the changed word, which the wait reads again and, finding the
    holder gone, answers `Ok` without parking, and the caller swaps again. The
    wait's read, its swap and its park are one trap, which holds the kernel's
    one lock (§9b) throughout, and the hand-off's trap needs that lock too: a
    hand-off comes before the wait's trap, which then reads the word it left
    (the new holder's ID, behind whom the waiter parks, or 0, and the caller
    swaps again), or after the park, and can choose the waiter. Unlike a lock
    whose waiters flag sits in a second word, no give can fall between the
    waiter's read of the holder and its park.

  Both ops are made with `NO_HANDLE` and need no right: they act only on the
  calling thread and a lock of its own process, and a thread that holds no
  Thread handle of its own must still be able to wait and to give back. A
  holder is always a thread of the waiter's own process, and a raise is to a
  waiter's own level, so a thread is never raised above a level its own
  process's map gives.
- **The lock's answers.** Both ops first refuse a word the kernel cannot
  write: an address that is not word-aligned is the `BadAlign` fault, and a
  word outside one writable row is the copy-out door's fault, so no wait
  parks on a word the door refuses at the wait. A row can be unmapped while
  a thread is parked on a word in it; the holder's give then faults, at its
  own swap or at the hand-off's check, and the process ends, so no waiter
  is left parked for good. `LOCK_HAND_OFF_OP` then holds the word to the
  caller's own ID with the waiters bit: any other word, 0 or another
  thread's ID or the caller's without the bit, is the `BadState` fault,
  since the caller does not hold the lock or nobody waits for it. The word
  is not written and no waiter is chosen; the fault ends the process, its
  waiters with it. Then `LOCK_WAIT_OP` reads the word: 0 answers `Ok` at
  once, and the caller swaps again; the caller's own ID, the waiters bit
  aside, is the `BadState` fault, since the lock is not recursive.
  Otherwise the word without its waiters bit is decoded as an ID.
  An ID whose generation is its slot's names that slot's thread: one that
  has run and not exited is the holder if it is the caller's process's; one
  that has exited answers `Revoked` if it is the caller's process's or its
  process has died, since an exited holder answers `Revoked` whether or not
  its slot is still held; another live process's thread, live or exited, is
  the waiter's fault (below); and anything else (a free slot, a thread never
  started, an invalid thread) holds nothing, the `BadArg` fault. An ID whose
  generation is behind its slot's, by less than half the generation's range,
  names a thread that exited and whose slot was freed: `Revoked`. Any other
  ID (a slot field of zero, as a word holding the waiters bit alone has, one
  naming a slot the slab does not have, a generation ahead of its slot's or
  wider than the field) names no thread there ever was: the `BadArg` fault.
  A chain of holders, each parked on a lock the next holds, that comes back
  to the caller or would pass `LOCK_CHAIN_MAX` (4) holders is the
  `LockChain` fault (16, the line `SOS: process fault: a lock wait closes a
  cycle or passes the bound`). The bound is on each wait's walk forward
  from its own holder, not on a chain's length: a chain grows past it when
  a thread others wait on parks behind another chain. Every other wait
  sets the bit and parks. A holder that exits with `ThreadOp.Exit` answers
  every thread parked naming it with `Revoked`, and every later wait for a
  lock it still holds answers `Revoked` too; the kernel cannot see a lock
  nobody waits on, so the exit itself is no fault. While the caller is
  inside its own section, a wait that would park is the `SectionHeld`
  fault, as every park there is.

  **A stale holder.** A word left holding the ID of a holder whose slot has
  been freed since answers by how far the slot's generation has moved on,
  once per free: 2^19 frees wrap a generation on a 32-bit board, 2^20 on
  arm64.
  - **1 to 2^18 − 1 behind** (2^19 − 1 on arm64): `Revoked`, as for an
    exited holder. The waiter does not park, and the slot's thread is not
    touched.
  - **2^18 to 2^19 − 1 behind** (2^19 to 2^20 − 1 on arm64): the
    generation reads as ahead of its slot's, the `BadArg` fault, which ends
    the waiter's process. The slot's thread is not touched, unless it is a
    thread of that process, which ends with it.
  - **exactly 2^19** (2^20 on arm64): the ID names the slot as it is now,
    and is answered by the rules above for whatever is there. When that is
    X, a live thread of the waiter's process, the waiter sets the bit in the
    word, parks naming X and raises X, though X does not hold the lock. The
    waiter is answered only by a give of that word or by X's exit. X's own
    take of that lock then finds its ID with the bit, the `BadState` fault,
    and X's give of it, which would otherwise panic, hands the lock to the
    waiter.
- **Locks are process-local.** The kernel does not check whether a lock
  word's memory is mapped by another process. A wait that finds a thread of
  another live process as the holder is the `BadArg` fault of the waiter
  alone, after the line `SOS: lock wait: the owner is a thread of another
  process waiter=W holder=H`; the holder's process runs on. So a lock
  shared across processes is caught loudly, though only once a wait meets
  such a holder. A dead process's threads name no process: one that exited
  answers `Revoked` and an invalid one is the `BadArg` fault, with no line.
  A hand-off chooses only among its caller's own process's threads.
- **The runtime's lock seams.** Saw's runtime lock seams
  (`__saw_rt_lock_acquire` and `__saw_rt_lock_release`, which std's channels
  and `Mutex` take) are this lock on the word std gives each lock, with the
  calling thread's ID, from its block or, on a thread with no block, from
  `THREAD_ID_OP`. They keep these rules:
  - **No re-take.** An acquire that finds the caller's own ID in the word,
    the waiters bit aside, panics, naming the lock by its address, before it
    traps: the lock is not recursive, and no thread waits on itself.
  - **`Revoked` panics.** A wait that answers `Revoked`, the holder having
    exited holding the lock, panics, naming the lock, as the output lock's
    wait does.
  - **A plain wait.** The seam's wait runs with the thread's wait word at 0,
    so the park is plain: it answers only `Ok` or `Revoked`, never `Woken`
    or `TimedOut`, and a wake made meanwhile stays latched for the thread's
    next wakeable park. The seam never writes the word: it is 0 whenever a
    seam runs, since a driving wrapper (§10.1) writes it only around its own
    op, after the tasks it ran have run. A program that arms the word itself
    with `sos_wait_word` must not hold it armed across a runtime lock: a
    seam's wait then parks wakeable and can answer `Woken` or `TimedOut`,
    which panics.
  - **No give of a lock not held.** A release that finds neither the
    caller's ID nor its ID with the bit panics, naming the lock.
  - **A try that never waits.** `__saw_rt_lock_try_acquire` makes one
    compare-and-swap of the word from 0 to the caller's ID and answers 1 if it
    took the lock and 0 if not. It never traps, parks or panics. A word
    holding another thread's ID is busy, with the waiters bit or without, and
    so is a word holding the caller's own ID: a busy answer is not a re-take,
    so the try leaves the word as it was and does not panic, unlike the
    acquire. A lock a try took is the same lock: `__saw_rt_lock_release` gives
    it back, and hands it to a parked waiter if the kernel set the bit. The
    swap is sequentially consistent on both outcomes, which is more than the
    seam needs: sawlang's `runtime/ABI.md` asks only for an atomic read of the
    word and an acquire on success, because std orders the try itself, with a
    sequentially consistent fence before a waiter's retry and another after
    its release.
- **The lock's `sos` side.** `sos.Lock` is one word of its own, taken and
  given back with the calling thread's ID, which the runtime reads once at
  the thread's start and keeps in its block (every thread a `main` program
  or `thread_create(run:)` makes); a thread with no block asks the kernel at
  each take. The floor exports `sos_lock_take` and `sos_lock_give` over any
  lock word's address, `sos_thread_id`, `sos_lock_wait` and
  `sos_lock_hand_off`, and `sos` exports `LOCK_WAITERS_BIT`. `Revoked`
  comes back from `take` as the error, and a give of a lock the caller does
  not hold panics.
- **The runtime's locks.** Each window of the runtime's arena and of its
  pool heaps keeps its spin lock, which excludes, and runs inside the
  calling thread's section, which defers the holder's preemption: a thread
  above a preempted allocator is not left spinning on it. Nothing relies on
  a process's threads never running at once. A thread with no section pair,
  one the runtime did not start, runs its windows unguarded. The output
  lock is this section's lock:
  one word holding the holder's thread ID, for every thread, a thread with
  no block included; the recursion depth is the runtime's and only the
  holder touches it, a thread finding its own ID in the word, the bit aside,
  counting a take; every waiter parks with `LOCK_WAIT_OP`, and holds the
  lock when its wait answers `Ok` with its own ID in the word; and the last
  give of a lock whose waiters bit is set hands it to a waiter with
  `LOCK_HAND_OFF_OP`. A wait that answers `Revoked`, the holder having
  exited holding the lock, panics, naming the output lock. The output
  lock's wait reads every answer but `Ok` as that one, so a thread that
  prints with its wait word armed (`sos_wait_word`) while a sibling holds
  the output lock can be answered `Woken` or `TimedOut` and panic with the
  holder-exited line: a program that arms the word itself disarms it
  before it prints, as before it takes a runtime lock (above). The panic
  sink takes the lock and never gives it back.
- **Deadlines and wakes: the wait word.** A thread may register one doubleword
  in its own memory with `WAIT_WORD_OP(addr, clock)`, made with `NO_HANDLE` as
  the lock's ops are, and so are `PARK_OP` and `THREAD_WAKE_OP` (below). The
  second argument is a Monotonic Clock handle carrying `ClockRight.Read`, or
  `NO_HANDLE`: a deadline is a reading of time, which is the Clock's capability
  (§2.6), so only a thread registered with a Clock may write a finite one. The
  wake and the bare park need no right. The kernel keeps the address and reads
  the word, through the copy-in door, once per op, at the op's first park, for
  every park the kernel offers: `Wait` (and the wait leg of `ReplyWait`),
  `Join`, `LOCK_WAIT_OP`, `Call`'s room park and reply park, `Resolve`, and
  `PARK_OP`. Its values:

  | word | the park is |
  |---|---|
  | `0` | **plain**: no deadline, and a wake does not end it; a wake latches for later |
  | `UInt64.max` (`NEVER_NS`) | **wakeable**, with no deadline |
  | any other | **wakeable**, with that deadline on the Monotonic clock (§2.6); only for a thread registered with a Clock |

  A thread with no word registered parks plain, so a plain park is exactly
  the park a thread that never writes a word makes.
- **The order at an op that would park.**
  1. An op that can answer now answers as it would with no word: readiness
     wins over every deadline (a ready attachment, an exited thread, a
     settled reply, a lock found free).
  2. Otherwise the word is read. A finite deadline from a thread registered with
     no Clock is the `AccessDenied` fault: by the faults ruling (§5.7) it is a
     caller error, since the thread knows how it registered, and `AccessDenied`
     is what using a handle without its right is. Otherwise, on a wakeable word,
     a latched wake (below) is cleared and answers `Woken` without parking.
     `PARK_OP` is wakeable whatever its word, 0 and no word included, so it
     always reads the latch. Failing that, a deadline at or before the clock's
     reading answers `TimedOut` without parking. Neither is a park, so neither
     meets the section rule (above); a park inside the caller's own section is
     still the `SectionHeld` fault.
  3. Otherwise the thread parks. The kernel records the park's deadline and
     whether it is wakeable in the thread's slot, beside its latch: the word
     is read once per op, at its first park, and a write to it while the
     thread is parked changes nothing for that op. A `Call` whose room park
     ends in a stage goes on to its reply park inside the trap of whichever
     thread freed the slot, which cannot read the parked thread's memory as
     its own, so the reply park carries over the room park's recorded
     deadline and wakeability without reading the word again (§2.1).

  A park ends early at its deadline with `TimedOut` (§2.6), or at a wake with
  `Woken`. Either way the kernel takes the thread off whatever it is parked
  on, as the op's own wake would, and consumes nothing the op waited for.
  Each op's section says what its early end leaves: `Wait` (§2.2), `Call`,
  `Resolve` and `ReplyWait` (§2.1), `Join` (§8). A `LOCK_WAIT_OP` that ends
  early is taken off its holder, and the holder is brought back to the
  highest of its base level and its remaining waiters'. The waiters bit
  stays set, so the holder's give makes `LOCK_HAND_OFF_OP`, which passes the
  thread by and, when no other thread is parked on the word, writes 0.
- **The wait word's answers.** `WAIT_WORD_OP(addr, clock)` registers the
  calling thread's word; a later registration replaces the earlier one, its
  Clock or the lack of one included. In the order they are decided:
  - an address of 0 unregisters the word, and the `clock` word is not read;
  - the `clock` word: `NO_HANDLE` registers with no Clock; a word that names
    nothing, or names an object that is not a Clock, is the `BadHandle`
    fault; a Clock handle without `ClockRight.Read` is the `AccessDenied`
    fault;
  - the address: one that is not eight-aligned is the `BadAlign` fault, and
    a doubleword the copy-in door refuses at the registration is that door's
    fault.

  It answers `Ok`. The right is checked here, once: the kernel keeps the
  address and whether a Clock came with it, and nothing at a park asks
  about the handle again, so a bounded park stays one trap, and releasing
  the Clock handle later changes nothing for the registration. The word is
  read again at each op's first park, so a word whose row has gone by then
  is the door's fault at that park, as for any buffer (§2.2).
- **A bare park.** `PARK_OP` parks the caller on nothing. It is always
  wakeable, since a park on nothing that no wake could end would end only at
  its deadline, or never. It takes its deadline from the word, where no word,
  0 and `NEVER_NS` all mean none, and it reads the latch whatever its word.
  It answers `TimedOut` or `Woken`, never `Ok`, so its caller sees both
  statuses whether or not it registered a word.
- **The wake.** `THREAD_WAKE_OP(id)` wakes the thread `id` names. A thread
  parked wakeable has that park ended with `Woken` and is readied. A thread
  parked plain, or not parked, has its latch set, and its next wakeable park
  answers `Woken` at once. It answers `Ok`. The ID is decoded as
  `LOCK_WAIT_OP` decodes an owner (above): a thread of the caller's process
  that has run and not exited is woken; one that has exited, whether or not
  its slot has been freed since, answers `Revoked`, as an exited thread of a
  process that has died does; a thread of another live process, live or
  exited, and anything that names no thread there is (a free slot, a thread
  never started, an invalid thread, an ID naming no thread there ever was)
  is the `BadArg` fault. The wake writes no line of its own before that
  fault, unlike `LOCK_WAIT_OP`'s cross-process line: no memory is shared
  that the line would diagnose, and the fault line names the process. A
  thread may wake itself, which sets its own latch.
- **Who may wake whom.** A thread of the same process, by ID, with no handle
  and no right, on `LOCK_HAND_OFF_OP`'s terms: the op acts only inside the
  caller's process, whose threads already share every byte, and a thread
  that holds no Thread handle of its own must still be able to wake and be
  woken.
- **The latch** is one flag per thread, in the kernel. A wake that finds its
  thread parked wakeable ends that park and leaves no latch; any other wake
  sets it. It is cleared only when it ends a wakeable park, at the op, which
  answers `Woken` without parking. Plain parks neither read nor clear it, so
  a wait a thread makes with its word at 0 is never cut short, the runtime's
  lock waits and the output lock's among them (§10.1), and a wake made
  meanwhile is kept for the thread's next wakeable park. A thread starts with
  no word registered and its latch clear (§8).
- **Nothing here assumes one core.** A wake's "set the latch, or end the
  park" and a park's "check the latch, then park" are two kernel sections
  that cannot interleave because the kernel runs with interrupts masked, and
  because every kernel entry holds the one kernel lock (§9b), on one core or
  two. The word is read only by its own thread's trap, on whichever core
  that thread runs. A wake that readies a thread on another core tells that
  core (below). Expiry rides core 0's comparator with every Timer (§2.6), so
  a core-1 thread's expiry is such a cross-core wake; when Timers become per
  core, thread deadlines move with them.
- **The wait word's `sos` side.** The floor exports `sos_wait_word`,
  `sos_thread_wake` and `sos_park`. The runtime registers each thread's word
  as the thread enters its block, with the process's Clock once it holds one,
  and its task executor writes it around the waits it bounds (§10.1). The
  runtime exports the same two writes to a C caller, which has neither the
  Clock's handle nor the thread's block: `sos_rt_wait_until` writes the
  calling thread's word (a deadline, none, or 0 for a plain wait), registering
  it with the Clock first for a deadline, and `sos_rt_wait_clear` gives it back
  to 0. The word stays as written until cleared, and the runtime's own waits on
  the thread read it too, so a caller clears it as its wait ends. A thread ends
  itself from anywhere in its stack with `sos_rt_thread_exit`, through the
  handle its block holds, as it ends when its `run` returns.
- **Launching is a capability.** `process_create` requires the launch
  capability, `SystemRight.ProcessCreate`, minted at boot to the root
  server. The stock root gives it to one process at most, the spawner its image
  names (§12), which the image's other processes ask over a pipe
  (`drivers/procproto`). A hand-written root gives the right as it chooses.
- **The map is immutable from the start on.** A launcher sets it between
  the create and the start, and nothing changes it after: no remap
  syscall, no self-modification, no visibility into the map from inside
  the process (each process sees only its eight bands). Changing a
  running process's priority = restart it. (A future dynamic
  re-prioritization design could add a launch-gated syscall without
  disturbing anything here.)
- **No priority inheritance across pipes.** Inheritance chains through
  transferable PipeReplyHandles are ill-defined (the reply obligation
  migrates, and the thread that will answer may be in any process). The
  mitigations: (a) the convention that servers run at ≥ the max priority
  of their clients (the launcher assigns both, so this is enforceable
  policy); (b) preemption on wake, which switches straight to a receiver a
  post or a reply readies above the sender's level. Inside one process the
  lock above inherits, because there the holder is named and the levels are
  the process's own. **Not built:** the direct switch at an equal level,
  which would run such a receiver ahead of its level's list.
- **One kernel on every core, under one lock.** The kernel is one image that
  runs on each core the board gives it (`hal.CORES`). Every entry to it
  takes the one kernel lock and every exit gives it back (§9b), so one core
  at a time runs kernel code, and every kernel table is the lock holder's.
  The scheduler's state is per core: each core has its running thread, its
  slice and its reschedule flag, its own ready lists and bitmap, its tick's
  next deadline, and its own idle. The riscv32 `virt` board runs the kernel
  on two harts, arm64 on two cores and the ESP32-S3 boards on their two
  cores; every other board (the plain ESP32 runs on its PRO CPU alone), and
  riscv32's flat profile, on one.
- **Core 0 brings the other cores up.** It releases each before it loads root
  and waits for it to say it is up, holding the kernel lock, and prints
  `SOS: core N up` before the console's handover. The wait has no bound: a
  released core says it is up before it waits for the lock, so the wait ends,
  and one that never starts hangs the boot. (An ESP32-S3 board image also
  waits, bounded, for the released core to reach its entry, and stops the
  boot with `SOS: core 1 did not start` if it does not.) arm64 releases a
  core with PSCI `CPU_ON` over `hvc`. A released core sets
  up its own
  interrupt sources, says it is up, waits for the lock, which the first entry to
  user mode gives back, starts its tick and idles until a thread is placed on
  it. Core 0 takes every device line and serves every Timer (§2.6, §9).
- **A launcher grants a process its cores; each thread runs on one of
  them.** `ProcessOp.Cores(mask, main)` between the create and the start
  sets the process's set and its main thread's core (§2.7); unset, the set
  is the core of the thread that makes the child's `Start`, alone, so an
  image that places nothing runs every process where root runs, on core 0.
  Root may run on every core, its main thread on core 0 (§12).
  `ThreadOp.Start`'s second argument is the thread's core plus one, or 0 for
  the starting thread's core, decided after the thread's and its process's
  states: a core outside the process's set is the `BadArg` fault, and so is
  a 0 from a starter whose own core is outside it, which a launcher starting
  a thread in a child placed elsewhere must name. Every start passes the
  argument: `sos`'s are two-argument calls, and `Thread.start(band:, core:)`
  takes the core as an optional number. A started thread's core does not
  change; moving one is not built (§11). Which core of its set a thread
  runs on is the process's choice, and no protection. `CORE_OP`, made with
  `NO_HANDLE`, answers the core the caller is running on at that trap
  (`sos.this_core()`); it grants nothing and cannot fail.
- **Threads of one process run at once.** A process whose set holds two
  cores and whose threads are placed apart runs them at once, and nothing
  above relies on them not: the section is preemption deferral, never
  mutual exclusion, the inheritance lock's word changes only by
  compare-and-swap on each side, and the runtime's heaps are under real
  locks. A thread's core is a field of its slot, and the ready lists a
  thread goes on, and a wake's preemption test, are its core's; nothing in
  the scheduler keys on a process's core.
- **A change on another core reaches it by its reschedule interrupt.** A
  wake or a level change made on one core for a thread on another is
  compared against that core's running thread: a ready thread above it, or
  any thread made ready on an idle core, raises the core's reschedule flag
  and sends its reschedule interrupt (riscv32's software interrupt, one of
  the ESP32-S3's software interrupts between its cores), and the
  core switches at its own user-return. A running thread on another core
  whose level is lowered below a ready one there is told the same way. The
  interrupt's service does nothing else; what it asks for is in the flag,
  which the core reads under the lock, so a signal sent while it waits for
  the lock or is about to sleep is never lost. A deadlock is machine-wide
  (above).
- **A panic stops every other core before it prints or takes any device
  back.** Every stop of the machine takes the console back first (§9a), and
  that first claims a stop word; a core that loses the claim, or finds it set
  while it waits for the kernel lock, sleeps idle or waits out a retry,
  acknowledges and parks for good. The winner signals each other core
  (`hal.stop_core`) and waits for its acknowledgement for a bounded time.
  On riscv32 the signal is the reschedule interrupt, which brings a core
  running user code into the kernel, where its take of the lock finds the
  word set; a core in the kernel acknowledges at its next take of the lock,
  its idle loop's sleep, a preemption point (which parks it holding the
  lock) or its wait for a retry. On the ESP32-S3 the signal is a stop
  interrupt at the core's NMI, which no INTLEVEL masks: the core takes it
  wherever it is, in user mode or in the kernel, with the lock or without,
  acknowledges from the interrupt and spins. A core that never came up is
  sent nothing. Once the wait is over the board holds the core
  (`hal.hold_core`): on the ESP32-S3 it is stalled, and on the part the APP
  CPU, if it did not acknowledge, is held in reset as well; on riscv32
  and arm64 nothing more is done. On a board of one core there is no other
  core to signal.
- **The stop's wait is the one bounded by the clock**, one millisecond per
  core. A host that stalls the other core for longer lets the stop go on
  without its acknowledgement, and the outcome is the same: the stop reads
  nothing that core may be changing (its own registers, its own thread's
  frame, the stop and acknowledgement words), the core can take the kernel
  lock no more (every take polls the word), and it parks at its next entry,
  sleep, preemption point or wait. What it can still do meanwhile is run the
  user code it was running, or finish the kernel section it was in, so the
  stop's own lines and status stand, and the late core's last writes are its
  own. A core that stops the machine without the lock (a fault taken in its
  lock spin, its sleep or its retry wait) runs the stop on its entry stack.

## 8. Thread & process lifecycle

**Two phases, inert until started.** `SystemOp.ProcessCreate` (on the caller's
System handle, gated by `SystemRight.ProcessCreate` — processes are minted by
the System, §12) takes two allocations (`Memory` handles, §2.5) — a read-only
image blob and the child's destination RAM — and returns a process with an
address space, a recorded entry and stack, a pid (§2.7), and no thread.
`ProcessOp.Start` (on the child's handle, gated by `ProcessRight.Start`) mints
the first thread at that recorded entry and makes it runnable at the child's
`Normal` band (§7), on the main core its launcher's `ProcessOp.Cores` named, or,
with none, on the core of the thread making the start, which then becomes the
child's one core (§7); the caller keeps running unless that band's level is
above its own on the caller's core. The ordering is the soundness argument for
the launch flow: whatever a
launcher gives a child must be complete at its first instruction, and the start
call is the barrier that makes a half-populated table unrepresentable — with no
synchronization invented. The barrier covers threads too: a thread made through
a `Created` child's handle is inert, and `ThreadOp.Start` on it is a `BadState`
fault until the child has been started, so no thread of a process runs before
its `Start`. **A second `start` is a `BadState` fault**: broken code, and the
caller is the one that started it the first time. **A process that is never
started is not leaked**: when nothing names it any more it is torn down as if it
had exited, and its record and body come back (§2.7). **A malformed image is a
`BadImage` status, not a fault** — the one caller-supplied thing that does not
end the caller, because image bytes are data a launcher was handed rather than
something it wrote (the `from(raw:)` precedent). **What was validated is what
is placed**: the image's header and segment table are read out of it once,
judged as read, and placement reads that copy and never the image's records
again, because the image is memory, which another process may be able to write
while the kernel places it (a wait record delivered at one of placement's
preemption points included).

**The fault rule, and how teardown ends.** A thread fault kills its process and
the teardown runs unconditionally; what happens after forks. Process 0 — root,
the one image the kernel loads (§12) — stops the machine. Root's panic, its
faults (a syscall fault, a trap, a delivery's fault) and its kill are kernel
panics: like a panic in the kernel, each takes the console back over any claim
and writes root's lines, its panic text included, before the machine stops
(§9a), with the failing status of the kernel's own vocabulary each already
stopped with. Root's exit stays what it is, its teardown line and then the
stop with its code; it is a stop, so under a claim it too takes the console
back first. **Any other process reschedules**: its threads are removed from
the ready lists (leaving everybody else's), the objects bound to it are
invalidated, its handles are released, its protection rows go back and its
body is freed (§2.10), and the path ends in the scheduler rather than in a
stopped machine. Children die with the machine when root ends, uncounted. A supervisor may read `get_status` through the handle it
holds — which outlives the child, because the teardown closes the handles in
the dead process's table and not in its creator's — or be woken by the death
(below). The teardown (`end_process`) lives in the scheduler module beside
`pick_next`, because the reschedule can idle, idling delivers, and delivery
reaches back down into the copy doors; so the copy doors report a bad buffer,
and the callers above the switch point terminate on it. A door reached from a
delivery has no caller to report to, so it records the fault and the
scheduler ends the process at the next switch point, the idle loop's turns
included: every return to user mode passes one first, so no instruction of the
process runs after the trap in which the fault was recorded.

**A process can also be ended by another**, through `ProcessOp.Kill` on a
handle carrying `ProcessRight.Kill` ("Kill", below), as well as by its own
exit or fault or, never started, by the loss of its last name. `Exit` through
another process's handle stays the `NotSelf` fault (§2.7): ending another
process is the kill's, on a right of its own.

**An end across cores.** No process is torn down while another core runs its
user code, whatever ends it: its own exit, a fault the kernel raises against it
or a trap of one of its threads, a kill, or a delivery's or an area op's fault
(§2.1). Such an end is owed instead: the process is *doomed* with it (its kind,
its code and, for root, the machine's status), the core running it is sent its
reschedule interrupt, and the thread whose call or trap decided the end waits,
without the kernel lock, until no other core runs the process (§9b). The first
doom stands: a process already owed an end keeps that one and a later end of it
records nothing, so its status word and every line about its death are the first
end's. The lines an end writes as it is decided (an exit's code, a fault's
reason, a panic's text, a trap's registers) are written by the end that is owed,
and a delivery's or an area op's fault line, which has no caller of its own, as
the end is made. A core never returns to a doomed process's user code and makes
none of its calls: every take of the lock before a trap or a retry, and every
return to user mode, asks whether the running thread's process is owed an end,
and makes it there once no other core runs the process, or waits again. So the
end is made by whichever core first holds the lock with the process off every
other core, and a thread of it on the core that loses finds itself torn down.
The thread whose op decided an area op's end does not wait for it, as it does
not for a delivery's. Two ends of one process made at once on two cores end it
once. Root is never doomed: its end stops the machine, every other core with it.

**A process can end itself as a panic.** `PANIC_OP`, made with `NO_HANDLE`
in the handle register, ends the calling process as `Faulted` with the
reason `Panic`, and the kernel writes the text the caller hands it on its
fault line. It is how a runtime ends a process that cannot go on (a panic,
a refused free, a failed start-up), so a supervisor
reads one word for every such end, and what a panic does is the kernel's.

- **It names no object and needs no right.** The dispatch intercepts it
  before the table lookup (§5.7), so every process can reach it, one
  started with no tag and one that holds no handle included. It grants
  nothing: a process can already end itself by naming a handle it does not
  hold, and this op ends it the same way with a reason a supervisor can
  tell apart. It is no print channel: it is made once, its line is bounded,
  and the caller does not survive it.
- **Its arguments** are the text's address and its length. The kernel reads
  at most `PANIC_TEXT_BYTES` and cuts a longer text there. The text is read
  through the copy-in door on that door's terms (§2.2): the whole buffer is
  checked before any of the line is written, and a zero length reads
  nothing at any address. A buffer the door refuses ends the caller the
  same way, and the line carries `text unreadable:` and the door's reason in
  place of the text.
- **The line** is the fault line with the text last:
  `SOS: process fault: the program panicked process=N text=TEXT`. The text
  is untrusted: one trailing line break is dropped, and every other byte
  outside printable ASCII (0x20 to 0x7E) is written as `?`, so the text can
  neither start a line nor move a field before it. The teardown line
  follows, as at every death.
- **What a supervisor reads** is `Faulted` with `FaultReason.Panic` (14) in
  the code, through `get_status` and the wait record alike. The text is not
  in the word.
- **Root.** A root that panics stops the machine after its teardown with
  the kernel's `Panic` exit status, the one a panic in the kernel stops it
  with, so a panic reads the same whichever side raised it.
- **Its answers, in order.** `PANIC_OP` with any word but `NO_HANDLE` in the
  handle register is looked up as every op is: a word that names nothing is
  the `BadHandle` fault, and a handle naming an object is the `BadOp` fault,
  since no kind's table reaches the number. The op itself has no refusal.
- **Cost.** A fault's: one teardown inside the caller's trap, and a line no
  longer than `PANIC_TEXT_BYTES` beyond the fault line's own fields, written
  with interrupts masked (§9a's reclaim).

**What is built.** The fault rule, whole. `get_status` as
`ProcessOp.GetStatus`, gated on `ProcessRight.Stats`, answering the one
fixed-width word (kind in the high bits — `Running` beside the three below —
code in the low). Thread `Start`/`Join`/`Exit`/`Yield`; `Start` carries the
thread's band (§7). Every thread has an ID, and `LOCK_WAIT_OP` and
`LOCK_HAND_OFF_OP` are the in-process lock (§7), and `WAIT_WORD_OP`,
`THREAD_WAKE_OP` and `PARK_OP` the wait word's ops (§7).
A joiner parks on the target's list and is answered exactly once through the
funnel §2.2 describes. A joiner whose wait word is wakeable (§7) can be
answered `TimedOut` or `Woken` instead: it is taken off the target's list and
the target is untouched, so a later `Join` reads its code as any join does. A
thread starts with no wait word registered and its wake latch clear: a slot's
latch is reset when the slot is reused, so a wake latched for a thread never
reaches the next thread in its slot.
Process waitability (below). Not built: a thread handle is not waitable —
attaching one is a `NotWaitable` fault, and it is the last kind for which that
arm is a scope line rather than a statement about the object.

**The status word has a neighbour.** `get_status` answers whether and how a
process ended; `ProcessOp.Stats` answers what it cost, in traps, split by cause
class, and which process it is, by pid (§2.7). Both are gated by
`ProcessRight.Stats`, so a handle that may read how a process ended may read
what it cost; how it died beyond the word is `Death`'s (below), and waiting on
a process is `ProcessRight.Wait`'s, a bit of its own.
Both survive the death, in the process record (§2.7). The status word is written
there at the death and the final trap counters are copied there as the teardown
frees the body, and the `Gone` record lives while some reference names it (a
handle entry, including a minted sibling's entry, or an attachment). Those
holders are the only readers there can be, so the record is reclaimed when the
last of them goes, however it goes, though never before its own teardown has
ended (§2.7). A mapped stats-region reader can also see the dead process's
counters in its body's row until a create reuses the body.

- **A thread fault kills its process.** The process exits with a
  fault status; there is no per-thread fault recovery (a faulted
  thread shares mutable state with its process — "keep running minus
  one thread" is silent corruption). Kernel teardown-on-exit/fault
  runs unconditionally (§2.10).
- **A stack that ran past its bottom faults the process.** The loader plants
  a guard, 256 words of `0xCA9A21E5` (1 KiB), in the lowest words of the
  stack grant (the first thread's stack, which is the destination's top
  `ROOT_STACK_LEN` bytes, less the hardware guard below) when it places an
  image, root's or a child's. At
  the head of every trap, interrupts included, the kernel reads sixteen of
  its words, spread over it, from the running thread's process, and the
  panic op, and a process's exit (`ProcessOp.Exit` or its last thread's
  return), read all of them first; a word that is not the guard's ends the
  process with `FaultReason.StackOverflow` (17, the line `SOS: process fault:
  stack overflow process=N`). Beneath the stack lies the process's own
  arena, so without the check a stack that ran too deep corrupted the arena
  and the process went on with it. The guard is wide because the frames of
  an overflow write few of the words they cover. The check finds an overflow
  at the first trap after the frames wrote a word it reads: it is a
  backstop on every tier and the only overflow detection on the Flat tier,
  not a bound. The part of the stack the guard holds is the process's to
  use only at the cost of the fault. Another thread's stack, which the
  process's runtime takes from its arena, is not covered: the kernel does
  not know its bottom.

  **On a tier that isolates the hardware holds the bottom first.** The
  destination's top `ROOT_STACK_LEN` bytes are the stack grant and, below it,
  one page (`STACK_GUARD_BYTES`, 4 KiB) that the loader grants in no row: a
  page the translation tables of arm64 leave unmapped, and bytes no PMP
  region of riscv32 covers. A store, load or fetch of the first thread's
  stack there is the hardware's denial, and the kernel, which reads the
  fault's address, ends the process with `FaultReason.StackOverflow` as the
  band does, at the first byte past the stack's bottom and not at a later
  trap; its line, `SOS: process fault: stack overflow process=N`, then
  carries ` tval=` and the address, which lies in the guard, then the
  registers every fault line carries (` ra=`, ` sp=`, ` caller=` as the HAL
  gives them). The hardware
  guard is checked first: the trap's own address decides before the band is
  read, since the frames that reached it have written the band on their way.
  A frame of a kilobyte or two cannot step over a page. The guard is address
  space and not memory in the process's use, but it is bytes of the
  destination: the stack length the HAL states (`ROOT_STACK_LEN`) includes it,
  so a process's usable stack is the same 16 KiB on every profile and its
  region is a page longer on the isolated ones (the image builder takes the
  length from the HAL, and a segment may not reach the guard). The flat
  profile and the Xtensa boards cannot deny an access, have no guard page
  (`prot_isolated()` is false and the guard is no bytes), and keep the band as
  their only detection; on every profile the band stays as the backstop for
  an overflow the hardware's guard does not see, a stack the kernel does not
  know, and the tiers' exit and panic checks.
- **The first thread's stack is measured.** As the loader places an image it
  also fills the stack grant above the guard band with a paint word
  (`kcore.stackdepth.STACK_PAINT`), one pass over the stack at load. As a
  process ends, whatever the end (exit, fault, kill), the teardown scans up
  from the top of the guard for the first word that is not the paint, and the
  peak is the bytes from there to the stack's top. The teardown line is
  reported as the `stack=N/L` field of the peak line (§2.9), `L` being
  the stack grant's length, `ROOT_STACK_LEN` less the guard below it, the
  same on every board. A stack that
  ran into the guard reads as nearly all of `L`. Only the first thread's
  stack is measured: the stacks a process's own threads take from its arena
  are not painted. A word the program wrote with the paint's own value reads
  as untouched, which can only under-report by that word.
- **A thread's tasks end with it.** The runtime closes a thread's background
  tasks (§10.1) as the thread ends, through `sos.exec.end_thread_tasks()`,
  which cancels and joins every task the thread still holds (Saw's
  `__saw_background_close`) and gives the thread's runtime record back.
  `sosmain` calls it after `main` returns, and a `thread_create(run:)` thread
  after `run` returns. An `@export _start` program owns its threads' ends and
  calls it as each thread's last Saw code; a thread that ends without it
  abandons its tasks with it. `Process.exit` does not close: the teardown
  frees every object and the whole region at once, so nothing a close would
  release outlives it; a close runs program code, since a cancelled task
  finishes through its own; it can wait without bound, on a task that ignores
  its cancel or is parked in a join; and an exit is often made inside a
  task's turn, where a close panics. `Thread.exit` does not close either, for
  the last two reasons, and a thread that ends that way leaves its executor
  record and its runtime record claimed.
- **No thread kill.** Threads are expected to be pool workers: created at
  startup, draining task queues, dying at process exit. Work completion is a
  task-level concept (channels/Events), not a thread concept. A
  wedged/hostile thread is a process-level problem by the fault rule.
- **Thread handles are waitables** (level-triggered ready when the
  thread has fully exited) — the observability that join traditionally
  provides, needed only for safe stack reclamation when a dynamic pool
  scales down (thread stacks are userspace memory passed to
  `thread_create`; reuse before real exit is a use-after-free). v1
  fixed pools never use it. Not built.
- **Process handles are waitables** (ready on exit, any cause) — the
  primitive userspace supervision parks a Waiter on, and the existing Process
  object being waitable rather than a new kind (§2.7). §2.2's
  `waiter.add(handle, key)` takes a Process handle on `ProcessRight.Wait`,
  which only the creator's handle carries (§2.7). Readiness is the record being
  `Gone` whatever ended it, and the payload the wait record carries is exactly
  the status word the next bullet defines (`WaitTag.Process`,
  `WaitPayload.Process(status:)`). It adds no vocabulary to this section; it
  adds a second door onto its word. **Death is a terminal level**: the
  delivery consumes nothing, so a waiter attaching after the death still wakes
  and a second wait answers the same word — which is what makes supervision
  race-free, since there is no window in which a death can be missed. The
  attachment counts as a reference on the process record (§2's counted-kinds
  table), so a watched dead process's record survives until the watcher
  detaches. **The ordering:** the kernel notifies once the status word is
  recorded and before the teardown runs, but a notification only queues a
  thread, so the woken supervisor runs after the teardown has completed and no
  observer ever sees a half-dead process. The deadlock predicate has no arm
  for it: a death arrives from inside the thread set, or from a delivery made
  while the kernel idles that finds a parked thread's buffer gone (the idle loop
  ends that process before it asks, and the end wakes the supervisor), so a
  supervisor parked on a live child is not idle-and-doomed — the child's own
  threads are runnable — and one parked on a dead child was already woken.
- **`process.get_status()`**, gated on `ProcessRight.Stats`: one fixed-width
  status word — kind in the high bits (`Exited | Faulted | Killed`), code in the
  low 16 bits (exit code, or a fault-cause tag; a deadlock ends no process and
  is not one), so an exit code wider than that is read as its low 16 bits.
  `Killed` is written only by a kill, with the code its killer passed (below).
- **`process.death()`**, `ProcessOp.Death`, gated on `ProcessRight.Death`:
  the death record (below), the rest of how the process ended.
- **`process.kill(code:)`**, gated on `ProcessRight.Kill` (below).
  Cooperative-first teardown stays the norm; kill is the capability-gated
  escape hatch that makes userspace supervision real against wedged/hostile
  processes. This answers §4's kill-tree question: kill is
  process-granular only, with no kernel trees — supervision topology is
  userspace's.

**The death record.** The kernel keeps, for every death, what a supervisor needs
to say how the process ended beyond the status word, and `ProcessOp.Death`
answers it through a copy-out record, as `Stats` does (§2.7). It is read
through a `Gone` process's handle, which is what it is for.

- **The right.** `ProcessRight.Death`, a bit of its own and not `Stats`',
  because the record says more than whether a process is alive: a panic's
  text is the process's own words. It is in the one Process default set
  (§2.7), so a launcher's handle onto its child carries it, root's and the
  handle `ProcessSelf` mints too, and a launcher reports its children's ends.
  It is never in the observe set, so a server's sender handle (§2.1) and the
  handle a walk or a lookup answers (§2.8) learn that a process ended, through
  `GetStatus`, and not how. It moves as every right does.

- **The record**, sixteen doublewords and then the text: the §8 status word,
  the pid, the cause (`DeathCause`: exited, killed, a fault, a trap, a panic,
  or a lock wait naming another process's thread), whether the kernel printed
  the death's lines itself (below), a trap's cause word, pc and address in the
  HAL's terms, the pid of the process whose thread owned the lock a wait
  named, the teardown's counts as its line prints them, and the panic text's
  length; then the text, `PANIC_TEXT_BYTES` of room, as the kernel's line
  prints it: printable ASCII, every other byte `?`, a final line break
  dropped, cut at the bound, or `text unreadable:` and the copy door's reason
  for a text the door refused. A live process, `Created` or running, reads the
  `Running` word, its pid, and nothing else.
- **Where it is written.** Where each line about the death is decided, at
  every death, whether or not the console is claimed, so there is one path:
  the panic op copies the checked text into the record and the line prints it
  from there. It lives in the process record, which outlives the body for as
  long as a handle names it (§2.7), and a create empties it.
- **`printed`** says which way the console went: set when the kernel wrote the
  death's lines, clear when a console claim held them back (§9a), so a
  supervisor that prints the record knows whether it is the only one that
  will.
- **Its answers, in order.** A word that names nothing is `BadHandle` and a
  handle without `Death` is `AccessDenied`, on §5.7's dispatch order; a
  capacity below the record's size is the `BadArg` fault; a buffer the copy
  door refuses ends the caller, as for every record. It allocates nothing and
  charges no quota.
- **A death nobody can read.** A process whose last name is gone at its death
  has a record no handle can reach, reclaimed as its teardown ends (§2.7). Its
  lines are printed, or counted as held back under a claim (§9a).

**Kill.** `ProcessOp.Kill(code)`, gated by `ProcessRight.Kill` on the handle
used, ends the process that handle names. It is the one way a process ends
another. The death is an exit or a fault in every respect but its cause: the
status word reads `Killed`, and everything §2.10 and this section say of a
death, its notification and its teardown holds for it.

- **The right.** `ProcessRight.Kill` is in the one Process default set (§2.7),
  so the handle `ProcessCreate` mints a launcher carries it, and the launcher
  supervises with it; so do root's own handle and the one `ProcessSelf` mints.
  On a process's own handle it ends nothing (below), and it is there because one
  list serves all three minters and because a process may give a sibling of its
  own handle to a watchdog it means to be stoppable by. Rights ceilings cap it
  like every right (§2.7): a process whose Process ceiling lacks it obtains no
  handle carrying it from `ProcessSelf` or `ProcessCreate`, so it kills only
  through a handle it was given. The observe set never carries it (§2.7), so the
  sender handle, the process walk and the lookup by pid (§2.1, §2.8) never kill:
  a tool cannot kill what it lists (§2.8). It moves as any right moves:
  `Transfer` gives it on, and a `MINT_OP` keep mask strips it, so a supervisor
  may be handed a sibling that watches a child and cannot kill it.
- **The code.** The op takes one argument word, the killer's code. The kernel
  reads no meaning into it and accepts every word. The status word keeps its
  low 16 bits, as it keeps an exit code's (above), under the kind `Killed`, so
  a watcher learns that the process was killed and reads the low 16 bits of
  the reason its killer recorded.
- **Its answers, in the order they are decided.** A Process word that names
  nothing is the `BadHandle` fault and a handle without `ProcessRight.Kill` is
  `AccessDenied`, on §5.7's dispatch order. Then:
  - A handle naming the caller's own process is the `NotSelf` fault. A process
    ends itself with `Exit`, and which process a handle names is its holder's
    to know, as it is for `Exit` through another process's handle (§2.7). A
    `Gone` process's handle never names the live caller, so it is never this
    fault.
  - A `Gone` target answers `Revoked`, as every op on an invalid object does
    (§2.10), and nothing changes: its status word keeps the death it already
    recorded, so a supervisor reads the first cause and never a later kill's.
    It is a status because the caller could not have checked: the target can
    exit, fault or be killed by another holder between any check and the kill.
  - A `Created` target is the `BadState` fault, and nothing changes in it: no
    teardown runs, no status word is written, and it can still be started.
    Nothing runs in it, so there is nothing to kill. It is a fault because the
    early kill is an ordering the programs arranged and could have checked. No
    observing op answers a never-started process (§2.8), and a Process handle
    does not travel in a message (§2.1), so a handle carrying the right onto a
    child reaches a process other than its creator and itself only through
    `Give` into that process's boot set while that process is `Created`, and
    such a holder can name the child before the child's start only if it was
    started first. That is the launch order, chosen by the launchers, and a
    contract between cooperating programs is theirs to keep, as the one-Waiter
    rule is (§2.2). It is also how `Start` and `Give` answer a child in the
    wrong state (§2.7). So a launcher starts a child before it starts, or gives
    a handle carrying the right onto that child to, any process that may kill
    it. A launcher that wants a never-started child gone releases its handle
    instead: the child is torn down once every handle and attachment naming it
    has gone (§2.7).
  - A running target is torn down (below).
  - The kill answers `Ok`, with no value, once the teardown is done; a kill of
    root does not return (below).
- **Root.** A handle onto root carrying the right comes only from root: its own
  handle, given on, or a sibling minted from one. A launcher that gives such a
  handle away gives the authority to stop the machine, because killing root ends
  it as root's own exit does: its teardown runs and the machine stops, every
  other process ending with it, uncounted: no end the kill owes another process
  (below) is paid first. The machine stops with the kernel's own failing exit
  status for a killed root, distinct from a process fault's and a deadlock's,
  whatever code the killer passed: root's status word has no reader once the
  machine has stopped, and a killed root is not a clean finish. Root's own
  `Exit` passes its code through as the machine's status, so a root that exits
  with that number reads as a killed one, as a root exiting with a fault's or a
  deadlock's number already reads as a fault or a deadlock.
- **When it is done.** A kill of any process but root, whose kill stops the
  machine (above), is complete when its call returns. The teardown runs under
  the kernel lock (§9b), takes no interrupt in kernel mode (§9) and has no
  preemption point, and no thread of the target runs user code while it runs
  (below), so from the moment the status word is written until the call
  returns no thread of the target runs and no other core enters the kernel.
  Nobody, the caller included, can observe the target between alive and
  `Gone`, and a `GetStatus` the caller makes next reads `Killed`. A target
  another core is running is doomed with the kill (*An end across cores*,
  above), and the call waits for that core and is made again: it answers `Ok`
  once the end it owed is made, by either core, and `Revoked` when the target
  was already owed another end, once that end is made. The ends the kill owes others are paid
  at the switch point its return passes, before any thread runs (above): the
  teardowns of the `Created` processes whose last name the target held (§2.7),
  and the end of any process one of whose parked threads the teardown answered
  and found its buffer gone (`BadBuffer`, §2.2) or its call's record rewritten
  past what a message may carry (`BadArg`, §5.7). That process can be the
  caller's own, when a sibling of the calling thread was parked watching the
  target with a buffer since unmapped; it ends there, and the kill's answer is
  never read. The target's watchers are notified as at every death (above): once
  the status word is written and before the teardown, and a notification only
  queues the woken thread, so a watcher runs after the call returns and finds
  the target torn down whole.
- **There is no dying state.** A process ends only inside one trap, which runs
  its teardown to completion before any thread runs again: its own thread's exit
  or fault, a kill, the trap that drops a `Created` process's last name, or the
  trap or idle turn whose delivery found a parked thread's buffer gone, whose
  switch point pays that end (above). Every return to user mode passes a switch
  point, so no end is pending when a kill is made but one another core holds
  up, and the caller's syscall holds the kernel lock. So there is no target
  exiting or faulting "at the same instant": a kill finds its target
  `Created`, running, owed an end, or `Gone`, and one that exited first is a
  `Gone` target. An end another core holds up is the only one pending: no
  thread of that process runs meanwhile, and the kill finds the end it owes
  already decided.
- **No thread of the target is running.** The running thread is the caller's,
  and a thread of the target runs on this core only while the target is the
  caller, which is the `NotSelf` fault above; one another core runs holds the
  teardown up until that core has entered the kernel (above). One another core
  saved at its trap and has not yet run in the kernel is torn down as it
  waits for the lock, and that core finds it gone when it takes the lock and
  runs what is next (§9b). Each of its other threads is inert (made and not
  started), ready, blocked or parked, or has exited, and the teardown treats
  each as it does at an exit or a fault (§2.10's order). A ready thread comes
  off the ready lists, and every other process's ready threads stay. A thread
  blocked in a wait (on a Waiter, whoever owns it, in a `Join`, or parked in a
  fused `Call` or a `Resolve`) is taken off that list and never answered, since
  it never runs again. Every thread that has not exited is invalidated, and
  another process's thread joining one is answered `Revoked`; one that exited
  keeps its exit code for a late `Join` (§2.10).
- **Calls into it and out of it** end by §2.1's abandonment rules, as at any
  death:
  - A thread of the target parked in a call on another process's connection
    has its claim abandoned, so that server's later `reply()` answers
    `Err(PeerClosed)`; a message it staged that the server has not taken is
    still owed to the outlet, as any message whose claim has gone is (§2.1). A
    thread parked for room had staged nothing, and its message is never posted.
  - The obligations the target holds, in its table or in an attachment on one
    of its Waiters, are released, so the client each one answers, parked in a
    `Call` or watching its claim, is told `PeerClosed`. An obligation the
    target passed on is no longer its own, and its client waits on the process
    that holds it now.
  - An outlet whose last handle the target held goes too, and with it what is
    still staged there (§2.1): each message not yet taken is abandoned, so its
    client, parked in a `Call` or watching its claim, is told `PeerClosed`, and
    so is every caller parked for room on that connection. A message already
    taken is not staged; its client waits on its obligation (above).
  - Another process's thread parked on one of the target's Waiters is answered
    `Revoked` (§2.10).

  The caller may be on either side. A thread of the caller's process parked in
  the target's pipe cannot be the thread making the kill, since a parked thread
  makes no call, but a sibling of it can: the parked thread is answered
  `PeerClosed` by the rules above, unless the target passed its obligation on,
  and runs after the kill returns. A thread of the target parked in a call on
  the caller's connection, once its message was staged, leaves the caller an
  obligation, held or still to be taken, whose `reply()` answers
  `Err(PeerClosed)`.
- **What else it leaves behind** is what any death leaves, in §2.10's order:
  its bound objects invalidated (its Timers disarmed, its Waiters' attachments
  released), its handle table released (an Interrupt it held destroyed and its
  line bindable again), what survives disowned, its domain cleared, its ledger
  cleared and its body freed. Memory it was given comes back as its grant
  rows' references and its handles go, unless something else still names it
  or, for a pool, something allocated from it is still out (§2.5).
  Its record keeps the status word, the final trap counters and the pid while
  a reference names it (§2.7).
- **Children are not touched.** The kernel records no parent or child (§2.7,
  §5.3), so a kill ends exactly the process its handle names, and the processes
  the target created run on. The handles the target held on them are released
  with its table: a `Created` one whose last name that was is torn down (§2.7),
  and a running one keeps running, killable by any other holder of a handle
  carrying the right, and by nobody if the target held the last such handle. A
  supervisor that wants a subtree gone kills each process in it, so it keeps a
  handle carrying `ProcessRight.Kill` onto each: a pid grants nothing (§2.7),
  and a spawn service that records the tree by pid keeps the handles with it.
- **What kill is not.** It is not a thread kill; there is none (above). It is
  not a signal: the target is not told, runs no code after it, and cannot
  catch, mask, defer or clean up after it, so state it shares with a survivor
  (a region, a protocol over a connection) is left as its last instruction
  left it. It is not asynchronous: it is complete when its call returns
  (above), and there is no pending kill to observe or to cancel.
- **Cost.** A kill costs its caller one teardown inside its own call, the work
  an exit or a fault costs the dying process's trap: the owner sweeps over the
  slabs and the release of the target's handle table (§2.10), each bounded by
  the slabs' capacities and the longest table (§3), then, root aside, the
  ends it owes others at its switch point (above), each a teardown bounded
  the same way. None of it has a preemption point, so for its length it is
  interrupt latency for the whole machine. It counts as one syscall in the
  caller's `Stats`, and nothing is charged to the target once its teardown
  has begun (§2.7).

**Label.** `ProcessOp.Label(buffer, len)` names a `Created` process for the
stats page, gated by `ProcessRight.Start` on the handle used: the launcher's
last steps before the start are one right. The bytes are the launcher's own
and are kept as they are, a zero inside them included; the kernel never reads
them as text, and a reader that shows them stops at the first zero. A length of
0 or above 15 (`LABEL_MAX`; the sixteenth byte is always zero) and bytes that
are all zero are the `BadArg` fault, a buffer the copy door refuses ends the
caller as it does there, a process that has started or ended, or already has a
label, is the `BadState` fault, as for `Give`. Where the build keeps no page the
op answers `Ok` and keeps nothing. The label is written under the row's `seq`
(§2.7, the stats region) and is cleared by the next create in the body.

**Suspend.** `ProcessOp.Suspend` and `ProcessOp.Resume`, gated by
`ProcessRight.Kill` on the handle used: whoever may end a process may hold it
still, and no right of their own is added. `Suspend` holds every thread of the
process off the processors, wherever each is; `Resume` lets them go on. The
answers are `Kill`'s, in its order: the right (`AccessDenied`), a handle
naming the caller's own process (the `NotSelf` fault), a `Created` target (the
`BadState` fault, nothing changed), and a `Gone` target or one owed an end
(*An end across cores*, above), which answer `Revoked`. A `Suspend` of a
process already suspended answers `Ok`, as does a `Resume` of one that is not.

- **What is held.** The process's record carries the flag. Every wake and
  every thread start goes through one function, which does not link a thread
  of a suspended process on a ready list: it marks the thread `Suspended`, with
  the answer its waker wrote already in its frame and buffer. `Suspend` takes
  the process's ready threads off every core's lists and marks them, and a
  thread another core is running leaves that core at its next return to user
  mode, where the scheduler marks it instead of putting it back. A thread
  parked on a Waiter, in a join, in a lock, in a wakeable park or in a call
  stays parked: it is not touched, and its wake, when it comes, leaves it
  `Suspended`. `Resume` clears the flag and readies each `Suspended` thread of
  the process at the level it has then, in the order of the thread table.
- **When it answers.** `Suspend` answers `Ok` once no other core runs the
  process: while one does, the call tells that core to switch, waits without
  the kernel lock and is made again, as a kill's is (§9b). From then until
  `Resume` or the process's end no instruction of it runs and no call of it is
  begun. A syscall of a thread of a suspended process is not made: its thread
  leaves the processor with its registers as they are, and makes the call when
  the process is resumed, as a call that waits for another core is made again.
  Without this, two processes on two cores that suspend each other would each
  wait for a call the other had begun. `Resume` does not wait.
- **What it owes.** A suspended process owes what it owed and is owed what it
  was: a request it holds open stays open, and its client waits for the reply
  until `Resume` or the server's end, which answers the client `PeerClosed`;
  a call it made is answered when the server replies, the answer waiting in
  its buffer; a Timer keeps running and its expiry waits; an Event signalled,
  a message delivered and an interrupt delivered wait. A thread started into
  it, through a thread handle another process holds, is `Suspended` as it
  starts. Nothing is lost, and nothing runs. A call whose room a full pipe made
  it wait for is staged when another thread frees the room, as it would be if
  its caller were parked, so it can go out while its caller is suspended.
- **Kill works on it.** A suspended process runs on no core, so a kill finds
  it as it finds a process whose threads are all parked, and tears it down at
  once: a `Suspended` thread is invalidated with the rest, the calls into and
  out of it end as at any death, and its watchers are woken.
- **Locks.** A lock is in one process (§7), so its holder and every thread
  waiting for it are of the suspended process and all are held; nothing outside
  is raised or held back through it.
- **Cost.** The wake and the switch away from a running thread each read the
  thread's own copy of the flag, which its slot carries beside its level, and
  every trap reads the record's. A board whose processes nothing suspends pays
  those and no server.

## 9. Interrupt delivery

- **Mask-on-fire, ack-to-rearm.** IRQ fires → kernel masks the line +
  marks the Interrupt object ready (wakes per Waiter rules). At most
  one unacked fire exists per Interrupt, ever. `irq.ack()` unmasks;
  a still/again-asserting device re-fires — correct level semantics.
  Level-triggered Waiter readiness means no interleaving loses a
  fire (readiness persists until consumed).
- **Ack is a release.** The discipline: everything that touches device
  registers happens before ack; post-ack code runs only on data
  already extracted. Under it, a second worker entering the pre-ack
  section while the first runs its post-ack tail is pipelining (a
  throughput feature), not a race. Drivers that need post-ack register
  work serialize with a Mutex — their choice; the kernel does not
  enforce single-servicing.
- **v1 canonical driver shape: one task owns one Interrupt.** A single
  cooperative servicer can never race itself — the ack-position
  question evaporates. Multi-threads-on-one-Waiter is for servers
  multiplexing independent streams, not for a device IRQ.
- **The serve idiom needs no kernel support**: a `sos`-module closure
  wrapper that acks on handler exit gets non-reentrancy directly from
  mask-until-ack (the line is masked for the whole handler body — the
  "mask while handler runs" mechanism is the interrupt mask). An
  explicit mid-handler ack is the deliberate opt-in to pipelining.
- **Combined form (provisional): `waiter.wait(ack: irq_handle)`** — atomically
  ack, then block. Pure syscall-halving for the hot loop (one syscall per
  interrupt); not needed for correctness (level-triggering already covers the
  gap). One optional arg on wait. Not built: drivers run the two calls
  separately.
- **The wait answer carries the line** — `WaitPayload.Interrupt(line:)`
  through §2.2's copy-out record. There is no fire count, because the
  mask-on-fire rule makes it always one; a dispatcher parked on several lines
  gets which one without a side table, exactly as it gets the key.
- **Each line keeps its latency.** The kernel stamps each fire's claim and
  the first return to user mode of the thread the fire is delivered to,
  whether the fire woke it from a `Wait` or its `Wait` found the fire
  pending, and keeps the count and the worst interval since the last read.
  `InterruptOp.Latency` on `InterruptRight.Wait` answers both through a
  copy-out record (`fires`, `worst_ns`, two doublewords) and resets them. A
  thread at a lower level than the one running when the line fires waits for
  it, and the interval says so. A refused record terminates the caller, as
  for every record.
- **An ack with no fire outstanding is a fault**, not a tolerated no-op. The
  only way to learn about a fire is to be told about one, so an extra ack is a
  servicer that will ack the next fire without servicing it — a dropped byte
  or a wedged device with no first symptom.
- **There is no mask op and no mask right.** Masking is the kernel's half of
  the cycle; a driver that could mask at will could leave a line masked, which
  is a denial of the device with no diagnostic. What a driver controls is its
  own device's interrupt-enable register, through the window it was granted.
- **An interrupt line is readiness from outside the thread set**, so a bound
  line keeps "nothing runnable" from being a deadlock (§7), for as long as it
  stays bound. The kernel idles by parking the core and polling rather than by
  delivering from a trap. A core that wakes from its sleep only by taking an
  interrupt (the ESP32-S3's `waiti`) takes it at the sleep instruction, and
  its HAL returns from it to the poll at once, masked, with the line still
  pending.
- **The interrupt seam.** Each HAL exposes a small set of names and the kernel
  reaches interrupts through those and nothing else — among them `intc_init`,
  `is_interrupt`, `irq_line_valid`, `irq_claim`/`irq_complete`,
  `irq_mask`/`irq_unmask`, `irq_poll`, `wait_for_irq`, the timer seam of §2.6,
  and a selftest line. `ktrap` decides interrupt / fault / syscall in that order
  — an interrupt's instruction has not run, so it must never reach the syscall
  return path that steps the saved PC — and `service_irq` is the one arch-free
  entry: claim, rearm or mask, run the hook, complete.

**The hardware never delivers an interrupt in kernel mode; the kernel asks, at
named points.** The first half is enforced by both machines — an interrupt
arriving in kernel mode is each HAL's kernel-bug path, which stays a live
tripwire rather than becoming a delivery path. The one exception is a HAL whose
core wakes from sleep only by taking an interrupt (the ESP32-S3's `waiti`):
there the idle wait's own instruction may take it, and the HAL returns from it
to the idle poll at once, masked, without delivering it. An interrupt anywhere
else in kernel mode is still that HAL's kernel-bug path. Delivery has three
entry points: the trap path from user mode, the idle poll, and a preemption
point inside a long kernel operation, which polls through the same `irq_poll`
and the same delivery funnel. No new seam, no brief unmask, no nested trap
frame.

- **A point interrupts latency, not atomicity.** A reschedule the delivery
  signals is honored where it always is, at the user-return boundary; the
  operation still completes before the switch it may have motivated.
- **The placement rule is one reviewable sentence per site**: a point is
  legal where no in-flight invariant spans state the IRQ path touches. Every
  kernel-mode loop carries its placement verdict as a comment at its site.
- **One guard backs the rule mechanically** — a kernel flag set around the
  delivery funnel's body and checked first at every point, so a point reached
  from inside delivery is inert. It exists because the byte movers are shared:
  the loader's segment placement is preemptible boot context, and §2.2's
  record copy-out runs in IRQ context.
- **The mechanism** is `preempt_point()` beside the idle poll, that guard, and a
  `PREEMPT_STRIDE` stride on the long-op movers every bulk copy goes through. A
  point delivers, so it sits above the byte loops it drives in the module order
  while delivery reaches back down to them; that cycle is why the cadence is its
  own module (`kcore.preempt`) rather than a point written inside `copy_bytes`.
- **What takes no point**: the console write loops and the UART ready spin
  (device-drain-bounded; a long diagnostic line is masked latency, accepted),
  the controller and grant walks (half-configured hardware is IRQ-shared state
  in flight), the bounded slab scans, process teardown (the scheduler is
  dismantled across it) and an area copy, which is bounded at one area, so at
  most one stride of byte moves (`PIPE_AREA_LEN_MAX` is held to
  `PREEMPT_STRIDE`).

**A driver is a child process.** Every rule above holds; what the tree adds is
who the driver is.

- **A driver's device arrives from another process.** Root drains the
  console's register page as an `IoMemory`, `give`s it to a child under a tag
  (spending the universal `Transfer` bit on the window and `ProcessRight.Give`
  on the child), and the child maps it into itself with
  `Process.map(iomemory:)`. What crosses the boundary is authority over a
  device, and where the row goes is then the holder's own business. The line
  crosses the same way: root binds it (`SystemOp.InterruptBind`, §2.8) and
  gives the bound Interrupt under a tag, so the driver holds that line and no
  authority to bind another. Root never maps the window and never learns the
  UART's address.
- **The driver program is the same wherever it runs, apart from three things.**
  The child driver packages are the root-as-driver packages, driver body for
  driver body — same registers, same enable bit, same drain-before-ack loop —
  differing only in that the window and the line arrive by give, that they end
  with `Process.exit` (a driver child holds no `SystemRight.Shutdown` and should
  not), and that they are linked at the child base. Both twins stay in the
  suite. Each driver comes in two packages, one per device rather than per
  machine, because a driver is its device.
- **The rights a driver spends on itself are the driver's to narrow.**
  `ProcessRight.Map` arrives on the handle `SystemOp.ProcessSelf` mints, and
  `ProcessSelf` takes a keep mask (§2.8), so a child narrows its own Process
  handle at the moment it derives it; `Give` takes the same mask in the same
  shape, so attenuate-at-give and attenuate-at-derive are one rule spelled
  twice. The intersection is fail-closed in both places (§3): a bit the source
  lacks is silently ignored, because a request for authority that does not exist
  is answered by not granting it. A launcher still cannot reach into the handle
  its child derives — only the child can narrow that one (`tests/child-narrow`).
- **The supervisor parks on the death, not on a deadline.** A driver waits on
  a real serial port, so a timer would have to be guessed at — and §9a's one
  bounded exception to the console handover is a harness kernel whose tick
  report narrates over a process that owns the device. The Process waitable
  (§8) is what lets a launcher arm nothing.

**A driver is a service.** Two other processes read and write the console
through a pipe protocol (§2.1) and hold no device authority at all.

- **The device half of this section is untouched.** The service driver is the
  child driver with a server face: same register block, same `listen`, same
  drain, same ack-is-a-release ordering — everything this section specifies
  still happens in exactly one process. What is new sits entirely above the
  line: where the bytes go after the drain, and where a write comes from.
- **The interrupt is one arm of a `wait`, beside the messages.** A service
  driver attaches its Interrupt and its `PipeOutlet` to one Waiter, so a
  device event and a client request arrive through the same door and are told
  apart by the record's tag. §2.2's aggregator needs nothing added for it. The
  interrupt waits its turn there like any attachment, so it is delivered after
  at most one request from each connection the driver serves, however busy
  its clients are.
- **A read the device cannot answer yet is a held obligation** rather than a
  poll, a queue of its own, or a kernel notion of blocking I/O. §2.1's
  one-shot is the driver's only per-request state, and dropping one is how a
  client is told the answer will never come.
- **A write the device cannot take yet is held too.** A `Write` is copied into
  the driver's transmit ring and answered once queued; the device's transmit
  interrupt tops the device up from the ring, and nothing spins on a ready
  bit. A `Write` the ring has no room for is held, and while it is held the
  driver takes no message: its outlet is attached by the borrowing attach,
  as a level, and removed while intake is paused, so the connection's own
  ring fills and its writers park, and every message is answered in the
  order it was posted. A `Sync` is held until every byte queued before it has
  left the device's transmit holding register or FIFO; the last of them may
  still be in its shift register.
- **The driver still owns the console alone**, which keeps §9a true with
  several processes in the machine: the clients write through the protocol,
  so exactly one address space names the transmitter and the handover
  protocol's single-owner rule is unweakened by the number of writers. A
  driver of the console's own device claims the console while it serves
  (§9a), so not even the kernel's routine lines land among its bytes.

### 9a. The console handover protocol

Every machine has one console UART, and both the kernel and a driver process
can drive it. Unstated, that is a flaky-test mystery — two writers on one
device interleave mid-word and neither is wrong.

- **Boot**: the kernel owns the device outright and narrates.
- **Handover**: entering user mode writes one marker line, and it is the
  last thing the kernel says on its own initiative. After it, the process
  owns the device.
- **Reclaim, on diagnostics only**: a fault report, a process teardown, a
  panic, or an interrupt on a line nothing is bound to. Interleaving
  there is acceptable because there is no longer a transcript to protect.

**The fault line.** A hardware fault in a process writes `SOS: fault TAG
cause=C epc=E tval=T ra=R sp=S`, and ` caller=P` after it when the HAL can
decode one. `C`, `E` and `T` are the trap's cause, PC and address, the three
words the death record keeps (§8); `R` and `S` are the faulting thread's
return-address register and stack pointer, which name where a call through a
bad pointer came from (`epc` is the bad target and says nothing of it). They
are the console's alone: the death record does not hold them. The register is
`ra` on riscv32, the link register on arm64 and `a0` on Xtensa. On Xtensa a
windowed thread's return address carries the call's size in its top two bits,
so `P` is the decoded call PC: the low 30 bits of the return address, under the
top two bits of `epc` (of the process's entry, when `epc` has none). A fetch
fault at a call's target is taken before the callee's `entry`, so `P` is then
read from the caller's `a4`, `a8` or `a12` that `PS.CALLINC` names. A call0
thread, and a HAL whose return addresses are plain, print no `caller`.

A `SystemOp.DebugPrint` is not a violation: that is the process asking
the kernel to place a byte, and the process is the one sequencing it.
What the protocol forbids is the kernel narrating over a process that is
using the device. The tick report (`SOS: timer tick`) is a harness kernel's,
never the shipping kernel's, which arms the tick (§7) and narrates none of it.
The one bounded exception is a harness kernel that turns the report on
(`enable_tick_report`), whose first few ticks are narrated after handover —
which is why a case whose transcript matters after handover boots an image
whose boot flags turn the tick off.

**The console claim.** A driver that drives the console's device itself claims
the console (`SystemOp.ConsoleClaim`, §2.8), and the third phase is suspended:
from the claim until the claimant releases it or dies, the kernel writes
nothing to the console but what a stop of the machine writes.

- **The debug print answers `Claimed`** to every caller, the claimant
  included, after its rights check, and writes nothing.
- **The routine lines are held back and counted**: a process's exit line, its
  fault, trap, panic and lock-wait lines, its teardown line, a line nothing is
  bound to, the first spurious interrupt, a thread's first floating-point use,
  the tick report. A death's lines are kept in its death record (§8), whose
  `printed` says they were not written, and a supervisor prints them from
  there. Each line decides once, at its first byte, whether it prints; a line
  is written inside one kernel entry with no preemption point, and the claim,
  the release and the teardown that ends a claim are kernel entries too, so
  no line is ever half on each side of a claim.
- **A line about the claimant itself is printed.** Every such line comes from
  its fault or its end, so the kernel ends the claim first and then writes.
- **When the console comes back**, at the release or at the claimant's death,
  the kernel writes one line if it held anything back, `SOS: console
  returned, lines held=N, debug bytes refused=M`, so a line nobody else
  printed is never lost without a trace.
- **A panic and every stop of the machine take the console back.** The fatal
  reports (a kernel fault, a broken kernel invariant, a deadlock), root's end
  and its kill (§8), the runtime's abort in the kernel, `Shutdown`, and each
  stop a HAL makes on its own end the claim over the claimant's head, mask the
  console's interrupt line at the controller (`hal.console_reclaim`, so the
  state is the same whatever the stop does next), write the held-back line,
  and then write as before. No FIFO is reset: the bytes the claimant stored
  are the run's last output and go out first, and the kernel's lines follow
  them; what was still in the claimant's own buffer is lost, since no process
  runs again. The kernel runs to a stop with interrupts masked, so no driver
  code runs again. A HAL's own stop that reports with nothing compiled from
  Saw beneath it (the ESP32-S3's kernel-mode trap) writes its line first and
  then takes the console back.
- **The takeover relies on the other cores being stopped.** Nothing else
  runs while the kernel panics: the stop stops every other core first (§7),
  and on the plain ESP32, whose kernel runs on the PRO CPU alone, the APP CPU
  is held in reset.

## 9b. Kernel sync primitives: the kernel lock

- **std owns `SpinLock<T>`**: safe cross-context lock, any environment with
  real atomics, userspace included. **The kernel owns one lock of its own,
  the kernel lock**, which every kernel entry takes and every exit gives
  back. It is a ticket lock, two words served in the order the cores asked,
  and a third word naming the holder's core, all in kernel memory and each
  operated on with sequentially consistent atomics, so everything one holder
  wrote is visible to the next after its take. A core that takes the lock it
  holds has re-entered the kernel from inside it, and one that gives back a
  lock it does not hold has lost track of it: both are kernel bugs, which
  stop the machine, never a spin that does not end. It is taken with
  interrupts already masked, which the trap masks in hardware and the kernel
  never unmasks, so it needs no save-and-restore of the interrupt state.
- **One full kernel stack, and an entry stack per core.** The trap entry
  saves the user context into the thread's frame using no stack, then:
  1. on the core's own small entry stack, publishes that the core runs no
     process's user code, and takes the lock;
  2. holding it, runs `ktrap` on the one full kernel stack from its top;
  3. on the entry stack again, takes `ktrap`'s answer. A frame: the core
     publishes the process it is about to run, gives the lock back, and
     restores the frame into user mode; nothing but a thread's own core
     writes a running thread's frame, so the restore after the give reads it
     whole. Nothing to run: the core gives the lock back, sleeps until an
     interrupt is pending, touching only its own registers, takes the lock,
     and makes one turn of the idle loop on the full stack (§7), whose answer
     comes back here. The running thread must wait for another core: an end
     of a process another core is running, which tears down nothing while
     that core runs it (§8), or a removal from a domain another core runs
     (§7). The core gives the lock back, waits until no other core publishes
     that process (for a removal, until each that did has installed a domain
     since), takes the lock, and goes on with the running thread, counting no
     second trap: it makes the end now owed, or completes the removal, or
     makes the syscall again from the frame, which decides from scratch.
  So the full stack is used only by the lock's holder and is empty at every
  give, and no core waits for another with frames on it. A resume made from
  deep in the kernel (after a death, `hal.resume_frame`) goes to step 3 and
  abandons the frames under it, and the next holder starts the stack from its
  top. Core 0 holds the lock from reset: `kmain` runs under it, on the full
  stack, and the first entry to user mode gives it back. Every wait a core
  makes without the lock polls the stop word (§7).
- **A core's running thread can die while it waits for the lock**, ended by
  another core's teardown after this core saved it. Every take, before a
  trap, a retry or an idle turn, asks whether the core's running thread is
  still alive, and if not runs what is next instead. A teardown never frees
  a slot that is some core's running thread, nor a process's that another
  core is running: a doomed one stays doomed until that core next enters.
- **Under the lock, nothing else needs one.** Interrupts are taken from user
  mode only, enforced by both machines, and the idle path polls rather than
  delivering from a trap (§9), so the kernel holds no state an ISR could
  interrupt. The ESP32-S3's idle sleep takes an interrupt at its `waiti` and
  returns from it without running any kernel code, so it changes nothing
  here. Every `unsafe static var` of the kernel is the lock holder's. Kernel
  interruptibility is explicit preemption points, which keep the lock: a point
  is the assertion that this core's state is consistent, so it needs no lock
  of its own — what it needs is a placement sentence per site plus one
  reentrancy guard for the code the two contexts share. Its cost is that a
  core waits for the other core's longest section.

## 10. Userspace runtime: the task executor, and HandlerGroup

### 10.1 The task executor

What this section specifies is built: the entries' declarations, the seams, the
lock seams among them (§7, "The runtime's lock seams", gives their rules), the
close, the drive in the typed wrappers and `send`'s fallback. What the executor
does not reach, std's thread gate, is at the section's end.

Saw's tasks run on a cooperative executor in std, which reaches the machine
through a set of runtime seams (sawlang's `runtime/ABI.md` at the pinned
toolchain, its "Freestanding executor set"), and outside `main` is driven by
two entries the compiler defines once a runtime declares both:
`__saw_background_drive`, which runs the calling thread's tasks for one
bounded turn and answers when to drive again, and `__saw_background_close`,
which cancels and joins them as the thread ends. The `sos` module is that
runtime. `sos.floor` declares both entries, so every program built on `sos`
owns its threads' background groups and `Task.spawn` compiles in it, and
`sos.exec` writes the seams. The kernel compiles `kcore`, `sosrt`, `sosabi`,
`imgformat` and `hal`, and never `sos`, so it declares neither entry, and a
`Task.spawn` in a kernel source is refused at compile time
(`spawn.freestanding`).

**Which threads run tasks.** A thread's executor word, where std keeps the
address of its executor record, is a field of the thread's block
(`ThreadBlock`, §5c), which the thread register names, so reading it is one
register read and one load. A block is `{thread, id, executor, record,
wait}`: the thread's own Thread handle, its ID, the executor word, its runtime
record (below), and its wait word (§7), one doubleword, eight-aligned.
`enter_thread_block` registers the wait word with `WAIT_WORD_OP`, one trap at
each thread's start, with the process's Clock (below) if the runtime holds it
by then and with none otherwise, so a program that never runs a task needs no
`ClockGet`. Before a thread writes any finite word, the past instant `1` a
wrapper writes for a drive's `0` included (below), a thread registered with
none registers again with the process's Clock, getting the Clock first if the
process holds none: one trap more, once per thread, and its record notes that
it has. So a process that runs tasks needs `SystemRight.ClockGet` (below). A
word registered with no Clock still serves `0` and `NEVER_NS`, the unbounded
and the wakeable-forever parks (§2.6, §7).

- **Who has a block:** the main thread of every `main` program, root's
  included, in `sosmain`'s start-up frame, and every `thread_create(run:)`
  thread, at the head of its start record.
- **Who has none:** a `thread_create(entry:)` thread, and an `@export _start`
  program's main thread, unless its code calls `sos.rt.enter_thread_block`
  with a block it keeps for the thread's life.
- **A spawn on a thread with no block panics.** There `thread_executor`
  answers 0, and `set_thread_executor` panics with `sos: this thread has no
  block; a thread that runs tasks enters one with sos.rt.enter_thread_block
  before it spawns`. The panic is the runtime's own, not program code.

**The runtime record.** Each thread with a block that parks through the
runtime has one record, holding its thread ID, `parked` and `seen` (below).
It keeps no kernel object. Records live on a process-wide list that only
grows: a thread takes a free one, or makes one with the runtime's allocator,
the first time it needs one, keeps its address in its block, and gives it
back at its close (§8). A record is never freed, so a stale pointer another
thread holds always lands in a valid record. A thread that takes a record,
fresh or given back by another, takes it with `seen` set to none, so its
first poll answers at once: a wake made before it held the record, while it
held none or the record had another owner, is not lost, at the cost of one
early answer, which a poll is allowed.

**The process-wide state** is these words, each an atomic:

- one Monotonic Clock handle, got with `ClockGet` the first time the runtime
  needs it and published by compare-and-swap; a thread that loses the race
  releases its spare. Before asking, the runtime reads the System handle's
  kind and rights with `INFO_OP`, as `rt_write` does before it prints, and
  without `SystemRight.ClockGet` there it panics, naming the missing right,
  before any op that would fault; it reads the minted Clock's rights the same
  way and panics, naming `ClockRight.Read`, if a narrowed ceiling left it
  out. Any other refusal of `ClockGet` (a full table, the quota) panics,
  naming the refusal;
- `REACTOR`, a static wake generation;
- `RECORDS`, the head of the record list, pushed by compare-and-swap;
- three counts, each of which only grows from the process's start, so a test
  may wait for one to move: the bare parks the runtime has entered
  (`sos_exec_parked_parks()`, counted just before each `PARK_OP`), those a
  wake ended (`sos_exec_parks_woken()`), and the sends that fell back to a
  plain `Call` (`sos_exec_send_fallbacks()`, below).

**Where it sits.** `sos.exec` is the module directly above `sos.floor`, below
every typed wrapper: each wrapper that parks drives the thread's tasks around
its wait and writes the wait word `sos.exec` keeps, `Thread.join` among them,
so `sos.exec` imports no wrapper. The thread's block is `sos.exec`'s for the
same reason, and `sos.rt` re-exports `ThreadBlock` and `enter_thread_block`.

**The seams.** Each body makes floor ops, atomics and calls to the runtime's
allocator, and nothing else. No seam runs program code (sawlang's rule, which
the compiler's window fence relies on), so none calls a typed `sos` wrapper,
since the wrappers drive (below).

- **`thread_executor` / `set_thread_executor`:** the block's field.
- **`clock_monotonic_nanos`:** `ClockOp.Now` on the process's Clock, in
  nanoseconds, one trap.
- **`sleep_ns(ns)`:** zero returns at once. Otherwise:
  1. The deadline `D` is the clock's reading plus `ns`, saturating to
     `NEVER_NS`.
  2. The thread sets `parked` and writes `D` to its wait word.
  3. It makes `PARK_OP` until the answer is `TimedOut`. A `Woken` answer is a
     reactor wake: the sleep sets `seen` to none, so the thread's next poll
     returns at once, and parks again with the same `D`. Nothing cuts the
     sleep short, as the seam's contract says, and the wake is not lost.
  4. It writes 0 to the word and clears `parked`.

  A thread with no block registers a word on its own stack for the sleep,
  with the process's Clock, parks and unregisters it, three traps more. It
  has no other word, so nothing is overwritten.
- **`reactor_create`** stores `REACTOR`'s address and makes nothing;
  **`reactor_destroy`** does nothing.
- **`reactor_poll(r, timeout_ms, count_out)`:**
  1. If the generation has moved from `seen`, set `seen` to it and answer a
     count of 0, at once.
  2. A `timeout_ms` of 0 answers a count of 0, with no trap. It is the
     drive's poll in every turn.
  3. Otherwise set `parked`, then read the generation again; if it moved,
     clear `parked` and take the first step's answer.
  4. Write the wait word: the clock's reading plus `timeout_ms` × 10^6 ns,
     saturating to `NEVER_NS` as `sleep_ns`'s sum does, or `NEVER_NS` for a
     negative timeout.
  5. Make `PARK_OP`.
  6. Write 0 to the word, clear `parked`, and set `seen` to the generation.
  7. Answer a count of 0: the bare park delivers no event. The caller looks
     again at all it waits for after any poll, so a wake needs no count. A
     waker that moved the generation before step 6 and read `parked` after it
     was cleared made no trap and left no latch, and that look sees what it did.

  **A wake is not an event.** After a poll that delivered one, std tells the
  other threads that run tasks, because on a host one poller of many takes a
  wake or an event that may be another's. `reactor_wake` reaches every thread
  here by itself. Were its wake counted, each thread it ended would wake all the
  others in turn, and a group of threads whose tasks sleep would do little else.

  A thread with no block has no record to keep `parked` and `seen` in, and
  its poll panics with `sos: this thread has no block; a thread that runs
  tasks enters one with sos.rt.enter_thread_block before it spawns`; std
  polls only on a thread that holds an executor record, which such a thread
  cannot keep.

  It makes two traps, the clock read and the park, and none for a zero
  timeout.

  **An installed wait** (`sos.install`) replaces step 5. The poll calls it,
  on its own thread, as `wait(deadline, seen)`, with the wait word already
  written (step 4's instant, or `NEVER_NS`), `parked` set, no section and no
  lock held, and takes its status for the park's: `TimedOut` and `Woken` are
  a count of 0, any other status, a delivery's, is a count of 1, and step 6 is
  the same. Threads may be in it at once, each in its own poll, and
  it may return early, since a poll that finds nothing costs its caller one
  more look. It must end by `deadline`, and a wake of the reactor that came
  after the poll's look ends it too: the wake finds `parked` set, and a wake
  that finds its thread not yet parked leaves the latch (§7), which the wait's
  own wakeable park answers at once. A wait that makes a wakeable park of its
  own first has used that latch up, and asks `reactor_moved(seen)`, whether
  the generation is no longer `seen`, right before the park it must not
  make when it is. The wait leaves the wait word as the poll wrote it. A
  program that installs none pays for one load.
- **`reactor_wake(r)`** adds one to the generation, then makes
  `THREAD_WAKE_OP` with the ID of every record whose `parked` is set, one
  trap per parked thread. A `Revoked` answer is ignored: that thread is gone.
  It may be made from any thread, one with no block included, since it
  touches no record of its own.
  - **`parked` and the generation are a Dekker pair**, sequentially
    consistent: a parker sets `parked` and then reads the generation, a
    waker moves the generation and then reads `parked`, so at least one sees
    the other. A thread that is not parked meets the generation at its next
    poll.
  - **The latch catches the race.** A wake that lands as a thread returns
    from its park is latched (§7), so that thread's next wakeable park
    returns early, which a poll is allowed to do.
- **`lock_acquire` / `lock_release`:** §7's lock, over the word std gives
  each lock, built as the take and give `sos.Lock` makes: the same two
  functions, so the seams and `sos.Lock` cannot differ. The try seam,
  `lock_try_acquire`, is one compare-and-swap of the word and makes no trap.
  The rules of the seams' panics and wait are §7's "The runtime's lock
  seams". The identity
  is the thread's ID, from its block, or from `THREAD_ID_OP` on a thread with
  no block; a panic names the lock by its address. Neither seam drives, and
  neither makes anything but floor ops and atomics.

**The drive in the typed wrappers.** Each wrapper that parks for a program
drives the thread's tasks around its op: `Waiter.wait`,
`PipeRequest.reply_wait` (and `_with`), `PipeInlet.send` (and `_with`),
`PipeReply.resolve` and `Thread.join`. A wrapper bounds its wait in its one
trap:

1. It calls `background_drive()`. On `-1`, no task is live: it makes the op
   with the word at 0, a plain park, and stops.
2. Otherwise it writes the wait word from the answer: `1`, a past instant,
   for `0`, so a ready op answers and anything else answers `TimedOut` at
   once, and the event the program waits for is still served once per turn;
   `NEVER_NS` for `INT64_MAX`; and the answer itself for a deadline, which is
   already an absolute instant on the Monotonic clock.
3. It sets `parked` and checks the generation, as the poll does. If it moved
   since the thread last looked, it marks it seen and the word is `1` instead
   of step 2's: the op answers if it is ready and otherwise ends at once, and
   the next turn runs the tasks again, so a task that wakes the reactor in
   every turn cannot keep the op from being made. Then it makes the op, the one trap,
   and writes 0 to the word and clears `parked`.
4. On `TimedOut` or `Woken` it goes back to step 1.
5. Anything else is the op's answer, and the wrapper's.

A thread with no block runs no task, so its wrappers make no drive and the
word stays 0. A finite word, the past instant `1` included, needs the thread's
word registered with the process's Clock, which the wrapper sees to before it
writes one (above). The Clock itself is got with `ClockGet` the first time the
runtime needs the time, which is at the first task that sleeps or the first
finite word, whichever comes first, and costs one `Handle` row (below). A
process whose table is full before that moment panics there, naming the
refusal, and a process that has held it is unaffected by a full table. The
wrapper writes the word only after the turn's drive, so no task runs between
the word and the op.

| wrapper | after `TimedOut` or `Woken`, re-issued as |
|---|---|
| `Waiter.wait` | the same `Wait` |
| `PipeRequest.reply_wait(_with)` | a driving `Waiter.wait`, since the reply was delivered (§2.1) |
| `PipeInlet.send(_with)` | after the room park, which staged nothing and answered `NO_HANDLE` in the value register, the same `Call`, its carried handles still the caller's; after the reply park, which answers the claim's handle word there, a driving `Resolve` of that claim (§2.1) |
| `PipeReply.resolve` | the same `Resolve`; the typed `consumes` wrapper spends the claim only at the end that answers it |
| `Thread.join` | the same `Join` |

**`send` on a full table.** A wakeable `Call` that finds no row for its claim
answers `QuotaExceeded` or `NoResource`, with nothing staged and the carried
handles still the caller's (§2.1), and `CALL_NOT_STAGED` in the value
register, at the op and at a room park's resume alike. That value is how
`send` tells the refusal from the same two statuses at the reply's delivery,
where the message was staged and answered and the value register is 0: only
the first is made again, and the second is the status `send` returns. For
the first, `send` makes the same `Call` again with the word at 0: a plain
`Call`, which mints no claim and goes through.
That one call is unbounded, and the thread's tasks wait with it; the next
`send` tries the wakeable form again. Nothing was staged, so the message goes
out exactly once, and the caller sees no status it would not have seen
without tasks: only the bound is lost. Returning the status instead would make
a program's sends fail because a task was spawned somewhere on its thread.
Each fallback adds one to `sos_exec_send_fallbacks()`, a count the runtime
exports so that a test or a program can see it happened.

**Waits that do not drive.** `Lock.take` does not: the thread may hold
another `sos.Lock` that its tasks would take. Its park is plain. Nor do the
seams' own parks — the output lock, the console's calls, the lock seam and
heap growth — which are plain and never drive, since a seam runs no program
code.

**Nesting.** A wrapper reached inside a task's turn makes a nested drive,
which skips the tasks further up the thread's stack and never answers `-1`
while the calling task lives, so a task's wait is always bounded. Each level
of nesting holds a turn's frames on the thread's stack.

**The hazards, stated rather than guarded.**

- **A held `sos.Lock` or `Section` across a driving wrapper.** The thread runs
  its tasks inside the wrapper. A task that takes a `sos.Lock` the thread
  holds waits on its own thread, the `BadState` fault, and a task that parks
  inside the section faults the process (`SectionHeld`), as any park there
  does (§7).
- **A held std `Mutex` or `SpinLock` window across a driving wrapper.** A
  lock's `borrows(sync)` window may run a call that drives, so the thread runs
  its tasks inside it, and a task of the same thread that takes the same lock
  re-enters a lock its thread already holds: std's owner check panics at
  `lock()`. The compiler's window fence (`coro.window-drives`) refuses a
  static root's exclusive window around a call that drives, and sees a
  wrapper's route to `__saw_background_drive` there; it does not cover a
  `Mutex` or `SpinLock` window, so this one is a run-time panic.
- **A task that never parks** keeps every drive answering `0`. The wrapper
  still makes its op once per turn, so the event it waits for is served, but
  the thread never parks, and holds the processor as any thread that never
  blocks does (§7).

**Its quota.** The executor costs a child `Handle` rows and no other kernel
object: one per process, for its Clock, and one for each bounded `send` in
flight, for the claim a wakeable `Call` mints (§2.1). A bounded `send` holds
its claim while it drives, so a task's own bounded `send` nested inside it
mints another: a thread's rows grow with its send-nesting depth, not one per
thread. A bounded `Resolve` uses the claim the caller already holds, and no
other wait spends a row. Root's rows are unlimited, and the compiled child
default leaves room for one bounded `send` on each of the default threads
(§2.9). Past that, the fallback above keeps every `send` working: a table
that is full costs only the bound.

**A process whose tasks all wait for good** parks: each of its threads waits
in a poll or a wrapper with nothing that will end it. When nothing else in the
machine can run, the kernel's deadlock line is the report (§7); the runtime
reports nothing of its own.

**What the executor does not reach** is std's thread gate: a
`Channel.receive` made in thread context, outside any task, and a
`TaskGroup(threads:)` need seams no runtime here writes (§11).

### 10.2 HandlerGroup and the wake bridge

Not built: `HandlerGroup` is userspace runtime work rather than kernel
surface, and a process wires a Waiter by hand. What follows specifies it.

Saw's sequential surface stays as it is: `pipe.send()`, `receive()` and
`read()` are straight-line calls, which on a thread with live tasks drive
those tasks while they wait (§10.1) — colorless straight-line code stays the
substrate, and TaskGroup remains exactly what it is
(a lifetime/join scope for tasks on a thread pool). The
event-driven edge of a process gets a second, distinct construct:

- **`HandlerGroup`** — a group of waiting handles running on a task
  pool; the userspace face of the kernel Waiter, one-to-one (TaskGroup
  ↔ threads/tasks; HandlerGroup ↔ Waiter/handles). Deliberately not
  bolted onto TaskGroup: attachments are persistent subscriptions by
  default (removed, never "joined" — §2.2's `AttachMode.OneShot` is the
  opt-in exception), and K workers service M handles (no
  frame-per-handle).
  ```saw
  var dispatch = HandlerGroup(workers: 2)
  let id  = dispatch.add(move timer)  { t, fired -> ... }
  let cid = dispatch.add(move server) { ch, msg, req -> ... }
  let timer = dispatch.remove(id)     // coat check: ownership back
  // Deinit: detach all, close unclaimed handles, cancel workers
  ```
- **Ownership: move-in, forced by the language.** Handles are NoCopy
  and references are non-escaping — a HandlerGroup cannot store
  `&Timer`, so group-owns-while-attached is the only representable
  design, exactly mirroring unique kernel handles. `add` returns a
  distinct-typed `AttachmentId` (not authority — meaningless without
  the group). `remove(id) -> Box<any Waitable>?` returns ownership
  (recover the concrete type with `take<T>()`; typed sugar can come
  later); None = stale id.
- **Per-attachment non-reentrancy, guaranteed**: one handle's handler
  never runs concurrently with itself (in-service flag; readiness
  arriving mid-handler is deferred and re-dispatched on completion).
  Generalizes the one-task-per-Interrupt decision to every handle
  kind as a stated guarantee.
- **The handler borrows the source per invocation** (`&Source`, a
  scoped non-escaping lend — the `with_ref` shape), which is sound
  precisely because of non-reentrancy: at most one borrow live per
  attachment. Per-kind signatures: Timer → `(&Timer, fired)`;
  Pipe → `(&Pipe, msg, PipeRequestHandle)` — the PipeRequestHandle is
  fresh per message and moves in (forwardable, per §2.1 delegation);
  Interrupt → `(&Interrupt)` with ack-on-exit default (§9).
- **Cross-handle parallelism up to `workers`.** Parallelism within one source
  stays explicit user code (spawn from the handler body into a TaskGroup) — the
  concurrency decision is visible, never implicit in a dispatch engine. Handler
  bodies are ordinary task code and may suspend; a suspended handler parks its
  worker, others keep dispatching. Backpressure is free: all workers busy →
  readiness sits (level-triggered) and the connection's staging ring fills; a
  `post` to a full ring answers `WouldBlock`, and the fused `send`
  (`PipeInletOp.Call`) parks on the inlet's room-to-post level (§2.1). Nothing
  drops.
- **The wake bridge is one mechanism**: a parked task's wake-word is
  the Waiter key supplied at attach; kernel readiness returns the key;
  the executor marks that task runnable. Handlers, blocking-shaped
  calls, and raw waits all ride the same path (this is what §2.2's
  word-sized key was designed for). Implementation freedom (runtime
  design, not spec): whether a HandlerGroup owns its own kernel Waiter
  or shares one Waiter per process — the kernel permits both (one
  Waiter per object; many Waiters per process). The task executor's
  reactor is a wake generation and holds no Waiter (§10.1).

## 11. What is not built, known limits, and the plan

Built features are specified in their sections. This section lists what is
not built, the limits that are deliberate or known, and the plan.

**Settled implementation pins.** The rights-word bit assignments and the
per-object op tables are concrete and kernel-internal (`kernel/abi/`, one
package shared by the dispatch and the wrappers — §5.7's vDSO discipline is
what keeps them renumberable without a userspace edit). The per-profile kernel
memory layout is the linker scripts under `hal/<arch>/kernel/` over per-type
static slabs. The `sosimg` header is concrete, the §7 priority-map field
included, beside the build-emitted region table and its kind column (§5.6,
§12).

**Not built**, one area per line, with the section that specifies it:

- **The direct switch** at an equal level (§7).
- **Narrowing an area** (§2.1). A forwarder cannot shrink or drop an area
  before it sends the obligation on, so the far server can read the whole of
  it, the prefix included. That gives it nothing it could not be told, since
  whoever holds the obligation already answers the client. The later form, if
  a protocol needs to hide part of an area, is `PipeRequestOp.NarrowArea`, a
  monotonic rewrite of the area's slot on the exchange, safe because the
  obligation has one name. It is reserved and not specified.
- **Areas on replies** (§2.1). A reply is the plain send record and lends
  nothing, so a server cannot lend its own memory to the client for the
  client to read or write.
- **Tickless idle** (§7). The tick keeps firing while the machine is idle.
- **Thread waitability** (§8). Attaching a thread is a `NotWaitable` fault. A
  supervisor learns a child died by reading `get_status` through the handle it
  holds, or by being woken through an attachment on the same handle.
- **The second core beyond riscv32, arm64 and the ESP32-S3** (§7).
  riscv32's `virt` board runs two harts, arm64 two cores and the ESP32-S3
  boards two cores, with placement, the reschedule interrupt and a tick per
  core. Not built: the plain ESP32's APP CPU; Timers and device lines on
  other cores than core 0;
  moving a started thread to another core of its set, and placement the
  kernel chooses; and a cap on which cores a launcher may grant.
- **`HandlerGroup`** (§10.2): userspace runtime work; a process wires a Waiter
  by hand.
- **The thread gate** (§10.1). A `Channel.receive` made in thread context,
  outside any task, and a `TaskGroup(threads:)` reach std's thread gate, the
  `__saw_rt_pthread_*` mutex and condition-variable seams, and a
  `TaskGroup(threads:)` reaches the thread seams (`__saw_rt_thread_spawn` and
  `_join`) too. No runtime here writes them, so such a program fails at link,
  naming a missing seam.
- **The combined wait-and-ack**, `waiter.wait(ack:)` (§9).
- **DMA confinement — the userspace IOMMU driver, and critical processes**
  (§2.5). On the isolated tiers a `map` fences a driver's CPU and not its
  device's bus mastering, so a DMA-capable device's driver is a TCB member until
  an IOMMU exists. Process-death notifications, the first prerequisite, are
  built.
- **The mapped vDSO** (§5.7): delivery is static linking, which changes
  nothing about the shape.
- **The C leg of the vDSO discipline** (§5.7): an `sos.h` the tree owns and
  keeps in step with `kernel/abi/src/ops.saw`, and a way to link the exported
  floor without the Saw runtime. Until then, for a C image an op number is ABI.
- **Close** (§3): drop-is-release is the close for every existing kind;
  whether a later kind needs a close op is open. Per-kind release rights are
  not built.
- **The path-attached acceptor object** (§2.1), a kernel object a path would be
  registered on, and the v1 bootstrap protocol convention (§12). The namespace
  itself is built, in userspace: `drivers/svc-namespace` and the servers mounted
  into it, over `drivers/nsproto`. A process reaches it by an inlet its launcher
  gave it, and finds a service that has no path by the boot tag of the inlet it
  was given.
- **`Process` and `System` handles in messages** (§2.1): a sysapi module split.
- **Virtual clocks**, and clock types beyond `Monotonic` (§2.6).
- **Stats:** per-thread stats (§2.7).
- **Fault forensics a supervisor can read** (the faulting PC and address reach
  only the console's fault report) (§8).
- **Retiring the image-declared device grant** (`SegFlag.Device` and the
  loader's `allow_device: true` door, dormant) (§2.5): its emitter is
  sawlang-side, so deleting it is a toolchain-pin event.
- **Sub-pools and revoke** (§2.5): `Pool.split` and a revoke are reserved, not
  specified. A process given a pool can allocate from it but cannot carve it
  into budgets for others, and a manager cannot take back what it allocated.

**Known limits.**

- A deadlock is not recovered from (§7): the machine stops and no process is
  ended for it, so a supervisor waiting without a timeout on a child that
  blocks forever, with no bound line and no armed Timer, stops the machine
  rather than carrying on. A process stuck while others can still run is not a
  deadlock and is not touched; it holds what it holds until something ends it,
  which for a supervisor is `kill` (§8).
- On a part without atomic instructions (the ESP32-C3) no image builds:
  `sosrt` takes the arena under std's `SpinLock`, which sawlang refuses on such
  a target, and every kernel and process links `sosrt` (§5c). That board's
  emulator never delivers the timer interrupt to user mode, so no run under
  it can show the race the lock guards.
- On the ESP32-S3 every executable segment is used in place in flash
  (§5.6), so a program cannot be loaded into RAM and run there. A
  `map` with execute succeeds there and its row is recorded, as on every
  `Flat` board (§5b.1), but a region is at DRAM addresses, where the part
  fetches no instruction, so a process cannot run code out of a region it
  maps.
- The emulator the ESP32-S3 smoke runs maps flash at both windows as a part
  does, but serves a byte load in the instruction window, which a part
  refuses. So the smoke shows processes running from flash (§5.6) and the
  loader's and copy doors' checks; that the kernel's byte load
  there faults has been seen only on a board.
- That a process's own byte load in the ESP32-S3's flash instruction window
  is refused, as the kernel's is, is inferred and not seen on a part: the
  core has no privilege that could tell the two apart, and only the kernel's
  load has been made there.
- Whether the ESP32-C3's buses and PMP would serve a process from flash is
  not established, so nothing there links a segment in place (§5.5).
- Quotas count objects, not bytes (§2.9). A child's rows are the defaults it
  was created with until its launcher sets them, which it may do only between
  the create and the start (§2.7); there is no per-create quota argument.
  Slab donation is permanent, and no capacity goes below its compiled floor
  (§2.8).
- Handle generations are best-effort bug detection, not a uniqueness
  guarantee (§3).
- A cycle of connections, each carrying the next one's outlet in a staged
  message, is never freed. Only the one-link cycle, a connection's outlet
  through its own inlet, is refused (§3).
- A `Created` process whose last references sit in its own boot set (a
  Waiter attached to its own record and given to it, say) never reaches a zero
  count, so it is never torn down (§2.7).
- A Mapping whose handles are all released leaves its row installed until the
  target's teardown (§2.5).
- Memory comes back to a pool only from holders that let go or die: there is
  no revoke (§2.5). An allocation another process holds, maps or runs in keeps
  its whole range out of its pool until that process releases it or ends, and
  a pool comes back only once every allocation from it has.
- An allocation is one contiguous range (§2.5), so a fragmented pool refuses
  a length it holds enough free bytes for in total; `available` reports both
  numbers, as a snapshot.
- An allocation is never cut (§2.5), so the parts of
  one buffer are released together, and an allocation minted at boot (a
  child's image or destination) returns its bytes to no pool when it frees.
- The kernel runs on one core of every board but riscv32's `virt`, arm64
  and the ESP32-S3, on two (§7).

**The plan.** The standing tail, each item specified in its own section: the
path-attached acceptor object (§2.1), thread waitability (§8), what the second
core still lacks (§7, §9b), the vDSO true-mapping (§5.7), and the IOMMU driver
with critical processes (§2.5). Sub-pools and revoke extend the memory model,
which is built; §2.5 gives their direction and they are specified when they are
designed. Of the per-process limits beyond the quota rows, a handle table at
least as long as the process's `Handle` row (§2.7), memory allocated only from
the pools it holds (§2.5, §12) and rights ceilings narrowed to what its program
declares (§12) are built. A stack length per process is reserved for a later
design: the stack the kernel grants is the HAL's length for every process of a
board (`hal.ROOT_STACK_LEN`). One driver process serving several devices of one
type, declared and launched as one, is reserved. Limits an image can lower below
the kernel's compiled floors are reserved.

## 12. The root server

- **Root = init + launcher + name service in one process, v1.** The
  decided model already pushes supervision, discovery, and policy to
  userspace; v1 collapses them into root rather than booting a service
  constellation. The design test: splitting the launcher or the name
  service into its own process later must require zero kernel changes —
  if the boot handle set can't support that split, the set is wrong. An image
  may make both splits: its spawner (below) launches processes at run time, and
  `drivers/svc-namespace` finds files and services by path. Root then connects
  the servers, starts them and supervises them, and answers no request of either
  kind (`docs/userspace.md`).
- **Boot handle set** (minted by the kernel to root; everything else derives):
  the **System handle** (§2.8), which carries the launch capability
  `SystemRight.ProcessCreate` (§7); root's memory — the RAM pools and
  allocations and the device windows the region table names (§2.5); and the
  authority to bind interrupt lines. Root's band map applies verbatim from its
  image, and root may grant any level up to 7 (§7). Root may run on every
  core the board has, its main thread on core 0, where the kernel boots, and
  may grant a child any of them (§7). Two of these are rights
  rather than objects, both bits on the System handle: binding a line is
  `SystemRight.InterruptBind` rather than a root IRQ table root is given, and
  the launch capability is `SystemRight.ProcessCreate`. **The set is one
  handle wide at the register** —
  the regions are collected, not passed: the build-emitted region table carries
  a kind column, a `Pool` row mints a `Pool`, a `Ram` row a `MemoryObject` (an
  allocation) and a `Device` row an `IoMemoryObject`, and each arrives
  through `BootHandleNext` under its row ordinal, its record's kind naming
  which it is (`BootHandleKind.Pool` is 13). The kernel mints and queues
  them in row order after root's System, Process and Thread handles, so the
  drain answers row 0 first. A driver obtains its window instead of declaring
  it, which is what makes handing one to a driver child possible at all. The
  kernel assigns no meaning to which ordinal is which; that is root's config.
- **Creation authority.** The creation-authority model for plain objects is the
  factory capability, spelled as rights bits on the Process object:
  `ThreadCreate`, `EventCreate`, `WaiterCreate` and `PipeCreate` are Process ops
  each on its own right, so creation flows through a handle the process already
  holds — §3's derivation rule rather than a new mechanism next to it — and a
  launcher strips the bit from anything with no business creating. A quota is
  additive (§2.9): the factory capabilities decide whether a process may create,
  and the quota decides how many. **Process-scoped objects are minted through a
  Process; machine-wide ones by the System.** Threads, Events, Waiters and
  Timers are charged to a process — its slab slots, its quota, and for the bound
  kinds its teardown (§2.10) — so their creation flows through a handle already
  held: a rights bit on the Process object for Threads, Events and Waiters,
  charged to the process that handle names (§2.7), and for a Timer
  `ClockOp.TimerCreate` on `ClockRight.TimerCreate`, through a Clock handle
  (§2.6). The process tables and the interrupt lines are machine-global
  resources bounded by machine facts (for processes the record and body slabs,
  the protection-domain reloads, ASIDs on a translating profile; for lines the
  board), so their refusals and their limits are System answers:
  `process_create` is `SystemOp.ProcessCreate` gated on
  `SystemRight.ProcessCreate`, binding a line is `SystemOp.InterruptBind` gated
  on `SystemRight.InterruptBind` (§2.8), and `SystemOp.ProcessSelf` is the
  precedent — every Process handle that can act on a process comes from System.
  A handle that can only observe a process carries at most the observe set,
  which acts on nothing, and comes either from an obligation with no System
  right, as the sender handle (§2.1, §2.7), or from System too, through the
  process walk and the lookup by pid on `SystemRight.ProcessObserve` (§2.8).
  With a launcher creating every process, a creation right on
  the caller's own Process handle would gate nothing real, and creator-pays
  accounting through the caller's record would attribute everything to the
  launcher — so attribution is assigned by policy (the quota vocabulary), not
  derived from who called.
- **Loader-above-boot.** The kernel loads exactly one image ever: root (sosimg,
  §5.6). Every later process is made by a holder of the launch capability,
  through `process_create`, from an image it holds as a `Memory`: root, from the
  image blobs its region table names, and the image's spawner, from the
  executables its clients hand it, which a file server gave them
  (`drivers/svc-proc`). The kernel has no second code path for process two, and
  root's process is made of the same parts: the boot door takes a record and a
  body for it, the first of each table, as the create door takes a child's
  (§2.7). **The kernel has one loader**, doing the copying (a userspace loader
  split is deferred until it is necessary): the kernel parses sosimg at boot and
  at `process_create` through the same phases — `validate_image` and
  `place_image` take the destination as a region parameter (`LoadRegion`) — and
  the two doors differ in three things. The failure vocabulary: the boot door
  raises `fatal_image`, because a machine whose only image is malformed has
  nothing else to run, and the create door returns `BadImage`, because a
  launcher must be able to report what it was handed. The device windows: only
  root's image may carry them. And the realtime bands: only root's header is
  read for them (§7), so only the boot accepts a version-4 image. "No second
  code path" is therefore kept by construction: nothing else in the kernel reads
  a segment record. **Root provides the memory and supplies no numbers.**
  `process_create(image:memory:)` takes two allocations (`Memory` capabilities;
  a `Pool` in either place is the `BadHandle` fault), segments are copied to
  their virtual link addresses inside `memory` or used in place in `image`
  (§5.6), whose grant rows then hold `image` as the copied ones hold `memory`,
  so either handle may be released while the child runs (§2.5), and **the stack
  is the kernel's grant at that region's top** — root's own loader rule, applied
  to a child. So root never parses an image, never computes a load address and
  never chooses a stack: the build sized each destination it gives root. The
  spawner makes processes of images the build gave no destination, so it sizes
  the destination itself, reading the image's segment table for the span it
  covers and adding the stack's length. That reading decides the length, or that
  the image has none, and nothing else: the create judges and places the image
  from its own copy of the header and table (§8). On a translating tier the link
  address is the virtual address the kernel's mapping establishes, over the
  frames of the `memory` region the launcher passed (§5.5); on a non-translating
  tier the virtual and physical addresses coincide.
- **The build emits a region table; the kernel interprets nothing.** The
  stitcher appends each child image as it is and records its rows (`{base, len}`
  and the kind column) in a fixed-symbol section; the kernel mints one sealed
  object per row, of the row's kind, and hands them to root through
  `BootHandleNext`; root's config says which ordinal is which. A missing table
  is zero regions. An image without children may still have a table: a root
  that drives a device boots with its device row, and an image that only sets
  boot flags has a header and no rows. The header is a magic word, a version,
  the row count and a **boot flags** byte; the kernel accepts exactly its own
  version and refuses a flag bit it does not define, and a kind byte it does
  not define. Bit 0 is "no tick": the kernel arms the scheduler tick (§7)
  unless it is set, so an image with no table, or with the flags zero, runs
  with the tick, and only an image that asks is cooperative. A table whose
  rows the Memory and IoMemory slabs cannot hold at boot, all together or of
  one kind, stops the boot, and so does one whose rows root's handle table
  cannot hold beside its first handles. Root's table is the body's
  `MAX_HANDLES` entries and the handle blocks its image gives it (below).
- **The kind column types every row**. `Ram` (0)
  mints an allocation, a `Memory` that came from no pool (§2.5); `Device` (1)
  an `IoMemory`; `Pool` (2) a `Pool`. Root's boot pools are minted with
  `pool_rights()`, its boot allocations with `memory_rights()` and its device
  windows with `iomemory_rights()`, each charged to root. The table's version
  changes with the kind column, since a table written for two kinds is not one
  a kernel that knows three may guess at.
- **The build types each row by its role.** The tree's stitcher
  (`tools/sos_runner.py`) writes, in this order, which root's config reads as
  tags: one image blob per child, one destination per child, then the RAM pool
  if the case has one, the console's device window if it has one, then each
  device row the case names, in its order, as the board states it. It puts a
  pool row's base on the protection grain (§2.5). A child's image blob and its
  destination are allocations, because `process_create` takes allocations and a
  launcher cannot allocate a blob from a pool: it would need the blob's length
  before it holds the blob (§2.5), which the build writes as a linker
  expression. The pool row is a pool. A case that allocates from a blob or a
  destination types that row as a pool instead, and what it allocates there
  reads zero (§2.5): a case that runs a child from an allocation in RAM keeps
  the blob a `Ram` row, allocates from the pool row, and copies the image in. On
  the ESP32-S3 the blob rows lie in flash: an allocation there is an image
  source and nothing else (a `map` of it is `NoResource`, a destination
  `BadImage`, a donation `BadArg`, §2.5, §5.6, §2.8), a pool there allocates
  only such allocations, and the segments a child uses in place count on the
  image allocation they lie in (§2.5), so a launcher may release its image
  handle while the child runs out of flash.
- **The table of an image built from its description.** The image builder
  (`tools/sosimage`) writes, in this order, which root's config reads as tags:
  one image blob per child, one destination per child, then the image's rows,
  for a hand-written root in the order its description lists them, and for
  the stock root a row per device the image uses, in the order it first uses
  each. Then come a row per pool, for the stock root a row per heap its
  processes declare, and last, in an image that states an `[archive]`, a `Ram`
  row over the archive's bytes, which root gives, read-only, to the process
  whose declaration has a `blob` record. After the rows comes nothing, or the
  image's slab block, below.
- **The stock root's plan.** For an image whose root is the stock root
  (`root/`), the builder also writes the module `imageplan`, in the types of
  `bootplan`: for each child, the tags of its image and destination rows, its
  quota rows, its band map (the packed word `BandMap` takes: the simple map,
  the full map, or a table of the eight bands' levels, as its image's `bands`
  or else its declaration's `bands` gives it), its cores (the core set and the
  main thread's core its image's `cores` and `core` or else its declaration's
  ask for, or none), the rights word
  each of its ceilings is narrowed to (the declaration's `[ceilings]` word, or
  every right but the opt-in `Physical` without one, intersected with its
  image's `ceilings` for the kind; a word for every kind whose result is not
  every right), the records to give it (each with its tag, its
  source, for a carve the offset and length, and the keep word it is given
  with), the System rights its System record keeps, by name, the tag it is
  started with and its exit policy;
  the connections; the setup writes; and in an image that names a console, the
  console's connection and the child serving it. The stock root holds no device
  code, address or line of its own: it creates every child, makes the setup
  writes (a carve of the register's grain from its device's row, mapped,
  written, unmapped and released; a `set` or a `clear` reads the register first
  and changes only its bits), sets each child's quota rows and band map, narrows
  its ceilings and gives its records under the launch convention below, attaches
  every child to its one Waiter, starts every child, and supervises. Only the
  handle `ProcessCreate` answered carries `Wait` (§2.2), so a child cannot
  attach itself and root's attach never meets another holder's. The builder
  sizes the tables the plan needs, from the plan and the kernel's numbers.
  Root's table is the most handles root holds at any step, rounded up to whole
  handle blocks past the body's `MAX_HANDLES` entries; an image's
  `root-handles`, rounded up the same way, may state it longer and never
  shorter.
  The handle blocks the image links are root's and each child's, for its
  `Handle` row past `MAX_HANDLES`; an image's `handle-blocks` may state the
  total larger and never smaller, and the slab block carries root's count.
  The Thread, Event, Waiter, Timer, Mapping, Pipe, Memory and IoMemory slabs
  are summed the same way: each total is at least root's own objects of the
  kind plus each child's row of it, whether its declaration or its image
  entry states the row. Root's own are its main thread, its one Waiter and
  the Memory objects of the region table's rows, and in an image that names a
  console its console's watchdog: a second thread, its Waiter and Timer and
  the Event that wakes it. A kind a child states no
  row for counts nothing of it, except Thread, which counts its main thread,
  and Memory, which counts at least its heaps, each one once, since its
  `Memory` row covers them. The Mapping slab is the larger of the sum and
  four per process body. An image may state such a total above its sum and
  never below it; the builder refuses one below, naming the kind, the sum and
  the image's total.
  A hand-written root has no plan to read: the image or its board's
  `[limits.default]` states both keys, and with neither root's table is
  `MAX_HANDLES` and the machine holds no blocks.
  Each boot set is held to `BOOT_SET_CAPACITY`: root's, one record per row
  of the region table, and each child's, its records, the console's inlet and
  its heaps' pools among them. The builder refuses a
  plan the stock root could not carry out: one at whose steps root would hold
  more handles than the longest table, `MAX_HANDLES` + `MAX_TABLE_BLOCKS` ×
  `HANDLE_BLOCK`, naming the step; a child whose `Handle` row is past the
  longest table; a boot set past `BOOT_SET_CAPACITY`; or one at whose steps
  the objects root makes of a kind would pass the
  image's slab of it: Process objects (root's and one per child), Pipe objects
  (one per connection), Interrupt objects (one per line), and IoMemory objects
  (one per device row, one per carve given, and one for each setup write's carve
  while it is written); a quota row past its bound, a row the image gives below
  the declaration's or, for a kind the declaration leaves out, below the one the
  image's children start with (an image raises a row and never lowers one), a
  `threads` row of 0 (a child's first thread is charged to it), and a child
  whose `Handle` row is short of what it holds when it starts, the console's
  inlet below included. A step that fails
  prints the step, the child and the status and stops the machine; a child whose
  image says `on-exit = "shutdown"` stops the machine when it ends, and the
  machine stops when every child has ended.
- **After the rows, the image's slab areas.** The table is at version 6. After
  its rows comes nothing, or one whole block: a magic word, the number of
  areas, one quota default for each `QuotaKind` (the rows the image's children
  start with, §2.9), the number of handle blocks root's table takes and a
  reserved word, then one entry per area naming a `SlabKind`, the area's base
  and its length. The build links each area into the kernel's own memory,
  sized to the image's limits (§2.8). Anything else after the rows stops the
  boot, a partial block and bytes after the block included. The kernel reads
  the block before the first process exists, before root's record, body or
  rows are taken, and each of these stops the boot, naming what it found:
  - a kind that is not a `SlabKind`, or a kind two areas name: a kind is
    raised by one extent;
  - an area whose length is not a whole, nonzero number of its kind's slots,
    counted as a donation counts them (a thread's slot with its saved
    context, a connection's with its staging ring, §2.8), or whose base is
    not aligned as those slots need;
  - an area not wholly inside the kernel's slab region, the span of its
    zero-initialised memory between the board script's `_sos_slabs_start` and
    `_sos_slabs_end` (a base or a length the machine's word cannot hold is
    outside it, and so is a base that is neither physical nor the kernel's
    own address for a physical one), or an area that meets another;
  - a kind whose capacity with its area would pass `MAX_SLAB_CAPACITY`, and
    for `Pipes` a count of connections whose exchanges would pass it, which
    at `PIPE_INFLIGHT` exchanges a connection comes at a smaller count;
  - capacities at boot that break a relation of §2.8's: records below
    `PROCESS_RECORDS_PER_BODY` × bodies, threads below bodies, attachments
    below events + interrupts + timers + records, or bodies beyond the
    domain pool (`hal.PROT_DOMAIN_SLOTS`);
  - a quota default below `kcore.limits`' compiled default for its kind,
    one that is not a limit (at or above `QUOTA_UNLIMITED`, which a row
    reads as no cap at all, §2.7), one not below its slab's capacity at
    boot, a `Handle` default not below `MAX_HANDLES`, or a `Mapping` default
    above the grant-row budget less `IMAGE_GRANT_ROWS`;
  - root's handle blocks more than `MAX_TABLE_BLOCKS`, or more than the
    `HandleBlocks` slab holds at boot.

  Then each area is zeroed again and installed as one more extent of its
  slab, as a donated region is (§2.8). What a process can observe afterwards
  is a machine that booted with those extents: a kind's capacity at boot is
  its floor plus its area, everything that reads a capacity (the bound on
  bodies, §2.7; root's mapping clamp, §2.9; the row bound above) reads it so,
  and a donation adds to it as to any other extent. The area takes one of
  the kind's `MAX_SLAB_EXTENTS`, so a kind raised by its image accepts one
  donation fewer. Root's handle blocks are the first taken from the
  `HandleBlocks` slab: they are attached to root's table before its first
  handle is minted, so its System, Process and Thread handles keep their
  words and its rows fill the longer table and boot set (§3). An image with
  no block gives root none. No handle names an area and no process can map,
  give or donate one: its bytes are the kernel's from the first instruction.
  The slab region is the one place the build links areas: each area is a
  section named `.bss.sos_slab<kind>`, and every board's link script gathers
  those sections, and only those, between the region's two symbols, apart
  from every other static of the kernel's, the arena and the boot stack. An
  area the containment check takes therefore lies over no static, and one
  that lies over a static, or over the arena or the stack, is outside the
  region and stops the boot. An image that links no area has an empty
  region.
- **A row typed wrong is the build's error, met at root's drain.** The kernel
  mints what the kind column says. A root that finds a pool under a tag its
  config gives to an allocation, or the reverse, learns it from the boot
  record's kind (the typed drain has no `Memory` to hand it for that record),
  and a handle of the wrong kind passed where the other is wanted is the
  `BadHandle` fault every op answers a word of the wrong kind with. Two rows
  over the same bytes are the build's error too, whatever their kinds: the
  kernel compares no rows.
- **The boot set is collected, not widened.** The entry register carries exactly
  one handle — System — and everything else the kernel minted for root before it
  ran is drained through `ProcessOp.BootHandleNext`, one `{tag, kind, handle}`
  record per call, through §2.2's copy-out funnel. The drain answers records
  in the order they were queued: root's in row order, a child's in the order
  its launcher gave them. A record `start(boot_tag:)` took is stepped over and
  never answered, and the records around it keep their order. Exhaustion is a
  status (`Drained`) that stays exhausted, because a loop that drains an
  iterator ends by meeting the end. The tag is a region ordinal out of the
  build-emitted table and the kernel assigns it no meaning: which ordinal is
  an image, which is a destination, which is a device is root's config. That
  keeps the kernel's half of the launch flow identical for a hand-built system
  and for dynamic loading whenever it arrives.
- **Every process has one.** The boot set is per-process: the kernel writes
  root's at boot and a launcher writes a child's with `ProcessOp.Give`,
  through the same machinery, and a child drains its own through its own
  Process handle exactly as root drains root's. The two producers are
  indistinguishable on purpose — the kernel is the giver nobody gave to — and
  the drain is one op with one exhaustion rule. Three rules carry the model:
  - **The tag is the identity, and tags are the launch flow's only cross-process
    vocabulary.** A tag is the giver's own word handed back unread (the
    `Waiter.add` key precedent): the kernel is a courier, never an interpreter,
    and a launcher and a child agree on meaning through config and manifest. So
    a give answers with a status alone — the child-side word means nothing to
    the giver, which can call no op through it — and a duplicate tag is refused
    at the give, because an identity naming two handles would make the boot
    lookup ambiguous.
  - **The set freezes at `start`.** Whatever a launcher gives must be complete
    at the child's first instruction, and the start call is the barrier that
    makes a half-populated table unrepresentable with no synchronization
    invented; a give afterwards is a `BadState` fault. The drain has no
    deadline at all — records persist until consumed, so a child that drains
    late drains correctly.
  - **`start(boot_tag:)` is how the first handle arrives.** The kernel resolves
    the tag to the child-side word and puts it in the first argument register,
    so the entry is `_start(boot_handle)` and the launch flow never shows a
    launcher a child-relative word (§2.7 holds the creation ops to the same).
    Resolution consumes the record the tag names — the register is the delivery
    — so the drain never answers with a word the child already holds. The no-tag
    form is the default, and a child started with it and given nothing is the
    sandboxed compute process (sandboxed on the isolated tiers); a tag naming no
    given record is a `BadArg` fault, and "no tag" is a form argument rather
    than a reserved tag value, because zero is a legitimate tag (root's region
    ordinals start there).
- **A child bootstraps exactly as root does.** A launcher mints a masked
  sibling of its own System handle (§3's `MINT_OP`), gives it under a tag with
  a keep mask naming the rights the child's declaration names, or its image's
  default, at most `Debug | ProcessSelf | ClockGet | Transfer | Random` but for
  the image's console and its spawner, which are given more by name (the launch
  convention, below), and starts the child naming that tag. The sibling keeps
  `Transfer` until the give, which checks it; the give's mask decides whether
  the child does. The child then does what root does at boot: adopt the
  System handle in its first argument register, derive its own Process
  object from it, drain its boot set from there. So the kernel has one way in
  for every process, which is the same claim loader-above-boot makes about
  images, and the differences between root and a child are entirely in
  rights: the masked System handle it is given, and the rights ceilings it
  inherits and its launcher may narrow before or after `start` (§2.7). The
  launcher keeps the child's Process handle, so it supervises (`get_status`,
  the death wait and `kill`, §8) while the child manages itself. What the
  mask withholds is enforced at run time by the ordinary rights check — a
  child that asks to `shutdown`, or makes the debug print without `Debug`, is
  `AccessDenied` and dies, and the machine keeps running. A `print` is not
  that op unguarded: the runtime asks its System handle's kind and rights
  (`INFO_OP`) before its first write, and a process whose handle is no System
  holding `Debug` prints nothing.
- **What a launcher furnishes reaches hardware.** `give(iomemory:)` hands a
  child a device's window, over the `Transfer` bit `iomemory_rights()` mints,
  and `give(interrupt:)` hands it the device's line, a bound Interrupt (§2.8),
  with no further mechanism: moving a driver out of root needs no kernel change,
  because a device window and a line are capabilities rather than manifest keys.
  Two shapes are both ordinary and a launcher picks by policy: give the
  capability and let the child install its own row (the driver child), or keep
  the capability and install the child's row yourself (a shared page the child
  holds no region object for). Attenuation runs the same way on either:
  `Memory.mint(rights:)` narrows an allocation before it travels (§2.5's
  `MemoryRight.MapExecute`), and `Pool.mint(rights:)` narrows a pool, and with
  it everything allocated through the narrowed handle.
- **The launch convention** (userspace convention, not kernel surface). A
  launcher that follows it gives a child exactly the records its declaration
  lists (`process.toml`), under their tags, in declared order, before start,
  and in an image that names a console the console record after them
  (below). It sets the declared quota rows before any give (§2.7,
  `QuotaSet`). It sets the band map its declaration's `bands` gives (§7,
  `BandMap`) after the quota rows, when that is not the simple map every
  created process has: `bands = "full"` asks for the identity map, and a
  table of all eight bands (`background`, `low`, `normal`, `high`, `rt0` to
  `rt3`, each a level from 0 to 7 that does not fall as the band rises) for
  its own. An image may state a process's `bands`, with the same forms, in
  place of its declaration's. The builder refuses a client, declared or
  holding the console's inlet, whose `Normal` level is above its server's,
  whatever form each map was written in, since a client's `Normal` level may
  not be above its server's, unless the server's `serve` record states
  `clients-above = true` (a server whose clients post and wait on it only
  when its rings are full); a child whose image header states a band map,
  which only root's is read from; and an image in which a process whose
  declaration states `bands-alone-above = N` has a band from `normal` up at
  level N or below in its effective map (its image's `bands`, else its
  declaration's), or runs beside another child whose map reaches above N
  (root is not a child and is exempt). It grants the cores its image's `cores`
  and `core`, or else its declaration's, give (§7, `Cores`) after the band map;
  a process that states none is granted none and runs on the launcher's core,
  and the builder refuses a description naming a core its board does not have.
  It narrows each of the child's rights ceilings (§2.7, `RestrictRights`) to its
  declaration's `[ceilings]`, when it has one, and otherwise to every right
  but the opt-in `Physical`, each intersected with the image's `ceilings` for
  the kind (below), after the quota rows and the band map and before any
  give, and gives each record with the record's rights, or
  its kind's effective ceiling (below). It gives windows,
  lines and endpoints as capabilities: a client gets an inlet minted with
  `Post | Transfer`, a server the outlet. It starts the child with its System
  record's tag, a sibling masked with the System rights the
  record names (`rights`, by `SystemRight`'s names: `debug`, `process-self`,
  `clock-get`, `transfer`, `random`, `console` for the image's console, and the
  spawner's seven for its spawner, both below), and keeps the child's Process
  handle. A record that names none keeps the image's default, the `rights` of
  its image description's `[system]`. When the image states none, that is all
  five, or in an image that names a console (below) `process-self`, `clock-get`,
  `transfer` and `random`: there a program written with `main` prints through
  the console, so `debug` is for a process that writes through the debug print,
  the console's driver among them, and its record names it. An empty list, in
  either place, keeps none. Those five are the ceiling: every right an image may
  name, so an image narrows the default and never widens it. With `console` and
  the spawner's seven they are every right a declaration may name, and the image
  builder refuses any other by name. `console` is `SystemRight.Console`, the
  console claim (§2.8), and the stock root gives it only to the image's console,
  the process serving `[image] console`: the builder refuses it, by name, in any
  other process's declaration, in an image that names no console, in an image's
  `[system]`, and in any declaration of an image with a hand-written root, which
  names no console. The spawner's seven are `process-create`, `mint`,
  `slab-donate`, `tier-get`, `stats-region-map`, `interrupt-bind` and
  `process-observe`. The stock root gives them only to the image's **spawner**,
  the one process `[image] spawner` names: it creates processes at run time
  (`process-create`), gives each a System sibling it mints and narrows (`mint`),
  and holds the rest so that a sibling can carry any of them (`drivers/svc-proc`
  is one). The builder refuses each of the seven, by name, in any other
  process's declaration, in an image that names no spawner, in an image's
  `[system]`, and in any declaration of an image with a hand-written root, which
  gives its own System handles as it chooses. So of the processes an image of
  the stock root's lists, at most one is given the right to create processes.
  `Shutdown` and `entropy-add` (§2.8) are the launcher's own to give, never a
  declaration's or an image's, and the builder refuses `entropy-add` by name in
  either. A child that knows its records by tag drains them all at once
  (`sos.BootSet`) and takes each by its tag. A set holds up to
  `BOOT_SET_CAPACITY` records (`sosabi`) inline, a few words each, so each copy
  of one is that much stack: a program written with `main` has its start-up
  drain the set in place into storage of the runtime's, not into the start-up's
  frame, which stays under `main` for the process's life, and `main` takes it
  with `sosmain.take_boot_set()`. A process that declares heaps gets one pool
  for each, under the runtime's heap tags, given with
  `PoolRight.Allocate | Map | Transfer | Mint | Extend` and nothing else.
- **Ceilings and record rights** (userspace convention, not kernel surface).
  A declaration may carry a `[ceilings]` table: a key is a handle kind in
  kebab case (every kind but System: `process`, `thread`, `event`, `waiter`,
  `interrupt`, `clock`, `timer`, `memory`, `iomemory`, `mapping`, `pool`,
  `pipe-inlet`, `pipe-outlet`, `pipe-reply`, `pipe-request`), and its value
  lists the rights of that kind's rights enum (§3) the process may hold, each
  by its case in kebab case. The table is complete when present: a kind it
  does not list gets no rights. A declaration with none leaves the child the
  launcher's ceilings but for the opt-in rights, `MemoryRight.Physical` and
  `PoolRight.Physical` (`physical`), which a process holds only when its
  declaration asks for them and its image grants them: the launcher narrows
  its `Memory` and `Pool` ceilings to every right but those. The launcher
  narrows the child's ceiling
  for every kind to the table's word, and gives each record with its keep
  mask, so what the launcher gives the process and every handle the process
  mints are within its declaration. A ceiling bounds what a process obtains
  from the kernel and not what it is sent: a handle that arrives in a pipe
  message carries the rights its sender gave it (§2.7). A record
  (any kind but `system`, whose rights are System's, bounded above, and `blob`,
  which is given with `map` alone) may carry `rights`, a list of its kind's
  rights (a window's are `IoMemory`'s, a line's `Interrupt`'s, a serve's
  `PipeOutlet`'s, a client's `PipeInlet`'s, a `memory` record's `Pool`'s, a
  `mounts` record's `PipeOutlet`'s and a `mount` record's `PipeInlet`'s), which
  are the keep mask of its give; a `mount` record must carry them, and any other
  record with none is given with its kind's ceiling when the declaration has
  `[ceilings]`, and with every right its source holds but the opt-in ones
  otherwise. A record's rights lie within its kind's ceiling, the default one
  when there is no `[ceilings]`. The image builder refuses, by name, an unknown
  kind or right, a right named twice, a `system` key, a record's rights outside
  its ceiling, an opt-in right in a record's rights that `[ceilings]` does not
  ask for, and a table that withholds a right the process's runtime spends: for
  a program written with `main`, its Process handle's `BootHandles`,
  `ThreadSelf` and `Exit` and its main thread's `Control`; for a process with a
  heap (written with `main` or not), the Process handle's `BootHandles`, `Mint`
  and `Map`, the heap's `Memory`'s `Map` and `Extend`, its `Mapping`'s `Grow`
  and `Base`, and its pool's `Allocate`, `Map`, `Transfer`, `Mint` and `Extend`;
  and in an image that names a console, the inlet's `Post`.

  An image narrows a declaration's ceilings with the `ceilings` table of a
  process's entry (`ceilings = { memory = ["map", "physical"] }`), which has
  the same kind and right names as `[ceilings]` and is the image's ceiling for
  each kind it lists. A process's effective ceiling for a kind is its
  declaration's, or every right but the opt-in ones when it has no
  `[ceilings]`, intersected with the image's; a kind the image does not list
  is left as the declaration says. An image never widens a declaration's
  ceilings, and grants an opt-in right only to a process whose declaration
  asks for it. An opt-in right (`physical`) must be in both ends, on each kind
  that has one: `[ceilings]` asks for it and the image's `ceilings` grants it,
  separately for `memory` and `pool`. The builder refuses, naming the process,
  the kind and the right, an opt-in right the declaration asks for and the
  image does not grant, one the image grants and the declaration does not ask
  for, a list of the image's that removes a right one of the process's own
  records keeps (a `memory` record's against the image's `pool` list, a
  window's against `iomemory`, a line's against `interrupt`, a serve's
  against `pipe-outlet`, a client's against `pipe-inlet`), a list that
  withholds a right the process's runtime spends, applied to the effective
  ceiling, and an unknown kind or right, a right named twice or a `system` key
  in the image's table. A record with no `rights` of its own keeps what the
  effective ceiling allows, so an image's list narrows it without a refusal.
- **The namespace's records** (userspace convention, not kernel surface). Three
  record kinds, each at most once in a declaration, make an image's namespace,
  and `docs/formats.md` states their keys and refusals. A `blob` record is given
  the image's archive, the file server's to serve, as a read-only `Memory`. A
  `mounts` record belongs to a host, a namespace server others are mounted into:
  it is given the serving end of one connection for each `[[mount]]` the image
  makes on it, under consecutive tags. A `mount` record belongs to a mounted
  server: it is given the client end of its mount's connection, never with
  `mint`, since the connection is how its host knows it.
- **The console record** (userspace convention, not kernel surface). The
  tags from `0xFFFF_FF00` to `0xFFFF_FFFF` are the runtime's: a launcher
  gives a record under one for the runtime to take, and the image builder
  refuses a declaration that names one. The first is `CONSOLE_TAG`
  (`bootplan`). An image whose root is the stock root may name its console,
  `[image] console = "PROCESS.RECORD"`, a serve record of `uartproto`; the
  builder refuses a reference to no process or record, a record that is not
  a serve, another protocol, and the key in an image with a hand-written
  root. Every other process of the image is then given one record more,
  after its declared ones: an inlet of that connection under `CONSOLE_TAG`,
  minted as a client's is, so the stock root gives it as any other inlet.
  A process holds it from its start, so the builder raises by one the
  handles it holds when it starts, and a `Handle` row at its declaration's
  own floor is refused in such an image. A program written with `main`
  (`sosmain`) gives the record to its runtime before `main` runs, and holds
  it for its life: each `print` line goes to the driver as `uartproto`
  `Write` messages of at most `MAX_PAYLOAD` bytes, posted, or called when a
  post finds no room in the ring or the caller's table, and the runtime
  waits for a `Sync` before the process exits or panics, so every line it
  printed comes before the kernel's exit or fault line. A process with no
  console record prints through the debug print when its System holds
  `Debug`, and its lines are dropped otherwise.

  The stock root keeps an inlet of the console's connection for itself, past
  the release of what else it holds. It prints through the debug print until
  that answers `Claimed`, which it does once the console's driver has
  claimed the console (§2.8), and from then on writes its lines to the
  driver through its inlet without ever parking: each line is posted with
  its claim kept and the claim attached to the Waiter root supervises on, so
  an answer arrives beside the deaths; at most four lines are posted, and
  behind them root keeps a backlog of 2 KiB; a post refused for room, quota
  or a table row waits in the backlog for the inlet's room level; a line that
  finds the backlog full is dropped and counted, and root says how many once
  the console moves again. When the kernel did not print a death's lines
  itself, because a claim held them back, root prints the death record's
  detail after its `ended` line (§8). If the driver dies, root writes every
  line it holds, in order, through the debug print, and goes on there. Once
  the console's process is the only child left and every line root posted
  is answered, root drops its inlet, so the driver sees its last client go.
  Before a stop, root waits for its lines' answers and then sends the driver
  a `Sync` and waits for its answer, so its last line has left the device's
  transmit holding register or FIFO before the halt line, and on a part only
  its last byte may still be in the shift register. An error that ends root's supervision after its lines
  went to the driver kills the console's process first and writes what root
  holds through the debug print, so the error's own line is printed. A
  watchdog thread of root's, at `Rt1` (§7), wakes a second after each of its
  wakes while root has a message unanswered. At each wake it reads the
  connection's take count (`PipeInlet.taken`, §2.1), and whether a message of
  root's still waits on the driver: one of root's claims the driver has not
  settled (`PipeReply.ready`), or, with none posted, root's last post refused
  for room at a take count that still stands. Both are the driver's to
  change, and neither needs root's own thread to run, so a root kept from
  running does not get a healthy driver killed. When the take count has not
  moved and root's message waits, two wakes in a row, the driver is alive and
  not serving, and the watchdog kills it; root then prints `root: console
  stalled, killed` before what it held. The `Sync` promise above is
  unchanged.
- **v1 protocol conventions** (userspace convention, not kernel surface): a
  launched process receives one bootstrap pipe handle at launch; its first
  messages request its initial handle set from the launcher (name-service
  discovery = ask by string name over that pipe). Conventions are versioned in
  the `sos` userspace module, not in the kernel. Every mechanism the
  convention needs exists — a launcher creates a connection
  (`ProcessOp.PipeCreate`), gives an end to a child under a tag, and the child
  drains it and calls (`tests/uart-service` is that flow with a driver at the
  far end), and a message can carry the handles an answer consists of (§2.1).
  The convention itself is not written: a client finds a service by the boot
  tag its launcher chose. What finds one by a string is the namespace, by path,
  for a process given an inlet of it (`docs/userspace.md`).
