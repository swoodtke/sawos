/* `__map_file`, which musl reads a time zone, a locale and a message
 * catalogue through. musl maps the file `MAP_SHARED`, and a process here has
 * no shared map of a file: the backend answers ENODEV, and musl takes that for
 * a file that is not there and goes on without a word, a zone's time as UTC.
 *
 * Every caller only reads the map, so a private one serves as well: a private
 * map is a copy, and differs only in not showing what is written to the file
 * later, which no caller waits for. All else is as in musl's
 * `src/time/__map_file.c`.
 */

#include <sys/mman.h>
#include <fcntl.h>
#include <sys/stat.h>
#include "syscall.h"

const char unsigned *__map_file(const char *pathname, size_t *size)
{
	struct stat st;
	const unsigned char *map = MAP_FAILED;
	int fd = sys_open(pathname, O_RDONLY|O_CLOEXEC|O_NONBLOCK);
	if (fd < 0) return 0;
	if (!__fstat(fd, &st)) {
		map = __mmap(0, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
		*size = st.st_size;
	}
	__syscall(SYS_close, fd);
	return map == MAP_FAILED ? 0 : map;
}
