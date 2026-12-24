/* Directory streams: a directory whose listing takes several answers of the
 * largest size a file server gives, read whole, rewound part way, and emptied
 * as it is read.
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "seam.h"

/* A record of the listing is its name and about twenty bytes more, so these
 * take some 13 KiB, more than one answer of 8 KiB. */
#define COUNT 100
#define NAME_ROOM 200

/* The name of file `i`: its number, then letters, 24 to 180 bytes. */
static void name_of(int i, char *name)
{
	int n = 24 + (i * 53) % 157, j;

	sprintf(name, "%03d-", i);
	for (j = 4; j < n; j++)
		name[j] = (char)('a' + (i + j) % 26);
	name[n] = 0;
}

static void make_files(const char *dir)
{
	char name[NAME_ROOM];
	int i, d;

	NEED(mkdir(dir, 0755) == 0, "%s", strerror(errno));
	d = open(dir, O_RDONLY | O_DIRECTORY);
	NEED(d >= 0, "%s", strerror(errno));
	for (i = 0; i < COUNT; i++) {
		int fd;

		name_of(i, name);
		fd = openat(d, name, O_CREAT | O_EXCL | O_WRONLY, 0644);
		NEED(fd >= 0, "file %d: %s", i, strerror(errno));
		close(fd);
	}
	close(d);
}

static void remove_files(const char *dir)
{
	char path[NAME_ROOM + 20], name[NAME_ROOM];
	int i;

	for (i = 0; i < COUNT; i++) {
		name_of(i, name);
		snprintf(path, sizeof path, "%s/%s", dir, name);
		unlink(path);
	}
}

/* The number of the file named `name`, or -1 for a name that is none's. */
static int index_of(const char *name)
{
	char want[NAME_ROOM];
	int i = atoi(name);

	if (i < 0 || i >= COUNT)
		return -1;
	name_of(i, want);
	return strcmp(want, name) == 0 ? i : -1;
}

static int is_dots(const char *name)
{
	return strcmp(name, ".") == 0 || strcmp(name, "..") == 0;
}

/* Holds that each of the files was seen `want` times, and no other name. */
static void hold_seen(const int *seen, int others, const char *what)
{
	int i;

	for (i = 0; i < COUNT; i++)
		CHECK(seen[i] == 1, "%s: file %d %d times", what, i, seen[i]);
	CHECK(others == 0, "%s: %d names that are no file's", what, others);
}

/* Reads `d` to its end, counting each file. Answers the names that are no
 * file's. */
static int count_rest(DIR *d, int *seen)
{
	struct dirent *e;
	int others = 0;

	errno = 0;
	while ((e = readdir(d))) {
		int i = index_of(e->d_name);

		if (i >= 0)
			seen[i]++;
		else if (!is_dots(e->d_name))
			others++;
		errno = 0;
	}
	CHECK(errno == 0, "the end of the listing: %s", strerror(errno));
	return others;
}

void dirent_large(void)
{
	static _Alignas(8) char buf[8192];
	int seen[COUNT] = { 0 }, others, answers = 0, compared = 0, fd;
	size_t total = 0;
	struct dirent *e;
	ssize_t n;
	DIR *d;

	make_files("d");
	d = opendir("d");
	NEED(d, "%s", strerror(errno));
	others = count_rest(d, seen);
	hold_seen(seen, others, "readdir");
	CHECK(!readdir(d), "an entry after the end");

	/* What an entry says of a file is what the file says of itself. */
	rewinddir(d);
	while ((e = readdir(d))) {
		struct stat st;

		if (is_dots(e->d_name))
			continue;
		CHECK(e->d_type == DT_REG || e->d_type == DT_UNKNOWN, "%.8s has type %d", e->d_name, e->d_type);
		NEED(fstatat(dirfd(d), e->d_name, &st, 0) == 0, "%.8s: %s", e->d_name, strerror(errno));
		CHECK(S_ISREG(st.st_mode), "%.8s has mode %o", e->d_name, (unsigned)st.st_mode);
		compared++;
	}
	CHECK(compared == COUNT, "%d of %d files compared", compared, COUNT);
	fd = dirfd(d);
	CHECK(closedir(d) == 0, "%s", strerror(errno));
	CHECK(fcntl(fd, F_GETFD) == -1 && errno == EBADF, "closedir left %d open", fd);

	/* The same through whole answers, which the listing does not fit one
	 * of. */
	memset(seen, 0, sizeof seen);
	others = 0;
	fd = open("d", O_RDONLY | O_DIRECTORY);
	NEED(fd >= 0, "%s", strerror(errno));
	while ((n = posix_getdents(fd, buf, sizeof buf, 0)) > 0) {
		ssize_t at = 0;

		answers++;
		total += (size_t)n;
		while (at < n) {
			struct posix_dent *p = (struct posix_dent *)(buf + at);
			int i = index_of(p->d_name);

			if (i >= 0)
				seen[i]++;
			else if (!is_dots(p->d_name))
				others++;
			NEED(p->d_reclen > 0, "a record of no length at %d", (int)at);
			at += p->d_reclen;
		}
		CHECK(at == n, "the records end at %d of %d", (int)at, (int)n);
	}
	CHECK(n == 0, "%s", strerror(errno));
	CHECK(answers > 1 && total > sizeof buf, "%d answers of %zu bytes", answers, total);
	hold_seen(seen, others, "posix_getdents");
	close(fd);
	remove_files("d");
	CHECK(rmdir("d") == 0, "%s", strerror(errno));
}

