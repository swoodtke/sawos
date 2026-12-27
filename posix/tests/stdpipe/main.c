/* Starts an ordinary Saw program (`/bin/std-pipe`) with a pipe for its fd 0 and
 * another for its fd 1, and feeds the first at the pace the program's lines say.
 *
 * Every line the program prints is said again, after `std: `. The program says
 * `ticking` once it is waiting for its input, and a line is written to its
 * input only after that: the program's read waits for it, which a read of what
 * is there already would not. It says `got LINE` for each line it read, and
 * the next line is written after it; the last line is followed by the end of
 * the input. The program's status is the last line this one says.
 *
 * Run with no argument, it feeds `/bin/std-pipe`, reads the 200000 lines of
 * `/bin/std-flood flood 200000` and runs `std-flood yes` into `std-flood head 3`.
 * Two modes run any program of a pipe's ends and say what came of it, which a
 * program of the system's own commands is run by:
 *
 *   `count PROGRAM ARG...`        the program's output is read to its end and
 *                                 said as its bytes, its lines and its
 *                                 status;
 *   `pipeline P ARG... -- Q ARG...`  P's output is Q's input, and Q's output
 *                                 is said line by line, then each status;
 *   `repeat N P ARG... -- Q ARG...`  the same N times, and how many times P
 *                                 ended by SIGPIPE and Q by itself.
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

#define PROGRAM "/bin/std-pipe"

/* What is fed, one line after each answer. */
static const char *const feed[] = { "one\n", "two\n", "three\n" };
#define FED ((int)(sizeof feed / sizeof feed[0]))

static void say(const char *prefix, const char *text)
{
	char line[256];
	int n = snprintf(line, sizeof line, "%s%s\n", prefix, text);

	write(1, line, n);
}

