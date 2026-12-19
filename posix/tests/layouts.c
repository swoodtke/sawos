/* The layout check: every Linux struct the decoder writes, held to musl's own
 * definition of it for aarch64.
 *
 * `layouts.h` is written by the hosted test of `posix/rt` from the tables of
 * `sosposix.linux.layout`. For each struct it has `NAME_SIZE` and
 * `NAME_FIELDS(X, S)`, which applies `X(S, member, offset, width, whole)` to
 * every field of the table, so each field is held by the one macro below and
 * none can be left out. Compiling this file is the check: it has no code, and
 * a layout that is not musl's stops the compile at the assertion that names
 * the struct and the member.
 */

#define _GNU_SOURCE
#include <stddef.h>
#include <dirent.h>
#include <elf.h>
#include <signal.h>
#include <sys/ioctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/sysinfo.h>
#include <sys/time.h>
#include <sys/uio.h>
#include <sys/utsname.h>
#include <termios.h>
#include <time.h>
#include <ucontext.h>

/* The overlay's two structs `posix_spawn` hands the backend. */
#include "sos_spawn.h"

/* The kernel's `sigaction` is musl's `k_sigaction`, an internal header. */
#define hidden __attribute__((__visibility__("hidden")))
#include "src/internal/ksigaction.h"

#include "layouts.h"

#define MEMBER(S, m) (((S *)0)->m)

/* A member lies at its offset. It is as wide as the table says, or, when the
 * table's field is only a prefix of a larger C member (`whole` is 0), at least
 * as wide. */
#define FIELD(S, m, off, w, whole)                                          \
	_Static_assert(offsetof(S, m) == (off), #S "." #m ": offset");      \
	_Static_assert(sizeof(MEMBER(S, m)) >= (w), #S "." #m ": width");   \
	_Static_assert(!(whole) || sizeof(MEMBER(S, m)) == (w),             \
	               #S "." #m ": whole width");

LINUX_STAT_FIELDS(FIELD, struct stat)
LINUX_DIRENT64_FIELDS(FIELD, struct dirent)
LINUX_TERMIOS_FIELDS(FIELD, struct termios)
LINUX_WINSIZE_FIELDS(FIELD, struct winsize)
LINUX_SIGACTION_FIELDS(FIELD, struct k_sigaction)
LINUX_SIGINFO_FIELDS(FIELD, siginfo_t)
LINUX_UCONTEXT_FIELDS(FIELD, ucontext_t)
LINUX_UTSNAME_FIELDS(FIELD, struct utsname)
LINUX_SYSINFO_FIELDS(FIELD, struct sysinfo)
LINUX_RLIMIT_FIELDS(FIELD, struct rlimit)
LINUX_TIMESPEC_FIELDS(FIELD, struct timespec)
LINUX_TIMEVAL_FIELDS(FIELD, struct timeval)
LINUX_ITIMERVAL_FIELDS(FIELD, struct itimerval)
LINUX_STATFS_FIELDS(FIELD, struct statfs)
LINUX_IOVEC_FIELDS(FIELD, struct iovec)
LINUX_AUXV_FIELDS(FIELD, Elf64_auxv_t)
LINUX_SPAWN_OP_FIELDS(FIELD, struct sos_spawn_op)
LINUX_SPAWN_ATTR_FIELDS(FIELD, struct sos_spawn_attr)

#define SIZE(S, name) \
	_Static_assert(sizeof(S) == name##_SIZE, #S ": size")

SIZE(struct stat, LINUX_STAT);
SIZE(struct winsize, LINUX_WINSIZE);
SIZE(struct k_sigaction, LINUX_SIGACTION);
SIZE(siginfo_t, LINUX_SIGINFO);
SIZE(ucontext_t, LINUX_UCONTEXT);
SIZE(struct utsname, LINUX_UTSNAME);
SIZE(struct rlimit, LINUX_RLIMIT);
SIZE(struct timespec, LINUX_TIMESPEC);
SIZE(struct timeval, LINUX_TIMEVAL);
SIZE(struct itimerval, LINUX_ITIMERVAL);
SIZE(struct statfs, LINUX_STATFS);
SIZE(struct iovec, LINUX_IOVEC);
SIZE(Elf64_auxv_t, LINUX_AUXV);
SIZE(struct sos_spawn_op, LINUX_SPAWN_OP);
SIZE(struct sos_spawn_attr, LINUX_SPAWN_ATTR);

/* A directory entry is its header and a name: the header ends where the name
 * begins. */
_Static_assert(offsetof(struct dirent, d_name) == LINUX_DIRENT64_SIZE,
               "struct dirent: the header's size");

/* The kernel's termios ends with 19 control characters; musl's has 32 and two
 * speeds after them. */
_Static_assert(offsetof(struct termios, c_cc) + 19 == LINUX_TERMIOS_SIZE,
               "struct termios: the kernel's size");

/* The kernel's sysinfo ends with `mem_unit`, padded to 8 bytes; musl's has
 * 256 bytes of padding after it. */
_Static_assert(((offsetof(struct sysinfo, mem_unit) + 4 + 7) & ~(size_t)7) ==
                   LINUX_SYSINFO_SIZE,
               "struct sysinfo: the kernel's size");
_Static_assert(sizeof(struct sysinfo) >= LINUX_SYSINFO_SIZE,
               "struct sysinfo: room for the kernel's");
