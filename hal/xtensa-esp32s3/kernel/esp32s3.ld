/* SOS kernel linker script: Xtensa, ESP32-S3 board.
 *
 * ---------------------------------------------------------------------------
 * Where things run
 * ---------------------------------------------------------------------------
 * Code executes in place from the flash instruction window; read-only data is
 * read through the flash data window; only the vectors and the trap path
 * (with the clock store, the windowed-call stub, the PLL's bring-up and the
 * PSRAM's command layer, each when an image uses it, and the kernel functions
 * of the groups the image's `hot` key names), the kernel's `.data` and its
 * `.bss` live in SRAM. `boot.S` copies the first two out of flash and zeroes
 * the third.
 *
 * The `hot` key chooses groups of kernel functions an IPC round trip runs
 * (`kernel/hot.txt` of the tree and this HAL's `hot.txt`) to link into IRAM
 * after the vectors and the trap path (`.iram` below). The board's `[hot]`
 * describes the `iram` region; the image builder writes the script's two
 * pieces for the key's value: `hot_iram.ld` (the window's growth,
 * `HOT_IRAM_BYTES`) and `hot_iram_sections.ld` (the chosen functions' input
 * sections), and holds the linked kernel to the lists, so a function that is
 * not in the kernel, or that did not land in IRAM, fails the build naming it.
 * `HOT_IRAM_BASE` and `HOT_IRAM_LEN` state the region as `[hot.regions.iram]`
 * does, and `sosimage board` holds the two to each other. The board's default
 * is `core`; at `none` nothing is added and the layout is the one below.
 *
 * The functions of the lists that no chosen group took are the flash-resident
 * part of the hot path. `[hot.regions.text]` gathers them: the builder writes
 * `hot_text_sections.ld`, their input sections in list order, and `.text`
 * includes it right after the reset path, between `_hot_text_start` and
 * `_hot_text_end`, so the part keeps its shape in the instruction cache
 * whatever is linked around it. The builder holds each of them to the block,
 * and the block to the cache's length (`[cache.icache]`).
 *
 * The mask ROM maps flash offset 0 at 0x4200_0000 (IBUS, instructions) and at
 * 0x3C00_0000 (DBUS, data) before it jumps in (../ABI.md §2a). This script
 * lays the image out in fixed parts of flash: first everything fetched as
 * instructions, with the load images of the vectors and of `.data`, which
 * `boot.S` copies out, all linked in the instruction window; then root's
 * image and each child's, each at the start of a slot of its own; then
 * everything else read in place as data. Each part read as data is linked at
 * the data-bus address of its own flash bytes. Each section's load address is
 * its offset in the instruction window, which is where the runner writes it
 * into the flash image (LMA - 0x4200_0000); the runner fills the gaps with
 * 0xFF, erased flash.
 *
 *   flash 0x00_0000  0x4200_0000  (0xFF)    the ROM reads byte 0: not 0xE9
 *   flash 0x00_0400  0x4200_0400  .magic    two words of 0xAEDB041D
 *   flash 0x00_0408  0x4200_0408  .entry    the ROM `callx8`s here
 *         ...                     .iram, .data load images; .text; a
 *                                 hand-assembled user payload
 *   flash 0x10_0000  0x3C10_0000  .rootimg    root's image (512 KiB slot)
 *   flash 0x18_0000  0x3C18_0000  .childimg0  child 0's image (its slot)
 *         ...                     .childimg<i> child i's, in its slot
 *   flash 0x20_0000  0x3C20_0000  .drom       .rodata, .regions
 *
 * The slots are the board's (`../board.toml`'s `[flash]`), and this script
 * does not state them: the image builder writes them for each image into
 * `image_slots.ld`, which this script INCLUDEs twice, the symbols at the top
 * and a section per child's slot in `SECTIONS` (`image_slot_sections.ld`),
 * from the image's staging directory, where the linker is told to look
 * (`tools/sosimage/src/layout.saw`). A slot is a part of the board's slot
 * range as long as its child's image, in whole pages of the flash MMU, and
 * child i's follows child i - 1's. `.drom` begins at the end of the board's
 * slot range (`DROM_FLASH`), behind every slot, so it lies at one flash offset
 * whatever the image's processes, and the range an image does not use is left
 * erased.
 *
 * The two load images that `boot.S` copies are read through their DBUS
 * aliases (`_iram_load`, `_data_load`), so the copy is a data load on the
 * data bus, and so is everything the loader reads out of a root or child
 * image: the kernel holds both by their data-bus addresses. Literal pools
 * stay beside their code in IBUS: `l32r` is the one data load that reads the
 * instruction window (../ABI.md §1c, §3c). A hand-assembled payload stays in
 * IBUS because it executes in place, and so does a process's code: the image
 * links it at the instruction-window address of its own bytes in the slot
 * (`../../xtensa-common/user/user.ld`), and the loader uses it there.
 *
 * ---------------------------------------------------------------------------
 * SRAM
 * ---------------------------------------------------------------------------
 * On the emulator IRAM and DRAM are two arrays; on silicon most of both are
 * one SRAM seen through two buses, IRAM 0x4037_8000 + n being DRAM
 * 0x3FC8_8000 + n (../ABI.md §3a). The ranges below stay disjoint under
 * either reading, so a layout that works here does not corrupt itself there:
 *
 *   IRAM 0x4037_8000 - 0x4037_BFFF  vectors + trap path   (DRAM twin
 *                                   0x3FC8_8000 - 0x3FC8_BFFF, unused)
 *   DRAM 0x3FC8_C000 - 0x3FCA_FFFF  kernel .data + .bss   (IRAM twin
 *                                   0x4037_C000 - 0x4039_FFFF, unused)
 *   DRAM 0x3FCB_0000 - 0x3FCE_EE33  the process regions   (IRAM twin
 *                                   0x403A_0000 - 0x403D_EE33, unused)
 *
 * The `hot` key moves the line between the first two: its groups' functions
 * take IRAM from 0x4037_C000 up, and the kernel's DRAM begins as many bytes
 * higher (`HOT_IRAM_BYTES`), so the IRAM they take is the twin of the DRAM
 * given up, the two stay disjoint, and the process regions do not move.
 *
 * 0x4037_0000 - 0x4037_7FFF is left alone: it is the instruction cache's
 * memory, 16 KiB a bank, both banks at the 32 KiB size every image sets
 * (../ABI.md §3a, §14j). The ROM's own RAM, 0x3FCD_7E04 - 0x3FCE_FFFF, holds
 * the stack the ROM enters on; all of it but 0x3FCE_EE34 - 0x3FCE_FFFF, which
 * no process region lies in, falls in the process regions, which nothing
 * touches until a process is loaded, long after `_start` has left the ROM's
 * stack. The process regions are not
 * set here: the image builder places them in the range `lib.saw` bounds
 * (`ROOT_LOAD_BASE` to `RAM_TOP`) and links each process for its own
 * (`../../xtensa-common/user/user.ld`).
 *
 * The kernel's .data + .bss must fit `DRAM`. An overshoot is a link error
 * ("will not fit in region"), never a silent overlap; `ARENA_SIZE` and
 * `KERNEL_STACK_SIZE` are the levers.
 */

