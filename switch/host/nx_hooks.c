/* Weak stubs for the generated bodies the host-side native overrides call.
 *
 * See nx_hooks.h: the real generated symbols live at the reference vanilla
 * addresses and will be wired up when H5_Game.exe is re-identified.  Until
 * then the native wrappers are dead (the dispatch table keeps the generated
 * bodies) but still need a definition to link. */
#include "host.h"
#include "nx_hooks.h"

#define WEAK __attribute__((weak))

WEAK void sub_00A46BC0_lifted(void) {}
WEAK void sub_008CD870_lifted(void) {}
WEAK void sub_0081F500_lifted(void) {}
WEAK void sub_0081F670_lifted(void) {}
WEAK void sub_00C11400_lifted(void) {}
WEAK void sub_00A9CDC0_lifted(void) {}
WEAK void sub_00CC5F50_lifted(void) {}
WEAK void sub_008863A0_lifted(void) {}
WEAK void sub_006B92E0_lifted(void) {}
WEAK void sub_00A50560(void) {}

WEAK void sub_1102BC0B_lifted(void) {}
WEAK void sub_110277DD_lifted(void) {}
WEAK void sub_1102B103_lifted(void) {}
WEAK void sub_1102B635_lifted(void) {}
WEAK void sub_1102B659_lifted(void) {}
WEAK void sub_1102B6BB_lifted(void) {}
WEAK void sub_1102B6F8_lifted(void) {}
WEAK void sub_1102B716_lifted(void) {}
WEAK void sub_1102B7CA_lifted(void) {}
WEAK void sub_1102B844_lifted(void) {}
WEAK void sub_1102B8A8_lifted(void) {}
WEAK void sub_1102B9C5_lifted(void) {}
WEAK void sub_1102BAB5_lifted(void) {}
WEAK void sub_1102BABE_lifted(void) {}
WEAK void sub_1102BE47_lifted(void) {}
WEAK void sub_1102D53A_lifted(void) {}

/* ---------------------------------------------------------------- zlib trace
 *
 * Diagnostic only: the pak reader decompresses every entry with the lifted
 * zlib1.dll (raw inflateBack) and then checks the ZIP CRC with zlib's crc32.
 * If either is miscompiled, every archive read fails while loose files keep
 * working.  nx_zlib_trace_install() is called from main_nx.c once the lifted
 * modules are live; it wraps the imports through the dispatch table (the game
 * reaches them with `call [IAT]`, so the wrapper sees every call), runs a
 * known-answer crc32/adler32 test and logs the first calls with their result.
 *
 * Remove together with its call site when the archive path is verified. */
#include <string.h>

#define Z_SLOTS 8
typedef struct {
    const char *name;
    uint32_t va;
    void_fn orig;
    int kind;
    int calls;
} z_entry;
enum { Z_PLAIN, Z_CRC, Z_BACK };

static z_entry z_tab[Z_SLOTS];
static int z_used;

static uint32_t z_host_crc32(uint32_t crc, const void *data, uint32_t n)
{
    const unsigned char *p = (const unsigned char *)data;
    crc = ~crc;
    while (n--) {
        crc ^= *p++;
        for (int k = 0; k < 8; ++k) crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1)));
    }
    return ~crc;
}

static uint32_t z_host_adler32(uint32_t adler, const void *data, uint32_t n)
{
    const unsigned char *p = (const unsigned char *)data;
    uint32_t s1 = adler & 0xFFFFu, s2 = (adler >> 16) & 0xFFFFu;
    while (n--) { s1 = (s1 + *p++) % 65521u; s2 = (s2 + s1) % 65521u; }
    return (s2 << 16) | s1;
}

