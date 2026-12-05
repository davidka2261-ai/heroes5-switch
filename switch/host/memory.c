/* Nintendo Switch guest memory backend.
 *
 * Android gets the 4 GiB guest window from one MAP_NORESERVE mmap and commits
 * pages with mprotect; Horizon has no mmap and no mprotect, and the physical
 * pages of the process heap are allocated eagerly by svcSetHeapSize.  So the
 * window here is composed of 4 MiB buckets:
 *
 *   - void_guest_reserve() finds one free 2 GiB slice of the ASLR (alias-code)
 *     region with virtmemFindAslr() and reserves it with virtmemAddReservation().
 *     Transfer memory may only be mapped inside that region and must not touch
 *     the heap, alias or shadow-stack regions; virtmemFindAslr() checks all of
 *     this with svcQueryMemory(), so the slice really is free VA.
 *   - A guest commit maps the buckets it covers: malloc a 4 MiB block, wrap it
 *     in a transfer memory and svcMapTransferMemory() it at g_guest_base + off.
 *     Buckets are mapped whole; physical memory is only allocated for them when
 *     the guest commits something inside them.
 *   - A guest decommit unmaps and frees the buckets that no longer hold any
 *     committed page, and zeroes the pages that stay behind (Windows promises
 *     zeroed pages on the next commit).
 *   - The window base is a run-time value, so the build uses
 *     -DVOID_GUEST_BASE=g_guest_base -include switch/host/guest_base.h.
 *
 * Win32 per-page protections are bookkeeping: all mapped buckets are RW in the
 * page table.  svcSetMemoryPermission() is attempted but a failure is ignored,
 * which only makes the port more permissive, never less correct.
 *
 * File views are copied in (there are no file-backed pages); writable shared
 * views are written back on flush and on unmap. */
#define _GNU_SOURCE
#include "host.h"
#include <stdio.h>
#include <errno.h>
#include <unistd.h>
#include <switch.h>

uintptr_t g_guest_base_mem;   /* H5_GUEST_BASE_REG: the value, x28 holds the fast copy */

/* The loader hands libnx a heap override covering the whole process memory
 * block, and libnx commits all of it; a resize from here is not allowed, so
 * nothing is attempted.  See the guest-window comment below for how the
 * transfer memory budget is kept inside the kernel's slab instead. */

#define PAGES (1u << 20)               /* 4 GiB / 4 KiB */
#define GRANULES (1u << 16)            /* 4 GiB / 64 KiB */

#define WINDOW_SIZE   0x80000000u      /* the guest user space is 2 GiB */
/* 16 MiB buckets.  Each mapped bucket is one transfer memory object and the
 * kernel keeps a fixed slab of them: with 4 MiB buckets a city load reached
 * ~230 objects and svcCreateTransferMemory started answering OutOfResource
 * (0xCE01), which is what crashed the guest.  A 2 GiB window is 128 buckets
 * this way, far below that slab, and the engine's commits are contiguous
 * enough that the coarser granularity costs little. */
#define BUCKET_SHIFT  24
#define BUCKET_SIZE   (1u << BUCKET_SHIFT)
#define BUCKETS       (WINDOW_SIZE >> BUCKET_SHIFT)      /* 128 */
#define PAGES_PER_BUCKET (BUCKET_SIZE / GUEST_PAGE)      /* 4096 */

enum { ST_FREE = 0, ST_RESERVE = 1, ST_COMMIT = 2 };
#define MEM_COMMIT_ 0x1000u
#define MEM_RESERVE_ 0x2000u
#define MEM_DECOMMIT_ 0x4000u
#define MEM_RELEASE_ 0x8000u
#define MEM_TOP_DOWN_ 0x100000u
#define MEM_PRIVATE_ 0x20000u
#define MEM_IMAGE_ 0x1000000u

#define PAGE_NOACCESS_ 0x01u
#define PAGE_READONLY_ 0x02u
#define PAGE_READWRITE_ 0x04u
#define PAGE_WRITECOPY_ 0x08u
#define PAGE_EXECUTE_ 0x10u
#define PAGE_EXECUTE_READ_ 0x20u
#define PAGE_EXECUTE_READWRITE_ 0x40u
#define PAGE_EXECUTE_WRITECOPY_ 0x80u
#define PAGE_GUARD_ 0x100u

static uint8_t page_state[PAGES];
static uint16_t page_protect[PAGES];   /* Win32 PAGE_* of committed pages */
static uint32_t page_alloc[PAGES];     /* allocation base (VA >> 12), 0 if free */
static uint16_t alloc_protect[PAGES];  /* initial protection, valid at the base */
static uint8_t granule_used[GRANULES];
static pthread_mutex_t vm_lock = PTHREAD_MUTEX_INITIALIZER;

/* One 4 MiB guest bucket, when mapped.  The source block has to stay alive and
 * the transfer-memory handle has to stay open until the mapping is gone. */
static uint8_t *bucket_raw[BUCKETS];
static Handle bucket_handle[BUCKETS];

/* memory.c: the process's resource limits, reported at start and on failure. */
static Handle memory_limit_handle(void);
static void report_memory_limit(Handle limit, const char *why);

/* File-backed guest ranges (MapViewOfFile without the small read-only path). */
#define MAX_FILEMAPS 64
typedef struct {
    uint32_t va, size;
    int fd;              /* owned dup */
    uint64_t offset;
    int writable, shared;
} filemap_t;
/* Set by main_nx.c: logs big file-view write-backs (save diagnosis). */
extern int void_file_trace;
static filemap_t filemaps[MAX_FILEMAPS];
static void filemap_write_back(filemap_t *m, uint32_t address, uint32_t size);

/* A zero-initialised slot has fd == 0, which is a *valid* descriptor, so the
 * "is this slot free" test (fd < 0) never matched and no view was ever
 * registered -- writable views were then never written back to their file
 * (Heroes V saves stayed as whatever unused SD clusters held). */
