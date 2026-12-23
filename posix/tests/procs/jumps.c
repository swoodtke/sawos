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
 *   jump-again      a jump out of a `read`, after which a signal's handler runs
 *                   at the end of a call as before
 *   jump-status     a `waitpid` that is answered as the signal comes: the status
 *                   is in the program's memory when the handler jumps
 *   jump-readv, jump-writev, jump-polls, jump-dir, jump-spawn
 *                   more jumps than the backend's heap would hold if each left
 *                   what the call works with there, and then the call again
 *   jump-refused    no jump: a program that does nothing but make a call that is
 *                   refused, or that has nothing to do, still runs a handler
 *   jump-sleep      a sleep that a signal ends: the time left is written before
 *                   the handler runs, whether it takes long or jumps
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
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;

int jumps_main(const char *mode);

/* In src/main.saw: the handles the process holds, and how many calls a wake
 * could end it has made since the count was begun. */
long handles_now(void);
void count_requests(void);
long requests_made(void);

/* Also there: at the next signal that ends a call already with its server, the
 * byte `go` is written, and nothing more happens until the end of the child
 * `kid` has been given to the wait. `met` counts the times. */
void meet_at_wake(long go, long done, long kid);
long met(void);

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

static volatile sig_atomic_t raised;

static void on_raised(int sig)
{
	(void)sig;
	raised++;
}

static void again(void)
{
	volatile int round, held = 0;

	pipe(fds);
	install(on_jump, 0);
	signal(SIGUSR1, on_raised);
	for (round = 0; round < ROUNDS; round++) {
		if (sigsetjmp(back, 1) == 0) {
			timer(3000);
			held_read(fds[0], SMALL);
		}
		quiet();
		raise(SIGUSR1);
		held += raised == round + 1;
	}
	check(held == ROUNDS, "after a jump out of a read a raised signal's handler runs at once");
}

static void statuses(void)
{
	char *av[3] = { "/bin/procs", "sig-late-ender", 0 };
	posix_spawn_file_actions_t fa;
	static volatile int ended;
	volatile int round, held = 0;
	long before;
	pid_t kid;
	int st;

	pipe(fds);
	install(on_jump, 0);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, fds[0], 0);
	for (round = 0; round < ROUNDS; round++) {
		posix_spawn(&kid, av[0], &fa, 0, av, environ);
		ended = -1;
		before = met();
		meet_at_wake(fds[1], 0, kid);
		/* A signal before the wait is with its server ends it with nothing
		 * asked. */
		while (met() == before) {
			if (sigsetjmp(back, 1) == 0) {
				timer(2000);
				in_call = 1;
				for (;;)
					waitpid(kid, (int *)&ended, 0);
			}
			quiet();
		}
		held += WIFEXITED(ended) && WEXITSTATUS(ended) == 9 && waitpid(kid, &st, 0) == -1 && errno == ECHILD;
	}
	check(held == ROUNDS, "a wait that was answered and jumped out of has left the status");
}

enum call { READV, WRITEV, POLLS, DIR_READ, SPAWN };

#define VECTORS 1000
#define NAMES 9
#define ACTIONS 40

static struct iovec vectors[VECTORS];
static char cells[VECTORS];
static struct pollfd polls[60];
static int dir_fd;
static posix_spawn_file_actions_t closes;

static void prepare(enum call call)
{
	char name[120];
	size_t i;

	pipe(fds);
	for (i = 0; i < VECTORS; i++)
		vectors[i] = (struct iovec){ cells + i, 1 };
	for (i = 0; i < sizeof polls / sizeof polls[0]; i++)
		polls[i] = (struct pollfd){ i ? -1 : fds[0], POLLIN, 0 };
	if (call == WRITEV)
		fcntl(fds[1], F_SETFL, O_NONBLOCK);
	if (call == DIR_READ) {
		mkdir("/tmp/names", 0755);
		for (i = 0; i < NAMES; i++) {
			snprintf(name, sizeof name, "/tmp/names/%0100d", (int)i);
			close(open(name, O_CREAT | O_WRONLY, 0644));
		}
		dir_fd = open("/tmp/names", O_RDONLY | O_DIRECTORY);
	}
	posix_spawn_file_actions_init(&closes);
	for (i = 0; i < ACTIONS; i++)
		posix_spawn_file_actions_addclose(&closes, 50);
}

/* One call, and whether it did what it does when nothing is wrong. */
static int called(enum call call)
{
	static char listing[8192];
	char *av[2] = { "/bin/none", 0 };
	ssize_t n;
	pid_t kid;

	switch (call) {
	case READV:
		return readv(fds[0], vectors, VECTORS) == -1 && errno == EINTR;
	case WRITEV:
		n = writev(fds[1], vectors, VECTORS);
		return n > 0 || (n == -1 && errno == EAGAIN);
	case POLLS:
		return poll(polls, sizeof polls / sizeof polls[0], -1) == -1 && errno == EINTR;
	case DIR_READ:
		lseek(dir_fd, 0, SEEK_SET);
		return syscall(SYS_getdents64, dir_fd, listing, sizeof listing) > 0;
	default:
		return posix_spawn(&kid, av[0], &closes, 0, av, environ) == ENOENT;
	}
}

