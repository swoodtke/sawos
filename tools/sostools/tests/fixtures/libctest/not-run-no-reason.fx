# An entry with no reason.
== base clean
== file posix/libc-test/not-run.toml
# What no shard runs.
[[test]]
name = "functional/dso"

[[test]]
name = "math/none"
reason = "libc-test has no rows for this target"

[[api]]
name = "h2"
says = ["_SC_MISSING"]
reason = "musl lacks the name"
== says
{tree}/posix/libc-test/not-run.toml: test 'functional/dso': an entry has ['name', 'reason'], not ['name'], and a reason that says something
