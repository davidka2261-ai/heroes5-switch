/* sys/mman.h shim for Horizon.  There is no mmap; the guest memory backend
 * (switch/host/memory.c) implements file views through pread/pwrite.  The
 * Android host sources include this header for msync() only, which nx_compat
 * forwards to void_vm_flush(). */
#ifndef VOID_NX_SYS_MMAN_H
#define VOID_NX_SYS_MMAN_H

#include <stddef.h>
#include <sys/types.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PROT_NONE 0x0
#define PROT_READ 0x1
#define PROT_WRITE 0x2
#define PROT_EXEC 0x4

#define MAP_SHARED 0x01
#define MAP_PRIVATE 0x02
#define MAP_FIXED 0x10
#define MAP_ANONYMOUS 0x20
#define MAP_ANON MAP_ANONYMOUS
#define MAP_NORESERVE 0x4000

#define MS_ASYNC 1
#define MS_INVALIDATE 2
#define MS_SYNC 4

#define MAP_FAILED ((void *)-1)

int msync(void *address, size_t length, int flags);
void *mmap(void *address, size_t length, int prot, int flags, int fd, off_t offset);
int munmap(void *address, size_t length);
int mprotect(void *address, size_t length, int prot);

#ifdef __cplusplus
}
#endif

#endif
