# A shard lists a test upstream does not have.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a
test functional.b /libc-test/functional/b
test functional.zz /libc-test/functional/zz
test regression.p /libc-test/regression/p
== says
functional/zz is listed, and upstream has no such test
general.list: functional/zz is in the list and not in the program's sources or the image's links
