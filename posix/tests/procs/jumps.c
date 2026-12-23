/* Handlers that do not return: a `jump-` mode runs one way out of a blocked
 * call and holds what the program owns afterwards. The memory the call named is
 * the program's again as soon as the jump is over, so another function's
 * variables take its place, what the call waited for is made to happen, and
 * they must be as that function left them. What the call waited for is the next
 * call's.
 *
 *   jump-read       a pipe's `read` of 256 bytes, by `siglongjmp`
 *   jump-read-big   the same of 64 KiB, whose request lends two areas
 *   jump-plain      by `longjmp`, with no mask saved
 *   jump-wait       a `waitpid`, whose child then ends
 *   jump-nested     a `read` in a handler that interrupted a `read`: the inner
 *                   handler leaves the inner read alone, and then both
 *   jump-answered   a handler that writes what the read waits for, waits until
 *                   the pipe's server has had it, and jumps
 *   jump-poll       a `poll`, which holds nothing of the kernel's as the
 *                   handler runs
 *   jump-storm      no jump: a `read` that a restarting timer ends again and
 *                   again, the data coming late, is made again each time and
 *                   gets each byte once
 *
 * A signal finds the program in its call or just before it. The interval timer
 * goes on until the jump and each mode is run several times over, so that a
 * jump that keeps the request is met in the call.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <setjmp.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

int jumps_main(const char *mode);

/* In src/main.saw: the handles the process holds, and how many calls a wake
 * could end it has made since the count was begun. */
long handles_now(void);
void count_requests(void);
long requests_made(void);

#define ROUNDS 6
#define SMALL 256
#define BIG 65536
#define MARGIN 512

static int failures;
static jmp_buf plain;
static sigjmp_buf back, inner;
static volatile sig_atomic_t in_call, depth, fires;
static int fds[2], other[2];

static void check(int ok, const char *what)
{
	char line[120];

	if (!ok)
		failures++;
	snprintf(line, sizeof line, "jumps: %s%s\n", ok ? "" : "FAILED ", what);
	write(1, line, strlen(line));
}

static void timer(long usec)
{
	struct itimerval t;

	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = usec;
	t.it_interval.tv_usec = usec;
	setitimer(ITIMER_REAL, &t, 0);
}

static void install(void (*fn)(int), int flags)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = fn;
	sa.sa_flags = flags;
	sigemptyset(&sa.sa_mask);
	sigaction(SIGALRM, &sa, 0);
}

static void quiet(void)
{
	in_call = 0;
	timer(0);
}

/* The pipe's server is done with one request before it takes the next. */
static void settled(int fd)
{
	struct pollfd p = { fd, POLLIN | POLLOUT, 0 };

	poll(&p, 1, 0);
}

static void on_jump(int sig)
{
	(void)sig;
	fires++;
	if (in_call)
		siglongjmp(back, 1);
}

static void on_plain(int sig)
{
	(void)sig;
	if (in_call)
		longjmp(plain, 1);
}

static void on_fill(int sig)
{
	(void)sig;
	/* The first of a round lets the read be made. */
	if (!in_call || ++fires < 2)
		return;
	write(fds[1], "x", 1);
	settled(fds[1]);
	siglongjmp(back, 1);
}

/* The buffer lies well below the frame's top, inside the variables of the
 * function called next, and away from what that function saves. */
static __attribute__((noinline)) void held_read(int fd, size_t len)
{
	volatile char above[MARGIN];
	char buf[len];

	above[0] = 0;
	in_call = 1;
	for (;;)
		read(fd, buf, len);
}

/* Another function's variables, where the read's buffer was: what is written to
 * the pipe must not reach them, and is there for the next read. */
static __attribute__((noinline)) int kept(int wfd, int rfd, size_t len)
{
	volatile char mine[len + 2 * MARGIN];
	static char z[SMALL], got[BIG];
	size_t i, changed = 0;
	ssize_t n;

	for (i = 0; i < sizeof mine; i++)
		mine[i] = 7;
	memset(z, 'Z', sizeof z);
	write(wfd, z, sizeof z);
	settled(wfd);
	for (i = 0; i < sizeof mine; i++)
		changed += mine[i] != 7;
	fcntl(rfd, F_SETFL, O_NONBLOCK);
	n = read(rfd, got, sizeof got);
	fcntl(rfd, F_SETFL, 0);
	if (changed || n != sizeof z) {
		char line[100];

		snprintf(line, sizeof line, "jumps: %d bytes changed, %d read\n", (int)changed, (int)n);
		write(1, line, strlen(line));
	}
	return changed == 0 && n == sizeof z;
}

