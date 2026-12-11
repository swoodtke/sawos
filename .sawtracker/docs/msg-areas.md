# Message areas: memory a request lends its server

Design for the owner's review. Nothing here is built and nothing in the tree
was changed. Section 16 lists the decisions that need a ruling, each with a
recommendation.

## 0. Summary

A client attaches up to two ranges of its own memory to a pipe request, each
lent for reading or for writing. The server, holding the request's obligation,
has the kernel copy between such a range and its own memory, at most
`PIPE_AREA_COPY_MAX` (4096) bytes an op. The copy is one kernel copy, from one
process's memory to the other's, under the kernel lock, through a translation
made afresh against the client's rows at every op.

- **Names.** An attached range is an **area**. The send side lends areas in a
  longer send record that `Post` and `Call` accept beside the plain one
  (`PipeSendAreasRecord`); `sos` builds it with `PipeAreas.lend_read` and
  `lend_write`. The receive side is two ops on the obligation,
  `PipeRequestOp.ReadArea` and `PipeRequestOp.WriteArea`, gated by a new bit,
  `PipeRequestRight.Area`, and wrapped as `PipeRequest.read_area` and
  `write_area`. One new status, `SosStatus.NoArea`.
- **Shape: two areas in total, each with a direction** (`PIPE_MSG_AREAS` = 2).
  Every M6 call fits: `readv`/`writev` (musl's stdio, two of one direction),
  `rename`/`link` (two paths), `stat`/`statfs`/`readlink` (a path and an
  output), `read`/`write`/`pread`/`pwrite`/`getdents` (one). Two read plus two
  write would cover nothing more in M6 and costs twice the kernel memory. The
  lead's view holds.
- **Limit: on each copy op, not on each area.** An area may be as long as the
  row it lies in; one op moves at most one preemption stride, so no op is
  ever split by the kernel. A 64 KiB `read` stays one request: the server
  makes sixteen 4 KiB ops, 18 traps and 2 switches in all, against 48 traps
  and 32 switches for sixteen 4 KiB requests. The lead's view holds.
- **Lifetime.** Areas live with the exchange: from the stage until the reply
  is written or the claim is abandoned. The client promises the bytes stay
  where they are until then, as with DMA. A copy that finds them gone answers
  the server `NoArea` and leaves the client alone.
- **Concurrency.** Rows change only under the kernel lock, which an op holds
  from entry to exit, and the area copy takes no preemption point. So within
  one op the client's map cannot change, and across ops nothing is kept: every
  op translates again, and a range that was unmapped and given to a third
  process is never reached. The bounded copy is what makes holding the lock
  acceptable: it adds no masked window the loader's strided copy does not
  already take.
- **Forwarding** is free. Areas belong to the exchange, and a forwarded
  obligation names the same exchange, so a server down the chain reads the
  client's path or writes its buffer directly. No narrowing in v1.
- **Cost.** A 4 KiB `read` with an area is about 8,700 instructions on
  riscv32 (one round trip, one extra trap, one 4 KiB kernel copy), against
  about 13,000 through M6's window (two 4 KiB user copies, a grant row per
  client and server, one request in flight per server) and about 115,000
  through 128-byte bodies (35 round trips). The kernel pays 16 bytes of DRAM
  per exchange on 32-bit boards and 32 on arm64: 1 KiB on the ESP32-S3,
  against K4's 7.5 KiB.
- **M6 drops its I/O window and K4.** Paths ride as read areas, forwarded with
  the obligation; file data rides read and write areas (Section 15).
- **Five units**, each landable alone (Section 14).

## 1. The model

```text
  client C                         server S
  --------                         --------
  call(body, areas: [buf W 64K])   wait -> message, obligation R, area meta
        |  parked                  write_area(R, 0, off 0,     src, 4096)
        |                          write_area(R, 0, off 4096,  src, 4096)
        |                          ...                (each: one kernel copy,
        |                                              S's memory -> C's buf)
        v                          reply_wait(R, body: count)
  reply arrives, buf filled
```

- A **request** may lend up to `PIPE_MSG_AREAS` areas: an address and a length
  in the sender's memory, each with an access, `Read` (the server may read it:
  a path, `write`'s data) or `Write` (the server may write it: `read`'s
  buffer). The access is named from the server's side, because the server's
  ops are what it gates.
- The **server** learns each area's access and length in the record the
  message arrives in. Through the obligation it copies at most
  `PIPE_AREA_COPY_MAX` bytes per op between an area, at an offset it chooses,
  and a buffer of its own. Each op answers the area's whole length as its
  value, so a zero-length op is the question "is there such an area, for this
  direction, and how long is it".
- **Replies lend nothing.** A reply record is the plain send record; the area
  ops live on the obligation, and a claim has no counterpart.
- The kernel stages **no area bytes**. It keeps each area's address and length
  in the exchange and copies straight from one process's memory to the
  other's, so a lent range of any length costs the same two words.

## 2. The shape: two in total, or two read and two write

The owner's note allows "up to 2 areas ... for either reading or writing (or 2
for read, 2 for write)". The two shapes:

| | 2 in total, each with a direction | 2 read + 2 write |
|---|---|---|
| `PIPE_MSG_AREAS` | 2 | 4 (indices 0-1 read, 2-3 write) |
| exchange slot, 32-bit (riscv32, Xtensa) | +16 B | +32 B |
| exchange slot, 64-bit (arm64) | +32 B | +64 B |
| access encoding | 2 bits an area, in the exchange's free pad byte | the same byte |
| send record, 32-bit / 64-bit | 48 / 96 B (plain is 24 / 48) | 72 / 144 B |
| message record prefix, 32-bit / 64-bit | 40 / 64 B (today 32 / 48) | 56 / 88 B |
| wait record prefix, 32-bit / 64-bit | 56 / 96 B (today 48 / 80) | 72 / 120 B |

Per board, at the exchanges each board holds (`MAX_PIPES` × `PIPE_INFLIGHT`,
`PIPE_INFLIGHT` being 16; a board's `[limits.default] pipes` raises it):

| board | exchanges | 2 in total | 2 + 2 | K4, for scale |
|---|---|---|---|---|
| ESP32-S3, S3-R8, ESP32 | 64 | 1,024 B | 2,048 B | 7,680 B |
| riscv32, riscv32-flat | 128 | 2,048 B | 4,096 B | 15,360 B |
| arm64 | 128 | 4,096 B | 8,192 B | 15,360 B |

On riscv32 the first 64 exchanges are in `.bss` and the rest in the image's
slab area; on the ESP32 boards all 64 are `.bss`. The S3's stamped profile has
about 5 KB of DRAM left: two in total takes a fifth of it, two plus two two
fifths.

**Every M6 call against the shapes.** The probe's syscall list (M6 design
Section 2.3), with what each needs in one request:

