/* SOS kernel linker script: Xtensa, ESP32 board.
 *
 * ---------------------------------------------------------------------------
 * Where things run
 * ---------------------------------------------------------------------------
 * The mask ROM loads an esptool image: the segments it names are copied to
 * the RAM addresses they are linked at, and the entry is called. So the RAM
 * parts of the kernel, the vectors and the trap path, the reset stub, the
 * windowed-call stub and the kernel functions of the groups the image's `hot`
 * key names (`.iram`), and the kernel's `.data`, are segments of that image
 * with no load address of their own. Everything else is in flash, which the
 * stub maps before the kernel runs (`boot.S`): code executes in place from the
 * instruction window, read-only data is read through the data window, and
 * `.bss` is zeroed by `_start`.
 *
 * The `hot` key chooses groups of kernel functions an IPC round trip runs
 * (`kernel/hot.txt` of the tree and this HAL's `hot.txt`) to link into IRAM
 * after the vectors, the stub and the trap path (`.iram` below). The board's
 * `[hot]` describes the `iram` region; the image builder writes the script's
 * two pieces for the key's value: `hot_iram.ld` (the window's growth,
 * `HOT_IRAM_BYTES`) and `hot_iram_sections.ld` (the chosen functions' input
 * sections), and holds the linked kernel to the lists, so a function that is
 * not in the kernel, or that did not land in IRAM, fails the build naming it.
 * `HOT_IRAM_BASE` and `HOT_IRAM_LEN` state the region as `[hot.regions.iram]`
 * does, and `sosimage board` holds the two to each other. IRAM has no DRAM
 * twin here, so the growth takes nothing from the kernel's DRAM, and the
 * region may grow to the end of the part's instruction RAM, `IRAM_LIMIT`.
 *
 * The part's windows, which `boot.S` maps with flash offset 0 at each base:
 *
 *   0x400D_0000  IBUS  instructions (51 pages of 64 KiB)
 *   0x3F40_0000  DBUS  data         (64 pages of 64 KiB)
 *
 * The image is laid out in fixed parts of flash: the esptool image the ROM
 * reads at 0x1000 (the RAM segments), then the kernel's code at
 * `KTEXT_FLASH`, then root's image and each child's, each at the start of a
 * slot of its own, then everything else read in place as data. Each part read
 * as data is linked at the data-bus address of its own flash bytes. Each
 * section's load address is its offset in the instruction window, which is
 * where the image builder writes it (LMA - 0x400D_0000).
 *
 *   flash 0x00_1000                          the esptool image (RAM segments)
 *   flash 0x04_0000  0x4011_0000  .text      the kernel's code
 *         ...                     a hand-assembled user payload
 *   flash 0x10_0000  0x3F50_0000  .rootimg    root's image (512 KiB slot)
 *   flash 0x18_0000  0x3F58_0000  .childimg0  child 0's image (its slot)
 *         ...                     .childimg<i> child i's, in its slot
 *   flash 0x20_0000  0x3F60_0000  .drom       .rodata, .regions
 *
 * `KTEXT_FLASH` is 64 KiB-aligned, a page, and leaves 252 KiB below it for
 * the esptool image; the builder refuses an image whose esptool image reaches
 * it. The slots are the board's (`../board.toml`'s `[flash]`), and this script
 * does not state them: the image builder writes them for each image into
 * `image_slots.ld`, which this script INCLUDEs twice, the symbols at the top
 * and a section per child's slot in `SECTIONS` (`image_slot_sections.ld`),
 * from the image's staging directory, where the linker is told to look
 * (`tools/sosimage/src/layout.saw`). A slot is a part of the board's slot
 * range as long as its child's image, in whole pages of the flash MMU, and
 * child i's follows child i - 1's. `.drom` begins at the end of the board's
 * slot range (`DROM_FLASH`), behind every slot, so it lies at one flash offset
 * whatever the image's processes.
 *
 * Literal pools stay beside their code in IBUS: `l32r` is the one data load
 * that reads the instruction window. A hand-assembled payload stays in IBUS
 * because it executes in place, and so does a process's code: the image links
 * it at the instruction-window address of its own bytes in the slot
 * (`../../xtensa-common/user/user.ld`), and the loader uses it there.
 *
 * ---------------------------------------------------------------------------
 * SRAM
 * ---------------------------------------------------------------------------
 *
 *   IRAM 0x4007_0000 - 0x4007_FFFF  the two CPUs' caches' memory, untouched
 *   IRAM 0x4008_0000 - 0x4009_FFFF  vectors, stub, trap path, hot groups
 *   DRAM 0x3FFA_E000 - 0x3FFA_FFFF  the ROM's data, untouched
 *   DRAM 0x3FFB_0000 - 0x3FFC_9FFF  kernel .data + .bss        (104 KiB)
 *   DRAM 0x3FFC_A000 - 0x3FFF_FFFF  the process regions        (216 KiB)
 *
 * The ROM's own RAM for the PRO CPU, 0x3FFE_0000 - 0x3FFE_3F20, holds the
 * stack the ROM enters on; it falls in the process regions, which nothing
 * touches until a process is loaded, long after `_start` has left the ROM's
 * stack. The process regions are not set here: the image builder places them
 * in the range `lib.saw` bounds (`ROOT_LOAD_BASE` to `RAM_TOP`) and links
 * each process for its own (`../../xtensa-common/user/user.ld`).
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
KERNEL_STACK_SIZE = 8K;

/* ENTRY_STACK_SIZE: each core's entry stack. The trap path saves the user
 * context, then waits for the kernel lock, sleeps while the core is idle and
 * waits out a retry on it (`kcore.cpu`); the kernel itself runs on the boot
 * stack above, which only the lock's holder uses. ENTRY_STACKS is how many
 * there are, one per core: `CORES` in the board's `lib.saw`. The stack-depth
 * report (`kcore.stackdepth`) holds the size to the deepest use. */
