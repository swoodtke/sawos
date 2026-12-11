# Message areas: memory a request lends its server

Design for the owner's review, revision 2. Nothing here is built and nothing
in the tree was changed. Section 16 lists the decisions that need a ruling,
each with a recommendation. Names that SO-260 brings and the tree does not
yet have are marked "(SO-260)" where the text first leans on them; Section 9
says what the design needs with SO-260 and without it.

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
  is written or the claim is abandoned, and only while the claim stays the
  sender's: a claim given or carried away clears the areas, so the sender can
  always end its lend by dropping its claim. The client promises the bytes
  stay where they are until then, as with DMA. A copy that finds them gone
  answers the server `NoArea` and leaves the client alone.
- **Concurrency.** Rows change only under the kernel lock, which an op holds
  from entry to exit, and the area copy takes no preemption point. So within
  one op the client's map cannot change, and across ops nothing is kept: every
  op translates again, and a range that was unmapped and given to a third
  process is never reached. One op is at most `PREEMPT_STRIDE` byte moves, the
  bound the loader's strided copy already holds between its points.
- **Overlap is defined.** When the two ranges name the same bytes (a `Memory`
  mapped by both processes, or a process serving itself), the copy is a
  memmove: the kernel compares the two ranges it already holds and copies
  backward when it must.
- **Forwarding** is free. Areas belong to the exchange, and a forwarded
  obligation names the same exchange, so a server down the chain reads the
  client's path or writes its buffer directly. No narrowing in v1. Whether a
  forwarded obligation's `Area` right is capped by the receiver's ceiling is
  an owner question (Q5).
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
masked stretch, at most a stride of byte moves, which is the bound
`kcore.preempt` states for a masked stretch (Section 7 holds the byte path
and the slower memories to it). If the stride is ever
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

/// The low bits of an area op's count word that name the area; the length
/// is the rest of the word (`pipe_area_count`).
public static PIPE_AREA_INDEX_BITS: Int = 2

static_assert(PIPE_MSG_AREAS <= (1 << PIPE_AREA_INDEX_BITS),
              "every area index must fit the count word's index bits")
static_assert((PIPE_AREA_COPY_MAX as UInt)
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
/// address space. An absent slot, every slot of a message that lends
/// nothing, and every slot of a reply read 0.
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
written as zeros: a few stores on every take, resolve and message delivery.
On the send, a plain record is copied in as today, and the stage writes the
exchange's access byte and both length words (Section 6), three stores.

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
    /// dropped or given away. The kernel holds nothing in place: a copy that
    /// finds the bytes gone fails for the server, which answers as its
    /// protocol says.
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
validation happens before anything is unbound). `Post` and `Call` share
`send_args`, so each refusal is the same on both:

| question, in order | answer |
|---|---|
| `access` is 0, 1 or 2 | else `BadArg` |
| an empty slot (`access` 0) has address and length 0 | else `BadArg` |
| a slot of length 0 | accepted; its address is not looked at (a buffer of no bytes, §2.2) |
| a `Read` area lies whole in one non-device row that permits read | else `BadBuffer` |
| a `Write` area lies whole in one non-device row that permits write | else `BadBuffer` |
| no byte of the area is granted by a row that permits execute (either access) | else `BadBuffer` |
| no alignment | an area is bytes; `BadAlign` is never its answer |

The last four are the buffer rule (§2.2) asked with no alignment:
`GrantRecord.is_buffer(va, bytes, need)` (SO-260), or today
`translate_user(p, va, bytes, need)`, which asks no alignment either (the
alignment test is `copy_in`'s and `copy_out`'s own). They cover overflow: a
range whose end wraps lies in no row, since a row holds `bytes <= top - va`.
They cover a range that runs out of one row into the next, adjacent or not,
since the whole range must lie in one row, and a device row, which is never a
candidate. They cover W^X by the walk every door takes: a row that permits
execute and grants any byte of the range refuses it, whichever row the range
lies in and whatever address the executable view is at. Today
`translate_user` runs that walk (`grants_execute`) on every translation;
SO-260's `buffer_row` skips it when its executable summary (`exec_alias`,
SO-260) says no such pair of rows exists, with the same answer. So a client
cannot lend its code to be read, which on the ESP32-S3 would be a kernel byte
load in the instruction window, nor lend a writable view of executable bytes
to be written.

The checked areas go into the exchange at the stage (Section 6) as plain
numbers: the user address, the length, and two access bits per area in the
exchange's free pad byte. Nothing is translated for keeping.

**A `Call` that parks for room** keeps its record's address and length, as
today, and the resume reads it again (`resume_call_room`). Two things change
there:

- **The resume's local is the larger record.** Today the resume declares a
  `PipeSendRecord` and copies `call_len` bytes into it, which is safe only
  because `send_args` accepts the plain length alone. With the longer record
  that copy would write 48 / 96 bytes into a 24 / 48-byte local, a kernel stack
  overwrite whose bytes the client chose. The resume therefore branches on
  `call_len` and copies into a local `PipeSendAreasRecord` (the plain record
  is its `msg` prefix, so one local serves both lengths), and it holds
  `call_len` to the local:

  ```saw
  static_assert(sizeof<PipeSendAreasRecord>() >= sizeof<PipeSendRecord>(),
                "the resume's local holds either send record")
  // In resume_call_room, before the copy:
  let len = threads().at(t).call_len
  if len != (pipe_send_record_bytes() as UInt)
     && len != (pipe_send_areas_record_bytes() as UInt) {
      fatal_kernel("a parked call's record length is not a send record's", len)
  }
  ```

  The call checked the length, so the assert never fires in a correct
  kernel; it is there because a wrong length here is a stack write. On SO-260
  the held span the call keeps for its record (`call_args`) is made at the
  record's own length, `call_len`, and not at the plain record's size, so
  `HeldSpan.current` answers a span of the length the resume copies.
