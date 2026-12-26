/* stdio over files and pipes: what the library buffers, in reads and writes
 * of its own sizes, against what the descriptors carry. The sizes stand at
 * and across 4 KiB and 8 KiB, which are what one request to a file server and
 * its two halves hold, and at the library's own 1 KiB buffer.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <wchar.h>
#include "seam.h"

#define MOST 32768

static char out[MOST + 1];
static char in[MOST + 1];

static const size_t sizes[] = {
	1, 1023, 1024, 1025, 4095, 4096, 4097, 8191, 8192, 8193, 12289, 20000,
};
#define SIZES (sizeof sizes / sizeof sizes[0])

/* Writes the `n` bytes of `out` through a stream in calls of `piece` bytes,
 * and reads them back in calls of `take` bytes, with a buffer of `buffer`
 * bytes on both streams (0 for the library's own). */
static void round_trip(size_t n, size_t piece, size_t take, size_t buffer)
{
	static char wbuf[8193], rbuf[8193];
	struct stat st;
	size_t at, got;
	long bad;
	FILE *f = fopen("sizes", "w");

	NEED(f, "%s", strerror(errno));
	if (buffer)
		CHECK(setvbuf(f, wbuf, _IOFBF, buffer) == 0, "%zu", buffer);
	for (at = 0; at < n; at += piece) {
		size_t want = n - at < piece ? n - at : piece;

		got = fwrite(out + at, 1, want, f);
		CHECK(got == want, "%zu of %zu at %zu of %zu: %s", got, want, at, n, strerror(errno));
	}
	CHECK(ftell(f) == (long)n, "%ld after %zu", ftell(f), n);
	CHECK(fclose(f) == 0, "%zu by %zu: %s", n, piece, strerror(errno));
	CHECK(stat("sizes", &st) == 0 && st.st_size == (off_t)n, "%ld for %zu by %zu",
	      (long)st.st_size, n, piece);

	f = fopen("sizes", "r");
	NEED(f, "%s", strerror(errno));
	if (buffer)
		CHECK(setvbuf(f, rbuf, _IOFBF, buffer) == 0, "%zu", buffer);
	memset(in, 0, sizeof in);
	for (at = 0; at < n; at += got) {
		size_t want = n - at < take ? n - at : take;

		got = fread(in + at, 1, want, f);
		CHECK(got == want, "%zu of %zu at %zu of %zu: %s", got, want, at, n, strerror(errno));
		if (got == 0)
			break;
	}
	bad = differs(in, n, 3);
	CHECK(bad < 0, "byte %ld of %zu written by %zu and read by %zu", bad, n, piece, take);
	CHECK(fgetc(f) == EOF && feof(f) && !ferror(f), "%zu: eof %d, error %d", n, feof(f), ferror(f));
	fclose(f);
}

void stdio_sizes(void)
{
	size_t i;

	fill(out, MOST, 3);
	for (i = 0; i < SIZES; i++) {
		round_trip(sizes[i], sizes[i], sizes[i], 0);
		round_trip(sizes[i], 1000, 999, 0);
		round_trip(sizes[i], 700, 4097, 4096);
		round_trip(sizes[i], 4097, 700, 8193);
	}
	unlink("sizes");
}

/* The lines of the line tests: line `i` is its number, then letters, and is
 * `line_length(i)` bytes with its newline. */
#define LINES 150

static size_t line_length(int i)
{
	return 10 + (size_t)(i * 37) % 391;
}

static size_t make_lines(char *p)
{
	size_t at = 0;
	int i;

	for (i = 0; i < LINES; i++) {
		size_t n = line_length(i), j;

		sprintf(p + at, "%06d ", i);
		for (j = 7; j < n - 1; j++)
			p[at + j] = (char)('a' + (i + (int)j) % 26);
		p[at + n - 1] = '\n';
		at += n;
	}
	return at;
}

