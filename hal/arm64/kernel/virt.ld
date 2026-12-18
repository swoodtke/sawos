/* SOS kernel linker script: QEMU `virt`, arm64, EL1.
 *
 * RAM at 0x4000_0000 (where QEMU places an ELF given with `-kernel`).
 * `.text.boot` is placed first so the ELF entry is the reset target. Per-
 * function and per-data sections (`.text.*`, `.rodata.*`, `.data.*`, `.bss.*`,
 * emitted by sawc's freestanding profile and by
 * `clang -ffunction-sections -fdata-sections`) are caught by the wildcards
 * below and trimmed with `ld.lld --gc-sections`. A named section not matched
 * here needs its own entry.
 *
 * ---------------------------------------------------------------------------
 * Physical memory map
 * ---------------------------------------------------------------------------
 *   0x0800_0000  GIC distributor / CPU interface
 *   0x0900_0000  PL011 UART                       (the board's device window)
 *   0x4000_0000  kernel image: .text .rodata .data, then .bss (the stack, the
 *                arena and the page-table pool live in .bss), then .images
 *                (root's image, the region table, the child images)
 *   0x4200_0000  root region base: 32 MiB in, above the kernel's region, and a
 *                level-2 boundary so root's pages come out of the grant
 *                window whole; root's segments load here
 *   0x4203_C000  root stack bottom
 *   0x4204_0000  root region top (256 KiB region, 16 KiB stack)
 *
 * The root numbers are not set here: the HAL's `lib.saw` and the root linker
 * script own them, and the kernel validates every segment against the region
 * before placing it. They are recorded here because this file fixes the kernel
 * side of the map.
 *
 * ---------------------------------------------------------------------------
 * Protection layout
 * ---------------------------------------------------------------------------
 * EL0 is default-deny: the translation tables give EL0 nothing until a grant
 * says otherwise. Kernel code and data and the GIC are never granted. The
 * device pages of the console's 2 MiB block and of the virtio-mmio transports'
 * block are the board's device windows: a process reaches a page only once it
 * is granted, normally by mapping an `IoMemory` for it. The kernel's own
 * pages are EL1 read/write/execute.
 *
 * The grant window is the first 64 MiB of RAM at page granularity. It has to
 * cover `.images` as well as the root region, because the harness's payload
 * cases grant a payload that executes in place inside `.payload`.
 */

/* ---------------------------------------------------------------------------
 * The higher-half link
 * ---------------------------------------------------------------------------
 * The kernel links at high virtual addresses and loads at physical ones. Every
 * section below is placed at `physical + LINMAP_OFFSET` and given an explicit
 * load address of `ADDR(section) - LINMAP_OFFSET`, so:
 *
 *   - the ELF's program headers carry the physical addresses, and QEMU (which
 *     loads `-kernel` at each segment's `p_paddr`) puts the image there;
 *   - every symbol the kernel resolves at run time is a high address, which
 *     keeps the kernel reachable through TTBR1 and leaves TTBR0 purely the
 *     user's.
 *
 * Don't use a second MEMORY region for the load addresses: with two regions
 * the VMA and LMA cursors advance independently, and a section whose alignment
 * differs from its predecessor's silently breaks the fixed delta the scheme
 * rests on. Spelling each load address from the virtual one makes the delta an
 * identity.
 *
 * The entry point is physical. QEMU sets the reset PC from `e_entry` with the
 * MMU off, so a high entry would fault before the first instruction. `_start`
 * itself stays a high symbol; `_start_phys` below is its load address, and
 * that is what `ENTRY` names.
 *
 * The offset is also in `hal/arm64/kernel/lib.saw` (`LINMAP_OFFSET`), and
 * nothing at build time can compare the two, since a Saw static's value is not
 * a linker symbol. `linmap_offset_probe` compares them at boot, against the
 * address this script gave a static that file owns, before the linear map is
 * built. `LINMAP_PHYS_MASK` is exported for `boot.S`, which needs the
 * complement as a value it can load; the two ASSERTs below keep this file's own
 * pair consistent.
 */
LINMAP_OFFSET    = 0xFFFFFF8000000000;
LINMAP_PHYS_MASK = 0x0000007FFFFFFFFF;
ASSERT((LINMAP_OFFSET & LINMAP_PHYS_MASK) == 0,
       "the linear-map offset must not overlap the physical half")
