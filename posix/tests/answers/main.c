/* The fixed answers of the backend, through musl: who the process is, what the
 * system is, its limits, the clocks, and each refusal the design gives for
 * what M6 does not have.
 *
 * It prints each answer, and holds it: a check that fails prints the number
 * of the check and exits with it, and a program that held every answer exits
 * 55. The test spawner's record gives pid 1, parent 0 and a clock offset of
 * 1.7e18 nanoseconds, which this file states again below.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/resource.h>
#include <sys/sendfile.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysinfo.h>
#include <sys/time.h>
#include <sys/utsname.h>
#include <sys/xattr.h>
#include <syscall.h>
#include <time.h>
#include <unistd.h>

#define CHECK(n, cond)                                       \
	do {                                                 \
		if (!(cond)) {                               \
			printf("check %d failed\n", n);      \
			fflush(stdout);                      \
			return n;                            \
		}                                            \
	} while (0)

/* The spawner's record: the offset of the realtime clock from the monotonic
 * one, the fd table's room and the main stack's length. */
#define CLOCK_OFFSET_NS 1700000000000000000LL
#define FD_ROOM 128
#define STACK_LEN 262144
#define POOL_BYTES 0x100000

static const char *name(int e)
{
	switch (e) {
	case EPERM: return "EPERM";
	case ENOENT: return "ENOENT";
	case EINVAL: return "EINVAL";
	case ENOSYS: return "ENOSYS";
	case ENOTSUP: return "ENOTSUP";
	case EAFNOSUPPORT: return "EAFNOSUPPORT";
	case EAGAIN: return "EAGAIN";
	}
	return "other";
}

static long long ns(const struct timespec *t)
{
	return (long long)t->tv_sec * 1000000000LL + t->tv_nsec;
}

