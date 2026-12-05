/* Nintendo Switch platform glue.
 *
 * This replaces android/host/android_main.c: the activity, its ANativeWindow,
 * JNI surface lifecycle and touch overlay are gone.  The default libnx
 * NWindow is always present, so the renderer's window queries are stable; the
 * pad and the touchscreen feed the same host input state the Android build
 * fills from Java.
 *
 * The EGL context itself is created by the engine's GLES backend
 * (android/host/d3d9_gl.c) through these window hooks; nothing here touches
 * EGL. */
#define _GNU_SOURCE
#include "host.h"
#include "input.h"
#include "touch.h"
#include "perf_diag.h"

#include <switch.h>
#include <switch/applets/swkbd.h>
#include <switch/runtime/util/utf.h>
#include <math.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

/* Generated code keeps the last guest entries in these globals (RECOMP_TRACE
 * is on in this build).  The watchdog below reads them from a host thread
 * when presents stop, so a freeze names the guest function instead of only
 * ending the log. */
extern uint32_t g_cur_func;
extern uint32_t g_enter_trace[];
extern uint32_t g_enter_idx;

/* Manual software-keyboard request (left-stick click); pumped on the game
 * thread by touch_engine.c. */
void void_switch_keyboard_request(void);

/* Two sizes, on purpose.  `display_*` is the physical NWindow (what the EGL
 * surface is created with, and what touch coordinates are measured against);
 * `render_*` is what the engine is told the display is, so its window and UI
 * are laid out there.  The engine renders the profile's own resolution
 * (1280x768 on this install) in both modes.  Handheld fits that frame into a
 * 720p window; docked the window is 1080p and the present FSR-upscales the
 * frame to fill it (host/upscale_nx.c). */
static int display_width = 1280, display_height = 720;
static int render_width = 1280, render_height = 720;
static int docked_state = -1;              /* -1 unknown, 0 handheld, 1 docked */
static _Atomic uint32_t nx_frames_presented;
static pthread_t nx_watchdog_thread;
static int nx_watchdog_started;

void void_android_set_render_size(int width, int height)
{
    if (width > 0 && height > 0) { render_width = width; render_height = height; }
}

/* The physical window, in pixels.  d3d9_gl.c's window_size() uses this for the
 * present fit: the console's EGL reports 0x0 for a window surface, so the
 * NWindow is the only source of the real size. */
int void_android_window_pixels(int *w, int *h)
{
    NWindow *win = nwindowGetDefault();
    u32 width = 0, height = 0;
    if (R_SUCCEEDED(nwindowGetDimensions(win, &width, &height)) && width && height) {
        display_width = (int)width;
        display_height = (int)height;
    }
    /* nw->default_* is the layer size reported by the compositor at connect:
     * it shows whether a resize reached the screen or only the buffers. */
    static u32 seen_w, seen_h;
    if (win->default_width && win->default_height &&
        (win->default_width != seen_w || win->default_height != seen_h)) {
        seen_w = win->default_width;
        seen_h = win->default_height;
        void_log("[switch] layer: %ux%u (%s), buffer %dx%d",
                 seen_w, seen_h, (seen_w >= 1920 || seen_h >= 1080) ? "1080p" : "720p",
                 display_width, display_height);
    }
    *w = display_width;
    *h = display_height;
    return *w > 0 && *h > 0;
}

#if H5_PGO_DUMP
/* main_nx.c: writes the lifted code's profile and packs it for the PC. */
void nx_pgo_dump_periodic(void);
#endif
/* bench_nx.c: guest heap microbenchmarks, enabled with H5_BENCH=1. */
void nx_bench_tick(void);
/* nx_threads.c: called from the first presented frame, marks the renderer. */
void nx_mark_render_thread(void);

/* ------------------------------------------------------------ launcher */
/* The Android build reports these to its activity; the NRO has no launcher. */
void void_android_return_to_launcher(void) {}
void void_android_gamepad_help(void) {}
void void_android_switch_game(void) {}
int void_android_take_game_switch(void) { return 0; }
void void_android_process_exit(void) {}

/* -------------------------------------------------------------- window */
int void_android_display_size(int *w, int *h)
{
    /* What the engine is told the display is: the render size, so its window
     * and backbuffer are laid out there.  The physical size is
     * void_android_window_pixels(). */
    *w = render_width;
    *h = render_height;
    return *w > 0 && *h > 0;
}

int void_android_render_ready(void)
{
    /* The console's window does not go away while the process runs. */
    return 1;
}

void *void_android_window(void)
{
    return nwindowGetDefault();
}

/* Bumped when the operation mode changes: follow_window() in d3d9_gl.c
 * rebuilds the EGL surface for the new window size. */
static uint32_t window_serial = 1;
/* A resize that had to wait for the old EGL surface to be destroyed. */
static int resize_pending, resize_width, resize_height;

void *void_android_window_current(uint32_t *serial, int wait)
{
    (void)wait;
    if (serial) *serial = window_serial;
    return nwindowGetDefault();
}

/* ------------------------------------------------------------ dock mode */
/* libnx's appletGetOperationMode() is only a cache that appletMainLoop() fills
 * when the system sends OperationModeChanged, and an NRO started from the
 * album never gets that notification: the cache stays "handheld" while the
 * console sits in the dock.  Three signals are queried directly instead:
 *
 *   - ICommonStateGetter::GetOperationMode (cmd 5) over IPC, the same command
 *     libnx caches but asked every time: 0 handheld, 1 console;
 *   - appletGetCradleStatus(), the dock's own status bit;
 *   - viGetDisplayResolution("Default"), the output size: 1920x1080 docked,
 *     1280x720 handheld.
 *
 * Any signal that says docked wins, because an applet-mode process may pin the
 * first two to handheld while the output still changes.  H5_DOCK=1/0 in
 * env.cfg overrides all of them. */

