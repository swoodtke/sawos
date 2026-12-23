/* The backend's processes through musl, as a program `procd` spawns from the
 * image's archive: its fd 1 is a sink its parent serves, which takes a line of
 * up to about 100 bytes a `write`, so each line is one `write`.
 *
 * The first argument names what it does; the cases of `tests/images` run it
 * with one each, and the children it spawns are this program with a `child-`
 * mode:
 *
 *   wait         spawn, wait, kill and the ids: a child's status word, no
 *                child, a grandchild spawned through the child's namespace, a
 *                child killed, a search along PATH, argv and envp
 *   nospawn      a child spawned with POSIX_SPAWN_NOSPAWN_NP may not spawn or
 *                exec, and a refused spawn opens and creates nothing
 *   actions      every file action, the plan's directory and the descriptors a
 *                child inherits, with the attributes accepted
 *   fail         each answer a spawn has but success, a spawn that fails
 *                leaving the parent as it was, and the bound on argv and envp
 *   flags        an inherited descriptor answers F_GETFL with what the parent
 *                opened
 *   bad-spawn-*  a spawn whose pointer is not the process's, which ends it
 *   sig-*        the backend's signals, in signals.c
 *   jump-*       handlers that jump out of a call, in jumps.c
 *
 * Each line is "procs: WHAT", or "procs: FAILED WHAT" when the check did not
 * hold, and the program exits 55 only when every one held.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include <sos_spawn.h>

extern char **environ;

/* The signal modes, in signals.c. */
int jumps_main(const char *mode);
int signals_main(const char *mode, int argc, char **argv);

static int failures;

static void say(const char *s)
{
	write(1, s, strlen(s));
}

