/* `posix_spawn` through the library's own attribute and file-action objects:
 * what each attribute does to the child, shown by what the child then is and
 * by whom a signal to a group reaches.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include "seam.h"

static volatile sig_atomic_t usr1_hits;

static void on_usr1(int sig)
{
	(void)sig;
	usr1_hits++;
}

/* A child that says it runs and then waits for the signal that ends it. */
void child_waits(void)
{
	give_byte(1, 'r');
	for (;;)
		pause();
}

/* Starts such a child in the group `group`: -1 for this process's own, with
 * no attribute, 0 for a new one it leads, or one that is there. */
static pid_t waiting(pid_t group, short more)
{
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t attr;
	char said = 0;
	int p[2];
	pid_t pid;

	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	posix_spawnattr_init(&attr);
	if (group >= 0) {
		posix_spawnattr_setpgroup(&attr, group);
		more |= POSIX_SPAWN_SETPGROUP;
	}
	posix_spawnattr_setflags(&attr, more);
	pid = start("child-waits", 0, 0, &fa, &attr);
	posix_spawnattr_destroy(&attr);
	posix_spawn_file_actions_destroy(&fa);
	close(p[1]);
	if (read(p[0], &said, 1) != 1 || said != 'r')
		NEED(0, "a child of the group %d never said it runs: %s", (int)group, status_text(finish(pid)));
	close(p[0]);
	return pid;
}

static void hold_killed(pid_t pid, int sig, const char *who)
{
	int st = finish(pid);

	CHECK(killed(st, sig), "%s: %s, not signal %d", who, status_text(st), sig);
}

/* A signal is taken in the order it was sent, so a child that a group's
 * signal did reach ends by that one and not by the one sent to it after. POSIX
 * promises no order between two signals; the process server keeps one. */
void spawn_group(void)
{
	pid_t leader = waiting(0, 0), member = waiting(leader, 0), ours = waiting(-1, 0), alone = waiting(0, 0);
	posix_spawnattr_t attr;
	char *argv[] = { (char *)self, "child-waits", 0 };
	pid_t pid, r;
	int st, err;

	signal(SIGUSR1, on_usr1);
	CHECK(waitpid(-leader, &st, WNOHANG) == 0, "a wait for the group finds one ended");
	CHECK(kill(-leader, SIGTERM) == 0, "%s", strerror(errno));
	r = waitpid(-leader, &st, 0);
	CHECK((r == leader || r == member) && killed(st, SIGTERM), "%d: %s", (int)r, status_text(st));
	r = waitpid(-leader, &st, 0);
	CHECK((r == leader || r == member) && killed(st, SIGTERM), "%d: %s", (int)r, status_text(st));
	errno = 0;
	CHECK(waitpid(-leader, &st, 0) == -1 && errno == ECHILD, "%s", strerror(errno));
	errno = 0;
	CHECK(kill(-leader, SIGTERM) == -1 && errno == ESRCH, "%s", strerror(errno));

	/* This process's own group: this process and `ours`. */
	CHECK(kill(0, SIGUSR1) == 0, "%s", strerror(errno));
	hold_killed(ours, SIGUSR1, "the child with no attribute");
	while (!usr1_hits)
		usleep(200);
	CHECK(kill(alone, SIGINT) == 0, "%s", strerror(errno));
	hold_killed(alone, SIGINT, "the child of a group of its own");

	/* A group that is no process's. */
	posix_spawnattr_init(&attr);
	posix_spawnattr_setpgroup(&attr, 30000);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP);
	err = posix_spawn(&pid, self, 0, &attr, argv, environ);
	CHECK(err == EPERM, "%s", strerror(err));
	posix_spawnattr_destroy(&attr);
}

void spawn_session(void)
{
	pid_t leader = waiting(-1, POSIX_SPAWN_SETSID);
	posix_spawnattr_t attr;
	char *argv[] = { (char *)self, "child-waits", 0 };
	pid_t pid;
	int err;

	/* It is in no group of this session's. */
	signal(SIGUSR1, on_usr1);
	CHECK(kill(0, SIGUSR1) == 0, "%s", strerror(errno));
	while (!usr1_hits)
		usleep(200);

	/* The group it leads is another session's, which a child of this one
	 * cannot join. */
	posix_spawnattr_init(&attr);
	posix_spawnattr_setpgroup(&attr, leader);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP);
	err = posix_spawn(&pid, self, 0, &attr, argv, environ);
	CHECK(err == EPERM, "%s", strerror(err));
	posix_spawnattr_destroy(&attr);

	CHECK(kill(-leader, SIGTERM) == 0, "%s", strerror(errno));
	hold_killed(leader, SIGTERM, "the session's leader");
}

