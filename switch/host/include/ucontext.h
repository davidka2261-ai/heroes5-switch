/* AArch64 ucontext for the fault logger in core.c.  Horizon homebrew does not
 * receive POSIX signals for hardware faults (Atmosphere's fatal handler does),
 * so this only has to let the logging path compile and read a context that is
 * never actually delivered.  Layout follows the Linux AArch64 one. */
#ifndef VOID_NX_UCONTEXT_H
#define VOID_NX_UCONTEXT_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint64_t fault_address;
    uint64_t regs[31];
    uint64_t sp;
    uint64_t pc;
    uint64_t pstate;
} mcontext_t;

typedef struct ucontext_t {
    unsigned long uc_flags;
    struct ucontext_t *uc_link;
    void *uc_stack_ss_sp;
    unsigned long uc_stack_ss_size;
    mcontext_t uc_mcontext;
} ucontext_t;

#ifdef __cplusplus
}
#endif

#endif
