# A test a shard runs whose `main` does nothing: it passes whatever the C
# library does.
== base clean
== file posix/libc-test/upstream/src/functional/b.c
int main(void) { return 0; }
== says
functional/b does nothing on this target, so it passes whatever the C library does: it goes in not-run.toml
