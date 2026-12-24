/* `killpg`. musl's is `kill` of the group's negative, and -1 is no group to
 * `kill` but every process, so it cannot name group 1, the console's. This asks
 * the backend for the group by its number. Group 0, which POSIX leaves
 * undefined, is the caller's own, as it is in musl's.
 */

#include <signal.h>
#include <errno.h>
#include "syscall.h"

long __sos_killpg(long pgid, long sig);

int killpg(pid_t pgid, int sig)
{
	if (pgid < 0) {
		errno = EINVAL;
		return -1;
	}
	if (!pgid) return kill(0, sig);
	return __syscall_ret(__sos_killpg(pgid, sig));
}
