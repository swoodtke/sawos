/* What is so before `main` and after it: the arguments and environment, the
 * auxiliary vector, the thread-local storage, the constructors, and the
 * order in which a program ends.
 *
 * The constructors here run in every process of this program, before the
 * test is chosen, so they only record; `startup_constructors` reads what
 * they recorded.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/auxv.h>
#include <sys/stat.h>
#include <spawn.h>
#include <unistd.h>
#include "seam.h"

void malloc_child(int want);

static _Thread_local int tls_data = 41;
static _Thread_local int tls_zero;
static _Thread_local _Alignas(64) char tls_wide[100] = "wide";
static _Thread_local _Alignas(64) char tls_wide_zero[100];
/* Several pages, so that a block made without its zeroed part shares some with
 * what the program takes next. */
static _Thread_local char tls_much_zero[40000];

/* What each constructor recorded, in the order they ran. */
static char order[16];
static int ordered;

/* What the first of them could do. */
static int early_errno;
static int early_heap;
static int early_env;
static int early_tls;

static void ran(char c)
{
	if (ordered < (int)sizeof order - 1)
		order[ordered++] = c;
}

__attribute__((constructor)) static void with_none(void)
{
	ran('n');
}

__attribute__((constructor(200))) static void at_200(void)
{
	ran('c');
}

__attribute__((constructor(101))) static void at_101(void)
{
	char *p;

	ran('a');
	errno = 0;
	if (open("/none", O_RDONLY) == -1)
		early_errno = errno;
	p = malloc(5000);
	if (p) {
		memset(p, 1, 5000);
		early_heap = 1;
		free(p);
	}
	early_env = environ != 0 && getenv("PATH") != 0;
	early_tls = tls_data == 41 && tls_zero == 0;
	tls_zero = 7;
}

__attribute__((constructor(102))) static void at_102(void)
{
	ran('b');
}

static void by_hand(void)
{
	ran('h');
}

/* An entry of the array itself, with no attribute's help. */
__attribute__((section(".init_array"), used)) static void (*const entry)(void) = by_hand;

void startup_constructors(void)
{
	CHECK(ordered == 5, "%d ran: %s", ordered, order);
	CHECK(!strncmp(order, "abc", 3), "those with a priority ran as %s", order);
	CHECK(strchr(order, 'n') && strchr(order, 'h'), "those with none: %s", order);
	CHECK(early_errno == ENOENT, "a constructor's failed open is %d", early_errno);
	CHECK(early_heap && early_env, "in a constructor: malloc %d, the environment %d", early_heap, early_env);
	CHECK(early_tls && tls_zero == 7, "in a constructor: thread-local %d, now %d", early_tls, tls_zero);
}

void startup_tls(void)
{
	/* The addresses are read back, or the compiler takes what the
	 * declarations say as true, the alignment and the zeros of an array
	 * nothing writes, and drops the checks. */
	char *volatile wide = tls_wide, *volatile wide_zero = tls_wide_zero, *volatile much_zero = tls_much_zero;
	char *much = much_zero, *taken;
	const size_t take = 200000;
	size_t i;

	CHECK(tls_data == 41 && !strcmp(tls_wide, "wide"), "%d, %s", tls_data, tls_wide);
	for (i = 5; i < sizeof tls_wide; i++)
		CHECK(tls_wide[i] == 0, "byte %zu is %d", i, tls_wide[i]);
	for (i = 0; i < sizeof tls_wide_zero; i++)
		CHECK(tls_wide_zero[i] == 0, "byte %zu is %d", i, tls_wide_zero[i]);
	for (i = 0; i < sizeof tls_much_zero && much[i] == 0; i++)
		;
	CHECK(i == sizeof tls_much_zero, "byte %zu of the zeroed part is %d", i, much[i % sizeof tls_much_zero]);

	/* The block is the thread's alone: memory taken now has nothing of it. */
	memset(much, 'y', sizeof tls_much_zero);
	taken = calloc(1, take);
	NEED(taken, "%s", strerror(errno));
	for (i = 0; i < take && taken[i] == 0; i++)
		;
	CHECK(i == take, "byte %zu of new memory is %d", i, taken[i % take]);
	memset(taken, 'z', take);
	for (i = 0; i < sizeof tls_much_zero && much[i] == 'y'; i++)
		;
	CHECK(i == sizeof tls_much_zero, "byte %zu of the block became %d", i, much[i % sizeof tls_much_zero]);
	free(taken);

	CHECK((uintptr_t)wide % 64 == 0 && (uintptr_t)wide_zero % 64 == 0, "%p and %p", (void *)wide,
	      (void *)wide_zero);
	memset(tls_wide, 'x', sizeof tls_wide);
	memset(tls_wide_zero, 'y', sizeof tls_wide_zero);
	tls_data = 42;
	CHECK(tls_wide[99] == 'x' && tls_wide_zero[0] == 'y' && tls_data == 42, "%c %c %d", tls_wide[99],
	      tls_wide_zero[0], tls_data);
}

