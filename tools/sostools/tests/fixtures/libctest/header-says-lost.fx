# An entry that says an error the compiler does not give.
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
name = "h2"
says = ["_SC_MISSING", "_SC_NEVER"]
reason = "musl lacks the name"
== says
the header test h2 fails otherwise than not-run.toml says: ['_SC_NEVER']
