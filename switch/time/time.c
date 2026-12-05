/*
 * Horizon generic-timer probe.
 *
 * The lifted x86 code reads the TSC through android/runtime/recomp_types.h,
 * whose __rdtsc() uses CNTVCT_EL0 (virtual counter) and CNTFRQ_EL0.  libnx
 * itself reads CNTPCT_EL0 (physical counter).  This NRO checks which of the
 * three registers are readable from EL0 on the running firmware and logs the
 * values to sdmc:/switch/heroes5/time.log, so a trap can be told apart from a
 * bad guest stack.
 */

#include <switch.h>
#include <stdio.h>
#include <stdint.h>
#include <stdarg.h>
#include <sys/stat.h>

#define APP_DIR  "sdmc:/switch/heroes5"
#define LOG_PATH APP_DIR "/time.log"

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

int main(int argc, char **argv)
{
    (void)argc; (void)argv;

    consoleInit(NULL);
    mkdir("sdmc:/switch", 0777);
    mkdir(APP_DIR, 0777);
    g_log = fopen(LOG_PATH, "w");
    out("timer probe");

    uint64_t freq = 0, pct = 0, pct2 = 0;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(freq));
    out("cntfrq_el0 = %llu", (unsigned long long)freq);
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(pct));
    out("cntpct_el0 = %llu", (unsigned long long)pct);
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(pct2));
    out("cntpct delta = %lld", (long long)(pct2 - pct));

    /* If the firmware traps the virtual counter, the process dies here and
     * the physical-counter lines above are already on the SD card. */
    uint64_t vct = 0, vct2 = 0;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(vct));
    out("cntvct_el0 = %llu", (unsigned long long)vct);
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(vct2));
    out("cntvct delta = %lld", (long long)(vct2 - vct));

    out("all three counters readable");
    out("press + to exit");
    PadState pad;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);
    while (appletMainLoop()) {
        padUpdate(&pad);
        u64 down = padGetButtonsDown(&pad);
        if (down & HidNpadButton_Plus) break;
        consoleUpdate(NULL);
    }
    if (g_log) fclose(g_log);
    consoleExit(NULL);
    return 0;
}
