/* The signal return trampolines. A handler's frame is built and unwound by
 * the backend, which runs handlers itself at the return of an operation, so
 * no signal frame ever returns through `rt_sigreturn`: nothing reaches these,
 * and the first instruction that does stops the process.
 */

#include <features.h>

hidden void __restore(void)
{
	__builtin_trap();
}

hidden void __restore_rt(void)
{
	__builtin_trap();
}
