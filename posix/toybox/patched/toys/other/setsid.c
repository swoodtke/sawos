/* setsid.c - Run program in a new session ID.
 *
 * Copyright 2006 Rob Landley <rob@landley.net>

USE_SETSID(NEWTOY(setsid, "^<1wc@d[!dc]", TOYFLAG_USR|TOYFLAG_BIN))

config SETSID
  bool "setsid"
  default y
  help
    usage: setsid [-cdw] command [args...]

    Run process in a new session.

    -d	Detach from tty
    -c	Control tty (repeat to steal)
    -w	Wait for child (and exit with its status)
*/

#define FOR_setsid
#include "toys.h"

GLOBALS(
  long c;
)

void setsid_main(void)
{
  int i;

  // setsid() fails if we're already a group leader, ala "exec setsid" from
  // sh. There is no vfork to continue in: the command is spawned into a
  // session of its own, and this process ends, or with -w ends with its
  // status.
  if (setsid()<0) {
    posix_spawnattr_t attr;
    pid_t pid;

    posix_spawnattr_init(&attr);
    posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSID);
    pid = xspawn(toys.optargs, 0, &attr, 0);
    posix_spawnattr_destroy(&attr);

    // What the command would have done itself, in the session it leads.
    if (pid>0 && FLAG(c)) {
      ioctl(0, TIOCSCTTY, TT.c>1);
      tcsetpgrp(0, pid);
    } else if (pid>0 && FLAG(d) && (i = open("/dev/tty", O_RDONLY)) != -1) {
      ioctl(i, TIOCNOTTY);
      close(i);
    }
    i = pid<0 ? -pid : 0;
    if (FLAG(w) && pid>0) i = xwaitpid(pid);
    _exit(i);
  }

  if (FLAG(c)) {
    ioctl(0, TIOCSCTTY, TT.c>1);
    tcsetpgrp(0, getpid());
  } if (FLAG(d) && (i = open("/dev/tty", O_RDONLY)) != -1) {
    ioctl(i, TIOCNOTTY);
    close(i);
  }
  xexec(toys.optargs);
}