void dirent_rewind(void)
{
	int seen[COUNT] = { 0 }, i, others, fd, found = 0, gone = -1;
	char path[NAME_ROOM + 4], next[NAME_ROOM] = "", name[NAME_ROOM];
	struct dirent *e = 0;
	DIR *d;

	make_files("d");
	d = opendir("d");
	NEED(d, "%s", strerror(errno));
	for (i = 0; i < COUNT / 2; i++) {
		NEED((e = readdir(d)), "entry %d", i);
		if (!is_dots(e->d_name))
			strcpy(next, e->d_name);
	}

	/* Rewound part way, the stream reads the directory as it is now: a file
	 * made since is there, and one removed since is not. */
	fd = open("d/made", O_CREAT | O_WRONLY, 0644);
	NEED(fd >= 0, "%s", strerror(errno));
	close(fd);
	gone = index_of(next);
	NEED(gone >= 0, "%.8s", next);
	name_of(gone, name);
	snprintf(path, sizeof path, "d/%s", name);
	NEED(unlink(path) == 0, "%s", strerror(errno));
	rewinddir(d);
	others = count_rest(d, seen);
	CHECK(others == 1, "%d names beside the files, where `made` is one", others);
	CHECK(seen[gone] == 0, "the removed file %d is listed", gone);
	seen[gone]++;
	hold_seen(seen, 0, "after rewinddir");
	rewinddir(d);
	while ((e = readdir(d)))
		if (!strcmp(e->d_name, "made"))
			found++;
	CHECK(found == 1, "the made file is listed %d times", found);
	closedir(d);
	unlink("d/made");
	remove_files("d");
	rmdir("d");
}

/* A place told is a place gone back to: the entry after it is read again,
 * from the middle of the listing. */
void dirent_seek(void)
{
	char next[NAME_ROOM];
	struct dirent *e;
	long place;
	DIR *d;
	int i;

	make_files("d");
	d = opendir("d");
	NEED(d, "%s", strerror(errno));
	for (i = 0; i < COUNT / 2; i++)
		NEED(readdir(d), "entry %d", i);
	place = telldir(d);
	NEED((e = readdir(d)), "the entry after the place");
	strcpy(next, e->d_name);
	for (i = 0; i < COUNT / 4; i++)
		NEED(readdir(d), "entry %d after the place", i);
	seekdir(d, place);
	NEED((e = readdir(d)), "the entry at the place");
	CHECK(!strcmp(e->d_name, next), "%.8s, not %.8s", e->d_name, next);
	closedir(d);
	remove_files("d");
	rmdir("d");
}

/* An entry's serial number is its file's. */
void dirent_serial(void)
{
	static const char *const dirs[] = { ".", "/etc" };
	int i;

	close(open("one", O_CREAT | O_WRONLY, 0644));
	link("one", "two");
	for (i = 0; i < 2; i++) {
		DIR *d = opendir(dirs[i]);
		struct dirent *e;

		NEED(d, "%s", strerror(errno));
		while ((e = readdir(d))) {
			struct stat st;

			if (is_dots(e->d_name))
				continue;
			NEED(fstatat(dirfd(d), e->d_name, &st, 0) == 0, "%s: %s", e->d_name, strerror(errno));
			CHECK(e->d_ino == st.st_ino, "%s is %lu listed and %lu itself", e->d_name,
			      (unsigned long)e->d_ino, (unsigned long)st.st_ino);
		}
		closedir(d);
	}
	unlink("one");
	unlink("two");
}