static ViDisplay nx_display;
static int nx_display_open;               /* 0 untried, 1 open, -1 failed */
static Result nx_display_rc;              /* the error that closed it, once */

static int vi_output_pixels(int *w, int *h, Result *rc_out)
{
    *w = *h = 0;
    if (!nx_display_open) {
        Result rc = viInitialize(ViServiceType_Default);
        if (R_FAILED(rc)) { nx_display_open = -1; nx_display_rc = rc; }
        else {
            rc = viOpenDefaultDisplay(&nx_display);
            nx_display_open = R_SUCCEEDED(rc) ? 1 : -1;
            nx_display_rc = rc;
        }
    }
    *rc_out = nx_display_rc;
    if (nx_display_open < 0) return 0;
    s32 dw = 0, dh = 0;
    Result rc = viGetDisplayResolution(&nx_display, &dw, &dh);
    *rc_out = rc;
    if (R_FAILED(rc) || dw <= 0 || dh <= 0) return 0;
    *w = (int)dw;
    *h = (int)dh;
    return 1;
}

/* The cached accessor, bypassed: one IPC round trip.  -1 when unavailable. */
static int applet_mode_ipc(void)
{
    Service *srv = appletGetServiceSession_CommonStateGetter();
    u8 mode = 0;
    if (!srv || !serviceIsActive(srv)) return -1;
    serviceAssumeDomain(srv);
    if (R_FAILED(serviceDispatchOut(srv, 5, mode))) return -1;
    return mode;
}

/* appletGetAppletResourceUserId() is what makes libnx create a managed
 * (applet-owned) display layer instead of a stray one, and that decides who
 * owns the layer size.  Logged, not guessed from the core mask. */
static int aruid_present(void)
{
    return appletGetAppletResourceUserId() != 0;
}

int void_android_docked(void)
{
    int vi_w = 0, vi_h = 0, docked = 0;
    Result vi_rc = 0;
    int vi_ok = vi_output_pixels(&vi_w, &vi_h, &vi_rc);
    int raw = applet_mode_ipc();
    u8 cradle = 0;
    Result cradle_rc = appletGetCradleStatus(&cradle);
    const char *force = getenv("H5_DOCK");
    const char *why;

    if (force && (force[0] == '0' || force[0] == '1')) {
        docked = force[0] == '1';
        why = "forced by H5_DOCK";
    } else {
        if (raw == 1 || (R_SUCCEEDED(cradle_rc) && cradle) ||
            (vi_ok && (vi_w > 1280 || vi_h > 720)))
            docked = 1;
        why = docked ? "dock signal" : "no dock signal";
    }
    /* One line per transition, not per poll: the values are here whenever the
     * mode changes, so a wrong decision is still diagnosable. */
    static int logged = -1;
    if (docked != logged) {
        logged = docked;
        void_log("[switch] display: %s (%s; raw %d, cradle %d/0x%X, vi %dx%d/0x%X, %s)",
                 docked ? "docked" : "handheld", why, raw,
                 R_SUCCEEDED(cradle_rc) ? (int)cradle : -1, (unsigned)cradle_rc,
                 vi_w, vi_h, (unsigned)vi_rc,
                 aruid_present() ? "applet layer" : "application layer");
    }
    return docked;
}

/* Docked the window becomes 1080p while the engine keeps rendering the
 * profile's resolution and the present FSR-upscales; handheld is a 720p
 * window with the same frame fitted into it. */
void void_android_apply_window(int docked, int force)
{
    if (!force && docked == docked_state) return;
    docked_state = docked;
    display_width = docked ? 1920 : 1280;
    display_height = docked ? 1080 : 720;
    NWindow *win = nwindowGetDefault();
    /* libnx refuses to change the window once a buffer has been configured
     * (LibnxError_AlreadyInitialized, 0xF59); that is why the earlier live
     * switch silently did nothing.  nwindowReleaseBuffers() disconnects the
     * buffer queue and resets the dimensions, so the set goes through -- but
     * the EGL surface that owns those buffers has to go first, and that
     * happens in follow_window().  Window ack runs right after it. */
    Result rc = nwindowSetDimensions(win, (u32)display_width, (u32)display_height);
    if (R_FAILED(rc)) {
        resize_pending = 1;
        resize_width = display_width;
        resize_height = display_height;
    }
    ++window_serial;
    u32 got_w = 0, got_h = 0;
    nwindowGetDimensions(win, &got_w, &got_h);
    if (got_w && got_h) { display_width = (int)got_w; display_height = (int)got_h; }
    void_log("[switch] display %s: window %dx%d (set 0x%X%s), render %dx%d%s",
             docked ? "docked" : "handheld", display_width, display_height,
             (unsigned)rc, R_SUCCEEDED(rc) ? "" : ", deferred",
             render_width, render_height, docked ? ", FSR upscale" : "");
    /* One line if the compositor keeps the layer smaller than the docked
     * output: the picture then sits in a corner of the TV.  nw->default_* is
     * the layer size reported at the last connect (the [switch] layer line
     * prints it on every change). */
    static int warned;
    if (docked && win->default_width && win->default_height &&
        (win->default_width < 1920 || win->default_height < 1080) && !warned) {
        warned = 1;
        void_log("[switch] display: the compositor kept the layer at %ux%u while "
                 "the buffer is %dx%d", win->default_width, win->default_height,
                 display_width, display_height);
    }
}

