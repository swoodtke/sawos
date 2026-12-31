# A header test that does not compile and that `not-run.toml` does not mention.
== base clean
== file posix/libc-test/upstream/src/api/h3.c
int z = Q_UNDEFINED;
== says-has
the header test h3 does not compile:
{tree}/posix/libc-test/upstream/src/api/h3.c:1:9: error: use of undeclared identifier 'Q_UNDEFINED'
