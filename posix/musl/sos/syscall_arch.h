/* musl's syscall layer on SOS.
 *
 * musl reaches a kernel through `__syscall0` to `__syscall6`, which on Linux
 * are an `svc`. Here each is a call of `__sos_syscall`, the one function the
 * backend answers every Linux syscall number through, with the number and six
 * argument words. It answers the value, or a negated errno, as the Linux
 * kernel does, so the code above (`__syscall_ret`, every wrapper) is musl's,
 * unchanged.
 *
 * Nothing here is vDSO: with no `VDSO_USEFUL`, musl's `clock_gettime` and
 * `gettimeofday` make the system call. This file is found before
 * `arch/aarch64/syscall_arch.h` because the overlay's directory is first on
 * the include path.
 */

long __sos_syscall(long n, long a, long b, long c, long d, long e, long f);

#define __SYSCALL_LL_E(x) (x)
#define __SYSCALL_LL_O(x) (x)

static inline long __syscall0(long n)
{
	return __sos_syscall(n, 0, 0, 0, 0, 0, 0);
}

static inline long __syscall1(long n, long a)
{
	return __sos_syscall(n, a, 0, 0, 0, 0, 0);
}

static inline long __syscall2(long n, long a, long b)
{
	return __sos_syscall(n, a, b, 0, 0, 0, 0);
}

static inline long __syscall3(long n, long a, long b, long c)
{
	return __sos_syscall(n, a, b, c, 0, 0, 0);
}

static inline long __syscall4(long n, long a, long b, long c, long d)
{
	return __sos_syscall(n, a, b, c, d, 0, 0);
}

static inline long __syscall5(long n, long a, long b, long c, long d, long e)
{
	return __sos_syscall(n, a, b, c, d, e, 0);
}

static inline long __syscall6(long n, long a, long b, long c, long d, long e,
                              long f)
{
	return __sos_syscall(n, a, b, c, d, e, f);
}

#define IPC_64 0
