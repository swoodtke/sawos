/* A 72 KiB arena: the adapter's task stacks and objects come from it, where
 * the default 4 KiB holds none. `tests/arena-small/arena-small.riscv32.ld`
 * explains the override.
 */
ARENA_SIZE = 72K;

INCLUDE ../../hal/riscv32/user/user.ld
