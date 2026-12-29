/* A file that begins with `#!` is run by the interpreter its line names, by
 * `posix_spawn` and by `execve` alike: what the interpreter is given, and the
 * answers Linux's rules make of a line that cannot be followed.
 *
 * The interpreter is this program, whose `child-script` mode says its whole
 * argv on one line, the strings joined by `|`.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "seam.h"

enum { BY_SPAWN, BY_EXEC };

/* What a launch came to: the errno it answered, or the interpreter's line. */
struct outcome {
	int err;
	char text[700];
};

/* The line `child-script` says: its argv, `|` between the strings. */
void child_script(int argc, char **argv)
{
	char line[700];
	size_t n = 0;
	int i;

	for (i = 0; i < argc; i++) {
		n += (size_t)snprintf(line + n, sizeof line - n - 2, "%s%s", i ? "|" : "", argv[i]);
		if (n > sizeof line - 3)
			break;
	}
	line[n++] = '\n';
	write(1, line, n);
}

/* The child that is exec'd out of: it runs `path` with this program's
 * arguments in place of itself, from the directory `dir` (`-` for none), and
 * ends by the errno of a failure. */
void child_script_exec(int argc, char **argv)
{
	char *args[] = { "named", "x", "y z", 0 };
	char *env[] = { "PATH=/bin:/tmp", 0 };

	NEED(argc == 5, "%d", argc);
	if (strcmp(argv[3], "-") != 0)
		NEED(chdir(argv[3]) == 0, "%s", strerror(errno));
	if (argv[4][0] == 's')
		execvpe(argv[2], args, env);
	else
		execve(argv[2], args, env);
	_exit(errno);
}

static void write_file(const char *path, mode_t mode, const char *text)
{
	int fd = open(path, O_CREAT | O_TRUNC | O_WRONLY, mode);

	NEED(fd >= 0, "%s: %s", path, strerror(errno));
	NEED(write(fd, text, strlen(text)) == (ssize_t)strlen(text), "%s: %s", path, strerror(errno));
	close(fd);
}

static void write_bytes(const char *path, mode_t mode, const char *bytes, size_t n)
{
	int fd = open(path, O_CREAT | O_TRUNC | O_WRONLY, mode);

	NEED(fd >= 0, "%s: %s", path, strerror(errno));
	NEED(write(fd, bytes, n) == (ssize_t)n, "%s: %s", path, strerror(errno));
	close(fd);
}

static void take_text(int fd, struct outcome *o)
{
	size_t n = 0;
	ssize_t r;

	do {
		r = read(fd, o->text + n, sizeof o->text - 1 - n);
		if (r > 0)
			n += (size_t)r;
	} while (r > 0 || (r < 0 && errno == EINTR));
	/* The interpreter's line ends with a newline, which is not its text. */
	if (n > 0 && o->text[n - 1] == '\n')
		n--;
	o->text[n] = 0;
}

/* Runs `path` with the arguments `x` and `y z` and the name `named`, by `how`,
 * from the directory `dir` (null for this one), searching `PATH` for a name
 * when `search`. */
static void launch(int how, const char *dir, const char *path, int search, struct outcome *o)
{
	char *args[] = { "named", "x", "y z", 0 };
	char *env[] = { "PATH=/bin:/tmp", 0 };
	char *child[] = { (char *)self, "child-script-exec", (char *)path, (char *)(dir ? dir : "-"),
	                  (char *)(search ? "s" : "p"), 0 };
	posix_spawn_file_actions_t fa;
	pid_t pid = 0;
	int p[2], st;

	memset(o, 0, sizeof *o);
	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	if (how == BY_SPAWN) {
		if (dir)
			posix_spawn_file_actions_addchdir_np(&fa, dir);
		o->err = search ? posix_spawnp(&pid, path, &fa, 0, args, env)
		                : posix_spawn(&pid, path, &fa, 0, args, env);
	} else {
		o->err = posix_spawn(&pid, self, &fa, 0, child, env);
	}
	posix_spawn_file_actions_destroy(&fa);
	close(p[1]);
	if (o->err == 0) {
		take_text(p[0], o);
		st = finish(pid);
		if (how == BY_EXEC && WIFEXITED(st) && WEXITSTATUS(st) != 0)
			o->err = WEXITSTATUS(st);
		else if (!exited(st, 0))
			o->err = -1;
	}
	close(p[0]);
}