static void check(int ok, const char *what)
{
	char line[100];
	size_t n = 0;
	const char *head = ok ? "procs: " : "procs: FAILED ";

	if (!ok)
		failures++;
	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

/* A child's line: "child: WHAT", and the child's own failures count. */
static void child_check(int ok, const char *what)
{
	char line[100];
	size_t n = 0;
	const char *head = ok ? "child: " : "child: FAILED ";

	if (!ok)
		failures++;
	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

static char *self = "/bin/procs";

/* Spawn this program with `mode` and the arguments after it, in `envp`, with
 * the actions and attributes given, and answer the status it ended with, or -1
 * with `*err` the spawn's error. */
static int run(const char *mode, const char *a, const char *b, const posix_spawn_file_actions_t *fa,
	       const posix_spawnattr_t *attr, char *const envp[], int *err)
{
	char *argv[5] = { self, (char *)mode, (char *)a, (char *)b, 0 };
	pid_t pid;
	int st;
	int r;

	r = posix_spawn(&pid, self, fa, attr, argv, envp);
	if (err)
		*err = r;
	if (r != 0)
		return -1;
	if (waitpid(pid, &st, 0) != pid)
		return -2;
	return st;
}

static int exited(int st, int code)
{
	return st >= 0 && WIFEXITED(st) && WEXITSTATUS(st) == code;
}

static void wait_and_spawn(void)
{
	posix_spawn_file_actions_t fa;
	pid_t pid;
	int st;
	int p[2];
	int err = 0;
	char me[16];
	char *argv[4];

	check(exited(run("child-exit", "7", 0, 0, 0, environ, &err), 7) && err == 0,
	      "a spawned child's exit code is its status word");
	check(waitpid(-1, &st, 0) == -1 && errno == ECHILD, "with no child left, wait is ECHILD");
	check(exited(run("child-spawn", 0, 0, 0, 0, environ, &err), 10),
	      "a grandchild spawned through the child's namespace opens a file");
	snprintf(me, sizeof me, "%d", (int)getpid());
	check(exited(run("child-ppid", me, 0, 0, 0, environ, &err), 0), "the child's parent is this process");

	check(pipe(p) == 0, "a pipe for a child that blocks");
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[0], 0);
	argv[0] = self;
	argv[1] = "child-block";
	argv[2] = 0;
	check(posix_spawn(&pid, self, &fa, 0, argv, environ) == 0 && pid > 0, "spawn a child that blocks on its input");
	check(waitpid(pid, &st, WNOHANG) == 0, "WNOHANG finds the running child not ended");
	check(kill(pid, SIGKILL) == 0, "kill it");
	check(waitpid(pid, &st, 0) == pid && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL,
	      "it ended by SIGKILL");
	check(kill(30000, SIGTERM) == -1 && errno == ESRCH, "a signal to no process is ESRCH");
	check(kill(getpid(), 0) == 0, "signal 0 to this process finds it");
	posix_spawn_file_actions_destroy(&fa);
	close(p[0]);
	close(p[1]);

	setenv("PATH", "/nonexistent:/etc:/bin", 1);
	argv[0] = "procs";
	argv[1] = "child-exit";
	argv[2] = "9";
	argv[3] = 0;
	check(posix_spawnp(&pid, "procs", 0, 0, argv, environ) == 0 && waitpid(pid, &st, 0) == pid &&
		  exited(st, 9),
	      "posix_spawnp goes on past a missing entry and finds the name");

	{
		char *env[2] = { "SPAWN_TEST=yes", 0 };

		check(exited(run("child-env", "two words", 0, 0, 0, env, &err), 21),
		      "argv and envp reach the child");
	}
	check(waitpid(-1, &st, 0) == -1 && errno == ECHILD, "every child was reaped");
}

static void nospawn(void)
{
	posix_spawnattr_t attr;
	int err = 0;
	int st;

	posix_spawnattr_init(&attr);
	check(posix_spawnattr_setflags(&attr, POSIX_SPAWN_NOSPAWN_NP) == 0,
	      "setflags admits POSIX_SPAWN_NOSPAWN_NP");
	check(posix_spawnattr_setflags(&attr, 0x4000) == EINVAL, "and still refuses a flag nothing defines");
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_NOSPAWN_NP);
	st = run("child-nospawn", 0, 0, 0, &attr, environ, &err);
	check(exited(st, 33), "a child without the right to spawn is refused every way it tries");
	check(exited(run("child-exit", "5", 0, 0, 0, environ, &err), 5),
	      "and this process, which has the right, still spawns");
	posix_spawnattr_destroy(&attr);
}

/* The child of `nospawn`: it may not spawn, and a refused spawn touches
 * nothing. */
static void child_nospawn(void)
{
	posix_spawn_file_actions_t fa;
	char *argv[3] = { self, "child-exit", 0 };
	pid_t pid;

	child_check(posix_spawn(&pid, self, 0, 0, argv, environ) == EPERM, "a spawn is EPERM");
	child_check(posix_spawnp(&pid, "procs", 0, 0, argv, environ) == EPERM, "a spawn along PATH is EPERM");
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 20, "/tmp/nospawn-made", O_CREAT | O_WRONLY | O_TRUNC, 0644);
	child_check(posix_spawn(&pid, self, &fa, 0, argv, environ) == EPERM, "a spawn with an addopen is EPERM");
	child_check(access("/tmp/nospawn-made", F_OK) == -1 && errno == ENOENT,
		    "and the addopen created nothing");
	posix_spawn_file_actions_destroy(&fa);
	child_check(execv(self, argv) == -1 && errno == EPERM, "an exec is EPERM");
	exit(failures ? 1 : 33);
}

/* The child of `wait`: it spawns a grandchild and answers its status plus 1. */
static void child_spawn(void)
{
	char *argv[3] = { self, "grandchild", 0 };
	pid_t pid;
	int st;

	if (posix_spawn(&pid, self, 0, 0, argv, environ) != 0 || waitpid(pid, &st, 0) != pid)
		exit(1);
	exit(WIFEXITED(st) ? WEXITSTATUS(st) + 1 : 2);
}

/* The grandchild: its namespace is a sibling of its parent's, a sibling of
 * the first program's. It opens a file and reads it. */
