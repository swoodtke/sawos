# A sawos product

A product is a repository of its own whose images run on sawos: its
processes' packages, its image descriptions in `images/`, and the inputs
those name. It builds against one sawos commit, the one `sawos.pin` names.

The keys of an image description, a process's `process.toml` and a board's
`board.toml` are listed in `docs/formats.md` of the sawos tree
(`.sawos/docs/formats.md`).

Make one from a sawos checkout:

```bash
python3 tools/product.py new ../my-product
```

That copies this directory and pins the checkout's commit.

## A program from outside

`box/` is an ordinary Saw package: it names nothing of sawos, and a Mac builds
and tests it as it is.

```bash
cd box && blade build && blade test
```

It is two small commands in one program: `box cat [FILE...]` writes files, or
standard input, and `box run [-i TEXT] PROGRAM [ARG...]` starts a child
program, hands it TEXT as its standard input and ends with the child's status.
`main` returns the status. The gate holds the package to this: no line of it
says `sawos`, no `import` names a module whose name begins with `sos`, no
`extern` or `@export` is in it, and its `Saw.toml` has no `[sos]` table, no
`native` or `runtime` key and no dependency by a path that leaves the package
(`sawos_lines` in `tools/product.py`).

`images/box-arm64.toml` is the same package in an image:

```toml
format = 1

[image]
name = "box-arm64"
extends = "sawos:images/std-arm64.toml"

[[launch]]
name = "box"
args = ["/bin/box", "run", "-i", "typed on standard input", "/bin/box", "cat", "/etc/motd", "-"]
env = ["PATH=/bin", "BOX_BANNER=a banner from the environment"]
terminal = true
on-exit = "shutdown"

[archive]
include = [ { file = "images/box.toml" } ]
files = [
  { path = "/etc/motd", file = "data/motd.txt" },
]
```

- `extends` names a base of the sawos tree, which holds the servers (the
  console's driver, the namespace and file servers, `/tmp`, `/dev`, pipes, the
  terminal and the process server), the memory they need and the limits that
  add up to it. Its comments say what each number allows. The image states its
  own name, its archive's entries (after the base's) and its `[[launch]]` entries, and may
  state a `[limits]` count or a `[[pool]]` `len` in place of the base's: a
  pool is the memory something is made in, so a program that needs a bigger
  `/tmp` or more memory for its children raises `tmpfiles` or `users`. Anything
  else, a process, a mount, a quota, is refused by its name.
- `[[launch]]` is a program `procd` starts at boot, here the first, which is pid
  1: `args` is its argv, whose first word is its path in the archive, and `env`
  its environment, each `NAME=value`. It must be a file of the archive.
  `terminal = true` gives it the terminal as its descriptors 0, 1 and 2 (one
  program has it), and `on-exit` says what its end does: `"shutdown"` ends the
  machine, `"report"` (the default) says so and goes on, `"restart"` starts it
  again. A part may state `[[launch]]` entries too, so that including it
  launches its programs; an image that states one of the same `name` overrides
  the keys it gives, and the `skip` of an include names a program by its name
  to leave it out.
- `include` takes the entries of a part, here `images/box.toml`, which holds
  the program (see "Parts, and other products"). An archive entry with
  `package = "box"` is a path from the product's root,
  and `std = true` builds the package as it is, over the standard library,
  with no table of its own in its manifest. `stack` sets its main stack's
  length. `file` is a file of the product put in the image; `/tmp` is the
  base's, writable and empty at the start.

```bash
python3 tools/sawos.py test box-arm64     # builds the image, boots it, prints its console
python3 tools/sawos.py run box-arm64      # the same, with the terminal attached
```

**How the program's status reaches `test`.** When the first program ends,
`procd` ends with the status word of its end, as a shell's `wait` gives it (the
exit code times 256, or the number of the signal that ended it), and the stock
root stops the machine with the low byte of that word, or with 1 when the word
is not 0 and the byte is (the base gives `procd` `on-exit = "shutdown"`). So a
program that ends with 0 stops the machine with 0; one that ends with any other
code, with 1; one that panics (it aborts, signal 6) or is killed, with the
signal's number. The emulator of the arm64 board exits with 0 whatever the
kernel meant, so the kernel says its status as the last line of the console
(`SOS exit status N`), and `tools/sawos.py` reads N from it: `test` passes when
it is 0 and fails otherwise, naming it (`test box-fails-arm64: failed (the
kernel's exit status is 1)`), and `run` exits with N.