ENTRY_STACK_SIZE = 1K;
ENTRY_STACKS = 1;

/* Whether `sos_sim_exit` executes `simcall`. The emulator answers it under
 * `-semihosting`; on a board no debugger does, so a board image is linked
 * with `--defsym=_sos_semihosting=0` and its stops end in a quiet loop
 * instead. */
PROVIDE(_sos_semihosting = 1);

/* The IRAM the vectors, the stub and the trap path have: where it begins and
 * how long it is with no hot group chosen. */
HOT_IRAM_BASE = 0x40080000;
HOT_IRAM_LEN = 16K;

/* The end of the instruction RAM the kernel may use. */
IRAM_LIMIT = 0x400A0000;

/* `HOT_IRAM_BYTES`, how much IRAM an image's `hot` key adds to it: the image
 * builder writes it. */
INCLUDE hot_iram.ld

MEMORY {
    /* The instruction-bus window over the image's flash. The data-bus
     * sections are placed by address below, at the same offsets. */
    FLASH (rx)  : ORIGIN = 0x400D0000, LENGTH = 0x330000

    IRAM (rwx)  : ORIGIN = HOT_IRAM_BASE, LENGTH = HOT_IRAM_LEN + HOT_IRAM_BYTES
    DRAM (rw)   : ORIGIN = 0x3FFB0000, LENGTH = 104K
}

/* Flash offset 0 in each window. */
FLASH_IBUS = 0x400D0000;
FLASH_DBUS = 0x3F400000;
FLASH_BYTES = 4M;

/* Where the kernel's code begins in flash, behind the esptool image. */
KTEXT_FLASH = 0x40000;

/* The flash layout. Each resident image has a slot of its own, and the
 * builder links its code and read-only data for the slot's address
 * (`../../xtensa-common/user/user.ld`), so the loader uses them in place. The
 * slots and `DROM_FLASH`, where the kernel's read-only data follows them, are
 * the image's `image_slots.ld`: `ROOT_IMAGE_SLOT`, `ROOT_IMAGE_SLOT_LEN` and
 * `DROM_FLASH`. */
INCLUDE image_slots.ld

SECTIONS {
    /* The vectors, the reset stub and the trap path, then every
     * `.iram.text.*` section: the windowed-call stub; then the kernel
     * functions of the chosen hot groups. Listed ahead of `.text` so its
     * literal and code wildcards cannot claim them. `trap.S` aligns the
     * table itself to 1 KiB, behind the literals the trap path loads. Only
     * the vectors and the stub are kept: an image that never calls one of
     * the others leaves it out. The ROM copies this section to the address it
     * is linked at. */
    .iram : ALIGN(4) {
        _iram_start = .;
        *(.literal.vectors)
        KEEP(*(.text.vectors))
        *(.iram.text.*)
        KEEP(*(.literal.start))
        KEEP(*(.text.start))
        *(.literal.iram .text.iram)
        INCLUDE hot_iram_sections.ld
        . = ALIGN(4);
        _iram_end = .;
    } > IRAM

    /* The kernel's code, each function beside the literals it loads: `l32r`
     * reaches only backwards, up to 256 KiB, so a pool listed ahead of all
     * the code would put the last functions out of its reach. */
    .text (FLASH_IBUS + KTEXT_FLASH) : ALIGN(4) {
        _hot_text_start = .;
        INCLUDE hot_text_sections.ld
        _hot_text_end = .;
        *(.literal .literal.* .text .text.*)
    } > FLASH

    /* The kernel's data, a segment of the esptool image like the IRAM's. */
    .data : ALIGN(4) {
        _data_start = .;
        *(.data .data.*)
        . = ALIGN(4);
        _data_end = .;
    } > DRAM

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
     * which is where the builder writes it. Every one starts on a page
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

ASSERT(_iram_end <= IRAM_LIMIT,
       "esp32.ld: the instruction RAM's segment runs past the part's IRAM")
ASSERT(LOADADDR(.payload_code) + SIZEOF(.payload_code)
       <= FLASH_IBUS + ROOT_IMAGE_SLOT,
       "esp32.ld: the kernel's code runs into root's image slot")
ASSERT(SIZEOF(.rootimg) <= ROOT_IMAGE_SLOT_LEN,
       "esp32.ld: root's image does not fit its slot")
ASSERT(ROOT_IMAGE_SLOT + ROOT_IMAGE_SLOT_LEN <= DROM_FLASH,
       "esp32.ld: root's slot runs into the kernel's read-only data")
ASSERT(LOADADDR(.drom) + SIZEOF(.drom) <= FLASH_IBUS + 0x330000,
       "esp32.ld: the image does not fit the instruction window's flash")
