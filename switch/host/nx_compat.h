/* Nintendo Switch (devkitA64 / newlib) compatibility layer for the Android
 * host sources.
 *
 * The upstream host is written against Bionic/musl: a few POSIX calls newlib
 * does not have, and a handful of Linux-only interfaces.  Instead of editing
 * upstream files, every host translation unit is compiled with
 *   -include switch/host/nx_compat.h
 * and the missing pieces live here (nx_compat.c) or in switch/host/include/.
 *
 * This header must stay self-contained and harmless for every host file.
 */
#ifndef VOID_NX_COMPAT_H
#define VOID_NX_COMPAT_H

/* Enable newlib's GNU surface (FNM_CASEFOLD, pthread_setname_np, ...) before
 * any system header is seen; this file is force-included first. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <errno.h>
#include <pthread.h>
#include <sys/types.h>
#include <sys/time.h>

#ifdef __cplusplus
extern "C" {
#endif

/* core.c: suppress the routine log (default on); VOID_LOG=1 re-enables it. */
void void_log_set_quiet(int quiet);

/* Writable file views (see host/memory.c): flushed when a guest handle closes. */
int void_vm_file_views_pending(void);
void void_vm_flush_all(void);

/* newlib only exposes UTIME_* for Cygwin/RTEMS. */
#ifndef UTIME_NOW
#define UTIME_NOW (-2L)
#endif
#ifndef UTIME_OMIT
#define UTIME_OMIT (-1L)
#endif

/* newlib hides ESHUTDOWN/GNU errno values behind __LINUX_ERRNO_EXTENSIONS__. */
#ifndef ESHUTDOWN
#define ESHUTDOWN 110
#endif

/* fnmatch.h only exposes this with __GNU_VISIBLE, which newlib may have
 * latched off before this header was force-included. */
#ifndef FNM_CASEFOLD
#define FNM_CASEFOLD 0x10
#endif

/* ------------------------------------------------------------- strings */
/* newlib declares this only with __GNU_VISIBLE; the host files are built
 * with it in some translation units and not others, so declare it always. */
char *strcasestr(const char *haystack, const char *needle);

/* --------------------------------------------------------------- time */
/* newlib has nanosleep() and clock_gettime(), but not clock_nanosleep(). */
int clock_nanosleep(clockid_t clockid, int flags, const struct timespec *requested,
                    struct timespec *remaining);

#ifndef CLOCK_THREAD_CPUTIME_ID
/* Only used for [perf] logging; wall time is close enough. */
#define CLOCK_THREAD_CPUTIME_ID CLOCK_MONOTONIC
#endif

/* ----------------------------------------------------------- scheduler */
/* threads.c only needs the affinity calls to compile; /sys/devices does not
 * exist on Horizon, so it never builds a mask and never calls them. */
#ifndef CPU_SETSIZE
#define CPU_SETSIZE 1024
typedef struct { unsigned long __bits[(CPU_SETSIZE + 8 * sizeof(unsigned long) - 1) /
                                      (8 * sizeof(unsigned long))]; } cpu_set_t;
#endif
#define CPU_ZERO(set) memset((set), 0, sizeof(cpu_set_t))
#define CPU_SET(cpu, set) \
    ((set)->__bits[(unsigned)(cpu) / (8 * sizeof(unsigned long))] |= \
     1ul << ((unsigned)(cpu) % (8 * sizeof(unsigned long))))
#define CPU_ISSET(cpu, set) \
    (((set)->__bits[(unsigned)(cpu) / (8 * sizeof(unsigned long))] >> \
      ((unsigned)(cpu) % (8 * sizeof(unsigned long)))) & 1ul)

int sched_setaffinity(pid_t pid, size_t size, const cpu_set_t *set);

/* The 0.9.1 host layer (threads.c, d3d9_thread.c) counts and reads affinity
 * masks; Android's bionic offers both, newlib does not. */
static inline int h5_cpu_count(const cpu_set_t *set)
{
    int n = 0;
    for (unsigned i = 0; i < sizeof(set->__bits) / sizeof(set->__bits[0]); ++i)
        n += __builtin_popcountl(set->__bits[i]);
    return n;
}
#define CPU_COUNT(set) h5_cpu_count((const cpu_set_t *)(set))
int sched_getaffinity(pid_t pid, size_t size, cpu_set_t *set);

#ifndef CLOCK_MONOTONIC_COARSE
#define CLOCK_MONOTONIC_COARSE CLOCK_MONOTONIC
#endif

/* ------------------------------------------------------------ process */
int getpriority(int which, id_t who);
int setpriority(int which, id_t who, int prio);
int prctl(int option, ...);
pid_t gettid(void);

#ifndef PRIO_PROCESS
#define PRIO_PROCESS 0
#endif
#ifndef PR_GET_NAME
#define PR_GET_NAME 16
#endif

/* eh.c uses the BSD _longjmp spelling for the same machine state; nx_prelude.h
 * (force-included first) maps it to longjmp(). */

/* --------------------------------------------------------------- socket */
/* network.c maps Windows' non-blocking accept path onto accept4(). */
struct sockaddr;
int accept4(int socket, struct sockaddr *address, unsigned int *address_len, int flags);
int pthread_setname_np(pthread_t thread, const char *name);
/* files.c calls msync() on a guest view; on Horizon there is no page cache
 * to order, so nx_compat.c forwards the range to the memory backend, which
 * writes shared writable views back to their file. */
int msync(void *address, size_t length, int flags);

#ifdef __cplusplus
}
#endif

#endif
