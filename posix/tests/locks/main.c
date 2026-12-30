/* The backend's file locks (`flock`) through musl, as a program `procd` spawns
 * from the image's archive: its fd 1 is a sink its parent serves, which takes a
 * line of up to about 100 bytes a `write`, so each line is one `write`.
 *
 * With no argument it holds every check below and exits 55 only when each held;
 * a check that fails says so on its line. Its children are this program with a
 * `child-` mode, which the first argument names:
 *
 *   child-try PATH      takes PATH's lock without waiting, exits 0 when it is
 *                       refused
 *   child-inherit FD    holds the description of FD, which it inherited, takes
 *                       its lock again and lets it go
 *   child-hold PATH     takes PATH's exclusive lock, says "H" on fd 1 and holds
 *                       it, as the program that ends it by SIGKILL, or by the
 *                       byte it reads on fd 0 and exits, finds
 *   child-wait PATH     says "W" on fd 1, then waits for PATH's exclusive lock,
 *                       says "G" when it has it and exits
 *
 * With the argument `saw` it is the other direction: the children are Saw
 * programs (`tests/std-locks`) that take, hold and wait for the lock, and this
 * program holds, kills and lets go.
 *
 * Each line is "locks: WHAT", or "locks: FAILED WHAT" when the check did not
 * hold.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/time.h>
#include <time.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static int failures;

static void say(const char *s)
{
	write(1, s, strlen(s));
}

static void check(int ok, const char *what)
{
	char line[100];
	size_t n = 0;
	const char *head = ok ? "locks: " : "locks: FAILED ";

	if (!ok)
		failures++;
	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

static char *self = "/bin/locks";
static const char *lock_path = "/tmp/lock";

/* Whether `flock(fd, op)` answered 0. */
static int took(int fd, int op)
{
	return flock(fd, op) == 0;
}

/* Whether it answered the error `err`. */
static int refused(int fd, int op, int err)
{
	return flock(fd, op) == -1 && errno == err;
}

static int open_lock(void)
{
	return open(lock_path, O_RDWR | O_CREAT, 0644);
}

static volatile int handled;

static void on_alarm(int sig)
{
	(void)sig;
	handled++;
}

/* Spawn this program in `mode` with `arg`, its fd 1 the write end of `out` and
 * its fd 0 the read end of `in` when they are given. */
static pid_t spawn(const char *mode, const char *arg, int *out, int *in)
{
	posix_spawn_file_actions_t fa;
	char *argv[4] = { self, (char *)mode, (char *)arg, 0 };
	pid_t pid;

	posix_spawn_file_actions_init(&fa);
	if (out)
		posix_spawn_file_actions_adddup2(&fa, out[1], 1);
	if (in)
		posix_spawn_file_actions_adddup2(&fa, in[0], 0);
	if (posix_spawn(&pid, self, &fa, 0, argv, environ) != 0)
		pid = -1;
	posix_spawn_file_actions_destroy(&fa);
	return pid;
}

static int ended_with(pid_t pid, int code)
{
	int st;

	return waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == code;
}

/* Reads one byte of fd `fd`: it, or -1. */
static int byte_of(int fd)
{
	char c;

	return read(fd, &c, 1) == 1 ? c : -1;
}