__attribute__((constructor)) static void filemaps_reset(void)
{
    for (int i = 0; i < MAX_FILEMAPS; ++i) filemaps[i].fd = -1;
}

static VirtmemReservation *window_reservation;

/* ---------------------------------------------------------- the window */

/* svcMapTransferMemory wants a 4 KiB-aligned source and a 4 KiB-aligned
 * destination; buckets are whole 4 MiB blocks so the destination is aligned
 * whenever g_guest_base is. */
static uint32_t bucket_address(uint32_t index)
{
    return index << BUCKET_SHIFT;
}

static void bucket_release(uint32_t index)
{
    if (bucket_handle[index] == INVALID_HANDLE) return;
    void *dst = (void *)(g_guest_base + bucket_address(index));
    Result rc = svcUnmapTransferMemory(bucket_handle[index], dst, BUCKET_SIZE);
    if (R_FAILED(rc)) void_log("[void] unmap bucket %u rc=0x%x", index, (unsigned)rc);
    svcCloseHandle(bucket_handle[index]);
    bucket_handle[index] = INVALID_HANDLE;
    free(bucket_raw[index]);
    bucket_raw[index] = NULL;
}

static int bucket_acquire(uint32_t index)
{
    if (bucket_handle[index] != INVALID_HANDLE) return 1;
    uint8_t *raw = (uint8_t *)malloc(BUCKET_SIZE + GUEST_PAGE);
    if (!raw) return 0;
    uint8_t *host = (uint8_t *)(((uintptr_t)raw + GUEST_PAGE - 1) & ~(uintptr_t)(GUEST_PAGE - 1));
    memset(host, 0, BUCKET_SIZE);

    Handle h = INVALID_HANDLE;
    Result rc = svcCreateTransferMemory(&h, host, BUCKET_SIZE, Perm_Rw);
    if (R_FAILED(rc)) {
        void_log("[void] bucket %u: svcCreateTransferMemory rc=0x%x", index, (unsigned)rc);
        Handle limit = memory_limit_handle();
        report_memory_limit(limit, "at bucket failure");
        if (limit != INVALID_HANDLE) svcCloseHandle(limit);
        free(raw);
        return 0;
    }
    void *dst = (void *)(g_guest_base + bucket_address(index));
    rc = svcMapTransferMemory(h, dst, BUCKET_SIZE, Perm_Rw);
    if (R_FAILED(rc)) {
        void_log("[void] bucket %u: svcMapTransferMemory @%p rc=0x%x", index, dst, (unsigned)rc);
        svcCloseHandle(h);
        free(raw);
        return 0;
    }
    bucket_raw[index] = raw;
    bucket_handle[index] = h;
    return 1;
}

/* Horizon's resource limits give a process only a handful of transfer
 * memories by default (16 for an application).  The guest window needs one
 * per mapped 4 MiB bucket, so raise the count limit of this process through
 * the public syscall.  This only edits our own resource limit object; neither
 * the loader nor any system file is involved.
 *
 * The count is not the only limit: each transfer memory is also charged to
 * LimitableResource_Memory ("how much memory a process may map").  When the
 * guest reaches a city it commits most of a gigabyte, and bucket creation then
 * fails with KernelError_ResourceExhausted (0xCE01).  The value is reported
 * here and raised when the object allows it. */
static Handle memory_limit_handle(void)
{
    u64 raw = 0;
    if (R_FAILED(svcGetInfo(&raw, InfoType_ResourceLimit, INVALID_HANDLE, 0))) return INVALID_HANDLE;
    return (Handle)raw;
}

static void report_memory_limit(Handle limit, const char *why)
{
    static int logged_startup;
    if (!limit || limit == INVALID_HANDLE) return;
    u64 total = 0, used = 0;
    svcGetInfo(&total, InfoType_TotalMemorySize, CUR_PROCESS_HANDLE, 0);
    svcGetInfo(&used, InfoType_UsedMemorySize, CUR_PROCESS_HANDLE, 0);
    s64 mem_limit = -1, mem_used = -1;
    svcGetResourceLimitLimitValue(&mem_limit, limit, LimitableResource_Memory);
    svcGetResourceLimitCurrentValue(&mem_used, limit, LimitableResource_Memory);
    if (why || !logged_startup) {
        logged_startup = 1;
        void_log("[void] memory %s: process %llu/%llu MiB, limit %lld/%lld MiB",
                 why ? why : "at start",
                 (unsigned long long)(used >> 20), (unsigned long long)(total >> 20),
                 (long long)(mem_used >> 20), (long long)(mem_limit >> 20));
    }
}

static void lift_transfer_memory_limit(void)
{
    Handle limit = memory_limit_handle();
    if (limit == INVALID_HANDLE) {
        void_log("[void] transfer memory limit: no resource limit handle");
        return;
    }
    s64 before = -1, in_use = -1;
    svcGetResourceLimitLimitValue(&before, limit, LimitableResource_TransferMemories);
    svcGetResourceLimitCurrentValue(&in_use, limit, LimitableResource_TransferMemories);
    const s64 wanted = (s64)BUCKETS + 32;
    Result raised = 0;
    if (before < wanted)
        raised = svcSetResourceLimitLimitValue(limit, LimitableResource_TransferMemories, (u64)wanted);
    s64 after = -1;
    svcGetResourceLimitLimitValue(&after, limit, LimitableResource_TransferMemories);
    void_log("[void] transfer memory limit %lld (in use %lld) -> %lld%s rc=0x%x",
             (long long)before, (long long)in_use, (long long)after,
             before < wanted ? " (raised)" : "", (unsigned)raised);

    report_memory_limit(limit, NULL);
    /* The whole 2 GiB window plus a little headroom for the host side.  A
     * refusal is normal on a locked-down process (the limit object is
     * read-only for us); the log then says how much room is left. */
    s64 mem_before = -1;
    svcGetResourceLimitLimitValue(&mem_before, limit, LimitableResource_Memory);
    const s64 mem_wanted = (s64)WINDOW_SIZE + (256 << 20);
    if (mem_before > 0 && mem_before < mem_wanted) {
        Result rc = svcSetResourceLimitLimitValue(limit, LimitableResource_Memory, (u64)mem_wanted);
        s64 mem_after = -1;
        svcGetResourceLimitLimitValue(&mem_after, limit, LimitableResource_Memory);
        void_log("[void] memory limit %lld MiB -> %lld MiB (wanted %lld MiB) rc=0x%x",
                 (long long)(mem_before >> 20), (long long)(mem_after >> 20),
                 (long long)(mem_wanted >> 20), (unsigned)rc);
    }
    svcCloseHandle(limit);
}