- **The areas are asked again.** The record may have been rewritten by a
  sibling, or an area unmapped, during the room park, so the resume asks the
  area questions again, in the call's order (record, length, body, areas,
  then the connection). A failure is owed to the process at its next switch
  point (`doom_process`, `BadArg` for an access word rewritten to 3,
  `BadBuffer` for an area gone), as a body that is gone at the resume is
  today. Nothing is staged and nothing about the areas is kept.

## 5. The receive side

### 5.1 What the server learns

Every record a request arrives in (the `Take` record, and a wait record of tag
`Message`) carries, for each area slot, its access byte in the packed meta and
its length in the area region. An absent slot reads access 0 and length 0, and
so does every slot of a reply: the stage writes both length words on every
send (Section 6), so a ring slot that last held a message with areas never
shows its lengths to the next message. In `sos`, `PipeMsg` gains:

```saw
public struct PipeAreaInfo {
    public access: PipeAreaAccess,
    public len: UInt,
}
// PipeMsg.areas: [PipeAreaInfo; PIPE_MSG_AREAS]
```

A server that receives an obligation as a carried handle (forwarding, Section
8) did not receive its meta. It asks with a zero-length op: the value is the
slot's length, 0 for an `Absent` slot, and the status says whether a present
area holds that direction (Section 5.3).

### 5.2 The two ops

| op | on | right | arg0 | arg1 | arg2 | value |
|---|---|---|---|---|---|---|
| `PipeRequestOp.ReadArea` (3) | the obligation | `PipeRequestRight.Area` | offset in the area | the caller's destination | count word | the area's length |
| `PipeRequestOp.WriteArea` (4) | the obligation | `PipeRequestRight.Area` | offset in the area | the caller's source | count word | the area's length |

An op takes three argument registers (§5.7) and this one has four things to
say, so the area index rides the count word's low `PIPE_AREA_INDEX_BITS` bits
and the length the rest, written by `sosabi`'s `pipe_area_count(area, len)`
(Section 4.1), the way a handle word packs a generation and an index. The
kernel decodes it with a mask and a shift:

```saw
let area = (count & ((1 << PIPE_AREA_INDEX_BITS) - 1)) as Int
let len = count >> PIPE_AREA_INDEX_BITS
if area >= PIPE_MSG_AREAS || len > (PIPE_AREA_COPY_MAX as UInt) {
    fault_process(p, FaultReason.BadArg)
}
```

so a stray bit high in the word lands in the length and is the length's
`BadArg`, and an index past `PIPE_MSG_AREAS` (2 or 3, which the two bits can
spell) is the index's. The two asserts of Section 4.1 keep the packing honest
if either constant grows. The other choice, an argument record through the
copy-in funnel, costs a translation and a copy per op for no gain.

`PipeRequestRight.Area` (`1 << 11`) joins `pipe_request_rights()`. An
obligation minted at a take or a delivery is capped by the taker's
`PipeRequest` ceiling (§2.7), so a launcher that narrows a server's ceiling
keeps it out of the memory of the clients whose requests it takes, as
`Sender` keeps it from naming them. Whether that also binds a server that
receives a forwarded obligation is question 5.

The floor exports `sos_pipe_request_read_area(handle, area, offset, dst, len,
value_out)` and `sos_pipe_request_write_area(...)`, which pack the count word;
`PipeRequest.read_area(area: Int, offset: UInt, into: &var [UInt8])` and
`write_area(area: Int, offset: UInt, from: &[UInt8])` are the typed forms,
each `Result<UInt, SosStatus>`, 1:1 with the op.

### 5.3 The checks, in the order they are decided

**The rule.** What the server can judge from its own arguments alone is a
fault; what needs the client's meta is a status. The index against
`PIPE_MSG_AREAS`, the length against `PIPE_AREA_COPY_MAX` and the server's own
buffer are judged from the server's arguments alone. Whether the slot it names
holds an area, of which access, and whether the offset and length fit inside
it need the client's meta, which a forwarded obligation's holder never saw, so
those answer statuses even though the offset and the index are numbers the
server wrote.

1. **Dispatch** (§3's order): a word that names nothing is `BadHandle`, a
   handle without `PipeRequestRight.Area` is `AccessDenied`. Faults.
2. **The count word**, decoded by mask and shift (Section 5.2): an index of
   `PIPE_MSG_AREAS` or more, or a length above `PIPE_AREA_COPY_MAX`, is
   `BadArg`. Fault.
3. **The caller's own buffer**, when the length is not zero: the buffer rule
   for the caller's direction (`DEST` for `ReadArea`, `SOURCE` for
   `WriteArea`, SO-260's names), with no alignment. `BadBuffer`. Fault. It is
   asked before the exchange, as `Take` asks about its record before the ring,
   so a bad buffer is the caller's fault whatever the exchange's state, an
   abandoned exchange included.
4. **The exchange.** An exchange in any state but `Taken` is the kernel's own
   error, `fatal_kernel`: an obligation is minted as the exchange becomes
   `Taken`, the op that leaves `Taken` (`Reply`, `ReplyWait`) consumes the
   obligation's one name, and `Mint` is absent from `pipe_request_rights()`,
   so no live obligation names an exchange in another state. A word kept
   after the reply is `BadHandle` at step 1 and never reaches here. The claim
   column at zero, the client having abandoned the request, answers
   `PeerClosed`.
5. **The sender**: not alive (`sender_alive`: the record at the kept index is
   live and holds the kept pid) answers `Revoked`, the word every op acting on
   a `Gone` process answers, and the word `PipeRequestOp.Sender` already gives
   for a dead sender. It is reached only when the claim outlived its sender
   in another process's hands, which clears the access (Section 6), so it
   answers before step 6 would.
6. **The area.** An `Absent` slot (never lent, or cleared when its claim
   was given or carried away, Section 6) is an area of length 0 with no
   access: its length reads 0 whatever the exchange's length word holds, an
   op of no bytes at offset 0 on it answers `Ok` with value 0, and any other
   op on it answers `NoArea`. On a present slot, an access other than the
   op's (`Read` for `ReadArea`, `Write` for `WriteArea`), an offset past the
   area's length, or a length that runs past it (`len > area.len - offset`,
   written so it cannot wrap) answers `NoArea`. The value of every answer
   from this step on is the slot's length.
