/* The files of the backend through musl, as a program `procd` spawns from the
 * image's archive: its fd 1 is a sink its parent serves, which takes a line of
 * up to about 100 bytes a `write`, so the program writes each line with its
 * own `write`.
 *
 * With no argument it holds every check below and exits 55 only when each held;
 * a check that fails says so on its line. With an argument it does the one
 * thing the argument names and has the kernel end it for it:
 *
 *   bad-read-unmapped   a `read` into an address nothing maps
 *   bad-read-rodata     a `read` into a string literal, which is read-only
 *   bad-write-unmapped  a `write` of 200 bytes, which are lent, from an
 *                       address nothing maps
 *   bad-stat-path       a `stat` of a path that is not in the process's memory
 *   bad-pipe-broken     a `write` to a pipe whose reader is closed, which
 *                       raises SIGPIPE
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <termios.h>
#include <unistd.h>

static int checks;
static int failures;

static void say(const char *s)
{
	write(1, s, strlen(s));
}

/* One line: "files: WHAT", or "files: FAILED WHAT" when the check did not
 * hold. */
static void check(int ok, const char *what)
{
	char line[100];
	size_t n = 0;
	const char *head = ok ? "files: " : "files: FAILED ";

	checks++;
	if (!ok)
		failures++;
	while (*head && n < sizeof line - 1)
		line[n++] = *head++;
	while (*what && n < sizeof line - 2)
		line[n++] = *what++;
	line[n++] = '\n';
	write(1, line, n);
}

static int fails_with(int r, int err)
{
	return r < 0 && errno == err;
}

static char buf[20000];
static char other[20000];

static void fill(char *p, int n, int seed)
{
	for (int i = 0; i < n; i++)
		p[i] = (char)((i * 7 + seed) % 251);
}

static int zeros(const char *p, int n)
{
	for (int i = 0; i < n; i++)
		if (p[i] != 0)
			return 0;
	return 1;
}

static int same(const char *a, const char *b, int n)
{
	return memcmp(a, b, n) == 0;
}

/* The archive: /etc/motd is "hello, archive\n". */
static void archive(void)
{
	struct stat st;
	int fd = open("/etc/motd", O_RDONLY);

	check(fd == 0, "open of an archive file takes the lowest fd");
	check(fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size == 15,
	      "fstat: a regular file of 15 bytes");
	check(read(fd, buf, 100) == 15 && memcmp(buf, "hello, archive\n", 15) == 0,
	      "read answers the whole file");
	check(read(fd, buf, 100) == 0, "read at the end is 0");
	check(lseek(fd, 7, SEEK_SET) == 7 && read(fd, buf, 7) == 7 && memcmp(buf, "archive", 7) == 0,
	      "lseek then read");
	check(lseek(fd, 0, SEEK_END) == 15, "lseek to the end answers the size");
	check(pread(fd, buf, 5, 0) == 5 && memcmp(buf, "hello", 5) == 0, "pread at 0");
	check(lseek(fd, 0, SEEK_CUR) == 15, "pread moved no offset");
	check(write(fd, "x", 1) < 0 && (errno == EBADF || errno == EROFS), "write to a read-only open fails");

	int d = dup(fd);
	check(d == 2, "dup answers the lowest free fd");
	check(lseek(fd, 0, SEEK_SET) == 0 && read(d, buf, 5) == 5 && read(fd, buf + 5, 2) == 2
	      && memcmp(buf, "hello, ", 7) == 0, "a dup shares the offset");
	check(close(fd) == 0 && read(d, buf, 2) == 2 && memcmp(buf, "ar", 2) == 0,
	      "closing one fd leaves the description to the other");
	check(fails_with(read(fd, buf, 1), EBADF), "read of a closed fd is EBADF");
	check(close(d) == 0 && fails_with(close(d), EBADF), "close twice is EBADF the second time");

	check(fails_with(open("/etc/nothing", O_RDONLY), ENOENT), "open of a missing file is ENOENT");
	check(fails_with(open("/etc/motd/x", O_RDONLY), ENOTDIR), "a path through a file is ENOTDIR");
	check(fails_with(open("/etc/new", O_CREAT | O_WRONLY, 0644), EROFS), "create in the archive is EROFS");
	check(fails_with(mkdir("/etc/dir", 0755), EROFS), "mkdir in the archive is EROFS");
	check(fails_with(unlink("/etc/motd"), EROFS), "unlink in the archive is EROFS");
	check(access("/etc/motd", R_OK) == 0 && fails_with(access("/etc/none", F_OK), ENOENT),
	      "access");

	struct statfs sf;
	check(statfs("/", &sf) == 0 && sf.f_bsize > 0 && sf.f_blocks > 0, "statfs of the archive has counts");
}