int void_guest_reserve(void)
{
    lift_transfer_memory_limit();

    virtmemLock();
    void *base = virtmemFindAslr(WINDOW_SIZE, 0);
    if (base) window_reservation = virtmemAddReservation(base, WINDOW_SIZE);
    virtmemUnlock();
    if (!base) {
        void_log("[void] no free 2 GiB slice in the ASLR region");
        return 0;
    }
    g_guest_base = (uintptr_t)base;
    g_guest_base_mem = (uintptr_t)base;
    if (!window_reservation) {
        void_log("[void] guest window reservation failed");
        return 0;
    }

    /* Null guard: the first 64 KiB are never allocatable, as on Windows. */
    granule_used[0] = 1;
    /* Synthetic thunk VAs: reserved, never accessible. */
    for (uint32_t g = GUEST_THUNK_BASE >> 16; g < (GUEST_THUNK_LIMIT >> 16); ++g) granule_used[g] = 1;
    /* Everything above the user top stays unavailable. */
    for (uint32_t g = GUEST_USER_TOP >> 16; g < GRANULES; ++g) granule_used[g] = 1;

    void_log("[void] guest window %p..%p reserved (2 GiB, %u x %u MiB transfer-memory buckets)",
             (void *)g_guest_base, (void *)(g_guest_base + WINDOW_SIZE), (unsigned)BUCKETS,
             (unsigned)(BUCKET_SIZE >> 20));
    return 1;
}

/* ------------------------------------------------------------ tracking */

static int host_prot(uint32_t protect)
{
    if (protect & PAGE_GUARD_) return 0;
    switch (protect & 0xFFu) {
    case PAGE_NOACCESS_: return 0;
    case PAGE_READONLY_: case PAGE_EXECUTE_: case PAGE_EXECUTE_READ_: return 1;
    default: return 3;
    }
}

static int valid_protect(uint32_t protect)
{
    switch (protect & ~PAGE_GUARD_ & 0xFFFu) {
    case PAGE_NOACCESS_: case PAGE_READONLY_: case PAGE_READWRITE_: case PAGE_WRITECOPY_:
    case PAGE_EXECUTE_: case PAGE_EXECUTE_READ_: case PAGE_EXECUTE_READWRITE_: case PAGE_EXECUTE_WRITECOPY_:
        return 1;
    default:
        return 0;
    }
}

static uint32_t find_free(uint32_t size, int top_down)
{
    uint32_t need = (size + GUEST_GRANULARITY - 1) / GUEST_GRANULARITY;
    if (!need) return 0;
    uint32_t limit = GUEST_USER_TOP >> 16;
    if (top_down) {
        uint32_t run = 0;
        for (uint32_t g = limit; g-- > 1;) {
            run = granule_used[g] ? 0 : run + 1;
            if (run == need) return g << 16;
        }
    } else {
        uint32_t run = 0;
        for (uint32_t g = 1; g < limit; ++g) {
            run = granule_used[g] ? 0 : run + 1;
            if (run == need) return (g - need + 1) << 16;
        }
    }
    return 0;
}

static void set_pages(uint32_t first, uint32_t count, uint8_t state, uint16_t protect, uint32_t base_page)
{
    for (uint32_t p = first; p < first + count; ++p) {
        page_state[p] = state;
        page_protect[p] = protect;
        page_alloc[p] = base_page;
    }
}

/* Best effort only: the window is always mapped RW. */
static void set_perm(uint32_t address, uint32_t size, uint32_t protect)
{
    if (!size) return;
    Permission p;
    switch (host_prot(protect)) {
    case 0: p = Perm_None; break;
    case 1: p = Perm_R; break;
    default: p = Perm_Rw; break;
    }
    Result rc = svcSetMemoryPermission((void *)(g_guest_base + address), size, p);
    if (R_FAILED(rc))
        VLOG("[void] svcSetMemoryPermission(%08X+%08X, %d) rc=0x%x", address, size,
             (int)protect, (unsigned)rc);
}

/* Maps every bucket the range touches, zeroing the pages that were not
 * committed before (the transfer-memory blocks of fresh buckets are already
 * zero).  Caller holds vm_lock. */
static int commit_range(uint32_t address, uint32_t size, uint32_t protect)
{
    if (!size) return 1;
    uint32_t first_page = address >> 12;
    uint32_t last_page = (uint32_t)(((uint64_t)address + size - 1) >> 12);
    uint32_t first_bucket = first_page / PAGES_PER_BUCKET;
    uint32_t last_bucket = last_page / PAGES_PER_BUCKET;

    for (uint32_t b = first_bucket; b <= last_bucket; ++b) {
        int existed = bucket_handle[b] != INVALID_HANDLE;
        if (!bucket_acquire(b)) return 0;
        if (!existed) continue;
        uint32_t p0 = b * PAGES_PER_BUCKET;
        uint32_t p1 = p0 + PAGES_PER_BUCKET - 1;
        if (p0 < first_page) p0 = first_page;
        if (p1 > last_page) p1 = last_page;
        for (uint32_t p = p0; p <= p1; ++p) {
            if (page_state[p] != ST_COMMIT) {
                uint8_t *dst = (uint8_t *)GPTR(p << 12);
                memset(dst, 0, GUEST_PAGE);
            }
        }
    }
    /* Win32: the protection of a committed range is set on every commit. */
    set_perm(address, size, protect);
    return 1;
}

