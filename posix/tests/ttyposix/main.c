/* The terminal through musl, as the first program `procd` launches with the
 * terminal as fds 0, 1 and 2: `isatty`, `tcgetattr` and `tcsetattr` round
 * trip, `TIOCGWINSZ`, and a line typed at it, which the runner types after
 * "ttyp: ready" is printed. Then the keys, in a child: `^C` at a `read` that
 * waits for a key gives a prompt again at once, by a handler that jumps to
 * it, a key typed after is the next read's and is not put where the first
 * read's buffer was, and a key typed with a `^C` is not lost.
 *
 * Then what a signal reaches. `^C` ends a command of the terminal's group,
 * which is the first process's, and not one in a session of its own. The
 * first process, pid 1, lives on when it has no handler for a signal, whoever
 * sends it and by whatever name, and runs the handler when it has one. The
 * commands are this program again.
 *
 * Each line is "ttyp: WHAT", or "ttyp: FAILED WHAT" when the check did not
 * hold, written to fd 1, which is the terminal. The program ends with status
 * 0 when each held.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <poll.h>
#include <setjmp.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

extern char **environ;

static int failures;

static void say(const char *head, const char *what)
{
	char line[100];
	size_t n = 0;

	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

static void check(int ok, const char *what)
{
	if (!ok)
		failures++;
	say(ok ? "ttyp: " : "ttyp: FAILED ", what);
}

#define KEYS 64
#define ROUNDS 3
#define MARGIN 512

static sigjmp_buf prompt;
static volatile sig_atomic_t waiting, interrupts;

static void on_int(int sig)
{
	(void)sig;
	interrupts++;
	if (waiting)
		siglongjmp(prompt, 1);
}

/* The buffer lies inside the variables of the function called next. */
static __attribute__((noinline)) void held_key(const char *what)
{
	volatile char above[MARGIN];
	char keys[KEYS];

	above[0] = 0;
	waiting = 1;
	say("ttyp: ", what);
	read(0, keys, sizeof keys);
	waiting = 0;
	check(0, "a read of no key ended");
}

static __attribute__((noinline)) void next_key(void)
{
	volatile char mine[KEYS + 2 * MARGIN];
	struct pollfd p = { 0, POLLIN, 0 };
	size_t i, changed = 0;
	char c = 0;

	for (i = 0; i < sizeof mine; i++)
		mine[i] = 7;
	say("ttyp: ", "waits for the next key");
	while (poll(&p, 1, 20) == 0 && !changed)
		for (i = 0; i < sizeof mine; i++)
			changed += mine[i] != 7;
	check(!changed, "a key typed after is not in the first read's memory");
	if (!changed)
		read(0, &c, 1);
	check(c == 'a', "and is the next read's");
}

static void keys(void)
{
	static char key;
	static volatile int round;
	struct sigaction sa;
	struct termios t;

	tcgetattr(0, &t);
	t.c_lflag &= ~(tcflag_t)(ICANON | ECHO);
	t.c_cc[VMIN] = 1;
	t.c_cc[VTIME] = 0;
	tcsetattr(0, TCSANOW, &t);
	memset(&sa, 0, sizeof sa);
	sa.sa_handler = on_int;
	sigemptyset(&sa.sa_mask);
	sigaction(SIGINT, &sa, 0);

	/* A `^C` that is quicker than the read ends the line before it, so the
	 * rounds are more than one. */
	for (round = 1; round <= ROUNDS; round++) {
		if (sigsetjmp(prompt, 1) == 0)
			held_key("$ waits for a key");
		waiting = 0;
		check(interrupts == round, "^C gives a prompt again");
		next_key();
	}

	/* The key comes with the ^C: the read it ended may have had it, and then
	 * it is where that read was to put it. */
	if (sigsetjmp(prompt, 1) == 0) {
		waiting = 1;
		say("ttyp: ", "$ waits for ^C and a key");
		read(0, &key, 1);
		waiting = 0;
	}
	waiting = 0;
	while (interrupts <= ROUNDS)
		poll(0, 0, 1);
	if (key == 0)
		read(0, &key, 1);
	check(key == 'k', "a key typed with ^C is there");
}

static void keys_in_child(void)
{
	char *av[3] = { "/bin/ttyposix", "keys", 0 };
	pid_t pid;
	int st = -1;

	check(posix_spawn(&pid, av[0], 0, 0, av, environ) == 0 && waitpid(pid, &st, 0) == pid && st == 0,
	      "and each held in the child");
}

static volatile sig_atomic_t interrupted, marks;

static void on_interrupted(int sig)
{
	(void)sig;
	interrupted++;
}

static void on_mark(int sig)
{
	(void)sig;
	marks++;
}

static void handle(int sig, void (*run)(int))
{
	struct sigaction sa;

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = run;
	sa.sa_flags = SA_RESTART;
	sigemptyset(&sa.sa_mask);
	sigaction(sig, &sa, 0);
}

