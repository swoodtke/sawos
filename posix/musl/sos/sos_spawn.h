/* What the overlay's `posix_spawn` and the backend's `__sos_posix_spawn` share,
 * and what a program that spawns reads beside <spawn.h>.
 *
 * `posix_spawn` reads musl's file-action list and attribute block, whose
 * layouts are musl's internal ones, into the two plain structs below and hands
 * them to the backend. The layouts are the backend's `LinuxSpawnOp` and
 * `LinuxSpawnAttr` (`posix/rt/src/linux/layout.saw`), which the layout check
 * holds to these.
 */
#ifndef SOS_SPAWN_H
#define SOS_SPAWN_H

#include <spawn.h>

/* A `posix_spawnattr_setflags` flag, past musl's own eight: the child starts
 * without the right to spawn or exec, and so do its own children. */
#define POSIX_SPAWN_NOSPAWN_NP 256

/* The file actions' numbers, musl's `FDOP_*`. */
#define SOS_SPAWN_CLOSE 1
#define SOS_SPAWN_DUP2 2
#define SOS_SPAWN_OPEN 3
#define SOS_SPAWN_CHDIR 4
#define SOS_SPAWN_FCHDIR 5

/* One file action: `op` and the fields it uses. */
struct sos_spawn_op {
	unsigned op;
	int fd;
	int srcfd;
	int oflag;
	unsigned mode;
	unsigned pad;
	const char *path;
};

/* The attributes and the counts of one call: `flags` are musl's
 * `POSIX_SPAWN_*` and `POSIX_SPAWN_NOSPAWN_NP`, `sigdefault` and `sigmask`
 * the first 64 signals of the two sets, `search` whether the name is searched
 * along `PATH`, and `nops` how many file actions there are. */
struct sos_spawn_attr {
	unsigned flags;
	int pgrp;
	unsigned long long sigdefault;
	unsigned long long sigmask;
	unsigned search;
	int nops;
};

/* The backend's spawn: the pid, or -errno. */
long __sos_posix_spawn(const char *path, const char *pathenv,
	const struct sos_spawn_op *ops, const struct sos_spawn_attr *attr,
	char *const argv[], char *const envp[]);

#endif
