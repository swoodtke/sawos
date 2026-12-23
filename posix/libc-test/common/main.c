/* The `main` of a program that holds many of libc-test's tests: it runs the
 * one its own path names. The image's archive holds the program once and links
 * it at `/libc-test/DIR/NAME` for each test, so a test is a process of its own
 * whose argv[0] is that path, as it is in a build of one program a test. */

#include <stdio.h>
#include <string.h>

struct libctest_test {
	const char *file;
	int (*run)();
	struct libctest_test *next;
};

struct libctest_test *libctest_tests;

/* Whether `file`, a source as the compiler was given it, is the test `name`,
 * its `DIR/NAME`. */
static int is_test(const char *file, const char *name)
{
	size_t f = strlen(file), n = strlen(name);

	return f > n + 3 && file[f - n - 3] == '/' &&
	       memcmp(file + f - n - 2, name, n) == 0 &&
	       strcmp(file + f - 2, ".c") == 0;
}

int main(int argc, char **argv)
{
	static const char top[] = "/libc-test/";
	struct libctest_test *t;

	if (argc < 1 || strncmp(argv[0], top, sizeof top - 1) != 0) {
		printf("libc-test: run as %sDIR/NAME, not as %s\n", top,
		       argc < 1 ? "nothing" : argv[0]);
		return 2;
	}
	for (t = libctest_tests; t; t = t->next)
		if (is_test(t->file, argv[0] + sizeof top - 1))
			return t->run(argc, argv);
	printf("libc-test: this program does not hold the test %s\n", argv[0]);
	return 2;
}
