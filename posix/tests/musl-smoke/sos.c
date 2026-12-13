/* The raw seam under the musl smoke program: the entry, the console and the
 * exit, and the one function musl's syscall layer needs.
 *
 * ABI (spec §5.7, `hal/arm64/user/ABI.md`): x0 = handle (in) and status
 * (out), x8 = op, x1..x3 = arguments, `svc #0`; x1 also carries the value of
 * an op that answers with one. The op numbers are the kernel-internal ones
 * `kernel/abi/src/ops.saw` states, copied as `tests/c-child/sos.h` copies
 * them: a wrong number is a process that builds, boots and dies.
 */

#include "sos.h"

typedef unsigned long word;

#define OP_SYSTEM_DEBUG_PRINT  0u
#define OP_SYSTEM_PROCESS_SELF 2u
#define OP_PROCESS_EXIT        2u
#define ALL_RIGHTS             0xFFFFFFFFu

static word syscall1(word handle, word op, word arg0)
{
	register word x0 __asm__("x0") = handle;
	register word x1 __asm__("x1") = arg0;
	register word x8 __asm__("x8") = op;
	__asm__ volatile("svc #0" : "+r"(x0), "+r"(x1) : "r"(x8) : "memory");
	return x0;
}

static word syscall3(word handle, word op, word arg0, word arg1, word arg2,
                     word *value)
{
	register word x0 __asm__("x0") = handle;
	register word x1 __asm__("x1") = arg0;
	register word x2 __asm__("x2") = arg1;
	register word x3 __asm__("x3") = arg2;
	register word x8 __asm__("x8") = op;
	__asm__ volatile("svc #0"
	                 : "+r"(x0), "+r"(x1)
	                 : "r"(x2), "r"(x3), "r"(x8)
	                 : "memory");
	*value = x1;
	return x0;
}

static word boot_handle;

void sos_puts(const char *s)
{
	for (; *s; s++)
		syscall1(boot_handle, OP_SYSTEM_DEBUG_PRINT, (unsigned char)*s);
}

/* musl's one entry into a kernel. The backend will answer it; until it does,
 * every Linux syscall is `-ENOSYS` (38), which musl's callers turn into
 * `errno`. */
long __sos_syscall(long n, long a, long b, long c, long d, long e, long f)
{
	return -38;
}

/* The entry: the kernel leaves the boot handle in the first argument
 * register and the stack pointer at the region's top, and zeroes `.bss`. The
 * exit code is `main`'s return value, carried into `Process.exit`. Falling
 * off the end is a fault, which the launcher reads as a death that is not an
 * exit. */
void _start(word handle)
{
	word process = 0;
	int code;

	boot_handle = handle;
	code = main();
	if (syscall3(handle, OP_SYSTEM_PROCESS_SELF, ALL_RIGHTS, 0, 0,
	             &process) == 0)
		syscall1(process, OP_PROCESS_EXIT, (word)code);
}