#define Z_WRAP(i)                                                              \
    static void z_wrap_##i(void)                                               \
    {                                                                          \
        z_entry *e = &z_tab[i];                                                \
        uint32_t a0 = MEM32(g_esp + 4), a1 = MEM32(g_esp + 8);                 \
        uint32_t a2 = MEM32(g_esp + 12), a3 = MEM32(g_esp + 16);               \
        uint32_t a4 = MEM32(g_esp + 20);                                       \
        int n = ++e->calls;                                                    \
        uint32_t host = 0;                                                     \
        int check = e->kind == Z_CRC && n <= 24;                               \
        int back = e->kind == Z_BACK && n <= 6;                                \
        if (check) {                                                           \
            void_log("[zlib-t] %s(%08X, %08X, %u)", e->name, a0, a1, a2);      \
            host = (a1 && a2 && void_vm_readable(a1, a2))                      \
                       ? z_host_crc32(a0, GPTR(a1), a2) : 0xDEADBEEFu;         \
        } else if (back) {                                                     \
            void_log("[zlib-t] inflateBack(strm=%08X in=%08X in_desc=%08X "     \
                     "next_in=%08X avail_in=%u zalloc=%08X zfree=%08X "        \
                     "state=%08X)", a0, a1, a2, MEM32(a0), MEM32(a0 + 4),      \
                     MEM32(a0 + 32), MEM32(a0 + 36), MEM32(a0 + 28));          \
        } else if (n <= 24) {                                                  \
            void_log("[zlib-t] %s(%08X, %08X, %08X, %08X, %08X)", e->name, a0, \
                     a1, a2, a3, a4);                                          \
        }                                                                      \
        e->orig();                                                             \
        if (check)                                                             \
            void_log("[zlib-t] %s -> guest=%08X host=%08X %s", e->name, g_eax, \
                     host, g_eax == host ? "match" : "MISMATCH");              \
        else if (back)                                                         \
            void_log("[zlib-t] inflateBack -> %d next_in=%08X avail_in=%u "    \
                     "total_in=%u total_out=%u msg=%08X", (int32_t)g_eax,      \
                     MEM32(a0), MEM32(a0 + 4), MEM32(a0 + 8), MEM32(a0 + 20),  \
                     MEM32(a0 + 24));                                          \
        else if (n <= 24)                                                      \
            void_log("[zlib-t] %s -> %d", e->name, (int32_t)g_eax);            \
    }

Z_WRAP(0) Z_WRAP(1) Z_WRAP(2) Z_WRAP(3)
Z_WRAP(4) Z_WRAP(5) Z_WRAP(6) Z_WRAP(7)

static void (*const z_slot[Z_SLOTS])(void) = {
    z_wrap_0, z_wrap_1, z_wrap_2, z_wrap_3, z_wrap_4, z_wrap_5, z_wrap_6, z_wrap_7,
};

static uint32_t z_proc(const char *dll, const char *name)
{
    uint32_t handle = void_module_handle(dll), va = 0;
    if (!handle) return 0;
    uint32_t buf = void_galloc(32);
    if (!buf) return 0;
    char *dst = (char *)GPTR(buf);
    size_t len = strlen(name);
    if (len > 31) len = 31;
    memcpy(dst, name, len);
    dst[len] = 0;
    va = void_module_proc(handle, buf);
    void_gfree(buf);
    return va;
}

static void z_selftest(uint32_t crc_va, uint32_t adler_va)
{
    uint32_t buf = void_galloc(32);
    if (!buf) return;
    memcpy(GPTR(buf), "123456789", 10);
    if (crc_va) {
        uint32_t args[3] = {0, buf, 9};
        uint32_t got = void_call_guest(crc_va, 3, args, 0);
        void_log("[zlib-t] crc32 self-test guest=%08X expected=CBF43926 %s",
                 got, got == 0xCBF43926u ? "OK" : "BROKEN");
    }
    if (adler_va) {
        uint32_t args[3] = {1, buf, 9};
        uint32_t got = void_call_guest(adler_va, 3, args, 0);
        uint32_t want = z_host_adler32(1, GPTR(buf), 9);
        void_log("[zlib-t] adler32 self-test guest=%08X expected=%08X %s",
                 got, want, got == want ? "OK" : "BROKEN");
    }
    void_gfree(buf);
}

