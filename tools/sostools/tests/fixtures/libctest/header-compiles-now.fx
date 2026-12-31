# An entry of `not-run.toml` for a header test that compiles.
== base clean
== file posix/libc-test/not-run.toml
# What no shard runs.
[[test]]
name = "functional/dso"
reason = "no program: the shared object of a test"

[[test]]
name = "math/none"
reason = "libc-test has no rows for this target"

[[api]]
name = "h1"
says = ["_SC_X"]
reason = "a reason"

[[api]]
name = "h2"
says = ["_SC_MISSING"]
reason = "musl lacks the name"
== says
the header test h1 compiles now: its entry in not-run.toml must go
