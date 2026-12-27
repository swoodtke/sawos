/* `ttyname_r`. musl's reads `/proc/self/fd/N` for the path, and no process
 * here has a `/proc`. A terminal's server answers its own name in its tree
 * (`TIOCGNAME`, 16 bytes: the name and zeros), and the image puts the terminals
 * under `/dev/term`, which is the place this puts in front of it. musl then
 * checks that the path names the descriptor's file; here that is the server's
 * to have answered.
 */

#include <unistd.h>
#include <errno.h>
#include <string.h>
#include <sys/ioctl.h>

#define TIOCGNAME 0x54A0
#define NAME_BYTES 16

static const char prefix[] = "/dev/term/";

int ttyname_r(int fd, char *name, size_t size)
{
	char term[NAME_BYTES];
	size_t n;

	if (!isatty(fd)) return errno;
	if (ioctl(fd, TIOCGNAME, term) < 0) return errno;
	term[NAME_BYTES - 1] = 0;
	n = strlen(term);
	if (sizeof prefix + n > size) return ERANGE;
	memcpy(name, prefix, sizeof prefix - 1);
	memcpy(name + sizeof prefix - 1, term, n + 1);
	return 0;
}
