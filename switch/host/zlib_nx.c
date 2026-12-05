/* zlib1.dll: serve inflate from the host's own zlib.
 *
 * The guest decompresses every resource through the lifted zlib1.dll.  The
 * guest sampler shows what that costs: in a map load 85% of all samples sit in
 * `inflate`'s body (they are attributed to adler32, which inflate calls after
 * each chunk), i.e. ~13 s of a 15 s load.  Lifted zlib is slow for the usual
 * reason: a byte-at-a-time state machine with x86 flags on every step.
 *
 * The host already carries zlib 1.3.1 for the pak reader (H5_ZLIB_SOURCES), so
 * the export can be served natively.  The guest's z_stream is the Win32 one --
 * 4-byte fields, 0x38 bytes -- while the native one has 8-byte pointers, so
 * each call marshals the counters and translates the pointers through the
 * guest base.  Native state lives in a small table and its handle is kept in
 * the guest's opaque `state` field: no lookup key, and a stream that the
 * lifted zlib initialized itself (handle 0, or a guest pointer) simply keeps
 * using lifted code.
 *
 * Installation: zlib1.dll is a lifted module, so the game's IAT points straight
 * at the export VA and only the dispatch table can redirect the call.
 * nx_native_inflate_install() replaces those entries and remembers what was
 * there (the zlib trace wrapper from nx_hooks.c) as the fallback.
 *
 * inflateBack stays lifted: its callbacks are guest code.
 * VOID_NATIVE_INFLATE=0 in env.cfg keeps everything lifted.
 */
#define _GNU_SOURCE
#include "host.h"

#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

/* Win32 z_stream layout (zlib 1.2.x, 32-bit build). */
#define ZS_NEXT_IN   0x00
#define ZS_AVAIL_IN  0x04
#define ZS_TOTAL_IN  0x08
#define ZS_NEXT_OUT  0x0C
#define ZS_AVAIL_OUT 0x10
#define ZS_TOTAL_OUT 0x14
#define ZS_MSG       0x18
#define ZS_STATE     0x1C
#define ZS_DATA_TYPE 0x2C
#define ZS_ADLER     0x30

#define MAX_STREAMS 64

static struct {
    z_stream nz;
    int used;
} streams[MAX_STREAMS];

static pthread_mutex_t streams_lock = PTHREAD_MUTEX_INITIALIZER;
static int native_state = -1; /* -1 unknown, 0 off, 1 on */

/* What the dispatch table had before this file replaced it. */
static void_fn orig_init, orig_inflate, orig_end, orig_reset;
static void_fn orig_adler, orig_crc;

static int native_enabled(void)
{
    if (native_state < 0) {
        const char *value = getenv("VOID_NATIVE_INFLATE");
        native_state = !(value && value[0] == '0');
        void_log("[zlib] native inflate %s", native_state ? "enabled" : "disabled");
    }
    return native_state;
}

/* A stream that the lifted zlib owns: run the original body exactly as the
 * dispatch entry would have.  It reads its arguments from the guest stack
 * (g_esp) and pops the fake return address itself, so g_esp is restored here
 * and the native entry does that one pop. */
static uint32_t call_orig(void_fn fn)
{
    if (!fn) return 0;
    uint32_t saved = g_esp;
    fn();
    g_esp = saved;
    return g_eax;
}

static int take_slot(void)
{
    int index = -1;
    pthread_mutex_lock(&streams_lock);
    for (int i = 0; i < MAX_STREAMS; ++i) {
        if (!streams[i].used) {
            streams[i].used = 1;
            memset(&streams[i].nz, 0, sizeof streams[i].nz);
            index = i;
            break;
        }
    }
    pthread_mutex_unlock(&streams_lock);
    if (index < 0) void_log("[zlib] stream table full (%d), inflate stays lifted", MAX_STREAMS);
    return index;
}

static void release_slot(int index)
{
    if (index < 0 || index >= MAX_STREAMS) return;
    pthread_mutex_lock(&streams_lock);
    inflateEnd(&streams[index].nz);
    memset(&streams[index].nz, 0, sizeof streams[index].nz);
    streams[index].used = 0;
    pthread_mutex_unlock(&streams_lock);
}

