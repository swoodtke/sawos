/* A 56 KiB arena: the adapter's task stacks and objects come from it, where
 * the default 4 KiB holds none. `tests/arena-small/arena-small.riscv32.ld`
 * explains the override.
 */
ARENA_SIZE = 56K;

INCLUDE ../../hal/riscv32/user/user.ld