/* The call with something to do. */
static int works(enum call call)
{
	char *av[4] = { "/bin/procs", "child-exit", "3", 0 };
	char drain[VECTORS];
	ssize_t n, got;
	pid_t kid;
	int st;

	switch (call) {
	case READV:
		/* A pipe's `readv` may answer fewer bytes than there are. */
		write(fds[1], "abcde", 5);
		for (n = 0; n < 5 && (got = readv(fds[0], vectors + n, VECTORS - n)) > 0; n += got)
			;
		return n == 5 && !memcmp(cells, "abcde", 5);
	case WRITEV:
		while (read(fds[0], drain, sizeof drain) == sizeof drain && poll(polls, 1, 0) == 1)
			;
		return writev(fds[1], vectors, VECTORS) == VECTORS;
	case POLLS:
		write(fds[1], "a", 1);
		return poll(polls, sizeof polls / sizeof polls[0], -1) == 1 && polls[0].revents == POLLIN;
	case DIR_READ:
		return called(call);
	default:
		return posix_spawn(&kid, av[0], &closes, 0, av, environ) == 0 && waitpid(kid, &st, 0) == kid
			&& WIFEXITED(st) && WEXITSTATUS(st) == 3;
	}
}

static void many_jumps(enum call call, int times)
{
	volatile int jumps = 0, failed = 0;

	prepare(call);
	install(on_jump, 0);
	while (jumps < times && !failed) {
		if (sigsetjmp(back, 1) == 0) {
			timer(200);
			in_call = 1;
			while (called(call))
				;
			failed = 1;
		} else {
			jumps++;
		}
		quiet();
	}
	if (failed) {
		char line[100];

		snprintf(line, sizeof line, "jumps: after %d jumps: %s\n", (int)jumps, strerror(errno));
		write(1, line, strlen(line));
	}
	check(!failed, "the call was jumped out of again and again");
	check(works(call), "and works");
}

static void on_run(int sig)
{
	(void)sig;
	fires++;
}

/* Nothing but the call is made until the handler has run. */
static void refused(void)
{
	static const struct timespec none = { 0, 0 };
	char c;

	install(on_run, 0);
	timer(1000);
	for (fires = 0; !fires;)
		mremap(cells, 4096, 8192, 0);
	check(1, "a handler runs at the end of an mremap");
	for (fires = 0; !fires;)
		read(0, &c, (size_t)-1);
	check(1, "of a read whose count is refused");
	for (fires = 0; !fires;)
		nanosleep(&none, 0);
	check(1, "and of a sleep of nothing");
	timer(0);
}

static volatile sig_atomic_t stay;

#define SLEEP_NS 400000000LL
#define HANDLER_NS 60000000LL

static struct timespec left;
static volatile long long signal_at;

static long long now_ns(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static void on_sleep(int sig)
{
	(void)sig;
	if (!in_call)
		return;
	in_call = 0;
	signal_at = now_ns();
	if (!stay)
		siglongjmp(back, 1);
	while (now_ns() - signal_at < HANDLER_NS)
		;
}

/* What was left as the handler began is the least the sleep may say: it was
 * worked out before then, and a slow host only makes it more. */
static void slept(void)
{
	const struct timespec whole = { 0, SLEEP_NS };
	volatile int round, written = 0, enough = 0;
	volatile long long from;

	install(on_sleep, 0);
	for (round = 0; round < ROUNDS; round++) {
		stay = round & 1;
		left.tv_sec = -1;
		left.tv_nsec = 0;
		if (sigsetjmp(back, 1) == 0) {
			timer(10000);
			from = now_ns();
			in_call = 1;
			nanosleep(&whole, &left);
		}
		quiet();
		written += left.tv_sec == 0;
		enough += left.tv_sec * 1000000000LL + left.tv_nsec >= SLEEP_NS - (signal_at - from);
	}
	check(written == ROUNDS, "a sleep a signal ends has written the time left as the handler runs");
	check(enough == ROUNDS, "and the handler's time is not slept");
}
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
	else if (strcmp(mode, "jump-again") == 0)
		again();
	else if (strcmp(mode, "jump-status") == 0)
		statuses();
	else if (strcmp(mode, "jump-readv") == 0)
		many_jumps(READV, 20);
	else if (strcmp(mode, "jump-writev") == 0)
		many_jumps(WRITEV, 20);
	else if (strcmp(mode, "jump-polls") == 0)
		many_jumps(POLLS, 200);
	else if (strcmp(mode, "jump-dir") == 0)
		many_jumps(DIR_READ, 200);
	else if (strcmp(mode, "jump-spawn") == 0)
		many_jumps(SPAWN, 100);
	else if (strcmp(mode, "jump-refused") == 0)
		refused();
	else if (strcmp(mode, "jump-sleep") == 0)
		slept();
	else if (strcmp(mode, "jump-storm") == 0)
		stormed();
	else
		check(0, "there is no such mode");
	return failures ? 1 : 55;
}