/* Decommits the guest pages [first, last].  Caller holds vm_lock and updates
 * the guest map afterwards. */
static void decommit_range(uint32_t first, uint32_t last)
{
    uint32_t first_bucket = first / PAGES_PER_BUCKET;
    uint32_t last_bucket = last / PAGES_PER_BUCKET;
    for (uint32_t b = first_bucket; b <= last_bucket; ++b) {
        int keep = 0;
        for (uint32_t q = b * PAGES_PER_BUCKET, end = q + PAGES_PER_BUCKET; q < end; ++q) {
            if ((q < first || q > last) && page_state[q] == ST_COMMIT) { keep = 1; break; }
        }
        if (!keep) { bucket_release(b); continue; }
        uint32_t p0 = b * PAGES_PER_BUCKET, p1 = p0 + PAGES_PER_BUCKET - 1;
        if (p0 < first) p0 = first;
        if (p1 > last) p1 = last;
        for (uint32_t p = p0; p <= p1; ++p) {
            if (page_state[p] == ST_COMMIT) memset(GPTR(p << 12), 0, GUEST_PAGE);
        }
    }
}

/* Drops buckets in [first_page, last_page] that hold no committed page any
 * more.  Caller holds vm_lock, states are already updated. */
static void bucket_trim(uint32_t first_page, uint32_t last_page)
{
    uint32_t first_bucket = first_page / PAGES_PER_BUCKET;
    uint32_t last_bucket = last_page / PAGES_PER_BUCKET;
    for (uint32_t b = first_bucket; b <= last_bucket; ++b) {
        int keep = 0;
        for (uint32_t q = b * PAGES_PER_BUCKET, end = q + PAGES_PER_BUCKET; q < end; ++q)
            if (page_state[q] == ST_COMMIT) { keep = 1; break; }
        if (!keep) bucket_release(b);
    }
}

/* Reserve [address, address+size) as one allocation. Caller holds vm_lock. */
static int reserve_exact(uint32_t address, uint32_t size, uint32_t protect)
{
    uint32_t g0 = address >> 16, g1 = (uint32_t)(((uint64_t)address + size + GUEST_GRANULARITY - 1) >> 16);
    if ((address & (GUEST_GRANULARITY - 1)) || g1 > (GUEST_USER_TOP >> 16) || g1 <= g0) return 0;
    for (uint32_t g = g0; g < g1; ++g) if (granule_used[g]) return 0;
    for (uint32_t g = g0; g < g1; ++g) granule_used[g] = 1;
    uint32_t pages = (size + GUEST_PAGE - 1) / GUEST_PAGE;
    set_pages(address >> 12, pages, ST_RESERVE, 0, address >> 12);
    alloc_protect[address >> 12] = (uint16_t)protect;
    return 1;
}

uint32_t void_vm_alloc(uint32_t address, uint32_t size, uint32_t type, uint32_t protect)
{
    if (!size || !(type & (MEM_COMMIT_ | MEM_RESERVE_)) || !valid_protect(protect)) {
        void_set_last_error(ERROR_INVALID_PARAMETER_);
        return 0;
    }
    pthread_mutex_lock(&vm_lock);
    uint32_t result = 0;
    if (type & MEM_RESERVE_) {
        uint32_t base = address & ~(GUEST_GRANULARITY - 1);
        uint32_t span = (uint32_t)((((uint64_t)address + size + GUEST_PAGE - 1) & ~(uint64_t)(GUEST_PAGE - 1)) - base);
        if (!address) {
            span = (size + GUEST_PAGE - 1) & ~(GUEST_PAGE - 1);
            base = find_free(span, (type & MEM_TOP_DOWN_) != 0);
            if (!base) { pthread_mutex_unlock(&vm_lock); void_set_last_error(ERROR_NOT_ENOUGH_MEMORY_); return 0; }
        }
        if (!reserve_exact(base, span, protect)) {
            pthread_mutex_unlock(&vm_lock);
            void_set_last_error(ERROR_INVALID_ADDRESS_);
            return 0;
        }
        if (type & MEM_COMMIT_) {
            if (!commit_range(base, span, protect)) { pthread_mutex_unlock(&vm_lock); return 0; }
            set_pages(base >> 12, span >> 12, ST_COMMIT, (uint16_t)protect, base >> 12);
        }
        result = address ? address & ~(GUEST_PAGE - 1) : base;
        if (!address) result = base;
        else result = base;
    } else {
        /* Commit inside an existing reservation. */
        uint32_t first = address >> 12;
        uint32_t last = (uint32_t)(((uint64_t)address + size - 1) >> 12);
        for (uint32_t p = first; p <= last; ++p) {
            if (page_state[p] == ST_FREE) {
                pthread_mutex_unlock(&vm_lock);
                void_set_last_error(ERROR_INVALID_ADDRESS_);
                return 0;
            }
        }
        uint32_t start = first << 12, span = (last - first + 1) << 12;
        if (!commit_range(start, span, protect)) { pthread_mutex_unlock(&vm_lock); return 0; }
        for (uint32_t p = first; p <= last; ++p) { page_state[p] = ST_COMMIT; page_protect[p] = (uint16_t)protect; }
        result = start;
    }
    pthread_mutex_unlock(&vm_lock);
    return result;
}

