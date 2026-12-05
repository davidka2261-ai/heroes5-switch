/* NRO entry point and the engine bring-up.
 *
 * Replaces android/host/main.c: the same initialization sequence the Android
 * app runs through void_game_main, with the SD card as the game root and no
 * command-line-only selftests. */
#define _GNU_SOURCE
#include "host.h"
#include "input.h"
#include "touch.h"

#include <switch.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define APP_DIR "sdmc:/switch/heroes5"

int void_modules_start(void);
void void_highlight_init(void);
void void_touch_engine_init(void);
void void_input_script_start(void);
void void_files_std_init(void);
/* files.c (generated): logs every file operation when set. */
extern int void_file_trace;
/* nx_hooks.c: zlib known-answer test and import tracing (diagnostic). */
void nx_zlib_trace_install(void);
/* zlib_nx.c: serve zlib1.dll's inflate from the host's zlib. */
void nx_native_inflate_install(void);
/* nx_hooks.c: logs what the engine reads from the DirectInput devices. */
void nx_input_trace_install(void);
/* native_switches.c: reads userdata/native-ring-original once, before the
 * guest starts, so the generated ring body can check a plain int. */
void void_native_ring_init(const char *data_dir);
/* native_switches.c: same switch for the CRT heap fast paths. */
void void_native_heap_init(const char *data_dir);
/* platform_nx.c: the physical window (EGL surface) and the size the engine is
 * told to render at, kept apart so the dock's 1080p output is FSR-upscaled
 * from the profile's 1280x768 frame. */
void void_android_set_render_size(int width, int height);
int void_android_window_pixels(int *w, int *h);
/* platform_nx.c: dock detection (vi output size, cradle bit, direct applet
 * IPC) and the window it implies. */
int void_android_docked(void);
void void_android_apply_window(int docked, int force);

/* The engine plays Video/intro.xml (four skippable logo/intro movies) on every
 * start, and Minus skips the playlist while it runs: platform_nx.c turns the
 * button into the click the game's skip_movie binding listens for, but only
 * while a movie file is open.  The port installs no file overlay, so the
 * installation is read exactly as it is on disc. */


/* nx_hooks.c: guest-side sampling profiler (diagnostic). */
void nx_profile_start(void);
void nx_profile_stop(void);
void nx_mark_game_thread(void);
/* core.c (generated): x87 precision switch, see adapt_runtime() in generate.py. */
extern int g_fp_exact;

/* sdmc:/switch/heroes5/env.cfg holds NAME=VALUE lines that are applied to the
 * host's environment before the engine starts.  Several diagnostics in the
 * upstream host are switched by getenv (VOID_NO_RING, VOID_TRACE_*), and the
 * console has no shell to set them, so a file on the card does it -- written
 * over FTP, no rebuild.  Read after the log is open so the result is logged. */
static int load_env_file(void)
{
    FILE *in = fopen(APP_DIR "/env.cfg", "r");
    if (!in) return 0;
    char line[512];
    int applied = 0;
    while (fgets(line, sizeof line, in)) {
        char *name = line;
        while (*name == ' ' || *name == '\t') ++name;
        if (*name == '#' || *name == '\r' || *name == '\n' || !*name) continue;
        char *eq = strchr(name, '=');
        if (!eq) continue;
        char *value = eq + 1;
        char *end = value + strlen(value);
        while (end > value && (end[-1] == '\n' || end[-1] == '\r' || end[-1] == ' ' || end[-1] == '\t')) *--end = 0;
        while (eq > name && (eq[-1] == ' ' || eq[-1] == '\t')) --eq;
        *eq = 0;
        if (!*name) continue;
        setenv(name, value, 1);
        void_log("[switch] env.cfg: %s=%s", name, value);
        ++applied;
    }
    fclose(in);
    return applied;
}

static int exiting;

