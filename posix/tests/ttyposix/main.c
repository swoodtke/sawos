/* The terminal through musl, as the first program `procd` launches with the
 * terminal as fds 0, 1 and 2: `isatty`, `tcgetattr` and `tcsetattr` round
 * trip, `TIOCGWINSZ`, and a line typed at it, which the runner types after
 * "ttyp: ready" is printed.
 *
 * Each line is "ttyp: WHAT", or "ttyp: FAILED WHAT" when the check did not
 * hold, written to fd 1, which is the terminal. The program ends with status
 * 0 when each held.
 */

#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>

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

int main(void)
{
	struct termios t, u, v;
	struct winsize ws;
	char line[40];
	int n;

	check(isatty(0) == 1, "isatty of fd 0 is 1");
	check(isatty(1) == 1 && isatty(2) == 1, "and of fds 1 and 2");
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
	return failures ? 1 : 0;
}