/* Called once a second from void_android_frame_presented(): dock and handheld
 * are followed live, without restarting the game. */
void void_android_update_window(void)
{
    void_android_apply_window(void_android_docked(), 0);
}

void void_android_window_ack(uint32_t serial)
{
    (void)serial;
    if (!resize_pending) return;
    resize_pending = 0;
    NWindow *win = nwindowGetDefault();
    /* The old surface is gone at this point (follow_window destroys it before
     * the first ack); dropping the buffers lets nwindowSetDimensions through
     * and the new surface is created with the requested size. */
    Result rel = nwindowReleaseBuffers(win);
    Result set = nwindowSetDimensions(win, (u32)resize_width, (u32)resize_height);
    u32 got_w = 0, got_h = 0;
    nwindowGetDimensions(win, &got_w, &got_h);
    void_log("[switch] display: resize %dx%d (release 0x%X, set 0x%X, buffer %ux%u, "
             "layer %ux%u)", resize_width, resize_height, (unsigned)rel,
             (unsigned)set, got_w, got_h, win->default_width, win->default_height);
}

/* --------------------------------------------------------------- input */
static PadState pad;
static int pad_ready;
static int touch_down;
static int touch_x, touch_y;
static int touch_start_x, touch_start_y, touch_dragged;
/* A finger that moves further than this is a drag, not a tap (game pixels). */
#define TOUCH_DRAG_PX 12
static int mouse_left_down;
static int minus_click;
static int minus_save;
static uint64_t last_input_ns;

/* files.c (generated): nonzero while the engine has a movie .ogg open. */
int void_file_movie_active(void);

/* Physical window pixels -> game backbuffer pixels, undoing the
 * aspect-preserving fit the GL present applies. */
static void physical_to_game(float px, float py, int *gx, int *gy)
{
    int w = 0, h = 0;
    void_input_screen_size(&w, &h);
    int sw = display_width, sh = display_height;
    *gx = *gy = 0;
    if (w <= 0 || h <= 0 || sw <= 0 || sh <= 0) return;
    float scale = (float)sw / (float)w;
    if ((float)sh / (float)h < scale) scale = (float)sh / (float)h;
    float ox = ((float)sw - (float)w * scale) * 0.5f;
    float oy = ((float)sh - (float)h * scale) * 0.5f;
    int x = (int)((px - ox) / scale);
    int y = (int)((py - oy) / scale);
    *gx = x < 0 ? 0 : x >= w ? w - 1 : x;
    *gy = y < 0 ? 0 : y >= h ? h - 1 : y;
}

static void touch_release(void)
{
    if (mouse_left_down) { void_input_mouse_button(0, 0); mouse_left_down = 0; }
    touch_down = 0;
}

/* Touch as a mouse: a tap clicks where the finger lifted, a drag moves the
 * cursor without holding a button (a held button would make every drag a
 * selection or a camera grab in this engine).  The absolute warp keeps the
 * cursor under the finger; relative motion drifted once the finger left the
 * screen edge. */
static void poll_touchscreen_legacy(void)
{
    HidTouchScreenState state;
    memset(&state, 0, sizeof state);
    hidGetTouchScreenStates(&state, 1);

    if (state.count > 0) {
        int gx, gy;
        physical_to_game(state.touches[0].x, state.touches[0].y, &gx, &gy);
        if (!touch_down) {
            touch_down = 1;
            touch_dragged = 0;
            touch_start_x = gx;
            touch_start_y = gy;
        } else {
            int dx = gx - touch_start_x, dy = gy - touch_start_y;
            if (dx > TOUCH_DRAG_PX || dx < -TOUCH_DRAG_PX ||
                dy > TOUCH_DRAG_PX || dy < -TOUCH_DRAG_PX)
                touch_dragged = 1;
        }
        void_input_mouse_warp(gx, gy);
        touch_x = gx;
        touch_y = gy;
    } else if (touch_down) {
        /* Lift: a tap is a click at the finger, a drag is only cursor motion. */
        if (!touch_dragged) {
            void_input_mouse_warp(touch_x, touch_y);
            void_touch_text_pick((float)touch_x, (float)touch_y);
            void_input_mouse_button(0, 1);
            void_input_mouse_button(0, 0);
        }
        touch_down = 0;
        touch_dragged = 0;
    }
    touch_release();
}

/* ------------------------------------------------------------ touch v2
 *
 * The gesture model follows the Heroes III Switch port (VCMI,
 * client/eventsSDL/InputSourceTouch.cpp): a tap is a left click, a second
 * quick tap a double click, a long press a right click (object info), one
 * finger drags the camera and two fingers transform it.  The camera uses the
 * engine's own mouse bindings from input.cfg (right-drag strafes/advances,
 * left-drag rotates/pitches, wheel zooms), so nothing here depends on a game
 * address.  H5_TOUCH=0 restores the old cursor-warp behaviour.
 */
#define NX_TOUCH_TAP_PX   14
#define NX_TOUCH_LONG_NS  500000000ull
#define NX_TOUCH_PINCH    0.10f
#define NX_TOUCH_ARM_PX   4