static void grandchild(void)
{
	char buf[32];
	int fd = open("/etc/motd", O_RDONLY);

	if (fd < 0 || read(fd, buf, sizeof buf) != 15 || memcmp(buf, "hello, archive\n", 15) != 0)
		exit(1);
	say("procs: the grandchild read /etc/motd\n");
	exit(9);
}

static void actions_and_inheritance(void)
{
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t attr;
	char arg[40];
	int err = 0;
	int st;
	int motd = open("/etc/motd", O_RDONLY);
	int dir = open("/etc", O_RDONLY | O_DIRECTORY);

	check(motd >= 0 && dir >= 0, "an archive file and a directory to inherit");

	/* A descriptor with no flag is inherited, and one with FD_CLOEXEC is not. */
	snprintf(arg, sizeof arg, "open:%d", motd);
	st = run("child-probe", arg, 0, 0, 0, environ, &err);
	check(exited(st, 0), "an open descriptor is inherited and reads its file");
	fcntl(motd, F_SETFD, FD_CLOEXEC);
	snprintf(arg, sizeof arg, "closed:%d", motd);
	check(exited(run("child-probe", arg, 0, 0, 0, environ, &err), 0), "a close-on-exec descriptor is not");
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, motd, motd);
	snprintf(arg, sizeof arg, "open:%d", motd);
	check(exited(run("child-probe", arg, 0, &fa, 0, environ, &err), 0),
	      "dup2 onto itself clears the flag and the child has it");
	posix_spawn_file_actions_destroy(&fa);
	check(fcntl(motd, F_GETFD) == FD_CLOEXEC, "this process's own flag is as it was");
	fcntl(motd, F_SETFD, 0);

	/* addclose, and the close of an fd that is not open. */
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addclose(&fa, motd);
	posix_spawn_file_actions_addclose(&fa, 90);
	snprintf(arg, sizeof arg, "closed:%d", motd);
	check(exited(run("child-probe", arg, 0, &fa, 0, environ, &err), 0) && err == 0,
	      "addclose closes the fd, and a close of one not open is ignored");
	posix_spawn_file_actions_destroy(&fa);
	check(read(motd, arg, 1) == 1, "and this process still reads its own");
	lseek(motd, 0, SEEK_SET);

	/* adddup2 onto a free number: the child reads the file there, and the
	 * description is the same one as the parent's. */
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, motd, 30);
	check(exited(run("child-probe", "read:30:hello, archive\n", 0, &fa, 0, environ, &err), 0),
	      "adddup2 makes a number the child reads the file at");
	check(lseek(motd, 0, SEEK_CUR) == 15, "and the child's read moved the shared offset");
	posix_spawn_file_actions_destroy(&fa);
	lseek(motd, 0, SEEK_SET);

	/* addopen in this process, relative to nothing, then to a plan directory. */
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 31, "/etc/motd", O_RDONLY, 0);
	check(exited(run("child-probe", "read:31:hello, archive\n", 0, &fa, 0, environ, &err), 0),
	      "addopen opens the file at the number");
	posix_spawn_file_actions_destroy(&fa);
	check(fcntl(31, F_GETFD) == -1 && errno == EBADF, "and this process has none there");

	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 32, "/tmp/made-by-spawn", O_CREAT | O_WRONLY | O_TRUNC, 0644);
	check(run("child-exit", "3", 0, &fa, 0, environ, &err) >= 0 && err == 0, "addopen creates a file");
	posix_spawn_file_actions_destroy(&fa);
	check(access("/tmp/made-by-spawn", F_OK) == 0, "which is there");
	unlink("/tmp/made-by-spawn");

	/* The plan's directory: addchdir_np, a relative addopen after it, and
	 * addfchdir_np; this process's own is not moved. */
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addchdir_np(&fa, "/etc");
	check(exited(run("child-probe", "cwd:/etc", 0, &fa, 0, environ, &err), 0),
	      "addchdir_np makes the child's directory");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addchdir_np(&fa, "/etc");
	posix_spawn_file_actions_addopen(&fa, 33, "motd", O_RDONLY, 0);
	check(exited(run("child-probe", "read:33:hello, archive\n", 0, &fa, 0, environ, &err), 0),
	      "an addopen after it is relative to the plan's directory");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addfchdir_np(&fa, dir);
	check(exited(run("child-probe", "cwd:/etc", 0, &fa, 0, environ, &err), 0),
	      "addfchdir_np makes the directory a descriptor holds the child's");
	posix_spawn_file_actions_destroy(&fa);
	{
		char here[64];

		check(getcwd(here, sizeof here) != 0 && strcmp(here, "/") == 0, "this process's directory is where it was");
	}
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addchdir_np(&fa, "/etc/motd");
	run("child-exit", "0", 0, &fa, 0, environ, &err);
	check(err == ENOTDIR, "a chdir to a file is ENOTDIR");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addchdir_np(&fa, "/nonesuch");
	run("child-exit", "0", 0, &fa, 0, environ, &err);
	check(err == ENOENT, "a chdir to a missing directory is ENOENT");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addfchdir_np(&fa, motd);
	run("child-exit", "0", 0, &fa, 0, environ, &err);
	check(err == ENOTDIR, "an fchdir to a file is ENOTDIR");
	posix_spawn_file_actions_destroy(&fa);

	/* The search is against the plan's directory: the entry "." from /bin. */
	{
		char *argv[4] = { "procs", "child-exit", "4", 0 };
		pid_t pid;

		setenv("PATH", ".", 1);
		posix_spawn_file_actions_init(&fa);
		posix_spawn_file_actions_addchdir_np(&fa, "/bin");
		check(posix_spawnp(&pid, "procs", &fa, 0, argv, environ) == 0 && waitpid(pid, &st, 0) == pid &&
			  exited(st, 4),
		      "a relative PATH entry is taken from the plan's directory");
		posix_spawn_file_actions_destroy(&fa);
		check(posix_spawnp(&pid, "procs", 0, 0, argv, environ) == ENOENT,
		      "and from this process's, where it is not there");
	}

	/* This process's own directory is as it was after a plan has changed
	 * the one it made, though the process had changed it itself. */
	chdir("/tmp");
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addchdir_np(&fa, "/bin");
	check(exited(run("child-probe", "cwd:/bin", 0, &fa, 0, environ, &err), 0),
	      "a plan's directory is not this process's own");
	posix_spawn_file_actions_destroy(&fa);
	{
		char here[64];

		check(getcwd(here, sizeof here) != 0 && strcmp(here, "/tmp") == 0,
		      "which is the one it had changed to");
	}
	chdir("/");

	/* The actions run in order: a close after a dup2 of the same number. */
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, motd, 34);
	posix_spawn_file_actions_addclose(&fa, 34);
	check(exited(run("child-probe", "closed:34", 0, &fa, 0, environ, &err), 0), "the actions run in the order they were added");
	posix_spawn_file_actions_destroy(&fa);

	/* The attributes are accepted. */
	posix_spawnattr_init(&attr);
	{
		sigset_t none;

		sigemptyset(&none);
		posix_spawnattr_setsigmask(&attr, &none);
		posix_spawnattr_setsigdefault(&attr, &none);
		posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF |
						POSIX_SPAWN_RESETIDS | POSIX_SPAWN_SETSCHEDPARAM);
	}
	check(exited(run("child-exit", "2", 0, 0, &attr, environ, &err), 2) && err == 0,
	      "the signal attributes and the ones that hold trivially are accepted");
	posix_spawnattr_destroy(&attr);
	close(motd);
	close(dir);
}

