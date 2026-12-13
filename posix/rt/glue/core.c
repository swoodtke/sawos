/* The core's C: what Saw has no spelling for, and nothing of musl's.
 *
 * Two things are here. The first is the thread word, the Saw runtime's own
 * per-thread number (the lock owner, the executor's record): the user HAL
 * keeps it in the thread register, `TPIDR_EL0`, which in a POSIX image is
 * musl's thread pointer. This file's two accessors take the HAL's place at
 * the link (the HAL's are weak, so these win whatever the order of the
 * objects), and keep the word in a `_Thread_local` variable, reached through
 * the thread pointer the C runtime installed. A thread whose thread pointer
 * is zero, as the main thread's is until musl installs one and as the signal
 * thread's always is, uses one static slot of its own: nothing reads the word
 * on the main thread before the C runtime has made it readable, since the
 * start-up before it takes no lock.
 *
 * The second is the switch to the process's own stack, which has no Saw
 * spelling either.
 */

typedef unsigned long word;

static word early_slot;
static _Thread_local word thread_word;

static word thread_pointer(void)
{
	word tp;

	__asm__ volatile("mrs %0, tpidr_el0" : "=r"(tp));
	return tp;
}

/* The calling thread's word. */
word sos_thread_word(void)
{
	if (thread_pointer() == 0)
		return early_slot;
	return thread_word;
}

/* Set the calling thread's word. */
void sos_set_thread_word(word value)
{
	if (thread_pointer() == 0)
		early_slot = value;
	else
		thread_word = value;
}

/* Switch to the stack whose pointer is `sp` and call `entry(argc, argv,
 * envp)`, which does not return. The frame pointer is cleared, so a
 * backtrace ends at the entry. */
__attribute__((noreturn)) void sosposix_enter(word sp, word entry, word argc,
                                              word argv, word envp)
{
	register word x0 __asm__("x0") = argc;
	register word x1 __asm__("x1") = argv;
	register word x2 __asm__("x2") = envp;
	register word x3 __asm__("x3") = entry;
	register word x4 __asm__("x4") = sp;

	__asm__ volatile("mov sp, x4\n\t"
	                 "mov x29, xzr\n\t"
	                 "blr x3\n\t"
	                 "brk #1"
	                 :
	                 : "r"(x0), "r"(x1), "r"(x2), "r"(x3), "r"(x4)
	                 : "memory");
	__builtin_unreachable();
}