/* Copy the guest counters and pointers into the native stream. */
static void load_stream(z_stream *nz, uint32_t strm)
{
    nz->next_in = (Bytef *)GPTR(MEM32(strm + ZS_NEXT_IN));
    nz->avail_in = MEM32(strm + ZS_AVAIL_IN);
    nz->total_in = MEM32(strm + ZS_TOTAL_IN);
    nz->next_out = (Bytef *)GPTR(MEM32(strm + ZS_NEXT_OUT));
    nz->avail_out = MEM32(strm + ZS_AVAIL_OUT);
    nz->total_out = MEM32(strm + ZS_TOTAL_OUT);
    nz->data_type = (int)MEM32(strm + ZS_DATA_TYPE);
    nz->adler = MEM32(strm + ZS_ADLER);
}

static void store_stream(z_stream *nz, uint32_t strm, int result)
{
    MEM32(strm + ZS_NEXT_IN) = nz->next_in ? GVA(nz->next_in) : 0;
    MEM32(strm + ZS_AVAIL_IN) = nz->avail_in;
    MEM32(strm + ZS_TOTAL_IN) = nz->total_in;
    MEM32(strm + ZS_NEXT_OUT) = nz->next_out ? GVA(nz->next_out) : 0;
    MEM32(strm + ZS_AVAIL_OUT) = nz->avail_out;
    MEM32(strm + ZS_TOTAL_OUT) = nz->total_out;
    MEM32(strm + ZS_DATA_TYPE) = (uint32_t)nz->data_type;
    MEM32(strm + ZS_ADLER) = nz->adler;
    /* The guest has no room for a native message pointer; the code and the
     * game's own log are enough. */
    MEM32(strm + ZS_MSG) = 0;
    if (result != Z_OK && result != Z_STREAM_END && result != Z_BUF_ERROR && nz->msg)
        void_log("[zlib] inflate error %d: %s", result, nz->msg);
}

/* ---------------------------------------------------------------- entries
 * cdecl: the caller pops the arguments, the entry pops the return address. */
static uint32_t inflate_init_impl(void)
{
    uint32_t strm = MEM32(g_esp + 4);
    static int logged;
    if (!logged) {
        logged = 1;
        void_log("[zlib] guest inflateInit_: version=%s sizeof(z_stream)=%u",
                 (const char *)GPTR(MEM32(g_esp + 8)), MEM32(g_esp + 12));
    }
    if (!native_enabled() || MEM32(strm + ZS_STATE)) return call_orig(orig_init);
    int index = take_slot();
    if (index < 0) return call_orig(orig_init);
    z_stream *nz = &streams[index].nz;
    int result = inflateInit2_(nz, 15, ZLIB_VERSION, (int)sizeof *nz);
    if (result != Z_OK) {
        void_log("[zlib] inflateInit2_ failed: %d", result);
        release_slot(index);
        return call_orig(orig_init);
    }
    MEM32(strm + ZS_STATE) = (uint32_t)(index + 1);
    MEM32(strm + ZS_MSG) = 0;
    load_stream(nz, strm);
    return (uint32_t)result;
}

static uint32_t inflate_impl(void)
{
    uint32_t strm = MEM32(g_esp + 4);
    uint32_t handle = MEM32(strm + ZS_STATE);
    if (handle == 0 || handle > MAX_STREAMS || !streams[handle - 1].used)
        return call_orig(orig_inflate);
    z_stream *nz = &streams[handle - 1].nz;
    load_stream(nz, strm);
    int result = inflate(nz, (int)MEM32(g_esp + 8));
    store_stream(nz, strm, result);
    return (uint32_t)result;
}

static uint32_t inflate_end_impl(void)
{
    uint32_t strm = MEM32(g_esp + 4);
    uint32_t handle = MEM32(strm + ZS_STATE);
    if (handle == 0 || handle > MAX_STREAMS || !streams[handle - 1].used)
        return call_orig(orig_end);
    MEM32(strm + ZS_STATE) = 0;
    release_slot((int)handle - 1);
    return Z_OK;
}

static uint32_t inflate_reset_impl(void)
{
    uint32_t strm = MEM32(g_esp + 4);
    uint32_t handle = MEM32(strm + ZS_STATE);
    if (handle == 0 || handle > MAX_STREAMS || !streams[handle - 1].used)
        return call_orig(orig_reset);
    z_stream *nz = &streams[handle - 1].nz;
    int result = inflateReset(nz);
    store_stream(nz, strm, result);
    return (uint32_t)result;
}