/* fcntl and the descriptor calls on one open file. */
static void descriptors(void)
{
	int fd = open("/etc/motd", O_RDONLY);
	int e;

	check(fd >= 0, "open for the descriptor calls");
	check(fcntl(fd, F_GETFD) == 0, "FD_CLOEXEC is off");
	check(fcntl(fd, F_SETFD, FD_CLOEXEC) == 0 && fcntl(fd, F_GETFD) == FD_CLOEXEC, "F_SETFD");
	e = fcntl(fd, F_DUPFD, 10);
	check(e == 10 && fcntl(e, F_GETFD) == 0, "F_DUPFD takes the lowest fd from 10");
	int c = fcntl(fd, F_DUPFD_CLOEXEC, 10);
	check(c == 11 && fcntl(c, F_GETFD) == FD_CLOEXEC, "F_DUPFD_CLOEXEC");
	check((fcntl(fd, F_GETFL) & O_ACCMODE) == O_RDONLY, "F_GETFL has the access mode");
	check(dup2(fd, 20) == 20 && fcntl(20, F_GETFD) == 0, "dup2 onto a free fd");
	check(dup3(fd, 21, O_CLOEXEC) == 21 && fcntl(21, F_GETFD) == FD_CLOEXEC, "dup3 with O_CLOEXEC");
	check(dup2(fd, fd) == fd, "dup2 onto itself answers it");
	check(fails_with(dup3(fd, fd, 0), EINVAL), "dup3 onto itself is EINVAL");
	check(fails_with(dup(99), EBADF), "dup of a closed fd is EBADF");
	check(fails_with(fcntl(fd, 9999), EINVAL), "an unknown command is EINVAL");
	close(fd);
	close(e);
	close(c);
	close(20);
	close(21);
}

/* tmpfs: files made, written and read back across the 4 KiB and 8 KiB
 * limits. */
static void tmpfs(void)
{
	struct stat st;
	int fd;

	check(mkdir("/tmp/d", 0755) == 0, "mkdir in tmpfs");
	check(stat("/tmp/d", &st) == 0 && S_ISDIR(st.st_mode), "stat of a directory");
	check(fails_with(mkdir("/tmp/d", 0755), EEXIST), "mkdir again is EEXIST");

	fd = open("/tmp/d/f", O_CREAT | O_EXCL | O_RDWR, 0644);
	check(fd >= 0, "create a file");
	fill(buf, 10000, 1);
	check(write(fd, buf, 100) == 100, "write 100 bytes");
	check(write(fd, buf + 100, 4000) == 4000, "write 4000");
	check(write(fd, buf + 4100, 5900) == 5900, "write 5900 across 8 KiB of the file");
	check(fstat(fd, &st) == 0 && st.st_size == 10000, "its size is 10000");
	check(lseek(fd, 0, SEEK_SET) == 0, "rewind");
	memset(other, 0, sizeof other);
	check(read(fd, other, 10000) == 10000 && same(buf, other, 10000), "read 10000 back");
	check(lseek(fd, 0, SEEK_CUR) == 10000, "the offset is at the end");
	check(pwrite(fd, "tail", 4, 9998) == 4 && pread(fd, other, 6, 9996) == 6
	      && memcmp(other + 2, "tail", 4) == 0, "pwrite past the end grows it");
	check(fstat(fd, &st) == 0 && st.st_size == 10002, "the size is 10002");
	check(lseek(fd, 0, SEEK_CUR) == 10000, "pwrite moved no offset");
	check(write(fd, "ab", 2) == 2 && lseek(fd, 0, SEEK_CUR) == 10002, "write at the offset");
	close(fd);

	fd = open("/tmp/d/f", O_WRONLY | O_APPEND);
	check(fd >= 0 && write(fd, "end", 3) == 3, "an append");
	close(fd);
	check(stat("/tmp/d/f", &st) == 0 && st.st_size == 10005, "the append is at the end");

	fd = open("/tmp/d/f", O_WRONLY | O_TRUNC);
	check(fd >= 0, "open with O_TRUNC");
	close(fd);

	check(stat("/tmp/d/f", &st) == 0 && st.st_size == 0, "O_TRUNC emptied it");

	/* A read that stops where the file does. */
	fd = open("/tmp/d/f", O_RDWR);
	fill(buf, 20000, 5);
	check(write(fd, buf, 20000) == 20000, "write 20000 bytes in a transfer");
	check(lseek(fd, 0, SEEK_SET) == 0 && read(fd, other, 30000) == 20000 && same(buf, other, 20000),
	      "a read of 30000 answers the 20000 there are");
	check(read(fd, other, 10) == 0, "and then end of file");
	close(fd);
}

