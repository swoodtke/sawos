/* The single-boot runner's guest side: the first program `procd` launches in a
 * suite image, pid 1, with the console as fds 0, 1 and 2.
 *
 * It reads its tests from /etc/posixrun.list, one directive to a line (blank
 * lines and lines starting with '#' are skipped):
 *
 *   shard NAME               the shard's name, printed on the ready line
 *   guard SECONDS            the hang guard's length
 *   streams separate         keep a test's standard error apart from its
 *                            standard output (by default one file holds both)
 *   test NAME PROGRAM [ARG]  a test: the program's archive path is argv[0],
 *                            and ARG... follow it
 *
 * After the ready line it reads one line from the console: the names to run,
 * separated by blanks, or `*` for all of them. It runs those tests in list
 * order, each as the lines of the results format say, and prints the count.
 *
 * Every line it prints itself starts with `@posixrun`. A test's output is
 * printed with each line indented by two blanks, so no test's output can start
 * with it.
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

#define LIST_PATH "/etc/posixrun.list"
#define WORK_ROOT "/tmp/run"
/* How many argv entries a test has, its program included: tools/posixsuite.py
 * refuses a longer line by the same number, `ARGS_MAX`. */
#define ARGS_MAX 16
/* The words of a `test` line: `test`, the name and the argv entries. The array
 * of a test's argv holds them and the null after them. */
#define LINE_WORDS (2 + ARGS_MAX)
#define OUT_MAX 32768
#define DIR_PATH_MAX 160

struct test {
	char *name;
	char *argv[ARGS_MAX + 1];
};

static struct test *tests;
static int ntests;
static char *shard = "";
static unsigned guard_s;
/* Whether a test's standard error is kept in a file of its own. */
static int separate;

static volatile sig_atomic_t guard_fired;

/* Output goes to the console in whole records, so what the terminal does with
 * a line never splits one of ours. */
static char outbuf[1024];
static size_t outlen;

static void flush(void)
{
	size_t off = 0;

	while (off < outlen) {
		ssize_t n = write(1, outbuf + off, outlen - off);

		if (n < 0) {
			if (errno == EINTR)
				continue;
			break;
		}
		off += (size_t)n;
	}
	outlen = 0;
}

static void put(const char *s, size_t n)
{
	while (n) {
		size_t room = sizeof outbuf - outlen;
		size_t take = n < room ? n : room;

		memcpy(outbuf + outlen, s, take);
		outlen += take;
		s += take;
		n -= take;
		if (outlen == sizeof outbuf)
			flush();
	}
}

static void puts_(const char *s)
{
	put(s, strlen(s));
}

static void putu(unsigned long v)
{
	char digits[24];
	size_t n = sizeof digits;

	do {
		digits[--n] = (char)('0' + v % 10);
		v /= 10;
	} while (v);
	put(digits + n, sizeof digits - n);
}

/* The guard ends every process but this one as well as noting that it fired
 * (`kill` is async-signal-safe), so the test being waited for dies whichever
 * side of the `waitpid` trap the signal lands on, and the wait always ends. */
static void on_guard(int sig)
{
	(void)sig;
	guard_fired = 1;
	kill(-1, SIGKILL);
}

/* A test's name is one path component, which no word of the typed line or
 * directory of the working root means anything else by. */
static int usable_name(const char *name)
{
	return !strchr(name, '/') && strcmp(name, ".") != 0 &&
	       strcmp(name, "..") != 0 && strcmp(name, "*") != 0;
}

/* The list, parsed in place: the file's text is cut into the strings the
 * directives name. */