static void jumped_read(size_t len)
{
	volatile int round, held = 0;

	pipe(fds);
	install(on_jump, 0);
	for (round = 0; round < ROUNDS; round++) {
		if (sigsetjmp(back, 1) == 0) {
			timer(3000);
			held_read(fds[0], len);
		}
		quiet();
		held += kept(fds[1], fds[0], len);
	}
	check(held == ROUNDS, "a read a handler jumped out of keeps nothing");
}

static void jumped_plain(void)
{
	volatile int round, held = 0, blocked = 0;
	sigset_t s;

	pipe(fds);
	install(on_plain, 0);
	for (round = 0; round < ROUNDS; round++) {
		if (setjmp(plain) == 0) {
			timer(3000);
			held_read(fds[0], SMALL);
		}
		quiet();
		sigprocmask(SIG_BLOCK, 0, &s);
		blocked += sigismember(&s, SIGALRM);
		held += kept(fds[1], fds[0], SMALL);
		sigemptyset(&s);
		sigaddset(&s, SIGALRM);
		sigprocmask(SIG_UNBLOCK, &s, 0);
	}
	check(blocked == ROUNDS, "a jump with no mask saved leaves the signal blocked");
	check(held == ROUNDS, "a read it left keeps nothing");
}

static void jumped_wait(void)
{
	char *av[3] = { "/bin/procs", "sig-idle-child", 0 };
	volatile int round, held = 0;
	pid_t kid;
	int st;

	install(on_jump, 0);
	for (round = 0; round < ROUNDS; round++) {
		posix_spawn(&kid, av[0], 0, 0, av, environ);
		if (sigsetjmp(back, 1) == 0) {
			timer(3000);
			in_call = 1;
			for (;;)
				waitpid(kid, &st, 0);
		}
		quiet();
		st = 0;
		kill(kid, SIGKILL);
		held += waitpid(-1, &st, 0) == kid && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL;
	}
	check(held == ROUNDS, "the end of a child is the next wait's");
}

/* The timer's signal is not blocked while its handler runs, so one fires in the
 * read the handler makes. */
static void on_nested(int sig)
{
	(void)sig;
	if (!in_call || ++fires < 2)
		return;
	if (depth == 0) {
		depth = 1;
		if (sigsetjmp(inner, 1) == 0)
			held_read(other[0], SMALL);
		depth = 3;
		in_call = 0;
		timer(0);
		check(kept(other[1], other[0], SMALL), "a read in a handler, jumped out of, keeps nothing");
		write(fds[1], "x", 1);
	} else if (depth == 1) {
		siglongjmp(inner, 1);
	}
}

/* The first makes a read of its own, and the second jumps out of that one and
 * of the read under it. */
static void on_both(int sig)
{
	(void)sig;
	if (!in_call || ++fires < 2)
		return;
	if (depth++ == 0) {
		fires = 0;
		held_read(other[0], SMALL);
	}
	siglongjmp(back, 1);
}

static void nested(void)
{
	volatile int round, held = 0;
	char c = 0;
	ssize_t n;

	pipe(fds);
	pipe(other);
	install(on_nested, SA_RESTART | SA_NODEFER);
	timer(3000);
	in_call = 1;
	n = read(fds[0], &c, 1);
	in_call = 0;
	check(n == 1 && c == 'x', "and the read it interrupted goes on");
	install(on_both, SA_RESTART | SA_NODEFER);
	for (round = 0; round < ROUNDS; round++) {
		depth = 0;
		fires = 0;
		if (sigsetjmp(back, 1) == 0) {
			timer(3000);
			held_read(fds[0], SMALL);
		}
		quiet();
		held += kept(fds[1], fds[0], SMALL) && kept(other[1], other[0], SMALL);
	}
	check(held == ROUNDS, "a jump out of two reads leaves neither");
}

