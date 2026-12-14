/* The start-up test program: one program, five checks, chosen by argv[1].
 *
 * It is written against the POSIX API alone and launched by the test spawner,
 * which judges it by its exit status. Each check that fails exits with its own
 * code, 1 to 40, and the program exits 55 only when every check of the one it
 * was asked for held.
 *
 *   start      argc and each argv string, `environ`, the auxiliary vector
 *              (`AT_PAGESZ`, 16 bytes at `AT_RANDOM`, `AT_UID` to `AT_EGID`
 *              and `AT_SECURE`), a `_Thread_local` in `.tdata` and one in
 *              `.tbss`, the order constructors run in, an `atexit` handler
 *              run at `exit`, and a native export of this program's package
 *              that answers through `cabi.c_ret`
 *   exit258    `_exit(258)`: the spawner reads it as exited 2
 *   word       a Saw lock taken from a constructor and from `main` records
 *              one owner word, and not zero
 *   overflow   unbounded recursion, which ends at the page below the stack
 *   deep       a recursion through 240 KiB of stack, which returns
 *   guard      four pages mapped after the start-up, then a recursion that
 *              runs 8 KiB past the stack's end, which must fault on the page
 *              below it and not run into a mapping that took its place
 *   handles    the handles held once the boot set is released
 */

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <elf.h>
#include <sys/auxv.h>

extern char **environ;

/* The two native exports of this package (`src/main.saw`). */
extern int posix_probe_fail(void);
extern int posix_probe_ok(void);
extern long posix_lock_owner(void);
extern int posix_map_pages(int count);
extern int posix_handles_held(void);
extern int posix_errno_count(void);
extern int posix_errno_fail(int index);
extern int posix_errno_linux(int index);

#define PASS_CODE 55
#define PAGE_SIZE 4096

/* A check that did not hold ends the program with its own code. */
static void fail(int code)
{
	_exit(code);
}

#define CHECK(code, cond)                                                      \
	do {                                                                   \
		if (!(cond))                                                   \
			fail(code);                                            \
	} while (0)

/* Constructors, in the order they must run: priority 101, 102, 103, and last
 * the one with none. Each records its number. */
static int order[8];
static int norder;
static long ctor_owner;

__attribute__((constructor(103))) static void ctor103(void)
{
	order[norder++] = 103;
}

__attribute__((constructor(101))) static void ctor101(void)
{
	order[norder++] = 101;
	ctor_owner = posix_lock_owner();
}

__attribute__((constructor(102))) static void ctor102(void)
{
	order[norder++] = 102;
}

__attribute__((constructor)) static void ctor_plain(void)
{
	order[norder++] = 1000;
}

/* Thread-local variables: one with a value in the image (`.tdata`) and one
 * without (`.tbss`). */
static _Thread_local int tdata_var = 17;
static _Thread_local int tbss_var;

/* The `atexit` handler: the program's exit status is its own, so that a
 * handler that did not run leaves 99 behind. */
static void at_exit(void)
{
	_exit(PASS_CODE);
}

static int check_start(int argc, char **argv)
{
	unsigned char *random;
	int nonzero = 0, i;

	CHECK(1, argc == 3);
	CHECK(2, strcmp(argv[0], "prog") == 0);
	CHECK(3, strcmp(argv[1], "start") == 0);
	CHECK(4, strcmp(argv[2], "two words") == 0);
	CHECK(5, argv[3] == 0);

	CHECK(6, environ != 0);
	CHECK(7, environ[0] && strcmp(environ[0], "A=1") == 0);
	CHECK(8, environ[1] && strcmp(environ[1], "B=two") == 0);
	CHECK(9, environ[2] == 0);
	CHECK(10, getenv("B") && strcmp(getenv("B"), "two") == 0);

	CHECK(11, getauxval(AT_PAGESZ) == PAGE_SIZE);
	random = (unsigned char *)getauxval(AT_RANDOM);
	CHECK(12, random != 0);
	for (i = 0; i < 16; i++)
		nonzero |= random[i];
	CHECK(13, nonzero != 0);
	CHECK(14, getauxval(AT_UID) == 0 && getauxval(AT_EUID) == 0);
	CHECK(15, getauxval(AT_GID) == 0 && getauxval(AT_EGID) == 0);
	CHECK(16, getauxval(AT_SECURE) == 0);

	CHECK(17, tdata_var == 17);
	CHECK(18, tbss_var == 0);
	tdata_var = 18;
	tbss_var = 19;
	CHECK(19, tdata_var == 18 && tbss_var == 19);

	CHECK(20, norder == 4);
	CHECK(21, order[0] == 101 && order[1] == 102 && order[2] == 103 &&
	          order[3] == 1000);

	/* A native export that fails answers -1 and sets errno; one that
	 * succeeds leaves errno as it was. */
	errno = 0;
	CHECK(22, posix_probe_fail() == -1);
	CHECK(23, errno == ENOENT);
	errno = EINVAL;
	CHECK(24, posix_probe_ok() == 5);
	CHECK(25, errno == EINVAL);

	/* Every error of the core reaches C as the number Linux gives it, which
	 * is musl's: the C table and the Linux table are written apart. */
	CHECK(27, posix_errno_count() > 0);
	for (i = 0; i < posix_errno_count(); i++) {
		errno = 0;
		CHECK(28, posix_errno_fail(i) == -1);
		CHECK(29, errno == posix_errno_linux(i));
	}

	/* The handler runs when `main` returns: 55 comes from it. */
	CHECK(26, atexit(at_exit) == 0);
	return 99;
}

static int check_word(void)
{
	long main_owner = posix_lock_owner();

	CHECK(30, ctor_owner != 0);
	CHECK(31, main_owner != 0);
	CHECK(32, ctor_owner == main_owner);
	return PASS_CODE;
}

/* A frame of about a kilobyte, and a call that is not a tail call. Every byte
 * of the array is written through a volatile access, so the compiler keeps
 * all of it. */
static int recurse(int depth)
{
	volatile char frame[1024];
	int i;

	for (i = 0; i < 1024; i++)
		frame[i] = (char)depth;
	if (depth == 0)
		return frame[0];
	return recurse(depth - 1) + frame[1023] + 1;
}

/* What the process holds once its start-up is over: its System, Process, the
 * pool, its clock, the guard page's memory and mapping, and its thread's
 * handle. The two connections under tags nothing names are not among them. */
#define HANDLES_HELD 7

static int check_handles(void)
{
	CHECK(34, posix_handles_held() == HANDLES_HELD);
	return PASS_CODE;
}

int main(int argc, char **argv)
{
	if (argc < 2)
		fail(40);
	if (strcmp(argv[1], "start") == 0)
		return check_start(argc, argv);
	if (strcmp(argv[1], "exit258") == 0)
		_exit(258);
	if (strcmp(argv[1], "word") == 0)
		return check_word();
	if (strcmp(argv[1], "overflow") == 0)
		return recurse(1 << 30);
	if (strcmp(argv[1], "deep") == 0) {
		/* 240 KiB of frames: the stack holds them only if the arguments,
		 * which are on it too, did not take their share of its 256 KiB. */
		recurse(236);
		return 0;
	}
	if (strcmp(argv[1], "guard") == 0) {
		CHECK(33, posix_map_pages(4) == 4);
		recurse(260);
		return 0;
	}
	if (strcmp(argv[1], "handles") == 0)
		return check_handles();
	fail(41);
	return 0;
}