static void_fn mv_mapview_orig, mv_size_orig, mv_attach_orig;

static void mv_mapview(void)
{
    static int n;
    uint32_t h = MEM32(g_esp + 4), access = MEM32(g_esp + 8);
    uint32_t hi = MEM32(g_esp + 12), lo = MEM32(g_esp + 16), size = MEM32(g_esp + 20);
    int show = n++ < 20;
    mv_mapview_orig();
    if (show)
        void_log("[mv-t] MapViewOfFile(%08X, %u, %08X:%08X, %u) -> %08X", h,
                 access, hi, lo, size, g_eax);
}

/* vtable+0x0C: return [this+0x20], the entry size the reader was built for. */
static void mv_size(void)
{
    static int n;
    uint32_t self = g_ecx;
    mv_size_orig();
    if (n++ < 12) void_log("[mv-t] entry size(this=%08X) -> %u", self, g_eax);
}

/* vtable+0x14: MapViewOfFile(this->file, ..., this->size) and return the
 * data pointer.  A zero result makes the reader fall back to an empty
 * window, which is what zlib then reports as Z_BUF_ERROR. */
static void mv_attach(void)
{
    static int n;
    uint32_t self = g_ecx, size = MEM32(g_esp + 4);
    uint32_t ctx = self ? MEM32(self + 0x18) : 0;
    uint32_t handle = ctx ? MEM32(ctx + 4) : 0;
    int show = n++ < 12;
    if (show)
        void_log("[mv-t] attach(this=%08X size=%u ctx=%08X handle=%08X)", self,
                 size, ctx, handle);
    mv_attach_orig();
    if (show) void_log("[mv-t] attach -> %08X", g_eax);
}

/* ------------------------------------------------------- native inflateBack
 *
 * The upstream adapter (android/host/zlib_native.c) rejects every out() call
 * whose buffer is not inside the guest window and returns Z_BUF_ERROR through
 * zlib's ROOM().  The archive reader stops exactly at the first 32 KiB window
 * flush (6889 input bytes for types.xml, 5328 for index.bin), so this copy of
 * the adapter logs every callback and only rejects a buffer that is genuinely
 * outside the window.  Upstream stays untouched; remove this block once the
 * archive path is verified. */
#include <zlib.h>

enum { BACK_INIT = 0x15004540u, BACK_RUN = 0x15004620u, BACK_END = 0x150054D0u,
       GUEST_ZALLOC = 0x150091C0u, GUEST_ZFREE = 0x150091E0u };

typedef struct nx_back {
    struct nx_back *next;
    uint32_t guest, token, window, window_size;
    int busy, runs, verbose;
    z_stream native;
} nx_back;

static nx_back *nx_streams;
static void_fn nx_prev_init, nx_prev_run, nx_prev_end;
/* The archive reader opens one stream per pak entry (thousands per session),
 * so only the first few are logged in full; after that the log reports just
 * failures and the entries that took long enough to explain a frame hitch. */
enum { NX_BACK_VERBOSE_STREAMS = 8, NX_BACK_SLOW_MS = 20 };
static int nx_back_streams;

/* zlib's object library is built without host/guest_base.h, so x28 does not
 * hold the guest base while inflateBack runs.  These two callbacks therefore
 * swap the real base into x28 for their own body (MEM32/void_call_guest need
 * it) and put zlib's value back before returning: zlib may keep a local in x28
 * across the call.  The upstream adapter used GPTR() here, which is why every
 * archive read stopped at the first 32 KiB window flush. */
static void *nx_gptr(uint32_t va) { return (void *)(g_guest_base_mem + (uintptr_t)va); }

static void nx_back_ret(int result) { g_eax = (uint32_t)result; g_esp += 4; }