int void_vm_claim(uint32_t address, uint32_t size, uint32_t protect)
{
    pthread_mutex_lock(&vm_lock);
    uint32_t span = (size + GUEST_PAGE - 1) & ~(GUEST_PAGE - 1);
    int ok = reserve_exact(address, span, protect) && commit_range(address, span, protect);
    if (ok) set_pages(address >> 12, span >> 12, ST_COMMIT, (uint16_t)protect, address >> 12);
    pthread_mutex_unlock(&vm_lock);
    return ok;
}

static void filemap_drop_range(uint32_t first_page, uint32_t last_page, int write_back)
{
    for (int i = 0; i < MAX_FILEMAPS; ++i) {
        filemap_t *m = &filemaps[i];
        if (m->fd < 0) continue;
        uint32_t m0 = m->va >> 12, m1 = (uint32_t)(((uint64_t)m->va + m->size - 1) >> 12);
        if (m1 < first_page || m0 > last_page) continue;
        if (write_back && m->writable && m->shared)
            filemap_write_back(m, first_page << 12, (last_page - first_page + 1) << 12);
        if (first_page <= m0 && last_page >= m1) {
            close(m->fd);
            m->fd = -1;
            m->va = m->size = 0;
        }
    }
}

int void_vm_free(uint32_t address, uint32_t size, uint32_t type)
{
    pthread_mutex_lock(&vm_lock);
    uint32_t page = address >> 12;
    if (type & MEM_RELEASE_) {
        if (size || (address & 0xFFFu) || page_state[page] == ST_FREE || page_alloc[page] != page) {
            pthread_mutex_unlock(&vm_lock);
            void_set_last_error(ERROR_INVALID_PARAMETER_);
            return 0;
        }
        uint32_t p = page;
        while (p < PAGES && page_state[p] != ST_FREE && page_alloc[p] == page) ++p;
        uint32_t span = (p - page) << 12;
        filemap_drop_range(page, p - 1, 1);
        /* Freed pages read as zero if the bucket survives for another range. */
        for (uint32_t q = page; q < p; ++q) {
            if (page_state[q] == ST_COMMIT) memset(GPTR(q << 12), 0, GUEST_PAGE);
            page_state[q] = ST_FREE;
            page_protect[q] = 0;
            page_alloc[q] = 0;
        }
        uint32_t g1 = (uint32_t)(((uint64_t)address + span + GUEST_GRANULARITY - 1) >> 16);
        for (uint32_t g = address >> 16; g < g1; ++g) granule_used[g] = 0;
        bucket_trim(page, p - 1);
    } else if (type & MEM_DECOMMIT_) {
        uint32_t first = page;
        uint32_t last = size ? (uint32_t)(((uint64_t)address + size - 1) >> 12) : first;
        if (!size) {
            uint32_t base = page_alloc[page];
            first = base;
            last = base;
            while (last + 1 < PAGES && page_state[last + 1] != ST_FREE && page_alloc[last + 1] == base) ++last;
        }
        for (uint32_t p = first; p <= last; ++p) {
            if (page_state[p] == ST_FREE) { pthread_mutex_unlock(&vm_lock); void_set_last_error(ERROR_INVALID_ADDRESS_); return 0; }
        }
        filemap_drop_range(first, last, 0);
        decommit_range(first, last);
        for (uint32_t p = first; p <= last; ++p) { page_state[p] = ST_RESERVE; page_protect[p] = 0; }
    } else {
        pthread_mutex_unlock(&vm_lock);
        void_set_last_error(ERROR_INVALID_PARAMETER_);
        return 0;
    }
    pthread_mutex_unlock(&vm_lock);
    return 1;
}

int void_vm_protect(uint32_t address, uint32_t size, uint32_t protect, uint32_t *old)
{
    if (!size || !valid_protect(protect)) { void_set_last_error(ERROR_INVALID_PARAMETER_); return 0; }
    pthread_mutex_lock(&vm_lock);
    uint32_t first = address >> 12, last = (uint32_t)(((uint64_t)address + size - 1) >> 12);
    for (uint32_t p = first; p <= last; ++p) {
        if (page_state[p] != ST_COMMIT) { pthread_mutex_unlock(&vm_lock); void_set_last_error(ERROR_INVALID_ADDRESS_); return 0; }
    }
    if (old) *old = page_protect[first];
    for (uint32_t p = first; p <= last; ++p) page_protect[p] = (uint16_t)protect;
    pthread_mutex_unlock(&vm_lock);
    /* The window is mapped RW; changing the host permission is optional and
     * must not fail the call (transfer memory may reject it). */
    set_perm(address & ~(GUEST_PAGE - 1), (last - first + 1) << 12, protect);
    return 1;
}

uint32_t void_vm_query(uint32_t address, uint32_t info)
{
    pthread_mutex_lock(&vm_lock);
    uint32_t page = address >> 12;
    uint8_t state = page_state[page];
    uint32_t base_page = page_alloc[page];
    uint16_t protect = page_protect[page];
    uint32_t p = page;
    while (p < PAGES && page_state[p] == state && page_alloc[p] == base_page && page_protect[p] == protect) ++p;
    uint32_t region = (p - page) << 12;
    if (state == ST_FREE) {
        /* A free region extends to the next allocated page. */
        p = page;
        while (p < PAGES && page_state[p] == ST_FREE) ++p;
        region = (p - page) << 12;
    }
    MEM32(info + 0) = page << 12;                                    /* BaseAddress */
    MEM32(info + 4) = state == ST_FREE ? 0 : base_page << 12;        /* AllocationBase */
    MEM32(info + 8) = state == ST_FREE ? 0 : alloc_protect[base_page]; /* AllocationProtect */
    MEM32(info + 12) = region;                                       /* RegionSize */
    MEM32(info + 16) = state == ST_FREE ? 0x10000u : state == ST_RESERVE ? MEM_RESERVE_ : MEM_COMMIT_;
    MEM32(info + 20) = state == ST_COMMIT ? protect : 0;             /* Protect */
    MEM32(info + 24) = state == ST_FREE ? 0 : MEM_PRIVATE_;          /* Type */
    pthread_mutex_unlock(&vm_lock);
    return 28;
}