static void inflate_init_entry(void) { g_eax = inflate_init_impl(); g_esp += 4u; }
static void inflate_entry(void) { g_eax = inflate_impl(); g_esp += 4u; }
static void inflate_end_entry(void) { g_eax = inflate_end_impl(); g_esp += 4u; }
static void inflate_reset_entry(void) { g_eax = inflate_reset_impl(); g_esp += 4u; }

/* -------------------------------------------------------------- checksums
 * The game calls these itself, and not always on small buffers: the map load
 * spends most of its time in lifted adler32 over whole archives (the guest
 * sampler pins 85% of the load windows on 0x15001000, and the trace shows the
 * first calls are only 4..0xE1 bytes, so the long ones come later).  Both are
 * pure functions, so nothing has to be marshalled but the arguments. */
/* Host cost of the checksums, printed with the frame profile.  These calls are
 * rare but can cover whole archives, so the time belongs on the host side of
 * the ledger rather than on the last lifted caller. */
uint64_t h5_zlib_check_ns[2], h5_zlib_check_bytes[2], h5_zlib_check_calls[2];

static uint32_t checksum_impl(int crc)
{
    uint32_t seed = MEM32(g_esp + 4);
    uint32_t buffer = MEM32(g_esp + 8);
    uint32_t length = MEM32(g_esp + 12);
    static int logged[2];
    if (!buffer) return crc ? 0u : 1u;
    if (length && !void_vm_readable(buffer, length))
        return call_orig(crc ? orig_crc : orig_adler);
    uint64_t started = void_perf_now_ns();
    uint32_t result = crc ? (uint32_t)crc32(seed, (const Bytef *)GPTR(buffer), length)
                          : (uint32_t)adler32(seed, (const Bytef *)GPTR(buffer), length);
    h5_zlib_check_ns[crc] += void_perf_now_ns() - started;
    h5_zlib_check_bytes[crc] += length;
    ++h5_zlib_check_calls[crc];
    if (logged[crc] < 4 || length >= 0x100000u) {
        if (logged[crc]++ < 12)
            void_log("[zlib] %s(%08X, len=%u) -> %08X", crc ? "crc32" : "adler32", seed,
                     length, result);
    }
    return result;
}

static void adler32_entry(void) { g_eax = checksum_impl(0); g_esp += 4u; }
static void crc32_entry(void) { g_eax = checksum_impl(1); g_esp += 4u; }

static uint32_t module_proc(const char *dll, const char *name)
{
    uint32_t handle = void_module_handle(dll);
    if (!handle) return 0;
    uint32_t buffer = void_galloc(32);
    if (!buffer) return 0;
    char *text = (char *)GPTR(buffer);
    size_t length = strlen(name);
    if (length > 31) length = 31;
    memcpy(text, name, length);
    text[length] = 0;
    uint32_t va = void_module_proc(handle, buffer);
    void_gfree(buffer);
    return va;
}

void nx_native_inflate_install(void)
{
    if (!native_enabled()) return;
    static const struct {
        const char *name;
        void_fn fn;
        void_fn *orig;
    } hooks[] = {
        {"inflateInit_", inflate_init_entry, &orig_init},
        {"inflate", inflate_entry, &orig_inflate},
        {"inflateEnd", inflate_end_entry, &orig_end},
        {"inflateReset", inflate_reset_entry, &orig_reset},
        {"adler32", adler32_entry, &orig_adler},
        {"crc32", crc32_entry, &orig_crc},
    };
    int installed = 0;
    for (size_t i = 0; i < sizeof hooks / sizeof hooks[0]; ++i) {
        uint32_t va = module_proc("zlib1.dll", hooks[i].name);
        if (!va) {
            void_log("[zlib] %s not found in zlib1.dll", hooks[i].name);
            continue;
        }
        *hooks[i].orig = void_dispatch_find(va);
        if (!*hooks[i].orig) {
            void_log("[zlib] %s at %08X has no lifted body", hooks[i].name, va);
            continue;
        }
        void_dispatch_add(va, hooks[i].fn);
        void_log("[zlib] %s -> native at %08X", hooks[i].name, va);
        ++installed;
    }
    void_log("[zlib] native inflate installed for %d export(s)", installed);
}
