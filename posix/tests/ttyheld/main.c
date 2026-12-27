/* The terminal's name and a mode a description holds, through musl, as the
 * first program `procd` launches with the terminal as fds 0, 1 and 2.
 *
 * The name: `ttyname(0)` is "/dev/term/0", and a descriptor that is not a
 * terminal and one that is not open are refused with their errors.
 *
 * The terminal's directory: what a link, a rename and a mkdir there answer.
 *
 * The held mode: a child (this program again, "child") opens the terminal for
 * itself, asks for a raw mode with `TCSETSHELD` and tells its parent through a
 * pipe. Then the parent, on a description of its own, is refused (`EBUSY`) and
 * changes nothing; an ordinary `tcsetattr` takes effect at once; and when the
 * child is ended with `SIGKILL` the settings from before the child's come back
 * whole, which the parent sees by asking until they have (the terminal learns
 * of the end from the kernel and not from the child). A holder that asks again
 * replaces its mode and puts back what was before its first when its
 * description is closed. A read that the held mode holds back is answered when
 * the mode ends, by the settings that come back. The line typed next is echoed
 * and edited.
 *
 * Each line is "ttyh: WHAT", or "ttyh: FAILED WHAT" when the check did not
 * hold, written to fd 1, which is the terminal. The program ends with status
 * 0 when each held.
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
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

/* This system's own: `TCSETS` for as long as the description lives. */
#define TCSETSHELD 0x54A1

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
	say(ok ? "ttyh: " : "ttyh: FAILED ", what);
}

static int raw(struct termios *t)
{
	if (tcgetattr(0, t))
		return -1;
	t->c_lflag &= ~(tcflag_t)(ICANON | ECHO);
	t->c_cc[VMIN] = 1;
	t->c_cc[VTIME] = 0;
	return 0;
}

/* Whether the terminal reads as it does by default: canonical, with echo. */
static int standard(void)
{
	struct termios t;

	return tcgetattr(0, &t) == 0 && (t.c_lflag & ICANON) && (t.c_lflag & ECHO);
}

/* Whether it is raw, with no echo. */
static int is_raw(void)
{
	struct termios t;

	return tcgetattr(0, &t) == 0 && !(t.c_lflag & ICANON) && !(t.c_lflag & ECHO);
}

/* Whether the terminal's settings are `first` again once its server has learned
 * of a holder's end: asked in turns, more of them than the server needs. When
 * they are not, this program sets them, so that the line it asks for at its end
 * is read as a line whatever failed before. */
static int comes_back(const struct termios *first)
{
	int i;

	for (i = 0; i < 100; i++)
		if (standard())
			return 1;
	tcsetattr(0, TCSANOW, first);
	return 0;
}

/* The child: a description of its own, a raw mode held on it, a byte to its
 * parent, and then it waits for the signal that ends it. */
static int child(int wfd)
{
	struct termios t;
	int fd = open("/dev/term/0", O_RDWR);

	if (fd < 0 || raw(&t))
		return 2;
	if (ioctl(fd, TCSETSHELD, &t))
		return 3;
	write(wfd, "x", 1);
	for (;;)
		pause();
}

/* The other child: a byte to its parent, and then one read of the terminal,
 * whose bytes it hands to its parent. */
static int reader(int wfd)
{
	char b[64];
	ssize_t n;

	write(wfd, "x", 1);
	n = read(0, b, sizeof b);
	if (n > 0)
		write(wfd, b, n);
	return 0;
}

/* The most turns, each a request to the terminal, that anything here is given
 * which needs no typing. */
#define TURNS 2000

/* A read that a held mode holds back: with VMIN 5 and two bytes typed a child's
 * read waits, and when the mode ends the two bytes are what there is to read. */
static int held_read(void)
{
	int fds[2], typed = 0, i;
	char b[8] = "", arg[8];
	char *av[] = { "/bin/ttyheld", "reader", arg, 0 };
	struct termios first, t;
	struct pollfd p;
	pid_t pid;
	/* Not the child's too, or closing it here would not be its end. */
	int mine = open("/dev/term/0", O_RDWR | O_CLOEXEC);

	if (pipe(fds) || mine < 0 || tcgetattr(0, &first) || raw(&t))
		return 1;
	t.c_cc[VMIN] = 5;
	check(ioctl(mine, TCSETSHELD, &t) == 0, "a mode that waits for five bytes");
	snprintf(arg, sizeof arg, "%d", fds[1]);
	if (posix_spawn(&pid, av[0], 0, 0, av, environ) || read(fds[0], b, 1) != 1)
		return 1;
	say("ttyh: ", "type hi");
	while (ioctl(0, FIONREAD, &typed) == 0 && typed < 2)
		;
	/* The child was runnable before the bytes came: its read is there. */
	p.fd = fds[0];
	p.events = POLLIN;
	for (i = 0; i < TURNS; i++)
		ioctl(0, FIONREAD, &typed);
	check(typed == 2 && poll(&p, 1, 0) == 0, "two are typed, and a read waits for the rest");
	close(mine);
	for (i = 0; i < TURNS && poll(&p, 1, 0) == 0; i++)
		ioctl(0, FIONREAD, &typed);
	check(i < TURNS && read(fds[0], b, sizeof b) == 2 && memcmp(b, "hi", 2) == 0,
	      "the mode ends, and the read has the two");
	/* Whatever failed, the line asked for next is the next line. */
	kill(pid, SIGKILL);
	waitpid(pid, 0, 0);
	tcsetattr(0, TCSAFLUSH, &first);
	close(fds[0]);
	close(fds[1]);
	return 0;
}