static int feeding(void)
{
	int in[2], out[2];
	pid_t pid;
	posix_spawn_file_actions_t acts;
	char *argv[] = { "std-pipe", 0 };
	char *envp[] = { 0 };
	char buf[4096];
	size_t have = 0;
	int next = 0;
	int status = -1;

	if (pipe(in) || pipe(out)) {
		say("std: FAILED ", "pipe");
		return 1;
	}
	posix_spawn_file_actions_init(&acts);
	posix_spawn_file_actions_adddup2(&acts, in[0], 0);
	posix_spawn_file_actions_adddup2(&acts, out[1], 1);
	posix_spawn_file_actions_addclose(&acts, in[1]);
	posix_spawn_file_actions_addclose(&acts, out[0]);
	if (posix_spawn(&pid, PROGRAM, &acts, 0, argv, envp)) {
		say("std: FAILED ", "spawn");
		return 1;
	}
	close(in[0]);
	close(out[1]);
	for (;;) {
		char *eol;
		ssize_t n;

		while ((eol = memchr(buf, '\n', have)) != 0) {
			*eol = 0;
			say("std: ", buf);
			if (strcmp(buf, "ticking") == 0 || strncmp(buf, "got ", 4) == 0) {
				if (next < FED) {
					write(in[1], feed[next], strlen(feed[next]));
					next++;
				} else if (next == FED) {
					close(in[1]);
					next++;
				}
			}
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

/* Starts `argv` with `in` as its fd 0 and `out` as its fd 1 (each -1 for none,
 * which is left as it is), closing `others`. */
static pid_t start(char *const argv[], int in, int out, const int *others, int count)
{
	posix_spawn_file_actions_t acts;
	char *envp[] = { 0 };
	pid_t pid = -1;
	int i;

	posix_spawn_file_actions_init(&acts);
	if (in >= 0)
		posix_spawn_file_actions_adddup2(&acts, in, 0);
	if (out >= 0)
		posix_spawn_file_actions_adddup2(&acts, out, 1);
	for (i = 0; i < count; i++)
		posix_spawn_file_actions_addclose(&acts, others[i]);
	if (posix_spawn(&pid, argv[0], &acts, 0, argv, envp))
		return -1;
	return pid;
}

static int wait_status(pid_t pid)
{
	int status = -1;

	if (waitpid(pid, &status, 0) != pid)
		return -1;
	return status;
}

static int counting(char *const argv[])
{
	int out[2];
	pid_t pid;
	char buf[16384];
	long bytes = 0, lines = 0;
	ssize_t n;
	int others[1];

	if (pipe(out)) {
		say("std: FAILED ", "pipe");
		return 1;
	}
	others[0] = out[0];
	pid = start(argv, -1, out[1], others, 1);
	if (pid < 0) {
		say("std: FAILED ", "spawn");
		return 1;
	}
	close(out[1]);
	while ((n = read(out[0], buf, sizeof buf)) > 0) {
		ssize_t i;

		bytes += n;
		for (i = 0; i < n; i++)
			if (buf[i] == '\n')
				lines++;
	}
	snprintf(buf, sizeof buf, "bytes %ld lines %ld", bytes, lines);
	say("std: ", buf);
	snprintf(buf, sizeof buf, "status %d", wait_status(pid));
	say("std: ", buf);
	return 0;
}

static int piping(char *argv[], int count, int *statuses)
{
	int mid[2], out[2], i = 0, split = -1;
	pid_t first, second;
	char buf[4096];
	size_t have = 0;
	ssize_t n;
	int others[3];

	while (i < count && split < 0) {
		if (strcmp(argv[i], "--") == 0)
			split = i;
		i++;
	}
	if (split < 1 || split + 1 >= count) {
		say("std: FAILED ", "the two commands");
		return 1;
	}
	argv[split] = 0;
	if (pipe(mid) || pipe(out)) {
		say("std: FAILED ", "pipe");
		return 1;
	}
	others[0] = mid[0];
	others[1] = out[0];
	others[2] = out[1];
	first = start(argv, -1, mid[1], others, 3);
	others[0] = mid[1];
	others[1] = out[0];
	others[2] = mid[0];
	second = start(argv + split + 1, mid[0], out[1], others, 2);
	if (first < 0 || second < 0) {
		say("std: FAILED ", "spawn");
		return 1;
	}
	close(mid[0]);
	close(mid[1]);
	close(out[1]);
	while ((n = read(out[0], buf + have, sizeof buf - have - 1)) > 0) {
		char *eol;

		have += (size_t)n;
		while ((eol = memchr(buf, '\n', have)) != 0) {
			*eol = 0;
			if (!statuses)
				say("std: ", buf);
			have -= (size_t)(eol + 1 - buf);
			memmove(buf, eol + 1, have);
		}
	}
	close(out[0]);
	if (statuses) {
		statuses[1] = wait_status(second);
		statuses[0] = wait_status(first);
		return 0;
	}
	snprintf(buf, sizeof buf, "second status %d", wait_status(second));
	say("std: ", buf);
	snprintf(buf, sizeof buf, "first status %d", wait_status(first));
	say("std: ", buf);
	return 0;
}

/* `repeat N P ARG... -- Q ARG...`: the pipeline N times, in one boot, and how
 * many times each of its ends ended as it did (the first by SIGPIPE, the second
 * by itself). */
static int repeating(char *argv[], int count)
{
	int times = atoi(argv[0]);
	int ok = 0, i;
	char line[64];

	for (i = 0; i < times; i++) {
		char *copy[16];
		int st[2] = { -1, -1 };
		int k;

		for (k = 0; k < count - 1 && k < 16; k++)
			copy[k] = argv[k + 1];
		if (piping(copy, count - 1, st))
			return 1;
		if (st[0] == 13 && st[1] == 0)
			ok++;
	}
	snprintf(line, sizeof line, "%d of %d ended as they should", ok, times);
	say("std: ", line);
	return 0;
}

/* `full PROGRAM`: a program whose task writes 200000 bytes to its standard
 * output, byte i being i % 251. Nothing is read before it has said `ticking` on
 * its standard error. Then every byte is read and looked at; and once more, but
 * with `shut` the reader closes its end instead, and the program ends by
 * SIGPIPE. */
static int filling(char *program, int shut)
{
	int out[2], err[2], i;
	pid_t pid;
	posix_spawn_file_actions_t acts;
	char *argv[] = { program, 0 };
	char *envp[] = { 0 };
	static unsigned char buf[4096];
	char said[256], line[128];
	size_t have = 0;
	long total = 0, wrong = 0;
	ssize_t n;

	if (pipe(out) || pipe(err)) {
		say("std: FAILED ", "pipe");
		return 1;
	}
	posix_spawn_file_actions_init(&acts);
	posix_spawn_file_actions_adddup2(&acts, out[1], 1);
	posix_spawn_file_actions_adddup2(&acts, err[1], 2);
	posix_spawn_file_actions_addclose(&acts, out[0]);
	posix_spawn_file_actions_addclose(&acts, err[0]);
	if (posix_spawn(&pid, program, &acts, 0, argv, envp)) {
		say("std: FAILED ", "spawn");
		return 1;
	}
	close(out[1]);
	close(err[1]);
	while (have < 8 && (n = read(err[0], said + have, 8 - have)) > 0)
		have += (size_t)n;
	said[have] = 0;
	if (strcmp(said, "ticking\n")) {
		say("std: FAILED ", said);
		return 1;
	}
	if (shut) {
		close(out[0]);
	} else {
		while ((n = read(out[0], buf, sizeof buf)) > 0) {
			for (i = 0; i < n; i++)
				wrong += buf[i] != (total + i) % 251;
			total += n;
		}
		close(out[0]);
	}
	have = 0;
	while (have < sizeof said - 1 && (n = read(err[0], said + have, sizeof said - 1 - have)) > 0)
		have += (size_t)n;
	close(err[0]);
	said[have] = 0;
	if (have && said[have - 1] == '\n')
		said[have - 1] = 0;
	snprintf(line, sizeof line, "%s: %ld bytes, %ld wrong, said \"%s\", status %d",
		 shut ? "shut" : "full", total, wrong, said, wait_status(pid));
	say("std: ", line);
	return 0;
}

int main(int argc, char **argv)
{
	if (argc == 3 && strcmp(argv[1], "full") == 0)
		return filling(argv[2], 0) || filling(argv[2], 1);
	if (argc >= 3 && strcmp(argv[1], "count") == 0)
		return counting(argv + 2);
	if (argc >= 5 && strcmp(argv[1], "pipeline") == 0)
		return piping(argv + 2, argc - 2, 0);
	if (argc >= 6 && strcmp(argv[1], "repeat") == 0)
		return repeating(argv + 2, argc - 2);
	if (feeding())
		return 1;
	char *flood[] = { "/bin/std-flood", "flood", "200000", 0 };
	if (counting(flood))
		return 1;
	char *ends[] = { "/bin/std-flood", "yes", "--", "/bin/std-flood", "head", "3", 0 };
	return piping(ends, 6, 0);
}
