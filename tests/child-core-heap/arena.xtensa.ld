/* A 64 KiB arena, xtensa: the shared script `PROVIDE`s the default, and
 * this assignment wins over it.
 */
ARENA_SIZE = 64K;

INCLUDE ../../hal/xtensa-esp32s3/user/user.ld