| call | areas | fits 2 in total |
|---|---|---|
| `read`, `pread`, `getdents64` | 1 W | yes |
| `write`, `pwrite` | 1 R | yes |
| `readv` (musl's `__stdio_read`: the caller's buffer, then the `FILE` buffer) | 2 W | yes |
| `writev` (musl's `__stdio_write`: the `FILE` buffer, then the caller's) | 2 R | yes |
| `openat`, `mkdirat`, `unlinkat`, `faccessat`, `fchmodat`, `utimensat` | 1 R (the path) | yes |
| `newfstatat`, `statfs` | 1 R + 1 W (the path, the record) | yes |
| `readlinkat` | 1 R + 1 W (M6 answers `EINVAL`) | yes |
| `renameat`, `renameat2`, `linkat` | 2 R (two paths) | yes |
| `posix_spawn` (`SpawnBegin`) | 1 R (argv, envp and the cwd packed into one block, as the window carried them) | yes |
| `fstat`, `lseek`, `ioctl`, `ppoll`, `fcntl` | none (inline) | yes |

The most any call needs is two in one direction (`readv`, `writev`, `rename`)
or one each way (`stat`). A `readv` or `writev` of more than two vectors is
served two vectors a request, which POSIX allows as a short count; the backend
gathers a `writev` of at most `PIPE_BUF` bytes into one buffer first, so a pipe
write that must be atomic stays one request. **Recommend two in total.** Two
plus two buys nothing M6 uses, for twice the DRAM and two more words in every
delivered message.

## 3. The limit: on each copy op, or on each area

**The owner's rule** is that the kernel never splits a copy: anything large
goes out of band. Both forms keep it; they differ in what is bounded.

- **Per op** (recommended): an area may be as long as the row it lies in, and
  each `ReadArea` or `WriteArea` moves at most `PIPE_AREA_COPY_MAX` bytes. The
  server loops; the kernel never does.
- **Per area**: an area is at most `PIPE_AREA_COPY_MAX` bytes, so one op can
  always move a whole area. The client loops, one request per 4 KiB.

**A 64 KiB `read`** (riscv32 instruction estimates, buffers word-aligned; the
pieces are Section 11's):

| | per op | per area |
|---|---|---|
| requests | 1 | 16 |
| client traps | 1 `Call` | 16 `Call` |
| server traps | 16 `WriteArea` + 1 `ReplyWait` | 16 × (`WriteArea` + `ReplyWait`) |
| traps in all | 18 | 48 |
| switches | 2 | 32 |
| kernel bytes copied | 64 KiB, once | 64 KiB, once |
| instructions, about | 3,000 + 16 × 470 + 16 × 5,120 ≈ 92,600 | 16 × 8,700 ≈ 139,000 |
| POSIX semantics | one `read`, one offset update in the server | 16 offset updates; a short read in the middle is the backend's to stitch |

On the boards the switches weigh more than the instruction count says: an IPC
round trip on the S3 costs far more cycles than its instructions, in cache
refills of flash-resident code (S3 ABI §14j), and per-area pays sixteen of
them. Per op also keeps a `SpawnBegin` block, a `getdents` of a large
directory or a 64 KiB pipe write one request, where per area would need a
`Memory` handle for anything over 4 KiB.

**Why the limit is the stride.** `PIPE_AREA_COPY_MAX` is published in `sosabi`
beside `PIPE_BODY_BYTES`, at 4096, and `kcore` asserts it is at most
`PREEMPT_STRIDE`: an area op takes no preemption point, so its copy is one
masked stretch, and one stride is the stretch the kernel already accepts
between two points of the loader's `long_copy`. If the stride is ever
re-measured lower, the assert stops the build and the published number is
decided again, rather than the area op quietly growing a longer masked
window. A strided copy with points (`long_copy`) would let one op move more,
and is exactly the chunking the owner ruled out.

**Recommend the limit per op.**

## 4. The send side

### 4.1 The records

The plain send record is unchanged, and `Reply` and `ReplyWait` take only it.
`Post` and `Call` take either it or a longer record that ends in the areas,
told apart by the record length they are handed, as today's ops already
require the exact length.

```saw
// sosabi, ops.saw

/// Areas one request may lend its server (spec §2.1). A published contract,
/// as `PIPE_MSG_HANDLES` is: the length of the area array in a send record
/// and of the area words in every delivered message.
public static PIPE_MSG_AREAS: Int = 2

/// The most bytes one `PipeRequestOp.ReadArea` or `WriteArea` moves.
public static PIPE_AREA_COPY_MAX: Int = 4096

/// What the server of a request may do with one of its areas. Named from the
/// server's side, because the server's ops are what it gates: `Read` is data
/// going out of the sender (a path, `write`'s bytes), `Write` data coming in
/// (`read`'s buffer).
public enum PipeAreaAccess: UInt8 {
    case Absent = 0,
    case Read = 1,
    case Write = 2,
}

/// The packed meta gains one access byte per area. 1 + 4 + 2 bytes sit in
/// the padding before the word-aligned handle words, as the length and the
/// kind bytes do today, on both word sizes (the pad shrinks from 3 to 1).
public struct PipeMsgMeta {
    public len: UInt8,
    public kinds: [UInt8; PIPE_MSG_HANDLES],
    public areas: [UInt8; PIPE_MSG_AREAS],
}
```

```saw
// sosabi, records.saw

/// One area a request lends: where it is in the sender, how long, and what
/// the server may do with it. A slot with access 0 is empty, and its address
/// and length must be 0 too.
public struct PipeAreaRecord {
    public addr: UInt,
    public len: UInt,
    public access: UInt,
}

/// A send record that lends areas: `Post` and `Call` only. It nests the plain
/// record, as `PipeReplyWaitRecord` does, so the two cannot drift about what a
/// message is.
public struct PipeSendAreasRecord {
    public msg: PipeSendRecord,
    public areas: [PipeAreaRecord; PIPE_MSG_AREAS],
}

public func pipe_send_areas_record_bytes() -> Int {
    sizeof<PipeSendAreasRecord>()
}

/// Delivered messages gain one word per area after the handle words: each
/// area's length. Words, because an area's length is a count of bytes of the
/// address space. A message that lends nothing, and every reply, carries
/// zeros.
public struct PipeMsgRecord {
    public meta: PipeMsgMeta,
    public handles: [UInt; PIPE_MSG_HANDLES],
    public areas: [UInt; PIPE_MSG_AREAS],
    public sender: UInt64,
    public bytes: [UInt8; PIPE_BODY_BYTES],
}
// `WaitBuffer` gains the same `areas` region between its handle region and
// its sender.
```

The record sizes move (32-bit / 64-bit): `PipeMsgRecord` 160 / 176 to 168 /
192, `PipeTakeRecord` 168 / 184 to 176 / 200, the wait record 176 / 208 to 184 /
224. The area region is two words, so it ends on a doubleword boundary on both
word sizes and the sender still follows it directly; the existing asserts are
restated one region later (`WaitHead` and `PipeMsgHead` grow the region) and a
new one pins `PIPE_MSG_AREAS * sizeof<UInt>() % 8 == 0`.

**The cost on a plain message** is the delivery prefix's two extra words,
written as zeros: a few stores on every take, resolve and message delivery,
and nothing on the send. A plain send record is copied in as today.

### 4.2 The builder in `sos`

The owner's sketch is `sos_message_add_memory(msg, addr, size)`. The C-shaped
floor needs nothing new on the send side: `sos_pipe_inlet_post` and
`sos_pipe_inlet_call` already take a record and its length, and a C or musl
caller hands them a `PipeSendAreasRecord`.

The typed tier gets a value that holds the area slots and the two `unsafe`
lends, where the promise is made:

```saw
/// The memory a request lends its server: up to `PIPE_MSG_AREAS` slots.
public struct PipeAreas {
    public(package) slots: [PipeAreaRecord; PIPE_MSG_AREAS],
}

extension PipeAreas {
    public static func none() -> PipeAreas { ... }

    /// Lend `len` bytes at `addr` for the server to read, in slot `at`.
    ///
    /// `unsafe`: the bytes must stay mapped, readable and unchanged until the
    /// exchange ends, which is when the reply is written or the claim is
    /// dropped. The kernel holds nothing in place: a copy that finds the bytes
    /// gone fails for the server, which answers as its protocol says.
    public func lend_read(&var self, at: Int, addr: UInt, len: UInt) unsafe

    /// The same, for the server to write.
    public func lend_write(&var self, at: Int, addr: UInt, len: UInt) unsafe
}

extension PipeInlet {
    public func send_areas(&self, body: &[UInt8; PIPE_BODY_BYTES], len: UInt,
                           handles: &var PipeHandles,
                           areas: &PipeAreas) -> Result<PipeMsg, SosStatus>
    public func post_areas(&self, body: &[UInt8; PIPE_BODY_BYTES], len: UInt,
                           handles: &var PipeHandles,
                           areas: &PipeAreas) -> Result<PipeReply, SosStatus>
}
```

Saw has no lifetimes, so the promise cannot be checked where a `PipeAreas`
outlives the call that sent it, which is why the lend is `unsafe`. The one
shape where the call itself is the lifetime is the fused `send`: it returns only
once the exchange has ended (a wakeable call made while the thread runs tasks
resumes its wait and does not return early, §10.1). So `sos` also offers safe
forms that take slices at the call, for the shapes Saw clients use, with the
slice borrowed for exactly the exchange:

```saw
extension PipeInlet {
    public func send_reading(&self, body: &[UInt8; PIPE_BODY_BYTES], len: UInt,
                             from: &[UInt8]) -> Result<PipeMsg, SosStatus>
    public func send_writing(&self, body: &[UInt8; PIPE_BODY_BYTES], len: UInt,
                             into: &var [UInt8]) -> Result<PipeMsg, SosStatus>
}
```

The M6 backend sits under musl and is handed raw pointers anyway, so it uses
`PipeAreas` with the promise musl's caller already made.

### 4.3 What the kernel checks at the send

`send_args` copies in whichever record the length names; any other length is
the `BadArg` fault it is today. For the longer record, a new `check_areas`
runs beside `check_send`, before anything is staged, and every refusal is the
sender's fault, on the rule every other part of a send record follows (§5.7:
validation happens before anything is unbound):

