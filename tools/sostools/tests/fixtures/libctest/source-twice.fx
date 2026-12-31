# A test compiled twice into a program.
== base clean
== file posix/libc-test/general/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/functional/a.c", "../upstream/src/functional/a.c", "../upstream/src/functional/b.c", "../patched/src/regression/p.c", "main.c"]
== says
general.list: functional/a is twice in the program's sources