/* What one description does with a lock, in this process. */
static void descriptions(void)
{
	int a = open_lock();
	int b = open(lock_path, O_RDWR);
	int c = open(lock_path, O_RDONLY);
	int d;
	char byte = 'x';

	check(a >= 0 && b >= 0 && c >= 0, "three descriptions of one file");
	check(took(a, LOCK_EX), "an exclusive lock is taken");
	check(took(a, LOCK_EX), "the kind a description holds, asked again, is taken");
	check(refused(b, LOCK_EX | LOCK_NB, EWOULDBLOCK), "another description's is EWOULDBLOCK");
	check(refused(b, LOCK_SH | LOCK_NB, EAGAIN), "also a shared one, which is EAGAIN");
	check(write(b, &byte, 1) == 1 && lseek(c, 0, SEEK_SET) == 0 && read(c, &byte, 1) == 1,
	      "a lock stops no write and no read, by any description");
	d = dup(a);
	check(took(d, LOCK_EX | LOCK_NB), "a dup holds the same lock");
	check(close(a) == 0 && refused(b, LOCK_EX | LOCK_NB, EWOULDBLOCK),
	      "a descriptor closed leaves the lock with the description");
	check(close(d) == 0 && took(b, LOCK_EX | LOCK_NB), "the last one closed gives it up");
	check(took(b, LOCK_UN), "a lock let go");
	check(took(b, LOCK_UN) && took(b, LOCK_UN | LOCK_NB), "and let go when none is held");

	/* A shared lock is shared, and an upgrade that cannot be made has let the
	 * lock it held go, as Linux's does. */
	check(took(b, LOCK_SH) && took(c, LOCK_SH | LOCK_NB), "shared locks are held together");
	check(refused(b, LOCK_EX | LOCK_NB, EWOULDBLOCK), "an upgrade is refused while another shares");
	check(took(c, LOCK_UN) && took(c, LOCK_EX | LOCK_NB),
	      "the one refused had let its own go");
	check(took(c, LOCK_SH) && took(b, LOCK_SH | LOCK_NB), "a downgrade lets others share");
	check(took(b, LOCK_UN) && took(c, LOCK_UN), "all let go");
	close(b);
	close(c);
}

/* What names no lock, no file, and what is no file with a lock. */
static void refusals(void)
{
	int a = open_lock();
	struct flock fl;
	int p[2];
	int dir = open("/tmp", O_RDONLY | O_DIRECTORY);
	int x = open("/etc/motd", O_RDONLY);
	int y = open("/etc/motd", O_RDONLY);

	check(refused(a, 0, EINVAL), "no operation is EINVAL");
	check(refused(a, LOCK_NB, EINVAL), "no lock beside the flag is EINVAL");
	check(refused(a, LOCK_SH | LOCK_EX, EINVAL), "two locks are EINVAL");
	check(refused(a, 16, EINVAL), "a bit that means nothing is EINVAL");
	check(refused(999, LOCK_EX, EBADF) && refused(-1, LOCK_EX, EBADF), "a descriptor not open is EBADF");
	check(refused(999, 0, EBADF), "before the operation is looked at");
	memset(&fl, 0, sizeof fl);
	fl.l_type = F_WRLCK;
	fl.l_whence = SEEK_SET;
	check(fcntl(a, F_SETLK, &fl) == -1 && errno == EINVAL, "F_SETLK is EINVAL");
	check(fcntl(a, F_SETLKW, &fl) == -1 && errno == EINVAL, "F_SETLKW is EINVAL");
	check(fcntl(a, F_GETLK, &fl) == -1 && errno == EINVAL, "F_GETLK is EINVAL");
	check(dir >= 0 && took(dir, LOCK_EX | LOCK_NB), "a directory takes a lock");
	/* The archive's files are read by many. */
	check(x >= 0 && y >= 0 && took(x, LOCK_SH | LOCK_NB) && took(y, LOCK_SH | LOCK_NB),
	      "a file of the archive is locked shared by two descriptions");
	check(refused(open("/etc/motd", O_RDONLY), LOCK_EX | LOCK_NB, EWOULDBLOCK),
	      "and an exclusive lock waits for them");
	check(pipe(p) == 0 && refused(p[0], LOCK_EX | LOCK_NB, ENOSYS),
	      "a pipe has no lock: the service answers ENOSYS");
	close(a);
}

/* A call that waits is cut short by a signal, and the request leaves the
 * queue: nobody holds the lock for it afterwards. */
static void interrupted(void)
{
	struct sigaction sa;
	struct itimerval timer;
	int a = open_lock();
	int b = open(lock_path, O_RDWR);
	int c = open(lock_path, O_RDWR);

	memset(&timer, 0, sizeof timer);
	memset(&sa, 0, sizeof sa);
	sa.sa_handler = on_alarm;
	sigaction(SIGALRM, &sa, 0);
	check(took(a, LOCK_EX), "the lock is held");
	/* An interval, so that a signal that comes before the call has begun to
	 * wait is followed by another that ends the wait. */
	timer.it_value.tv_usec = 20000;
	timer.it_interval.tv_usec = 20000;
	setitimer(ITIMER_REAL, &timer, 0);
	check(refused(b, LOCK_EX, EINTR) && handled >= 1,
	      "a request that waits is ended by a signal with a handler: EINTR");
	memset(&timer, 0, sizeof timer);
	setitimer(ITIMER_REAL, &timer, 0);
	check(took(a, LOCK_UN), "the holder lets go");
	check(took(c, LOCK_EX | LOCK_NB), "the request that was ended got no lock");
	check(refused(b, LOCK_SH | LOCK_NB, EWOULDBLOCK), "so another one has it");
	close(a);
	close(b);
	close(c);
}