7. **The sender's memory now**, when the length is not zero: the buffer rule
   asked of `[area.addr + offset, len)` against the sender's rows as they are
   at this op, for the area's direction. A refusal answers `NoArea`, and the
   sender is not ended (Section 6).
8. **The copy**: through the new cross door (Section 9), forward or backward
   as the two ranges require (Section 5.5). The value is the area's length.

A zero-length op asks 1, 2 and 4 to 6 and copies nothing, which makes it the
query Section 5.1 promises: `Ok` with the length for a present area of the
op's access, `Ok` with 0 for an `Absent` slot, `NoArea` for a present area of
the other access.

**Why statuses for the client's side.** A server whose protocol check has a
hole would otherwise be ended by any client that lends the wrong shape, which
turns one server bug into a remote kill; as a status it is an `EFAULT` or
`EINVAL` back to that client. Question 3 asks the owner to confirm this
reading of the faults ruling.

**The new status** is `SosStatus.NoArea` (16): "the request has no area that
holds this copy". One status for a wrong direction, an absent slot asked for
bytes, a range
past the area and the client's memory gone, because a server answers them all
the same way (the client lent what it did not have) and the meta already tells
the first three apart for a server that cares.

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
  as `reply` derives it (§2.1), and step 4 reads the column at every op, so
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
text and two compares an op. **Chosen** over leaving the result unspecified,
because the cost is that small and a defined copy leaves no case, test or
protocol that has to say what an overlapping copy produced.

## 6. Lifetime

**Areas live with the exchange, while the claim is the sender's.** They are
set at the stage, by `Post`, by `Call`, or at a room-parked call's resume, and
they are usable while the exchange is `Taken`, its claim is live and still
the sender's, and the sender is live. They end at whichever comes first:

- **The reply.** `Reply` or `ReplyWait` moves the exchange to `Replied`; the
  obligation's one name is gone with it. The reply's own stamp rewrites the
  exchange's sender fields to the replier, which is harmless because no op
  reads them for areas after `Taken`.
- **Abandonment.** The client drops its claim (the TELL idiom included), its
  last attachment of the claim goes, or it dies; the claim column reaches zero.
  So a TELL lends nothing usable: an area needs the claim held until the reply,
  and a client that drops a claim may reuse its buffer at once.
- **The claim leaves the sender.** A claim is transferable, and a lend the
  sender cannot end would keep copying whatever the sender later keeps at
  those addresses. So the kernel clears the exchange's area access, every slot
  to `Absent`, when the claim moves out of the sender's hands:
  - `ProcessOp.Give` of a `PipeReply` handle;
  - a `PipeReply` carried in a message, at the post that takes it from the
    sender (`hold_staged`), whether or not the message is ever taken;
  - `ProcessOp.Give`, or carrying in a message, of a Waiter that holds the
    claim in an attachment, borrowing or consuming: whoever holds that Waiter
    holds the claim, and the sender can no longer remove the attachment. The
    give walks the Waiter's attachments, a scan bounded by its attachment
    list, and clears the exchange of each claim among them.

  Clearing is one byte store per claim, under the lock, and later ops answer
  `NoArea` (step 6). The claim itself goes on working: its holder resolves or
  waits for the reply as before. A wakeable park's claim cannot move (§2.1:
  giving or carrying it is `BadState`), and a plain fused call's claim is the
  parked thread's and has no handle, so neither needs the rule. Clearing
  rather than refusing the give keeps every existing use of a transferable
  claim working, the TELL handed to a helper and the claim collected by a
  supervisor among them.
- **The sender's death** while another process holds the claim. That claim
  was given or carried, so its areas were already cleared; `Revoked` answers
  first (step 5).

**The stage writes every area field a delivery reads, on every send.** The
access byte and both length words are written at each stage, zero for a
plain record and for an absent slot, so a ring slot that last held a message
with areas never hands its lengths or accesses to the next message. The two
user addresses are written only for present slots: nothing reads an address
whose access is `Absent`.

**The contract, and what breaking it costs.** `send` returns a claim, and a
`post` caller runs on while the request is out, so the bytes under an area may
be changed, unmapped or given away by the client's own threads. The contract
is DMA's: the client keeps an area's bytes mapped, with the access it lent,
and leaves a `Write` area alone, until the exchange ends. The client can
always end it: it holds the claim, since giving the claim away ends the lend,
and dropping the claim abandons the exchange. The kernel holds nothing in
place to enforce the contract. Every op translates the area afresh against the
client's rows at that moment (Section 7), so:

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
on the server's schedule, possibly in a far server down a chain, and the client
may be running on another core or parked in the very `Call`. Ending it would
let a server time a kill against a client whose sibling unmapped a buffer. A
POSIX `read` into a buffer another thread unmapped answers `EFAULT`, which is
what `NoArea` lets the server send. This is safe only together with the clear
above: without it, a client that had given its claim away could not end a lend
that goes on copying whatever it later keeps at those addresses. Question 4
asks the owner to confirm the exception.

## 7. Concurrency

riscv32 runs two harts and the S3 two cores. The hazard is a copy reaching
memory that has been freed from the client and re-granted to a third process:
an information leak for a `ReadArea`, a corruption for a `WriteArea`.