/* Copy the installation's default key bindings into every profile that has
 * none.  The engine keeps the action map (camera, zoom, wheel, cursor axes)
 * in <profile>/input.cfg; an empty file means no actions, while the cursor and
 * clicks still arrive through window messages.  See also the same seed in the
 * file layer (switch/generate.py), which covers profiles created later. */
static void seed_profile_bindings(const char *data)
{
    char profiles[512];
    snprintf(profiles, sizeof profiles,
             "%s/Documents/My Games/Heroes of Might and Magic V/Profiles", data);
    const char *source = APP_DIR "/game/profiles/default_profile/input.cfg";
    struct stat st;
    if (stat(source, &st) || st.st_size <= 0) return;
    DIR *dir = opendir(profiles);
    if (!dir) return;
    int seeded = 0;
    struct dirent *entry;
    while ((entry = readdir(dir))) {
        if (entry->d_name[0] == '.') continue;
        /* Windows creates Profiles\<name>\Saves together with the profile, and
         * the save screen treats a missing Saves directory as "saving is not
         * possible": the list is empty and Save does nothing.  The console's
         * profiles had no Saves at all, so make sure every profile has one. */
        char saves[1024];
        snprintf(saves, sizeof saves, "%s/%s/Saves", profiles, entry->d_name);
        mkdir(saves, 0775);
        char path[1024];
        snprintf(path, sizeof path, "%s/%s/input.cfg", profiles, entry->d_name);
        struct stat target;
        if (!stat(path, &target) && target.st_size > 0) continue;
        FILE *in = fopen(source, "rb");
        if (!in) continue;
        FILE *out = fopen(path, "wb");
        if (!out) { fclose(in); continue; }
        char buffer[4096];
        size_t got;
        while ((got = fread(buffer, 1, sizeof buffer, in)) > 0) fwrite(buffer, 1, got, out);
        fclose(in);
        fclose(out);
        ++seeded;
    }
    closedir(dir);
    if (seeded) void_log("[void] seeded input.cfg in %d profile(s)", seeded);
}

/* The game's own options screen has no rows for shadows, water reflection or
 * LOD, and its default profile is written for a desktop GPU.  These values are
 * the cheapest setting that still draws the feature -- shadows stay on with
 * half-resolution depth maps, water reflection stays on, tree shadows and MSAA
 * go -- applied to user.cfg before the engine reads it.  The resolution is not
 * touched: the profile's 1280x768 renders in both modes, and the dock present
 * FSR-upscales it to the 1920x1080 window.  Every value has an
 * environment override, and H5_GFX_TUNE=0 keeps the profile untouched.  One
 * non-graphics key rides along: the profile's own default is autosave = 0,
 * so H5_AUTOSAVE (default 1) turns it on. */
static const struct {
    const char *name, *env, *value;
} nx_gfx_min[] = {
    /* The render resolution is the profile's own (1280x768 on this install):
     * portable shows it on the 720p screen, docked the present FSR-upscales
     * the same frame to 1080p (host/upscale_nx.c).  Not overridden here. */
    {"gfx_depth_tex_resolution", "H5_GFX_DEPTH", "512"},
    {"gfx_lod_switch_distance", "H5_GFX_LOD", "200"},
    {"gfx_anisotropic_filter", "H5_GFX_ANISO", "0"},
    {"gfx_fsaa", "H5_GFX_FSAA", "0"},
    {"gfx_hsr", "H5_GFX_HSR", "0"},
    {"gfx_shadows_quality", "H5_GFX_SHADOW_QUALITY", "0"},
    {"gfx_noshadows", "H5_GFX_NOSHADOWS", "0"},
    {"gfx_water_reflection", "H5_GFX_WATER", "1"},
    {"gfx_true_water_reflection", "H5_GFX_TRUE_WATER", "0"},
    {"shadow_on_trees", "H5_GFX_TREE_SHADOWS", "0"},
    {"gfx_particles", "H5_GFX_PARTICLES", "1"},
    {"gfx_dynamic_lights", "H5_GFX_DYNAMIC_LIGHTS", "1"},
    /* Not a graphics key: the profile's own default is autosave = 0, and the
     * console build has no reason to differ from the PC one here.  H5_AUTOSAVE
     * overrides it (0 turns autosave off again). */
    {"autosave", "H5_AUTOSAVE", "1"},
};

