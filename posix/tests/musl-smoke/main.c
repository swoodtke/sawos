/* musl, built for SOS, run: `strlen`, `qsort`, `snprintf` of integers,
 * `strtol` and `long double` (`strtold`, arithmetic and `printf`, through the
 * binary128 helpers of `posix/compiler-rt`), each checked against a value
 * worked out by hand, with each result printed through the raw console so a
 * transcript says what was computed.
 *
 * None of them makes a system call or touches `errno` on these inputs, so
 * the program needs nothing of musl's start-up (no thread pointer, no
 * auxiliary vector) and nothing of a backend: it runs on the stub that
 * answers every syscall `-ENOSYS`.
 *
 * A check that fails prints `SOS musl: FAIL what`, and the exit code is 100
 * and the number that failed, so the launcher's `status=` word is 65591
 * (`Exited` << 16 | 55) for a run in which every check held and no other value.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sos.h"

#define PASS_CODE 55

static int failed;

static void check(int ok, const char *what)
{
	if (!ok) {
		sos_puts("SOS musl: FAIL ");
		sos_puts(what);
		sos_puts("\n");
		failed++;
	}
}

/* Print `label` and `value` on one line. */
static void line(const char *label, const char *value)
{
	sos_puts("SOS musl: ");
	sos_puts(label);
	sos_puts(value);
	sos_puts("\n");
}

static int ascending(const void *a, const void *b)
{
	int x = *(const int *)a, y = *(const int *)b;

	return (x > y) - (x < y);
}

int main(void)
{
	char buf[128];
	int sorted[] = {5, 2, 9, 1, 7, 3, 8, 3};
	char *rest;
	size_t n;
	long v;
	int i, at;

	/* strlen: a string, an empty one, and one holding a byte past a NUL. */
	n = strlen("hello, musl");
	snprintf(buf, sizeof buf, "%d", (int)n);
	line("strlen ", buf);
	check(n == 11, "strlen of a string");
	check(strlen("") == 0, "strlen of the empty string");
	check(strlen("ab\0cd") == 2, "strlen stops at the first NUL");

	/* qsort: eight ints with a repeat, to an order checked pairwise and
	 * printed. */
	qsort(sorted, sizeof sorted / sizeof sorted[0], sizeof sorted[0],
	      ascending);
	at = 0;
	for (i = 0; i < 8; i++)
		at += snprintf(buf + at, sizeof buf - at, "%d ", sorted[i]);
	line("qsort ", buf);
	for (i = 1; i < 8; i++)
		check(sorted[i - 1] <= sorted[i], "qsort order");
	check(sorted[0] == 1 && sorted[7] == 9, "qsort ends");

	/* snprintf of integers: signed, unsigned, hex, widths, flags, and a long
	 * past 32 bits; and the truncation rule, which answers the length the
	 * whole output would have had. */
	n = snprintf(buf, sizeof buf, "%d|%u|%x|%5d|%-5d|%05d|%ld", -42, 42u,
	             0xbeefu, 7, 7, 7, 1234567890123L);
	line("snprintf ", buf);
	check(strcmp(buf, "-42|42|beef|    7|7    |00007|1234567890123") == 0,
	      "snprintf of integers");
	check(n == strlen(buf), "snprintf's length");
	n = snprintf(buf, 5, "%d", 123456789);
	check(n == 9 && strcmp(buf, "1234") == 0, "snprintf truncates");

	/* strtol: a base-10 number with a sign and a tail, a hexadecimal one with
	 * its prefix, an octal one, and base 0's three readings. */
	v = strtol("  -1234abc", &rest, 10);
	snprintf(buf, sizeof buf, "%ld rest=%s", v, rest);
	line("strtol ", buf);
	check(v == -1234 && strcmp(rest, "abc") == 0, "strtol with a tail");
	check(strtol("0x7f", NULL, 16) == 127, "strtol hex with prefix");
	check(strtol("777", NULL, 8) == 511, "strtol octal");
	check(strtol("0x10", NULL, 0) == 16 && strtol("010", NULL, 0) == 8 &&
	      strtol("10", NULL, 0) == 10, "strtol base 0");

	/* long double, which is binary128 in software on aarch64: printf and
	 * strtold go through the helpers of `posix/compiler-rt`, and their
	 * answers are checked as the values they stand for. */
	{
		long double q = strtold("1.5", &rest);

		check(q == 1.5L && *rest == '\0', "strtold");
		check(q * q == 2.25L && q + q == 3.0L && q / 2 == 0.75L,
		      "long double arithmetic");
		snprintf(buf, sizeof buf, "%.3Lf %Lg", q * q + 0.25L, q * 1000);
		line("long double ", buf);
		check(strcmp(buf, "2.500 1500") == 0, "snprintf of long double");
		check((int)(q * 10) == 15 && (long long)(-q * 100) == -150,
		      "long double to integer");
	}

	sos_puts(failed ? "SOS musl: failed\n" : "SOS musl: done\n");
	return failed ? 100 + failed : PASS_CODE;
}