/* A transfer past 8 KiB, which the core sends as a `Begin` and pieces:
 * `writev` and `readv` of three vectors, `pwrite` and `pread`, and stdio's
 * `fread`, which musl makes a `readv` of the caller's buffer and its own. */
static void transfers(void)
{
	struct iovec w[3] = {{buf, 5000}, {buf + 5000, 7000}, {buf + 12000, 8000}};
	struct iovec r[3] = {{other, 3000}, {other + 3000, 9000}, {other + 12000, 8000}};
	int fd = open("/tmp/d/t", O_RDWR | O_CREAT | O_TRUNC, 0644);
	FILE *f;

	fill(buf, 20000, 3);
	check(fd >= 0 && writev(fd, w, 3) == 20000, "writev of three vectors, 20000 bytes");
	memset(other, 0, sizeof other);
	check(lseek(fd, 0, SEEK_SET) == 0 && readv(fd, r, 3) == 20000 && same(buf, other, 20000),
	      "readv of three vectors, 20000 bytes");
	fill(buf, 20000, 9);
	check(pwrite(fd, buf, 20000, 100) == 20000 && lseek(fd, 0, SEEK_CUR) == 20000,
	      "pwrite of 20000 at 100 moves no offset");
	memset(other, 0, sizeof other);
	check(pread(fd, other, 20000, 100) == 20000 && same(buf, other, 20000), "pread of 20000 at 100");
	close(fd);

	memset(other, 0, sizeof other);
	f = fopen("/tmp/d/t", "r");
	check(f && fseek(f, 100, SEEK_SET) == 0 && fread(other, 1, 20000, f) == 20000
	          && same(buf, other, 20000),
	      "fread of 20000 through stdio");
	check(f && fread(other, 1, 10, f) == 0 && feof(f), "and end of file");
	if (f)
		fclose(f);
	check(unlink("/tmp/d/t") == 0, "unlink the transfers' file");
	/* `names` compares what it reads with the bytes `tmpfs` wrote. */
	fill(buf, 20000, 5);
}

/* ftruncate and truncate: shorter, longer (the new bytes are zeros, also where
 * the file had other bytes before), 0, a negative length, the offset that stays
 * where it was, and the descriptions and names that have no length to set. */
static void truncating(void)
{
	struct stat st;
	int fd = open("/tmp/d/tr", O_RDWR | O_CREAT | O_TRUNC, 0644);

	fill(buf, 6000, 13);
	check(fd >= 0 && write(fd, buf, 6000) == 6000, "a file to truncate");
	check(lseek(fd, 4000, SEEK_SET) == 4000 && ftruncate(fd, 100) == 0 && fstat(fd, &st) == 0
	          && st.st_size == 100,
	      "ftruncate shortens");
	check(lseek(fd, 0, SEEK_CUR) == 4000, "ftruncate moves no offset");
	memset(other, 0, sizeof other);
	check(pread(fd, other, 200, 0) == 100 && same(buf, other, 100), "the bytes before the end stay");
	check(ftruncate(fd, 100) == 0 && fstat(fd, &st) == 0 && st.st_size == 100,
	      "ftruncate to the same length");
	memset(other, 0x55, sizeof other);
	check(ftruncate(fd, 9000) == 0 && fstat(fd, &st) == 0 && st.st_size == 9000, "ftruncate lengthens");
	check(pread(fd, other, 9000, 0) == 9000 && same(buf, other, 100), "the old bytes are there");
	check(zeros(other + 100, 8900), "and the new bytes are zeros, where the file had bytes before");
	check(write(fd, "ab", 2) == 2 && lseek(fd, 0, SEEK_CUR) == 4002, "a write at the kept offset");
	check(ftruncate(fd, 0) == 0 && fstat(fd, &st) == 0 && st.st_size == 0, "ftruncate to 0");
	check(lseek(fd, 12000, SEEK_SET) == 12000 && write(fd, "z", 1) == 1 && fstat(fd, &st) == 0
	          && st.st_size == 12001,
	      "a write past the end");
	memset(other, 0x55, sizeof other);
	check(pread(fd, other, 12001, 0) == 12001 && other[12000] == 'z', "leaves a hole");
	check(zeros(other, 12000), "of zeros");
	check(fails_with(ftruncate(fd, -1), EINVAL), "a negative length is EINVAL");
	close(fd);
	check(fails_with(ftruncate(fd, 0), EBADF), "a closed fd is EBADF");

	check(truncate("/tmp/d/tr", 20) == 0 && stat("/tmp/d/tr", &st) == 0 && st.st_size == 20,
	      "truncate by a path");
	check(fails_with(truncate("/tmp/d/none", 0), ENOENT), "truncate of a missing name is ENOENT");
	check(fails_with(truncate("/tmp/d", 0), EISDIR), "truncate of a directory is EISDIR");
	check(fails_with(truncate("/tmp/d/tr", -1), EINVAL), "truncate to a negative length is EINVAL");
	check(fails_with(truncate("/etc/motd", 0), EROFS), "truncate in the archive is EROFS");

	fd = open("/tmp/d/tr", O_RDONLY);
	check(fd >= 0 && fails_with(ftruncate(fd, 0), EINVAL), "ftruncate of a read-only description is EINVAL");
	close(fd);
	fd = open("/tmp/d", O_RDONLY | O_DIRECTORY);
	check(fd >= 0 && fails_with(ftruncate(fd, 0), EINVAL), "ftruncate of a directory is EINVAL");
	close(fd);
	check(unlink("/tmp/d/tr") == 0, "unlink the truncated file");
	/* `names` compares what it reads with the bytes `tmpfs` wrote. */
	fill(buf, 20000, 5);
}

