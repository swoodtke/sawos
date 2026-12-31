# A test upstream has that no shard runs and `not-run.toml` does not mention.
== base clean
== file posix/libc-test/upstream/src/functional/c.c
int main(void)
{
    return 5;
}
== says
functional/c is in no shard, and not-run.toml does not say why
