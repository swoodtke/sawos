# A table of the file that is not known.
== base clean
== file posix/libc-test/not-run.toml
# What no shard runs.
[[test]]
name = "functional/dso"
reason = "no program: the shared object of a test"

[[test]]
name = "math/none"
reason = "libc-test has no rows for this target"

[[extra]]
name = "x"

[[api]]
name = "h2"
says = ["_SC_MISSING"]
reason = "musl lacks the name"
== says
{tree}/posix/libc-test/not-run.toml: only `[[test]]` and `[[api]]` entries are known, not ['api', 'extra', 'test']
