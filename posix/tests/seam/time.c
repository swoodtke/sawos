/* Local time by a zone file of the archive, and the clocks beside each other.
 *
 * `/etc/zoneinfo/test` is made from `zone/test.zone`, which says what it
 * holds: OLD at +1:30, from 1980 MID at +5:45 with a summer of MDT at +6:45
 * in 1990, and from 2000 the rule of NEW at -3:30 and NDT at -2:30, from the
 * second Sunday of March to the first of November. No hour here is UTC's.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#include "seam.h"

static const struct {
	time_t at;
	const char *local;
	int dst;
} moments[] = {
	/* The offsets of the table. */
	{ 0, "1970-01-01 01:30:00 OLD +0130", 0 },
	{ 315532799, "1980-01-01 01:29:59 OLD +0130", 0 },
	{ 315532800, "1980-01-01 05:45:00 MID +0545", 0 },
	{ 638927999, "1990-04-01 05:44:59 MID +0545", 0 },
	{ 638928000, "1990-04-01 06:45:00 MDT +0645", 1 },
	{ 700000000, "1992-03-08 02:11:40 MID +0545", 0 },
	/* The rule, on both sides of both of its days. */
	{ 1768478400, "2026-01-15 08:30:00 NEW -0330", 0 },
	{ 1772947799, "2026-03-08 01:59:59 NEW -0330", 0 },
	{ 1772947800, "2026-03-08 03:00:00 NDT -0230", 1 },
	{ 1784116800, "2026-07-15 09:30:00 NDT -0230", 1 },
	{ 1793507399, "2026-11-01 01:59:59 NDT -0230", 1 },
	{ 1793507400, "2026-11-01 01:00:00 NEW -0330", 0 },
};
#define MOMENTS (sizeof moments / sizeof moments[0])

static const char *local_text(time_t at, struct tm *tm)
{
	static char text[64];

	if (!localtime_r(&at, tm))
		return "none";
	strftime(text, sizeof text, "%Y-%m-%d %H:%M:%S %Z %z", tm);
	return text;
}

static void set_zone(const char *zone)
{
	setenv("TZ", zone, 1);
	tzset();
}

void time_zone(void)
{
	struct tm tm;
	const char *text;
	size_t i;

	set_zone(":/etc/zoneinfo/test");
	CHECK(!strcmp(tzname[0], "NEW") && !strcmp(tzname[1], "NDT") && timezone == 12600 && daylight,
	      "%s, %s, %ld, %d", tzname[0], tzname[1], timezone, daylight);
	for (i = 0; i < MOMENTS; i++) {
		time_t back;

		text = local_text(moments[i].at, &tm);
		CHECK(!strcmp(text, moments[i].local) && tm.tm_isdst == moments[i].dst, "%ld is %s, dst %d, not %s",
		      (long)moments[i].at, text, tm.tm_isdst, moments[i].local);
		back = mktime(&tm);
		CHECK(back == moments[i].at, "%ld comes back %ld", (long)moments[i].at, (long)back);
	}

	/* The name without its colon is the same file, a zone of its own text
	 * needs none, and one that is not there is UTC. */
	set_zone("UTC0");
	text = local_text(0, &tm);
	CHECK(!strcmp(text, "1970-01-01 00:00:00 UTC +0000"), "%s", text);
	set_zone("/etc/zoneinfo/test");
	text = local_text(0, &tm);
	CHECK(!strcmp(text, moments[0].local), "%s", text);
	set_zone("EST5EDT,M3.2.0,M11.1.0");
	text = local_text(1784116800, &tm);
	CHECK(!strcmp(text, "2026-07-15 08:00:00 EDT -0400"), "%s", text);
	set_zone(":/etc/zoneinfo/none");
	text = local_text(0, &tm);
	CHECK(!strcmp(text, "1970-01-01 00:00:00 UTC +0000"), "%s", text);
}

/* A zone file of the format's first version, whose times are 32 bits and which
 * has no second part: ONE at +1:30, and TWO at +5:45 from 100000 to 2000000000
 * seconds. */
static const unsigned char first_version[] = {
	'T', 'Z', 'i', 'f', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
	/* The counts: universal, standard, leap seconds, times, types, names. */
	0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 2, 0, 0, 0, 8,
	0x00, 0x01, 0x86, 0xa0, 0x77, 0x35, 0x94, 0x00,
	1, 0,
	0x00, 0x00, 0x15, 0x18, 0, 0,
	0x00, 0x00, 0x50, 0xdc, 0, 4,
	'O', 'N', 'E', 0, 'T', 'W', 'O', 0,
};

