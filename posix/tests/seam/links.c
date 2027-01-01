/* Symbolic links, through the C library: made, read and followed, the calls
 * that do not follow the last name, a path that meets one in the middle or
 * goes up through one, the forty a walk follows and no more, a program started
 * by the path of one, and a tree walked without going through them. Every
 * link is made here, in the directory the program works in.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include "seam.h"

static void make_file(const char *path, const char *text)
{
	int fd = open(path, O_CREAT | O_EXCL | O_WRONLY, 0644);

	NEED(fd >= 0, "%s: %s", path, strerror(errno));
	NEED(write(fd, text, strlen(text)) == (ssize_t)strlen(text), "%s", strerror(errno));
	close(fd);
}

/* A link is made, read back as written (no NUL), and is itself a link. */
void links_made(void)
{
	char buf[64];
	struct stat st, lst;
	ssize_t n;
	int fd;

	make_file("ln-file", "contents");
	NEED(symlink("ln-file", "ln-a") == 0, "%s", strerror(errno));
	n = readlink("ln-a", buf, sizeof buf);
	CHECK(n == 7 && memcmp(buf, "ln-file", 7) == 0, "readlink answers %d", (int)n);
	CHECK(readlink("ln-a", buf, 3) == 3 && memcmp(buf, "ln-", 3) == 0, "as far as the buffer goes");
	errno = 0;
	CHECK(readlink("ln-file", buf, sizeof buf) == -1 && errno == EINVAL, "a file has no text: %s", strerror(errno));
	errno = 0;
	CHECK(readlink("ln-nothing", buf, sizeof buf) == -1 && errno == ENOENT, "nor has a name not there");
	errno = 0;
	CHECK(symlink("x", "ln-a") == -1 && errno == EEXIST, "a name that is there: %s", strerror(errno));
	errno = 0;
	CHECK(symlink("", "ln-empty") == -1 && errno == ENOENT, "an empty text: %s", strerror(errno));

	CHECK(lstat("ln-a", &lst) == 0 && S_ISLNK(lst.st_mode) && lst.st_size == 7, "lstat is of the link");
	CHECK(stat("ln-a", &st) == 0 && S_ISREG(st.st_mode) && st.st_size == 8, "stat is of the file");
	CHECK(fstatat(AT_FDCWD, "ln-a", &st, AT_SYMLINK_NOFOLLOW) == 0 && S_ISLNK(st.st_mode), "fstatat without following");

	fd = open("ln-a", O_RDONLY);
	CHECK(fd >= 0, "open follows: %s", strerror(errno));
	if (fd >= 0) {
		CHECK(read(fd, buf, 8) == 8 && memcmp(buf, "contents", 8) == 0, "and reads the file");
		close(fd);
	}
	errno = 0;
	CHECK(open("ln-a", O_RDONLY | O_NOFOLLOW) == -1 && errno == ELOOP, "O_NOFOLLOW of a link: %s", strerror(errno));
	fd = open("ln-file", O_RDONLY | O_NOFOLLOW);
	CHECK(fd >= 0, "O_NOFOLLOW of a file: %s", strerror(errno));
	if (fd >= 0)
		close(fd);
	errno = 0;
	CHECK(open("ln-a", O_CREAT | O_EXCL | O_WRONLY, 0644) == -1 && errno == EEXIST,
	      "O_CREAT | O_EXCL finds the link and not the file: %s", strerror(errno));

	/* A link to nothing is a link, and opening it creates what it names. */
	NEED(symlink("ln-made", "ln-dangling") == 0, "%s", strerror(errno));
	errno = 0;
	CHECK(stat("ln-dangling", &st) == -1 && errno == ENOENT, "a link to nothing: %s", strerror(errno));
	CHECK(lstat("ln-dangling", &st) == 0 && S_ISLNK(st.st_mode), "is still a link");
	fd = open("ln-dangling", O_CREAT | O_WRONLY, 0644);
	CHECK(fd >= 0 && access("ln-made", F_OK) == 0, "O_CREAT through it makes the file: %s", strerror(errno));
	if (fd >= 0)
		close(fd);

	/* What is not to go through a link is refused, and the file is not changed. */
	errno = 0;
	CHECK(fchmodat(AT_FDCWD, "ln-a", 0640, AT_SYMLINK_NOFOLLOW) == -1 && errno == EOPNOTSUPP,
	      "fchmodat of a link: %s", strerror(errno));
	CHECK(stat("ln-file", &st) == 0 && (st.st_mode & 0777) == 0644, "the file keeps its mode");
	CHECK(fchmodat(AT_FDCWD, "ln-a", 0600, 0) == 0 && stat("ln-file", &st) == 0 && (st.st_mode & 0777) == 0600,
	      "chmod through a link changes the file");
	errno = 0;
	CHECK(faccessat(AT_FDCWD, "ln-a", F_OK, AT_SYMLINK_NOFOLLOW) == -1 && errno == EOPNOTSUPP, "faccessat of a link");

	CHECK(unlink("ln-a") == 0 && access("ln-file", F_OK) == 0, "unlink removes the link, not the file");
	CHECK(unlink("ln-dangling") == 0 && unlink("ln-made") == 0 && unlink("ln-file") == 0, "%s", strerror(errno));
}

