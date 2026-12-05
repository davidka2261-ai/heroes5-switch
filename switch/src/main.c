/*
 * Heroes V on Nintendo Switch — stage 0 smoke test.
 *
 * Verifies the toolchain, display console, SD card access and input.
 * This is NOT the game yet. It prints diagnostics and waits for + to exit.
 *
 * Build: see switch/build.ps1
 * Install: copy heroes5.nro to SD:/switch/heroes5/
 */

#include <switch.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <sys/stat.h>

#define APP_DIR   "sdmc:/switch/heroes5"
#define LOG_PATH  APP_DIR "/hello.log"

static void log_line(FILE *f, const char *s)
{
    if (f) {
        fputs(s, f);
        fputc('\n', f);
        fflush(f);
    }
}

int main(int argc, char **argv)
{
    (void)argc;
    (void)argv;

    consoleInit(NULL);

    printf("\n  Heroes V on Switch — stage 0\n");
    printf("  ============================\n\n");

    /* --- SD card --- */
    mkdir("sdmc:/switch", 0777);
    mkdir(APP_DIR, 0777);

    FILE *log = fopen(LOG_PATH, "w");
    log_line(log, "heroes5 stage0 start");

    printf("SD path : %s\n", APP_DIR);

    /* Try to read an optional test file from the SD card. */
    FILE *probe = fopen(APP_DIR "/hello.txt", "r");
    if (probe) {
        char buf[256];
        size_t n = fread(buf, 1, sizeof(buf) - 1, probe);
        buf[n] = '\0';
        fclose(probe);
        printf("hello.txt: %s\n", buf);
        log_line(log, "hello.txt found");
    } else {
        printf("hello.txt: not found (optional)\n");
        log_line(log, "hello.txt missing (ok)");
    }

    /* --- Hardware info --- */
    u32 hosver = hosversionGet();
    printf("\nFirmware : %u.%u.%u%s\n", HOSVER_MAJOR(hosver), HOSVER_MINOR(hosver),
           HOSVER_MICRO(hosver), hosversionIsAtmosphere() ? " (Atmosphere)" : "");

    log_line(log, "console + SD + input initialized");

    printf("\nPress + to exit.\n");
    printf("Press A to write a marker to hello.log.\n");

    PadState pad;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);

    int frames = 0;
    while (appletMainLoop()) {
        padUpdate(&pad);
        u64 down = padGetButtonsDown(&pad);

        if (down & (HidNpadButton_Plus | HidNpadButton_Minus | HidNpadButton_B)) {
            break;
        }
        if (down & HidNpadButton_A) {
            log_line(log, "A pressed");
            printf("\nA pressed (logged)\n");
        }

        frames++;

        consoleUpdate(NULL);
    }

    printf("\nExiting. frames=%d\n", frames);
    log_line(log, "clean exit");

    if (log) {
        fclose(log);
    }

    consoleExit(NULL);
    return 0;
}
