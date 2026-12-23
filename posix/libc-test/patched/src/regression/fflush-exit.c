// gcc 4.9.0 introduced an invalid optimization for local weak alias symbols
// which drops stdout fflush from exit in musl
// https://gcc.gnu.org/bugzilla/show_bug.cgi?id=61144
#include <errno.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/wait.h>
#include "test.h"

#define ASSERT(c) do { \
	errno = 0; \
	if (!(c)) \
		t_error("%s failed (errno: %s)\n", #c, strerror(errno)); \
} while(0)

extern char **environ;

int main(int argc, char **argv)
{
	posix_spawn_file_actions_t fa;
	char tmp[] = "/tmp/testsuite-XXXXXX";
	int fd, pid, status;
	char c;

	if (argc > 1) {
		/* the child: fd 1 is the parent's file */
		ASSERT(fwrite("x", 1, 1, stdout) == 1);
		exit(t_status);
	}
	ASSERT((fd = mkstemp(tmp)) > 2);
	ASSERT(posix_spawn_file_actions_init(&fa) == 0);
	ASSERT(posix_spawn_file_actions_adddup2(&fa, fd, 1) == 0);
	ASSERT(posix_spawn(&pid, argv[0], &fa, 0,
		(char *[]){argv[0], "child", 0}, environ) == 0);
	ASSERT(waitpid(pid, &status, 0) == pid);
	ASSERT(WIFEXITED(status) && WEXITSTATUS(status) == 0);
	ASSERT(pread(fd, &c, 1, 0) == 1);
	ASSERT(c == 'x');
	ASSERT(unlink(tmp) == 0);
	return t_status;
}
