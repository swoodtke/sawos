# A math test a shard runs whose table of rows is empty.
== base clean
== file posix/libc-test/upstream/src/math/m.c
static struct { int a; } t[] = {
};
int main(void)
{
    return t[0].a;
}
== says
math/m does nothing on this target, so it passes whatever the C library does: it goes in not-run.toml
