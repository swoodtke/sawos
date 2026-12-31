# A test whose command line is not its own path.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a extra
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list: the test functional.a is run as /libc-test/functional/a extra, not as /libc-test/DIR/NAME