/* The arguments of the child of startup_args, `args` as its mode's first. */
static char long_arg[5000];

static void make_long(void)
{
	size_t i;

	for (i = 0; i < sizeof long_arg - 1; i++)
		long_arg[i] = (char)('a' + i % 26);
}

/* Modes with arguments of their own: `child-args take N` takes N blocks of
 * memory, `child-args exit N` ends with the status N, and anything else is
 * startup_args' child. */
void child_args(int argc, char **argv)
{
	if (argc == 4 && !strcmp(argv[2], "take")) {
		malloc_child(atoi(argv[3]));
		return;
	}
	if (argc == 4 && !strcmp(argv[2], "exit"))
		exit(atoi(argv[3]));
	make_long();
	CHECK(argc == 6, "%d", argc);
	NEED(argc == 6, "%d", argc);
	CHECK(!strcmp(argv[0], "a name of its own"), "%s", argv[0]);
	CHECK(argv[2][0] == 0, "%s", argv[2]);
	CHECK(!strcmp(argv[3], " two  words\t\n\"\\"), "%s", argv[3]);
	CHECK(!strcmp(argv[4], long_arg), "%zu bytes", strlen(argv[4]));
	CHECK(argv[5][0] == 0, "%s", argv[5]);
	CHECK(argv[6] == 0, "argv has no end");
	CHECK(environ[0] && !strcmp(environ[0], "ONLY=one=two"), "%s", environ[0] ? environ[0] : "none");
	CHECK(environ[0] && environ[1] && !strcmp(environ[1], "EMPTY="), "a second string");
	CHECK(environ[0] && environ[1] && !environ[2], "the environment has no end");
	CHECK(getenv("ONLY") && !strcmp(getenv("ONLY"), "one=two"), "%s", getenv("ONLY") ? getenv("ONLY") : "none");
	CHECK(getenv("EMPTY") && !*getenv("EMPTY"), "a value that is empty");
	CHECK(!getenv("PATH"), "%s", getenv("PATH"));
	/* The board's page. `sysconf` is held to the same number and not to
	 * the vector, which is where a library may read it. */
	CHECK(getauxval(AT_PAGESZ) == 4096 && sysconf(_SC_PAGESIZE) == 4096, "%lu and %ld", getauxval(AT_PAGESZ),
	      sysconf(_SC_PAGESIZE));

	/* What the environment is made here is what a child of this one gets. */
	CHECK(setenv("ADDED", "by hand", 1) == 0 && unsetenv("ONLY") == 0, "%s", strerror(errno));
	CHECK(getenv("ADDED") && !getenv("ONLY") && !strcmp(getenv("ADDED"), "by hand"), "setenv");
}

void startup_args(void)
{
	char *argv[] = { "a name of its own", "child-args", "", " two  words\t\n\"\\", long_arg, "", 0 };
	char *env[] = { "ONLY=one=two", "EMPTY=", 0 };
	pid_t pid = 0;
	int err, st;

	make_long();
	err = posix_spawn(&pid, self, 0, 0, argv, env);
	NEED(err == 0, "%s", strerror(err));
	st = finish(pid);
	CHECK(exited(st, 0), "%s", status_text(st));
}

/* The child of startup_random: its 16 bytes to fd 1. */
void child_random(void)
{
	const void *r = (const void *)getauxval(AT_RANDOM);

	NEED(r, "no AT_RANDOM");
	NEED(write(1, r, 16) == 16, "%s", strerror(errno));
}

/* Each process is given 16 bytes of its own. */
void startup_random(void)
{
	unsigned char got[2][16];
	const unsigned char zero[16] = { 0 };
	int i;

	for (i = 0; i < 2; i++) {
		posix_spawn_file_actions_t fa;
		int p[2], st;

		make_pipe(p);
		posix_spawn_file_actions_init(&fa);
		posix_spawn_file_actions_adddup2(&fa, p[1], 1);
		st = finish(start("child-random", 0, 0, &fa, 0));
		posix_spawn_file_actions_destroy(&fa);
		CHECK(exited(st, 0), "%s", status_text(st));
		close(p[1]);
		NEED(read(p[0], got[i], 16) == 16, "%s", strerror(errno));
		close(p[0]);
		CHECK(memcmp(got[i], zero, 16) != 0, "process %d has zeros", i);
	}
	CHECK(memcmp(got[0], got[1], 16) != 0, "two processes have the same bytes, %02x%02x first", got[0][0],
	      got[0][1]);
}