/* Every check of one run of `child-probe` is its first argument: what it
 * checks, then a colon and its arguments. */
static void child_probe(int argc, char **argv)
{
	char buf[64];

	for (int i = 2; i < argc; i++) {
		const char *spec = argv[i];

		if (strncmp(spec, "open:", 5) == 0) {
			int fd = atoi(spec + 5);

			child_check(fcntl(fd, F_GETFD) == 0, "the descriptor is open");
		} else if (strncmp(spec, "closed:", 7) == 0) {
			int fd = atoi(spec + 7);

			child_check(fcntl(fd, F_GETFD) == -1 && errno == EBADF, "the descriptor is closed");
		} else if (strncmp(spec, "cwd:", 4) == 0) {
			child_check(getcwd(buf, sizeof buf) != 0 && strcmp(buf, spec + 4) == 0, "the directory is the plan's");
		} else if (strncmp(spec, "read:", 5) == 0) {
			int fd = atoi(spec + 5);
			const char *want = strchr(spec + 5, ':') + 1;
			size_t n = strlen(want);

			child_check(read(fd, buf, sizeof buf) == (ssize_t)n && memcmp(buf, want, n) == 0,
				    "the descriptor reads the file");
		}
	}
	exit(failures ? 1 : 0);
}

static char big[140000];

