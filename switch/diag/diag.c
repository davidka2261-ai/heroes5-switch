/*
 * Heroes V on Nintendo Switch — memory / mapping diagnostics.
 *
 * The port needs a 4 GiB guest address window (VOID_GUEST_BASE 0x2000000000)
 * whose pages are only backed when the game commits them.  The Switch has no
 * mmap, so this probe answers the questions the memory backend depends on:
 *
 *   1. how much memory the process actually has (applet vs application mode);
 *   2. where the ASLR / heap / alias regions live and whether
 *      0x2000000000 is free address space;
 *   3. whether malloc can hand out large blocks;
 *   4. whether svcMapMemory can relocate an existing heap mapping to an
 *      arbitrary address inside the ASLR region (the candidate primitive for
 *      building the guest window lazily);
 *   5. how large a virtmemFindAslr slice can be found.
 *
 * Results go to sdmc:/switch/heroes5/diag.log as well as the console.
 * Run it twice: once from the album (applet memory) and once via title
 * override / full-memory launch, and keep both logs.
 */

#include <switch.h>
#include <stdio.h>
#include <string.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/stat.h>

#define APP_DIR  "sdmc:/switch/heroes5"
#define LOG_PATH APP_DIR "/diag.log"

static FILE *g_log;

static void out(const char *fmt, ...)
{
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);

    fputs(buf, stdout);
    fputc('\n', stdout);

    if (g_log) {
        fputs(buf, g_log);
        fputc('\n', g_log);
        fflush(g_log);
    }
    consoleUpdate(NULL);
}

static void show_info(const char *name, InfoType id)
{
    u64 v = 0;
    Result rc = svcGetInfo(&v, id, CUR_PROCESS_HANDLE, 0);
    if (R_SUCCEEDED(rc))
        out("  %-26s 0x%llx  (%llu MB)", name, (unsigned long long)v,
            (unsigned long long)(v / (1024 * 1024)));
    else
        out("  %-26s <error 0x%x>", name, (unsigned)rc);
}

static void show_region(const char *name, InfoType id_addr, InfoType id_size, u64 *base, u64 *size)
{
    u64 a = 0, s = 0;
    Result ra = svcGetInfo(&a, id_addr, CUR_PROCESS_HANDLE, 0);
    Result rs = svcGetInfo(&s, id_size, CUR_PROCESS_HANDLE, 0);
    if (R_SUCCEEDED(ra) && R_SUCCEEDED(rs)) {
        out("  %-10s 0x%010llx - 0x%010llx  (%llu MB)", name,
            (unsigned long long)a, (unsigned long long)(a + s),
            (unsigned long long)(s / (1024 * 1024)));
        if (base) *base = a;
        if (size) *size = s;
    } else {
        out("  %-10s <error addr=0x%x size=0x%x>", name, (unsigned)ra, (unsigned)rs);
    }
}

static void query_mem(const char *name, u64 addr)
{
    MemoryInfo mi;
    u32 page = 0;
    Result rc = svcQueryMemory(&mi, &page, addr);
    if (R_SUCCEEDED(rc))
        out("  %-18s @0x%010llx  0x%010llx +0x%-8llx type=%u attr=0x%x perm=0x%x",
            name, (unsigned long long)addr, (unsigned long long)mi.addr,
            (unsigned long long)mi.size, mi.type, mi.attr, mi.perm);
    else
        out("  %-18s @0x%010llx  <error 0x%x>", name, (unsigned long long)addr, (unsigned)rc);
}

/* Aligned allocation that also works on newlib builds without aligned_alloc. */
static void *alloc_aligned(size_t size, size_t align)
{
    void *raw = malloc(size + align);
    if (!raw) return NULL;
    uintptr_t p = ((uintptr_t)raw + align - 1) & ~(uintptr_t)(align - 1);
    /* Remember the raw pointer just below the aligned block.  Align is at
     * least 64 KiB, so there is room for it. */
    ((void **)p)[-1] = raw;
    return (void *)p;
}

static void free_aligned(void *p)
{
    if (p) free(((void **)p)[-1]);
}