static int load_list(void)
{
	struct stat st;
	char *text, *line, *next;
	int fd = open(LIST_PATH, O_RDONLY);
	size_t off = 0;
	int cap = 0;

	if (fd < 0 || fstat(fd, &st) != 0)
		return -1;
	text = malloc((size_t)st.st_size + 1);
	if (!text)
		return -1;
	while (off < (size_t)st.st_size) {
		ssize_t n = read(fd, text + off, (size_t)st.st_size - off);

		if (n <= 0)
			break;
		off += (size_t)n;
	}
	close(fd);
	text[off] = 0;
	for (line = text; line && *line; line = next) {
		char *words[LINE_WORDS];
		int nw = 0;
		char *p;

		next = strchr(line, '\n');
		if (next)
			*next++ = 0;
		for (p = line; *p;) {
			while (*p == ' ' || *p == '\t' || *p == '\r')
				*p++ = 0;
			if (!*p || (nw == 0 && *p == '#'))
				break;
			if (nw == LINE_WORDS)
				return -1;
			words[nw++] = p;
			while (*p && *p != ' ' && *p != '\t' && *p != '\r')
				p++;
		}
		if (nw == 0)
			continue;
		if (strcmp(words[0], "shard") == 0 && nw == 2) {
			shard = words[1];
		} else if (strcmp(words[0], "guard") == 0 && nw == 2) {
			guard_s = (unsigned)atoi(words[1]);
		} else if (strcmp(words[0], "streams") == 0 && nw == 2 &&
			   strcmp(words[1], "separate") == 0) {
			separate = 1;
		} else if (strcmp(words[0], "test") == 0 && nw >= 3) {
			struct test *t;
			int i;

			if (ntests == cap) {
				cap = cap ? cap * 2 : 16;
				tests = realloc(tests,
						(size_t)cap * sizeof *tests);
				if (!tests)
					return -1;
			}
			if (!usable_name(words[1]))
				return -1;
			t = &tests[ntests++];
			t->name = words[1];
			for (i = 2; i < nw; i++)
				t->argv[i - 2] = words[i];
			t->argv[nw - 2] = 0;
		} else {
			return -1;
		}
	}
	return guard_s ? 0 : -1;
}

static const char *signal_name(int sig)
{
	switch (sig) {
	case SIGHUP: return "SIGHUP";
	case SIGINT: return "SIGINT";
	case SIGQUIT: return "SIGQUIT";
	case SIGILL: return "SIGILL";
	case SIGTRAP: return "SIGTRAP";
	case SIGABRT: return "SIGABRT";
	case SIGBUS: return "SIGBUS";
	case SIGFPE: return "SIGFPE";
	case SIGKILL: return "SIGKILL";
	case SIGUSR1: return "SIGUSR1";
	case SIGSEGV: return "SIGSEGV";
	case SIGUSR2: return "SIGUSR2";
	case SIGPIPE: return "SIGPIPE";
	case SIGALRM: return "SIGALRM";
	case SIGTERM: return "SIGTERM";
	case SIGCHLD: return "SIGCHLD";
	case SIGSYS: return "SIGSYS";
	}
	return 0;
}

/* Moves the directory `name` of the directory `from` up into the directory
 * `top`, under a name nothing there has. Answers whether it moved. */
static int lift(int from, const char *name, int top, unsigned *serial)
{
	char lifted[32];
	int r;

	do {
		snprintf(lifted, sizeof lifted, "lifted.%u", (*serial)++);
		r = renameat(from, name, top, lifted);
	} while (r != 0 && (errno == ENOTEMPTY || errno == ENOTDIR));
	return r == 0;
}

/* Empties the directory `d` as far as it can. A file is removed. A directory
 * of `top` is emptied and removed, and one of any other directory is lifted
 * into `top`, where a later pass finds it. So a tree goes however deep it is
 * and however long its names: two directories are open at most, and no path is
 * longer than two names below `top`. Entries come and go under the listing, so
 * it is read again until a whole pass changes nothing. */
static void empty(DIR *d, int top, unsigned *serial)
{
	int changed;

	do {
		struct dirent *e;

		changed = 0;
		rewinddir(d);
		while ((e = readdir(d)) != 0) {
			DIR *below;
			int fd;

			if (strcmp(e->d_name, ".") == 0 ||
			    strcmp(e->d_name, "..") == 0)
				continue;
			if (e->d_type != DT_DIR) {
				changed |= unlinkat(dirfd(d), e->d_name, 0) == 0;
				continue;
			}
			if (dirfd(d) != top) {
				changed |= lift(dirfd(d), e->d_name, top, serial);
				continue;
			}
			fd = openat(top, e->d_name,
				    O_RDONLY | O_DIRECTORY | O_CLOEXEC);
			below = fd >= 0 ? fdopendir(fd) : 0;
			if (below) {
				empty(below, top, serial);
				closedir(below);
			} else if (fd >= 0) {
				close(fd);
			}
			changed |= unlinkat(top, e->d_name, AT_REMOVEDIR) == 0;
		}
	} while (changed);
}

/* Removes the directory `path` and everything under it, and answers whether it
 * is gone: what a test leaves takes room the tests after it need. */
static int remove_tree(const char *path)
{
	DIR *d = opendir(path);
	unsigned serial = 0;

	if (d) {
		empty(d, dirfd(d), &serial);
		closedir(d);
	}
	return rmdir(path) == 0 || errno == ENOENT;
}

