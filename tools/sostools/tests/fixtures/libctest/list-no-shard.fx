# A list with no shard.
== base clean
== file posix/libc-test/general.list
# The general shard.
guard 120
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list: a list names its `shard`
