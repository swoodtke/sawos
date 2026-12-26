/* The allocator musl's regex sources are compiled against for this test: each
 * call is counted, and the one numbered `oom_fail_at` answers null. The host's
 * own allocator does the rest. */

#include <stddef.h>

extern void *malloc(size_t);
extern void *calloc(size_t, size_t);
extern void *realloc(void *, size_t);
extern void free(void *);

long oom_calls, oom_fail_at;

static int fails(void)
{
	oom_calls++;
	return oom_calls == oom_fail_at;
}

void *oom_malloc(size_t n)
{
	return fails() ? 0 : malloc(n);
}

void *oom_calloc(size_t count, size_t n)
{
	return fails() ? 0 : calloc(count, n);
}

void *oom_realloc(void *p, size_t n)
{
	return fails() ? 0 : realloc(p, n);
}

void oom_free(void *p)
{
	free(p);
}
