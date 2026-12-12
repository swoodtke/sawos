# Message areas: memory a request lends its server

Design for the owner's review, revision 4. Nothing here is built and nothing
in the tree was changed. Section 16 records the owner's rulings on the five
questions. The design builds on SO-260's typed spans (`UserAddr`,
`KernelSpan`, `HeldSpan`, `GrantRecord.checked`, `map_gen`, `slice`,
`copy_out`, `copy_in`), which land first (Section 9).

## 0. Summary

A client attaches up to `PIPE_MSG_AREAS` (2) ranges of its own memory to a
pipe request, each lent for reading or for writing and each at most
`PIPE_AREA_LEN_MAX` (4096) bytes long. The server, holding the request's
obligation, has the kernel copy between such a range and its own memory. The
copy is one kernel copy, from one process's memory to the other's, under the
kernel lock, through a translation made afresh against the client's rows at
every op.

- **Names.** An attached range is an **area**. The send side lends areas in a
  longer send record that `Post` and `Call` accept beside the plain one
  (`PipeSendAreasRecord`); `sos` builds it with `PipeAreas.lend_read` and
  `lend_write`. The receive side is two ops on the obligation,
  `PipeRequestOp.ReadArea` and `PipeRequestOp.WriteArea`, gated by a new bit,
  `PipeRequestRight.Area`, and wrapped as `PipeRequest.read_area` and
  `write_area`. One new status, `SosStatus.NoArea`.
- **Shape: two areas in total, either kind, any mix** (`PIPE_MSG_AREAS` = 2).
  Every M6 call fits. The count is one constant: raising it costs a send
  record slot, 8 or 16 bytes an exchange and a word in each delivered message,
  and touches nothing else (Section 2.1).
- **Limit: 4 KiB an area.** An area longer than `PIPE_AREA_LEN_MAX` is refused
  at the send. A copy op lies inside one area, so it is bounded by the same
  number, which `kcore` holds to `PREEMPT_STRIDE`: no op is a longer masked
  stretch than the kernel already takes. A 64 KiB `read` is eight requests of
  two 4 KiB areas each (Section 3).
- **Bad client memory is the client's error, and ends the client.** At the
  send, an area its rows do not grant for its access, or one too long, ends
  the sender there, as any bad buffer does, and nothing is delivered. At a
  copy op, an area the client's rows no longer grant (a sibling unmapped it,
  or a launcher did) ends the client with `BadBuffer`, by the doom a delivery
  already owes a process whose parked buffer is gone, and the server's op
  answers `NoArea`, as does every later op on any of that client's requests
  until its end is made. A root that breaks its lent memory stops the
  machine, as root's bad buffer at a syscall does. The server's own bad
  arguments (an index or a range the area does not hold, its own buffer) end
  the server. A client that died, was killed or dropped its claim is no one's
  error: the op answers `Revoked` or `PeerClosed`, and nothing ends.
- **Lifetime.** Areas live with the exchange: from the stage until the reply
  is written or the claim is abandoned, and only while the sender can still
  end the lend by letting go of its claim. A claim given or carried away ends
  the lend at the transfer, and a claim held through a Waiter keeps it only
  while that Waiter is the sender's own and the sender can still remove the
  attachment, which every op asks; later ops answer `NoArea`. The client
  promises the bytes stay mapped with the access it lent until then, as with
  DMA.
- **Concurrency.** Rows change only under the kernel lock, which an op holds
  from entry to exit, and the area copy takes no preemption point. So within
  one op the client's map cannot change, and across ops nothing is kept: every
  op translates again, and a range that was unmapped and given to a third
  process is never reached. The kernel copies through its own linear map,
  never through the client's translations, so a TLB on either core plays no
  part in what it reaches (Section 7).
- **Overlap is defined.** When the two ranges name the same bytes, the copy is
  a memmove.
- **Forwarding** is free. Areas belong to the exchange, and a forwarded
  obligation names the same exchange, so a server down the chain reads the
  client's path or writes its buffer directly. A forwarded obligation keeps
  the rights it was minted with, `Area` included: `Area`, like `Sender`, is
  bounded only by the ceiling of the process that took the request.
- **Cost.** A 4 KiB `read` with an area is about 8,700 instructions on
  riscv32, against about 13,000 through M6's old window and about 115,000
  through 128-byte bodies. The kernel pays 16 bytes of DRAM per exchange on
  32-bit boards and 32 on arm64: 1 KiB on the ESP32-S3.
- **M6** drops its I/O window and K4, and moves paths and data by areas; what
  it must change for these rulings is in Section 15.
- **Six units**, each landable alone (Section 14).

## 1. The model

```text
  client C                         server S
  --------                         --------
  call(body, areas:                wait -> message, obligation R, area meta
       [buf+0 W 4K, buf+4K W 4K])  write_area(R, 0, off 0, src,        4096)
        |  parked                  write_area(R, 1, off 0, src + 4096, 4096)
        |                                     (each: one kernel copy,
        |                                      S's memory -> C's buf)
        v                          reply_wait(R, body: count)
  reply arrives, 8 KiB of buf filled
```