static nx_back *nx_back_find(uint32_t guest)
{
    for (nx_back *s = nx_streams; s; s = s->next)
        if (s->guest == guest) return s;
    return NULL;
}

typedef struct {
    nx_back *stream;
    uint32_t input, in_desc, output, out_desc;
} nx_calls;

static unsigned nx_back_input(void *opaque, z_const unsigned char **buffer)
{
    uintptr_t zlib_x28 = g_guest_base;
    nx_guest_base_enter();
    nx_calls *c = opaque;
    uint32_t cell = c->stream->token + 4;
    MEM32(cell) = 0;
    const uint32_t args[] = {c->in_desc, cell};
    uint32_t count = void_call_guest(c->input, 2, args, 0), pointer = MEM32(cell);
    if (c->stream->verbose)
        void_log("[nb] in(%08X desc=%08X) -> count=%u ptr=%08X", c->input, c->in_desc,
                 count, pointer);
    if (count && (!pointer || !void_vm_readable(pointer, count))) {
        g_guest_base = zlib_x28;
        *buffer = NULL;
        return 0;
    }
    *buffer = pointer ? nx_gptr(pointer) : NULL;
    g_guest_base = zlib_x28;
    return count;
}

static int nx_back_output(void *opaque, unsigned char *buffer, unsigned count)
{
    uintptr_t zlib_x28 = g_guest_base;
    nx_guest_base_enter();
    nx_calls *c = opaque;
    uintptr_t offset = (uintptr_t)buffer - (uintptr_t)nx_gptr(c->stream->window);
    int inside = offset <= c->stream->window_size &&
                 count <= c->stream->window_size - offset;
    if (c->stream->verbose)
        void_log("[nb] out(desc=%08X) win=%08X buf=%llX off=%llu count=%u wsize=%u "
                 "base=%llX inside=%d",
                 c->out_desc, c->stream->window, (unsigned long long)(uintptr_t)buffer,
                 (unsigned long long)offset, count, c->stream->window_size,
                 (unsigned long long)g_guest_base_mem, inside);
    if (!inside) {
        g_guest_base = zlib_x28;
        return 1;
    }
    const uint32_t args[] = {c->out_desc, c->stream->window + (uint32_t)offset, count};
    int result = (int)void_call_guest(c->output, 3, args, 0);
    if (c->stream->verbose) void_log("[nb] out -> guest=%d", result);
    g_guest_base = zlib_x28;
    return result;
}

static void nx_back_init(void)
{
    uint32_t guest = MEM32(g_esp + 4), bits = MEM32(g_esp + 8), window = MEM32(g_esp + 12);
    uint32_t version = MEM32(g_esp + 16), size = MEM32(g_esp + 20);
    int standard = guest && void_vm_writable(guest, 56) && version &&
                   void_vm_readable(version, 1) && MEM8(version) == '1' && size == 56 &&
                   bits >= 8 && bits <= 15 && window && void_vm_writable(window, 1u << bits) &&
                   (!MEM32(guest + 32) || MEM32(guest + 32) == GUEST_ZALLOC) &&
                   (!MEM32(guest + 36) || MEM32(guest + 36) == GUEST_ZFREE);
    if (!standard || nx_back_find(guest)) {
        void_log("[nb] init falls back: standard=%d guest=%08X bits=%u window=%08X", standard,
                 guest, bits, window);
        nx_prev_init();
        return;
    }
    MEM32(guest + 24) = 0;
    if (!MEM32(guest + 32)) { MEM32(guest + 32) = GUEST_ZALLOC; MEM32(guest + 40) = 0; }
    if (!MEM32(guest + 36)) MEM32(guest + 36) = GUEST_ZFREE;
    nx_back *s = calloc(1, sizeof *s);
    if (!s) { nx_back_ret(Z_MEM_ERROR); return; }
    int result = inflateBackInit(&s->native, (int)bits, nx_gptr(window));
    if (result != Z_OK) {
        void_log("[nb] init native failed %d", result);
        free(s);
        nx_back_ret(result);
        return;
    }
    s->token = void_galloc(8);
    if (!s->token) {
        inflateBackEnd(&s->native);
        free(s);
        nx_back_ret(Z_MEM_ERROR);
        return;
    }
    s->guest = guest;
    s->window = window;
    s->window_size = 1u << bits;
    s->verbose = nx_back_streams++ < NX_BACK_VERBOSE_STREAMS;
    s->next = nx_streams;
    nx_streams = s;
    MEM32(guest + 28) = s->token;
    if (s->verbose)
        void_log("[nb] init guest=%08X bits=%u window=%08X wsize=%u", guest, bits, window,
                 s->window_size);
    nx_back_ret(Z_OK);
}