enum { NX_TOUCH_IDLE, NX_TOUCH_TAP, NX_TOUCH_PAN, NX_TOUCH_LONG, NX_TOUCH_CAMERA, NX_TOUCH_IGNORE };

typedef struct { int x, y; } nx_touch_point;
static int nx_touch_count, nx_touch_mode;
static int nx_tap_x, nx_tap_y, nx_last_x, nx_last_y;
static uint64_t nx_tap_down_ns;
static int nx_right_down;
static int nx_cam_cx, nx_cam_cy;
static float nx_cam_dist, nx_cam_angle;
static int nx_rot_key, nx_pitch_key, nx_zoom_key, nx_ctrl_down;
static int nx_rot_dir, nx_pitch_dir, nx_zoom_dir;
static uint64_t nx_rot_until, nx_pitch_until, nx_zoom_until;

/* The engine's visible set explodes while the camera moves and settles again
 * when it stops, so a continuous key hold keeps every frame heavy.  A duty
 * cycle (H5_CAM_DUTY < 100) moves the camera in short steps and leaves the
 * in-between frames light; 100 keeps the old continuous behaviour. */
static int nx_cam_duty = -1;
static int nx_camera_gate(uint64_t now)
{
    if (nx_cam_duty < 0) {
        const char *v = getenv("H5_CAM_DUTY");
        nx_cam_duty = v ? atoi(v) : 100;
        if (nx_cam_duty < 10 || nx_cam_duty > 100) nx_cam_duty = 100;
    }
    if (nx_cam_duty >= 100) return 1;
    return (now / 1000000ull) % 250ull < (uint64_t)nx_cam_duty;
}
static int nx_touch_log;

static int nx_touch_enabled(void)
{
    static int enabled = -1;
    if (enabled < 0) {
        const char *v = getenv("H5_TOUCH");
        enabled = (v && v[0] == '0') ? 0 : 1;
        const char *l = getenv("H5_TOUCH_LOG");
        nx_touch_log = l && l[0] == '1';
    }
    return enabled;
}

static void nx_touch_buttons_release(void)
{
    if (nx_right_down) { void_input_mouse_button(1, 0); nx_right_down = 0; }
}

static void nx_key_switch(int *held, int want)
{
    if (*held == want) return;
    if (*held) void_input_key((uint32_t)*held, 0);
    *held = want;
    if (*held) void_input_key((uint32_t)*held, 1);
}

/* Rotate/pitch are the engine's Ctrl+arrow bindings, zoom its PG_UP/PG_DOWN
 * (the same keys the pad uses), so the response is smooth and independent of
 * mouse-drag sensitivity. */
static void nx_touch_camera_apply(uint64_t now)
{
    int rot = now && now < nx_rot_until ? nx_rot_dir : 0;
    int pitch = now && now < nx_pitch_until ? nx_pitch_dir : 0;
    int zoom = now && now < nx_zoom_until ? nx_zoom_dir : 0;
    int old_rot = nx_rot_key, old_pitch = nx_pitch_key, old_zoom = nx_zoom_key;

    if (!nx_camera_gate(now)) { rot = pitch = zoom = 0; }

    if ((rot || pitch) && !nx_ctrl_down) { void_input_key(0x11, 1); nx_ctrl_down = 1; }
    nx_key_switch(&nx_rot_key, rot);
    nx_key_switch(&nx_pitch_key, pitch);
    nx_key_switch(&nx_zoom_key, zoom);
    if (!rot && !pitch && nx_ctrl_down) { void_input_key(0x11, 0); nx_ctrl_down = 0; }

    if (nx_touch_log && (old_rot != nx_rot_key || old_pitch != nx_pitch_key || old_zoom != nx_zoom_key))
        void_log("[touch] camera rot=%d pitch=%d zoom=%d", nx_rot_key, nx_pitch_key, nx_zoom_key);
}

static void nx_touch_camera_release(void)
{
    nx_rot_until = nx_pitch_until = nx_zoom_until = 0;
    nx_touch_camera_apply(0);
}

static int nx_touch_read(nx_touch_point out[2])
{
    HidTouchScreenState state;
    memset(&state, 0, sizeof state);
    hidGetTouchScreenStates(&state, 1);
    int n = state.count;
    if (n > 2) n = 2;
    for (int i = 0; i < n; ++i)
        physical_to_game(state.touches[i].x, state.touches[i].y, &out[i].x, &out[i].y);
    return n;
}

static void nx_touch_click(int x, int y, int button)
{
    void_input_mouse_warp(x, y);
    if (button == 0) void_touch_text_pick((float)x, (float)y);
    void_input_mouse_button(button, 1);
    void_input_mouse_button(button, 0);
    if (nx_touch_log) void_log("[touch] click %d at %d,%d", button, x, y);
}

