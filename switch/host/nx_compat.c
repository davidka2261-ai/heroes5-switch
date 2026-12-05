/* Missing POSIX/Linux surface for the Android host sources on Horizon.
 * See nx_compat.h for why these exist. */
#define _GNU_SOURCE
#include "host.h"
#include "nx_compat.h"

#include <switch.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <errno.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <dlfcn.h>
#include <reent.h>

/* --------------------------------------------------------------- time */
int clock_nanosleep(clockid_t clockid, int flags, const struct timespec *requested,
                    struct timespec *remaining)
{
    if (!requested) return EINVAL;
    if (!(flags & TIMER_ABSTIME)) {
        struct timespec left = *requested;
        while (nanosleep(&left, &left) && errno == EINTR) {}
        if (remaining) *remaining = left;
        return 0;
    }
    /* Absolute deadline on the given clock; recompute the relative sleep. */
    struct timespec now;
    if (clock_gettime(clockid, &now)) return errno;
    int64_t ns = (int64_t)(requested->tv_sec - now.tv_sec) * 1000000000ll +
                 (int64_t)(requested->tv_nsec - now.tv_nsec);
    if (ns <= 0) return 0;
    struct timespec wait = { (time_t)(ns / 1000000000ll), (long)(ns % 1000000000ll) };
    while (nanosleep(&wait, &wait) && errno == EINTR) {}
    if (remaining) *remaining = wait;
    return 0;
}

/* ----------------------------------------------------------- scheduler */
/* Horizon's scheduler is not a Linux affinity one; the guest work runs on
 * whatever cores the kernel assigns.  threads.c only calls this when it
 * found /sys/devices/system/cpu entries, which never exist here. */
int sched_setaffinity(pid_t pid, size_t size, const cpu_set_t *set)
{
    (void)pid; (void)size; (void)set;
    return 0;
}

/* The application gets the process's core mask, cores 0..2 (0..3 as a title
 * override).  The side threads only use this to pick a core. */
int sched_getaffinity(pid_t pid, size_t size, cpu_set_t *set)
{
    (void)pid;
    u64 mask = 0;
    if (R_FAILED(svcGetInfo(&mask, InfoType_CoreMask, CUR_PROCESS_HANDLE, 0)) || !mask)
        mask = 0x7;
    if (!set) return 0;
    memset(set, 0, sizeof *set);
    for (unsigned c = 0; c < 8 * sizeof(mask) && c < CPU_SETSIZE; ++c)
        if (mask & (1ull << c)) CPU_SET(c, set);
    (void)size;
    return 0;
}

/* ------------------------------------------------------------ process */
int getpriority(int which, id_t who)
{
    (void)which; (void)who;
    return 0;
}

int setpriority(int which, id_t who, int prio)
{
    (void)which; (void)who; (void)prio;
    return 0;
}

int pthread_setname_np(pthread_t thread, const char *name)
{
    (void)thread; (void)name;
    return 0;
}

int prctl(int option, ...)
{
    (void)option;
    return 0;
}

pid_t gettid(void)
{
    /* svcGetThreadId is the kernel thread id, comparable across the process. */
    u64 id = 0;
    if (R_FAILED(svcGetThreadId(&id, threadGetCurHandle()))) return 0;
    return (pid_t)id;
}

/* --------------------------------------------------------------- socket */
int accept4(int socket, struct sockaddr *address, unsigned int *address_len, int flags)
{
    int fd = accept(socket, address, (socklen_t *)address_len);
    if (fd < 0) return fd;
    if (flags & SOCK_NONBLOCK) {
        int current = fcntl(fd, F_GETFL, 0);
        if (current >= 0) fcntl(fd, F_SETFL, current | O_NONBLOCK);
    }
#ifndef FD_CLOEXEC
#define FD_CLOEXEC 1
#endif
    if (flags & SOCK_CLOEXEC) fcntl(fd, F_SETFD, FD_CLOEXEC);
    return fd;
}

/* --------------------------------------------------- file-backed views */
void void_vm_flush(uint32_t address, uint32_t size);

int msync(void *address, size_t length, int flags)
{
    (void)flags;
    if (!address || !length || !g_guest_base_mem) return 0;
    uintptr_t base = (uintptr_t)g_guest_base_mem;
    uintptr_t at = (uintptr_t)address;
    if (at < base || at - base > 0xFFFFFFFFu) return 0;
    void_vm_flush((uint32_t)(at - base), (uint32_t)length);
    return 0;
}

