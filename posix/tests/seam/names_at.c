/* Names in a directory held open. A program that goes down a tree has to be
 * sure that the directory it looked at is the one it works in, and a tree
 * deeper than a path can be has to be walked at all: the names are asked of
 * the directory's own server, which keeps the directory wherever it is moved.
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "seam.h"

#define LEVELS 42
#define LEVEL_BYTES 100

static int exists_at(int d, const char *name)
{
	struct stat st;

	return fstatat(d, name, &st, 0) == 0;
}

/* A tree of 42 levels of a hundred bytes is made, a file at its foot, and
 * removed again, with no path of it ever made: more than PATH_MAX bytes down,
 * the directories are held by their descriptors and `..` goes back up. */
void names_deep(void)
{
	char name[LEVEL_BYTES + 1];
	struct stat st;
	int top, here, next, i, fd;

	memset(name, 'd', LEVEL_BYTES);
	name[LEVEL_BYTES] = 0;
	NEED(mkdir("deep", 0755) == 0, "%s", strerror(errno));
	top = open("deep", O_RDONLY | O_DIRECTORY);
	NEED(top >= 0, "%s", strerror(errno));
	here = top;
	for (i = 0; i < LEVELS; i++) {
		NEED(mkdirat(here, name, 0755) == 0, "level %d: %s", i, strerror(errno));
		next = openat(here, name, O_RDONLY | O_DIRECTORY);
		NEED(next >= 0, "level %d opens: %s", i, strerror(errno));
		if (here != top)
			close(here);
		here = next;
	}
	CHECK((size_t)LEVELS * (LEVEL_BYTES + 1) > PATH_MAX, "the tree is deeper than a path");

	fd = openat(here, "leaf", O_CREAT | O_EXCL | O_WRONLY, 0644);
	NEED(fd >= 0, "%s", strerror(errno));
	CHECK(write(fd, "123", 3) == 3, "%s", strerror(errno));
	close(fd);
	CHECK(fstatat(here, "leaf", &st, 0) == 0 && st.st_size == 3, "the file's size: %s", strerror(errno));
	CHECK(fchmodat(here, "leaf", 0600, 0) == 0, "chmod by a name: %s", strerror(errno));
	CHECK(faccessat(here, "leaf", R_OK, 0) == 0, "access by a name: %s", strerror(errno));
	CHECK(renameat(here, "leaf", here, "moved") == 0 && exists_at(here, "moved") && !exists_at(here, "leaf"),
	      "rename within it: %s", strerror(errno));

	/* A path of the descriptor's own cannot be made, and says so. */
	errno = 0;
	CHECK(fchdir(here) == -1 && errno == ENAMETOOLONG, "no working directory there: %s", strerror(errno));
	errno = 0;
	CHECK(fstatat(here, "a/b", &st, 0) == -1 && errno == ENAMETOOLONG, "a path of two names has no base: %s",
	      strerror(errno));

	CHECK(unlinkat(here, "moved", 0) == 0, "unlink by a name: %s", strerror(errno));
	for (i = 0; i < LEVELS; i++) {
		next = openat(here, "..", O_RDONLY | O_DIRECTORY);
		NEED(next >= 0, "`..` at level %d: %s", LEVELS - i, strerror(errno));
		close(here);
		here = next;
		CHECK(unlinkat(here, name, AT_REMOVEDIR) == 0, "the level below is removed by its name: %s",
		      strerror(errno));
	}
	close(here);
	CHECK(rmdir("deep") == 0, "%s", strerror(errno));
	CHECK(!exists_at(AT_FDCWD, "deep"), "nothing is left");
}

/* A directory held open is the one that was opened, wherever it is now: a
 * rename of it, and its removal, are met by names in it; and a file goes from
 * one held directory to another by name. */
void names_held(void)
{
	struct stat st;
	int a, b, fd;

	NEED(mkdir("ha", 0755) == 0 && mkdir("hb", 0755) == 0, "%s", strerror(errno));
	a = open("ha", O_RDONLY | O_DIRECTORY);
	b = open("hb", O_RDONLY | O_DIRECTORY);
	NEED(a >= 0 && b >= 0, "%s", strerror(errno));
	fd = openat(a, "f", O_CREAT | O_EXCL | O_WRONLY, 0644);
	NEED(fd >= 0, "%s", strerror(errno));
	close(fd);

	CHECK(renameat(a, "f", b, "g") == 0, "a file moves between two held directories: %s", strerror(errno));
	CHECK(exists_at(b, "g") && !exists_at(a, "f") && stat("hb/g", &st) == 0, "to the second and out of the first");
	CHECK(linkat(b, "g", a, "h", 0) == 0 && stat("ha/h", &st) == 0, "and a link back: %s", strerror(errno));
	errno = 0;
	CHECK(linkat(b, "g", a, "h", 0) == -1 && errno == EEXIST, "to a name that is there: %s", strerror(errno));
	CHECK(unlinkat(a, "h", 0) == 0, "%s", strerror(errno));

	/* The directory is renamed, and its name is then in the new place. */
	CHECK(rename("hb", "hc") == 0, "%s", strerror(errno));
	CHECK(exists_at(b, "g"), "a name in a renamed directory is found");
	CHECK(mkdirat(b, "sub", 0755) == 0 && stat("hc/sub", &st) == 0, "and made where it is now: %s",
	      strerror(errno));
	errno = 0;
	CHECK(stat("hb/sub", &st) == -1 && errno == ENOENT, "not where it was: %s", strerror(errno));
	CHECK(unlinkat(b, "sub", AT_REMOVEDIR) == 0 && unlinkat(b, "g", 0) == 0, "%s", strerror(errno));

	/* It is removed: no name is in it. */
	CHECK(rmdir("hc") == 0, "%s", strerror(errno));
	errno = 0;
	CHECK(mkdirat(b, "x", 0755) == -1 && errno == ENOENT, "nothing is made in a removed directory: %s",
	      strerror(errno));
	errno = 0;
	CHECK(fstatat(b, "x", &st, 0) == -1 && errno == ENOENT, "and none is found: %s", strerror(errno));
	close(b);
	close(a);
	CHECK(rmdir("ha") == 0, "%s", strerror(errno));
}
