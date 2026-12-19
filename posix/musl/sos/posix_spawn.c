/* `posix_spawn`. musl's spawns through `__clone` with `CLONE_VM` and runs the
 * file actions in the child, which a process here cannot do. This reads the
 * file-action list and the attribute block, in the order the actions were
 * added, into the plain arrays of sos_spawn.h and hands them to the backend,
 * which makes one request of them. (`posix_spawnp` is musl's, and calls this
 * with `__execvpe` in the attributes, which says the name is searched along
 * `PATH`.)
 */

#include <spawn.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "sos_spawn.h"
#include "../upstream/src/process/fdop.h"

int posix_spawn(pid_t *restrict res, const char *restrict path,
	const posix_spawn_file_actions_t *fa,
	const posix_spawnattr_t *restrict attr,
	char *const argv[restrict], char *const envp[restrict])
{
	struct sos_spawn_attr a;
	struct fdop *op;
	const char *pathenv = getenv("PATH");
	int n = 0;
	long r;

	memset(&a, 0, sizeof a);
	if (attr) {
		a.flags = attr->__flags;
		a.pgrp = attr->__pgrp;
		memcpy(&a.sigdefault, &attr->__def, sizeof a.sigdefault);
		memcpy(&a.sigmask, &attr->__mask, sizeof a.sigmask);
		a.search = attr->__fn == (void *)__execvpe;
	}
	if (!pathenv) pathenv = "/usr/local/bin:/bin:/usr/bin";

	if (fa && fa->__actions)
		for (op = fa->__actions; op; op = op->next) n++;
	struct sos_spawn_op ops[n ? n : 1];
	if (n) {
		/* The list is newest first: the first action added is the tail. */
		for (op = fa->__actions; op->next; op = op->next);
		for (int i = 0; op; op = op->prev, i++) {
			memset(&ops[i], 0, sizeof ops[i]);
			ops[i].op = op->cmd;
			ops[i].fd = op->fd;
			ops[i].srcfd = op->srcfd;
			ops[i].oflag = op->oflag;
			ops[i].mode = op->mode;
			ops[i].path = op->cmd == FDOP_OPEN || op->cmd == FDOP_CHDIR ? op->path : 0;
		}
	}
	a.nops = n;

	r = __sos_posix_spawn(path, pathenv, ops, &a, argv, envp);
	if (r < 0) return -r;
	if (res) *res = r;
	return 0;
}
