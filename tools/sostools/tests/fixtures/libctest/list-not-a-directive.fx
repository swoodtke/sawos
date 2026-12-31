# A line of a list that is no directive.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
surprise 1
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list:4: not a directive: 'surprise 1'