static void nx_touch_single(const nx_touch_point *p, uint64_t now)
{
    if (nx_touch_count == 0) {
        nx_touch_mode = NX_TOUCH_TAP;
        nx_tap_x = p->x; nx_tap_y = p->y;
        nx_tap_down_ns = now;
        return;
    }
    if (nx_touch_mode == NX_TOUCH_TAP) {
        int dx = p->x - nx_tap_x, dy = p->y - nx_tap_y;
        if (dx * dx + dy * dy > NX_TOUCH_TAP_PX * NX_TOUCH_TAP_PX) {
            nx_touch_mode = NX_TOUCH_PAN;
            nx_last_x = p->x; nx_last_y = p->y;
            void_input_mouse_warp(p->x, p->y);
            void_input_mouse_button(1, 1); nx_right_down = 1;
            if (nx_touch_log) void_log("[touch] pan from %d,%d", p->x, p->y);
        } else if (now - nx_tap_down_ns >= NX_TOUCH_LONG_NS) {
            nx_touch_mode = NX_TOUCH_LONG;
            void_input_mouse_warp(p->x, p->y);
            void_input_mouse_button(1, 1); nx_right_down = 1;
            if (nx_touch_log) void_log("[touch] long press at %d,%d", p->x, p->y);
        }
    } else if (nx_touch_mode == NX_TOUCH_PAN) {
        int dx = p->x - nx_last_x, dy = p->y - nx_last_y;
        if (dx || dy) {
            void_input_mouse_move(dx, dy);
            nx_last_x = p->x; nx_last_y = p->y;
        }
    }
}

static void nx_touch_camera_begin(const nx_touch_point p[2])
{
    nx_touch_mode = NX_TOUCH_CAMERA;
    nx_cam_cx = (p[0].x + p[1].x) / 2;
    nx_cam_cy = (p[0].y + p[1].y) / 2;
    float dx = (float)(p[0].x - p[1].x), dy = (float)(p[0].y - p[1].y);
    nx_cam_dist = sqrtf(dx * dx + dy * dy);
    if (nx_cam_dist < 1) nx_cam_dist = 1;
    nx_cam_angle = atan2f(dy, dx);
    nx_rot_until = nx_pitch_until = nx_zoom_until = 0;
    nx_rot_dir = nx_pitch_dir = nx_zoom_dir = 0;
    if (nx_touch_log) void_log("[touch] two fingers at %d,%d dist %.0f", nx_cam_cx, nx_cam_cy, nx_cam_dist);
}

static void nx_touch_camera(const nx_touch_point p[2])
{
    uint64_t now = void_monotonic_ns();
    int cx = (p[0].x + p[1].x) / 2, cy = (p[0].y + p[1].y) / 2;
    int dx = cx - nx_cam_cx, dy = cy - nx_cam_cy;
    float fdx = (float)(p[0].x - p[1].x), fdy = (float)(p[0].y - p[1].y);
    float dist = sqrtf(fdx * fdx + fdy * fdy);
    float angle = atan2f(fdy, fdx);
    int moved = dx > 5 || dx < -5 || dy > 5 || dy < -5;

    /* The pair's angle around its centre turns the camera; a held anchor and
     * a moving second finger is the natural two-finger orbit. */
    float da = angle - nx_cam_angle;
    if (da > 3.14159265f) da -= 6.2831853f;
    else if (da < -3.14159265f) da += 6.2831853f;
    if (da > 0.02f) { nx_rot_dir = 0x27; nx_rot_until = now + 180000000ull; }
    else if (da < -0.02f) { nx_rot_dir = 0x25; nx_rot_until = now + 180000000ull; }

    /* Vertical travel of the centre tilts it (the PC's right-drag pitch), it
     * is not a zoom. */
    if (dy > 2) { nx_pitch_dir = 0x28; nx_pitch_until = now + 180000000ull; }
    else if (dy < -2) { nx_pitch_dir = 0x26; nx_pitch_until = now + 180000000ull; }

    /* Distance changes zoom only when the pair's centre is still: a pinch.
     * Moving the pair (yaw/pitch) only refreshes the reference distance, so
     * it cannot spray zoom steps into the camera. */
    if (nx_cam_dist > 1 && !moved) {
        float ratio = dist / nx_cam_dist;
        if (ratio > 1.04f) {
            nx_zoom_dir = 0x22;
            nx_zoom_until = now + 180000000ull;
            nx_cam_dist = dist;
        } else if (ratio < 0.96f) {
            nx_zoom_dir = 0x21;
            nx_zoom_until = now + 180000000ull;
            nx_cam_dist = dist;
        }
    } else if (moved) {
        nx_cam_dist = dist;
    }

    nx_cam_cx = cx; nx_cam_cy = cy; nx_cam_angle = angle;
    nx_touch_camera_apply(now);
}

static void nx_touch_lift(void)
{
    if (nx_touch_mode == NX_TOUCH_TAP) {
        nx_touch_click(nx_tap_x, nx_tap_y, 0);
    } else if (nx_touch_mode == NX_TOUCH_LONG) {
        void_input_mouse_button(1, 0); nx_right_down = 0;
    }
    nx_touch_camera_release();
    nx_touch_buttons_release();
    nx_touch_mode = NX_TOUCH_IDLE;
    nx_touch_count = 0;
}

static void poll_touchscreen_v2(void)
{
    nx_touch_point p[2];
    int n = nx_touch_read(p);
    uint64_t now = void_monotonic_ns();

    if (n == 0) {
        if (nx_touch_count > 0) nx_touch_lift();
        nx_touch_count = 0;
        return;
    }
    if (n == 1) {
        if (nx_touch_count == 2) {
            /* The second finger left: end the camera, ignore the rest. */
            nx_touch_camera_release();
            nx_touch_buttons_release();
            nx_touch_mode = NX_TOUCH_IGNORE;
        }
        if (nx_touch_mode == NX_TOUCH_IGNORE) { nx_touch_count = 1; return; }
        nx_touch_single(&p[0], now);
    } else {
        if (nx_touch_count < 2) {
            nx_touch_buttons_release();
            nx_touch_camera_begin(p);
            nx_touch_count = 2;
            return;
        }
        nx_touch_camera(p);
    }
    nx_touch_count = n;
}

