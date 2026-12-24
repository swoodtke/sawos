/* Works beside programs that leave a whole ring of answers uncollected.
 *
 * It starts `/bin/child` (`tests/procd-child`) as `hogstat` and as `hogpipe`,
 * each with a pipe as its fd 1, and waits on that pipe until the program has
 * said that its own connection, to `namespaced` or to `piped`, is full. Then it
 * opens and reads a file, looks one up by its path, spawns a program and waits
 * for it, and sends bytes through a pipe: every one of these is a request to a
 * server the two have filled a connection to. It ends the two and does the
 * same again.
 *
 * Its own fd 1 is a sink its parent serves, which takes a line a `write`. */

#define _GNU_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define MOTD "/etc/motd"
#define LINES 2

static int failures;

static void say(const char *head, const char *what, size_t len)
{
	char line[128];
	size_t n = strlen(head);

	if (len > sizeof line - n - 1)
		len = sizeof line - n - 1;
	memcpy(line, head, n);
	memcpy(line + n, what, len);
	line[n + len] = '\n';
	write(1, line, n + len + 1);
}

static void check(int ok, const char *what)
{
	if (!ok)
		failures++;
	say(ok ? "beside: " : "beside: FAILED ", what, strlen(what));
}

/* Starts `/bin/child MODE [ARG]` with `out` as its fd 1, or with none. */
static pid_t start(const char *mode, const char *arg, int out)
{
	char *argv[] = { "child", (char *)mode, (char *)arg, 0 };
	char *envp[] = { 0 };
	posix_spawn_file_actions_t acts;
	pid_t pid = -1;

	posix_spawn_file_actions_init(&acts);
	if (out < 0)
		posix_spawn_file_actions_addclose(&acts, 1);
	else
		posix_spawn_file_actions_adddup2(&acts, out, 1);
	if (posix_spawn(&pid, "/bin/child", &acts, 0, argv, envp))
		pid = -1;
	posix_spawn_file_actions_destroy(&acts);
	return pid;
}

/* A greedy program, once it has said its LINES lines, which are said on. The
 * pipe it said them through stays open at both ends. */
static pid_t greedy(const char *mode)
{
	int fds[2];
	char text[256];
	size_t n = 0, at = 0;
	int lines = 0;
	pid_t pid;

	if (pipe2(fds, O_CLOEXEC))
		return -1;
	pid = start(mode, 0, fds[1]);
	close(fds[1]);
	while (pid > 0 && lines < LINES) {
		ssize_t got = read(fds[0], text + n, sizeof text - n);
		if (got <= 0)
			break;
		for (n += got; at < n; at++) {
			if (text[at] != '\n')
				continue;
			say("beside: ", text, at);
			memmove(text, text + at + 1, n - at - 1);
			n -= at + 1;
			at = -1;
			lines++;
		}
	}
	return lines == LINES ? pid : -1;
}

static void work(const char *when)
{
	char text[64];
	struct stat st;
	int fds[2], status = 0;
	int fd = open(MOTD, O_RDONLY);
	ssize_t n = read(fd, text, sizeof text);
	pid_t pid;

	say("beside: ", when, strlen(when));
	check(fd >= 0 && n > 0 && !close(fd), "a file is opened and read");
	check(!stat(MOTD, &st) && st.st_size >= n, "and looked up by its path");
	pid = start("exit", "7", -1);
	check(pid > 0 && waitpid(pid, &status, 0) == pid && WIFEXITED(status) &&
	      WEXITSTATUS(status) == 7, "a program is spawned and waited for");
	check(!pipe(fds) && write(fds[1], "through", 7) == 7 &&
	      read(fds[0], text, sizeof text) == 7 && !memcmp(text, "through", 7) &&
	      !close(fds[0]) && !close(fds[1]), "bytes go through a pipe");
}

static int ended(pid_t pid)
{
	int status = 0;

	return !kill(pid, SIGKILL) && waitpid(pid, &status, 0) == pid &&
	       WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL;
}

int main(void)
{
	pid_t stats = greedy("hogstat");
	pid_t pipes = greedy("hogpipe");

	if (stats < 0 || pipes < 0) {
		check(0, "the greedy programs are there");
		return 1;
	}
	work("with both connections full:");
	check(ended(stats) && ended(pipes), "the two are killed");
	work("and with them gone:");
	return failures != 0;
}
