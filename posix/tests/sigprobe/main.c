/* Says whether SIGINT is ignored at start, then blocks reading fd 0; or, given
 * `spin`, says it is spinning and computes in memory for ever, making no system
 * call; or, given `wait`, says it waits and does so until a signal ends it. */

#define _GNU_SOURCE
#include <signal.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	struct sigaction old;

	sigaction(SIGINT, 0, &old);
	if (old.sa_handler == SIG_IGN)
		write(1, "sigprobe: ignored\n", 18);
	else if (old.sa_handler == SIG_DFL)
		write(1, "sigprobe: default\n", 18);
	else
		write(1, "sigprobe: caught\n", 17);
	/* The process's signal thread first runs while this thread waits for
	 * the write above, and has parked by the time it answers. So a `^C`
	 * typed at the line below readies the signal thread behind this one,
	 * which gives the processor up to nothing but the tick. */
	if (argc > 1 && strcmp(argv[1], "spin") == 0) {
		volatile unsigned long n = 0;

		write(1, "sigprobe: spinning\n", 19);
		for (;;)
			n++;
	}
	if (argc > 1 && strcmp(argv[1], "wait") == 0) {
		write(1, "sigprobe: waits\n", 16);
		for (;;)
			pause();
	}
	char c;
	read(0, &c, 1);
	write(1, "sigprobe: read returned\n", 24);
	return 0;
}
