# A shard of each kind: a tree of tests, two lists, their programs and
# images, `not-run.toml` and the cases that name them. Both tools pass.
== file posix/libc-test/upstream/src/common/options.h.in
optiongroups_unistd_end
AA 1
BB 2
== file posix/libc-test/upstream/src/common/print.c
int print_value;
== file posix/libc-test/upstream/src/functional/a.c
int main(void)
{
    return 1;
}
== file posix/libc-test/upstream/src/functional/b.c
int main(void)
{
    g();
    return 0;
}
== file posix/libc-test/upstream/src/functional/dso.c
int dso_value;
== file posix/libc-test/upstream/src/math/m.c
static struct { int a; } t[] = {
    {1},
};
int main(void)
{
    return t[0].a;
}
== file posix/libc-test/upstream/src/math/none.c
static struct { int a; } t[] = {
};
int main(void)
{
    return 0;
}
== file posix/libc-test/upstream/src/regression/p.c
int main(void)
{
    return 2;
}
== file posix/libc-test/upstream/src/api/h1.c
int x;
== file posix/libc-test/upstream/src/api/h2.c
int y = _SC_MISSING;
== file posix/libc-test/patched/src/regression/p.c
int main(void)
{
    return 3;
}
== file posix/libc-test/not-run.toml
# What no shard runs.
[[test]]
name = "functional/dso"
reason = "no program: the shared object of a test"

[[test]]
name = "math/none"
reason = "libc-test has no rows for this target"

[[api]]
name = "h2"
says = ["_SC_MISSING"]
reason = "musl lacks the name"
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== file posix/libc-test/math.list
shard libctest-math
guard 120
test math.m /libc-test/math/m
== file posix/libc-test/common/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/common/print.c"]
== file posix/libc-test/general/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/functional/a.c", "../upstream/src/functional/b.c", "../patched/src/regression/p.c", "main.c"]
== file posix/libc-test/math/Saw.toml
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/math/m.c"]
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/general.list" },
]
== file tests/images/bad.toml
# An image that is no shard's: it holds no program of libc-test and its
# archive would fail every check, so it is read only by a case that is a shard.
[archive]
files = [
  { path = "/bin/sh", link = "/bin/toybox" },
]
== file tests/images/math.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/math" },
  { path = "/libc-test/math/m", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/math.list" },
]
== file tests/cases/gate/libc.toml
format = 1

[[case]]
name = "libctest_general"
image-file = { arm64 = "general.toml" }

[case.suite]
list = "posix/libc-test/general.list"
expected = "posix/libc-test/expected.toml"

[[case]]
name = "libctest_math"
image-file = { arm64 = "math.toml" }

[case.suite]
list = "posix/libc-test/math.list"
expected = "posix/libc-test/expected.toml"

# A case that is red on purpose is not a shard.
[[case]]
name = "libctest_mutant"
like = "libctest_general"
image-file = { arm64 = "bad.toml" }
red-by = ["a line"]

[[case]]
name = "other_suite"
image-file = { arm64 = "bad.toml" }

[case.suite]
list = "posix/tests/other.list"
expected = "posix/tests/expected.toml"
== says
