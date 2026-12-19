/* `posix_spawnattr_setflags`: musl's, which admits the flags musl defines,
 * and `POSIX_SPAWN_NOSPAWN_NP`, which the backend's `posix_spawn` carries to
 * the process server.
 */

#include <spawn.h>
#include <errno.h>
#include "sos_spawn.h"

int posix_spawnattr_setflags(posix_spawnattr_t *attr, short flags)
{
	const unsigned all_flags =
		POSIX_SPAWN_RESETIDS |
		POSIX_SPAWN_SETPGROUP |
		POSIX_SPAWN_SETSIGDEF |
		POSIX_SPAWN_SETSIGMASK |
		POSIX_SPAWN_SETSCHEDPARAM |
		POSIX_SPAWN_SETSCHEDULER |
		POSIX_SPAWN_USEVFORK |
		POSIX_SPAWN_SETSID |
		POSIX_SPAWN_NOSPAWN_NP;
	if (flags & ~all_flags) return EINVAL;
	attr->__flags = flags;
	return 0;
}