static int rewrite_gfx_file(const char *path)
{
    FILE *in = fopen(path, "r");
    if (!in) return 0;
    char tmp[1024];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *out = fopen(tmp, "w");
    if (!out) { fclose(in); return 0; }
    char line[2048];
    int changed = 0;
    enum { NX_GFX_KEYS = (int)(sizeof nx_gfx_min / sizeof nx_gfx_min[0]) };
    int seen[NX_GFX_KEYS];
    memset(seen, 0, sizeof seen);
    while (fgets(line, sizeof line, in)) {
        char *p = line;
        while (*p == ' ' || *p == '\t') ++p;
        int matched = 0;
        if (!strncmp(p, "setvar", 6)) {
            char *name = p + 6;
            while (*name == ' ' || *name == '\t') ++name;
            char *end = name;
            while (*end && *end != ' ' && *end != '\t' && *end != '=' &&
                   *end != '\r' && *end != '\n') ++end;
            size_t len = (size_t)(end - name);
            for (int i = 0; i < NX_GFX_KEYS; ++i) {
                if (strlen(nx_gfx_min[i].name) != len ||
                    strncmp(name, nx_gfx_min[i].name, len) != 0) continue;
                const char *value = getenv(nx_gfx_min[i].env);
                if (!value || !*value) value = nx_gfx_min[i].value;
                /* Every key keeps the file's own line ending. */
                fprintf(out, "setvar %.*s = %s%s", (int)len, name, value,
                        strchr(line, '\r') ? "\r\n" : "\n");
                seen[i] = 1;
                matched = 1;
                ++changed;
                break;
            }
        }
        if (!matched) fputs(line, out);
    }
    fclose(in);
    /* A profile that predates a key still gets it: several of the values are
     * what this build relies on (the shadow maps, autosave), and a missing
     * line otherwise keeps the engine's compiled-in default. */
    for (int i = 0; i < NX_GFX_KEYS; ++i) {
        if (seen[i]) continue;
        const char *value = getenv(nx_gfx_min[i].env);
        if (!value || !*value) value = nx_gfx_min[i].value;
        fprintf(out, "setvar %s = %s\n", nx_gfx_min[i].name, value);
        ++changed;
    }
    fclose(out);
    if (!changed) { remove(tmp); return 0; }
    /* POSIX rename replaces, FAT may refuse while the target exists: only then
     * remove it.  The copy fallback matters -- an earlier version could leave
     * the profile without a file at all, and the engine then runs on its
     * compiled-in defaults for good. */
    if (rename(tmp, path) != 0) {
        int first = errno;
        remove(path);
        if (rename(tmp, path) != 0) {
            FILE *src = fopen(tmp, "rb");
            FILE *dst = src ? fopen(path, "wb") : NULL;
            if (!dst) {
                void_log("[switch] graphics: cannot write %s (errno %d/%d)",
                         path, first, errno);
                if (src) fclose(src);
                remove(tmp);
                return 0;
            }
            char buffer[4096];
            size_t got;
            while ((got = fread(buffer, 1, sizeof buffer, src)) > 0) fwrite(buffer, 1, got, dst);
            fclose(src);
            fclose(dst);
            remove(tmp);
        }
    }
    return changed;
}

/* The engine truncates user.cfg when it starts and writes it back on a clean
 * exit; closing it from the HOME menu leaves an empty file, and the next run
 * then uses the compiled-in defaults (no MSAA off, no tuned shadow maps, ...).
 * Seed such a profile from the tuned template before reading it. */
