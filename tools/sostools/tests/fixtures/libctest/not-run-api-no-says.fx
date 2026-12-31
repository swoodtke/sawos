# A header test with no `says`.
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
reason = "musl lacks the name"
== says
{tree}/posix/libc-test/not-run.toml: api 'h2': an entry has ['name', 'reason', 'says'], not ['name', 'reason'], and a reason that says something
