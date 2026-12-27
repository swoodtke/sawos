/* The backend's signals through musl, in the modes `main.c` hands to
 * `signals_main`: `sig-` and the name of what it does.
 *
 *   sig-raise        a caught signal raised runs its handler before `raise`
 *                    returns, a blocked one at the unblock; what a handler is
 *                    given (`si_signo`, `si_pid`, the mask it runs under), an
 *                    action read back, an ignored signal and one reset to the
 *                    default by `SA_RESETHAND`
 *   sig-abort        `abort` with a `SIGABRT` handler that returns still ends
 *                    the process killed by `SIGABRT`
 *   sig-term         a blocked `SIGTERM` raised ends the process at the
 *                    unblock, killed by `SIGTERM`
 *   sig-kill-self    `kill` of the caller's own pid reaches the handler, and
 *                    a thousand of them each run it before they return
 *   sig-kill-group   `kill` of the caller's group (0, `-pgid`) and `killpg`
 *                    run the handler of the caller, a member of it, before
 *                    they return, a thousand times each
 *   sig-restart,     a handler that ends a blocked `read`: with `SA_RESTART`
 *   sig-norestart    the read goes on and gets what the handler wrote, without
 *                    it the read is `EINTR`
 *   sig-answer-wait, a handler without `SA_RESTART` that does what the call it
 *   sig-answer-read  ended waits for, a child's end or a pipe's byte: the call
 *                    is `EINTR` and the next one gets it
 *   sig-late-wait,   an answer that comes when a signal has ended the call and
 *   sig-late-read    no handler has run: it is the call's
 *   sig-after-wait,  the same with the program doing it after the call: the
 *   sig-after-read   call is `EINTR` and the next one gets it
 *   sig-restart-wait a handler with `SA_RESTART` that ends the child waited for
 *   sig-alarm        the interval timer: its value checks, `alarm`, a one-shot
 *                    and an interval, a sleep and a pause that a signal ends
 *   sig-race-disarm, a timeout that expired without the signal thread having
 *   sig-race-rearm   run is kept by the disarm or the re-arm: one handler run
 *   sig-storm        a storm of signals from another process against a loop
 *                    that blocks, unblocks and installs handlers
 *   sig-exec         the pending set, the blocked set and the timer an exec
 *                    carries
 *
 * Each line is "signals: WHAT", or "signals: FAILED WHAT" when the check did
 * not hold, and a mode that ends by itself exits 55 only when every check
 * held. No check asserts how long anything took: what waits for a signal waits
 * for the handler's own mark.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <spawn.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;

int signals_main(const char *mode, int argc, char **argv);

static int failures;
static char *self = "/bin/procs";

static volatile sig_atomic_t hits;
static volatile sig_atomic_t hits_other;
static volatile sig_atomic_t last_signo;
static volatile sig_atomic_t last_pid;
static volatile sig_atomic_t seen_blocked;
static volatile sig_atomic_t violation;
static volatile sig_atomic_t window;
static volatile sig_atomic_t finished;
static int pipe_fds[2];

static void say(const char *s)
{
	write(1, s, strlen(s));
}

static void check(int ok, const char *what)
{
	char line[100];
	size_t n = 0;
	const char *head = ok ? "signals: " : "signals: FAILED ";

	if (!ok)
		failures++;
	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

static void nap(long usec)
{
	struct timespec ts = { 0, usec * 1000 };

	nanosleep(&ts, 0);
}

/* Wait for the handler's own mark: a loop of short sleeps, which a handler
 * ends early and which no time bounds. */
static void wait_for(volatile sig_atomic_t *mark, int at_least)
{
	while (*mark < at_least)
		nap(200);
}

static void on_signal(int sig)
{
	hits++;
	last_signo = sig;
}

static void on_other(int sig)
{
	hits_other++;
	last_signo = sig;
}

/* A handler that reads the blocked set its ucontext holds, and leaves another
 * in it. */
static void on_context(int sig, siginfo_t *si, void *ctx)
{
	ucontext_t *uc = ctx;

	(void)sig;
	(void)si;
	hits++;
	seen_blocked = (sigismember(&uc->uc_sigmask, SIGUSR1) ? 1 : 0) | (sigismember(&uc->uc_sigmask, SIGUSR2) ? 2 : 0);
	sigdelset(&uc->uc_sigmask, SIGUSR2);
}

static void on_info(int sig, siginfo_t *si, void *uc)
{
	(void)uc;
	(void)sig;
	hits++;
	last_signo = si->si_signo + (sig - sig);
	last_pid = si->si_pid;
}