/* The device of a stat is the number of the file's server: two servers' files
 * are told apart, the two names of one file are one, and an open description
 * says what its path says. A pipe is the pipe service's, an inode of its own
 * for each. */
static void devices_of_files(void)
{
	struct stat tmp, arch, a, b, fa, p1, p2, q1;
	int p[2], q[2], fd = open("/tmp/dv", O_RDWR | O_CREAT | O_TRUNC, 0644);

	check(fd >= 0 && stat("/tmp", &tmp) == 0 && stat("/etc/motd", &arch) == 0,
	      "a file of /tmp and one of the archive");
	check(tmp.st_dev != 0 && arch.st_dev != 0, "no device is 0");
	check(tmp.st_dev != arch.st_dev, "two servers have two devices");
	check(link("/tmp/dv", "/tmp/dw") == 0 && stat("/tmp/dv", &a) == 0
	          && stat("/tmp/dw", &b) == 0 && a.st_dev == b.st_dev && a.st_ino == b.st_ino,
	      "a hard link's two names are one device and inode");
	check(fstat(fd, &fa) == 0 && fa.st_dev == a.st_dev && fa.st_ino == a.st_ino,
	      "an open file is its path's");
	check(a.st_dev == tmp.st_dev && a.st_rdev == 0, "a file is of its server and no device");
	close(fd);
	check(unlink("/tmp/dv") == 0 && unlink("/tmp/dw") == 0, "unlink the two names");

	check(pipe(p) == 0 && pipe(q) == 0 && fstat(p[0], &p1) == 0 && fstat(p[1], &p2) == 0
	          && fstat(q[0], &q1) == 0,
	      "two pipes");
	check(p1.st_dev == p2.st_dev && p1.st_ino == p2.st_ino, "a pipe's two ends are one file");
	check(p1.st_dev == q1.st_dev && p1.st_ino != q1.st_ino, "two pipes are two files");
	check(p1.st_dev != 0 && p1.st_dev != tmp.st_dev && p1.st_dev != arch.st_dev,
	      "of the service of their own");
	close(p[0]);
	close(p[1]);
	close(q[0]);
	close(q[1]);
}

/* Names: rename, link, unlink while open, access, chmod, umask. */
static void names(void)
{
	struct stat st;
	int fd;

	check(rename("/tmp/d/f", "/tmp/d/g") == 0, "rename");
	check(fails_with(stat("/tmp/d/f", &st), ENOENT), "the old name is gone");
	check(stat("/tmp/d/g", &st) == 0 && st.st_size == 20000, "the new name is the file");
	check(link("/tmp/d/g", "/tmp/d/h") == 0 && stat("/tmp/d/h", &st) == 0 && st.st_nlink == 2,
	      "link makes a second name");
	check(chmod("/tmp/d/g", 0600) == 0 && stat("/tmp/d/h", &st) == 0 && (st.st_mode & 07777) == 0600,
	      "chmod is seen through the other name");
	check(access("/tmp/d/g", R_OK | W_OK) == 0, "access");
	check(unlink("/tmp/d/g") == 0 && fails_with(stat("/tmp/d/g", &st), ENOENT), "unlink");
	check(stat("/tmp/d/h", &st) == 0 && st.st_nlink == 1, "the other name stays");

	fd = open("/tmp/d/h", O_RDONLY);
	check(unlink("/tmp/d/h") == 0, "unlink while open");
	memset(other, 0, 100);
	check(read(fd, other, 100) == 100 && memcmp(other, buf, 100) == 0, "the file is read through the open fd");
	close(fd);

	check(rename("/tmp/d", "/etc/d") < 0 && errno == EXDEV, "rename across mounts is EXDEV");
	check(link("/etc/motd", "/tmp/m") < 0 && errno == EXDEV, "link across mounts is EXDEV");

	/* The mask: the record's, which is 022. */
	mode_t old = umask(077);
	check(old == 022, "umask answers the old mask");
	fd = open("/tmp/d/m", O_CREAT | O_WRONLY, 0666);
	check(fd >= 0 && fstat(fd, &st) == 0 && (st.st_mode & 0777) == 0600, "a create takes the mode less the mask");
	close(fd);
	umask(old);
	check(unlink("/tmp/d/m") == 0, "unlink the made file");

	check(fchownat(AT_FDCWD, "/tmp/d", 0, 0, 0) == 0, "fchownat to 0 and 0");
	check(fails_with(fchownat(AT_FDCWD, "/tmp/d", 5, -1, 0), EPERM), "fchownat to another owner is EPERM");
}

