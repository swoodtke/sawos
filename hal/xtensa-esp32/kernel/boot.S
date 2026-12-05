/* SOS boot: Xtensa LX6, ESP32 board.
 *
 * The core's half, the vectors, the trap entry, the restore path, the window
 * handlers, the windowed-call stub and the FP save and load, is
 * `hal/xtensa-common/kernel/trap.S`, linked beside this file; its `_start`
 * halves are `xt_start_windows` and `xt_start_enter`
 * (`hal/xtensa-common/kernel/start.inc`). What this file owns is the ESP32's:
 *   1. The entry the ROM's loader calls. The mask ROM reads an esptool image
 *      from flash 0x1000, copies its RAM segments to where they are linked
 *      (the vectors, the trap path and this file's code in IRAM, `.data` in
 *      DRAM) and `callx8`s the header's entry (../ABI.md §1). Nothing is
 *      mapped at that point but the ROM's own cache, so everything here runs
 *      from IRAM and touches no flash window until the map is made.
 *   2. The watchdogs the ROM leaves running, switched off.
 *   3. The flash map, for both CPUs: every MMU entry invalid, then flash 0
 *      mapped at the base of the data window and of the instruction window,
 *      both buses opened and both caches enabled (../ABI.md §2).
 *   4. `_start`: leave the ROM's register window, clear `CPENABLE`, zero
 *      `.bss`, point `VECBASE` at the table and call the Saw `kmain`. The
 *      ROM loaded the vectors and `.data` itself, so nothing is copied.
 *
 * Every `l32r` loads a literal from below it, so the section's literals are
 * declared at its head and `esp32.ld` lists `.literal.start` ahead of
 * `.text.start`. Every literal that names a symbol names a global one: a
 * literal naming a local label of a named section is resolved to the
 * section's start by the integrated assembler's relocation.
 *
 * IRAM takes word accesses only on the part, so no byte of this section is
 * read as a byte; the one string lives in `.data`.
 */

#include "../../xtensa-common/kernel/start.inc"

    /* The watchdogs the ROM leaves, and their write-protect key. */
    .equ WDT_WKEY,              0x50D83AA1
    .equ TIMG0_BASE,            0x3FF5F000
    .equ TIMG0_WDTCONFIG0,      0x48
    .equ TIMG0_WDTWPROTECT,     0x64
    .equ RTC_BASE,              0x3FF48000
    .equ RTC_WDTCONFIG0,        0x8C
    .equ RTC_WDTWPROTECT,       0xA4

    /* The cache controller and the MMU tables, DPORT's. */
    .equ DPORT_BASE,            0x3FF00000
    .equ PRO_CACHE_CTRL1,       0x44
    .equ APP_CACHE_CTRL1,       0x5C
    .equ MMU_PRO,               0x3FF10000
    .equ MMU_APP,               0x3FF12000
    .equ MMU_ENTRIES,           256
    .equ MMU_INVALID,           0x100
    /* The mask that opens IRAM0 (bit 0, the instruction window from
     * 0x400D_0000) and DROM0 (bit 4, the data window from 0x3F40_0000) in a
     * CACHE_CTRL1 word: a set bit keeps its region from the cache. */
    .equ CACHE_MASK_OPEN,       0xFFFFFFEE

    /* The windows' pages: a page is 64 KiB (the ROM's `psize`, in KiB); the
     * data window holds 64 pages of flash and the instruction window 51 (the
     * rest of its 64 are the ROM's and the SRAM's addresses). Both begin at
     * flash 0. */
    .equ DROM_VADDR,            0x3F400000
    .equ IROM_VADDR,            0x400D0000
    .equ DROM_PAGES,            64
    .equ IROM_PAGES,            51
    .equ MMU_PAGE_KIB,      64

    /* The ROM's cache routines (esp32.rom.ld), windowed. */
    .equ ROM_CACHE_READ_DISABLE, 0x40009AB8
    .equ ROM_CACHE_FLUSH,        0x40009A14
    .equ ROM_CACHE_READ_ENABLE,  0x40009A84
    .equ ROM_CACHE_FLASH_MMU_SET, 0x400095E0

    /* UART0: the FIFO through the AHB alias, the status where it is read. */
    .equ UART0_FIFO,            0x60000000
    .equ UART0_STATUS,          0x3FF4001C
    .equ UART_TXFIFO_FULL,      127

    .section .text.start, "ax"
    .literal .Lbss_start, _bss_start
    .literal .Lbss_end, _bss_end
    .literal .Lvecbase, _vector_base
    .literal .Lstack, _stack_top
    .literal .Lkmain, kmain
    .literal .Ltimg0, TIMG0_BASE
    .literal .Lrtc, RTC_BASE
    .literal .Lwdt_key, WDT_WKEY
    .literal .Ldport, DPORT_BASE
    .literal .Lmmu_pro, MMU_PRO
    .literal .Lmmu_app, MMU_APP
    .literal .Lcache_mask, CACHE_MASK_OPEN
    .literal .Ldrom, DROM_VADDR
    .literal .Lirom, IROM_VADDR
    .literal .Lrom_read_disable, ROM_CACHE_READ_DISABLE
    .literal .Lrom_flush, ROM_CACHE_FLUSH
    .literal .Lrom_read_enable, ROM_CACHE_READ_ENABLE
    .literal .Lrom_mmu_set, ROM_CACHE_FLASH_MMU_SET
    .literal .Luart_fifo, UART0_FIFO
    .literal .Luart_status, UART0_STATUS
    .literal .Lmap_failed, sos_map_failed_line
    .align  4
    .global _entry