static int seed_profile_config(const char *profiles, const char *name)
{
    char path[1024];
    snprintf(path, sizeof path, "%s/%s/user.cfg", profiles, name);
    struct stat st;
    if (!stat(path, &st) && st.st_size > 0) return 0;
    const char *source = APP_DIR "/game/profiles/default_profile/user.cfg";
    FILE *in = fopen(source, "rb");
    if (!in) return 0;
    FILE *out = fopen(path, "wb");
    if (!out) { fclose(in); return 0; }
    char buffer[4096];
    size_t got;
    while ((got = fread(buffer, 1, sizeof buffer, in)) > 0) fwrite(buffer, 1, got, out);
    fclose(in);
    fclose(out);
    return 1;
}

static void tune_profile_graphics(const char *data)
{
    const char *off = getenv("H5_GFX_TUNE");
    if (off && off[0] == '0') {
        void_log("[switch] graphics tuning disabled (H5_GFX_TUNE=0)");
        return;
    }
    char profiles[512];
    snprintf(profiles, sizeof profiles,
             "%s/Documents/My Games/Heroes of Might and Magic V/Profiles", data);
    int changed = 0, files = 0, seeded = 0;
    DIR *dir = opendir(profiles);
    if (dir) {
        struct dirent *entry;
        while ((entry = readdir(dir))) {
            if (entry->d_name[0] == '.') continue;
            seeded += seed_profile_config(profiles, entry->d_name);
            char path[1024];
            snprintf(path, sizeof path, "%s/%s/user.cfg", profiles, entry->d_name);
            int n = rewrite_gfx_file(path);
            if (n) { ++files; changed += n; }
        }
        closedir(dir);
    }
    int n = rewrite_gfx_file(APP_DIR "/game/profiles/default_profile/user.cfg");
    if (n) { ++files; changed += n; }
    void_log("[switch] graphics profile: %d value(s) in %d file(s), %d seeded",
             changed, files, seeded);
}

/* The console's official handheld profile 0x92220007: GPU 460.8 MHz and the
 * memory at 1600 MHz instead of 1331.2.  Not an overclock -- the values come
 * from the console's own table -- and the case it is meant for is this one: a
 * guest-CPU-bound title whose frame is mostly cache misses.  H5_APM=0 leaves
 * the stock profile alone. */
static void request_apm_profile(void)
{
    const char *off = getenv("H5_APM");
    if (off && off[0] == '0') {
        void_log("[switch] apm: left alone (H5_APM=0)");
        return;
    }
    Result init = apmInitialize();
    u32 before = 0;
    Result got = apmGetPerformanceConfiguration(ApmPerformanceMode_Normal, &before);
    Result set = apmSetPerformanceConfiguration(ApmPerformanceMode_Normal, 0x92220007u);
    u32 after = 0;
    apmGetPerformanceConfiguration(ApmPerformanceMode_Normal, &after);
    void_log("[switch] apm: init %X, config %08X -> %08X, set rc %X",
             (unsigned)init, before, after, (unsigned)set);
    if (R_SUCCEEDED(got) && R_FAILED(set)) {
        void_log("[switch] apm: the console refused the profile; clocks unchanged");
    }
    apmExit();
}

#if H5_PGO_DUMP
/* GCC PGO for the lifted code: built with -fprofile-generate, every block
 * counts its executions into a per-object .gcda file that libgcov writes when
 * __gcov_dump() runs.  The console has no shell to copy a thousand small files
 * off the card, so they are packed into one archive here and unpacked on the
 * PC by switch/pgo_unpack.py.
 *
 * The path libgcov wants to write is the one baked in at compile time:
 * "E:\Проект Герои\build\switch\CMakeFiles/h5_generated.dir/...".  Horizon has
 * no drive letters, and ':' or '\' are not legal in a FAT name at all, so
 * neither that path nor libgcov's own GCOV_PREFIX rewriting can be created.
 * The linker wraps open() (link_ascii.py) and every .gcda path is rewritten
 * here to the part after build/switch/, which mirrors the object tree -- the
 * same layout switch/pgo_unpack.py restores next to the objects. */
