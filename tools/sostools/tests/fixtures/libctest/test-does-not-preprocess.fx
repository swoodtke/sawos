# A test that does not preprocess.
== base clean
== file posix/libc-test/upstream/src/functional/c.c
#error no
== says-has
functional/c does not preprocess:
c.c:1:2: error: no