/* A handler that notes whether two signals are blocked while it runs. */
static void on_mask(int sig)
{
	sigset_t cur;

	(void)sig;
	sigprocmask(SIG_BLOCK, 0, &cur);
	seen_blocked = (sigismember(&cur, SIGUSR1) ? 1 : 0) | (sigismember(&cur, SIGUSR2) ? 2 : 0);
	hits++;
}

/* The handler of a signal that must not run while it is blocked. */
static void on_storm(int sig)
{
	(void)sig;
	if (window)
		violation = 1;
	hits++;
}

static void on_storm_other(int sig)
{
	(void)sig;
	if (window)
		violation = 1;
	hits_other++;
}

static void on_last(int sig)
{
	(void)sig;
	finished = 1;
}

static int install(int sig, void (*fn)(int), int flags)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = fn;
	sa.sa_flags = flags;
	sigemptyset(&sa.sa_mask);
	return sigaction(sig, &sa, 0);
}

static int install_info(int sig, int flags)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof sa);
	sa.sa_sigaction = on_info;
	sa.sa_flags = SA_SIGINFO | flags;
	sigemptyset(&sa.sa_mask);
	return sigaction(sig, &sa, 0);
}

static void block(int sig)
{
	sigset_t s;

	sigemptyset(&s);
	sigaddset(&s, sig);
	sigprocmask(SIG_BLOCK, &s, 0);
}

static void unblock(int sig)
{
	sigset_t s;

	sigemptyset(&s);
	sigaddset(&s, sig);
	sigprocmask(SIG_UNBLOCK, &s, 0);
}

static int is_blocked(int sig)
{
	sigset_t cur;

	sigprocmask(SIG_BLOCK, 0, &cur);
	return sigismember(&cur, sig);
}

static void reset(void)
{
	hits = 0;
	hits_other = 0;
	last_signo = 0;
	last_pid = 0;
	seen_blocked = 0;
}

/* Arm a one-shot SIGALRM so that it ends the call the program makes next.
 * A handler runs on this thread at the end of the first core call after the
 * signal arrives, so a timer that fires before that call runs it in an
 * earlier one, which is the arming's own: `hits` then says it already ran.
 * That attempt is undone by `undo` (which may be null) and made again with a
 * longer delay, until the timer is armed and nothing has run. Nothing between
 * this return and the call may enter the core. A timer that fires after the
 * return leaves a wake latched for the call, which it ends as one that arrives
 * in it does, so a slow host only costs attempts. Answers whether the
 * setitimer of the attempt that stood succeeded. */
static int arm_for_next_call(long usec, void (*undo)(void))
{
	struct itimerval t;
	int armed;

	for (;;) {
		reset();
		memset(&t, 0, sizeof t);
		t.it_value.tv_sec = usec / 1000000;
		t.it_value.tv_usec = usec % 1000000;
		armed = setitimer(ITIMER_REAL, &t, 0) == 0;
		if (hits == 0)
			return armed;
		if (undo)
			undo();
		usec *= 2;
	}
}