/* Reads every line of `f` with fgets and holds it to what make_lines wrote. */
static void hold_lines(FILE *f, const char *text, const char *what)
{
	char line[512];
	size_t at = 0;
	int i;

	for (i = 0; i < LINES; i++) {
		size_t n = line_length(i);

		NEED(fgets(line, sizeof line, f), "%s: line %d: eof %d, error %d: %s", what, i,
		     feof(f), ferror(f), strerror(errno));
		CHECK(strlen(line) == n && memcmp(line, text + at, n) == 0,
		      "%s: line %d is %zu bytes, not %zu: %.20s", what, i, strlen(line), n, line);
		at += n;
	}
	CHECK(!fgets(line, sizeof line, f) && feof(f), "%s: past the last line: eof %d", what, feof(f));
}

void stdio_lines(void)
{
	static const size_t buffers[] = { 0, 4096, 8192 };
	static char buffer[8192];
	size_t n = make_lines(out), i, size = 0;
	char small[8], *line = 0;
	ssize_t got;
	FILE *f;

	NEED(n > 3 * 8192 && n < MOST, "the lines are %zu bytes", n);
	for (i = 0; i < 3; i++) {
		char what[40];
		int l;
		size_t at = 0;

		f = fopen("lines", "w");
		NEED(f, "%s", strerror(errno));
		if (buffers[i])
			setvbuf(f, buffer, _IOFBF, buffers[i]);
		for (l = 0; l < LINES; l++) {
			int len = (int)line_length(l);

			if (l % 2)
				CHECK(fprintf(f, "%.*s", len, out + at) == len, "line %d", l);
			else
				CHECK(fwrite(out + at, (size_t)len, 1, f) == 1, "line %d", l);
			at += (size_t)len;
		}
		CHECK(fclose(f) == 0, "%s", strerror(errno));
		f = fopen("lines", "r");
		NEED(f, "%s", strerror(errno));
		if (buffers[i])
			setvbuf(f, buffer, _IOFBF, buffers[i]);
		snprintf(what, sizeof what, "a buffer of %zu", buffers[i]);
		hold_lines(f, out, what);
		fclose(f);
	}

	/* A line longer than the array comes in parts, and a last line with no
	 * newline is a line. */
	f = fopen("lines", "w+");
	NEED(f, "%s", strerror(errno));
	fputs("abcdefghij\nlast", f);
	rewind(f);
	CHECK(fgets(small, sizeof small, f) && !strcmp(small, "abcdefg"), "%s", small);
	CHECK(fgets(small, sizeof small, f) && !strcmp(small, "hij\n"), "%s", small);
	CHECK(fgets(small, sizeof small, f) && !strcmp(small, "last") && feof(f), "%s, eof %d",
	      small, feof(f));
	rewind(f);
	got = getline(&line, &size, f);
	CHECK(got == 11 && !strcmp(line, "abcdefghij\n"), "%d", (int)got);
	got = getline(&line, &size, f);
	CHECK(got == 4 && !strcmp(line, "last"), "%d", (int)got);
	free(line);
	fclose(f);
	unlink("lines");
}

/* The child of stdio_pipe: writes the pattern to its fd 1 in pieces of uneven
 * lengths, so that the reader's requests meet a pipe that holds less than
 * they ask, and the lines after it. */
void child_pipe_writer(void)
{
	static const size_t pieces[] = { 1, 100, 5000, 3, 4096, 8192, 700, 4097 };
	size_t at = 0, n, i = 0;

	fill(out, MOST, 9);
	while (at < MOST) {
		size_t want = pieces[i++ % 8];
		ssize_t w;

		if (want > MOST - at)
			want = MOST - at;
		w = write(1, out + at, want);
		if (w <= 0)
			_exit(1);
		at += (size_t)w;
	}
	n = make_lines(out);
	for (at = 0; at < n;) {
		size_t want = pieces[i++ % 8];
		ssize_t w = write(1, out + at, want > n - at ? n - at : want);

		if (w <= 0)
			_exit(1);
		at += (size_t)w;
	}
	_exit(0);
}

