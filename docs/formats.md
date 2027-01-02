# The description formats

An image is built from three kinds of hand-written TOML file, each read by
`tools/sosimage` and refused by name, with its line and column, when it breaks
a rule:

- a board's `board.toml`, one complete file in each HAL directory;
- a process's `process.toml`, beside the `Saw.toml` of each package the stock
  root launches;
- an image description, in a product's `images/` or in `tests/images/`.

The test runner's cases are files of a format of their own, the last section
here ([Case files](#case-files)).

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
- `optional` -- boolean, optional, default `false`. An image may leave the
  record unbound in `clients`: no connection is made, and the process finds no
  record under the tag, which it takes as the server being absent. A record
  that is not `optional` and is unbound is refused. An image that binds an
  optional record gets the connection as for any client, counted in the rows
  of both sides.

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
- `launch` -- array of `[[launch]]` tables, optional, stock root only. The
  programs the spawner starts at boot. See `[[launch]]`. (`[first]` is gone, and
  refused with what to write instead.)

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
- `base` -- boolean, optional. Default `false`. `true` makes the description
  a base that other images extend: it is read and held to its board like any
  image and is not built by itself, and may state `[[launch]]` entries. See
  [Extending a base](#extending-a-base).
- `extends` -- path, optional. The base this image is made over, in a
  package's form (`sawos:images/NAME.toml`, or a path from the product's
  root). An image that extends has no `board`, and states little besides
  this. See [Extending a base](#extending-a-base).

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
- `std` -- boolean, optional. `true` builds the package as an ordinary Saw
  program over the standard library's runtime, as an `[archive]` entry does
  (see `[archive] files`), and has the declaration of the runtime
  (`rt/stdport/process.toml`) in place of one of its own: its System handle, and
  the console of an image that names one. The program starts from root with one
  argument, the process's `name`, an empty environment, the root directory as
  its own and the stack the board grants, which is why `stack` is not a key
  here. Its heap is its arena: the entry's `arena`, else the declaration's
  64 KiB. Standard output and error are the console, and standard input is at
  its end.
- `clients` -- table of record name to `PROCESS.RECORD`, optional. Binds each
  client record of the declaration to the serve record of another process.
  Every client record is bound but an `optional` one.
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
listed or not. Every id and device number in it is 0, a directory has two
links and a file as many as it has names; a file's names follow each other and
only the last carries the data, as `cpio` writes hard links. The time of every
file, directory and link (a hard link has its file's) is the `time` its entry states, else the archive's
`time`, else 0 (1970-01-01): an image that states none comes out as it always
has, and an image comes out the same from the same tree, since no file takes
the time it was built at. The file server answers it as the modification,
change and access time, with 0 nanoseconds.

- `files` -- list of entries, required without `include`. Each is an inline
  table (see `[archive] files`), in the order the archive lists them.
- `include` -- list of inline tables, optional. The parts whose entries the
  archive takes, each a file of the same kind as a product's `images/` holds
  (see `[archive] include`, and "Part description"). The entries come in this
  order: the base's, those of the parts in the order they are first reached
  (what a part includes comes before its own), the image's own. A base states
  no `include`.
- `time` -- string, optional. The time of every entry that states none of its
  own, in UTC: `YYYY-MM-DD` (midnight) or `YYYY-MM-DDTHH:MM:SSZ`. A day or a
  second that does not exist, any other spelling, a time before 1970 and one
  past 2106-02-07T06:28:15Z, which the archive's 32-bit field cannot hold, are
  refused naming the key and the value. A part states times on its entries
  only: `time` in a part's `[archive]` is refused. An image that extends a base
  takes the base's `time` unless it states its own, which replaces it. A
  product dates the archive of an image over the stock base for programs
  (`images/std-arm64.toml`), which states none, with `time` in its own
  `[archive]`, beside the `files` or `include` that table has.

### `[archive] files`

One entry of `files`. Exactly one of `package`, `link`, `symlink`, `dir` and
`file`.

- `path` -- path, required. The entry's canonical absolute path in the
  archive (no `.`, `..`, empty component or trailing `/`, each component at
  most 255 bytes, the whole at most 4096). A path appears once, and nothing
  lies under a file.
- `time` -- string, optional. The entry's time, written as `[archive]`'s `time`
  is: a file, a package, a directory or a `symlink`. A directory the paths run
  through has the archive's time. Not on a `link`, which is its file and has the
  file's.
- `package` -- path, optional. A package, in the form of a process's
  `package`, which the builder builds and whose image is the entry's bytes.
  Mode 0o755.
- `link` -- path, optional. The `path` of a `package` or `file` entry, which
  this entry is a hard link to. It takes that entry's mode, and a link to a
  link, a symbolic link or a directory is refused.
- `symlink` -- string, optional. A symbolic link whose text is this value: 1 to
  4096 bytes, none a NUL. Nothing reads the text at build time, so it may name
  what the archive does not hold. Mode 0o777, one name, its own time, and no
  `mode`. Nothing lies under it.
- `dir` -- boolean, optional. `true` for a directory. Mode 0o755. A mount
  point is one.
- `file` -- path, optional. A host file, in the form of a process's `package`,
  whose bytes are the entry's. Mode 0o644.
- `mode` -- integer, optional. The permission bits, at most 0o7777. Not on a
  `link` or a `symlink`.
- `std` -- boolean, optional, only on a `package`. `true` builds the package as
  an ordinary Saw program over the standard library, as `procd` runs it: the
  package is the one a Mac builds with `blade build`, with no `[sos]` table, no
  `process.toml` and no word of this system in it, and the builder compiles it
  hosted over the runtime package `rt/stdport` through a file of its own for
  `blade build --image` (`OUT/NAME.image.toml`, whose paths are all relative to
  itself). A package with an `[sos]` table is refused with `std = true`, and one
  without is refused without it, each saying which to write. arm64 alone: a
  board whose triple is another's refuses it by name. Such a program has no
  declaration of its own: the process server gives it the descriptors its
  parent names, the runtime's one start reads the spawn record, and the
  program's `Saw.toml` is all it brings.
- `stack` -- integer, optional, only with `std = true`. The main stack's length
  in bytes: a whole number of 4096-byte pages, at most 0x10000000, and 0x100000
  (1 MiB) when the entry says none. The builder writes it into the program's
  link script (`STD_STACK_LEN`), the runtime's start makes a stack of that
  length from the process's pool with a guard below it, and `procd` says on the
  console that the program overflowed it. A package is built once, so two
  entries of it agree on `std` and `stack`. The program's arena is 64 KiB
  whatever the image's `arena` says: its heap grows in its pool.

### `[archive] include`

One include of `[archive]`: a part, a file whose `[part]` table says what it
is, and which an image takes archive entries from.

- `file` -- path, required. The part's file: a path from the root of the
  product the including file belongs to, `sawos:PATH` in the sawos tree, or
  `NAME:PATH` in the product NAME, which that product's `products.toml` names
  (see "products.toml"). No `..`.
- `skip` -- list of archive paths and launched programs' names, optional.
  Entries to leave out, each the canonical absolute `path` of an archive entry
  that the include brings, or the `name` of a `[[launch]]` entry it brings: one
  of the part's and of the parts it includes. One the include does not bring is
  refused, as is one named twice.

A part reached by several ways is included once: it is known by its product
and its path in it. A ring of includes is refused with its whole way. An entry
of a part is left out when the image skips its path in any of its includes, and
otherwise when every way to its part skips it; a skip concerns that part's
entry, and not an entry of the same path that another part or the image states.
A path stated twice after that is refused with both places, and the refusal
says that `skip` leaves one out; a link whose target was skipped is refused
naming the skip. The builder prints a line for each part it included, `part
NAME FILE, included by FILE`.

### `[[launch]]`

A program the spawner (`[image] spawner`) starts at boot, in an image, a base
or a part. The builder writes the entries as the spawner's build input
`launches`, so an image states the programs as data and not as a Saw file; an
image that gives that input a path as well is refused. The spawner's
declaration must have the input. The programs are launched in order, and none
waits for another: a program that needs a server asks it and waits there.
The order is the base's entries, then the parts' in the order their entries
come, then the image's own; an entry of the image with the name of an earlier
one overrides the keys it states and keeps the earlier one's place. A name
stated twice by the earlier files, or twice by the image, is refused with both
places. An include's `skip` takes names too, besides archive paths: a name
leaves out that program of the part it brings, as it does for an archive entry
(see `[archive]`), and an extending image's `[image] skip` names programs of its
base. At most 16 entries are launched, which is what `procd` has room for, and
more is refused; at most one has `terminal`.

- `name` -- name, required. What the image calls it, which overrides and `skip`
  name.
- `args` -- list of strings, required unless the entry overrides an earlier
  one. The program's argv. The first is its canonical absolute path, a file of
  the image's `[archive]` (a package, a file or a link; a directory or a path
  the archive lacks is refused). Words are printable ASCII.
- `env` -- list of strings, optional. Default: none. The program's
  environment, each `NAME=value` with a name. Words are printable ASCII.
- `terminal` -- boolean, optional. Default `false`. Whether the program has the
  console's terminal as its descriptors 0, 1 and 2 and its group in front. The
  others have `/dev/null` as 0 and the console's output as 1 and 2.
- `on-exit` -- string, optional, `"report"`, `"shutdown"` or `"restart"`.
  Default `"report"`. `"report"`: the console says how it ended and everything
  goes on. `"shutdown"`: the process server ends with its status, so the stock
  root stops the machine when the spawner's own `on-exit` is `"shutdown"`; this
  is the program an image is there for, and the one that is pid 1 when it is
  first. `"restart"`: it is launched again after a pause of 1 s that doubles to
  32 s and starts over once it has run a minute; the console says each
  restart. The process server ends, with status 0, when every program has been
  started, none is running or waiting to restart, and no process is left.
  See `docs/userspace.md`.

A program that cannot be launched is that entry's end, not the process
server's: `report` says why and goes on, `restart` tries again after the pause,
and `shutdown` ends the process server.

A whole example: a base that launches the shell, a part that launches the
network daemon, a part that launches `sshd` and includes the first, and an image
that includes the second. Including `sshd.toml` launches `sshd` with its
arguments, and the `network.toml` it includes launches the daemon it needs:

```toml
# images/box-base.toml: the base, `images/std-arm64.toml`'s servers and rows
# with the program the image is there for.
format = 1

[image]
name = "box-base"
base = true
# (board, tick, spawner, console, [limits], [[pool]], [[process]], [[mount]]:
# as `images/std-arm64.toml` has them)

[archive]
files = [ { path = "/bin/box", package = "box", std = true } ]

[[launch]]
name = "shell"
args = ["/bin/box", "sh"]
env = ["PATH=/bin", "HOME=/"]
terminal = true
on-exit = "shutdown"
```

```toml
# images/network.toml: a part
format = 1

[part]
name = "network"

[archive]
files = [ { path = "/bin/netd", package = "netd", std = true } ]

[[launch]]
name = "netd"
args = ["/bin/netd"]
on-exit = "restart"
```

```toml
# images/sshd.toml: a part that needs another
format = 1

[part]
name = "sshd"

[archive]
include = [ { file = "images/network.toml" } ]
files = [
  { path = "/bin/sshd", package = "sshd", std = true },
  { path = "/etc/sshd.conf", file = "data/sshd.conf" },
]

[[launch]]
name = "sshd"
args = ["/bin/sshd", "-f", "/etc/sshd.conf"]
env = ["PATH=/bin"]
on-exit = "restart"
```

```toml
# images/box-arm64.toml: the image
format = 1

[image]
name = "box-arm64"
extends = "images/box-base.toml"

[archive]
include = [ { file = "images/sshd.toml" } ]

# The image states `sshd` again to change one key; the entry keeps its place.
[[launch]]
name = "sshd"
env = ["PATH=/bin", "LOGLEVEL=debug"]
```

The programs are launched in the order `shell` (the base's), `netd` (the part
`sshd.toml` includes, whose entries come before its own), `sshd`: pid 1 is the
shell, which says `shutdown` and is the init, so the orphans of the others are
its own while it lives and the machine ends with it. `skip = ["netd"]` in the
include of `sshd.toml` would leave `netd` out, and the image would run `sshd`
without it.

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

### Extending a base

An image whose `[image]` has `extends` is the base's description with what
the image states in its place. The base is a description of the same format
whose `[image]` says `base = true`: the processes, mounts, pools and limits
that programs of one kind need, with a comment on each number that says what
it allows. A base extends none, may state `[[launch]]` entries, and is read,
held to its board and checked with the tree's descriptions and not built by
itself.

The image that extends it states:

- `[image] name`, `extends` and `skip`, and no other key of `[image]`: the
  board, the tick, the console and the spawner are the base's.
- `[archive] files`, added after the base's entries and the included parts'
  (`[archive] include`). A path the base's archive has is refused by name; a
  link may name one of the base's files.
- `[[launch]]` entries, added after the base's and the parts', where one of a
  name the base has overrides the keys it states; `[image] skip` names the
  base's programs that the image leaves out. An image that comes to no program
  at all is refused, at its `extends`.
- `[limits]`: each count it states, and each of its `quota`, replaces the
  base's, and a count it does not state is the base's.
- `[[pool]]` with `name` and `len`: the length of a pool the base has, which
  replaces the base's; a pool the base lacks, and one stated twice, is
  refused.

The pool the archive's programs are loaded into, `images` in the base, is as
long as the programs need, or as long as the base or the image states when
that is more: each file of the archive with an execute bit takes its length,
rounded up to the board's protection grain, and a refusal for a board that has
no room says how much the archive needs and what the board has.

A refusal after the merge names the file of the line it tells: the base's for
what the base states and the image's for what the image states, a pool's
`len` replaced among it. A product may keep a base of its own in `images/`;
`build` and `test` of the product's tools, named no image, pass over a base,
and one that is named is refused.

Any other table or key is refused by its name: an image that needs another
process, a mount or a quota states its rows itself, as the base does. When a
limit or a pool length the image states makes a total too small or a region
too long, the builder's refusal names those keys, in the image's file.

## Part description

A part is a file of its own kind, kept beside the images of a product (or the
sawos tree) and included by images and by other parts (`[archive] include`).
It states archive entries and `[[launch]]` entries for them, and nothing else:
no process, mount, limit or pool. It has the `[part]` table that says what it
is. `build` and `test` of a product's tools, named no image, pass
over a part, and one that is named is refused, as a base is. The tree's check
reads every part.

```toml
# sawbox: images/sawbox.toml
format = 1

[part]
name = "sawbox"

[archive]
include = [ { file = "images/more.toml" } ]
files = [
  { path = "/bin/sawbox", package = ".", std = true },
  { path = "/bin/cat", link = "/bin/sawbox" },
]
```

Every path in a part (`package`, `file`, an include's `file`) is from the root
of the product the part belongs to, `sawos:PATH` in the sawos tree, or
`NAME:PATH` in the product NAME that the `products.toml` of the part's own
product names. A refusal of a part's line names the part's file.

### `(top level)`

- `format` -- integer, required. Always `1`.
- `part` -- table, required. See `[part]`.
- `archive` -- table, required. The entries and includes of the part.
- `launch` -- array of `[[launch]]` tables, optional. The programs the part
  launches: including it launches them. A part's entry cannot state a name an
  earlier file has: the including image overrides one by stating the name.

### `[part]`

- `name` -- name, required. The name the builder prints in the line it says
  for the part.

### `[archive]`

- `files` -- list of entries, required without `include`. As in an image's
  `[archive] files`.
- `include` -- list of inline tables, optional. The parts this one needs, so
  that including it includes them.

The entries of a part (`files`) and its includes (`include`) are an image's:
see `[archive] files` and `[archive] include` above. A link names an entry of
the part, or of a part it includes, or of the image. An entry of a part may not
have a path that another part, the base or the image states, unless `skip`
leaves one out.

## products.toml

The other products a product's descriptions name, at the product's root beside
`sawos.pin`: one table for each, whose name is what a path begins with, `NAME:`.
The name is lower-case letters, digits and `-`, begins with a letter, and is
neither `sawos` nor `sawlang`.

```toml
[sawbox]
url = "https://github.com/swoodtke/saw-box.git"
sha = "<a commit's 40 digits>"
```

`tools/product.py` makes each product the images of a command reach at
`.products/NAME` of the product: the commit is fetched once into a cache by
its `sha` (beside sawos's, `SAWOS_PRODUCTS_CACHE` moves it) and copied there,
and the copy is replaced when the `sha` or the `url` changes, with whatever was
edited in it. To work on a product, name a checkout of it that lies elsewhere
with `NAME_ROOT` in the environment (upper case, `-` as `_`): it is linked in
the copy's place, and nothing is written into it but what a build writes. A
directory at `.products/NAME` that is no copy of the tool's is refused and left
as it is. One command at a time makes the copies and builds from them: another
one of the same product that uses other products says that it waits. In a copy `.sawos` leads to the sawos tree in use and `.toolchain`,
when a manifest of the product names a path through it, to the sawlang
toolchain in use; a checkout has those links made by its owner, and one
that is missing is refused with the command that makes it. A product's
`sawlang.pin` is held to the tree's, as the image's own product's is.

A part names the products its own product's `products.toml` names; there is
one version of a product in a build, so where the image's `products.toml`
says nothing of one that two products name, and they name another commit or
url, the build is refused with both and the image's product has to state one.

### `[NAME]`

- `url` -- string, required. Where the repository is fetched from. A url that
  holds a user or a password is refused.
- `sha` -- string, required. The commit, 40 lower-case hexadecimal digits.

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

Every board has the `stats` key, whose module `kstats` is a directory of
`kernel/keys/`: at `off` the kernel keeps no stats page and `ProcessOp.Stats`
and `SystemOp.StatsRegionMap` answer `NoResource`; at `rows` it keeps the page
of the process table (`kernel/core/stats.saw`), with a row for each process
body the image raises its limits to (the `processes` total of its `[limits]`,
or the board's `[limits.default]`), and for each the board can hold when none
states one. The runner's profiles keep `rows` on the arm64 and riscv32 boards
and `off` on the ESP32-S3, its R8 and the ESP32; an image on those that reads
the page states `stats = "rows"`.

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

The network server (`drivers/svc-net`) takes three build inputs, each a Saw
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
- `netsizes` exports `sizes() -> Sizes` (`netstack.Sizes`), what the server's TCP
  table is made of:
  - `connections`: how many TCP connections it holds, listeners included, 1 to
    255;
  - `send_buffer` and `receive_buffer`: the bytes each connection's two buffers
    hold, 1 to 65,535. The receive buffer is the largest window it offers.

  Its default, `Sizes.standard()`, is 8 connections of 2048 and 4096 bytes. The
  table is on the process's heap, so an image with larger sizes states a larger
  `arena` for the server too. A number out of its range stops the server at its
  start by its name, and an arena that does not hold the server stops it with a
  line for each part it is made of.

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

## Case files

The cases `tools/sos_runner.py` runs, and the mutants of the hosted packages'
tests, are TOML files it finds in the tree (`tools/casefiles.py` reads them,
and `tools/casekinds.py` holds what each key takes):

- `tests/cases/gate/FAMILY.toml`, the cases of `make sos-test`;
- `tests/cases/xtensa/FAMILY.toml`, the cases the ESP32-S3 and ESP32 smokes
  have of their own;
- `tests/cases/smoke.toml`, what each smoke builds and boots;
- `mutants.toml` beside a hosted package's `Saw.toml`, the mutants of its
  tests.

A file is one family of cases, named for what they test. To add a case, add a
`[[case]]` to the file of its family:

```toml
[[case]]
name = "timer_deadlock"
# The idle rule's other branch: a Timer exists but is never armed, so it can
# never fire and the system is as deadlocked as one with no Timer at all.
root-pkg = "tests/timer-deadlock"
expect-out = [
  "{banner}",
  "SOS timerdead: waiting on a timer nobody armed",
  "SOS: deadlock: every thread is blocked and nothing can wake one",
]
expect-clean-exit = false
expect-status = 7
```

A mutant is a case like another (`like`) with an edit in it and what goes red:

```toml
[[case]]
name = "timer_cleared_mutant_arm"
# `Arm` answers the count without the look.
like = "timer_cleared"
red-by = ["SOS cleared: oneshot rearm cleared={zero}"]

[[case.mutate]]
file = "time.saw"
old = '''
    let _ = catch_up_timer(slot, now)
    let cleared = timers().at(slot).fires
    timers().at(slot).arm('''
new = '''
    let cleared = timers().at(slot).fires
    timers().at(slot).arm('''
```

A comment under a case's name says why the case is as it is, one above a key or
an element is about that one, and one at the head of a file is about the
family.

A file or a directory entry that is not a case file, a table or a key the
reader does not know, a value of the wrong type, a name used twice in a suite,
a file with no case and a key without the ones it needs are each refused, by
file and name. The report's order
is the files by name, then each file's own order. An unnarrowed run prints how
many cases it found, by family, and names each case and mutant that `main` has
and the tree has not.

A key's words are joined by `-`, and the runner's name for the same key joins
them by `_`: `expect-out` here is `expect_out` in `tools/sos_runner.py`.

TOML's rules for text hold: `'''` begins a text that is taken as it is written,
less the first line break, and `"""` one with escapes, which a control byte
needs (`\r`, `\u0000`). A file keeps to TOML 1.0, which is what the `toml`
package reads: an inline table stays on its line but for a multi-line string
inside it, and ends with no comma (`tools/sosimage/tests/case_files.saw` reads
every case file with that package).

A path is from the tree's top, with `/`, no `..` and no leading `/`. A profile
is `riscv32`, `riscv32-flat`, `arm64`, `xtensa-esp32s3`, `xtensa-esp32s3-r8` or
`xtensa-esp32`, and an Xtensa board `esp32s3`, `esp32s3-r8` or `esp32`. A flag
is `true`, or is left out. A count is an integer from 0 up.

A string holds something: an empty one is refused, since every transcript holds
it. The ones that may be empty are what an edit puts in (`new`, the last text
of `clock-registers`) and the value of a variable. A list may be empty unless
its key says it is not, and asks for nothing: a case that is like another takes
that one's list back with it.

A `[[case]]` key that is *optional, with* others is refused of a case that
lacks one of those, and one *in place of* another is refused beside it. It is
the whole case that is held to this, with what it has from the one it is
`like`, and again on each board that `on` changes it for.

### `(top level)`

- `format` -- integer, required, the first key. Always `1`.
- `case` -- array of `[[case]]` tables, required, at least one.
- `kernel` -- array of `[[kernel]]` tables, optional. The changed kernels more
  than one case of the file boots.
- `lists` -- table of arrays by name, optional. Elements several cases of the
  file share: `{ list = "NAME" }` as an element of any array stands for them.
  Each must be used.

### `[[case]]`

How the case is made:

- `name` -- string, required. The case's name, used once in its suite. No two
  cases of the ESP32-S3's two boards have one name there, nor two of the ESP32,
  whether they are the board's own or the gate's.
- `like` -- name of a case of the suite, optional. The case has every key of
  that one but its name, `timeout-red`, `boards` and `on`, and each key it
  states itself in place of that one's: a table or an array is replaced whole.
  It may be in another file and be like a third. An Xtensa case may be like one
  of the gate's, one of its own name included.
- `without` -- list of keys, optional, with `like`. Keys of the other case that
  this one does not have; it has the default of one that has a default. Not
  `red-by`: a case that is no mutant is like the one the mutant is of.
- `timeout-red` -- string, optional, with `red-by`. Why the case may be red by
  running out its timeout, which is refused of any other mutant: the broken
  rule leaves the program with no line to print and nothing it may wait on,
  because the rule is that the wait never returns.

What is built:

- `src` -- path, or `"none"`. Default: `kernel/main.saw`. The kernel's entry.
  `"none"` is a case that compiles no kernel.
- `stats` -- string, optional. Default: `"rows"` on the arm64 and riscv32 boards
  and `"off"` on the Xtensa ones. The kernel's stats key, which a case that
  reads `ProcessOp.Stats` or the stats page states for a board whose default is
  `off`; on the arm64 and riscv32 boards only `"rows"` is built (a case that
  wants `off` there is an image whose `[keys]` says so).
- `root-pkg` -- path, optional. The package of the root image.
- `children` -- list of paths, optional. The packages of the child images, in
  the order of their rows.
- `asm` -- string, optional. A hand-assembled payload in place of `root-pkg`, a
  file of the architecture's directory under `tests/`.
- `asm-set` -- table from name to integer, optional. Symbols defined ahead of
  `asm`.
- `child-asm` -- string, optional, in place of `children`. A hand-assembled
  child image, a file of the same directory.
- `image-file` -- table from profile to string, optional, in place of `root-pkg`
  and `children`. The description under `tests/images/` the case is built from,
  on each profile it is for.
- `arches` -- list of profiles, not empty, optional. Default: every profile of
  the gate. The ones the gate runs the case on; one that names none of the
  gate's is run by the smoke that builds it alone. What an Xtensa case runs on
  is its `boards`.
- `tier` -- `"isolated"` or `"flat"`, optional, with `tier-reason`. The
  protection tier the case needs: its assertion is a denial by the hardware.
- `tier-reason` -- string, required with `tier`. Why, for the report's list of
  the cases a profile leaves out.
- `cpu` -- table from profile to string, optional. The emulated core in place of
  the profile's.
- `inputs` -- table from input name to value, optional. The build inputs the
  children declare, or a test root's own: a path, `"env"` for one the image
  builder writes from the environment, or a table of paths by profile, with
  `other` for the rest.
- `devices` -- list of names, optional. Devices of the board, each a row of the
  table, in this order.
- `limits` -- table, or `"board"`, optional. The image's limits, passed to the
  image builder as they are; `"board"` is the board's own defaults. A number
  may be a table by profile, with `other`.
- `root-plan` -- table, optional. The stock root's plan, written as its
  `imageplan` unchecked.
- `input-env` -- table from variable to string, optional. Variables of the
  case's own build alone.
- `ambient-env` -- table from variable to string, optional. Variables the runner
  itself holds while the environment of its builds is made.
- `sawc-cache` -- flag, optional. Build with compiler caches of the case's own.
- `caches-on` -- flag, optional. Take back the builder's switching off of the
  caches for a build that takes credentials.
- `needs-espressif` -- flag, optional. The case reads Espressif's files.

The boot region rows, after a blob and a destination for each child:

- `tick` -- flag, optional. The scheduler's tick is on.
- `pool` -- flag, optional. A pool row over the board's pool window.
- `pool-bytes` -- count, optional. The pool row's length in place of the
  window's.
- `pool-head` -- count, optional. The pool's first bytes a second time, as an
  allocation of that many.
- `pool-skew` -- count, optional. How far the pool row's base is moved up, off
  the grain, its top kept.
- `pool-short-top` -- count, optional. How much of the pool row's top is left
  out.
- `pool-blobs` -- list of child indices, optional. The children whose image row
  is typed as a pool.
- `page-blobs` -- list of child indices, optional. The children whose image is
  placed on a page and padded to one, for a root that maps it to copy it out.
- `pool-destinations` -- list of child indices, optional. The children whose
  destination row is typed as a pool.
- `off-grain-destinations` -- flag, optional. Two allocations off the grain, in
  the pool window's top half.
- `heap-pools` -- list, optional, in place of `pool`. A pool row for each
  element, cut in order from the window: a length, `"one growth"` (the fewest
  bytes a growth of a heap takes) or `"growth pool"` (what `core_map_grow`
  grows a row through).
- `device` -- flag, optional. A device row over the console UART's page.
- `spare-rows` -- count, optional. Rows of no bytes after the others.
- `odd-regions` -- flag, optional. A row over no RAM and a window of no shape
  the hardware grants.
- `wrapping-region` -- flag, optional. A row whose length runs off the end of a
  32-bit address space.
- `empty-region` -- flag, optional. A row of no bytes.
- `slab-block` -- table, optional. A hand-made slab block after the boot region
  table. See `[case.slab-block]`.
- `script-without-slab-gathering` -- flag, optional. Link with a board script
  that does not gather the slab areas.

What is broken in it:

- `mutate` -- array of `[[case.mutate]]` tables, optional. The edits that make
  the case a mutant.
- `native-mutate` -- array of `[[case.native-mutate]]` tables, optional. Edits
  of the HAL's C and assembly.
- `mutant-kernel` -- name of a `[[kernel]]` of the file, optional, in place of
  `mutate`. The case has that kernel's edits, and the cases that name one share
  its compile.
- `red-by` -- list of strings, optional. The case must fail, and the reason the
  judge gives must hold each of these texts. An empty list takes any reason, for
  a mutant that is red in a way no text can name.
  The reason quotes the transcript as Python writes a string, so a line break of
  it is the two characters `\n`.
- `transcript-mutant` -- string, optional. A damage done to the transcript's
  fault line, which the checks must then refuse.

How it runs:

- `timeout-s` -- integer from 1 up, optional. Default: the suite's deadline. The
  emulator's deadline in seconds, which is the harness's end for a run that hung
  and never an assertion: at least four times the case's slowest boot at twice
  as many jobs as the host has cores.
- `boots` -- integer from 1 up, optional. Default: 1. How many times it is
  booted.
- `qemu-args` -- list of strings, optional. More of the emulator's arguments.
- `stdin` -- string, optional. What is typed at the console, a byte at a time.
- `stdin-at-once` -- flag, optional, with `stdin` or `dialogue`. Type it, or
  each step, all at once.
- `dialogue` -- array of `[[case.dialogue]]` tables, optional, in place of
  `stdin`. What is typed, each step once the console has printed a text.
- `net` -- table, optional. The network peer of the boot. See `[case.net]`.
- `net-bus` -- table from profile to count, optional. Default: the profile's.
  The virtio-mmio bus the network device sits on.

What the run must show:

- `expect-out` -- list. Texts the transcript must hold, each after the one
  before. See [Expected text](#expected-text). Every case that boots states it;
  an empty list holds the transcript to none, and the case is held by how the
  run ends and by its other keys. What the build must refuse
  (`expect-build-error`) and a check that boots nothing may leave it out.
- `expect-groups` -- list of lists of strings, optional. Each inner list is
  matched in order on its own, from the transcript's start: for processes whose
  order is the scheduler's.
- `expect-absent` -- list of strings, or one, optional. Texts it must not hold.
- `expect-regex` -- list of strings, optional. Regular expressions (Python's)
  that must each match somewhere.
- `expect-tail` -- string, optional. What it ends with, less trailing blank
  space.
- `expect-clean-exit` -- boolean, optional. Default: `true`. Whether the kernel
  must end the run with status 0 or with another.
- `expect-status` -- count, optional. That status exactly: an `ExitCode` of
  `kernel/core/diag.saw`, or the program's own.
- `expect-peer` -- list of strings, optional, with `net`. The peer's log, line
  for line.
- `differ` -- string, optional, with `boots`. The start of the one line of each
  boot that no two boots may print alike.
- `differ-peer` -- string, optional, with `boots` and `net`. The same of the
  peer's log.
- `strip-kernel-lines` -- flag, optional. Leave the kernel's own `SOS: ` lines
  out of the transcript before it is matched.
- `overlapping-matches` -- flag, optional. A text of `expect-out` may begin
  inside the one before it.
- `stack-peak` -- flag, optional. The kernel stack's peak must be reported.
- `expect-stack-peak` -- table from process number to an array of a least and a
  most, optional. The bytes each process's stack must peak at.
- `expect-over-margin` -- flag, optional. A process's stack must be over the
  runner's margin.
- `startup-frame` -- flag, optional. Hold each process's `_start` to the stack
  it runs on.
- `fault-pc-in` -- array of three strings, optional. A child, a function of it
  and the register of the fault line (`ra` or `caller`) that must hold an
  address inside it.
- `suite` -- table, optional. The case is a run of a suite of C tests. See
  `[case.suite]`.
- `same-as-host` -- table, optional. A program the case's image runs is also
  built and run on the host, and the two outputs must be the same. See
  `[case.same-as-host]`.

What the build must show:

- `expect-build-error` -- string, or a list of them that is not empty, optional.
  The image must be refused, with these in the message; nothing is booted.
- `expect-error-absent` -- list of strings, optional, with `expect-build-error`.
  Texts that message must not hold.
- `expect-builder-says` -- list of strings, optional. Lines the image builder
  must print.
- `secrets` -- list of strings, optional. Texts no file of the build may hold
  but the input's module.
- `wifi-module` -- string, optional, with `secrets`. The input whose module must
  hold them.
- `expect-leak` -- string, optional, with `secrets`. The leak the check of them
  must find.
- `process-symbols-absent` -- list of arrays of a process and a text, optional.
  The process's ELF has no symbol that holds the text.
- `split-check` -- flag, optional. The case is the check that the POSIX
  backend's core names nothing of Linux, and boots nothing.
- `split-fixture` -- string, optional, with `split-check` and `expect-text`. The
  tree of `posix/tests/split-check/` it must refuse in place of the backend.
- `split-floor` -- flag, optional, with `split-fixture`. The fixture holds
  nothing to check, which is refused.
- `expect-text` -- list of strings, not empty, optional. What the refusal of the
  fixture must hold, all of them in one finding.

### Expected text

An element of `expect-out` is a string, or a table that stands for several:

- a string is a text found after the one before it. It ends at a line's end
  only when it ends with `\n`;
- `{ lines = "..." }` is a text for each line, its line break included, so a
  long transcript is written as it is read;
- `{ list = "NAME" }` is the elements of that list;
- `{ given = "board-areas" }` is the kernel's lines for the slab areas the
  board's default limits come to, which the runner makes;
- a table of arrays by profile, with `other` for the profiles it does not name
  (`{ arm64 = ["SOS: word 4"], other = ["SOS: word 12"] }`), is the array of
  the profile that runs, and nothing on one it does not name when it has no
  `other`.

A name in braces is the profile's word for a thing, which `expectations` in the
runner lists: `{banner}`, `{one}` and the other numbers at the target's word
width, `{tier}`. `{{` and `}}` are the braces themselves. On an Xtensa board
`{rom}` is the ROM's first line, `{chip}` the part's name in the banner,
`{hal}` the prefix of the HAL's own lines and `{irq_line}` the interrupt line
the harness kernels raise.

### `[[case.mutate]]`

An edit of one file. `old` must match the file once.

- `file` -- string, required. The file, from the package's directory, or a
  source of the kernel module.
- `package` -- path, optional. The package that holds the file. The case is
  built in a copy of the tree with the edit in it.
- `module` -- string, optional, `"hal"`, `"sosabi"` or `"sosstatspage"`. The
  kernel module that holds it. With neither `package` nor `module` the file is
  the kernel's core.
- `old` -- string, required but with `whole`. The text the edit takes out.
- `new` -- string, required but with `whole`. The text it puts there.
- `whole` -- path, optional, with `package` and in place of `old` and `new`.
  The file whose text becomes the whole of `file`.

### `[[case.native-mutate]]`

- `file` -- string, required. A source of the HAL's kernel directory.
- `old` -- string, required. The text the edit takes out, which matches once.
- `new` -- string, required. The text it puts there.

### `[[kernel]]`

- `name` -- string, required. What a case's `mutant-kernel` names.
- `mutate` -- array of `[[kernel.mutate]]` tables, required, each as a
  `[[case.mutate]]`.

### `[[case.dialogue]]`

- `after` -- string, required. The text the console must have printed, past the
  last step's.
- `type` -- string, required. What is typed then.

A run that ends before a step's text was printed fails by that step alone. One
whose guest is gone before a step was typed whole fails too, and what its
transcript lacks is in the reason beside the step, since how much was typed is
the host's speed: a mutant's `red-by` may name either.

### `[case.net]`

- `script` -- string, required. The peer's script (`tools/netpeer`).
- `device` -- string, optional. Default: the network device. QEMU's device on
  the bus; `"none"` leaves it empty.
- `props` -- string, optional. The device's QEMU properties.
- `legacy` -- flag, optional. The transport is virtio-mmio's version 1.
- `stall-ms` -- count, optional. How late the peer answers its first ARP request
  and its first DNS query.
- `before-cont` -- list of QMP commands, optional, each an array of its name and
  its table of arguments. Sent before the guest runs.
- `on-console` -- array of `[[case.net.on-console]]` tables, optional. What is
  done once the console has printed a text.

### `[[case.net.on-console]]`

- `text` -- string, required. The text.
- `qmp` -- QMP command, optional. Sent to QEMU then.
- `peer` -- string, optional. Written to the peer's standard input then.

### `[case.suite]`

- `list` -- path, required. The shard: the tests, a line each.
- `expected` -- path, required. The TOML of the tests that fail and why.
- `only` -- list of strings, optional. Default: every test. The tests typed.
- `unknown` -- list of strings, optional. Names typed that the shard lacks.
- `cut` -- list of strings, optional. Tests whose output the runner cuts.
- `errors` -- table from test to string, optional. Tests the runner must report
  an error of, and which.
- `programs` -- path, optional. The list of the programs of the toolchain's own
  tests (`tests/sawlang/programs.toml`): the case runs the programs of its
  `gate` group, which the runner makes packages of from the toolchain's tree
  (`tools/sawtests.py`), and judges each by the directives of its own header
  rather than by `expected`'s tests, which here lists the programs that are
  expected to fail, each with its reason and either `issue`, the number of the
  issue that holds the fault, or `by-design = true`, a difference that stays. The
  shard's list states `streams separate`, so a program's standard error is
  kept apart from its standard output. The same list gives the cases
  `sawlang_whole` (every program that runs, sixty to a case, as
  `sawlang_whole_NN`), which are not in the gate and are named with `--case`,
  on `arm64` or `arm64-hvf`.

### `[case.same-as-host]`

One ordinary program, an image's guest and the host's: the runner builds
`package` with Blade for the host, runs it there in a scratch directory made
for it, and holds what it printed to what the guest printed, line by line. The
guest's lines are the ones of the transcript that begin with `prefix`; the
first of them is the program's first, unless `after` says where it begins, and
the host's `n` lines are matched from there in order and with no other such line
before the first or between the first and the last (a line the guest says more,
or one less, is red), and `then` is the next one after them. Lines that do not
begin with `prefix`, and empty ones, are no matter, and no text is cut from a
line. The host's program is built and run as a hosted test is: bounded in time
and in memory, ended whole, and with an environment of its own and not the
caller's. A program that does not build, that does not end by `status`, or that
prints nothing is the case's failure, with its text, and never a comparison with
nothing. The host's output is a part of the case's verdict, so a case that
passed is booted again when it changes.

- `package` -- path, required. The package to build and run: an ordinary
  program with no word of this system in it, which the image also has.
- `prefix` -- string, required. What the guest's line begins with where the
  guest says what the program printed.
- `then` -- string, required. What the guest's line after the program's last
  one is, after `prefix`: how the guest says the program ended.
- `after` -- string, optional. Default: the program is the first to say
  anything. The guest's line, after `prefix`, that comes just before the
  program's first: where an image that runs another program before this one, or
  says something of its own, ends what it said. The first line of the guest that
  is it is the one; the lines before it are no matter, and a line between it and
  the program's first is red. A guest that never says it is red.
- `args` -- array of strings, optional. Default: none. The arguments the host's
  program is given, which the image's run gives the guest's.
- `files` -- table from a path to a path, optional. Each file of the tree (the
  value) is copied to the scratch directory at the path (the key), which is
  relative to it. The image's archive holds the same files.
- `dirs` -- array of strings, optional. Directories made in the scratch
  directory, empty.
- `stdin` -- string, optional. Default: empty, as `/dev/null` is. What the
  host's program has on its standard input, all of it from the start. The image
  gives the guest's the same lines at its own pace.
- `status` -- count, optional. Default: 0. How the host's program must end.

### `[case.slab-block]`

A slab block no builder writes, and the boot region table before it. A number
marked "or a fact" may be the kernel's own: see `{ fact }`.

- `version` -- count, optional. Default: the version this build writes. The
  table's version.
- `table-magic` -- count, optional. Default: the table's. Its magic.
- `table-flags` -- count, optional. Default: the case's. Its boot flags.
- `row-count` -- count, optional. Default: the number of rows. The count its
  header states.
- `table-bytes` -- count, optional. Default: the whole table and block. Write
  this many bytes of the table's header and nothing after them.
- `rows` -- count, or array of `[[case.slab-block.rows]]` tables, optional.
  Default: 0. The table's rows; a count is that many `ram` rows of no bytes.
- `quotas` -- table from quota name to count or a fact, optional. Default: the
  compiled ones. The block's quota defaults.
- `root-blocks` -- count or a fact, optional. Default: 0. The handle blocks the
  header gives root's table.
- `areas` -- array of `[[case.slab-block.areas]]` tables, optional. The slab
  areas.
- `count` -- count, optional. Default: the number of areas. The count the
  block's header states.
- `magic` -- count, optional. Default: the block's. Its magic.
- `header-only` -- flag, optional. Write the block's first 8 bytes alone.
- `tail` -- count, optional. Default: 0. Zero bytes after the last area.

### `[[case.slab-block.rows]]`

- `base` -- count, a fact or a symbol expression (`"_childimg_end - 16"`). The
  region's first address.
- `root-offset` -- integer, in place of `base`. The base from where root's
  region begins.
- `len` -- count or a fact, required. The region's length.
- `kind` -- `"ram"`, `"device"`, `"pool"` or a count, optional. Default:
  `"ram"`.
- `times` -- integer from 1 up, optional. Default: 1. How many such rows there
  are.

### `[[case.slab-block.areas]]`

- `kind` -- string, required but with `kind-raw`. The slab's name.
- `kind-raw` -- count, in place of `kind`. Any number.
- `slots` -- count or a fact, optional. Default: 1. The slots the area holds.
- `len` -- count or a fact, in place of `slots`. Its length in bytes.
- `extra` -- count, optional. Default: 0. Bytes added to the length.
- `storage` -- count, optional. Default: the length. The bytes that are linked
  for it.
- `pad` -- count or a fact, optional. Default: 0. Bytes linked before its base.
- `skew` -- count, optional. Default: 0. How far its base lies past its aligned
  start.
- `place` -- `"bss"` or `"data"`, optional. Default: the kernel's slab region.
  The section it is linked in, outside that region.
- `at` -- symbol expression, optional. Its base, with nothing linked. A fact in
  braces is its number: `"_sos_hand0 - {slabs.free_ranges.unit}"`, `_sos_hand0`
  being the first area's base.
- `base` -- count, optional. Its base as a number, with nothing linked.
- `reserve` -- count or a fact, optional, with `at` or `base`. Bytes of the slab
  region to link all the same.

### `{ fact }`

A number the kernel decides, which the runner reads out of the compiled kernel:
`{ fact = "limits.domains", times = 4, add = -12 }`. There is no more arithmetic
than this: a case that needs a number of another kind needs a fact of its own.

- `fact` -- string, required. `slabs.KIND.floor`, `slabs.KIND.unit`,
  `quotas.KIND.default`, or a limit: `limits.` and `budget`, `image_rows`,
  `handles`, `table_blocks`, `domains`, `capacity`, `thread_slab`, `inflight`,
  `rows_left` (the grant rows an image's own leave), `thread_room` (the slots
  that bring the thread slab to its last ID) or `pipe_room` (the slots that
  bring the pipe slab to the last its exchanges allow).
- `times` -- integer, optional. Default: 1. What the number is multiplied by.
- `add` -- integer, optional. Default: 0. What is added then.
- `at-least` -- integer, optional. The least it may come to.
- `at-most` -- integer, optional. The most it may come to.

### `[[case]] of an Xtensa board`

Keys the cases of `tests/cases/xtensa/` have beside those of `[[case]]`. A
store is an array of an address and a word, and a table of registers one whose
keys are addresses.

Which boards have it:

- `boards` -- list of boards, optional. Default: `["esp32s3"]`. The boards the
  case runs on. A case both S3 boards have is named `NAME_r8` on the
  `esp32s3-r8`, where a shipping kernel prints the PSRAM's line after its
  banner. A case the ESP32 has that states no `clock` has the switch's line of
  that board's default key first.
- `on` -- table from board to a table of keys, optional. What the case has of
  its own on a board: keys in place of its other ones, and `without`. Not
  `red-by`: a case is a mutant on every board it has or on none.

The image's build keys and the machine:

- `clock` -- string, optional. Default: the board's. The image's clock key.
- `flash-key` -- string, optional. Default: `"rom"`. Its flash key.
- `console` -- string, optional. Default: `"rom"`. Its console key.
- `console-stall` -- `true` or `"diag"`, optional. Its stall key.
- `prof` -- string, optional. Default: `"off"`. Its profile key.
- `hot` -- string, optional. Default: the board's, or `"none"` for a harness
  kernel. The groups of the hot path linked in IRAM.
- `icount` -- flag, optional. The emulator's clock counts instructions.
- `nic` -- string, optional. `"none"` for a machine with no MAC, or the backend
  of its NIC.
- `efuse` -- table of registers, a part's name (`"8M"`, `"16M"`, `"AP_1V8"`), or
  `"none"`, optional. The words the eFuse reads.
- `stdin-after` -- string, optional, with `stdin`. The text the console must
  have printed before anything is typed.
- `quiet-halt` -- flag, optional. The kernel's halt leaves the emulator running,
  so the run ends at its deadline.
- `hangs` -- flag, optional. The run never ends, by its nature: it asserts the
  transcript up to there, and its deadline is its length.
- `board-only` -- string, optional. Why the case is built for a part alone
  (`--emit-flash`) and not booted here.
- `board-image` -- flag, optional. Boot the image a part is given, which does
  not end the emulator.
- `root-link` -- string, optional. The role root's package is linked for in
  place of root's.
- `loader-fixture` -- flag, optional. Leave out the build's own checks, for an
  image the loader must refuse.
- `pure-modules` -- table from module name to path, optional, with
  `read-only-probe`. Modules the probe may import.

The PSRAM's and the flash's command layer:

- `psram` -- table, optional. The case runs the PSRAM's bring-up through its
  harness. See `[case.psram]`.
- `flash` -- table, optional. The case runs the flash's reads through theirs.
  See `[case.flash]`.
- `flash-switch` -- table, optional. The case runs the flash switch through its
  harness. See `[case.flash-switch]`.
- `psram-fault` -- flag, optional. The command layer is its fault build, which
  a `{ fault }` lies through.

What the emulator's trace must show:

- `flash-commands` -- list of strings, optional. The commands the flash
  decoded, each in hexadecimal.
- `flash-rom-commands` -- list of strings, optional. The ones of them the ROM
  sent.
- `device-writes` -- table of registers, optional. The last store to each.
- `kernel-writes` -- table of registers, optional. The same, and one that the
  kernel's own code made.
- `device-stores` -- table of registers, optional. A word that is among the
  stores to each.
- `device-untouched` -- list of addresses, optional. Registers no store may
  reach.
- `expect-stores` -- list of stores, optional. Stores the run must make, in this
  order, others between them.
- `expect-spi1-stores` -- list of stores, optional. Every store the kernel makes
  to SPI1.
- `expect-switch-stores` -- list of stores, optional. Every store the kernel
  makes to SPI0, the flash's pads and the caches' freeze.
- `expect-uart-stores` -- list of stores, optional. Every store the kernel makes
  to UART0 but its FIFO.
- `expect-uart-drain` -- flag, optional. The divisor is stored only after the
  transmitter is drained.
- `expect-counter-span` -- table, optional. A wait the run must make. See
  `[case.expect-counter-span]`.
- `expect-number` -- array of tables, optional. Numbers the transcript must
  hold. See `[[case.expect-number]]`.

What the linked image must show:

- `expect-root-region` -- boolean, optional. Root's region follows its need.
- `expect-gap` -- flag, optional, with `expect-root-region`. The radio's guard's
  gap lies after that region.
- `read-only-probe` -- flag, optional. The kernel's source stores nothing.
- `sampler-pc-in` -- array of three strings, optional. A child, the function it
  spins in and the deepest that one calls: the sampler's `pc` lies in them.
- `symbols-present` -- list of strings, optional. Symbols the kernel has.
- `symbols-absent` -- list of strings, optional. Texts no symbol of it holds.
- `symbol-size-at-most` -- list of arrays of a text and a count, optional. For
  each, every symbol of the kernel that holds the text is at most that many
  bytes, and one at least exists.
- `iram-hot` -- flag, optional. The hot path's code lies in IRAM.

The runner's checks that boot nothing:

- `iram-mutant` -- string, optional. The slip added to the PSRAM's command
  layer, or `NONE`, for the check that it lies in IRAM.
- `clock-mutant` -- string, optional. The slip in the ESP32's PLL switch, or
  `NONE`, for the same check of it.
- `link` -- array of two addresses, optional, with `clock-mutant`. Where the
  switch and its stub are linked.
- `clock-registers` -- array of a path, a line of the file and the text in its
  place, or `"none"`, optional. The check of who writes the clock registers, on
  the tree with that change or as it is.
- `isa-mutant` -- string, optional, with `isa-checks`. The fixture of one
  opcode, or `NONE`.
- `isa-checks` -- array of `[[case.isa-checks]]` tables, not empty, optional,
  with `isa-mutant`. The checks of the core's instruction set it is put to.
- `esptool-refusals` -- array of `[[case.esptool-refusals]]` tables, not empty,
  optional. Changes of the profile the image builder must refuse.
- `expect-finding` -- string, or `"none"`, optional. What such a check must
  find.
- `radio-link` -- `"s3"` or `"r8"`, optional. The check of the radio's link, on
  that board's image, or one of the checks below.
- `radio-mutant` -- string, optional, with `radio-link`, `expect-check` and
  `expect-text`. The slip in the link's inputs.
- `expect-check` -- string, optional, with `radio-mutant`. The check that must
  find the slip.
- `expect-text` -- string, optional, in the place of a `[[case]]`'s list. What
  that check's finding, or the refusal of the ones below, must hold.
- `radio-config` -- path, optional, with `radio-link` and `expect-text`. The
  radio's configuration, which its build must refuse.
- `radio-stage` -- path, optional, with `radio-link` and `expect-text`. Its
  stage, likewise.
- `radio-env` -- table from variable to string, optional, with `radio-link`. The
  credentials the radio is built with, for the check that nothing leaks one.
- `radio-efuse` -- flag, optional, with `radio-link`. The check of the radio's
  eFuse window.
- `espressif` -- string, optional, with `radio-link`. The check of the fetch of
  Espressif's files, by its name. One that is a refusal has `expect-text`, which
  the runner holds it to.

### `[case.expect-counter-span]`

- `after` -- store, required. The wait begins after it.
- `before` -- store, required. It ends before this one.
- `counter` -- address, required. The counter the wait loads.
- `at-least` -- count, required. The counts its loads must span.
- `step-at-most` -- count, required. The most from one load to the next.

### `[[case.expect-number]]`

- `after` -- string, required. The text the number follows.
- `past` -- string, optional. A later text it follows, for a number further on.
- `at-least` -- count, required.
- `at-most` -- count, required.

### `[case.psram]`

- `fault` -- table, optional. The read that is lied to. See `{ fault }`.
- `time-which` -- count, optional. The measurements the bring-up makes.
- `expect` -- table, optional. Words of the description. See `{ expect }`.
- `expect-at` -- address, optional. Where the description is said to be.
- `record-at` -- address, optional. Where the record is.
- `last-step` -- count, optional. The step the bring-up stops after.

### `[case.flash]`

- `misc` -- count, or `"none"`, optional. SPI1's MISC word set up first.
- `jedec` -- count, optional. The part's ID the description names.
- `opcode` -- count, optional. The read's command.
- `address` -- count, optional. The read's address.
- `sweep` -- count, optional. Ask for every command.
- `record-at` -- address, optional. Where the record is.
- `fault` -- table, optional. The read that is lied to. See `{ fault }`.

### `[case.flash-switch]`

- `mode` -- string, required. The flash key.
- `part` -- boolean, optional. The description is the part's, not the
  emulator's.
- `misc` -- count, optional. SPI1's MISC word set up first.
- `faults` -- array of tables, optional. The reads that are lied to. See
  `{ fault }`.
- `expect` -- table, optional. Words of the description. See `{ expect }`.
- `expect-at` -- address, optional. Where the description is said to be.
- `record-at` -- address, optional. Where the record is.

### `{ fault }`

- `step` -- count, required. The step whose read is lied to.
- `value` -- count, required. What it reads.
- `command` -- count, optional. Default: any. The command of the step, from 1.
- `addr` -- address, optional. Default: any. The register, or `0xca0000NN` for
  the byte NN of the flash switch's canary.
- `count` -- count, optional. How many reads of it.

### `{ expect }`

- `divider` -- count, optional.
- `sysclk` -- count, optional.
- `cpu-per` -- count, optional.
- `core-clk-sel` -- count, optional.
- `jedec` -- count, optional.

### `[[case.isa-checks]]`

- `of` -- `"kernel"` or `"process"`, required. What the check is of.
- `board` -- `"esp32"` or `"esp32s3"`, required of a process.
- `says` -- string, optional. What it must find; without it, it must pass.

### `[[case.esptool-refusals]]`

- `what` -- string, required. The change, for the report.
- `flash` -- table, required. The change of the profile's `flash`. See
  `[case.esptool-refusals.flash]`.
- `says` -- string, required. What the refusal must hold.

### `[case.esptool-refusals.flash]`

- `bytes` -- count, optional. The flash's length.
- `boot` -- table, optional. The change of its `boot`. See
  `[case.esptool-refusals.flash.boot]`.

### `[case.esptool-refusals.flash.boot]`

- `at` -- address, optional. Where the loader's image runs from.
- `ram` -- list of tables of a `base` and a `len`, optional. The RAM the loader
  may load.

### `[[mutant]]`

A table of a package's `mutants.toml`: one edit that breaks a rule the package's
code keeps, and the test of the package that must go red under it.

- `name` -- string, required. Used once in the tree; `--mutant NAME` runs it.
- `why` -- string, required. What the edit breaks, for the report of a mutant no
  test catches.
- `test` -- string, required. The test's name.
- `file` -- string, required. The file, from the package's directory.
- `old` -- string, required. The text the edit takes out, which matches once.
- `new` -- string, required. The text it puts there.

### `[[smoke]]`

A table of `tests/cases/smoke.toml`, one for each platform that boots a part of
its cases.

- `platform` -- string, required: `riscv32-flat`, `esp32s3`, `esp32s3-r8` or
  `esp32`.
- `builds` -- array of `[[smoke.builds]]` tables, optional, of an Xtensa board.
  The gate's cases it builds; the profiles of the gate build them all.
- `like` -- an Xtensa board, optional. Build what that one does too.
- `without` -- list of names, optional, with `like`. The cases of it that are
  not built.
- `boots` -- array of `[[smoke.boots]]` tables, optional. The cases it boots of
  those it would only build and link: the gate's, a case of its own that has
  the name of one, and a `NAME_r8`. A board's other cases all boot, and the
  `esp32` boots whatever it builds.

### `[[smoke.builds]] and [[smoke.boots]]`

- `why` -- string, required. What the cases are there for.
- `cases` -- list of names, required.