static void raising(void)
{
	struct sigaction sa, old;
	sigset_t both;
	int ok;

	check(install(SIGUSR1, on_signal, 0) == 0, "a handler is installed");
	reset();
	raise(SIGUSR1);
	check(hits == 1 && last_signo == SIGUSR1, "a caught signal raised ran its handler before raise returned");

	block(SIGUSR1);
	reset();
	raise(SIGUSR1);
	check(hits == 0, "a blocked signal raised did not run");
	unblock(SIGUSR1);
	check(hits == 1, "and ran at the unblock");
	raise(SIGUSR1);
	check(hits == 2, "a signal raised after it ran once runs again");

	check(install_info(SIGUSR2, 0) == 0, "an SA_SIGINFO handler is installed");
	reset();
	raise(SIGUSR2);
	check(last_signo == SIGUSR2 && last_pid == getpid(), "it is given si_signo and the sender's pid");

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = on_mask;
	sigemptyset(&sa.sa_mask);
	sigaddset(&sa.sa_mask, SIGUSR2);
	check(sigaction(SIGUSR1, &sa, 0) == 0, "a handler with a mask is installed");
	reset();
	raise(SIGUSR1);
	check(hits == 1 && seen_blocked == 3, "the signal and the action's mask are blocked while it runs");
	check(!is_blocked(SIGUSR1) && !is_blocked(SIGUSR2), "and not after");

	memset(&sa, 0, sizeof sa);
	sa.sa_sigaction = on_context;
	sa.sa_flags = SA_SIGINFO;
	sigemptyset(&sa.sa_mask);
	sigaction(SIGUSR1, &sa, 0);
	block(SIGUSR2);
	reset();
	raise(SIGUSR1);
	check(hits == 1 && seen_blocked == 2, "the handler's ucontext holds the set blocked before it ran");
	check(!is_blocked(SIGUSR2), "and the mask it leaves in the ucontext is the one that stands");

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = on_signal;
	sa.sa_flags = SA_RESTART | SA_NODEFER;
	sigemptyset(&sa.sa_mask);
	sigaddset(&sa.sa_mask, SIGUSR2);
	sigaction(SIGUSR1, &sa, 0);
	memset(&old, 0, sizeof old);
	ok = sigaction(SIGUSR1, 0, &old) == 0 && old.sa_handler == on_signal &&
	     (old.sa_flags & (SA_RESTART | SA_NODEFER | SA_SIGINFO)) == (SA_RESTART | SA_NODEFER) &&
	     sigismember(&old.sa_mask, SIGUSR2) == 1;
	check(ok, "an action reads back as it was installed");

	sa.sa_flags = SA_RESETHAND;
	sigaction(SIGUSR1, &sa, 0);
	reset();
	raise(SIGUSR1);
	sigaction(SIGUSR1, 0, &old);
	check(hits == 1 && old.sa_handler == SIG_DFL, "SA_RESETHAND restores the default at the handler");

	check(signal(SIGUSR1, SIG_IGN) != SIG_ERR, "a signal is ignored");
	reset();
	raise(SIGUSR1);
	check(hits == 0, "an ignored signal raised runs nothing");
	sigaction(SIGUSR1, 0, &old);
	check(old.sa_handler == SIG_IGN, "and is read back as ignored");

	check(install(SIGKILL, on_signal, 0) == -1 && errno == EINVAL, "SIGKILL cannot be caught");
	check(sigaction(SIGSTOP, &sa, 0) == -1 && errno == EINVAL, "nor SIGSTOP");
	sigfillset(&both);
	sigprocmask(SIG_SETMASK, &both, 0);
	check(!is_blocked(SIGKILL) && !is_blocked(SIGSTOP) && is_blocked(SIGUSR1),
	      "a full mask holds neither of them");
	sigemptyset(&both);
	sigprocmask(SIG_SETMASK, &both, 0);
}

static void on_abort(int sig)
{
	(void)sig;
	say("signals: the SIGABRT handler returned\n");
}

static void aborting(void)
{
	install(SIGABRT, on_abort, 0);
	say("signals: abort with a SIGABRT handler that returns\n");
	abort();
	say("signals: FAILED the process was not ended\n");
}

static void terminating(void)
{
	block(SIGTERM);
	raise(SIGTERM);
	say("signals: SIGTERM raised while blocked is pending\n");
	unblock(SIGTERM);
	say("signals: FAILED the process was not ended\n");
}

static void killing_self(void)
{
	int i;

	check(install_info(SIGUSR1, 0) == 0, "an SA_SIGINFO handler is installed");
	reset();
	check(kill(getpid(), SIGUSR1) == 0, "kill of the caller's own pid");
	wait_for(&hits, 1);
	check(hits >= 1 && last_signo == SIGUSR1 && last_pid == getpid(),
	      "the handler ran, with the sender's pid");
	check(kill(getpid(), SIGKILL + 100) == -1 && errno == EINVAL, "a signal past the last is EINVAL");
	check(install(SIGUSR2, on_other, 0) == 0, "a plain handler is installed");
	hits_other = 0;
	for (i = 0; i < 1000; i++) {
		if (kill(getpid(), SIGUSR2) != 0 || hits_other != i + 1)
			break;
	}
	check(i == 1000, "each of a thousand kills of its own pid ran the handler before it returned");
}

/* A handler counted just after each call of a thousand: the caller is in its
 * group, so it is among those signalled, and the call has not returned until
 * its copy has run. */