static unsigned char touch(const void *p, size_t size)
{
    const volatile unsigned char *b = (const volatile unsigned char *)p;
    unsigned char sum = 0;
    for (size_t off = 0; off < size; off += 0x10000)
        sum ^= b[off];
    return sum;
}

static void malloc_sweep(void)
{
    static const u64 sizes_mb[] = { 64, 128, 256, 512, 768, 1024, 1280, 1536,
                                    1792, 2048, 2304, 2560, 2816, 3072, 3328 };
    out("");
    out("--- malloc sweep (each block touched, then freed) ---");
    for (size_t i = 0; i < sizeof sizes_mb / sizeof sizes_mb[0]; ++i) {
        size_t bytes = (size_t)sizes_mb[i] * 1024 * 1024;
        unsigned char *p = (unsigned char *)alloc_aligned(bytes, 0x10000);
        if (!p) {
            out("  %5llu MB : FAILED", (unsigned long long)sizes_mb[i]);
            continue;
        }
        /* Touch a byte in every 64 KiB page to be sure the block is backed. */
        unsigned char v = touch(p, bytes);
        p[0] = (unsigned char)(p[0] ^ 1);
        out("  %5llu MB : ok at %p (probe=0x%02x)", (unsigned long long)sizes_mb[i],
            (void *)p, v);
        free_aligned(p);
    }
}

static void heap_grow_test(void)
{
    out("");
    out("--- svcSetHeapSize ---");
    static const u64 sizes_mb[] = { 512, 1024, 2048, 3072 };
    for (size_t i = 0; i < sizeof sizes_mb / sizeof sizes_mb[0]; ++i) {
        void *addr = NULL;
        Result rc = svcSetHeapSize(&addr, sizes_mb[i] * 1024 * 1024);
        out("  set %5llu MB : rc=0x%x addr=%p", (unsigned long long)sizes_mb[i],
            (unsigned)rc, addr);
        if (R_SUCCEEDED(rc))
            break;
    }
}

static void aslr_test(void)
{
    static const u64 sizes_mb[] = { 64, 512, 1024, 2048, 3072, 4096 };
    out("");
    out("--- virtmemFindAslr (with the virtmem lock held) ---");
    virtmemLock();
    for (size_t i = 0; i < sizeof sizes_mb / sizeof sizes_mb[0]; ++i) {
        void *p = virtmemFindAslr((size_t)sizes_mb[i] * 1024 * 1024, 0);
        out("  %5llu MB : %p", (unsigned long long)sizes_mb[i], p);
    }
    virtmemUnlock();
}

/* The guest window has to live in the ASLR (alias-code) region but outside the
 * heap and alias regions: CanContain() for Transfered/SharedTransfered rejects
 * both.  virtmemFindAslr() does a real svcQueryMemory check and skips those
 * regions, so it is the right way to pick the base.  This maps one 4 MiB
 * bucket of the window the way the memory backend will: malloc -> transfer
 * memory -> map at base+offset, then unmap and free. */
