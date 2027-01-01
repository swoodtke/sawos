/* The seam suite: tests of the C library where it meets the backend, and in
 * library.c of what it works out by itself.
 *
 * The first argument names the test, which the runner takes from
 * `/etc/posixrun.list`, or, for a child a test spawns, one of the `child-`
 * modes. A test that holds prints nothing and exits 0. A check that does not
 * hold prints its place, its condition and the values, and the test exits 1.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include "seam.h"

const char *self = "/bin/seam";

static int failure_count;

/* The line is one `write`, and errno is left as it was: a message is made
 * from the values the check saw. */
void failed(const char *where, int line, const char *cond, const char *fmt, ...)
{
	char text[400];
	int saved = errno;
	int n;
	va_list ap;

	failure_count++;
	n = snprintf(text, sizeof text, "%s:%d: %s: ", where, line, cond);
	if (n > 0 && n < (int)sizeof text - 2) {
		int m;

		errno = saved;
		va_start(ap, fmt);
		m = vsnprintf(text + n, sizeof text - 1 - (size_t)n, fmt, ap);
		va_end(ap);
		if (m > 0)
			n += m;
	}
	if (n > (int)sizeof text - 2)
		n = (int)sizeof text - 2;
	text[n++] = '\n';
	write(1, text, (size_t)n);
	errno = saved;
}

int failures(void)
{
	return failure_count;
}

void fill(char *p, size_t n, unsigned seed)
{
	size_t i;

	for (i = 0; i < n; i++)
		p[i] = (char)((i * 7 + i / 251 + seed) % 251);
}

long differs(const char *p, size_t n, unsigned seed)
{
	size_t i;

	for (i = 0; i < n; i++)
		if (p[i] != (char)((i * 7 + i / 251 + seed) % 251))
			return (long)i;
	return -1;
}

pid_t start(const char *mode, const char *a, const char *b,
            const posix_spawn_file_actions_t *fa, const posix_spawnattr_t *attr)
{
	char *argv[5] = { (char *)self, (char *)mode, (char *)a, (char *)b, 0 };
	pid_t pid = 0;
	int err = posix_spawn(&pid, self, fa, attr, argv, environ);

	NEED(err == 0, "spawn of %s: %s", mode, strerror(err));
	NEED(pid > 0, "spawn of %s answered the pid %d", mode, (int)pid);
	return pid;
}

int finish(pid_t pid)
{
	int st = 0;
	pid_t r;

	do
		r = waitpid(pid, &st, 0);
	while (r < 0 && errno == EINTR);
	NEED(r == pid, "waitpid(%d) is %d: %s", (int)pid, (int)r, strerror(errno));
	return st;
}

int run(const char *mode, const char *a, const char *b)
{
	return finish(start(mode, a, b, 0, 0));
}

const char *status_text(int st)
{
	static char text[40];

	if (WIFEXITED(st))
		snprintf(text, sizeof text, "exit %d", WEXITSTATUS(st));
	else if (WIFSIGNALED(st))
		snprintf(text, sizeof text, "signal %d", WTERMSIG(st));
	else
		snprintf(text, sizeof text, "status %x", (unsigned)st);
	return text;
}

int exited(int st, int code)
{
	return WIFEXITED(st) && WEXITSTATUS(st) == code;
}

int killed(int st, int sig)
{
	return WIFSIGNALED(st) && WTERMSIG(st) == sig;
}

void make_pipe(int p[2])
{
	NEED(pipe2(p, O_CLOEXEC) == 0, "%s", strerror(errno));
}

void take_byte(int fd, char want)
{
	char c = 0;
	ssize_t n;

	do
		n = read(fd, &c, 1);
	while (n < 0 && errno == EINTR);
	NEED(n == 1 && c == want, "read %d, %d where %d is due", (int)n, c, want);
}

void give_byte(int fd, char c)
{
	ssize_t n;

	do
		n = write(fd, &c, 1);
	while (n < 0 && errno == EINTR);
	NEED(n == 1, "write of a byte is %d: %s", (int)n, strerror(errno));
}

