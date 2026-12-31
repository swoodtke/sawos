# The same, by a pattern of the sources.
== base clean
== file posix/libc-test/common/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/common/print.c", "../upstream/src/regression/*.c"]
== says
common/Saw.toml compiles src/regression/p.c as upstream has it, and patched/src/regression/p.c is there
