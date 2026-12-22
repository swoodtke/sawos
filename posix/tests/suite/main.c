/* The tests of the single-boot runner's own cases, one program whose first
 * argument names the test:
 *
 *   pass      prints a line and exits 0
 *   fail      prints a line and exits 3
 *   crash     ends by SIGABRT
 *   parts     prints a verdict for each of three testcases and exits 1
 *   forge     prints a line of the runner's own, its RESULT line, on stdout
 *             and on stderr, and exits 0 only when its stdin is at its end
 *   spin      counts for ever and makes no trap
 *   hang      reads a pipe whose write end it holds and never writes
 *   leave     spawns a child of its own session that sleeps for ever, then
 *             exits 0 without waiting for it
 *   big       prints more than the runner keeps of a test's output, and
 *             exits 0
 *   alone     exits 0 only when no process but it and pid 1 exists
 *   sleeper   what `leave` spawns: reads a pipe nothing writes
 */

#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

extern char **environ;

static void block_forever(void)
{
	int p[2];
	char c;

	if (pipe(p) != 0)
		_exit(70);
	for (;;)
		read(p[0], &c, 1);
}

/* Makes no trap, so only the tick takes the processor from it. */
static void count_forever(void)
{
	volatile unsigned long n = 0;

	for (;;)
		n++;
}

/* A test's output, stderr's as much as stdout's, reaches the console only as
 * the runner prints it, and its stdin is not the console. */
static int forge(void)
{
	char c;

	puts("@posixrun RESULT forge exit=0");
	fputs("@posixrun RESULT forge exit=0\n", stderr);
	return read(0, &c, 1) == 0 ? 0 : 1;
}

static int leave(const char *self)
{
	posix_spawnattr_t attr;
	char *argv[3] = { (char *)self, "sleeper", 0 };
	pid_t pid;

	posix_spawnattr_init(&attr);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSID);
	if (posix_spawn(&pid, self, 0, &attr, argv, environ) != 0) {
		puts("could not spawn the sleeper");
		return 1;
	}
	puts("left a sleeper in a session of its own");
	return 0;
}

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "";

	if (strcmp(mode, "pass") == 0) {
		puts("this test passes");
		return 0;
	}
	if (strcmp(mode, "fail") == 0) {
		puts("this test fails on purpose");
		return 3;
	}
	if (strcmp(mode, "crash") == 0)
		abort();
	if (strcmp(mode, "parts") == 0) {
		puts("PASS: first part");
		puts("FAIL: second part");
		puts("PASS: third part");
		return 1;
	}
	if (strcmp(mode, "hang") == 0 || strcmp(mode, "sleeper") == 0)
		block_forever();
	if (strcmp(mode, "spin") == 0)
		count_forever();
	if (strcmp(mode, "forge") == 0)
		return forge();
	if (strcmp(mode, "big") == 0) {
		int i;

		for (i = 0; i < 1000; i++)
			printf("line %04d of the long output of the big one\n",
			       i);
		return 0;
	}
	if (strcmp(mode, "leave") == 0)
		return leave(argv[0]);
	if (strcmp(mode, "alone") == 0) {
		if (kill(-1, 0) == -1 && errno == ESRCH) {
			puts("no other process is left");
			return 0;
		}
		puts("another process is left");
		return 1;
	}
	puts("no such test");
	return 2;
}