static const struct {
	const char *name;
	void (*run)(void);
} tests[] = {
	{ "stdio_sizes", stdio_sizes },
	{ "stdio_lines", stdio_lines },
	{ "stdio_pipe", stdio_pipe },
	{ "stdio_seek", stdio_seek },
	{ "stdio_flush", stdio_flush },
	{ "stdio_errors", stdio_errors },
	{ "stdio_unlinked", stdio_unlinked },
	{ "stdio_memory", stdio_memory },
	{ "stdio_format", stdio_format },
	{ "dirent_large", dirent_large },
	{ "dirent_rewind", dirent_rewind },
	{ "dirent_remove", dirent_remove },
	{ "dirent_seek", dirent_seek },
	{ "dirent_serial", dirent_serial },
	{ "dirent_kinds", dirent_kinds },
	{ "dirent_scan", dirent_scan },
	{ "names_files", names_files },
	{ "names_cwd", names_cwd },
	{ "names_args", names_args },
	{ "names_deep", names_deep },
	{ "names_held", names_held },
	{ "links_made", links_made },
	{ "links_walk", links_walk },
	{ "links_names", links_names },
	{ "links_spawn", links_spawn },
	{ "links_tree", links_tree },
	{ "malloc_grow", malloc_grow },
	{ "malloc_zero", malloc_zero },
	{ "malloc_exhaust", malloc_exhaust },
	{ "startup_args", startup_args },
	{ "startup_random", startup_random },
	{ "startup_constructors", startup_constructors },
	{ "startup_tls", startup_tls },
	{ "startup_exit", startup_exit },
	{ "startup_umask", startup_umask },
	{ "spawn_group", spawn_group },
	{ "spawn_session", spawn_session },
	{ "spawn_signals", spawn_signals },
	{ "spawn_attributes", spawn_attributes },
	{ "spawn_descriptors", spawn_descriptors },
	{ "session_ids", session_ids },
	{ "session_leave", session_leave },
	{ "session_place", session_place },
	{ "session_exec", session_exec },
	{ "session_group_held", session_group_held },
	{ "session_program", session_program },
	{ "session_parent", session_parent },
	{ "signal_info", signal_info },
	{ "signal_restart", signal_restart },
	{ "signal_nesting", signal_nesting },
	{ "signal_jump", signal_jump },
	{ "signal_jump_read", signal_jump_read },
	{ "signal_starved", signal_starved },
	{ "time_zone", time_zone },
	{ "time_version", time_version },
	{ "time_format", time_format },
	{ "time_clocks", time_clocks },
	{ "time_files", time_files },
	{ "time_single", time_single },
	{ "passwd_lookup", passwd_lookup },
	{ "passwd_missing", passwd_missing },
	{ "library_regex", library_regex },
	{ "library_fnmatch", library_fnmatch },
	{ "library_numbers", library_numbers },
	{ "library_text", library_text },
	{ "library_catgets", library_catgets },
	{ "errno_failures", errno_failures },
	{ "errno_kept", errno_kept },
	{ "errno_handler", errno_handler },
	{ "script_spawn", script_spawn },
	{ "script_exec", script_exec },
	{ "child-pipe-writer", child_pipe_writer },
	{ "child-exit-flush", child_exit_flush },
	{ "child-hold", child_hold },
	{ "child-random", child_random },
	{ "child-exit-order", child_exit_order },
	{ "child-exit-quick", child_exit_quick },
	{ "child-waits", child_waits },
	{ "child-umask", child_umask },
	{ "child-masked", child_masked },
	{ "child-signals-parent", child_signals_parent },
	{ "child-restart-writer", child_restart_writer },
	{ "child-starved", child_starved },
	{ "child-session", child_session },
	{ "child-placed", child_placed },
	{ "child-exec", child_exec },
	{ "child-leaver", child_leaver },
	{ "child-session-exec", child_session_exec },
	{ "child-session-seen", child_session_seen },
	{ "child-orphan-parent", child_orphan_parent },
};

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "";
	size_t i;

	/* A script's interpreter is given its line's argument as the mode, or the
	 * script's path when the line has none. */
	if (strcmp(mode, "child-argv0") == 0)
		return argc > 2 && strcmp(argv[0], argv[2]) == 0 ? 0 : 1;
	if (strcmp(mode, "child-script-exec") == 0) {
		child_script_exec(argc, argv);
		return 0;
	}
	if (strncmp(mode, "child-script", 12) == 0 || mode[0] == '/') {
		child_script(argc, argv);
		return 0;
	}
	if (strcmp(mode, "child-args") == 0) {
		child_args(argc, argv);
		return failure_count ? 1 : 0;
	}
	if (strcmp(mode, "child-dispositions") == 0) {
		child_dispositions(argc, argv);
		return failure_count ? 1 : 0;
	}
	if (strcmp(mode, "child-descriptors") == 0) {
		child_descriptors(argc, argv);
		return failure_count ? 1 : 0;
	}
	if (strcmp(mode, "child-orphan") == 0) {
		child_orphan(argc, argv);
		return failure_count ? 1 : 0;
	}
	if (strcmp(mode, "child-names") == 0) {
		child_names(argc, argv);
		return failure_count ? 1 : 0;
	}
	for (i = 0; i < sizeof tests / sizeof tests[0]; i++) {
		if (strcmp(tests[i].name, mode) == 0) {
			tests[i].run();
			return failure_count ? 1 : 0;
		}
	}
	printf("no test is named '%s'\n", mode);
	return 2;
}
