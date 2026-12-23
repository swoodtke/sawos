/* Included ahead of every test's source (`-include` in the manifests of
 * `general/` and `math/`), so that one program can hold many tests: a test's
 * `main` becomes local to its own object, and a constructor adds it to the list
 * `common/main.c` looks a test up in.
 *
 * It includes nothing, since a test defines its feature macros (`_GNU_SOURCE`)
 * before its own first include.
 *
 * `main` stays `main` to the compiler, which is what makes a test that runs off
 * its end return 0: the manifests compile the tests as hosted C (`-fhosted`)
 * for the same reason, since C promises that of `main` there alone. It may not
 * be `static`; the attribute gives it the same linkage. Its declaration here
 * has no parameter list, so each of the forms the tests define it in
 * (`main()`, `main(void)`, `main(int, char **)`) agrees with it.
 *
 * The test's file name is taken where the test defines `main`, since a macro
 * gives the name of the file it is used in and no predefined one gives it here.
 * So `int main(void)` reads: a declaration that ends the `int`, the function
 * that answers the name, and the test's `main`.
 *
 * An image's system-call stub is compiled with the manifest's `c-flags` too,
 * and is no test: it does not have the manifest's `defines`, `LIBC_TEST` among
 * them, and this file is empty for it. */

#ifdef LIBC_TEST

struct libctest_test {
	const char *file;
	int (*run)();
	struct libctest_test *next;
};

extern struct libctest_test *libctest_tests;

static const char *libctest_file(void);
__attribute__((internal_linkage)) int main();

__attribute__((constructor)) static void libctest_register(void)
{
	static struct libctest_test test;

	test.file = libctest_file();
	test.run = main;
	test.next = libctest_tests;
	libctest_tests = &test;
}

#define main(...)                                                             \
	libctest_nothing(void);                                               \
	static const char *libctest_file(void) { return __FILE__; }           \
	int main(__VA_ARGS__)

#endif
