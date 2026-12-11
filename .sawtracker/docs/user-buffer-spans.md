> **Owner decisions, Dec 11:** the design is approved, subject to the reviewer's design review. Item 8 (the per-thread cache) is dropped. `KernelSpan` carries its generation and user address (§8; sawlang is looking at the byte-wise struct returns). Still open: layout addresses as `UserAddr` (§2), and `(offset, len)` in place of `slice` (§12 item 5).

# User buffers: translate once, typed spans, and a map generation

Design for review, with a measured prototype. Behaviour does not change: every
fault keeps its order and its text, and every existing buffer-rule case passes
unchanged on riscv32, arm64, riscv32-flat, the ESP32-S3 and the ESP32.

Prototype (branch `worktree-agent-abfe4750c377e73c4`):

| commit | what |
|---|---|
| `5210241a` | cherry-pick of `4bea87cc` (the slab accessor's inlined fast path) |
| `257cc603` | cherry-pick of `ce058655` (`ipc_scan_0/8/20`, the emulator yardstick) |
| `f920e374` | items 1–7: `UserAddr`, `KernelSpan`, `HeldSpan`, `GrantRecord` with `map_gen` and the executable summary |
| `903ed930` | item 8: a per-thread cache of two held spans (measured; recommended dropped) |

## 1. Results in one table

One warm IPC round trip (call, take, reply, wait) on the S3 emulator,
instruction-counted, by SO-257's method (`-d in_asm,exec,nochain`, the modal
warm trip, kernel segments from `_UserExceptionVector` to the restore's `rfe`).

| step | `ipc_scan_0` trip | `ipc_scan_20` trip | translation (calls) | doors incl. copies | change |
|---|---:|---:|---:|---:|---:|
| base (main + `4bea87cc`) | 19,740 | 21,300 | 3,930 (15), 19.9% | 5,587, 28.3% | — |
| items 1–7 | 17,932 | 19,492 | 1,233 (7 walks + 2 held), 6.9% | 2,732, 15.2% | −1,808 (−9.2%) |
| + item 8, two slots | 19,067 | 20,627 | every check a miss | — | +1,135 over 1–7 |
| + item 8, four slots (variant, not committed) | 17,890 | 19,450 | every check a hit | — | −42 under 1–7 (−0.2%) |

At `ipc_scan_20` the shares are 18.5% and 26.2% (base) against 6.3% and 14.0%
(items 1–7): the server's extra live handles lengthen the take's table walks,
which this design does not touch, so the saving is the same 1,808.

"Translation" is every instruction run with `translate_user`/`grants_execute`
on the stack (base) or `checked`/`buffer_row`/`executes`/`HeldSpan.current`/
`hold` (spans). "Doors" adds the checks, the copy doors, `slice` and
`copy_bytes` (the bytes moved, 1,143 in every step).

Per syscall of the `ipc_scan_0` trip (call, take, reply, wait):
base 5,764 / 4,326 / 6,683 / 2,967; items 1–7 5,140 / 3,750 / 5,985 / 3,057.
The wait is 90 instructions longer: it now checks its record once and holds
it (one `checked`, one `hold`, the held span's copy into the thread slot),
where it used to check and remember the address; the other three are 576–698
shorter.

Where the 1,808 went (exclusive instructions, `ipc_scan_0`): `translate_user`
−3,090 (15 calls, 206 each, walks and fixed cost) and `body_of` −784 (40
calls to 12: the body is now passed in), the old checks −160 and the old
doors' own code −183, against the new `buffer_row` +652 and `checked` +483
(7 calls each: 93 and 69 per check), `memcpy` +426 (the held spans' copies
into and out of thread slots, and `Result<KernelSpan, _>` copies), `dispatch`
+188 (the inlined `UserAddr` wraps and body plumbing), `slice` +185 (5
parts), `current` +98 (2 held spans taken without a walk), `send_record` +88,
`memset` +87 (`NO_HELD_SPAN` stores) and `entry_body` +56. Seven walks
replace fifteen, each without the two body lookups and without the walk over
executable rows.

`syscall_profile` (emulator, stamped as the case is defined, user-measured
warm medians in cycles; neither call touches a copy door):

| step | `empty` | `thread_id` | `info` |
|---|---:|---:|---:|
| base | 5 | 3,228 | 3,508 |
| items 1–7 | 5 | 3,238 | 3,523 |
| + item 8 | 5 | 3,238 | 3,524 |

Neither call reaches a door; the stage stamps put the 10 and 15 cycles in
`dispatch` itself, before the op begins (`Dispatch`→`OpBegin` 111 → 121 for
`thread_id`, `Dispatch`→`Looked` 347 → 361 for `info`): the function's body
grew with the `UserAddr` wraps and the body passed to its arms, and its
prologue with it.

Sizes (`llvm-size` of the shipping kernel object's `.text*`; the slab units
are what `sosimage slabs` reads out of the kernel, a thread's including its
frame; the S3 boot image's `_iram_start.._iram_end` and its kernel sections
in `0x3FC8_C000..0x3FCB_0000`; the ESP32 `iram_full` image's IRAM against the
part's `0x400A_0000`):

| | base | items 1–7 | + item 8 |
|---|---:|---:|---:|
| riscv32 kernel `.text` | 122,764 | 125,584 (+2,820) | 126,680 (+1,096) |
| arm64 kernel `.text` | 109,568 | 111,224 (+1,656) | 111,804 (+580) |
| S3 kernel `.text` | 128,000 | 132,213 (+4,213) | 132,997 (+784) |
| thread slab unit, riscv32 and S3 | 632 | 696 (+64) | 752 (+56) |
| thread slab unit, arm64 | 1,224 | 1,312 (+88) | 1,400 (+88) |
| body slab unit (`ProcessBody`), riscv32 | 1,360 | 1,384 (+24) | 1,384 |
| body slab unit, arm64 | 2,776 | 2,792 (+16) | 2,792 |
| body slab unit, S3 | 1,552 | 1,576 (+24) | 1,576 |
| S3 boot image IRAM | 15,280 | 15,948 (+668) | 16,784 (+836) |
| S3 boot image kernel DRAM | 87,176 | 87,760 (+584) | 88,208 (+448) |
| ESP32 `iram_full` IRAM (left below the limit) | 32,136 (98,936) | 32,948 (98,124) | 33,784 (97,288) |

A thread slot grows by its three held spans (`wait_buf`, `call_args`,
`wait_word`, 24 bytes each on the 32-bit targets, eight-aligned) in place of
four words, and a body by the generation and the summary flag. The `.text` growth is the
new module's mutators, summary and check, and the byte-wise aggregate
returns (§12, finding 1).

Board images for the lead (S3, `--emit-flash` at the descriptions' keys,
pll240 and qio80, Wi-Fi variables unset), each with the builder's line (IRAM
with the `core` hot group, kernel DRAM left). The key-off image is
`syscall_profile` built from a scratch copy of its description without
`prof = "stamps"`; the tree's description was restored after each build. In
`/private/tmp/claude-501/-Users-shawn-Projects-sawos/34c0d76b-723c-482d-939f-716d368f6e5c/scratchpad/spans/boards/`:

| image | base | items 1–7 (`spans/`) | + item 8 (`cache/`) |
|---|---|---|---|
| `ipc_profile_stamps.bin` | IRAM 24,072 of 28,672, DRAM 15,088 left | IRAM 24,728 of 29,696, DRAM 13,360 left | IRAM 25,580 of 30,720, DRAM 11,888 left |
| `syscall_profile_stamps.bin` | IRAM 24,672 of 29,696, DRAM 6,896 left | IRAM 25,324 of 29,696, DRAM 6,192 left | IRAM 26,176 of 30,720, DRAM 4,720 left |
| `syscall_profile_off.bin` | IRAM 23,764 of 28,672, DRAM 28,288 left | IRAM 24,432 of 28,672, DRAM 27,584 left | IRAM 25,268 of 29,696, DRAM 26,112 left |

SHA-256s and the `esptool` lines are in each directory's `emit.log`; each
directory's `commit.txt` names the commit it was built from.

## 2. The types and their operations

All four live in a new module, `kcore.span` (`kernel/core/span.saw`), placed
between `slab` and `pslot`: `pslot` holds a `GrantRecord` in every body, and
`threads` holds `HeldSpan`s and `UserAddr`s in every thread slot, so the
types sit below both.

### `UserAddr`

An address in a process's own space. Private field; never dereferenced.

- `UserAddr(word:)` — every syscall argument that names memory is wrapped at
  the dispatch arm that decodes it (29 sites in `dispatch.saw`).
- `word()` — the number, for user-side arithmetic, comparisons and reports.
- `is_zero()`, `plus(bytes)`, `within(base, top)`, `==` (synthesized).
- `NO_USER_ADDR` — 0.

Stored user addresses that changed type: `ThreadSlot.wait_buf`,
`call_src`/`call_len` (now one `call_args`), `wait_word` (all three now
`HeldSpan`), `lock_at` and `section_va` (now `UserAddr`, matched, never
translated).

Left as `UInt`, for the owner to rule on: user-space layout numbers that no
copy door ever translates — a grant row's `base`/`top`, `ProcessBody.entry`,
`stack_top`, `region_top`, `guard_at`, and `thread_create`'s entry and stack
top (checked by `executable_at`/`stack_top_ok`, which ask questions of the
rows and copy nothing). Converting them is mechanical; it buys no safety the
copy path does not already have.

### `GrantRecord` (replaces `ProcessBody.grant_count` + `grants[]`)

```
struct GrantRecord {
    private rows: [GrantRow; MAX_GRANT_ROWS],
    private used: Int,
    private map_gen: UInt64,
    private exec_alias: Bool,
}
```

- Reads: `count()`, `row(i)`, `retired_region(i)` (the teardown's drop of the
  rows `clear` retired), `generation()`.
- Mutators, the only writes to any row: `append(row)`, `remove(i)`,
  `raise_top(i, len)`, `clear()`. Each ends in `changed()`: `map_gen += 1`
  and `exec_alias = alias_exists()`.
- Questions: `executes(pa, bytes)` (the old `grants_execute` walk),
  `executable_at(va)`, `meets(base, top)`, `free_va(floor, len, grain)`.
- The check: `checked(va: UserAddr, bytes, need) -> Result<KernelSpan,
  FaultReason>` — `BadAlign` for a misaligned address, then the buffer rule
  (`buffer_row`, private), `BadBuffer`, else the span. `need` is `DEST`,
  `SOURCE` or `SOURCE_DEST`. `is_buffer(va, bytes, need) -> Bool` is the rule
  with no alignment, for `stack_top_ok`.
- `hold(va, &span) -> HeldSpan` — the stored form of a span this record's
  `checked` answered in the same op.

### `KernelSpan`

```
struct KernelSpan { private addr: UInt, private bytes: UInt, private perms: UInt8 }
extension KernelSpan: NoCopy {}
```

Kernel address, length, direction — the brief's three fields. Made only by
`GrantRecord.checked`, `HeldSpan.current` and `no_bytes(perms)` (the span of
no bytes, for a zero-length body, which asks nothing of its address).

- `length()`, `slice(offset, bytes)` (a bounds compare; outside the span is
  `fatal_kernel`, since the kernel chose both numbers),
  `kernel_address()` (`unsafe`; for the section pair alone, see below).
- The doors take spans and cannot fail: `copy_out(to: &KernelSpan, src)`,
  `copy_in(dst, from: &KernelSpan)`, `swap_word(at: &KernelSpan, expected,
  desired) -> Bool`. A span not checked for the door's direction (or, for
  `swap_word`, not one word) is `fatal_kernel`. Check-then-copy cannot be
  written: there is no way to name a kernel address of user memory except a
  span, and the only way to get one is the check. The refusal arms that
  followed a check (the "unreachable, and still written" faults and the
  deliveries' `fatal` stops) are gone, because there is nothing left to
  refuse.

### `HeldSpan`

```
struct HeldSpan { private user: UserAddr, private bytes: UInt,
                  private perms: UInt8, private addr: UInt, private gen: UInt64 }
```

No read or write through it. `is_set()`, `user()`, `NO_HELD_SPAN`, and
`current(&GrantRecord) -> Result<KernelSpan, FaultReason>`: the stored
address when `gen == map_gen`, otherwise `checked(user, bytes, perms)`.

## 3. Every site that changes, by file

| file | before | after |
|---|---|---|
| `kernel/core/span.saw` (new) | — | the four types, the doors, the rule, the summary |
| `kernel/core/process.saw` | `translate_user`, `grants_execute`, `row_pa_end`, the four doors and their check twins, 7 `translate_user` calls | doors and rule moved to `span`; `record_grant` takes `room`; `free_user_va`, `executable_at`, `meets_row`, `load_domain`, `remove_grant`, `grow_grant`, `clear_domain` call the record's methods; `stack_top_ok` uses `is_buffer` |
| `kernel/core/dispatch.saw` | 40 door calls (10 `copy_out_check`, 3 `copy_in_check`, 2 `copy_out_swap`, 1 `translate_user`, 14 `copy_out`, 10 `copy_in`) | 27 `checked`, 1 `current`, 8 `hold`, 15 `copy_out`, 10 `copy_in`, 2 `swap_word`; 29 `UserAddr(word:)`; `entry_body`, `send_record` new; `send_args`, `read_pid`, `lock_word`, `keep_panic_text` take spans; `park_plan`/`read_wait_word`/`pipe_*` take the body |
| `kernel/core/refs.saw` | 9 (2 `copy_out_check`, 1 `copy_in_check`, 4 `copy_out`, 2 `copy_in`) | 1 `checked`, 3 `current`, 4 `copy_out`, 2 `copy_in`; `deliver_*` take `&KernelSpan` |
| `kernel/core/random.saw` | 4 | 2 `checked`, 1 `copy_out`, 1 `copy_in` |
| `kernel/core/threads.saw` | — | 5 fields retyped (above); initializers |
| `kernel/core/waitables.saw` | — | `block_on_wait`, `block_on_call_room`, `tie_call_reply`, `block_on_call_reply`, `clear_pending_call` take/clear `HeldSpan` |
| `kernel/core/sched.saw` | — | lock matching on `UserAddr`; initializer |
| `kernel/core/pslot.saw` | `GrantRow`, `grant_count`, `grants` | `grants: GrantRecord` (`EMPTY_GRANT_RECORD`) |
| `kernel/core/loader.saw` | 4 `record_grant` | `room: 0` added; `image_rows` reads `count()` |
| `kernel/hot.txt` | the old door and check symbols | the new ones |
| `spec.md` | four passages (§9 below) | |
| HAL comments | `grant_count` named in five `lib.saw` and riscv32's `ABI.md` | "row count" |

## 4. The row-change hook, and every row-changing site

Today (base), the rows change at:

1. `record_grant` — from the loader (four calls: a device window, a segment
   used in place, a copied segment, the stack grant) and from `install_row`
   (`MemoryOp.Map`, `IoMemoryOp.Map`, `stats_region_map`);
2. `install_row`'s own write of `grants[row].room = kept` right after its
   `record_grant`;
3. `remove_grant` — `MappingOp.Unmap`;
4. `grow_grant` — `MappingOp.Grow`;
5. `clear_domain` — the teardown (`kcore.sched`).

In the prototype the rows are private to `GrantRecord` and there are exactly
four mutators: `append` (1, with the room passed into `record_grant`, which
folds 2 in), `remove` (3), `raise_top` (4) and `clear` (5). Each ends in the
one hook, `changed()`, which increments `map_gen` and recomputes
`exec_alias`. The compiler holds it: no module but `kcore.span` can write a
row or the generation (the fields are private), so a new row-changing op has
to be a new mutator, beside the others, ending in the hook.

The hardware calls (`hal.prot_update`, `prot_clear`), the region counts and
the section unregistration stay in `process.saw`'s funnels, in their order,
around the mutator.

## 5. The `map_gen` reuse rule

`map_gen` is a per-body `UInt64` that only increases: it is never reset, a
body reused by a later process keeps counting, and the teardown's `clear` is
itself an increment. A held span stores the generation it was made at and is
taken without a walk only on equality.

Why this and not the record's generation in the span: a `HeldSpan` is only
ever asked against the body of its own thread's process, and a parked thread
never outlives its process (the teardown answers every parked thread first).
Even if a stale held span were asked against the body's next process, its
generation is at most G (the dead process's last), the teardown made it G+1,
and every state of the successor's rows is above that, so equality never
holds. Records carry no generation of their own (the pid is the life's
identity), so the other way costs a 64-bit field in every `HeldSpan` and a
second compare for no case the first misses. 64 bits do not wrap at any rate
a machine can change rows.

## 6. The `HeldSpan` wake path and its fault

Four late doors take a held span's current form against the body of the
parked thread's process:

| door | held span | made at |
|---|---|---|
| `wake_one_waiter` (a `Wait`, the wait leg of `ReplyWait`) | `wait_buf`, `wait_record_bytes()`, `DEST` | `waiter_wait`, `pipe_reply_wait` |
| `wake_call_reply` (a fused `Call`'s reply, a parked `Resolve`) | `wait_buf`, `pipe_msg_record_bytes()`, `DEST` | `pipe_call`, `pipe_resolve` |
| `resume_call_room` (a `Call` parked for room) | `call_args`, the send record, `SOURCE` | `pipe_call` |
| `read_wait_word` (every op's first park) | `wait_word`, 8 bytes, `SOURCE` | `WAIT_WORD_OP` |

`current` answers the stored span while the generation is unchanged — no row
has changed, so the check would answer the same — and otherwise makes the
check again from the user address: `BadAlign` cannot recur (the address is
the one that passed), and a buffer whose row is gone, or no longer grants
the access, is `BadBuffer`. The callers act on that exactly as on today's
`copy_out_check`/`copy_in` refusal: the delivery doors `doom_process(p,
BadBuffer)` and dispose of what they were handing over as for a receiver
that died (spec §2.2's "ends its process as a bad buffer does … at the next
switch point rather than inside the delivery"), and `read_wait_word`, which
runs in the caller's own op, `fault_process(p, BadBuffer)` as `copy_in` did.
The resume reads its body through a fresh check of the body address it
re-reads from the record, as today (the body address is the caller's
memory's, so it is never held).

The body passed in: every syscall's checks use the `Entry`'s body
(`entry_body`, which falls back to `body_of` for a harness kernel's entry,
which has no thread); the delivery doors resolve the parked thread's body
once (`body_of(thread.process)`).

## 7. The executable summary

`exec_alias` is true exactly when some row that permits execute and some
row that neither permits execute nor is a device row grant a common byte,
compared by the bytes they grant (`pa` and the row's length, ends saturating
as `executes` saturates): `R.pa < E_end && E.pa < R_end`. It is recomputed
in `changed()`, a pass over pairs of at most `MAX_GRANT_ROWS` rows, only when
a row changes.

The check (`buffer_row`) finds the one row R holding the range, then asks
the old walk `executes(pa, bytes)` only when R permits execute, or
`exec_alias` is true, or `bytes == 0`; otherwise the answer is "not
executable". Equivalence with `grants_execute` for every range:

- R permits execute, `exec_alias` true, or no bytes: the walk is asked; same
  answer by construction.
- Otherwise `bytes > 0`, R is neither executable nor a device row (the
  device test is the walk's first condition), and no executable E meets R.
  The walk would answer true only for an E with `pa < E_end` and
  `E.pa < end` (for `bytes > 0` its condition `(E.pa <= pa || E.pa < end)`
  reduces to `E.pa < end`, since `pa < end`). The range lies in R:
  `pa >= R.pa`, and `bytes <= R.top - va` gives `pa + bytes <= R.pa + span`,
  so `end <= R_end` (saturation is monotone). Then `R.pa <= pa < E_end` and
  `E.pa < end <= R_end`, which is a meeting pair, contradicting
  `exec_alias == false`. So the walk answers false.

A process with an aliasing pair (on arm64, an allocation mapped writable and
executable at two addresses) keeps the walk on every check.

## 8. How "no stored `KernelSpan`" is held

By a shape the compiler refuses, with no sawlang change:

- `KernelSpan` is `NoCopy`. A struct with a `KernelSpan` field must itself
  declare a copy policy (`copy.undeclared-policy`: "`Slot` holds `Slot.s` of
  type `Span`, which is NoCopy, so it declares its own policy"), and every
  slab's inline extent is a repeat literal, which a `NoCopy` element cannot be
  (`transfer.implicit-copy`: "a repeat literal needs a freely copyable
  element, and `Slot` is NoCopy"). So no slab record (thread, body, record,
  exchange, any `Slab<T, N>`) can hold one. Both refusals were checked with
  probes against v0.29.0.
- The fields are private, so only `kcore.span` can make one, and a
  `HeldSpan` (Copy) cannot contain one.

What the types cannot say, held by audit instead:

- **A span is used only within the op that made it, and no op runs a
  mutator of a record between checking one of its buffers and using the
  span.** The mutators' callers: `install_row` (`Map`, `IoMemory.Map`, and
  `stats_region_map`, which copies its record before it installs),
  `MappingOp.Unmap`, `MappingOp.Grow` (no buffers), the loader (the child's
  record, never the caller's), and the teardown (the op ends the process and
  does not return to a span). Deliveries made inside an op (a reply's wake,
  `notify_ready`) change no rows.
- **`GrantRecord.hold` reads the generation as it stands**, so it must be
  called in the op that checked the span, before any mutator (8 sites, each
  a few lines from its check). The alternative is to carry the generation
  (and user address) in `KernelSpan` and make `hold` check-free. The first
  prototype did: its 24-byte span (12 on the 32-bit targets now) cost 352
  instructions a trip more than the three-field one (`ipc_scan_0` 18,331
  against 17,979 before the last plumbing change), about 50 per check, all
  of it the byte-wise returns of finding 1. The owner's call.
- **The one translation the kernel keeps by a rule of its own**: a thread's
  section pair (`ThreadSlot.section_at`), read with no check on the switch
  path, made from a span (`kernel_address()`, `unsafe`) and kept valid by its
  row's removal unregistering it (`section_unregister_in`). Unchanged.

A belt-and-braces check the owner may want: a runner grep that no `.saw`
under `kernel/` outside `span.saw` names `KernelSpan` in a struct field. Not
built: the compiler refusal above already covers every slab.

## 9. `spec.md` text that changes (in the prototype commit)

- §2.2 "Copy-out is checked, and it is one door": the single funnel is the
  grant record's check, "whose answer, a span of kernel memory, is the only
  thing the copy door `copy_out` copies through".
- §2.2 "What every copy door keeps true": "a parked call keeps its buffer's
  user address and never a translation of it" becomes "keeps its buffer's
  user address, and the translation the call's check made only beside the
  process's map generation at that check, a count that every change to the
  process's rows moves on and that nothing sets back, a reused body's
  included. The late door uses the kept translation only while the
  generation is the one it was made at … and otherwise translates the
  address again".
- Same bullet, last sentence: "nothing caches a row's permission or
  translation across a switch point" becomes "the change moves the
  process's map generation on, nothing uses a row's permission or
  translation kept across a switch point without finding that generation
  unchanged".
- §5.7 "Two copy funnels are the only places the kernel touches user
  memory": each copies only through a span the grant record's check
  answered. §5.7 "The copy-in funnel has an early-check twin" becomes "checks
  early": the record is checked at the call and the resume asks the late
  door.

No behaviour statement changes.

## 10. Tests

Existing cases that cover the design (all pass unchanged):

- Late doors, `map_gen`: `late_door_buffer_gone` (a launcher, and a sibling
  thread, unmap a parked thread's wait record, reply, call record and call
  body), `read_only_row_not_destination` (the row unmapped and mapped again
  read-only, then read-write, at the same address while parked),
  `late_door_order`, `room_record_rewritten`, `kill_late_door`. No new case
  was needed.
- Executable summary: `buffer_alias` (arm64: a writable view of executable
  bytes, both orders, and a process's own code through a view),
  `late_door_buffer_gone`'s exec-row trials, `wx_segment_not_buffer`,
  `copy_from_code_refused`, `map_exec_gated`.
- Alignment and the rule: `copy_out_door_align`, `copy_in_door_align`,
  `umode_misaligned_wait_buffer`, `umode_bad_wait_buffer`, `buffer_rule`
  (cross-row bodies, adjacent mappings, device rows, read-only rows, the
  stats row, stacks in mappings), `read_only_segment_not_destination`,
  `wait_word_refusals`, `section`, `section_raw`, `lock`, `lock_word`,
  `lock_foreign_hand_off`, `panic_op`, `random_api`, `memory_pin_record`,
  `memory_pin_copy_door`, `pool_faults`, `thread_entry_not_exec`,
  `root_image_in_place_source`, `device_window_four_bytes`.

Mutants (applied to `f920e374`, then restored):

| mutant | cases | result |
|---|---|---|
| `changed()` skips `map_gen += 1` | `late_door_buffer_gone`, `read_only_row_not_destination`, `late_door_order` on riscv32 | all three red (the parked thread is written into the unmapped piece; the child exits 99 or 7 where it must end `BadBuffer`) |
| same | same three on arm64 | all three red |
| `exec_alias` always false | `buffer_alias`, `late_door_buffer_gone` on arm64 | both red ("rw then rx: a body BadBuffer" missing) |
| (control) | `room_record_rewritten`, `wait_word_refusals`, `buffer_rule` under the first mutant; `wx_segment_not_buffer`, `copy_from_code_refused`, `map_exec_gated` under the second | green (they park nothing across an unmap, or alias nothing) |

The summary mutant cannot go red on riscv32 or the Xtensa boards: no two rows
of a process can grant the same bytes there (a mapping takes its memory's own
address and would meet the first row).

Item 8 has no case of its own: its hits are taken through `HeldSpan.current`,
the generation test the first mutant already proves; a case that reuses one
buffer address across an unmap in the same thread would be its test, and is
owed if the owner keeps the cache.

## 11. Item 8: the per-thread cache

Each thread keeps `SPAN_CACHE_SLOTS` held spans of its last checks
(`ThreadSlot.span_cache`, oldest replaced first); a check of a buffer one was
made for (same user address, length, direction) takes its current form. Used
on the IPC and wait checks (`checked_for`).

Measured: with two slots every check of the trip misses. A client's loop
checks three buffers per call (send record, reply record, body) and a
server's four (take record, reply's send record, reply body, wait record), so
a two-slot FIFO is always one behind. The search, the hold and the slot store
cost 164 instructions per check: +1,135 per trip (+6.3%) after the search
was made in place (+1,856 before).

With four slots (a measured variant, not committed) every check of the trip
hits: the walks go (`buffer_row` −652, `checked` −483), but the search costs
766 and each hit's `current` 49, so the trip is 17,890, 42 instructions (0.2%)
under items 1–7, for 96 more bytes per thread slot on the 32-bit targets.

Slot bytes: a `HeldSpan` is 24 bytes on the 32-bit targets and 40 on arm64,
so two slots and the turn index add 56 bytes to every thread slot on riscv32
and the S3 (the `threads` unit 696 → 752) and 88 on arm64 (1,312 → 1,400),
and the item adds 580–1,096 bytes of `.text`.

Recommendation: drop item 8. A cache keyed by buffer needs as many slots as a
loop has buffers, and pays only the walk (about 93 instructions for a 4-row
process) less its own search. If the walk ever matters, a cheaper shape is a
per-record hint of the row last found (probe it first, then walk), which
needs no generation, no slot bytes and gives the same answer.

## 12. Findings and decisions for the owner

1. **Saw writes every aggregate return byte by byte.** On riscv32 and Xtensa
   at `-Oz`, a function returning a struct (or a `Result` of one) through its
   return slot stores it with `sb`/`s8i` and shifts, as if the slot were
   unaligned (the first prototype's 24-byte `KernelSpan.slice` on riscv32
   wrote its answer with 24 `sb`);
   stores through a `&var` parameter are word stores. This is most of
   `checked`'s 69 exclusive instructions per call, `slice`'s 37 and the
   held spans' copies, and it taxes every struct-returning kernel function
   (`Park`, `PipeSendRecord`, …). Worth an SL issue; it is a compiler
   question, not this design's.
2. Whether `KernelSpan` carries its generation and user address (a `hold`
   that cannot read a later generation, about 50 instructions per check
   until finding 1 is fixed), §8.
3. Whether layout user addresses (entry, stack top, row bounds) become
   `UserAddr` too, §2.
4. Item 8: drop, §11.
5. Not done: the `slice` the brief asked for is kept; the doors could take an
   `(offset, len)` instead and save its sret, about 37 instructions per part.