**How the client's map is held for one copy: the kernel lock.** Every kernel
entry takes it and every exit gives it back (§9b). A grant row changes only
through the grant record's mutators, only in an op or a teardown, so only under
the lock. An area op translates the client's range and copies through the
translation inside one hold of the lock, and takes no preemption point
between (Section 3). So for the length of one op the client's rows cannot
change: a sibling thread's `unmap` on the other core waits at the lock until
the op is done, and the op either copied before the unmap or meets the unmap's
result. A process teardown is also under the lock.

**Nothing is held across ops.** The exchange keeps user addresses, never a
translation, and each op translates again, so a range unmapped between two ops
is refused at the second, and a range re-granted to a third process is never
reached through the client's rows: the client no longer has a row there.
`sender_alive` comes before the translation because of process records: a
dead client's record is reclaimed once no handle holds it, and the next
process created can take the same record (a new pid, the same index), with a
body of its own. `body_of` on the kept index would then answer the new
process's body, and a translation against its rows would be one against the
wrong process's memory. The pid kept beside the index is what tells the two
apart.

**The other two candidates, and why not.**

- **A pin on the rows** (count the areas over a row and refuse or defer its
  unmap): a counter per row, a new refusal at `unmap` the client cannot
  always predict, and a launcher's revoke of a child's mapping blocked by
  the child's own requests. It buys nothing the fresh translation does not.
- **The map generation the spans carry** (keep a `HeldSpan` (SO-260) per area
  and reuse its translation while the generation stands): correct, since the
  generation moves at every mutator and never repeats for a body, but it
  saves one row walk (at most `MAX_GRANT_ROWS` rows, about 100 instructions)
  per op beside a 4 KiB copy of about 5,000, and costs 24 or 40 bytes per
  area in every exchange, three times the area's own size: 3 KiB on the S3.
  The generation is still used, as SO-260 uses it: the cross door compares
  each span's generation with its record's and stops the machine on a
  difference, which turns "no mutator runs between the check and the copy"
  from an audit into a check. `core_area_unmap`'s mutants hold that check
  live (Section 13).

**The latency bound.** `kcore.preempt` states the bound on a masked stretch:
"a stride's worth of byte moves bounds the masked latency". An area op takes
no point, and `kcore` asserts `PIPE_AREA_COPY_MAX <= PREEMPT_STRIDE`, so one
op is at most `PREEMPT_STRIDE` byte moves, and fewer word moves when both
ranges are word-aligned. The bound is held against the byte loop, not
against `long_copy`'s word path: an area op at odd addresses takes the byte
path, four times the word path, and the stride the kernel already runs as
bytes is `long_zero`'s (`zero_bytes` stores a byte an iteration). Against
that, the byte-path area op is about the same window, a little longer: a load
and a store per byte where `zero_bytes` makes a store, plus the trap and the
checks, a few hundred instructions. Interrupts are masked in the kernel and
taken from user mode only (§9b), so the op is one masked stretch on its core,
and the other core, if it traps meanwhile, waits at the lock for it.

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

The SRAM rows are the stride of byte moves the kernel already takes between
two points, a little longer on the byte path as above, so they add no new
worst case; they make it more frequent. The flash and PSRAM rows are where
the bound may not hold: their cache fills happen inside the masked window.
The flash row is the ordinary `write(fd, "literal", n)`, whose literal is
read-only data used in place. The loader also reads a child's writable
segments out of the image in flash on the S3, and writes PSRAM regions on the
R8, but nothing has measured those either, so `area_profile` times a 4 KiB op
over each, beside the SRAM one and beside a stride of `long_zero`.

**If the flash or PSRAM row exceeds the bound** (a stride of SRAM byte moves,
as `area_profile` measures it beside them), one of two remedies, chosen when
the numbers are in:

- **A smaller per-op limit on that board.** `PIPE_AREA_COPY_MAX` becomes a
  number the board's profile sets (1 KiB, say, on the S3), still published,
  so a server judges it from its own arguments as before. A limit that varied
  by row could not be: the server cannot see which row the client's area lies
  in, so a per-row limit would turn a server's own length into a status.
- **A preemption point per stride of slow moves.** The area copy goes through
  a pointed mover, as `long_copy` does, with a stride shortened on a board
  whose slow rows need it. Points keep the lock (§9b) and no delivery changes
  a grant row, so the translation holds across a point; the placement
  sentence is that the two ranges are user bytes no interrupt path reads as
  state. The op still copies whole and answers once, so the server sees no
  difference.

The first keeps the op's masked stretch short by moving less; the second
keeps the published limit and pays a point per stride. The design recommends
the second if a remedy is needed at all, since it touches no ABI.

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
the obligation, not the claim, so it does not clear the areas (Section 6). So
in M6:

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

