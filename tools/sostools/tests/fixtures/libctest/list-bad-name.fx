# A test name that is not one path component.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a
test functional/b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list:5: 'functional/b' is not a test name: one path component, and not `.`, `..` or `*`