/* The end of the line that starts at `i`, not counting its '\n' or the '\r'
 * before it. */
static size_t line_end(const char *buf, size_t len, size_t i, size_t *next)
{
	size_t end = i;

	while (end < len && buf[end] != '\n')
		end++;
	*next = end + 1;
	if (end > i && buf[end - 1] == '\r')
		end--;
	return end;
}

/* Reads the file `file` of the test's directory into `buf`, at most OUT_MAX
 * bytes, and answers how many. */
static size_t read_file(const char *dir, const char *file, char *buf)
{
	char path[DIR_PATH_MAX];
	size_t len = 0;
	int fd;

	snprintf(path, sizeof path, "%s/%s", dir, file);
	fd = open(path, O_RDONLY);
	if (fd >= 0) {
		while (len < OUT_MAX) {
			ssize_t n = read(fd, buf + len, OUT_MAX - len);

			if (n <= 0)
				break;
			len += (size_t)n;
		}
		close(fd);
	}
	return len;
}

/* Prints the test's standard error, a line at a time, each after the marker
 * `@posixrun ERR `: a line of a test is never printed without its indent, so
 * the marker cannot be forged. */
static void print_errors(const char *dir)
{
	static char buf[OUT_MAX];
	size_t len = read_file(dir, "err", buf), i, next;

	for (i = 0; i < len; i = next) {
		size_t end = line_end(buf, len, i, &next);

		puts_("@posixrun ERR ");
		put(buf + i, end - i);
		put("\n", 1);
	}
	if (len >= OUT_MAX)
		puts_("@posixrun CUT err\n");
}

/* Prints the test's output, each line indented, and after it a SUB line for
 * each line that is a testcase's verdict. */
static void print_output(const char *name, const char *dir)
{
	static char buf[OUT_MAX];
	size_t len = read_file(dir, "out", buf), i, next;

	for (i = 0; i < len; i = next) {
		size_t end = line_end(buf, len, i, &next);

		put("  ", 2);
		put(buf + i, end - i);
		put("\n", 1);
	}
	if (len == OUT_MAX)
		puts_("@posixrun CUT\n");
	for (i = 0; i < len; i = next) {
		size_t end = line_end(buf, len, i, &next);

		if (end - i > 6 && (memcmp(buf + i, "PASS: ", 6) == 0 ||
				    memcmp(buf + i, "FAIL: ", 6) == 0)) {
			puts_("@posixrun SUB ");
			puts_(name);
			put(" ", 1);
			put(buf + i, 4);
			put(" ", 1);
			put(buf + i + 6, end - i - 6);
			put("\n", 1);
		}
	}
	if (separate)
		print_errors(dir);
}

/* Spawns the test with its directory as cwd, nothing on stdin, one file for
 * stdout and stderr (one each, with `streams separate`), a process group of
 * its own and default dispositions. Answers the error number, or 0. */
static int start(const struct test *t, const char *dir, pid_t *pid)
{
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t attr;
	sigset_t all, none;
	int err;

	sigfillset(&all);
	sigdelset(&all, SIGKILL);
	sigdelset(&all, SIGSTOP);
	sigemptyset(&none);
	posix_spawn_file_actions_init(&fa);
	posix_spawnattr_init(&attr);
	posix_spawn_file_actions_addchdir_np(&fa, dir);
	posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
	posix_spawn_file_actions_addopen(&fa, 1, "out",
					 O_WRONLY | O_CREAT | O_TRUNC, 0644);
	if (separate)
		posix_spawn_file_actions_addopen(&fa, 2, "err",
						 O_WRONLY | O_CREAT | O_TRUNC,
						 0644);
	else
		posix_spawn_file_actions_adddup2(&fa, 1, 2);
	posix_spawnattr_setpgroup(&attr, 0);
	posix_spawnattr_setsigdefault(&attr, &all);
	posix_spawnattr_setsigmask(&attr, &none);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP |
					POSIX_SPAWN_SETSIGDEF |
					POSIX_SPAWN_SETSIGMASK);
	err = posix_spawn(pid, t->argv[0], &fa, &attr, t->argv, environ);
	posix_spawn_file_actions_destroy(&fa);
	posix_spawnattr_destroy(&attr);
	return err;
}

/* Waits for `pid` under the hang guard: its status word; -1 when the guard
 * fired, whatever the status then is, -2 when the wait failed. */
