# A test whose name is not its path with dots.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.q /libc-test/functional/a
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list: the test functional.q is run as /libc-test/functional/a, not as /libc-test/DIR/NAME