static int bucket_roundtrip(u64 base, u64 off, size_t len, const char *tag)
{
    unsigned char *src = (unsigned char *)alloc_aligned(len, 0x10000);
    if (!src) { out("  %s: no %zu KB source", tag, len / 1024); return 0; }
    for (size_t i = 0; i < len; i += 0x1000) src[i] = (unsigned char)(i >> 12);
    src[len - 1] = 0xa5;

    u64 dst = base + off;
    Handle h = INVALID_HANDLE;
    Result rc = svcCreateTransferMemory(&h, src, len, Perm_Rw);
    if (R_FAILED(rc)) {
        out("  %s: svcCreateTransferMemory rc=0x%x", tag, (unsigned)rc);
        free_aligned(src);
        return 0;
    }
    rc = svcMapTransferMemory(h, (void *)(uintptr_t)dst, len, Perm_Rw);
    out("  %s: map @0x%llx rc=0x%x", tag, (unsigned long long)dst, (unsigned)rc);
    if (R_FAILED(rc)) { svcCloseHandle(h); free_aligned(src); return 0; }

    volatile unsigned char *d = (volatile unsigned char *)(uintptr_t)dst;
    unsigned char a = d[0], b = d[0x1000], c = d[len - 1];
    d[0x2000] = 0x77;
    out("  %s: read [0]=%u [4K]=%u [end]=0x%02x (want 0/1/0xa5), write ok", tag,
        a, b, c);

    Result pr = svcSetMemoryPermission((void *)(uintptr_t)dst, 0x1000, Perm_R);
    out("  %s: setperm(4K,R) rc=0x%x", tag, (unsigned)pr);
    pr = svcSetMemoryPermission((void *)(uintptr_t)dst, 0x1000, Perm_Rx);
    out("  %s: setperm(4K,RX) rc=0x%x", tag, (unsigned)pr);
    pr = svcSetMemoryPermission((void *)(uintptr_t)dst, 0x1000, Perm_Rw);
    out("  %s: setperm(4K,RW) rc=0x%x", tag, (unsigned)pr);

    rc = svcUnmapTransferMemory(h, (void *)(uintptr_t)dst, len);
    svcCloseHandle(h);
    if (R_SUCCEEDED(rc)) {
        query_mem("dst after unmap", dst);
        out("  %s: unmap ok, src[0]=%u (want 0), src[end]=0x%02x (want 0xa5)",
            tag, src[0], src[len - 1]);
    }
    free_aligned(src);
    return 1;
}

static void window_test(void)
{
    out("");
    out("--- guest window: 2 GiB slice of the ASLR region ---");
    virtmemLock();
    void *base = virtmemFindAslr(0x80000000ull, 0);
    out("  virtmemFindAslr(2 GiB) = %p", base);
    VirtmemReservation *rv = NULL;
    if (base) rv = virtmemAddReservation(base, 0x80000000ull);
    virtmemUnlock();
    if (!base) return;
    out("  reservation: %s", rv ? "ok" : "FAILED (still usable for the test)");

    bucket_roundtrip((u64)(uintptr_t)base, 0x00000000ull, 4ull * 1024 * 1024, "low");
    bucket_roundtrip((u64)(uintptr_t)base, 0x40000000ull, 4ull * 1024 * 1024, "mid");
    bucket_roundtrip((u64)(uintptr_t)base, 0x7fc00000ull, 4ull * 1024 * 1024, "high");

    /* How many transfer-memory handles may be live at once?  Each bucket of
     * the window holds one while mapped, so this is the hard ceiling on the
     * number of committed buckets. */
    out("");
    out("--- transfer memory handle/limit test (4 KiB each) ---");
    enum { MAX_HANDLES = 1024 };
    static Handle handles[MAX_HANDLES];
    static unsigned char *bufs[MAX_HANDLES];
    int made = 0;
    for (int i = 0; i < MAX_HANDLES; ++i) {
        unsigned char *b = (unsigned char *)alloc_aligned(0x1000, 0x1000);
        if (!b) break;
        Handle h = INVALID_HANDLE;
        Result rc = svcCreateTransferMemory(&h, b, 0x1000, Perm_Rw);
        if (R_FAILED(rc)) {
            out("  stopped at %d handles: rc=0x%x", i, (unsigned)rc);
            free_aligned(b);
            break;
        }
        bufs[i] = b;
        handles[i] = h;
        ++made;
    }
    out("  created %d transfer memories", made);
    for (int i = 0; i < made; ++i) {
        svcCloseHandle(handles[i]);
        free_aligned(bufs[i]);
    }
    out("  all closed");
}

/* A destination inside the stack region makes plain svcMapMemory legal. */
static void stack_map_test(u64 stack_base, u64 stack_size)
{
    const size_t size = 64ull * 1024 * 1024;
    if (!stack_base || stack_size < 0x10000000ull) {
        out("  stack map test: no stack region");
        return;
    }
    u64 dst = stack_base + 0x08000000ull;   /* 128 MiB into the 2 GiB region */
    unsigned char *src = (unsigned char *)alloc_aligned(size, 0x10000);
    if (!src) return;
    src[0] = 0x5a;
    src[size - 1] = 0xa5;

    out("");
    out("--- svcMapMemory into the stack region: src=%p dst=0x%llx ---", (void *)src,
        (unsigned long long)dst);
    Result rc = svcMapMemory((void *)(uintptr_t)dst, src, size);
    out("  svcMapMemory rc=0x%x", (unsigned)rc);
    if (R_SUCCEEDED(rc)) {
        volatile unsigned char *d = (volatile unsigned char *)(uintptr_t)dst;
        out("  read back: [0]=0x%02x [end]=0x%02x", d[0], d[size - 1]);
        rc = svcUnmapMemory((void *)(uintptr_t)dst, src, size);
        out("  svcUnmapMemory rc=0x%x", (unsigned)rc);
    }
    free_aligned(src);
}

