/* musl's regcomp with each of its allocations failing in turn.
 *
 * `regcomp.c` and `tre-mem.c` are compiled on the host, against musl's own
 * headers, with `malloc` and its three companions renamed to `oom.c`'s, and
 * `regcomp` and `regfree` renamed so that they are not the host's. For each
 * pattern the compile is run once to count its allocations, then again for
 * each of them, with that one answering null. A compile that fails must say
 * REG_ESPACE; one that goes on after a null allocation reads through it, and
 * ends the program by a signal. The program ends 0 when every compile has said
 * what it should, and 1, saying which, when one has said another thing.
 */

#include <regex.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

extern long oom_calls, oom_fail_at;

static void say(const char *text)
{
	write(2, text, strlen(text));
}

/* Compiles `pattern` with each of its allocations failing in turn. */
static int sweep(const char *pattern, int flags)
{
	regex_t re;
	long calls, k;
	int r;

	oom_calls = 0;
	oom_fail_at = 0;
	if (regcomp(&re, pattern, flags)) {
		say("does not compile: ");
		say(pattern);
		say("\n");
		return 1;
	}
	regfree(&re);
	calls = oom_calls;
	for (k = 1; k <= calls; k++) {
		oom_calls = 0;
		oom_fail_at = k;
		r = regcomp(&re, pattern, flags);
		oom_fail_at = 0;
		if (r == 0)
			regfree(&re);
		else if (r != REG_ESPACE) {
			say("not REG_ESPACE with an allocation failing: ");
			say(pattern);
			say("\n");
			return 1;
		}
	}
	return 0;
}

/* The alternation of `terms` branches, each a group or a letter. The nodes of
 * a pattern fill a block of the parser's memory, a block's allocation is what
 * fails, and a longer pattern puts the end of a block at each of the places
 * where the parser joins a branch to the others. */
static int alternation(int terms, int grouped, const char *bar, int flags)
{
	static char pattern[1024];
	size_t n = 0;
	int i;

	for (i = 0; i < terms; i++) {
		if (grouped)
			pattern[n++] = '(';
		pattern[n++] = 'a' + i % 26;
		if (grouped) {
			pattern[n++] = 'b';
			pattern[n++] = ')';
		}
		if (i + 1 < terms) {
			strcpy(pattern + n, bar);
			n += strlen(bar);
		}
	}
	pattern[n] = 0;
	return sweep(pattern, flags);
}

int main(void)
{
	static const char *const fixed[] = {
		"a", "ab|cd", "(ab|cd)*e", "(a|b|c)+d?", "a{2,5}b", "[[:alpha:]]+[0-9]*",
		"(a)(b)(c)\\3\\2\\1", "^(a*|b+)(c|d)$", "((a|b)(c|d))*", "x(y(z|w)?)*|q",
		"a|b|c|d|e|f|g|h", "(((a)))", "[^a-z]|.", "a**", "\\<x\\>|y", "(a|)", "(|a)b",
		".{3}|\\w+", 0
	};
	static const char *const basic[] = { "a\\|b", "\\(a\\)\\1", "a*b\\{2\\}", "\\(^a\\|b$\\)*", 0 };
	int i, terms, pass;

	for (pass = 0; pass < 2; pass++) {
		int flags = REG_EXTENDED | (pass ? REG_NOSUB : 0);

		for (i = 0; fixed[i]; i++)
			if (sweep(fixed[i], flags))
				return 1;
		for (terms = 1; terms <= 30; terms++)
			if (alternation(terms, 1, "|", flags) || alternation(terms, 0, "|", flags))
				return 1;
	}
	for (i = 0; basic[i]; i++)
		if (sweep(basic[i], 0))
			return 1;
	for (terms = 1; terms <= 30; terms++)
		if (alternation(terms, 0, "\\|", 0))
			return 1;
	return 0;
}
