/* The arena of this server, riscv32: the core's buffers and tables are on the
 * heap. A package that wants an arena other than the shared default names a
 * script of its own, assigns `ARENA_SIZE` and INCLUDEs the script it would
 * otherwise have named (`tests/arena-small/` says how).
 */
ARENA_SIZE = 48K;

INCLUDE ../../hal/riscv32/user/user.ld