void __gcov_dump(void);

/* ld --wrap=fopen: the real fopen() is __real_fopen, or the wrapper would
 * call itself (a reference to fopen from the wrapper is wrapped like any
 * other).  libgcov writes its .gcda files through fopen on this target. */
FILE *__real_fopen(const char *path, const char *mode);

static const char pgo_root[] = APP_DIR "/pgo";

static void pgo_mkdir_p(const char *path)
{
    char buffer[600];
    size_t n = strlen(path);
    if (n >= sizeof buffer) return;
    memcpy(buffer, path, n + 1);
    /* Parent directories only: `path` itself is the .gcda *file*.  Creating the
     * whole path made every profile a directory, so libgcov's fopen(.., "wb")
     * failed with EISDIR and the run wrote no counters at all. */
    for (size_t i = 1; i < n; ++i)
        if (buffer[i] == '/') { buffer[i] = 0; mkdir(buffer, 0775); buffer[i] = '/'; }
    /* An older build left a directory with exactly this name on the card;
     * rmdir succeeds only for the empty directory, so this is safe. */
    struct stat st;
    if (stat(buffer, &st) == 0 && S_ISDIR(st.st_mode)) rmdir(buffer);
}

/* 1 and `out` filled when `path` is a .gcda file the profile needs. */
static int pgo_rewrite(const char *path, char *out, size_t size)
{
    size_t n = strlen(path);
    if (n < 6 || strcmp(path + n - 5, ".gcda")) return 0;
    /* Files that are already in the profile directory (pgo_walk reads them
     * back) must keep their name. */
    if (!strncmp(path, pgo_root, sizeof pgo_root - 1)) return 0;
    const char *keep = NULL;
    for (const char *p = path; *p; ++p) {
        int sep = *p == '/' || *p == '\\';
        if (!sep) continue;
        if (!strncmp(p + 1, "build", 5) && (p[6] == '/' || p[6] == '\\') &&
            !strncmp(p + 7, "switch", 6) && (p[13] == '/' || p[13] == '\\'))
            keep = p + 14;
    }
    if (!keep) {   /* unexpected layout: fall back to the file name alone */
        for (const char *p = path; *p; ++p) if (*p == '/' || *p == '\\') keep = p + 1;
    }
    if (!keep || !*keep) return 0;
    int written = snprintf(out, size, "%s/", pgo_root);
    if (written < 0 || (size_t)written >= size) return 0;
    size_t k = (size_t)written;
    for (const char *p = keep; *p; ++p) {
        if (k + 2 >= size) return 0;
        out[k++] = *p == '\\' ? '/' : *p;
    }
    out[k] = 0;
    return 1;
}

FILE *__wrap_fopen(const char *path, const char *mode)
{
    char rewritten[600];
    if (path && pgo_rewrite(path, rewritten, sizeof rewritten)) {
        pgo_mkdir_p(rewritten);
        return __real_fopen(rewritten, mode);
    }
    return __real_fopen(path, mode);
}

static uint32_t pgo_count;
static uint32_t pgo_bytes;
static FILE *pgo_archive;

static void pgo_add(const char *root, const char *name)
{
    char path[600];
    snprintf(path, sizeof path, "%s/%s", root, name);
    FILE *in = fopen(path, "rb");
    if (!in) return;
    uint32_t length = 0;
    if (fseek(in, 0, SEEK_END) == 0) length = (uint32_t)ftell(in);
    rewind(in);
    uint32_t name_length = (uint32_t)strlen(name);
    fwrite(&name_length, 4, 1, pgo_archive);
    fwrite(name, 1, name_length, pgo_archive);
    fwrite(&length, 4, 1, pgo_archive);
    char buffer[4096];
    size_t got;
    while ((got = fread(buffer, 1, sizeof buffer, in)) > 0) fwrite(buffer, 1, got, pgo_archive);
    fclose(in);
    ++pgo_count;
    pgo_bytes += length;
}