static void sending_group(void)
{
	int i;
	int round;
	pid_t group;

	check(setpgid(0, 0) == 0, "the process leads a group of its own");
	group = getpgrp();
	check(install(SIGUSR2, on_other, 0) == 0, "a plain handler is installed");
	hits_other = 0;
	for (round = 0; round < 3; round++) {
		for (i = 0; i < 1000; i++) {
			int done;

			if (round == 0)
				done = kill(0, SIGUSR2);
			else if (round == 1)
				done = kill(-group, SIGUSR2);
			else
				done = killpg(group, SIGUSR2);
			if (done != 0 || hits_other != round * 1000 + i + 1)
				break;
		}
		check(i == 1000, round == 0 ? "each of a thousand kills of group 0 ran the handler before it returned"
		      : round == 1 ? "each of a thousand kills of -pgid ran the handler before it returned"
		      : "each of a thousand killpg calls ran the handler before it returned");
	}
}

/* The handler of the read cases: it writes the byte the read waits for. */
static void on_alarm_write(int sig)
{
	(void)sig;
	hits++;
	write(pipe_fds[1], "x", 1);
}

/* The byte an early handler of the restart case left in the pipe. */
static void drain_byte(void)
{
	char c;

	read(pipe_fds[0], &c, 1);
}

static void restarting(int restart)
{
	char c = 0;
	ssize_t n;
	int err;
	int h;
	int armed;

	check(pipe(pipe_fds) == 0, "a pipe");
	check(install(SIGALRM, restart ? on_alarm_write : on_signal, restart ? SA_RESTART : 0) == 0,
	      "a SIGALRM handler is installed");
	armed = arm_for_next_call(5000, restart ? drain_byte : 0);
	n = read(pipe_fds[0], &c, 1);
	err = errno;
	h = hits;
	check(armed, "a timer is armed");
	if (restart) {
		check(n == 1 && c == 'x' && h == 1, "a read the handler ended with SA_RESTART went on and got the byte");
	} else {
		check(n == -1 && err == EINTR && h == 1, "a read the handler ended without SA_RESTART is EINTR");
		write(pipe_fds[1], "y", 1);
		n = read(pipe_fds[0], &c, 1);
		check(n == 1 && c == 'y', "and the server holds no read for it: a byte written next is the next read's");
	}
}

static pid_t kid;
static volatile sig_atomic_t in_call;

/* End the child. A handler that runs before the call is made does nothing, and
 * the arming is made again. */
static void on_alarm_end(int sig)
{
	(void)sig;
	hits++;
	if (!in_call)
		return;
	kill(kid, SIGKILL);
}

/* Write the byte and wait until the pipe's server has had it, which would give
 * it to a read that is still held: the server is done with one request before
 * it takes the next, which the poll is. */
static void on_alarm_fill(int sig)
{
	struct pollfd p = { pipe_fds[1], POLLOUT, 0 };

	(void)sig;
	hits++;
	if (!in_call)
		return;
	write(pipe_fds[1], "x", 1);
	poll(&p, 1, 0);
}

static void spawn_kid(void)
{
	char *av[3] = { self, "sig-idle-child", 0 };

	check(posix_spawn(&kid, self, 0, 0, av, environ) == 0, "a child that never ends is spawned");
}

/* `waitpid` of the child, ended by the handler, which has ended the child
 * unless `after`: the program does then. */
static void answering_wait(int flags, int after)
{
	int st = 0, armed, err, h;
	pid_t n;

	spawn_kid();
	check(install(SIGALRM, after ? on_signal : on_alarm_end, flags) == 0, "a SIGALRM handler is installed");
	in_call = 0;
	armed = arm_for_next_call(5000, 0);
	in_call = 1;
	n = waitpid(kid, &st, 0);
	err = errno;
	h = hits;
	in_call = 0;
	check(armed, "a timer is armed");
	if (after || !flags) {
		check(n == -1 && err == EINTR && h == 1, "a wait the handler ended is EINTR");
		if (after)
			kill(kid, SIGKILL);
		n = waitpid(kid, &st, 0);
		check(n == kid && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL, "and the next wait gets the child's status");
	} else {
		check(n == kid && h == 1 && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL,
		      "a wait restarted after the handler ended the child gets its status");
	}
	check(waitpid(kid, &st, 0) == -1 && errno == ECHILD, "which is given once");
}