ENTRY(_entry)

/* `sosrt`'s heap arena (hal/riscv32/kernel/virt.ld describes it in
 * full). Nothing in the kernel reaches the allocator at run time
 * (hal/riscv32-esp32c3/kernel/esp32c3.ld says why); the link still needs the
 * arena, whose bounds the allocator seams `sosrt` exports read.
 *
 * The boot stack is the kernel's one stack, and smaller than the other
 * boards' because DRAM is short here. Its size is checked, not assumed: the
 * smoke's `stack_peak_*` cases paint it, run the heaviest kernel paths, and
 * print the deepest use against the size (`kcore.stackdepth`), and a peak
 * that reaches the far end stops the machine with a kernel-bug report. */
PROVIDE(ARENA_SIZE = 16K);
KERNEL_STACK_SIZE = 16K;

/* ENTRY_STACK_SIZE: each core's entry stack. The trap path saves the user
 * context, then waits for the kernel lock, sleeps while the core is idle and
 * waits out a retry on it (`kcore.cpu`); the kernel itself runs on the boot
 * stack above, which only the lock's holder uses. ENTRY_STACKS is how many
 * there are, one per core: `ENTRY_STACKS` in the board's `lib.saw`, which is
 * its `CORES`. Core 1 enters on the second (`boot.S`'s `sos_core1_entry`).
 * The stack-depth report (`kcore.stackdepth`) holds the size to the deepest
 * use. */
ENTRY_STACK_SIZE = 1K;
ENTRY_STACKS = 2;

