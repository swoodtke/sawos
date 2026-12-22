/* The allocator over the backend's maps: blocks that grow past every length
 * a map comes in, memory that reads zero when it has to, and memory that runs
 * out, is given back and serves another process.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include "seam.h"

/* Three blocks grown by turns, so that each growth finds its neighbour in the
 * way, and shrunk again. */
void malloc_grow(void)
{
	char *p[3] = { 0, 0, 0 };
	size_t n = 0, next;
	int i;

	for (next = 16; next <= 1 << 20; next = next * 2 + next / 2) {
		for (i = 0; i < 3; i++) {
			char *q = realloc(p[i], next);
			long bad;

			NEED(q, "%zu: %s", next, strerror(errno));
			bad = differs(q, n, (unsigned)i);
			CHECK(bad < 0, "block %d, byte %ld of %zu once %zu", i, bad, n, next);
			fill(q, next, (unsigned)i);
			p[i] = q;
		}
		n = next;
	}
	for (; n > 16; n /= 3) {
		for (i = 0; i < 3; i++) {
			long bad;
			char *q = realloc(p[i], n / 3);

			NEED(q, "%zu: %s", n / 3, strerror(errno));
			bad = differs(q, n / 3, (unsigned)i);
			CHECK(bad < 0, "block %d, byte %ld of %zu once %zu", i, bad, n / 3, n);
			p[i] = q;
		}
	}
	for (i = 0; i < 3; i++)
		free(p[i]);
}

void malloc_zero(void)
{
	static const size_t sizes[] = { 24, 500, 4096, 40000, 131072, 300000 };
	volatile size_t huge = SIZE_MAX / 2;
	size_t s, i, a;
	void *v;

	/* Memory freed full of ones reads zero through calloc. */
	for (s = 0; s < sizeof sizes / sizeof sizes[0]; s++) {
		size_t n = sizes[s];
		int round;

		for (round = 0; round < 4; round++) {
			unsigned char *p = calloc(1, n);

			NEED(p, "%zu: %s", n, strerror(errno));
			for (i = 0; i < n && p[i] == 0; i++)
				;
			CHECK(i == n, "calloc of %zu holds %d at %zu", n, p[i < n ? i : 0], i);
			memset(p, 0xFF, n);
			free(p);
		}
	}
	for (a = 16; a <= 65536; a *= 4) {
		v = 0;
		i = (size_t)posix_memalign(&v, a, 3 * a + 1);
		CHECK(i == 0 && v && (uintptr_t)v % a == 0, "%zu: %d, %p", a, (int)i, v);
		if (v)
			memset(v, 1, 3 * a + 1);
		free(v);
	}
	errno = 0;
	v = malloc(huge);
	CHECK(!v && errno == ENOMEM, "%p: %s", v, strerror(errno));
	errno = 0;
	v = calloc(huge, 4);
	CHECK(!v && errno == ENOMEM, "%p: %s", v, strerror(errno));
	free(0);
}

#define BLOCK (1 << 20)
#define BLOCKS_MOST 64

/* Allocates and fills blocks until there is no more, or `most`. */
static int take_blocks(char **blocks, int most)
{
	int n = 0;

	errno = 0;
	while (n < most && (blocks[n] = malloc(BLOCK))) {
		memset(blocks[n], n + 1, BLOCK);
		n++;
	}
	return n;
}

static void free_blocks(char **blocks, int n)
{
	int i;

	for (i = 0; i < n; i++) {
		CHECK(blocks[i][0] == i + 1 && blocks[i][BLOCK / 2] == i + 1 && blocks[i][BLOCK - 1] == i + 1,
		      "block %d of %d holds %d, %d, %d", i, n, blocks[i][0], blocks[i][BLOCK / 2],
		      blocks[i][BLOCK - 1]);
		free(blocks[i]);
	}
}

/* Everything there is to have, twice over: what the first turn frees, the
 * second gets, and then another process does. The child takes most of it,
 * which it could not were it still this one's. */
void malloc_exhaust(void)
{
	static char *blocks[BLOCKS_MOST];
	int first, again, st;
	char want[8];

	first = take_blocks(blocks, BLOCKS_MOST);
	CHECK(first < BLOCKS_MOST && errno == ENOMEM, "%d blocks: %s", first, strerror(errno));
	NEED(first >= 8, "only %d blocks", first);
	free_blocks(blocks, first);
	again = take_blocks(blocks, BLOCKS_MOST);
	CHECK(again == first, "%d blocks, then %d", first, again);
	free_blocks(blocks, again);
	snprintf(want, sizeof want, "%d", first - 4);
	st = run("child-args", "take", want);
	CHECK(exited(st, 0), "a child that takes %s blocks: %s", want, status_text(st));
}

/* The child of malloc_exhaust, through `child_args`. */
void malloc_child(int want)
{
	static char *blocks[BLOCKS_MOST];
	int n = take_blocks(blocks, want);

	CHECK(n == want, "%d of %d blocks: %s", n, want, strerror(errno));
	free_blocks(blocks, n);
}