static void says(const char *what, int how, struct outcome *o, const char *want)
{
	CHECK(o->err == 0 && !strcmp(o->text, want), "%s by %s: %d, '%s', not '%s'", what,
	      how == BY_SPAWN ? "posix_spawn" : "execve", o->err, o->text, want);
}

static void refused(const char *what, int how, struct outcome *o, int errnum)
{
	CHECK(o->err == errnum, "%s by %s: %d (%s), not %d", what, how == BY_SPAWN ? "posix_spawn" : "execve",
	      o->err, strerror(o->err), errnum);
}

static void script_rules(int how)
{
	struct outcome o;
	char line[600], want[700];
	size_t n;

	/* `posix_spawnp` searches the caller's own PATH. */
	setenv("PATH", "/bin:/tmp", 1);
	write_file("/tmp/seam-s1", 0755, "#!/bin/seam child-script\nexit 0\n");
	launch(how, 0, "/tmp/seam-s1", 0, &o);
	says("an interpreter and an argument", how, &o, "/bin/seam|child-script|/tmp/seam-s1|x|y z");

	/* One argument, with its spaces, and the blanks around the line dropped. */
	write_file("/tmp/seam-s2", 0755, "#! \t/bin/seam   child-script  two  words \t \n");
	launch(how, 0, "/tmp/seam-s2", 0, &o);
	says("one argument", how, &o, "/bin/seam|child-script  two  words|/tmp/seam-s2|x|y z");

	/* No argument: the script's path is the interpreter's first. */
	write_file("/tmp/seam-s3", 0755, "#!/bin/seam\n");
	launch(how, 0, "/tmp/seam-s3", 0, &o);
	says("no argument", how, &o, "/bin/seam|/tmp/seam-s3|x|y z");

	/* A name found along PATH is told by the path it was found at. */
	launch(how, 0, "seam-s1", 1, &o);
	says("a name searched for", how, &o, "/bin/seam|child-script|/tmp/seam-s1|x|y z");

	/* A line is 256 bytes at most: an interpreter longer than that has none. */
	memcpy(line, "#!", 2);
	memset(line + 2, 'a', 300);
	strcpy(line + 302, "\n");
	write_file("/tmp/seam-long", 0755, line);
	launch(how, 0, "/tmp/seam-long", 0, &o);
	refused("an interpreter of 300 bytes", how, &o, ENOEXEC);

	/* An argument is cut at the last of them, and kept: the interpreter can
	 * read the file for the rest. */
	n = (size_t)snprintf(line, sizeof line, "#!/bin/seam child-script");
	memset(line + n, 'b', 400);
	line[n + 400] = '\n';
	write_bytes("/tmp/seam-long", 0755, line, n + 401);
	launch(how, 0, "/tmp/seam-long", 0, &o);
	snprintf(want, sizeof want, "/bin/seam|%.*s|/tmp/seam-long|x|y z", 255 - 12, line + 12);
	says("a cut argument", how, &o, want);

	/* A zero byte ends the argument, and the interpreter. */
	write_bytes("/tmp/seam-zero", 0755, "#!/bin/seam child-script\0junk more\n", 35);
	launch(how, 0, "/tmp/seam-zero", 0, &o);
	says("a zero byte in the argument", how, &o, "/bin/seam|child-script|/tmp/seam-zero|x|y z");
	write_bytes("/tmp/seam-zero", 0755, "#!/bin/seam\0junk more\n", 22);
	launch(how, 0, "/tmp/seam-zero", 0, &o);
	says("a zero byte after the interpreter", how, &o, "/bin/seam|/tmp/seam-zero|x|y z");

	/* A script that may be run and not read starts its interpreter all the same. */
	write_file("/tmp/seam-unread", 0111, "#!/bin/seam child-script\n");
	launch(how, 0, "/tmp/seam-unread", 0, &o);
	says("a script that may not be read", how, &o, "/bin/seam|child-script|/tmp/seam-unread|x|y z");

	/* A file with no line, or a line with no interpreter, is for a shell. */
	write_file("/tmp/seam-text", 0755, "echo hi\n");
	launch(how, 0, "/tmp/seam-text", 0, &o);
	refused("a file with no line", how, &o, ENOEXEC);
	write_file("/tmp/seam-blank", 0755, "#! \t\n");
	launch(how, 0, "/tmp/seam-blank", 0, &o);
	refused("a line with no interpreter", how, &o, ENOEXEC);

	/* An interpreter that is not there, one that cannot be executed, a script
	 * that cannot be. */
	write_file("/tmp/seam-missing", 0755, "#!/tmp/seam-nonesuch\n");
	launch(how, 0, "/tmp/seam-missing", 0, &o);
	refused("a missing interpreter", how, &o, ENOENT);
	write_file("/tmp/seam-plain", 0644, "#!/bin/seam child-script\n");
	launch(how, 0, "/tmp/seam-plain", 0, &o);
	refused("a script with no execute right", how, &o, EACCES);
	write_file("/tmp/seam-noexec", 0755, "#!/tmp/seam-plain\n");
	launch(how, 0, "/tmp/seam-noexec", 0, &o);
	refused("an interpreter with no execute right", how, &o, EACCES);

	/* Interpreters that are scripts: five scripts are followed, six are a loop,
	 * and a text at the end is no loop. */
	write_file("/tmp/seam-d", 0755, "#!/bin/seam child-script\n");
	write_file("/tmp/seam-c", 0755, "#!/tmp/seam-d\n");
	write_file("/tmp/seam-b", 0755, "#!/tmp/seam-c\n");
	write_file("/tmp/seam-a", 0755, "#!/tmp/seam-b\n");
	write_file("/tmp/seam-e", 0755, "#!/tmp/seam-a\n");
	launch(how, 0, "/tmp/seam-e", 0, &o);
	says("five scripts", how, &o,
	     "/bin/seam|child-script|/tmp/seam-d|/tmp/seam-c|/tmp/seam-b|/tmp/seam-a|/tmp/seam-e|x|y z");
	write_file("/tmp/seam-f", 0755, "#!/tmp/seam-e\n");
	launch(how, 0, "/tmp/seam-f", 0, &o);
	refused("six scripts", how, &o, ELOOP);
	write_file("/tmp/seam-d", 0755, "#!/tmp/seam-text\n");
	launch(how, 0, "/tmp/seam-e", 0, &o);
	refused("five scripts and a text", how, &o, ENOEXEC);

	/* A relative name and a relative interpreter are taken from the directory
	 * the call is made in, which a file action or a chdir has changed. */
	write_file("/tmp/seam-rb", 0755, "#!/bin/seam child-script\n");
	write_file("/tmp/seam-ra", 0755, "#!seam-rb\n");
	launch(how, "/tmp", "seam-ra", 0, &o);
	says("relative names", how, &o, "/bin/seam|child-script|seam-rb|seam-ra|x|y z");
	launch(how, "/", "seam-ra", 0, &o);
	refused("a relative name from another directory", how, &o, ENOENT);

	unlink("/tmp/seam-s1");
	unlink("/tmp/seam-d");
	unlink("/tmp/seam-s2");
	unlink("/tmp/seam-s3");
	unlink("/tmp/seam-long");
	unlink("/tmp/seam-text");
	unlink("/tmp/seam-zero");
	unlink("/tmp/seam-unread");
	unlink("/tmp/seam-f");
	unlink("/tmp/seam-blank");
	unlink("/tmp/seam-missing");
	unlink("/tmp/seam-plain");
	unlink("/tmp/seam-noexec");
	unlink("/tmp/seam-c");
	unlink("/tmp/seam-b");
	unlink("/tmp/seam-a");
	unlink("/tmp/seam-e");
	unlink("/tmp/seam-rb");
	unlink("/tmp/seam-ra");
}

void script_spawn(void)
{
	script_rules(BY_SPAWN);
}

void script_exec(void)
{
	script_rules(BY_EXEC);
}