/* The arguments of the spawn of many: the program, its mode, the count and
 * MANY_ARGS strings. */
#define MANY_ARGS 12000
static char *many[MANY_ARGS + 4];

static void fails(void)
{
	posix_spawn_file_actions_t fa;
	pid_t pid;
	int err = 0;
	int st;
	int fd;
	int base;
	char *argv[4];

	argv[0] = self;
	argv[1] = "child-exit";
	argv[2] = "0";
	argv[3] = 0;
	check(posix_spawn(&pid, "/bin/nonesuch", 0, 0, argv, environ) == ENOENT, "a missing program is ENOENT");
	check(posix_spawn(&pid, "/etc/motd/x", 0, 0, argv, environ) == ENOTDIR, "a path through a file is ENOTDIR");
	check(posix_spawn(&pid, "/etc/motd", 0, 0, argv, environ) == EACCES, "a file with no execute bit is EACCES");
	err = posix_spawn(&pid, "/etc", 0, 0, argv, environ);
	check(err == EACCES || err == EISDIR, "a directory is not an executable");

	setenv("PATH", "/nonexistent:/etc:/bin", 1);
	{
		char *av[2] = { "motd", 0 };

		check(posix_spawnp(&pid, "motd", 0, 0, av, environ) == EACCES,
		      "a search that meets a file it may not execute answers EACCES");
	}
	setenv("PATH", "/etc/motd:/bin", 1);
	{
		char *av[4] = { "procs", "child-exit", "0", 0 };

		check(posix_spawnp(&pid, "procs", 0, 0, av, environ) == 0 && waitpid(pid, &st, 0) == pid,
		      "a search goes on past an entry that is a file, ENOTDIR");
	}
	setenv("PATH", "/nonexistent:/etc", 1);
	{
		char *av[2] = { "nonesuch", 0 };

		check(posix_spawnp(&pid, "nonesuch", 0, 0, av, environ) == ENOENT, "a search that finds nothing is ENOENT");
	}

	/* A file that is not an image: made in tmpfs, executable. */
	fd = open("/tmp/notimage", O_CREAT | O_WRONLY | O_TRUNC, 0755);
	write(fd, "not an image at all", 19);
	close(fd);
	check(posix_spawn(&pid, "/tmp/notimage", 0, 0, argv, environ) == ENOEXEC, "a file that is not an image is ENOEXEC");
	fd = open("/tmp/empty", O_CREAT | O_WRONLY | O_TRUNC, 0755);
	close(fd);
	check(posix_spawn(&pid, "/tmp/empty", 0, 0, argv, environ) == ENOEXEC, "an empty executable is ENOEXEC");
	fd = open("/tmp/plain", O_CREAT | O_WRONLY | O_TRUNC, 0644);
	close(fd);
	check(posix_spawn(&pid, "/tmp/plain", 0, 0, argv, environ) == EACCES, "a tmpfs file with no execute bit is EACCES");
	unlink("/tmp/notimage");
	unlink("/tmp/empty");
	unlink("/tmp/plain");

	/* An action that fails ends the spawn with its errno, and leaves this
	 * process's descriptors as they were. */
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, 99, 5);
	check(posix_spawn(&pid, self, &fa, 0, argv, environ) == EBADF, "dup2 from a descriptor not open is EBADF");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	check(posix_spawn_file_actions_addopen(&fa, -1, "/etc/motd", O_RDONLY, 0) == EBADF,
	      "an addopen of a negative number is refused when it is added");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 200, "/etc/motd", O_RDONLY, 0);
	check(posix_spawn(&pid, self, &fa, 0, argv, environ) == EBADF, "an addopen at a number past the table is EBADF");
	posix_spawn_file_actions_destroy(&fa);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 40, "/etc/nonesuch", O_RDONLY, 0);
	check(posix_spawn(&pid, self, &fa, 0, argv, environ) == ENOENT, "an addopen of a missing file is ENOENT");
	posix_spawn_file_actions_destroy(&fa);

	/* Nothing leaks: more failed spawns than the table has connections, each
	 * having opened a description in this process first. */
	base = open("/etc/motd", O_RDONLY);
	close(base);
	for (int i = 0; i < 300; i++) {
		posix_spawn_file_actions_init(&fa);
		posix_spawn_file_actions_addopen(&fa, 41, "/etc/motd", O_RDONLY, 0);
		posix_spawn_file_actions_addopen(&fa, 42, "/etc/nonesuch", O_RDONLY, 0);
		err = posix_spawn(&pid, self, &fa, 0, argv, environ);
		posix_spawn_file_actions_destroy(&fa);
		if (err != ENOENT)
			break;
	}
	check(err == ENOENT, "300 failed spawns that opened a file each still fail as they should");
	fd = open("/etc/motd", O_RDONLY);
	check(fd == base, "and this process's descriptors are as they were");
	close(fd);
	check(waitpid(-1, &st, 0) == -1 && errno == ECHILD, "a failed spawn leaves no child to reap");

	/* ARG_MAX: the bound is 131072, a string counted its bytes, its NUL and a
	 * pointer, and each vector a pointer more; at it the spawn succeeds and
	 * the child reads every byte, past it the spawn is E2BIG. With the four
	 * strings of argv and no environment the cost is 71 bytes, the digits of
	 * the count and the length of the last string. */
	{
		const int len = 130995;
		char count[8];
		char *noenv[1] = { 0 };
		char *av[5];

		for (int i = 0; i < len; i++)
			big[i] = (char)('a' + i % 26);
		big[len] = 0;
		snprintf(count, sizeof count, "%d", len);
		av[0] = self;
		av[1] = "child-len";
		av[2] = count;
		av[3] = big;
		av[4] = 0;
		err = posix_spawn(&pid, self, 0, 0, av, noenv);
		st = -1;
		if (err == 0 && waitpid(pid, &st, 0) != pid)
			st = -1;
		check(err == 0 && exited(st, 0), "an argv at ARG_MAX is spawned and the child reads every byte");
		big[len] = 'z';
		big[len + 1] = 0;
		err = posix_spawn(&pid, self, 0, 0, av, noenv);
		check(err == E2BIG, "one byte more is E2BIG");
		posix_spawn_file_actions_init(&fa);
		posix_spawn_file_actions_addopen(&fa, 43, "/tmp/e2big-made", O_CREAT | O_WRONLY | O_TRUNC, 0644);
		err = posix_spawn(&pid, self, &fa, 0, av, noenv);
		posix_spawn_file_actions_destroy(&fa);
		check(err == E2BIG && access("/tmp/e2big-made", F_OK) == -1 && errno == ENOENT,
		      "a spawn refused for E2BIG opens and creates nothing");
		{
			char *env[2] = { big, 0 };

			memset(big + len + 1, 'y', 131000 - len - 1);
			big[131000] = 0;
			err = posix_spawn(&pid, self, 0, 0, argv, env);
			check(err == E2BIG, "an environment past the bound is E2BIG");
		}
	}

	/* Many short arguments: each costs two bytes and a pointer, so
	 * MANY_ARGS of them are under ARG_MAX, and the child counts them and
	 * reads each. */
	{
		char count[8];
		char *noenv[1] = { 0 };
		int n = 0;

		snprintf(count, sizeof count, "%d", MANY_ARGS);
		many[n++] = self;
		many[n++] = "child-many";
		many[n++] = count;
		for (int i = 0; i < MANY_ARGS; i++)
			many[n++] = "x";
		many[n] = 0;
		err = posix_spawn(&pid, self, 0, 0, many, noenv);
		st = -1;
		if (err == 0 && waitpid(pid, &st, 0) != pid)
			st = -1;
		check(err == 0 && exited(st, 0), "an argv of thousands of short arguments reaches the child whole");
	}
	check(waitpid(-1, &st, 0) == -1 && errno == ECHILD, "every child was reaped");
}