static int held_by_a_child(void)
{
	int fds[2], st = 0, again;
	char b = 0;
	char arg[8];
	char *av[] = { "/bin/ttyheld", "child", arg, 0 };
	pid_t pid;
	struct termios first, t, later;
	int mine;

	if (pipe(fds))
		return 1;
	snprintf(arg, sizeof arg, "%d", fds[1]);
	check(tcgetattr(0, &first) == 0 && standard(), "the terminal reads canonical and echoing");
	if (posix_spawn(&pid, av[0], 0, 0, av, environ))
		return 1;
	check(read(fds[0], &b, 1) == 1, "the child holds a raw mode");
	check(is_raw(), "which is in force");

	/* Another description's request, while it is held. */
	mine = open("/dev/term/0", O_RDWR);
	raw(&t);
	errno = 0;
	check(ioctl(mine, TCSETSHELD, &t) == -1 && errno == EBUSY, "a second holder is EBUSY");
	check(is_raw(), "and nothing changed");

	/* An ordinary set, by anybody, takes effect at once. */
	tcgetattr(0, &later);
	later.c_lflag |= ECHO;
	check(tcsetattr(0, TCSANOW, &later) == 0, "an ordinary tcsetattr is taken");
	tcgetattr(0, &t);
	check((t.c_lflag & ECHO) && !(t.c_lflag & ICANON), "and in force at once");

	/* The holder is ended by a signal that is not its own to handle. */
	kill(pid, SIGKILL);
	check(waitpid(pid, &st, 0) == pid && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL,
	      "the child is ended by SIGKILL");
	check(comes_back(&first), "the settings from before the child's come back");

	/* Held by this description, asked again, and put back with it. */
	raw(&t);
	check(ioctl(mine, TCSETSHELD, &t) == 0, "this description holds one now");
	check(is_raw(), "in force");
	again = tcgetattr(0, &t) == 0;
	t.c_lflag |= ECHO;
	check(again && ioctl(mine, TCSETSHELD, &t) == 0, "and asks again");
	tcgetattr(0, &later);
	check((later.c_lflag & ECHO) && !(later.c_lflag & ICANON), "the new mode replaces the old");
	close(mine);
	check(comes_back(&first), "closing the description puts back what was before its first");
	close(fds[0]);
	close(fds[1]);
	return 0;
}

static int names(void)
{
	char *name = ttyname(0);
	char small[8];
	int fd = open("/bin/ttyheld", O_RDONLY);

	check(name && strcmp(name, "/dev/term/0") == 0, "ttyname of fd 0 is /dev/term/0");
	check(ttyname_r(0, small, sizeof small) == ERANGE, "a name that does not fit is ERANGE");
	errno = 0;
	check(fd >= 0 && ttyname(fd) == 0 && errno == ENOTTY, "ttyname of a file is ENOTTY");
	errno = 0;
	check(ttyname(77) == 0 && errno == EBADF, "ttyname of a closed fd is EBADF");
	close(fd);
	return 0;
}

static int is(int r, int err)
{
	return r == -1 && errno == err;
}

/* The terminal's directory never changes: the names are looked at, the
 * directory of each first, and then a change is refused. */
static void directory(void)
{
	check(is(link("/dev/term/0", "/dev/term/0"), EEXIST), "a link to a name that is there is EEXIST");
	check(is(link("/dev/term/0", "/dev/term/1"), EROFS), "and to one that is not EROFS");
	check(is(rename("/dev/term/0", "/dev/term/1"), EROFS), "a rename of the terminal is EROFS");
	check(is(rename("/dev/term/0", "/dev/term/nope/x"), ENOENT) &&
	      is(mkdir("/dev/term/nope/d", 0755), ENOENT) &&
	      is(mkdir("/dev/term/0/d", 0755), ENOTDIR),
	      "a directory that is not there comes first");
}

int main(int argc, char **argv)
{
	char line[64];
	ssize_t n;

	if (argc > 1 && strcmp(argv[1], "child") == 0)
		return child(argc > 2 ? atoi(argv[2]) : 1);
	if (argc > 1 && strcmp(argv[1], "reader") == 0)
		return reader(argc > 2 ? atoi(argv[2]) : 1);
	names();
	directory();
	held_by_a_child();
	held_read();
	say("ttyh: ", "ready for a line");
	n = read(0, line, sizeof line - 1);
	if (n > 0) {
		if (line[n - 1] == '\n')
			n--;
		line[n] = 0;
	} else {
		line[0] = 0;
	}
	check(strcmp(line, "abc") == 0, "the line typed next is edited, and echoed");
	say("ttyh: ", failures ? "FAILED" : "done");
	return failures != 0;
}