/* ------------------------------------------------------------ file views */

static ssize_t read_full(int fd, void *dst, size_t size, uint64_t offset)
{
    size_t done = 0;
    while (done < size) {
        ssize_t got = pread(fd, (uint8_t *)dst + done, size - done, (off_t)(offset + done));
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) return -1;
        if (got == 0) break;
        done += (size_t)got;
    }
    return (ssize_t)done;
}

static int write_full(int fd, const void *src, size_t size, uint64_t offset)
{
    size_t done = 0;
    while (done < size) {
        ssize_t put = pwrite(fd, (const uint8_t *)src + done, size - done, (off_t)(offset + done));
        if (put < 0 && errno == EINTR) continue;
        if (put <= 0) return 0;
        done += (size_t)put;
    }
    return 1;
}

/* Writes a mapped view (or part of it) back to its file.  Caller holds
 * vm_lock; fd is used for the duration of the call. */
static void filemap_write_back(filemap_t *m, uint32_t address, uint32_t size)
{
    if (m->fd < 0 || !m->writable || !m->shared) return;
    uint32_t m0 = m->va, m1 = m->va + m->size;
    uint32_t a0 = address, a1 = address + size;
    if (a0 < m0) a0 = m0;
    if (a1 > m1) a1 = m1;
    if (a0 >= a1) return;
    if (void_file_trace) {
        uint32_t w0 = 0, w1 = 0;
        memcpy(&w0, GPTR(a0), 4);
        memcpy(&w1, (const uint8_t *)GPTR(a0) + 4, 4);
        void_log("[file] write-back %u bytes va %08X->%08X base %llX first %08X %08X",
                 a1 - a0, m->va, a0, (unsigned long long)g_guest_base, w0, w1);
    }
    if (!write_full(m->fd, GPTR(a0), a1 - a0, m->offset + (a0 - m->va)))
        VLOG("[void] write-back of view %08X failed: %s", m->va, strerror(errno));
}

/* FlushViewOfFile: order a shared view's dirty bytes to the file. */
void void_vm_flush(uint32_t address, uint32_t size)
{
    pthread_mutex_lock(&vm_lock);
    for (int i = 0; i < MAX_FILEMAPS; ++i) {
        filemap_t *m = &filemaps[i];
        if (m->fd < 0) continue;
        uint32_t m0 = m->va, m1 = m->va + m->size;
        uint32_t a0 = address, a1 = address + size;
        if (a0 < m0) a0 = m0;
        if (a1 > m1) a1 = m1;
        if (a0 < a1) filemap_write_back(m, a0, a1 - a0);
    }
    pthread_mutex_unlock(&vm_lock);
}

/* File views are copied in and out, not backed by pages: a writable view is
 * only on disk after a write-back.  Windows flushes dirty pages by itself, so
 * an engine that maps, writes and closes (Heroes V saving does exactly that)
 * never calls FlushViewOfFile.  The host layer asks for a flush when a
 * handle closes instead. */
int void_vm_file_views_pending(void)
{
    int pending = 0;
    pthread_mutex_lock(&vm_lock);
    for (int i = 0; i < MAX_FILEMAPS; ++i)
        if (filemaps[i].fd >= 0 && filemaps[i].writable && filemaps[i].shared) ++pending;
    pthread_mutex_unlock(&vm_lock);
    return pending;
}

void void_vm_flush_all(void)
{
    pthread_mutex_lock(&vm_lock);
    for (int i = 0; i < MAX_FILEMAPS; ++i) {
        filemap_t *m = &filemaps[i];
        if (m->fd < 0 || !m->writable || !m->shared) continue;
        filemap_write_back(m, m->va, m->size);
    }
    pthread_mutex_unlock(&vm_lock);
}

/* MapViewOfFile: a fresh reservation with the file contents copied in.  There
 * are no file-backed pages on Horizon, so the whole view is resident. */
/* Where the map time goes.  The card delivers textures at ~140 MB/s through
 * ReadFile, while archive views measure ~26 MB/s, so the split between the
 * guest VM work (reserve/commit/mprotect and first-touch faults) and the
 * pread itself says whether the mapping path or the card is the limit. */
uint64_t h5_map_vm_ns, h5_map_io_ns, h5_map_copy_ns;

uint32_t void_vm_map_file(int fd, uint64_t offset, uint32_t size, int writable, int shared)
{
    if (!size) return 0;
    if (offset % GUEST_PAGE) {
        void_log("[void] view at unaligned offset %llX", (unsigned long long)offset);
        void_set_last_error(ERROR_INVALID_PARAMETER_);
        return 0;
    }
    uint32_t span = (size + GUEST_PAGE - 1) & ~(GUEST_PAGE - 1);
    uint64_t phase = void_perf_now_ns();
    uint32_t base = void_vm_alloc(0, span, MEM_RESERVE_ | MEM_COMMIT_,
                                  writable ? PAGE_READWRITE_ : PAGE_READONLY_);
    h5_map_vm_ns += void_perf_now_ns() - phase;
    if (!base) { void_set_last_error(ERROR_NOT_ENOUGH_MEMORY_); return 0; }

    void_blocking_begin();
    phase = void_perf_now_ns();
    ssize_t got = read_full(fd, GPTR(base), size, offset);
    h5_map_io_ns += void_perf_now_ns() - phase;
    void_blocking_end();
    if (got < 0) {
        void_vm_free(base, 0, MEM_RELEASE_);
        void_set_last_error(ERROR_ACCESS_DENIED_);
        return 0;
    }
    if ((uint32_t)got < span) memset((uint8_t *)GPTR(base) + got, 0, span - (uint32_t)got);

    pthread_mutex_lock(&vm_lock);
    int slot = -1, registered = 0;
    for (int i = 0; i < MAX_FILEMAPS; ++i) if (filemaps[i].fd < 0) { slot = i; break; }
    if (writable && shared && slot >= 0 && fd >= 0) {
        int dup_fd = dup(fd);
        if (dup_fd >= 0) {
            registered = 1;
            filemaps[slot].va = base;
            filemaps[slot].size = span;
            filemaps[slot].fd = dup_fd;
            filemaps[slot].offset = offset;
            filemaps[slot].writable = writable;
            filemaps[slot].shared = shared;
        }
    }
    if (void_file_trace)
        void_log("[file] view %08X size %u offset %llu writable %d shared %d slot %d registered %d base %llX",
                 base, size, (unsigned long long)offset, writable, shared, slot, registered,
                 (unsigned long long)g_guest_base);
    pthread_mutex_unlock(&vm_lock);
    return base;
}

