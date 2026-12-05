/* Nintendo Switch: the guest window is placed at run time (the kernel offers
 * no mmap, so the 2 GiB slice has to be found with virtmemFindAslr). Generated
 * code is compiled with -DVOID_GUEST_BASE=g_guest_base -include this header,
 * so every ADDR()/GPTR()/GVA() adds this variable instead of a constant.
 *
 * Upstream's own sources are left untouched; this header is only a build-time
 * substitution.  g_guest_base is assigned once by void_guest_reserve() before
 * any guest memory is touched.
 *
 * With H5_GUEST_BASE_REG the base lives in the callee-saved x28 instead of
 * memory.  AAPCS64 requires every function (libnx, Mesa, newlib) to preserve
 * x28, so the value survives all host calls, and ADDR() becomes a single add
 * instead of a GOT load plus an add.  Measured on game_0600.c: 11523 ARM
 * instructions instead of 12585.  New threads start with x28 = 0, so
 * nx_guest_base_enter() copies the value in before the thread can run guest
 * code (see nx_threads.c and void_machine_enter in threads.c). */
#pragma once

#include <stdint.h>

#if defined(__aarch64__) && defined(H5_GUEST_BASE_REG)
register uintptr_t g_guest_base asm("x28");
/* The value in memory, for code that runs outside the guest machine (msync)
 * and for threads that have not entered it yet. */
extern uintptr_t g_guest_base_mem;
static inline void nx_guest_base_enter(void) { g_guest_base = g_guest_base_mem; }
#elif defined(H5_HOST_LTO)
/* Host-only translation units for an LTO link.  A global register variable
 * cannot survive GCC's IR merge (lto1: "global register variable follows a
 * function definition"), so these read the same address from memory instead.
 * The generated guest code is not compiled with -flto and keeps x28, so the
 * hot path is unchanged; this branch exists only for the port's host layer. */
extern uintptr_t g_guest_base_mem;
#define g_guest_base g_guest_base_mem
static inline void nx_guest_base_enter(void) {}
#else
extern uintptr_t g_guest_base;
#define g_guest_base_mem g_guest_base
static inline void nx_guest_base_enter(void) {}
#endif

/* libgcov (linked in by -fprofile-generate) is prebuilt for a target whose
 * thread pointer register is tpidr_el0, so its __thread reads are
 *   mrs xN, tpidr_el0 ; ldr x?, [xN, #offset]
 * This program is built with -mtp=soft: the thread pointer is
 *   __aarch64_read_tp() = *(uintptr_t*)(tpidrro_el0 + 504)
 * (libnx keeps the SDK TLS in tpidrro_el0 and the C runtime's thread pointer
 * at offset 504 inside it).  Horizon leaves tpidr_el0 at 0, so the single
 * tpidr_el0 read in libgcov faults at address 0x508.  Copy the program's
 * thread pointer into tpidr_el0 so libgcov's hardware-TLS access sees the same
 * block (the linker assigns the same offsets regardless of -mtp).  Call once
 * per thread before any guest code runs. */
uintptr_t __aarch64_read_tp(void);
static inline void nx_set_tpidr_el0(void)
{
    uintptr_t tp = __aarch64_read_tp();
    __asm__ volatile("msr tpidr_el0, %0" : : "r"(tp) : "memory");
}