static void nx_back_run(void)
{
    uint32_t guest = MEM32(g_esp + 4);
    nx_back *s = nx_back_find(guest);
    if (!s) { nx_prev_run(); return; }
    nx_calls c = {s, MEM32(g_esp + 8), MEM32(g_esp + 12), MEM32(g_esp + 16),
                  MEM32(g_esp + 20)};
    uint32_t input = MEM32(guest), count = MEM32(guest + 4);
    if (s->busy || MEM32(guest + 28) != s->token || !void_dispatch_find(c.input) ||
        !void_dispatch_find(c.output) || !void_vm_writable(s->window, s->window_size)) {
        void_log("[nb] run rejected: busy=%d state=%08X token=%08X in=%d out=%d", s->busy,
                 MEM32(guest + 28), s->token, void_dispatch_find(c.input) != NULL,
                 void_dispatch_find(c.output) != NULL);
        nx_back_ret(Z_STREAM_ERROR);
        return;
    }
    s->native.next_in = input ? nx_gptr(input) : NULL;
    s->native.avail_in = input ? count : 0;
    s->busy = 1;
    uint64_t started = void_monotonic_ns();
    int result = inflateBack(&s->native, nx_back_input, &c, nx_back_output, &c);
    uint64_t elapsed = void_monotonic_ns() - started;
    s->busy = 0;
    MEM32(guest) = s->native.next_in
                       ? (uint32_t)((uintptr_t)s->native.next_in -
                                    (uintptr_t)nx_gptr(0))
                       : 0;
    MEM32(guest + 4) = s->native.avail_in;
    if (s->verbose || result != Z_STREAM_END)
        void_log("[nb] run in=%08X count=%u -> %d left=%u runs=%d", input, count, result,
                 s->native.avail_in, s->runs);
    /* Attribute frame hitches: a pak entry that takes this long is a
     * decompression stall, not the renderer. */
    if (elapsed >= NX_BACK_SLOW_MS * 1000000ull)
        void_log("[nb] slow %llu ms: %u bytes -> %d", (unsigned long long)(elapsed / 1000000ull),
                 count, result);
    s->runs++;
    nx_back_ret(result);
}

static void nx_back_end(void)
{
    uint32_t guest = MEM32(g_esp + 4);
    nx_back *s = nx_back_find(guest);
    if (!s) { nx_prev_end(); return; }
    if (s->busy || !void_vm_writable(guest, 56) || MEM32(guest + 28) != s->token ||
        !MEM32(guest + 36)) {
        void_log("[nb] end rejected: busy=%d state=%08X token=%08X zfree=%08X", s->busy,
                 MEM32(guest + 28), s->token, MEM32(guest + 36));
        nx_back_ret(Z_STREAM_ERROR);
        return;
    }
    int result = inflateBackEnd(&s->native);
    if (result == Z_OK) {
        nx_back **link = &nx_streams;
        while (*link != s) link = &(*link)->next;
        *link = s->next;
        MEM32(guest + 28) = 0;
        void_gfree(s->token);
        free(s);
    }
    nx_back_ret(result);
}

