/* Microbenchmarks for the guest heap, run on the console in seconds.
 *
 * The sampler says the game's CRT heap costs ~20 % of a map frame, and the
 * profile counters say it runs ~22 000 times a frame.  Replacing it natively is
 * the largest single item left, but it is also the most dangerous change in the
 * project: the CRT's realloc/msize read the block header, so a replacement must
 * take over the whole family, not just malloc/free.  Before paying for that,
 * this measures the three numbers that decide whether it is worth it:
 *
 *   1. the cost of a guest call as such (a lifted `ret` only), so the heap
 *      figure can be split into protocol and the allocator's own work;
 *   2. HOMM5's own malloc+free for a churn workload like the game's;
 *   3. the same workload on the host allocator and on a plain size-class
 *      prototype -- the floor a native replacement would reach.
 *
 * Nothing here changes game state: it only allocates and frees through the
 * guest's own CRT.  Enable with H5_BENCH=1 in env.cfg; H5_BENCH_AFTER sets how
 * many seconds to wait (default 8) so the bench runs on an idle screen with the
 * CRT already initialised.
 */
#include "host.h"
#include <stdlib.h>

/* Identified from the generated code and gcov:
 *   0x00C001E0  malloc(size)   (0x00C00420 is a tail-jump to it)
 *   0x00C00470  free(ptr)      (0x00C002D0 is a tail-jump to it)         */
enum { GUEST_MALLOC = 0x00C001E0u, GUEST_FREE = 0x00C00470u, GUEST_RET_ONLY = 0x0048A8F0u };

#define BENCH_LIVE 512
#define BENCH_OPS 20000

static uint32_t bench_rng = 0x12345678u;
static uint32_t bench_rand(void)
{
    bench_rng = bench_rng * 1664525u + 1013904223u;
    return bench_rng >> 8;
}

/* The engine's churn is mostly small blocks with short lifetimes; a few large
 * ones keep the allocator off its fastest path. */
static uint32_t bench_size(void)
{
    uint32_t r = bench_rand();
    if ((r & 15u) == 0) return 256u + (r >> 8) % 768u;
    return 16u + (r >> 8) % 112u;
}

/* ------------------------------------------------------------- prototype */
/* A size-class allocator over a fixed arena: what a native replacement of the
 * CRT heap would look like.  Blocks are 16-byte granular up to 1 KiB. */
#define ARENA_BYTES (16u << 20)
#define ARENA_CLASSES 64u
#define ARENA_GRANULE 16u
static uint8_t *arena;
static uint32_t arena_used;
static void *arena_free[ARENA_CLASSES];

static void *arena_alloc(uint32_t size)
{
    uint32_t need = (size + ARENA_GRANULE - 1u) & ~(ARENA_GRANULE - 1u);
    if (need < ARENA_GRANULE) need = ARENA_GRANULE;
    uint32_t cls = need / ARENA_GRANULE - 1u;
    if (cls >= ARENA_CLASSES) return NULL;
    void *block = arena_free[cls];
    if (block) { arena_free[cls] = *(void **)block; return block; }
    if (arena_used + need > ARENA_BYTES) return NULL;
    block = arena + arena_used;
    arena_used += need;
    return block;
}

static void arena_release(void *block, uint32_t size)
{
    uint32_t need = (size + ARENA_GRANULE - 1u) & ~(ARENA_GRANULE - 1u);
    if (need < ARENA_GRANULE) need = ARENA_GRANULE;
    uint32_t cls = need / ARENA_GRANULE - 1u;
    if (!block || cls >= ARENA_CLASSES) return;
    *(void **)block = arena_free[cls];
    arena_free[cls] = block;
}

/* ---------------------------------------------------------------- guest */
static uint32_t bench_guest_malloc(uint32_t size)
{
    return void_call_guest(GUEST_MALLOC, 1, &size, 0);
}

static void bench_guest_free(uint32_t ptr)
{
    uint32_t arg = ptr;
    void_call_guest(GUEST_FREE, 1, &arg, 0);
}

static uint64_t bench_guest_ret(uint32_t ops)
{
    uint32_t arg = 0;
    uint64_t t0 = void_perf_now_ns();
    for (uint32_t i = 0; i < ops; ++i) void_call_guest(GUEST_RET_ONLY, 1, &arg, 0);
    return (void_perf_now_ns() - t0) / ops;
}