/* Every entry of the directory `fd` holds by getdents64, which the C library's
 * directory stream would read through malloc: how many there are, and in
 * `seen` how many times each of the six `names` was. */
static int listing(int fd, const char **names, int *seen)
{
	int count = 0;
	long n;

	for (int i = 0; i < 6; i++)
		seen[i] = 0;
	while ((n = syscall(SYS_getdents64, fd, other, sizeof other)) > 0) {
		for (long at = 0; at < n; at += ((struct dirent *)(other + at))->d_reclen) {
			struct dirent *e = (struct dirent *)(other + at);

			count++;
			for (int i = 0; i < 6; i++)
				if (strcmp(e->d_name, names[i]) == 0)
					seen[i]++;
		}
	}
	return count;
}

/* A directory: its entries, the table of descriptors it lives in. */
static void directories(void)
{
	static const char *names[] = {"a", "bb", "ccc", "dddd", "eeeee", "ffffff"};
	int seen[6] = {0, 0, 0, 0, 0, 0};
	int count = 0;
	int fd;

	for (int i = 0; i < 6; i++) {
		char path[40] = "/tmp/d/";
		strcat(path, names[i]);
		fd = open(path, O_CREAT | O_WRONLY, 0644);
		close(fd);
	}
	fd = open("/tmp/d", O_RDONLY | O_DIRECTORY);
	check(fd >= 0, "opendir");
	count = listing(fd, names, seen);
	check(count == 6, "readdir lists the six entries");
	check(seen[0] == 1 && seen[1] == 1 && seen[2] == 1 && seen[3] == 1 && seen[4] == 1 && seen[5] == 1,
	      "each name once");
	check(lseek(fd, 0, SEEK_SET) == 0, "rewinddir");
	count = listing(fd, names, seen);
	check(count == 6, "rewinddir lists them again");
	close(fd);

	/* getdents64 itself, with a buffer far larger than an answer: one answer
	 * is at most 8 KiB. */
	fd = open("/tmp/d", O_RDONLY | O_DIRECTORY);
	long n = syscall(SYS_getdents64, fd, buf, sizeof buf);
	check(n > 0 && n <= 8192, "getdents64 answers at most 8 KiB for a 20000-byte buffer");
	check(fails_with(read(fd, buf, 10), EISDIR), "read of a directory is EISDIR");
	close(fd);

	/* A name of NAME_MAX bytes, in musl's 2048-byte directory buffer, and a
	 * file opened as a directory. */
	{
		char path[270] = "/tmp/d/";
		DIR *d;
		struct dirent *e;
		int found = 0;

		memset(path + 7, 'n', 255);
		path[262] = 0;
		fd = open(path, O_CREAT | O_WRONLY, 0644);
		close(fd);
		d = opendir("/tmp/d");
		while (d && (e = readdir(d)))
			if (strlen(e->d_name) == 255)
				found++;
		check(found == 1, "a name of 255 bytes is listed by readdir");
		if (d)
			closedir(d);
		unlink(path);
	}
	check(opendir("/etc/motd") == NULL && errno == ENOTDIR, "opendir of a file is ENOTDIR");

	check(fails_with(rmdir("/tmp/d"), ENOTEMPTY), "rmdir of a directory with entries is ENOTEMPTY");
	for (int i = 0; i < 6; i++) {
		char path[40] = "/tmp/d/";
		strcat(path, names[i]);
		unlink(path);
	}
}