static void nx_back_install(void)
{
    static int done;
    if (done) return;
    done = 1;
    nx_prev_init = void_dispatch_find(BACK_INIT);
    nx_prev_run = void_dispatch_find(BACK_RUN);
    nx_prev_end = void_dispatch_find(BACK_END);
    if (!nx_prev_init || !nx_prev_run || !nx_prev_end) {
        void_log("[nb] lifted inflateBack not found; adapter untouched");
        return;
    }
    void_dispatch_add(BACK_INIT, nx_back_init);
    void_dispatch_add(BACK_RUN, nx_back_run);
    void_dispatch_add(BACK_END, nx_back_end);
    void_log("[nb] logging inflateBack adapter installed");
}

void nx_zlib_trace_install(void)
{
    nx_back_install();
    static const struct { const char *name; int kind; } want[] = {
        {"crc32", Z_CRC},   {"adler32", Z_PLAIN},
        {"inflateBackInit_", Z_PLAIN}, {"inflateBack", Z_BACK},
        {"inflateBackEnd", Z_PLAIN},   {"inflateInit_", Z_PLAIN},
        {"inflate", Z_PLAIN},          {"inflateEnd", Z_PLAIN},
    };
    static int done;
    if (done) return;
    done = 1;
    const char *dlls[] = {"zlib1.dll", "zlibwapi.dll"};
    uint32_t crc_va = z_proc(dlls[0], "crc32");
    if (!crc_va) crc_va = z_proc(dlls[1], "crc32");
    uint32_t adler_va = z_proc(dlls[0], "adler32");
    if (!adler_va) adler_va = z_proc(dlls[1], "adler32");
    void_log("[zlib-t] install: crc32=%08X adler32=%08X", crc_va, adler_va);
    z_selftest(crc_va, adler_va);
    for (size_t i = 0; i < sizeof want / sizeof want[0] && z_used < Z_SLOTS; ++i) {
        uint32_t va = z_proc(dlls[0], want[i].name);
        if (!va) va = z_proc(dlls[1], want[i].name);
        if (!va) continue;
        void_fn orig = void_dispatch_find(va);
        if (!orig) { void_log("[zlib-t] %s at %08X has no lifted body", want[i].name, va); continue; }
        z_tab[z_used].name = want[i].name;
        z_tab[z_used].va = va;
        z_tab[z_used].orig = orig;
        z_tab[z_used].kind = want[i].kind;
        z_tab[z_used].calls = 0;
        void_dispatch_add(va, z_slot[z_used]);
        ++z_used;
    }
    void_log("[zlib-t] tracing %d zlib entries", z_used);

    /* The archive reader (vtable 0xDF48A4) feeds zlib through two virtual
     * calls: +0x0C returns the entry size, +0x14 maps the entry and returns
     * its data pointer.  sub_004B3DE0 stores them at [this+0x10]/[this+0xC],
     * which is exactly zlib's next_in/avail_in, so a zero there means the
     * mapping step failed.  MapViewOfFile is also logged with its result. */
    uint32_t mv = 0;
    for (uint32_t va = GUEST_THUNK_BASE; va < GUEST_THUNK_LIMIT; va += 16) {
        const char *name = void_thunk_name(va);
        if (!name) break;
        if (!strcmp(name, "kernel32.dll!MapViewOfFile")) { mv = va; break; }
    }
    mv_mapview_orig = mv ? void_dispatch_find(mv) : NULL;
    if (mv_mapview_orig) void_dispatch_add(mv, mv_mapview);
    mv_size_orig = void_dispatch_find(0x004CECC0u);
    if (mv_size_orig) void_dispatch_add(0x004CECC0u, mv_size);
    mv_attach_orig = void_dispatch_find(0x00AD0D70u);
    if (mv_attach_orig) void_dispatch_add(0x00AD0D70u, mv_attach);
    void_log("[mv-t] MapViewOfFile=%08X size=%d attach=%d", mv,
             mv_size_orig != NULL, mv_attach_orig != NULL);
}