/* A child that tries a lock this process holds. A child that is killed or
 * ends has its connections closed in its teardown, before `procd` can answer
 * the wait for it, and a Waiter gives out what became ready in the order it
 * did: the server has the end of the description before it has the next `Lock`
 * of this process. The same holds for the last close of a description. */
static void between_processes(void)
{
	int a = open_lock();
	int p[2];
	int q[2];
	char arg[16];
	pid_t pid;
	int b;

	check(took(a, LOCK_EX), "a lock for the children");
	check(ended_with(spawn("child-try", lock_path, 0, 0), 0), "a child's own description is refused");
	snprintf(arg, sizeof arg, "%d", a);
	check(ended_with(spawn("child-inherit", arg, 0, 0), 0),
	      "a child that inherited the description holds its lock and lets it go");
	b = open(lock_path, O_RDWR);
	check(took(b, LOCK_EX | LOCK_NB), "which was this process's lock");
	check(took(b, LOCK_UN), "let go");
	close(a);

	/* A holder that is killed, and one that ends. */
	check(pipe(p) == 0 && pipe(q) == 0, "pipes for a holder");
	pid = spawn("child-hold", lock_path, p, q);
	check(pid > 0 && byte_of(p[0]) == 'H', "a child holds the lock");
	check(refused(b, LOCK_EX | LOCK_NB, EWOULDBLOCK), "so this process is refused");
	check(kill(pid, SIGKILL) == 0, "the child is killed");
	{
		int st;

		check(waitpid(pid, &st, 0) == pid && WIFSIGNALED(st), "it is gone");
	}
	check(took(b, LOCK_EX | LOCK_NB), "and its lock with it");
	check(took(b, LOCK_UN), "let go");
	pid = spawn("child-hold", lock_path, p, q);
	check(pid > 0 && byte_of(p[0]) == 'H', "another holder");
	check(write(q[1], "x", 1) == 1 && ended_with(pid, 0), "ends by its own accord");
	check(took(b, LOCK_EX | LOCK_NB), "and the lock is free");
	check(took(b, LOCK_UN), "let go");
	close(p[0]);
	close(p[1]);
	close(q[0]);
	close(q[1]);
	close(b);
}

/* A child that waits for the lock this process holds. */
static void waiting_child(void)
{
	int a = open_lock();
	int b = open(lock_path, O_RDWR);
	int p[2];
	struct pollfd pf;
	pid_t pid;
	int st;

	check(took(a, LOCK_EX) && pipe(p) == 0, "a lock and a pipe");
	pid = spawn("child-wait", lock_path, p, 0);
	check(pid > 0 && byte_of(p[0]) == 'W', "a child is about to wait for the lock");
	pf.fd = p[0];
	pf.events = POLLIN;
	check(poll(&pf, 1, 0) == 0, "and has it not while this process holds it");
	check(took(a, LOCK_UN), "the lock is let go");
	check(byte_of(p[0]) == 'G', "the child has it");
	check(ended_with(pid, 0), "and ends");
	check(took(b, LOCK_EX | LOCK_NB), "after which the lock is free");
	check(took(b, LOCK_UN), "let go");

	/* A waiter that is killed leaves the queue. */
	check(took(a, LOCK_EX), "the lock again");
	pid = spawn("child-wait", lock_path, p, 0);
	check(pid > 0 && byte_of(p[0]) == 'W', "a child about to wait");
	check(kill(pid, SIGKILL) == 0 && waitpid(pid, &st, 0) == pid && WIFSIGNALED(st),
	      "is killed");
	check(took(a, LOCK_UN), "the lock is let go");
	check(took(b, LOCK_EX | LOCK_NB), "and no lock was given to the child that died");
	close(a);
	close(b);
	close(p[0]);
	close(p[1]);
}

/* Whether `name` exists. */
static int there(const char *name)
{
	return access(name, F_OK) == 0;
}