/* Whether `sos_sim_exit` executes `simcall`. The emulator answers it under
 * `-semihosting`; on a board no debugger does, so a board image is linked
 * with `--defsym=_sos_semihosting=0` and its stops end in a quiet loop
 * instead (../ABI.md §10). */
PROVIDE(_sos_semihosting = 1);

/* The IRAM the vectors and the trap path have: where it begins and how long
 * it is with no hot group chosen. */
HOT_IRAM_BASE = 0x40378000;
HOT_IRAM_LEN = 16K;

/* `HOT_IRAM_BYTES`, how much IRAM an image's `hot` key adds to it: the image
 * builder writes it. */
INCLUDE hot_iram.ld

MEMORY {
    /* The instruction-bus window over the image's flash. The data-bus
     * sections are placed by address below, at the same offsets. */
    FLASH (rx)  : ORIGIN = 0x42000000, LENGTH = 4M

    IRAM (rwx)  : ORIGIN = HOT_IRAM_BASE, LENGTH = HOT_IRAM_LEN + HOT_IRAM_BYTES
    DRAM (rw)   : ORIGIN = 0x3FC8C000 + HOT_IRAM_BYTES, LENGTH = 144K - HOT_IRAM_BYTES
}

/* Flash offset 0 in each window. */
FLASH_IBUS = 0x42000000;
FLASH_DBUS = 0x3C000000;
FLASH_BYTES = 4M;

/* The flash layout. The kernel's code and the load images `boot.S` copies
 * take flash from 0 up to root's slot. Each resident image has a slot of its
 * own, and the builder links its code and read-only data for the slot's
 * address (`../../xtensa-common/user/user.ld`), so the loader uses them in
 * place. The slots and `DROM_FLASH`, where the kernel's read-only data
 * follows them, are the image's `image_slots.ld`: `ROOT_IMAGE_SLOT`,
 * `ROOT_IMAGE_SLOT_LEN` and `DROM_FLASH`. */
INCLUDE image_slots.ld

