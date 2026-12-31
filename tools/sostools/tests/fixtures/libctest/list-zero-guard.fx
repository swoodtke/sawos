# A list whose guard is zero.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 0
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list: a list has a nonzero `guard`