/* The working directory, and openat with a directory descriptor. */
static void paths(void)
{
	struct stat st;
	char cwd[100];
	int d, fd;

	check(getcwd(cwd, sizeof cwd) != NULL && strcmp(cwd, "/") == 0, "the working directory begins at /");
	check(chdir("/tmp/d") == 0 && getcwd(cwd, sizeof cwd) && strcmp(cwd, "/tmp/d") == 0, "chdir and getcwd");
	check(chdir("..") == 0 && getcwd(cwd, sizeof cwd) && strcmp(cwd, "/tmp") == 0, "chdir ..");
	check(chdir("./d/../d/.") == 0 && getcwd(cwd, sizeof cwd) && strcmp(cwd, "/tmp/d") == 0, "chdir of . and .. components");
	fd = open("rel", O_CREAT | O_WRONLY, 0644);
	check(fd >= 0 && stat("/tmp/d/rel", &st) == 0, "a relative path is taken from the working directory");
	close(fd);
	unlink("rel");
	check(getcwd(cwd, 3) == NULL && errno == ERANGE, "getcwd with a buffer too small is ERANGE");
	check(fails_with(chdir("/etc/motd"), ENOTDIR), "chdir to a file is ENOTDIR");
	check(fails_with(chdir("/none"), ENOENT), "chdir to a missing directory is ENOENT");
	check(strcmp(getcwd(cwd, sizeof cwd), "/tmp/d") == 0, "and the working directory is as it was");

	d = open("/tmp/d", O_RDONLY | O_DIRECTORY);
	fd = openat(d, "made", O_CREAT | O_RDWR, 0644);
	check(fd >= 0 && write(fd, "hi", 2) == 2, "openat of a plain name in a directory creates it");
	close(fd);
	check(fstatat(d, "made", &st, 0) == 0 && st.st_size == 2, "fstatat");
	fd = openat(d, "../d/made", O_RDONLY);
	check(fd >= 0 && read(fd, buf, 10) == 2, "openat of a name with .. goes through the namespace");
	close(fd);
	check(fchdir(d) == 0 && getcwd(cwd, sizeof cwd) && strcmp(cwd, "/tmp/d") == 0, "fchdir");
	check(unlinkat(d, "made", 0) == 0 && fails_with(fstatat(d, "made", &st, 0), ENOENT), "unlinkat");
	check(mkdirat(d, "sub", 0755) == 0 && unlinkat(d, "sub", AT_REMOVEDIR) == 0, "mkdirat and unlinkat of a directory");
	close(d);

	/* The mount point /tmp is reached from the root by a Lookup the server
	 * answers EXDEV. */
	d = open("/", O_RDONLY | O_DIRECTORY);
	int t = openat(d, "tmp", O_RDONLY | O_DIRECTORY);
	check(d >= 0 && t >= 0 && fstat(t, &st) == 0 && S_ISDIR(st.st_mode), "openat of a mount point from the root");
	fd = openat(t, "viaat", O_CREAT | O_WRONLY, 0644);
	check(fd >= 0 && stat("/tmp/viaat", &st) == 0, "and a file made in it");
	close(fd);
	unlink("/tmp/viaat");
	close(t);
	close(d);
	chdir("/");

	/* The limits of a path: PATH_MAX bytes is too long, and so is a name over
	 * 255. */
	memset(buf, 'a', sizeof buf);
	buf[0] = '/';
	buf[4096] = 0;
	check(fails_with(open(buf, O_RDONLY), ENAMETOOLONG), "a path of 4096 bytes is ENAMETOOLONG");
	for (int i = 0; i < 15; i++)
		buf[i * 256] = '/';
	buf[15 * 256] = 0;
	check(fails_with(open(buf, O_RDONLY), ENOENT), "fifteen names of 255 bytes is long and not too long");
	memset(buf, 'b', 400);
	buf[0] = '/';
	buf[300] = 0;
	check(fails_with(open(buf, O_RDONLY), ENAMETOOLONG), "a name of 299 bytes is ENAMETOOLONG");
	check(fails_with(open("", O_RDONLY), ENOENT), "an empty path is ENOENT");
}