static uint64_t bench_guest_heap(uint32_t ops, uint32_t live, int *leaked)
{
    static uint32_t blocks[BENCH_LIVE];
    static uint32_t sizes[BENCH_LIVE];
    memset(blocks, 0, sizeof blocks);
    bench_rng = 0x9E3779B9u;
    uint64_t t0 = void_perf_now_ns();
    for (uint32_t op = 0; op < ops; ++op) {
        uint32_t slot = bench_rand() % live;
        if (blocks[slot]) { bench_guest_free(blocks[slot]); blocks[slot] = 0; }
        else {
            uint32_t size = bench_size();
            uint32_t ptr = bench_guest_malloc(size);
            if (!ptr) { *leaked = 1; continue; }
            blocks[slot] = ptr; sizes[slot] = size;
        }
    }
    uint64_t ns = (void_perf_now_ns() - t0) / ops;
    for (uint32_t i = 0; i < live; ++i) if (blocks[i]) bench_guest_free(blocks[i]);
    (void)sizes;
    return ns;
}

static uint64_t bench_host_heap(uint32_t ops, uint32_t live)
{
    static void *blocks[BENCH_LIVE];
    memset(blocks, 0, sizeof blocks);
    bench_rng = 0x9E3779B9u;
    uint64_t t0 = void_perf_now_ns();
    for (uint32_t op = 0; op < ops; ++op) {
        uint32_t slot = bench_rand() % live;
        if (blocks[slot]) { free(blocks[slot]); blocks[slot] = 0; }
        else blocks[slot] = malloc(bench_size());
    }
    uint64_t ns = (void_perf_now_ns() - t0) / ops;
    for (uint32_t i = 0; i < live; ++i) { free(blocks[i]); blocks[i] = NULL; }
    return ns;
}

static uint64_t bench_arena_heap(uint32_t ops, uint32_t live)
{
    static void *blocks[BENCH_LIVE];
    static uint32_t sizes[BENCH_LIVE];
    memset(blocks, 0, sizeof blocks);
    memset(sizes, 0, sizeof sizes);
    bench_rng = 0x9E3779B9u;
    uint64_t t0 = void_perf_now_ns();
    for (uint32_t op = 0; op < ops; ++op) {
        uint32_t slot = bench_rand() % live;
        if (blocks[slot]) { arena_release(blocks[slot], sizes[slot]); blocks[slot] = NULL; }
        else { sizes[slot] = bench_size(); blocks[slot] = arena_alloc(sizes[slot]); }
    }
    uint64_t ns = (void_perf_now_ns() - t0) / ops;
    for (uint32_t i = 0; i < live; ++i) arena_release(blocks[i], sizes[i]);
    memset(arena_free, 0, sizeof arena_free);   /* the arena stays bumped: fine for one run */
    return ns;
}

/* ------------------------------------------------------------------ run */
static int bench_running, bench_done;
static uint64_t bench_start_ns, bench_after_ns = ~0ull;

void nx_bench_tick(void)
{
    if (bench_done) return;
    if (!bench_running) {
        const char *on = getenv("H5_BENCH");
        if (!on || on[0] != '1') { bench_done = 1; return; }
        const char *after = getenv("H5_BENCH_AFTER");
        long seconds = after ? strtol(after, NULL, 10) : 8;
        if (seconds < 0) seconds = 0;
        bench_after_ns = (uint64_t)seconds * 1000000000ull;
        uint32_t guest_arena = void_galloc(ARENA_BYTES);
        arena = guest_arena ? (uint8_t *)GPTR(guest_arena) : NULL;
        if (!arena) { void_log("[bench] no arena memory, skipped"); bench_done = 1; return; }
        bench_running = 1;
        bench_start_ns = void_monotonic_ns();
        return;
    }
    if (void_monotonic_ns() - bench_start_ns < bench_after_ns) return;

    bench_done = 1;
    void_log("[bench] guest heap microbenchmarks (%u ops, %u live blocks)", BENCH_OPS, BENCH_LIVE);
    void_log_flush();

    uint64_t ret_ns = bench_guest_ret(BENCH_OPS);
    void_log("[bench] lifted ret only:      %6llu ns/call", (unsigned long long)ret_ns);
    void_log_flush();

    int leaked = 0;
    uint64_t guest_ns = bench_guest_heap(BENCH_OPS, BENCH_LIVE, &leaked);
    void_log("[bench] guest malloc+free:    %6llu ns/op%s", (unsigned long long)guest_ns,
             leaked ? " (allocation failed)" : "");
    void_log_flush();

    uint64_t host_ns = bench_host_heap(BENCH_OPS, BENCH_LIVE);
    void_log("[bench] host malloc+free:     %6llu ns/op", (unsigned long long)host_ns);
    void_log_flush();

    uint64_t arena_ns = bench_arena_heap(BENCH_OPS, BENCH_LIVE);
    void_log("[bench] arena alloc+free:     %6llu ns/op", (unsigned long long)arena_ns);
    void_log("[bench] at 22000 heap operations a frame: guest %.1f ms, host %.1f ms, arena %.1f ms",
             guest_ns * 22000.0 / 1e6, host_ns * 22000.0 / 1e6, arena_ns * 22000.0 / 1e6);
    void_log_flush();
}
