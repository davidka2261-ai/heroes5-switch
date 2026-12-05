/* Small substitutions for the 0.9.1 host layer on Horizon.
 *
 * perf_diag.c is Android-only (system properties, <link.h>) and the native
 * units we left out of the migration base (AAudio output, particles, world
 * pose) are referenced from the host's init table.  With diagnostics off and
 * those natives off, every entry point is empty.
 *
 * port_settings.c drives the engine's own settings setter at 0x00C11900, which
 * this lift does not produce as a separate entry.  The comment there says the
 * engine keeps each value itself and the registered storage is only a mirror,
 * so a no-op that returns the way the original does (`ret 4`) is enough for the
 * migration base; our port reads its settings from env.cfg anyway. */
#include "host.h"
#include "perf_diag.h"

int void_diag_on = 0;
int void_frame_monitor_on = 0;

unsigned void_perf_options(void) { return 0; }

void void_perf_log_summary(void) {}

void void_frame_monitor(const void_frame_in *in) { (void)in; }

uint64_t void_diag_inject_pace(void) { return 0; }

void void_diag_egl(const char *egl_vendor, const char *egl_version, const char *gl_renderer,
                   const char *gl_version, int frame_timestamps, int presentation_time,
                   int fence_sync, int swap_interval_ok, int window_w, int window_h,
                   int render_w, int render_h)
{
    (void)egl_vendor; (void)egl_version; (void)gl_renderer; (void)gl_version;
    (void)frame_timestamps; (void)presentation_time; (void)fence_sync;
    (void)swap_interval_ok; (void)window_w; (void)window_h; (void)render_w; (void)render_h;
}

void void_diag_gpu_frame(uint32_t frame, int64_t gpu_ns, int64_t present_ns)
{
    (void)frame; (void)gpu_ns; (void)present_ns;
}

void void_fmod_output_init(void) {}
void void_particle_native_init(void) {}
void void_particle_spawn_native_init(void) {}
void void_worldpose_native_init(void) {}

void sub_00C11900(void)
{
    /* fastcall: ECX/EDX carry the name/value, one stack argument, ret 4 */
    g_esp += 4 + 4;
}
