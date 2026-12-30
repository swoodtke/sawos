/* Groups and sessions of running processes: `setsid`, `setpgid`, `getpgid`,
 * `getsid` and `getpgrp`, each seen from both sides, and each refusal's
 * errno. A child that changes its group or session says so, and what the
 * other side then sees is the test.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "seam.h"

/* The pid no process has. */
#define NOBODY 30000

/* A child, with `up` read by the parent from the child's fd 1 and `down` given
 * to its fd 0. The parent's ends are left open. */
static pid_t launch(const char *mode, int up[2], int down[2])
{
	posix_spawn_file_actions_t fa;
	pid_t pid;

	make_pipe(up);
	make_pipe(down);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, down[0], 0);
	posix_spawn_file_actions_adddup2(&fa, up[1], 1);
	pid = start(mode, 0, 0, &fa, 0);
	posix_spawn_file_actions_destroy(&fa);
	close(down[0]);
	close(up[1]);
	return pid;
}

/* Fails the test unless `call` ended as -1 with `want`. */
#define REFUSED(call, want)                                                    \
	do {                                                                   \
		int refused_ = (errno = 0, (call));                            \
		CHECK(refused_ == -1 && errno == (want), "%s: %d, errno %d (%s)", \
		      #call, refused_, errno, strerror(errno));                \
	} while (0)

/* A child that has not yet changed anything is in its parent's session and
 * group, and says each of them as its own and as its parent's. */
static void child_starts_where_its_parent_is(void)
{
	pid_t parent = getppid();

	CHECK(getsid(0) == getsid(parent), "%d, not %d", (int)getsid(0), (int)getsid(parent));
	CHECK(getpgrp() == getpgid(parent), "%d, not %d", (int)getpgrp(), (int)getpgid(parent));
}

/* Begins a session, then asks for a second, which a leader is refused. */
void child_session(void)
{
	pid_t me = getpid();

	child_starts_where_its_parent_is();
	give_byte(1, 'a');
	take_byte(0, 'g');
	CHECK(setsid() == me, "%s", strerror(errno));
	CHECK(getsid(0) == me, "%d", (int)getsid(0));
	CHECK(getsid(me) == me, "%d", (int)getsid(me));
	CHECK(getpgrp() == me, "%d", (int)getpgrp());
	CHECK(getpgid(0) == me, "%d", (int)getpgid(0));
	REFUSED(setsid(), EPERM);
	give_byte(1, 'b');
	take_byte(0, 'x');
}

/* Waits to be placed in a group by its parent: it is asked for its own group,
 * which has changed under it, and it is a leader by it. */
void child_placed(void)
{
	pid_t me = getpid();

	child_starts_where_its_parent_is();
	give_byte(1, 'a');
	take_byte(0, 'g');
	CHECK(getpgrp() == me, "%d", (int)getpgrp());
	CHECK(getpgid(0) == me, "%d", (int)getpgid(0));
	CHECK(getsid(0) == getsid(getppid()), "the session is its parent's");
	REFUSED(setsid(), EPERM);
	give_byte(1, 'b');
	take_byte(0, 'x');
}

/* Leads a group of its own, leaves it for its parent's while another process
 * is in it, and asks for a session twice: refused while the group of its
 * number has a member, given once it has none. */
void child_leaver(void)
{
	pid_t me = getpid(), home = getpgid(getppid());

	CHECK(setpgid(0, 0) == 0, "%s", strerror(errno));
	give_byte(1, 'a');
	take_byte(0, 'g');
	CHECK(setpgid(0, home) == 0, "%s", strerror(errno));
	CHECK(getpgrp() == home, "%d, not %d", (int)getpgrp(), (int)home);
	REFUSED(setsid(), EPERM);
	CHECK(getsid(0) == getsid(getppid()), "and the session is its parent's");
	give_byte(1, 'b');
	take_byte(0, 'h');
	CHECK(setsid() == me, "%s", strerror(errno));
	give_byte(1, 'c');
	take_byte(0, 'x');
}

/* Begins a session and runs a program, which is the session's leader still. */
void child_session_exec(void)
{
	char *argv[] = { (char *)self, "child-session-seen", 0 };

	NEED(setsid() == getpid(), "%s", strerror(errno));
	execv(self, argv);
	NEED(0, "exec: %s", strerror(errno));
}

void child_session_seen(void)
{
	pid_t me = getpid();

	CHECK(getsid(0) == me, "the session: %d, not %d", (int)getsid(0), (int)me);
	CHECK(getpgrp() == me, "the group: %d, not %d", (int)getpgrp(), (int)me);
	CHECK(getppid() > 0 && getsid(getppid()) != me, "and it is not its parent's");
}

/* Runs another program, which says it runs. */
void child_exec(void)
{
	char *argv[] = { (char *)self, "child-waits", 0 };

	execv(self, argv);
	NEED(0, "exec: %s", strerror(errno));
}

/* What a process is told of itself, and the refusals that need no other
 * process. */
void session_ids(void)
{
	pid_t me = getpid();

	CHECK(getsid(0) > 0, "%d", (int)getsid(0));
	CHECK(getsid(0) == getsid(me), "%d, not %d", (int)getsid(0), (int)getsid(me));
	CHECK(getpgrp() > 0, "%d", (int)getpgrp());
	CHECK(getpgrp() == getpgid(0), "%d, not %d", (int)getpgrp(), (int)getpgid(0));
	CHECK(getpgrp() == getpgid(me), "%d, not %d", (int)getpgrp(), (int)getpgid(me));
	CHECK(getpgid(getppid()) > 0, "its parent's group: %s", strerror(errno));
	CHECK(getsid(getppid()) == getsid(0), "its parent's session: %s", strerror(errno));
	REFUSED(getpgid(NOBODY), ESRCH);
	REFUSED(getsid(NOBODY), ESRCH);
	REFUSED(setpgid(NOBODY, 0), ESRCH);
	/* The parent is neither the caller nor a child of it. */
	REFUSED(setpgid(getppid(), 0), ESRCH);
	REFUSED(setpgid(0, -1), EINVAL);
	/* A group that is nobody's in this session. */
	REFUSED(setpgid(0, NOBODY), EPERM);
}

/* A child begins a session: it and its parent see it from both sides, the
 * parent's own are as they were, and the parent cannot put the leader of the
 * session anywhere. */
void session_leave(void)
{
	pid_t sid = getsid(0), group = getpgrp(), child;
	int up[2], down[2];

	child = launch("child-session", up, down);
	take_byte(up[0], 'a');
	CHECK(getsid(child) == sid, "before: %d, not %d", (int)getsid(child), (int)sid);
	CHECK(getpgid(child) == group, "before: %d, not %d", (int)getpgid(child), (int)group);
	give_byte(down[1], 'g');
	take_byte(up[0], 'b');
	CHECK(getsid(child) == child, "after: %d, not %d", (int)getsid(child), (int)child);
	CHECK(getpgid(child) == child, "after: %d, not %d", (int)getpgid(child), (int)child);
	CHECK(getsid(0) == sid && getpgrp() == group, "the parent's own are as they were");
	REFUSED(setpgid(child, 0), EPERM);
	REFUSED(setpgid(child, group), EPERM);
	/* The group it leads is a group of another session: a signal to it
	 * finds it, and a signal to this one's does not end it. */
	CHECK(kill(-child, 0) == 0, "%s", strerror(errno));
	give_byte(down[1], 'x');
	CHECK(exited(finish(child), 0), "the child's own checks");
	close(up[0]);
	close(down[1]);
}

/* A parent gives a child a group of its own, and the child sees it in what it
 * is asked, though it did nothing. */
void session_place(void)
{
	pid_t sid = getsid(0), child;
	int up[2], down[2];

	child = launch("child-placed", up, down);
	take_byte(up[0], 'a');
	CHECK(setpgid(child, 0) == 0, "%s", strerror(errno));
	CHECK(getpgid(child) == child, "%d, not %d", (int)getpgid(child), (int)child);
	CHECK(setpgid(child, child) == 0, "a group of its number, again: %s", strerror(errno));
	REFUSED(setpgid(child, NOBODY), EPERM);
	REFUSED(setpgid(child, -1), EINVAL);
	give_byte(down[1], 'g');
	take_byte(up[0], 'b');
	CHECK(getsid(child) == sid, "its session is this one's");
	CHECK(kill(-child, 0) == 0, "%s", strerror(errno));
	give_byte(down[1], 'x');
	CHECK(exited(finish(child), 0), "the child's own checks");
	close(up[0]);
	close(down[1]);
}

/* A child that has run an exec is no longer its parent's to place. */
void session_exec(void)
{
	pid_t group = getpgrp(), child;
	int up[2], down[2];

	child = launch("child-exec", up, down);
	take_byte(up[0], 'r');
	REFUSED(setpgid(child, 0), EACCES);
	CHECK(getpgid(child) == group, "and nothing moved: %d, not %d", (int)getpgid(child), (int)group);
	CHECK(kill(child, SIGTERM) == 0, "%s", strerror(errno));
	CHECK(killed(finish(child), SIGTERM), "the program it ran");
	close(up[0]);
	close(down[1]);
}

/* A process whose number is a group that another is in is not given a
 * session: it would be in two. */
void session_group_held(void)
{
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t attr;
	pid_t leaver, member;
	int up[2], down[2], says[2];

	leaver = launch("child-leaver", up, down);
	take_byte(up[0], 'a');
	make_pipe(says);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, says[1], 1);
	posix_spawnattr_init(&attr);
	posix_spawnattr_setpgroup(&attr, leaver);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP);
	member = start("child-waits", 0, 0, &fa, &attr);
	posix_spawnattr_destroy(&attr);
	posix_spawn_file_actions_destroy(&fa);
	close(says[1]);
	take_byte(says[0], 'r');
	CHECK(getpgid(member) == leaver, "%d, not %d", (int)getpgid(member), (int)leaver);
	give_byte(down[1], 'g');
	take_byte(up[0], 'b');
	CHECK(kill(member, SIGTERM) == 0, "%s", strerror(errno));
	CHECK(killed(finish(member), SIGTERM), "the member");
	give_byte(down[1], 'h');
	take_byte(up[0], 'c');
	CHECK(getsid(leaver) == leaver, "%d, not %d", (int)getsid(leaver), (int)leaver);
	give_byte(down[1], 'x');
	CHECK(exited(finish(leaver), 0), "the leaver's own checks");
	close(says[0]);
	close(up[0]);
	close(down[1]);
}