SECTIONS {
    /* The direct-boot magic, then the instruction the ROM enters at. */
    .magic 0x42000400 : { KEEP(*(.magic)) } > FLASH
    .entry 0x42000408 : { KEEP(*(.entry)) } > FLASH

    /* The vectors and the trap path, then every `.iram.text.*` section: the
     * clock store, the windowed-call stub, the PLL's bring-up and core 1's
     * entry; then the
     * PSRAM's command layer (`mspi.c`, its literal pool ahead of its code).
     * Listed ahead of `.text` so its literal and code wildcards cannot claim
     * them. `boot.S` aligns the table itself to 1 KiB, behind the literals
     * the trap path loads. Only the vectors are kept: an image that never
     * calls one of the others leaves it out. */
    .iram : ALIGN(4) {
        _iram_start = .;
        *(.literal.vectors)
        KEEP(*(.text.vectors))
        *(.iram.text.*)
        *(.literal.iram .text.iram)
        INCLUDE hot_iram_sections.ld
        . = ALIGN(4);
        _iram_end = .;
    } > IRAM AT> FLASH
    _iram_load = LOADADDR(.iram) - FLASH_IBUS + FLASH_DBUS;

    /* Each function beside the literals it loads: `l32r` reaches only
     * backwards, up to 256 KiB (../ABI.md §1c), so a pool listed ahead of
     * all the code would put the last functions out of its reach. The reset
     * path's pool and code lead so they sit next to `.entry`. */
    .text : ALIGN(4) {
        *(.literal.start) *(.text.start)
        _hot_text_start = .;
        INCLUDE hot_text_sections.ld
        _hot_text_end = .;
        *(.literal .literal.* .text .text.*)
    } > FLASH

    /* The one section that moves at boot: VMA in DRAM, load image in
     * flash. */
    .data : ALIGN(4) {
        _data_start = .;
        *(.data .data.*)
        . = ALIGN(4);
        _data_end = .;
    } > DRAM AT> FLASH
    _data_load = LOADADDR(.data) - FLASH_IBUS + FLASH_DBUS;

    /* A hand-assembled user payload, which executes in place: an executable
     * `.payload` input section. A root image's `.payload` is data and goes to
     * root's slot below. */
    .payload_code : ALIGN(16) {
        _payload_code_start = .;
        KEEP(INPUT_SECTION_FLAGS(SHF_EXECINSTR) *(.payload))
        . = ALIGN(16);
        _payload_code_end = .;
    } > FLASH

    /* Everything below is read in place as data, each at the data-bus address
     * of its own flash bytes and loaded at their instruction-window address,
     * which is where the runner writes it. Every one starts on a page
     * boundary: the linker loads the ELF and program headers into the page
     * below the lowest section when they fit there, which would put a segment
     * outside the flash window, and at a page boundary they never fit. */

    /* Root's image, at the start of its slot: the root sosimg is a data
     * `.payload`. Its code is linked at the slot's instruction-window address
     * plus the image's header and segment table and its read-only data right
     * behind the code, so both are used in place
     * (`../../xtensa-common/user/user.ld`). The end is the image's own, so
     * the kernel bounds it exactly. */
    .rootimg (FLASH_DBUS + ROOT_IMAGE_SLOT)
        : AT(FLASH_IBUS + ROOT_IMAGE_SLOT) {
        _payload_data_start = .;
        KEEP(INPUT_SECTION_FLAGS(!SHF_EXECINSTR) *(.payload))
        _payload_data_end = .;
    }

    /* Each child's image, at the start of its slot, the same way: a section
     * `.childimg<i>` in child i's slot, holding the child's `.childimg.<i>`,
     * with an ASSERT that it fits. The region table's blob rows name them. */
    INCLUDE image_slot_sections.ld

    /* The kernel's read-only data and the boot region table. */
    .drom (FLASH_DBUS + DROM_FLASH) : AT(FLASH_IBUS + DROM_FLASH) {
        *(.rodata .rodata.*)
        . = ALIGN(8);
        _region_table_start = .;
        KEEP(*(.regions))
        _region_table_end = .;
    }

    /* The payload `sink.c` reports: whichever of the two an image carries.
     * Empty (start == end) in an image built with neither. */
    _payload_start = _payload_code_end > _payload_code_start ?
                     _payload_code_start : _payload_data_start;
    _payload_end = _payload_code_end > _payload_code_start ?
                   _payload_code_end : _payload_data_end;

    .bss (NOLOAD) : ALIGN(16) {
        _bss_start = .;
        /* The slab region: the sections an image links its slab areas into
         * (`.bss.sos_slab<kind>`), gathered ahead of every other static so
         * that nothing else of the kernel's lies between the two symbols.
         * An image with no areas leaves it empty. */
        _sos_slabs_start = .;
        *(.bss.sos_slab*)
        _sos_slabs_end = .;

        *(.bss .bss.*)
        *(COMMON)

        /* The arena and the boot stack, inside `.bss` so `boot.S`'s zero
         * loop covers them. */
        . = ALIGN(16);
        _arena_start = .;
        . = . + ARENA_SIZE;
        _arena_end = .;

        . = ALIGN(16);
        _stack_bottom = .;
        . = . + KERNEL_STACK_SIZE;
        _stack_top = .;

        . = ALIGN(16);
        _entry_stacks_bottom = .;
        . = . + ENTRY_STACK_SIZE * ENTRY_STACKS;
        _entry_stacks_top = .;

        . = ALIGN(16);
        _bss_end = .;
    } > DRAM

/* The slab region is a span of `.bss`, ahead of the arena. */
ASSERT(_bss_start <= _sos_slabs_start && _sos_slabs_start <= _sos_slabs_end
       && _sos_slabs_end <= _arena_start,
       "the slab region does not lie inside .bss ahead of the arena")

    /DISCARD/ : {
        *(.comment)
        *(.xtensa.info)
        *(.xt.prop .xt.prop.*)
        *(.xt.lit .xt.lit.*)
        *(.eh_frame .eh_frame_hdr)
        *(.note .note.*)
    }
}

ASSERT(LOADADDR(.payload_code) + SIZEOF(.payload_code)
       <= FLASH_IBUS + ROOT_IMAGE_SLOT,
       "esp32s3.ld: the kernel's code runs into root's image slot")
ASSERT(SIZEOF(.rootimg) <= ROOT_IMAGE_SLOT_LEN,
       "esp32s3.ld: root's image does not fit its slot")
ASSERT(ROOT_IMAGE_SLOT + ROOT_IMAGE_SLOT_LEN <= DROM_FLASH,
       "esp32s3.ld: root's slot runs into the kernel's read-only data")
ASSERT(LOADADDR(.drom) + SIZEOF(.drom) <= FLASH_IBUS + FLASH_BYTES,
       "esp32s3.ld: the image does not fit the flash it is written to")
