/* A 60 KiB arena: the adapter's task stacks and objects come from it, the
 * most the ESP32-S3's root region leaves beside its stack. The riscv32 sibling
 * sets a larger one.
 */
ARENA_SIZE = 60K;

INCLUDE ../../hal/xtensa-common/user/user.ld