/* A path that meets links: in the middle, relative, with `..` after one, and
 * through the forty. */
void links_walk(void)
{
	char buf[PATH_MAX];
	char home[PATH_MAX];
	struct stat st;
	char name[16];
	char prev[16];
	int i;

	NEED(mkdir("lw", 0755) == 0 && mkdir("lw/d", 0755) == 0 && mkdir("lw/d/e", 0755) == 0, "%s", strerror(errno));
	make_file("lw/d/f", "f");
	NEED(symlink("d", "lw/rel") == 0, "%s", strerror(errno));
	NEED(symlink("d/e", "lw/deep") == 0, "%s", strerror(errno));
	NEED(symlink("../f", "lw/d/e/up") == 0, "%s", strerror(errno));
	CHECK(stat("lw/rel/f", &st) == 0, "a relative link in the middle: %s", strerror(errno));
	CHECK(stat("lw/deep/up", &st) == 0, "a text that goes up: %s", strerror(errno));
	CHECK(stat("lw/deep/../f", &st) == 0, "`..` after a link is the directory above its target: %s", strerror(errno));
	CHECK(stat("lw/deep/../e", &st) == 0, "so `lw/e` is not looked for: %s", strerror(errno));
	errno = 0;
	CHECK(stat("lw/deep/../rel", &st) == -1 && errno == ENOENT, "and the one above the link is not the one asked: %s",
	      strerror(errno));
	CHECK(realpath("lw/deep/up", buf) != NULL && strcmp(buf + strlen(buf) - 6, "lw/d/f") == 0,
	      "realpath is the real path: %s", buf);

	NEED(getcwd(home, sizeof home) != NULL, "%s", strerror(errno));
	NEED(chdir("lw/deep") == 0, "%s", strerror(errno));
	CHECK(getcwd(buf, sizeof buf) != NULL && strcmp(buf + strlen(buf) - 6, "lw/d/e") == 0,
	      "the working directory is the real one: %s", buf);
	CHECK(stat("../f", &st) == 0, "and `..` from it goes up from there: %s", strerror(errno));
	NEED(chdir(home) == 0, "%s", strerror(errno));

	/* The forty a walk follows, and no more. */
	NEED(symlink("lw/d/f", "lw-l0") == 0, "%s", strerror(errno));
	for (i = 1; i <= 40; i++) {
		snprintf(prev, sizeof prev, "lw-l%d", i - 1);
		snprintf(name, sizeof name, "lw-l%d", i);
		NEED(symlink(prev, name) == 0, "%s", strerror(errno));
	}
	CHECK(stat("lw-l39", &st) == 0, "forty links are followed: %s", strerror(errno));
	errno = 0;
	CHECK(stat("lw-l40", &st) == -1 && errno == ELOOP, "a forty-first is ELOOP: %s", strerror(errno));
	NEED(symlink("lw-loop-b", "lw-loop-a") == 0 && symlink("lw-loop-a", "lw-loop-b") == 0, "%s", strerror(errno));
	errno = 0;
	CHECK(stat("lw-loop-a", &st) == -1 && errno == ELOOP, "a loop: %s", strerror(errno));
	for (i = 0; i <= 40; i++) {
		snprintf(name, sizeof name, "lw-l%d", i);
		unlink(name);
	}
	unlink("lw-loop-a");
	unlink("lw-loop-b");
	unlink("lw/d/e/up");
	unlink("lw/deep");
	unlink("lw/rel");
	unlink("lw/d/f");
	rmdir("lw/d/e");
	rmdir("lw/d");
	rmdir("lw");
}