int void_vm_unmap_file(uint32_t address)
{
    return void_vm_free(address & ~(GUEST_PAGE - 1), 0, MEM_RELEASE_);
}

static int range_access(uint32_t address, uint32_t size, int write)
{
    if (!size) return 1;
    uint64_t end = (uint64_t)address + size;
    if (end > 0x100000000ull) return 0;
    for (uint32_t p = address >> 12; p <= (uint32_t)((end - 1) >> 12); ++p) {
        if (page_state[p] != ST_COMMIT) return 0;
        int prot = host_prot(page_protect[p]);
        if (!(prot & 1) || (write && !(prot & 2))) return 0;
    }
    return 1;
}

int void_vm_readable(uint32_t address, uint32_t size) { return range_access(address, size, 0); }
int void_vm_writable(uint32_t address, uint32_t size) { return range_access(address, size, 1); }

/* Debugging (script "memfind"): every committed, readable guest address
 * holding the pattern, up to max hits. Patterns crossing a page into an
 * unreadable one are missed. */
int void_vm_find(const uint8_t *pattern, uint32_t length, uint32_t *hits, int max)
{
    int found = 0;
    if (!length) return 0;
    for (uint32_t page = 0; page < PAGES && found < max; ++page) {
        if (page_state[page] != ST_COMMIT || !(host_prot(page_protect[page]) & 1)) continue;
        uint32_t base = page << 12;
        const uint8_t *bytes = (const uint8_t *)GPTR(base);
        uint32_t span = 4096;
        if (page + 1 < PAGES && page_state[page + 1] == ST_COMMIT && (host_prot(page_protect[page + 1]) & 1))
            span += length - 1;
        for (uint32_t i = 0; i + length <= span && found < max; ++i)
            if (bytes[i] == pattern[0] && !memcmp(bytes + i, pattern, length)) hits[found++] = base + i;
    }
    return found;
}

/* Debugging: every committed writable guest page (the heaps, the images'
 * data) to a file, as records of {base, size, bytes}; the size in MiB. */
int void_vm_dump(const char *path)
{
    FILE *out = fopen(path, "wb");
    if (!out) return -1;
    uint64_t total = 0;
    pthread_mutex_lock(&vm_lock);
    for (uint32_t page = 0; page < PAGES;) {
        if (page_state[page] != ST_COMMIT || !(host_prot(page_protect[page]) & 2)) { ++page; continue; }
        uint32_t first = page;
        while (page < PAGES && page_state[page] == ST_COMMIT && (host_prot(page_protect[page]) & 2)) ++page;
        uint32_t record[2] = {first << 12, (page - first) << 12};
        fwrite(record, sizeof record, 1, out);
        fwrite(GPTR(record[0]), 1, record[1], out);
        total += record[1];
    }
    pthread_mutex_unlock(&vm_lock);
    fclose(out);
    return (int)(total >> 20);
}

/* ---------------------------------------------------------------- heaps */
#define ONLY_MSPACES 1
#define MSPACES 1
#define HAVE_MORECORE 0
#define HAVE_MMAP 1
#define HAVE_MREMAP 0
#define USE_LOCKS 1
#define DEFAULT_GRANULARITY (256u * 1024u)
#define DEFAULT_MMAP_THRESHOLD (4u * 1024u * 1024u)
#define MALLOC_INSPECT_ALL 0
#define NO_MALLINFO 1
#define NO_MALLOC_STATS 1
#define LACKS_SCHED_H 0
static void *guest_sys_alloc(size_t size);
static int guest_sys_free(void *p, size_t size);
#define MMAP(s) guest_sys_alloc(s)
#define DIRECT_MMAP(s) guest_sys_alloc(s)
#define MUNMAP(a, s) guest_sys_free((a), (s))
#define PROCEED_ON_ERROR 0
#define ABORT void_fatal("dlmalloc detected heap corruption")
#include "../../upstream/pc_decomp_homm5/reference/dlmalloc/malloc.c"

static void *guest_sys_alloc(size_t size)
{
    if (size > 0x7FFF0000u) return (void *)MFAIL;
    uint32_t va = void_vm_alloc(0, (uint32_t)size, MEM_RESERVE_ | MEM_COMMIT_, PAGE_READWRITE_);
    return va ? GPTR(va) : (void *)MFAIL;
}

static int guest_sys_free(void *p, size_t size)
{
    (void)size;
    return void_vm_free(GVA(p), 0, MEM_RELEASE_) ? 0 : -1;
}

/* A heap handle is the guest VA of a small descriptor, so it looks like the
 * pointer-valued HANDLE Windows returns. */
#define MAX_HEAPS 256
#define BLOCK_MAGIC 0x48454150u      /* 'HEAP' */
typedef struct { uint32_t handle; mspace space; } heap_t;
static heap_t heaps[MAX_HEAPS];
static int heap_count;
static uint32_t process_heap;
static pthread_mutex_t heap_lock = PTHREAD_MUTEX_INITIALIZER;

