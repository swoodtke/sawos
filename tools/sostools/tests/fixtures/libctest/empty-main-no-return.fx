# The same, with no return.
== base clean
== file posix/libc-test/upstream/src/functional/b.c
int main() {}
== says
functional/b does nothing on this target, so it passes whatever the C library does: it goes in not-run.toml
