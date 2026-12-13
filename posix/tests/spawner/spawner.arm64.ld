/* The linker script of the test spawner, arm64: the board's shared user
 * script with an arena that holds the arguments it builds, the largest
 * of them 120 KiB (`process.toml`'s `arena` states the same size).
 */

ARENA_SIZE = 160K;

INCLUDE ../../../hal/arm64/user/user.ld