/* The same, with one transition: ONE at +1:30 before 100000 seconds, TWO at
 * +5:45 from then on. */
static const unsigned char one_transition[] = {
	'T', 'Z', 'i', 'f', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
	0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0, 8,
	0x00, 0x01, 0x86, 0xa0,
	1,
	0x00, 0x00, 0x15, 0x18, 0, 0,
	0x00, 0x00, 0x50, 0xdc, 0, 4,
	'O', 'N', 'E', 0, 'T', 'W', 'O', 0,
};

void time_version(void)
{
	char zone[300] = ":";
	struct tm tm;
	const char *text;
	FILE *f = fopen("first", "w");

	NEED(f && fwrite(first_version, 1, sizeof first_version, f) == sizeof first_version && fclose(f) == 0, "%s",
	     strerror(errno));
	NEED(getcwd(zone + 1, sizeof zone - 10), "%s", strerror(errno));
	set_zone(strcat(zone, "/first"));
	text = local_text(0, &tm);
	CHECK(!strcmp(text, "1970-01-01 01:30:00 ONE +0130"), "%s", text);
	text = local_text(1000000000, &tm);
	CHECK(!strcmp(text, "2001-09-09 07:31:40 TWO +0545"), "%s", text);
	unlink("first");
}

void time_single(void)
{
	char zone[300] = ":";
	struct tm tm;
	const char *text;
	FILE *f;

	/* A file with one transition: the first type holds before it. */
	f = fopen("single", "w");
	NEED(f && fwrite(one_transition, 1, sizeof one_transition, f) == sizeof one_transition && fclose(f) == 0, "%s",
	     strerror(errno));
	NEED(getcwd(zone + 1, sizeof zone - 10), "%s", strerror(errno));
	set_zone(strcat(zone, "/single"));
	text = local_text(0, &tm);
	CHECK(!strcmp(text, "1970-01-01 01:30:00 ONE +0130"), "%s", text);
	text = local_text(99999, &tm);
	CHECK(!strcmp(text, "1970-01-02 05:16:39 ONE +0130"), "%s", text);
	unlink("single");
}

void time_format(void)
{
	char text[200], small[5];
	struct tm tm;
	time_t at = 1784116800, back;
	size_t n;

	set_zone(":/etc/zoneinfo/test");
	NEED(localtime_r(&at, &tm), "%s", strerror(errno));
	n = strftime(text, sizeof text, "%a %A %b %B %e %j %U %W %V %G %u %w %y %C %I %p %D %F %R %T %s %%", &tm);
	CHECK(n == strlen(text) &&
	          !strcmp(text, "Wed Wednesday Jul July 15 196 28 28 29 2026 3 3 26 20 09 AM 07/15/26 2026-07-15 "
	                        "09:30 09:30:00 1784116800 %"),
	      "%s", text);
	n = strftime(text, sizeof text, "%c|%x|%X", &tm);
	CHECK(!strcmp(text, "Wed Jul 15 09:30:00 2026|07/15/26|09:30:00"), "%s", text);
	CHECK(strftime(small, sizeof small, "%Y-", &tm) == 0, "five bytes hold %%Y- and its NUL");
	CHECK(strftime(small, sizeof small, "%Y", &tm) == 4 && !strcmp(small, "2026"), "%s", small);

	/* What was written reads back, in the zone and in UTC. */
	memset(&tm, 0, sizeof tm);
	CHECK(strptime("2026-07-15 09:30:00", "%Y-%m-%d %H:%M:%S", &tm) != 0, "strptime");
	tm.tm_isdst = -1;
	back = mktime(&tm);
	CHECK(back == at && tm.tm_isdst == 1, "%ld, dst %d", (long)back, tm.tm_isdst);
	NEED(gmtime_r(&at, &tm), "%s", strerror(errno));
	strftime(text, sizeof text, "%F %T %Z", &tm);
	CHECK(!strcmp(text, "2026-07-15 12:00:00 UTC"), "%s", text);
	CHECK(timegm(&tm) == at, "%ld", (long)timegm(&tm));
}

/* 2026-01-01: a clock that counts from the machine's start is not past it. */
#define PAST 1767225600

/* `gettimeofday` as the system's own call. The library's reads
 * `clock_gettime`, so no program meets this one by its name, and it is no
 * part of POSIX. */
static int system_gettimeofday(struct timeval *tv)
{
	return (int)syscall(SYS_gettimeofday, tv, 0);
}

/* The realtime clock is the time of day, it moves, and each way to read it
 * gives a reading that lies between the two about it. */
