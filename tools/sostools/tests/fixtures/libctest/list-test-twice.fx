# A test twice in a list.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list:6: test 'functional.b' twice
