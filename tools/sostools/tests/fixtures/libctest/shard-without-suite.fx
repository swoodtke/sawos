# A case that is like a shard and without its suite is no shard.
== base clean
== file tests/cases/gate/libc.toml
format = 1

[[case]]
name = "libctest_general"
image-file = { arm64 = "general.toml" }

[case.suite]
list = "posix/libc-test/general.list"
expected = "posix/libc-test/expected.toml"

[[case]]
name = "libctest_math"
image-file = { arm64 = "math.toml" }

[case.suite]
list = "posix/libc-test/math.list"
expected = "posix/libc-test/expected.toml"

# A case that is red on purpose is not a shard.
[[case]]
name = "libctest_mutant"
like = "libctest_general"
image-file = { arm64 = "bad.toml" }
red-by = ["a line"]

[[case]]
name = "libctest_less"
like = "libctest_general"
image-file = { arm64 = "bad.toml" }
without = ["suite"]

[[case]]
name = "other_suite"
image-file = { arm64 = "bad.toml" }

[case.suite]
list = "posix/tests/other.list"
expected = "posix/tests/expected.toml"
== says