/* Names: a link is renamed and linked as the link it is, a link to a
 * directory is no directory for `rmdir`, and `linkat` follows on request. In a
 * directory held open, links are made and read where it is now, also when it
 * has moved and another has its name. */
void links_names(void)
{
	char buf[32];
	struct stat a, b;
	int dir;

	make_file("ln2-file", "abc");
	NEED(mkdir("ln2-dir", 0755) == 0, "%s", strerror(errno));
	NEED(symlink("ln2-file", "ln2-a") == 0 && symlink("ln2-dir", "ln2-d") == 0, "%s", strerror(errno));

	CHECK(rename("ln2-a", "ln2-b") == 0, "rename of a link: %s", strerror(errno));
	CHECK(lstat("ln2-b", &a) == 0 && S_ISLNK(a.st_mode) && access("ln2-file", F_OK) == 0, "moves the link");
	CHECK(readlink("ln2-b", buf, sizeof buf) == 8, "with its text");
	errno = 0;
	CHECK(rmdir("ln2-d") == -1 && errno == ENOTDIR, "rmdir of a link to a directory: %s", strerror(errno));
	errno = 0;
	CHECK(mkdir("ln2-d", 0755) == -1 && errno == EEXIST, "mkdir over a link: %s", strerror(errno));

	CHECK(link("ln2-b", "ln2-c") == 0 && lstat("ln2-c", &a) == 0 && S_ISLNK(a.st_mode), "link of a link makes a link: %s", strerror(errno));
	CHECK(linkat(AT_FDCWD, "ln2-b", AT_FDCWD, "ln2-e", AT_SYMLINK_FOLLOW) == 0 && lstat("ln2-e", &a) == 0 &&
	      S_ISREG(a.st_mode), "with AT_SYMLINK_FOLLOW a name of the file: %s", strerror(errno));
	CHECK(stat("ln2-file", &b) == 0 && a.st_ino == b.st_ino, "the same file");

	NEED(symlink("held", "ln2-dir/l") == 0, "%s", strerror(errno));
	dir = open("ln2-dir", O_RDONLY | O_DIRECTORY);
	NEED(dir >= 0 && rename("ln2-dir", "ln2-moved") == 0 && mkdir("ln2-dir", 0755) == 0 &&
	     symlink("another", "ln2-dir/l") == 0, "%s", strerror(errno));
	CHECK(readlinkat(dir, "l", buf, sizeof buf) == 4 && memcmp(buf, "held", 4) == 0,
	      "readlinkat in a directory that has moved: %s", strerror(errno));
	CHECK(symlinkat("x", dir, "made") == 0 && lstat("ln2-moved/made", &a) == 0 && lstat("ln2-dir/made", &a) == -1,
	      "symlinkat in it: %s", strerror(errno));
	close(dir);
	CHECK(unlink("ln2-moved/l") == 0 && unlink("ln2-moved/made") == 0 && rmdir("ln2-moved") == 0 &&
	      unlink("ln2-dir/l") == 0, "%s", strerror(errno));

	CHECK(unlink("ln2-b") == 0 && unlink("ln2-c") == 0 && unlink("ln2-e") == 0 && unlink("ln2-d") == 0 &&
	      unlink("ln2-file") == 0 && rmdir("ln2-dir") == 0, "%s", strerror(errno));
}