/* Waits for `name` to exist: whether it did, within a bound no host reaches. */
static int await_file(const char *name)
{
	struct timespec nap = { 0, 5000000 };
	int tries;

	for (tries = 0; tries < 20000; tries++) {
		if (there(name))
			return 1;
		nanosleep(&nap, 0);
	}
	return 0;
}

/* A Saw program spawned by path, with its three arguments. */
static pid_t spawn_saw(const char *mode, const char *a, const char *b, const char *c)
{
	char *argv[6] = { "/bin/std-locks", (char *)mode, (char *)a, (char *)b, (char *)c, 0 };
	pid_t pid;

	if (posix_spawn(&pid, argv[0], 0, 0, argv, environ) != 0)
		return -1;
	return pid;
}

/* Saw programs that hold the lock, and one that waits for it. */
static void saw_children(void)
{
	int a;
	int b;
	pid_t pid;
	int st;

	unlink("/tmp/saw-hold.ready");
	unlink("/tmp/saw-wait.waiting");
	unlink("/tmp/saw-wait.got");
	unlink("/tmp/saw-hold.lock");
	a = open("/tmp/saw-hold.lock", O_RDWR | O_CREAT, 0644);
	check(a >= 0, "a file for the Saw programs");
	pid = spawn_saw("hold", "/tmp/saw-hold.lock", "/tmp/saw-hold", "hang");
	check(pid > 0 && await_file("/tmp/saw-hold.ready"), "a Saw program holds the lock");
	check(refused(a, LOCK_EX | LOCK_NB, EWOULDBLOCK), "so this program is refused");
	check(kill(pid, SIGKILL) == 0 && waitpid(pid, &st, 0) == pid && WIFSIGNALED(st),
	      "the Saw program is killed");
	check(took(a, LOCK_EX | LOCK_NB), "and its lock with it");

	/* One that waits: it asks after this program holds the lock, and has it
	 * once this program lets go. */
	check(there("/tmp/saw-wait.got") == 0, "no Saw program has the lock yet");
	pid = spawn_saw("wait", "/tmp/saw-hold.lock", "/tmp/saw-wait", 0);
	b = pid;
	check(pid > 0 && await_file("/tmp/saw-wait.waiting"), "a Saw program is about to wait");
	check(!there("/tmp/saw-wait.got"), "it does not have the lock while this program holds it");
	check(took(a, LOCK_UN), "the lock is let go");
	check(await_file("/tmp/saw-wait.got"), "the Saw program has it");
	check(waitpid(b, &st, 0) == b && WIFEXITED(st) && WEXITSTATUS(st) == 0, "and ends");
	check(took(a, LOCK_EX | LOCK_NB), "after which the lock is free");
	unlink("/tmp/saw-hold.lock");
}

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "";

	if (strcmp(mode, "child-try") == 0) {
		int fd = open(argv[2], O_RDWR);

		return fd >= 0 && refused(fd, LOCK_EX | LOCK_NB, EWOULDBLOCK) ? 0 : 1;
	}
	if (strcmp(mode, "child-inherit") == 0) {
		int fd = atoi(argv[2]);

		return took(fd, LOCK_EX | LOCK_NB) && took(fd, LOCK_UN) ? 0 : 1;
	}
	if (strcmp(mode, "child-hold") == 0) {
		int fd = open(argv[2], O_RDWR);

		if (fd < 0 || !took(fd, LOCK_EX))
			return 1;
		write(1, "H", 1);
		return byte_of(0) == 'x' ? 0 : 1;
	}
	if (strcmp(mode, "child-wait") == 0) {
		int fd = open(argv[2], O_RDWR);

		if (fd < 0)
			return 1;
		write(1, "W", 1);
		if (!took(fd, LOCK_EX))
			return 1;
		write(1, "G", 1);
		return 0;
	}
	if (strcmp(mode, "saw") == 0) {
		saw_children();
		say(failures ? "locks: FAILED\n" : "locks: every check held\n");
		return failures ? 1 : 55;
	}
	if (mode[0] != 0) {
		say("locks: FAILED no such mode\n");
		return 1;
	}
	unlink(lock_path);
	descriptions();
	refusals();
	interrupted();
	between_processes();
	waiting_child();
	say(failures ? "locks: FAILED\n" : "locks: every check held\n");
	return failures ? 1 : 55;
}