/* The same for a read of a pipe. */
static void answering_read(int after)
{
	char c = 0;
	int armed, err, h;
	ssize_t n;

	check(pipe(pipe_fds) == 0, "a pipe");
	check(install(SIGALRM, after ? on_signal : on_alarm_fill, 0) == 0, "a SIGALRM handler is installed");
	in_call = 0;
	armed = arm_for_next_call(5000, 0);
	in_call = 1;
	n = read(pipe_fds[0], &c, 1);
	err = errno;
	h = hits;
	in_call = 0;
	check(armed, "a timer is armed");
	check(n == -1 && err == EINTR && h == 1, "a read the handler ended is EINTR");
	if (after)
		write(pipe_fds[1], "x", 1);
	n = read(pipe_fds[0], &c, 1);
	check(n == 1 && c == 'x', "and the next read gets the byte");
	fcntl(pipe_fds[0], F_SETFL, O_NONBLOCK);
	check(read(pipe_fds[0], &c, 1) == -1 && errno == EAGAIN, "which is given once");
}

/* In src/main.saw: at the next wake that ends a call whose request is with its
 * server, the byte `go` is written and nothing more happens until the child has
 * said it is done (fd `done`), or, for a `kid`, until its end has been given to
 * the wait. `met` counts the times. */
void meet_at_wake(long go, long done, long kid);
long met(void);

#define LATE_ROUNDS 4

/* The other side of the late modes. Told to go (fd 0), it does what its parent's
 * call waits for: it writes the byte (fd 1) and says so (fd 2), or ends. */
static void late_child(int writes)
{
	char c;

	while (read(0, &c, 1) == 1) {
		if (!writes)
			_exit(9);
		write(1, "x", 1);
		write(2, "d", 1);
	}
	_exit(1);
}

static void spawn_late(char *mode, int *go, int *data, int *done)
{
	char *av[3] = { self, mode, 0 };
	posix_spawn_file_actions_t fa;

	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, go[0], 0);
	posix_spawn_file_actions_adddup2(&fa, data[1], 1);
	posix_spawn_file_actions_adddup2(&fa, done[1], 2);
	posix_spawn(&kid, self, &fa, 0, av, environ);
	posix_spawn_file_actions_destroy(&fa);
}

static void cloexec_pipe(int *p)
{
	pipe2(p, O_CLOEXEC);
}

static void every(long usec)
{
	setitimer(ITIMER_REAL, &(struct itimerval){ .it_value.tv_usec = usec, .it_interval.tv_usec = usec }, 0);
}

/* A signal has ended the read, and the byte comes before a handler runs: it is
 * the read's. A signal that comes before the read is with the server ends it
 * with nothing asked, and it is made again. */
static void late_read(void)
{
	int go[2], done[2], round, once = 0;
	long before;
	char c;
	ssize_t n;

	cloexec_pipe(go);
	cloexec_pipe(pipe_fds);
	cloexec_pipe(done);
	install(SIGALRM, on_signal, 0);
	spawn_late("sig-late-writer", go, pipe_fds, done);
	for (round = 0; round < LATE_ROUNDS; round++) {
		before = met();
		meet_at_wake(go[1], done[0], 0);
		reset();
		every(2000);
		c = 0;
		do
			n = read(pipe_fds[0], &c, 1);
		while (n == -1 && errno == EINTR && met() == before);
		every(0);
		fcntl(pipe_fds[0], F_SETFL, O_NONBLOCK);
		once += n == 1 && c == 'x' && met() == before + 1 && hits > 0 && read(pipe_fds[0], &c, 1) == -1;
		fcntl(pipe_fds[0], F_SETFL, 0);
	}
	check(once == LATE_ROUNDS, "a byte that comes with a signal is the read's it ended");
}

static void late_wait(void)
{
	int go[2], done[2], round, once = 0, st;
	long before;
	pid_t n;

	cloexec_pipe(go);
	cloexec_pipe(pipe_fds);
	cloexec_pipe(done);
	install(SIGALRM, on_signal, 0);
	for (round = 0; round < LATE_ROUNDS; round++) {
		spawn_late("sig-late-ender", go, pipe_fds, done);
		before = met();
		meet_at_wake(go[1], 0, kid);
		reset();
		every(2000);
		st = 0;
		do
			n = waitpid(kid, &st, 0);
		while (n == -1 && errno == EINTR && met() == before);
		every(0);
		once += n == kid && WIFEXITED(st) && WEXITSTATUS(st) == 9 && met() == before + 1 && hits > 0
			&& waitpid(kid, &st, 0) == -1;
	}
	check(once == LATE_ROUNDS, "a child's end that comes with a signal is the wait's it ended");
}