static void answered(void)
{
	volatile int round, held = 0;
	char c;

	pipe(fds);
	install(on_fill, SA_RESTART);
	for (round = 0; round < ROUNDS; round++) {
		fires = 0;
		if (sigsetjmp(back, 1) == 0) {
			timer(3000);
			held_read(fds[0], SMALL);
		}
		quiet();
		c = 0;
		fcntl(fds[0], F_SETFL, O_NONBLOCK);
		held += read(fds[0], &c, 1) == 1 && c == 'x';
		fcntl(fds[0], F_SETFL, 0);
	}
	check(held == ROUNDS, "a byte written in the handler that jumps is the next read's");
}

static volatile sig_atomic_t stay;
static volatile long held_in_handler;

static void on_poll(int sig)
{
	(void)sig;
	if (!in_call || ++fires < 2)
		return;
	held_in_handler = handles_now();
	in_call = 0;
	if (!stay)
		siglongjmp(back, 1);
}

static void polled(void)
{
	volatile int round, held = 0, ended = 0;
	struct pollfd p;
	long before;

	pipe(fds);
	p.fd = fds[0];
	p.events = POLLIN;
	install(on_poll, SA_RESTART);
	before = handles_now();
	for (round = 0; round < ROUNDS; round++) {
		fires = 0;
		held_in_handler = 0;
		stay = round & 1;
		if (sigsetjmp(back, 1) == 0) {
			timer(3000);
			in_call = 1;
			while (in_call)
				ended += poll(&p, 1, -1) == -1 && errno == EINTR;
		}
		quiet();
		held += held_in_handler == before && handles_now() == before;
	}
	check(held == ROUNDS, "a poll has let its requests go as a handler runs");
	check(ended >= ROUNDS / 2, "and is EINTR although the handler restarts calls");
}

#define LATE 60
#define BYTES 5

static volatile sig_atomic_t sent;

/* A byte for each LATE runs, and the storm ends with the last. */
static void on_storm(int sig)
{
	char b = (char)('a' + sent);

	(void)sig;
	if (sent == BYTES || ++fires < LATE * (sent + 1))
		return;
	if (++sent == BYTES)
		timer(0);
	write(fds[1], &b, 1);
}

static void stormed(void)
{
	static const long periods[] = { 1, 20, 1000 };
	char got[BYTES + 1], line[100];
	unsigned k;
	int i, err;
	long made;

	pipe(fds);
	install(on_storm, SA_RESTART);
	count_requests();
	for (k = 0; k < sizeof periods / sizeof periods[0]; k++) {
		memset(got, 0, sizeof got);
		fires = 0;
		sent = 0;
		err = 0;
		made = requests_made();
		timer(periods[k]);
		for (i = 0; i < BYTES && !err; i++)
			if (read(fds[0], got + i, 1) != 1)
				err = errno ? errno : -1;
		made = requests_made() - made - BYTES;
		timer(0);
		snprintf(line, sizeof line, "jumps: a storm of a period of %ld us: %d handlers, %ld requests made again\n",
			 periods[k], (int)fires, made);
		write(1, line, strlen(line));
		check(err != EAGAIN, "no read of the storm is EAGAIN");
		check(err == 0 && !strcmp(got, "abcde"), "a read restarted by a storm gets each byte once, in order");
	}
}

int jumps_main(const char *mode)
{
	if (strcmp(mode, "jump-read") == 0)
		jumped_read(SMALL);
	else if (strcmp(mode, "jump-read-big") == 0)
		jumped_read(BIG);
	else if (strcmp(mode, "jump-plain") == 0)
		jumped_plain();
	else if (strcmp(mode, "jump-wait") == 0)
		jumped_wait();
	else if (strcmp(mode, "jump-nested") == 0)
		nested();
	else if (strcmp(mode, "jump-answered") == 0)
		answered();
	else if (strcmp(mode, "jump-poll") == 0)
		polled();
	else if (strcmp(mode, "jump-storm") == 0)
		stormed();
	else
		check(0, "there is no such mode");
	return failures ? 1 : 55;
}
