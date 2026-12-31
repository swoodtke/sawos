# A program that compiles a test as upstream has it where a patched form is
# there.
== base clean
== file posix/libc-test/general/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/functional/a.c", "../upstream/src/functional/b.c", "../upstream/src/regression/p.c", "main.c"]
== says
general/Saw.toml compiles src/regression/p.c as upstream has it, and patched/src/regression/p.c is there