/* The child of the many-arguments spawn: `argv[2]` more arguments, each `x`. */
static void child_many(int argc, char **argv)
{
	int n = atoi(argv[2]);
	int ok = argc == n + 3;

	for (int i = 0; ok && i < n; i++)
		ok = strcmp(argv[3 + i], "x") == 0;
	exit(ok ? 0 : 1);
}

/* The child of `fails`: its third argument is `big`'s first `argv[2]` bytes. */
static void child_len(char **argv)
{
	int n = atoi(argv[2]);
	int ok = (int)strlen(argv[3]) == n;

	for (int i = 0; ok && i < n; i++)
		ok = argv[3][i] == (char)('a' + i % 26);
	exit(ok ? 0 : 1);
}

static void flags(void)
{
	int p[2];
	int st;
	int err = 0;
	int ro = open("/etc/motd", O_RDONLY);
	int wo = open("/tmp/flagsfile", O_CREAT | O_WRONLY | O_APPEND, 0644);
	int rw = open("/tmp/flagsfile", O_RDWR | O_NONBLOCK);
	char a[16], b[16], c[16], d[16];
	char spec[100];
	char *argv[8];
	pid_t pid;

	check(pipe(p) == 0 && ro >= 0 && wo >= 0 && rw >= 0, "descriptors of each access mode");
	snprintf(a, sizeof a, "%d:%d", ro, fcntl(ro, F_GETFL) & (O_ACCMODE | O_APPEND | O_NONBLOCK));
	snprintf(b, sizeof b, "%d:%d", wo, fcntl(wo, F_GETFL) & (O_ACCMODE | O_APPEND | O_NONBLOCK));
	snprintf(c, sizeof c, "%d:%d", rw, fcntl(rw, F_GETFL) & (O_ACCMODE | O_APPEND | O_NONBLOCK));
	snprintf(d, sizeof d, "%d:%d", p[0], fcntl(p[0], F_GETFL) & (O_ACCMODE | O_APPEND | O_NONBLOCK));
	snprintf(spec, sizeof spec, "%d:%d", p[1], fcntl(p[1], F_GETFL) & (O_ACCMODE | O_APPEND | O_NONBLOCK));
	argv[0] = self;
	argv[1] = "child-flags";
	argv[2] = a;
	argv[3] = b;
	argv[4] = c;
	argv[5] = d;
	argv[6] = spec;
	argv[7] = 0;
	err = posix_spawn(&pid, self, 0, 0, argv, environ);
	check(err == 0 && waitpid(pid, &st, 0) == pid && exited(st, 0),
	      "an inherited descriptor answers F_GETFL with what this process opened");
	close(ro);
	close(wo);
	close(rw);
	close(p[0]);
	close(p[1]);
	unlink("/tmp/flagsfile");
}