static void alarms(void)
{
	struct itimerval t, old;
	struct timespec req = { 100, 0 }, rem = { 0, 0 };
	unsigned left;
	int err;
	int armed;

	check(install(SIGALRM, on_signal, 0) == 0, "a SIGALRM handler is installed");
	reset();

	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 1000000;
	check(setitimer(ITIMER_REAL, &t, 0) == -1 && errno == EINVAL, "a tv_usec of a million is EINVAL");
	t.it_value.tv_usec = -1;
	check(setitimer(ITIMER_REAL, &t, 0) == -1 && errno == EINVAL, "a negative tv_usec is EINVAL");
	memset(&t, 0, sizeof t);
	t.it_value.tv_sec = -1;
	check(setitimer(ITIMER_REAL, &t, 0) == -1 && errno == EINVAL, "a negative tv_sec is EINVAL");
	memset(&t, 0, sizeof t);
	t.it_interval.tv_usec = 1000000;
	check(setitimer(ITIMER_REAL, &t, 0) == -1 && errno == EINVAL, "the interval is held to the same bounds");
	memset(&t, 0, sizeof t);
	t.it_value.tv_sec = 1;
	check(setitimer(ITIMER_VIRTUAL, &t, 0) == -1 && errno == EINVAL, "ITIMER_VIRTUAL is EINVAL");
	check(setitimer(ITIMER_PROF, &t, 0) == -1 && errno == EINVAL, "and ITIMER_PROF");
	check(getitimer(ITIMER_REAL, &old) == 0 && old.it_value.tv_sec == 0 && old.it_value.tv_usec == 0,
	      "after the refusals no timer is armed");

	memset(&t, 0, sizeof t);
	t.it_value.tv_sec = 0x7fffffffffffffffL;
	check(setitimer(ITIMER_REAL, &t, 0) == 0, "a time too long for the clock is accepted");
	setitimer(ITIMER_REAL, &(struct itimerval){ 0 }, 0);

	check(alarm(100000) == 0, "alarm arms a timer and answers no time left");
	left = alarm(0);
	check(left >= 1 && left <= 100000, "alarm(0) answers the seconds left, rounded up");
	check(alarm(0) == 0, "and a second alarm(0) answers none");
	check(hits == 0, "a timer disarmed in time raised nothing");

	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 1000;
	setitimer(ITIMER_REAL, &t, 0);
	wait_for(&hits, 1);
	check(hits == 1 && last_signo == SIGALRM, "a one-shot raised SIGALRM");
	getitimer(ITIMER_REAL, &old);
	check(old.it_value.tv_sec == 0 && old.it_value.tv_usec == 0, "and has no time left");

	reset();
	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 2000;
	t.it_interval.tv_usec = 5000;
	setitimer(ITIMER_REAL, &t, 0);
	getitimer(ITIMER_REAL, &old);
	check(old.it_interval.tv_sec == 0 && old.it_interval.tv_usec == 5000, "an interval is read back");
	wait_for(&hits, 2);
	check(hits >= 2, "an interval timer raised SIGALRM again");
	memset(&t, 0, sizeof t);
	check(setitimer(ITIMER_REAL, &t, &old) == 0 && old.it_interval.tv_usec == 5000,
	      "setitimer answers the timer it replaced");
	/* A fire is owned by the wait that took it, in which case the
	 * signal thread is in that turn and finishes it before its next
	 * wait, or by the disarm, which cleared it and raised it on this
	 * thread. A signal posted now goes through the pipe, which that
	 * next wait reads: when its handler has run, every fire the timer
	 * had is raised and run. */
	install(SIGUSR2, on_other, 0);
	hits_other = 0;
	kill(getpid(), SIGUSR2);
	wait_for(&hits_other, 1);
	reset();
	nap(5000);
	check(hits == 0, "a disarmed interval timer raises nothing");

	armed = arm_for_next_call(2000, 0);
	err = nanosleep(&req, &rem);
	check(armed && err == -1 && errno == EINTR && hits == 1 && rem.tv_sec <= 100 && rem.tv_sec >= 0,
	      "a sleep a signal ended is EINTR with the time left");

	armed = arm_for_next_call(2000, 0);
	err = pause();
	check(armed && err == -1 && errno == EINTR && hits == 1, "a pause a signal ended is EINTR");

	armed = arm_for_next_call(2000, 0);
	left = sleep(1000);
	check(armed && left > 0 && left <= 1000 && hits == 1, "sleep answers the seconds a signal cut off");

	reset();
	block(SIGALRM);
	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 2000;
	setitimer(ITIMER_REAL, &t, 0);
	/* Long enough that the timer has usually fired; a host that stalls the
	 * signal thread only leaves the signal not yet raised, and nothing is
	 * asserted of how soon it runs after the unblock. */
	nap(10000);
	check(hits == 0, "a blocked SIGALRM waits");
	unblock(SIGALRM);
	wait_for(&hits, 1);
	check(hits == 1, "and runs at the unblock");
}

