/* The linker script of the C program over musl, arm64: the board's shared
 * user script, with no arena (this image has no Saw runtime to serve one).
 */

ARENA_SIZE = 0;

INCLUDE ../../../hal/arm64/user/user.ld