| question, in order | answer |
|---|---|
| `access` is 0, 1 or 2 | else `BadArg` |
| an empty slot (`access` 0) has address and length 0 | else `BadArg` |
| a slot of length 0 | accepted; its address is not looked at (a buffer of no bytes, §2.2) |
| a `Read` area lies whole in one non-device row that permits read | else `BadBuffer` |
| a `Write` area lies whole in one non-device row that permits write | else `BadBuffer` |
| no byte of the area is granted by a row that permits execute (either access) | else `BadBuffer` |
| no alignment | an area is bytes; `BadAlign` is never its answer |

The last four are the buffer rule (§2.2) asked with no alignment, which
`GrantRecord.is_buffer(va, bytes, need)` is on SO-260 and `translate_user` is
today. They cover overflow: a range whose end wraps lies in no row, since a
row holds `bytes <= top - va`. They cover W^X by the same walk every door
takes: a row that permits execute and grants any byte of the range refuses
it, whichever row the range lies in and whatever address the executable view
is at (`exec_alias` lets the walk be skipped when no such pair of rows
exists). So a client cannot lend its code to be read, which on the ESP32-S3
would be a kernel byte load in the instruction window, nor lend a writable view
of executable bytes to be written.

The checked areas go into the exchange at the stage (Section 6) as plain
numbers: the user address, the length, and two access bits per area in the
exchange's free pad byte. Nothing is translated for keeping.

**A `Call` that parks for room** keeps its record's address, as today, and the
resume reads it again (`resume_call_room`). The record may have been rewritten
by a sibling or the area unmapped meanwhile, so the resume asks the area
questions again, in the call's order (record, length, body, areas, then the
connection), and a failure is owed to the process at its next switch point
(`doom_process`, `BadArg` or `BadBuffer`), as a body that is gone at the resume
is today. Nothing is staged and nothing about the areas is kept.

## 5. The receive side

### 5.1 What the server learns

Every record a request arrives in (the `Take` record, and a wait record of tag
`Message`) carries, for each area slot, its access byte in the packed meta and
its length in the area region. A reply carries zeros. In `sos`, `PipeMsg`
gains:

```saw
public struct PipeAreaInfo {
    public access: PipeAreaAccess,
    public len: UInt,
}
// PipeMsg.areas: [PipeAreaInfo; PIPE_MSG_AREAS]
```

A server that receives an obligation as a carried handle (forwarding, Section
8) did not receive its meta. It asks with a zero-length op, whose value is the
area's length and whose status says whether the area holds that direction.

### 5.2 The two ops

| op | on | right | arg0 | arg1 | arg2 | value |
|---|---|---|---|---|---|---|
| `PipeRequestOp.ReadArea` (3) | the obligation | `PipeRequestRight.Area` | offset in the area | the caller's destination | count word | the area's length |
| `PipeRequestOp.WriteArea` (4) | the obligation | `PipeRequestRight.Area` | offset in the area | the caller's source | count word | the area's length |

