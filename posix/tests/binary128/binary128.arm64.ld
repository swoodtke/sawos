/* The linker script of the binary128 test program, arm64: the board's shared
 * user script, with no arena (this image has no Saw runtime to serve one).
 */

ARENA_SIZE = 0;

INCLUDE ../../../hal/arm64/user/user.ld