static void poll_touchscreen(void)
{
    if (!nx_touch_enabled()) { poll_touchscreen_legacy(); return; }
    poll_touchscreen_v2();
}

static void key(uint32_t vk, int down) { void_input_key(vk, down); }

/* A virtual key held for as long as a stick stays past its dead zone. */
static void stick_key(uint32_t vk, int active, int *state)
{
    if (active && !*state) { key(vk, 1); *state = 1; }
    else if (!active && *state) { key(vk, 0); *state = 0; }
}

static void poll_pad(void)
{
    static int stick_left, stick_right, stick_up, stick_down;
    static int zoom_in, zoom_out;
    /* R is a camera modifier while the right stick moves; a short tap is the
     * right click.  The engine's right-drag look returns to the hero when the
     * button is released, the camera keys do not. */
    static int r_held, r_camera, r_ctrl, r_left, r_right, r_up, r_down;
    padUpdate(&pad);
    u64 down = padGetButtonsDown(&pad);
    u64 up = padGetButtonsUp(&pad);
    u64 held = padGetButtons(&pad);

    /* A = left click, R = right click, B/Plus = Escape, X = Enter,
     * Y = I (inventory), L = Shift (split an army stack).  ZR used to be the
     * right click; the camera height needs both triggers now, so the right
     * shoulder takes it over. */
    if (down & HidNpadButton_A) {
        uint32_t cx, cy;
        void_input_cursor(&cx, &cy);
        void_touch_text_pick((float)cx, (float)cy);
        void_input_mouse_button(0, 1); mouse_left_down = 1;
    }
    if (up & HidNpadButton_A)      { void_input_mouse_button(0, 0); mouse_left_down = 0; }
    if (down & HidNpadButton_R)    { r_held = 1; r_camera = 0; }
    if (up & HidNpadButton_R) {
        if (!r_camera) { void_input_mouse_button(1, 1); void_input_mouse_button(1, 0); }
        r_held = r_camera = 0;
        stick_key(0x11, 0, &r_ctrl);
        stick_key(0x25, 0, &r_left); stick_key(0x27, 0, &r_right);
        stick_key(0x26, 0, &r_up); stick_key(0x28, 0, &r_down);
    }
    if (down & HidNpadButton_B)    key(0x1B, 1);
    if (up & HidNpadButton_B)      key(0x1B, 0);
    if (down & HidNpadButton_Plus) key(0x1B, 1);
    if (up & HidNpadButton_Plus)   key(0x1B, 0);
    if (down & HidNpadButton_X)    key(0x0D, 1);
    if (up & HidNpadButton_X)      key(0x0D, 0);
    if (down & HidNpadButton_Y)    key('I', 1);
    if (up & HidNpadButton_Y)      key('I', 0);
    /* L is Shift: holding it and clicking/tapping a stack opens the split
     * dialog (the engine's Shift+click army split). */
    if (down & HidNpadButton_L)    key(0x10, 1);
    if (up & HidNpadButton_L)      key(0x10, 0);

    /* Minus skips the logo/intro movies and cutscenes.  The engine binds
     * skip_movie to a mouse click, so press the left button -- but only while
     * a movie file is open, because a click in gameplay moves the hero.
     * Outside a movie Minus is the PC's quicksave key (F5). */
    if (down & HidNpadButton_StickL) void_switch_keyboard_request();
    if (down & HidNpadButton_Minus) {
        if (void_file_movie_active()) { void_input_mouse_button(0, 1); minus_click = 1; }
        else { key(0x74, 1); minus_save = 1; }
    }
    if (up & HidNpadButton_Minus) {
        if (minus_click) { void_input_mouse_button(0, 0); minus_click = 0; }
        else if (minus_save) { key(0x74, 0); minus_save = 0; }
    }

    if (down & HidNpadButton_Left)  key(0x25, 1);
    if (up & HidNpadButton_Left)    key(0x25, 0);
    if (down & HidNpadButton_Right) key(0x27, 1);
    if (up & HidNpadButton_Right)   key(0x27, 0);
    if (down & HidNpadButton_Up)    key(0x26, 1);
    if (up & HidNpadButton_Up)      key(0x26, 0);
    if (down & HidNpadButton_Down)  key(0x28, 1);
    if (up & HidNpadButton_Down)    key(0x28, 0);

    /* The left stick scrolls the adventure map camera.  The game polls the
     * arrow keys for that, so hold the same virtual keys while the stick is
     * past its (larger) dead zone. */
    HidAnalogStickState camera = padGetStickPos(&pad, 0);
    const int camera_dead = 6000;
    stick_key(0x25, camera.x < -camera_dead, &stick_left);
    stick_key(0x27, camera.x >  camera_dead, &stick_right);
    stick_key(0x26, camera.y >  camera_dead, &stick_up);
    stick_key(0x28, camera.y < -camera_dead, &stick_down);

    /* ZL/ZR change the camera height.  The wheel binding the port used before
     * (-camera_zoom_mouse MOUSE_AXIS_Z) moves the camera by a whole step per
     * notch, so the height jumped; the keyboard binding is the game's own
     * smooth zoom (+camera_zoom = PG_DOWN, -camera_zoom = PG_UP), applied
     * every frame while the key is held.  Hold the same virtual keys, with the
     * game's rate and sensitivity, instead of spinning the wheel. */
    stick_key(0x22, (held & HidNpadButton_ZR) != 0, &zoom_in);   /* VK_NEXT, +camera_zoom */
    stick_key(0x21, (held & HidNpadButton_ZL) != 0, &zoom_out);  /* VK_PRIOR, -camera_zoom */

    /* The right stick moves the pointer; the dead zone keeps a resting stick
     * still.  The stick's Y axis points up, screen coordinates point down,
     * hence the sign flip. */
    HidAnalogStickState stick = padGetStickPos(&pad, 1);
    if (r_held) {
        const int cam_dead = 6000;
        int cl = 0, cr = 0, cu = 0, cd = 0;
        if (stick.x > cam_dead || stick.x < -cam_dead ||
            stick.y > cam_dead || stick.y < -cam_dead) r_camera = 1;
        if (r_camera) {
            cl = stick.x < -cam_dead;
            cr = stick.x > cam_dead;
            cu = stick.y > cam_dead;
            cd = stick.y < -cam_dead;
            if (!nx_camera_gate(void_monotonic_ns())) cl = cr = cu = cd = 0;
        }
        stick_key(0x11, cl || cr || cu || cd, &r_ctrl);
        stick_key(0x25, cl, &r_left);
        stick_key(0x27, cr, &r_right);
        stick_key(0x26, cu, &r_up);
        stick_key(0x28, cd, &r_down);
    }
    const int dead = 3000;
    int dx = 0, dy = 0;
    if (!r_camera) {
        if (stick.x > dead || stick.x < -dead) dx = (int)((float)stick.x / 32767.0f * 18.0f);
        if (stick.y > dead || stick.y < -dead) dy = -(int)((float)stick.y / 32767.0f * 18.0f);
        if (dx || dy) void_input_mouse_move(dx, dy);
    }
}

