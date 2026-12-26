# compiler-rt

The 24 binary128 helpers aarch64's `long double` needs (`__addtf3`, `__multf3`,
the comparisons, the conversions and the complex products, the list is the
`c-sources` of `Saw.toml`), from LLVM's compiler-rt builtins (Apache-2.0 with
the LLVM exception, `upstream/LICENSE.TXT`), patched so that every one rounds
by `FPCR` and raises IEEE-754's flags in `FPSR`. `VENDOR.toml` is the pin;
`tools/vendor` holds the tree to it.

## What is here

- `upstream/`: the files the helpers need, byte for byte, laid out as the
  release's `compiler-rt/lib/builtins` is, with the licence at the top.
  `upstream.sha256` has the SHA-256 of every file.
- `patches/`: what the helpers lack as released, which is nearly everything of
  the floating-point environment: the release rounds to nearest in every
  operation but add and subtract, overflows an add to infinity whatever the
  mode, and raises Inexact from add and subtract alone. `VENDOR.toml` says what
  each patch does, its SHA-256, the files it changes (`touches`) and the order
  they apply in.
- `builtins/`: `upstream/` with the patches applied, which the package
  compiles. Never edit it: change a patch and run the import.
- `overlay/`: the part that is ours. `fp_ieee.h` is the rounding and the flags
  the patched sources share (`crt_round_pack`), `fp_raise.c` the raising of
  FPSR's flags beside the vendored `aarch64/fp_mode.c`, which reads the mode.
- `Saw.toml`: the sources. `src/lib.saw` is the Saw file a package has to
  have, empty.

## The environment the helpers keep

Rounding is `FPCR.RMode`; a result is rounded as `fp_ieee.h`'s `crt_round_pack`
says, and its tininess is detected before rounding, as Arm defines it. The flags
are `FPSR`'s cumulative bits, which a helper only adds to: Invalid (a signaling
NaN, infinity less infinity, zero times infinity, `0/0`, `inf/inf`, an integer
conversion out of range, an ordered comparison with any NaN), DivideByZero,
Overflow, Underflow (a tiny, inexact result) and Inexact. A NaN result is quiet
and keeps the first NaN operand's payload; an invalid operation answers the
default NaN. `tests/binary128` in `posix/tests` holds each helper to this in
each of the four rounding modes.

A program takes the package as a dependency and the image's manifest names
`target-features = "+fp-armv8,+neon"`, which the helpers need and an image does
not otherwise have. The objects are linked whole until Blade archives a
package's C; `Saw.toml` says where the one line goes that changes that.

## Re-importing

Nothing here reaches the network, and neither does the tool. Fetch the files
outside the tree (`PATH` is each line of `files` in `VENDOR.toml`, `BASE` its
`url`), put each at `PATH` in a directory, and run the tool on it:

    mkdir release
    # for each PATH of `files`, except LICENSE.TXT:
    #     curl -fsSL --create-dirs -o release/PATH BASE/lib/builtins/PATH
    curl -fsSL -o release/LICENSE.TXT BASE/LICENSE.TXT

    # in tools/vendor: blade build
    vendor compilerrt import release posix/compiler-rt

`import` holds the files to `upstream.sha256` (the first mismatch refused by its
name) before it writes anything, replaces `upstream/` whole and writes
`builtins/`; a patch whose context is no longer the file's is refused by its
name. For a new release, change `[release]` in `VENDOR.toml`, run
`vendor compilerrt pin release posix/compiler-rt` first, which writes
`upstream.sha256`, then rework the patches and review the diff.

`vendor compilerrt check posix/compiler-rt` holds `upstream/` to the digests,
each patch to its digest and to the files its `touches` lists, and `builtins/`
to what the patches make; the runner runs it. The expected answers
of the tests are written by `tools/binary128_vectors.py`.