int main(int argc, char **argv)
{
    (void)argc; (void)argv;

    consoleInit(NULL);
    mkdir("sdmc:/switch", 0777);
    mkdir(APP_DIR, 0777);
    g_log = fopen(LOG_PATH, "w");

    out("Heroes V — Switch memory diagnostics");
    out("firmware %u.%u.%u %s", HOSVER_MAJOR(hosversionGet()),
        HOSVER_MINOR(hosversionGet()), HOSVER_MICRO(hosversionGet()),
        hosversionIsAtmosphere() ? "(Atmosphere)" : "");

    out("");
    out("--- process memory ---");
    show_info("TotalMemorySize", InfoType_TotalMemorySize);
    show_info("UsedMemorySize", InfoType_UsedMemorySize);
    show_info("TotalNonSystemMemorySize", InfoType_TotalNonSystemMemorySize);
    show_info("UsedNonSystemMemorySize", InfoType_UsedNonSystemMemorySize);
    show_info("IsApplication", InfoType_IsApplication);
    show_info("FreeThreadCount", InfoType_FreeThreadCount);

    u64 aslr_base = 0, aslr_size = 0;
    u64 heap_base = 0, heap_size = 0;
    u64 alias_base = 0, alias_size = 0;
    out("");
    out("--- regions ---");
    show_region("ASLR", InfoType_AslrRegionAddress, InfoType_AslrRegionSize,
                &aslr_base, &aslr_size);
    show_region("HEAP", InfoType_HeapRegionAddress, InfoType_HeapRegionSize,
                &heap_base, &heap_size);
    show_region("ALIAS", InfoType_AliasRegionAddress, InfoType_AliasRegionSize,
                &alias_base, &alias_size);
    show_region("STACK", InfoType_StackRegionAddress, InfoType_StackRegionSize, NULL, NULL);

    out("");
    out("--- address probes ---");
    query_mem("guest base", 0x2000000000ull);
    query_mem("guest base+4G-4K", 0x2000000000ull + 0x100000000ull - 0x1000);
    query_mem("0", 0);
    query_mem("heap start", heap_base);
    if (aslr_base && aslr_size)
        out("  guest window inside ASLR: %s", 
            (0x2000000000ull >= aslr_base && 0x2000000000ull + 0x100000000ull <= aslr_base + aslr_size)
            ? "YES" : "NO");

    malloc_sweep();
    heap_grow_test();
    aslr_test();

    u64 stack_base = 0, stack_size = 0;
    {
        u64 a = 0, s = 0;
        if (R_SUCCEEDED(svcGetInfo(&a, InfoType_StackRegionAddress, CUR_PROCESS_HANDLE, 0)) &&
            R_SUCCEEDED(svcGetInfo(&s, InfoType_StackRegionSize, CUR_PROCESS_HANDLE, 0))) {
            stack_base = a; stack_size = s;
        }
    }
    stack_map_test(stack_base, stack_size);
    window_test();

    out("");
    out("Done. Press + to exit.");
    out("Log: %s", LOG_PATH);

    PadState pad;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);
    int wait_frames = 0;
    while (appletMainLoop()) {
        padUpdate(&pad);
        if (padGetButtonsDown(&pad) & (HidNpadButton_Plus | HidNpadButton_Minus | HidNpadButton_B))
            break;
        if (++wait_frames > 20 * 60)   /* ~20 s, then exit on our own */
            break;
        consoleUpdate(NULL);
        svcSleepThread(16000000ull);
    }

    out("clean exit");
    if (g_log) fclose(g_log);
    consoleExit(NULL);
    return 0;
}