/* Control requests, pipes, poll and a private map of a file. */
static void devices(void)
{
	struct termios t;
	struct pollfd pf[3];
	int p[2], q[2], fd, got, total;
	char *m;

	fd = open("/etc/motd", O_RDONLY);
	errno = 0;
	check(fd >= 0 && isatty(fd) == 0 && errno == ENOTTY, "isatty of a file is 0 with ENOTTY");
	check(fails_with(tcgetattr(fd, &t), ENOTTY), "tcgetattr of a file is ENOTTY");
	check(fails_with(ioctl(fd, 0x1234, 0), ENOTTY), "an ioctl no server knows is ENOTTY");
	check(fails_with(ioctl(77, TCGETS, &t), EBADF), "an ioctl of a closed fd is EBADF");
	close(fd);

	check(pipe(p) == 0 && p[0] >= 0 && p[1] > p[0], "pipe makes two descriptors");
	check(write(p[1], "abc", 3) == 3 && read(p[0], other, 10) == 3 && memcmp(other, "abc", 3) == 0,
	      "a pipe carries bytes");
	check((fcntl(p[0], F_GETFL) & O_ACCMODE) == O_RDONLY && (fcntl(p[1], F_GETFL) & O_ACCMODE) == O_WRONLY,
	      "its ends are read-only and write-only");
	check(fails_with(ftruncate(p[1], 0), EINVAL), "ftruncate of a pipe is EINVAL");
	fill(buf, 20000, 11);
	total = 0;
	while (total < 20000) {
		int n = write(p[1], buf + total, 20000 - total);

		if (n <= 0)
			break;
		total += n;
	}
	check(total == 20000, "a write of 20000 bytes to a pipe");
	memset(other, 0, sizeof other);
	total = 0;
	while (total < 20000) {
		got = read(p[0], other + total, 20000 - total);
		if (got <= 0)
			break;
		total += got;
	}
	check(total == 20000 && same(buf, other, 20000), "and its 20000 bytes read back");

	/* Poll: an empty read end times out; a byte makes it ready. */
	pf[0].fd = p[0];
	pf[0].events = POLLIN;
	pf[0].revents = 0;
	check(poll(pf, 1, 0) == 0 && pf[0].revents == 0, "poll of an empty pipe with no wait is 0");
	check(poll(pf, 1, 50) == 0 && pf[0].revents == 0, "poll of an empty pipe times out");
	check(poll(NULL, 0, 20) == 0, "poll of no descriptors waits and answers 0");
	check(poll(NULL, 0, 0) == 0, "poll of no descriptors with no wait answers 0 at once");
	pf[0].fd = -1;
	pf[0].events = POLLIN;
	pf[0].revents = 0;
	check(poll(pf, 1, 0) == 0 && pf[0].revents == 0, "poll of one descriptor of -1 with no wait answers 0");
	pf[0].fd = p[0];
	check(write(p[1], "x", 1) == 1 && poll(pf, 1, 0) == 1 && pf[0].revents == POLLIN,
	      "poll of a pipe with a byte and no wait is POLLIN");
	pf[0].revents = 0;
	check(poll(pf, 1, 20000) == 1 && pf[0].revents == POLLIN, "poll of a pipe with a byte is POLLIN");
	pf[0].fd = p[1];
	pf[0].events = POLLOUT;
	check(poll(pf, 1, 20000) == 1 && pf[0].revents == POLLOUT, "poll of a write end is POLLOUT");
	fd = open("/etc/motd", O_RDONLY);
	pf[0].fd = fd;
	pf[0].events = POLLIN;
	pf[1].fd = 99;
	pf[1].events = POLLIN;
	pf[2].fd = -1;
	pf[2].events = POLLIN;
	check(poll(pf, 3, 0) == 2 && pf[0].revents == POLLIN && pf[1].revents == POLLNVAL && pf[2].revents == 0,
	      "poll of a file, a closed fd and a negative one");
	close(fd);

	/* The write end closed: what is left, then the end of file and POLLHUP. */
	check(read(p[0], other, 1) == 1, "the byte read");
	close(p[1]);
	pf[0].fd = p[0];
	pf[0].events = POLLIN;
	check(poll(pf, 1, 20000) == 1 && (pf[0].revents & POLLHUP), "poll of a pipe with no writer is POLLHUP");
	check(read(p[0], other, 1) == 0, "and its read is the end of file");
	close(p[0]);

	check(pipe2(q, O_NONBLOCK | O_CLOEXEC) == 0 && fcntl(q[0], F_GETFD) == FD_CLOEXEC,
	      "pipe2 with flags is close-on-exec");
	check(fails_with(read(q[0], other, 1), EAGAIN), "and its empty read is EAGAIN");
	check(fails_with(pipe2(q, 0x10), EINVAL), "pipe2 of a flag it does not honour is EINVAL");
	close(q[0]);
	close(q[1]);

	/* A private map of a file. */
	fd = open("/etc/motd", O_RDONLY);
	m = mmap(NULL, 15, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0);
	check(m != MAP_FAILED && memcmp(m, "hello, archive\n", 15) == 0, "a private map of a file holds it");
	check(m != MAP_FAILED && m[15] == 0 && m[4095] == 0, "and zeros past its end");
	if (m != MAP_FAILED) {
		m[0] = 'J';
		check(pread(fd, other, 15, 0) == 15 && memcmp(other, "hello, archive\n", 15) == 0,
		      "a store to it does not reach the file");
		check(munmap(m, 15) == 0, "unmap it");
	}
	check(mmap(NULL, 15, PROT_READ, MAP_SHARED, fd, 0) == MAP_FAILED && errno == ENODEV,
	      "a shared map of a file is ENODEV");
	check(mmap(NULL, 15, PROT_READ, MAP_PRIVATE, fd, 100) == MAP_FAILED && errno == EINVAL,
	      "a map at an offset off a page is EINVAL");
	close(fd);
	fill(buf, 10000, 13);
	fd = open("/tmp/map", O_RDWR | O_CREAT | O_TRUNC, 0644);
	check(fd >= 0 && write(fd, buf, 10000) == 10000, "a file of 10000 bytes in tmpfs");
	m = mmap(NULL, 6000, PROT_READ, MAP_PRIVATE, fd, 4096);
	check(m != MAP_FAILED && same(m, buf + 4096, 5904) && m[5904] == 0, "mapped from offset 4096");
	if (m != MAP_FAILED)
		munmap(m, 6000);
	close(fd);
	unlink("/tmp/map");
	check(pipe(p) == 0 && mmap(NULL, 4096, PROT_READ, MAP_PRIVATE, p[0], 0) == MAP_FAILED && errno == ENODEV,
	      "a pipe cannot be mapped");
	close(p[0]);
	close(p[1]);
}

