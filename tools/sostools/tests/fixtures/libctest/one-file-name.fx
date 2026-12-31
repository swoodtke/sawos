# Two tests of one program with one file name.
== base clean
== file posix/libc-test/upstream/src/regression/a.c
int main(void)
{
    return 4;
}
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test regression.a /libc-test/regression/a
test regression.p /libc-test/regression/p
== file posix/libc-test/general/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/functional/a.c", "../upstream/src/functional/b.c", "../patched/src/regression/p.c", "../upstream/src/regression/a.c", "main.c"]
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
  { path = "/libc-test/regression/a", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/general.list" },
]
== says
general.list: functional/a and regression/a have one file name, by which the program knows a test