/* If presents stop, a guest thread is either spinning in lifted code or
 * waiting for an event that cannot arrive.  Dump the current function and the
 * last entries; the ring is written without locks by the guest. */
static void *nx_watchdog_main(void *arg)
{
    (void)arg;
    uint32_t last = 0, last_cur = 0;
    uint64_t last_change = void_monotonic_ns();
    int reported = 0;
    for (;;) {
        struct timespec nap = { 0, 250000000 };
        nanosleep(&nap, NULL);
        uint64_t now = void_monotonic_ns();
        uint32_t sampled = g_cur_func;
        if (sampled) last_cur = sampled;
        uint32_t frames = atomic_load_explicit(&nx_frames_presented, memory_order_relaxed);
        if (frames != last) {
            last = frames;
            last_change = now;
            reported = 0;
            continue;
        }
        if (!reported && now - last_change >= 4000000000ull) {
            reported = 1;
            uint32_t cur = g_cur_func, end = g_enter_idx;
            void_log("[watchdog] no frame for %.1f s: g_cur_func=%08X last_func=%08X, frames=%u",
                     (double)(now - last_change) / 1e9, cur, last_cur, frames);
            for (int i = 32; i >= 1; --i) {
                uint32_t va = g_enter_trace[(end - (uint32_t)i) & 1023u];
                if (va) void_log("[watchdog]   enter[-%d] %08X", i, va);
            }
            /* Every guest thread that has run: a screen waiting on a loader,
             * audio or the network thread is named here, with its longest
             * machine-lock hold in this window. */
            void_guest_info guests[48];
            int n = void_guest_threads(guests, 48, 0);
            for (int i = 0; i < n; ++i)
                void_log("[watchdog]   thread %-12s tid=%d hold=%.1f ms rc=%d err=%d",
                         guests[i].name, guests[i].tid,
                         (double)guests[i].hold_max_ns / 1e6, guests[i].rc, guests[i].err);
            void_log_flush();
        }
    }
    return NULL;
}

static void nx_watchdog_start(void)
{
    if (nx_watchdog_started) return;
    nx_watchdog_started = 1;
    if (pthread_create(&nx_watchdog_thread, NULL, nx_watchdog_main, NULL)) {
        nx_watchdog_started = 0;
        void_log("[watchdog] failed to start");
        return;
    }
    pthread_detach(nx_watchdog_thread);
    void_log("[watchdog] started");
}

/* d3d9_gl.c calls this after every present, on the render thread: the natural
 * place to pump the applet (HOME), the pad and the touchscreen. */
