/* A program whose parent gave it a file as descriptor 3 and the writing end of
 * a pipe as 4: it says what the file holds, and writes to the pipe. */

#include <stdio.h>
#include <unistd.h>

int main(void)
{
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
