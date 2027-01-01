/* What the seam suite's programs share.
 *
 * Every file here is written against the POSIX API alone, and names nothing
 * of the C library's own nor of the backend's, so that it holds whichever C
 * library is linked. A few checks ask for more than POSIX promises, and each
 * says so where it is.
 */

#ifndef SEAM_H
#define SEAM_H

#include <signal.h>
#include <spawn.h>
#include <stddef.h>
#include <sys/types.h>

extern char **environ;

/* One check: when `cond` does not hold, a line on fd 1 says where and what,
 * the message a printf format that gives the values, and the test ends as a
 * failure once it returns. */
#define CHECK(cond, ...)                                          \
	do {                                                      \
		if (!(cond))                                      \
			failed(__func__, __LINE__, #cond, __VA_ARGS__); \
	} while (0)

/* The same, and the test ends here: nothing after it means anything without
 * it. */
#define NEED(cond, ...)                                           \
	do {                                                      \
		if (!(cond)) {                                    \
			failed(__func__, __LINE__, #cond, __VA_ARGS__); \
			_exit(1);                                 \
		}                                                 \
	} while (0)

void failed(const char *where, int line, const char *cond, const char *fmt, ...);
int failures(void);

/* The bytes a file or a pipe is filled with: each is told by its place, and
 * no length these tests use is a multiple of the pattern's. */
void fill(char *p, size_t n, unsigned seed);
/* Where `p` first differs from what `fill` puts there, or -1. */
long differs(const char *p, size_t n, unsigned seed);

/* This program's own path, for the children it spawns. */
extern const char *self;

/* Spawns this program with the test or mode `mode` and up to two arguments
 * (null for none). A spawn that fails ends the test. */
pid_t start(const char *mode, const char *a, const char *b,
            const posix_spawn_file_actions_t *fa, const posix_spawnattr_t *attr);
/* Waits for `pid` and answers its status word. */
int finish(pid_t pid);
/* `start` and `finish`. */
int run(const char *mode, const char *a, const char *b);
/* A status word in words, in a buffer the next call reuses. */
const char *status_text(int st);
/* Whether `st` is an exit with `code`, and whether it is an end by `sig`. */
int exited(int st, int code);
int killed(int st, int sig);

/* A pipe whose ends are closed by a spawn. */
void make_pipe(int p[2]);
/* One byte through a pipe, waiting however long it takes; a pipe with no
 * writer ends the test. */
void take_byte(int fd, char want);
void give_byte(int fd, char c);

/* The tests, by file. Each is a row of the table in main.c. */
void stdio_sizes(void);
void stdio_lines(void);
void stdio_pipe(void);
void stdio_seek(void);
void stdio_flush(void);
void stdio_errors(void);
void stdio_unlinked(void);
void stdio_memory(void);
void stdio_format(void);
void dirent_large(void);
void dirent_rewind(void);
void dirent_remove(void);
void dirent_seek(void);
void dirent_serial(void);
void dirent_kinds(void);
void dirent_scan(void);
void names_files(void);
void names_cwd(void);
void names_args(void);
void names_deep(void);
void names_held(void);
void links_made(void);
void links_walk(void);
void links_names(void);
void links_spawn(void);
void links_tree(void);
void malloc_grow(void);
void malloc_zero(void);
void malloc_exhaust(void);
void startup_args(void);
void startup_random(void);
void startup_constructors(void);
void startup_tls(void);
void startup_exit(void);
void startup_umask(void);
void child_umask(void);
void spawn_group(void);
void spawn_session(void);
void spawn_signals(void);
void spawn_attributes(void);
void spawn_descriptors(void);
void session_ids(void);
void session_leave(void);
void session_place(void);
void session_exec(void);
void session_group_held(void);
void session_program(void);
void session_parent(void);
void signal_info(void);
void signal_restart(void);
void signal_nesting(void);
void signal_jump(void);
void signal_jump_read(void);
void signal_starved(void);
void time_zone(void);
void time_version(void);
void time_format(void);
void time_clocks(void);
void time_files(void);
void time_single(void);
void passwd_lookup(void);
void passwd_missing(void);
void library_regex(void);
void library_fnmatch(void);
void library_numbers(void);
void library_text(void);
void library_catgets(void);
void errno_failures(void);
void errno_kept(void);
void errno_handler(void);
void script_spawn(void);
void script_exec(void);

/* The modes of the children, each run by the test of its file. */
void child_pipe_writer(void);
void child_exit_flush(void);
void child_hold(void);
void child_args(int argc, char **argv);
void child_random(void);
void child_exit_order(void);
void child_exit_quick(void);
void child_waits(void);
void child_masked(void);
void child_dispositions(int argc, char **argv);
void child_descriptors(int argc, char **argv);
void child_names(int argc, char **argv);
void child_signals_parent(void);
void child_restart_writer(void);
void child_starved(void);
void child_session(void);
void child_placed(void);
void child_exec(void);
void child_leaver(void);
void child_session_exec(void);
void child_session_seen(void);
void child_orphan_parent(void);
void child_orphan(int argc, char **argv);
void child_script(int argc, char **argv);
void child_script_exec(int argc, char **argv);

#endif
