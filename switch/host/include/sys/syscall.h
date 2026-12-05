/* Horizon has no syscalls and no <sys/syscall.h>.  The upstream render thread
 * and its diagnostics ask for SYS_gettid (to recognise "am I the render
 * thread" and to pin the submission thread).  A stable dummy id is enough:
 * there is one render thread per process and the value is only ever compared
 * with itself. */
#pragma once

#ifndef SYS_gettid
#define SYS_gettid 0
#endif

static inline long syscall(long number, ...)
{
    (void)number;
    return 1;
}
