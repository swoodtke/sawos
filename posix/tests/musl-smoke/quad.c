/* The binary128 helpers musl's `printf` links against, as stops.
 *
 * aarch64's `long double` is IEEE quad, done in software, and `vfprintf`'s
 * floating-point path and `frexpl` call the helpers below. This program formats
 * integers only, so no call is ever made, but the linker wants a definition
 * for each name the reachable code mentions. The real helpers are a package of
 * their own; until a program links them, a call that does happen stops the
 * process here, where the transcript names the cause, and not somewhere in a
 * wrong number.
 */

#define QUAD_STOP(name) void name(void) { __builtin_trap(); }

QUAD_STOP(__addtf3)
QUAD_STOP(__subtf3)
QUAD_STOP(__multf3)
QUAD_STOP(__divtf3)
QUAD_STOP(__eqtf2)
QUAD_STOP(__netf2)
QUAD_STOP(__extenddftf2)
QUAD_STOP(__fixtfsi)
QUAD_STOP(__fixunstfsi)
QUAD_STOP(__floatsitf)
QUAD_STOP(__floatunsitf)
