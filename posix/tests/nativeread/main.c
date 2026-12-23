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
 * Then a signal's handler, which runs at the end of the native `read` as it does
 * at the end of musl's `pread`, and finds what was read in the buffer. A
 * handler whose own call fails leaves the `errno` of the call it ran at the end
 * of.
 *
 * It exits 55 only when each check held.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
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

static char text[8];
static volatile sig_atomic_t calling, ran, seen;

static void on_alarm(int sig)
{
	(void)sig;
	if (!calling)
		return;
	ran++;
	seen = text[0] == 'h';
}

static void on_alarm_fail(int sig)
{
	(void)sig;
	if (!calling)
		return;
	ran++;
	open("/none", O_RDONLY);
}

static int failing(int fd, int native)
{
	errno = 0;
	if (native)
		read(fd, text, 5);
	else
		pread(fd, text, 5, 0);
	return errno;
}

/* Reads of a pipe's write end, which its server refuses, until a handler that
 * fails for another reason has run at the end of one: each says what the first
 * did. */
static int refused(int native)
{
	int p[2], first, held;

	pipe(p);
	first = failing(p[1], native);
	held = first != 0 && first != ENOENT;
	ran = 0;
	while (!ran) {
		calling = 1;
		held = failing(p[1], native) == first && held;
		calling = 0;
	}
	close(p[0]);
	close(p[1]);
	return held;
}

/* The first five bytes of `fd`, by one or the other, until the handler has run
 * at the end of one. */
static int handled(int fd, int native)
{
	ran = 0;
	seen = 0;
	while (!ran) {
		lseek(fd, 0, SEEK_SET);
		memset(text, 0, sizeof text);
		calling = 1;
		if (native)
			read(fd, text, 5);
		else
			pread(fd, text, 5, 0);
		calling = 0;
	}
	return seen;
}

int main(void)
{
	struct itimerval every = { { 0, 1000 }, { 0, 1000 } };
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
	/* A read that does not reach its server gives no signal the time to come. */
	if (failures)
		return 1;
	signal(SIGALRM, on_alarm);
	setitimer(ITIMER_REAL, &every, 0);
	check(handled(fd, 1), "a handler runs at the end of a native read, its bytes there");
	check(handled(fd, 0), "as it does at the end of musl's pread");
	signal(SIGALRM, on_alarm_fail);
	check(refused(1), "a handler whose call fails leaves a native read's errno");
	check(refused(0), "and that of musl's pread");
	return failures ? 1 : 55;
}
