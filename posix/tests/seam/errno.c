/* `errno`, which the program and the library keep between them: a call that
 * fails sets it, one that succeeds leaves what the program put there, and
 * what a program or a handler puts there is never what a later call answers.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include "seam.h"

/* A value no call here answers. */
#define MARK 9999

#define FAILS(call, want)                                                      \
	do {                                                                   \
		long r;                                                        \
		errno = MARK;                                                  \
		r = (long)(call);                                              \
		CHECK(r == -1 && errno == (want), #call " is %ld, errno %d (%s), not %d", r, errno, \
		      strerror(errno), want);                                  \
	} while (0)

/* Failures of each server and of the backend itself, one after another, each
 * of which replaces the last. */
void errno_failures(void)
{
	int p[2], fd = open("file", O_CREAT | O_RDWR, 0644), round;
	char c;

	NEED(fd >= 0, "%s", strerror(errno));
	NEED(mkdir("full", 0755) == 0 && mkdir("full/of", 0755) == 0, "%s", strerror(errno));
	make_pipe(p);
	for (round = 0; round < 2; round++) {
		FAILS(open("none", O_RDONLY), ENOENT);
		FAILS(open("/etc/none", O_RDONLY), ENOENT);
		FAILS(open("file/x", O_RDONLY), ENOTDIR);
		FAILS(open("/dev/null/x", O_RDONLY), ENOTDIR);
		FAILS(open("full", O_WRONLY), EISDIR);
		FAILS(open("file", O_CREAT | O_EXCL | O_WRONLY, 0644), EEXIST);
		FAILS(open("/etc/passwd", O_WRONLY), EROFS);
		FAILS(rmdir("full"), ENOTEMPTY);
		FAILS(rename("file", "/etc/file"), EXDEV);
		FAILS(read(99, &c, 1), EBADF);
		FAILS(write(p[0], "x", 1), EBADF);
		FAILS(lseek(p[0], 0, SEEK_SET), ESPIPE);
		FAILS(lseek(fd, -1, SEEK_SET), EINVAL);
		FAILS(waitpid(-1, 0, 0), ECHILD);
		FAILS(kill(30000, SIGTERM), ESRCH);
		FAILS(kill(getpid(), 200), EINVAL);
	}
	close(p[0]);
	close(p[1]);
	close(fd);
}

#define KEEPS(call)                                                            \
	do {                                                                   \
		long r;                                                        \
		errno = MARK;                                                  \
		r = (long)(call);                                              \
		CHECK(r >= 0 && errno == MARK, #call " is %ld, errno %d (%s)", r, errno, strerror(errno)); \
	} while (0)

void errno_kept(void)
{
	struct timespec ts = { 0, 1000 };
	struct timeval tv;
	struct stat st;
	sigset_t set;
	int fd = -1, p[2], status;
	pid_t pid;
	char buf[8];

	KEEPS(fd = open("kept", O_CREAT | O_RDWR, 0644));
	KEEPS(write(fd, "text", 4));
	KEEPS(lseek(fd, 0, SEEK_SET));
	KEEPS(read(fd, buf, sizeof buf));
	KEEPS(read(fd, buf, sizeof buf));
	KEEPS(fstat(fd, &st));
	KEEPS(stat("/etc/passwd", &st));
	KEEPS(fcntl(fd, F_GETFL));
	KEEPS(close(fd));
	KEEPS(unlink("kept"));
	KEEPS(pipe(p));
	KEEPS(write(p[1], "x", 1));
	KEEPS(read(p[0], buf, 1));
	close(p[0]);
	close(p[1]);
	KEEPS(getpid());
	KEEPS(kill(getpid(), 0));
	KEEPS(gettimeofday(&tv, 0));
	KEEPS(nanosleep(&ts, 0));
	sigemptyset(&set);
	KEEPS(sigprocmask(SIG_BLOCK, &set, 0));
	pid = start("child-args", "exit", "3", 0, 0);
	KEEPS(waitpid(pid, &status, 0));
	CHECK(exited(status, 3), "%s", status_text(status));
}

static volatile sig_atomic_t ran;

/* A handler whose own calls fail, and which leaves errno as they left it. */
static void on_alarm(int sig)
{
	(void)sig;
	if (open("/none", O_RDONLY) == -1 && errno == ENOENT)
		ran++;
	errno = MARK;
}

/* A read that a signal ends is EINTR, whatever its handler did to errno: the
 * answer is the call's own. The timer goes on until the read ends, so one
 * fires in it even if the first fired before. */
void errno_handler(void)
{
	struct sigaction sa;
	struct itimerval t;
	ssize_t n;
	int p[2], e;
	char c;

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = on_alarm;
	NEED(sigaction(SIGALRM, &sa, 0) == 0, "%s", strerror(errno));
	make_pipe(p);
	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 3000;
	t.it_interval.tv_usec = 3000;
	NEED(setitimer(ITIMER_REAL, &t, 0) == 0, "%s", strerror(errno));
	n = read(p[0], &c, 1);
	e = errno;
	signal(SIGALRM, SIG_IGN);
	CHECK(n == -1 && e == EINTR, "%d: %s", (int)n, strerror(e));
	CHECK(ran > 0, "the handler ran %d times with its own errno", (int)ran);
	memset(&t, 0, sizeof t);
	setitimer(ITIMER_REAL, &t, 0);
	close(p[0]);
	close(p[1]);
}