static void pgo_walk(const char *root, const char *prefix, int depth)
{
    char path[600];
    if (prefix[0]) snprintf(path, sizeof path, "%s/%s", root, prefix);
    else snprintf(path, sizeof path, "%s", root);
    DIR *dir = opendir(path);
    if (!dir) return;
    struct dirent *entry;
    while ((entry = readdir(dir))) {
        if (!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, "..")) continue;
        char child[512];
        if (prefix[0]) snprintf(child, sizeof child, "%s/%s", prefix, entry->d_name);
        else snprintf(child, sizeof child, "%s", entry->d_name);
        char full[600];
        snprintf(full, sizeof full, "%s/%s", root, child);
        struct stat st;
        if (stat(full, &st)) continue;
        if (S_ISDIR(st.st_mode)) {
            if (depth < 12) pgo_walk(root, child, depth + 1);
        } else {
            pgo_add(root, child);
        }
    }
    closedir(dir);
}

static void nx_pgo_dump(void)
{
    pgo_count = 0;
    pgo_bytes = 0;
    __gcov_dump();
    pgo_archive = fopen(APP_DIR "/userdata/pgo.bin", "wb");
    if (!pgo_archive) return;
    pgo_walk(pgo_root, "", 0);
    fclose(pgo_archive);
    void_log("[pgo] packed %u profile files, %u bytes", pgo_count, pgo_bytes);
    void_log_flush();
}

/* Periodic safety net (platform_nx.c, once a minute): closing the app from the
 * HOME menu kills the process without running void_process_exit, so a run that
 * ended that way would otherwise lose every counter.  __gcov_dump does not
 * reset the counters, so repeated dumps accumulate. */
void nx_pgo_dump_periodic(void)
{
    nx_pgo_dump();
}
#endif

void void_process_exit(uint32_t code, int run_detach)
{
    if (!exiting && run_detach) {
        exiting = 1;
        void_modules_detach_all(1);
    }
    void_log("[void] process exit %u", code);
    void_log_flush();
#if H5_PGO_DUMP
    nx_pgo_dump();
#endif
    _exit((int)code);
}