/* The order of an end: each step adds its letter to stdout's buffer, which is
 * written after the last of them. */
static int telling;

static void third(void)
{
	putchar('3');
}

static void second(void)
{
	putchar('2');
}

static void late(void)
{
	putchar('l');
}

static void first(void)
{
	putchar('1');
	atexit(late);
}

__attribute__((destructor(101))) static void last_of_all(void)
{
	if (telling)
		putchar('z');
}

__attribute__((destructor)) static void plain_destructor(void)
{
	if (telling)
		putchar('y');
}

static void register_ends(void)
{
	telling = 1;
	atexit(third);
	atexit(second);
	atexit(first);
	putchar('m');
}

void child_exit_order(void)
{
	register_ends();
	exit(300);
}

/* `_exit` runs none of it. */
void child_exit_quick(void)
{
	register_ends();
	fflush(stdout);
	_exit(5);
}

static void hold_end(const char *mode, int code, const char *want)
{
	posix_spawn_file_actions_t fa;
	char got[32] = { 0 };
	int p[2], st;
	size_t n = 0;
	ssize_t r;

	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	st = finish(start(mode, 0, 0, &fa, 0));
	posix_spawn_file_actions_destroy(&fa);
	close(p[1]);
	while (n < sizeof got - 1 && (r = read(p[0], got + n, sizeof got - 1 - n)) > 0)
		n += (size_t)r;
	close(p[0]);
	CHECK(exited(st, code), "%s: %s, not %d", mode, status_text(st), code);
	CHECK(!strcmp(got, want), "%s wrote %s, not %s", mode, got, want);
}

/* The handlers of `atexit` run last registered first, one registered by a
 * handler next; then the destructors, against the order of the constructors;
 * then stdout is written. The status keeps its low 8 bits, all of them. */
void startup_exit(void)
{
	static const char *const codes[] = { "0", "1", "127", "128", "255", "256", "511" };
	size_t i;

	hold_end("child-exit-order", 300 & 0xFF, "m1l23yz");
	hold_end("child-exit-quick", 5, "m");
	for (i = 0; i < sizeof codes / sizeof codes[0]; i++) {
		int st = run("child-args", "exit", codes[i]);

		CHECK(exited(st, atoi(codes[i]) & 0xFF), "exit(%s): %s", codes[i], status_text(st));
	}
}

/* A child tells the mask it has, in three octal digits on descriptor 1. */
void child_umask(void)
{
	mode_t mask = umask(0);

	give_byte(1, (char)('0' + ((mask >> 6) & 7)));
	give_byte(1, (char)('0' + ((mask >> 3) & 7)));
	give_byte(1, (char)('0' + (mask & 7)));
}

/* The mask a child has, which it tells in three digits. */
static int child_mask(void)
{
	posix_spawn_file_actions_t fa;
	char digits[3] = { 0 };
	int p[2];
	size_t n = 0;
	pid_t pid;

	make_pipe(p);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	pid = start("child-umask", 0, 0, &fa, 0);
	close(p[1]);
	while (n < sizeof digits) {
		ssize_t r = read(p[0], digits + n, sizeof digits - n);

		if (r < 0 && errno == EINTR)
			continue;
		NEED(r > 0, "the child's mask was told in %d digits", (int)n);
		n += (size_t)r;
	}
	close(p[0]);
	posix_spawn_file_actions_destroy(&fa);
	CHECK(exited(finish(pid), 0), "the child ends");
	return (digits[0] - '0') * 64 + (digits[1] - '0') * 8 + (digits[2] - '0');
}

/* The first program of the image starts with the mask Linux's first process
 * has, 022, and what it starts has its parent's: one that is changed among
 * them is the child's. */
void startup_umask(void)
{
	mode_t first = umask(0);

	CHECK(first == 022, "the first program's mask is 0%o, not 022", (unsigned)first);
	umask(022);
	{
		struct stat st;
		int fd = open("/tmp/umask-made", O_CREAT | O_WRONLY, 0666);

		CHECK(fd >= 0 && fstat(fd, &st) == 0 && (st.st_mode & 0777) == 0644,
		      "a file made with 0666 under 022 is 0644, not 0%o", (unsigned)(st.st_mode & 0777));
		close(fd);
		unlink("/tmp/umask-made");
	}
	umask(0);
	CHECK(child_mask() == 0, "a child of a mask of 0 has 0");
	umask(077);
	CHECK(child_mask() == 077, "a child has its parent's mask, 077, not 022");
	umask(002);
	CHECK(child_mask() == 002, "and the next its parent's 002");
	umask((mode_t)first);
}