A package may use a library of the sawlang release it is built with (`regex`,
say) by a path in its own manifest, `regex = { path = ".toolchain/libs/regex" }`,
where `.toolchain` is a link in the product's root to that release's checkout
(sawbox's `tools/toolchain.sh` makes it), which a Mac build and the image's
build both follow as written. The image is compiled by the sawos tree's
compiler over the tree's std, so the release the product links must be the
tree's: `tools/sawos.py` refuses a product whose `sawlang.pin` names another
release, in one line that names both and the command that mends it
(`cp .sawos/sawlang.pin sawlang.pin`). This template has no such dependency.

An image that needs more than the base gives (another server, a mount, a
quota) copies `images/std-arm64.toml` from the sawos tree (`.sawos/images/`),
drops `base = true` and states its own rows; a copy has no `extends`, and
states its `[[launch]]` entries as well.

## Parts, and other products

An image states what it has in its archive, and a product that wants a program
another one makes does not state that program's files. The other product keeps
them in a **part**, a file of its own kind in its `images/`:

```toml
# sawbox's images/sawbox.toml
format = 1

[part]
name = "sawbox"

[archive]
files = [
  { path = "/bin/sawbox", package = ".", std = true },
  { path = "/bin/cat", link = "/bin/sawbox" },
]
```

and an image **includes** it, in `[archive]` beside its own `files`:

```toml
[archive]
include = [ { file = "sawbox:images/sawbox.toml", skip = ["/bin/kill"] } ]
files = [ { path = "/bin/app", package = "app", std = true } ]
```

`NAME:` in a path is the product NAME, as `sawos:` is the sawos tree: the
`products.toml` at the root of the product, beside `sawos.pin`, names each one
by where its repository is and the commit to build:

```toml
[sawbox]
url = "https://github.com/swoodtke/saw-box.git"
sha = "<a commit's 40 digits>"
```

`tools/sawos.py` makes the products an image reaches before it builds it, each
at `.products/NAME` of the product (a git-ignored directory): the commit is
fetched once into a cache and copied, and the copy is replaced when `sha`
changes, with whatever was edited in it. To work on the other product, name a
checkout that lies elsewhere: `SAWBOX_ROOT=/path/to/checkout` (the name in
upper case, `-` as `_`) takes its place; nothing is written into it but what a build
writes, so its `.sawos` link, and its `.toolchain` when a manifest of it names a
path through it, are made by its owner (the refusal says the command). A used
product's `sawlang.pin` has to name the release this tree builds with, as the
product's own does.

- The entries come in this order: the base's, those of the parts in the order
  they are first reached (what a part includes comes before its own), the
  image's own. A part that two includes reach is included once.
- A path that two entries state is refused with both places, a file and a
  line each. `skip` leaves an entry of an included part out, which makes room
  for the image's own entry at that path; it names a path the include brings,
  those of the parts it includes too, and one that it does not bring is
  refused. A link to an entry that was skipped is refused.
- A part may include parts (`include` in its own `[archive]`), so that a part
  brings what it needs. The names a part's paths use are those of its own
  product's `products.toml`; where two products name one product, the image's
  own file decides, and where it says nothing and they name different
  commits the build is refused.
- A product includes a part of its own by a path from its root
  (`file = "images/mine.toml"`), with no `products.toml`.
- The programs of an image that extends a base are loaded from a pool of the
  base's (`images`), which is as long as they need, or as long as the base or
  the image states when that is more.
- The builder says a line for each part it includes: its name, its file and the
  file that brought it.
- `build` and `test` with no image named pass over the parts, as over a base,
  and a part that is named is refused.

## Building and booting

```bash
python3 tools/sawos.py build [IMAGE...]   # every image in images/ when none
python3 tools/sawos.py run IMAGE          # boot it under its board's emulator
python3 tools/sawos.py test [IMAGE...]    # boot each, pass when it exits 0
python3 tools/sawos.py flash IMAGE        # build it for a part
```

`IMAGE` is a file in `images/` without its `.toml`. Outputs go in `build/`.
`run` hands the terminal to the emulator and exits with its status; `test`
prints each console and `test IMAGE: passed` or `failed`. `flash`, for a
board with a flash, writes `build/IMAGE.board/NAME.board.bin` and prints its
SHA-256, its board, the baud rate the console is at (for a board with a
console key) and the `esptool` command that writes it; it runs nothing,
so connecting and writing the part is yours.

`images/hello-riscv32.toml` launches sawos's UART driver and `hello`, its
client; `images/hello-esp32s3.toml` launches sawos's ESP32-S3 UART driver,
which serves UART0 on its interrupt, and `greeter`, which only prints. Each
of those names its driver's serve as its console, so both processes `print`
through it. `images/hello-esp32.toml` launches `greeter` alone on the ESP32,
which has no UART driver of its own: the image names no console, so
`greeter` prints through the kernel's, on UART0.

An image chooses its board's build keys in `[keys]`: on the ESP32-S3,

```toml
[keys]
clock = "xtal40"
```

builds its kernel to run the CPU at 40 MHz from the crystal, and

```toml
[keys]
clock = "pll240"
flash = "dio80"
```

at 240 MHz with the cache reading the flash on two lines at 80 MHz; a
flash key needs a clock key on the PLL, and the build refuses one without.
The ESP32's clock key takes `pll80` (the default), `rom`, `pll160` and
`pll240`, and its `flash` writes the board image at 0x1000, where its ROM
loads it from. A board's keys and their values are listed in its `board.toml`
in the sawos tree (`.sawos/hal/xtensa-esp32s3/board.toml`); a key an image
leaves out
keeps its default, on both boards the 80 MHz PLL (`clock = "pll80"`; `"rom"`
keeps the clock the ROM left), the
flash read as the ROM left it (`flash = "rom"`), the console uncounted
(`stall = "off"`), the console at the ROM's 115200 (`console = "rom"`) and
the kernel's `core` functions of an IPC round trip linked into IRAM
(`hot = "core"`; `"none"` leaves them in flash).
`console = "b921600"`, `"b2000000"` or `"b3000000"` puts the console at that
rate once the kernel is up; `flash` prints the rate a capture of the image
opens, beside the SHA-256.

`tools/sawos.py` needs Python 3.11 or later. It links `.sawos` to the sawos
tree and runs that tree's `tools/product.py`, which says what each command
does. The tree is the one `SAWOS_ROOT` names, or else the pinned commit,
fetched once into `~/.cache/sawos/<sha>/` (`SAWOS_CACHE` moves it). The
sawlang toolchain is the one the sawos tree pins; `SAWLANG_ROOT` overrides
it, as it does in sawos itself.

`tools/sawos.py` is a copy and knows no command, so a newer one is taken from
sawos's `templates/product/tools/sawos.py` at the commit you pin; `python3
tools/product.py new` of that tree writes the same file.

## Writing a process

A process is written with an ordinary `main`, as `hello/src/main.saw` and
`greeter/src/main.saw` are:

```saw
import sos.{SosStatus}
import sosmain

/// A record's tag, as `process.toml` declares it.
static TAG_UART: UInt = 2

func main() -> Result<Void, SosStatus> {
    var set = sosmain.take_boot_set()
    var record = set.take(TAG_UART)!
    borrow let proc = sosmain.context().process() {
        let waiter = try proc.waiter_create()
        ...
    }
    print("served {} requests", n)
    return
}
```

Its `Saw.toml` depends on `sosmain`
(`sosmain = { path = "../.sawos/rt/main" }`) beside `sos`, and its source
imports it: that package's start-up runs `main`. `main` returns nothing, an
`Int` from 0 to 255, or a `Result` of either, and the process ends with
that status; an `Err` is written as `error: ...` and ends it with 1, which
needs a heap, since writing the error allocates (a process with no heap that
returns an `Err` panics instead). A panic ends it as `Faulted`, with its text
on the kernel's line.

`sosmain.take_boot_set()` hands `main` the records its `process.toml`
declares, once, to take by tag. `sosmain.context()` lends the process's
System and Process handles, which the runtime keeps for the process's life:
`main` uses them, and mints siblings of them, but cannot drop them or give
them away. `sosmain.exit(code)` ends the process early.

`print` writes a line to the image's console. An image names one in
`[image]`, as a serve record of a `uartproto` driver, in the grammar
`clients` uses:

```toml
[image]
console = "uart.uart"           # PROCESS.RECORD
```

The builder then gives every other process a client record of that connection,
which the runtime takes before `main` runs, so `main` cannot take it. A process
that also wants to speak to that driver itself, to read from it, say, declares
a client of its own and takes it from its boot set, as `hello` does. In an
image with no console, `print` writes through the kernel's debug print when the
process's System handle holds `debug`, and writes nothing when it does not.

A process's System handle keeps the rights its `process.toml` names in its
`system` record's `rights`. One that names none keeps its image's default,
which an image whose root is the stock root may state in `[system]`:

```toml
[system]
rights = ["process-self", "clock-get", "transfer"]
```

With no `[system]`, the default is all four rights a process may hold
(`debug`, `process-self`, `clock-get`, `transfer`), or in an image that
names a console the three without `debug`, since its processes print through
the console. `hello` and `greeter` name no rights, and have no `debug` in
their images. A process that writes through the kernel's debug print itself,
as a console's driver does, names `debug` in its own `rights`.

## Naming sawos

Every sawos path goes through `.sawos`:

- a package's dependencies, linker script and native files, in its
  `Saw.toml`: `sos = { path = "../.sawos/kernel/sysapi" }`;
- a sawos package in an image: `package = "sawos:drivers/svc-uart-ns16550"`.

Any other path in an image is from the product's root. To move to another
sawos commit, change `sha` in `sawos.pin`.
