/* The cancellable system call. musl's aarch64 port writes `__syscall_cp_asm`
 * in assembly, around an `svc` that `pthread_cancel`'s signal handler locates
 * by `__cp_begin` and `__cp_end`. There is no cancellation here, no thread to
 * cancel and no handler that reads the marks, so the call is a plain
 * `__sos_syscall` and the marks are names that exist to be linked.
 */

#include "syscall.h"

const char __cp_begin[1], __cp_end[1], __cp_cancel[1];

long __syscall_cp_asm(volatile void *cancel, syscall_arg_t nr,
                      syscall_arg_t u, syscall_arg_t v, syscall_arg_t w,
                      syscall_arg_t x, syscall_arg_t y, syscall_arg_t z)
{
	return __syscall(nr, u, v, w, x, y, z);
}
