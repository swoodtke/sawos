/* What the library works out by itself, with no call to the system: patterns
 * and numbers, at the inputs where one step of its reading decides the answer.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fnmatch.h>
#include <iconv.h>
#include <langinfo.h>
#include <locale.h>
#include <math.h>
#include <nl_types.h>
#include <regex.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wchar.h>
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

/* Text the library decodes and measures by tables of its own. The last
 * characters of the tag and variation-selector ranges have no width, the
 * categories a locale's mask leaves out are the C locale's, and the four-byte
 * codes of GB18030 are the characters they number, whichever plane. */
void library_text(void)
{
	static const struct {
		unsigned char gb[4];
		const char *utf8;
	} codes[] = {
		{ { 0x90, 0x30, 0x81, 0x30 }, "\xf0\x90\x80\x80" },
		{ { 0xe3, 0x32, 0x9a, 0x35 }, "\xf4\x8f\xbf\xbf" },
	};
	const char *codeset;
	iconv_t cd;
	locale_t loc;
	size_t i;

	CHECK(wcwidth(0xe0001) == 0 && wcwidth(0xe007f) == 0 && wcwidth(0xe0080) == 1, "%d, %d, %d", wcwidth(0xe0001),
	      wcwidth(0xe007f), wcwidth(0xe0080));
	CHECK(wcwidth(0xe0100) == 0 && wcwidth(0xe01ef) == 0 && wcwidth(0xe01f0) == 1, "%d, %d, %d", wcwidth(0xe0100),
	      wcwidth(0xe01ef), wcwidth(0xe01f0));

	loc = newlocale(LC_COLLATE_MASK, "C", 0);
	NEED(loc, "%s", strerror(errno));
	codeset = nl_langinfo_l(CODESET, loc);
	CHECK(strcmp(codeset, "UTF-8"), "a category outside the mask has the codeset %s", codeset);
	freelocale(loc);

	cd = iconv_open("UTF-8", "GB18030");
	NEED(cd != (iconv_t)-1, "%s", strerror(errno));
	for (i = 0; i < sizeof codes / sizeof codes[0]; i++) {
		char in[4], out[8], *ip = in, *op = out;
		size_t il = 4, ol = sizeof out, r;

		memcpy(in, codes[i].gb, 4);
		r = iconv(cd, &ip, &il, &op, &ol);
		CHECK(r != (size_t)-1 && il == 0 && ol == sizeof out - 4 && !memcmp(out, codes[i].utf8, 4),
		      "row %zu: %zd, %zu left, %02x %02x %02x %02x", i, (ssize_t)r, il, (unsigned char)out[0],
		      (unsigned char)out[1], (unsigned char)out[2], (unsigned char)out[3]);
	}
	iconv_close(cd);
}

/* The descriptor `catopen` gives for a catalog it did not find is not one to
 * read through: `catgets` of it answers the text it was given. */
void library_catgets(void)
{
	char *s;

	errno = 0;
	s = catgets((nl_catd)-1, 1, 1, "given");
	CHECK(s && !strcmp(s, "given") && errno == EBADF, "%s, %s", s ? s : "null", strerror(errno));
}