/* A program started by the path of a link is the file's, and knows itself by
 * the name it was called by. */
void links_spawn(void)
{
	char *argv[4];
	pid_t pid = 0;
	int err, st;

	NEED(mkdir("ls-bin", 0755) == 0, "%s", strerror(errno));
	NEED(symlink(self, "ls-prog") == 0, "%s", strerror(errno));
	NEED(symlink("ls-bin", "ls-dir") == 0 && symlink(self, "ls-bin/prog") == 0, "%s", strerror(errno));

	argv[0] = "ls-prog";
	argv[1] = "child-argv0";
	argv[2] = "ls-prog";
	argv[3] = 0;
	err = posix_spawn(&pid, "ls-prog", 0, 0, argv, environ);
	NEED(err == 0, "spawn by a link: %s", strerror(err));
	st = finish(pid);
	CHECK(exited(st, 0), "the program knows the name it was called by: %s", status_text(st));

	argv[0] = "ls-dir/prog";
	argv[2] = "ls-dir/prog";
	err = posix_spawn(&pid, "ls-dir/prog", 0, 0, argv, environ);
	NEED(err == 0, "spawn through a directory that is a link: %s", strerror(err));
	st = finish(pid);
	CHECK(exited(st, 0), "%s", status_text(st));

	/* A search path through a link. */
	argv[0] = "prog";
	argv[2] = "prog";
	setenv("PATH", "ls-dir", 1);
	err = posix_spawnp(&pid, "prog", 0, 0, argv, environ);
	NEED(err == 0, "posix_spawnp through a PATH entry that is a link: %s", strerror(err));
	st = finish(pid);
	CHECK(exited(st, 0), "%s", status_text(st));

	NEED(symlink("nothing", "ls-broken") == 0, "%s", strerror(errno));
	err = posix_spawn(&pid, "ls-broken", 0, 0, argv, environ);
	CHECK(err == ENOENT, "a link to nothing: %s", strerror(err));
	unlink("ls-broken");
	unlink("ls-bin/prog");
	unlink("ls-dir");
	unlink("ls-prog");
	rmdir("ls-bin");
}

static int seen_links, seen_names;

static int visit(const char *path, const struct stat *st, int kind, struct FTW *w)
{
	(void)st;
	(void)w;
	if (kind == FTW_SL)
		seen_links++;
	if (strstr(path, "f-in-target"))
		seen_names++;
	return 0;
}

/* A tree walked without following links meets them and goes no further, and a
 * removal of the tree removes each link and nothing behind one. */
void links_tree(void)
{
	struct stat st;

	NEED(mkdir("lt", 0755) == 0 && mkdir("lt-target", 0755) == 0, "%s", strerror(errno));
	make_file("lt-target/f-in-target", "x");
	NEED(symlink("../lt-target", "lt/out") == 0, "%s", strerror(errno));
	make_file("lt/plain", "p");

	seen_links = seen_names = 0;
	CHECK(nftw("lt", visit, 8, 0) == 0, "%s", strerror(errno));
	CHECK(seen_names == 1, "nftw following them goes through a link to a directory: %d", seen_names);
	NEED(symlink("/", "lt/root") == 0, "%s", strerror(errno));
	seen_links = seen_names = 0;
	CHECK(nftw("lt", visit, 8, FTW_PHYS) == 0, "%s", strerror(errno));
	CHECK(seen_links == 2 && seen_names == 0, "nftw with FTW_PHYS: %d links, %d names behind them", seen_links,
	      seen_names);

	CHECK(unlink("lt/out") == 0 && unlink("lt/root") == 0 && unlink("lt/plain") == 0 && rmdir("lt") == 0,
	      "the links are removed by their names: %s", strerror(errno));
	CHECK(stat("lt-target/f-in-target", &st) == 0 && stat("/", &st) == 0, "and what they led to is there");
	unlink("lt-target/f-in-target");
	rmdir("lt-target");
}