void time_clocks(void)
{
	const struct timespec nap = { 0, 20000000 };
	struct timespec before, after;
	long long moved;
	int i;

	CHECK(clock_gettime(CLOCK_REALTIME, &before) == 0, "%s", strerror(errno));
	CHECK(before.tv_sec > PAST, "%ld seconds, not past %ld", (long)before.tv_sec, (long)PAST);
	CHECK(nanosleep(&nap, 0) == 0, "%s", strerror(errno));
	CHECK(clock_gettime(CLOCK_REALTIME, &after) == 0, "%s", strerror(errno));
	moved = (after.tv_sec - before.tv_sec) * 1000000000LL + after.tv_nsec - before.tv_nsec;
	CHECK(moved >= nap.tv_nsec, "%lld ns over a sleep of %ld", moved, (long)nap.tv_nsec);

	for (i = 0; i < 20; i++) {
		struct timespec a, b;
		struct timeval tv;
		time_t t;
		long long lo, us, hi;

		CHECK(clock_gettime(CLOCK_REALTIME, &a) == 0, "%s", strerror(errno));
		CHECK((i % 2 ? gettimeofday(&tv, 0) : system_gettimeofday(&tv)) == 0, "%s", strerror(errno));
		t = time(0);
		CHECK(clock_gettime(CLOCK_REALTIME, &b) == 0, "%s", strerror(errno));
		lo = a.tv_sec * 1000000LL + a.tv_nsec / 1000;
		us = tv.tv_sec * 1000000LL + tv.tv_usec;
		hi = b.tv_sec * 1000000LL + b.tv_nsec / 1000;
		CHECK(lo <= us && us <= hi, "%s: %lld, %lld, %lld", i % 2 ? "the library's" : "the system's", lo, us, hi);
		CHECK(a.tv_sec <= t && t <= b.tv_sec, "%ld, %ld, %ld", (long)a.tv_sec, (long)t, (long)b.tv_sec);
		CHECK(tv.tv_usec >= 0 && tv.tv_usec < 1000000, "%ld", (long)tv.tv_usec);
	}
}

/* The time a file server stamps a change with is the realtime clock's, the
 * same reading a program has of it: the stamp of a write lies between a
 * reading before it and one after, and a time a program sets is kept as given.
 * The file lies in the working directory, which is a file server of its own
 * (tmpfs) and not the program's archive. */
void time_files(void)
{
	const char name[] = "stamped";
	const struct timespec set[2] = { { 1000000000, 123 }, { 1100000000, 456 } };
	struct timespec before, after;
	struct stat st;
	long long lo, at, hi;
	int fd;

	fd = open(name, O_CREAT | O_RDWR | O_TRUNC, 0644);
	NEED(fd >= 0, "%s", strerror(errno));
	CHECK(clock_gettime(CLOCK_REALTIME, &before) == 0, "%s", strerror(errno));
	CHECK(write(fd, "x", 1) == 1, "%s", strerror(errno));
	CHECK(clock_gettime(CLOCK_REALTIME, &after) == 0, "%s", strerror(errno));
	NEED(fstat(fd, &st) == 0, "%s", strerror(errno));
	lo = before.tv_sec * 1000000000LL + before.tv_nsec;
	hi = after.tv_sec * 1000000000LL + after.tv_nsec;
	at = st.st_mtim.tv_sec * 1000000000LL + st.st_mtim.tv_nsec;
	CHECK(st.st_mtim.tv_sec > PAST, "the mtime is %ld, not past %ld", (long)st.st_mtim.tv_sec, (long)PAST);
	CHECK(lo <= at && at <= hi, "the mtime %lld is not between %lld and %lld", at, lo, hi);
	at = st.st_ctim.tv_sec * 1000000000LL + st.st_ctim.tv_nsec;
	CHECK(lo <= at && at <= hi, "the ctime %lld is not between %lld and %lld", at, lo, hi);

	NEED(utimensat(AT_FDCWD, name, set, 0) == 0, "%s", strerror(errno));
	NEED(stat(name, &st) == 0, "%s", strerror(errno));
	CHECK(st.st_atim.tv_sec == 1000000000 && st.st_atim.tv_nsec == 123 && st.st_mtim.tv_sec == 1100000000 &&
	          st.st_mtim.tv_nsec == 456,
	      "the times set are %ld.%ld and %ld.%ld", (long)st.st_atim.tv_sec, (long)st.st_atim.tv_nsec,
	      (long)st.st_mtim.tv_sec, (long)st.st_mtim.tv_nsec);
	close(fd);
	unlink(name);
}