void stdio_pipe(void)
{
	posix_spawn_file_actions_t fa;
	pid_t pid;
	int p[2], c, st;
	size_t got;
	long bad;
	FILE *f;

	/* A pipe that holds 20000 bytes and has no writer left: fread asks for
	 * more, gets every byte, then the end of the file. That a pipe takes so
	 * much with no reader is more than POSIX promises, which is `PIPE_BUF`
	 * bytes; one that takes less stops this test at the write. */
	fill(out, MOST, 5);
	make_pipe(p);
	for (got = 0; got < 20000;) {
		ssize_t w = write(p[1], out + got, 20000 - got);

		NEED(w > 0, "%s", strerror(errno));
		got += (size_t)w;
	}
	close(p[1]);
	f = fdopen(p[0], "r");
	NEED(f, "%s", strerror(errno));
	memset(in, 0, sizeof in);
	got = fread(in, 1, 25000, f);
	bad = differs(in, 20000, 5);
	CHECK(got == 20000 && bad < 0, "%zu bytes, the first wrong at %ld", got, bad);
	CHECK(feof(f) && !ferror(f), "eof %d, error %d", feof(f), ferror(f));
	fclose(f);

	/* Another process writes as this one reads. */
	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	pid = start("child-pipe-writer", 0, 0, &fa, 0);
	posix_spawn_file_actions_destroy(&fa);
	close(p[1]);
	f = fdopen(p[0], "r");
	NEED(f, "%s", strerror(errno));
	memset(in, 0, sizeof in);
	got = fread(in, 1, MOST, f);
	bad = differs(in, MOST, 9);
	CHECK(got == MOST && bad < 0, "%zu bytes of a writer's, the first wrong at %ld", got, bad);
	make_lines(out);
	hold_lines(f, out, "a pipe");
	fclose(f);
	st = finish(pid);
	CHECK(exited(st, 0), "the writer: %s", status_text(st));

	/* A pipe with nothing in it that is not to block is an error of the
	 * stream, which goes on once it is cleared. */
	make_pipe(p);
	NEED(fcntl(p[0], F_SETFL, O_NONBLOCK) == 0, "%s", strerror(errno));
	f = fdopen(p[0], "r");
	NEED(f, "%s", strerror(errno));
	errno = 0;
	c = fgetc(f);
	CHECK(c == EOF && ferror(f) && !feof(f) && errno == EAGAIN, "%d, error %d, eof %d: %s", c,
	      ferror(f), feof(f), strerror(errno));
	clearerr(f);
	NEED(write(p[1], "later\n", 6) == 6, "%s", strerror(errno));
	CHECK(fgets(in, 20, f) && !strcmp(in, "later\n"), "%s: %s", in, strerror(errno));
	fclose(f);
	close(p[1]);
}

