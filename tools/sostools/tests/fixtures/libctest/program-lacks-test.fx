# A test in the list and the image and not in its program's sources.
== base clean
== file posix/libc-test/general/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/functional/b.c", "../patched/src/regression/p.c", "main.c"]
== says
general.list: functional/a is in the list and the image's links and not in the program's sources