_entry:
    entry   a1, 48

    /* The watchdogs the ROM leaves on after a flash boot: TIMG0's and the
     * RTC's, each unlocked with its key for the one write and locked again.
     * The ESP32 has no super watchdog. */
    l32r    a3, .Lwdt_key
    l32r    a4, .Ltimg0
    l32r    a5, .Lrtc
    movi    a6, 0
    memw
    s32i    a3, a4, TIMG0_WDTWPROTECT
    memw
    s32i    a6, a4, TIMG0_WDTCONFIG0
    memw
    s32i    a6, a4, TIMG0_WDTWPROTECT
    memw
    s32i    a3, a5, RTC_WDTWPROTECT
    memw
    s32i    a6, a5, RTC_WDTCONFIG0
    memw
    s32i    a6, a5, RTC_WDTWPROTECT
    memw

    /* The flash map. Both caches off and flushed, then every entry of both
     * tables invalid. a2 to a7 survive a windowed call; a8 and up do not. */
    movi    a10, 0
    l32r    a8, .Lrom_read_disable
    callx8  a8
    movi    a10, 1
    l32r    a8, .Lrom_read_disable
    callx8  a8
    movi    a10, 0
    l32r    a8, .Lrom_flush
    callx8  a8

    l32r    a3, .Lmmu_pro
    l32r    a4, .Lmmu_app
    movi    a5, MMU_ENTRIES
    movi    a6, MMU_INVALID
1:  s32i    a6, a3, 0
    s32i    a6, a4, 0
    addi    a3, a3, 4
    addi    a4, a4, 4
    addi    a5, a5, -1
    bnez    a5, 1b
    memw

    /* `cache_flash_mmu_set(cpu, 0, vaddr, 0, 64, pages)`: flash 0 at the
     * base of each window, for CPU 0 and then CPU 1. Each answers 0; a2
     * collects the answers, so any other leaves it non-zero. */
    movi    a2, 0
    movi    a7, 0
2:  mov     a10, a7
    movi    a11, 0
    l32r    a12, .Ldrom
    movi    a13, 0
    movi    a14, MMU_PAGE_KIB
    movi    a15, DROM_PAGES
    l32r    a8, .Lrom_mmu_set
    callx8  a8
    or      a2, a2, a10
    mov     a10, a7
    movi    a11, 0
    l32r    a12, .Lirom
    movi    a13, 0
    movi    a14, MMU_PAGE_KIB
    movi    a15, IROM_PAGES
    l32r    a8, .Lrom_mmu_set
    callx8  a8
    or      a2, a2, a10
    addi    a7, a7, 1
    movi    a3, 2
    bltu    a7, a3, 2b
    bnez    a2, map_failed

    /* Open IRAM0 and DROM0 on both CPUs' buses, enable CPU 0's cache, then
     * flush and enable CPU 1's, which is still held in reset. */
    l32r    a3, .Ldport
    l32r    a4, .Lcache_mask
    l32i    a5, a3, PRO_CACHE_CTRL1
    and     a5, a5, a4
    s32i    a5, a3, PRO_CACHE_CTRL1
    l32i    a5, a3, APP_CACHE_CTRL1
    and     a5, a5, a4
    s32i    a5, a3, APP_CACHE_CTRL1
    memw
    movi    a10, 0
    l32r    a8, .Lrom_read_enable
    callx8  a8
    movi    a10, 1
    l32r    a8, .Lrom_flush
    callx8  a8
    movi    a10, 1
    l32r    a8, .Lrom_read_enable
    callx8  a8

    /* The flash windows read from here. The rest is the core's `_start`. */
    .global _start
_start:
    xt_start_windows
    xt_start_enter

/* A map call answered non-zero: say so on UART0, a byte at a time behind the
 * FIFO's room, and stop. The kernel's console is not up, and the ROM's own
 * banner may still be draining. */
map_failed:
    l32r    a3, .Lmap_failed
    l32r    a4, .Luart_fifo
    l32r    a5, .Luart_status
    movi    a8, UART_TXFIFO_FULL
5:  l8ui    a6, a3, 0
    beqz    a6, 7f
6:  memw
    l32i    a7, a5, 0
    extui   a7, a7, 16, 8
    bgeu    a7, a8, 6b
    s32i    a6, a4, 0
    addi    a3, a3, 1
    j       5b
7:  j       7b

    /* The line is in DRAM, which the ROM's loader filled: a byte of IRAM is
     * not readable as one, and the flash is not mapped when it is read. */
    .section .data.sos_map_failed, "aw"
    .global sos_map_failed_line
sos_map_failed_line:
    .asciz  "SOS-E32: flash map failed\n"