ASSERT((LINMAP_OFFSET | LINMAP_PHYS_MASK) == 0xFFFFFFFFFFFFFFFF,
       "the linear-map offset and mask must partition the 64-bit address")

/* ---------------------------------------------------------------------------
 * The `.bss` knobs
 * ---------------------------------------------------------------------------
 * Each region is a linker region, so each is one number in the file that
 * fixes this side of the map.
 *
 * ARENA_SIZE: `sosrt`'s heap region, the storage behind
 *   `__saw_rt_alloc`. `PROVIDE`d rather than assigned because the user script
 *   lets a package override it (see `hal/arm64/user/user.ld`); nothing
 *   overrides the kernel's.
 *
 * KERNEL_STACK_SIZE: the boot stack `boot.S` loads into `sp`, and the stack
 *   the kernel runs on after a trap. A per-board number: this board has
 *   512 MiB, so 64 KiB costs nothing.
 *
 * CAPS is a number you may change; a leading underscore is an address the
 * program uses (`_stack_top` in `boot.S`, `_arena_start` / `_arena_end` through
 * `rt/common_c/support.c`, because Saw cannot name a linker symbol). Both
 * regions are inside `.bss`, so growing either one eats the same ceiling as
 * `PROT_DOMAIN_SLOTS` (see the ASSERT at the foot of this file).
 */
PROVIDE(ARENA_SIZE = 64K);
KERNEL_STACK_SIZE = 64K;

/* ENTRY_STACK_SIZE: each core's entry stack. The trap path saves the user
 * context, then waits for the kernel lock, sleeps while the core is idle and
 * waits out a retry on it (`kcore.cpu`); the kernel itself runs on the boot
 * stack above, which only the lock's holder uses. ENTRY_STACKS is how many
 * there are, one per core: `CORES` in the board's `lib.saw`. The stack-depth
 * report (`kcore.stackdepth`) holds the size to the deepest use. */
ENTRY_STACK_SIZE = 1K;
ENTRY_STACKS = 2;

OUTPUT_ARCH(aarch64)
ENTRY(_start_phys)

MEMORY {
    RAM (rwxa) : ORIGIN = 0x40000000 + 0xFFFFFF8000000000, LENGTH = 512M
}

/* Two segments: the kernel's own sections with `.bss`, and `.images` after it.
 * Apart, the ELF does not carry `.bss`'s zeros to reach the images, which
 * would make every ELF as large as the kernel's `.bss`. */
PHDRS {
    kernel PT_LOAD FLAGS(7);
    images PT_LOAD FLAGS(6);
}