/* Each entry is removed as it is read, as `rm -r` does: no removal hides an
 * entry not yet read. */
void dirent_remove(void)
{
	int seen[COUNT] = { 0 }, others = 0;
	struct dirent *e;
	DIR *d;

	make_files("d");
	d = opendir("d");
	NEED(d, "%s", strerror(errno));
	while ((e = readdir(d))) {
		int i = index_of(e->d_name);

		if (is_dots(e->d_name))
			continue;
		if (i >= 0)
			seen[i]++;
		else
			others++;
		CHECK(unlinkat(dirfd(d), e->d_name, 0) == 0, "%.8s: %s", e->d_name, strerror(errno));
	}
	hold_seen(seen, others, "a listing that removes");
	rewinddir(d);
	while ((e = readdir(d)))
		CHECK(is_dots(e->d_name), "%.8s is left", e->d_name);
	closedir(d);
	CHECK(rmdir("d") == 0, "%s", strerror(errno));
}

static int not_dots(const struct dirent *e)
{
	return !is_dots(e->d_name);
}

void dirent_kinds(void)
{
	struct dirent **list = 0, *e;
	int n, i, etc = -1, tmp = -1, fd;
	DIR *d;

	/* The root of the archive, sorted, with the directories other servers
	 * are mounted at among its names. POSIX lets an entry's type be
	 * unknown; the file servers name it, and `rm -r` saves a `stat` by it. */
	n = scandir("/", &list, not_dots, alphasort);
	CHECK(n >= 4, "%d entries: %s", n, strerror(errno));
	for (i = 0; i < n; i++) {
		if (i > 0)
			CHECK(strcmp(list[i - 1]->d_name, list[i]->d_name) < 0, "%s before %s",
			      list[i - 1]->d_name, list[i]->d_name);
		if (!strcmp(list[i]->d_name, "etc"))
			etc = list[i]->d_type;
		if (!strcmp(list[i]->d_name, "tmp"))
			tmp = list[i]->d_type;
	}
	CHECK(etc == DT_DIR && tmp == DT_DIR, "etc has type %d and tmp %d", etc, tmp);
	for (i = 0; i < n; i++)
		free(list[i]);
	free(list);

	/* A stream of a descriptor: a directory with nothing in it, then with a
	 * directory in it. */
	NEED(mkdir("e", 0755) == 0, "%s", strerror(errno));
	fd = open("e", O_RDONLY | O_DIRECTORY);
	d = fdopendir(fd);
	NEED(d, "%s", strerror(errno));
	CHECK(dirfd(d) == fd, "%d, not %d", dirfd(d), fd);
	errno = 0;
	while ((e = readdir(d)))
		CHECK(is_dots(e->d_name), "%s in an empty directory", e->d_name);
	CHECK(errno == 0, "%s", strerror(errno));
	NEED(mkdirat(fd, "in", 0755) == 0, "%s", strerror(errno));
	rewinddir(d);
	n = 0;
	while ((e = readdir(d))) {
		if (is_dots(e->d_name))
			continue;
		CHECK(!strcmp(e->d_name, "in") && (e->d_type == DT_DIR || e->d_type == DT_UNKNOWN), "%s, type %d",
		      e->d_name, e->d_type);
		n++;
	}
	CHECK(n == 1, "%d entries", n);
	closedir(d);
	rmdir("e/in");
	rmdir("e");
	errno = 0;
	CHECK(!opendir("e") && errno == ENOENT, "%s", strerror(errno));
}

/* What `errno` was at each call of the filter below. */
static int seen_errno, filtered;

static int keep_etc(const struct dirent *e)
{
	filtered++;
	if (errno == 0)
		seen_errno++;
	return !strcmp(e->d_name, "etc");
}

/* No function sets `errno` to 0, and the filter of a scan is a place where a
 * program can look. */
void dirent_scan(void)
{
	struct dirent **list = 0;
	int n;

	errno = ERANGE;
	n = scandir("/", &list, keep_etc, alphasort);
	CHECK(n == 1 && !strcmp(list[0]->d_name, "etc") && errno == ERANGE, "%d entries: %s", n, strerror(errno));
	CHECK(filtered > 1 && seen_errno == 0, "errno was 0 at %d of the filter's %d calls", seen_errno, filtered);
	if (n == 1)
		free(list[0]);
	free(list);
}
