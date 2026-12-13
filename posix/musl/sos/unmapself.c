/* `__unmapself`, a detached thread's last act: unmap its own stack and exit.
 * Only a thread's exit reaches it, and there are no threads, so it stops the
 * process at the first instruction that runs it.
 */

#include <stddef.h>
#include "pthread_impl.h"

void __unmapself(void *base, size_t size)
{
	__builtin_trap();
}
