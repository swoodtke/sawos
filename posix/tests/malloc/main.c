/* The backend's memory, through musl: `mallocng` over the chunk allocator
 * (`mmap`, `munmap` and a `brk` that never moves), a chunk given back to the
 * pool, `mremap` refused with `realloc` going on by copy, executable memory
 * refused, a thread-local array larger than musl's built-in room (mapped by
 * `static_init_tls` before anything else runs), and a 64 KiB `memset` over a
 * pattern, misaligned at both ends.
 *
 * It prints what it checked, and a check that fails prints its number and
 * ends the program with it; a program that held every check exits 55.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/sysinfo.h>
#include <syscall.h>
#include <unistd.h>

#define CHECK(n, cond)                                       \
	do {                                                 \
		if (!(cond)) {                               \
			printf("check %d failed\n", n);      \
			fflush(stdout);                      \
			return n;                            \
		}                                            \
	} while (0)

/* Larger than musl's `builtin_tls`, so the start-up maps it. */
#define TLS_LEN 12000
static _Thread_local unsigned char tls_array[TLS_LEN];
static _Thread_local int tls_data = 7;

static unsigned long freeram(void)
{
	struct sysinfo si;

	if (sysinfo(&si) != 0)
		return 0;
	return si.freeram;
}

static void fill(unsigned char *p, size_t n, unsigned seed)
{
	size_t i;

	for (i = 0; i < n; i++)
		p[i] = (unsigned char)(seed + i * 7);
}

static int holds(const unsigned char *p, size_t n, unsigned seed)
{
	size_t i;

	for (i = 0; i < n; i++)
		if (p[i] != (unsigned char)(seed + i * 7))
			return 0;
	return 1;
}

int main(void)
{
	static unsigned char *blocks[200];
	unsigned long before, during, after;
	unsigned char *big, *bigger, *buf, *p;
	void *m;
	size_t i, n;
	int rc;

	/* The thread-local array was mapped at start-up: every byte writes and
	 * reads back, and starts at zero. */
	for (i = 0; i < TLS_LEN; i++)
		if (tls_array[i] != 0)
			break;
	CHECK(1, i == TLS_LEN && tls_data == 7);
	for (i = 0; i < TLS_LEN; i++)
		tls_array[i] = (unsigned char)(i * 31 + 5);
	for (i = 0; i < TLS_LEN; i++)
		if (tls_array[i] != (unsigned char)(i * 31 + 5))
			break;
	CHECK(2, i == TLS_LEN);
	printf("tls %d bytes\n", TLS_LEN);

	/* The break never moves. */
	CHECK(3, syscall(SYS_brk, 0) == syscall(SYS_brk, 1 << 20));
	printf("brk fixed\n");

	/* Many sizes, kept and freed in two orders, each holding its pattern. */
	for (i = 0; i < 200; i++) {
		n = 1 + (i * 37) % 3000;
		blocks[i] = malloc(n);
		CHECK(4, blocks[i] != NULL);
		fill(blocks[i], n, (unsigned)i);
	}
	for (i = 0; i < 200; i++) {
		n = 1 + (i * 37) % 3000;
		CHECK(5, holds(blocks[i], n, (unsigned)i));
	}
	for (i = 0; i < 200; i += 2)
		free(blocks[i]);
	for (i = 0; i < 200; i += 2) {
		n = 1 + (i * 53) % 2000;
		blocks[i] = malloc(n);
		CHECK(6, blocks[i] != NULL);
		fill(blocks[i], n, (unsigned)i + 1);
	}
	for (i = 1; i < 200; i += 2)
		CHECK(7, holds(blocks[i], 1 + (i * 37) % 3000, (unsigned)i));
	for (i = 0; i < 200; i++)
		free(blocks[i]);
	printf("malloc sizes ok\n");

	/* A chunk goes back to the pool at the free of its last block. */
	before = freeram();
	CHECK(8, before > 0);
	big = malloc(3 << 20);
	CHECK(9, big != NULL);
	fill(big, 3 << 20, 9);
	during = freeram();
	CHECK(10, during + (3 << 20) <= before);
	CHECK(11, holds(big, 3 << 20, 9));
	free(big);
	after = freeram();
	CHECK(12, after == before);
	printf("chunk returned to the pool\n");

	/* mremap is refused, and realloc goes on by copy. */
	errno = 0;
	CHECK(13, syscall(SYS_mremap, 0, 4096, 8192, 1, 0) == -1 && errno == ENOMEM);
	big = malloc(200000);
	CHECK(14, big != NULL);
	fill(big, 200000, 21);
	bigger = realloc(big, 600000);
	CHECK(15, bigger != NULL);
	CHECK(16, holds(bigger, 200000, 21));
	fill(bigger, 600000, 22);
	bigger = realloc(bigger, 90000);
	CHECK(17, bigger != NULL && holds(bigger, 90000, 22));
	free(bigger);
	printf("realloc by copy\n");

	/* Maps by hand: anonymous reads zero, executable is refused, a file is
	 * not mapped. */
	m = mmap(0, 8192, PROT_READ | PROT_WRITE, MAP_ANONYMOUS | MAP_PRIVATE, -1, 0);
	CHECK(18, m != MAP_FAILED);
	p = m;
	for (i = 0; i < 8192; i++)
		if (p[i] != 0)
			break;
	CHECK(19, i == 8192);
	memset(p, 0x77, 8192);
	CHECK(20, munmap(m, 8192) == 0);
	m = mmap(0, 8192, PROT_READ | PROT_WRITE, MAP_ANONYMOUS | MAP_PRIVATE, -1, 0);
	CHECK(21, m != MAP_FAILED);
	p = m;
	for (i = 0; i < 8192; i++)
		if (p[i] != 0)
			break;
	CHECK(22, i == 8192);
	CHECK(23, mprotect(m, 4096, PROT_READ) == 0);
	CHECK(24, mprotect(m, 4096, PROT_READ | PROT_WRITE) == 0);
	errno = 0;
	CHECK(25, mprotect(m, 4096, PROT_EXEC) == -1 && errno == EACCES);
	CHECK(26, munmap(m, 8192) == 0);
	errno = 0;
	m = mmap(0, 4096, PROT_READ | PROT_EXEC, MAP_ANONYMOUS | MAP_PRIVATE, -1, 0);
	CHECK(27, m == MAP_FAILED && errno == EACCES);
	errno = 0;
	m = mmap(0, 4096, PROT_READ, MAP_PRIVATE, 1, 0);
	CHECK(28, m == MAP_FAILED && errno == ENODEV);
	printf("mmap refusals\n");

	/* A 64 KiB memset over a pattern, misaligned at both ends, with the
	 * bytes around it untouched. */
	buf = malloc(65536 + 64);
	CHECK(29, buf != NULL);
	for (rc = 0; rc < 8; rc++) {
		memset(buf, 0xC3, 65536 + 64);
		p = buf + 8 + rc;
		n = 65536 - 5 - rc;
		memset(p, 0x5A, n);
		for (i = 0; i < 65536 + 64; i++) {
			unsigned char want =
			    (i >= 8 + (size_t)rc && i < 8 + (size_t)rc + n) ? 0x5A : 0xC3;

			if (buf[i] != want)
				break;
		}
		CHECK(30 + rc, i == 65536 + 64);
	}
	free(buf);
	printf("memset ok\n");

	printf("done\n");
	fflush(stdout);
	return 55;
}
