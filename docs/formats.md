# The description formats

An image is built from three kinds of hand-written TOML file, each read by
`tools/sosimage` and refused by name, with its line and column, when it breaks
a rule:

- a board's `board.toml`, one complete file in each HAL directory;
- a process's `process.toml`, beside the `Saw.toml` of each package the stock
  root launches;
- an image description, in a product's `images/` or in `tests/images/`.

Every file starts with `format = 1`, the one version this builder reads. A key
a format does not list is refused, as is a key of the wrong type. A size, an
address, an offset, a stride or a length is a TOML integer in bytes
(`0x1_0000`), never a string such as `"64K"`, and must fit the board's word.
A count is a non-negative integer. A path is relative, with no `..` and no
leading `/`. A name is a letter, then letters, digits, `_` and `-`.

This file is held to the readers by the builder's tests
(`tools/sosimage/tests/format_doc.saw`): every key a reader accepts is listed
here under its table, and every key listed here is accepted by its reader.
Each `###` heading below that names a table in backticks is such a table, and
each `- ` item that starts with a backticked word is a key of it. The text
after the dash gives the key's type, whether it is required, its default,
what it means and when to set it.

The three formats share some tables. A quota is a table of the counts in
[Quota keys](#quota-keys), and a band map a table of the bands in
[Band maps](#band-maps); the sections below name them where they appear.

## process.toml

A process's declaration says what the process needs of its image: the records
its launcher gives it, the rights it keeps, its limits and the inputs its
build takes. A declaration does not know its image, so the image binds what a
record names (a device, a connection, a pool) to something real.

```toml
format = 1
arena = 0x1000

[[boot]]
name = "system"
kind = "system"
tag = 1

[[boot]]
name = "uart"
kind = "window"
type = "ns16550"
tag = 2

[[boot]]
name = "log"
kind = "serve"
protocol = "logproto"
tag = 3

[quota]
handles = 12

[build]
inputs = ["uartpins"]
defaults = { uartpins = "config/pins.saw" }
```

### `(top level)`

- `format` -- integer, required. Always `1`.
- `arena` -- size, optional. Default: the image's `[image] arena`, else
  4 KiB. The bytes of the process's built-in heap, which is linked into its
  image; an image's own `[[process]] arena` replaces it. Set it when the
  program allocates more than the default before any `[heap.*]` pool exists.
- `ram` -- string, optional, only `"fast"`. Default: any process range of the
  board. Set it for a program that must run from fast memory.
- `boot` -- array of `[[boot]]` tables, required. The records the launcher
  gives the process, in the order it gives them. Exactly one has kind
  `system`. See the `[[boot]]` tables below.
- `ceilings` -- table, optional. Default: the launcher's ceilings, but for the
  opt-in rights. Narrows, per kind of handle, the rights of the handles the
  kernel mints into the process's table. See `[ceilings]`.
- `quota` -- table, optional. Default: the image's quota defaults. The most
  objects of each kind the process may hold. See `[quota]`.
- `build` -- table, optional. The inputs the process's build takes and how it
  is compiled. See `[build]`.
- `heap` -- table of `[heap.NAME]` tables, optional. The pools the runtime
  grows a heap into. See `[heap.NAME]`.
- `bands` -- string or table, optional. Default: `"simple"`. The band map the
  launcher asks for. `"simple"` is the map every created process has,
  `"full"` the identity map, and a table names all eight bands. See
  [Band maps](#band-maps). Set it for a driver whose threads need more than
  the simple map's levels.
- `bands-alone-above` -- level 0 to 6, optional. Default: none. Says that the
  process's bands stand alone above that level: in an image that runs it, no
  other child's map reaches above the level, and each of the process's bands
  from `normal` up maps above it. `background` and `low` may stay at or below
  it. The builder refuses an image that breaks it, naming both processes.
  Set it for a server whose levels must stay its own.
- `cores` -- list of core numbers from 0, optional. Default: the core of the
  launcher's thread that starts the process, alone. The cores the process's
  threads may run on; its other threads choose among them
  (`Thread.start(core:)`). Each must be a core of the board.
- `core` -- core number, optional, one of `cores`. Default: the lowest of
  `cores`. The core its main thread runs on. It needs `cores`.
- `boards` -- list of board names, optional. Default: every board that has
  the devices the process needs. The boards the process runs on, each the
  `name` of a `board.toml` under `hal/`. The builder refuses a name no board
  has, and an image for another board that places the process, naming the
  process and the board.
- `fragments` -- table, optional. Linker-script lines for the Xtensa process
  script. See `[fragments]`.

### `[[boot]] system`

The one record of the System handle. Its tag is the start tag.

- `name` -- name, required. The record's name, unique in its family.
- `kind` -- string, required. `"system"`.
- `tag` -- count, required. The tag the process finds the record under. Tags
  are unique within a declaration and below the range the runtime reserves
  (`bootplan.RESERVED_TAG_FIRST`).
- `rights` -- list of System right names in kebab case, optional. Default:
  the image's `[system] rights`, else the launch convention's five (`debug`,
  `process-self`, `clock-get`, `transfer`, `random`), or in an image that
  names a console the four without `debug`. The rights the process's System
  handle keeps, and exactly those: an empty list gives none. The `console`
  right is the console driver's alone. The spawner's seven, `process-create`
  (the right to make processes), `mint`, `slab-donate`, `tier-get`,
  `stats-region-map`, `interrupt-bind` and `process-observe`, are the image's
  spawner's alone (`[image] spawner`): with the launch convention's five they
  are root's System set less `shutdown`, `console` and `entropy-add`, which no
  declaration may name. Set it to give a process fewer rights than its image's
  default.

### `[[boot]] window`

A device the process maps.

- `name` -- name, required. Unique among the process's device needs.
- `kind` -- string, required. `"window"`.
- `tag` -- count, required. As for `system`.
- `type` -- name, required. The device type the board has a device of. The
  image binds the record to a device of that type.
- `part` -- boolean, optional, default `false`. A register range of the
  device will do, and the image names it. Set it when the process drives a
  few registers of a device another process owns.
- `rights` -- list of `iomemory` right names, optional. Default: the whole of
  the kind's ceiling. The keep mask the record is given with.

### `[[boot]] line`

An interrupt line of a device.

- `name` -- name, required. A window and a line of one type under one name
  are one need.
- `kind` -- string, required. `"line"`.
- `tag` -- count, required. As for `system`.
- `type` -- name, required. The device type.
- `line` -- name, optional. The name of the line of a device that has several
  (a key of the `lines` table of the board's `[devices.NAME]`). A device with
  one line may leave it out. A need for several lines has a `line` record for
  each, under the need's name and its own `line`.
- `rights` -- list of `interrupt` right names, optional. Default: the whole
  of the kind's ceiling.

### `[[boot]] serve`

The serving end of a connection.

- `name` -- name, required. Serves and clients share one set of names.
- `kind` -- string, required. `"serve"`.
- `tag` -- count, required. As for `system`.
- `protocol` -- name, required. The protocol package's name, which a client
  record of the same protocol connects to.
- `clients-above` -- boolean, optional, default `false`. A client of the
  connection may have a `Normal` level above the server's, which the builder
  otherwise refuses. Set it for a server whose clients post and wait on it
  only when its rings are full.
- `rights` -- list of `pipe-outlet` right names, optional. Default: the whole
  of the kind's ceiling.

### `[[boot]] client`

The client end of a connection.

- `name` -- name, required. As for `serve`.
- `kind` -- string, required. `"client"`.
- `tag` -- count, required. As for `system`.
- `protocol` -- name, required. The protocol package's name.
- `rights` -- list of `pipe-inlet` right names, optional. Default: the whole
  of the kind's ceiling (`post`, `wait`, `transfer`, `mint`). The inlet the
  stock root mints for the record has the keep mask and `transfer`, which the
  give checks, and the process receives the keep mask. A server that keys its
  clients by their connection takes a sibling to be the same client, so its
  clients name `rights` without `mint`.

### `[[boot]] memory`

A pool the image gives the process.

- `name` -- name, required. Unique among the process's memory records.
- `kind` -- string, required. `"memory"`.
- `tag` -- count, required. As for `system`.
- `rights` -- list of `pool` right names, optional. Default: the whole of
  the kind's ceiling. The image binds the record to a `[[pool]]`.

### `[[boot]] blob`

The image's archive, which the stock root gives as a read-only `Memory`
(`[archive]` in an image description). A process has at most one, and an
image with an `[archive]` has exactly one process with it.

- `name` -- name, required. Unique among the process's blob records.
- `kind` -- string, required. `"blob"`.
- `tag` -- count, required. As for `system`.

The record is given with the `map` right of `memory` and no other, so the
process can read the archive and cannot map it executable, extend it or pass
it on. Its `[ceilings]` `memory` must keep `map`.

### `[[boot]] mounts`

The mount handles of a namespace server that hosts mounts: the serving end of
a connection for each mount an image's `[[mount]]` entries make on it. A
process has at most one. It takes the build input `mountconfig`, which the
builder writes (see [mountconfig](#mountconfig)).

- `name` -- name, required. Unique among the process's mounts and mount
  records.
- `kind` -- string, required. `"mounts"`.
- `tag` -- count, required. The tag of the host's first mount in the image,
  the next tag for its second, and so on; the `count` tags from it are the
  record's, and no other record may take one of them.
- `count` -- count, required, at least 1. The most mounts the process hosts.
  An image that mounts more on it is refused.
- `dirs` -- list of paths, optional. The directories of the process's own tree
  a mount may be made over, each a canonical absolute path (no `.`, `..`,
  empty component or trailing `/`). A server whose tree is another's, as
  `namespaced`'s is its `/` mount's, lists none.
- `rights` -- list of `pipe-outlet` right names, optional. Default: the whole
  of the kind's ceiling. The keep mask each record is given with.

### `[[boot]] mount`

The mount handle of a process that is mounted: the inlet of the connection its
host serves, through which it sends `Mount`. A process has at most one, and is
mounted once.

- `name` -- name, required. As for `mounts`.
- `kind` -- string, required. `"mount"`.
- `tag` -- count, required. As for `system`.
- `rights` -- list of `pipe-inlet` right names, required, and never `mint`.
  The handle is the process's identity at its host, which takes whatever
  arrives on the connection as this mount's, so no copy of it may exist; a
  record without `rights`, or one that names `mint`, is refused.

### `[ceilings]`

The table is complete when present: a kind it does not list gets no rights.
Each key is a kind of handle, and its value lists the rights of that kind the
process may hold, each by its name in kebab case (`map-execute`). Without the
table the process keeps the launcher's ceilings but for the opt-in rights,
which it asks for here and its image must grant. A table that withholds a
right the program's runtime spends is refused by name. Each key is a list of
right names, optional.

- `process` -- rights of Process handles.
- `thread` -- rights of Thread handles.
- `event` -- rights of Event handles.
- `waiter` -- rights of Waiter handles.
- `interrupt` -- rights of Interrupt handles.
- `clock` -- rights of Clock handles.
- `timer` -- rights of Timer handles.
- `memory` -- rights of Memory handles.
- `iomemory` -- rights of IoMemory handles.
- `mapping` -- rights of Mapping handles.
- `pool` -- rights of Pool handles.
- `pipe-inlet` -- rights of the receiving end of a connection.
- `pipe-outlet` -- rights of the serving end of a connection.
- `pipe-reply` -- rights of a reply handle.
- `pipe-request` -- rights of a request handle.

The System rights are not a ceiling: they stay on the `system` record.

### `[quota]`

Each key is an optional count of the objects of a kind the process may hold.
It replaces the image's quota default for that kind. See
[Quota keys](#quota-keys) for the keys. `threads` may not be 0, since the
process's first thread is charged to it, and `handles` may not be below what
the process holds when it starts (one per record, its Process handle, a
Mapping per window, its main thread's Thread handle for a program written
with `main`, and each grown heap's handles).

- `threads` -- count. Threads, the process's first included.
- `events` -- count. Events.
- `waiters` -- count. Waiters.
- `timers` -- count. Timers.
- `memories` -- count. Memory objects, heaps' pools included.
- `iomemories` -- count. IoMemory objects.
- `mappings` -- count. Mappings.
- `pipes` -- count. Connections.
- `handles` -- count. The process's handle table.
- `attachments` -- count. Attachments to Waiters.

### `[build]`

- `inputs` -- list of names, optional. The build inputs the process takes: a
  Saw module of the same name the image supplies by a path. A name must be
  a Saw identifier (no `-`), since the program imports the input by it.
  Declare an input for a value that differs per board or per image, such as a
  pin table.
- `defaults` -- table of input name to path, optional. The file an input takes
  when the image or board gives none. Each key must be one of `inputs`.
- `env` -- table of input name to source, optional. The inputs an image may
  take from the build environment. The only source is `"wifi"`. Each key must
  be an input with a default, since the default, a stub, is what stands when
  the environment gives nothing. See [Environment inputs](#environment-inputs).
- `keys` -- table of build key name to list of values, optional. The build
  keys an image must choose from when it runs this process, such as the flash
  read the process's speed depends on. Each name is a build key of the image's
  board. An image that runs the process must state each of these keys in its
  own `[keys]`, at one of the listed values: an image that states none is
  refused, naming the process and the key, and one that states another value,
  naming the process, the key and the value. No default is inferred, since
  what an unstated key builds at is the profile's. A board without the key
  refuses the image.
- `oz` -- boolean, optional, default `true`. Build the process for size
  (`blade build --optimize size`, which covers its Saw code and its C). Set it
  `false` for a program that wants speed over size (`--optimize speed`).

### `[heap.NAME]`

Each table is a heap over a pool the launcher gives the process under the
heap's slot's tag (`bootplan.HEAP_TAG` and up), which the runtime grows the
heap into from the pool's front and takes shares from its back. `NAME` is a
Saw identifier, and heaps are kept in slot order. `[heap.default]` is slot 0,
which the global allocator asks before the built-in heap; any other name is a
named heap a program reaches as `sos.Heap<SLOT>`.

- `len` -- size, required. The pool's bytes, the heap and its shares
  together. Held to the board's word, grain and RAM where the image binds it.
- `slot` -- count, required for a named heap and refused on `default`. From 1
  to one below `bootplan.MAX_HEAPS`, unique among the heaps.
- `ram` -- string, optional, only `"fast"`. Default: the image's `heap-ram`
  for the heap, else the board's `[ram.default] pool`. The pool must lie in a
  fast range.

### Band maps

A `bands` value that is a table names all eight bands by the names root's
`[sos.priorities]` uses, each at a level from 0 to 7. The levels never fall as
the band rises. Each key is a level, required.

### `bands table`

- `background` -- level 0 to 7. The lowest band, for idle threads.
- `low` -- level 0 to 7.
- `normal` -- level 0 to 7. The band a thread has by default.
- `high` -- level 0 to 7.
- `rt0` -- level 0 to 7.
- `rt1` -- level 0 to 7.
- `rt2` -- level 0 to 7.
- `rt3` -- level 0 to 7. The highest band.

### `[fragments]`

Linker-script lines for the prebuilt libraries of a process that the Xtensa
process script (`hal/xtensa-common/user/user.ld`) does not name. Each key is a
list of input-section patterns, optional, written one to a line inside the
braces of the script's rule of that name. A line holding a line break or a
brace is refused. No other board's script reads them.

- `text` -- patterns placed in `.text`.
- `rodata` -- patterns placed in `.rodata`.
- `data` -- patterns placed in `.data`.

## Image description

An image description says which board an image is for, which processes it
holds and how each binds to the board. It is TOML in a product's `images/`
(`templates/product/README.md`) and in `tests/images/`.

```toml
format = 1

[image]
name = "logger"
board = "esp32s3"
tick = true
console = "console.uart"

[keys]
clock = "pll240"

[root]
package = "stock"

[[process]]
name = "console"
package = "sawos:drivers/svc-uart-esp32s3"
device = { uart = "UART0" }
quota = { handles = 20 }

[[process]]
name = "app"
package = "app"
ceilings = { memory = ["map"] }
```

A package is `sawos:` and a path in the sawos tree, or a path from the
product's root. With `package = "stock"` the root is the stock root, which
launches the image's processes as the plan the builder writes says; any other
package is a hand-written root, whose processes give only `name` and
`package`, and which alone has `[rows]`. Only the stock root has `[system]`,
`[[setup]]`, `console`, `spawner`, `arena` and `heap-ram`.

### `(top level)`

- `format` -- integer, required. Always `1`.
- `image` -- table, required. See `[image]`.
- `limits` -- table, optional. Default: the board's `[limits.default]`.
  See `[limits]`.
- `keys` -- table, optional. The board's build keys the image chooses. See
  [Keyed modules](#keyed-modules).
- `root` -- table, required. See `[root]`.
- `system` -- table, optional, stock root only. See `[system]`.
- `setup` -- array of `[[setup]]` tables, optional, stock root only. The
  register writes the stock root makes before it launches anything, in file
  order.
- `process` -- array of `[[process]]` tables, required. The processes the
  image runs.
- `pool` -- array of `[[pool]]` tables, optional. The pools processes' memory
  records bind to.
- `rows` -- table, optional, hand-written root only. See `[rows]`.
- `archive` -- table, optional, stock root only. The files the image's file
  server reads. See `[archive]`.
- `mount` -- array of `[[mount]]` tables, optional, stock root only. The
  namespace servers mounted into one another.

### `[image]`

- `name` -- name, required. The image's name.
- `board` -- name, required. The `name` of the board description the image is
  read against; it must be that board's.
- `tick` -- boolean, required. Whether the kernel's timer tick runs, which
  preemption and timeouts need.
- `console` -- `PROCESS.RECORD`, optional, stock root only. A serve record of
  `uartproto` that serves the image's console. Every process but the one
  serving it is given an inlet of that connection under
  `bootplan.CONSOLE_TAG`, so a program written with `main` prints through it,
  and its process alone may name the `console` System right.
- `spawner` -- process name, optional, stock root only. The process the stock
  root gives the spawner's seven System rights (`process-create`, `mint`,
  `slab-donate`, `tier-get`, `stats-region-map`, `interrupt-bind` and
  `process-observe`), which a declaration names in its `system` record's
  `rights`. The rights are that process's alone: a declaration of any other
  process that names one is refused, as in an image that names no spawner,
  and a `spawner` that names no process of the image is refused. An image's
  `[system] rights` cannot name them.
- `arena` -- size, optional, stock root only. The built-in heap of each
  process whose declaration states no `arena`, and of each program of the
  archive, which has none. Set it when most of the
  image's processes need more than 4 KiB.
- `heap-ram` -- string, optional, stock root only. The name of the board's
  RAM range every heap's pool lies in, for a heap with no range of its own
  (a process's `heap-ram`). Default: the board's `[ram.default] pool`.

### `[limits]`

The slab capacities and quota defaults the image asks of the kernel. The
table has the keys of the board's `[limits.default]`, and each key stated
here replaces the board's. The kernel's floors stand for any kind a table
does not state, and the builder derives the totals that follow from the plan,
so a key states a total above the derivation and never below it. A total is
at least its kernel floor: an image raises a limit and never lowers one.

- `processes` -- count. Process slots: the most processes the image runs.
- `threads` -- count. Thread slots, at least one per process.
- `events` -- count. Event slots.
- `waiters` -- count. Waiter slots.
- `interrupts` -- count. Interrupt slots.
- `timers` -- count. Timer slots.
- `memories` -- count. Memory slots.
- `iomemories` -- count. IoMemory slots.
- `pipes` -- count. Connection slots.
- `records` -- count. Process record slots.
- `attachments` -- count. Attachment slots, at least events, interrupts,
  timers and records together.
- `mappings` -- count. Mapping slots.
- `handle-blocks` -- count. The handle blocks the machine boots with, at
  least what root's table and each child's `handles` past the table need.
- `root-handles` -- count. Root's handle table, rounded up to a whole block.
  For a stock root the builder reads the table off the plan, which this key
  may raise and never lower. A hand-written root has no plan, and states it
  here.
- `quota` -- table. The quota defaults each child starts with. See
  `[limits] quota`.

### `[limits] quota`

The defaults each created process's quota starts with, each at least the
compiled default and below its slab's capacity. A key left out keeps the
compiled default. See [Quota keys](#quota-keys) for the meanings.

- `threads` -- count.
- `events` -- count.
- `waiters` -- count.
- `timers` -- count.
- `memories` -- count.
- `iomemories` -- count.
- `mappings` -- count.
- `pipes` -- count.
- `handles` -- count.
- `attachments` -- count.

### `[root]`

- `package` -- string, required. `"stock"` for the stock root, or the path of a
  hand-written root's package.

### `[system]`

The System rights a stock root's process keeps when its declaration's `system`
record names no `rights`. The rights are held to the launch convention's five:
an image narrows them and never widens them.

- `rights` -- list of System right names, optional. Default: the five, or in
  an image that names a console the four without `debug`. An empty list gives
  such a process none.

### `[[setup]]`

One register write the stock root makes at start-up, such as enabling a
peripheral's clock. Exactly one of `set`, `clear` and `write` is given.

- `register` -- reference, required. `DEVICE.REGISTER` or one element
  `DEVICE.ARRAY[i]` of the board's device.
- `set` -- 32-bit word. Sets those bits, leaving the rest.
- `clear` -- 32-bit word. Clears those bits, leaving the rest.
- `write` -- 32-bit word. Writes the word whole.

### `[[process]]`

- `name` -- name, required. The process's name, which names its files: unique,
  not `root` in any case, and not differing from another's only by case.
- `package` -- path, required. The process's package, in the form above.
- `device` -- table of need name to reference, optional. Binds each device
  need of the declaration (`[[boot]]` window or line) to a device of the
  board: `DEVICE`, `DEVICE.REGISTER`, `DEVICE.ARRAY[i]` or
  `DEVICE.ARRAY[i..=j]`. A whole device is required unless the need is a
  `part`. Set it to say which of the board's devices the process drives.
- `inputs` -- table of input name to path or `env`, optional. The value of
  each build input the declaration lists, a path to a Saw module. The word
  `env` has the builder write the module from the environment (see
  [Environment inputs](#environment-inputs)); a file that is itself called
  `env` is written `./env`. An input left out takes its declaration's
  default, which the board may also fix.
- `ram` -- name, optional. Default: the board's `[ram.default] process`. The
  board RAM range the process's region lies in: a range with
  `use = "process"`, whose bytes the runtime's atomics work on.
- `quota` -- table, optional. The process's own quota. See
  `[[process]] quota`.
- `arena` -- size, optional. Default: the declaration's `arena`. The bytes of
  the process's built-in heap in this image. Set it with `quota` for a server
  that makes its tables as long as its rows, as the namespace servers do
  (`drivers/nsport/src/rows.saw`): a longer row needs a larger heap.
- `clients` -- table of record name to `PROCESS.RECORD`, optional. Binds each
  client record of the declaration to the serve record of another process.
- `pools` -- table of record name to pool name, optional. Binds each memory
  record of the declaration to a `[[pool]]`. Every pool is bound once.
- `heap-ram` -- table of heap name to range name, optional. The board's RAM
  range the heap's pool lies in. Default: the image's `heap-ram`, else the
  board's `[ram.default] pool`. The range must take atomics.
- `on-exit` -- string, optional, `"report"` or `"shutdown"`. Default
  `"report"`. What the stock root does when the process ends. Either way the
  console says `root: NAME ended status=WORD`. `"report"` does no more, and the
  machine stops with status 0 once every process has ended. `"shutdown"` stops
  the machine: with the low byte of the process's exit code (1 if the code is
  not 0 and that byte is), or with 1 if it faulted or was killed. Set
  `"shutdown"` for a process whose end ends the run.

  A server is a process whose declaration has a `serve`, `mounts` or `mount`
  record. In an image that names a `spawner`, every server but the spawner
  must state `on-exit`; one that leaves it out is refused, so that the image
  does not go on without a server by oversight. A server there that says
  `"shutdown"` cannot end the run well: if it exits 0 while other processes
  run, the console adds `root: NAME ended while the image was running` and the
  machine's status is 1. If the program or the spawner that ends the run has
  ended already, the server ended because its clients were gone, and the
  status is that process's.
- `ceilings` -- table, optional. Narrows the process's declaration's
  ceilings for the kinds it lists: the effective ceiling is their
  intersection, and an opt-in right is in it only when the declaration asks
  and the image grants. See `[[process]] ceilings`.
- `bands` -- string or table, optional. Replaces the declaration's `bands`,
  in the same forms (see [Band maps](#band-maps)). Set it to clamp a driver
  whose declaration asks for a wider map than the image's processes may hold.
- `cores` -- list of core numbers, optional. Replaces the declaration's
  `cores`. The board must have each.
- `core` -- core number, optional, one of `cores`. Replaces the declaration's
  `core`.

### `[[process]] quota`

The process's quota, which replaces the image's default for each kind it
states. See [Quota keys](#quota-keys). Each key is an optional count.

- `threads` -- count.
- `events` -- count.
- `waiters` -- count.
- `timers` -- count.
- `memories` -- count.
- `iomemories` -- count.
- `mappings` -- count.
- `pipes` -- count.
- `handles` -- count.
- `attachments` -- count.

### `[[process]] ceilings`

Each key is a kind of handle by the names of a declaration's `[ceilings]`,
and its value the list of rights of that kind the image lets the process
keep. A kind it does not list is left as the declaration says. A kind that is
`system`, is no kind, or lists a right the kind lacks is refused.

- `process` -- list of right names.
- `thread` -- list of right names.
- `event` -- list of right names.
- `waiter` -- list of right names.
- `interrupt` -- list of right names.
- `clock` -- list of right names.
- `timer` -- list of right names.
- `memory` -- list of right names.
- `iomemory` -- list of right names.
- `mapping` -- list of right names.
- `pool` -- list of right names.
- `pipe-inlet` -- list of right names.
- `pipe-outlet` -- list of right names.
- `pipe-reply` -- list of right names.
- `pipe-request` -- list of right names.

### `[[process]] bands table`

The same eight bands as a declaration's map, each a level from 0 to 7 that
never falls as the band rises.

- `background` -- level 0 to 7.
- `low` -- level 0 to 7.
- `normal` -- level 0 to 7.
- `high` -- level 0 to 7.
- `rt0` -- level 0 to 7.
- `rt1` -- level 0 to 7.
- `rt2` -- level 0 to 7.
- `rt3` -- level 0 to 7.

### `[[pool]]`

A pool of memory the image carves out for processes to share or own.

- `name` -- name, required. Unique among pools.
- `len` -- size, required. The pool's bytes, which the board's word must hold.
- `ram` -- name, optional. Default: the board's `[ram.default] pool`. The
  board RAM range the pool lies in.
- `unused` -- boolean, optional. Default false. True makes a pool that is bound
  to nothing on purpose: the image places it, in image order before any
  process's region, for the memory it takes, as a gap nothing writes. A pool
  without it is bound once.

### `[rows]`

A hand-written root's rows, in row order: what the kernel hands it as handles
before it runs.

- `devices` -- list of references, optional. Whole devices of the board, each
  once.
- `pools` -- list of pool names, optional. Each must be a `[[pool]]`.

### `[archive]`

A `cpio` "newc" archive the builder writes and the stock root gives, as a
read-only `Memory` row, to the process whose declaration has a `blob` record.
The archive is built for a board that translates, whose every process links at
one address, so a package in it runs in whatever region it is given. Each
directory the entries' paths run through is in the archive, whether it is
listed or not. Every id, time and device number in it is 0, a directory has
two links and a file as many as it has names; a file's names follow each
other and only the last carries the data, as `cpio` writes hard links.

- `files` -- list of entries, required. Each is an inline table (see
  `[archive] files`), in the order the archive lists them.

### `[archive] files`

One entry of `files`. Exactly one of `package`, `link`, `dir` and `file`.

- `path` -- path, required. The entry's canonical absolute path in the
  archive (no `.`, `..`, empty component or trailing `/`, each component at
  most 255 bytes, the whole at most 4096). A path appears once, and nothing
  lies under a file.
- `package` -- path, optional. A package, in the form of a process's
  `package`, which the builder builds and whose image is the entry's bytes.
  Mode 0o755.
- `link` -- path, optional. The `path` of a `package` or `file` entry, which
  this entry is a hard link to. It takes that entry's mode, and a link to a
  link or a directory is refused.
- `dir` -- boolean, optional. `true` for a directory. Mode 0o755. A mount
  point is one.
- `file` -- path, optional. A host file, in the form of a process's `package`,
  whose bytes are the entry's. Mode 0o644.
- `mode` -- integer, optional. The permission bits, at most 0o7777. Not on a
  `link`.

### `[[mount]]`

A namespace server mounted into another. The stock root makes one connection
for each, gives its outlet to the host under a tag of the host's `mounts`
record (the record's own for the host's first mount in the image, the next
for its second) and its inlet to the server under the tag of the server's
`mount` record, and the builder writes the host's mount points into its
`mountconfig`.

- `host` -- name, required. The process whose namespace the point is in. Its
  declaration has a `mounts` record, and the image mounts no more on it than
  the record's `count`.
- `at` -- path, required. The mount point, a canonical absolute path in the
  host's namespace, or `/` for its root. Other than `/`, it is a directory of
  the host's tree: one of its `mounts` record's `dirs`, one of the archive's
  directories when the host's `/` is served by the process with the archive,
  or one of the tree served by the process mounted at the host's `/`. A host
  has one mount at a point.
- `server` -- name, required. The process mounted there. Its declaration has
  a `mount` record, and a server is mounted once. A process is not mounted on
  itself, and its `Normal` band may not be above its host's.

## mountconfig

A process whose declaration has a `mounts` record lists the build input
`mountconfig` in `[build] inputs`, with no default and no source, and gives no
path for it in an image: the builder writes the module from the image's
`[[mount]]` entries on the process, in their order. It exports:

- `MOUNTS`, an `Int`: how many mounts the image makes on the process.
- `mount_tag(index) -> UInt`: the tag mount `index`'s handle is given under,
  and 0 past the last.
- `mount_path(index) -> String`: mount `index`'s point, and empty past the
  last.

## Keyed modules

A board's `[keys.NAME]` tables declare build keys, and an image's `[keys]`
chooses a value for each. A key is a module of the kernel compiled from one of
several directories: the board lists the module as a path ending in `*`
(`s3clock=keys/clock-*`) in `[board] modules`, a key names that module and
lists its `values`, and the image's `[keys]` gives `NAME = "value"`, which
compiles the module from the path with the value in place of the `*`
(`xtal40` is `keys/clock-xtal40`). A key an image does not state keeps the
directory the profile maps. An image's `[keys]` table has no fixed names, so
it has no key list here: each key is one of its board's build keys, and each
value one of that key's.

A board with `[hot]` also has the `hot` key, which chooses groups of kernel
functions for the board's fast memory: `none`, `all`, or group names joined by
`-` in the order the board's regions list them.

## Quota keys

A quota caps the objects of each kind a process may hold. The same ten keys
appear in a declaration's `[quota]`, in an image's `[[process]] quota` and in
the `quota` of a `[limits]` table, where they are the defaults.

- `threads` counts Thread objects, a process's first included.
- `events`, `waiters` and `timers` count Events, Waiters and Timers.
- `memories` and `iomemories` count Memory and IoMemory objects.
- `mappings` counts Mappings, one per window and per mapped heap pool.
- `pipes` counts connections.
- `handles` is the process's handle table length.
- `attachments` counts the attachments the process makes to Waiters, its own
  or another's, until each ends.

## Environment inputs

A build input a declaration lists in `[build] env` may be given the value
`env` in an image's `[[process]] inputs`. The builder then writes the input's
module from the environment variables `SAWOS_WIFI_SSID` and
`SAWOS_WIFI_PASSPHRASE` into the process's build directory, mode 0600, in
place of copying a file. Where the variables are unset the input's default,
the stub, stands. The builder prints
`PROCESS: input NAME from the environment` or
`PROCESS: input NAME is the stub (SAWOS_WIFI_SSID not set)` and never a
value, and the values go nowhere else: not into a message, a log or a file
but that module. The gate's builds always use stubs and strip the variables
from every environment. Credentials come from the environment and never from
the tree.

## svc-net's inputs

The network server (`drivers/svc-net`) takes two build inputs, each a Saw
module an image's `[[process]] inputs` names by path.

- `netconfig` exports `setup() -> Setup`: how the interface gets its address
  (`Setup.Dhcp`, `Setup.Static`, `Setup.DhcpDns`). Its default is DHCP.
- `nettiming` exports `timing() -> Timing`, the limits the server gives up
  at (`netserve.Timing`):
  - `arp_pending_ms`: how long a frame waits on its next hop's address
    before it is dropped;
  - `dns_tries`: how many times a `Resolve`'s query goes out before the
    `Resolve` is answered `TimedOut`.

  Its default, `Timing.standard()`, is 3000 ms and 3 tries. A retry keeps its
  protocol interval whatever is set (ARP asks again each second, a DNS query
  goes again each second): only how long the server keeps trying moves. An
  image that must not give up on a stalled peer states a `nettiming` with
  limits far past any stall.

## board.toml

A board description is one complete file in each HAL directory; a board that
is a variant of another (a build profile) has a HAL directory and a file of
its own, and nothing is inherited. It says what the machine is: its memory,
its devices, the flash an in-place image lives in, and the build keys.

```toml
format = 1

[board]
name = "riscv32-virt"
triple = "riscv32-unknown-none-elf"
tier = "isolated"
hal = "hal/riscv32"
placement = "copied"
modules = ["rv32core=../riscv32-common/kernel"]
cflags = ["-march=rv32imac_zicsr", "-mabi=ilp32"]
cores = 2

[emulator]
program = "qemu-system-riscv32"
args = ["-M", "virt", "-bios", "none"]

[ram.kernel]
use = "kernel"
speed = "fast"
base = 0x8000_0000
len = 0x20_0000
atomics = true

[ram.default]
process = "ram"
pool = "ram"

[types.ns16550]
inputs = ["uartpins"]

[devices.UART0]
type = "ns16550"
base = 0x1000_0000
len = 0x1000
line = 10
kernel = true
registers.LSR = { offset = 0x14 }
```

### `(top level)`

- `format` -- integer, required. Always `1`.
- `board` -- table, required. See `[board]`.
- `emulator` -- table, required. See `[emulator]`.
- `ram` -- table of `[ram.NAME]` tables and `[ram.default]`, required.
- `flash` -- table, required for an in-place board and refused otherwise.
  See `[flash]`.
- `types` -- table of `[types.NAME]` tables, optional. The board inputs
  each device type may fix.
- `devices` -- table of `[devices.NAME]` tables, optional.
- `limits` -- table, optional. See `[limits]`.
- `keys` -- table of `[keys.NAME]` tables, optional. See
  [Keyed modules](#keyed-modules).
- `lines` -- table, optional. See `[lines]`.
- `hot` -- table, optional. The kernel's hot path. See `[hot]`.
- `cache` -- table, optional. See `[cache]`.

### `[board]`

- `name` -- name, required. The name an image's `board` gives.
- `triple` -- string, required. The target triple; its architecture sets the
  board's word, 4 or 8 bytes.
- `tier` -- string, required, `"isolated"` or `"flat"`. Whether the kernel
  protects memory from a process (isolated) or only checks handles, rights
  and quotas (flat).
- `hal` -- path, required. This file's directory, from the tree's top.
- `placement` -- string, required, `"copied"`, `"in-place"` or
  `"translated"`. How a process's image reaches its region: copied into RAM,
  executed in place from flash, or through the flash MMU's translation.
- `modules` -- list of `NAME=PATH`, required. The kernel's extra module
  paths, relative to the HAL directory (but `hal`, which names that directory
  from the tree's top). A path ending in `*` after the part every choice's
  name starts with is a keyed module.
- `cflags` -- list of strings, required. The flags the board's C is built
  with.
- `cores` -- count 1 to 8, optional, default 1. How many cores the kernel runs
  on, the HAL's `CORES`. A process's declaration may place it on core 0 up to
  one below it.
- `cpu` -- string, optional. The processor sawc compiles the kernel for,
  which `cflags` must name as `-mcpu=`. Default: the triple's default.
- `root-region` -- name, optional. A plain module of `modules` whose
  `ROOT_REGION_TOP` the builder writes for each image it places, so root's
  region follows root's measured need. Default: the HAL's own number.
- `kernel-optimize` -- string, optional, `"size"` or `"speed"`. The level the
  board's kernels are compiled at: `-Oz` for size, `-O2` for speed. Default
  `"size"`. A board whose fast memory holds the kernel's hot path stays at
  size; one with room to spare may take speed.

### `[emulator]`

- `program` -- string, required. The emulator's executable.
- `args` -- list of strings, required. Its arguments, ahead of those the
  harness adds.

### `[ram.NAME]`

One RAM range. Exactly one has `use = "kernel"`, and ranges do not overlap.
The names `default`, `fast` and `slow` are reserved.

- `use` -- string, required: `"kernel"`, `"process"` or `"rom"`. A kernel
  range holds the kernel, a process range holds process regions and pools,
  and a rom range is memory the mask ROM keeps for itself, in which nothing
  is placed.
- `speed` -- string, required: `"fast"` or `"slow"`. A kernel range is never
  slow. A process's `ram = "fast"` needs a fast range.
- `base` -- address, required.
- `len` -- size, required. A range runs no further than the address space.
- `atomics` -- boolean, optional, default `false`. The processor's word
  atomics work here. A process's region and a heap's pool take only such a
  range, since the runtime's locks and heap table are atomic words.

### `[ram.default]`

The ranges a process and a pool take when an image names none. Both must name
a process range.

- `process` -- name, required. A `[ram.NAME]` range.
- `pool` -- name, required. A `[ram.NAME]` range.

### `[flash]`

An in-place board's flash: where the part's ROM starts the image and where
the image's pieces live.

- `chip` -- string, required. The part, as esptool names it.
- `base` -- address, required. Where the part's flash begins.
- `len` -- size, required. The flash's length.
- `boot` -- table, required. How the ROM starts the image. See
  `[flash] boot direct` and `[flash] boot esptool`.
- `ibus` -- table, required. The code window.
- `dbus` -- table, required. The data window.
- `root-slot` -- table, required. Root's flash slot.
- `slots` -- table, required. The range the builder divides among the image's
  children, whole pages from a page boundary and disjoint from root's slot.
- `page` -- size, required, a power of two. The flash MMU's page.

### `[flash] boot direct`

The ROM reads a word at `magic-at` and enters the image.

- `format` -- string, required. `"direct"`.
- `magic-at` -- offset, required. Where in the flash the 8 bytes the ROM reads
  lie.

### `[flash] boot esptool`

The ROM loads an image of esptool's format from flash offset `at`.

- `format` -- string, required. `"esptool"`.
- `at` -- offset, required. On a 4-byte boundary, below root's slot and the
  slot range, with room for the 24-byte header.
- `chip-id` -- integer, required. The chip the header names, in 16 bits.
- `mode` -- string, required: `"qio"`, `"qout"`, `"dio"` or `"dout"`. The
  flash mode.
- `speed` -- string, required: `"40m"`, `"26m"`, `"20m"` or `"80m"`. The
  flash speed, held with the flash's length to a byte of the header.

### `[flash] ibus`, `[flash] dbus`, `[flash] root-slot` and `[flash] slots`

Each is a span of the flash, `{ base = ..., len = ... }`. `ibus` and `dbus`
state their own `len`, which the profile's `instruction_bytes` and
`data_bytes` must match; `root-slot` and `slots` lie inside the flash.

- `base` -- address, required. Where the span begins.
- `len` -- size, required. The span's bytes.

### `[types.NAME]`

The board inputs the instances of a device type may fix. A type no device has
is refused, and a board input belongs to one type.

- `inputs` -- list of names, required. The board inputs, each a Saw
  identifier a device's `inputs` may give a path for.

### `[devices.NAME]`

One device. It states `line` or `lines` or neither, never both.

- `type` -- name, required. A `[types.NAME]` the board has, or any type name
  a process's declaration may need.
- `base` -- address, required. The device's register window.
- `len` -- size, required. The window's bytes.
- `line` -- count, optional. The device's one interrupt line: the same as
  `lines = { line = N }`. It is not reserved and is below `[lines] count`.
- `lines` -- table of name to line number, optional. A device with several
  lines names each, and a process's `line` record picks the one it takes.
  Must have at least one entry, each number unique within the device. Two
  devices may share a number, since a source is a different device's on the
  part and on an emulator; an image binds a number once.
- `kernel` -- boolean, optional, default `false`. This is the console the
  kernel prints through.
- `registers` -- table of name to `[devices.NAME] registers` tables,
  optional. Named registers, which `[[setup]]` and a part window may name.
- `arrays` -- table of name to `[devices.NAME] arrays` tables, optional.
  Named arrays of registers.
- `inputs` -- table of board input name to path, optional. Fixes a board
  input of the device's type to a value for every process that drives the
  device. Each key must be an input of the type.

### `[devices.NAME] registers`

Each register is a table under its name, a register and an array of one device
never sharing a name. It lies inside the device's window, on a 4-byte
boundary, and is 4 bytes.

- `offset` -- offset, required. From the device's base.

### `[devices.NAME] arrays`

Each array is a table under its name, with the same rules as a register.

- `offset` -- offset, required. From the device's base, to element 0.
- `stride` -- size, required. Bytes between elements, a multiple of 4.
- `count` -- count, required, at least 1. Elements, all inside the window.

### `[limits]`

- `default` -- table, required when `[limits]` is present. See
  `[limits.default]`.

### `[limits.default]`

The limits an image that states none of its own is given. It has the keys of
an image's `[limits]`, with the same meanings. The builder plans them against
the shipping kernel, and a default below its floor or breaking a derivation
fails the build.

- `processes` -- count. Process slots.
- `threads` -- count. Thread slots.
- `events` -- count. Event slots.
- `waiters` -- count. Waiter slots.
- `interrupts` -- count. Interrupt slots.
- `timers` -- count. Timer slots.
- `memories` -- count. Memory slots.
- `iomemories` -- count. IoMemory slots.
- `pipes` -- count. Connection slots.
- `records` -- count. Process record slots.
- `attachments` -- count. Attachment slots.
- `mappings` -- count. Mapping slots.
- `handle-blocks` -- count. Handle blocks the machine boots with.
- `root-handles` -- count. Root's handle table.
- `quota` -- table. The default quotas.

### `[limits.default] quota`

The same ten counts as `[limits] quota` of an image description: the quota
defaults each child starts with.

- `threads` -- count.
- `events` -- count.
- `waiters` -- count.
- `timers` -- count.
- `memories` -- count.
- `iomemories` -- count.
- `mappings` -- count.
- `pipes` -- count.
- `handles` -- count.
- `attachments` -- count.

### `[keys.NAME]`

One build key. `NAME` is the key an image's `[keys]` states.

- `module` -- string, required. A keyed module of `[board] modules`, named by
  no other key.
- `values` -- list of names, required, at least one. The values an image may
  choose, each the directory of the module's path with the value in place of
  its `*`. A key may not be named `hot` on a board with `[hot]`.

### `[lines]`

- `reserved` -- list of counts, required. Interrupt lines no device may have.
- `count` -- count, optional, at least 1. The interrupt controller's sources:
  a line is 0 to `count` - 1. Default: unchecked.

### `[hot]`

Where the kernel's hot path goes. The tree's `kernel/hot.txt` lists groups of
kernel functions, each HAL adds a list of its own, and the kernel's script
links the groups an image chooses (its `hot` key) into the regions named here.
A board without `[hot]` places nothing.

- `list` -- path, required. The HAL's own list, from its directory.
- `default` -- string, required. The `hot` key's value when an image states
  none: `none`, `all`, or group names joined by `-` in region order.
- `regions` -- table of `[hot.regions.NAME]` tables, required, at least one
  region besides the gather. Each group is in exactly one region.

### `[hot.regions.NAME]`

One region of fast memory. `NAME` is lower case letters, digits and `_`, and
names the region's generated script pieces and symbols (`HOT_NAME_BASE`).

- `groups` -- list of names, required, at least one. The groups the region
  holds, none named `none` or `all` or containing `-`.
- `base` -- address, required. Where the region begins.
- `len` -- size, required. Its length with no group chosen.
- `limit` -- address, required. The address its growth may not pass.
- `grain` -- size, required, a power of two. Each group's growth rounds up to
  this.
- `gives` -- name, optional. The kernel `[ram.NAME]` whose start moves up as
  much as the region grows. Set it where the region lies in the kernel's
  range.

### `[hot.regions.text]`

The gather: the functions of the lists that no chosen group took, linked
contiguously at the head of the flash code between `_hot_text_start` and
`_hot_text_end`, so the flash-resident part of the hot path keeps its shape.
The region named `text` is the gather's and takes no other key.

- `gather` -- boolean, required, `true`. `false` is refused: leave the table
  out.

### `[cache]`

- `icache` -- table, required when `[cache]` is present. See
  `[cache.icache]`. The board must have a `[flash]`.

### `[cache.icache]`

The instruction cache in front of the flash's code window. `sosimage board`
holds `len`, `ways` and `line` to the HAL's `ICACHE_BYTES`, `ICACHE_WAYS` and
`ICACHE_LINE`, and the gather's block is held to `len`.

- `len` -- size, required. Bytes: `ways` times `line` times a whole number of
  sets.
- `ways` -- count, required, at least 1.
- `line` -- size, required, a power of two. Bytes per line.
- `shared` -- boolean, required. Whether the cache also serves the flash data
  window.
