# One test listed by two shards.
== base clean
== file posix/libc-test/math.list
shard libctest-math
guard 120
test math.m /libc-test/math/m
test functional.a /libc-test/functional/a
== says
functional/a is listed 2 times, in the shards and not-run.toml together
math.list: functional/a is in the list and not in the program's sources or the image's links
