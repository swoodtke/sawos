# A header test that fails by an error its entry does not say.
== base clean
== file posix/libc-test/upstream/src/api/h2.c
int y = _SC_MISSING;
int w = OTHER_UNDEFINED;
== says-has
the header test h2 fails otherwise than not-run.toml says: [
error: use of undeclared identifier 'OTHER_UNDEFINED'