int main(void)
{
	struct utsname un;
	struct rlimit rl;
	struct sysinfo si;
	cpu_set_t set;
	struct timespec m1, r, m2, ts;
	struct timeval tv;
	char buf[8];
	int rc;

	CHECK(1, uname(&un) == 0);
	printf("uname %s %s %s\n", un.sysname, un.machine, un.release);
	CHECK(2, !strcmp(un.sysname, "SOS") && !strcmp(un.machine, "aarch64"));
	CHECK(3, strlen(un.release) > 0 && strlen(un.version) > 0);

	printf("ids %d %d %d %d\n", (int)getuid(), (int)geteuid(), (int)getgid(),
	       (int)getegid());
	CHECK(4, getuid() == 0 && geteuid() == 0 && getgid() == 0 && getegid() == 0);
	printf("pid %d ppid %d\n", (int)getpid(), (int)getppid());
	CHECK(5, getpid() == 1 && getppid() == 0);

	CHECK(6, setreuid(0, 0) == 0 && setreuid(-1, -1) == 0);
	errno = 0;
	CHECK(7, setreuid(1, -1) == -1 && errno == EPERM);
	CHECK(8, setregid(0, -1) == 0);
	errno = 0;
	CHECK(9, setregid(-1, 1) == -1 && errno == EPERM);
	printf("setreuid ok %s\n", name(EPERM));

	CHECK(10, getrlimit(RLIMIT_NOFILE, &rl) == 0);
	printf("rlimit nofile %d %d\n", (int)rl.rlim_cur, (int)rl.rlim_max);
	CHECK(11, rl.rlim_cur == FD_ROOM && rl.rlim_max == FD_ROOM);
	CHECK(12, getrlimit(RLIMIT_STACK, &rl) == 0);
	printf("rlimit stack %d %d\n", (int)rl.rlim_cur, (int)rl.rlim_max);
	CHECK(13, rl.rlim_cur == STACK_LEN && rl.rlim_max == STACK_LEN);
	CHECK(14, prlimit(0, RLIMIT_NOFILE, 0, &rl) == 0 && rl.rlim_cur == FD_ROOM);
	CHECK(15, getrlimit(RLIMIT_CPU, &rl) == 0 && rl.rlim_cur == RLIM_INFINITY);
	/* The kernel's own entry for it, which musl's getrlimit does not use. */
	memset(&rl, 0, sizeof rl);
	CHECK(16, syscall(SYS_getrlimit, RLIMIT_NOFILE, &rl) == 0 && rl.rlim_cur == FD_ROOM);
	errno = 0;
	CHECK(17, setrlimit(RLIMIT_NOFILE, &rl) == -1 && errno == EPERM);
	printf("prlimit nofile %d, setrlimit %s\n", (int)rl.rlim_cur, name(EPERM));

	memset(&si, 0, sizeof si);
	CHECK(18, sysinfo(&si) == 0);
	printf("sysinfo procs=%d unit=%u pool=%s\n", (int)si.procs, si.mem_unit,
	       si.totalram > 0 && si.totalram <= POOL_BYTES ? "ok" : "bad");
	CHECK(19, si.procs == 1 && si.mem_unit == 1);
	CHECK(20, si.totalram > 0 && si.totalram <= POOL_BYTES);
	CHECK(21, si.freeram == si.totalram && si.uptime >= 0);

	CHECK(22, sched_getaffinity(0, sizeof set, &set) == 0);
	printf("affinity cpus=%d\n", CPU_COUNT(&set));
	CHECK(23, CPU_COUNT(&set) == 1 && CPU_ISSET(0, &set));

	/* The realtime reading lies between two monotonic ones plus the offset:
	 * an order that the host's speed cannot change. */
	CHECK(24, clock_gettime(CLOCK_MONOTONIC, &m1) == 0);
	CHECK(25, clock_gettime(CLOCK_REALTIME, &r) == 0);
	CHECK(26, clock_gettime(CLOCK_MONOTONIC, &m2) == 0);
	CHECK(27, ns(&m1) + CLOCK_OFFSET_NS <= ns(&r) && ns(&r) <= ns(&m2) + CLOCK_OFFSET_NS);
	CHECK(28, ns(&m1) <= ns(&m2) && r.tv_nsec >= 0 && r.tv_nsec < 1000000000L);
	printf("clock realtime between monotonic reads\n");

	CHECK(29, clock_gettime(CLOCK_MONOTONIC, &m1) == 0);
	CHECK(30, syscall(SYS_gettimeofday, &tv, 0) == 0);
	CHECK(31, clock_gettime(CLOCK_MONOTONIC, &m2) == 0);
	CHECK(32, tv.tv_usec >= 0 && tv.tv_usec < 1000000);
	{
		long long us = (long long)tv.tv_sec * 1000000LL + tv.tv_usec;
		CHECK(33, (ns(&m1) + CLOCK_OFFSET_NS) / 1000 <= us &&
		              us <= (ns(&m2) + CLOCK_OFFSET_NS) / 1000);
	}
	CHECK(34, gettimeofday(&tv, 0) == 0 && tv.tv_sec >= CLOCK_OFFSET_NS / 1000000000LL);
	printf("gettimeofday between monotonic reads\n");

	ts.tv_sec = 1;
	ts.tv_nsec = 0;
	errno = 0;
	CHECK(35, clock_settime(CLOCK_REALTIME, &ts) == -1 && errno == EPERM);
	printf("clock_settime %s\n", name(errno));

	errno = 0;
	CHECK(36, symlink("", "/b") == -1 && errno == ENOENT);
	printf("symlink %s\n", name(errno));
	errno = 0;
	CHECK(37, readlink("", buf, sizeof buf) == -1 && errno == ENOENT);
	printf("readlink %s\n", name(errno));
	errno = 0;
	CHECK(38, mknod("/x", S_IFREG | 0644, 0) == -1 && errno == EPERM);
	printf("mknod %s\n", name(errno));
	errno = 0;
	CHECK(39, fsetxattr(1, "user.a", "v", 1, 0) == -1 && errno == ENOTSUP);
	printf("fsetxattr %s\n", name(errno));
	errno = 0;
	CHECK(40, inotify_init1(0) == -1 && errno == ENOSYS);
	printf("inotify_init1 %s\n", name(errno));
	errno = 0;
	CHECK(41, inotify_add_watch(3, "/", IN_MODIFY) == -1 && errno == ENOSYS);
	errno = 0;
	CHECK(42, copy_file_range(0, 0, 1, 0, 1, 0) == -1 && errno == ENOSYS);
	printf("copy_file_range %s\n", name(errno));
	errno = 0;
	CHECK(43, sendfile(1, 0, 0, 1) == -1 && errno == ENOSYS);
	printf("sendfile %s\n", name(errno));
	{
		timer_t t;
		errno = 0;
		CHECK(44, timer_create(CLOCK_MONOTONIC, 0, &t) == -1 && errno == ENOSYS);
		printf("timer_create %s\n", name(errno));
	}
	errno = 0;
	CHECK(45, socket(AF_INET, SOCK_STREAM, 0) == -1 && errno == EAFNOSUPPORT);
	printf("socket %s\n", name(errno));
	errno = 0;
	CHECK(46, fork() == -1 && errno == ENOSYS);
	printf("fork %s\n", name(errno));
	errno = 0;
	CHECK(47, vfork() == -1 && errno == ENOSYS);
	printf("vfork %s\n", name(errno));

	{
		int word = 0;
		CHECK(48, syscall(SYS_futex, &word, 129, 1, 0, 0, 0) == 0);
		errno = 0;
		rc = syscall(SYS_futex, &word, 128, 0, 0, 0, 0);
		CHECK(49, rc == -1 && errno == EAGAIN);
		printf("futex wake=0 wait=%s\n", name(errno));
	}

	printf("done\n");
	fflush(stdout);
	return 55;
}