static heap_t *heap_find(uint32_t handle)
{
    for (int i = 0; i < heap_count; ++i) if (heaps[i].handle == handle && heaps[i].space) return &heaps[i];
    return NULL;
}

uint32_t void_heap_create(uint32_t initial, uint32_t maximum)
{
    (void)initial; (void)maximum;
    pthread_mutex_lock(&heap_lock);
    if (heap_count >= MAX_HEAPS) { pthread_mutex_unlock(&heap_lock); return 0; }
    mspace space = create_mspace(0, 1);
    if (!space) { pthread_mutex_unlock(&heap_lock); return 0; }
    /* The descriptor lives in the new heap itself: a real, readable address. */
    void *descriptor = mspace_calloc(space, 1, 64);
    heap_t *h = &heaps[heap_count++];
    h->space = space;
    h->handle = GVA(descriptor);
    MEM32(h->handle) = 0xEEFFEEFFu;   /* the Windows heap signature field */
    pthread_mutex_unlock(&heap_lock);
    return h->handle;
}

int void_heap_destroy(uint32_t handle)
{
    pthread_mutex_lock(&heap_lock);
    heap_t *h = heap_find(handle);
    if (!h || handle == process_heap) { pthread_mutex_unlock(&heap_lock); return 0; }
    destroy_mspace(h->space);
    h->space = NULL;
    pthread_mutex_unlock(&heap_lock);
    return 1;
}

/* The 0.9.1 host layer reports the user-space top and the free virtual bytes
 * in GlobalMemoryStatus and GetSystemInfo.  Our guest window is 2 GiB; the
 * free figure is the window minus the buckets that are already committed. */
uint32_t void_vm_user_top(void) { return WINDOW_SIZE; }

uint32_t void_vm_available(void)
{
    uint32_t free_buckets = 0;
    for (uint32_t i = 0; i < BUCKETS; ++i)
        if (!bucket_raw[i]) ++free_buckets;
    return free_buckets << BUCKET_SHIFT;
}

uint32_t void_process_heap(void)
{
    if (!process_heap) process_heap = void_heap_create(0, 0);
    return process_heap;
}

/* Host heap cost.  Two CNTPCT reads per call would cost about a millisecond a
 * frame at the game's ~13k allocations, so one call in 16 is timed and the
 * frame report multiplies by the same factor.  Only the host heap is timed:
 * this is independent of the game build. */
uint64_t h5_heap_alloc_ns, h5_heap_free_ns;
#define H5_HEAP_PROBE_SHIFT 4
static inline int heap_probe(void)
{
    static __thread uint32_t n;
    return ((++n) & ((1u << H5_HEAP_PROBE_SHIFT) - 1u)) == 0;
}

uint32_t void_heap_alloc(uint32_t handle, uint32_t size, int zero)
{
    int probe = heap_probe();
    uint64_t started = probe ? void_perf_now_ns() : 0;
    heap_t *h = heap_find(handle);
    if (!h || size > 0x7FF00000u) return 0;
    uint8_t *p = (uint8_t *)(zero ? mspace_calloc(h->space, 1, (size_t)size + 8) : mspace_malloc(h->space, (size_t)size + 8));
    if (!p) return 0;
    uint32_t block = GVA(p) + 8;
    MEM32(block - 8) = size;
    MEM32(block - 4) = BLOCK_MAGIC ^ handle;
    if (probe) h5_heap_alloc_ns += void_perf_now_ns() - started;
    return block;
}

static int block_valid(uint32_t handle, uint32_t block)
{
    return block >= 0x10008u && (block & 7u) == 0 && void_vm_readable(block - 8, 8) &&
        MEM32(block - 4) == (BLOCK_MAGIC ^ handle);
}

int void_heap_free(uint32_t handle, uint32_t block)
{
    if (!block) return 1;
    int probe = heap_probe();
    uint64_t started = probe ? void_perf_now_ns() : 0;
    heap_t *h = heap_find(handle);
    if (!h || !block_valid(handle, block)) {
        void_log("[void] HeapFree(%08X, %08X): not a block of this heap (caller %08X)", handle, block, g_cur_func);
        return 0;
    }
    MEM32(block - 4) = 0;
    mspace_free(h->space, GPTR(block - 8));
    if (probe) h5_heap_free_ns += void_perf_now_ns() - started;
    return 1;
}

uint32_t void_heap_size(uint32_t handle, uint32_t block)
{
    if (!heap_find(handle) || !block_valid(handle, block)) return 0xFFFFFFFFu;
    return MEM32(block - 8);
}

uint32_t void_heap_realloc(uint32_t handle, uint32_t block, uint32_t size, int zero, int in_place_only)
{
    heap_t *h = heap_find(handle);
    if (!h || !block_valid(handle, block) || size > 0x7FF00000u) return 0;
    uint32_t old = MEM32(block - 8);
    uint8_t *p;
    if (in_place_only) {
        p = (uint8_t *)mspace_realloc_in_place(h->space, GPTR(block - 8), (size_t)size + 8);
        if (!p) return 0;
    } else {
        p = (uint8_t *)mspace_realloc(h->space, GPTR(block - 8), (size_t)size + 8);
        if (!p) return 0;
    }
    uint32_t moved = GVA(p) + 8;
    MEM32(moved - 8) = size;
    MEM32(moved - 4) = BLOCK_MAGIC ^ handle;
    if (zero && size > old) memset(GPTR(moved + old), 0, size - old);
    return moved;
}

uint32_t void_galloc(uint32_t size) { return void_heap_alloc(void_process_heap(), size, 1); }
void void_gfree(uint32_t va) { if (va) void_heap_free(void_process_heap(), va); }

uint32_t void_gstrdup(const char *s)
{
    size_t n = strlen(s) + 1;
    uint32_t va = void_galloc((uint32_t)n);
    if (va) memcpy(GPTR(va), s, n);
    return va;
}