static void bad(const char *what)
{
	int fd;

	if (strcmp(what, "bad-read-unmapped") == 0) {
		fd = open("/etc/motd", O_RDONLY);
		say("files: reading into an address nothing maps\n");
		read(fd, (void *)0x10, 10);
	} else if (strcmp(what, "bad-read-rodata") == 0) {
		fd = open("/etc/motd", O_RDONLY);
		say("files: reading into a string literal\n");
		read(fd, (char *)"literal", 7);
	} else if (strcmp(what, "bad-write-unmapped") == 0) {
		fd = open("/tmp/bad", O_CREAT | O_WRONLY, 0644);
		say("files: writing from an address nothing maps\n");
		write(fd, (void *)0x10, 200);
	} else if (strcmp(what, "bad-stat-path") == 0) {
		struct stat st;

		say("files: stat of a path nothing maps\n");
		stat((const char *)0x10, &st);
	} else if (strcmp(what, "bad-pipe-broken") == 0) {
		int p[2];

		pipe(p);
		close(p[0]);
		say("files: writing to a pipe with no reader\n");
		write(p[1], "x", 1);
	}
	say("files: FAILED the process was not ended\n");
}

/* A poll of every fd with a timeout holds an attachment for each fd, beside
 * the signal thread's two and the poll's own timer. The table is filled with
 * dups of the ends of several pipes, the ends at the top, so that no server is
 * asked to hold more polls than it will, and no fd reports an error. */
static void every_fd(void)
{
	enum { PIPES = 7, ENDS = 2 * PIPES, TOP = 128 - ENDS };
	struct pollfd all[128];
	int ends[2];
	int fd;
	int n = 0;
	int bad = 0;
	int k;

	for (k = 0; k < PIPES; k++) {
		if (pipe(ends) != 0)
			bad++;
		if (fcntl(ends[0], F_DUPFD, TOP + 2 * k) != TOP + 2 * k)
			bad++;
		if (fcntl(ends[1], F_DUPFD, TOP + 2 * k + 1) != TOP + 2 * k + 1)
			bad++;
		close(ends[0]);
		close(ends[1]);
	}
	check(bad == 0, "the ends of seven pipes at the top of the table");
	for (fd = 0; fd < TOP; fd++) {
		if (fd == 1)
			continue;
		close(fd);
		if (dup2(TOP + (fd % ENDS), fd) != fd)
			bad++;
	}
	check(bad == 0, "and dups of them below");
	for (fd = 0; fd < 128; fd++) {
		all[n].fd = fd;
		/* A write end is asked what it can take. */
		all[n].events = (((fd >= TOP ? fd - TOP : fd % ENDS) & 1) != 0) ? POLLOUT : POLLIN;
		all[n].revents = 0;
		n++;
	}
	check(poll(all, n, 20) >= 0, "a poll of every fd with a timeout");
	bad = 0;
	for (fd = 0; fd < 128; fd++)
		if (fd != 1 && (all[fd].revents & (POLLERR | POLLNVAL)))
			bad++;
	check(bad == 0, "answers no fd with an error");
	for (fd = 3; fd < 128; fd++)
		close(fd);
}

int main(int argc, char **argv)
{
	if (argc > 1) {
		bad(argv[1]);
		return 1;
	}
	/* What carries this program's lines carries bytes. */
	say("files: a line need not be text: \xff\xc3(\n");
	archive();
	descriptors();
	tmpfs();
	transfers();
	truncating();
	names();
	directories();
	paths();
	devices();
	devices_of_files();
	every_fd();
	say(failures ? "files: FAILED\n" : "files: every check held\n");
	return failures ? 1 : 55;
}
