# A test with more words than the guest takes.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15
test functional.b /libc-test/functional/b
test regression.p /libc-test/regression/p
== says
{tree}/posix/libc-test/general.list:4: test 'functional.a' has 17 argv entries, more than the guest's 16
