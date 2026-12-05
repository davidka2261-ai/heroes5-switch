/* Runtime switch for the hand-written native blocks.
 *
 * Upstream keeps a per-function switch file (native_mode.h); this is the same
 * idea for the ring-maintenance kernel: `userdata/native-ring-original` in
 * the game data directory makes the process keep the lifted bodies.  The file
 * is read once at startup, before the guest runs, and the generated code then
 * reads a plain int (a function call per invocation would cost more than the
 * block saves -- the ring body is called hundreds of thousands of times).
 */
#include "host.h"
#include <stdio.h>
#include <string.h>

/* 1 = run nx_sub_00B26920, 0 = keep the lifted bodies. */
int void_native_ring_enabled = 1;

void void_native_ring_init(const char *data_dir)
{
    char path[1024];
    FILE *file = NULL;

    if (data_dir && data_dir[0]) {
        int length = snprintf(path, sizeof path, "%s/native-ring-original", data_dir);
        if (length > 0 && (size_t)length < sizeof path)
            file = fopen(path, "rb");
    }
    void_native_ring_enabled = file ? 0 : 1;
    if (file) fclose(file);
    void_log("[native] ring maintenance (00B26920/00B22390): %s",
             void_native_ring_enabled ? "native"
                                      : "original (native-ring-original present)");
}

/* Same idea for the CRT heap fast paths (generate.py, native_crt_heap_body):
 * `userdata/native-heap-original` keeps the lifted malloc/free, which is the
 * A/B switch for the lookaside pop/push. */
int void_native_heap_enabled = 1;

void void_native_heap_init(const char *data_dir)
{
    char path[1024];
    FILE *file = NULL;

    if (data_dir && data_dir[0]) {
        int length = snprintf(path, sizeof path, "%s/native-heap-original", data_dir);
        if (length > 0 && (size_t)length < sizeof path)
            file = fopen(path, "rb");
    }
    void_native_heap_enabled = file ? 0 : 1;
    if (file) fclose(file);
    void_log("[native] CRT heap fast paths (malloc/free): %s",
             void_native_heap_enabled ? "native"
                                      : "original (native-heap-original present)");
}