An op takes three argument registers (§5.7) and this one has four things to
say, so the area index rides the count word's low bits: `count = (len << 2) |
area`, written by `sosabi`'s `pipe_area_count(area, len)` on both sides, the
way a handle word packs a generation and an index. The length is at most
4096, so it never comes near the word's top. The other choice, an argument
record through the copy-in funnel, costs a translation and a copy per op for
no gain.

`PipeRequestRight.Area` (`1 << 11`) joins `pipe_request_rights()`. An
obligation minted at a take or a delivery is capped by the taker's
`PipeRequest` ceiling (§2.7), so a launcher that narrows a server's ceiling
keeps it out of its clients' memory, as `Sender` keeps it from naming them.

The floor exports `sos_pipe_request_read_area(handle, area, offset, dst, len,
value_out)` and `sos_pipe_request_write_area(...)`, which pack the count word;
`PipeRequest.read_area(area: Int, offset: UInt, into: &var [UInt8])` and
`write_area(area: Int, offset: UInt, from: &[UInt8])` are the typed forms,
each `Result<UInt, SosStatus>`, 1:1 with the op.

### 5.3 The checks, in the order they are decided

Faults are what the caller could have checked from its own arguments; statuses
are what depends on the client's choices or the client's fate.

1. **Dispatch** (§3's order): a word that names nothing is `BadHandle`, a
   handle without `PipeRequestRight.Area` is `AccessDenied`. Faults.
2. **The count word**: an area index of `PIPE_MSG_AREAS` or more, or a length
   above `PIPE_AREA_COPY_MAX`, is `BadArg`. Fault: both numbers are published
   and the caller wrote both.
3. **The caller's own buffer**, when the length is not zero: the buffer rule
   for the caller's direction (`DEST` for `ReadArea`, `SOURCE` for
   `WriteArea`), with no alignment. `BadBuffer`. Fault. It is asked before the
   exchange, as `Take` asks about its record before the ring, so a bad buffer
   is the caller's fault whatever the exchange's state.
4. **The exchange**: not `Taken` answers `PeerClosed` (no obligation can name
   a `Replied` or `Settled` exchange, since `Reply` and `ReplyWait` consume the
   one name; the arm mirrors `pipe_reply_status`'s). The claim column at zero,
   the client having abandoned the request, answers `PeerClosed`.
5. **The sender**: not alive (`sender_alive`: the record at the kept index is
   live and holds the kept pid) answers `Revoked`, the word every op acting on
   a `Gone` process answers, and the word `PipeRequestOp.Sender` already gives
   for a dead sender.
6. **The area**: an access other than the op's (`Read` for `ReadArea`, `Write`
   for `WriteArea`; `Absent` is neither), an offset past the area's length, or
   a length that runs past it (`len > area.len - offset`, written so it cannot
   wrap) answers `NoArea`.
7. **The sender's memory now**, when the length is not zero: the buffer rule
   asked of `[area.addr + offset, len)` against the sender's rows as they are
   at this op, for the area's direction. A refusal answers `NoArea`, and the
   sender is not ended (Section 6).
8. **The copy**: one `copy_bytes` from one translation to the other, through
   the new cross door (Section 9). The value is the area's length.

A zero-length op asks 1, 2 and 4 to 6 and copies nothing, which makes it the
query Section 5.1 promises.

**Why the client's choices are statuses.** The area's direction and length are
the client's, and the server checks them against its protocol. A server whose
check has a hole would otherwise be ended by any client that lends the wrong
shape, which turns one server bug into a remote kill; as a status it is an
`EFAULT` or `EINVAL` back to that client. A forwarded obligation's holder never
saw the meta at all (Section 8). The numbers the server wrote itself, the
index and the length, stay faults. Question 3 asks the owner to confirm this
reading of the faults ruling.

**The new status** is `SosStatus.NoArea` (16): "the request has no area that
holds this copy". One status for a wrong direction, a range past the area and
the client's memory gone, because a server answers all three the same way
(the client lent what it did not have) and the meta already tells the first
two apart for a server that cares.

### 5.4 After the reply, after abandonment

The obligation is `NoCopy` at the typed tier and consumed on `reply`,
`reply_with` and `reply_wait`, so a second use is a compile error. At the raw
altitude the kernel's checks stand on their own:

- `Reply` and `ReplyWait` destroy the caller's entry on every path, and a
  one-shot has one name (`Mint` is absent from `pipe_request_rights()`), so a
  word kept after the reply names nothing: `BadHandle`, a fault (step 1). The
  word's generation stops it naming the next exchange in the slot.
- Step 4 still asks the state, so no path the ledger missed could copy for an
  exchange that has been answered.
- Abandonment needs no act of its own. It is derived from the claim column,
  as `reply` derives it (§2.1), and step 4 reads the column at every op, so
  the first op after the client drops its claim or dies answers `PeerClosed`.

## 6. Lifetime

**Areas live with the exchange.** They are set at the stage, by `Post`, by
`Call`, or at a room-parked call's resume, and they are usable while the
exchange is `Taken` with a live claim and a live sender. They end, with no
work, at whichever comes first:

- **The reply.** `Reply` or `ReplyWait` moves the exchange to `Replied`; the
  obligation's one name is gone with it. The reply's own stamp rewrites the
  exchange's sender fields to the replier, which is harmless because no op
  reads them for areas after `Taken`.
- **Abandonment.** The client drops its claim (the TELL idiom included), its
  last attachment of the claim goes, or it dies; the claim column reaches zero.
  So a TELL lends nothing usable: an area needs the claim held until the reply,
  and a client that drops a claim may reuse its buffer at once.
- **The sender's death** while another process holds the claim (a claim is
  transferable). `Revoked` from then on.

The exchange keeps per area a user address and a length, and the stage writes
the access byte on every send (zero for a plain record), so a slot reused by a
plain message never shows a stale area.

**The contract, and what breaking it costs.** `send` returns a claim, and a
`post` caller runs on while the request is out, so the bytes under an area may
be changed, unmapped or given away by the client's own threads. The contract
is DMA's: the client keeps an area's bytes mapped, with the access it lent,
and leaves a `Write` area alone, until the exchange ends. The kernel holds
nothing in place to enforce it. Every op translates the area afresh against
the client's rows at that moment (Section 7), so:

- bytes still mapped with the access are copied, whatever the client did to
  them meanwhile (a torn read of bytes the client is writing is the client's
  own race, and the server's copy is a private copy it reads once);
- bytes unmapped, or remapped without the access, answer `NoArea` and nothing
  is touched;
- bytes unmapped and mapped again at the same address are judged as the row
  they now are: if that row grants the access they are copied, since they are
  the client's memory at that moment, exactly as a parked wait's late door
  judges a remapped buffer (§2.2).

**The client is not ended.** Every other door ends the process whose memory it
refused (§2.2: a refusal at any door, early or late, is that process's fault).
An area op is not that process's call: the kernel is acting for the server,
and the client may be running happily on another core or parked in the very
`Call`. A POSIX `read` into a buffer another thread unmapped answers `EFAULT`,
which is what `NoArea` lets the server send. Question 4 asks the owner to
confirm the exception.

## 7. Concurrency

riscv32 runs two harts and the S3 two cores. The hazard is a copy reaching
memory that has been freed from the client and re-granted to a third process:
an information leak for a `ReadArea`, a corruption for a `WriteArea`.

**How the client's map is held for one copy: the kernel lock.** Every kernel
entry takes it and every exit gives it back (§9b). A grant row changes only
through the grant record's mutators, only in an op or a teardown, so only under
the lock. An area op translates the client's range and copies through the
translation inside one hold of the lock, and takes no preemption point
between (the copy is at most one stride, Section 3). So for the length of one
op the client's rows cannot change: a sibling thread's `unmap` on the other
core waits at the lock until the op is done, and the op either copied before
the unmap or meets the unmap's result. A process teardown is also under the
lock, and a body is reused only after a teardown.

**Nothing is held across ops.** The exchange keeps user addresses, never a
translation, and each op translates again, so a range unmapped between two ops
is refused at the second, and a range re-granted to a third process is never
reached through the client's rows: the client no longer has a row there.
`sender_alive` comes before the translation, because a dead client's body can
be reused by a new process, and a translation against that body's rows would
be one against the wrong process's memory.

**The other two candidates, and why not.**

- **A pin on the rows** (count the areas over a row and refuse or defer its
  unmap): a counter per row, a new refusal at `unmap` the client cannot
  always predict, and a launcher's revoke of a child's mapping blocked by
  the child's own requests. It buys nothing the fresh translation does not.
- **The map generation the spans carry** (keep a `HeldSpan` per area and
  reuse its translation while the generation stands): correct, since the
  generation moves at every mutator and never repeats for a body, but it
  saves one row walk (at most `MAX_GRANT_ROWS` rows, about 100 instructions)
  per op beside a 4 KiB copy of about 5,000, and costs 24 or 40 bytes per
  area in every exchange, three times the area's own size: 3 KiB on the S3.
  The generation is still used, as SO-260 uses it: the cross door compares
  each span's generation with its record's and stops the machine on a
  difference, which turns "no mutator runs between the check and the copy"
  from an audit into a check.

**What a copy costs in interrupt latency.** Interrupts are masked in the
kernel and taken from user mode only (§9b), so an area op is one masked
stretch on its core, and the other core, if it traps meanwhile, waits at the
lock for it. One 4 KiB op, by `copy_bytes`'s two loops (whole words when both
addresses are word-aligned, otherwise bytes) at about five instructions an
iteration:

| board | clock (key) | word-aligned, about | byte path, about |
|---|---|---|---|
| ESP32-S3 | 80 MHz (`pll80`, the profile's default) | 6,000 cycles, 75 µs | 21,000 cycles, 260 µs |
| ESP32-S3 | 240 MHz (`pll240`) | 25 µs | 90 µs |
| ESP32-S3-R8, area in PSRAM | 80 MHz | the above plus 128 line fills through the data cache | measured by the profile case |
| ESP32 | 80 MHz (`pll80`) / 240 MHz | 75 / 25 µs | 260 / 90 µs |
| riscv32, arm64 (QEMU) | host-bound | about 5,600 / 3,100 instructions | about 21,000 instructions |

The cycle figures assume the copy loop runs from IRAM, which it does wherever
the `core` hot group is linked (`kcore.mem.copy_bytes` is in it), and SRAM data
at a cycle a load. These are the same masked window the loader's `long_copy`
already takes between two points, so the area op adds no new worst case; it
makes that window more frequent. The byte path is four times the word path,
and is taken whenever the two buffers are not both word-aligned. An
improvement that helps every door is a head loop in `copy_bytes` that copies
bytes until both addresses are aligned when they agree modulo the word, which
covers the common case of two buffers at the same small offset; it is optional
and belongs to unit 2.

## 8. Forwarding

A forwarded obligation carries its areas with no work. Areas are kept on the
exchange, not on the handle or the message, and a forwarded `PipeRequest`
names the same exchange; the area ops check the exchange's original sender
(`sender_rec`, `sender_pid`), which a forward does not change. So in M6:

1. The client calls `namespaced` with `Open` and its path as `Read` area 0.
2. `namespaced` reads the path (one `ReadArea`: a path is at most `PATH_MAX`,
   4096, one op), finds the longest mount, and posts to the mounted server a
   message carrying the obligation and, in its body, the op and the number of
   bytes of the path to skip (the stripped prefix). It drops its own claim (a
   tell) and is done.
3. The mounted server reads the path from that offset of the client's area 0
   through the forwarded obligation, and answers the client directly.

The far server's view of the areas comes from a zero-length op (Section 5.1),
or from the forwarder's message; the kernel's checks make either safe, since a
wrong offset or length from the forwarder is `NoArea` and never a fault.

**No narrowing in v1.** A forwarder cannot shrink or drop an area before it
sends the obligation on, so the far server can read the whole path, the prefix
included. That gives it nothing it could not be told: whoever holds the
obligation already answers the client. The later form, if a protocol needs to
hide part of an area, is `PipeRequestOp.NarrowArea(area, offset, len)`: a
monotonic rewrite of the area's two words on the exchange, safe because the
obligation has one name. It is reserved and not designed further here.

## 9. Typed spans: with SO-260 and without

**If SO-260 lands first** (recommended; it is ready):

- The send check is `processes().at(b).grants.is_buffer(va, len, need)`, the
  buffer rule with no alignment, which SO-260 already has for a stack top.
- The exchange keeps `UserAddr` and a length per area (not a `HeldSpan`,
  Section 7):

  ```saw
  /// One area a request lends: where it lies in the sender, and how long.
  /// Its access is two bits of `Exchange.area_access`.
  public(package) struct ExchangeArea {
      public(package) user: UserAddr,
      public(package) len: UInt,
  }
  ```

  and `Exchange` gains `area_access: UInt8` declared directly after `state`,
  where the byte before `len` is padding today, and `areas: [ExchangeArea;
  PIPE_MSG_AREAS]`. Zero is no area, so the slab stays `.bss`.
- The op makes two spans, both at alignment 1, inside one op:

  ```saw
  // In the op, after the checks of Section 5.3 (a sketch):
  let mine = try processes().at(b).grants.checked(UserAddr(word: buf), len,
                                                  DEST, align: 1)
      catch { fault_process(p, error) }
  let theirs = try processes().at(sb).grants.checked(area.user.plus(offset),
                                                     len, SOURCE, align: 1)
      catch { return op_status(SosStatus.NoArea) }
  copy_across(&mine, generation_of(b), &theirs, generation_of(sb))
  ```

- One new door in `kcore.span`, beside `copy_out` and `copy_in`:

  ```saw
  /// Copy `from`'s bytes into `to`: the door between two processes' memory,
  /// or two places in one. `to` was checked for writing and `from` for
  /// reading, the two are one length, and each generation is held as at
  /// `copy_out`. Overlap is possible only within one process, whose own
  /// buffers they are.
  public(package) func copy_across(to: &KernelSpan, to_gen: UInt64,
                                   from: &KernelSpan, from_gen: UInt64) unsafe
  ```

  It is the doors' audit grown by one site, not a second rule: it reaches only
  bytes two checks passed.

**If SO-260 does not land first:** the send check is `translate_user(p, va,
len, need)` (which has no alignment question; `copy_in`'s and `copy_out`'s
alignment is their own), the exchange keeps a plain `UInt` address, and the
door is `kcore.process.copy_across(dst_p, dst_va, src_p, src_va, bytes)`, which
makes both translations and the copy itself, with the same order of checks.
Rebasing onto SO-260 later turns it into the span door above. Units 1 and 2
touch `dispatch.saw`, `refs.saw` and `process.saw`, which SO-260 rewrites
heavily, so building them before SO-260 lands buys a large rebase; recommend
scheduling them after it.

## 10. The flat tier, the Xtensa boards, and alignment

- **The flat tier** disclaims memory protection and keeps the syscall-path
  checks (§5b.1). Every check here is a syscall-path check against the grant
  record, which the flat tier keeps as every tier does, so the area checks
  hold on it unchanged and the area cases run on `riscv32-flat` (none asserts
  a hardware denial).
- **Alignment never applies.** An area is bytes, an area op's buffer is bytes,
  and the spans are made at alignment 1, so no `BadAlign` is ever an area
  answer. Nothing views an area as an `UnsafePointer<T>`: the only mover is
  `copy_bytes`, which uses word accesses only when both addresses are
  word-aligned and bytes otherwise, so no access is ever misaligned. (A
  `KernelSpan.view<T>` of an alignment-1 span, for any `T` wider than a
  byte, would stop the machine, which is the check that keeps it so.)
- **The Xtensa boards' access rules** are the ones the message body's copy
  already meets: the kernel reaches a row through its `pa`, the data-bus name
  on a board with two names, and a row that permits execute is never a buffer,
  so no area copy is a byte access in an instruction window or IRAM. DRAM and
  PSRAM take byte accesses.

## 11. Cost

### 11.1 A 4 KiB `read`, three ways

Instruction estimates for riscv32, read from the code paths, rounded. They are
for comparing the three ways; the profile case (11.3) measures them.

| piece | about |
|---|---|
| a trap with no switch: entry, the lock, dispatch, the handle, exit | 250 |
| one buffer-rule walk (`buffer_row` over up to 8 rows) | 80 |
| a warm round trip: fused `Call`, delivery-as-take, `ReplyWait`, two switches, small bodies | 3,000 |
| `copy_bytes` of 4 KiB, both word-aligned / otherwise | 5,120 / 20,500 |

| | area | M6's window | 128-byte bodies |
|---|---|---|---|
| requests | 1 | 1 | 35 (8 bytes of header, 120 of data) |
| client traps | 1 | 1 | 35 |
| server traps | 2 (`WriteArea`, `ReplyWait`) | 1 | 35 |
| switches | 2 | 2 | 70 |
| bytes copied | 4,096 by the kernel, once | 8,192 by userspace (file to window, window to buffer) | 8,192 by the kernel (into the slot, out to the record), plus requests |
| instructions, aligned | 3,000 + 120 (the longer send record, the area check) + 470 (`WriteArea`) + 5,120 ≈ 8,700 | 3,000 + 2 × 5,120 ≈ 13,200 with the same word loop | 35 × (3,000 + 2 × 120 B of copies) ≈ 115,000 |
| once per process and server | nothing | +4 client traps, +4 server traps, a grant row each side | nothing |
| in flight per server per client | as many as the ring | one (the window is the request's) | as many as the ring |

The window's two copies are userspace's; with a `memcpy` faster than the
kernel's loop they shrink, to perhaps 2 × 1,600, which brings the window to
about the area's cost. The area trades one 4 KiB copy for one trap, roughly
break-even at 1 KiB and ahead above it, and it drops the window's setup, its
grant rows, its one-request limit and its time-of-check gap (a client can
rewrite a window under a server that has checked it; an area copy is the
server's private copy).

### 11.2 What a board pays

**DRAM** (two in total): 16 bytes per exchange on 32-bit boards and 32 on
arm64, as Section 2's table gives per board: 1,024 bytes on the ESP32-S3, R8
and ESP32, 2,048 on riscv32, 4,096 on arm64. The kernel stack grows by the
longer send record on the send paths (+24 / +48 bytes) and by the two area
words in each delivery prefix (+8 / +16); unit 1's stack-peak cases re-measure
it.

**Text**, estimated: the send check, the resume's re-check, the op with its
checks and the cross door, about 1.2 KiB on riscv32 (compressed), 1.3 KiB on
Xtensa (in flash), 2 KiB on arm64. The runner's image-size report prints the
real numbers. The area op joins no hot group in v1: it stays in flash on the
S3, costing speed only, and the profile case says whether it should join
`pipes`.

### 11.3 The case that measures it

`area_profile`, on the shape of `ipc_profile` and `syscall_profile`: a client
and a server (`tests/area-profile-client`, `tests/area-profile-server`) make
37 4 KiB reads each way, by an area, through a window (a `Memory` mapped in
both, the server copying into it and the client out of it) and through
128-byte bodies, and one 64 KiB read by sixteen area ops; the client reads the
cycle counter around each and prints minimum, median and maximum per way.
With the `prof` key's stamps it adds `AreaBegin` and `AreaCopied` stamps to the
op (behind `hal.PROF_STAMPS`, folding away with the key off). It is
`board_only` on the S3 and ESP32 for cycles and runs under the emulator with
`icount` for instructions, as `syscall_profile` does; nothing in it is
asserted. `ipc_profile`, unchanged, shows what the plain path pays: the two
zero words in the delivery prefix.

## 12. The spec

### 12.1 Sections that change

- **§2.1**: the model's bulk-data bullet; a new paragraph block, "Areas",
  after "Messages carry handles"; the message record's layout (the area
  words); the op list (`ReadArea`, `WriteArea`); the delegation example (a
  forwarded obligation carries its areas).
- **§2.2**: the wait record's regions (the area words between the handle
  region and the sender, and the published prefix sizes); "What every copy
  door keeps true" (the cross door, and the one refusal that does not end the
  process whose memory it refused); the buffer rule (an area and an area op's
  buffer are byte buffers, the alignment rule's second exception).
- **§2.5**: the bulk-data rule beside "Sendable over pipes".
- **§3**: `PipeRequestRight.Area` in the obligation's rights.
- **§5.7**: the statuses (`NoArea`, 16); "Two copy funnels" becomes the doors
  and the cross door; "Pipe messages travel in records" (the longer send
  record for `Post` and `Call`; the count word of the area ops).
- **§9**: "What takes no point" names the area copy, bounded at one stride.
- **§11**: reserved, `NarrowArea`; areas on replies, not built.

### 12.2 Draft text for §2.1

The bulk bullet of "The model" becomes:

> - **Bounded by design, kept simple on purpose:** a fixed maximum body size
>   and a fixed maximum handle count per message, so the kernel stages messages
>   in fixed slots with zero dynamic kernel allocation. Data larger than a body
>   rides an **area** (below): a request lends its server up to
>   `PIPE_MSG_AREAS` ranges of the sender's memory, and the server copies
>   between them and its own, at most `PIPE_AREA_COPY_MAX` bytes an op. Data
>   that outlives one exchange, or that both sides keep touching (a ring, a
>   frame buffer), goes through shared memory (§2.5); the small message carries
>   the `Memory` handle.

The new block, after "Messages carry handles":

> **Areas: a request lends its server memory.** A `Post` or a `Call` may lend
> up to `PIPE_MSG_AREAS` areas, each an address and a length in the sender's
> memory with an access, `Read` (the server may read it) or `Write` (the server
> may write it), named from the server's side. The server copies between an
> area and its own memory through the obligation, at most
> `PIPE_AREA_COPY_MAX` bytes an op, so the kernel never splits a copy and a
> long area is many ops, all inside one request. Replies lend nothing.
>
> - **The send record.** `Post` and `Call` take either the send record or
>   `PipeSendAreasRecord`, which is the send record followed by the area
>   slots, and the length they are handed says which. `Reply` and `ReplyWait`
>   take only the send record. An area is checked at the send, before
>   anything is staged, by the buffer rule (§2.2) asked with no alignment: a
>   `Read` area lies whole in one non-device row of the sender that permits
>   read, a `Write` area in one that permits write, and no byte of either is
>   granted by a row that permits execute. A refusal is `BadBuffer`, an access
>   word outside the three values or an empty slot naming an address or a
>   length is `BadArg`, and each ends the sender, on this section's rule for
>   every part of a send record. An area of no bytes is legal at any address.
> - **What the server learns.** The record a request arrives in carries each
>   area's access (a byte of the packed meta) and its length (a word of the
>   area region, after the handle words). A reply carries zeros.
> - **The ops.** `PipeRequestOp.ReadArea` copies from an area into the
>   caller's memory and `PipeRequestOp.WriteArea` from the caller's memory
>   into an area, each gated by `PipeRequestRight.Area`, each taking the
>   offset in the area, the caller's buffer, and a count word holding the
>   length and the area's index (`pipe_area_count`). Each answers the area's
>   whole length, so an op of no bytes asks whether there is such an area for
>   that direction and how long it is. An index of `PIPE_MSG_AREAS` or more,
>   or a length above `PIPE_AREA_COPY_MAX`, is the `BadArg` fault, and the
>   caller's buffer is held to the buffer rule with no alignment (`BadBuffer`).
>   Then, in order: an exchange no longer awaiting its reply, or whose claim
>   was abandoned, answers `PeerClosed`; a sender that is dead answers
>   `Revoked`; an area that does not hold the copy (another access, or a range
>   past its length) answers `NoArea`; and so does a range the sender's rows
>   no longer grant for that access. A status, not a fault, because the
>   area's shape and fate are the sender's, so no sender can end a server by
>   what it lends.
> - **Areas live with the exchange.** They are usable while the exchange
>   awaits its reply with a live claim and a live sender, and end with no act
>   of their own at the reply, at the claim's abandonment, or at the sender's
>   death. A TELL therefore lends nothing a server can use. The sender keeps an
>   area's bytes mapped with the access it lent, and leaves a `Write` area
>   alone, until the exchange ends, as a buffer lent to a device is kept. The
>   kernel holds nothing in place: each op translates the area again against
>   the sender's rows as they are at that op, under the kernel lock, with no
>   preemption point before the copy is done (§9b), so it copies only memory
>   the sender holds at that moment and never memory an unmap has given to
>   another process. Bytes no longer granted answer the server `NoArea`, and
>   the sender is not ended: the op is the server's, and the sender may be
>   running or parked in the very call.
> - **A forwarded obligation carries its areas.** They are kept on the
>   exchange, which the obligation names wherever it goes, and the ops check
>   the exchange's own sender, so a server down a chain reads the client's
>   path or writes its buffer directly. A forwarder cannot narrow them.

The message-record paragraph ("Messages carry handles", second bullet list)
gains the area words: "the packed meta (one length byte, `PIPE_MSG_HANDLES`
kind bytes and `PIPE_MSG_AREAS` area access bytes), then, aligned to a word,
the `PIPE_MSG_HANDLES` handle words, then the `PIPE_MSG_AREAS` area lengths,
then, aligned to a doubleword, the sender's pid, then `PIPE_BODY_BYTES` of
body."

### 12.3 Draft text for §2.5

After "Sendable over pipes ... (the shared-memory primitive)":

> - **Which bulk path to take.** A pipe moves data larger than its body two
>   ways. A request's area (§2.1) is for data one exchange carries: the kernel
>   copies it once, straight between the two processes, in ops of at most
>   `PIPE_AREA_COPY_MAX` bytes, and nothing stays shared afterwards. A
>   `Memory` handle in a message is for memory both sides keep: a ring, a
>   frame buffer, anything that outlives the exchange or that both touch while
>   it runs. The kernel never splits a copy, so neither path makes one long
>   kernel copy.

## 13. Tests

Each check has a case that is red without it; each case is a kernel entry
with a root and children, under `tests/`, booting on riscv32 and arm64 in the
gate, the riscv32-flat smoke linking them all and booting `area_basics` and
`area_regrant`, the S3 smoke booting `area_basics`, `area_unaligned` and the
two-core case, the ESP32 smoke booting `area_basics`. None asserts a value
that depends on host time; every ordering below is a message, a death, an
Event or a word the other side writes.

| case | what it holds | red without |
|---|---|---|
| `area_basics` | a `Call` lending a `Read` and a `Write` area; the server sees both in the take record and in a delivery-as-take record, reads the first at two offsets, writes the second, replies; the client checks the bytes; zero-length ops answer each length; a reply record carries no areas | the whole path |
| `area_unaligned` | areas and server buffers at odd addresses and odd lengths, both directions | the byte path; an alignment check |
| `area_large` | a 64 KiB `Write` area filled by sixteen 4,096-byte ops | the per-op limit applied per area |
| `area_send_refused_*` | each send-side fault ends the sender, nothing staged: unmapped `Read` area, `Write` area over read-only data, `Write` area over code, `Read` area over code, a range that wraps, access word 3, an empty slot with an address, an areas record on `Reply` (`BadArg`); on arm64, a `Write` area over the writable view of an allocation mapped executable elsewhere (`exec_alias`) | each send check |
| `area_call_room` | a `Call` with areas that parks for room stages them at the resume; a second run where a sibling unmaps the area during the room park ends the caller with `BadBuffer` at the resume | the resume's re-check |
| `area_direction` | `ReadArea` on a `Write` area, `WriteArea` on a `Read` area, either on an `Absent` slot: `NoArea`, and the server lives | the access check |
| `area_range` | offset at the length with length 0 (ok), offset past the length, offset plus length past it, an offset near `UInt.max` that would wrap: `NoArea` | the range check, its wrap |
| `area_over_limit` | a length of `PIPE_AREA_COPY_MAX + 1`, and in a second child an index of 2: the server ends with `BadArg` | the count-word checks |
| `area_access_denied` | a server whose `PipeRequest` ceiling lacks `Area` ends with `AccessDenied` at its first area op | the right |
| `area_after_reply` | a raw-altitude server keeps the obligation's word, replies, then reads an area through it: `BadHandle` | the ledger |
| `area_after_abandon` | the client posts, then drops its claim; the server, attached to the obligation's abandoned level, wakes and reads: `PeerClosed`. Again with the client killed by root, the server told by root after the death | the claim-column check |
| `area_sender_dead` | the client gives its claim to root and exits; root tells the server after the death; the server's read answers `Revoked` | the sender check |
| `area_sender_reused` | as above, then root creates a process of the same package into the freed body (the only free one) and gives it the same `Memory`, mapped at the same address; the server's write answers `Revoked` and the new process's bytes are unchanged | the sender check, against a reused body |
| `area_regrant` | the client lends a `Write` area over its mapping of `Memory` M, then unmaps it and tells root; root, holding M, fills it with a pattern and tells the server; the server's write answers `NoArea`; root finds its pattern whole | the fresh translation |
| `core_area_unmap` | below | the map hold |
| `area_forward` | Section 8's three steps across three processes (`delegate-3p`'s shape): the middle reads area 0, forwards the obligation with a skip, drops its claim; the far process asks the length with a zero-length op, reads from the skip, writes area 1, replies; the client checks; the middle's kept word is `BadHandle` | forwarding |

`area_sender_reused` and `area_regrant` each have a mutant (`mutate`,
`expect_red`, `red_by`): the first drops the `sender_alive` test, the second
translates the area at the first op and reuses that translation at the later
ones.

**`core_area_unmap`: the unmap race, two cores.** A `core_*` case, so it boots
on riscv32 in the gate and joins `CORE_CASES_S3`. The tick is off and each
spinning thread is alone on its core.

- Root allocates a page `M`, keeps it mapped, and gives `M` to the client C,
  which maps it at `A`. A second page `F` is mapped in C and in the server S:
  the flag word.
- C's thread T1 (core 0) calls S with a `Write` area over `[A, 4096)` and
  parks. C's thread T2 is on core 0 too, and runs once T1 parks.
- S (core 1) takes the request and loops: `WriteArea` of one word at offset 0
  holding the op's sequence number `n`, recording the last `n` answered `Ok`
  and checking that no `Ok` follows a `NoArea`; after each op it reads `F`.
- T2 spins until `A[0]` is at least 3 (S has made three copies: the kernel
  wrote that word for S, so T2 waits on what the other core did, not on
  time), then unmaps `A`, then sets `F` to 1.
- The first op S begins after it reads `F` = 1 began after the unmap returned,
  by construction: it must answer `NoArea`. S then stops, tells root, and root
  checks `M[0]` equals S's last `Ok` sequence number: a write that landed
  after the unmap would carry a later number.
- Between three copies and the flag, S's ops and T2's unmap race freely across
  the two cores, under whatever interleaving the host gives; every one holds
  the assertions. With both threads on one core and the tick off the case
  cannot progress and times out, so it never passes without both cores.

Its mutant is the one `area_regrant` has (the translation reused from the
first op): S's op after the flag answers `Ok`, and the case is red every
time, since that op comes after the unmap by construction.

## 14. Units

Each unit is landable and testable alone, in this order. SO-260 lands first
(Section 9).

1. **abi and the send side.** `sosabi`: `PIPE_MSG_AREAS`, `PipeAreaAccess`,
   `PipeAreaRecord`, `PipeSendAreasRecord` and its bytes, the meta's access
   bytes, the area words in `PipeMsgRecord` and `WaitBuffer`, every assert
   restated. `kcore`: `send_args` and `check_areas`, the exchange's
   `area_access` and `areas`, `Post`, `Call` and the room-park resume storing
   them, the take and the delivery-as-take writing them, the reply paths
   writing zeros; `sos`: `PipeMsg.areas` decoded. Cases: `area_basics`' meta
   half (renamed `area_meta`), `area_send_refused_*`, `area_call_room`; the
   stack-peak and `ipc_profile` cases re-run. Spec: §2.1's records and send
   checks, §2.2's record, §5.7's records.
2. **The receive ops and lifetime.** `PipeRequestOp.ReadArea` and `WriteArea`,
   `PipeRequestRight.Area`, `SosStatus.NoArea`, `PIPE_AREA_COPY_MAX` and its
   assert against `PREEMPT_STRIDE`, `pipe_area_count`, the cross door, the
   dispatch arm in Section 5.3's order, the floor's two exports; optionally
   `copy_bytes`'s head loop. Cases: `area_basics`, `area_unaligned`,
   `area_large`, `area_direction`, `area_range`, `area_over_limit`,
   `area_access_denied`, `area_after_reply`, `area_after_abandon`,
   `area_sender_dead`, `area_sender_reused` and its mutant, `area_regrant` and
   its mutant, `core_area_unmap` and its mutant. Spec: §2.1's ops and
   lifetime, §2.2's doors, §5.7's statuses and funnels, §9.
3. **Forwarding.** `area_forward`; the far server's zero-length query. No
   kernel code is expected (the areas are the exchange's); any the case finds
   needed is this unit's. Spec: §2.1's delegation paragraphs.
4. **The `sos` API and docs.** `PipeAreas`, `lend_read`, `lend_write`,
   `send_areas`, `post_areas`, `send_reading`, `send_writing`,
   `PipeRequest.read_area` and `write_area`, `PipeAreaInfo`; the unit-1 and
   unit-2 test packages moved from raw calls to the typed tier where they are
   not testing the raw altitude; §2.5's bulk rule, §2.1's spelling note, §11.
5. **The profile case.** `area_profile` (Section 11.3), its two packages, the
   `AreaBegin`/`AreaCopied` stamps.

## 15. What M6 changes

Against the M6 design as it stands, for its next revision:

- **Section 3.4, the I/O window, is replaced** by areas: `read` lends its
  buffer as a `Write` area and the server writes it; `write` lends a `Read`
  area; `pread`/`pwrite` add the offset in the body; `getdents64` a `Write`
  area; `readv`/`writev` two areas a request. Gone with it: the per-process,
  per-server window, `Attach`, `NoWindow` and its retry, keying by the stamped
  pid, the server's Process handle for unmapping, the one request in flight
  per server, and the pktring read-once rules for data (an area copy is the
  server's private copy). A short read or write may stay inline in the body,
  which saves the server one trap.
- **K4 is dropped, and question 8 with it.** A path rides as a `Read` area of
  up to `PATH_MAX` bytes, two for `rename` and `link`; `ENAMETOOLONG` only past
  `PATH_MAX`. Forwarding (Section 3.3) carries the obligation and the number
  of path bytes to skip; the "path page" later form is not needed. The body
  stays 128 bytes on every board.
- **Section 3.3, nsproto's tables**: `Read`, `Write`, `Readdir` take an area
  instead of a window range; `Attach` goes; `Stat` and `Fstat` keep their
  inline record (it fits a body) or lend a `Write` area; every path op lends
  its path as area 0.
- **Section 3.5, `piped`**: a write is one `ReadArea` per 4 KiB into the
  pipe's buffer and a read one `WriteArea` per 4 KiB out of it: two copies of
  the data instead of four. A write of at most `PIPE_BUF` is one op, so its
  atomicity is one copy.
- **Section 3.6, `SpawnBegin`**: argv, envp and the cwd as one `Read` area.
- **Section 3.10's table**: `read` of 4 KiB is client 1, server 2, one kernel
  copy; the "first window op" row goes; `write` likewise; a pipe's 4 KiB is
  2 copies.
- **Sections 4.2 and 4.3, rows**: no window rows; a process's row count is its
  image, stacks and chunks, and a server's is its own.
- **Section 5**: "No new kernel call is needed" becomes "one kernel addition,
  message areas (SO-265's units)". The M6 units whose cases move paths or
  data through the kernel (U6 to U10, U12, U13 and U15) depend on SO-265's
  unit 2, and `namespaced` (U6) on unit 3 as well; U4's hosted `nscore` models
  areas in its fake transport and needs no kernel.
- **Section 7's units**: U1 loses K4; U4 (`nscore`) loses windows and gains
  the skip offset in forwarding; U15 (the backend's files) uses areas.
- **Section 8**: question 8 is removed.

## 16. Questions for the owner

1. **The shape: two areas in total, each with a direction.** Every M6 call
   fits (Section 2's table), at 16 bytes an exchange on 32-bit boards (1 KiB
   on the S3); two read plus two write covers nothing more for twice that.
   *Recommend two in total.*
2. **The limit on each copy op, at the preemption stride (4096), not on each
   area.** A 64 KiB read stays one request: 18 traps and 2 switches against
   48 and 32, one offset update in the server, and no `Memory` handle for
   spawn blocks or directory listings over 4 KiB. *Recommend per op.*
3. **The client's choices answer statuses.** An area op on the wrong
   direction, past the area's end, or over memory the client no longer
   holds answers `NoArea`; an index or length the server wrote past the
   published limits stays a fault. This reads the faults ruling as "the
   area's shape is the client's, not the caller's", so no client can end a
   server by what it lends, and a forwarded obligation's holder, which never
   saw the meta, is safe. *Recommend statuses.*
4. **The client is not ended when its lent memory is gone.** Every other copy
   door ends the process whose memory it refused; here the op is the server's,
   the client may be running or parked in the very call, and POSIX answers
   `EFAULT`. The server gets `NoArea` and answers the client. *Recommend not
   ending the client*, with the exception written into §2.2's door rule.