/* --------------------------------------------------- DirectInput state trace
 *
 * Diagnostic: the engine never imports GetAsyncKeyState/GetKeyState; it polls
 * the DirectInput devices, so camera, zoom and wheel all come from the action
 * map in the profile's input.cfg.  The device methods are host COM thunks
 * named "IDirectInputDevice8#N" that exist only after the device object is
 * created, so this wraps the DirectInput8Create import, then IDirectInput8#3
 * (CreateDevice), and finally GetDeviceState (#9): the log then says whether
 * the engine polls the keyboard and the mouse and exactly what it reads.
 * Read-only observation; it never changes guest state. */
static void_fn di_create_orig, di_device_orig, di_state_orig;
static int di_state_calls, di_mouse_logs;
static char di_keys_last[256];

static uint32_t di_thunk(const char *name)
{
    for (uint32_t va = GUEST_THUNK_BASE; va < GUEST_THUNK_LIMIT; va += 16) {
        const char *n = void_thunk_name(va);
        if (!n) break;
        if (!strcmp(n, name)) return va;
    }
    return 0;
}

static void di_state_wrap(void)
{
    uint32_t size = MEM32(g_esp + 8), out = MEM32(g_esp + 12);
    di_state_orig();
    if ((int32_t)g_eax != 0) {
        if (di_state_calls++ < 6) void_log("[inp] GetDeviceState(%u) -> %08X", size, g_eax);
        return;
    }
    ++di_state_calls;
    if (!out) return;
    const uint8_t *p = (const uint8_t *)nx_gptr(out);
    if (size >= 256) {
        char line[256];
        int n = 0;
        for (int i = 0; i < 256 && n < 240; ++i)
            if (p[i] & 0x80) n += snprintf(line + n, sizeof line - (size_t)n, " %02X", i);
        line[n] = 0;
        if (strcmp(line, di_keys_last)) {
            snprintf(di_keys_last, sizeof di_keys_last, "%s", line);
            void_log("[inp] keyboard down:%s", line);
        }
    } else if (size >= 12) {
        int32_t dx, dy, dz;
        memcpy(&dx, p, 4);
        memcpy(&dy, p + 4, 4);
        memcpy(&dz, p + 8, 4);
        if ((dx || dy || dz) && di_mouse_logs < 200) {
            ++di_mouse_logs;
            void_log("[inp] mouse d=%d,%d,%d b=%02X%02X%02X", dx, dy, dz, p[12], p[13], p[14]);
        }
    }
}

static void di_device_wrap(void)
{
    di_device_orig();
    if (di_state_orig) return;
    uint32_t state = di_thunk("IDirectInputDevice8#9");
    if (!state) return;
    di_state_orig = void_dispatch_find(state);
    if (!di_state_orig) return;
    void_dispatch_add(state, di_state_wrap);
    void_log("[inp] tracing GetDeviceState at %08X", state);
}

static void di_create_wrap(void)
{
    di_create_orig();
    if (di_device_orig) return;
    uint32_t create = di_thunk("IDirectInput8#3");
    if (!create) return;
    di_device_orig = void_dispatch_find(create);
    if (!di_device_orig) return;
    void_dispatch_add(create, di_device_wrap);
    void_log("[inp] tracing CreateDevice at %08X", create);
}

void nx_input_trace_install(void)
{
    static int done;
    if (done) return;
    done = 1;
    uint32_t create = di_thunk("DirectInput8Create");
    di_create_orig = create ? void_dispatch_find(create) : NULL;
    if (!di_create_orig) {
        void_log("[inp] DirectInput8Create thunk not found; input trace off");
        return;
    }
    void_dispatch_add(create, di_create_wrap);
    void_log("[inp] tracing DirectInput8Create at %08X", create);
}
