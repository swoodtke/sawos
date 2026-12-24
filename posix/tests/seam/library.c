/* What the library works out by itself, with no call to the system: patterns
 * and numbers, at the inputs where one step of its reading decides the answer.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fnmatch.h>
#include <locale.h>
#include <math.h>
#include <regex.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "seam.h"

/* A back-reference names a group that has ended. One inside its own group is
 * refused: matched, it could stand for a text that grows with every step.
 * Nothing is matched against a pattern that should not compile, since a match
 * that never ends would say nothing. */
void library_regex(void)
{
	static const char *const inside[] = { "\\(^a*\\1\\)*", "\\(a\\1\\)", "\\(\\(a\\)b\\1\\)" };
	regmatch_t m[2];
	regex_t re;
	size_t i;
	int r;

	for (i = 0; i < sizeof inside / sizeof inside[0]; i++) {
		r = regcomp(&re, inside[i], 0);
		CHECK(r == REG_ESUBREG, "%s compiles to %d", inside[i], r);
		if (r == 0)
			regfree(&re);
	}
	r = regcomp(&re, "\\(\\(a*\\)b\\2\\)", 0);
	NEED(r == 0, "a group that has ended, inside one that has not: %d", r);
	r = regexec(&re, "aabaa", 2, m, 0);
	CHECK(r == 0 && m[0].rm_so == 0 && m[0].rm_eo == 5, "%d, %d to %d", r, (int)m[0].rm_so, (int)m[0].rm_eo);
	regfree(&re);
}

/* Each row is one pattern, one string and whether they match. The names of
 * two bytes and more are UTF-8. That a range whose ends are the wrong way
 * round matches nothing is one of the two readings POSIX allows. */
void library_fnmatch(void)
{
	static const struct {
		const char *pattern, *string;
		int flags, want;
	} rows[] = {
		/* A leading period, itself or escaped. */
		{ ".x", ".x", FNM_PERIOD, 0 },
		{ "\\.x", ".x", FNM_PERIOD, 0 },
		{ "?x", ".x", FNM_PERIOD, FNM_NOMATCH },
		/* What follows a range that ends in a character of several bytes. */
		{ "[a-\xc3\xa9]", "\xc3\xa9", 0, 0 },
		{ "[a-\xc3\xa9" "0]", "0", 0, 0 },
		{ "[a-\xc3\xa9\xe2\x82\xac]", "\xe2\x82\xac", 0, 0 },
		/* A range the wrong way round, and a `-` that makes no range. */
		{ "[z-a]", "z", 0, FNM_NOMATCH },
		{ "[z-a]", "a", 0, FNM_NOMATCH },
		{ "[z-]", "z", 0, 0 },
		{ "[z-]", "-", 0, 0 },
		/* A byte that begins no character, where the pattern has ended. */
		{ "a", "a\xff", 0, FNM_NOMATCH },
		{ "*a", "xa\xff", 0, FNM_NOMATCH },
	};
	size_t i;

	NEED(setlocale(LC_CTYPE, "C.UTF-8"), "no UTF-8 locale");
	for (i = 0; i < sizeof rows / sizeof rows[0]; i++) {
		int r = fnmatch(rows[i].pattern, rows[i].string, rows[i].flags);

		CHECK(r == rows[i].want, "row %zu, %s: %d, not %d", i, rows[i].pattern, r, rows[i].want);
	}
}

/* 2 to the -1060th less a part in 2 to the 60th: below the least normal number
 * and no double, so it is rounded up, to a power of two, and is an underflow.
 */
#define NEAR_TINY "8.094771541462983372767808e-320"

void library_numbers(void)
{
	volatile double low = -0x1.8p15;
	double d;

	errno = 0;
	d = strtod(NEAR_TINY, 0);
	CHECK(d == 0x1p-1060 && errno == ERANGE, "%a: %s", d, strerror(errno));
	d = acosh(low);
	CHECK(isnan(d), "acosh(%g) is %g", low, d);
}
