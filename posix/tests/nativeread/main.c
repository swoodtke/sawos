/* A native `read` beside musl's `fread` on one descriptor, as a program
 * `procd` spawns from the image's archive: its fd 1 is a sink its parent
 * serves, which takes a line of up to about 100 bytes a `write`.
 *
 * `read` is the Saw package's (`src/main.saw`), linked ahead of musl's, and it
 * counts its calls in `native_read_calls`. The program opens a file with
 * musl's `open`, `read`s its first bytes, reads on through `fdopen` and
 * `fread`, which reach the kernel through `readv` and never `read`, and `read`s
 * again after an `lseek`. Every answer is the file's bytes, which one fd table
 * and one description serve to both, and the count is exactly the program's
 * own two `read` calls, so the `read` that ran is known to be the Saw one.
 *
 * It exits 55 only when each check held.
 */

#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

/* The native `read`'s calls, bumped from Saw by `native_read_bump`. */
volatile unsigned long native_read_calls;

void native_read_bump(void)
{
	native_read_calls++;
}

static int failures;

static void check(int ok, const char *what)
{
	char line[100];
	size_t n = 0;
	const char *head = ok ? "native: " : "native: FAILED ";

	if (!ok)
		failures++;
	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

int main(void)
{
	char a[8], b[8], c[8];
	FILE *f;
	int fd = open("/etc/motd", O_RDONLY);

	/* /etc/motd is "hello, archive\n". */
	check(fd >= 0, "open of the archive's file");
	memset(a, 0, sizeof a);
	check(read(fd, a, 5) == 5 && memcmp(a, "hello", 5) == 0, "read answers the file's first bytes");
	f = fdopen(fd, "r");
	memset(b, 0, sizeof b);
	check(f && fread(b, 1, 7, f) == 7 && memcmp(b, ", archi", 7) == 0,
	      "fread on the same fd goes on from there");
	check(lseek(fd, 0, SEEK_SET) == 0, "lseek to the start");
	memset(c, 0, sizeof c);
	check(read(fd, c, 5) == 5 && memcmp(c, "hello", 5) == 0, "read after the lseek answers the start");
	check(native_read_calls == 2, "the native read ran for exactly the program's two reads");
	return failures ? 1 : 55;
}
