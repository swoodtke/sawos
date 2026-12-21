/* The Linux front end's frame writer: what runs a handler.
 *
 * The core calls it, through the address `__sos_crt_entry` hands the Linux
 * front end (`sosposix_set_frame_writer`), for each handler a `rt_sigaction`
 * installed. It lays out the
 * `siginfo_t` and the `ucontext_t` of musl's headers (the Linux layouts) on
 * the stack, calls the handler as the C convention has it, and answers the
 * blocked set the handler left in `uc_sigmask`, which toysh's trap handler
 * edits and the core applies.
 *
 * `struct sos_siginfo` is the core's `SigInfo`: the signal, the sender's pid
 * and the sender's uid, each a 64-bit word. `FLAG_SIGINFO` is the core's flag
 * (`sosposix.core.sigstate`) that the handler takes the `siginfo_t` and the
 * `ucontext_t`.
 */

#define _GNU_SOURCE
#include <signal.h>
#include <string.h>
#include <ucontext.h>

#define FLAG_SIGINFO 8

struct sos_siginfo {
	long signo;
	long pid;
	long uid;
};

typedef void (*plain_handler)(int);
typedef void (*info_handler)(int, siginfo_t *, void *);

unsigned long long sosposix_frame_writer(unsigned long handler, unsigned long flags, unsigned long long blocked,
					 const struct sos_siginfo *info)
{
	siginfo_t si;
	ucontext_t uc;
	unsigned long long left = 0;

	memset(&si, 0, sizeof si);
	memset(&uc, 0, sizeof uc);
	si.si_signo = (int)info->signo;
	si.si_pid = (pid_t)info->pid;
	si.si_uid = (uid_t)info->uid;
	memcpy(&uc.uc_sigmask, &blocked, sizeof blocked);
	if (flags & FLAG_SIGINFO)
		((info_handler)handler)((int)info->signo, &si, &uc);
	else
		((plain_handler)handler)((int)info->signo);
	memcpy(&left, &uc.uc_sigmask, sizeof left);
	return left;
}