/* The child of `flags`: each argument is a descriptor, a colon and the access
 * mode and status flags the parent saw. */
static void child_flags(int argc, char **argv)
{
	for (int i = 2; i < argc; i++) {
		int fd = atoi(argv[i]);
		int want = atoi(strchr(argv[i], ':') + 1);
		int got = fcntl(fd, F_GETFL);

		child_check(got >= 0 && (got & (O_ACCMODE | O_APPEND | O_NONBLOCK)) == want,
			    want == O_RDONLY ? "a read-only descriptor is read-only"
			    : (want & O_ACCMODE) == O_WRONLY ? "a write-only descriptor is write-only"
			    : "a read-and-write descriptor keeps its flags");
	}
	exit(failures ? 1 : 0);
}

static void bad(const char *what)
{
	char *argv[3] = { self, "child-exit", 0 };
	pid_t pid;

	if (strcmp(what, "bad-spawn-path") == 0) {
		say("procs: spawning a path nothing maps\n");
		posix_spawn(&pid, (const char *)0x10, 0, 0, argv, environ);
	} else if (strcmp(what, "bad-spawn-argv") == 0) {
		char *av[3] = { self, (char *)0x10, 0 };

		say("procs: spawning with an argument nothing maps\n");
		posix_spawn(&pid, self, 0, 0, av, environ);
	} else if (strcmp(what, "bad-spawn-envp") == 0) {
		char *env[2] = { (char *)0x10, 0 };

		say("procs: spawning with an environment string nothing maps\n");
		posix_spawn(&pid, self, 0, 0, argv, env);
	} else if (strcmp(what, "bad-spawn-argv-vector") == 0) {
		say("procs: spawning with an argument vector nothing maps\n");
		posix_spawn(&pid, self, 0, 0, (char *const *)0x10, environ);
	}
	say("procs: FAILED the process was not ended\n");
}

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "";

	if (strncmp(mode, "bad-", 4) == 0) {
		bad(mode);
		return 1;
	}
	if (strncmp(mode, "sig-", 4) == 0)
		return signals_main(mode, argc, argv);
	if (strncmp(mode, "jump-", 5) == 0)
		return jumps_main(mode);
	if (strcmp(mode, "child-exit") == 0)
		return argc > 2 ? atoi(argv[2]) : 0;
	if (strcmp(mode, "child-wait") == 0)
		for (;;)
			pause();
	if (strcmp(mode, "child-spawn") == 0)
		child_spawn();
	if (strcmp(mode, "grandchild") == 0)
		grandchild();
	if (strcmp(mode, "child-ppid") == 0)
		return getppid() == atoi(argv[2]) ? 0 : 1;
	if (strcmp(mode, "child-block") == 0) {
		char c;

		read(0, &c, 1);
		return 1;
	}
	if (strcmp(mode, "child-env") == 0) {
		const char *v = getenv("SPAWN_TEST");

		return v && strcmp(v, "yes") == 0 && argc == 3 && strcmp(argv[2], "two words") == 0 &&
				       environ[1] == 0
			       ? 21
			       : 1;
	}
	if (strcmp(mode, "child-nospawn") == 0)
		child_nospawn();
	if (strcmp(mode, "child-probe") == 0)
		child_probe(argc, argv);
	if (strcmp(mode, "child-len") == 0)
		child_len(argv);
	if (strcmp(mode, "child-many") == 0)
		child_many(argc, argv);
	if (strcmp(mode, "child-flags") == 0)
		child_flags(argc, argv);

	if (strcmp(mode, "wait") == 0)
		wait_and_spawn();
	else if (strcmp(mode, "nospawn") == 0)
		nospawn();
	else if (strcmp(mode, "actions") == 0)
		actions_and_inheritance();
	else if (strcmp(mode, "fail") == 0)
		fails();
	else if (strcmp(mode, "flags") == 0)
		flags();
	else {
		say("procs: FAILED no such mode\n");
		return 1;
	}
	say(failures ? "procs: FAILED\n" : "procs: every check held\n");
	return failures ? 1 : 55;
}
