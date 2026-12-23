/* Names that are not text. A file's name, a path, an argument and a string of
 * the environment are bytes, and no encoding is asked of them: these hold a
 * byte that begins no character of UTF-8, and one that begins a character
 * nothing ends.
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "seam.h"

#define NAMES 2
#define ROOM 200

static const char *const raw[NAMES] = { "a\xff" "b", "\xc3" };
static const char *const renamed[NAMES] = { "\x80z", "\xc3" };
static const char raw_dir[] = "\xc3" "d\xff";

/* The bytes of `s` in hexadecimal, for a message: the names themselves would
 * reach the console. In a buffer the next call but one reuses. */
static const char *hex(const char *s)
{
	static char text[2][2 * 80 + 1];
	static int which;
	char *t = text[which = !which];
	int i;

	*t = 0;
	for (i = 0; s[i] && i < 80; i++)
		sprintf(t + 2 * i, "%02x", (unsigned char)s[i]);
	return t;
}

/* Holds that `dir` lists the `n` names of `want`, each once, and no other. */
static void hold_listing(const char *dir, const char *const *want, int n, const char *when)
{
	int seen[NAMES] = { 0 }, i;
	struct dirent *e;
	DIR *d = opendir(dir);

	NEED(d, "%s", strerror(errno));
	errno = 0;
	while ((e = readdir(d))) {
		if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, ".."))
			continue;
		for (i = 0; i < n && strcmp(e->d_name, want[i]); i++)
			;
		CHECK(i < n, "%s, the name %s is listed", when, hex(e->d_name));
		if (i < n)
			seen[i]++;
		errno = 0;
	}
	CHECK(errno == 0, "%s, the listing ends: %s", when, strerror(errno));
	for (i = 0; i < n; i++)
		CHECK(seen[i] == 1, "%s, the name %s is listed %d times", when, hex(want[i]), seen[i]);
	closedir(d);
}

/* Files made, listed, looked at, renamed and removed by such names. */
void names_files(void)
{
	char path[ROOM], to[ROOM];
	struct stat st;
	int d, i, fd;

	NEED(mkdir("n", 0755) == 0, "%s", strerror(errno));
	d = open("n", O_RDONLY | O_DIRECTORY);
	NEED(d >= 0, "%s", strerror(errno));
	for (i = 0; i < NAMES; i++) {
		fd = openat(d, raw[i], O_CREAT | O_EXCL | O_WRONLY, 0644);
		NEED(fd >= 0, "%s: %s", hex(raw[i]), strerror(errno));
		CHECK(write(fd, "123", (size_t)i + 1) == i + 1, "%s", strerror(errno));
		close(fd);
	}
	hold_listing("n", raw, NAMES, "made");

	/* The length tells the two apart. */
	for (i = 0; i < NAMES; i++) {
		CHECK(fstatat(d, raw[i], &st, 0) == 0 && st.st_size == i + 1, "%s from its directory: %s", hex(raw[i]),
		      strerror(errno));
		snprintf(path, sizeof path, "n/%s", raw[i]);
		CHECK(stat(path, &st) == 0 && st.st_size == i + 1, "%s by its path: %s", hex(raw[i]), strerror(errno));
	}

	snprintf(path, sizeof path, "n/%s", raw[0]);
	snprintf(to, sizeof to, "n/%s", renamed[0]);
	CHECK(rename(path, to) == 0, "%s", strerror(errno));
	errno = 0;
	CHECK(stat(path, &st) == -1 && errno == ENOENT, "the old name: %s", strerror(errno));
	CHECK(stat(to, &st) == 0 && st.st_size == 1, "the new name: %s", strerror(errno));
	hold_listing("n", renamed, NAMES, "renamed");

	CHECK(unlink(to) == 0, "%s", strerror(errno));
	CHECK(unlinkat(d, raw[1], 0) == 0, "%s", strerror(errno));
	hold_listing("n", 0, 0, "removed");
	close(d);
	CHECK(rmdir("n") == 0, "%s", strerror(errno));
}

/* The child of names_cwd and names_args: `argv[2]` is where it is, then the
 * two names, one of which is in its environment too. */
void child_names(int argc, char **argv)
{
	char cwd[ROOM];

	NEED(argc == 5, "%d", argc);
	CHECK(getcwd(cwd, sizeof cwd) && !strcmp(cwd, argv[2]), "the child is at %s", hex(cwd));
	CHECK(!strcmp(argv[3], raw[0]) && !strcmp(argv[4], raw[1]), "the arguments are %s and %s", hex(argv[3]),
	      hex(argv[4]));
	CHECK(getenv("RAW") && !strcmp(getenv("RAW"), raw[1]), "RAW is %s", getenv("RAW") ? hex(getenv("RAW")) : "unset");
}

static void hold_child(const char *where, const char *file, int search)
{
	char *argv[] = { (char *)self, "child-names", (char *)where, (char *)raw[0], (char *)raw[1], 0 };
	pid_t pid = 0;
	int st, err;

	NEED(setenv("RAW", raw[1], 1) == 0, "%s", strerror(errno));
	if (search)
		err = posix_spawnp(&pid, file, 0, 0, argv, environ);
	else
		err = posix_spawn(&pid, file, 0, 0, argv, environ);
	NEED(err == 0, "the spawn of %s: %s", file, strerror(err));
	st = finish(pid);
	CHECK(exited(st, 0), "%s", status_text(st));
}

/* A working directory of such a name: what `getcwd` answers, what a relative
 * path is taken from, and what a child is given. */
void names_cwd(void)
{
	char where[ROOM], got[ROOM], path[ROOM + 8];
	struct stat st;
	int fd;

	NEED(getcwd(where, sizeof where - sizeof raw_dir - 1), "%s", strerror(errno));
	strcat(strcat(where, "/"), raw_dir);
	NEED(mkdir(raw_dir, 0755) == 0, "%s", strerror(errno));
	NEED(chdir(raw_dir) == 0, "%s", strerror(errno));
	CHECK(getcwd(got, sizeof got) && !strcmp(got, where), "%s, not %s", hex(got), hex(where));
	fd = open("here", O_CREAT | O_EXCL | O_WRONLY, 0644);
	CHECK(fd >= 0, "%s", strerror(errno));
	close(fd);
	snprintf(path, sizeof path, "%s/here", where);
	CHECK(stat(path, &st) == 0, "%s", strerror(errno));
	hold_child(where, self, 0);
	CHECK(unlink("here") == 0 && chdir("..") == 0 && rmdir(raw_dir) == 0, "%s", strerror(errno));
}

/* Arguments and an environment of such bytes, to a program named by its path
 * and to one found past directories of such names. */
void names_args(void)
{
	char where[ROOM];

	NEED(getcwd(where, sizeof where), "%s", strerror(errno));
	hold_child(where, self, 0);
	NEED(setenv("PATH", "\xff:/\xc3:/bin", 1) == 0, "%s", strerror(errno));
	hold_child(where, strrchr(self, '/') + 1, 1);
}
