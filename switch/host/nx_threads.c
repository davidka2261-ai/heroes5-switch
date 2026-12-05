/* New host threads and the x28 guest base (H5_GUEST_BASE_REG).
 *
 * With the guest base in x28, every thread that can touch guest memory must
 * start with x28 = g_guest_base.  The main thread gets it from
 * void_guest_reserve(); threads created with pthread_create start with x28 = 0,
 * because the kernel gives a new thread a fresh register context.  Wrapping
 * pthread_create (linker --wrap) covers every host thread in one place: guest
 * threads (threads.c), the dsound mixer (which reads guest PCM), the script
 * runner, the timer thread and the VPN resolver.
 *
 * The trampoline only reads host memory before setting the register, so it is
 * safe on a thread whose x28 is still zero.
 *
 * Cores: the console gives an application three of them.  With the 0.9.1
 * submission thread there are two hot threads: the game (guest + COM
 * recording) and the GLES render thread.  The first presented frame marks the
 * render thread; from then on the game gets core 0 alone, the render thread
 * core 1, and the side threads (audio mixer, Lua timers, network resolver)
 * cores 2 and 3.  Before that, the render thread and the driver threads it
 * creates during EGL setup inherit the process mask, so nouveau's threads are
 * not confined to the game's core.  VOID_THREAD_CORES=0 disables it.
 */
#define _GNU_SOURCE
#include "host.h"
#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <switch.h>

#define NX_THREAD_MAX 24

typedef struct {
    void *(*fn)(void *);
    void *arg;
} nx_thread_start;

extern int __real_pthread_create(pthread_t *thread, const pthread_attr_t *attr,
                                 void *(*fn)(void *), void *arg);

static Handle nx_thread_handle[NX_THREAD_MAX];
static int nx_thread_count;
static int nx_thread_index;      /* per thread, assigned on entry */
static Handle nx_render_handle;  /* set on the first presented frame */
static Handle nx_game_handle;    /* the thread that runs the game loop */

/* Record the game thread early: it must be pinned only after the render
 * thread finished EGL setup, or the driver's own threads inherit the pin. */
void nx_mark_game_thread(void) { nx_game_handle = threadGetCurHandle(); }

static void nx_log_thread_cores(int index)
{
    s32 ideal = -1;
    u64 mask = 0;
    Result rc = svcGetThreadCoreMask(&ideal, &mask, threadGetCurHandle());
    if (R_FAILED(rc))
        void_log("[switch] pthread #%d: core mask unavailable (%08X)", index, (unsigned)rc);
    else
        void_log("[switch] pthread #%d: ideal core %d, affinity mask %llX", index, (int)ideal,
                 (unsigned long long)mask);
}

/* Side threads take the cores the process is actually allowed to use, minus
 * the two the game and the render thread own.  New threads are pinned here
 * from their first instruction: a driver thread Mesa creates while the render
 * thread is setting up EGL inherits the render thread's mask, so keeping that
 * setup on the side core keeps nouveau's threads off the game's core. */
static u32 nx_rt_core = 0, nx_game_core = 2;
static void nx_cores_init(void);

static u32 nx_side_core(int index)
{
    nx_cores_init();
    static u32 allowed;
    if (!allowed) {
        u64 mask = 0;
        if (R_FAILED(svcGetInfo(&mask, InfoType_CoreMask, CUR_PROCESS_HANDLE, 0)) || !mask)
            mask = 0x7;
        allowed = (u32)mask;
        if (!allowed) allowed = 0x4;
    }
    u32 cores[4];
    int n = 0;
    for (u32 c = 0; c < 4; ++c)
        if ((allowed & (1u << c)) && c != nx_rt_core && c != nx_game_core) cores[n++] = c;
    return n ? cores[index % n] : 2u;
}

static u32 nx_env_core(const char *name, u32 fallback, int avoid)
{
    const char *v = getenv(name);
    if (!v || !*v) return fallback;
    char *end = NULL;
    long n = strtol(v, &end, 10);
    if (!end || *end || n < 0 || n > 3) return fallback;
    u64 mask = 0;
    if (R_FAILED(svcGetInfo(&mask, InfoType_CoreMask, CUR_PROCESS_HANDLE, 0)) || !mask)
        mask = 0x7;
    if (!(mask & (1u << n))) {
        void_log("[switch] core %ld is outside the process mask %llX; using %u",
                 n, (unsigned long long)mask, fallback);
        return fallback;
    }
    if ((int)n == avoid) return fallback;
    return (u32)n;
}

