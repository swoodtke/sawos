# libc-test

musl's own test suite (MIT, `upstream/COPYRIGHT`), vendored: C programs that
call the C library and exit 0 when it did what the test wants. They run on musl
and the POSIX backend (`posix/musl`, `posix/rt`), many to a boot, by `posixrun`
(`posix/runner`). `VENDOR.toml` is the pin; `tools/vendor` holds the tree to it.

## What is here

- `upstream/`: the part of the commit the package takes, byte for byte: the
  functional, regression, math and header tests, the helpers they share
  (`src/common`), and the licence. `upstream.sha256` has the SHA-256 of each
  file.
- `patches/` and `patched/`: the changes this tree makes to five tests and one
  helper, and those files with the changes made. `VENDOR.toml` says why of each.
  Two change what a pass means. `functional.vfork` makes its children with
  `posix_spawn`, so it holds how a child's end is reported and nothing of
  `vfork`, which is refused. `t_memfill`, the helper `malloc-oom`, `setenv-oom`
  and `pthread_create-oom` fill the memory with, no longer sets `RLIMIT_DATA`:
  `setrlimit` is refused, and the limit was there to stop `brk`, which never
  moves here. The three tests run out of memory all the same, and are of that.
- `absent/`: an empty header for each one a math test includes from a directory
  that is left out (below).
- `register.h`, `common/main.c`: how one program holds many tests. `register.h`
  is included ahead of each test, makes its `main` local to its own object and
  puts it on a list by its source's name. The archive holds a program once and
  links it at `/libc-test/DIR/NAME` for each test, and `main.c` runs the test
  its `argv[0]` names. So a test is a process of its own, with its own memory
  and its own path, and the build makes two programs and not three hundred.
- `general/`, `math/`: the programs, the functional and regression tests and
  the math tests. `regression/flockfile-list` defines `malloc` for the whole
  program it is in, so it is in `math/`, whose tests allocate nothing.
  `common/` is the helpers and `main`, which both programs link.
- `*.list`: the shards, each the list `posixrun` reads in its image
  (`tests/images/posix_libctest_*_arm64.toml`). A test's name is `DIR.NAME`.
- `expected.toml`: the tests that fail here, each with its reason, how it ends
  and a line of what it prints. A test that fails otherwise is reported, and one
  that begins to pass must lose its entry.
- `not-run.toml`: what no shard runs, each with its reason: the shared objects,
  the tests that hang or do nothing certain when a thread cannot be made, those
  that do nothing for aarch64's `long double`, and the header test that does not
  compile against musl's headers.

`tools/libctest.py` holds the lists, `not-run.toml`, the vendored tests, the
programs' sources and the images' links to one another and compiles the header
tests; the runner runs it in a full run and by `--mutant libctest`.

## What is left out, and what the tests lose

This tree is under Apache-2.0, its test data included, and three things in
libc-test are under terms that do not fit it. `vendor` refuses a file of any of
them, wherever it is listed or found.

| left out | terms | what is lost |
|---|---|---|
| `src/math/crlibm/` | the GNU GPL, version 2 | crlibm's vectors, which 15 of the tests that run also had: `acos`, `asin`, `atan`, `cos`, `cosh`, `exp`, `expm1`, `log`, `log10`, `log1p`, `log2`, `pow`, `sin`, `sinh` and `tan` |
| `src/math/ucb/` | a notice of Sun's that forbids redistribution for a fee | ucbtest's vectors for 40 functions |
| `src/functional/fnmatch.c` | in doubt: it says it is adapted from dietlibc's test (GPL) and glibc's (LGPL) | the one test of `fnmatch` |

Each math test keeps the rows of `sanity/` and `special/`, libc-test's own. The
import writes a header that holds one comment in the place of each header that
is left out, so no test needs a patch for it.

## Running it

    python3 tools/sos_runner.py --arch arm64-hvf \
        --case posix_libctest_math,posix_libctest_general

One test, in the image that is there:

    python3 tools/sos_runner.py --arch arm64-hvf \
        --case posix_libctest_general --test functional.popen

## Re-importing

Nothing here reaches the network, and neither does the tool. libc-test has no
releases, so the pin is a commit, checked by the digest of its tar. Fetch and
unpack it outside the tree, in a directory of its own, and run the tool on it:

    git clone https://repo.or.cz/libc-test.git repo
    git -C repo archive --format=tar --prefix=libc-test/ \
        -o "$PWD/libc-test.tar" 63e36e934e8f2bedf645303a90b64098e2af6c8f
    echo "e3130643a9207b6ad229fcbda94c9361dca8abdf926b641583b21706ba11139b  libc-test.tar" | shasum -a 256 -c -
    tar -xf libc-test.tar

    # in tools/vendor: blade build
    vendor libctest import libc-test posix/libc-test

`import` holds the commit's files to `upstream.sha256` and the patches to their
digests, makes `patched/` and `absent/` in a scratch directory, and only then
replaces them and `upstream/`. For another commit, change `[release]` in
`VENDOR.toml` and run `vendor libctest pin` on the unpacked tree first, read the
files that are new for their terms, then make the patches fit, and put each new
test in a list or in `not-run.toml`.
