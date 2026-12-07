// SOS Xtensa kernel HAL, native half: ESP32 board, call0.
//
// The special-register and linker-symbol leaves every Xtensa board shares are
// `hal/xtensa-common/kernel/sink.c`. This file is what is the ESP32's, and
// each function states why it is C:
//
//   * `kernel_fault` is C because it reports a trap the kernel took with
//     nothing compiled from Saw beneath it, so the report survives a broken
//     Saw side;
//   * `sos_ccompare0_write` is C because it is a special register.
//
// The interrupt matrix, TIMG0 and the UART are memory-mapped and driven from
// Saw in `lib.saw`. `boot.S` is the reset path.
//
// Built call0 with no FPU (`-windowed`, `-fp`, `-dfpaccel`), as the whole
// kernel is, so nothing here may reach a libgcc or ROM helper: those are
// windowed.

#include "../../xtensa-common/kernel/sink.h"

// ---- a trap the kernel took -----------------------------------------------
//
// C because: it reads the cause registers' values as `trap.S` captured them
// and writes the console with no Saw underneath it, so a kernel fault is
// reported even when the Saw side is what broke. `trap.S`'s `vec_fatal` calls
// it on a fresh kernel stack with the vector offset, EXCCAUSE, EPC1, EXCVADDR
// and DEPC. It prints one line and stops the machine with a failing status:
// 0x80 plus the vector's slot number, which is non-zero for every vector and
// fits the eight bits a host exit status keeps. On a board image the status
// goes nowhere and the line is the whole report: the machine then spins,
// with the watchdogs off, so the line stays the last thing on the console.
//
// Each byte waits for room in UART0's transmit FIFO first, as `lib.saw`'s
// console does, because a fault usually lands right after a burst of console
// lines that filled it, and a store to a full FIFO is dropped. The wait is
// bounded so that a UART which never drains cannot keep the report from
// ending in the halt. A byte leaves the FIFO every ten bit times, 87 us at
// the ROM's 115200 baud; a poll costs at least one CPU cycle, and the CPU
// never runs faster than 240 MHz, so `FAULT_POLLS_PER_BYTE` polls last at
// least 273 us, three byte times. A draining UART therefore always makes
// room within the bound, and a dead one costs the bound once per byte before
// the byte is stored anyway.
//
// The FIFO is written through the AHB alias of UART0's page and the status
// is read from the register page itself, as ESP-IDF does, which is the one
// pairing the part's FIFO takes without loss (`../ABI.md` §4).
//
// A console claim is ended after the line, not before it: the stop that ends
// it is Saw, and the line must not wait on it. `sos_fault_console_stop`
// (`lib.saw`) bounds the console's writes as this file's are, then has
// `kcore` disable the console's interrupt and write what it held back while
// the claim stood, so a claimant's stored bytes, then this line, then that
// count are the run's last output, and a UART that never drains still cannot
// keep the report from its halt.

#define UART0_FIFO              ((volatile u32 *)0x60000000u)
#define UART0_STATUS            ((volatile u32 *)0x3FF4001Cu)
#define UART_TXFIFO_CNT_SHIFT   16
#define UART_TXFIFO_CNT_MASK    0xFFu
#define UART_TX_FIFO_DEPTH      128u
#define FAULT_POLLS_PER_BYTE    (1u << 16)

static void fault_byte(u32 b) {
    for (u32 polls = 0; polls < FAULT_POLLS_PER_BYTE; polls++) {
        u32 cnt = (*UART0_STATUS >> UART_TXFIFO_CNT_SHIFT)
                  & UART_TXFIFO_CNT_MASK;
        if (cnt < UART_TX_FIFO_DEPTH) {
            break;
        }
    }
    *UART0_FIFO = b;
}

static void fault_str(const char *s) {
    while (*s) {
        fault_byte((unsigned char)*s++);
    }
}

static void fault_hex(u32 v) {
    for (int shift = 28; shift >= 0; shift -= 4) {
        u32 d = (v >> shift) & 0xF;
        fault_byte(d < 10 ? '0' + d : 'a' + d - 10);
    }
}

void sos_fault_console_stop(void);

void kernel_fault(u32 vector, u32 cause, u32 epc1, u32 vaddr, u32 depc)
    __attribute__((noreturn));

void kernel_fault(u32 vector, u32 cause, u32 epc1, u32 vaddr, u32 depc) {
    fault_str("SOS-E32: kernel fault vector=0x");
    fault_hex(vector);
    fault_str(" exccause=0x");
    fault_hex(cause);
    fault_str(" epc1=0x");
    fault_hex(epc1);
    fault_str(" excvaddr=0x");
    fault_hex(vaddr);
    fault_str(" depc=0x");
    fault_hex(depc);
    fault_str("\n");
    sos_fault_console_stop();
    sos_sim_exit_inline(0x80 | (vector >> 6));
    for (;;) {
    }
}

// ---- the tick comparator ----------------------------------------------------
//
// C because: a special register (reason 1). CCOMPARE0 raises CPU interrupt 6
// when CCOUNT equals it, and a write to it drops that interrupt's pending bit
// (`lib.saw`'s timer says why that matters).

void sos_ccompare0_write(u32 value) {
    __asm__ volatile("wsr %0, ccompare0\n rsync" :: "a"(value) : "memory");
}

// ---- the spurious claim's report --------------------------------------------
//
// C because: special registers (reason 1). The `spurious` profile key's report
// reads the comparator, INTENABLE and PS, and the harness that exercises the
// report raises a software interrupt through INTSET.

u32 sos_ccompare0_read(void) {
    u32 v;
    __asm__ volatile("rsr %0, ccompare0" : "=a"(v));
    return v;
}

u32 sos_intenable_read(void) {
    u32 v;
    __asm__ volatile("rsr %0, intenable" : "=a"(v));
    return v;
}

u32 sos_ps_read(void) {
    u32 v;
    __asm__ volatile("rsr %0, ps" : "=a"(v));
    return v;
}

void sos_intset_write(u32 mask) {
    __asm__ volatile("wsr %0, intset\n rsync" :: "a"(mask) : "memory");
}
