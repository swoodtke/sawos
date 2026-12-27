/* The two C leaves of a Saw program's start: the one that switches to the new
 * stack and the one that calls the program's `main`, which the compiler
 * defines as a C entry that Saw code cannot name, and the numbers the link
 * gives it.
 *
 * `STD_STACK_LEN` is the length the image description states for the main
 * stack, written into the process's link script; `sos_std_name` is the
 * program's name for a program started with no arguments, written by the image
 * builder beside the image file. */

typedef unsigned long word;

extern int main(int, char **);
extern void sosstd_finish(int status) __attribute__((noreturn));

extern char STD_STACK_LEN[];

/* The program's name where the image gives none. */
__attribute__((weak)) const char sos_std_name[] = "main";

/* The main stack's length. */
word sosstd_stack_len(void)
{
	return (word)STD_STACK_LEN;
}

/* Where a program started with no record finds its one argument. */
static const char *root_argv[2] = { sos_std_name, 0 };
static const char *root_envp[1] = { 0 };

word sosstd_root_argv(void) { return (word)root_argv; }
word sosstd_root_envp(void) { return (word)root_envp; }

/* Run the program: its `main`, then the end of the process with what it
 * returns. */
void sosstd_run(word argc, word argv)
{
	sosstd_finish(main((int)argc, (char **)argv));
}

#if defined(__aarch64__)
/* Switch to the stack whose pointer is `sp` and call `sosstd_run(argc, argv)`,
 * which does not return. The frame pointer is cleared, so a backtrace ends
 * here. */
__attribute__((noreturn)) void sosstd_enter(word sp, word argc, word argv)
{
	register word x0 __asm__("x0") = argc;
	register word x1 __asm__("x1") = argv;
	register word x3 __asm__("x3") = (word)sosstd_run;
	register word x4 __asm__("x4") = sp;

	__asm__ volatile("mov sp, x4\n\t"
	                 "mov x29, xzr\n\t"
	                 "blr x3\n\t"
	                 "brk #1"
	                 :
	                 : "r"(x0), "r"(x1), "r"(x3), "r"(x4)
	                 : "memory");
	__builtin_unreachable();
}
#endif