int void_game_main(const char *game, const char *data, const char *images, int selftest)
{
    nx_mark_game_thread();
    void_install_fault_handlers();
    mkdir(data, 0775);
    /* env.cfg decides whether the routine log is written at all, and the file
     * is opened after that decision: the quiet default truncates it, so only a
     * crash dump (or a VOID_LOG=1 session) leaves anything on the card. */
    load_env_file();
    {
        const char *log = getenv("VOID_LOG");
        void_log_set_quiet(!(log && *log && *log != '0'));
    }
    char log_path[1024];
    snprintf(log_path, sizeof log_path, "%s/homm5.log", data);
    void_log_open(log_path);
    void_log("[void] Heroes V Switch host: game=%s data=%s images=%s", game, data, images);
    /* Native blocks are on by default; a switch file in the data directory asks
     * for the original lifted bodies (native_switches.c).  Resolved after the
     * log is open, so every A/B run records which body it ran. */
    void_native_ring_init(data);
    void_native_heap_init(data);
    /* Networking: optional and checked.  Single-player never needs it, and on
     * some consoles socketInitializeDefault() takes the bsdsocket sysmodule
     * down with it (data abort in bsdInitialize, fault address 0), so
     * VOID_NET=0 in env.cfg skips it entirely. */
    {
        const char *net = getenv("VOID_NET");
        if (net && net[0] == '0') {
            void_log("[switch] network: disabled (VOID_NET=0)");
        } else {
            Result sock = socketInitializeDefault();
            Result nifm = nifmInitialize(NifmServiceType_User);
            void_log("[switch] network: socket %08X, nifm %08X", (unsigned)sock, (unsigned)nifm);
            if (R_FAILED(sock))
                void_log("[switch] network unavailable; single-player still works");
        }
    }
    /* No Mesa shader disk cache here: the Switch build of Mesa carries neither
     * MESA_SHADER_CACHE_DIR nor the disk_cache object (checked in libEGL.a /
     * libGLESv2.a), so those variables would be ignored.  The driver also
     * reports no program-binary formats, so the port recompiles the materials
     * on every load; that is ~0.13 s of compile and 0.14 s of link per load,
     * not worth another cache layer. */
    /* Diagnostics from env.cfg.  They are read here and not in main(): main()
     * runs before the env file is loaded, so getenv() there sees nothing (that
     * is why VOID_FILE_TRACE=1 once produced an empty trace).
     *
     * VOID_VERBOSE: file-layer path decisions, archive lookups and the like
     * (normally only reachable with -v on the command line, which hbmenu
     * cannot pass).  VOID_FILE_TRACE: every CreateFile/CreateDirectory/
     * FindFirstFile, which is how a failed save can be seen. */
    {
        const char *verbose = getenv("VOID_VERBOSE");
        if (verbose && *verbose && *verbose != '0') void_verbose = 1;
        const char *trace = getenv("VOID_FILE_TRACE");
        void_file_trace = trace && *trace && *trace != '0';
    }
    /* Which mode the NRO was started in decides what the port can use: an
     * applet (hbmenu) gets three cores and 544 MiB of transfer memory, an
     * application (R on a title, or an NSP forwarder) gets four and more. */
    {
        u64 cores = 0;
        Result rc = svcGetInfo(&cores, InfoType_CoreMask, CUR_PROCESS_HANDLE, 0);
        u64 application = 0, program = 0;
        Result app_rc = svcGetInfo(&application, InfoType_IsApplication, CUR_PROCESS_HANDLE, 0);
        svcGetInfo(&program, InfoType_ProgramId, CUR_PROCESS_HANDLE, 0);
        void_log("[switch] applet type %d, application %llu (rc %X), aruid %llX, "
                 "program %016llX, cores %llX (%X)",
                 (int)appletGetAppletType(), (unsigned long long)application,
                 (unsigned)app_rc, (unsigned long long)appletGetAppletResourceUserId(),
                 (unsigned long long)program, (unsigned long long)cores, (unsigned)rc);
    }
    request_apm_profile();
    tune_profile_graphics(data);
#if H5_PGO_DUMP
    mkdir(pgo_root, 0775);
    void_log("[pgo] collecting lifted-code profiles under %s", pgo_root);
#endif
    /* x87: the game sets control word 0x0C7F, so the original rounds every
     * value on the FPU stack to 24 bits.  VOID_FP_FAST=1 drops that rounding
     * (as BOX64/FEX do for speed); results can drift, so it is opt-in and
     * measured against the exact path. */
    const char *fp_fast = getenv("VOID_FP_FAST");
    if (fp_fast && fp_fast[0] == '1') {
        g_fp_exact = 0;
        void_log("[switch] x87 24-bit rounding disabled (VOID_FP_FAST=1)");
    }
    /* Optional performance mode: the guest x86 code is the frame's bottleneck,
     * so the CPU boost (1785 MHz instead of 1020) is worth ~75 % of it.  Only
     * an application is granted it -- a title override runs as an applet, so
     * the request may be refused; the result is logged either way.  A file on
     * the card asks for it, so trying it needs no rebuild. */
    struct stat boost;
    if (!stat(APP_DIR "/boost", &boost)) {
        Result boost_rc = appletSetCpuBoostMode(ApmCpuBoostMode_FastLoad);
        void_log("[switch] CPU boost requested (ApmCpuBoostMode_FastLoad) -> 0x%X",
                 (unsigned)boost_rc);
    }
    if (!void_guest_reserve()) return 65;
    void_threads_init();
    void_dispatch_init();
    if (!void_files_init(game, data)) return 66;
    void_files_std_init();
    if (!void_modules_init(images)) return 67;
    void_machine_enter();
    int code;
    if (!void_modules_start()) return 68;
    /* Diagnostic: verify the lifted zlib checksums and trace its entry points
     * (the pak reader uses crc32 + raw inflateBack).  See nx_hooks.c. */
    nx_zlib_trace_install();
    nx_native_inflate_install();
    nx_input_trace_install();
    uint32_t base = void_module_exe_base();
    uint32_t entry = base + MEM32(base + MEM32(base + 0x3C) + 0x28);
    if (selftest) {
        code = void_dispatch_find(entry) ? 0 : 71;
        void_log("[selftest] imports and process TLS initialized; entry %08X, result %d", entry, code);
    } else {
        void_touch_engine_init();
        void_highlight_init();
        void_input_script_start();
#ifdef H5_GUEST_PROFILE
        /* Sampler for hot lifted functions (host/profile_nx.c).  Off with
         * VOID_PROF_GUEST=0, so one profiled build can also run clean. */
        const char *prof = getenv("VOID_PROF_GUEST");
        if (!prof || prof[0] != '0') {
            nx_profile_start();
            void_log("[switch] guest profiler started");
        }
#endif
        void_log("[void] starting lifted H5_Game.exe at %08X", entry);
        code = (int)void_call_guest(entry, 0, NULL, 1);
        void_log("[void] H5_Game.exe entry returned %d", code);
#ifdef H5_GUEST_PROFILE
        nx_profile_stop();
#endif
    }
    void_machine_leave();
    void_log_flush();
    return code;
}