/* The program a session's leader runs is the session's leader. */
void session_program(void)
{
	CHECK(exited(run("child-session-exec", 0, 0), 0), "the program's own checks");
}

/* The parent of `session_parent`'s grandchild: it starts the grandchild, waits
 * until that has said, on a pipe that is its descriptor 3, that this process is
 * its parent, and ends. The grandchild inherits the test's own two pipes. */
void child_orphan_parent(void)
{
	posix_spawn_file_actions_t fa;
	char me[16];
	int q[2];

	snprintf(me, sizeof me, "%d", (int)getpid());
	make_pipe(q);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_adddup2(&fa, q[1], 3);
	start("child-orphan", me, 0, &fa, 0);
	posix_spawn_file_actions_destroy(&fa);
	close(q[1]);
	take_byte(q[0], 'p');
}

/* Says its parent is the process `argv[2]` names, waits to be told that parent
 * has ended and been waited for, and then says it is told the number of pid 1,
 * where the record it was started with still names the parent that is gone. */
void child_orphan(int argc, char **argv)
{
	pid_t parent = argc > 2 ? atoi(argv[2]) : 0;
	pid_t now;

	NEED(parent > 0 && getppid() == parent, "its parent is %d, not %d", (int)getppid(), (int)parent);
	give_byte(3, 'p');
	take_byte(0, 'g');
	now = getppid();
	give_byte(1, now == 1 ? 'b' : 'x');
}

/* A process whose parent has ended is pid 1's, as `getppid` says: the
 * grandchild is told so only once `procd` has answered the wait for its
 * parent, which is after the table moved it, so no pause orders anything. */
void session_parent(void)
{
	int up[2], down[2];
	pid_t parent;

	parent = launch("child-orphan-parent", up, down);
	CHECK(exited(finish(parent), 0), "the parent's own checks");
	give_byte(down[1], 'g');
	take_byte(up[0], 'b');
	close(up[0]);
	close(down[1]);
}