/* A timeout that expired while the main thread never let the signal thread
 * run is the disarm's or the re-arm's to raise, and runs once. The wait for
 * it is a spin on the clock, which no signal ends and which asserts nothing
 * about its length. */
static void racing(int rearm)
{
	struct itimerval t;
	struct timespec a, b;

	check(install(SIGALRM, on_signal, 0) == 0, "a SIGALRM handler is installed");
	reset();
	memset(&t, 0, sizeof t);
	t.it_value.tv_usec = 2000;
	setitimer(ITIMER_REAL, &t, 0);
	clock_gettime(CLOCK_MONOTONIC, &a);
	do {
		clock_gettime(CLOCK_MONOTONIC, &b);
	} while ((b.tv_sec - a.tv_sec) * 1000000L + (b.tv_nsec - a.tv_nsec) / 1000 < 4000);
	if (rearm) {
		memset(&t, 0, sizeof t);
		t.it_value.tv_sec = 100000;
		setitimer(ITIMER_REAL, &t, 0);
		wait_for(&hits, 1);
		check(hits == 1, "a re-arm kept the timeout that had expired");
		alarm(0);
	} else {
		alarm(0);
		wait_for(&hits, 1);
		check(hits == 1, "a disarm kept the timeout that had expired");
	}
	nap(5000);
	nap(5000);
	check(hits == 1, "and the handler ran once for the one expiry");

	reset();
	alarm(1000);
	nap(3000);
	alarm(0);
	nap(3000);
	check(hits == 0, "a timeout that has not expired raises nothing when it is disarmed");
}

/* The storm's other side: a process that posts signals to the first. */
static void storm_child(int parent)
{
	int i;

	for (i = 0; i < 300; i++)
		kill(parent, SIGUSR1);
	for (i = 0; i < 100; i++)
		kill(parent, SIGUSR2);
	kill(parent, SIGWINCH);
	exit(0);
}

static void storming(void)
{
	char me[16];
	char *av[4] = { self, "sig-storm-child", me, 0 };
	pid_t pid;
	int st = 0;
	int rounds = 0;
	int err;

	snprintf(me, sizeof me, "%d", (int)getpid());
	check(install(SIGUSR1, on_storm, 0) == 0 && install(SIGUSR2, on_storm_other, 0) == 0 &&
		      install(SIGWINCH, on_last, 0) == 0,
	      "the storm's handlers are installed");
	reset();
	err = posix_spawn(&pid, self, 0, 0, av, environ);
	check(err == 0, "the process that posts the storm is spawned");
	while (waitpid(pid, &st, WNOHANG) != pid) {
		block(SIGUSR1);
		block(SIGUSR2);
		window = 1;
		install(SIGUSR1, rounds % 2 ? on_storm : on_storm_other, 0);
		nap(100);
		window = 0;
		unblock(SIGUSR2);
		unblock(SIGUSR1);
		nap(100);
		rounds++;
	}
	check(WIFEXITED(st) && WEXITSTATUS(st) == 0, "the poster ended by itself");
	wait_for(&finished, 1);
	check(finished == 1, "the last signal of the storm was handled");
	check(hits + hits_other >= 1, "signals of the storm were handled");
	check(!violation, "no handler ran while its signal was blocked");
}

static void exec_child(void)
{
	struct itimerval cur;
	sigset_t pend;

	reset();
	check(is_blocked(SIGUSR1), "a blocked signal stays blocked across the exec");
	install(SIGUSR1, on_signal, 0);
	check(hits == 0, "and its pending signal has not run");
	check(getitimer(ITIMER_REAL, &cur) == 0 && (cur.it_value.tv_sec > 0 || cur.it_value.tv_usec > 0) &&
		      cur.it_interval.tv_sec == 3 && cur.it_interval.tv_usec == 7000,
	      "the interval timer's time left and interval were carried");
	unblock(SIGUSR1);
	check(hits == 1, "the signal pending at the exec ran at the unblock");
	sigemptyset(&pend);
	alarm(0);
	if (failures)
		exit(1);
	say("signals: every check held\n");
	exit(55);
}