int main(int argc, char **argv)
{
    const char *game = APP_DIR "/game";
    const char *data = APP_DIR "/userdata";
    const char *images = APP_DIR "/lifted";
    int selftest = 0;

    /* libgcov's __thread reads go through tpidr_el0; see guest_base.h. */
    nx_set_tpidr_el0();

    /* Networking is initialised later, inside void_game_main: env.cfg (which
     * can turn it off) is only read there.  Single-player never needs it, and
     * on some consoles socketInitializeDefault() takes the bsdsocket sysmodule
     * down with it -- observed as a data abort in bsdInitialize on a friend's
     * unit, fault address 0. */
    mkdir("sdmc:/switch", 0777);
    mkdir(APP_DIR, 0777);
    mkdir(data, 0777);

    /* The engine renders the profile's resolution (1280x768 on this install)
     * in both modes; the window is the physical output.  Docked it is 1080p
     * and the present FSR-upscales the frame to fill it, handheld it is 720p
     * and the frame is fitted into it.  platform_nx.c probes the dock (vi +
     * cradle + a direct applet IPC) and follows it live; H5_DOCK=1/0 in
     * env.cfg overrides the detection. */
    void_android_set_render_size(1280, 768);
    void_android_apply_window(void_android_docked(), 1);

    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--game") && i + 1 < argc) game = argv[++i];
        else if (!strcmp(argv[i], "--data") && i + 1 < argc) data = argv[++i];
        else if (!strcmp(argv[i], "--images") && i + 1 < argc) images = argv[++i];
        else if (!strcmp(argv[i], "--selftest")) selftest = 1;
        else if (!strcmp(argv[i], "-v")) void_verbose = 1;
    }

    /* The engine reads every key binding from the profile's input.cfg; a
     * profile the game creates here starts with an empty one, so seed it
     * before the engine looks at it.  files.c repeats this when the game
     * creates a profile later in the session. */
    seed_profile_bindings(data);

    int code = void_game_main(game, data, images, selftest);
    void_process_exit((uint32_t)code, 0);
    return code;
}
