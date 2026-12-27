# musl

musl 1.2.6 (MIT, `COPYRIGHT`), vendored as a Blade package of compiled C for
aarch64. `VENDOR.toml` is the pin; `tools/vendor` holds the tree to it.

## What is here

- `upstream/`: the subset of the release that musl's own build compiles for
  aarch64, plus its headers, byte for byte. A source an aarch64 source replaces
  is not here (musl's rule), and neither is a file the overlay stands in for
  (`VENDOR.toml` says each, with its reason). `upstream.sha256` has the SHA-256
  of every file taken, `COPYRIGHT` and `VERSION` included.
- `patches/` and `patched/`: changes upstream made after the release to files
  the build compiles, and those files with the changes made. `VENDOR.toml` says
  of each patch where it is from, whether musl has merged it, what it mends and
  the files it changes (`touches`). `upstream/` keeps the release's file, and
  the build compiles the one in `patched/`. A source finds a header it includes
  in quotes beside itself first, so a patched header is read by the sources in
  `patched/` alone: where the others of its directory must read it too, the
  patch names them (`beside`), and `patched/` has them as the release does. A
  header whose change the other sources of its directory need not read is named
  `unread` with the reason, and the tool refuses a header that a source beside
  it includes in quotes which the patch names neither way. A header is also
  found through the manifest's `include-dirs`, which name directories of
  `upstream/`: one a patch changes, in such a directory, is read as the patch
  makes it only where `patched/`'s directory stands ahead of each `upstream/`
  directory of `include-dirs` that has a file of that name (the manifest says
  so), or when the patch names it `unread`; one that a file of another of
  those directories includes by a path (musl's wrappers of its public headers)
  is read as the release has it whatever the order, unless that file is patched
  too. A patch that makes a file the release has not (`creates`) puts it in
  `patched/` alone.
- `generated/`: the headers musl's build writes (`bits/alltypes.h`,
  `bits/syscall.h`, `version.h`), written by `tools/vendor` by musl's own rules.
- `sos/`: the overlay. `syscall_arch.h` makes musl's `__syscall0` to
  `__syscall6` calls of `__sos_syscall`, the one function a program answers
  every system call through; `clone.c`, `restore.c`, `syscall_cp.c` and
  `unmapself.c` stand in for the assembly and the source that would make a
  clone or a signal return, which a process here cannot. `map_file.c` maps the
  files musl reads itself (a time zone, a locale, a catalogue) privately, where
  musl's asks for a shared map, which a process here cannot have.
  `posix_spawn.c` reads musl's file actions and attributes into the two
  structs of `sos_spawn.h` and calls the backend's `__sos_posix_spawn`, and
  `posix_spawnattr_setflags.c` also admits `POSIX_SPAWN_NOSPAWN_NP` (declared in
  `sos_spawn.h`, which a program that spawns with it includes through the
  `sos` directory). `killpg.c` names a group to the backend's `__sos_killpg`
  by its number, since `kill` reads the negative of group 1 as everyone.
  `ttyname_r.c` asks the terminal's server its name (`TIOCGNAME`) in place of
  reading `/proc/self/fd`, and puts `/dev/term/` in front of it. Each
  says what it does.
- `Saw.toml`: the sources, by directory, and by name in a directory where a
  patch changes one. The block between the `vendor:` marker lines is the tool's.
- `src/lib.saw`: the Saw file a package has to have, empty.

A program that links musl defines `__sos_syscall` and `_start`, and takes the
package as a dependency. A program reads musl's headers through four include
directories of its own manifest, in this order (`tests/musl-smoke` in
`posix/tests` is the worked example):

    upstream/arch/aarch64
    upstream/arch/generic
    generated
    upstream/include

The package's C is compiled for the program's target, and with the floating
point registers off unless the program's manifest turns them on, which musl
needs (`target-features = "+fp-armv8,+neon"`). `long double` is binary128 in
software, and the helpers it calls are `posix/compiler-rt`'s: a program that
links musl takes that package as a dependency too.

musl's compiled C is linked as objects, whole, until Blade archives a package's
C; `Saw.toml` says where the one line goes that changes that.

## Re-importing

Nothing here reaches the network, and neither does the tool. Fetch and unpack
the release outside the tree, check the tarball, and run the tool on the
unpacked directory:

    curl -fsSLO https://musl.libc.org/releases/musl-1.2.6.tar.gz
    echo "d585fd3b613c66151fc3249e8ed44f77020cb5e6c1e635a616d3f9f82460512a  musl-1.2.6.tar.gz" | shasum -a 256 -c -
    tar -xzf musl-1.2.6.tar.gz

    # in tools/vendor: blade build
    vendor musl import musl-1.2.6 posix/musl posix/rt/src/linux/syscall.saw

`import` holds the release to `upstream.sha256` (its version, each file and each
digest) and the patches to theirs before it writes anything, and replaces
`upstream/` and `patched/` whole. For a new release, change `[release]` in
`VENDOR.toml`, take out each patch whose change the release has, and run
`vendor musl pin` on the unpacked tree first, which writes `upstream.sha256`;
review the diff.

`vendor musl check posix/musl posix/rt/src/linux/syscall.saw` holds the
vendored tree and the patches to the pin, `patched/` to what the patches make,
every written file to what the import would write, and `Saw.toml` to one compile
of each source: one that is compiled twice or not at all is refused by its name.
A file of `patches/` that the pin does not name is refused, and so are a patch
that changes other files than its own `touches` lists and one whose `merged`
does not agree with its source: a merged patch is the commit its source names.
The runner runs it, and refuses an edited file by name. The table of Linux
system call numbers (`posix/rt/src/linux/syscall.saw`) is one of those files.
