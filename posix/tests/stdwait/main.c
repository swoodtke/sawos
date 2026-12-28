/* Starts an ordinary Saw program (`/bin/std-fileseams wait`) with its fd 1 a pipe
 * that this reads and says again, after `std: `, and with pipes in the states a
 * thread's wait for a descriptor is asked of:
 *
 *   fd 3  a read end, and the pipe has a byte in it;
 *   fd 4  a read end, and the pipe is empty and has a writer;
 *   fd 5  a write end, and the pipe has room;
 *   fd 6  a write end, and the pipe is full;
 *   fd 7  a read end, and its writer is gone;
 *   fd 8  a write end, and its reader is gone;
 *   fd 9  a read end, empty, which this writes a byte to once the program says
 *         `woken`.
 *
 * Nothing here asks how long anything took. */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#define PROGRAM "/bin/std-fileseams"
#define HIGH 40

static void say(const char *prefix, const char *text)
{
	char line[512];
	int n = snprintf(line, sizeof line, "%s%s\n", prefix, text);

	write(1, line, n);
}

/* Fill a pipe's write end until it takes no more. */
static void fill(int fd)
{
	char block[4096];
	int flags = fcntl(fd, F_GETFL);

	memset(block, 'f', sizeof block);
	fcntl(fd, F_SETFL, flags | O_NONBLOCK);
	while (write(fd, block, sizeof block) > 0)
		;
	fcntl(fd, F_SETFL, flags);
}

int main(void)
{
	int a[2], b[2], c[2], d[2], e[2], f[2], g[2], out[2];
	int src[7], dst[7] = { 3, 4, 5, 6, 7, 8, 9 };
	int keep[16], kept = 0;
	posix_spawn_file_actions_t acts;
	char *argv[] = { "std-fileseams", "wait", 0 };
	char *envp[] = { 0 };
	char buf[4096];
	size_t have = 0;
	pid_t pid;
	int status = -1, i;
	ssize_t n;

	if (pipe(a) || pipe(b) || pipe(c) || pipe(d) || pipe(e) || pipe(f) || pipe(g) || pipe(out)) {
		say("std: FAILED ", "pipe");
		return 1;
	}
	write(a[1], "x", 1);
	fill(d[1]);
	close(e[1]);
	close(f[0]);
	/* The ends the program is given, moved out of the way of its own numbers. */
	src[0] = fcntl(a[0], F_DUPFD, HIGH);
	src[1] = fcntl(b[0], F_DUPFD, HIGH);
	src[2] = fcntl(c[1], F_DUPFD, HIGH);
	src[3] = fcntl(d[1], F_DUPFD, HIGH);
	src[4] = fcntl(e[0], F_DUPFD, HIGH);
	src[5] = fcntl(f[1], F_DUPFD, HIGH);
	src[6] = fcntl(g[0], F_DUPFD, HIGH);
	posix_spawn_file_actions_init(&acts);
	/* The program's own copies of the ends this holds are closed first, so that a
	 * number of its own is not one of them; then each end is put at its number. */
	keep[kept++] = a[0]; keep[kept++] = a[1]; keep[kept++] = b[0]; keep[kept++] = b[1];
	keep[kept++] = c[0]; keep[kept++] = c[1]; keep[kept++] = d[0]; keep[kept++] = d[1];
	keep[kept++] = e[0]; keep[kept++] = f[1]; keep[kept++] = g[0]; keep[kept++] = g[1];
	keep[kept++] = out[0];
	for (i = 0; i < kept; i++)
		posix_spawn_file_actions_addclose(&acts, keep[i]);
	for (i = 0; i < 7; i++)
		posix_spawn_file_actions_adddup2(&acts, src[i], dst[i]);
	posix_spawn_file_actions_adddup2(&acts, out[1], 1);
	for (i = 0; i < 7; i++)
		posix_spawn_file_actions_addclose(&acts, src[i]);
	posix_spawn_file_actions_addclose(&acts, out[1]);
	if (posix_spawn(&pid, PROGRAM, &acts, 0, argv, envp)) {
		say("std: FAILED ", "spawn");
		return 1;
	}
	for (i = 0; i < 7; i++)
		close(src[i]);
	close(out[1]);
	for (;;) {
		char *eol;

		while ((eol = memchr(buf, '\n', have)) != 0) {
			*eol = 0;
			say("std: ", buf);
			if (strcmp(buf, "woken") == 0)
				write(g[1], "y", 1);
			have -= (size_t)(eol + 1 - buf);
			memmove(buf, eol + 1, have);
		}
		n = read(out[0], buf + have, sizeof buf - have);
		if (n <= 0)
			break;
		have += (size_t)n;
	}
	if (waitpid(pid, &status, 0) != pid) {
		say("std: FAILED ", "wait");
		return 1;
	}
	snprintf(buf, sizeof buf, "status %d", status);
	say("std: ", buf);
	return 0;
}
