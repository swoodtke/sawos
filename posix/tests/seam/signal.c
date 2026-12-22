/* Handlers the backend runs, and what they find and leave: who sent a signal,
 * a read that goes on after one, signals raised while one is handled, a
 * handler that does not return, and a signal that arrives while the interval
 * timer is due again and again.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>
#include "seam.h"

static volatile sig_atomic_t hits;
static volatile sig_atomic_t info_signo, info_pid, info_uid;

static void on_count(int sig)
{
	(void)sig;
	hits++;
}

static void on_info(int sig, siginfo_t *si, void *context)
{
	(void)context;
	info_signo = si->si_signo == sig ? sig : -1;
	info_pid = si->si_pid;
	info_uid = (sig_atomic_t)si->si_uid;
	hits++;
}

static void install(int sig, void (*plain)(int), void (*info)(int, siginfo_t *, void *), int flags, int also)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof sa);
	if (info) {
		sa.sa_sigaction = info;
		flags |= SA_SIGINFO;
	} else {
		sa.sa_handler = plain;
	}
	sa.sa_flags = flags;
	sigemptyset(&sa.sa_mask);
	if (also)
		sigaddset(&sa.sa_mask, also);
	NEED(sigaction(sig, &sa, 0) == 0, "%d: %s", sig, strerror(errno));
}

/* Waits for the handler's own mark, however long it takes. */
static void wait_hits(int least)
{
	while (hits < least)
		usleep(200);
}

static int blocked(int sig)
{
	sigset_t now;

	sigprocmask(SIG_BLOCK, 0, &now);
	return sigismember(&now, sig);
}

/* A child that signals this process once and ends. */
void child_signals_parent(void)
{
	NEED(kill(getppid(), SIGUSR1) == 0, "%s", strerror(errno));
}

void signal_info(void)
{
	pid_t pid, first;
	int st;

	install(SIGUSR1, 0, on_info, 0, 0);
	pid = start("child-signals-parent", 0, 0, 0, 0);
	wait_hits(1);
	CHECK(info_signo == SIGUSR1 && info_pid == pid && info_uid == 0, "signal %d from %d of user %d, not %d",
	      info_signo, info_pid, info_uid, (int)pid);
	st = finish(pid);
	CHECK(exited(st, 0), "%s", status_text(st));

	/* A child's end is a signal from the child. The first child's may still
	 * be on its way. */
	first = pid;
	signal(SIGUSR1, SIG_IGN);
	install(SIGCHLD, 0, on_info, 0, 0);
	pid = start("child-signals-parent", 0, 0, 0, 0);
	while (info_signo != SIGCHLD || info_pid == first)
		usleep(200);
	CHECK(info_pid == pid, "SIGCHLD from %d, not %d", info_pid, (int)pid);
	finish(pid);
}

#define TURNS 40

/* Where the handler of signal_restart says it ran. */
static int ran_fd;

static void on_restart(int sig)
{
	(void)sig;
	hits++;
	write(ran_fd, "h", 1);
}

/* The writer of signal_restart: each line comes in two writes with a signal
 * between them, and the second waits until the signal's handler has run (fd
 * 0 says so). So the reader has nothing to read when the handler runs: a read
 * it cuts short has no answer to give in place of an error. */
void child_restart_writer(void)
{
	int i;

	for (i = 0; i < TURNS; i++) {
		char line[20];

		snprintf(line, sizeof line, "line %d\n", i);
		NEED(write(1, line, 3) == 3, "%s", strerror(errno));
		NEED(kill(getppid(), SIGUSR1) == 0, "%s", strerror(errno));
		take_byte(0, 'h');
		NEED(write(1, line + 3, strlen(line) - 3) > 0, "%s", strerror(errno));
	}
}

/* Lines read through stdio while signals arrive: with SA_RESTART no read is
 * cut short, wherever each signal finds the reader. */
void signal_restart(void)
{
	posix_spawn_file_actions_t fa;
	char line[40], want[40];
	int p[2], ran[2], i, st = 0;
	pid_t pid, r;
	FILE *f;

	make_pipe(p);
	make_pipe(ran);
	ran_fd = ran[1];
	install(SIGUSR1, on_restart, 0, SA_RESTART, 0);
	install(SIGCHLD, on_count, 0, SA_RESTART, 0);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	posix_spawn_file_actions_adddup2(&fa, ran[0], 0);
	pid = start("child-restart-writer", 0, 0, &fa, 0);
	posix_spawn_file_actions_destroy(&fa);
	close(p[1]);
	close(ran[0]);
	f = fdopen(p[0], "r");
	NEED(f, "%s", strerror(errno));
	for (i = 0; i < TURNS; i++) {
		snprintf(want, sizeof want, "line %d\n", i);
		NEED(fgets(line, sizeof line, f), "line %d: eof %d, error %d: %s", i, feof(f), ferror(f),
		     strerror(errno));
		CHECK(!strcmp(line, want), "%s, not %s", line, want);
	}
	CHECK(!fgets(line, sizeof line, f) && feof(f), "error %d: %s", ferror(f), strerror(errno));
	fclose(f);
	r = waitpid(pid, &st, 0);
	CHECK(r == pid && exited(st, 0), "%d, %s: %s", (int)r, status_text(st), strerror(errno));
	CHECK(hits >= TURNS, "%d handlers ran for %d lines", hits, TURNS);
	close(ran[1]);
}

/* What the nesting handlers did: a digit as each begins and `.` as it
 * ends. */
static char trace[40];
static volatile int traced;
static volatile int raises;

