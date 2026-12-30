/* A program whose parent gave it a file as descriptor 3 and the writing end of
 * a pipe as 4: it says what the file holds, and writes to the pipe.
 *
 * With the argument `env` it is the parent instead: it starts the Saw program
 * of `tests/std-inherit` with an environment of an entry that has no `=` and
 * one with an empty name beside an ordinary one, and waits for it. */

#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static int starts_with_odd_entries(void)
{
	char *argv[] = {"std-inherit", "envs", 0};
	char *envp[] = {"INHERIT_BARE", "=empty name", "INHERIT_X=1", 0};
	pid_t pid;
	int status;

	if (posix_spawn(&pid, "/bin/std-inherit", 0, 0, argv, envp) != 0)
		return 1;
	if (waitpid(pid, &status, 0) != pid || !WIFEXITED(status))
		return 2;
	return WEXITSTATUS(status);
}

int main(int argc, char **argv)
{
	if (argc > 1 && strcmp(argv[1], "env") == 0)
		return starts_with_odd_entries();

	char buf[64];
	ssize_t n = read(3, buf, sizeof buf - 1);
	if (n < 0)
		return 1;
	buf[n] = 0;
	printf("c child: file holds '%s'\n", buf);
	fflush(stdout);

	static const char text[] = "from the C child";
	if (write(4, text, sizeof text - 1) != (ssize_t)(sizeof text - 1))
		return 2;
	return 0;
}
