/* A 64 KiB arena, arm64: the shared script `PROVIDE`s the default, and
 * this assignment wins over it.
 */
ARENA_SIZE = 64K;

INCLUDE ../../hal/arm64/user/user.ld