void void_android_frame_presented(void)
{
    atomic_fetch_add_explicit(&nx_frames_presented, 1, memory_order_relaxed);
    if (!nx_watchdog_started) nx_watchdog_start();
    static int initialised;
    /* The log is fully buffered (see switch/generate.py): once a second is
     * often enough to keep it useful, and it costs one write per second
     * instead of one per line on the SD card. */
    static uint64_t last_flush_ns;
    uint64_t presented = void_monotonic_ns();
    if (!last_flush_ns || presented - last_flush_ns >= 1000000000ull) {
        last_flush_ns = presented;
        void_log_flush();
    }
#if H5_PGO_DUMP
    /* Diagnostic build only: a run closed from the HOME menu never reaches
     * void_process_exit, so the profile is also written periodically.  A dump
     * is expensive: libgcov writes one .gcda file per object (1371 of them,
     * ~12 MiB) and each open/close on the SD card costs tens of milliseconds,
     * so a minute-long interval froze the game for about three minutes.
     * H5_PGO_PERIOD_SEC sets the interval; 0 turns the safety net off and
     * leaves only the dump at exit. */
    static uint64_t last_pgo_ns;
    static uint64_t period_ns = ~0ull;
    if (period_ns == ~0ull) {
        const char *value = getenv("H5_PGO_PERIOD_SEC");
        long seconds = value ? strtol(value, NULL, 10) : 300;
        if (seconds < 0) seconds = 0;
        period_ns = (uint64_t)seconds * 1000000000ull;
        if (!period_ns) period_ns = ~0ull;   /* off */
    }
    if (!last_pgo_ns) last_pgo_ns = presented;
    else if (presented - last_pgo_ns >= period_ns) {
        last_pgo_ns = presented;
        nx_pgo_dump_periodic();
    }
#endif
    if (!initialised) {
        initialised = 1;
        padConfigureInput(1, HidNpadStyleSet_NpadStandard);
        padInitializeDefault(&pad);
        /* padInitialize does not enable the touch screen; without this call
         * hidGetTouchScreenStates returns nothing and touch does not work. */
        hidInitializeTouchScreen();
        pad_ready = 1;
    }
    if (!appletMainLoop()) {
        void_log("[switch] applet requested exit");
        void_log_flush();
        _exit(0);
    }
    /* Dock and handheld are followed live.  One query per second: the vi IPC
     * and the applet round trips have no place on the per-frame path. */
    static uint64_t last_mode_ns;
    uint64_t now = void_monotonic_ns();
    if (!last_mode_ns || now - last_mode_ns >= 1000000000ull) {
        last_mode_ns = now;
        void_android_update_window();
    }

    /* A steady 60 Hz touch/pad sample is enough; presents can be much faster. */
    if (last_input_ns && now - last_input_ns < 16000000ull) return;
    last_input_ns = now;

    nx_bench_tick();   /* H5_BENCH=1: guest heap microbenchmarks, host/bench_nx.c */
    nx_mark_render_thread();   /* first presented frame: spread the side threads */

    if (pad_ready) poll_pad();
    poll_touchscreen();
}

/* One system-keyboard dialog, no prefilled text.  Called on the game thread:
 * either for an engine field resolved by touch_engine.c, or manually with
 * Plus (the lobby's modal screen is not in the engine's screen list, so the
 * automatic field lookup cannot see its edit boxes). */
static int nx_keyboard_show(char *out, size_t cap)
{
    SwkbdConfig kbd;
    Result rc = swkbdCreate(&kbd, 0);
    if (R_FAILED(rc)) {
        void_log("[kbd] swkbdCreate failed: 0x%08X", (unsigned)rc);
        return 0;
    }
    swkbdConfigMakePresetDefault(&kbd);
    swkbdConfigSetType(&kbd, SwkbdType_Normal);
    swkbdConfigSetHeaderText(&kbd, "Enter text");
    swkbdConfigSetStringLenMax(&kbd, 64);
    swkbdConfigSetBlurBackground(&kbd, 1);
    rc = swkbdShow(&kbd, out, cap);
    swkbdClose(&kbd);
    if (R_FAILED(rc)) {
        void_log("[kbd] swkbdShow failed: 0x%08X", (unsigned)rc);
        return 0;
    }
    return 1;
}

void void_switch_text_focus(int enabled, uint32_t generation)
{
    static int open;
    if (!enabled || open) return;
    open = 1;
    char out[0x100] = "";
    int shown = nx_keyboard_show(out, sizeof out);
    open = 0;
    if (!shown) return;
    if (!out[0]) {
        void_log("[kbd] cancelled");
        return;
    }
    uint16_t text[128];
    ssize_t count = utf8_to_utf16(text, (const uint8_t *)out, sizeof text / sizeof text[0]);
    if (count <= 0) {
        void_log("[kbd] utf8_to_utf16 failed: %d", (int)count);
        return;
    }
    if (count > (ssize_t)(sizeof text / sizeof text[0])) count = sizeof text / sizeof text[0];
    if (!void_touch_text_enqueue(generation, text, (uint32_t)count))
        void_log("[kbd] enqueue rejected: %d chars", (int)count);
    else
        void_log("[kbd] enqueued: %d chars", (int)count);
}

/* Manual path: Plus opens the keyboard and the text is posted as WM_CHAR to
 * the game's window, so it reaches whatever edit field currently has focus. */
static volatile int nx_kbd_request;
void void_switch_keyboard_request(void) { __atomic_store_n(&nx_kbd_request, 1, __ATOMIC_RELEASE); }
void void_switch_keyboard_pump(void)
{
    if (!__atomic_exchange_n(&nx_kbd_request, 0, __ATOMIC_ACQUIRE)) return;
    char out[0x100] = "";
    if (!nx_keyboard_show(out, sizeof out)) return;
    if (!out[0]) { void_log("[kbd] manual cancelled"); return; }
    uint16_t text[128];
    ssize_t count = utf8_to_utf16(text, (const uint8_t *)out, sizeof text / sizeof text[0]);
    if (count <= 0) { void_log("[kbd] manual utf8_to_utf16 failed: %d", (int)count); return; }
    if (count > (ssize_t)(sizeof text / sizeof text[0])) count = sizeof text / sizeof text[0];
    uint32_t hwnd = void_window_main();
    int sent = 0;
    for (ssize_t i = 0; i < count; ++i) {
        uint8_t ansi;
        if (text[i] >= 32 && void_u16_to_ansi(text[i], &ansi)) {
            void_post_message(hwnd, 0x0102u, ansi, 1);   /* WM_CHAR */
            ++sent;
        }
    }
    void_log("[kbd] manual sent %d chars", sent);
}