- A **request** may lend up to `PIPE_MSG_AREAS` areas: an address and a length
  of at most `PIPE_AREA_LEN_MAX` bytes in the sender's memory, each with an
  access, `Read` (the server may read it: a path, `write`'s data) or `Write`
  (the server may write it: `read`'s buffer). The access is named from the
  server's side, because the server's ops are what it gates.
- The **server** learns each area's access and length in the record the
  message arrives in. Through the obligation it copies between an area, at an
  offset it chooses, and a buffer of its own; the range must lie inside the
  area. Each op answers the area's length for the op's direction as its
  value, so an op of no bytes is the question "how long is area `i` for this
  direction", which never faults on what was lent.
- **Replies lend nothing.** A reply record is the plain send record; the area
  ops live on the obligation, and a claim has no counterpart.
- The kernel stages **no area bytes**. It keeps each area's address, length
  and access in the exchange and copies straight from one process's memory to
  the other's.

## 2. The shape: two in total, either kind (ruled)

The owner ruled two areas in total, of either kind, in any mix: two `Read`,
two `Write`, or one of each. Every M6 call fits:

| call | areas | fits 2 in total |
|---|---|---|
| `read`, `pread`, `getdents64` | 1 W, or 2 W for more than 4 KiB (two adjacent halves of the buffer) | yes |
| `write`, `pwrite` | 1 R, or 2 R for more than 4 KiB | yes |
| `readv` (musl's `__stdio_read`: the caller's buffer, then the `FILE` buffer) | 2 W | yes |
| `writev` (musl's `__stdio_write`: the `FILE` buffer, then the caller's) | 2 R | yes |
| `openat`, `mkdirat`, `unlinkat`, `faccessat`, `fchmodat`, `utimensat` | 1 R (the path) | yes |
| `newfstatat`, `statfs` | 1 R + 1 W (the path, the record) | yes |
| `readlinkat` | 1 R + 1 W (M6 answers `EINVAL`) | yes |
| `renameat`, `renameat2`, `linkat` | 2 R (two paths) | yes |
| `posix_spawn` (`SpawnBegin`) | up to 2 R of the spawn block, the rest in continuation requests (Section 15) | yes |
| `fstat`, `lseek`, `ioctl`, `ppoll`, `fcntl` | none (inline) | yes |

The sizes, at two (32-bit / 64-bit):

| | |
|---|---|
| exchange slot | +16 B / +32 B |
| send record (`PipeSendAreasRecord`) | 48 / 96 B (plain is 24 / 48) |
| message record prefix | 40 / 64 B (today 32 / 48) |
| wait record prefix | 56 / 96 B (today 48 / 80) |

Per board, at the exchanges each board holds (`MAX_PIPES` × `PIPE_INFLIGHT`,
`PIPE_INFLIGHT` being 16; a board's `[limits.default] pipes` raises it): 1,024
bytes on the ESP32-S3, R8 and ESP32 (64 exchanges, all `.bss`), 2,048 on
riscv32 and riscv32-flat (128; the first 64 in `.bss` and the rest in the
image's slab area), 4,096 on arm64 (128). The S3's stamped profile has about
5 KB of DRAM left, of which this takes a fifth.

### 2.1 What raising `PIPE_MSG_AREAS` costs

`PIPE_MSG_AREAS` is one published constant in `sosabi`, and every structure
and loop that holds or walks areas is sized by it. Raising it from `n` to
`n + 1` costs, per added area:

- **The send record**: one `PipeAreaRecord` slot, 12 / 24 bytes, and as much
  on the kernel stack on the send paths and at the room park's resume, where
  the record is copied in.
- **The exchange**: one `ExchangeArea`, 8 / 16 bytes, times every exchange the
  board holds: 512 bytes on the ESP32 boards, 1 KiB on riscv32, 2 KiB on
  arm64.
- **Every delivered record** (the `Take` record, a `Message` wait record): one
  access byte in the packed meta and one length word in the area region. The
  meta's bytes are free while `1 + PIPE_MSG_HANDLES + PIPE_MSG_AREAS` fits
  the first word on 64-bit and the first two words on 32-bit, which holds up
  to three areas; past that the handle words move up a word. On 32-bit an odd
  count of area words takes a pad word before the sender's doubleword-aligned
  pid. The record and wait-record asserts are written as formulas of the
  constant (Section 4.1), so they restate themselves.
- **The index bits**: none, up to sixteen areas. `PIPE_AREA_INDEX_BITS` is 4,
  so the count word's index holds up to 16 areas, and the length keeps 28 bits
  of a 32-bit word, far above `PIPE_AREA_LEN_MAX`. A static_assert ties the
  two, so a count past 16 stops the build until the index bits are raised.

Nothing else names the count. The stage, the take, the delivery, the
withdrawal at a claim's transfer, the op's decode, `PipeAreas` and
`PipeMsg.areas` in `sos`, and the cases' index tests (an index of
`PIPE_MSG_AREAS` is the refused one) are all written over it. M6's backend
splits a `readv` or `writev` into requests of `PIPE_MSG_AREAS` vectors each.

## 3. The limit: 4 KiB an area (ruled)

**The rule.** An area is at most `PIPE_AREA_LEN_MAX` bytes, published in
`sosabi` beside `PIPE_BODY_BYTES` at 4096. A longer area is the sender's
`BadArg` at the send (Section 4.3). A copy op names a range inside one area,
so it moves at most `PIPE_AREA_LEN_MAX` bytes too, and the op's own length is
checked against the same number from the server's own count word (Section
5.3), before any area is looked at. The kernel never splits a copy, and
nothing bigger than an area is ever one kernel copy.

**A 64 KiB `read`** (riscv32 instruction estimates, buffers word-aligned; the
pieces are Section 11's). The backend lends both areas a request, two adjacent
4 KiB halves of the caller's buffer:

| | two 4 KiB areas a request | one 4 KiB area a request |
|---|---|---|
| requests | 8 | 16 |
| client traps | 8 `Call` | 16 `Call` |
| server traps | 8 × (2 `WriteArea` + `ReplyWait`) | 16 × (`WriteArea` + `ReplyWait`) |
| traps in all | 32 | 48 |
| switches | 16 | 32 |
| kernel bytes copied | 64 KiB, once | 64 KiB, once |
| instructions, about | 8 × (3,120 + 2 × 5,590) ≈ 114,000 | 16 × 8,700 ≈ 139,000 |
| POSIX semantics | the backend loops; one offset update in the server per request | the same, twice as often |

On the boards a switch weighs more than its instructions: an IPC round trip on
the S3 costs cache refills of flash-resident code (S3 ABI §14j), so the
two-area shape is the one the backend uses for anything past 4 KiB. A read of
a regular file loops until the count is met or a request answers short; a
read of a pipe or a terminal stops after the first request that answers
anything, as POSIX's short count allows. Anything that must be one kernel
transfer and is larger than two areas (a frame buffer, a ring) is a `Memory`
handle, as before.

**Why the limit is the stride.** `kcore` asserts `PIPE_AREA_LEN_MAX <=
PREEMPT_STRIDE`. An area op takes no preemption point, so its copy is one
masked stretch of at most one area, which is at most a stride of byte moves:
the bound `kcore.preempt` states for a masked stretch (Section 7 holds the
byte path and the slower memories to it). If the stride is ever re-measured
lower, the assert stops the build and the published number is decided again,
rather than the area op quietly growing a longer masked window.

**Raising the limit past the stride.** A longer area needs an op that copies
in stride pieces and is restartable: between pieces the kernel records the
op's progress in the caller's thread record, leaves the caller's PC on its
trap, and reschedules if anything above it is ready, re-checking both spans
when the trap is taken again. The masked stretch stays one piece whatever the
area's length. SO-268 holds the note; it is not part of this design.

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
/// and of the area words in every delivered message. Raising it costs what
/// the design's Section 2.1 lists and touches nothing else.
public static PIPE_MSG_AREAS: Int = 2

/// The most bytes one area may span, and so the most one
/// `PipeRequestOp.ReadArea` or `WriteArea` moves.
public static PIPE_AREA_LEN_MAX: Int = 4096

/// The low bits of an area op's count word that name the area; the length
/// is the rest of the word (`pipe_area_count`).
public static PIPE_AREA_INDEX_BITS: Int = 4

static_assert(PIPE_MSG_AREAS <= (1 << PIPE_AREA_INDEX_BITS),
              "every area index must fit the count word's index bits")
static_assert((PIPE_AREA_LEN_MAX as UInt)
              <= (UInt.max >> PIPE_AREA_INDEX_BITS),
              "the longest copy must fit the count word above its index bits")

/// An area op's count word: `len` above the index bits, `area` in them. The
/// kernel decodes it by a mask and a shift, so a bit set above the length's
/// range lands in the length and is refused by the length's own check.
public func pipe_area_count(area: Int, len: UInt) -> UInt {
    (len << PIPE_AREA_INDEX_BITS) | (area as UInt)
}

/// What the server of a request may do with one of its areas. Named from the
/// server's side, because the server's ops are what it gates: `Read` is data
/// going out of the sender (a path, `write`'s bytes), `Write` data coming in
/// (`read`'s buffer).
public enum PipeAreaAccess: UInt8 {
    case Absent = 0,
    case Read = 1,
    case Write = 2,
}

/// The packed meta gains one access byte per area, after the kind bytes, in
/// the padding before the word-aligned handle words.
public struct PipeMsgMeta {
    public len: UInt8,
    public kinds: [UInt8; PIPE_MSG_HANDLES],
    public areas: [UInt8; PIPE_MSG_AREAS],
}
```

```saw
// sosabi, records.saw

/// One area a request lends: where it is in the sender, how long (at most
/// `PIPE_AREA_LEN_MAX`), and what the server may do with it. A slot with
/// access 0 is empty, and its address and length must be 0 too.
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
/// area's length. An absent slot, every slot of a message that lends nothing,
/// and every slot of a reply read 0.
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

At two areas the record sizes move (32-bit / 64-bit): `PipeMsgRecord` 160 /
176 to 168 / 192, `PipeTakeRecord` 168 / 184 to 176 / 200, the wait record
176 / 208 to 184 / 224. The existing asserts, which pin the body's offset at a
number, are restated as one formula of the two constants, with `w` the word
and `align` rounding up:

```text
body offset = align(align(1 + PIPE_MSG_HANDLES + PIPE_MSG_AREAS, w)
                    + (PIPE_MSG_HANDLES + PIPE_MSG_AREAS) * w, 8) + 8
```

(40 on 32-bit and 64 on 64-bit at two areas), and the same for `WaitHead` and
`PipeMsgHead` one region later. The sender's pid stays doubleword-aligned by
the formula's `align(…, 8)`, which on 32-bit is a pad word when the count of
area words is odd. No assert names the number 2.

**The cost on a plain message** is the delivery prefix's area words, written
as zeros: a few stores on every take, resolve and message delivery. On the
send, a plain record is copied in as today, and the stage writes the
exchange's lend word and each slot's access and length (Section 6).

### 4.2 The builder in `sos`

The owner's sketch is `sos_message_add_memory(msg, addr, size)`. The C-shaped
floor needs nothing new on the send side: `sos_pipe_inlet_post` and
`sos_pipe_inlet_call` already take a record and its length, and a C or musl
caller hands them a `PipeSendAreasRecord`.

The typed tier gets a value that holds the area slots and the two `unsafe`
lends, where the promise is made:

```saw
/// The memory a request lends its server: up to `PIPE_MSG_AREAS` slots, each
/// at most `PIPE_AREA_LEN_MAX` bytes.
public struct PipeAreas {
    public(package) slots: [PipeAreaRecord; PIPE_MSG_AREAS],
}

extension PipeAreas {
    public static func none() -> PipeAreas { ... }

    /// Lend `len` bytes at `addr` for the server to read, in slot `at`.
    ///
    /// `unsafe`: the bytes must stay mapped and readable until the exchange
    /// ends, which is when the reply is written or the claim is dropped or
    /// given away. The kernel holds nothing in place: a copy that finds the
    /// bytes gone ends this process with `BadBuffer`, as a buffer gone at any
    /// late door does.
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

The lends take a slot index and a length the kernel will check; a length past
`PIPE_AREA_LEN_MAX` is the sender's `BadArg` at the send, as every bad field
of a send record is, and `lend_*` asks nothing itself.

Saw has no lifetimes, so the promise cannot be checked where a `PipeAreas`
outlives the call that sent it, which is why the lend is `unsafe`. The one
shape where the call itself is the lifetime is the fused `send`: it returns
only once the exchange has ended (a wakeable call made while the thread runs
tasks resumes its wait and does not return early, §10.1). So `sos` also
offers safe forms that take slices at the call, with the slice borrowed for
exactly the exchange:

```saw
extension PipeInlet {
    public func send_reading(&self, body: &[UInt8; PIPE_BODY_BYTES], len: UInt,
                             from: &[UInt8]) -> Result<PipeMsg, SosStatus>
    public func send_writing(&self, body: &[UInt8; PIPE_BODY_BYTES], len: UInt,
                             into: &var [UInt8]) -> Result<PipeMsg, SosStatus>
}
```

A slice longer than `PIPE_AREA_LEN_MAX` is lent as consecutive areas while
they fit `PIPE_MSG_AREAS`; a slice longer than all of them together answers
`Err(SosStatus.NoResource)` before anything is sent, because the caller asked
a single request to carry more than one can. The M6 backend sits under musl
and is handed raw pointers anyway, so it uses `PipeAreas` with the promise
musl's caller already made, and loops itself.

### 4.3 What the kernel checks at the send

`send_args` copies in whichever record the length names; any other length is
the `BadArg` fault it is today. For the longer record, a new `check_areas`
runs beside `check_send`, before anything is staged, and every refusal ends
the sender there, on the rule every other part of a send record follows
(§5.7: validation happens before anything is unbound). No request is
delivered. `Post` and `Call` share `send_args`, so each refusal is the same on
both:

| question, in order | answer |
|---|---|
| `access` is 0, 1 or 2 | else `BadArg` |
| an empty slot (`access` 0) has address and length 0 | else `BadArg` |
| `len` is at most `PIPE_AREA_LEN_MAX` | else `BadArg` |
| a slot of length 0 | accepted; its address is not looked at (a buffer of no bytes, §2.2) |
| a `Read` area lies whole in one non-device row that permits read | else `BadBuffer` |
| a `Write` area lies whole in one non-device row that permits write | else `BadBuffer` |
| no byte of the area is granted by a row that permits execute (either access) | else `BadBuffer` |
| no alignment | an area is bytes; `BadAlign` is never its answer |

The length is asked before the rows, as a send record's body length is asked
before its body (§5.7), so a long area at an unmapped address is `BadArg`.

The last four rows are the buffer rule (§2.2) asked with no alignment:
`processes().at(b).grants.is_buffer(va, len, need)`, with `need` `SOURCE` for
a `Read` area and `DEST` for a `Write` area. They cover overflow: a range
whose end wraps lies in no row, since a row holds `bytes <= top - va`. They
cover a range that runs out of one row into the next, adjacent or not, since
the whole range must lie in one row, and a device row, which is never a
candidate. They cover W^X by the walk every door takes: a row that permits
execute and grants any byte of the range refuses it, whichever row the range
lies in and whatever address the executable view is at (`buffer_row` skips the
walk when the record's executable summary, `exec_alias`, says no such pair of
rows exists, with the same answer). So a client cannot lend its code to be
read, which on the ESP32-S3 would be a kernel byte load in the instruction
window, nor lend a writable view of executable bytes to be written.

The checked areas go into the exchange at the stage (Section 6) as plain
numbers: the user address, the length and the access. Nothing is translated
for keeping.

**A `Call` that parks for room** keeps its record as a held span
(`ThreadSlot.call_args`), made at the record's own length, and the resume reads
it again (`resume_call_room`). Two things change there:

- **The resume's local is the larger record.** Today the resume declares a
  `PipeSendRecord` and copies the held span's length into it, which is safe
  only because `send_args` accepts the plain length alone. With the longer
  record that copy would write 48 / 96 bytes into a 24 / 48-byte local, a
  kernel stack overwrite whose bytes the client chose. The resume therefore
  copies into a local `PipeSendAreasRecord` (the plain record is its `msg`
  prefix, so one local serves both lengths), and holds the span's length to
  the two record lengths first:

  ```saw
  static_assert(sizeof<PipeSendAreasRecord>() >= sizeof<PipeSendRecord>(),
                "the resume's local holds either send record")
  // In resume_call_room, once `held.current` has answered `record`:
  let len = record.length()
  if len != (pipe_send_record_bytes() as UInt)
     && len != (pipe_send_areas_record_bytes() as UInt) {
      fatal_kernel("a parked call's record length is not a send record's", len)
  }
  ```

  The call checked the length, so the assert never fires in a correct
  kernel; it is there because a wrong length here is a stack write.
- **The areas are asked again.** The record may have been rewritten by a
  sibling, or an area unmapped, during the room park, so the resume asks the
  area questions again, in the call's order (record, length, body, areas,
  then the connection). A failure is owed to the process at its next switch
  point (`doom_process`: `BadArg` for an access word rewritten to 3 or a
  length rewritten past `PIPE_AREA_LEN_MAX`, `BadBuffer` for an area gone),
  as a body that is gone at the resume is today. Nothing is staged and
  nothing about the areas is kept.

## 5. The receive side

### 5.1 What the server learns

Every record a request arrives in (the `Take` record, and a wait record of tag
`Message`) carries, for each area slot, its access byte in the packed meta and
its length in the area region. An absent slot reads access 0 and length 0, and
so does every slot of a reply: the stage writes every slot on every send
(Section 6), so a ring slot that last held a message with areas never shows
its lengths to the next message. In `sos`, `PipeMsg` gains:

```saw
public struct PipeAreaInfo {
    public access: PipeAreaAccess,
    public len: UInt,
}
// PipeMsg.areas: [PipeAreaInfo; PIPE_MSG_AREAS]
```

A server that receives an obligation as a carried handle (forwarding, Section
8) did not receive its meta. It asks with an op of no bytes, which never
faults on what was lent (Section 5.3): the value is the slot's length if the
slot holds an area of the op's direction, and 0 otherwise.

### 5.2 The two ops

| op | on | right | arg0 | arg1 | arg2 | value |
|---|---|---|---|---|---|---|
| `PipeRequestOp.ReadArea` (3) | the obligation | `PipeRequestRight.Area` | offset in the area | the caller's destination | count word | the area's length for `Read` |
| `PipeRequestOp.WriteArea` (4) | the obligation | `PipeRequestRight.Area` | offset in the area | the caller's source | count word | the area's length for `Write` |

An op takes three argument registers (§5.7) and this one has four things to
say, so the area index rides the count word's low `PIPE_AREA_INDEX_BITS` bits
and the length the rest, written by `sosabi`'s `pipe_area_count(area, len)`
(Section 4.1), the way a handle word packs a generation and an index. The
kernel decodes it with a mask and a shift:

```saw
let area = (count & ((1 << PIPE_AREA_INDEX_BITS) - 1)) as Int
let len = count >> PIPE_AREA_INDEX_BITS
if area >= PIPE_MSG_AREAS || len > (PIPE_AREA_LEN_MAX as UInt) {
    fault_process(p, FaultReason.BadArg)
}
```

so a stray bit high in the word lands in the length and is the length's
`BadArg`, and an index of `PIPE_MSG_AREAS` or more, which the index bits can
spell, is the index's. The other choice, an argument record through the
copy-in door, costs a translation and a copy per op for no gain.

`PipeRequestRight.Area` (`1 << 11`) joins `pipe_request_rights()`. An
obligation minted at a take or a delivery is capped by the taker's
`PipeRequest` ceiling (§2.7), so a launcher that narrows a server's ceiling
keeps it out of the memory of the clients whose requests it takes, as
`Sender` keeps it from naming them. An obligation the server receives in a
message is not capped again (Section 8).

The floor exports `sos_pipe_request_read_area(handle, area, offset, dst, len,
value_out)` and `sos_pipe_request_write_area(...)`, which pack the count word;
`PipeRequest.read_area(area: Int, offset: UInt, into: &var [UInt8])` and
`write_area(area: Int, offset: UInt, from: &[UInt8])` are the typed forms,
each `Result<UInt, SosStatus>`, 1:1 with the op.

### 5.3 The checks, in the order they are decided

**The rule.** The server's own bad arguments end the server: the index, the
length, its own buffer, and a range the area it names does not hold. The meta
the server was handed (or can ask for with an op of no bytes) tells it every
area's access and length, so an op that names bytes no area of that direction
holds is the server's mistake, whoever made the obligation reach it. The
client's bad memory ends the client: a lent range its rows no longer grant.
A client that has gone or let go is no one's error: the op answers a status
and nothing ends.

1. **Dispatch** (§3's order): a word that names nothing is `BadHandle`, a
   handle without `PipeRequestRight.Area` is `AccessDenied`. Faults of the
   server.
2. **The count word**, decoded by mask and shift (Section 5.2): an index of
   `PIPE_MSG_AREAS` or more, or a length above `PIPE_AREA_LEN_MAX`, is
   `BadArg`. Fault of the server.
3. **The server's own buffer**, when the length is not zero: the buffer rule
   for the server's direction (`DEST` for `ReadArea`, `SOURCE` for
   `WriteArea`), with no alignment. `BadBuffer`. Fault of the server. It is
   asked before the exchange, as `Take` asks about its record before the
   ring, so a bad buffer is the server's fault whatever the exchange's state,
   an abandoned exchange included.
4. **The exchange.** An exchange in any state but `Taken` is the kernel's own
   error, `fatal_kernel`: an obligation is minted as the exchange becomes
   `Taken`, the op that leaves `Taken` (`Reply`, `ReplyWait`) consumes the
   obligation's one name, and `Mint` is absent from `pipe_request_rights()`,
   so no live obligation names an exchange in another state. A word kept
   after the reply is `BadHandle` at step 1 and never reaches here.
5. **The range, against what was lent.** Let `L` be the slot's length if the
   slot's access is the op's (`Read` for `ReadArea`, `Write` for
   `WriteArea`), and 0 otherwise. The op asks `offset <= L` and `len <= L -
   offset` (written so it cannot wrap); either failing is `BadArg`. Fault of
   the server. This one test covers an index that was never lent, an index
   lent for the other direction, an offset past the area and a range running
   past it, each of which the meta tells the server. An op of no bytes at
   offset 0 always passes, so it is the query Section 5.1 promises. The test
   reads the exchange's slot as the stage wrote it, which nothing changes
   until the exchange is settled, so the answer is the same before and after
   the client lets go.
6. **The claim**: the claim column at zero, the client having abandoned the
   request (it dropped its claim, or it died and its teardown dropped it),
   answers `PeerClosed`. Nothing faults.
7. **The sender**: not alive (`sender_alive`: the record at the kept index is
   live and holds the kept pid) answers `Revoked`, the word every op acting
   on a `Gone` process answers, and the word `PipeRequestOp.Sender` already
   gives for a dead sender. It is reached only when the claim outlived its
   sender in another process's hands. Nothing faults. This check also keeps
   the next step from translating against, and ending, a process that took a
   reclaimed sender's record (Section 7).
8. **The lend** answers `NoArea`, and nothing faults, when any of three holds:
   - it has ended (`lend_ended`): the claim was given or carried away
     (Section 6);
   - the sender can no longer end it: the claim is held through an
     attachment on a Waiter the sender did not create, or no longer names
     with `WaiterRight.Attach` (Section 6). This test ends the lend for good
     (`end_lend`), so a Waiter handed back later does not revive it;
   - the sender is owed an end (`doomed(sender)`): an earlier op found its
     memory under an area gone, or a kill or a fault of its own is waiting
     for another core to leave it. A doomed process is `Running` until its
     end is made, so step 7 passes it; this test keeps every server, on this
     exchange or any other the sender has out, from copying into a process
     that is already ending, as a delivery skips one (`wake_one_waiter`).
9. **The sender's memory now**, when the length is not zero: the buffer rule
   asked of `[area.addr + offset, len)` against the sender's rows as they are
   at this op, for the area's direction (`SOURCE` for a `Read` area, `DEST`
   for a `Write` area). A refusal ends the sender with `BadBuffer` and
   answers the server `NoArea` (Section 6); from then on step 8's doomed test
   answers every op on the sender's requests until its teardown drops its
   claims, when step 6 answers `PeerClosed` first. When the sender
   is the server's own process (a process serving its own pipe), the doom is
   its own and is made as the op's syscall returns, so the answer is never
   seen: the process ends with `BadBuffer`, as at any door.
10. **The copy**: through the cross door (Section 9), forward or backward as
    the two ranges require (Section 5.5). The value is `L`.

An op of no bytes asks 1, 2, 4 and 5 to 8 and copies nothing: `Ok` with `L`,
the slot's length for the op's direction, while the exchange is awaiting its
reply with a live claim and a live sender that is owed no end and the lend
stands, and the status of the first of 6 to 8 that fails otherwise.

**Why the query never faults.** A server that holds a forwarded obligation
never saw the meta. An op of no bytes at offset 0 passes step 5 whatever was
lent, so such a server learns each slot's length for a direction without the
chance of ending itself, and from then on every check of step 5 is one it can
make itself. A zero-length area and an absent slot both answer 0, which is
right for a server: neither holds a byte to copy.

**`NoArea`** is `SosStatus.NoArea` (16): "the request no longer lends its
areas". It has two causes, which a server answers the same way (stop copying,
reply with an error, which a dying client never reads):

- the sender can no longer end the lend: its claim was given or carried
  away, or is held through a Waiter that is not the sender's own any more
  (Section 6); the client lives;
- the sender is ending: an op found its memory under an area gone and it has
  been doomed for it (step 9), or it is owed another end; every later op on
  any of its requests answers `NoArea` too, until its teardown drops its
  claims, when step 6 answers `PeerClosed` first.

A slot that was never lent is not a `NoArea`: it is the server's `BadArg`
(step 5). So the status tells the server exactly "the client's lend is over,
through nothing you did", and no new status is needed beside it.

### 5.4 After the reply, after abandonment

The obligation is `NoCopy` at the typed tier and consumed on `reply`,
`reply_with` and `reply_wait`, so a second use is a compile error. At the raw
altitude the kernel's checks stand on their own:

- `Reply` and `ReplyWait` destroy the caller's entry on every path, and a
  one-shot has one name, so a word kept after the reply names nothing:
  `BadHandle`, a fault (step 1). The word's generation stops it naming the
  next exchange in the slot.
- Step 4's state test is an assertion, not an answer: it holds that no path
  the ledger missed can copy for an exchange that has been answered, and
  stops the machine if one does.
- Abandonment needs no act of its own. It is derived from the claim column,
  as `reply` derives it (§2.1), and step 6 reads the column at every op, so
  the first op after the client drops its claim or dies answers `PeerClosed`.

### 5.5 Overlap

The two ranges of one op can name the same bytes. A client and a server can
each map one `Memory`, so an area and the server's buffer can be one
allocation; a process can be the client and the server of one pipe. The copy
is then a memmove: the bytes the destination ends with are the bytes the
source held when the op began.

The kernel already holds both ranges as kernel addresses (the two spans), and
the linear map names each physical byte once (on the ESP32 boards each row's
`pa` is the bytes' one data-bus name, Section 10), so the test is two
compares: when the destination begins above the source and below its end, the
copy runs from the top down. `kcore.mem` gains the downward twin of
`copy_bytes`, the same two loops (whole words when both addresses are
word-aligned, bytes otherwise) run from the end. That is a few dozen bytes of
text and two compares an op, and it leaves no case, test or protocol that has
to say what an overlapping copy produced.

## 6. Lifetime

**Areas live with the exchange, while the sender can end the lend.** They
are set at the stage, by `Post`, by `Call`, or at a room-parked call's resume,
and they are usable while the exchange is `Taken`, its claim is live, the
sender is live and owed no end, and the sender can still end the lend by
letting go of its claim. They end at whichever comes first:

- **The reply.** `Reply` or `ReplyWait` moves the exchange to `Replied`; the
  obligation's one name is gone with it. The reply's own stamp rewrites the
  exchange's sender fields to the replier, which is harmless because no op
  reads them for areas after `Taken`.
- **Abandonment.** The client drops its claim (the TELL idiom included), its
  last attachment of the claim goes, or it dies; the claim column reaches
  zero. So a TELL lends nothing usable: an area needs the claim held until the
  reply, and a client that drops a claim may reuse its buffer at once.
- **The sender can no longer end the lend.** A claim is transferable, and a
  lend the sender cannot end would keep copying whatever the sender later
  keeps at those addresses. The claim column counts three kinds of name: the
  parked thread of a fused call, handle entries, and at most one attachment
  (`Exchange.reply_attach`). The sender can end the lend while every one of
  them is one it can let go of, and the kernel ends the lend when one stops
  being so:
  - **A handle entry** leaves the sender only by a transfer, since a
    `PipeReply` is a one-shot with no `Mint`. So the lend ends (`end_lend`,
    below) at `ProcessOp.Give` of a `PipeReply`, and at every `hold_staged`
    that takes one from the sender into a message: a `Post` or `Call`, a
    `Reply` or `ReplyWait` (`NO_PIPE`), and a room-parked `Call`'s resume,
    whether or not the message is ever taken.
  - **An attachment** belongs to a Waiter, and the sender can let go of it
    while it holds an entry naming that Waiter with `WaiterRight.Attach`,
    which gates `Remove`. A Waiter is shared by minting a sibling, before or
    after the claim is attached, and the sender's own entries can be released
    later, so no one moment of transfer covers it. Every op asks instead, at
    step 8: the attachment's Waiter must be one the sender created
    (`WaiterSlot.process`) and must still be named in the sender's table by
    an entry with `Attach` (`WaiterSlot.keep_refs`, below). A Waiter shared
    while the sender keeps its own entry leaves the lend standing, since the
    sender can still remove the attachment; a Waiter the sender did not
    create never carries a lend, because the count is kept for the creator's
    table alone. A failed test ends the lend for good.
  - **The parked thread** of a plain fused call is the sender's and has no
    handle; a wakeable park's claim cannot move (§2.1: giving or carrying it
    is `BadState`). Neither needs a rule.

  Later ops answer `NoArea` (step 8). The claim itself goes on working: its
  holder resolves or waits for the reply as before. Ending the lend rather
  than refusing the give keeps every existing use of a transferable claim
  working, the TELL handed to a helper and the claim collected by a
  supervisor among them. It is not the client's error: a client that hands
  its claim away has ended its lend, as one that drops it has, and nothing
  faults.
- **The sender's memory is found gone** by an op (step 9): the sender is
  doomed, and step 8 answers every later op (below).
- **The sender's death** while another process holds the claim, given,
  carried, or held through a Waiter another process also names. `Revoked`
  answers first (step 7), whether or not the lend had already ended.

**The record of a lend.** The exchange keeps, per area, the user address, the
length and the access, and one byte for the whole lend:

```saw
/// One area a request lends: where it lies in the sender, how long (at most
/// `PIPE_AREA_LEN_MAX`), and what the server may do with it. Zero is no area.
public(package) struct ExchangeArea {
    public(package) user: UserAddr,
    public(package) len: UInt16,
    public(package) access: UInt8,
}
static_assert(PIPE_AREA_LEN_MAX <= 0xFFFF, "an area's length fits its field")

// Exchange gains, beside its existing fields:
//   lend_ended: Bool,                          // in the pad byte after `state`
//   areas: [ExchangeArea; PIPE_MSG_AREAS],

// WaiterSlot gains, in the padding after `refs`:
//   /// Entries in the creator's own table (`process`) that name this Waiter
//   /// with `WaiterRight.Attach`: whether its creator can still remove an
//   /// attachment from it.
//   keep_refs: UInt16,
```

`ExchangeArea` is 8 bytes on 32-bit and 16 on 64-bit; zero is no area and a
standing lend, so the slab stays `.bss`. `end_lend(x)` sets `lend_ended` and
nothing else: the slots stay as the stage wrote them, so step 5 judges the
server's arguments by what it was told, before and after the end. It is one
byte store under the lock.

`keep_refs` is kept where a Waiter entry is bound and unbound, the two
funnels every handle passes (`mint_handle` and `unbind_handle` in
`kcore.objects`): an entry bound in, or unbound from, the table of the
Waiter's `process`, with `Attach` in its rights, adds or takes one. A rights
word never changes once bound (a narrowing mints a sibling), so the count
needs no other site. It costs no bytes (the padding after `refs` holds it on
both word sizes) and two compares on each Waiter bind and unbind; it replaces
a walk of a Waiter's attachments at every give and carry of it.

**The stage writes every area field a delivery or an op reads, on every
send.** `lend_ended` is cleared, and each slot's access and length are
written, zero for a plain record and for an absent slot, so a ring slot that
last held a message with areas never hands its lengths, accesses or ended lend
to the next message. The user address is written only for a present slot:
nothing reads an address whose access is `Absent`.

**The contract, and what breaking it costs.** `send` returns a claim, and a
`post` caller runs on while the request is out, so the bytes under an area may
be changed, unmapped or given away by the client's own threads. The contract
is DMA's: the client keeps an area's bytes mapped, with the access it lent,
until the exchange ends. The client can always end it: it holds the claim,
since giving the claim away ends the lend, and dropping the claim abandons
the exchange. The kernel holds nothing in place to enforce the contract.
Every op translates the area afresh against the client's rows at that moment
(Section 7), so:

- bytes still mapped with the access are copied, whatever the client did to
  them meanwhile (a torn read of bytes the client is writing is the client's
  own race, and the server's copy is a private copy it reads once);
- bytes unmapped and mapped again at the same address, with the access, are
  copied: they are the client's memory at that moment, exactly as a parked
  wait's late door judges a remapped buffer (§2.2), and the kernel writes only
  where the client may write;
- **bytes the client's rows no longer grant for the access end the client.**
  An area is a buffer the client handed the kernel, and the op is a late door
  onto it: the refusal is the client's fault, on the rule every door follows
  (§2.2: a refusal at any door, early or late, is that process's fault and
  ends that process). The ways a row stops granting an area today are an
  unmap (`MappingOp.Unmap`, by a sibling thread, or by whoever holds the
  Mapping: a launcher, or a process the client gave the Mapping to) and the
  process's teardown. Two more end it without an unmap, both found by the
  same walk: the bytes mapped again at the area's address without the access
  (a `Write` area remapped read-only), and an executable view of the same
  bytes mapped later at another address, which `buffer_row` refuses through
  the record's executable summary (`exec_alias`, `executes`) whichever row
  the area lies in. Any future mutator that narrows a row (a shrink, a
  protection change) is caught the same way. A launcher's unmap ends the
  client as it ends a child parked with a buffer in the unmapped range today.

**How the client is ended.** Step 9 runs in the server's syscall, under the
kernel lock, and the client is another process. Ending a process is a
scheduling event that a syscall of another process cannot make in the middle
of its op, so the step does what a delivery does when it finds a parked
thread's buffer gone (`late_door_buffer_gone`'s shape, `doom_process` in
`kcore.process`):

1. `doom_process(sender, FaultReason.BadBuffer)`: the sender's record is owed
   the end `Faulted` with code `BadBuffer`, with its fault line still to
   write, and `DOOM_PENDING` is raised. The first doom stands: a sender already
   owed an end (an earlier area op of another server, a kill) keeps that one;
2. the op answers `NoArea`.

From the doom on, step 8 answers `NoArea` for every op on any of the sender's
requests, so no server copies for it again, and nothing on the exchange need
be written: the doom is the record.

**A sender that is root** is doomed the same way, and its end stops the
machine with `ExitCode.ProcessFault` (`pay_doom`'s root arm, `finish_end`).
That is the faults ruling applied to root as to every process: root's bad
buffer at a syscall of its own already stops the machine (`fault_process` on
root), and a buffer root lent and then unmapped is root's bad buffer found at
a later door. A server can reach that end only through memory root itself
stopped granting, as with any client.

The end is made at the next switch point, by the machinery every delivery's
doom uses (`drain_deaths` in `kcore.sched`):

- **No other core runs the client** (it is parked in the very `Call`, or
  runnable, or on one core): the server's syscall returns through
  `pick_next`, whose `drain_deaths` pays the doom (`pay_doom`) before any
  thread runs. The teardown releases the client's claim, so the server's next
  op answers `PeerClosed`.
- **Another core runs the client's user code** (its sibling thread on the
  other core): `pay_or_defer` finds it (`running_elsewhere`), leaves the
  doom owed (`DOOM_DEFERRED`) and sends that core its reschedule interrupt
  (`send_reschedule`, `hal.ipi_send`). The server's op has already answered;
  the server does not wait. The other core enters the kernel on the
  interrupt, and its take of the lock asks `current_doomed` for its running
  thread, finds the doom, and makes the end there (`settle_owed`,
  `settle_doom`, `pay_doom`, `finish_end`). Until the interrupt lands the
  client's thread may run a few more user instructions, which touch only the
  client's own memory; any syscall it makes meanwhile finds the doom at its
  entry and makes the end instead. Its rows cannot change after the doom
  except by its own syscalls, which end it first, or a launcher's, and step
  8's doomed test keeps every later op on its requests from copying either
  way.
  This is the end `ProcessOp.Kill` makes of a target another core runs
  (`core_kill`'s shape), except that the deciding thread does not wait: a
  delivery's doom has no caller to hold.

**What the fault record says.** The death is a delivery's fault, recorded
exactly as a late door's is, because it is the same event (a buffer the
process handed the kernel for an exchange was gone when the kernel came to
use it):

- the status word: `Faulted`, code `BadBuffer` (11), which a supervisor reads
  as `131083`;
- the console line, written as the end is made: `SOS: process fault: bad
  buffer process=<client>`;
- `Process.Death`'s record: `cause` = `DeathCause.Fault` (2), `printed` as the
  console went, `trap_*` and `holder_pid` 0, the teardown's counts.

The record does not name the server or the area. A death record that named
the process whose op found the gap would be a field for this end alone, and
the client's supervisor learns nothing it can act on from the server's pid;
a server that wants to say which request it was replies to the claim, which a
supervisor holding the claim reads.

**Why ending the client is safe for the server.** A server cannot end a
client by its ops alone: step 5 holds every range it names inside what the
client lent, and step 9 refuses only when the client's own rows have stopped
granting what the client itself lent, checked at the send. A server can time
its op against a client whose sibling has unmapped a lent buffer, which is
exactly the client's error the ruling ends it for. The one exception is a
server that holds the client's Mapping (given to it, or its launcher's): it
can unmap the area and then make its op. That is no new power, since the
unmap alone already breaks the client's lend and ends the client at whatever
door next uses the buffer.

## 7. Concurrency

riscv32 runs two harts, arm64 two cores and the S3 two cores. The hazard is a
copy reaching memory that has been freed from the client and re-granted to a
third process: an information leak for a `ReadArea`, a corruption for a
`WriteArea`.

**How the client's map is held for one copy: the kernel lock.** Every kernel
entry takes it and every exit gives it back (§9b). A grant row changes only
through the grant record's mutators (`GrantRecord.append`, `remove`,
`raise_top`, `clear`), only in an op or a teardown, so only under the lock.
An area op translates the client's range and copies through the translation
inside one hold of the lock, and takes no preemption point between (Section
3). So for the length of one op the client's rows cannot change: a sibling
thread's `unmap` on the other core waits at the lock until the op is done,
and the op either copied before the unmap or meets the unmap's result. A
process teardown is also under the lock.

**Nothing is held across ops.** The exchange keeps user addresses, never a
translation, and each op translates again, so a range unmapped between two ops
is refused at the second, and a range re-granted to a third process is never
reached through the client's rows: the client no longer has a row there.
`sender_alive` comes before the translation because of process records: a
dead client's record is reclaimed once no handle holds it, and the next
process created can take the same record (a new pid, the same index), with a
body of its own. `body_of` on the kept index would then answer the new
process's body, and a translation against its rows would be one against the
wrong process's memory: it would copy into the new process where its rows
grant the address, and end it, a process that lent nothing, where they do not.
The pid kept beside the index is what tells the two apart.

**An unmap on one core while the server copies on the other.** The unmap is
two passes (§7's removal): the first takes the row out of the record under the
lock and revokes it in this core's hardware; while another core runs the
client, the memory is held back in the unmapping thread's slot and the thread
waits, without the lock, until each such core has installed a domain since;
the second pass gives the memory back to its pool. Against an area op on the
other core, every interleaving is one of three:

- **The op holds the lock first.** The unmap's first pass waits at the lock;
  the op copies through a row that still grants the bytes, which are still
  the client's (the row holds the region's count).
- **The first pass has run.** The row is out of the record, whether the
  unmapping thread is waiting between its passes or done. The op's
  translation finds no row: the lend ends, the client is doomed, and nothing is
  copied. Between the passes the memory is not yet back in its pool, and after
  the second pass it may be another process's, but the op never reaches it
  either way: it reaches only what the record grants. If the doom is paid
  while the unmapping thread waits between its passes, the teardown gives the
  held memory back, as for any thread torn down there.
- **The op comes after a remap at the same address.** The record grants the
  new row, which is the client's memory now, and the op copies into it, as
  Section 6 says.

**Why a TLB plays no part.** The kernel copies through its own view of
physical memory, never through the client's translations: on arm64 the cross
door's spans are `hal.phys_to_virt(row.pa + …)`, an address in the kernel's
linear map (`LINMAP_OFFSET`), whose RAM blocks are global (no `ATTR_NG`),
inner shareable, EL1 read-write, made once at boot and never edited. What the
copy reaches is decided by the grant record alone, under the lock. The
client's per-ASID translations, cached on either core, matter only to the
client's own loads and stores, and the unmap already reaches them: every edit
of a domain ends in `invalidate_domain`, `tlbi aside1is` between `dsb ishst`
and `dsb ish; isb` (`sos_tlbi_asid` in `hal/arm64/kernel/sink.c`), which drops
the ASID's entries on every core in the inner-shareable domain and waits for
that to complete, and the removal's wait for each core running the client to
install a domain since covers the client's own accesses (`core_unmap_own`,
`core_asid_reuse`). The memory is Normal, inner-shareable and so coherent
between the two cores, and the lock's acquire and release order the record's
edit on one core against the op's translation and copy on the other. On
riscv32 the kernel runs in M-mode and sets no PMP entry's lock bit, so the
client's entries do not check its access (`pa` is the address,
`phys_to_virt` the identity), and on the S3 it goes through the data-bus name
in `pa` (Section 10); in each case the record is the only authority, as on
arm64.

**The other two candidates, and why not.**

- **A pin on the rows** (count the areas over a row and refuse or defer its
  unmap): a counter per row, a new refusal at `unmap` the client cannot
  always predict, and a launcher's revoke of a child's mapping blocked by the
  child's own requests. It buys nothing the fresh translation does not.
- **A held span per area** (keep a `HeldSpan` and reuse its translation while
  the client's `map_gen` stands): correct, since the generation moves at
  every mutator and never repeats for a body, but it saves one row walk (at
  most `MAX_GRANT_ROWS` rows, about 100 instructions) per op beside a 4 KiB
  copy of about 5,000, and costs 24 or 40 bytes per area in every exchange,
  three times the area's own size: 3 KiB on the S3. The generation is still
  used, as the doors use it: the cross door compares each span's generation
  with its record's now and stops the machine on a difference, which turns
  "no mutator runs between the check and the copy" from an audit into a check.
  `area_regrant`'s mutants hold that check live (Section 13).

**The latency bound.** `kcore.preempt` states the bound on a masked stretch:
"a stride's worth of byte moves bounds the masked latency". An area op takes
no point, and `kcore` asserts `PIPE_AREA_LEN_MAX <= PREEMPT_STRIDE`; one op
moves at most one area, so at most `PREEMPT_STRIDE` byte moves, and fewer word
moves when both ranges are word-aligned. The bound is held against the byte
loop, not against `long_copy`'s word path: an area op at odd addresses takes
the byte path, four times the word path, and the stride the kernel already
runs as bytes is `long_zero`'s (`zero_bytes` stores a byte an iteration).
Against that, the byte-path area op is about the same window, a little longer:
a load and a store per byte where `zero_bytes` makes a store, plus the trap
and the checks, a few hundred instructions. Interrupts are masked in the
kernel and taken from user mode only (§9b), so the op is one masked stretch on
its core, and the other core, if it traps meanwhile, waits at the lock for it.

What a stride of moves costs in time depends on the memory on each side. By
`copy_bytes`'s two loops at about five instructions an iteration, with the
loop in IRAM wherever the `core` hot group is linked (`kcore.mem.copy_bytes`
is in it):

| board, memory | clock (key) | word-aligned, about | byte path, about |
|---|---|---|---|
| ESP32-S3, SRAM both sides | 80 MHz (`pll80`, the default) | 6,000 cycles, 75 µs | 21,000 cycles, 260 µs |
| ESP32-S3, SRAM both sides | 240 MHz (`pll240`) | 25 µs | 90 µs |
| ESP32-S3, a `Read` area in flash-resident read-only data (a segment used in place, read through the data cache) | 80 / 240 MHz | the SRAM figure plus a cache fill from flash for each line the 4 KiB spans; measured by `area_profile` | the same |
| ESP32-S3-R8, an area in PSRAM | 80 / 240 MHz | the SRAM figure plus a cache fill or write-back through the 20 MHz PSRAM bus for each line; measured by `area_profile` | the same |
| ESP32, SRAM both sides | 80 MHz (`pll80`) / 240 MHz | 75 / 25 µs | 260 / 90 µs |
| riscv32, arm64 (QEMU) | host-bound | about 5,600 / 3,100 instructions | about 21,000 instructions |

Because the limit is on the area and not on the op, these rows are also the
whole of what one request can cost the kernel in one masked stretch: a
request's largest op is its largest area. The SRAM rows are the stride of byte
moves the kernel already takes between two points, a little longer on the
byte path as above, so they add no new worst case; they make it more
frequent. The flash and PSRAM rows are where the bound may not hold: their
cache fills happen inside the masked window. The flash row is the ordinary
`write(fd, "literal", n)`, whose literal is read-only data used in place. The
loader also reads a child's writable segments out of the image in flash on the
S3, and writes PSRAM regions on the R8, but nothing has measured those either,
so `area_profile` times a 4 KiB op over each, beside the SRAM one and beside a
stride of `long_zero`.

**If the flash or PSRAM row exceeds the bound** (a stride of SRAM byte moves,
as `area_profile` measures it beside them), one of two remedies, chosen when
the numbers are in:

- **A smaller area on that board.** `PIPE_AREA_LEN_MAX` becomes a number the
  board's profile sets (1 KiB, say, on the S3), still published, so a client
  splits by it and a server judges its own lengths by it as before. A limit
  that varied by row could not be: the client would have to know which of its
  rows are slow, and the server cannot see them at all. The cost is the
  client's: four times the requests for bulk data on that board.
- **A preemption point per stride of slow moves.** The area copy goes through
  a pointed mover, as `long_copy` does, with a stride shortened on a board
  whose slow rows need it. Points keep the lock (§9b) and no delivery changes
  a grant row, so the translation holds across a point; the placement
  sentence is that the two ranges are user bytes no interrupt path reads as
  state. The op still copies whole and answers once, so neither side sees a
  difference.

The first keeps the op's masked stretch short by moving less, and changes a
published number per board; the second keeps the published limit and pays a
point per stride. The design recommends the second if a remedy is needed at
all, since it touches no ABI.

The byte path is four times the word path, and is taken whenever the two
ranges are not both word-aligned. An optional improvement that helps every
door is a head loop in `copy_bytes` that copies bytes until both addresses are
aligned when they agree modulo the word, which covers two buffers at the same
small offset; it belongs to unit 2 if taken.

## 8. Forwarding

A forwarded obligation carries its areas with no work. Areas are kept on the
exchange, not on the handle or the message, and a forwarded `PipeRequest`
names the same exchange; the area ops check the exchange's original sender
(`sender_rec`, `sender_pid`), which a forward does not change. Forwarding moves
the obligation, not the claim, so it does not end the lend (Section 6). So
in M6:

1. The client calls `namespaced` with `Open` and its path as `Read` area 0.
2. `namespaced` reads the path (one `ReadArea`: a path is at most `PATH_MAX`,
   4096, one area), finds the longest mount, and posts to the mounted server a
   message carrying the obligation and, in its body, the op and the number of
   bytes of the path to skip (the stripped prefix). It drops its own claim (a
   tell) and is done.
3. The mounted server reads the path from that offset of the client's area 0
   through the forwarded obligation, and answers the client directly.

The far server's view of the areas comes from the forwarder's message or from
an op of no bytes (Section 5.1), which never faults. Every byte-moving op it
makes is then judged against what the client lent, as the first server's are:
a skip past the path, or a length past it, is the far server's own `BadArg`
(step 5), so a far server that does not trust its forwarder's numbers asks the
length first. A far server whose op finds the client's memory gone ends the
client, as the first server's would: the client's area is the client's,
however many hops away the op is made.

**Rights on a forwarded obligation (ruled).** §2.7's first exception stands
for every handle a process receives: a handle arriving in a message, a give
or a boot record arrives with the rights its sender chose, and is not capped
again by the receiver's ceiling. That covers a handle the client sent and one
a server forwards on the client's behalf, so a forwarded obligation keeps the
rights it was minted with, `Area` included, wherever it goes:

- **`Area`, like `Sender`, is bounded only by the ceiling of the process that
  took the request.** The obligation is minted at the take or the delivery,
  capped by the taker's `PipeRequest` ceiling; a message moves it with its
  rights verbatim, and a one-shot has no `Mint` to narrow it through.
- **A launcher that must keep a server out of client memory narrows every
  server that could forward to it**, or gives it no connection on which
  forwarded obligations arrive. Narrowing the far server's own ceiling stops
  it copying for the requests it takes itself, not for those forwarded to it.

**No narrowing in v1.** A forwarder cannot shrink or drop an area before it
sends the obligation on, so the far server can read the whole path, the prefix
included. That gives it nothing it could not be told: whoever holds the
obligation already answers the client. The later form, if a protocol needs to
hide part of an area, is `PipeRequestOp.NarrowArea(area, offset, len)`: a
monotonic rewrite of the area's slot on the exchange, safe because the
obligation has one name. It is reserved and not designed further here.

## 9. Typed spans

The design builds on SO-260's names: `UserAddr`, `KernelSpan`, `HeldSpan`,
`GrantRecord` with `checked`, `is_buffer` and `buffer_row`, the record's
generation `map_gen` (read by `generation_of(b)`), the direction constants
`DEST`, `SOURCE` and `SOURCE_DEST`, `slice`, and the doors `copy_out` and
`copy_in`, each of which takes the generation the span's record is at now
(`gen_now`) and stops the machine when the span was made at another.

- **The send check** is `processes().at(b).grants.is_buffer(va, len, need)`,
  the buffer rule with no alignment, which SO-260 already has for a stack top.
- **The exchange** keeps a `UserAddr`, a length and an access per area
  (`ExchangeArea`, Section 6), not a `HeldSpan` (Section 7).
- **The op** makes two spans, both at alignment 1, inside one op:

  ```saw
  // In `WriteArea`, after steps 1 to 8 of Section 5.3 (a sketch; `b` is the
  // caller's body, `sb` the sender's, `slot` the area's ExchangeArea).
  let mine = try processes().at(b).grants.checked(UserAddr(word: buf), len,
                                                  SOURCE, align: 1)
      catch { fault_process(p, error) }
  let theirs = try processes().at(sb).grants.checked(
      slot.user.plus(offset), len, DEST, align: 1)
      catch {
          doom_process(sender, FaultReason.BadBuffer)
          return op_status(SosStatus.NoArea)
      }
  copy_across(&theirs, generation_of(sb), &mine, generation_of(b))
  ```

  (The server's own span is made at step 3, before the exchange is looked
  at; the sketch shows the two together.)
- **One new door** in `kcore.span`, beside `copy_out` and `copy_in`:

  ```saw
  /// Copy `from`'s bytes into `to`: the door between two processes' memory,
  /// or two places in one. `to` was checked for writing and `from` for
  /// reading, and the two are one length; each span's generation is held to
  /// the one its record is at now (`to_gen`, `from_gen`), as at `copy_out`,
  /// and a difference stops the machine. When the two overlap the copy runs
  /// from the top down where it must, so the destination ends with the bytes
  /// the source held.
  public(package) func copy_across(to: &KernelSpan, to_gen: UInt64,
                                   from: &KernelSpan, from_gen: UInt64) unsafe
  ```

  It is the doors' audit grown by one site, not a second rule: it reaches only
  bytes two checks passed.

Units 1 to 3 touch `dispatch.saw`, `refs.saw`, `objects.saw` and `span.saw`,
which SO-260 rewrites, so they are built on it.

## 10. The flat tier, the Xtensa boards, and alignment

- **The flat tier** disclaims memory protection and keeps the syscall-path
  checks (§5b.1). Every check here is a syscall-path check against the grant
  record, which the flat tier keeps as every tier does, so the area checks
  hold on it unchanged and the area cases run on `riscv32-flat` (none asserts
  a hardware denial). The client's end at a copy op is a syscall-path
  decision too, and ends the client on the flat tier as everywhere.
- **Alignment never applies.** An area is bytes, an area op's buffer is bytes,
  and the spans are made at alignment 1, so no `BadAlign` is ever an area
  answer. Nothing views an area as an `UnsafePointer<T>`: the only movers are
  `copy_bytes` and its downward twin, which use word accesses only when both
  addresses are word-aligned and bytes otherwise, so no access is ever
  misaligned. (A `KernelSpan.view<T>` of an alignment-1 span, for any `T`
  wider than a byte, would stop the machine, which is the check that keeps it
  so.)
- **The Xtensa boards' access rules** are the ones the message body's copy
  already meets: the kernel reaches a row through its `pa`, the data-bus name
  on a board with two names, and a row that permits execute is never a buffer,
  so no area copy is a byte access in an instruction window or IRAM. DRAM and
  PSRAM take byte accesses.
- **Two names for one byte, and the W^X walk.** The walk compares rows by the
  bytes they grant (`pa`), so it would miss an executable row and a writable
  row that grant one byte under two names. On the S3 and the R8 no two rows
  can, because every row names its bytes by one name:
  - **SRAM.** IRAM 0x4037_8000 + n and DRAM 0x3FC8_8000 + n are one SRAM
    (`hal/xtensa-esp32s3/kernel/lib.saw`, `SHARED_IRAM_BASE`,
    `IRAM_DRAM_OFFSET`). Process RAM is the DRAM range `RAM_BASE`..`RAM_TOP`
    only: a copied segment must lie there (`segment_bus_ok_in`'s RAM test), a
    map's target and source must (`map_target_ok`, `map_source_ok`, both
    `process_ram`), and an executable segment is accepted only used in place
    in the flash instruction window (`segment_bus_ok_in` refuses execute
    anywhere else). A `Map` that asks for execute (`MemoryRight.MapExecute`)
    installs its row at the DRAM name too, so an executable view and a
    writable view of one allocation carry one `pa` and the walk sees them
    meet. No row is ever at an IRAM name.
  - **PSRAM on the R8.** The cache's one table serves both buses, so the
    PSRAM's pages are data-bus 0x3D00_0000 up and also instruction-bus
    0x4300_0000 up (S3 ABI §17). Process RAM in PSRAM is the data-bus range
    only (`process_ram` with `PSRAM_BASE` 0x3D00_0000), and
    `in_flash_window` never takes a PSRAM address under either bus's name, so
    no code is used in place there and no row is at the instruction alias
    (§17e: "code is still used only in place in the flash instruction
    window").
  - **Flash.** Code used in place is a row whose `base` is the
    instruction-window address and whose `pa` is the data-window name of the
    same bytes (`same_bytes`), and read-only data used in place is at the
    data-window name, so the walk compares flash rows by one name too.

  A process on the flat tier can still fetch from an alias no row names, since
  nothing enforces fetch there; that is the tier's disclaimer, not a gap in
  the buffer rule, which is about what the kernel touches.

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

| | area | M6's old window | 128-byte bodies |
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
server's private copy). Past 4 KiB the area costs a request per 8 KiB
(Section 3).

### 11.2 What a board pays

**DRAM** (two in total): 16 bytes per exchange on 32-bit boards and 32 on
arm64: 1,024 bytes on the ESP32-S3, R8 and ESP32, 2,048 on riscv32, 4,096 on
arm64 (Section 2; Section 2.1 for each added area). The kernel stack grows by
the longer send record on the send paths and at the room park's resume (+24 /
+48 bytes) and by the area words in each delivery prefix (+8 / +16); unit 1's
stack-peak cases re-measure it.

**Text**, estimated: the send check, the resume's re-check, the lend's end at
a claim's give or carry, `keep_refs` and the op's Waiter test, the op with
its checks and the client's doom, the cross door and the downward copy loop,
about 1.5 KiB on riscv32 (compressed), 1.6 KiB on Xtensa (in flash),
2.4 KiB on arm64. The runner's image-size report prints the real numbers. The
area op joins no hot group in v1: it stays in flash on the S3, costing speed
only, and the profile case says whether it should join `pipes`.

### 11.3 The case that measures it

`area_profile`, on the shape of `ipc_profile` and `syscall_profile`: a client
and a server (`tests/area-profile-client`, `tests/area-profile-server`) make
37 4 KiB reads each way, by an area, through a window (a `Memory` mapped in
both, the server copying into it and the client out of it) and through
128-byte bodies, and one 64 KiB read by eight requests of two areas; the
client reads the cycle counter around each and prints minimum, median and
maximum per way. For Section 7's latency rows it also times one 4 KiB area op
over each kind of memory the board has, word-aligned and on the byte path:
SRAM to SRAM; on the S3 a `Read` area over the client's read-only data used in
place in flash; on the R8 an area in PSRAM, each direction; and beside them
one stride of `long_zero`, the window the bound is held to. With the `prof`
key's stamps it adds `AreaBegin` and `AreaCopied` stamps to the op (behind
`hal.PROF_STAMPS`, folding away with the key off), so the masked stretch is
read off the kernel's own table. It is `board_only` on the S3, the R8 and the
ESP32 for cycles and runs under the emulator with `icount` for instructions,
as `syscall_profile` does; nothing in it is asserted. `ipc_profile`,
unchanged, shows what the plain path pays: the zero words in the delivery
prefix and the stage's stores.

## 12. The spec

### 12.1 Sections that change

- **§2.1**: the model's bulk-data bullet; a new paragraph block, "Areas",
  after "Messages carry handles"; the message record's layout (the area
  words); the op list (`ReadArea`, `WriteArea`); the delegation example (a
  forwarded obligation carries its areas, and keeps `Area`); the transfer
  rule for claims (a claim given or carried ends its exchange's lend, and one
  attached to a Waiter keeps it only while the sender can remove the
  attachment); the
  obligation's "Who can withhold it" paragraph gains `Area` beside `Sender`.
- **§2.2**: the wait record's regions (the area words between the handle
  region and the sender, and the published prefix sizes); "Copy-out is
  checked, and it is one door" and "What every copy door keeps true" (the
  cross door, its overlap rule, and the area op as a late door onto the
  sender's memory, made by another process's op); the buffer rule (an area and
  an area op's buffer are byte buffers, the alignment rule's second
  exception).
- **§2.5**: the bulk-data rule beside "Sendable over pipes".
- **§2.7**: unchanged. The first exception of "Rights ceilings" already covers
  a forwarded obligation; §2.1's obligation paragraph says what it means for
  `Area`.
- **§3**: `PipeRequestRight.Area` in the obligation's rights.
- **§5.7**: the statuses (`NoArea`, 16); "Two copy funnels" becomes the doors
  and the cross door; "Pipe messages travel in records" (the longer send
  record for `Post` and `Call`, `PIPE_AREA_LEN_MAX`, and the resume's re-read
  of either length; the count word of the area ops, `PIPE_AREA_INDEX_BITS`);
  the faults ruling gains its reading for the area ops.
- **§8**: "An end across cores" names the area op's doom beside a delivery's.
- **§9**: "What takes no point" names the area copy, bounded at one area, at
  most one stride of byte moves.
- **§11**: reserved, `NarrowArea`; areas on replies, not built.

### 12.2 Draft text for §2.1

The bulk bullet of "The model" becomes:

> - **Bounded by design, kept simple on purpose:** a fixed maximum body size
>   and a fixed maximum handle count per message, so the kernel stages messages
>   in fixed slots with zero dynamic kernel allocation. Data larger than a body
>   rides **areas** (below): a request lends its server up to
>   `PIPE_MSG_AREAS` ranges of the sender's memory, each at most
>   `PIPE_AREA_LEN_MAX` bytes, and the server copies between them and its own.
>   Data that outlives one exchange, or that both sides keep touching (a ring,
>   a frame buffer), goes through shared memory (§2.5); the small message
>   carries the `Memory` handle.

The new block, after "Messages carry handles":

> **Areas: a request lends its server memory.** A `Post` or a `Call` may lend
> up to `PIPE_MSG_AREAS` areas, each an address and a length of at most
> `PIPE_AREA_LEN_MAX` bytes in the sender's memory, with an access, `Read`
> (the server may read it) or `Write` (the server may write it), named from
> the server's side. The server copies between an area and its own memory
> through the obligation; a copy lies inside one area, so the kernel never
> makes a copy longer than an area. Replies lend nothing.
>
> - **The send record.** `Post` and `Call` take either the send record or
>   `PipeSendAreasRecord`, which is the send record followed by the area
>   slots, and the length they are handed says which. `Reply` and `ReplyWait`
>   take only the send record. An area is checked at the send, before
>   anything is staged: an access word outside the three values, an empty
>   slot naming an address or a length, or a length past `PIPE_AREA_LEN_MAX`
>   is `BadArg`; then the buffer rule (§2.2) asked with no alignment, a `Read`
>   area lying whole in one non-device row of the sender that permits read, a
>   `Write` area in one that permits write, and no byte of either granted by a
>   row that permits execute, else `BadBuffer`. Each refusal ends the sender,
>   on this section's rule for every part of a send record, and nothing is
>   delivered. An area of no bytes is legal at any address. A `Call` that
>   parks for room reads its record again at the resume, at the length it was
>   given, and asks the area questions again.
> - **What the server learns.** The record a request arrives in carries each
>   area's access (a byte of the packed meta) and its length (a word of the
>   area region, after the handle words). An absent slot, and every slot of a
>   reply, reads access 0 and length 0.
> - **The ops.** `PipeRequestOp.ReadArea` copies from an area into the
>   caller's memory and `PipeRequestOp.WriteArea` from the caller's memory
>   into an area, each gated by `PipeRequestRight.Area`, each taking the
>   offset in the area, the caller's buffer, and a count word holding the
>   area's index in its low `PIPE_AREA_INDEX_BITS` bits and the length above
>   them (`pipe_area_count`). Each answers the area's length for the op's
>   direction, 0 for a slot that lends nothing in that direction. The
>   caller's own mistakes end the caller: an index of `PIPE_MSG_AREAS` or
>   more or a length above `PIPE_AREA_LEN_MAX` (`BadArg`), its buffer refused
>   by the buffer rule with no alignment (`BadBuffer`), and a range the area
>   does not hold for the op's direction (`BadArg`), which the record the
>   request arrived in lets the caller check. An op of no bytes at offset 0
>   passes that last test whatever was lent, so it asks the length without
>   risk, which a server holding a forwarded obligation, which never saw the
>   record, does first. Then, in order, the op answers a status and ends no
>   one: `PeerClosed` for an abandoned claim, `Revoked` for a dead sender,
>   `NoArea` for a lend that has ended or a sender that is being ended.
>   Last, the bytes: when the area and
>   the caller's buffer name the same bytes the copy is a memmove, the
>   destination ending with what the source held.
> - **Areas live with the exchange, while the sender can end the lend.**
>   They are usable while the exchange awaits its reply with a live claim and
>   a live sender owed no end, and while the sender can still let go of every
>   name of the claim, and they end with no act of their own at the reply, at
>   the claim's abandonment, or at the sender's death. A claim handle given
>   (`ProcessOp.Give`) or carried in any message ends its exchange's lend at
>   the transfer. A claim attached to a Waiter keeps its lend only while that
>   Waiter is one the sender created and still names with
>   `WaiterRight.Attach`, which every area op asks; once it is not, the lend
>   is over for good. The claim goes on working either way, and later area
>   ops answer `NoArea`. A TELL therefore lends nothing a server can use.
> - **The sender keeps an area's bytes mapped with the access it lent until
>   the exchange ends**, as a buffer lent to a device is kept. The kernel
>   holds nothing in place: each op translates the area again against the
>   sender's rows as they are at that op, under the kernel lock, with no
>   preemption point before the copy is done (§9b), so it copies only memory
>   the sender holds at that moment and never memory an unmap has given to
>   another process. An area the sender's rows no longer grant for its access
>   is the sender's error, found at a late door (§2.2): the sender is owed
>   the `BadBuffer` fault and ends at the next switch point, as a process
>   whose parked buffer a delivery finds gone does (§8), and the op answers
>   `NoArea`, as does every later area op on the sender's requests while it
>   is owed that end. For root, the end stops the machine.
> - **A forwarded obligation carries its areas.** They are kept on the
>   exchange, which the obligation names wherever it goes, and the ops check
>   the exchange's own sender, so a server down a chain reads the client's
>   path or writes its buffer directly, and an op it makes on memory the
>   client no longer holds ends the client as the first server's would. A
>   forwarder cannot narrow them.

The obligation's "Who can withhold it" paragraph gains `Area` beside `Sender`:

> `PipeRequestRight.Sender` and `PipeRequestRight.Area` are in
> `pipe_request_rights()`, and an obligation minted at a take or a delivery
> is capped by the taker's ceiling for the `PipeRequest` kind (§2.7), so
> narrowing a server's ceiling stops it naming the senders of the requests it
> takes, and copying their areas. A forwarded obligation is a handle its
> holder received, so it is not capped again (§2.7): it carries `Sender` and
> `Area` if it did when its forwarder took it. A launcher that must keep a
> server out of its clients' memory narrows every server that could forward
> to it as well.

The message-record paragraph ("Messages carry handles", second bullet list)
gains the area words: "the packed meta (one length byte, `PIPE_MSG_HANDLES`
kind bytes and `PIPE_MSG_AREAS` area access bytes), then, aligned to a word,
the `PIPE_MSG_HANDLES` handle words, then the `PIPE_MSG_AREAS` area lengths,
then, aligned to a doubleword, the sender's pid, then `PIPE_BODY_BYTES` of
body."

### 12.3 Draft text for §2.2

"What every copy door keeps true" gains, after "A refusal at any door, early
or late, is that process's fault and ends that process, never the machine.":

> An area (§2.1) is a buffer the sender hands the kernel at its send and the
> kernel uses later, at another process's op: each `ReadArea` or `WriteArea`
> is a late door onto it, asked for the area's direction at the moment of the
> copy. Its refusal is the sender's fault like any other, owed to the sender
> as a delivery's is and made at the next switch point, while the op that
> found it answers its own caller `NoArea`. The cross door that copies an
> area reaches the two processes' bytes through two spans, each checked for
> its direction, and copies from the top down when the destination begins
> inside the source.

### 12.4 Draft text for §2.5

After "Sendable over pipes ... (the shared-memory primitive)":

> - **Which bulk path to take.** A pipe moves data larger than its body two
>   ways. A request's areas (§2.1) are for data one exchange carries, at most
>   `PIPE_AREA_LEN_MAX` bytes an area and `PIPE_MSG_AREAS` areas a request:
>   the kernel copies it once, straight between the two processes, and
>   nothing stays shared afterwards. More is more requests. A `Memory` handle
>   in a message is for memory both sides keep: a ring, a frame buffer,
>   anything that outlives the exchange or that both touch while it runs. The
>   kernel never splits a copy, so neither path makes one long kernel copy.

### 12.5 Draft text for §5.7 and §8

§5.7's faults ruling gains its reading for the area ops:

> The area ops (§2.1) read the ruling by whose mistake it is. The caller's
> own arguments are its own: the index, the length, its buffer, and the range
> it names inside an area, which the record its request arrived in describes.
> The sender's lent memory is the sender's: a range its rows no longer grant
> ends the sender, at a late door (§2.2). The exchange's state is no one's
> mistake: an abandoned claim, a dead sender, and an ended lend or a sender
> already owed an end answer `PeerClosed`, `Revoked` and `NoArea`.

and the status list gains "`NoArea` (16: the request no longer lends its
areas, because its sender can no longer end the lend, or is owed an end,
§2.1)".

§8's "An end across cores" names the area op in its list: "... a kill, a
delivery's fault, or an area op's (§2.1)"; and "a delivery's fault line,
which has no caller, as the end is made" becomes "a delivery's or an area
op's fault line, which has no caller of its own, as the end is made". The
deciding thread does not wait for an area op's end, as it does not for a
delivery's.

## 13. Tests

Each check has a case that is red without it; each case is a kernel entry
with a root and children, under `tests/`, booting on riscv32 and arm64 in the
gate unless its row says otherwise. The riscv32-flat smoke links them all and
boots `area_basics`, `area_client_unmapped` and `area_regrant`; the S3 smoke
boots `area_basics`, `area_unaligned`, `area_flash_rodata`,
`area_client_unmapped` and the two `core_area_*` cases (`CORE_CASES_S3`); the
R8 boots `area_psram`; the ESP32 smoke boots `area_basics` and
`area_client_unmapped`. None asserts a value that depends on host time; every
ordering below is a message, a death, an Event or a word the other side
writes. A process ended for its area reads `Faulted` with `BadBuffer`
(131083), its line `SOS: process fault: bad buffer process=…`, and its death
record `cause=2`, in every case that ends one.

**The send side.** Each `area_send_refused_*` case runs twice, its refusal
made by a `Post` and by a `Call`, and holds that the sender ends with the
named fault and nothing is staged (the server's ring stays empty).

| case | what it holds | red without |
|---|---|---|
| `area_meta` | a `Post` and a `Call` lending a `Read` and a `Write` area; the server sees each access and length in the take record and in a delivery-as-take record; a reply record carries zeros | the stage, the records |
| `area_stale_slot` | one ring slot (the ring's first, free again after each settle) carries in turn a message lending two areas, a plain message, and a message lending area 0 only; each exchange is replied to before the next is sent; the second reads access 0 and length 0 in both slots of its take record, and the third length 0 in slot 1; with unit 2's ops, an op of no bytes on either slot of the second message answers 0, and on slot 1 of the third | the stage writing every slot on every send |
| `area_send_max` | an area of exactly `PIPE_AREA_LEN_MAX` bytes is accepted and its length delivered | the length test's bound being `<=` |
| `area_send_refused_long` | an area of `PIPE_AREA_LEN_MAX + 1` bytes: `BadArg`; in a second child the same length at an address no row holds is `BadArg`, not `BadBuffer` | the length test, and its place before the rows |
| `area_send_refused_unmapped` | a `Read` area at an address no row holds: `BadBuffer` | the row test |
| `area_send_refused_readonly` | a `Write` area over the sender's read-only data: `BadBuffer` | the access test |
| `area_send_refused_code` | a `Write` area over code, and in a second child a `Read` area over code: `BadBuffer` | the execute walk |
| `area_send_refused_alias` | arm64: a `Write` area over the writable view of an allocation mapped executable at another address: `BadBuffer` | the walk by `pa` |
| `area_send_refused_device` | an area over a device row the sender holds (its board's `devices` row, mapped): `BadBuffer` | the device test |
| `area_send_refused_seam` | an area running from one mapping into the next, the two placed side by side: `BadBuffer` | the one-row rule |
| `area_send_refused_wrap` | a range whose end wraps: `BadBuffer` | the wrap |
| `area_send_refused_access` | access word 3: `BadArg` | the access word |
| `area_send_refused_empty` | an empty slot with an address, and in a second child with a length: `BadArg` | the empty-slot test, both halves |
| `area_send_refused_reply` | an areas record handed to `Reply`, and in a second child to `ReplyWait`: `BadArg` | the plain-length rule on both replying ops |
| `area_send_zero_unmapped` | a `Read` area of length 0 at an address no row holds is accepted, and delivered with length 0 | the zero-length exemption |
| `area_call_room` | a `Call` with the longer record that parks for room stages both areas at the resume; a second run where a sibling unmaps an area during the room park ends the caller with `BadBuffer` at the resume; a third where the sibling rewrites an access word to 3, a fourth a length to `PIPE_AREA_LEN_MAX + 1`, and a fifth an address into an empty slot, end it with `BadArg` | the resume's larger local, its re-check |

**The ops, and the server's own mistakes.**

| case | what it holds | red without |
|---|---|---|
| `area_basics` | a `Call` lending a `Read` and a `Write` area; the server reads the first at two offsets, writes the second, replies; the client checks the bytes; ops of no bytes answer each length | the whole path |
| `area_unaligned` | areas and server buffers at odd addresses and odd lengths, both directions | the byte path; an alignment check |
| `area_full` | a `Call` lending two `Write` areas of `PIPE_AREA_LEN_MAX` bytes, adjacent halves of one buffer, each filled by one 4,096-byte op | the op's length bound being `<=`; two areas of one direction |
| `area_overlap` | the client and the server map one `Memory`; the server copies between its view and the client's area over the same bytes at offsets one byte and one word apart, both directions and both ways round; a process serving its own pipe does the same; each result is memmove's | the downward copy |
| `area_query` | ops of no bytes at offset 0 on each slot, each direction: a present area of the op's direction answers its length, of the other direction 0, an absent slot 0; at offset equal to the length, 0 bytes, `Ok`; the server lives through every one | the query passing step 5 |
| `area_server_range` | a server child per mistake, each ending with `BadArg`: `ReadArea` of bytes on a `Write` area, `WriteArea` on a `Read` area, either on an absent slot, an offset past the length, an offset plus a length past it, an offset near `UInt.max` that would wrap; two more children make the absent-slot op on an exchange the client has abandoned and on one whose lend has ended, and still end with `BadArg`, not `PeerClosed` or `NoArea`; each client's call answers `PeerClosed` when its server dies | step 5, its wrap, and its place before 6 to 8 |
| `area_over_limit` | a length of `PIPE_AREA_LEN_MAX + 1`, in a second child an index of `PIPE_MSG_AREAS`, in a third a count word with a bit set high above the length: the server ends with `BadArg` | the count word's checks and its decode |
| `area_server_buffer` | the server's own buffer unmapped, in its code, and read-only for a `ReadArea`: `BadBuffer` each; a fourth child makes the unmapped-buffer op on an exchange its client has abandoned and still ends with `BadBuffer`, not `PeerClosed` | step 3 and its order |
| `area_access_denied` | a server whose `PipeRequest` ceiling lacks `Area` ends with `AccessDenied` at its first area op | the right |
| `area_after_reply` | a raw-altitude server keeps the obligation's word, replies, then reads an area through it: `BadHandle` | the ledger |
| `area_after_abandon` | the client posts, then drops its claim; the server, attached to the obligation's abandoned level, wakes and reads: `PeerClosed`, and the server lives. Again with the client killed by root, the server told by root after the death | the claim-column check |
| `area_sender_dead` | the client gives its claim to root and exits; root tells the server after the death; the server's read answers `Revoked`, and nothing else ends | the sender check |

**The client's memory gone.**

| case | what it holds | red without |
|---|---|---|
| `area_client_unmapped` | below | the client's end at a copy op |
| `area_remapped` | the client lends a `Write` area over its mapping of `M`, unmaps `M` and maps it again at the same address (the case checks the address `MappingOp` reports); the server's write answers `Ok`, the bytes are in `M`, and the client exits 0 | the fresh translation: a lend that refused any change of the client's rows since the send would end a client that did nothing wrong |
| `area_remapped_readonly` | the client lends a `Write` area over its mapping of `M`, unmaps `M` and maps it again read-only at the same address; the server's write answers `NoArea`, the client ends with `BadBuffer`, and `M` is unchanged. On arm64 a second trial maps `M` again executable at another address, keeping the writable row: the same answer and end | step 9 asking for the area's direction, not only for a row; the execute walk at step 9 |
| `area_root_unmapped` | root posts to a child server lending a `Write` area, unmaps it, and tells the server; the server's write stops the machine with `ExitCode.ProcessFault`, after the line `SOS: process fault: bad buffer process={zero}` (`expect_status`, as `start_band_past` holds root's own faults) | the doom reaching root's arm |
| `area_regrant` | below | the fresh translation |
| `area_claim_given` | below | every site where the sender stops being able to end the lend, and that end ending no one |
| `area_stale_lend` | a ring slot whose last exchange's lend ended (its claim was given) carries a new message lending an area; the server's write on it answers `Ok` | the stage clearing `lend_ended` |
| `area_sender_reused` | below | the sender check, against a reused record |
| `area_flash_rodata` | S3: the client lends a `Read` area over its read-only data used in place in flash, starting at an odd address; the server reads it and checks the bytes | the data-window name, the byte path from flash |
| `area_psram` | R8: the client's area lies in a PSRAM mapping, `Read` and `Write`, aligned and odd | PSRAM as process RAM for the door |
| `area_forward` | Section 8's three steps across three processes (`delegate-3p`'s shape): the middle reads area 0, forwards the obligation with a skip, drops its claim; the far process asks the length with an op of no bytes, reads from the skip, writes area 1, replies; the client checks; the middle's kept word is `BadHandle` | forwarding |
| `area_access_denied_forwarded` | the far process's `PipeRequest` ceiling lacks `Area`, the middle's has it; the far process's read through the forwarded obligation answers `Ok` with the client's bytes | §2.7's first exception for a forwarded obligation |

Step 4's state test has no case: it is a `fatal_kernel` assertion of a state
no live obligation can name (Section 5.3), and `area_after_reply` holds the
ledger that makes it so.

**`area_client_unmapped`.** One trial per way the client's memory goes, each
on one core. In each, a client lends an area over its mapping of a `Memory`
`M`; root holds a Process handle on it and a handle on `M`. The server makes
one op that copies (`Ok`), is told the memory is gone (by root, after the act
below has answered), and makes a second op, which answers `NoArea`; the
server then makes a third, which answers `PeerClosed` (the client's teardown
dropped its claim), and lives. Root reads the client's status, `Faulted`
with `BadBuffer`, and its death record, and finds `M`'s bytes as the first
op left them. The acts:

1. the client's posting thread unmaps `M` after its `Post`, then parks on an
   Event;
2. a sibling thread unmaps `M` while the posting thread is parked in a
   `Call`;
3. root, holding the client's Mapping, unmaps it while the client is parked
   in a `Call`;
4. the client gave its Mapping to root, which unmaps it;
5. as 2, with a `Read` area and `ReadArea`;
6. a process serving its own pipe lends an area to itself, unmaps it, and
   copies: it ends with `BadBuffer` and the copy's answer is never seen (its
   own trace line after the op is absent).

Two mutants:

- **`area_client_unmapped_mutant_spare`**: the refusal answers `NoArea` and
  dooms no one. The client lives; root's status read is red.
- **`area_client_unmapped_mutant_blame_server`**: the refusal ends the server
  (`fault_process` on the caller). The server's third op never comes; red by
  its missing line and its status.

**`area_claim_given`.** The client posts lending a `Write` area and keeps
running; root holds a Process handle on it and tells the server when each
trial's act has answered. One trial per way the sender's hold on its claim
goes:

1. it gives its claim to root;
2. it carries its claim to root in a `Post`;
3. it carries its claim in a `Reply` to a request root sent it, and
4. in a `ReplyWait`;
5. it carries its claim in a `Call` that parks for room on a full ring, so
   the claim leaves at the resume;
6. it attaches the claim to its Waiter `W` consuming, and gives root `W`'s
   only entry; root later gives `W` back, and the server's second write
   still answers `NoArea`;
7. as 6, with `W` carried to root in a message;
8. as 6, with the claim attached borrowing, the claim's own entry kept;
9. it mints a sibling of `W` while `W` holds nothing and gives it to root,
   then attaches the claim to `W` consuming, then releases its own entry on
   `W`;
10. as 9, but it keeps its entry on `W`: the server's write answers `Ok`;
    the client then removes the attachment, and the server's next op answers
    `PeerClosed`;
11. as 9, but the entry it keeps is a sibling minted without
    `WaiterRight.Attach`;
12. it attaches the claim to a Waiter root created and gave it.

In every trial but 10 the server's write answers `NoArea`, the client's bytes
under the area are unchanged, the claim still resolves the reply wherever it
is, and the client lives to exit 0. Red without: trials 1 to 5 each without
its `end_lend` site (`ProcessOp.Give`, and `hold_staged` on a `Post`, a
`Reply`, a `ReplyWait` and the room-park resume); 6, 7, 9 and 11 without the
op's Waiter test or without `keep_refs` kept at the bind or the unbind; 6's
second write without the test ending the lend for good; 12 without the
creator test; 10 under a test that ended the lend at any give of a sibling.

**`area_regrant`.** The client lends a `Write` area over its mapping of a
`Memory` `M`. The server writes once (`Ok`). The client unmaps `M` and tells
root; root, holding `M`, fills it with a pattern and tells the server; the
server's second write answers `NoArea`, the client ends with `BadBuffer`, and
root finds its pattern whole. Two mutants:

- **`area_regrant_mutant_stale`**: the op keeps the translation its first op
  made and copies through it at the later ones. The second copy meets
  `copy_across`'s generation test (the unmap moved the client's generation),
  which stops the machine: red by the kernel's stop line. This holds the
  generation check live. `area_remapped` is red under it the same way. The
  mutant cannot keep a `HeldSpan` and call `current`, which heals: it
  translates again when the generation differs, which is the correct
  kernel's behaviour. It patches `kcore.span` with a forging accessor,
  `HeldSpan.as_held()`, which answers the stored translation as a
  `KernelSpan` carrying its stored generation and asks nothing, since only
  `span.saw` can build a `KernelSpan` (its fields are private); it gives
  `ExchangeArea` a `HeldSpan`, stored at the first op, and has later ops
  copy through `as_held()` in place of step 9's translation.
- **`area_regrant_mutant_stale_nogen`**: the same, with the generation test
  in `copy_across` dropped too: the second write lands in `M`, root's
  pattern is broken, and the write answers `Ok` where `NoArea` is expected.

**`area_sender_reused`.** The client posts lending a `Write` area over its
mapping of a `Memory` `M`, gives its claim to root (which ends the lend,
Section 6), and exits. Root watches the death through its Process handle on
the client, then releases that handle, so the client's record has no holder
and is reclaimed. Root then creates a process of the client's package, which
takes the freed record (a new pid, the same index) and a body of its own; the
case keeps every record below the client's occupied so the new process lands
there. Root gives it `M`, which it maps at the address the client had it at
(the same package maps `M` first on every profile), and tells the server. The
server's write answers `Revoked`, the new process reports `M`'s bytes
unchanged, and it exits 0. Three mutants:

- **drop `sender_alive`**: the lend was ended at the give, so the write
  answers `NoArea` where `Revoked` is expected;
- **drop `sender_alive` and the lend's end at a give**: the op takes `body_of`
  on the kept index, which is now the new process's, translates the client's
  address against its rows, and writes into `M` through them; the new process
  reports its bytes changed;
- **the same, with the new process not mapping `M`**: the translation finds no
  row, and the op ends the new process with `BadBuffer`, a process that lent
  nothing; red by its status. With the lend's end in place neither guard is
  reachable alone from a correct kernel, so these mutants drop both.

**`area_access_denied_forwarded`'s mutant** (`mutate`, `expect_red`,
`red_by`): **cap at the mint** (`mint_staged` intersects each carried
handle's rights with the receiver's ceiling for its kind). The far process's
read ends it with `AccessDenied` where `Ok` is expected.

**`core_area_unmap`: the unmap race, two cores.** A `core_*` case, so it boots
on riscv32 and arm64 in the gate and joins `CORE_CASES_S3`. The tick is off
and each spinning thread is alone on its core.

- Root allocates a page `M`, keeps a handle on it, and gives `M` to the client
  C, which maps it at `A`. A second page `F` is mapped in C and in the server
  S: the flag word.
- C's thread T1 (core 0) calls S with a `Write` area over `[A, 4096)` and
  parks. C's thread T2 is on core 0 too, and runs once T1 parks.
- S (core 1) takes the request and loops: `WriteArea` of one word at offset 0
  holding the op's sequence number `n`, recording the last `n` answered `Ok`;
  it stops at the first `NoArea`. After each `Ok` it reads `F`, and once it
  has read `F` = 1 the next op must answer `NoArea`.
- T2 spins until `A[0]` is at least 3 (S has made three copies: the kernel
  wrote that word for S, so T2 waits on what the other core did, not on
  time), then unmaps `A`, then sets `F` to 1.
- The first op S begins after it reads `F` = 1 began after the unmap's first
  pass, by construction: it answers `NoArea`. An op that raced the unmap may
  answer `NoArea` first, and S stops there; either way S stops at a `NoArea`,
  tells root, and root checks `M[0]` equals S's last `Ok` number (a write
  that landed after the unmap would carry a later one) and that C ended with
  `BadBuffer`. C's teardown may land while T2 waits between the unmap's two
  passes, which gives `M`'s held count back in the teardown.
- With both threads on one core and the tick off the case cannot progress
  and times out, so it never passes without both cores.

Its two mutants are `area_regrant`'s. With the stale translation alone, the
first op after the unmap stops the machine at the generation test; with the
test dropped too, the op after the flag answers `Ok` and `M[0]` carries a
number later than the last `Ok` before the unmap. Each is red every time,
since that op comes after the unmap by construction.

**`core_area_doom`: the client's end across cores.** A `core_*` case, as
above. Every ordering is a word one side stores and the other spins on in user
mode, with the tick off and each spinning thread alone on its core.

- The client C has two threads. T1, on core 0, posts to the server S with a
  `Write` area over its mapping of `M` and keeps its claim, sets the word
  `P` in C's own memory, and parks on an Event. T2, on core 1, spins until
  `P` is set, unmaps the area, sets the flag word `F` (mapped in C and in S),
  and then spins in user mode forever, never entering the kernel, storing a
  pattern into C's own memory.
- S, on core 0 once T1 parks, has taken the request; it spins in user mode
  until `F` is set, then makes its `WriteArea`: `NoArea`. The unmap had
  answered before `F` was set, so the row is gone by construction. C's user
  code is running on core 1, so the doom is deferred and core 1 is sent its
  reschedule interrupt; S's op has answered without waiting.
- At once, S makes an op of no bytes on the same exchange. It must answer
  `NoArea` (step 8's doomed test, the interrupt still in flight) or
  `PeerClosed` (core 1 has already made the end and the teardown dropped the
  claim), never `Ok`. S prints which and tells root; the case asserts only
  "not `Ok`".
- Root waits on its Process handle on C: C ends with `BadBuffer`, its teardown
  line once, its fault line once. T2's spin never ends on its own, so the
  case passes only if the deferred doom reached core 1 and ended C there.
- Root then starts a second child in the body C had, placed on core 0, which
  reports whether it ever read T2's pattern (`core_exit_sibling`'s shape,
  through `CORE_ACROSS_PKG`): it never does.

**Its red cases.**

- **`core_area_doom_mutant_nodefer`**: the doom is paid at once with C still
  on core 1 (`pay_doom` in place of `pay_or_defer`, and no reschedule
  interrupt), which tears C down under a core still running its user code.
  On riscv32 hart 1 keeps C's PMP entries until it next loads a domain, so
  T2 goes on storing its pattern into memory the second child now has, and
  the second child reads it: red by its line. On arm64 the teardown's
  `prot_clear` resets C's tables and its `tlbi aside1is` reaches core 1, so
  T2 faults at its next store and stops before the second child loads; the
  mutant runs on riscv32 only. No existing case defers a delivery-shaped doom
  to another core; this one does.
- **`core_area_doom_mutant_nodoomtest`**: step 8 without its doomed test. The
  op of no bytes answers `Ok` with the area's length while the interrupt is
  in flight: red by "not `Ok`". It is red whenever that op wins the race with
  the interrupt, which is likely, since S's two ops are back to back on its
  own core while core 1 must take the interrupt, trap and take the lock. A
  stalled host only delays core 1's entry and widens the window; the case
  passes this mutant only when core 1 has made the end first, and then
  without testing the test (`PeerClosed`). No case can hold the window open:
  it is the reschedule interrupt's flight.

The doomed test is the one guard on the deferred window. The broken path does
not also end the exchange's lend: a doom is permanent until the end it owes
is made, so the test answers every later op on this exchange and on every
other request the client has out, where a per-exchange mark would cover one.
In the window the client's own threads cannot change its rows (each syscall
they make finds the doom first), so without either guard a later op could
copy only through a row a launcher mapped into the doomed client meanwhile,
and that copy would land in memory the client then held.

## 14. Units

Each unit is landable and testable alone, in this order, on SO-260.

1. **The ABI and the send side.** `sosabi`: `PIPE_MSG_AREAS`,
   `PIPE_AREA_LEN_MAX`, `PIPE_AREA_INDEX_BITS` and their asserts,
   `PipeAreaAccess`, `PipeAreaRecord`, `PipeSendAreasRecord` and its bytes,
   the meta's access bytes, the area words in `PipeMsgRecord` and
   `WaitBuffer`, every layout assert restated as Section 4.1's formula.
   `kcore`: `send_args` and `check_areas` (the length before the rows), the
   exchange's `ExchangeArea` slots and `lend_ended`, `Post`, `Call` and the
   room-park resume storing them (the resume's larger local and its length
   assert), the stage writing every slot and clearing `lend_ended` on every
   send, the take and the delivery-as-take writing the records, the reply
   paths writing zeros; `sos`: `PipeMsg.areas` decoded. Cases: `area_meta`,
   `area_stale_slot`, `area_send_max`, every `area_send_refused_*`,
   `area_send_zero_unmapped`, `area_call_room`; the stack-peak and
   `ipc_profile` cases re-run. Red cases: each send-side row's "red without".
   Spec: §2.1's records and send checks, §2.2's record, §5.7's records.
2. **The ops and the client's end.** `PipeRequestOp.ReadArea` and
   `WriteArea`, `PipeRequestRight.Area`, `SosStatus.NoArea`, the
   `PIPE_AREA_LEN_MAX <= PREEMPT_STRIDE` assert, `pipe_area_count`, the cross
   door `copy_across` with its overlap rule and `kcore.mem`'s downward copy,
   the dispatch arm in Section 5.3's order with step 4's assertion, step 8's
   doomed test, step 9's doom (`doom_process`'s comment widened to the area
   op), the floor's two exports; optionally `copy_bytes`'s head loop. Cases:
   `area_basics`, `area_unaligned`, `area_full`, `area_overlap`, `area_query`,
   `area_server_range`, `area_over_limit`, `area_server_buffer`,
   `area_access_denied`, `area_after_reply`, `area_after_abandon`,
   `area_sender_dead`, `area_client_unmapped`, `area_remapped`,
   `area_remapped_readonly`, `area_root_unmapped`, `area_regrant`, and
   `area_stale_slot`'s ops. Red cases: `area_client_unmapped_mutant_spare` and
   `_mutant_blame_server`, `area_regrant_mutant_stale` (with its forging
   accessor in `kcore.span`) and `_stale_nogen`, and each new row's "red
   without".
   Spec: §2.1's ops and the contract, §2.2's door text, §5.7's statuses and
   faults reading, §8's end across cores, §9.
3. **The lend's end when the sender lets go, and forwarding.** `end_lend` at
   `ProcessOp.Give` of a `PipeReply` and at every `hold_staged` that carries
   one (`Post`, `Call`, `Reply`, `ReplyWait`, the room-park resume); step 8's
   `lend_ended` read and its Waiter test, which ends the lend for good;
   `WaiterSlot.keep_refs`, kept at `mint_handle` and `unbind_handle`; the far
   server's query. No kernel code for forwarding itself (the areas are the
   exchange's, and §2.7 is unchanged). Cases: `area_claim_given` (its twelve
   trials), `area_stale_lend`, `area_sender_reused`, `area_forward`,
   `area_access_denied_forwarded`. Red cases: `area_claim_given`'s per-site
   reds, `area_sender_reused`'s three mutants,
   `area_access_denied_forwarded`'s cap at the mint. Spec: §2.1's
   lifetime, claim transfer and delegation paragraphs, the obligation's "Who
   can withhold it".
4. **Two cores and the boards.** Cases: `core_area_unmap` and its two
   mutants, `core_area_doom` with `_mutant_nodefer` (riscv32) and
   `_mutant_nodoomtest`, all joining `CORE_CASES_S3`; `area_flash_rodata`
   (S3), `area_psram` (R8); the smoke lists of Section 13. No kernel code is
   expected; a case that finds a gap in unit 2's deferral or in a board's
   copy path carries its fix.
5. **The `sos` API and docs.** `PipeAreas`, `lend_read`, `lend_write`,
   `send_areas`, `post_areas`, `send_reading`, `send_writing` (with their
   split into consecutive areas and the `NoResource` refusal past
   `PIPE_MSG_AREAS` of them), `PipeRequest.read_area` and `write_area`,
   `PipeAreaInfo`; the unit 1 to 3 test packages moved from raw calls to the
   typed tier where they are not testing the raw altitude; hosted tests of
   the split; §2.5's bulk rule, §2.1's spelling note, §11.
6. **The profile case.** `area_profile` (Section 11.3), its two packages, the
   `AreaBegin`/`AreaCopied` stamps; and, if Section 7's flash or PSRAM rows
   exceed the bound, the remedy it recommends.

## 15. What M6 changes

The M6 design (revision 8) already moves paths and data by areas, on the
answers this design recommended before the rulings: at most 4096 bytes a copy
op with areas as long as a row, `NoArea` a status for every bad area, and the
client left running. Against
it, for its next revision:

**The 4 KiB area (Q2).**

- **Section 3.4's table**: `read`, `pread` and `getdents64` lend the caller's
  buffer as one `Write` area up to 4 KiB, and two adjacent halves up to
  8 KiB; `write` and `pwrite` likewise with `Read` areas. A longer `read` or
  `write` is a loop in the backend, one request per 8 KiB: a regular file's
  `read` loops until the count is met or a request answers short, and a
  pipe's or a terminal's stops after the first request that answers anything.
  `readv` and `writev` take `PIPE_MSG_AREAS` vectors a request, each vector of
  at most 4 KiB; a longer vector is split as `read` and `write` split.
- **`PIPE_BUF` atomicity holds** (4096: one area), and the gather of a
  `writev` of at most `PIPE_BUF` bytes into one buffer stays. A `write` to a
  regular file of more than 8 KiB is several requests, so two processes
  appending with `O_APPEND` can interleave at those boundaries; POSIX does not
  require more of a regular file, and Linux gives no more for a large write.
- **Section 3.6, the spawn block**, up to `ARG_MAX` (131072), no longer fits
  one area. Recommend a continuation op: `SpawnBegin` lends the block's first
  8 KiB as two areas and says the block's length; `SpawnArgs` requests lend
  the next 8 KiB each until it is all read; `SpawnGo` follows as now. The
  common spawn's block is far below 8 KiB, so it stays three requests. The
  other two answers are a `Memory` the backend allocates and carries
  (a pool handle in every POSIX process, for spawns alone), or an `ARG_MAX`
  of 8 KiB, which is above POSIX's minimum (4096) but below what musl's
  `sysconf` answers and what `find -exec +` and `xargs` size from, so toybox
  and musl would need patching.
- **Section 3.3's tables**: `Readdir` lends the caller's buffer as `read`
  does, one `Write` area up to 4 KiB and two adjacent halves up to 8 KiB; the
  backend clamps `getdents64`'s count to 8 KiB, which POSIX allows to come
  back short. The server fills the two areas as one buffer, so an entry that
  straddles the boundary is written as two ops. `Read` and `Write` as above.
- **Section 3.10's table**: `read` of 64 KiB is 8 client calls, server 24
  (16 `WriteArea`, 8 `ReplyWait`), 8 switches each way; the `posix_spawn`
  row's "one `ReadArea` per 4 KiB of the spawn block" becomes one `SpawnArgs`
  request per 8 KiB past the first.
- **`PIPE_AREA_COPY_MAX`** is `PIPE_AREA_LEN_MAX` everywhere it is named.

**Bad client memory ends the client (Q3, Q4).**

- **The backend (Section 3.4's last paragraph).** A bad pointer handed to
  `read`, `write` or any path call is lent as an area, and the send ends the
  process with `BadBuffer` before any request is made: there is no `EFAULT`
  for a buffer the process does not own. POSIX leaves the behavior of an
  invalid buffer undefined (`EFAULT` is a "may"), and the process dies as by
  `SIGSEGV` (below). The same holds when another thread of the process unmaps
  a buffer while a call that lent it is out (`munmap` racing `read`): the
  server's copy ends the process. Section 3.4's sentence "A copy that finds
  the client's memory gone answers the server `NoArea`, and the server
  answers `EFAULT`; the client is not ended" becomes: "A copy that finds the
  client's memory gone ends the client with `BadBuffer` and answers the
  server `NoArea`." The backend's own lends must stay within
  `PIPE_AREA_LEN_MAX` and use the access the call needs; a mistake there is
  the process's `BadArg` or `BadBuffer`, which M6's backend tests should hold
  with a case per call shape.
- **The servers (`nscore`, `piped`, `procd`, `ttyd`, imagefs, tmpfs).** A
  server's own bad area arguments now end it: an index or a direction the
  request did not lend, an offset or length past the area, as the meta says.
  So every server checks its offsets and lengths against the meta it got, and
  a server holding a forwarded obligation asks each slot's length with an op
  of no bytes before it trusts a forwarder's skip (`nscore`'s forwarding
  path: the far side's first op is that query, and a skip past the path is
  answered `ENAMETOOLONG` or `EINVAL` to the client, never copied). `NoArea`
  now means only "the client's lend is over through nothing the server did"
  (its claim left it, or it broke its memory and is being ended): the server
  stops copying, releases what it set aside for the request (a `piped` write's
  reserved room, a `procd` spawn's planned handles and record), and replies
  with an error it need not choose carefully, since a dying client never reads
  it. A server must not count a `NoArea` as a failure of its own or log it as
  one. `PeerClosed` and `Revoked` mean the same "drop it" as before.
- **A held request** (`piped`'s full-pipe write and empty-pipe read,
  `ttyd`'s held read): the client can break its memory while the server
  holds the obligation, and the server's eventual copy ends the client then.
  `piped` must make the copy before it commits the bytes to the pipe (copy
  into its buffer, then advance the ring), so a `NoArea` leaves the pipe as it
  was; for a read, it copies out before it consumes. Its exhaustive tests gain
  the case of a writer whose buffer is gone at the held copy.
- **`procd`** (Section 3.6's exit-status table): `Faulted` with `BadBuffer`,
  and `BadArg` for a backend bug, map to `SIGSEGV`, as a memory fault already
  does; the row reads "a memory fault, or a bad buffer or argument handed to
  the kernel". A spawn whose `SpawnBegin` or `SpawnArgs` copy answers
  `NoArea` is abandoned whole: no child is created, the planned handles are
  released, and the parent, which the kernel is ending, needs no answer; its
  own death reaches its parent through `wait4` as `SIGSEGV`.
- **`nscore`'s fake transport** (U4, hosted) models the two outcomes: a
  server's out-of-range op is a test failure (the kernel would end the
  server), and a client's broken area is a `NoArea` with the client marked
  ended.
- **The M6 cases** that expected `EFAULT` from a bad pointer expect the
  process's death with `SIGSEGV` instead; a case per server that a `NoArea`
  mid-request leaves its state whole (`piped`'s ring, `procd`'s table).

**Forwarding (Q5).** Nothing changes: the ruling keeps §2.7, so a forwarded
obligation keeps `Area`, and Section 6.5's authority text gains the sentence
that a launcher keeping a server out of client memory narrows every server
that could forward to it (in M6, `namespaced`'s and every mount's ceilings
are the POSIX trusted base's anyway).

**Already in M6 and unchanged**: the window and K4 are gone, paths
ride as `Read` areas forwarded with a skip, `nsproto`'s tables take areas,
`piped` copies by area ops, and M6's units U6 to U10, U12, U13 and U15 depend
on this design's units 1 to 3, `namespaced` (U6) on unit 3.

## 16. The owner's rulings

1. **The shape: two areas in total, either kind, any mix.** *Ruled as
   recommended.* `PIPE_MSG_AREAS` = 2, one constant; Section 2.1 says what
   raising it costs, and nothing else names the count.
2. **The limit: 4 KiB an area, not a copy op.** *Ruled against the
   recommendation.* `PIPE_AREA_LEN_MAX` = 4096; a longer area is the sender's
   `BadArg` at the send, and a copy op, lying in one area, is bounded by it
   (Sections 3, 4.3, 5.3, 7).
3. **Bad client memory: the client dies with a fault and the server gets an
   error.** *Ruled.* At the send, a bad or too-long area ends the sender and
   nothing is delivered (Section 4.3). The server's own bad arguments end the
   server: the index, the length, its buffer, and a range the area does not
   hold for the op's direction, which the meta tells it; an op of no bytes at
   offset 0 is the query and never faults on what was lent (Section 5.3).
4. **The client's memory gone at a copy op.** *Ruled.* The client is ended
   with `BadBuffer` by a delivery's doom (paid at the next switch point,
   deferred to the other core while that core runs the client), the server's
   op answers `NoArea`, and so does every later op on the client's requests
   while it is owed that end (Sections 5.3, 6). For root the end stops the
   machine, as root's bad buffer at a syscall does. `NoArea` means only that
   the lend is over through nothing the server did. A client that died, was
   killed or let its claim go is no one's error: `Revoked` or `PeerClosed`,
   or `NoArea` for a claim it can no longer let go of, and nothing ends.
5. **A forwarded obligation's `Area` right.** *Ruled (a).* §2.7's first
   exception stands for every received handle, so a forwarded obligation keeps
   the rights it was minted with, `Area` included: `Area`, like `Sender`, is
   bounded only by the ceiling of the process that took the request, and a
   launcher that must keep a server out of client memory narrows every server
   that could forward to it (Section 8). `area_access_denied_forwarded` holds
   it, red under a cap at the mint.

No new questions. These points the rulings left open are settled from the
code, for the owner's eye:

- an op of no bytes never faults on the meta (Section 5.3);
- a claim the sender can no longer let go of ends the lend with `NoArea` and
  ends no one; through a Waiter, that is asked at every op, and a Waiter the
  sender did not create never carries a lend (Section 6);
- the death record of a client ended for its area is a late door's, `Fault`
  with `BadBuffer`, naming neither the server nor the area (Section 6);
- a sender already owed an end answers `NoArea` at every op, so no server
  copies into a process that is ending (Section 5.3);
- root's lent memory gone stops the machine, the faults ruling applied to
  root as at its own syscalls (Section 6).