static void execing(void)
{
	struct itimerval t;
	char *av[3] = { self, "sig-exec-child", 0 };

	install(SIGUSR1, on_signal, 0);
	block(SIGUSR1);
	raise(SIGUSR1);
	memset(&t, 0, sizeof t);
	t.it_value.tv_sec = 1000;
	t.it_interval.tv_sec = 3;
	t.it_interval.tv_usec = 7000;
	check(setitimer(ITIMER_REAL, &t, 0) == 0 && hits == 0, "a signal is pending and a timer armed");
	say("signals: exec\n");
	execv(self, av);
	say("signals: FAILED the exec returned\n");
}

/* A handler that gives back the buffer a read of the same process lent, and
 * then writes what the read waits for. */
static char *lent;

static volatile sig_atomic_t reading;
static long retry_us = 5000;

/* The handler gives the buffer back only once the read is made: one that runs
 * earlier, in a call before it, arms the timer again for a longer time. */
static void on_alarm_unmap(int sig)
{
	(void)sig;
	if (!reading) {
		struct itimerval t;

		retry_us *= 2;
		memset(&t, 0, sizeof t);
		t.it_value.tv_sec = retry_us / 1000000;
		t.it_value.tv_usec = retry_us % 1000000;
		setitimer(ITIMER_REAL, &t, 0);
		return;
	}
	munmap(lent, 4096);
	write(pipe_fds[1], "x", 1);
}

int signals_main(const char *mode, int argc, char **argv)
{
	if (strcmp(mode, "sig-storm-child") == 0)
		storm_child(argc > 2 ? atoi(argv[2]) : 0);
	if (strcmp(mode, "sig-exec-child") == 0)
		exec_child();
	if (strcmp(mode, "sig-idle-child") == 0)
		for (;;)
			pause();
	if (strcmp(mode, "sig-late-writer") == 0 || strcmp(mode, "sig-late-ender") == 0)
		late_child(strcmp(mode, "sig-late-writer") == 0);
	if (strcmp(mode, "sig-abort") == 0)
		aborting();
	else if (strcmp(mode, "sig-term") == 0)
		terminating();
	else if (strcmp(mode, "sig-exec") == 0)
		execing();
	else if (strcmp(mode, "sig-bad-handler") == 0) {
		struct itimerval t;

		pipe(pipe_fds);
		lent = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
		install(SIGALRM, on_alarm_unmap, SA_RESTART);
		memset(&t, 0, sizeof t);
		t.it_value.tv_usec = 5000;
		say("signals: a handler gives back the buffer of a read it restarts\n");
		setitimer(ITIMER_REAL, &t, 0);
		reading = 1;
		read(pipe_fds[0], lent, 1);
		say("signals: FAILED the process was not ended\n");
	} else if (strcmp(mode, "sig-bad-sigaction") == 0) {
		say("signals: sigaction with an action nothing maps\n");
		sigaction(SIGUSR1, (const struct sigaction *)0x10, 0);
		say("signals: FAILED the process was not ended\n");
	} else {
		if (strcmp(mode, "sig-raise") == 0)
			raising();
		else if (strcmp(mode, "sig-kill-self") == 0)
			killing_self();
		else if (strcmp(mode, "sig-kill-group") == 0)
			sending_group();
		else if (strcmp(mode, "sig-restart") == 0)
			restarting(1);
		else if (strcmp(mode, "sig-norestart") == 0)
			restarting(0);
		else if (strcmp(mode, "sig-answer-wait") == 0)
			answering_wait(0, 0);
		else if (strcmp(mode, "sig-answer-read") == 0)
			answering_read(0);
		else if (strcmp(mode, "sig-after-wait") == 0)
			answering_wait(0, 1);
		else if (strcmp(mode, "sig-after-read") == 0)
			answering_read(1);
		else if (strcmp(mode, "sig-late-wait") == 0)
			late_wait();
		else if (strcmp(mode, "sig-late-read") == 0)
			late_read();
		else if (strcmp(mode, "sig-restart-wait") == 0)
			answering_wait(SA_RESTART, 0);
		else if (strcmp(mode, "sig-alarm") == 0)
			alarms();
		else if (strcmp(mode, "sig-race-disarm") == 0)
			racing(0);
		else if (strcmp(mode, "sig-race-rearm") == 0)
			racing(1);
		else if (strcmp(mode, "sig-storm") == 0)
			storming();
		else {
			say("signals: FAILED no such mode\n");
			return 1;
		}
		say(failures ? "signals: FAILED\n" : "signals: every check held\n");
		return failures ? 1 : 55;
	}
	return 1;
}