SECTIONS {
    . = 0x40000000 + LINMAP_OFFSET;

    .text : AT(ADDR(.text) - LINMAP_OFFSET) {
        KEEP(*(.text.boot))
        KEEP(*(.text.vectors))
        *(.text .text.*)
    } > RAM :kernel

    /* The ELF entry: `_start`'s load address, where the reset PC has to land
     * because the MMU is off there. `boot.S` runs a handful of instructions at
     * this address and then jumps to its own high half. */
    _start_phys = _start - LINMAP_OFFSET;

    .rodata : AT(ADDR(.rodata) - LINMAP_OFFSET) {
        *(.rodata .rodata.*)
    } > RAM :kernel

    .data : AT(ADDR(.data) - LINMAP_OFFSET) {
        *(.data .data.*)
        *(.got .got.*)
    } > RAM :kernel

    .bss (NOLOAD) : AT(ADDR(.bss) - LINMAP_OFFSET) ALIGN(4096) {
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

        /* The arena and the boot stack, both inside `.bss` so `boot.S`'s zero
         * loop (`_bss_start`..`_bss_end`) covers them. The stack keeps the
         * 16-byte alignment AArch64's `sp` requires. */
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
    } > RAM :kernel

    /* The images: root's image, the boot region table and the child images and
     * archive it points at, none of which the kernel executes. It loads them
     * into each process's own memory, where they run at EL0, so this section
     * sits after `.bss`, outside the block the linear map leaves executable at
     * EL1, and the linear map holds its pages read-only and never executable.
     *
     * The three parts are bounded by linker symbols the kernel reads through
     * the HAL's `sos_payload_*`, `sos_region_table_*`, `sos_childimg_*` and
     * `sos_images_*` accessors (sink.c; Saw cannot name a linker symbol). An
     * image built without a part leaves its bounds equal.
     *
     * `.payload` is root's image, and the harness's user-mode payloads ride
     * the same slot as raw code, granted to EL0 and run in place. Its pages
     * are granted, so protection granularity decides the layout: the section
     * is page-aligned at both ends and `.payload` fills whole pages. The
     * region table is 8-aligned because its rows are pairs of 64-bit fields,
     * which lets the kernel overlay a struct on them. The build-emitted table
     * and the child images come from a stub the harness generates per case:
     * the table's blob rows name the child sections' own symbols, so the
     * linker fills in the bases. */
    .images : AT(ADDR(.images) - LINMAP_OFFSET) ALIGN(4096) {
        _images_start = .;
        _payload_start = .;
        KEEP(*(.payload))
        . = ALIGN(4096);
        _payload_end = .;

        . = ALIGN(8);
        _region_table_start = .;
        KEEP(*(.regions))
        _region_table_end = .;

        . = ALIGN(16);
        _childimg_start = .;
        KEEP(*(.childimg))
        _childimg_ro_end = .;

        . = ALIGN(4096);
        _images_end = .;
    } > RAM :images

    /* A child's blob that a case types as a pool is memory the kernel writes,
     * so it is not in `.images`, whose pages the linear map holds read-only.
     * It follows `.images` on pages of its own, and the child images' bounds
     * run across both, which is the one place a region table row may lie. */
    .imagedata : AT(ADDR(.imagedata) - LINMAP_OFFSET) ALIGN(4096) {
        KEEP(*(.childimg.data))
        _imagedata_end = .;
        . = ALIGN(4096);
    } > RAM :images
    _childimg_end = SIZEOF(.imagedata) > 0 ? _imagedata_end : _childimg_ro_end;

/* The slab region is a span of `.bss`, ahead of the arena. */
ASSERT(_bss_start <= _sos_slabs_start && _sos_slabs_start <= _sos_slabs_end
       && _sos_slabs_end <= _arena_start,
       "the slab region does not lie inside .bss ahead of the arena")

    /DISCARD/ : {
        *(.comment)
        *(.eh_frame .eh_frame_hdr)
        *(.note .note.*)
        *(.ARM.attributes)
        *(.ARM.exidx*)
    }

    /* The kernel must end below root's region. Overrunning 0x42000000 puts the
     * kernel's own .bss and root's image at the same addresses, which corrupts
     * root at load time with no diagnostic anywhere.
     *
     * `ROOT_LOAD_BASE` in hal/arm64/kernel/lib.saw is the same number; this is
     * the linker's copy of it. The message names `PROT_DOMAIN_SLOTS` because
     * the translation-table pool is the `.bss` reservation that grows with it.
     * A build that trips this assert should widen the region map rather than
     * silently shrink the pool.
     *
     * The second bound is the executable block. The linear map leaves exactly
     * one 2 MiB block of RAM executable at EL1 (`KERNEL_IMAGE_BLOCK` in
     * lib.saw), the first, and every other block PXN. The kernel's own code
     * and data have to lie in it, which is where `.bss` begins: `.bss` itself
     * is data and may run past it. Widening this bound means widening the
     * carve-out there too.
     *
     * The third is `.images`, which ends below root's region as `.bss` does.
     *
     * Compared on the load address: the symbols are high, and what has to stay
     * below is where the bytes land. */
    ASSERT(_bss_end - LINMAP_OFFSET <= 0x42000000,
           "kernel .bss overruns ROOT_LOAD_BASE (0x42000000) -- see PROT_DOMAIN_SLOTS")
    ASSERT(_bss_start - LINMAP_OFFSET <= 0x40200000,
           "the loaded kernel image outgrew the one executable 2 MiB block (KERNEL_IMAGE_BLOCK)")
    ASSERT(_childimg_end - LINMAP_OFFSET <= 0x42000000,
           ".images (root's image, the region table, the child images and the archive) overruns ROOT_LOAD_BASE (0x42000000)")
}