/* Returns once this process has taken every signal sent to it before: they come
 * in the order they were sent, and the one sent here is the last. */
static void take_all(void)
{
	int before = marks;

	kill(getpid(), SIGUSR1);
	while (marks == before)
		pause();
}

/* This program in `mode`, in this process's group or in a session of its
 * own. */
static pid_t command(char *mode, int apart)
{
	char *av[3] = { "/bin/ttyposix", mode, 0 };
	posix_spawnattr_t attr;
	pid_t pid = -1;

	posix_spawnattr_init(&attr);
	posix_spawnattr_setflags(&attr, apart ? POSIX_SPAWN_SETSID : 0);
	if (posix_spawn(&pid, av[0], 0, &attr, av, environ) != 0)
		pid = -1;
	posix_spawnattr_destroy(&attr);
	return pid;
}

/* Whether `sig` ended the child `pid`. */
static int ended_by(pid_t pid, int sig)
{
	int st = 0;

	return pid > 0 && waitpid(pid, &st, 0) == pid && WIFSIGNALED(st) && WTERMSIG(st) == sig;
}

static void first_process(void)
{
	pid_t front, apart;
	int st = -1;

	check(getpid() == 1, "the first process is pid 1");
	handle(SIGUSR1, on_mark);

	/* A command that a `^C` has not reached is ended by the next signal, so
	 * the one that ended it says which came first. */
	apart = command("wait", 1);
	front = command("front", 0);
	check(ended_by(front, SIGINT), "^C ends the command in front");
	take_all();
	check(1, "and not the first process, which has no handler for it");
	kill(apart, SIGTERM);
	check(ended_by(apart, SIGTERM), "nor a command in a session of its own");

	kill(getpid(), SIGTERM);
	raise(SIGTERM);
	kill(0, SIGTERM);
	killpg(1, SIGTERM);
	take_all();
	check(1, "a kill by its pid or its group does not end it");
	front = command("kill", 0);
	check(waitpid(front, &st, 0) == front && st == 0, "a command sends it a signal");
	take_all();
	check(1, "which does not end it");

	apart = command("wait", 1);
	front = command("wait", 0);
	check(killpg(1, SIGTERM) == 0 && ended_by(front, SIGTERM), "killpg of group 1 ends a command of it");
	check(kill(-1, SIGHUP) == 0 && ended_by(apart, SIGHUP), "and not one apart, which a kill of everyone does");

	handle(SIGINT, on_interrupted);
	front = command("front", 0);
	check(ended_by(front, SIGINT), "^C ends the next command");
	take_all();
	check(interrupted == 1, "and runs the first process's handler");
	kill(getpid(), SIGINT);
	take_all();
	check(interrupted == 2, "as a kill does");
}

int main(int argc, char **argv)
{
	struct termios t, u, v;
	struct winsize ws;
	char line[40];
	int n;

	if (argc > 1 && strcmp(argv[1], "keys") == 0) {
		keys();
		return failures ? 1 : 0;
	}
	if (argc > 1 && strcmp(argv[1], "kill") == 0)
		return kill(1, SIGTERM) == 0 ? 0 : 1;
	if (argc > 1) {
		if (strcmp(argv[1], "front") == 0)
			say("ttyp: ", "$ a command in front");
		for (;;)
			pause();
	}
	check(isatty(0) == 1, "isatty of fd 0 is 1");
	check(isatty(1) == 1 && isatty(2) == 1, "and of fds 1 and 2");
	errno = 0;
	check(lseek(0, 0, SEEK_CUR) == -1 && errno == ESPIPE, "and it has no position");
	check(tcgetattr(0, &t) == 0 && (t.c_lflag & ECHO) && (t.c_lflag & ICANON),
	      "tcgetattr reads an echoing canonical terminal");
	u = t;
	u.c_lflag &= ~(tcflag_t)ECHO;
	check(tcsetattr(0, TCSANOW, &u) == 0 && tcgetattr(0, &v) == 0 && !(v.c_lflag & ECHO)
	          && v.c_iflag == t.c_iflag && v.c_cc[VERASE] == t.c_cc[VERASE],
	      "tcsetattr takes the change and tcgetattr reads it back");
	check(tcsetattr(0, TCSANOW, &t) == 0 && tcgetattr(0, &v) == 0 && (v.c_lflag & ECHO),
	      "and the settings are put back");
	memset(&ws, 0, sizeof ws);
	check(ioctl(0, TIOCGWINSZ, &ws) == 0 && ws.ws_row == 24 && ws.ws_col == 80,
	      "TIOCGWINSZ is 24 by 80");
	say("ttyp: ", "ready");
	n = read(0, line, sizeof line - 1);
	check(n == 6 && memcmp(line, "hello\n", 6) == 0, "a typed line is read through musl");
	if (failures)
		return 1;
	keys_in_child();
	/* The child left the terminal without echo. */
	tcsetattr(0, TCSANOW, &t);
	first_process();
	return failures ? 1 : 0;
}
