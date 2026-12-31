# A name with characters that do not print is written with escapes, as the
# Python writes it.
== base clean
== file posix/libc-test/not-run.toml
# What no shard runs.
[[test]]
name = "functional/d\u0085so\u2003\ufeff\U000E0001\u00ad"

[[test]]
name = "math/none"
reason = "libc-test has no rows for this target"

[[api]]
name = "h2"
says = ["_SC_MISSING"]
reason = "musl lacks the name"
== says
{tree}/posix/libc-test/not-run.toml: test 'functional/d\x85so\u2003\ufeff\U000e0001\xad': an entry has ['name', 'reason'], not ['name'], and a reason that says something