/* A child whose attribute blocks SIGTERM: one sent while it is blocked waits
 * for the unblock. fd 0 is its cue. */
void child_masked(void)
{
	sigset_t now;

	sigprocmask(SIG_BLOCK, 0, &now);
	NEED(sigismember(&now, SIGTERM) == 1, "SIGTERM is not blocked");
	NEED(sigismember(&now, SIGUSR2) == 0, "SIGUSR2 is blocked, which the attribute did not say");
	give_byte(1, 'r');
	take_byte(0, 'g');
	give_byte(1, 'u');
	sigemptyset(&now);
	sigprocmask(SIG_SETMASK, &now, 0);
	for (;;)
		pause();
}

/* `argv[2]` says each of SIGTERM, SIGUSR1 and SIGUSR2 to be ignored (`i`) or
 * default (`d`), and `argv[3]` each to be blocked (`b`) or not (`o`). */
void child_dispositions(int argc, char **argv)
{
	static const int sigs[3] = { SIGTERM, SIGUSR1, SIGUSR2 };
	sigset_t now;
	int i;

	NEED(argc == 4, "%d", argc);
	sigprocmask(SIG_BLOCK, 0, &now);
	for (i = 0; i < 3; i++) {
		struct sigaction sa;

		sigaction(sigs[i], 0, &sa);
		CHECK(sa.sa_handler == (argv[2][i] == 'i' ? SIG_IGN : SIG_DFL), "signal %d is %s, not %c", sigs[i],
		      sa.sa_handler == SIG_IGN ? "ignored" : sa.sa_handler == SIG_DFL ? "default" : "caught",
		      argv[2][i]);
		CHECK(sigismember(&now, sigs[i]) == (argv[3][i] == 'b'), "signal %d is %s, not %c", sigs[i],
		      sigismember(&now, sigs[i]) ? "blocked" : "not blocked", argv[3][i]);
	}
}

void spawn_signals(void)
{
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t attr;
	sigset_t set;
	int cue[2], says[2], st;
	pid_t pid;

	/* SIGTERM and SIGUSR2 ignored here, SIGUSR1 caught, SIGUSR2 blocked. */
	signal(SIGTERM, SIG_IGN);
	signal(SIGUSR2, SIG_IGN);
	signal(SIGUSR1, on_usr1);
	sigemptyset(&set);
	sigaddset(&set, SIGUSR2);
	sigprocmask(SIG_BLOCK, &set, 0);

	/* With no attribute a child ignores what is ignored, takes the default
	 * for what is caught, and blocks what is blocked. */
	st = run("child-dispositions", "idi", "oob");
	CHECK(exited(st, 0), "no attribute: %s", status_text(st));

	/* SETSIGDEF defaults what it names and no more. The child after it is
	 * ended by a signal it must have defaulted. */
	posix_spawnattr_init(&attr);
	sigemptyset(&set);
	sigaddset(&set, SIGTERM);
	posix_spawnattr_setsigdefault(&attr, &set);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGDEF);
	st = finish(start("child-dispositions", "ddi", "oob", 0, &attr));
	NEED(exited(st, 0), "SETSIGDEF: %s", status_text(st));

	/* SETSIGMASK is the whole mask. With both, the child is ended by the
	 * signal sent before it unblocks it. */
	sigemptyset(&set);
	sigaddset(&set, SIGTERM);
	posix_spawnattr_setsigmask(&attr, &set);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK);
	make_pipe(cue);
	make_pipe(says);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, cue[0], 0);
	posix_spawn_file_actions_adddup2(&fa, says[1], 1);
	pid = start("child-masked", 0, 0, &fa, &attr);
	posix_spawn_file_actions_destroy(&fa);
	posix_spawnattr_destroy(&attr);
	close(cue[0]);
	close(says[1]);
	take_byte(says[0], 'r');
	CHECK(kill(pid, SIGTERM) == 0, "%s", strerror(errno));
	give_byte(cue[1], 'g');
	take_byte(says[0], 'u');
	hold_killed(pid, SIGTERM, "the child that unblocked SIGTERM");
	close(cue[1]);
	close(says[0]);
}

/* The attribute object holds what it was given, and one object and one list
 * of actions serve more than one spawn. */