void stdio_seek(void)
{
	FILE *f, *g;
	long at;
	int c;
	size_t n;

	fill(out, 20000, 1);
	f = fopen("seek", "w+");
	NEED(f, "%s", strerror(errno));
	CHECK(fwrite(out, 1, 20000, f) == 20000, "%s", strerror(errno));

	/* Each seek, then a read where it went, with the read-ahead of the read
	 * before it dropped. */
	CHECK(fseek(f, 4090, SEEK_SET) == 0, "%s", strerror(errno));
	n = fread(in, 1, 12, f);
	CHECK(n == 12 && !memcmp(in, out + 4090, 12), "%zu at 4090", n);
	CHECK(ftell(f) == 4102, "%ld", ftell(f));
	CHECK(fseek(f, 4088, SEEK_CUR) == 0 && ftell(f) == 8190, "%ld", ftell(f));
	n = fread(in, 1, 5000, f);
	CHECK(n == 5000 && !memcmp(in, out + 8190, 5000), "%zu at 8190", n);
	CHECK(fseek(f, -5, SEEK_CUR) == 0, "%s", strerror(errno));
	c = fgetc(f);
	CHECK(c == (unsigned char)out[13185], "%d, not %d", c, (unsigned char)out[13185]);
	CHECK(fseek(f, -1, SEEK_END) == 0 && ftell(f) == 19999, "%ld", ftell(f));
	c = fgetc(f);
	CHECK(c == (unsigned char)out[19999] && fgetc(f) == EOF && feof(f), "%d", c);
	CHECK(fseek(f, 0, SEEK_SET) == 0 && !feof(f), "eof stays after a seek: %d", feof(f));
	errno = 0;
	CHECK(fseek(f, -1, SEEK_SET) == -1 && errno == EINVAL, "%s", strerror(errno));

	/* A byte pushed back is read first, and moves the place back. */
	c = fgetc(f);
	CHECK(ungetc('#', f) == '#' && ftell(f) == 0 && fgetc(f) == '#', "%ld", ftell(f));
	c = fgetc(f);
	CHECK(c == (unsigned char)out[1], "%d after the byte pushed back", c);

	/* A flush of a stream read ahead puts the descriptor where the reader
	 * is, so another reader of it goes on from there. */
	rewind(f);
	CHECK(fread(in, 1, 10, f) == 10, "%s", strerror(errno));
	CHECK(fflush(f) == 0, "%s", strerror(errno));
	at = (long)lseek(fileno(f), 0, SEEK_CUR);
	CHECK(at == 10, "the descriptor is at %ld", at);

	/* Reads and writes by turns, each after a seek. */
	CHECK(fseek(f, 8191, SEEK_SET) == 0 && fputs("XYZ", f) >= 0, "%s", strerror(errno));
	CHECK(fseek(f, 8190, SEEK_SET) == 0 && fread(in, 1, 5, f) == 5, "%s", strerror(errno));
	CHECK(in[0] == out[8190] && !memcmp(in + 1, "XYZ", 3) && in[4] == out[8194], "%.5s", in);

	/* A seek back from here by more than any offset holds is refused where
	 * the stream has read ahead, and the stream stays where it was. */
	at = ftell(f);
	errno = 0;
	CHECK(fseeko(f, LLONG_MIN, SEEK_CUR) == -1 && errno == EOVERFLOW && ftell(f) == at, "%s, at %ld, not %ld",
	      strerror(errno), ftell(f), at);

	/* A write past the end leaves zeros between. */
	CHECK(fseek(f, 24000, SEEK_SET) == 0 && fputc('!', f) == '!', "%s", strerror(errno));
	CHECK(fseek(f, 19998, SEEK_SET) == 0, "%s", strerror(errno));
	n = fread(in, 1, 5000, f);
	CHECK(n == 4003 && !memcmp(in, out + 19998, 2) && in[2] == 0 && in[4001] == 0 && in[4002] == '!',
	      "%zu, %d %d %d", n, in[2], in[4001], in[4002]);
	CHECK(fclose(f) == 0, "%s", strerror(errno));

	/* An append goes to the end wherever the stream is, another stream's
	 * writes counted. */
	f = fopen("seek", "a+");
	g = fopen("seek", "a");
	NEED(f && g, "%s", strerror(errno));
	CHECK(fputs("one", g) >= 0 && fflush(g) == 0, "%s", strerror(errno));
	CHECK(fseek(f, 0, SEEK_SET) == 0 && fgetc(f) == (unsigned char)out[0], "%s", strerror(errno));
	CHECK(fseek(f, 0, SEEK_CUR) == 0 && fputs("two", f) >= 0 && fflush(f) == 0, "%s", strerror(errno));
	CHECK(ftell(f) == 24007, "%ld", ftell(f));
	CHECK(fseek(f, -7, SEEK_END) == 0 && fread(in, 1, 10, f) == 7 && !memcmp(in, "!onetwo", 7),
	      "%.7s", in);
	fclose(f);
	fclose(g);
	unlink("seek");
}

static long size_of(const char *path)
{
	struct stat st;

	return stat(path, &st) == 0 ? (long)st.st_size : -1;
}

/* The child of stdio_flush: `exit` writes what a stream holds, and `_exit`
 * does not. Its fd 1 is a file. */
void child_exit_flush(void)
{
	FILE *f = fopen("kept", "w");

	NEED(f, "%s", strerror(errno));
	fputs("written by exit", f);
	exit(0);
}

void child_hold(void)
{
	FILE *f = fopen("lost", "w");

	NEED(f, "%s", strerror(errno));
	fputs("never written", f);
	_exit(0);
}

