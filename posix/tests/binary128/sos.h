/* The raw seam of the musl smoke program: the console and the exit, written
 * against `hal/arm64/user/ABI.md` and the op numbers of `kernel/abi`, which
 * a C image cannot name through the `sos` module (see `tests/c-child/sos.h`).
 */

#ifndef SOS_H
#define SOS_H

/* Write the NUL-terminated `s` to the debug console, a byte at a time. */
void sos_puts(const char *s);

/* The program: its return value is the process's exit code. */
int main(void);

#endif
