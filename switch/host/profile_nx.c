/* Guest-side sampling profiler (diagnostic, off unless the build asks for it).
 *
 * The frame log says the console spends almost the whole frame inside lifted
 * x86 code, but it cannot say *which* lifted function.  This sampler answers
 * that: a background host thread reads g_cur_func (the VA the lifted code
 * records at every function entry when RECOMP_PROFILE_GUEST is defined) and
 * counts samples per function.
 *
 * It never touches guest state: a plain 32-bit read of a global, from a thread
 * that does not enter the guest machine.  Results go to a separate file so the
 * game's own log is not interleaved from two threads.
 *
 * Build with -DH5_GUEST_PROFILE=ON (see switch/CMakeLists.txt) and
 * -DRECOMP_PROFILE_GUEST for the generated code.
 */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include <switch.h>

extern uint32_t g_cur_func;

#define PROF_SLOTS 8192
#define PROF_TOP 40
#define PROF_PERIOD_NS 250000ull /* 250 us: ~4000 samples a second */
#define PROF_WINDOW_NS 5000000000ull

typedef struct {
    uint32_t va;
    uint32_t hits;
} prof_slot;

static prof_slot slots[PROF_SLOTS];
static uint32_t slot_count;
static uint64_t window_samples;
static uint64_t total_samples;
static uint64_t host_samples; /* g_cur_func == 0: inside the host layer */
static volatile int running;
static pthread_t thread;

static void prof_add(uint32_t va)
{
    if (!va) {
        ++host_samples;
        ++window_samples;
        ++total_samples;
        return;
    }
    uint32_t index = (va * 2654435761u) & (PROF_SLOTS - 1);
    for (uint32_t probe = 0; probe < PROF_SLOTS; ++probe) {
        prof_slot *slot = &slots[index];
        if (slot->va == va) {
            ++slot->hits;
            ++window_samples;
            ++total_samples;
            return;
        }
        if (!slot->va) {
            slot->va = va;
            slot->hits = 1;
            ++slot_count;
            ++window_samples;
            ++total_samples;
            return;
        }
        index = (index + 1) & (PROF_SLOTS - 1);
    }
    /* Table full: count it as host time so the percentages stay honest. */
    ++host_samples;
    ++window_samples;
    ++total_samples;
}

static void prof_report(FILE *out, int reset)
{
    if (!window_samples) return;
    double window = (double)window_samples;
    fprintf(out, "[guest] window: %llu samples, %llu with no lifted function\n",
            (unsigned long long)window_samples, (unsigned long long)host_samples);
    for (int rank = 0; rank < PROF_TOP; ++rank) {
        uint32_t best = 0, best_i = 0;
        for (uint32_t i = 0; i < PROF_SLOTS; ++i)
            if (slots[i].hits > best) { best = slots[i].hits; best_i = i; }
        if (!best) break;
        fprintf(out, "[guest] %6.2f%% %8u  sub_%08X\n",
                100.0 * (double)best / window, best, slots[best_i].va);
        slots[best_i].hits = 0;
    }
    fprintf(out, "[guest] cumulative: %llu samples total\n", (unsigned long long)total_samples);
    fflush(out);
    if (reset) {
        memset(slots, 0, sizeof slots);
        slot_count = 0;
        window_samples = 0;
        host_samples = 0;
    }
}

static void *prof_main(void *arg)
{
    (void)arg;
    FILE *out = fopen("sdmc:/switch/heroes5/userdata/guest_profile.log", "w");
    if (!out) {
        running = 0;
        return NULL;
    }
    fprintf(out, "[guest] sampling g_cur_func every %llu ns\n",
            (unsigned long long)PROF_PERIOD_NS);
    fflush(out);
    uint64_t window_start = 0;
    while (running) {
        /* Volatile read: the lifted code writes this from another thread. */
        prof_add(*(const volatile uint32_t *)&g_cur_func);
        svcSleepThread(PROF_PERIOD_NS);
        uint64_t now = svcGetSystemTick();
        /* 19.2 MHz system tick. */
        uint64_t elapsed = (now - window_start) * 1000000000ull / 19200000ull;
        if (elapsed >= PROF_WINDOW_NS) {
            prof_report(out, 1);
            window_start = now;
        }
    }
    prof_report(out, 1);
    fclose(out);
    return NULL;
}

void nx_profile_start(void)
{
    if (running) return;
    running = 1;
    if (pthread_create(&thread, NULL, prof_main, NULL) != 0) running = 0;
}

void nx_profile_stop(void)
{
    if (!running) return;
    running = 0;
    pthread_join(thread, NULL);
}
