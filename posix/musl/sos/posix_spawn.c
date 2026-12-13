/* `posix_spawn`. musl's spawns through `__clone` with `CLONE_VM` and runs the
 * file actions in the child, which a process here cannot do. This stands in
 * until the backend's spawn does the work, and tells the caller the call is
 * not there. (`posix_spawnp` is musl's, and calls this.)
 */

#include <spawn.h>
#include <errno.h>

int posix_spawn(pid_t *restrict res, const char *restrict path,
	const posix_spawn_file_actions_t *fa,
	const posix_spawnattr_t *restrict attr,
	char *const argv[restrict], char *const envp[restrict])
{
	return ENOSYS;
}
