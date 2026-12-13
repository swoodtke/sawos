/* The linker script of a POSIX image, arm64: the board's shared user script,
 * and what musl's start-up needs of an executable.
 *
 *   .init_array, .fini_array   sorted by priority: `sosposix_init` is at
 *                              priority 100 (`linux/start.c`), below every
 *                              program constructor's (101 and up), and the
 *                              entries with no priority run after all of
 *                              them. `__init_array_start` and its three
 *                              siblings are what musl's `__libc_start_init`
 *                              and `__libc_exit_fini` walk.
 *   .tdata, .tbss              the thread-local image. There is no ELF
 *                              program header table in an image's memory, so
 *                              `linux/start.c` builds the one `PT_TLS` entry
 *                              musl's `static_init_tls` reads from the four
 *                              `__sos_tls_*` symbols here.
 *
 * The Saw arena is 64 KiB: the runtime's allocations, which the backend's
 * Saw makes (a directory fd's path, the spawn plan), come from it. A POSIX
 * process's own memory comes from its user pool.
 *
 * The board's script is named without a path: `sosposix` puts its directory on
 * the linker's search path (`library-paths` in its manifest), so the include
 * resolves from a package at any depth.
 */

ARENA_SIZE = 64K;

INCLUDE user.ld

/* The writable sections the C runtime reads before it runs a program, put
 * before `.data`, at the end of the read-only segments.
 *
 * lld makes the arrays and the thread-local image read-only after relocation
 * (a GNU_RELRO header), and starts a PT_LOAD where those end. That is
 * mid-page, and the image loader refuses an image in which two segments share
 * a page (`BadImage`). `-z norelro` links the board's order into one writable
 * segment, but a package's manifest and Blade have no way to pass a linker
 * flag, so the layout is made to hold without it: `.sospad`, a byte that
 * begins a page, comes after the arrays and before the thread-local image.
 * Where the image is read-only after relocation the page break is inside its
 * segment, and where it is not (an empty `.tdata`, which lld leaves out of
 * the header) the segment that follows starts at the pad; and `.data`, which
 * the board script starts on a page, begins the next segment either way. */
SECTIONS {
    .init_array : ALIGN(8) {
        __init_array_start = .;
        KEEP(*(SORT_BY_INIT_PRIORITY(.init_array.*) SORT_BY_INIT_PRIORITY(.ctors.*)))
        KEEP(*(.init_array .ctors))
        __init_array_end = .;
    } > IMAGE

    .fini_array : ALIGN(8) {
        __fini_array_start = .;
        KEEP(*(SORT_BY_INIT_PRIORITY(.fini_array.*) SORT_BY_INIT_PRIORITY(.dtors.*)))
        KEEP(*(.fini_array .dtors))
        __fini_array_end = .;
    } > IMAGE

    .sospad : ALIGN(4096) {
        BYTE(0)
    } > IMAGE

    .tdata : ALIGN(16) {
        *(.tdata .tdata.*)
    } > IMAGE

    .tbss : {
        *(.tbss .tbss.*)
        *(.tcommon)
    } > IMAGE
}
INSERT BEFORE .data;

/* The one PT_TLS entry: where the image is, how much of it is initialised,
 * how much memory a thread's copy takes, and its alignment. */
__sos_tls_image = ADDR(.tdata);
__sos_tls_filesz = SIZEOF(.tdata);
__sos_tls_memsz = ADDR(.tbss) + SIZEOF(.tbss) - ADDR(.tdata);
__sos_tls_align = MAX(ALIGNOF(.tdata), MAX(ALIGNOF(.tbss), 16));