void spawn_attributes(void)
{
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t attr;
	sigset_t set, got;
	short flags = -1;
	pid_t group = -1;
	int i, st, p[2];
	const short all = POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_RESETIDS;

	posix_spawnattr_init(&attr);
	CHECK(posix_spawnattr_getflags(&attr, &flags) == 0 && flags == 0, "%d", flags);
	CHECK(posix_spawnattr_getpgroup(&attr, &group) == 0 && group == 0, "%d", (int)group);
	CHECK(posix_spawnattr_setflags(&attr, all) == 0 && posix_spawnattr_getflags(&attr, &flags) == 0 && flags == all,
	      "%d, not %d", flags, all);
	CHECK(posix_spawnattr_setpgroup(&attr, 77) == 0 && posix_spawnattr_getpgroup(&attr, &group) == 0 && group == 77,
	      "%d", (int)group);
	sigemptyset(&set);
	sigaddset(&set, SIGHUP);
	CHECK(posix_spawnattr_setsigmask(&attr, &set) == 0 && posix_spawnattr_getsigmask(&attr, &got) == 0 &&
	          sigismember(&got, SIGHUP) == 1 && sigismember(&got, SIGINT) == 0,
	      "the mask");
	sigaddset(&set, SIGINT);
	CHECK(posix_spawnattr_setsigdefault(&attr, &set) == 0 && posix_spawnattr_getsigdefault(&attr, &got) == 0 &&
	          sigismember(&got, SIGHUP) == 1 && sigismember(&got, SIGINT) == 1,
	      "the defaults");

	sigemptyset(&set);
	posix_spawnattr_setsigmask(&attr, &set);
	posix_spawnattr_setpgroup(&attr, 0);
	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	for (i = 0; i < 3; i++) {
		pid_t pid = start("child-waits", 0, 0, &fa, &attr);

		take_byte(p[0], 'r');
		CHECK(kill(-pid, SIGTERM) == 0, "spawn %d: %s", i, strerror(errno));
		st = finish(pid);
		CHECK(killed(st, SIGTERM), "spawn %d: %s", i, status_text(st));
	}
	close(p[0]);
	close(p[1]);
	posix_spawn_file_actions_destroy(&fa);
	posix_spawnattr_destroy(&attr);
}

/* The child of spawn_descriptors: `argv[2]` is the fds of two files whose
 * names were swapped and of the directory, `argv[3]` where the directory
 * is. */
void child_descriptors(int argc, char **argv)
{
	int left, right, dir, spare, fd;
	char got[16] = { 0 }, cwd[200];

	NEED(argc == 4 && sscanf(argv[2], "%d %d %d %d", &left, &right, &dir, &spare) == 4, "%s", argv[2]);
	CHECK(read(left, got, 15) == 5 && !strcmp(got, "right"), "%d reads %s: %s", left, got, strerror(errno));
	memset(got, 0, sizeof got);
	CHECK(read(right, got, 15) == 4 && !strcmp(got, "left"), "%d reads %s: %s", right, got, strerror(errno));
	errno = 0;
	CHECK(fcntl(spare, F_GETFD) == -1 && errno == EBADF, "%d is open", spare);
	fd = openat(dir, "inner", O_RDONLY);
	memset(got, 0, sizeof got);
	CHECK(fd >= 0 && read(fd, got, 15) == 5 && !strcmp(got, "inner"), "%s: %s", got, strerror(errno));
	CHECK(fchdir(dir) == 0 && getcwd(cwd, sizeof cwd) && !strcmp(cwd, argv[3]), "%s, not %s", cwd, argv[3]);
	CHECK(access("inner", R_OK) == 0, "%s", strerror(errno));
}

static int file_of(const char *path, const char *text)
{
	int fd = open(path, O_CREAT | O_TRUNC | O_RDWR, 0644);

	NEED(fd >= 0 && write(fd, text, strlen(text)) == (ssize_t)strlen(text), "%s: %s", path, strerror(errno));
	lseek(fd, 0, SEEK_SET);
	return fd;
}

/* Two descriptors that change places through a third, and a directory's
 * descriptor, which a child goes to and opens under. */
void spawn_descriptors(void)
{
	posix_spawn_file_actions_t fa;
	int left = file_of("left", "left"), right = file_of("right", "right"), dir, st;
	const int spare = 40;
	char fds[40], where[200];

	NEED(mkdir("dir", 0755) == 0, "%s", strerror(errno));
	close(file_of("dir/inner", "inner"));
	dir = open("dir", O_RDONLY | O_DIRECTORY);
	NEED(dir >= 0 && getcwd(where, sizeof where - 5), "%s", strerror(errno));
	strcat(where, "/dir");
	snprintf(fds, sizeof fds, "%d %d %d %d", left, right, dir, spare);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, left, spare);
	posix_spawn_file_actions_adddup2(&fa, right, left);
	posix_spawn_file_actions_adddup2(&fa, spare, right);
	posix_spawn_file_actions_addclose(&fa, spare);
	st = finish(start("child-descriptors", fds, where, &fa, 0));
	posix_spawn_file_actions_destroy(&fa);
	CHECK(exited(st, 0), "%s", status_text(st));
	close(left);
	close(right);
	close(dir);
}
