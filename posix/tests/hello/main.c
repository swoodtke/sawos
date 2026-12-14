/* The first write: a program whose fds 1 and 2 are the spawner's sinks.
 *
 * It prints through stdio (buffered, so the bytes reach the backend as a
 * `writev` at the flush), writes 10 KiB with one `write` that crosses the
 * 8 KiB boundary of a request in the middle of a line, prints a line on fd 2
 * and exits 3.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Forty-one numbered lines of 250 bytes each, the newline included: 250 does
 * not divide 8192, so a line straddles the boundary of a request. */
#define LINES 41
#define LINE_BYTES 250

static char block[LINES * LINE_BYTES];

int main(int argc, char **argv)
{
	printf("hello argc=%d argv1=%s\n", argc, argc > 1 ? argv[1] : "none");
	printf("env HELLO=%s\n", getenv("HELLO"));
	printf("long double %Lf\n", 1.5L);
	fflush(stdout);

	for (int i = 0; i < LINES; i++) {
		char *line = block + i * LINE_BYTES;
		memset(line, 'x', LINE_BYTES);
		int n = snprintf(line, LINE_BYTES, "line %02d ", i);
		line[n] = 'x';
		line[LINE_BYTES - 1] = '\n';
	}
	if (write(1, block, sizeof block) != (ssize_t)sizeof block)
		return 4;

	fprintf(stderr, "to stderr\n");
	exit(3);
}
