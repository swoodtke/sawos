# A test a shard runs and `not-run.toml` says is not run.
== base clean
== file posix/libc-test/not-run.toml
# What no shard runs.
[[test]]
name = "functional/dso"
reason = "no program: the shared object of a test"

[[test]]
name = "math/none"
reason = "libc-test has no rows for this target"

[[test]]
name = "functional/a"
reason = "a reason"

[[api]]
name = "h2"
says = ["_SC_MISSING"]
reason = "musl lacks the name"
== says
functional/a is listed 2 times, in the shards and not-run.toml together