/* --------------------------------------------------- positioned I/O */
/* newlib declares pread()/pwrite() (sys/unistd.h) but its devoptab layer
 * does not provide them.  Guest file views use them to copy windows in and
 * out, so emulate the pair with lseek()+read()/write().  A single lock keeps
 * a concurrent seek/read pair from interleaving; the game only uses a handful
 * of resource handles at a time. */
static pthread_mutex_t positioned_mutex = PTHREAD_MUTEX_INITIALIZER;

ssize_t pread(int fd, void *buffer, size_t count, off_t offset)
{
    ssize_t result = -1;
    pthread_mutex_lock(&positioned_mutex);
    off_t saved = lseek(fd, 0, SEEK_CUR);
    if (saved != (off_t)-1 && lseek(fd, offset, SEEK_SET) != (off_t)-1) {
        do {
            result = read(fd, buffer, count);
        } while (result < 0 && errno == EINTR);
        int error = errno;
        (void)lseek(fd, saved, SEEK_SET);
        errno = error;
    }
    pthread_mutex_unlock(&positioned_mutex);
    return result;
}

ssize_t pwrite(int fd, const void *buffer, size_t count, off_t offset)
{
    ssize_t result = -1;
    pthread_mutex_lock(&positioned_mutex);
    off_t saved = lseek(fd, 0, SEEK_CUR);
    if (saved != (off_t)-1 && lseek(fd, offset, SEEK_SET) != (off_t)-1) {
        do {
            result = write(fd, buffer, count);
        } while (result < 0 && errno == EINTR);
        int error = errno;
        (void)lseek(fd, saved, SEEK_SET);
        errno = error;
    }
    pthread_mutex_unlock(&positioned_mutex);
    return result;
}

/* files.c restores source timestamps after copying a file; Horizon's devoptab
 * has no futimens(), and the game never reads them back. */
int futimens(int fd, const struct timespec times[2])
{
    (void)fd; (void)times;
    return 0;
}

/* ------------------------------------------------------------ sysinfo */
/* Horizon runs application code on three of the four Cortex-A57 cores (the
 * system reserves one) and the kernel page size is 4 KiB. */
long sysconf(int name)
{
    switch (name) {
    case _SC_PAGESIZE:
        return 4096;
    case _SC_NPROCESSORS_CONF:
    case _SC_NPROCESSORS_ONLN:
        return 3;
    default:
        errno = EINVAL;
        return -1;
    }
}

/* core.c symbolises host frames as module+offset; a single static NRO has no
 * dynamic symbol table, so report "no information" and keep the plain pc. */
int dladdr(const void *address, Dl_info *info)
{
    (void)address; (void)info;
    return 0;
}

/* ------------------------------------------------------------ entropy */
/* newlib's getentropy() forwards to this libgloss hook, which devkitA64 does
 * not provide; libnx seeds a ChaCha generator from the OS. */
int _getentropy_r(struct _reent *reent, void *buffer, size_t length)
{
    (void)reent;
    if (length > 256) {
        errno = EIO;
        return -1;
    }
    randomGet(buffer, length);
    return 0;
}


#include <dirent.h>
#include <malloc.h>

/* --------------------------------------------------- POSIX odds and ends */
/* newlib declares these but devkitA64's libc does not export them; the 0.9.1
 * host layer uses them for its shader cache and the render thread's ring.
 * Horizon has a single namespace, so the dirfd variants fold into the plain
 * calls. */
int dirfd(DIR *dir)
{
    (void)dir;
    return -1;
}

int fstatat(int fd, const char *path, struct stat *st, int flags)
{
    (void)fd; (void)flags;
    return stat(path, st);
}

int unlinkat(int fd, const char *path, int flags)
{
    (void)fd;
    if (flags & 0x200) return rmdir(path);     /* AT_REMOVEDIR */
    return unlink(path);
}

int posix_memalign(void **memptr, size_t alignment, size_t size)
{
    void *p;
    if (!memptr || (alignment % sizeof(void *)) != 0 || (alignment & (alignment - 1)))
        return EINVAL;
    p = memalign(alignment, size);
    if (!p) return ENOMEM;
    *memptr = p;
    return 0;
}
