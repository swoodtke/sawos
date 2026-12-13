/* `__clone`, which musl's aarch64 port writes in assembly around the `clone`
 * system call. A process here has no threads and no `CLONE_VM` children, so
 * every caller (`pthread_create`, `clone`, `faccessat`'s checker) is told the
 * call is not there, as musl's own generic `src/thread/clone.c` does for an
 * architecture with no port.
 */

#include <errno.h>
#include "pthread_impl.h"

int __clone(int (*func)(void *), void *stack, int flags, void *arg, ...)
{
	return -ENOSYS;
}