/* The core mapping comes from env.cfg; read it on first use so even the
 * render thread's EGL setup (which happens before the first present) knows the
 * side core its driver threads should inherit. */
static void nx_cores_init(void)
{
    static int ready;
    if (ready) return;
    ready = 1;
    u32 rt = nx_env_core("VOID_RT_CORE", 0, -1);
    u32 game = nx_env_core("VOID_GAME_CORE", 2, (int)rt);
    if (game == rt) game = rt == 0 ? 1 : 0;
    nx_rt_core = rt; nx_game_core = game;
}

/* Called on a new thread before its function runs; the render thread is moved
 * to its own core at the first present. */
static void nx_pin_provisional(Handle self, int index)
{
    const char *off = getenv("VOID_THREAD_CORES");
    if (off && off[0] == '0') return;
    if (!self || self == nx_render_handle) return;
    u32 core = nx_side_core(index);
    Result rc = svcSetThreadCoreMask(self, (s32)core, 1u << core);
    void_log("[switch] pthread #%d -> core %u (%08X)", index, core, (unsigned)rc);
}

static void nx_pin_side_thread(Handle self, int index)
{
    const char *off = getenv("VOID_THREAD_CORES");
    if (off && off[0] == '0') return;
    if (!nx_render_handle || !self || self == nx_render_handle) return;
    u32 core = nx_side_core(index);
    Result rc = svcSetThreadCoreMask(self, (s32)core, 1u << core);
    void_log("[switch] pthread #%d -> core %u (%08X)", index, core, (unsigned)rc);
}

static void *nx_thread_entry(void *p)
{
    nx_thread_start start = *(nx_thread_start *)p;
    free(p);
    nx_guest_base_enter();
    nx_set_tpidr_el0();
    int index = nx_thread_index++;
    Handle self = threadGetCurHandle();
    if (index + 1 > nx_thread_count) nx_thread_count = index + 1;
    if (index < NX_THREAD_MAX && self) nx_thread_handle[index] = self;
    nx_log_thread_cores(index);
    /* Every new thread starts on a side core; the render thread moves to its
     * own core at the first present, and the driver threads it creates during
     * EGL setup keep the side core. */
    nx_pin_provisional(self, index);
    return start.fn(start.arg);
}

/* Called from the first presented frame: the calling thread is the renderer. */
void nx_mark_render_thread(void)
{
    static int done;
    if (done) return;
    done = 1;
    const char *off = getenv("VOID_THREAD_CORES");
    if (off && off[0] == '0') return;

    Handle self = threadGetCurHandle();
    nx_render_handle = self;
    nx_cores_init();
    /* The calling thread is the GLES submission thread.  It runs apart from
     * the game; the mapping is env-overridable (VOID_GAME_CORE/VOID_RT_CORE)
     * for an A/B without a rebuild. */
    u32 rt_core = nx_rt_core, game_core = nx_game_core;

    Result rc = svcSetThreadCoreMask(self, (s32)rt_core, 1u << rt_core);
    void_log("[switch] render thread -> core %u (%08X)", rt_core, (unsigned)rc);

    if (nx_game_handle) {
        rc = svcSetThreadCoreMask(nx_game_handle, (s32)game_core, 1u << game_core);
        void_log("[switch] game thread -> core %u (%08X)", game_core, (unsigned)rc);
    }

    for (int i = 0; i < nx_thread_count && i < NX_THREAD_MAX; ++i) {
        Handle handle = nx_thread_handle[i];
        if (!handle || handle == self) continue;
        u32 core = nx_side_core(i);
        u32 mask = 1u << core;
        rc = svcSetThreadCoreMask(handle, (s32)core, mask);
        void_log("[switch] pthread handle %08X -> core %u (%08X)", (unsigned)handle, core, (unsigned)rc);
    }
    void_log("[switch] cores: game %u, render %u, side %u", nx_game_core, nx_rt_core, nx_side_core(0));
}

int __wrap_pthread_create(pthread_t *thread, const pthread_attr_t *attr,
                          void *(*fn)(void *), void *arg)
{
    nx_thread_start *start = malloc(sizeof *start);
    if (!start) return ENOMEM;
    start->fn = fn;
    start->arg = arg;
    int rc = __real_pthread_create(thread, attr, nx_thread_entry, start);
    if (rc) free(start);
    return rc;
}