void stdio_flush(void)
{
	FILE *f = fopen("a", "w"), *g = fopen("b", "w"), *l, *u;
	int st;

	NEED(f && g, "%s", strerror(errno));
	fputs("held", f);
	fputs("held too", g);
	CHECK(size_of("a") == 0 && size_of("b") == 0, "%ld and %ld before a flush", size_of("a"), size_of("b"));
	CHECK(fflush(f) == 0 && size_of("a") == 4 && size_of("b") == 0, "%ld and %ld", size_of("a"), size_of("b"));
	CHECK(fflush(0) == 0 && size_of("b") == 8, "%ld after a flush of every stream", size_of("b"));
	fclose(f);
	fclose(g);

	l = fopen("a", "w");
	u = fopen("b", "w");
	NEED(l && u, "%s", strerror(errno));
	setvbuf(l, 0, _IOLBF, 1024);
	setvbuf(u, 0, _IONBF, 0);
	fputs("no newline", l);
	CHECK(size_of("a") == 0, "%ld of a line not ended", size_of("a"));
	fputs(" and one\n", l);
	CHECK(size_of("a") == 19, "%ld of a line ended", size_of("a"));
	fputc('x', u);
	CHECK(size_of("b") == 1, "%ld with no buffer", size_of("b"));
	fclose(l);
	fclose(u);

	st = run("child-exit-flush", 0, 0);
	CHECK(exited(st, 0) && size_of("kept") == 15, "%s, %ld bytes", status_text(st), size_of("kept"));
	st = run("child-hold", 0, 0);
	CHECK(exited(st, 0) && size_of("lost") == 0, "%s, %ld bytes", status_text(st), size_of("lost"));
	unlink("a");
	unlink("b");
	unlink("kept");
	unlink("lost");
}

void stdio_errors(void)
{
	const size_t much = 1300000;
	struct stat st;
	char *big, *back;
	int p[2], c, err, bad_stream, sized;
	size_t n, got;
	long bad;
	FILE *f;

	errno = 0;
	CHECK(!fopen("none", "r") && errno == ENOENT, "%s", strerror(errno));
	errno = 0;
	CHECK(!fopen("/etc/new", "w") && errno == EROFS, "%s", strerror(errno));
	f = fopen("only", "wx");
	NEED(f, "%s", strerror(errno));
	errno = 0;
	CHECK(!fopen("only", "wx") && errno == EEXIST, "%s", strerror(errno));

	/* A read of a stream open for writing, and a write of one open for
	 * reading, are errors of the stream. */
	errno = 0;
	c = fgetc(f);
	CHECK(c == EOF && ferror(f), "%d, error %d", c, ferror(f));
	fclose(f);
	f = fopen("only", "r");
	NEED(f, "%s", strerror(errno));
	CHECK(fputc('x', f) == EOF && ferror(f), "error %d", ferror(f));
	fclose(f);
	unlink("only");

	/* A pipe with no reader. */
	signal(SIGPIPE, SIG_IGN);
	make_pipe(p);
	close(p[0]);
	f = fdopen(p[1], "w");
	NEED(f, "%s", strerror(errno));
	CHECK(fputs("into nothing", f) >= 0 && !ferror(f), "%s", strerror(errno));
	errno = 0;
	CHECK(fflush(f) == EOF && errno == EPIPE && ferror(f), "%s, error %d", strerror(errno), ferror(f));
	errno = 0;
	fclose(f);

	/* More than a file holds: the write stops short and says why, and what
	 * the file took is there. It is looked at before the checks and removed,
	 * since it may hold all the room there is for what a check says. */
	big = malloc(much);
	back = malloc(much);
	NEED(big && back, "%s", strerror(errno));
	fill(big, much, 2);
	f = fopen("full", "w");
	NEED(f, "%s", strerror(errno));
	errno = 0;
	n = fwrite(big, 1, much, f);
	err = errno;
	bad_stream = ferror(f);
	fclose(f);
	sized = stat("full", &st);
	f = fopen("full", "r");
	got = f ? fread(back, 1, much, f) : 0;
	if (f)
		fclose(f);
	c = unlink("full");
	CHECK(n < much && bad_stream && (err == ENOSPC || err == EFBIG), "%zu, error %d: %s", n, bad_stream,
	      strerror(err));
	CHECK(sized == 0 && st.st_size >= (off_t)n && st.st_size >= 65536, "%ld bytes of the %zu taken",
	      (long)st.st_size, n);
	bad = differs(back, got, 2);
	CHECK(got == (size_t)st.st_size && bad < 0, "%zu of %ld bytes read back, the first wrong at %ld", got,
	      (long)st.st_size, bad);
	CHECK(c == 0, "unlink is %d", c);
	f = fopen("room", "w");
	CHECK(f && fwrite(big, 1, 8192, f) == 8192 && fclose(f) == 0, "no room after it: %s", strerror(errno));
	unlink("room");
	free(big);
	free(back);
}