**Rights on a forwarded obligation.** The obligation carries the rights it was
minted with, capped by the first taker's ceiling. Today a handle received in a
message is not capped again (§2.7's first exception), so a far server whose
`PipeRequest` ceiling lacks `Area` can still copy through a forwarded
obligation that carries it. Question 5 puts the two answers to the owner:

- **(a)** keep §2.7's rule, and state that the `Area` right, like `Sender`, is
  bounded only by the ceiling of the process that took the request: a launcher
  that must keep a server out of client memory narrows every server that could
  forward to it, or gives it no connection on which forwarded obligations
  arrive;
- **(b)** cap a handle carried in a message by the receiver's ceiling for its
  kind at the mint (`mint_staged`), so every server is bounded by its own
  ceiling whatever reaches it. That is a general change to §2.7 for every
  kind a message carries, not only obligations: a `Memory` or `Pool` carried
  to a process whose ceiling lacks `Physical` arrives without it, and a sender
  can no longer hand over more than the receiver's launcher allowed. A give
  (`ProcessOp.Give`) and a boot record keep the first exception under (b) as
  written; whether they should follow is part of the ruling.

The lead leans to (b). The case `area_access_denied_forwarded` (Section 13)
is written for either answer.

**No narrowing in v1.** A forwarder cannot shrink or drop an area before it
sends the obligation on, so the far server can read the whole path, the prefix
included. That gives it nothing it could not be told: whoever holds the
obligation already answers the client. The later form, if a protocol needs to
hide part of an area, is `PipeRequestOp.NarrowArea(area, offset, len)`: a
monotonic rewrite of the area's two words on the exchange, safe because the
obligation has one name. It is reserved and not designed further here.

## 9. Typed spans: with SO-260 and without

SO-260 brings `UserAddr`, `KernelSpan`, `HeldSpan`, `GrantRecord` with its
`checked`, `is_buffer` and `buffer_row`, the executable summary `exec_alias`,
the direction constants `DEST`, `SOURCE` and `SOURCE_DEST`, and
`generation_of`. None is in the tree yet. Under the SO-260 ruling a span
carries the generation it was made at and the doors compare it with its
record's themselves, so a door takes spans alone.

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
  // In `ReadArea`, after the checks of Section 5.3 (a sketch):
  let mine = try processes().at(b).grants.checked(UserAddr(word: buf), len,
                                                  DEST, align: 1)
      catch { fault_process(p, error) }
  let theirs = try processes().at(sb).grants.checked(area.user.plus(offset),
                                                     len, SOURCE, align: 1)
      catch { return op_status(SosStatus.NoArea) }
  copy_across(&mine, &theirs)
  ```

- One new door in `kcore.span`, beside `copy_out` and `copy_in`:

  ```saw
  /// Copy `from`'s bytes into `to`: the door between two processes' memory,
  /// or two places in one. `to` was checked for writing and `from` for
  /// reading, and the two are one length; each span's generation is held to
  /// its record's, as at `copy_out`, and a difference stops the machine. When
  /// the two overlap the copy runs from the top down where it must, so the
  /// destination ends with the bytes the source held.
  public(package) func copy_across(to: &KernelSpan, from: &KernelSpan) unsafe
  ```

  It is the doors' audit grown by one site, not a second rule: it reaches only
  bytes two checks passed.

**If SO-260 does not land first:** the send check is `translate_user(p, va,
len, need)` (which has no alignment question; `copy_in`'s and `copy_out`'s
alignment is their own, and it runs the executable walk on every call), the
exchange keeps a plain `UInt` address, and the door is
`kcore.process.copy_across(dst_p, dst_va, src_p, src_va, bytes)`, which makes
both translations and the copy itself, with the same order of checks and the
same overlap rule, and has no generation to compare. Rebasing onto SO-260
later turns it into the span door above. Units 1 and 2 touch `dispatch.saw`,
`refs.saw` and `process.saw`, which SO-260 rewrites heavily, so building them
before SO-260 lands buys a large rebase; recommend scheduling them after it.

## 10. The flat tier, the Xtensa boards, and alignment

- **The flat tier** disclaims memory protection and keeps the syscall-path
  checks (§5b.1). Every check here is a syscall-path check against the grant
  record, which the flat tier keeps as every tier does, so the area checks
  hold on it unchanged and the area cases run on `riscv32-flat` (none asserts
  a hardware denial).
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
longer send record on the send paths and at the room park's resume (+24 / +48
bytes) and by the two area words in each delivery prefix (+8 / +16); unit 1's
stack-peak cases re-measure it.

**Text**, estimated: the send check, the resume's re-check, the clear at a
claim's give or carry and the Waiter walk, the op with its checks, the cross
door and the downward copy loop, about 1.4 KiB on riscv32 (compressed),
1.5 KiB on Xtensa (in flash), 2.3 KiB on arm64. The runner's image-size report
prints the real numbers. The area op joins no hot group in v1: it stays in
flash on the S3, costing speed only, and the profile case says whether it
should join `pipes`.

### 11.3 The case that measures it

`area_profile`, on the shape of `ipc_profile` and `syscall_profile`: a client
and a server (`tests/area-profile-client`, `tests/area-profile-server`) make
37 4 KiB reads each way, by an area, through a window (a `Memory` mapped in
both, the server copying into it and the client out of it) and through
128-byte bodies, and one 64 KiB read by sixteen area ops; the client reads the
cycle counter around each and prints minimum, median and maximum per way.
For Section 7's latency rows it also times one 4 KiB area op over each kind of
memory the board has, word-aligned and on the byte path: SRAM to SRAM; on the
S3 a `Read` area over the client's read-only data used in place in flash; on
the R8 an area in PSRAM, each direction; and beside them one stride of the
loader's `long_copy`, from the image in flash, as the window the bound is held
to. With the `prof` key's stamps it adds `AreaBegin` and `AreaCopied` stamps to
the op (behind `hal.PROF_STAMPS`, folding away with the key off), so the
masked stretch is read off the kernel's own table. It is `board_only` on the
S3, the R8 and the ESP32 for cycles and runs under the emulator with `icount`
for instructions, as `syscall_profile` does; nothing in it is asserted.
`ipc_profile`, unchanged, shows what the plain path pays: the two zero words
in the delivery prefix and the stage's three stores.

## 12. The spec

### 12.1 Sections that change

- **§2.1**: the model's bulk-data bullet; a new paragraph block, "Areas",
  after "Messages carry handles"; the message record's layout (the area
  words); the op list (`ReadArea`, `WriteArea`); the delegation example (a
  forwarded obligation carries its areas); the transfer rule for claims (a
  claim given or carried clears its exchange's areas).
- **§2.2**: the wait record's regions (the area words between the handle
  region and the sender, and the published prefix sizes); "What every copy
  door keeps true" (the cross door, its overlap rule, and the one refusal that
  does not end the process whose memory it refused); the buffer rule (an area
  and an area op's buffer are byte buffers, the alignment rule's second
  exception).
- **§2.5**: the bulk-data rule beside "Sendable over pipes".
- **§2.7**: under question 5's answer (b), the first exception of "Rights
  ceilings" narrows: a handle carried in a message is capped by the
  receiver's ceiling. Under (a), the obligation paragraph of §2.1 says the
  `Area` right is bounded by the first taker's ceiling only.
- **§3**: `PipeRequestRight.Area` in the obligation's rights.
- **§5.7**: the statuses (`NoArea`, 16); "Two copy funnels" becomes the doors
  and the cross door; "Pipe messages travel in records" (the longer send
  record for `Post` and `Call`, and the resume's re-read of either length;
  the count word of the area ops, `PIPE_AREA_INDEX_BITS`); the faults ruling
  gains its reading for the area ops (fault from the caller's own arguments,
  status from the sender's meta).
- **§9**: "What takes no point" names the area copy, bounded at one stride of
  byte moves.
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
>   A `Call` that parks for room reads its record again at the resume, at the
>   length it was given, and asks the area questions again.
> - **What the server learns.** The record a request arrives in carries each
>   area's access (a byte of the packed meta) and its length (a word of the
>   area region, after the handle words). An absent slot, and every slot of a
>   reply, reads access 0 and length 0.
> - **The ops.** `PipeRequestOp.ReadArea` copies from an area into the
>   caller's memory and `PipeRequestOp.WriteArea` from the caller's memory
>   into an area, each gated by `PipeRequestRight.Area`, each taking the
>   offset in the area, the caller's buffer, and a count word holding the
>   area's index in its low `PIPE_AREA_INDEX_BITS` bits and the length above
>   them (`pipe_area_count`). Each answers the slot's length, 0 for a slot
>   that lends nothing, so an op of no bytes asks whether there is an area for
>   that direction and how long it is. What the caller can judge from its
>   own arguments alone is a fault: an index of `PIPE_MSG_AREAS` or more or a
>   length above `PIPE_AREA_COPY_MAX` is `BadArg`, and the caller's buffer is
>   held to the buffer rule with no alignment (`BadBuffer`). What needs the
>   sender's meta is a status, so no sender can end a server by what it lends,
>   and a server holding a forwarded obligation, which never saw the meta, is
>   as safe as the first. In order: an abandoned claim answers `PeerClosed`; a
>   dead sender `Revoked`; a slot with no area of the op's access asked for
>   bytes, or an offset and length that do not fit the area, `NoArea`; and so
>   does a range the sender's rows no longer grant for that access. When the
>   area and the caller's buffer name the same bytes the copy is a memmove:
>   the destination ends with what the source held.
> - **Areas live with the exchange, while the claim is the sender's.** They
>   are usable while the exchange awaits its reply with a live claim, still
>   the sender's, and a live sender, and end with no act of their own at the
>   reply, at the claim's abandonment, or at the sender's death. A claim given
>   (`ProcessOp.Give`) or carried in a message, or a Waiter given or carried
>   with the claim attached to it, clears its exchange's areas, since the
>   sender could no longer end the lend by dropping its claim; the claim goes
>   on working. A TELL therefore lends nothing a server can use. The sender
>   keeps an area's bytes mapped with the access it lent, and leaves a `Write`
>   area alone, until the exchange ends, as a buffer lent to a device is kept.
>   The kernel holds nothing in place: each op translates the area again
>   against the sender's rows as they are at that op, under the kernel lock,
>   with no preemption point before the copy is done (§9b), so it copies only
>   memory the sender holds at that moment and never memory an unmap has given
>   to another process. Bytes no longer granted answer the server `NoArea`,
>   and the sender is not ended: the op is the server's, and the sender may be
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
gate unless its row says otherwise. The riscv32-flat smoke links them all and
boots `area_basics` and `area_regrant`; the S3 smoke boots `area_basics`,
`area_unaligned`, `area_flash_rodata` and the two-core case; the R8 boots
`area_psram`; the ESP32 smoke boots `area_basics`. None asserts a value that
depends on host time; every ordering below is a message, a death, an Event or
a word the other side writes.

**The send side.** Each `area_send_refused_*` case runs twice, its refusal
made by a `Post` and by a `Call`, and holds that the sender ends with the
named fault and nothing is staged (the server's ring stays empty).

| case | what it holds | red without |
|---|---|---|
| `area_meta` | a `Post` and a `Call` lending a `Read` and a `Write` area; the server sees each access and length in the take record and in a delivery-as-take record; a reply record carries zeros | the stage, the records |
| `area_stale_slot` | one ring slot (the ring's first, free again after each settle) carries in turn a message lending two areas, a plain message, and a message lending area 0 only; each exchange is replied to before the next is sent; the second reads access 0 and length 0 in both slots of its take record, and the server's zero-length op on either slot answers 0; the third reads length 0 in slot 1, in the record and by the op | the stage writing both length words on every send |
| `area_send_refused_unmapped` | a `Read` area at an address no row holds: `BadBuffer` | the row test |
| `area_send_refused_readonly` | a `Write` area over the sender's read-only data: `BadBuffer` | the access test |
| `area_send_refused_code` | a `Write` area over code, and in a second child a `Read` area over code: `BadBuffer` | the execute walk |
| `area_send_refused_alias` | arm64: a `Write` area over the writable view of an allocation mapped executable at another address: `BadBuffer` | the walk by `pa` |
| `area_send_refused_device` | an area over a device row the sender holds (its board's `devices` row, mapped): `BadBuffer` | the device test |
| `area_send_refused_seam` | an area running from one mapping into the next, the two placed side by side: `BadBuffer` | the one-row rule |
| `area_send_refused_wrap` | a range whose end wraps: `BadBuffer` | the wrap |
| `area_send_refused_access` | access word 3: `BadArg` | the access word |
| `area_send_refused_empty` | an empty slot with an address, and in a second child with a length: `BadArg` | the empty-slot test, both halves |
| `area_send_refused_reply` | an areas record handed to `Reply`: `BadArg` | the plain-length rule on replies |
| `area_send_zero_unmapped` | a `Read` area of length 0 at an address no row holds is accepted; the server's zero-length `ReadArea` answers `Ok` with 0 | the zero-length exemption |
| `area_call_room` | a `Call` with the longer record that parks for room stages both areas at the resume, and the server reads and writes them; a second run where a sibling unmaps an area during the room park ends the caller with `BadBuffer` at the resume; a third where the sibling rewrites an access word to 3 ends it with `BadArg` | the resume's larger local, its re-check |

**The receive side.**

| case | what it holds | red without |
|---|---|---|
| `area_basics` | a `Call` lending a `Read` and a `Write` area; the server reads the first at two offsets, writes the second, replies; the client checks the bytes; zero-length ops answer each length | the whole path |
| `area_unaligned` | areas and server buffers at odd addresses and odd lengths, both directions | the byte path; an alignment check |
| `area_large` | a 64 KiB `Write` area filled by sixteen 4,096-byte ops | the per-op limit applied per area |
| `area_overlap` | the client and the server map one `Memory`; the server copies between its view and the client's area over the same bytes at offsets one byte and one word apart, both directions and both ways round; a process serving its own pipe does the same; each result is memmove's | the downward copy |
| `area_direction` | `ReadArea` on a `Write` area, `WriteArea` on a `Read` area, either on an `Absent` slot: `NoArea`, and the server lives | the access check |
| `area_range` | offset at the length with length 0 (ok), offset past the length, offset plus length past it, an offset near `UInt.max` that would wrap: `NoArea` | the range check, its wrap |
| `area_over_limit` | a length of `PIPE_AREA_COPY_MAX + 1`, in a second child an index of 2, in a third a count word with a bit set high above the length: the server ends with `BadArg` | the count word's checks and its decode |
| `area_server_buffer` | the server's own buffer unmapped, in its code, and read-only for a `ReadArea`: `BadBuffer` each; a fourth child makes the unmapped-buffer op on an exchange its client has abandoned and still ends with `BadBuffer`, not `PeerClosed` | step 3 and its order |
| `area_access_denied` | a server whose `PipeRequest` ceiling lacks `Area` ends with `AccessDenied` at its first area op | the right |
| `area_access_denied_forwarded` | the same server receives a forwarded obligation that carries `Area` (the middle's ceiling has it); under question 5's (a) its read answers `Ok` with the client's bytes, under (b) it ends with `AccessDenied` | the ruling, whichever it is |
| `area_after_reply` | a raw-altitude server keeps the obligation's word, replies, then reads an area through it: `BadHandle` | the ledger |
| `area_after_abandon` | the client posts, then drops its claim; the server, attached to the obligation's abandoned level, wakes and reads: `PeerClosed`. Again with the client killed by root, the server told by root after the death | the claim-column check |
| `area_claim_given` | the client posts lending a `Write` area and keeps running; in turn it gives its claim to root, carries its claim to root in a message, gives root a Waiter with the claim attached borrowing, and one with it attached consuming; after each, root tells the server, whose write answers `NoArea` and the client's bytes under the area are unchanged, and the claim still resolves the reply | the clear on a given or carried claim |
| `area_sender_dead` | the client gives its claim to root and exits; root tells the server after the death; the server's read answers `Revoked` | the sender check |
| `area_sender_reused` | below | the sender check, against a reused record |
| `area_regrant` | below | the fresh translation |
| `core_area_unmap` | below | the map hold |
| `area_flash_rodata` | S3: the client lends a `Read` area over its read-only data used in place in flash, starting at an odd address; the server reads it and checks the bytes | the data-window name, the byte path from flash |
| `area_psram` | R8: the client's area lies in a PSRAM mapping, `Read` and `Write`, aligned and odd | PSRAM as process RAM for the door |
| `area_forward` | Section 8's three steps across three processes (`delegate-3p`'s shape): the middle reads area 0, forwards the obligation with a skip, drops its claim; the far process asks the length with a zero-length op, reads from the skip, writes area 1, replies; the client checks; the middle's kept word is `BadHandle` | forwarding |

Step 4's state test has no case: it is a `fatal_kernel` assertion of a state
no live obligation can name (Section 5.3), and `area_after_reply` holds the
ledger that makes it so.

**`area_sender_reused`.** The client posts lending a `Write` area over its
mapping of a `Memory` M, gives its claim to root (which clears the areas,
Section 6), and exits. Root watches the death through its Process handle on
the client, then releases that handle, so the client's record has no holder
and is reclaimed. Root then creates a process of the client's package, which
takes the freed record (a new pid, the same index) and a body of its own; the
case keeps every record below the client's occupied so the new process lands
there. Root gives it M, which it maps at the address the client had it at
(the same package maps M first on every profile), and tells the server. The
server's write answers `Revoked`, and the new process reports M's bytes
unchanged. Two mutants (`mutate`, `expect_red`, `red_by`):

- **drop `sender_alive`**: the areas were cleared at the give, so the write
  answers `NoArea` where `Revoked` is expected;
- **drop `sender_alive` and the clear at a give**: the op takes `body_of` on
  the kept index, which is now the new process's, translates the client's
  address against its rows, and writes into M through them; the new process
  reports its bytes changed. This is the hazard the sender check exists for;
  with the clear in place neither guard is reachable alone from a correct
  kernel, so the mutant drops both.

**`area_regrant`.** The client lends a `Write` area over its mapping of a
`Memory` M. The server writes once (`Ok`). The client unmaps M and tells root;
root, holding M, fills it with a pattern and tells the server; the server's
second write answers `NoArea`; root finds its pattern whole. Two mutants:

- **`area_regrant_mutant_stale`**: the op keeps the translation its first op
  made and copies through it at the later ones. On SO-260 the second copy
  meets `copy_across`'s generation test (the unmap moved the client's
  generation), which stops the machine: red by the kernel's stop line. This
  holds the generation check live.
- **`area_regrant_mutant_stale_nogen`**: the same, with the generation test
  in `copy_across` dropped too: the second write lands in M, root's pattern
  is broken, and the write answers `Ok` where `NoArea` is expected.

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

Its two mutants are `area_regrant`'s. With the stale translation alone, the
first op after the unmap stops the machine at the generation test; with the
test dropped too, S's op after the flag answers `Ok` and `M[0]` carries a
number later than the last `Ok` S saw before the unmap took the lock. Each is
red every time, since that op comes after the unmap by construction.

## 14. Units

Each unit is landable and testable alone, in this order. SO-260 lands first
(Section 9).

1. **abi and the send side.** `sosabi`: `PIPE_MSG_AREAS`,
   `PIPE_AREA_INDEX_BITS` and its asserts, `PipeAreaAccess`,
   `PipeAreaRecord`, `PipeSendAreasRecord` and its bytes, the meta's access
   bytes, the area words in `PipeMsgRecord` and `WaitBuffer`, every assert
   restated. `kcore`: `send_args` and `check_areas`, the exchange's
   `area_access` and `areas`, `Post`, `Call` and the room-park resume storing
   them (the resume's larger local and its length assert, and SO-260's held
   record span at `call_len`), the stage writing every delivered area field on
   every send, the take and the delivery-as-take writing them, the reply paths
   writing zeros; `sos`: `PipeMsg.areas` decoded. Cases: `area_meta`,
   `area_stale_slot`, every `area_send_refused_*`, `area_send_zero_unmapped`,
   `area_call_room`; the stack-peak and `ipc_profile` cases re-run. Spec:
   §2.1's records and send checks, §2.2's record, §5.7's records.
2. **The receive ops and lifetime.** `PipeRequestOp.ReadArea` and `WriteArea`,
   `PipeRequestRight.Area`, `SosStatus.NoArea`, `PIPE_AREA_COPY_MAX` and its
   assert against `PREEMPT_STRIDE`, `pipe_area_count`, the cross door with
   its overlap rule and `kcore.mem`'s downward copy, the dispatch arm in
   Section 5.3's order with step 4's assertion, the clear at a claim's give or
   carry and the Waiter walk, the floor's two exports; optionally
   `copy_bytes`'s head loop. Cases: `area_basics`, `area_unaligned`,
   `area_large`, `area_overlap`, `area_direction`, `area_range`,
   `area_over_limit`, `area_server_buffer`, `area_access_denied`,
   `area_after_reply`, `area_after_abandon`, `area_claim_given`,
   `area_sender_dead`, `area_sender_reused` and its two mutants,
   `area_regrant` and its two mutants, `core_area_unmap` and its two mutants,
   `area_flash_rodata` (S3), `area_psram` (R8). Spec: §2.1's ops, lifetime and
   claim transfer, §2.2's doors, §5.7's statuses, funnels and faults reading,
   §9.
3. **Forwarding.** `area_forward`, `area_access_denied_forwarded`, the far
   server's zero-length query. No kernel code is expected for the areas
   themselves (they are the exchange's); under question 5's (b) this unit also
   caps carried handles at `mint_staged` by the receiver's ceiling and updates
   §2.7 and the cases that carry a handle across a narrower ceiling. Spec:
   §2.1's delegation paragraphs.
4. **The `sos` API and docs.** `PipeAreas`, `lend_read`, `lend_write`,
   `send_areas`, `post_areas`, `send_reading`, `send_writing`,
   `PipeRequest.read_area` and `write_area`, `PipeAreaInfo`; the unit-1 and
   unit-2 test packages moved from raw calls to the typed tier where they are
   not testing the raw altitude; §2.5's bulk rule, §2.1's spelling note, §11.
5. **The profile case.** `area_profile` (Section 11.3), its two packages, the
   `AreaBegin`/`AreaCopied` stamps; and, if Section 7's flash or PSRAM rows
   exceed the bound, the remedy it recommends.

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
3. **The faults ruling, read for the area ops: what the server can judge from
   its own arguments alone is a fault, and what needs the client's meta is a
   status.** Faults: an index of `PIPE_MSG_AREAS` or more, a length above
   `PIPE_AREA_COPY_MAX`, the server's own buffer. Statuses (`NoArea`): a slot
   with no area of the op's access, an offset or length that does not fit the
   area, and the client's memory gone, though the offset and the index are
   numbers the server wrote, because judging them needs the meta, which a
   forwarded obligation's holder never saw. So no client can end a server by
   what it lends. *Recommend this reading.*
4. **The client is not ended when its lent memory is gone.** Every other copy
   door ends the process whose memory it refused; here the op is the server's,
   on the server's schedule, possibly in a far server down a chain, the client
   may be running or parked in the very call, and POSIX answers `EFAULT`. The
   server gets `NoArea` and answers the client. This depends on the clear of
   Section 6: a claim given or carried away clears its areas, so the client
   can always end its lend by dropping its claim, and no lend it cannot end
   goes on copying whatever it later keeps at those addresses. *Recommend not
   ending the client*, with the exception written into §2.2's door rule.
5. **Does a forwarded obligation's `Area` right answer to the far server's
   ceiling?** An obligation is capped by its first taker's `PipeRequest`
   ceiling; a handle received in a message is not capped again (§2.7).
   - **(a)** Keep §2.7 and state that the ceiling binds only the first
     taker: a launcher that must keep a server out of client memory narrows
     every server that could forward to it as well.
   - **(b)** Cap a handle carried in a message by the receiver's ceiling for
     its kind, at the mint. This is a general change to §2.7's first
     exception for every kind a message carries (a carried `Memory` loses
     `Physical` at a receiver whose ceiling lacks it, for instance), not a rule
     for obligations alone; whether a give and a boot record follow is part of
     the ruling.

   The lead leans to (b), so that every server is bounded by its own ceiling
   whatever reaches it. `area_access_denied_forwarded` holds whichever is
   ruled (Section 13); under (b) unit 3 carries the change.
