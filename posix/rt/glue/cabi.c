/* The C boundary's C: the C value of each `Errno` and the slot `errno` lives
 * in.
 *
 * The table is compiled from the `<errno.h>` this file is built against, in
 * the order of `sosposix.core.errno.Errno`'s raw values: a row's place is the
 * case's raw number. A case added to the enum is a row added here, and
 * nothing in Saw spells a C number. `__errno_location` is the one symbol of
 * musl's this file names: a native libc that takes `errno` over defines it.
 */

#include <errno.h>

extern int *__errno_location(void);

/* The slot `errno` is stored in, the calling thread's. */
int *sos_errno_slot(void)
{
	return __errno_location();
}

/* Store `value` in the calling thread's `errno`. */
void sos_errno_set(int value)
{
	*sos_errno_slot() = value;
}

static const int values[] = {
	EPERM, ENOENT, ESRCH, EINTR, EIO, ENXIO, E2BIG, ENOEXEC, EBADF, ECHILD,
	EAGAIN, ENOMEM, EACCES, EFAULT, EBUSY, EEXIST, EXDEV, ENODEV, ENOTDIR,
	EISDIR, EINVAL, ENFILE, EMFILE, ENOTTY, EFBIG, ENOSPC, ESPIPE, EROFS,
	EMLINK, EPIPE, EDOM, ERANGE, ENAMETOOLONG, ENOSYS, ENOTEMPTY, ELOOP,
	EOVERFLOW, ETIMEDOUT, ENOTSUP, EAFNOSUPPORT,
	ETXTBSY,
	ENOTSOCK, EDESTADDRREQ, EMSGSIZE, EPROTOTYPE, ENOPROTOOPT,
	EPROTONOSUPPORT, EADDRINUSE, EADDRNOTAVAIL, ENETDOWN, ENETUNREACH,
	ECONNABORTED, ECONNRESET, ENOBUFS, EISCONN, ENOTCONN,
	ECONNREFUSED, EHOSTUNREACH, EALREADY, EINPROGRESS, ERESTART,
};

/* The C value of the `Errno` whose raw number is `index`; `EINVAL` for a
 * number the table has no row for. */
int sos_errno_c_value(long index)
{
	if (index < 0 || index >= (long)(sizeof values / sizeof values[0]))
		return EINVAL;
	return values[index];
}