/* A file with no name, which lives as long as its stream. */
void stdio_unlinked(void)
{
	char name[] = "tempXXXXXX";
	FILE *f = tmpfile(), *g;
	long bad;
	int fd;

	NEED(f, "%s", strerror(errno));
	fill(out, 10000, 8);
	CHECK(fwrite(out, 1, 10000, f) == 10000, "%s", strerror(errno));
	fd = mkstemp(name);
	NEED(fd >= 0, "%s", strerror(errno));
	g = fdopen(fd, "w+");
	NEED(g, "%s", strerror(errno));
	CHECK(unlink(name) == 0 && access(name, F_OK) == -1, "%s", name);
	CHECK(fputs("other", g) >= 0, "%s", strerror(errno));
	rewind(f);
	rewind(g);
	memset(in, 0, sizeof in);
	CHECK(fread(in, 1, 20000, f) == 10000, "%s", strerror(errno));
	bad = differs(in, 10000, 8);
	CHECK(bad < 0, "byte %ld", bad);
	CHECK(fgets(in, 10, g) && !strcmp(in, "other"), "%s", in);
	CHECK(fclose(f) == 0 && fclose(g) == 0, "%s", strerror(errno));
}

/* A stream over memory keeps what fits. A write past the end says so, and the
 * array's last byte is the program's where the text fills it. */
void stdio_memory(void)
{
	char room[5] = "....";
	FILE *f = fmemopen(room, 4, "w");
	int r;

	NEED(f, "%s", strerror(errno));
	CHECK(fwrite("wxyz", 1, 4, f) == 4 && fclose(f) == 0, "%s", strerror(errno));
	CHECK(!memcmp(room, "wxyz", 4) && room[4] == 0, "%02x %02x %02x %02x %02x", room[0], room[1], room[2],
	      room[3], room[4]);

	f = fmemopen(room, 4, "w");
	NEED(f, "%s", strerror(errno));
	fputs("123456", f);
	errno = 0;
	r = fflush(f);
	CHECK(r == EOF && errno == ENOSPC && ferror(f), "%d, error %d: %s", r, ferror(f), strerror(errno));
	CHECK(!memcmp(room, "1234", 4), "%.4s", room);
	fclose(f);

	/* A text that fits is followed by a NUL. */
	f = fmemopen(room, 4, "w");
	NEED(f, "%s", strerror(errno));
	CHECK(fputs("ab", f) >= 0 && fclose(f) == 0 && !memcmp(room, "ab", 3), "%.4s", room);
}

/* The formats that fail. A field as wide as the least `int` is one no output
 * can hold; and where `asprintf` fails, the pointer is null, which is more
 * than POSIX promises. */
void stdio_format(void)
{
	static const wchar_t none[] = { 0xd800, 0 };
	wchar_t wide[8];
	char text[8], *made = text;
	volatile int width = INT_MIN;
	int r;

	errno = 0;
	r = snprintf(text, sizeof text, "%*d", width, 1);
	CHECK(r == -1 && errno == EOVERFLOW, "snprintf is %d: %s", r, strerror(errno));
	errno = 0;
	r = swprintf(wide, 8, L"%*d", width, 1);
	CHECK(r == -1 && errno == EOVERFLOW, "swprintf is %d: %s", r, strerror(errno));
	errno = 0;
	r = swprintf(wide, 3, L"abcdef");
	CHECK(r == -1 && errno == EOVERFLOW, "a truncated swprintf is %d: %s", r, strerror(errno));
	errno = 0;
	r = asprintf(&made, "%ls", none);
	CHECK(r == -1 && errno == EILSEQ, "asprintf is %d: %s", r, strerror(errno));
	CHECK(!made, "the pointer is as it was: %d", made == text);
}
