# A test in the program and the image and not in the list.
== base clean
== file posix/libc-test/general.list
# The general shard.
shard libctest-general
guard 120
test functional.a /libc-test/functional/a
test regression.p /libc-test/regression/p
== says
functional/b is in no shard, and not-run.toml does not say why
general.list: functional/b is in the program's sources and the image's links and not in the list