static void mark(char c)
{
	if (traced < (int)sizeof trace - 1)
		trace[traced++] = c;
}

static void on_trace(int sig)
{
	mark(sig == SIGUSR1 ? '1' : '2');
	if (sig == SIGUSR1 && raises > 0) {
		raises--;
		raise(SIGUSR2);
		mark(',');
		raise(SIGUSR1);
	}
	mark('.');
}

static void hold_trace(const char *what, const char *want)
{
	memset(trace, 0, sizeof trace);
	traced = 0;
	raises = 1;
	raise(SIGUSR1);
	CHECK(!strcmp(trace, want), "%s: %s, not %s", what, trace, want);
	CHECK(!blocked(SIGUSR1) && !blocked(SIGUSR2), "%s: blocked after: %d %d", what, blocked(SIGUSR1),
	      blocked(SIGUSR2));
}

/* A signal raised in a handler runs there and then, unless the handler's mask
 * or its own signal keeps it, and then as the handler returns. */
void signal_nesting(void)
{
	install(SIGUSR2, on_trace, 0, 0, 0);
	install(SIGUSR1, on_trace, 0, 0, 0);
	hold_trace("no mask", "12.,.1.");
	install(SIGUSR1, on_trace, 0, SA_NODEFER, 0);
	hold_trace("SA_NODEFER", "12.,1..");
	install(SIGUSR1, on_trace, 0, SA_NODEFER, SIGUSR2);
	memset(trace, 0, sizeof trace);
	traced = 0;
	raises = 1;
	raise(SIGUSR1);
	CHECK(!strcmp(trace, "1,1..2."), "a mask of the other: %s", trace);
}

static sigjmp_buf back;

static void on_jump(int sig)
{
	hits++;
	siglongjmp(back, sig);
}

/* Whether the read to be jumped out of is the next call the program makes. */
static volatile sig_atomic_t in_read;

/* A timer that fires before the read is left to fire again. */
static void on_jump_read(int sig)
{
	if (in_read)
		siglongjmp(back, sig);
}

static void timer_every(long usec)
{
	struct itimerval t;

	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = usec;
	t.it_interval.tv_usec = usec;
	NEED(setitimer(ITIMER_REAL, &t, 0) == 0, "%s", strerror(errno));
}

/* A handler that jumps away puts the mask back as sigsetjmp saw it. */
void signal_jump(void)
{
	volatile int round;
	int sig;

	install(SIGUSR1, on_jump, 0, 0, 0);
	for (round = 0; round < 3; round++) {
		sig = sigsetjmp(back, 1);
		if (sig == 0) {
			raise(SIGUSR1);
			CHECK(0, "round %d: raise returned", round);
		}
		CHECK(sig == SIGUSR1 && hits == round + 1, "round %d: signal %d, %d handled", round, sig, hits);
		CHECK(!blocked(SIGUSR1), "round %d: SIGUSR1 stays blocked", round);
	}
}

/* A read a handler jumped out of keeps nothing: a byte written after is the
 * next read's, and is not put into the memory the first one named. Both reads
 * name `c`, which each round empties, so a next read that answers nothing and
 * leaves a byte there shows the first one's.
 */
void signal_jump_read(void)
{
	volatile int round;
	int p[2], sig;

	make_pipe(p);
	install(SIGALRM, on_jump_read, 0, 0, 0);
	for (round = 0; round < 3; round++) {
		ssize_t n;
		char c = 0;

		sig = sigsetjmp(back, 1);
		if (sig == 0) {
			timer_every(3000);
			in_read = 1;
			for (;;) {
				n = read(p[0], &c, 1);
				in_read = 0;
				CHECK(n < 0, "round %d: a read of nothing is %d", round, (int)n);
				in_read = 1;
			}
		}
		in_read = 0;
		signal(SIGALRM, SIG_IGN);
		setitimer(ITIMER_REAL, &(struct itimerval){ 0 }, 0);
		install(SIGALRM, on_jump_read, 0, 0, 0);
		CHECK(sig == SIGALRM, "round %d: signal %d", round, sig);
		give_byte(p[1], (char)('a' + round));
		fcntl(p[0], F_SETFL, O_NONBLOCK);
		n = read(p[0], &c, 1);
		CHECK(n == 1 && c == 'a' + round, "round %d: %d, %d: %s", round, (int)n, c, strerror(errno));
		fcntl(p[0], F_SETFL, 0);
	}
	close(p[0]);
	close(p[1]);
}

/* The child of signal_starved: its interval timer is the shortest there is,
 * so on all but a very fast machine it is due again before its last expiry
 * has been taken, and nothing is to be done for one. */
void child_starved(void)
{
	struct itimerval t;

	signal(SIGALRM, SIG_IGN);
	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 1;
	t.it_interval.tv_usec = 1;
	NEED(setitimer(ITIMER_REAL, &t, 0) == 0, "%s", strerror(errno));
	give_byte(1, 'r');
	for (;;)
		pause();
}

/* A signal from another process is taken although the timer is due again
 * whenever the process looks for one. */
void signal_starved(void)
{
	posix_spawn_file_actions_t fa;
	int p[2], st;
	pid_t pid;

	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	pid = start("child-starved", 0, 0, &fa, 0);
	posix_spawn_file_actions_destroy(&fa);
	close(p[1]);
	take_byte(p[0], 'r');
	CHECK(kill(pid, SIGTERM) == 0, "%s", strerror(errno));
	st = finish(pid);
	CHECK(killed(st, SIGTERM), "%s", status_text(st));
	close(p[0]);
}