static int wait_guarded(pid_t pid)
{
	int st = 0;
	pid_t r;

	guard_fired = 0;
	alarm(guard_s);
	do
		r = waitpid(pid, &st, 0);
	while (r != pid && !(r < 0 && errno != EINTR));
	alarm(0);
	if (guard_fired)
		return -1;
	return r == pid ? st : -2;
}

/* Ends every process but this one, and reaps every child until none is left.
 * This is pid 1, so each process a test left behind, whatever its group or
 * session, is a child of this one by now or becomes one when its parent dies.
 * No process is left to answer `kill` with ESRCH, and that is no failure. */
static void clear_machine(void)
{
	int st;

	kill(-1, SIGKILL);
	for (;;) {
		pid_t r = waitpid(-1, &st, 0);

		if (r < 0 && errno != EINTR)
			break;
	}
}

static void run_test(const struct test *t)
{
	char dir[DIR_PATH_MAX];
	pid_t pid = 0;
	int st = 0, err;

	puts_("@posixrun START ");
	puts_(t->name);
	put("\n", 1);
	flush();
	mkdir(WORK_ROOT, 0755);
	snprintf(dir, sizeof dir, "%s/%s", WORK_ROOT, t->name);
	remove_tree(dir);
	if (mkdir(dir, 0755) != 0) {
		puts_("@posixrun RESULT ");
		puts_(t->name);
		puts_(" error=mkdir\n");
		flush();
		return;
	}
	err = start(t, dir, &pid);
	if (err == 0)
		st = wait_guarded(pid);
	clear_machine();
	print_output(t->name, dir);
	puts_("@posixrun RESULT ");
	puts_(t->name);
	if (err != 0) {
		puts_(" error=spawn:");
		putu((unsigned)err);
	} else if (st == -1) {
		puts_(" hung");
	} else if (st == -2) {
		puts_(" error=wait");
	} else if (WIFSIGNALED(st)) {
		const char *name = signal_name(WTERMSIG(st));

		puts_(" signal=");
		if (name)
			puts_(name);
		else
			putu((unsigned)WTERMSIG(st));
	} else {
		puts_(" exit=");
		putu((unsigned)WEXITSTATUS(st));
	}
	put("\n", 1);
	if (!remove_tree(dir)) {
		puts_("@posixrun LEFT ");
		puts_(t->name);
		put("\n", 1);
	}
	flush();
}

/* Whether `name` is one of the blank-separated words of `line`. */
static int named(const char *line, const char *name)
{
	size_t n = strlen(name);

	while (*line) {
		const char *w;

		while (*line == ' ' || *line == '\t')
			line++;
		w = line;
		while (*line && *line != ' ' && *line != '\t')
			line++;
		if ((size_t)(line - w) == n && memcmp(w, name, n) == 0)
			return 1;
	}
	return 0;
}

/* Prints each word of `line` that is neither `*` nor a test's name. */
static void report_unknown(const char *line)
{
	while (*line) {
		const char *w;
		char word[80];
		size_t n;
		int i, known = 0;

		while (*line == ' ' || *line == '\t')
			line++;
		w = line;
		while (*line && *line != ' ' && *line != '\t')
			line++;
		n = (size_t)(line - w);
		if (n == 0 || n >= sizeof word)
			continue;
		memcpy(word, w, n);
		word[n] = 0;
		for (i = 0; i < ntests; i++)
			if (strcmp(tests[i].name, word) == 0)
				known = 1;
		if (!known && strcmp(word, "*") != 0) {
			puts_("@posixrun UNKNOWN ");
			puts_(word);
			put("\n", 1);
		}
	}
}

int main(void)
{
	struct sigaction sa;
	char line[2048];
	size_t len = 0;
	int i, run = 0, all;

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = on_guard;
	sigaction(SIGALRM, &sa, 0);
	if (load_list() != 0) {
		puts_("@posixrun error list\n");
		flush();
		return 1;
	}
	puts_("@posixrun ready shard=");
	puts_(shard);
	puts_(" tests=");
	putu((unsigned)ntests);
	put("\n", 1);
	flush();
	while (len < sizeof line - 1) {
		char c;
		ssize_t n = read(0, &c, 1);

		if (n < 0 && errno == EINTR)
			continue;
		if (n <= 0 || c == '\n')
			break;
		line[len++] = c;
	}
	line[len] = 0;
	all = named(line, "*");
	report_unknown(line);
	for (i = 0; i < ntests; i++) {
		if (!all && !named(line, tests[i].name))
			continue;
		run_test(&tests[i]);
		run++;
	}
	puts_("@posixrun END run=");
	putu((unsigned)run);
	put("\n", 1);
	flush();
	return 0;
}
