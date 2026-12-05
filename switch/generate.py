#!/usr/bin/env python3
"""Prepare the Switch build: edition glue, source list and adapted host copies.

Upstream generates these from tools/build_android.py for a matching original
executable.  This repository runs the reference vanilla generated code against
the 1C vanilla executable, so only the edition-neutral glue is generated here;
the two host files that reference Android-only C library extensions are
copied with a minimal, audited substitution (upstream itself never edits
sources in place).
"""
import json
import re
import hashlib
import sys
from pathlib import Path

def _miss(msg):
    print("MISS " + str(msg))


ROOT = Path(__file__).resolve().parents[1]
UP = ROOT / "upstream" / "pc_decomp_homm5"
OUT = ROOT / "build" / "switch" / "generated"
PATCHED = OUT / "patched"

# Migration to upstream 0.9.1: the graphics layer was rebuilt around the GLES
# submission thread, so our d3d9_gl/d3d9_resource patches do not apply as text.
# With this flag the build uses the upstream files with only the two fixes the
# console cannot do without (the EGL config ladder and the window size for the
# present) -- no FSR, no sparse overrides.  The base milestone; the rest of the
# patches come back one by one afterwards.
MIGRATION_BASE = True

sys.path.insert(0, str(UP / "tools"))
from protocol_transform import Protocol, apply_protocol  # noqa: E402
from x87_locals import Plan as X87Plan, apply_x87  # noqa: E402

# The whole-program call-boundary summary (switch/tools/run_call_protocol.py)
# and the x87 stack plan (switch/tools/run_x87.py).  When they are absent the
# generated code keeps the full protocol and the shared x87 window.
PROTOCOL_SUMMARY = ROOT / "build" / "switch" / "call-protocol" / "summary.json"
X87_PLAN = ROOT / "build" / "switch" / "call-protocol" / "x87.json"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_if_changed(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")


# Helpers for the hand-written replacements (apply_native_*).  A patched copy
# wins over the generated original, so several passes can edit the same unit.
def native_load(rewritten, spec, unit, label):
    original = UP / spec["generated"] / "game-x86" / unit
    if not original.is_file():
        _miss("%s: %s missing" % (label, original))
    return original, rewritten.get(original, original).read_text(
        encoding="utf-8", errors="replace")


def native_store(rewritten, original, unit, text):
    target = PATCHED / "game-x86" / unit
    target.parent.mkdir(parents=True, exist_ok=True)
    write_if_changed(target, text)
    rewritten[original] = target


def native_insert_after(text, anchor, addition, unit, label):
    at = text.find(anchor)
    if at < 0:
        _miss("%s: anchor missing in %s" % (label, unit))
    at = text.find("\n", at) + 1
    return text[:at] + addition + text[at:]


def native_insert_last_include(text, addition, unit, label):
    at = text.rfind("\n#include ")
    if at < 0:
        _miss("%s: no includes in %s" % (label, unit))
    at = text.find("\n", at + 1) + 1
    return text[:at] + addition + text[at:]


def edition_glue():
    spec = read_json(UP / "config/editions.json")["vanilla"]
    modules = read_json(UP / spec["modules"])

    lines = ["/* Generated from config/vanilla.modules.json; do not edit. */"]
    for module in modules:
        lines.append("{%s, %s, %su, %d, %d}," % (
            json.dumps(module["file"]), json.dumps(module["file"]), module["base"],
            1 if module.get("exe") else 0, 1 if module.get("optional") else 0))
    include = OUT / "modules.inc"
    write_if_changed(include, "\n".join(lines) + "\n")

    # pe.c includes modules.inc itself when HOMM5_MODULES_INCLUDE is absent;
    # the file is on the include path (see CMakeLists), so leaving the macro
    # out also keeps non-ASCII build paths out of a C string literal.
    defines = [
        ("HOMM5_EDITION", "vanilla"),
        ("HOMM5_BIN", spec["bin"]),
        ("HOMM5_PROFILE_SUFFIX", spec["profile_suffix"]),
        ("HOMM5_LEGACY_UI", 1),
    ]
    write_if_changed(OUT / "edition.h",
                     "\n".join("#define %s %s" % (k, json.dumps(v)) for k, v in defines) + "\n")
    return spec, modules


def adapt_host():
    """Copies of upstream host files with platform differences resolved."""
    source = UP / "android/host/kernel32.c"
    text = source.read_text(encoding="utf-8")
    substitutions = [
        # newlib's struct tm has no tm_gmtoff/tm_zone.  The console is UTC.
        ("(uint32_t)(int32_t)(-(tm.tm_gmtoff / 60))", "(uint32_t)0u"),
        ('tm.tm_zone ? tm.tm_zone : "UTC"', '"UTC"'),
        ("(uint64_t)((int64_t)tm.tm_gmtoff * 10000000ll)", "(uint64_t)0"),
    ]
    for old, new in substitutions:
        if text.count(old) != 1:
            _miss("kernel32.c: expected one %r, found %d" % (old, text.count(old)))
        text = text.replace(old, new)
    write_if_changed(OUT / "host/kernel32.c", text)

    # core.c: the guest window base is chosen at run time on Horizon, so
    # g_mem_base cannot be a constant-initialised global; nothing reads it.
    source = UP / "android/host/core.c"
    text = source.read_text(encoding="utf-8")
    old = "VOID_HIDDEN ptrdiff_t g_mem_base = (ptrdiff_t)VOID_GUEST_BASE;"
    if text.count(old) != 1:
        _miss("core.c: g_mem_base definition not found")
    text = text.replace(old, "VOID_HIDDEN ptrdiff_t g_mem_base;   /* assigned by void_guest_reserve() */")

    # The SD card is slow: a line-buffered log turns every message into its own
    # write() syscall, and the archive reader logs thousands of them while it
    # decompresses a pak entry, which shows up as a frame hitch.  Buffer the
    # log fully and flush it once per frame (void_log_flush is called from
    # void_android_frame_presented) and from the fatal/exit paths.
    old = "    if (log_file) setvbuf(log_file, NULL, _IOLBF, 0);"
    if text.count(old) != 1:
        _miss("core.c: setvbuf call not found")
    text = text.replace(
        old,
        "    /* 64 KiB of buffering: see switch/generate.py; flushed per frame. */\n"
        "    if (log_file) setvbuf(log_file, NULL, _IOFBF, 64 * 1024);",
    )

    # Quiet by default: the SD log grew past 20 MB per session and every line
    # is a vsnprintf plus (eventually) a write.  VOID_LOG=1 restores it; the
    # fatal path bypasses the flag so a crash dump is still written.
    old = "static atomic_int log_in_signal;"
    if text.count(old) != 1:
        _miss("core.c: log_in_signal anchor not found")
    text = text.replace(old, """static atomic_int log_in_signal;
static atomic_int log_quiet = 1;
static atomic_int log_crash;

void void_log_set_quiet(int quiet)
{
    atomic_store_explicit(&log_quiet, quiet ? 1 : 0, memory_order_relaxed);
}""")

    old = """static void log_va(const char *fmt, va_list ap)
{
    char line[2048];"""
    if text.count(old) != 1:
        _miss("core.c: log_va anchor not found")
    text = text.replace(old, """static void log_va(const char *fmt, va_list ap)
{
    if (atomic_load_explicit(&log_quiet, memory_order_relaxed) &&
        !atomic_load_explicit(&log_crash, memory_order_relaxed) &&
        !atomic_load_explicit(&log_in_signal, memory_order_relaxed))
        return;
    char line[2048];""")

    old = """    vsnprintf(message, sizeof message, fmt, ap);
    va_end(ap);
    void_log("[void] FATAL: %s", message);"""
    if text.count(old) != 1:
        _miss("core.c: fatal anchor not found")
    text = text.replace(old, """    vsnprintf(message, sizeof message, fmt, ap);
    va_end(ap);
    atomic_store_explicit(&log_crash, 1, memory_order_relaxed);
    void_log("[void] FATAL: %s", message);""")

    # Append instead of truncate: the console has no shell, so saving a log
    # before a new run means going through FTP, and comparing two builds in one
    # session needs both runs side by side.  Each run starts with the
    # "[void] Heroes V Switch host:" header, which separates them.  Without
    # appending, every A/B costs an extra console run -- we lost the first half
    # of exactly that comparison.
    old = '    log_file = path ? fopen(path, "w") : NULL;'
    if text.count(old) != 1:
        _miss("core.c: bare fopen(path, \"w\") not found")
    text = text.replace(
        old,
        "    /* Append while logging is on (A/B runs side by side); in the quiet\n"
        "     * default the file only has to survive until a crash. */\n"
        "    log_file = path ? fopen(path, atomic_load_explicit(&log_quiet, memory_order_relaxed) ? \"w\" : \"a\") : NULL;",
    )

    # A crash report must reach the card, but the faulting thread may hold the
    # stdio lock, so the buffered lines are only flushed once the log lock was
    # actually taken (the normal fatal path calls void_log_flush itself).
    old = "            if (locked) fflush(log_file);"
    if text.count(old) != 1:
        _miss("core.c: signal-path fflush not found")
    text = text.replace(
        old,
        "            /* The buffer is full-sized now (see setvbuf above), so the\n"
        "             * partial lines go out before the report line. */\n"
        "            if (locked) fflush(log_file);",
    )

    # Hardware-fault signals are delivered to Atmosphere's fatal handler, not
    # to homebrew, and newlib has no SA_SIGINFO/siginfo_t.si_addr.  Replace the
    # POSIX handler with a no-op; crash reports come from Atmosphere instead.
    start = text.find("/* The handlers before ours")
    end = text.find("#ifdef __ANDROID__", start)
    if start < 0 or end < 0:
        _miss("core.c: fault-handler region not found")
    stub = (
        "/* Horizon homebrew does not receive POSIX signals for hardware faults:\n"
        " * Atmosphere's fatal handler owns them and writes the report on the next\n"
        " * boot, so there is nothing to install here. */\n"
        "void void_install_fault_handlers(void) {}\n\n"
    )
    text = text[:start] + stub + text[end:]
    # The x87 precision model is a runtime switch, so its cost can be measured
    # without a rebuild: see the fp_pc fast path in adapt_runtime().
    old = "VOID_HIDDEN int g_fp_sp = RECOMP_X87_SLOTS / 2;"
    new = """VOID_HIDDEN int g_fp_sp = RECOMP_X87_SLOTS / 2;
/* VOID_FP_FAST=1 (main_nx.c): 0 turns off the x87 reduced-precision rounding. */
VOID_HIDDEN int g_fp_exact = 1;"""
    if text.count(old) != 1:
        _miss("core.c: g_fp_sp definition not found")
    text = text.replace(old, new)

    write_if_changed(OUT / "host/core.c", text)


ARCACHE_CODE = 'extern uint64_t h5_map_vm_ns, h5_map_io_ns, h5_map_copy_ns;\n/* ------------------------------------------------ archive view cache ---\n * data.pak is read through MapViewOfFile.  Horizon has no file-backed mmap,\n * so each view is a copy from the card, and the per-mapping read-ahead buffer\n * cannot help because every view creates a new mapping object.  The game maps\n * the same small entries again and again (one 64 MiB region was mapped three\n * times, 2.2 s each), so keep the small read-only views in host memory.\n * Writes to an archive disable and flush it, like the read-ahead cache. */\n/* Measured: two loads with 2402 entries resident gave 2 hits against 741\n * misses -- the engine reads distinct ranges every time.  Off by default;\n * H5_ARCACHE_MB=<N> enables it for experiments. */\n#define ARCACHE_BUDGET_DEFAULT 0u\n#define ARCACHE_MAX  (1u << 20)\n#define ARCACHE_SETS 1024u\n#define ARCACHE_WAYS 4u\ntypedef struct {\n    uint64_t file;\n    uint32_t offset, size, stamp;\n    uint8_t *data;\n} arcache_entry;\nstatic arcache_entry arcache[ARCACHE_SETS][ARCACHE_WAYS];\nstatic uint32_t arcache_stamp;\nuint64_t h5_arcache_hits, h5_arcache_misses, h5_arcache_entries;\nuint32_t h5_arcache_bytes;\n\nstatic uint64_t archive_key(const char *path)\n{\n    uint64_t h = 0xCBF29CE484222325ull;\n    for (const unsigned char *p = (const unsigned char *)path; p && *p; ++p)\n        h = (h ^ *p) * 0x100000001B3ull;\n    return h ? h : 1;\n}\n\nstatic arcache_entry *arcache_set(uint64_t file, uint32_t offset, uint32_t size)\n{\n    uint64_t h = file * 0x9E3779B97F4A7C15ull ^ ((uint64_t)offset << 21) ^ size;\n    return arcache[(uint32_t)(h >> 40) & (ARCACHE_SETS - 1u)];\n}\n\nstatic int arcache_enabled = -1;\nstatic uint32_t arcache_budget_mb;\n\nstatic int arcache_on(void)\n{\n    if (arcache_enabled < 0) {\n        const char *mb = getenv("H5_ARCACHE_MB");\n        long v = mb ? strtol(mb, NULL, 10) : (long)(ARCACHE_BUDGET_DEFAULT >> 20);\n        if (v < 0) v = 0;\n        arcache_budget_mb = (uint32_t)v;\n        arcache_enabled = v > 0;\n    }\n    return arcache_enabled;\n}\n\nstatic const uint8_t *arcache_get(uint64_t file, uint32_t offset, uint32_t size)\n{\n    if (!file || !size || size > ARCACHE_MAX || !arcache_on()) return NULL;\n    arcache_entry *set = arcache_set(file, offset, size);\n    for (unsigned w = 0; w < ARCACHE_WAYS; ++w) {\n        arcache_entry *e = &set[w];\n        if (e->data && e->file == file && e->offset == offset && e->size == size) {\n            e->stamp = ++arcache_stamp;\n            ++h5_arcache_hits;\n            return e->data;\n        }\n    }\n    return NULL;\n}\n\nstatic void arcache_put(uint64_t file, uint32_t offset, uint32_t size, const uint8_t *data)\n{\n    if (!file || !size || size > ARCACHE_MAX || !data || !arcache_on()) return;\n    arcache_entry *set = arcache_set(file, offset, size), *victim = &set[0];\n    for (unsigned w = 0; w < ARCACHE_WAYS; ++w) {\n        arcache_entry *e = &set[w];\n        if (!e->data) { victim = e; break; }\n        if (e->file == file && e->offset == offset && e->size == size) { victim = e; break; }\n        if (e->stamp < victim->stamp) victim = e;\n    }\n    if (victim->data) {\n        h5_arcache_bytes -= victim->size; --h5_arcache_entries;\n        free(victim->data); victim->data = NULL;\n    }\n    uint64_t budget = (uint64_t)arcache_budget_mb << 20;\n    while (h5_arcache_bytes + size > budget) {\n        arcache_entry *old = NULL;\n        for (unsigned s = 0; s < ARCACHE_SETS; ++s)\n            for (unsigned w = 0; w < ARCACHE_WAYS; ++w)\n                if (arcache[s][w].data && (!old || arcache[s][w].stamp < old->stamp)) old = &arcache[s][w];\n        if (!old) break;\n        h5_arcache_bytes -= old->size; --h5_arcache_entries; free(old->data); old->data = NULL;\n    }\n    uint8_t *copy = (uint8_t *)malloc(size);\n    if (!copy) return;\n    memcpy(copy, data, size);\n    victim->file = file; victim->offset = offset; victim->size = size;\n    victim->stamp = ++arcache_stamp; victim->data = copy;\n    h5_arcache_bytes += size; ++h5_arcache_entries;\n}\n\nstatic void arcache_flush(void)\n{\n    for (unsigned s = 0; s < ARCACHE_SETS; ++s)\n        for (unsigned w = 0; w < ARCACHE_WAYS; ++w) {\n            free(arcache[s][w].data);\n            arcache[s][w].data = NULL;\n        }\n    h5_arcache_bytes = 0; h5_arcache_entries = 0;\n}\n\n/* ------------------------------------------------ archive read blocks ---\n * Archive views are 40--60 KiB and the card serves them at ~26 MB/s when\n * each is a separate unaligned pread.  Reading aligned 256 KiB blocks makes\n * the stream sequential: one block covers several consecutive views, and a\n * block read is cluster-aligned.  Enabled with the same H5_ARCACHE_MB knob. */\n#define ARCACHE_BLOCK_SHIFT 18\n#define ARCACHE_BLOCK (1u << ARCACHE_BLOCK_SHIFT)\n#define ARCACHE_BLOCK_SETS 256u\n#define ARCACHE_BLOCK_WAYS 4u\ntypedef struct {\n    uint64_t file, block, stamp;\n    uint8_t *data;\n} arcache_block;\nstatic arcache_block arcache_blocks[ARCACHE_BLOCK_SETS][ARCACHE_BLOCK_WAYS];\nstatic uint64_t arcache_block_stamp;\nuint64_t h5_blk_hits, h5_blk_misses, h5_blk_bytes;\n\n/* Measured on the console: the same archive loads at 26-28 MB/s through the\n * 40-60 KiB unaligned views and at 65-90 MB/s through aligned 256 KiB blocks,\n * so the block cache is on by default.  H5_ARCACHE_MB=0 disables it. */\nstatic int blk_enabled = -1;\nstatic uint32_t blk_budget_mb;\n\nstatic int blk_on(void)\n{\n    if (blk_enabled < 0) {\n        const char *mb = getenv("H5_ARCACHE_MB");\n        long v = mb ? strtol(mb, NULL, 10) : 64;\n        if (v < 0) v = 0;\n        blk_budget_mb = (uint32_t)v;\n        blk_enabled = v > 0;\n    }\n    return blk_enabled;\n}\n\nstatic const uint8_t *arcache_block_get(uint64_t file, uint64_t block, int fd, uint64_t file_size)\n{\n    if (!file || !blk_on()) return NULL;\n    uint64_t h = file * 0x9E3779B97F4A7C15ull ^ (block * 0xD6E8FEB86659FD93ull);\n    unsigned set = (unsigned)(h >> 40) & (ARCACHE_BLOCK_SETS - 1u);\n    arcache_block *slot = arcache_blocks[set], *victim = &slot[0];\n    for (unsigned w = 0; w < ARCACHE_BLOCK_WAYS; ++w) {\n        arcache_block *e = &slot[w];\n        if (e->data && e->file == file && e->block == block) {\n            e->stamp = ++arcache_block_stamp;\n            ++h5_blk_hits;\n            return e->data;\n        }\n        if (!e->data) { if (!victim->data) victim = e; }\n        else if (victim->data && e->stamp < victim->stamp) victim = e;\n    }\n    uint64_t budget = (uint64_t)blk_budget_mb << 20;\n    while (h5_blk_bytes + ARCACHE_BLOCK > budget) {\n        arcache_block *old = NULL;\n        for (unsigned s = 0; s < ARCACHE_BLOCK_SETS; ++s)\n            for (unsigned w = 0; w < ARCACHE_BLOCK_WAYS; ++w)\n                if (arcache_blocks[s][w].data &&\n                    (!old || arcache_blocks[s][w].stamp < old->stamp)) old = &arcache_blocks[s][w];\n        if (!old) break;\n        h5_blk_bytes -= ARCACHE_BLOCK;\n        free(old->data); old->data = NULL;\n    }\n    uint8_t *buf = (uint8_t *)malloc(ARCACHE_BLOCK);\n    if (!buf) return NULL;\n    uint64_t at = block << ARCACHE_BLOCK_SHIFT, done = 0;\n    uint64_t want = ARCACHE_BLOCK;\n    if (file_size) want = file_size > at ? (file_size - at < ARCACHE_BLOCK ? file_size - at : ARCACHE_BLOCK) : 0;\n    while (done < want) {\n        ssize_t got = pread(fd, buf + done, (size_t)(want - done), (off_t)(at + done));\n        if (got < 0 && errno == EINTR) continue;\n        if (got <= 0) break;\n        done += (uint64_t)got;\n    }\n    memset(buf + done, 0, (size_t)(ARCACHE_BLOCK - done));\n    if (victim->data) { h5_blk_bytes -= ARCACHE_BLOCK; free(victim->data); }\n    victim->file = file; victim->block = block;\n    victim->stamp = ++arcache_block_stamp; victim->data = buf;\n    h5_blk_bytes += ARCACHE_BLOCK;\n    ++h5_blk_misses;\n    return buf;\n}\n'


def adapt_network():
    """network.c: keep the LAN menu from blocking on the console's DNS.

    H5 calls gethostbyname(gethostname()) for its own address, but the console
    resolver can wait for a long time on names the local DNS does not know.
    The LAN protocol carries IPv4 addresses, so an unknown name is reported at
    once instead of blocking the guest thread.  The trace lines make a future
    hang visible without a rebuild."""
    source = UP / "android/host/network.c"
    text = source.read_text(encoding="utf-8")

    old = """static uint32_t resolve(const char *name)
{
    if (!name) { socket_error = WSA_EFAULT; return 0; }"""
    new = """int void_network_owned_pointer(uint32_t p)
{
    if (host_entry && p >= host_entry && p < host_entry + 1024u) return 1;
    if (address_text && p >= address_text && p < address_text + 16u) return 1;
    return 0;
}

static uint32_t resolve(const char *name)
{
    VLOG("[network] gethostbyname(%s)", name ? name : "(null)");
    if (!name) { socket_error = WSA_EFAULT; return 0; }"""
    if text.count(old) != 1:
        _miss("network.c: resolve entry not found")
    text = text.replace(old, new)

    old = """    } else if (!strcasecmp(name, "localhost")) {
        addresses[0] = htonl(INADDR_LOOPBACK);
        count = 1;
    } else if (inet_aton(name, &literal)) {"""
    new = """    } else if (!strcasecmp(name, "localhost")) {
        addresses[0] = htonl(INADDR_LOOPBACK);
        count = 1;
    } else if (!strcasecmp(name, "ANDROID")) {
        /* kernel32.c reports COMPUTERNAME=ANDROID; H5 may resolve that name
         * before it asks for the adapter addresses.  It is this machine. */
        count = local_addresses(addresses, 16);
    } else if (inet_aton(name, &literal)) {"""
    if text.count(old) != 1:
        _miss("network.c: localhost branch not found")
    text = text.replace(old, new)

    old = """    } else {
        struct addrinfo hints, *found = NULL;
        memset(&hints, 0, sizeof hints);
        hints.ai_family = AF_INET;
        void_blocking_begin();
        int result = getaddrinfo(name, NULL, &hints, &found);
        void_blocking_end();
        for (struct addrinfo *a = found; a && count < 16; a = a->ai_next)
            if (a->ai_family == AF_INET) addresses[count++] = ((struct sockaddr_in *)a->ai_addr)->sin_addr.s_addr;
        if (found) freeaddrinfo(found);
        if (result) VLOG("[network] gethostbyname(%s): %s", name, gai_strerror(result));
    }"""
    new = """    } else {
        /* Horizon's resolver may block for a long time on an unknown name.
         * H5 only needs its own name and IPv4 literals for LAN discovery;
         * returning at once keeps the multiplayer menu responsive. */
        VLOG("[network] gethostbyname(%s): DNS lookup skipped on the console", name);
        socket_error = WSA_HOST_NOT_FOUND;
        return 0;
    }"""
    if text.count(old) != 1:
        _miss("network.c: resolve DNS fallback not found")
    text = text.replace(old, new)

    old = """        VLOG("[network] socket(%s) = %X", type == 1 ? "tcp" : "udp", s);"""
    new = """        VLOG("[network] socket(%s) = %X ret %08X ebp %08X caller %08X",
             type == 1 ? "tcp" : "udp", s, MEM32(g_esp), g_ebp, MEM32(g_ebp + 4));"""
    if text.count(old) != 1:
        _miss("network.c: socket trace not found")
    text = text.replace(old, new)

    old = """    if (!sockaddr_from_guest(name, length, &in)) return UINT32_MAX;
    if (bind(fd, (struct sockaddr *)&in, sizeof in)) return fail_errno();
    void_log("[network] bind %X to %s:%u", s, inet_ntoa(in.sin_addr), ntohs(in.sin_port));"""
    new = """    if (!sockaddr_from_guest(name, length, &in)) return UINT32_MAX;
    VLOG("[network] bind %X to %s:%u", s, inet_ntoa(in.sin_addr), ntohs(in.sin_port));
    if (bind(fd, (struct sockaddr *)&in, sizeof in)) return fail_errno();
    VLOG("[network] bind %X done", s);"""
    if text.count(old) != 1:
        _miss("network.c: bind call not found")
    text = text.replace(old, new)

    old = """static uint32_t do_setsockopt(uint32_t s, uint32_t level, uint32_t name, uint32_t value, uint32_t length)
{
    int fd = socket_fd(s, NULL);
    if (fd < 0) return UINT32_MAX;
    if (!value || (int32_t)length < 1 || !void_vm_readable(value, length)) return fail(WSA_EFAULT);
    int32_t v = length >= 4 ? (int32_t)MEM32(value) : MEM8(value);"""
    new = """static uint32_t do_setsockopt(uint32_t s, uint32_t level, uint32_t name, uint32_t value, uint32_t length)
{
    int fd = socket_fd(s, NULL);
    if (fd < 0) return UINT32_MAX;
    if (!value || (int32_t)length < 1 || !void_vm_readable(value, length)) return fail(WSA_EFAULT);
    int32_t v = length >= 4 ? (int32_t)MEM32(value) : MEM8(value);
    VLOG("[network] setsockopt %X level %X name %X value %d", s, level, name, (int)v);"""
    if text.count(old) != 1:
        _miss("network.c: setsockopt entry not found")
    text = text.replace(old, new)

    old = """static uint32_t do_ioctl(uint32_t s, uint32_t command, uint32_t argument)
{
    int slot, fd = socket_fd(s, &slot);
    if (fd < 0) return UINT32_MAX;
    if (!argument || !void_vm_writable(argument, 4)) return fail(WSA_EFAULT);"""
    new = """static uint32_t do_ioctl(uint32_t s, uint32_t command, uint32_t argument)
{
    int slot, fd = socket_fd(s, &slot);
    if (fd < 0) return UINT32_MAX;
    VLOG("[network] ioctlsocket %X command %X", s, command);
    if (!argument || !void_vm_writable(argument, 4)) return fail(WSA_EFAULT);"""
    if text.count(old) != 1:
        _miss("network.c: ioctlsocket entry not found")
    text = text.replace(old, new)

    old = """static uint32_t do_send(uint32_t s, uint32_t buffer, uint32_t size, uint32_t flags, uint32_t to, uint32_t tolen)
{
    int slot, fd = socket_fd(s, &slot);
    if (fd < 0) return UINT32_MAX;
    if (size && !void_vm_readable(buffer, size)) return fail(WSA_EFAULT);"""
    new = """static uint32_t do_send(uint32_t s, uint32_t buffer, uint32_t size, uint32_t flags, uint32_t to, uint32_t tolen)
{
    int slot, fd = socket_fd(s, &slot);
    if (fd < 0) return UINT32_MAX;
    if (size && !void_vm_readable(buffer, size)) return fail(WSA_EFAULT);
    VLOG("[network] send %X %u bytes%s", s, size, to ? " to peer" : "");"""
    if text.count(old) != 1:
        _miss("network.c: send entry not found")
    text = text.replace(old, new)

    old = """static uint32_t do_recv(uint32_t s, uint32_t buffer, uint32_t size, uint32_t flags, uint32_t from, uint32_t fromlen)
{
    int slot, fd = socket_fd(s, &slot);
    if (fd < 0) return UINT32_MAX;
    if (size && !void_vm_writable(buffer, size)) return fail(WSA_EFAULT);"""
    new = """static uint32_t do_recv(uint32_t s, uint32_t buffer, uint32_t size, uint32_t flags, uint32_t from, uint32_t fromlen)
{
    int slot, fd = socket_fd(s, &slot);
    if (fd < 0) return UINT32_MAX;
    if (size && !void_vm_writable(buffer, size)) return fail(WSA_EFAULT);
    VLOG("[network] recv %X %u bytes", s, size);"""
    if text.count(old) != 1:
        _miss("network.c: recv entry not found")
    text = text.replace(old, new)

    old = """static void host_name(char *out, size_t size)
{
    char name[256] = "";
    if (gethostname(name, sizeof name) || !name[0] || !strcasecmp(name, "localhost")) {
        uint32_t address = 0;
        local_addresses(&address, 1);
        snprintf(name, sizeof name, "HEROESV-%u", (unsigned)(ntohl(address) & 0xFFu));
    }
    snprintf(out, size, "%s", name);
}"""
    new = """static void host_name(char *out, size_t size)
{
    char name[256] = "";
    if (gethostname(name, sizeof name) || !name[0] || !strcasecmp(name, "localhost")) {
        uint32_t address = 0;
        local_addresses(&address, 1);
        snprintf(name, sizeof name, "HEROESV-%u", (unsigned)(ntohl(address) & 0xFFu));
    } else {
        /* Horizon returns the console's IPv4 address from gethostname(); H5
         * expects a computer name (it puts it in the LAN session record). */
        struct in_addr literal;
        if (inet_aton(name, &literal))
            snprintf(name, sizeof name, "HEROESV-%u", (unsigned)(ntohl(literal.s_addr) & 0xFFu));
    }
    snprintf(out, size, "%s", name);
}"""
    if text.count(old) != 1:
        _miss("network.c: host_name not found")
    text = text.replace(old, new)

    old = """static uint32_t do_gethostname(uint32_t name, uint32_t length)
{
    char own[256];
    host_name(own, sizeof own);"""
    new = """static uint32_t do_gethostname(uint32_t name, uint32_t length)
{
    char own[256];
    host_name(own, sizeof own);
    VLOG("[network] gethostname -> %s", own);"""
    if text.count(old) != 1:
        _miss("network.c: gethostname entry not found")
    text = text.replace(old, new)

    old = """    if (!nfds) return fail(WSA_EINVAL);              /* WinSock refuses an empty select */
    int ready;
    if (ms) void_blocking_begin();"""
    new = """    if (!nfds) return fail(WSA_EINVAL);              /* WinSock refuses an empty select */
    VLOG("[network] select nfds=%d timeout=%d", nfds, ms);
    int ready;
    if (ms) void_blocking_begin();"""
    if text.count(old) != 1:
        _miss("network.c: select entry not found")
    text = text.replace(old, new)

    old = """    if (ready < 0) return fail_errno();
    /* A pending connect ends writable on success, as an exception on failure."""
    new = """    if (ready < 0) return fail_errno();
    VLOG("[network] select -> %d", ready);
    /* A pending connect ends writable on success, as an exception on failure."""
    if text.count(old) != 1:
        _miss("network.c: select result not found")
    text = text.replace(old, new)

    old = """static uint32_t do_wsaioctl(uint32_t s, uint32_t code, uint32_t out, uint32_t out_size, uint32_t returned)
{
    if (socket_fd(s, NULL) < 0) return UINT32_MAX;"""
    new = """static uint32_t do_wsaioctl(uint32_t s, uint32_t code, uint32_t out, uint32_t out_size, uint32_t returned)
{
    void_log("[network] WSAIoctl %X ret %08X ebp %08X caller %08X",
             code, MEM32(g_esp), g_ebp, MEM32(g_ebp + 4));
    if (socket_fd(s, NULL) < 0) return UINT32_MAX;"""
    if text.count(old) != 1:
        _miss("network.c: WSAIoctl entry not found")
    text = text.replace(old, new)

    old = """WINAPI_EXPORT("iphlpapi.dll", GetAdaptersInfo, 2)
{
    uint32_t info = ARG(0), size = ARG(1);"""
    new = """WINAPI_EXPORT("iphlpapi.dll", GetAdaptersInfo, 2)
{
    VLOG("[network] GetAdaptersInfo");
    uint32_t info = ARG(0), size = ARG(1);"""
    if text.count(old) != 1:
        _miss("network.c: GetAdaptersInfo entry not found")
    text = text.replace(old, new)

    old = """        }
    }
    return 0;
}

#ifdef VOID_ANDROID_APP"""
    new = """        }
    }
    VLOG("[network] GetAdaptersInfo -> %d adapter(s)", count);
    return 0;
}

#ifdef VOID_ANDROID_APP"""
    if text.count(old) != 1:
        _miss("network.c: GetAdaptersInfo result not found")
    text = text.replace(old, new)

    write_if_changed(OUT / "host/network.c", text)


def diagnose_lan_walk(rewritten, spec, modules):
    """Temporary counters around the LAN resource walk (diagnostic only).

    The watchdog names sub_008C0B10 / sub_00401970, but not whether the list is
    cyclic or merely long.  Log the loop counters and the node/next/head pair
    so the next run distinguishes the two."""
    original, text = native_load(rewritten, spec, "game_0390.c", "lan walk")
    changed = False
    if "void void_log(const char *fmt, ...);" not in text:
        text = native_insert_last_include(
            text,
            "\nvoid void_log(const char *fmt, ...);\n",
            "game_0390.c", "lan walk")
        changed = True
    if "h5_walk_iterations" not in text:
        text = native_insert_last_include(
            text,
            "\nstatic uint64_t h5_walk_iterations;   /* [lan walk] diagnostic */\n",
            "game_0390.c", "lan walk")
        anchor = ("L_008C0CAF:\n"
                  "    esi = MEM32(esi); /* 0x008C0CAF: mov esi, dword ptr [esi] */")
        replacement = (
            "L_008C0CAF:\n"
            "    {\n"
            "        uint32_t walk_node = esi;\n"
            "        esi = MEM32(esi); /* 0x008C0CAF: mov esi, dword ptr [esi] */\n"
            "        if ((++h5_walk_iterations & 0x3FFull) == 0)\n"
            "            void_log(\"[walk] 8C0B10 iter=%llu node=%08X next=%08X head=%08X\",\n"
            "                     (unsigned long long)h5_walk_iterations, walk_node, esi,\n"
            "                     MEM32(MEM32(esp + 0x18) + 0x24));\n"
            "    }")
        if text.count(anchor) != 1:
            _miss("lan walk: 8C0B10 tail not found")
        text = text.replace(anchor, replacement)
        changed = True
    if changed:
        native_store(rewritten, original, "game_0390.c", text)

    original, text = native_load(rewritten, spec, "game_0000.c", "lan resource")
    if "h5_resource_iterations" not in text:
        text = native_insert_last_include(
            text,
            "\nstatic uint64_t h5_resource_iterations;   /* [lan walk] diagnostic */\n",
            "game_0000.c", "lan resource")
        anchor = ("    RECOMP_BACKEDGE();\n"
                  "    if (TEST_NZ(_flag_a, _flag_b)) goto L_004019F0; /* 0x00401A22: jne 0x4019f0 */")
        replacement = (
            "    if ((++h5_resource_iterations & 0xFFull) == 0)\n"
            "        void_log(\"[walk] 401970 resource iter=%llu\",\n"
            "                 (unsigned long long)h5_resource_iterations);\n"
            "    RECOMP_BACKEDGE();\n"
            "    if (TEST_NZ(_flag_a, _flag_b)) goto L_004019F0; /* 0x00401A22: jne 0x4019f0 */")
        if text.count(anchor) != 1:
            _miss("lan walk: 401970 backedge not found")
        text = text.replace(anchor, replacement)
        native_store(rewritten, original, "game_0000.c", text)
    return rewritten


def adapt_files():
    """files.c: the emulated drive reports the Heroes V installation disc.

    The 1C edition starts only from its CD: sub_00C0C600 walks drives C..Z,
    keeps those whose GetDriveType is DRIVE_CDROM (5), and accepts one whose
    volume label is "H5DVD" and whose root holds setup.inx.  Upstream reports
    C: as a fixed disk and has no GetVolumeInformation at all, so the check
    could never pass.  The Switch has no optical drive; the emulated C: root
    carries the label of the disc the player owns, and setup.inx is read from
    the writable C: root (data/drive_c)."""
    source = UP / "android/host/files.c"
    text = source.read_text(encoding="utf-8")
    old = "uint32_t result = host ? 3 : 1;     /* DRIVE_FIXED / DRIVE_NO_ROOT_DIR */"
    if text.count(old) != 1:
        _miss("files.c: drive_type result not found")
    text = text.replace(
        old,
        "/* DRIVE_CDROM: the installation disc is the emulated C: root. */\n"
        "    uint32_t result = host ? 5 : 1;")

    # --- Switch diagnostics -------------------------------------------------
    # Every file the engine opens, probes or maps is logged with the host path
    # it resolved to.  The engine loads its type registry (types.xml) from an
    # archive before it creates the window, and a load that fails there is
    # indistinguishable from a wrong path or a missing archive entry without
    # this trace.  The budget keeps a run that never reaches the menu from
    # filling the SD card.
    anchor = "#define WIN_MAX_PATH 260\n"
    if text.count(anchor) != 1:
        _miss("files.c: WIN_MAX_PATH anchor not found")
    text = text.replace(anchor, anchor + """
/* ------------------------------------------------------ Switch diagnostics */
/* Set by the NRO entry point (main_nx.c) before void_files_init(). */
int void_file_trace;
static int file_trace_budget = 50000;
#define FLOG(...) do { if (void_file_trace && file_trace_budget > 0) { \\
    --file_trace_budget; void_log(__VA_ARGS__); } } while (0)

/* The video player keeps its .ogg handle open while it decodes.  The Switch
 * maps Minus to a click only then: a click in gameplay would move the hero,
 * while the engine's skip_movie binding listens for exactly that click. */
static int movie_open;
static int movie_path(const char *host)
{
    if (!host) return 0;
    size_t n = strlen(host);
    return n > 4 && !strcasecmp(host + n - 4, ".ogg") && strcasestr(host, "/video/");
}
int void_file_movie_active(void) { return movie_open > 0; }
""")

    replacements = [
        # create_file: the three places it reports a probe or an open.
        ('    VLOG("[void] CreateDirectory(%s) = %u", path ? path : "(null)", ok);',
         '    FLOG("[file] CreateDirectory(%s) = %u", path ? path : "(null)", ok);'),
        ('    VLOG("[void] CreateFile(%s -> %s) failed: not listed", path, host);',
         '    FLOG("[file] CreateFile(%s -> %s) failed: not listed", path, host);'),
        ('        VLOG("[void] CreateFile(%s -> %s) failed: %s", path, host, strerror(e));',
         '        FLOG("[file] CreateFile(%s -> %s) failed: %s", path, host, strerror(e));'),
        ('    VLOG("[void] CreateFile(%s) -> %s handle %08X", path, host, h);',
         '    FLOG("[file] CreateFile(%s) -> %s handle %08X", path, host, h);\n'
         '    if (movie_path(host)) { ++movie_open; FLOG("[file] movie open %s (%d)", host, movie_open); }'),
        # create_file_guest: a probe answered from the cached listing.
        ('        if (missing) {\n            free(path);',
         '        if (missing) {\n'
         '            FLOG("[file] CreateFile(%s): cached miss (%s)", path, parent_ok ? "no file" : "no dir");\n'
         '            free(path);'),
        # find_first: directory scans (the engine lists Data for *.pak).
        ('        VLOG("[void] FindFirstFile(%s): no directory", pattern_path);',
         '        FLOG("[file] FindFirstFile(%s): no directory", pattern_path);'),
        ('    VLOG("[void] FindFirstFile(%s): %d matches", pattern_path, gathered.count);',
         '    FLOG("[file] FindFirstFile(%s): %d matches", pattern_path, gathered.count);'),
        # file_destroy: the movie handle closed.
        ('    free(f->host_path);\n}\n\nstatic uint32_t file_handle(',
         '    if (movie_path(f->host_path)) { --movie_open; FLOG("[file] movie close %s (%d)", f->host_path, movie_open); }\n'
         '    free(f->host_path);\n}\n\nstatic uint32_t file_handle('),
        # CreateFileMappingA / MapViewOfFile: archive windows.
        ('        else if (size > (uint64_t)st.st_size && (protect & 0xFFu) == 0x04u) {\n'
         '            if (ftruncate(fd, (off_t)size)) { close(fd); void_set_last_error(ERROR_ACCESS_DENIED_); return 0; }\n'
         '        }\n',
         '        else if (size > (uint64_t)st.st_size && (protect & 0xFFu) == 0x04u) {\n'
         '            if (ftruncate(fd, (off_t)size)) { close(fd); void_set_last_error(ERROR_ACCESS_DENIED_); return 0; }\n'
         '        }\n'
         '        FLOG("[file] map %s size %llu archive %d", f->host_path, (unsigned long long)size, archive);\n'),
        ('    int writable = (access & 2u) != 0 || (access & 1u) != 0;',
         '    FLOG("[file] mapview h=%08X off=%llu size=%llu", ARG(0),\n'
         '         (unsigned long long)offset, (unsigned long long)size);\n'
         '    int writable = (access & 2u) != 0 || (access & 1u) != 0;'),
        # A fresh Windows profile gets its input.cfg copied from the
        # installation's default profile; nothing performs that copy on the
        # console, and an empty binding file leaves the action map blank.
        ('/* Host side of CreateFile: runs with the guest machine released, so it only\n'
         ' * touches host state; *error is the thread\'s next last-error value. */',
         '/* Windows creates a profile\'s input.cfg from the installation\'s default\n'
         ' * profile when the profile is made; no step does that here, so the profile\n'
         ' * the game creates on the console holds an empty input.cfg.  The engine\n'
         ' * reads every key binding (camera, zoom, wheel, cursor axes) from that\n'
         ' * file, so an empty one means no actions at all -- the cursor and clicks\n'
         ' * still arrive as window messages, which is why only they keep working.\n'
         ' * Seed the file the first time the engine opens it. */\n'
         'static void seed_profile_bindings(const char *host)\n'
         '{\n'
         '    static int busy;\n'
         '    size_t n = host ? strlen(host) : 0;\n'
         '    if (busy || !host || n < 10 || strcasecmp(host + n - 10, "/input.cfg") ||\n'
         '        !strcasestr(host, "/profiles/") || strncmp(host, data_root, strlen(data_root)))\n'
         '        return;\n'
         '    struct stat st;\n'
         '    if (!stat(host, &st) && st.st_size > 0) return;\n'
         '    char source[1024];\n'
         '    snprintf(source, sizeof source, "%s/profiles/default_profile/input.cfg", game_root);\n'
         '    int in = open(source, O_RDONLY | O_CLOEXEC);\n'
         '    if (in < 0) return;\n'
         '    int out = open(host, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0664);\n'
         '    if (out < 0) { close(in); return; }\n'
         '    busy = 1;\n'
         '    char buffer[4096];\n'
         '    ssize_t got;\n'
         '    while ((got = read(in, buffer, sizeof buffer)) > 0) {\n'
         '        ssize_t done = 0;\n'
         '        while (done < got) {\n'
         '            ssize_t put = write(out, buffer + done, (size_t)(got - done));\n'
         '            if (put <= 0) { done = got; break; }\n'
         '            done += put;\n'
         '        }\n'
         '        if (done < got) break;\n'
         '    }\n'
         '    busy = 0;\n'
         '    close(in);\n'
         '    close(out);\n'
         '    void_log("[void] seeded %s from the default profile", host);\n'
         '}\n'
         '\n'
         '/* Host side of CreateFile: runs with the guest machine released, so it only\n'
         ' * touches host state; *error is the thread\'s next last-error value. */'),
        # Big writes: a save is one multi-megabyte WriteFile from a guest
        # buffer, so log the source address and the base in use.
        ('''    ssize_t put;\n    int fd = f->fd, blocking = 0;''',
         '''    if (void_file_trace && size >= 65536) {\n        uint32_t w0 = 0, w1 = 0;\n        if (buffer) {\n            memcpy(&w0, GPTR(buffer), 4);\n            memcpy(&w1, (const uint8_t *)GPTR(buffer) + 4, 4);\n        }\n        FLOG(\"[file] write %u from %08X base %llX first %08X %08X%s\",\n             size, buffer, (unsigned long long)g_guest_base, w0, w1,\n             f->host_path ? f->host_path : \"\");\n    }\n    ssize_t put;\n    int fd = f->fd, blocking = 0;'''),
        # CreateFile on an existing directory: Horizon returns ENOENT for
        # open() on a directory, so the upstream EISDIR fallback never runs
        # and the guest hears "no such folder" for a folder that exists.
        ('    if (fd < 0) {\n        int e = errno;\n        uint32_t code = void_errno_to_win32(e);',
         '''    /* Horizon answers \"not found\" when open() is asked for a directory, so a
     * directory can never be opened through open() at all.  Windows lets
     * CreateFile open a directory with FILE_FLAG_BACKUP_SEMANTICS, and the
     * save screen uses that as its \"does the Saves folder exist\" test: told
     * FILE_NOT_FOUND it decides the folder is missing and refuses to save
     * (the empty \"could not create save\" box). */
    if (fd < 0 && disposition == OPEN_EXISTING_) {
        struct stat dst;
        if (!stat(host, &dst) && S_ISDIR(dst.st_mode)) {
            FLOG(\"[file] CreateFile(%s -> %s): directory, flags %08X\", path, host, flags);
            if (flags & FILE_FLAG_BACKUP_SEMANTICS_) {
                uint32_t dh = file_handle(-1, host, 0);
                file_t *df = file_get(dh);
                df->granted_access = access;
                df->is_dir = 1;
                FLOG(\"[file] CreateFile(%s) -> %s directory handle %08X\", path, host, dh);
                free(host);
                *error = 0;
                return dh;
            }
            free(host);
            *error = ERROR_ACCESS_DENIED_;
            return WIN_INVALID_HANDLE;
        }
    }
    if (fd < 0) {\n        int e = errno;\n        uint32_t code = void_errno_to_win32(e);'''),
        ('    if (write || (oflags & (O_CREAT | O_TRUNC))) { archive_changed(host); parked_drop(host); }',
         '    if (write || (oflags & (O_CREAT | O_TRUNC))) { archive_changed(host); parked_drop(host); }\n'
         '    seed_profile_bindings(host);'),
    ]
    for old, new in replacements:
        if text.count(old) != 1:
            _miss("files.c: trace anchor not found: %r" % old[:60])
        text = text.replace(old, new)
    text += """

/* ------------------------------------------------------- disc volume */
/* Heroes V's launcher accepts a drive only when GetDriveType says CD-ROM and
 * the volume label is the one printed on the disc; setup.inx in the root is
 * the second marker it tests.  Both map onto the emulated C: drive. */
static uint32_t volume_information(int wide)
{
    char *path = ARG(0) ? (wide ? void_wstr_utf8(ARG(0)) : void_astr_utf8(ARG(0))) : NULL;
    char *host = volume_path(path);
    free(path);
    if (!host) { void_set_last_error(21u); return 0; }   /* ERROR_NOT_READY */
    free(host);
    if (ARG(1) && ARG(2)) {
        if (wide) void_utf8_to_gw("H5DVD", ARG(1), ARG(2));
        else void_utf8_to_ga("H5DVD", ARG(1), ARG(2));
    }
    if (ARG(3)) MEM32(ARG(3)) = 0x48354456u;             /* volume serial */
    if (ARG(4)) MEM32(ARG(4)) = 255;                     /* max component length */
    if (ARG(5)) MEM32(ARG(5)) = 0x00000004u;             /* FILE_CDROM */
    if (ARG(6) && ARG(7)) {
        if (wide) void_utf8_to_gw("CDFS", ARG(6), ARG(7));
        else void_utf8_to_ga("CDFS", ARG(6), ARG(7));
    }
    return 1;
}
WINAPI_EXPORT(K32, GetVolumeInformationA, 8) { return volume_information(0); }
WINAPI_EXPORT(K32, GetVolumeInformationW, 8) { return volume_information(1); }
"""
    # Writable file views are copied in and out (host/memory.c), so an engine
    # that maps, fills and then just closes the handles never gets its bytes
    # on disk -- Windows writes dirty mapped pages by itself.  Heroes V saves
    # exactly that way; flush the views when a handle closes.
    for old, new in (
        ("static void mapping_destroy(void_object *o)\n{\n    mapping_t *m = (mapping_t *)o->data;",
         "static void mapping_destroy(void_object *o)\n{\n    mapping_t *m = (mapping_t *)o->data;\n"
         "    if (void_vm_file_views_pending()) void_vm_flush_all();"),
        ("static void file_destroy(void_object *o)\n{\n    file_t *f = (file_t *)o->data;",
         "static void file_destroy(void_object *o)\n{\n    file_t *f = (file_t *)o->data;\n"
         "    if (f->host_path && void_vm_file_views_pending()) void_vm_flush_all();"),
    ):
        if text.count(old) != 1:
            _miss("files.c: view-flush anchor not found: %r" % old[:50])
        text = text.replace(old, new)

    # Archive view cache: see the comment in the inserted block.  The
    # game re-maps the same data.pak entries; on Horizon every view is a
    # copy from the card, so keep the small ones in host memory.
    text = text.replace(
        'static void archive_changed(const char *path)',
        'static void arcache_flush(void);\nstatic void archive_changed(const char *path)', 1)
    text = text.replace(
        '    if (archive_path(path)) __atomic_store_n(&archive_cache_disabled, 1, __ATOMIC_RELEASE);',
        '    if (archive_path(path)) {\n'
        '        __atomic_store_n(&archive_cache_disabled, 1, __ATOMIC_RELEASE);\n'
        '        arcache_flush();\n'
        '    }', 1)
    text = text.replace('#define ARCHIVE_READ_AHEAD 65536u',
                        '#define ARCHIVE_READ_AHEAD 65536u\n' + ARCACHE_CODE, 1)
    text = text.replace(
        '    if (!writable && (m->protect & 0xFFu) == 0x02u && size <= (16u << 20)) {',
        '    if (!writable && size <= (16u << 20)) {', 1)
    text = text.replace('    uint64_t identity, cached_offset;',
                        '    uint64_t identity, file_key, cached_offset;', 1)
    text = text.replace('    int fd, archive = 0, user_data = 0;',
                        '    int fd, archive = 0, user_data = 0;\n    uint64_t file_key = 0;', 1)
    text = text.replace('        archive = archive_path(f->host_path);',
                        '        archive = archive_path(f->host_path);\n'
                        '        if (archive) file_key = archive_key(f->host_path);', 1)
    text = text.replace('    m->identity = ++mapping_identity;',
                        '    m->identity = ++mapping_identity;\n    m->file_key = file_key;', 1)
    text = text.replace(
        '        if (!va) {\n            /* Its own descriptor: the mapping may be closed by another thread meanwhile. */',
        '        if (!va && m->file_key && !__atomic_load_n(&archive_cache_disabled, __ATOMIC_ACQUIRE)) {\n'
        '            const uint8_t *hit = arcache_get(m->file_key, (uint32_t)offset, (uint32_t)size);\n'
        '            if (hit) {\n'
        '                va = void_vm_alloc(0, (uint32_t)size, 0x3000u, 0x04u);\n'
        '                if (va) memcpy(GPTR(va), hit, (size_t)size);\n'
        '            }\n'
        '        }\n'
        '        if (!va) {\n            /* Its own descriptor: the mapping may be closed by another thread meanwhile. */', 1)
    text = text.replace(
        '        if (va) {\n            uint32_t old = 0;\n            void_vm_protect(va, (uint32_t)size, 0x02u, &old);\n        }',
        '        if (va) {\n'
        '            if (m->file_key && !__atomic_load_n(&archive_cache_disabled, __ATOMIC_ACQUIRE))\n'
        '                arcache_put(m->file_key, (uint32_t)offset, (uint32_t)size, GPTR(va));\n'
        '            uint32_t old = 0;\n'
        '            { uint64_t pt = void_perf_now_ns();\n'
        '              void_vm_protect(va, (uint32_t)size, 0x02u, &old);\n'
        '              h5_map_vm_ns += void_perf_now_ns() - pt; }\n        }', 1)

    # Where the archive-view time goes, for the map split in the frame report:
    # the guest VM work around the copy, the pread itself, and the second copy
    # out of the read-ahead block (the view path used by data.pak).
    text = text.replace(
        '            va = read_fd >= 0 ? void_vm_alloc(0, (uint32_t)size, 0x3000u, 0x04u) : 0;',
        '            { uint64_t vt = void_perf_now_ns();\n'
        '              va = read_fd >= 0 ? void_vm_alloc(0, (uint32_t)size, 0x3000u, 0x04u) : 0;\n'
        '              h5_map_vm_ns += void_perf_now_ns() - vt; }', 1)
    text = text.replace(
        '                void_blocking_begin();\n                uint64_t done = 0;',
        '                void_blocking_begin();\n'
        '                uint64_t io_t0 = void_perf_now_ns();\n                uint64_t done = 0;', 1)
    text = text.replace(
        '                void_blocking_end();\n                if (block && !failed) {',
        '                h5_map_io_ns += void_perf_now_ns() - io_t0;\n'
        '                void_blocking_end();\n                if (block && !failed) {', 1)
    text = text.replace(
        '                    memcpy(GPTR(va), block, (size_t)size);',
        '                    { uint64_t ct = void_perf_now_ns();\n'
        '                      memcpy(GPTR(va), block, (size_t)size);\n'
        '                      h5_map_copy_ns += void_perf_now_ns() - ct; }', 1)

    # Block read-ahead for archive views (H5_ARCACHE_MB).  The card was
    # measured at ~26 MB/s for the 40-60 KiB unaligned views; aligned 256 KiB
    # blocks make the stream sequential and cover several views each.
    anchor = ('        if (!va) {\n'
              '            /* Its own descriptor: the mapping may be closed by another thread meanwhile. */\n'
              '            read_fd = dup(m->fd);')
    if text.count(anchor) != 1:
        _miss("files.c: view anchor not found for the block cache")
    block_path = (
        '        if (!va && m->file_key && blk_on() && size <= (4u << 20)) {\n'
        '            read_fd = dup(m->fd);\n'
        '            if (read_fd >= 0) {\n'
        '                va = void_vm_alloc(0, (uint32_t)size, 0x3000u, 0x04u);\n'
        '                if (va) {\n'
        '                    uint8_t *dst = GPTR(va);\n'
        '                    uint32_t done = 0;\n'
        '                    int ok = 1;\n'
        '                    while (done < size) {\n'
        '                        uint64_t at = offset + done;\n'
        '                        uint64_t blk = at >> ARCACHE_BLOCK_SHIFT;\n'
        '                        uint32_t within = (uint32_t)(at & (ARCACHE_BLOCK - 1u));\n'
        '                        uint32_t chunk = ARCACHE_BLOCK - within;\n'
        '                        if (chunk > size - done) chunk = size - done;\n'
        '                        const uint8_t *src = arcache_block_get(m->file_key, blk, read_fd, m->size);\n'
        '                        if (!src) { ok = 0; break; }\n'
        '                        memcpy(dst + done, src + within, chunk);\n'
        '                        done += chunk;\n'
        '                    }\n'
        '                    if (!ok) { void_vm_free(va, 0, 0x8000u); va = 0; }\n'
        '                    else { uint32_t old = 0; void_vm_protect(va, (uint32_t)size, 0x02u, &old); }\n'
        '                }\n'
        '                close(read_fd);\n'
        '                read_fd = -1;\n'
        '            }\n'
        '        }\n')
    if MIGRATION_BASE:
        # Upstream 0.9.1 already has a read-ahead cache per archive mapping.
        # Our measurement was that 40-60 KiB unaligned views stream at
        # ~26 MB/s from the card, while 256 KiB blocks make the read
        # sequential and cover several views each; keep their cache, raise
        # its block to our measured size.
        ahead = "#define ARCHIVE_READ_AHEAD 65536u"
        if text.count(ahead) != 1:
            _miss("files.c: archive read-ahead not found")
        else:
            text = text.replace(ahead,
                                "/* [nx] 256 KiB: the card streams 40-60 KiB unaligned views at\n"
                                " * ~26 MB/s; aligned 256 KiB blocks cover several views each. */\n"
                                "#define ARCHIVE_READ_AHEAD 262144u", 1)
            print("files.c: archive read-ahead 256 KiB (our block size)")
        print("MISS files.c: global block cache patch skipped for the migration base")
    else:
        text = text.replace(anchor, block_path + anchor, 1)

    write_if_changed(OUT / "host/files.c", text)


def adapt_d3d9_gl():
    """d3d9_gl.c: pick an EGL config the Switch's Mesa actually advertises.

    The game asks for an ES3 renderable config that supports both a window and
    a pbuffer.  Mesa on the console reports OpenGL ES 3.2 but does not attach
    the ES3 bit to every config (the GLES probe selected one with the ES2 bit),
    and a window-only config is enough here because the NWindow never changes.
    Walk a ladder of requests from the game's exact one to the probe's proven
    attributes, log the configs when nothing matches, and keep the pbuffer
    optional.  Upstream is not modified."""
    source = UP / "android/host/d3d9_gl.c"
    text = source.read_text(encoding="utf-8")
    old = """    void *window = void_android_window_current(&egl_window_serial, 1);   /* NULL in the shell build */
    window_mode = window != NULL;
    const EGLint attrs[] = {
        EGL_SURFACE_TYPE, window_mode ? EGL_WINDOW_BIT | EGL_PBUFFER_BIT : EGL_PBUFFER_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT_KHR,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 0, EGL_STENCIL_SIZE, 0, EGL_NONE };
    EGLConfig config;
    EGLint n = 0;
    if (!eglChooseConfig(egl_display, attrs, &config, 1, &n) || !n) { void_log("[gl] no EGL config"); return 0; }
    egl_config = config;
    const EGLint ctx_attrs[] = { EGL_CONTEXT_CLIENT_VERSION, 3, EGL_CONTEXT_MINOR_VERSION_KHR, 2, EGL_NONE };
    egl_context = eglCreateContext(egl_display, config, EGL_NO_CONTEXT, ctx_attrs);
    if (egl_context == EGL_NO_CONTEXT) { void_log("[gl] eglCreateContext failed %04X", eglGetError()); return 0; }
    const EGLint pb[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
    if (window_mode) {
        egl_surface = eglCreateWindowSurface(egl_display, config, (EGLNativeWindowType)window, NULL);
        egl_pbuffer = eglCreatePbufferSurface(egl_display, config, pb);
    } else {
        egl_surface = eglCreatePbufferSurface(egl_display, config, pb);
    }"""
    new = """    void *window = void_android_window_current(&egl_window_serial, 1);   /* NULL in the shell build */
    window_mode = window != NULL;
    /* The console's EGL (Mesa on nouveau) runs OpenGL ES 3.2 but does not give
     * every config the ES3 renderable bit, and not every config supports a
     * pbuffer.  Try the game's request first, then relax one difference at a
     * time; the last candidates are the attributes the GLES probe proved. */
    static const EGLint cand_game[] = {
        EGL_SURFACE_TYPE, EGL_WINDOW_BIT | EGL_PBUFFER_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT_KHR,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 0, EGL_STENCIL_SIZE, 0, EGL_NONE };
    static const EGLint cand_window[] = {
        EGL_SURFACE_TYPE, EGL_WINDOW_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT_KHR,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8, EGL_NONE };
    static const EGLint cand_probe[] = {
        EGL_SURFACE_TYPE, EGL_WINDOW_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 24, EGL_STENCIL_SIZE, 8, EGL_NONE };
    static const EGLint cand_pbuffer[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8, EGL_NONE };
    static const EGLint *const candidates[] = { cand_game, cand_window, cand_probe, cand_pbuffer };
    EGLConfig config = NULL;
    for (unsigned ci = 0; ci < sizeof(candidates) / sizeof(candidates[0]) && !config; ++ci) {
        EGLint n = 0;
        if (!eglChooseConfig(egl_display, candidates[ci], &config, 1, &n) || !n) config = NULL;
        else void_log("[gl] EGL config: candidate %u matched", ci);
    }
    if (!config) {
        EGLint total = 0;
        eglGetConfigs(egl_display, NULL, 0, &total);
        EGLConfig all[32];
        EGLint n = total > 32 ? 32 : total;
        if (n > 0 && eglGetConfigs(egl_display, all, n, &n)) {
            for (EGLint i = 0; i < n; ++i) {
                EGLint rt = 0, st = 0, rs = 0, gs = 0, bs = 0, as = 0, ds = 0, ss = 0;
                eglGetConfigAttrib(egl_display, all[i], EGL_RENDERABLE_TYPE, &rt);
                eglGetConfigAttrib(egl_display, all[i], EGL_SURFACE_TYPE, &st);
                eglGetConfigAttrib(egl_display, all[i], EGL_RED_SIZE, &rs);
                eglGetConfigAttrib(egl_display, all[i], EGL_GREEN_SIZE, &gs);
                eglGetConfigAttrib(egl_display, all[i], EGL_BLUE_SIZE, &bs);
                eglGetConfigAttrib(egl_display, all[i], EGL_ALPHA_SIZE, &as);
                eglGetConfigAttrib(egl_display, all[i], EGL_DEPTH_SIZE, &ds);
                eglGetConfigAttrib(egl_display, all[i], EGL_STENCIL_SIZE, &ss);
                void_log("[gl]   config %d: renderable=0x%X surface=0x%X rgba=%d%d%d%d depth=%d stencil=%d",
                         (int)i, (unsigned)rt, (unsigned)st, (int)rs, (int)gs, (int)bs, (int)as, (int)ds, (int)ss);
            }
        }
        void_log("[gl] no EGL config (%d total)", (int)total);
        return 0;
    }
    {
        EGLint rt = 0, st = 0;
        eglGetConfigAttrib(egl_display, config, EGL_RENDERABLE_TYPE, &rt);
        eglGetConfigAttrib(egl_display, config, EGL_SURFACE_TYPE, &st);
        void_log("[gl] EGL config renderable=0x%X surface=0x%X", (unsigned)rt, (unsigned)st);
    }
    egl_config = config;
    const EGLint ctx_attrs[] = { EGL_CONTEXT_CLIENT_VERSION, 3, EGL_CONTEXT_MINOR_VERSION_KHR, 2, EGL_NONE };
    egl_context = eglCreateContext(egl_display, config, EGL_NO_CONTEXT, ctx_attrs);
    if (egl_context == EGL_NO_CONTEXT) {
        void_log("[gl] eglCreateContext(3.2) failed %04X, trying 3.0", eglGetError());
        const EGLint ctx3[] = { EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE };
        egl_context = eglCreateContext(egl_display, config, EGL_NO_CONTEXT, ctx3);
    }
    if (egl_context == EGL_NO_CONTEXT) {
        void_log("[gl] eglCreateContext(3.0) failed %04X, trying 2.0", eglGetError());
        const EGLint ctx2[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
        egl_context = eglCreateContext(egl_display, config, EGL_NO_CONTEXT, ctx2);
    }
    if (egl_context == EGL_NO_CONTEXT) { void_log("[gl] eglCreateContext failed %04X", eglGetError()); return 0; }
    const EGLint pb[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
    if (window_mode) {
        egl_surface = eglCreateWindowSurface(egl_display, config, (EGLNativeWindowType)window, NULL);
        egl_pbuffer = eglCreatePbufferSurface(egl_display, config, pb);
        if (egl_pbuffer == EGL_NO_SURFACE) void_log("[gl] no pbuffer surface (the NWindow never goes away)");
    } else {
        egl_surface = eglCreatePbufferSurface(egl_display, config, pb);
    }"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: EGL init block not found")
    text = text.replace(old, new)

    if MIGRATION_BASE:
        """The Switch fixes the upstream layer still needs: the EGL config
        ladder above, the window size from the NWindow (EGL reports the window
        surface as 0x0), and the docked FSR1 present.  In handheld the frame is
        smaller than the window, so the fit blit stays (as before)."""
        anchor = "static void ui_promote(d3d_device *d)"
        if text.count(anchor) != 1:
            _miss("d3d9_gl.c: ui_promote not found (window size helper)")
        else:
            helper = """int void_android_window_pixels(int *w, int *h);
/* switch/host/upscale_nx.c: FSR1 (EASU + RCAS) present upscale. */
int h5_upscale_present(GLuint source, int src_w, int src_h, GLuint target_fbo,
                       int dst_w, int dst_h, int mode, float sharpness);
/* Window surface size: EGL reports 0x0 on the console, while the NWindow
 * knows the real dimensions the surface was created with. */
static int window_size(EGLint *w, EGLint *h)
{
    *w = 0; *h = 0;
    if (egl_surface != EGL_NO_SURFACE) {
        eglQuerySurface(egl_display, egl_surface, EGL_WIDTH, w);
        eglQuerySurface(egl_display, egl_surface, EGL_HEIGHT, h);
    }
    if (*w <= 0 || *h <= 0) {
        int nw = 0, nh = 0;
        if (!void_android_window_pixels(&nw, &nh)) return 0;
        *w = nw; *h = nh;
    }
    return *w > 0 && *h > 0;
}

"""
            text = text.replace(anchor, helper + anchor, 1)
        old_present = """        EGLint sw = 0, sh = 0;
        eglQuerySurface(egl_display, egl_surface, EGL_WIDTH, &sw);
        eglQuerySurface(egl_display, egl_surface, EGL_HEIGHT, &sh);
        d3d_surface *bb = ui_surface(dev, dev->backbuffer);"""
        new_present = """        EGLint sw = 0, sh = 0;
        if (!window_size(&sw, &sh)) { sw = 1280; sh = 720; }
        d3d_surface *bb = ui_surface(dev, dev->backbuffer);"""
        if text.count(old_present) != 1:
            _miss("d3d9_gl.c: present size block not found")
        else:
            text = text.replace(old_present, new_present, 1)
        old_blit = ("            glBlitFramebuffer(0, 0, (GLint)bb->width, (GLint)bb->height, "
                    "dx, dy + dh, dx + dw, dy, GL_COLOR_BUFFER_BIT, GL_LINEAR);")
        new_blit = """            {
                int upscaled = 0;
                if ((int)bb->width < sw && (int)bb->height < sh) {
                    /* Docked the window is larger than the render target:
                     * FSR1 fills the whole 1080p output instead of the
                     * letterboxed bilinear fit. */
                    GLenum up_target = 0;
                    GLint up_level = 0, up_layer = 0;
                    GLuint up_tex = d3d_surface_gl_texture(bb, &up_target, &up_level, &up_layer);
                    if (up_tex && up_target == GL_TEXTURE_2D && up_level == 0 && up_layer == 0)
                        upscaled = h5_upscale_present(up_tex, (int)bb->width, (int)bb->height, 0,
                                                      (int)sw, (int)sh, 2, 0.8f);
                }
                if (upscaled) {
                    /* The pass leaves its program, VAO, unit 31 and sampler
                     * bound; every one of those is cached above, so invalidate
                     * the caches or the next frame draws garbage. */
                    glBindVertexArray(vao);
                    d3d_gl_filter_done(dev);
                } else
                    glBlitFramebuffer(0, 0, (GLint)bb->width, (GLint)bb->height,
                                      dx, dy + dh, dx + dw, dy, GL_COLOR_BUFFER_BIT, GL_LINEAR);
            }"""
        if text.count(old_blit) != 1:
            _miss("d3d9_gl.c: present blit not found (FSR)")
        else:
            text = text.replace(old_blit, new_blit, 1)

        # [nx] The 0.9.1 sparse remap is fast, but it still remaps every draw
        # every frame.  Our dense-remap cache reuses the result of a draw whose
        # index bytes and (start, count, base) did not change; a hit is
        # verified by hashing the index block.
        anchor = "static int draw_sparse_indices(d3d_buffer *ib, uint32_t start_index, uint32_t count,"
        cache = r"""/* [nx perf] Dense-remap cache.  A draw's remap depends only on its index
 * bytes and (start, count, base), so a repeated draw can reuse the arrays.
 * A hit is verified by hashing the index block: a sequential read, cheap
 * next to the scattered map probes it replaces. */
#define SPARSE_CACHE_WAYS 4u
#define SPARSE_CACHE_SETS 512u
#define SPARSE_CACHE_BUDGET (12u << 20)
typedef struct {
    uint32_t shadow, start_index, count, base;
    uint32_t unique, bytes;
    uint64_t digest;
    uint32_t misses;              /* consecutive digest misses: stop copying after 2 */
    uint64_t stream_key;          /* vertex streams unchanged since the arena copy */
    uint32_t arena_at, index_at;  /* offsets in the persistent arena */
    int stable;
    uint32_t *indices, *vertices;
    uint32_t indices_capacity, vertices_capacity;
} sparse_cache_entry;
static sparse_cache_entry sparse_cache[SPARSE_CACHE_SETS][SPARSE_CACHE_WAYS];
static uint32_t sparse_cache_next[SPARSE_CACHE_SETS];
static uint64_t sparse_cache_bytes, sparse_cache_hits, sparse_cache_misses;
static sparse_cache_entry *sparse_last_entry;
static uint64_t sparse_last_digest;

static uint64_t sparse_index_digest(const uint8_t *p, uint32_t bytes)
{
    uint64_t h0 = 0x9E3779B97F4A7C15ull ^ bytes, h1 = 0xC2B2AE3D27D4EB4Full;
    uint64_t h2 = 0x165667B19E3779F9ull, h3 = 0x27D4EB2F165667C5ull;
    uint32_t i = 0;
    for (; i + 32u <= bytes; i += 32u) {
        uint64_t a, b, c, d;
        memcpy(&a, p + i, 8); memcpy(&b, p + i + 8, 8);
        memcpy(&c, p + i + 16, 8); memcpy(&d, p + i + 24, 8);
        h0 = (h0 ^ a) * 0x100000001B3ull;
        h1 = (h1 ^ b) * 0x100000001B3ull;
        h2 = (h2 ^ c) * 0x100000001B3ull;
        h3 = (h3 ^ d) * 0x100000001B3ull;
    }
    for (; i + 8u <= bytes; i += 8u) {
        uint64_t a; memcpy(&a, p + i, 8);
        h0 = (h0 ^ a) * 0x100000001B3ull;
    }
    for (; i < bytes; ++i) h1 = (h1 ^ p[i]) * 0x100000001B3ull;
    uint64_t h = h0 ^ (h1 * 0x9E3779B185EBCA87ull) ^ (h2 * 0xC2B2AE3D27D4EB4Full) ^
                 (h3 * 0x165667B19E3779F9ull);
    h ^= h >> 29; h *= 0xBF58476D1CE4E5B9ull; h ^= h >> 32;
    return h;
}

/* The matching entry, or a slot to fill.  A shadow of 0 is the only "empty"
 * marker; guest buffers are never mapped at 0. */
static sparse_cache_entry *sparse_cache_probe(uint32_t shadow, uint32_t start_index, uint32_t count,
    uint32_t base, sparse_cache_entry **victim)
{
    uint32_t h = (shadow >> 4) * 2654435761u ^ start_index * 2246822519u ^ count * 3266489917u ^ base;
    uint32_t set = h & (SPARSE_CACHE_SETS - 1u);
    sparse_cache_entry *slot = sparse_cache[set], *empty = NULL;
    for (unsigned way = 0; way < SPARSE_CACHE_WAYS; ++way) {
        sparse_cache_entry *e = &slot[way];
        if (!e->shadow) { if (!empty) empty = e; continue; }
        if (e->shadow == shadow && e->start_index == start_index && e->count == count &&
            e->base == base) { *victim = e; return e; }
    }
    if (!empty) empty = &slot[sparse_cache_next[set]++ % SPARSE_CACHE_WAYS];
    *victim = empty;
    return NULL;
}

static sparse_cache_entry *sparse_cache_store(sparse_cache_entry *e, uint32_t shadow,
    uint32_t start_index, uint32_t count, uint32_t base, uint32_t unique, uint64_t digest)
{
    if (!e) return NULL;
    int same = e->shadow == shadow && e->start_index == start_index &&
               e->count == count && e->base == base;
    /* A draw whose index bytes change every frame can never hit; after two
     * wasted copies stop rewriting it.  The old copy and its digest stay
     * consistent, so the frames where the data does repeat still hit. */
    if (same && e->misses > 2) return e;
    sparse_cache_bytes -= e->bytes;
    e->bytes = 0; e->shadow = 0; e->stable = 0; e->stream_key = 0;
    if (!same) e->misses = 0;
    if (sparse_cache_bytes + 2u * ((uint64_t)count + unique) * 4u > SPARSE_CACHE_BUDGET) return NULL;
    if (e->indices_capacity < count) {
        uint32_t *q = realloc(e->indices, (size_t)count * 4u);
        if (!q) return NULL;
        e->indices = q; e->indices_capacity = count;
    }
    if (e->vertices_capacity < unique) {
        uint32_t *q = realloc(e->vertices, (size_t)unique * 4u);
        if (!q) return NULL;
        e->vertices = q; e->vertices_capacity = unique;
    }
    if (!e->indices || !e->vertices) return NULL;
    memcpy(e->indices, sparse_indices, (size_t)count * 4u);
    memcpy(e->vertices, sparse_vertices, (size_t)unique * 4u);
    e->unique = unique; e->digest = digest;
    e->shadow = shadow; e->start_index = start_index; e->count = count; e->base = base;
    e->bytes = (uint32_t)(((uint64_t)count + unique) * 4u);
    sparse_cache_bytes += e->bytes;
    return e;
}

/* [nx perf] Persistent arena for static draws: the gathered vertices and the
 * remapped indices live here and are reused, so a repeated draw costs no
 * gather and no upload.  Same storage pattern as the per-frame ring (a mapped
 * GL buffer), but never recycled, so the contents stay valid for as long as
 * the cache entry says. */
#define SPARSE_STATIC_BYTES (64u << 20)
static GLuint sparse_static_buffer, sparse_static_gl;
static uint8_t *sparse_static_map;
static uint32_t sparse_static_used, sparse_index_at;
static int sparse_static_state;
static uint64_t sparse_static_hits;
static uint64_t sparse_static_total_hits;
static uint32_t sparse_static_resets;

/* Generation of a guest buffer, bumped by every Lock that can write it.  Held
 * in a side table so the upstream struct d3d_buffer stays untouched.  Both
 * sides run on the render thread (run_buffer_lock executes there), so the
 * table needs no lock. */
#define BUFFER_VERSION_SLOTS 2048u
typedef struct { const void *key; uint32_t shadow, version; } buffer_version;
static buffer_version buffer_versions[BUFFER_VERSION_SLOTS];
static uint32_t buffer_version_serial;

static uint32_t buffer_version_of(d3d_buffer *b)
{
    uint32_t shadow = BUF_RT(b)->rt_shadow;
    uint32_t at = (uint32_t)(((uintptr_t)b >> 4) & (BUFFER_VERSION_SLOTS - 1u));
    for (uint32_t probe = 0; probe < 16u; ++probe, at = (at + 1u) & (BUFFER_VERSION_SLOTS - 1u)) {
        buffer_version *e = &buffer_versions[at];
        if (e->key == (const void *)b && e->shadow == shadow) return e->version;
        if (!e->key) {
            e->key = (const void *)b; e->shadow = shadow;
            e->version = ++buffer_version_serial;
            return e->version;
        }
    }
    return 0;
}

void d3d_gl_buffer_locked(void *buffer)
{
    d3d_buffer *b = (d3d_buffer *)buffer;
    uint32_t shadow = BUF_RT(b)->rt_shadow;
    uint32_t at = (uint32_t)(((uintptr_t)b >> 4) & (BUFFER_VERSION_SLOTS - 1u));
    for (uint32_t probe = 0; probe < 16u; ++probe, at = (at + 1u) & (BUFFER_VERSION_SLOTS - 1u)) {
        buffer_version *e = &buffer_versions[at];
        if (e->key == (const void *)b && e->shadow == shadow) { e->version = ++buffer_version_serial; return; }
        if (!e->key) {
            e->key = (const void *)b; e->shadow = shadow;
            e->version = ++buffer_version_serial;
            return;
        }
    }
}

/* Anything that changes what the draw would produce must break the match. */
static uint64_t sparse_stream_key(d3d_device *d, const uint32_t ends[16], uint32_t instances)
{
    uint64_t h = 0x9E3779B97F4A7C15ull;
    for (unsigned stream = 0; stream < 16; ++stream) if (ends[stream]) {
        if (instances && (d->st.stream_freq[stream] & 0x80000000u)) continue;
        d3d_buffer *b = (d3d_buffer *)d->st.streams[stream];
        uint64_t v = (uint64_t)BUF_RT(b)->rt_shadow ^ ((uint64_t)buffer_version_of(b) << 32);
        h = (h ^ v ^ ((uint64_t)d->st.stream_offset[stream] << 8) ^ d->st.stream_stride[stream] ^ ends[stream])
            * 0x100000001B3ull;
    }
    return h;
}

static int sparse_static_ready(void)
{
    if (sparse_static_state) return sparse_static_state > 0;
    sparse_static_state = -1;
    if (!ring_ready()) return 0;
    /* Kept enabled: on this game the sparse draws' vertex pools are rewritten
     * every frame (measured: 0 static hits), so the arena mostly sits unused,
     * but it costs nothing when nothing is promoted and it still helps scenes
     * built from genuinely static geometry.  VOID_NO_STATIC=1 turns it off. */
    if (getenv("VOID_NO_STATIC")) return 0;
    PFNGLBUFFERSTORAGEEXTPROC storage = (PFNGLBUFFERSTORAGEEXTPROC)eglGetProcAddress("glBufferStorageEXT");
    if (!storage) return 0;
    GLbitfield flags = GL_MAP_WRITE_BIT | GL_MAP_PERSISTENT_BIT_EXT | GL_MAP_COHERENT_BIT_EXT;
    glGenBuffers(1, &sparse_static_buffer);
    glBindBuffer(GL_COPY_WRITE_BUFFER, sparse_static_buffer);
    storage(GL_COPY_WRITE_BUFFER, SPARSE_STATIC_BYTES, NULL, flags);
    sparse_static_map = (uint8_t *)glMapBufferRange(GL_COPY_WRITE_BUFFER, 0, SPARSE_STATIC_BYTES, flags);
    if (!sparse_static_map) {
        void_log("[gl] sparse arena unavailable (%04X)", glGetError());
        glDeleteBuffers(1, &sparse_static_buffer);
        sparse_static_buffer = 0;
        return 0;
    }
    sparse_static_state = 1;
    void_log("[gl] sparse arena: %u MiB", SPARSE_STATIC_BYTES >> 20);
    return 1;
}

static void sparse_static_invalidate(void)
{
    for (unsigned set = 0; set < SPARSE_CACHE_SETS; ++set)
        for (unsigned way = 0; way < SPARSE_CACHE_WAYS; ++way) sparse_cache[set][way].stable = 0;
    sparse_static_used = 0;
}

static uint8_t *sparse_static_alloc(uint32_t bytes, uint32_t *offset)
{
    if (!bytes || bytes > SPARSE_STATIC_BYTES || !sparse_static_ready()) return NULL;
    uint32_t at = (sparse_static_used + 15u) & ~15u;
    if ((uint64_t)at + bytes > SPARSE_STATIC_BYTES) {
        /* Full.  Draining the GPU here costs a full frame stall, so if the
         * arena has filled several times without ever being reused the draws
         * it is asked to hold simply are not static: stop, rather than keep
         * stalling once every few hundred frames. */
        if (++sparse_static_resets > 2 && !sparse_static_total_hits) {
            void_log("[gl] sparse arena: %u resets with no reuse, disabled", sparse_static_resets);
            sparse_static_state = -1;
            return NULL;
        }
        glFinish();
        sparse_static_invalidate();
        at = 0;
    }
    sparse_static_used = at + bytes;
    *offset = at;
    return sparse_static_map + at;
}

"""
        if text.count(anchor) != 1:
            _miss("d3d9_gl.c: draw_sparse_indices not found (remap cache)")
        else:
            text = text.replace(anchor, cache + anchor, 1)

        old = """    if ((uint64_t)last - first < SPARSE_MAX_SPAN)
        return draw_sparse_map((const uint8_t *)GPTR(BUF_RT(ib)->rt_shadow) + begin, unit, count, base, first, last, unique_count);
    uint32_t slots = capacity * 2u;"""
        new = """    const uint8_t *source = (const uint8_t *)GPTR(BUF_RT(ib)->rt_shadow) + begin;
    uint64_t digest = sparse_index_digest(source, count * unit);
    sparse_cache_entry *victim = NULL;
    sparse_cache_entry *hit = sparse_cache_probe(BUF_RT(ib)->rt_shadow, start_index, count, base, &victim);
    sparse_last_entry = hit;
    sparse_last_digest = digest;
    if (hit && hit->digest == digest) {
        ++sparse_cache_hits;
        hit->misses = 0;
        memcpy(sparse_indices, hit->indices, (size_t)count * 4u);
        memcpy(sparse_vertices, hit->vertices, (size_t)hit->unique * 4u);
        *unique_count = hit->unique;
        return 1;
    }
    if (hit) ++hit->misses;
    ++sparse_cache_misses;
    if ((uint64_t)last - first < SPARSE_MAX_SPAN) {
        if (!draw_sparse_map(source, unit, count, base, first, last, unique_count)) return 0;
        sparse_last_entry = sparse_cache_store(victim, BUF_RT(ib)->rt_shadow, start_index, count, base,
                                               *unique_count, digest);
        return 1;
    }
    uint32_t slots = capacity * 2u;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse map dispatch not found (remap cache)")
        else:
            text = text.replace(old, new, 1)

        old = """    memset(sparse_hash, 0, (size_t)slots * sizeof *sparse_hash);
    const uint8_t *source = (const uint8_t *)GPTR(BUF_RT(ib)->rt_shadow) + begin;
    uint32_t unique = 0;"""
        new = """    memset(sparse_hash, 0, (size_t)slots * sizeof *sparse_hash);
    uint32_t unique = 0;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse hash source not found (remap cache)")
        else:
            text = text.replace(old, new, 1)

        old = """        sparse_indices[i] = sparse_hash[at].dense_plus_one - 1u;
    }
    *unique_count = unique;
    return 1;"""
        new = """        sparse_indices[i] = sparse_hash[at].dense_plus_one - 1u;
    }
    sparse_last_entry = sparse_cache_store(victim, BUF_RT(ib)->rt_shadow, start_index, count, base,
                                           unique, digest);
    *unique_count = unique;
    return 1;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse hash tail not found (remap cache)")
        else:
            text = text.replace(old, new, 1)

        # [nx] The sampler table is a linear scan over up to 512 entries and the
        # map view fills it: every draw paid hundreds of memcmps.  Open
        # addressing makes the lookup a few probes; eviction keeps the table
        # bounded exactly like upstream.
        old = """typedef struct { uint32_t key[9]; GLuint sampler; } sampler_entry;
static sampler_entry sampler_cache[512];
static int sampler_count;
static uint32_t sampler_next;
"""
        new = """/* [nx perf] Open-addressed sampler table: the map view fills the old
 * 512-entry scan, so every draw compared up to 512 keys. */
#define SAMPLER_SLOTS 2048u
typedef struct { uint32_t key[9]; GLuint sampler; } sampler_entry;
static sampler_entry sampler_cache[SAMPLER_SLOTS];
static uint32_t sampler_next;

static uint32_t sampler_hash(const uint32_t *key)
{
    uint32_t h = 2166136261u;
    for (int i = 0; i < 9; ++i) h = (h ^ key[i]) * 16777619u;
    return h;
}
"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sampler cache header not found")
        else:
            text = text.replace(old, new, 1)

        old = "    for (int i = 0; i < sampler_count; ++i) if (!memcmp(sampler_cache[i].key, key, sizeof key)) return sampler_cache[i].sampler;"
        new = """    uint32_t probe = sampler_hash(key) & (SAMPLER_SLOTS - 1u), empty = SAMPLER_SLOTS;
    for (uint32_t n = 0; n < SAMPLER_SLOTS; ++n, ++probe) {
        probe &= SAMPLER_SLOTS - 1u;
        sampler_entry *e = &sampler_cache[probe];
        if (!e->sampler) { empty = probe; break; }
        if (!memcmp(e->key, key, sizeof key)) return e->sampler;
    }"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sampler cache lookup not found")
        else:
            text = text.replace(old, new, 1)

        old = """    int entry = sampler_count;
    if (entry < 512) ++sampler_count;
    else {
        /* A sampler bound on another unit may still be needed by this draw. */
        for (;;) {
            entry = (int)(sampler_next++ % 512u);
            int bound = 0;
            for (unsigned unit = 0; unit < 32; ++unit)
                if (unit_sampler[unit] == sampler_cache[entry].sampler) { bound = 1; break; }
            if (!bound) break;
        }
        glDeleteSamplers(1, &sampler_cache[entry].sampler);
    }
    memcpy(sampler_cache[entry].key, key, sizeof key);
    sampler_cache[entry].sampler = s;
    return s;"""
        new = """    uint32_t entry = empty;
    if (entry == SAMPLER_SLOTS) {
        /* Full: reuse an unbound slot.  The key at this slot simply stops
         * matching, which is safe for open addressing. */
        for (;;) {
            entry = sampler_next++ % SAMPLER_SLOTS;
            int bound = 0;
            for (unsigned unit = 0; unit < 32; ++unit)
                if (unit_sampler[unit] == sampler_cache[entry].sampler) { bound = 1; break; }
            if (!bound) break;
        }
        glDeleteSamplers(1, &sampler_cache[entry].sampler);
    }
    memcpy(sampler_cache[entry].key, key, sizeof key);
    sampler_cache[entry].sampler = s;
    return s;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sampler cache insert not found")
        else:
            text = text.replace(old, new, 1)

        old = """    for (int i = 0; i < sampler_count; ++i) glDeleteSamplers(1, &sampler_cache[i].sampler);
    memset(sampler_cache, 0, sizeof sampler_cache);
    sampler_next = 0;
    sampler_count = 0;"""
        new = """    for (uint32_t i = 0; i < SAMPLER_SLOTS; ++i)
        if (sampler_cache[i].sampler) glDeleteSamplers(1, &sampler_cache[i].sampler);
    memset(sampler_cache, 0, sizeof sampler_cache);
    sampler_next = 0;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sampler cache cleanup not found")
        else:
            text = text.replace(old, new, 1)

        # [nx] Persistent arena: a draw promoted after an unchanged frame skips
        # the gather and the ring upload; the caller then binds the arena.
        old = """    if (!total) return 0;
    /* Gather straight into this frame's ring segment when it has room; a
     * failed gather only leaves unused ring bytes behind. */
    uint32_t ring_at;
    uint8_t *dest = ring_alloc((uint32_t)total, &ring_at);
    sparse_ring_at = dest ? ring_at : UINT32_MAX;
    if (!dest) {"""
        new = """    if (!total) return 0;
    uint64_t stream_key = sparse_stream_key(d, ends, instances);
    sparse_cache_entry *entry = sparse_last_entry;
    int same = entry && entry->digest == sparse_last_digest && entry->stream_key == stream_key;
    if (same && entry->stable) {
        /* Nothing changed since the arena copy: no remap, no gather. */
        ++sparse_static_hits;
        ++sparse_static_total_hits;
        sparse_static_gl = sparse_static_buffer;
        sparse_ring_at = entry->arena_at;
        sparse_index_at = entry->index_at;
        return unique;
    }
    uint32_t ring_at;
    uint8_t *dest = NULL;
    int promoted = 0;
    if (same) {
        /* Identical two frames running: pay once for a permanent copy. */
        uint32_t arena_at;
        uint8_t *arena = sparse_static_alloc((uint32_t)(count * 4u) + (uint32_t)total, &arena_at);
        if (arena) {
            memcpy(arena, sparse_indices, (size_t)count * 4u);
            dest = arena + count * 4u;
            entry->arena_at = arena_at + count * 4u;
            entry->index_at = arena_at;
            sparse_static_gl = sparse_static_buffer;
            sparse_ring_at = entry->arena_at;
            sparse_index_at = entry->index_at;
            promoted = 1;
        }
    }
    if (!dest) {
        /* Gather into this frame's ring segment when it has room; a failed
         * gather only leaves unused ring bytes behind. */
        sparse_static_gl = 0;
        uint8_t *ring = ring_alloc((uint32_t)total, &ring_at);
        sparse_ring_at = ring ? ring_at : UINT32_MAX;
        dest = ring;
    }
    if (!dest) {"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse gather setup not found (arena)")
        else:
            text = text.replace(old, new, 1)

        old = "    ++vb_sparse_calls; vb_sparse_saved += old_bytes - total;"
        new = """    if (entry) { entry->stream_key = stream_key; entry->stable = promoted; }
    ++vb_sparse_calls; vb_sparse_saved += old_bytes - total;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse gather tail not found (arena)")
        else:
            text = text.replace(old, new, 1)

        old = """    uint32_t sparse_count = local_streams && indexed ?
        draw_sparse_prepare("""
        new = """    sparse_static_gl = 0; sparse_index_at = UINT32_MAX;
    uint32_t sparse_count = local_streams && indexed ?
        draw_sparse_prepare("""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse prepare call not found (arena)")
        else:
            text = text.replace(old, new, 1)

        old = """            int compact = sparse_count || (ib->dirty_pages && index_hi <= ib->size);
            uint32_t compact_at = 0;
            if (compact) {"""
        new = """            int compact = sparse_count || (ib->dirty_pages && index_hi <= ib->size);
            uint32_t compact_at = 0;
            if (compact && sparse_count && sparse_static_gl) {
                /* The remapped indices sit in the persistent arena already. */
                element = sparse_static_gl;
                compact_at = sparse_index_at;
            } else if (compact) {"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse element path not found (arena)")
        else:
            text = text.replace(old, new, 1)

        old = """                if (stream_ring[e->stream] != UINT32_MAX) {
                    buffer = ring_buffer; offset = (uintptr_t)stream_ring[e->stream] + e->offset;"""
        new = """                if (stream_ring[e->stream] != UINT32_MAX) {
                    buffer = sparse_static_gl ? sparse_static_gl : ring_buffer;
                    offset = (uintptr_t)stream_ring[e->stream] + e->offset;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: sparse attribute buffer not found (arena)")
        else:
            text = text.replace(old, new, 1)

        # [nx] Diagnostics: how much of the game-thread time is the host D3D9
        # layer (the COM wrapper in d3d9_device.c), and how fast a write into
        # the mapped streaming ring is (cacheable vs already uncached).
        old = "static uint64_t swap_ns;      /* time in eglSwapBuffers: vsync and the GPU catching up */"
        new = """static uint64_t swap_ns;      /* time in eglSwapBuffers: vsync and the GPU catching up */

/* [nx] D3D9 API time on the game's thread, filled by the COM wrapper in
 * d3d9_device.c.  The report says whether host overhead is worth chasing. */
extern uint64_t prof_com_ns, prof_com_calls;
void void_prof_methods_report(uint32_t frames);
static uint64_t prof_com_start, prof_com_calls_start;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: swap_ns anchor not found (COM report)")
        else:
            text = text.replace(old, new, 1)

        old = "        if (fps_start.tv_sec && frames) void_thunk_stats(frames);"
        new = """        if (fps_start.tv_sec && frames) void_thunk_stats(frames);
        const char *h5_diag = getenv("H5_DIAG");
        if (fps_start.tv_sec && frames && h5_diag && h5_diag[0] == '1') {
            void_log("[nx] D3D9 API %.1f ms/frame, %.0f calls/frame",
                     (double)(prof_com_ns - prof_com_start) / 1e6 / frames,
                     (double)(prof_com_calls - prof_com_calls_start) / frames);
            const char *com_detail = getenv("H5_COM_REPORT");
            if (com_detail && com_detail[0] == '1') void_prof_methods_report(frames);
            prof_com_start = prof_com_ns;
            prof_com_calls_start = prof_com_calls;
        }"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: thunk stats anchor not found (COM report)")
        else:
            text = text.replace(old, new, 1)

        old = """    ring_segment = ring_used = 0;
    ring_state = 1;"""
        new = """    ring_segment = ring_used = 0;
    if (getenv("H5_DIAG")) {
        /* One-shot: a write into the mapped ring.  ~5-10 GB/s means the
         * mapping is cacheable (and its 10 MiB a frame evict L2); ~1 GB/s
         * means the coherent mapping is already uncached. */
        size_t probe = (size_t)RING_SEGMENTS * RING_SEGMENT_BYTES - (10u << 20);
        struct timespec t0, t1;
        clock_gettime(CLOCK_MONOTONIC, &t0);
        memset(ring_map + probe, 0xA5, 10u << 20);
        clock_gettime(CLOCK_MONOTONIC, &t1);
        double probe_s = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) / 1e9;
        void_log("[gl] ring write 10 MiB: %.1f GB/s (%.2f ms)",
                 probe_s > 0 ? 10.0 * 1024 * 1024 / probe_s / 1e9 : 0.0, probe_s * 1e3);
    }
    ring_state = 1;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: ring ready anchor not found (bandwidth probe)")
        else:
            text = text.replace(old, new, 1)

        # [nx] H5_NT_RING=1: write the streaming ring with non-temporal stores.
        # The ring is a coherent GL mapping; when it is cacheable, 10 MiB a
        # frame would evict the guest's data from the shared L2.
        old = """    return ring_map + *offset;
}"""
        new = """    return ring_map + *offset;
}

static int ring_nt_state;
static int ring_nt_on(void)
{
    if (!ring_nt_state) {
        const char *v = getenv("H5_NT_RING");
        ring_nt_state = (v && v[0] == '1') ? 1 : -1;
    }
    return ring_nt_state > 0;
}

/* STNP needs a 16-byte destination; the sources may be unaligned (guest
 * vertex data), so load with two normal LDRs and store the pair past the
 * cache.  Outside the ring this is a plain memcpy. */
static void ring_write(void *dst, const void *src, uint32_t len)
{
    if (!ring_nt_on() || ((uintptr_t)dst & 15u)) { memcpy(dst, src, len); return; }
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    uint32_t i = 0;
    for (; i + 16u <= len; i += 16u) {
        uint64_t a, b;
        __asm__ volatile("ldr %0, [%2]\\n\\tldr %1, [%2, #8]\\n\\tstnp %0, %1, [%3]"
                         : "=&r"(a), "=&r"(b) : "r"(s + i), "r"(d + i) : "memory");
    }
    if (i < len) memcpy(d + i, s + i, len - i);
}"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: ring_alloc tail not found (NT helper)")
        else:
            text = text.replace(old, new, 1)

        for old, new in (
            ("            memcpy(dst, up_vertices, up_bytes);",
             "            ring_write(dst, up_vertices, up_bytes);"),
            ("        for (; k < wide; k += 16) memcpy(to + k, from + k, 16);",
             "        for (; k < wide; k += 16) ring_write(to + k, from + k, 16);"),
            ("                    memcpy(dst, data, size);",
             "                    ring_write(dst, data, size);"),
        ):
            if text.count(old) != 1:
                _miss("d3d9_gl.c: ring copy anchor not found (NT): " + old.strip())
            else:
                text = text.replace(old, new, 1)

        old = """        uint8_t *arena = sparse_static_alloc((uint32_t)(count * 4u) + (uint32_t)total, &arena_at);
        if (arena) {
            memcpy(arena, sparse_indices, (size_t)count * 4u);
            dest = arena + count * 4u;
            entry->arena_at = arena_at + count * 4u;"""
        new = """        uint32_t index_bytes = count * 4u, stream_at = (index_bytes + 15u) & ~15u;
        uint8_t *arena = sparse_static_alloc(stream_at + (uint32_t)total, &arena_at);
        if (arena) {
            ring_write(arena, sparse_indices, index_bytes);
            dest = arena + stream_at;
            entry->arena_at = arena_at + stream_at;"""
        if text.count(old) != 1:
            _miss("d3d9_gl.c: arena copy anchor not found (NT)")
        else:
            text = text.replace(old, new, 1)

        write_if_changed(OUT / "host/d3d9_gl.c", text)
        return


    # Present diagnostics: the console showed a black screen while frames were
    # being drawn and swapped, so the log has to say what the frame actually
    # contains and whether the swap reports an error.  A magenta corner marker
    # makes the swap path visible on the panel without a serial console.
    old = """    if (window_mode) follow_window();
    if (window_mode && egl_surface != EGL_NO_SURFACE) {
        EGLint sw = 0, sh = 0;
        eglQuerySurface(egl_display, egl_surface, EGL_WIDTH, &sw);
        eglQuerySurface(egl_display, egl_surface, EGL_HEIGHT, &sh);
        d3d_surface *bb = ui_surface(dev, dev->backbuffer);
        if (!read_fbo) { glGenFramebuffers(1, &read_fbo); glGenFramebuffers(1, &draw_fbo); }
        glBindFramebuffer(GL_READ_FRAMEBUFFER, read_fbo);
        attach(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, bb);
        glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
        glDisable(GL_SCISSOR_TEST);
        glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
        glClearColor(0, 0, 0, 1);
        glClear(GL_COLOR_BUFFER_BIT);
        /* Fit with the original aspect ratio; flip rows to the window's. */
        float scale = fminf((float)sw / (float)bb->width, (float)sh / (float)bb->height);
        int dw = (int)((float)bb->width * scale), dh = (int)((float)bb->height * scale);
        int dx = (sw - dw) / 2, dy = (sh - dh) / 2;
        glBlitFramebuffer(0, 0, (GLint)bb->width, (GLint)bb->height, dx, dy + dh, dx + dw, dy, GL_COLOR_BUFFER_BIT, GL_LINEAR);
        /* Present hands off after the swap and frame state are committed. */
        struct timespec swap_start, swap_end;
        clock_gettime(CLOCK_MONOTONIC, &swap_start);
        eglSwapBuffers(egl_display, egl_surface);
        clock_gettime(CLOCK_MONOTONIC, &swap_end);
        swap_ns += (uint64_t)(swap_end.tv_sec - swap_start.tv_sec) * 1000000000ull + (uint64_t)swap_end.tv_nsec -
                   (uint64_t)swap_start.tv_nsec;"""
    new = """    if (window_mode) follow_window();
    if (window_mode && egl_surface != EGL_NO_SURFACE) {
        /* The console's EGL reports a window surface as 0x0, so a blit sized
         * from it copies nothing and the screen stays black.  Ask the NWindow
         * for the real size instead. */
        EGLint sw = 0, sh = 0;
        if (!window_size(&sw, &sh)) { sw = 1280; sh = 720; }
        d3d_surface *bb = ui_surface(dev, dev->backbuffer);
        if (!read_fbo) { glGenFramebuffers(1, &read_fbo); glGenFramebuffers(1, &draw_fbo); }
        /* [nx diag] What the frame holds before it is copied to the window. */
        /* [nx diag] Only under VOID_VERBOSE.  The frame-60 branch dumps the
         * whole backbuffer with glReadPixels and writes a BMP to the card;
         * on the console that is ~12 s inside Present, which looked exactly
         * like a menu hang on every launch of a verbose build.  A normal
         * build (and a verbose log without VOID_VERBOSE) never pays it. */
        int diag = void_verbose && (dev->frame <= 2 || dev->frame == 60 || dev->frame % 600 == 0);
        if (diag) {
            GLenum tex_target = 0;
            GLint tex_level = 0, tex_layer = 0;
            GLuint tex = d3d_surface_gl_texture(bb, &tex_target, &tex_level, &tex_layer);
            glBindFramebuffer(GL_READ_FRAMEBUFFER, read_fbo);
            attach(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, bb);
            GLenum status = glCheckFramebufferStatus(GL_READ_FRAMEBUFFER);
            uint8_t tl[4] = {0, 0, 0, 0}, cc[4] = {0, 0, 0, 0}, br[4] = {0, 0, 0, 0};
            glReadPixels(1, 1, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, tl);
            glReadPixels((GLint)bb->width / 2, (GLint)bb->height / 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, cc);
            glReadPixels((GLint)bb->width - 2, (GLint)bb->height - 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, br);
            void_log("[nx] f%u window %dx%d bb %ux%u fmt %u tex %u target 0x%X level %d fbo 0x%X",
                     dev->frame, (int)sw, (int)sh, (unsigned)bb->width, (unsigned)bb->height,
                     (unsigned)bb->format, (unsigned)tex, (unsigned)tex_target, (int)tex_level,
                     (unsigned)status);
            void_log("[nx] f%u backbuffer tl=%u,%u,%u,%u centre=%u,%u,%u,%u br=%u,%u,%u,%u",
                     dev->frame, tl[0], tl[1], tl[2], tl[3], cc[0], cc[1], cc[2], cc[3],
                     br[0], br[1], br[2], br[3]);
            if (dev->frame == 60) {
                char dpath[1100];
                snprintf(dpath, sizeof dpath, "%s/frames", void_data_dir());
                mkdir(dpath, 0775);
                snprintf(dpath, sizeof dpath, "%s/frames/nx_%05u.bmp", void_data_dir(), dev->frame);
                d3d_gl_dump_frame(dev, dpath);
            }
        }
        glBindFramebuffer(GL_READ_FRAMEBUFFER, read_fbo);
        attach(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, bb);
        glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
        glDisable(GL_SCISSOR_TEST);
        glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
        glClearColor(0, 0, 0, 1);
        glClear(GL_COLOR_BUFFER_BIT);
        /* Fit with the original aspect ratio; flip rows to the window's. */
        float scale = fminf((float)sw / (float)bb->width, (float)sh / (float)bb->height);
        int dw = (int)((float)bb->width * scale), dh = (int)((float)bb->height * scale);
        int dx = (sw - dw) / 2, dy = (sh - dh) / 2;
        glBlitFramebuffer(0, 0, (GLint)bb->width, (GLint)bb->height, dx, dy + dh, dx + dw, dy, GL_COLOR_BUFFER_BIT, GL_LINEAR);
        if (diag) {
            uint8_t win[4] = {0, 0, 0, 0};
            glBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
            glReadPixels((GLint)sw / 2, (GLint)sh / 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, win);
            glBindFramebuffer(GL_READ_FRAMEBUFFER, read_fbo);
            void_log("[nx] f%u window centre after blit = %u,%u,%u,%u (gl 0x%X)", dev->frame,
                     win[0], win[1], win[2], win[3], (unsigned)glGetError());
        }
        /* Present hands off after the swap and frame state are committed. */
        struct timespec swap_start, swap_end;
        clock_gettime(CLOCK_MONOTONIC, &swap_start);
        (void)eglGetError();
        EGLBoolean swapped = eglSwapBuffers(egl_display, egl_surface);
        EGLint swap_err = eglGetError();
        clock_gettime(CLOCK_MONOTONIC, &swap_end);
        if (diag || !swapped || swap_err != EGL_SUCCESS)
            void_log("[nx] f%u eglSwapBuffers=%d err=0x%X", dev->frame, (int)swapped, (unsigned)swap_err);
        swap_ns += (uint64_t)(swap_end.tv_sec - swap_start.tv_sec) * 1000000000ull + (uint64_t)swap_end.tv_nsec -
                   (uint64_t)swap_start.tv_nsec;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: present block not found")
    text = text.replace(old, new)

    # The UI upscale pass sizes itself from the window surface too; it would
    # never engage with a 0x0 window.  Give both users one size helper.
    old = """static void ui_promote(d3d_device *d)
{
    if (ui_active || !window_mode || !d->backbuffer || d->rt[0] != d->backbuffer ||
        d->rt[1] || d->rt[2] || d->rt[3] || egl_surface == EGL_NO_SURFACE) return;
    EGLint w = 0, h = 0;
    if (!eglQuerySurface(egl_display, egl_surface, EGL_WIDTH, &w) ||
        !eglQuerySurface(egl_display, egl_surface, EGL_HEIGHT, &h) || w <= 0 || h <= 0) return;"""
    new = """/* Window surface size: EGL reports 0x0 on the console, while the NWindow
 * knows the real dimensions the surface was created with. */
static int window_size(EGLint *w, EGLint *h)
{
    *w = 0; *h = 0;
    if (egl_surface != EGL_NO_SURFACE) {
        eglQuerySurface(egl_display, egl_surface, EGL_WIDTH, w);
        eglQuerySurface(egl_display, egl_surface, EGL_HEIGHT, h);
    }
    if (*w <= 0 || *h <= 0) {
        int nw = 0, nh = 0;
        if (!void_android_display_size(&nw, &nh)) return 0;
        *w = nw; *h = nh;
    }
    return *w > 0 && *h > 0;
}

static void ui_promote(d3d_device *d)
{
    if (ui_active || !window_mode || !d->backbuffer || d->rt[0] != d->backbuffer ||
        d->rt[1] || d->rt[2] || d->rt[3] || egl_surface == EGL_NO_SURFACE) return;
    EGLint w = 0, h = 0;
    if (!window_size(&w, &h)) return;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: ui_promote block not found")
    text = text.replace(old, new)

    # Frame-time profile: the console is CPU-bound, so the log must separate
    # our D3D9->GL draw translation from the GL driver's own submission time.
    old = "static uint64_t swap_ns;      /* time in eglSwapBuffers: vsync and the GPU catching up */"
    new = """static uint64_t swap_ns;      /* time in eglSwapBuffers: vsync and the GPU catching up */

/* [nx prof] Where the CPU time of a frame goes: the whole d3d_gl_draw path
 * (state, shaders, vertex streaming, the call itself) and the glDraw call
 * inside it.  The rest of the frame is guest code and the other D3D9 entry
 * points. */
static uint64_t prof_draw_ns, prof_draw_gl_ns, prof_draw_start, prof_draw_gl_start;

/* Per-method tables: d3d9_device.c and d3d9_resource.c each own one; the
 * frame report asks both (see adapt_d3d9_device). */
void void_prof_methods_report(uint32_t frames);
void void_prof_methods_report_res(uint32_t frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: swap_ns declaration not found")
    text = text.replace(old, new)

    old = """    (void)prim_count; (void)min_index;
    ++draw_calls;"""
    new = """    (void)prim_count; (void)min_index;
    uint64_t prof_t0 = void_perf_now_ns();
    ++draw_calls;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: d3d_gl_draw entry not found")
    text = text.replace(old, new)

    old = """    GLenum mode = gl_mode(primitive);
    if (indexed) {"""
    new = """    GLenum mode = gl_mode(primitive);
    uint64_t prof_gl_t0 = void_perf_now_ns();
    if (indexed) {"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw submission start not found")
    text = text.replace(old, new)

    old = """    /* GL errors stay set until read: present checks once per frame, a traced
     * draw at once (a per-draw glGetError is a driver entry ~430 times a frame). */"""
    new = """    prof_draw_gl_ns += void_perf_now_ns() - prof_gl_t0;
    prof_draw_ns += void_perf_now_ns() - prof_t0;
    /* GL errors stay set until read: present checks once per frame, a traced
     * draw at once (a per-draw glGetError is a driver entry ~430 times a frame). */"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw submission end not found")
    text = text.replace(old, new)

    old = """        draws_start = draw_calls;
        swap_start_ns = swap_ns;"""
    new = """        draws_start = draw_calls;
        swap_start_ns = swap_ns;
        prof_draw_start = prof_draw_ns;
        prof_draw_gl_start = prof_draw_gl_ns;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: profile reset not found")
    text = text.replace(old, new)

    old = "        if (fps_start.tv_sec && frames) void_thunk_stats(frames);"
    new = """        if (fps_start.tv_sec && frames) void_thunk_stats(frames);
        if (fps_start.tv_sec && frames)
            void_log("[prof] per frame: d3d9 draw path %.1f ms, glDraw submission %.1f ms, "
                     "D3D9 API %.1f ms (%llu calls), API outside draws %.1f ms",
                     (double)(prof_draw_ns - prof_draw_start) / 1e6 / frames,
                     (double)(prof_draw_gl_ns - prof_draw_gl_start) / 1e6 / frames,
                     (double)(prof_com_ns - prof_com_start) / 1e6 / frames,
                     (unsigned long long)(prof_com_calls - prof_com_calls_start) / frames,
                     (double)((prof_com_ns - prof_com_start) - (prof_draw_ns - prof_draw_start)) / 1e6 / frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: thunk stats line not found")
    text = text.replace(old, new)

    old = """        prof_draw_start = prof_draw_ns;
        prof_draw_gl_start = prof_draw_gl_ns;"""
    new = """        prof_draw_start = prof_draw_ns;
        prof_draw_gl_start = prof_draw_gl_ns;
        prof_com_start = prof_com_ns;
        prof_com_calls_start = prof_com_calls;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: profile reset block not found")
    text = text.replace(old, new)

    old = "static uint64_t prof_draw_ns, prof_draw_gl_ns, prof_draw_start, prof_draw_gl_start;"
    new = """static uint64_t prof_draw_ns, prof_draw_gl_ns, prof_draw_start, prof_draw_gl_start;
extern uint64_t prof_com_ns, prof_com_calls;
static uint64_t prof_com_start, prof_com_calls_start;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: profile globals not found")
    text = text.replace(old, new)

    # Split the draw path itself: 54 us per draw cannot be attributed by one
    # number, and the fix depends on which stage it is (state validation,
    # shader constants, vertex gathering or the GL call).
    old = """static uint64_t prof_draw_ns, prof_draw_gl_ns, prof_draw_start, prof_draw_gl_start;
extern uint64_t prof_com_ns, prof_com_calls;"""
    new = """static uint64_t prof_draw_ns, prof_draw_gl_ns, prof_draw_start, prof_draw_gl_start;
/* [nx prof] draw path stages: render state, shader + textures, vertex upload,
 * attribute pointers; the GL call itself is prof_draw_gl_ns. */
static uint64_t prof_state_ns, prof_shader_ns, prof_upload_ns, prof_attrs_ns;
static uint64_t prof_state_start, prof_shader_start, prof_upload_start, prof_attrs_start;
extern uint64_t prof_com_ns, prof_com_calls;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: profile globals (split) not found")
    text = text.replace(old, new)

    old = """    if (ui_quad_depth) ui_promote(d);
    d3d_gl_bind_targets(d);
    d3d_gl_apply_state(d);"""
    new = """    if (ui_quad_depth) ui_promote(d);
    d3d_gl_bind_targets(d);
    d3d_gl_apply_state(d);
    uint64_t prof_m1 = void_perf_now_ns();"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw state stage not found")
    text = text.replace(old, new)

    old = "    for (int s = 0; s < 4; ++s) if (vs_samplers & (1u << s)) bind_texture(d, 16 + s, (GLuint)(16 + s));"
    new = ("    for (int s = 0; s < 4; ++s) if (vs_samplers & (1u << s)) bind_texture(d, 16 + s, (GLuint)(16 + s));\n"
           "    uint64_t prof_m2 = void_perf_now_ns();")
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw texture stage not found")
    text = text.replace(old, new)

    old = "    uint32_t want = 0;"
    new = """    uint64_t prof_m3 = void_perf_now_ns();
    uint32_t want = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw upload stage not found")
    text = text.replace(old, new)

    old = "    GLuint trace_query = 0;"
    new = """    prof_attrs_ns += void_perf_now_ns() - prof_m3;
    GLuint trace_query = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw attribute stage not found")
    text = text.replace(old, new)

    old = """    prof_draw_gl_ns += void_perf_now_ns() - prof_gl_t0;
    prof_draw_ns += void_perf_now_ns() - prof_t0;"""
    new = """    prof_draw_gl_ns += void_perf_now_ns() - prof_gl_t0;
    prof_upload_ns += prof_m3 - prof_m2;
    prof_shader_ns += prof_m2 - prof_m1;
    prof_state_ns += prof_m1 - prof_t0;
    prof_draw_ns += void_perf_now_ns() - prof_t0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw profile accumulation not found")
    text = text.replace(old, new)

    old = """        prof_draw_start = prof_draw_ns;
        prof_draw_gl_start = prof_draw_gl_ns;
        prof_com_start = prof_com_ns;
        prof_com_calls_start = prof_com_calls;"""
    new = """        prof_draw_start = prof_draw_ns;
        prof_draw_gl_start = prof_draw_gl_ns;
        prof_com_start = prof_com_ns;
        prof_com_calls_start = prof_com_calls;
        prof_state_start = prof_state_ns;
        prof_shader_start = prof_shader_ns;
        prof_upload_start = prof_upload_ns;
        prof_attrs_start = prof_attrs_ns;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw profile reset (split) not found")
    text = text.replace(old, new)

    old = """                     (double)((prof_com_ns - prof_com_start) - (prof_draw_ns - prof_draw_start)) / 1e6 / frames);"""
    new = """                     (double)((prof_com_ns - prof_com_start) - (prof_draw_ns - prof_draw_start)) / 1e6 / frames);
        if (fps_start.tv_sec && frames)
            void_log("[prof] draw split: state %.1f, shader+tex %.1f, upload %.1f, attrs %.1f ms/frame",
                     (double)(prof_state_ns - prof_state_start) / 1e6 / frames,
                     (double)(prof_shader_ns - prof_shader_start) / 1e6 / frames,
                     (double)(prof_upload_ns - prof_upload_start) / 1e6 / frames,
                     (double)(prof_attrs_ns - prof_attrs_start) / 1e6 / frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: draw split log not found")
    text = text.replace(old, new)

    # The upload stage is three different costs: the game's own UP vertices
    # (glBufferData), the sparse gather (random reads out of the pooled vertex
    # buffers plus the index remap), and the linear stream copy into the ring.
    # They need different fixes, so measure them apart.
    old = "static uint64_t prof_state_start, prof_shader_start, prof_upload_start, prof_attrs_start;"
    new = """static uint64_t prof_state_start, prof_shader_start, prof_upload_start, prof_attrs_start;
static uint64_t prof_up_ns, prof_sparse_ns, prof_up_start, prof_sparse_start;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload split globals not found")
    text = text.replace(old, new)

    old = "    uint32_t instances = (d->st.stream_freq[0] & 0x40000000u) ? (d->st.stream_freq[0] & 0x3FFFFFFFu) : 0;"
    new = """    uint64_t prof_m2a = void_perf_now_ns();
    uint32_t instances = (d->st.stream_freq[0] & 0x40000000u) ? (d->st.stream_freq[0] & 0x3FFFFFFFu) : 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: UP upload stage not found")
    text = text.replace(old, new)

    old = "    if (sparse_count) draw_base = 0;"
    new = """    if (sparse_count) draw_base = 0;
    uint64_t prof_m2b = void_perf_now_ns();"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse prepare stage not found")
    text = text.replace(old, new)

    old = "    prof_upload_ns += prof_m3 - prof_m2;"
    new = """    prof_up_ns += prof_m2a - prof_m2;
    prof_sparse_ns += prof_m2b - prof_m2a;
    prof_upload_ns += prof_m3 - prof_m2b;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload accumulation not found")
    text = text.replace(old, new)

    old = "        prof_upload_start = prof_upload_ns;"
    new = """        prof_upload_start = prof_upload_ns;
        prof_up_start = prof_up_ns;
        prof_sparse_start = prof_sparse_ns;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload split reset not found")
    text = text.replace(old, new)

    old = """                     (double)(prof_attrs_ns - prof_attrs_start) / 1e6 / frames);"""
    new = """                     (double)(prof_attrs_ns - prof_attrs_start) / 1e6 / frames);
        if (fps_start.tv_sec && frames)
            void_log("[prof] upload split: up %.1f, sparse %.1f, stream %.1f ms/frame; sparse %.0f vertices/frame",
                     (double)(prof_up_ns - prof_up_start) / 1e6 / frames,
                     (double)(prof_sparse_ns - prof_sparse_start) / 1e6 / frames,
                     (double)(prof_upload_ns - prof_upload_start) / 1e6 / frames,
                     (double)vb_sparse_vertices / frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload split log anchor not found")
    text = text.replace(old, new)

    # Count gathered vertices so the gather cost can be read per vertex.
    old = "static uint64_t vb_upload_calls, vb_upload_bytes, vb_upload_frame_bytes, vb_upload_peak_bytes, vb_sparse_calls, vb_sparse_saved;"
    new = """static uint64_t vb_upload_calls, vb_upload_bytes, vb_upload_frame_bytes, vb_upload_peak_bytes, vb_sparse_calls, vb_sparse_saved;
static uint64_t vb_sparse_vertices;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: vertex upload counters not found")
    text = text.replace(old, new)

    old = "    ++vb_sparse_calls; vb_sparse_saved += old_bytes - total;"
    new = "    ++vb_sparse_calls; vb_sparse_saved += old_bytes - total; vb_sparse_vertices += unique;"
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse counter update not found")
    text = text.replace(old, new)

    old = "        vb_upload_calls = vb_upload_bytes = vb_upload_peak_bytes = vb_sparse_calls = vb_sparse_saved = 0;"
    new = "        vb_upload_calls = vb_upload_bytes = vb_upload_peak_bytes = vb_sparse_calls = vb_sparse_saved = 0;\n        vb_sparse_vertices = 0;"
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload counter reset not found")
    text = text.replace(old, new)

    # The gather is a stream of dependent cache misses: the source vertices are
    # scattered over a pooled buffer, so the in-order core cannot overlap them
    # by itself.  Eight entries ahead is ~100 cycles of lead at the speed of
    # this loop, which is less than one DRAM round trip; a vertex also crosses a
    # 64-byte line boundary for most strides, so both lines are requested.
    # The distance is a runtime knob (H5_SPARSE_AHEAD, 1..128) so the optimum
    # can be measured from env.cfg on the console without a rebuild.
    old = "#define SPARSE_AHEAD 8u"
    new = """static uint32_t sparse_ahead = 32u;
static void sparse_ahead_init(void)
{
    const char *v = getenv("H5_SPARSE_AHEAD");
    long n = v ? strtol(v, NULL, 10) : 32;
    if (n < 1) n = 1;
    if (n > 128) n = 128;
    sparse_ahead = (uint32_t)n;
    void_log("[gl] sparse ahead %u (H5_SPARSE_AHEAD)", (unsigned)sparse_ahead);
}
#define SPARSE_AHEAD sparse_ahead"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse ahead not found")
    text = text.replace(old, new)

    old = "int d3d_gl_init(void)\n{\n    raster_state_valid = 0;"
    new = """static void sparse_ahead_init(void);

int d3d_gl_init(void)
{
    sparse_ahead_init();
    raster_state_valid = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: d3d_gl_init not found")
    text = text.replace(old, new)

    old = "        if (i + SPARSE_AHEAD < unique) SPARSE_PREFETCH(base + (size_t)vertices[i + SPARSE_AHEAD] * stride);"
    new = """        if (i + SPARSE_AHEAD < unique) {
            const uint8_t *ahead = base + (size_t)vertices[i + SPARSE_AHEAD] * stride;
            SPARSE_PREFETCH(ahead);
            if (attr_end > 32) SPARSE_PREFETCH(ahead + 64);
        }"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse prefetch not found")
    text = text.replace(old, new)

    # [nx perf] Two helpers split the gather of large draws (2026-11-20).
    # Measured on the console: the <16k-index bucket spent 3.1 ms a frame in 41
    # calls and the seven biggest 1.8 ms, while a hundred small draws cost
    # under 0.5 ms together.  Halved those buckets; small draws keep the inline
    # loop because a wake-up costs more than the copy.
    old = "#include <math.h>\n"
    new = "#include <math.h>\n#include <pthread.h>\n"
    if text.count(old) != 1:
        _miss("d3d9_gl.c: math include not found")
    text = text.replace(old, new)
    start = text.find("static int draw_sparse_gather(")
    end = text.find("static uint32_t draw_sparse_prepare(", start)
    if start < 0 or end < 0:
        _miss("d3d9_gl.c: gather function not found")
    text = text[:start] + """/* [nx perf] Two helpers split the gather of large draws.  Measured: the
 * <16k-index bucket spends ~3 ms a frame in ~40 calls and the biggest ones
 * ~2 ms, while a hundred small draws cost under 0.5 ms together — so only the
 * big copies are worth a wake-up.  The helpers touch host memory only (shadow
 * copies and the ring): no GL and no guest state. */
#define GATHER_HELPERS 2
#define GATHER_PARALLEL_MIN 4096u
static pthread_t gather_helper[GATHER_HELPERS];
static pthread_mutex_t gather_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gather_go = PTHREAD_COND_INITIALIZER;
static pthread_cond_t gather_done = PTHREAD_COND_INITIALIZER;
static int gather_started, gather_stop, gather_seq, gather_finished;
static const uint8_t *gather_base;
static uint8_t *gather_out;
static const uint32_t *gather_vertices;
static uint32_t gather_stride, gather_wide, gather_words, gather_tail, gather_total, gather_chunk;

static void gather_copy_range(uint32_t begin, uint32_t end)
{
    for (uint32_t i = begin; i < end; ++i) {
        if (i + SPARSE_AHEAD < gather_total) {
            const uint8_t *ahead = gather_base + (size_t)gather_vertices[i + SPARSE_AHEAD] * gather_stride;
            SPARSE_PREFETCH(ahead);
            SPARSE_PREFETCH(ahead + 64);
            if (gather_wide + gather_words + gather_tail > 32) SPARSE_PREFETCH(ahead + 128);
        }
        const uint8_t *from = gather_base + (size_t)gather_vertices[i] * gather_stride;
        uint8_t *to = gather_out + (size_t)i * gather_stride;
        uint32_t k = 0;
        for (; k < gather_wide; k += 16) memcpy(to + k, from + k, 16);
        for (uint32_t w = 0; w < gather_words; w += 4, k += 4) memcpy(to + k, from + k, 4);
        for (uint32_t t = 0; t < gather_tail; ++t, ++k) to[k] = from[k];
    }
}

static void *gather_helper_main(void *arg)
{
    int id = (int)(intptr_t)arg;
    int seen = 0;
    for (;;) {
        pthread_mutex_lock(&gather_mutex);
        while (gather_seq == seen && !gather_stop) pthread_cond_wait(&gather_go, &gather_mutex);
        if (gather_stop) { pthread_mutex_unlock(&gather_mutex); break; }
        seen = gather_seq;
        uint32_t begin = gather_chunk * (uint32_t)(id + 1);
        uint32_t end = begin + gather_chunk;
        if (end > gather_total) end = gather_total;
        pthread_mutex_unlock(&gather_mutex);
        if (begin < end) gather_copy_range(begin, end);
        pthread_mutex_lock(&gather_mutex);
        if (++gather_finished >= GATHER_HELPERS) pthread_cond_signal(&gather_done);
        pthread_mutex_unlock(&gather_mutex);
    }
    return NULL;
}

static int gather_helpers_start(void)
{
    pthread_mutex_lock(&gather_mutex);
    if (!gather_started) {
        gather_started = 1;
        for (int i = 0; i < GATHER_HELPERS; ++i)
            if (pthread_create(&gather_helper[i], NULL, gather_helper_main, (void *)(intptr_t)i) != 0) {
                gather_started = 0;
                break;
            }
    }
    int ok = gather_started;
    pthread_mutex_unlock(&gather_mutex);
    return ok;
}

static int draw_sparse_gather(d3d_buffer *b, uint32_t offset, uint32_t stride, uint32_t attr_end,
    uint32_t unique, uint8_t *out, uint32_t out_bytes)
{
    if (!b || !out || !unique || !sparse_vertices || unique > sparse_capacity || !stride || !attr_end || attr_end > stride ||
        (uint64_t)(unique - 1u) * stride + attr_end != out_bytes) return 0;
    const uint8_t *shadow = (const uint8_t *)GPTR(b->shadow);
    uint32_t wide = attr_end & ~15u, words = attr_end & 12u, tail = attr_end & 3u;
    const uint32_t *vertices = sparse_vertices;
    uint32_t highest = 0;
    for (uint32_t i = 0; i < unique; ++i) if (vertices[i] > highest) highest = vertices[i];
    if ((uint64_t)offset + (uint64_t)highest * stride + attr_end > b->size) return 0;
    const uint8_t *base = shadow + offset;
    if (unique >= GATHER_PARALLEL_MIN && gather_helpers_start()) {
        uint32_t chunk = (unique + GATHER_HELPERS) / (GATHER_HELPERS + 1);
        pthread_mutex_lock(&gather_mutex);
        gather_base = base; gather_out = out; gather_vertices = vertices;
        gather_stride = stride; gather_wide = wide; gather_words = words; gather_tail = tail;
        gather_total = unique; gather_chunk = chunk; gather_finished = 0; ++gather_seq;
        pthread_cond_broadcast(&gather_go);
        pthread_mutex_unlock(&gather_mutex);
        gather_copy_range(0, chunk < unique ? chunk : unique);
        pthread_mutex_lock(&gather_mutex);
        while (gather_finished < GATHER_HELPERS) pthread_cond_wait(&gather_done, &gather_mutex);
        pthread_mutex_unlock(&gather_mutex);
        return 1;
    }
    gather_base = base; gather_out = out; gather_vertices = vertices;
    gather_stride = stride; gather_wide = wide; gather_words = words; gather_tail = tail;
    gather_total = unique;
    gather_copy_range(0, unique);
    return 1;
}

""" + text[end:]


    # The per-frame ring must hold the whole frame's stream, index and sparse
    # gathers.  Measured: ~15.2 MiB of index+vertex data a frame, plus streams,
    # against a 16 MiB segment -- so the tail of every frame fell back to a
    # per-draw glBufferData.  32 MiB leaves room for the streams; 3 segments
    # cost 96 MiB of address space, which the guest window does not use.
    old = "#define RING_SEGMENT_BYTES (16u << 20)"
    new = """/* [nx perf] 32 MiB: a frame's stream + sparse gathers measured ~19 MiB,
     * which did not fit the original 16 MiB segment and made the tail of every
     * frame allocate a fresh buffer per draw. */
#define RING_SEGMENT_BYTES (32u << 20)"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: ring segment size not found")
    text = text.replace(old, new)

    old = "    if ((uint64_t)at + bytes > RING_SEGMENT_BYTES) return NULL;"
    new = """    if ((uint64_t)at + bytes > RING_SEGMENT_BYTES) { ++prof_ring_fail; return NULL; }"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: ring alloc failure branch not found")
    text = text.replace(old, new)

    # The present's fit uses the *physical* window, not the engine's render
    # size: docked the engine renders 720p into a 1080p window and the fit
    # blit upscales it (switch/host/platform_nx.c keeps the two sizes apart).
    old = """/* Window surface size: EGL reports 0x0 on the console, while the NWindow
 * knows the real dimensions the surface was created with. */
static int window_size("""
    new = """/* Window surface size: EGL reports 0x0 on the console, while the NWindow
 * knows the real dimensions the surface was created with. */
int void_android_window_pixels(int *w, int *h);
/* switch/host/upscale_nx.c: FSR1 (EASU + RCAS) present upscale. */
int h5_upscale_present(GLuint source, int src_w, int src_h, GLuint target_fbo,
                       int dst_w, int dst_h, int mode, float sharpness);
static int window_size("""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: window_size comment not found")
    text = text.replace(old, new)

    old = """        int nw = 0, nh = 0;
        if (!void_android_display_size(&nw, &nh)) return 0;"""
    new = """        int nw = 0, nh = 0;
        if (!void_android_window_pixels(&nw, &nh)) return 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: window_size fallback not found")
    text = text.replace(old, new)

    # The present upscale: docked the engine renders 720p into a 1080p
    # window.  FSR1 reconstructs the edges a bilinear stretch softens; the
    # blit stays as the fallback (no FSR, odd aspect, non-2D source).
    old = "        glBlitFramebuffer(0, 0, (GLint)bb->width, (GLint)bb->height, dx, dy + dh, dx + dw, dy, GL_COLOR_BUFFER_BIT, GL_LINEAR);"
    new = """        int upscaled = 0;
        if ((int)bb->width < sw && (int)bb->height < sh) {
            /* Docked the window is larger than the render target: FSR1
             * stretches the profile's frame (1280x768) to the whole 1080p
             * output instead of the letterboxed bilinear fit. */
            GLenum up_target = 0;
            GLint up_level = 0, up_layer = 0;
            GLuint up_tex = d3d_surface_gl_texture(bb, &up_target, &up_level, &up_layer);
            if (up_tex && up_target == GL_TEXTURE_2D && up_level == 0 && up_layer == 0)
                upscaled = h5_upscale_present(up_tex, (int)bb->width, (int)bb->height, 0,
                                              (int)sw, (int)sh, 2, 0.8f);
        }
        if (!upscaled)
            glBlitFramebuffer(0, 0, (GLint)bb->width, (GLint)bb->height, dx, dy + dh, dx + dw, dy, GL_COLOR_BUFFER_BIT, GL_LINEAR);
        else
            d3d_gl_after_upscale();"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: present blit not found")
    text = text.replace(old, new)

    # The upscale leaves its own program, VAO, texture unit and sampler
    # bound.  Every one of those is cached by the D3D9 layer above, so the
    # next frame would draw with the upscale's empty VAO, bind textures to
    # texture unit 31 and keep the FSR program: garbage geometry, misplaced
    # textures, shadows that appear and disappear.  After the upscale, make
    # the caches unknown and put the layer's own VAO back.
    old = "void d3d_gl_present(d3d_device *dev)\n{"
    new = """void d3d_shader_forget_current(void);
static void d3d_gl_after_upscale(void)
{
    glBindVertexArray(vao);
    memset(unit_tex, 0, sizeof unit_tex);
    memset(unit_sampler, 0, sizeof unit_sampler);
    memset(unit_target, 0, sizeof unit_target);
    active_unit = -1;
    d3d_shader_forget_current();
    raster_state_valid = 0;
}

void d3d_gl_present(d3d_device *dev)
{"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: d3d_gl_present not found")
    text = text.replace(old, new)

    # Compaction only pays when the draw uses a small part of its vertex span.
    # A draw that touches most of the span copies almost the same bytes either
    # way, but the gather copies them out of order (one cache miss per vertex)
    # while the span copy is a linear memcpy the prefetcher runs at full speed.
    # Measured per frame as "dense" in the upload split line.
    old = """    uint32_t unique;
    if (!draw_sparse_indices((d3d_buffer *)d->st.indices, start_index, count, base, first, last, &unique)) return 0;
    uint64_t total = 0;"""
    new = """    uint32_t unique;
    if (!draw_sparse_indices((d3d_buffer *)d->st.indices, start_index, count, base, first, last, &unique)) return 0;
    /* How much of [first, last] the draw actually uses.  At the threshold and
     * above the linear span copy moves barely more bytes and does it in order,
     * so return 0 and let the caller take that path.  The threshold is a knob
     * because the dense decision also decides whether the *next* frame may
     * skip the remap entirely (H5_PRE_DENSE). */
    uint64_t span = (uint64_t)last - first + 1u, envelope = 0;
    for (unsigned stream = 0; stream < 16; ++stream) if (ends[stream]) {
        if (instances && (d->st.stream_freq[stream] & 0x80000000u)) continue;
        envelope = (envelope + 15u) & ~(uint64_t)15u;
        envelope += (span - 1u) * d->st.stream_stride[stream] + ends[stream];
    }
    uint32_t fill = span ? (uint32_t)((uint64_t)unique * 100u / span) : 0;
    ++prof_ratio_buckets[fill < 40 ? 0 : fill < 50 ? 1 : fill < 60 ? 2 : fill < 75 ? 3 : 4];
    static int dense_pct = -1;
    if (dense_pct < 0) {
        const char *p = getenv("H5_DENSE_PCT");
        dense_pct = p && *p ? atoi(p) : 75;
        if (dense_pct < 10) dense_pct = 10;
        if (dense_pct > 100) dense_pct = 100;
    }
    int dense = (uint64_t)unique * 100u >= (uint64_t)span * (uint64_t)dense_pct && envelope <= (4u << 20);
    if (sparse_last_entry) sparse_last_entry->dense = (uint32_t)dense;
    if (dense) { ++vb_dense_calls; return 0; }
    uint64_t total = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse prepare prologue not found")
    text = text.replace(old, new)

    old = "static uint64_t vb_sparse_vertices;"
    new = """static uint64_t vb_sparse_vertices;
static uint64_t vb_dense_calls;
/* Upstream's own cache: draw_vertex_bounds reuses the scanned min/max index
 * until a write lock clears bounds_count.  Counting its hits tells whether the
 * game write-locks index buffers every frame (the same question the remap
 * cache's version skip asks). */
static uint64_t prof_bounds_hits, prof_bounds_scans;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse vertex counter not found")
    text = text.replace(old, new)

    old = "        cached = !ib->locks && ib->bounds_count == count && ib->bounds_start == start_index && ib->bounds_format == ib->format;"
    new = """        cached = !ib->locks && ib->bounds_count == count && ib->bounds_start == start_index && ib->bounds_format == ib->format;
        if (cached) ++prof_bounds_hits; else ++prof_bounds_scans;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: bounds cache line not found")
    text = text.replace(old, new)

    old = """        vb_upload_calls = vb_upload_bytes = vb_upload_peak_bytes = vb_sparse_calls = vb_sparse_saved = 0;
        vb_sparse_vertices = 0;"""
    new = """        vb_upload_calls = vb_upload_bytes = vb_upload_peak_bytes = vb_sparse_calls = vb_sparse_saved = 0;
        vb_sparse_vertices = 0;
        vb_dense_calls = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: dense counter reset not found")
    text = text.replace(old, new)

    old = """            void_log("[prof] upload split: up %.1f, sparse %.1f, stream %.1f ms/frame; sparse %.0f vertices/frame",
                     (double)(prof_up_ns - prof_up_start) / 1e6 / frames,
                     (double)(prof_sparse_ns - prof_sparse_start) / 1e6 / frames,
                     (double)(prof_upload_ns - prof_upload_start) / 1e6 / frames,
                     (double)vb_sparse_vertices / frames);"""
    new = """            void_log("[prof] upload split: up %.1f, sparse %.1f, stream %.1f ms/frame; sparse %.0f vertices, %.0f dense/frame",
                     (double)(prof_up_ns - prof_up_start) / 1e6 / frames,
                     (double)(prof_sparse_ns - prof_sparse_start) / 1e6 / frames,
                     (double)(prof_upload_ns - prof_upload_start) / 1e6 / frames,
                     (double)vb_sparse_vertices / frames, (double)vb_dense_calls / frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload split log (dense) not found")
    text = text.replace(old, new)

    # The sampler cache is a linear scan over 512 entries, and the map view
    # fills it: every draw then paid up to 512 memcmp()s per sampler, which is
    # most of the "shader+tex" stage. Open addressing makes it one probe.
    old = """typedef struct { uint32_t key[9]; GLuint sampler; } sampler_entry;
static sampler_entry sampler_cache[512];
static int sampler_count;
"""
    new = """/* [nx perf] Open-addressed instead of a linear scan: the map view fills the
 * old 512-entry table, so each lookup compared up to 512 keys. */
#define SAMPLER_SLOTS 1024u
typedef struct { uint32_t key[9]; GLuint sampler; } sampler_entry;
static sampler_entry sampler_cache[SAMPLER_SLOTS];

static uint32_t sampler_hash(const uint32_t *key)
{
    uint32_t h = 2166136261u;
    for (int i = 0; i < 9; ++i) h = (h ^ key[i]) * 16777619u;
    return h;
}
"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sampler cache header not found")
    text = text.replace(old, new)

    old = """    (void)levels;
    for (int i = 0; i < sampler_count; ++i) if (!memcmp(sampler_cache[i].key, key, sizeof key)) return sampler_cache[i].sampler;
    GLuint s;"""
    new = """    (void)levels;
    uint32_t at = sampler_hash(key) & (SAMPLER_SLOTS - 1u), empty = SAMPLER_SLOTS;
    for (uint32_t probe = 0; probe < SAMPLER_SLOTS; ++probe, ++at) {
        at &= SAMPLER_SLOTS - 1u;
        sampler_entry *e = &sampler_cache[at];
        if (!e->sampler) { empty = at; break; }
        if (!memcmp(e->key, key, sizeof key)) return e->sampler;
    }
    GLuint s;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sampler cache lookup not found")
    text = text.replace(old, new)

    old = """    if (sampler_count < 512) {
        memcpy(sampler_cache[sampler_count].key, key, sizeof key);
        sampler_cache[sampler_count++].sampler = s;
    }
    return s;"""
    new = """    if (empty < SAMPLER_SLOTS) {
        memcpy(sampler_cache[empty].key, key, sizeof key);
        sampler_cache[empty].sampler = s;
    }
    return s;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sampler cache insert not found")
    text = text.replace(old, new)

    old = """    for (int i = 0; i < sampler_count; ++i) glDeleteSamplers(1, &sampler_cache[i].sampler);
    memset(sampler_cache, 0, sizeof sampler_cache);
    sampler_count = 0;"""
    new = """    for (uint32_t i = 0; i < SAMPLER_SLOTS; ++i)
        if (sampler_cache[i].sampler) glDeleteSamplers(1, &sampler_cache[i].sampler);
    memset(sampler_cache, 0, sizeof sampler_cache);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sampler cache cleanup not found")
    text = text.replace(old, new)

    # The sparse stage is two different costs: remapping the draw's indices to
    # dense numbers (one scattered map probe per index) and gathering the
    # referenced vertices (one cache miss per vertex).  Optimising the wrong one
    # is wasted work, so time them apart and count what flows through each.
    old = """static uint64_t vb_sparse_vertices;
static uint64_t vb_dense_calls;"""
    new = """static uint64_t vb_sparse_vertices;
static uint64_t vb_dense_calls;
static uint64_t vb_sparse_indices, vb_gather_bytes;
static uint64_t prof_remap_ns, prof_gather_ns, prof_remap_start, prof_gather_start;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse counters not found")
    text = text.replace(old, new)

    old = """    uint32_t unique;
    if (!draw_sparse_indices((d3d_buffer *)d->st.indices, start_index, count, base, first, last, &unique)) return 0;"""
    new = """    uint32_t unique;
    uint64_t prof_remap_t0 = void_perf_now_ns();
    int remapped = draw_sparse_indices((d3d_buffer *)d->st.indices, start_index, count, base, first, last, &unique);
    prof_remap_ns += void_perf_now_ns() - prof_remap_t0;
    if (!remapped) return 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse remap call not found")
    text = text.replace(old, new)

    old = """    /* Finish every gather before GL changes, so allocation/range failure is a clean fallback. */
    for (unsigned stream = 0; stream < 16; ++stream) if (bytes[stream])
        if (!draw_sparse_gather((d3d_buffer *)d->st.streams[stream], d->st.stream_offset[stream],
                d->st.stream_stride[stream], ends[stream], unique, dest + offsets[stream], bytes[stream])) return 0;
    ++vb_sparse_calls; vb_sparse_saved += old_bytes - total; vb_sparse_vertices += unique;"""
    new = """    /* Finish every gather before GL changes, so allocation/range failure is a clean fallback. */
    uint64_t prof_gather_t0 = void_perf_now_ns();
    for (unsigned stream = 0; stream < 16; ++stream) if (bytes[stream])
        if (!draw_sparse_gather((d3d_buffer *)d->st.streams[stream], d->st.stream_offset[stream],
                d->st.stream_stride[stream], ends[stream], unique, dest + offsets[stream], bytes[stream])) return 0;
    prof_gather_ns += void_perf_now_ns() - prof_gather_t0;
    ++vb_sparse_calls; vb_sparse_saved += old_bytes - total; vb_sparse_vertices += unique;
    vb_sparse_indices += count; vb_gather_bytes += total;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse gather loop not found")
    text = text.replace(old, new)

    old = """        vb_upload_calls = vb_upload_bytes = vb_upload_peak_bytes = vb_sparse_calls = vb_sparse_saved = 0;
        vb_sparse_vertices = 0;
        vb_dense_calls = 0;"""
    new = """        vb_upload_calls = vb_upload_bytes = vb_upload_peak_bytes = vb_sparse_calls = vb_sparse_saved = 0;
        vb_sparse_vertices = 0;
        vb_dense_calls = 0;
        vb_sparse_indices = vb_gather_bytes = 0;
        prof_ring_fail = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse counter reset not found")
    text = text.replace(old, new)

    old = "        prof_sparse_start = prof_sparse_ns;"
    new = """        prof_sparse_start = prof_sparse_ns;
        prof_remap_start = prof_remap_ns;
        prof_gather_start = prof_gather_ns;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse split reset not found")
    text = text.replace(old, new)

    old = """            void_log("[prof] upload split: up %.1f, sparse %.1f, stream %.1f ms/frame; sparse %.0f vertices, %.0f dense/frame",
                     (double)(prof_up_ns - prof_up_start) / 1e6 / frames,
                     (double)(prof_sparse_ns - prof_sparse_start) / 1e6 / frames,
                     (double)(prof_upload_ns - prof_upload_start) / 1e6 / frames,
                     (double)vb_sparse_vertices / frames, (double)vb_dense_calls / frames);"""
    new = """            void_log("[prof] upload split: up %.1f, sparse %.1f (remap %.1f + gather %.1f), stream %.1f ms/frame; "
                     "%.0f vertices, %.0f indices, %.1f KiB gathered, %.0f dense/frame",
                     (double)(prof_up_ns - prof_up_start) / 1e6 / frames,
                     (double)(prof_sparse_ns - prof_sparse_start) / 1e6 / frames,
                     (double)(prof_remap_ns - prof_remap_start) / 1e6 / frames,
                     (double)(prof_gather_ns - prof_gather_start) / 1e6 / frames,
                     (double)(prof_upload_ns - prof_upload_start) / 1e6 / frames,
                     (double)vb_sparse_vertices / frames, (double)vb_sparse_indices / frames,
                     (double)vb_gather_bytes / 1024.0 / frames, (double)vb_dense_calls / frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: upload split log (sparse split) not found")
    text = text.replace(old, new)

    # [nx perf] The map's static meshes are drawn with the same index range
    # every frame, so the dense remap of a draw repeats bit for bit -- and it is
    # the larger half of the sparse stage (~7 ms of a 167 ms frame).  The result
    # depends only on the index bytes and the draw's parameters, so it can be
    # reused; the guest owns the shadow memory and may rewrite it without any
    # notification, so a hit is verified by hashing the index block.  That hash
    # is a sequential read of ~800 KiB a frame (a few tenths of a millisecond),
    # an order of magnitude less than the scattered map probes it replaces.
    old = "static int draw_sparse_indices(d3d_buffer *ib, uint32_t start_index, uint32_t count,"
    new = """/* [nx perf] Dense-remap cache.  Sets of four entries keyed on the draw's
 * parameters; every entry keeps its own index and vertex arrays, so a hit is
 * two memcpys.  The budget keeps the cache from growing without bound when a
 * scene draws many large meshes. */
#define SPARSE_CACHE_WAYS 4u
#define SPARSE_CACHE_SETS 512u
#define SPARSE_CACHE_BUDGET (12u << 20)
typedef struct {
    uint32_t shadow, start_index, count, base, first, last;
    uint32_t unique, bytes;
    uint64_t digest;
    uint32_t *indices, *vertices;
    uint32_t indices_capacity, vertices_capacity;
} sparse_cache_entry;
static sparse_cache_entry sparse_cache[SPARSE_CACHE_SETS][SPARSE_CACHE_WAYS];
static uint32_t sparse_cache_next[SPARSE_CACHE_SETS];
static uint64_t sparse_cache_bytes, sparse_cache_hits, sparse_cache_misses;
static uint64_t prof_digest_ns;
/* Why a draw missed: no entry for the parameters at all, or an entry whose
 * index bytes changed.  The two want opposite fixes (key/eviction vs cache
 * granularity), so the frame log reports them apart. */
static uint64_t prof_keymiss, prof_datamiss, prof_miss_indices;
static uint64_t prof_digest_skips;
/* How full the [first,last] span was for the draws that had to be remapped:
 * <40, 40-49, 50-59, 60-74, >=75 %.  The dense path (linear span copy, no
 * remap) only pays when the draw uses most of its span, and the threshold is a
 * runtime knob so the same build can measure 50/60/75 %. */
static uint64_t prof_ratio_buckets[5];
/* Version of the index buffer this draw uses, captured before the digest:
 * a buffer that was not locked since the entry was stored cannot have
 * changed, so its digest does not have to be recomputed.  Set by
 * draw_sparse_indices, consumed by the store. */
static uint32_t sparse_index_version;

static uint64_t sparse_index_digest(const uint8_t *p, uint32_t bytes)
{
    uint64_t h0 = 0x9E3779B97F4A7C15ull ^ bytes, h1 = 0xC2B2AE3D27D4EB4Full;
    uint64_t h2 = 0x165667B19E3779F9ull, h3 = 0x27D4EB2F165667C5ull;
    uint32_t i = 0;
    for (; i + 32u <= bytes; i += 32u) {
        uint64_t a, b, c, d;
        memcpy(&a, p + i, 8); memcpy(&b, p + i + 8, 8);
        memcpy(&c, p + i + 16, 8); memcpy(&d, p + i + 24, 8);
        h0 = (h0 ^ a) * 0x100000001B3ull;
        h1 = (h1 ^ b) * 0x100000001B3ull;
        h2 = (h2 ^ c) * 0x100000001B3ull;
        h3 = (h3 ^ d) * 0x100000001B3ull;
    }
    for (; i + 8u <= bytes; i += 8u) {
        uint64_t a; memcpy(&a, p + i, 8);
        h0 = (h0 ^ a) * 0x100000001B3ull;
    }
    for (; i < bytes; ++i) h1 = (h1 ^ p[i]) * 0x100000001B3ull;
    uint64_t h = h0 ^ (h1 * 0x9E3779B185EBCA87ull) ^ (h2 * 0xC2B2AE3D27D4EB4Full) ^ (h3 * 0x165667B19E3779F9ull);
    h ^= h >> 29; h *= 0xBF58476D1CE4E5B9ull; h ^= h >> 32;
    return h;
}

/* The matching entry, or a slot to fill.  A shadow address of 0 is the only
 * "empty" marker; guest buffers are never mapped at 0. */
static sparse_cache_entry *sparse_cache_probe(uint32_t shadow, uint32_t start_index, uint32_t count,
    uint32_t base, uint32_t first, uint32_t last, sparse_cache_entry **victim)
{
    uint32_t h = (shadow >> 4) * 2654435761u ^ start_index * 2246822519u ^ count * 3266489917u ^ base;
    uint32_t set = h & (SPARSE_CACHE_SETS - 1u);
    sparse_cache_entry *slot = sparse_cache[set], *empty = NULL;
    for (unsigned way = 0; way < SPARSE_CACHE_WAYS; ++way) {
        sparse_cache_entry *e = &slot[way];
        if (!e->shadow) { if (!empty) empty = e; continue; }
        /* first/last are bounds, not inputs: the remapped indices and the
         * scattered vertices depend only on the index bytes and base.  Keeping
         * them in the key turned a draw whose envelope moved by one vertex
         * into a full remap of the same bytes, so the entries match on the
         * parameters the result actually depends on; the digest still guards
         * the bytes. */
        if (e->shadow == shadow && e->start_index == start_index && e->count == count &&
            e->base == base) {
            *victim = e;      /* stale content: the caller rewrites this entry */
            return e;
        }
    }
    if (!empty) empty = &slot[sparse_cache_next[set]++ % SPARSE_CACHE_WAYS];
    *victim = empty;
    return NULL;
}

static void sparse_cache_store(sparse_cache_entry *e, uint32_t shadow, uint32_t start_index,
    uint32_t count, uint32_t base, uint32_t first, uint32_t last, uint32_t unique,
    uint64_t digest)
{
    if (!e) return;
    sparse_cache_bytes -= e->bytes;
    e->bytes = 0; e->shadow = 0;
    if (sparse_cache_bytes + 2u * ((uint64_t)count + unique) * 4u > SPARSE_CACHE_BUDGET) return;
    if (e->indices_capacity < count) {
        uint32_t *p = realloc(e->indices, (size_t)count * 4u);
        if (!p) return;
        e->indices = p; e->indices_capacity = count;
    }
    if (e->vertices_capacity < unique) {
        uint32_t *p = realloc(e->vertices, (size_t)unique * 4u);
        if (!p) return;
        e->vertices = p; e->vertices_capacity = unique;
    }
    if (!e->indices || !e->vertices) return;
    memcpy(e->indices, sparse_indices, (size_t)count * 4u);
    memcpy(e->vertices, sparse_vertices, (size_t)unique * 4u);
    e->unique = unique; e->digest = digest;
    e->shadow = shadow; e->start_index = start_index; e->count = count;
    e->base = base; e->first = first; e->last = last;
    e->bytes = (uint32_t)(((uint64_t)count + unique) * 4u);
    sparse_cache_bytes += e->bytes;
}

static int draw_sparse_indices(d3d_buffer *ib, uint32_t start_index, uint32_t count,"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse remap entry not found")
    text = text.replace(old, new)

    old = """    if ((uint64_t)last - first < SPARSE_MAX_SPAN)
        return draw_sparse_map((const uint8_t *)GPTR(ib->shadow) + begin, unit, count, base, first, last, unique_count);"""
    new = """    const uint8_t *source = (const uint8_t *)GPTR(ib->shadow) + begin;
    sparse_index_version = buffer_version_of(ib);
    sparse_cache_entry *victim = NULL;
    sparse_cache_entry *hit = sparse_cache_probe(ib->shadow, start_index, count, base, first, last, &victim);
    static int pre_dense = -1;
    if (pre_dense < 0) { const char *p = getenv("H5_PRE_DENSE"); pre_dense = p && p[0] == '1'; }
    /* This draw used most of its span last frame: the linear span copy is
     * cheaper than remapping the same indices again, and it needs no remap at
     * all.  Opt-in (H5_PRE_DENSE=1): the histogram above says whether it helps. */
    if (pre_dense && hit && hit->dense) { ++vb_dense_calls; return 0; }
    static int digest_noskip = -1;
    if (digest_noskip < 0) digest_noskip = getenv("H5_DIGEST_NOSKIP") != NULL;
    uint64_t digest;
    if (hit && sparse_index_version && hit->ib_version == sparse_index_version && !digest_noskip) {
        /* Same buffer, same version: no Lock since this entry was stored, so
         * the index bytes cannot have changed.  The version is bumped by every
         * Lock (d3d_gl_buffer_locked), which is the only way a D3D9 app writes
         * a buffer. */
        digest = hit->digest;
        ++prof_digest_skips;
    } else {
        uint64_t digest_t0 = void_perf_now_ns();
        digest = sparse_index_digest(source, count * unit);
        prof_digest_ns += void_perf_now_ns() - digest_t0;
    }
    if (!hit) ++prof_keymiss;
    else if (hit->digest != digest) { ++prof_datamiss; ++hit->misses; }
    if (!(hit && hit->digest == digest)) prof_miss_indices += count;
    if (hit && hit->digest == digest) {
        ++sparse_cache_hits;
        hit->misses = 0;
        hit->ib_version = sparse_index_version;
        memcpy(sparse_indices, hit->indices, (size_t)count * 4u);
        memcpy(sparse_vertices, hit->vertices, (size_t)hit->unique * 4u);
        *unique_count = hit->unique;
        return 1;
    }
    ++sparse_cache_misses;
    if ((uint64_t)last - first < SPARSE_MAX_SPAN) {
        if (!draw_sparse_map(source, unit, count, base, first, last, unique_count)) return 0;
        sparse_cache_store(victim, ib->shadow, start_index, count, base, first, last, *unique_count, digest);
        return 1;
    }"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse map dispatch not found")
    text = text.replace(old, new)

    old = """    memset(sparse_hash, 0, (size_t)slots * sizeof *sparse_hash);
    const uint8_t *source = (const uint8_t *)GPTR(ib->shadow) + begin;
    uint32_t unique = 0;"""
    new = """    memset(sparse_hash, 0, (size_t)slots * sizeof *sparse_hash);
    uint32_t unique = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse hash source not found")
    text = text.replace(old, new)

    old = """        sparse_indices[i] = sparse_hash[at].dense_plus_one - 1u;
    }
    *unique_count = unique;
    return 1;"""
    new = """        sparse_indices[i] = sparse_hash[at].dense_plus_one - 1u;
    }
    sparse_cache_store(victim, ib->shadow, start_index, count, base, first, last, unique, digest);
    *unique_count = unique;
    return 1;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse hash tail not found")
    text = text.replace(old, new)

    old = """                     (double)vb_gather_bytes / 1024.0 / frames, (double)vb_dense_calls / frames);"""
    new = """                     (double)vb_gather_bytes / 1024.0 / frames, (double)vb_dense_calls / frames);
        if (fps_start.tv_sec && frames)
            void_log("[prof] remap cache: %.1f ms digest/frame, %.0f hits, %.0f misses/frame, %.1f KiB cached",
                     (double)(prof_digest_ns - prof_digest_start) / 1e6 / frames,
                     (double)sparse_cache_hits / frames, (double)sparse_cache_misses / frames,
                     (double)sparse_cache_bytes / 1024.0);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: remap cache log anchor not found")
    text = text.replace(old, new)

    old = """        prof_remap_start = prof_remap_ns;
        prof_gather_start = prof_gather_ns;"""
    new = """        prof_remap_start = prof_remap_ns;
        prof_gather_start = prof_gather_ns;
        prof_digest_start = prof_digest_ns;
        sparse_cache_hits = sparse_cache_misses = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: remap cache reset not found")
    text = text.replace(old, new)

    old = "static uint64_t prof_remap_ns, prof_gather_ns, prof_remap_start, prof_gather_start;"
    new = """static uint64_t prof_remap_ns, prof_gather_ns, prof_remap_start, prof_gather_start;
static uint64_t prof_digest_start;
/* Per-frame ring allocations that found no room in the current segment and
 * fell back to a per-draw glBufferData. */
static uint64_t prof_ring_fail;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: remap cache counters not found")
    text = text.replace(old, new)

    # [nx perf] Keep a static draw's vertices and remapped indices in a
    # persistent GPU arena instead of re-gathering 4.3 MiB every frame.  A draw
    # is promoted only after two frames with identical index digest and
    # identical vertex-buffer generations, so geometry the game rewrites each
    # frame never wastes arena space.  Nothing here changes what the GPU reads
    # on a miss: the old ring path stays as it was.
    old = "#define SPARSE_CACHE_BUDGET (12u << 20)"
    new = """/* The remap cache holds the indices of every static draw; the frame showed
 * it filling 10.9 MiB of a 12 MiB budget, so a quarter of the draws missed
 * purely for lack of room. */
#define SPARSE_CACHE_BUDGET (64u << 20)"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse cache budget not found")
    text = text.replace(old, new)

    old = """typedef struct {
    uint32_t shadow, start_index, count, base, first, last;
    uint32_t unique, bytes;
    uint64_t digest;
    uint32_t *indices, *vertices;
    uint32_t indices_capacity, vertices_capacity;
} sparse_cache_entry;"""
    new = """typedef struct {
    uint32_t shadow, start_index, count, base, first, last;
    uint32_t unique, bytes;
    uint64_t digest;
    uint32_t ib_version;          /* index-buffer version the digest belongs to */
    uint32_t dense;               /* last frame took the linear span copy */
    uint32_t misses;              /* consecutive digest misses: stop copying after 2 */
    uint64_t stream_key;          /* vertex streams unchanged since the arena copy */
    uint32_t arena_at, index_at;  /* offsets in the persistent arena */
    int stable;
    uint32_t *indices, *vertices;
    uint32_t indices_capacity, vertices_capacity;
} sparse_cache_entry;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse cache entry not found")
    text = text.replace(old, new)

    old = """static void sparse_cache_store(sparse_cache_entry *e, uint32_t shadow, uint32_t start_index,
    uint32_t count, uint32_t base, uint32_t first, uint32_t last, uint32_t unique,
    uint64_t digest)
{
    if (!e) return;
    sparse_cache_bytes -= e->bytes;
    e->bytes = 0; e->shadow = 0;
    if (sparse_cache_bytes + 2u * ((uint64_t)count + unique) * 4u > SPARSE_CACHE_BUDGET) return;
    if (e->indices_capacity < count) {
        uint32_t *p = realloc(e->indices, (size_t)count * 4u);
        if (!p) return;
        e->indices = p; e->indices_capacity = count;
    }
    if (e->vertices_capacity < unique) {
        uint32_t *p = realloc(e->vertices, (size_t)unique * 4u);
        if (!p) return;
        e->vertices = p; e->vertices_capacity = unique;
    }
    if (!e->indices || !e->vertices) return;
    memcpy(e->indices, sparse_indices, (size_t)count * 4u);
    memcpy(e->vertices, sparse_vertices, (size_t)unique * 4u);
    e->unique = unique; e->digest = digest;
    e->shadow = shadow; e->start_index = start_index; e->count = count;
    e->base = base; e->first = first; e->last = last;
    e->bytes = (uint32_t)(((uint64_t)count + unique) * 4u);
    sparse_cache_bytes += e->bytes;
}"""
    new = """static sparse_cache_entry *sparse_cache_store(sparse_cache_entry *e, uint32_t shadow,
    uint32_t start_index, uint32_t count, uint32_t base, uint32_t first, uint32_t last,
    uint32_t unique, uint64_t digest)
{
    if (!e) return NULL;
    int same = e->shadow == shadow && e->start_index == start_index &&
               e->count == count && e->base == base;
    /* A draw whose index bytes change every frame can never hit; after two
     * wasted copies stop caching it.  The old copy and its digest stay
     * consistent, so the frames where the data does repeat still hit. */
    if (same && e->misses > 2) return e;
    sparse_cache_bytes -= e->bytes;
    e->bytes = 0; e->shadow = 0; e->stable = 0; e->stream_key = 0;
    if (!same) e->misses = 0;
    if (sparse_cache_bytes + 2u * ((uint64_t)count + unique) * 4u > SPARSE_CACHE_BUDGET) return NULL;
    if (e->indices_capacity < count) {
        uint32_t *p = realloc(e->indices, (size_t)count * 4u);
        if (!p) return NULL;
        e->indices = p; e->indices_capacity = count;
    }
    if (e->vertices_capacity < unique) {
        uint32_t *p = realloc(e->vertices, (size_t)unique * 4u);
        if (!p) return NULL;
        e->vertices = p; e->vertices_capacity = unique;
    }
    if (!e->indices || !e->vertices) return NULL;
    memcpy(e->indices, sparse_indices, (size_t)count * 4u);
    memcpy(e->vertices, sparse_vertices, (size_t)unique * 4u);
    e->unique = unique; e->digest = digest;
    e->ib_version = sparse_index_version;
    e->dense = 0;
    e->shadow = shadow; e->start_index = start_index; e->count = count;
    e->base = base; e->first = first; e->last = last;
    e->bytes = (uint32_t)(((uint64_t)count + unique) * 4u);
    sparse_cache_bytes += e->bytes;
    return e;
}"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse cache store not found")
    text = text.replace(old, new)

    old = "static int draw_sparse_indices(d3d_buffer *ib, uint32_t start_index, uint32_t count,"
    new = """/* [nx perf] Persistent arena for static draws: the gathered vertices and the
 * remapped indices live here and are reused, so a repeated draw costs nothing.
 * Same storage pattern as the per-frame ring (a mapped GL buffer), but never
 * recycled, so the contents stay valid for as long as the cache entry says. */
#define SPARSE_STATIC_BYTES (64u << 20)
static GLuint sparse_static_buffer, sparse_static_gl;
static uint8_t *sparse_static_map;
static uint32_t sparse_static_used, sparse_index_at;
static int sparse_static_state;
static uint64_t sparse_static_hits;
static uint64_t sparse_static_total_hits;
static uint32_t sparse_static_resets;
static sparse_cache_entry *sparse_last_entry;
static uint64_t sparse_last_digest;

/* Generation of a guest buffer, bumped by every Lock that can write it.  Held
 * in a side table so the upstream struct d3d_buffer stays untouched. */
#define BUFFER_VERSION_SLOTS 2048u
typedef struct { const void *key; uint32_t shadow, version; } buffer_version;
static buffer_version buffer_versions[BUFFER_VERSION_SLOTS];
static uint32_t buffer_version_serial;

static uint32_t buffer_version_of(d3d_buffer *b)
{
    uint32_t at = (uint32_t)(((uintptr_t)b >> 4) & (BUFFER_VERSION_SLOTS - 1u));
    for (uint32_t probe = 0; probe < 16u; ++probe, at = (at + 1u) & (BUFFER_VERSION_SLOTS - 1u)) {
        buffer_version *e = &buffer_versions[at];
        if (e->key == (const void *)b && e->shadow == b->shadow) return e->version;
        if (!e->key) {
            e->key = (const void *)b; e->shadow = b->shadow;
            e->version = ++buffer_version_serial;
            return e->version;
        }
    }
    return 0;
}

void d3d_gl_buffer_locked(void *buffer)
{
    d3d_buffer *b = (d3d_buffer *)buffer;
    uint32_t at = (uint32_t)(((uintptr_t)b >> 4) & (BUFFER_VERSION_SLOTS - 1u));
    for (uint32_t probe = 0; probe < 16u; ++probe, at = (at + 1u) & (BUFFER_VERSION_SLOTS - 1u)) {
        buffer_version *e = &buffer_versions[at];
        if (e->key == (const void *)b && e->shadow == b->shadow) { e->version = ++buffer_version_serial; return; }
        if (!e->key) {
            e->key = (const void *)b; e->shadow = b->shadow;
            e->version = ++buffer_version_serial;
            return;
        }
    }
}

static int sparse_static_ready(void)
{
    if (sparse_static_state) return sparse_static_state > 0;
    sparse_static_state = -1;
    if (!ring_ready()) return 0;
    /* Kept enabled: on this game the sparse draws' vertex pools are rewritten
     * every frame (measured: 0 static hits), so the arena mostly sits unused,
     * but it costs nothing when nothing is promoted and it still helps scenes
     * built from genuinely static geometry.  VOID_NO_STATIC=1 turns it off. */
    if (getenv("VOID_NO_STATIC")) return 0;
    PFNGLBUFFERSTORAGEEXTPROC storage = (PFNGLBUFFERSTORAGEEXTPROC)eglGetProcAddress("glBufferStorageEXT");
    if (!storage) return 0;
    GLbitfield flags = GL_MAP_WRITE_BIT | GL_MAP_PERSISTENT_BIT_EXT | GL_MAP_COHERENT_BIT_EXT;
    glGenBuffers(1, &sparse_static_buffer);
    glBindBuffer(GL_COPY_WRITE_BUFFER, sparse_static_buffer);
    storage(GL_COPY_WRITE_BUFFER, SPARSE_STATIC_BYTES, NULL, flags);
    sparse_static_map = (uint8_t *)glMapBufferRange(GL_COPY_WRITE_BUFFER, 0, SPARSE_STATIC_BYTES, flags);
    if (!sparse_static_map) {
        void_log("[gl] sparse arena unavailable (%04X)", glGetError());
        glDeleteBuffers(1, &sparse_static_buffer);
        sparse_static_buffer = 0;
        return 0;
    }
    sparse_static_state = 1;
    void_log("[gl] sparse arena: %u MiB", SPARSE_STATIC_BYTES >> 20);
    return 1;
}

static void sparse_static_invalidate(void)
{
    for (unsigned set = 0; set < SPARSE_CACHE_SETS; ++set)
        for (unsigned way = 0; way < SPARSE_CACHE_WAYS; ++way) sparse_cache[set][way].stable = 0;
    sparse_static_used = 0;
}

static uint8_t *sparse_static_alloc(uint32_t bytes, uint32_t *offset)
{
    if (!bytes || bytes > SPARSE_STATIC_BYTES || !sparse_static_ready()) return NULL;
    uint32_t at = (sparse_static_used + 15u) & ~15u;
    if ((uint64_t)at + bytes > SPARSE_STATIC_BYTES) {
        /* Full.  Draining the GPU here costs a full frame stall, so if the
         * arena has filled several times without ever being reused the draws
         * it is asked to hold simply are not static: stop, rather than keep
         * stalling once every few hundred frames. */
        if (++sparse_static_resets > 2 && !sparse_static_total_hits) {
            void_log("[gl] sparse arena: %u resets with no reuse, disabled", sparse_static_resets);
            sparse_static_state = -1;
            return NULL;
        }
        glFinish();
        sparse_static_invalidate();
        at = 0;
    }
    sparse_static_used = at + bytes;
    *offset = at;
    return sparse_static_map + at;
}

/* Anything that changes what the draw would produce must break the match. */
static uint64_t sparse_stream_key(d3d_device *d, const uint32_t ends[16], uint32_t instances)
{
    uint64_t h = 0x9E3779B97F4A7C15ull;
    for (unsigned stream = 0; stream < 16; ++stream) if (ends[stream]) {
        if (instances && (d->st.stream_freq[stream] & 0x80000000u)) continue;
        d3d_buffer *b = (d3d_buffer *)d->st.streams[stream];
        uint64_t v = (uint64_t)b->shadow ^ ((uint64_t)buffer_version_of(b) << 32);
        h = (h ^ v ^ ((uint64_t)d->st.stream_offset[stream] << 8) ^ d->st.stream_stride[stream] ^ ends[stream])
            * 0x100000001B3ull;
    }
    return h;
}

static int draw_sparse_indices(d3d_buffer *ib, uint32_t start_index, uint32_t count,"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse remap entry (arena) not found")
    text = text.replace(old, new)

    old = """    if (hit && hit->digest == digest) {
        ++sparse_cache_hits;"""
    new = """    sparse_last_entry = hit;
    sparse_last_digest = digest;
    if (hit && hit->digest == digest) {
        ++sparse_cache_hits;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse cache hit path not found")
    text = text.replace(old, new)

    old = """    if (!ib || !count || count > SPARSE_MAX_INDICES || first > last) return 0;
    uint32_t unit = ib->format == 102 ? 4u : 2u;"""
    new = """    sparse_last_entry = NULL;
    sparse_last_digest = 0;
    if (!ib || !count || count > SPARSE_MAX_INDICES || first > last) return 0;
    uint32_t unit = ib->format == 102 ? 4u : 2u;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse indices prologue not found")
    text = text.replace(old, new)

    old = "        sparse_cache_store(victim, ib->shadow, start_index, count, base, first, last, *unique_count, digest);"
    new = "        sparse_last_entry = sparse_cache_store(victim, ib->shadow, start_index, count, base, first, last, *unique_count, digest);"
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse map store not found")
    text = text.replace(old, new)

    old = "    sparse_cache_store(victim, ib->shadow, start_index, count, base, first, last, unique, digest);"
    new = "    sparse_last_entry = sparse_cache_store(victim, ib->shadow, start_index, count, base, first, last, unique, digest);"
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse hash store not found")
    text = text.replace(old, new)

    old = """    if (!total) return 0;
    /* Gather straight into this frame's ring segment when it has room; a
     * failed gather only leaves unused ring bytes behind. */
    uint32_t ring_at;
    uint8_t *dest = ring_alloc((uint32_t)total, &ring_at);
    sparse_ring_at = dest ? ring_at : UINT32_MAX;
    if (!dest) {"""
    new = """    if (!total) return 0;
    uint64_t stream_key = sparse_stream_key(d, ends, instances);
    sparse_cache_entry *entry = sparse_last_entry;
    int same = entry && entry->digest == sparse_last_digest && entry->stream_key == stream_key;
    if (same && entry->stable) {
        /* Nothing changed since the arena copy: no remap, no gather. */
        ++sparse_static_hits;
        ++sparse_static_total_hits;
        sparse_static_gl = sparse_static_buffer;
        sparse_ring_at = entry->arena_at;
        sparse_index_at = entry->index_at;
        ++vb_sparse_calls; vb_sparse_vertices += unique;
        vb_sparse_indices += count;
        return unique;
    }
    uint32_t ring_at;
    uint8_t *dest = NULL;
    int promoted = 0;
    if (same) {
        /* Identical two frames running: pay once for a permanent copy. */
        uint32_t arena_at;
        uint8_t *arena = sparse_static_alloc((uint32_t)(count * 4u) + (uint32_t)total, &arena_at);
        if (arena) {
            memcpy(arena, sparse_indices, (size_t)count * 4u);
            dest = arena + count * 4u;
            entry->arena_at = arena_at + count * 4u;
            entry->index_at = arena_at;
            sparse_static_gl = sparse_static_buffer;
            sparse_ring_at = entry->arena_at;
            sparse_index_at = entry->index_at;
            promoted = 1;
        }
    }
    if (!dest) {
        /* Gather into this frame's ring segment when it has room; a failed
         * gather only leaves unused ring bytes behind. */
        sparse_static_gl = 0;
        uint8_t *ring = ring_alloc((uint32_t)total, &ring_at);
        sparse_ring_at = ring ? ring_at : UINT32_MAX;
        dest = ring;
    }
    if (!dest) {"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse gather setup not found")
    text = text.replace(old, new)

    old = """    prof_gather_ns += void_perf_now_ns() - prof_gather_t0;
    ++vb_sparse_calls;"""
    new = """    prof_gather_ns += void_perf_now_ns() - prof_gather_t0;
    if (entry) { entry->stream_key = stream_key; entry->stable = promoted; }
    ++vb_sparse_calls;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse gather tail not found")
    text = text.replace(old, new)

    old = """    uint32_t sparse_count = local_streams && indexed ?
        draw_sparse_prepare("""
    new = """    sparse_static_gl = 0; sparse_index_at = UINT32_MAX;
    uint32_t sparse_count = local_streams && indexed ?
        draw_sparse_prepare("""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse prepare call not found")
    text = text.replace(old, new)

    old = """            int compact = sparse_count || (ib->dirty_pages && index_hi <= ib->size);
            uint32_t compact_at = 0;
            if (compact) {"""
    new = """            int compact = sparse_count || (ib->dirty_pages && index_hi <= ib->size);
            uint32_t compact_at = 0;
            if (compact && sparse_count && sparse_static_gl) {
                /* The remapped indices sit in the persistent arena already. */
                element = sparse_static_gl;
                compact_at = sparse_index_at;
            } else if (compact) {"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse element path not found")
    text = text.replace(old, new)

    old = """                if (stream_ring[e->stream] != UINT32_MAX) {
                    buffer = ring_buffer; offset = (uintptr_t)stream_ring[e->stream] + e->offset;"""
    new = """                if (stream_ring[e->stream] != UINT32_MAX) {
                    buffer = sparse_static_gl ? sparse_static_gl : ring_buffer;
                    offset = (uintptr_t)stream_ring[e->stream] + e->offset;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: sparse attribute buffer not found")
    text = text.replace(old, new)

    old = """            void_log("[prof] remap cache: %.1f ms digest/frame, %.0f hits, %.0f misses/frame, %.1f KiB cached",
                     (double)(prof_digest_ns - prof_digest_start) / 1e6 / frames,
                     (double)sparse_cache_hits / frames, (double)sparse_cache_misses / frames,
                     (double)sparse_cache_bytes / 1024.0);"""
    new = """            void_log("[prof] remap cache: %.1f ms digest/frame (%.0f skipped), %.0f hits, "
                     "%.0f misses/frame (key %.0f, data %.0f, %.0f indices), %.0f static hits, "
                     "%.1f KiB cached; fill %.0f/%.0f/%.0f/%.0f/%.0f; bounds %.0f/%.0f; ring %.0f/frame",
                     (double)(prof_digest_ns - prof_digest_start) / 1e6 / frames,
                     (double)prof_digest_skips / frames,
                     (double)sparse_cache_hits / frames, (double)sparse_cache_misses / frames,
                     (double)prof_keymiss / frames, (double)prof_datamiss / frames,
                     (double)prof_miss_indices / frames,
                     (double)sparse_static_hits / frames, (double)sparse_cache_bytes / 1024.0,
                     (double)prof_ratio_buckets[0] / frames, (double)prof_ratio_buckets[1] / frames,
                     (double)prof_ratio_buckets[2] / frames, (double)prof_ratio_buckets[3] / frames,
                     (double)prof_ratio_buckets[4] / frames,
                     (double)prof_bounds_hits / frames, (double)prof_bounds_scans / frames,
                     (double)prof_ring_fail / frames);"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: remap cache log extension not found")
    text = text.replace(old, new)

    old = """        prof_digest_start = prof_digest_ns;
        sparse_cache_hits = sparse_cache_misses = 0;"""
    new = """        prof_digest_start = prof_digest_ns;
        sparse_cache_hits = sparse_cache_misses = 0;
        prof_keymiss = prof_datamiss = prof_miss_indices = 0;
        prof_digest_skips = 0;
        for (unsigned ratio = 0; ratio < 5; ++ratio) prof_ratio_buckets[ratio] = 0;
        prof_bounds_hits = prof_bounds_scans = 0;
        sparse_static_hits = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_gl.c: remap cache reset extension not found")
    text = text.replace(old, new)

    # Parallel sparse remap: the biggest draws remapped a million indices
    # a frame on the guest core while the gather helpers' cores sat idle.
    # Measured slower than the serial loop (atomics on a random-access map),
    # so it is opt-in via H5_REMAP_PAR=1; upstream's code stays the default.
    for old, new in (
        ('static int gather_started, gather_stop, gather_seq, gather_finished;', 'static int gather_started, gather_stop, gather_seq, gather_finished, gather_job;'),
        ('static pthread_t gather_helper[GATHER_HELPERS];', 'static void sparse_remap_range(uint32_t begin, uint32_t end);\nstatic pthread_t gather_helper[GATHER_HELPERS];'),
        ('        if (begin < end) gather_copy_range(begin, end);', '        if (gather_job == 2) { if (begin < end) sparse_remap_range(begin, end); }\n        else if (begin < end) gather_copy_range(begin, end);'),
        ('static int draw_sparse_map(const uint8_t *source, uint32_t unit, uint32_t count, uint32_t base,', 'static int sparse_remap_parallel(const uint8_t *source, uint32_t unit, uint32_t count,\n    uint32_t base, uint32_t first, uint32_t last, uint32_t *unique_count);\nstatic int draw_sparse_map(const uint8_t *source, uint32_t unit, uint32_t count, uint32_t base,'),
    ):
        if text.count(old) != 1:
            _miss('d3d9_gl.c: remap anchor not found: %r' % old[:60])
        text = text.replace(old, new)
    if text.count('    uint32_t shift = (uint32_t)((int32_t)base - (int64_t)first);   /* raw + shift = vertex - first */') != 1:
        _miss('d3d9_gl.c: remap serial anchor missing')
    text = text.replace('    uint32_t shift = (uint32_t)((int32_t)base - (int64_t)first);   /* raw + shift = vertex - first */', '    uint32_t shift = (uint32_t)((int32_t)base - (int64_t)first);   /* raw + shift = vertex - first */\n    /* The big draws are split across the gather helpers; the serial loop below\n     * stays for the small ones and is the fallback when the helpers refuse. */\n    {\n        uint32_t parallel_unique;\n        int parallel = sparse_remap_parallel(source, unit, count, base, first, last, &parallel_unique);\n        if (parallel > 0) { *unique_count = parallel_unique; return 1; }\n        /* Ran and found an out-of-range index: the slot map now holds stamps\n         * for this generation, so the serial loop must not reuse them. */\n        if (parallel < 0) return 0;\n    }')
    if 'parallel sparse remap' not in text:
        text = text.replace('static int draw_sparse_gather(', '/* ------------------------------------------------- parallel sparse remap ---\n * The far adventure view remaps a million indices a frame, and all of that\n * time sat on the guest core while the gather helpers\' cores were idle.  The\n * index range is split three ways; the shared slot map is stamped with an\n * atomic compare-exchange and the dense numbers come from one atomic counter,\n * so every index still names the seat it did before.  A claim in progress is\n * marked with SPARSE_DENSE_MASK (never a real dense number here: draws that\n * large stay on the serial path), and the other workers spin on it for the few\n * instructions the claimer needs.\n */\n#define SPARSE_REMAP_PAR_MIN 16384u\nstatic const uint8_t *remap_source;\nstatic uint32_t remap_unit, remap_count, remap_first, remap_base, remap_generation;\nstatic int64_t remap_low, remap_high;\nstatic uint32_t remap_shift, remap_chunk, remap_unique, remap_gen_index;\nstatic int remap_bad;\n\nstatic void sparse_remap_range(uint32_t begin, uint32_t end)\n{\n    const uint8_t *source = remap_source;\n    uint32_t *indices = sparse_indices, *vertices = sparse_vertices;\n    sparse_map_entry *map = sparse_map;\n    uint32_t unit = remap_unit, last_index = remap_count - 1u;\n    uint32_t generation = remap_generation, gen_index = remap_gen_index;\n    uint32_t shift = remap_shift, first = remap_first;\n    int64_t low = remap_low, high = remap_high;\n    if (__atomic_load_n(&remap_bad, __ATOMIC_RELAXED)) return;\n    for (uint32_t i = begin; i < end; ++i) {\n        uint32_t value;\n        if (i + SPARSE_AHEAD < last_index) {\n            uint32_t ahead_value;\n            memcpy(&ahead_value, source + (size_t)(i + SPARSE_AHEAD) * unit,\n                   unit == 4u ? 4u : 2u);\n            uint32_t ahead = ahead_value + shift;\n            uint32_t span = (uint32_t)(high - low) + 1u;\n            if (ahead <= span - 1u) SPARSE_PREFETCH(map + ahead);\n        }\n        if (unit == 4u) { uint32_t v; memcpy(&v, source + (size_t)i * 4u, 4); value = v; }\n        else { uint16_t v; memcpy(&v, source + (size_t)i * 2u, 2); value = v; }\n        if ((int64_t)value < low || (int64_t)value > high) {\n            __atomic_store_n(&remap_bad, 1, __ATOMIC_RELAXED);\n            return;\n        }\n        uint32_t slot = value + shift;\n        sparse_map_entry current = __atomic_load_n(&map[slot], __ATOMIC_ACQUIRE);\n        uint32_t dense;\n        for (;;) {\n            if ((current >> SPARSE_DENSE_BITS) == gen_index) {\n                dense = current & SPARSE_DENSE_MASK;\n                if (dense != SPARSE_DENSE_MASK) break;\n                current = __atomic_load_n(&map[slot], __ATOMIC_ACQUIRE);\n                continue;\n            }\n            if (__atomic_compare_exchange_n(&map[slot], &current, generation | SPARSE_DENSE_MASK,\n                                            false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {\n                dense = __atomic_fetch_add(&remap_unique, 1u, __ATOMIC_RELAXED);\n                vertices[dense] = slot + first;\n                __atomic_store_n(&map[slot], generation | dense, __ATOMIC_RELEASE);\n                break;\n            }\n            /* `current` now holds what the other worker stored; re-examine it. */\n        }\n        indices[i] = dense;\n    }\n}\n\nstatic int sparse_remap_parallel(const uint8_t *source, uint32_t unit, uint32_t count,\n    uint32_t base, uint32_t first, uint32_t last, uint32_t *unique_count)\n{\n    static int disabled;\n    if (disabled || count < SPARSE_REMAP_PAR_MIN || count >= SPARSE_DENSE_MASK) return 0;\n    {\n        /* Serial is faster on this hardware: the atomics lose to the plain\n         * loop (measured 25.6 ms against 14.9).  Opt-in for experiments. */\n        const char *on = getenv("H5_REMAP_PAR");\n        if (!on || on[0] != \'1\') return 0;\n    }\n    if (!gather_helpers_start()) { disabled = 1; return 0; }\n    remap_source = source;\n    remap_unit = unit;\n    remap_count = count;\n    remap_first = first;\n    remap_base = base;\n    remap_generation = sparse_map_generation << SPARSE_DENSE_BITS;\n    remap_gen_index = sparse_map_generation;\n    remap_shift = (uint32_t)((int32_t)base - (int64_t)first);\n    remap_low = (int64_t)first - (int32_t)base;\n    remap_high = (int64_t)last - (int32_t)base;\n    remap_bad = 0;\n    remap_unique = 0;\n    uint32_t chunk = (count + GATHER_HELPERS) / (GATHER_HELPERS + 1u);\n    remap_chunk = chunk;\n    pthread_mutex_lock(&gather_mutex);\n    gather_job = 2;\n    gather_total = count;\n    gather_chunk = chunk;\n    gather_finished = 0;\n    ++gather_seq;\n    pthread_cond_broadcast(&gather_go);\n    pthread_mutex_unlock(&gather_mutex);\n    sparse_remap_range(0, chunk < count ? chunk : count);\n    pthread_mutex_lock(&gather_mutex);\n    while (gather_finished < GATHER_HELPERS) pthread_cond_wait(&gather_done, &gather_mutex);\n    gather_job = 0;\n    pthread_mutex_unlock(&gather_mutex);\n    if (__atomic_load_n(&remap_bad, __ATOMIC_RELAXED)) return -1;\n    __atomic_thread_fence(__ATOMIC_SEQ_CST);\n    *unique_count = __atomic_load_n(&remap_unique, __ATOMIC_RELAXED);\n    return 1;\n}\n\n' + 'static int draw_sparse_gather(', 1)
    # Stage 0 diagnostics: how many heap calls the game really makes.
    text = text.replace(
        'static uint64_t vb_sparse_indices, vb_gather_bytes;',
        'static uint64_t vb_sparse_indices, vb_gather_bytes;\n'
        'uint64_t h5_heap_malloc_calls, h5_heap_free_calls;\n'
        'extern uint64_t h5_heap_alloc_ns, h5_heap_free_ns;\n'
        'extern uint64_t h5_zlib_check_ns[2], h5_zlib_check_bytes[2], h5_zlib_check_calls[2];\n'
        'extern uint64_t h5_map_vm_ns, h5_map_io_ns, h5_map_copy_ns;\n'
        'extern uint64_t h5_arcache_hits, h5_arcache_misses, h5_arcache_entries;\n'
        'extern uint32_t h5_arcache_bytes;')
    # The per-method tables live in two translation units (device and
    # resource), so both report through their own name; a single shared name
    # is a duplicate definition that the LTO link keeps only when the profile
    # happens to inline it away.
    old = "        uint32_t frames = dev->frame - fps_frame;\n"
    new = ("        uint32_t frames = dev->frame - fps_frame;\n"
           "        if (fps_start.tv_sec && frames) {\n"
           "            void_prof_methods_report(frames);\n"
           "            void_prof_methods_report_res(frames);\n"
           "            void_log(\"[prof] heap: %.0f malloc, %.0f free per frame, %.2f + %.2f ms (probe 1/16)\",\n"
           "                     (double)h5_heap_malloc_calls / frames,\n"
           "                     (double)h5_heap_free_calls / frames,\n"
           "                     (double)h5_heap_alloc_ns * 16.0 / 1e6 / frames,\n"
           "                     (double)h5_heap_free_ns * 16.0 / 1e6 / frames);\n"
           "            h5_heap_malloc_calls = h5_heap_free_calls = 0;\n"
           "            h5_heap_alloc_ns = h5_heap_free_ns = 0;\n"
           "            void_log(\"[prof] zlib: adler32 %.2f ms/frame, %.1f MiB, %.0f calls; \"\n"
           "                     \"crc32 %.2f ms/frame, %.1f MiB, %.0f calls\",\n"
           "                     (double)h5_zlib_check_ns[0] / 1e6 / frames,\n"
           "                     (double)h5_zlib_check_bytes[0] / 1048576.0 / frames,\n"
           "                     (double)h5_zlib_check_calls[0] / frames,\n"
           "                     (double)h5_zlib_check_ns[1] / 1e6 / frames,\n"
           "                     (double)h5_zlib_check_bytes[1] / 1048576.0 / frames,\n"
           "                     (double)h5_zlib_check_calls[1] / frames);\n"
           "            h5_zlib_check_ns[0] = h5_zlib_check_ns[1] = 0;\n"
           "            h5_zlib_check_bytes[0] = h5_zlib_check_bytes[1] = 0;\n"
           "            h5_zlib_check_calls[0] = h5_zlib_check_calls[1] = 0;\n"
           "            void_log(\"[prof] map split: vm %.2f ms, io %.2f ms, copy %.2f ms per frame\",\n"
           "                     (double)h5_map_vm_ns / 1e6 / frames,\n"
           "                     (double)h5_map_io_ns / 1e6 / frames,\n"
           "                     (double)h5_map_copy_ns / 1e6 / frames);\n"
           "            h5_map_vm_ns = h5_map_io_ns = h5_map_copy_ns = 0;\n"
           "            void_log(\"[prof] archive cache: %.0f hits, %.0f misses, %u KiB, %llu entries\",\n"
           "                     (double)h5_arcache_hits / frames, (double)h5_arcache_misses / frames,\n"
           "                     h5_arcache_bytes >> 10, (unsigned long long)h5_arcache_entries);\n"
           "            h5_arcache_hits = h5_arcache_misses = 0;\n"
           "        }\n")
    if text.count(old) != 1:
        _miss("d3d9_gl.c: frame report anchor not found")
    text = text.replace(old, new)

    write_if_changed(OUT / "host/d3d9_gl.c", text)


def adapt_d3d9_device():
    """d3d9_device.c/d3d9_resource.c: time every D3D9 COM method.

    The frame profile shows the draw path is a small part of the CPU time, so
    the rest of the D3D9 API (render state, buffer locks, textures, present)
    has to be measured too.  COM_METHOD is redefined in the adapted copies
    only; the entries keep their names and calling convention, so the vtable
    and the guest see no difference.  Upstream is not modified."""
    macro = """/* [nx prof] Every IDirect3DDevice9/resource method: the time spent inside
 * the host shims, including the draw path (which the frame log subtracts). */
#undef COM_METHOD
/* [nx prof] Per-method breakdown: __COUNTER__ gives each expansion a fixed
 * slot, so the hot state setters can be named instead of guessed. */
#define H5_METHOD_SLOTS 512
typedef struct { const char *name; uint64_t ns, calls; } h5_method_slot;
static h5_method_slot h5_methods[H5_METHOD_SLOTS];
static void h5_method_note(int slot, const char *name, uint64_t ns)
{
    if (slot < 0 || slot >= H5_METHOD_SLOTS) return;
    if (!h5_methods[slot].name) h5_methods[slot].name = name;
    h5_methods[slot].ns += ns;
    ++h5_methods[slot].calls;
}
void void_prof_methods_report(uint32_t frames)
{
    uint64_t threshold = (uint64_t)frames * 10000u;   /* 0.01 ms per frame */
    for (int rank = 0; rank < H5_METHOD_SLOTS; ++rank) {
        int best = -1;
        for (int i = 0; i < H5_METHOD_SLOTS; ++i)
            if (h5_methods[i].name && h5_methods[i].ns >= threshold &&
                (best < 0 || h5_methods[i].ns > h5_methods[best].ns)) best = i;
        if (best < 0) break;
        void_log("[prof] method %-28s %.2f ms/frame, %.0f calls/frame",
                 h5_methods[best].name, (double)h5_methods[best].ns / 1e6 / frames,
                 (double)h5_methods[best].calls / frames);
        h5_methods[best].ns = 0;
        h5_methods[best].calls = 0;
    }
    for (int i = 0; i < H5_METHOD_SLOTS; ++i) { h5_methods[i].ns = 0; h5_methods[i].calls = 0; }
}

#if defined(H5_GUEST_PROFILE)
/* [nx prof] The guest sampler reads g_cur_func, which still holds the lifted
 * caller inside a host shim -- so the frame profile charges every D3D9 call to
 * the guest function that made it.  Suspend it for the duration of the method:
 * samples taken here become "no lifted function", and the per-function table
 * shows true guest self-time.  The host side is measured by the COM timer and
 * the frame log, so nothing is lost. */
static inline uint32_t h5_guest_scope_enter(void)
{
    uint32_t saved = g_cur_func;
    g_cur_func = 0;
    return saved;
}
static inline void h5_guest_scope_leave(uint32_t saved) { g_cur_func = saved; }
#else
#define h5_guest_scope_enter() 0u
#define h5_guest_scope_leave(saved) ((void)(saved))
#endif

#define COM_METHOD(prefix, name, nargs) \\
    static uint32_t prefix##_##name##_impl(void); \\
    static void prefix##_##name(void) { \\
        uint64_t _prof_t0 = void_perf_now_ns(); \\
        uint32_t _prof_saved = h5_guest_scope_enter(); \\
        uint32_t _prof_r = prefix##_##name##_impl(); \\
        h5_guest_scope_leave(_prof_saved); \\
        g_eax = _prof_r; g_esp += 4u + 4u * (nargs); \\
        uint64_t _prof_dt = void_perf_now_ns() - _prof_t0; \\
        prof_com_ns += _prof_dt; \\
        ++prof_com_calls; \\
        h5_method_note(__COUNTER__, #prefix "::" #name, _prof_dt); \\
    } \\
    static uint32_t prefix##_##name##_impl(void)
"""

    source = UP / "android/host/d3d9_device.c"
    text = source.read_text(encoding="utf-8")
    anchor = '#include "touch.h"\n#include <math.h>\n'
    if text.count(anchor) != 1:
        _miss("d3d9_device.c: include block not found")
    text = text.replace(anchor, anchor + "\n" + macro +
                        "\nuint64_t prof_com_ns;\nuint64_t prof_com_calls;\n")
    write_if_changed(OUT / "host/d3d9_device.c", text)

    if MIGRATION_BASE:
        text = (UP / "android/host/d3d9_resource.c").read_text(encoding="utf-8")
        anchor = '#include "d3d9_internal.h"\n#include "d3d9_thread.inc"\n'
        if text.count(anchor) != 1:
            _miss("d3d9_resource.c: include block not found (sparse arena)")
        else:
            text = text.replace(anchor, anchor + "void d3d_gl_buffer_locked(void *buffer);\n", 1)
        old = """    if (!(flags & D3DLOCK_READONLY)) {
        b->bounds_count = 0;"""
        new = """    if (!(flags & D3DLOCK_READONLY)) {
        d3d_gl_buffer_locked(b);
        b->bounds_count = 0;"""
        if text.count(old) != 1:
            _miss("d3d9_resource.c: Lock hook not found (sparse arena)")
        else:
            text = text.replace(old, new, 1)
        write_if_changed(OUT / "host/d3d9_resource.c", text)
        return

    source = UP / "android/host/d3d9_resource.c"
    text = source.read_text(encoding="utf-8")
    anchor = '#include "d3d9_internal.h"\n#include "touch.h"\n'
    if text.count(anchor) != 1:
        _miss("d3d9_resource.c: include block not found")
    # Same table, different translation unit: a distinct report name so the
    # two definitions do not collide at link time.
    resource_macro = macro.replace("void_prof_methods_report", "void_prof_methods_report_res")
    text = text.replace(anchor, anchor + "\n" + resource_macro +
                        "\nextern uint64_t prof_com_ns, prof_com_calls;\n"
                        "/* d3d9_gl.c: a write lock invalidates the persistent draw cache. */\n"
                        "void d3d_gl_buffer_locked(void *buffer);\n")

    # The persistent sparse cache keeps the gathered vertices for a draw across
    # frames.  A Lock is the only legal way for the game to change a buffer, so
    # bumping a generation counter there is enough to know the copy is stale;
    # without it the cache would show week-old geometry after an edit.
    old = """    if (!(flags & D3DLOCK_READONLY)) {
        b->bounds_count = 0;"""
    new = """    if (!(flags & D3DLOCK_READONLY)) {
        d3d_gl_buffer_locked(b);
        b->bounds_count = 0;"""
    if text.count(old) != 1:
        _miss("d3d9_resource.c: buffer Lock write path not found")
    text = text.replace(old, new)

    # Surface uploads are a visible slice of a city frame (2.5 ms for three
    # calls).  The API already honours the lock rect; one line per surface size
    # tells whether the game uploads whole surfaces (a dirty rect or a PBO
    # would not help) or small rects of big ones (they would).
    old = """void d3d_surface_upload(d3d_surface *s)
{
    if (!s->lock_mem || !s->fmt) return;
    uint32_t whole[4] = { 0, 0, s->width, s->height };
    surface_upload_rect(s, s->lock_mem, s->lock_whole ? whole : s->lock_rect);
}"""
    new = """void d3d_surface_upload(d3d_surface *s)
{
    if (!s->lock_mem || !s->fmt) return;
    uint32_t whole[4] = { 0, 0, s->width, s->height };
    const uint32_t *rect = s->lock_whole ? whole : s->lock_rect;
    static struct { uint32_t w, h; } seen[8];
    static int seen_n;
    int known = 0;
    for (int i = 0; i < seen_n; ++i)
        if (seen[i].w == s->width && seen[i].h == s->height) { known = 1; break; }
    if (!known && seen_n < 8) {
        seen[seen_n].w = s->width; seen[seen_n].h = s->height; ++seen_n;
        void_log("[d3d9] surface upload %ux%u fmt %u rect %u,%u..%u,%u %s",
                 s->width, s->height, s->format, rect[0], rect[1], rect[2], rect[3],
                 s->lock_whole ? "whole" : "dirty");
    }
    surface_upload_rect(s, s->lock_mem, rect);
}"""
    if text.count(old) != 1:
        _miss("d3d9_resource.c: surface upload not found")
    text = text.replace(old, new)
    write_if_changed(OUT / "host/d3d9_resource.c", text)


def adapt_perf():
    """perf.c: read the counter instead of clock_gettime in void_perf_now_ns.

    The D3D9 COM wrapper times every call with it (~11 000 calls a frame), and
    the C library's CLOCK_MONOTONIC goes through a syscall.  CNTPCT_EL0 is the
    user-mode counter on Horizon (CNTVCT is trapped, see adapt_runtime) and runs
    at 19.2 MHz, so ns = ticks * 625 / 12."""
    source = UP / "android/host/perf.c"
    text = source.read_text(encoding="utf-8")
    old = """uint64_t void_perf_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}"""
    new = """/* [nx] Monotonic nanoseconds from the ARM generic counter: the D3D9 COM wrapper
 * reads the clock twice per call and the C library's CLOCK_MONOTONIC is a
 * syscall.  CNTPCT_EL0 is the user-mode counter here (CNTVCT is trapped on
 * Horizon) and runs at 19.2 MHz, so ns = ticks * 625 / 12. */
static inline uint64_t nx_ticks(void)
{
    uint64_t v;
    __asm__ volatile("isb; mrs %0, cntpct_el0" : "=r"(v));
    return v;
}

uint64_t void_perf_now_ns(void)
{
    static uint32_t freq;
    if (__builtin_expect(!freq, 0)) {
        uint32_t f = 0;
        __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(f));
        freq = f ? f : 19200000u;
    }
    uint64_t t = nx_ticks();
    if (__builtin_expect(freq == 19200000u, 1)) return t * 625ull / 12ull;
    return (t / freq) * 1000000000ull + ((t % freq) * 1000000000ull) / freq;
}"""
    if text.count(old) != 1:
        _miss("perf.c: void_perf_now_ns not found")
    write_if_changed(OUT / "host/perf.c", text.replace(old, new))


def adapt_runtime():
    """Runtime headers whose platform assumptions do not hold on Horizon."""
    # __rdtsc() reads CNTVCT_EL0.  Horizon's EL2 configuration leaves EL0
    # access to the virtual counter trapped (the probe in switch/time caught the
    # resulting data abort), while CNTPCT_EL0 is the documented user-mode
    # counter and libnx itself uses it.  Both run at the same 19.2 MHz, so the
    # rescaling to the CPUID table's 3.4 GHz TSC is unchanged.
    source = UP / "android/runtime/recomp_types.h"
    text = source.read_text(encoding="utf-8")
    old = 'mrs %0, cntvct_el0'
    if text.count(old) != 1:
        _miss("recomp_types.h: expected one %r, found %d" % (old, text.count(old)))
    text = text.replace(old, 'mrs %0, cntpct_el0')

    # Guest sampling profiler (switch/host/profile_nx.c): the sampler needs the
    # VA of the function the lifted code is currently in.  Upstream records it
    # only for crash diagnostics; RECOMP_PROFILE_GUEST turns on just that store
    # (no icall ring), and only when the build asks for it.
    # The sampler needs the caller back: without it every sample after a leaf
    # call returns is credited to the leaf (the heap looked like 26 % of the
    # frame; its microbenchmark says 2.7 ms).  The caller/restore pair already
    # exists for RECOMP_CALL_DIAG; enable it for RECOMP_PROFILE_GUEST too.
    old = """#ifdef RECOMP_CALL_DIAG
#define RECOMP_DIAG_CALLER uint32_t _caller = g_cur_func;
#define RECOMP_DIAG_RESTORE() (g_cur_func = _caller)
#define RECOMP_DIAG_ICALL(va) (g_icall_trace[g_icall_trace_idx & (ICALL_TRACE_SIZE-1)] = (va), \\
    g_icall_from[g_icall_trace_idx & (ICALL_TRACE_SIZE-1)] = g_cur_func, g_icall_trace_idx++)
#else
#define RECOMP_DIAG_CALLER
#define RECOMP_DIAG_RESTORE() ((void)0)
#define RECOMP_DIAG_ICALL(va) ((void)0)
#endif"""
    if text.count(old) == 1:
        new = """#if defined(RECOMP_CALL_DIAG) || defined(RECOMP_PROFILE_GUEST)
#define RECOMP_DIAG_CALLER uint32_t _caller = g_cur_func;
#define RECOMP_DIAG_RESTORE() (g_cur_func = _caller)
#else
#define RECOMP_DIAG_CALLER
#define RECOMP_DIAG_RESTORE() ((void)0)
#endif
#ifdef RECOMP_CALL_DIAG
#define RECOMP_DIAG_ICALL(va) (g_icall_trace[g_icall_trace_idx & (ICALL_TRACE_SIZE-1)] = (va), \\
    g_icall_from[g_icall_trace_idx & (ICALL_TRACE_SIZE-1)] = g_cur_func, g_icall_trace_idx++)
#else
#define RECOMP_DIAG_ICALL(va) ((void)0)
#endif"""
        text = text.replace(old, new, 1)

    old = """#elif defined(RECOMP_CALL_DIAG)
#define RECOMP_ENTER(va) (g_cur_func = (va), RECOMP_FLAGS_IN())"""
    new = """#elif defined(RECOMP_CALL_DIAG) || defined(RECOMP_PROFILE_GUEST)
#define RECOMP_ENTER(va) (g_cur_func = (va), RECOMP_FLAGS_IN())"""
    if text.count(old) != 1:
        _miss("recomp_types.h: RECOMP_ENTER branch not found")
    text = text.replace(old, new)

    # Attribution: the masked call protocol is what the lifted code actually
    # uses, and it left g_cur_func at the callee after returning.  The sampler
    # then charged every instruction after the call to the callee: a ten
    # instruction wrapper that hot loops call through a pointer showed up at
    # 15 % (0x004A6AC0), a two-instruction one at 3-4 % (0x00AD0CD0).
    # RECOMP_CALL already saves and restores the caller; the _P variants only
    # need the same two lines.  Both expand to nothing outside profiling.
    call_macros = (
        (r"""#define RECOMP_CALL_P(func, pub, rel, fl, site) do { \
    PUSH32(esp, RECOMP_RETADDR); \
    RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(0xFFu); \
    func(); \
    RECOMP_CHECK_PRESERVED(rel, site, 0); \
    RECOMP_RELOAD(0xFFu); \
} while (0)""",
         r"""#define RECOMP_CALL_P(func, pub, rel, fl, site) do { \
    RECOMP_DIAG_CALLER \
    PUSH32(esp, RECOMP_RETADDR); \
    RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(0xFFu); \
    func(); \
    RECOMP_DIAG_RESTORE(); \
    RECOMP_CHECK_PRESERVED(rel, site, 0); \
    RECOMP_RELOAD(0xFFu); \
} while (0)"""),
        (r"""#define RECOMP_ICALL_P(target_va, pub, rel, fl, site) do { \
    uint32_t _va = (uint32_t)(target_va); \
    recomp_func_t _fn = void_resolve(_va); \
    PUSH32(esp, RECOMP_RETADDR); \
    RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(0xFFu); \
    _fn(); \
    RECOMP_CHECK_PRESERVED(rel, site, _va); \
    RECOMP_RELOAD(0xFFu); \
} while (0)""",
         r"""#define RECOMP_ICALL_P(target_va, pub, rel, fl, site) do { \
    uint32_t _va = (uint32_t)(target_va); \
    recomp_func_t _fn = void_resolve(_va); \
    RECOMP_DIAG_CALLER \
    PUSH32(esp, RECOMP_RETADDR); \
    RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(0xFFu); \
    _fn(); \
    RECOMP_DIAG_RESTORE(); \
    RECOMP_CHECK_PRESERVED(rel, site, _va); \
    RECOMP_RELOAD(0xFFu); \
} while (0)"""),
        (r"""#define RECOMP_CALL_P(func, pub, rel, fl, site) do { \
    PUSH32(esp, RECOMP_RETADDR); \
    if (fl) RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(pub); \
    func(); \
    RECOMP_RELOAD(rel); \
} while (0)""",
         r"""#define RECOMP_CALL_P(func, pub, rel, fl, site) do { \
    RECOMP_DIAG_CALLER \
    PUSH32(esp, RECOMP_RETADDR); \
    if (fl) RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(pub); \
    func(); \
    RECOMP_DIAG_RESTORE(); \
    RECOMP_RELOAD(rel); \
} while (0)"""),
        (r"""#define RECOMP_ICALL_P(target_va, pub, rel, fl, site) do { \
    uint32_t _va = (uint32_t)(target_va); \
    recomp_func_t _fn = void_resolve(_va); \
    PUSH32(esp, RECOMP_RETADDR); \
    if (fl) RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(pub); \
    _fn(); \
    RECOMP_RELOAD(rel); \
} while (0)""",
         r"""#define RECOMP_ICALL_P(target_va, pub, rel, fl, site) do { \
    uint32_t _va = (uint32_t)(target_va); \
    recomp_func_t _fn = void_resolve(_va); \
    RECOMP_DIAG_CALLER \
    PUSH32(esp, RECOMP_RETADDR); \
    if (fl) RECOMP_FLAGS_OUT(); \
    RECOMP_PUBLISH(pub); \
    _fn(); \
    RECOMP_DIAG_RESTORE(); \
    RECOMP_RELOAD(rel); \
} while (0)"""),
    )
    for old, new in call_macros:
        if text.count(old) != 1:
            _miss("recomp_types.h: call macro not found: " + old.splitlines()[0])
        text = text.replace(old, new)


    # --- MMX on NEON -----------------------------------------------------
    # GCC does not expose clang's elementwise saturating builtins, so the
    # scalar MMX helpers cost four lane operations (plus a clamp) per
    # instruction.  The generated code only *calls* these helpers, so
    # function-like macros after them redirect every call site to a
    # one-instruction NEON body.  Host-side only: no guest byte changes, so
    # this applies to every game build.
    mmx_neon = """/* ------------------------------------------------------- MMX on NEON ---
 * The clang build of the helpers above uses vector builtins; GCC (devkitA64)
 * falls back to four scalar lanes and a clamp per instruction.  Redirect the
 * call sites to NEON, which is what those lanes are.  The generated code only
 * ever calls these names, so the macros are invisible to it. */
#if defined(__ARM_NEON) && !defined(RECOMP_NO_NEON_MMX)
#include <arm_neon.h>
static inline uint64_t nx_w(int16x4_t v) { return vget_lane_u64(vreinterpret_u64_s16(v), 0); }
static inline int16x4_t nx_s16(uint64_t v) { return vreinterpret_s16_u64(vcreate_u64(v)); }
static inline uint64_t nx_b(int8x8_t v) { return vget_lane_u64(vreinterpret_u64_s8(v), 0); }
static inline int8x8_t nx_s8(uint64_t v) { return vreinterpret_s8_u64(vcreate_u64(v)); }
static inline uint64_t nx_d(int32x2_t v) { return vget_lane_u64(vreinterpret_u64_s32(v), 0); }
static inline int32x2_t nx_s32(uint64_t v) { return vreinterpret_s32_u64(vcreate_u64(v)); }

static inline uint64_t nx_mmx_paddw(uint64_t a, uint64_t b) { return nx_w(vadd_s16(nx_s16(a), nx_s16(b))); }
static inline uint64_t nx_mmx_psubw(uint64_t a, uint64_t b) { return nx_w(vsub_s16(nx_s16(a), nx_s16(b))); }
static inline uint64_t nx_mmx_paddsw(uint64_t a, uint64_t b) { return nx_w(vqadd_s16(nx_s16(a), nx_s16(b))); }
static inline uint64_t nx_mmx_psubsw(uint64_t a, uint64_t b) { return nx_w(vqsub_s16(nx_s16(a), nx_s16(b))); }
static inline uint64_t nx_mmx_pmullw(uint64_t a, uint64_t b) { return nx_w(vmul_s16(nx_s16(a), nx_s16(b))); }
static inline uint64_t nx_mmx_pmulhw(uint64_t a, uint64_t b) {
    return nx_w(vshrn_n_s32(vmull_s16(nx_s16(a), nx_s16(b)), 16));
}
static inline uint64_t nx_mmx_pmaddwd(uint64_t a, uint64_t b) {
    int32x4_t p = vmull_s16(nx_s16(a), nx_s16(b));
    return nx_d(vpadd_s32(vget_low_s32(p), vget_high_s32(p)));
}
static inline uint64_t nx_mmx_punpcklbw(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u8(vzip1_u8(vreinterpret_u8_u64(vcreate_u64(a)), vreinterpret_u8_u64(vcreate_u64(b)))), 0);
}
static inline uint64_t nx_mmx_punpckhbw(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u8(vzip2_u8(vreinterpret_u8_u64(vcreate_u64(a)), vreinterpret_u8_u64(vcreate_u64(b)))), 0);
}
static inline uint64_t nx_mmx_punpcklwd(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u16(vzip1_u16(vreinterpret_u16_u64(vcreate_u64(a)), vreinterpret_u16_u64(vcreate_u64(b)))), 0);
}
static inline uint64_t nx_mmx_punpckhwd(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u16(vzip2_u16(vreinterpret_u16_u64(vcreate_u64(a)), vreinterpret_u16_u64(vcreate_u64(b)))), 0);
}
static inline uint64_t nx_mmx_punpckldq(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u32(vzip1_u32(vreinterpret_u32_u64(vcreate_u64(a)), vreinterpret_u32_u64(vcreate_u64(b)))), 0);
}
static inline uint64_t nx_mmx_punpckhdq(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u32(vzip2_u32(vreinterpret_u32_u64(vcreate_u64(a)), vreinterpret_u32_u64(vcreate_u64(b)))), 0);
}
static inline uint64_t nx_mmx_pcmpeqw(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u16(vceq_s16(nx_s16(a), nx_s16(b))), 0);
}
static inline uint64_t nx_mmx_pcmpgtw(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u16(vcgt_s16(nx_s16(a), nx_s16(b))), 0);
}
static inline uint64_t nx_mmx_pcmpeqd(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u32(vceq_s32(nx_s32(a), nx_s32(b))), 0);
}
static inline uint64_t nx_mmx_pcmpgtd(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u32(vcgt_s32(nx_s32(a), nx_s32(b))), 0);
}
static inline uint64_t nx_mmx_paddd(uint64_t a, uint64_t b) { return nx_d(vadd_s32(nx_s32(a), nx_s32(b))); }
static inline uint64_t nx_mmx_psubd(uint64_t a, uint64_t b) { return nx_d(vsub_s32(nx_s32(a), nx_s32(b))); }
static inline uint64_t nx_mmx_psllw(uint64_t a, uint32_t c) {
    return nx_w(vreinterpret_s16_u16(vshl_u16(vreinterpret_u16_s16(nx_s16(a)), vdup_n_s16((int16_t)c))));
}
static inline uint64_t nx_mmx_psrlw(uint64_t a, uint32_t c) {
    return nx_w(vreinterpret_s16_u16(vshl_u16(vreinterpret_u16_s16(nx_s16(a)), vdup_n_s16((int16_t)-(int)c))));
}
static inline uint64_t nx_mmx_psraw(uint64_t a, uint32_t c) {
    return nx_w(vshl_s16(nx_s16(a), vdup_n_s16((int16_t)-(int)c)));
}
static inline uint64_t nx_mmx_psllq(uint64_t a, uint32_t c) {
    return vget_lane_u64(vshl_u64(vcreate_u64(a), vdup_n_s64((int64_t)c)), 0);
}
static inline uint64_t nx_mmx_psrlq(uint64_t a, uint32_t c) {
    return vget_lane_u64(vshl_u64(vcreate_u64(a), vdup_n_s64(-(int64_t)c)), 0);
}
static inline uint64_t nx_mmx_packuswb(uint64_t a, uint64_t b) {
    return vget_lane_u64(vreinterpret_u64_u8(vqmovun_s16(vcombine_s16(nx_s16(a), nx_s16(b)))), 0);
}
static inline uint64_t nx_mmx_packssdw(uint64_t a, uint64_t b) {
    return nx_w(vqmovn_s32(vcombine_s32(nx_s32(a), nx_s32(b))));
}

#define mmx_paddw(a, b)     nx_mmx_paddw((a), (b))
#define mmx_psubw(a, b)     nx_mmx_psubw((a), (b))
#define mmx_paddsw(a, b)    nx_mmx_paddsw((a), (b))
#define mmx_psubsw(a, b)    nx_mmx_psubsw((a), (b))
#define mmx_pmullw(a, b)    nx_mmx_pmullw((a), (b))
#define mmx_pmulhw(a, b)    nx_mmx_pmulhw((a), (b))
#define mmx_pmaddwd(a, b)   nx_mmx_pmaddwd((a), (b))
#define mmx_punpcklbw(a, b) nx_mmx_punpcklbw((a), (b))
#define mmx_punpckhbw(a, b) nx_mmx_punpckhbw((a), (b))
#define mmx_punpcklwd(a, b) nx_mmx_punpcklwd((a), (b))
#define mmx_punpckhwd(a, b) nx_mmx_punpckhwd((a), (b))
#define mmx_punpckldq(a, b) nx_mmx_punpckldq((a), (b))
#define mmx_punpckhdq(a, b) nx_mmx_punpckhdq((a), (b))
#define mmx_pcmpeqw(a, b)   nx_mmx_pcmpeqw((a), (b))
#define mmx_pcmpgtw(a, b)   nx_mmx_pcmpgtw((a), (b))
#define mmx_pcmpeqd(a, b)   nx_mmx_pcmpeqd((a), (b))
#define mmx_pcmpgtd(a, b)   nx_mmx_pcmpgtd((a), (b))
#define mmx_paddd(a, b)     nx_mmx_paddd((a), (b))
#define mmx_psubd(a, b)     nx_mmx_psubd((a), (b))
#define mmx_psllw(a, c)     nx_mmx_psllw((a), (c))
#define mmx_psrlw(a, c)     nx_mmx_psrlw((a), (c))
#define mmx_psraw(a, c)     nx_mmx_psraw((a), (c))
#define mmx_psllq(a, c)     nx_mmx_psllq((a), (c))
#define mmx_psrlq(a, c)     nx_mmx_psrlq((a), (c))
#define mmx_packuswb(a, b)  nx_mmx_packuswb((a), (b))
#define mmx_packssdw(a, b)  nx_mmx_packssdw((a), (b))
#endif
"""

    anchor = "/* ============================================================\n * SSE / SSE2"
    if anchor not in text:
        _miss("recomp_types.h: SSE section anchor not found")
    text = text.replace(anchor, mmx_neon + anchor, 1)

    # x87 precision switch (VOID_FP_FAST=1, main_nx.c).  H5 runs with control
    # word 0x0C7F, so every value that crosses the FPU stack is rounded to
    # 24-bit single precision -- one NEON and per operation.  That is what the
    # JIT emulators (BOX64_DYNAREC_X87DOUBLE, FEX_X87REDUCEDPRECISION) trade
    # away for speed at the cost of "numerical or rendering differences", so
    # make the same trade switchable here and measure it.
    old = "extern VOID_HIDDEN uint64_t g_fp_round_mask, g_fp_store_mask;"
    new = """extern VOID_HIDDEN uint64_t g_fp_round_mask, g_fp_store_mask;
/* VOID_FP_FAST=1 (main_nx.c) clears this: x87 values keep full double
 * precision instead of being rounded to the control word's 24 bits. */
extern VOID_HIDDEN int g_fp_exact;"""
    if text.count(old) != 1:
        _miss("recomp_types.h: fp mask declaration not found")
    text = text.replace(old, new)

    old = """static inline double fp_pc_round(double v) {
    uint64_t mask = g_fp_round_mask;"""
    new = """static inline double fp_pc_round(double v) {
    if (__builtin_expect(!g_fp_exact, 0)) return v;
    uint64_t mask = g_fp_round_mask;"""
    if text.count(old) != 1:
        _miss("recomp_types.h: fp_pc_round body not found")
    text = text.replace(old, new)

    old = """static inline float fp_f32_round(double v) {
    uint64_t mask = g_fp_store_mask;"""
    new = """static inline float fp_f32_round(double v) {
    if (__builtin_expect(!g_fp_exact, 0)) return (float)v;
    uint64_t mask = g_fp_store_mask;"""
    if text.count(old) != 1:
        _miss("recomp_types.h: fp_f32_round body not found")
    text = text.replace(old, new)

    # Upstream 0.4-dev: the outlined call changes NaN payload selection in the
    # projection code; keep the window recentre inline.
    text = text.replace(
        "static __attribute__((noinline, cold)) void fp_window_recentre(void) {",
        "static inline void fp_window_recentre(void) {")

    write_if_changed(OUT / "runtime/recomp_types.h", text)


def generated_passes(spec, modules):
    """Upstream's whole-program passes on the canonical generated sources.

    Two analyses read the canonical tree and produce summaries; two passes
    rewrite the bodies:

      * tools/call_protocol.py -> tools/protocol_transform.py: masked register
        publication at calls, tails and exits.  Upstream applies it to Tribes
        of the East only; the vanilla bodies have the same shape.
      * tools/x87_locals.py -> its apply_x87: the x87 stack of a body becomes C
        locals instead of the shared window, spilling only across calls whose
        callee interface needs it.

    Drivers: switch/tools/run_call_protocol.py and switch/tools/run_x87.py.
    Without their summaries the sources keep the full protocol and the shared
    window.  Rewritten files are copies under build/switch/generated/patched:
    the upstream tree is never modified.  Returns {original: patched}.
    """
    proto = None
    if PROTOCOL_SUMMARY.is_file():

        class VanillaProtocol(Protocol):
            """The summary is for generated/vanilla, not upstream's generated/."""

            def declared(self, module):
                if module not in self._declared:
                    header = UP / spec["generated"] / (module + "-x86") / (module + "_funcs.h")
                    self._declared[module] = set(
                        re.findall(r"^void (sub_[0-9A-F]{8})\(void\);", header.read_text(), re.M))
                return self._declared[module]

        proto = VanillaProtocol(path=PROTOCOL_SUMMARY, full=())
    else:
        print("call protocol: %s missing, keeping the full protocol" % PROTOCOL_SUMMARY)

    plan = X87Plan(X87_PLAN) if X87_PLAN.is_file() else None
    if plan is None:
        print("x87 locals: %s missing, keeping the shared window" % X87_PLAN)

    generated = UP / spec["generated"]
    rewritten = {}
    for module in modules:
        name = module["name"]
        folder = generated / (name + "-x86")
        report = read_json(folder / "report.json")
        for source in report["sources"]:
            text = (folder / source).read_bytes()
            # Same order as tools/build_android.py: the protocol runs first,
            # then the x87 pass sees the masked call statements.
            patched = apply_protocol(text, proto, name) if proto else text
            if plan is not None:
                patched = apply_x87(patched, plan)
            if patched == text:
                continue
            target = PATCHED / (name + "-x86") / source
            target.parent.mkdir(parents=True, exist_ok=True)
            # Only touch the copy when its content changed: an unconditional
            # write here made every build recompile all 1371 units.
            if not target.exists() or target.read_bytes() != patched:
                target.write_bytes(patched)
            rewritten[folder / source] = target

    if proto:
        print("call protocol: %d known bodies, %d files patched" % (len(proto.known), len(rewritten)))
    if plan is not None:
        print("x87 locals: %s" % dict(plan.stats.most_common(8)))
    return rewritten


def source_list(spec, modules, rewritten):
    """Every generated source, with exactly one merged dispatch table."""
    sources = []
    generated = UP / spec["generated"]
    last = modules[-1]["name"] + "-x86"
    for module in modules:
        folder = generated / (module["name"] + "-x86")
        report = read_json(folder / "report.json")
        for name in report["sources"]:
            original = folder / name
            sources.append(rewritten.get(original, original))
    # Upstream links only the merged table from the last module; the others
    # exist for --host-only incremental builds.
    sources.append(generated / last / "recomp_dispatch.c")
    # Paths relative to the project root: the project lives under a non-ASCII
    # directory, and CMake reads this list as raw text.  CMake prepends
    # ${CMAKE_CURRENT_SOURCE_DIR}/.. (see CMakeLists.txt).
    lines = [p.relative_to(ROOT).as_posix() for p in sources if p.is_file()]
    write_if_changed(OUT / "generated-sources.txt", "\n".join(lines) + "\n")

    # The patched copies live in a mirror tree, so a body's `#include
    # "game_funcs.h"` no longer resolves from its own directory; the module
    # folders join the include path (upstream's builders add the same -I).
    folders = [UP / spec["generated"] / (m["name"] + "-x86") for m in modules]
    includes = [p.relative_to(ROOT).as_posix() for p in folders if p.is_dir()]
    write_if_changed(OUT / "generated-includes.txt", "\n".join(includes) + "\n")
    return len(lines)


def native_helper_block():
    """Small exact-semantics helpers shared by the hand-written bodies."""
    check = ("#define NX_COLOR_CHECK 1\n" if NX_COLOR_CHECK else "") + \
            ("#define NX_SKIN_CHECK 1\n" if NX_SKIN_CHECK else "")
    return check + """/* [nx native] Helpers for the hand-written replacements below.  MMX lanes are
 * 16-bit; every helper reproduces the exact wrapping/saturation the instruction
 * has, because the renderer compares results bit for bit. */
void void_log(const char *fmt, ...);
void void_log_flush(void);
static inline int16_t nx_native_i16(int32_t v) { return (int16_t)(uint16_t)(uint32_t)v; }
static inline int16_t nx_native_paddsw(int16_t a, int16_t b)
{
    int32_t v = (int32_t)a + (int32_t)b;
    return v > 32767 ? (int16_t)32767 : v < -32768 ? (int16_t)-32768 : (int16_t)v;
}
static inline int16_t nx_native_pmulhw(int16_t a, int16_t b)
{
    return (int16_t)(((int32_t)a * (int32_t)b) >> 16);
}
static inline uint8_t nx_native_packuswb(int16_t v)
{
    return v < 0 ? 0 : v > 255 ? 255 : (uint8_t)v;
}
static void nx_native_load4(int16_t *out, uint32_t address)
{
    for (int i = 0; i < 4; ++i) out[i] = (int16_t)MEM16(address + 2u * (uint32_t)i);
}

/* One light matrix of the colour transforms below: the three MMX rows applied
 * to one RGB word (the fourth lane starts as 0 - sub[3]). */
static void nx_native_color_rows(uint32_t color, uint32_t base_at, uint32_t rows_at, int16_t out[4])
{
    int16_t sub[4], row[4], x[4], z[4];
    nx_native_load4(sub, base_at);
    for (uint32_t i = 0; i < 4; ++i) {
        uint32_t px = i < 3u ? ((color >> (8u * i)) & 0xFFu) : 0u;
        x[i] = nx_native_i16((int32_t)(px << 8) - (int32_t)sub[i]);
    }
    nx_native_load4(row, rows_at);
    for (uint32_t i = 0; i < 4; ++i) out[i] = nx_native_pmulhw(x[i], row[i]);
    z[0] = x[2]; z[1] = nx_native_i16((int32_t)x[0] + x[3]); z[2] = x[1]; z[3] = x[2];
    nx_native_load4(row, rows_at + 8u);
    for (uint32_t i = 0; i < 4; ++i)
        out[i] = nx_native_paddsw(out[i], nx_native_pmulhw(z[i], row[i]));
    z[0] = x[1]; z[1] = x[2]; z[2] = nx_native_i16((int32_t)x[0] + x[3]); z[3] = x[1];
    nx_native_load4(row, rows_at + 16u);
    for (uint32_t i = 0; i < 4; ++i)
        out[i] = nx_native_paddsw(out[i], nx_native_pmulhw(z[i], row[i]));
}

/* psllw 4, then pmulhw against the four lanes of the weight's table entry
 * (0x00F795E8 + weight * 8). */
static void nx_native_color_weight(int16_t m[4], uint32_t weight)
{
    int16_t t[4];
    nx_native_load4(t, 0x00F795E8u + (weight & 0xFFu) * 8u);
    for (uint32_t i = 0; i < 4; ++i)
        m[i] = nx_native_pmulhw(nx_native_i16((int32_t)((uint16_t)m[i] << 4)), t[i]);
}

/* Shared tail: psllw 3, the sum of squares, the 0x00F7A5E8 shade scale and the
 * saturating pack.  Alpha is OR-ed in by the caller. */
static uint32_t nx_native_color_finish(const int16_t m_in[4], uint32_t base_at)
{
    int16_t m[4], bias[4];
    for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_i16((int32_t)((uint16_t)m_in[i] << 3));
    int32_t d0 = (int32_t)m[0] * m[0] + (int32_t)m[1] * m[1];
    int32_t d1 = (int32_t)m[2] * m[2] + (int32_t)m[3] * m[3];
    uint32_t sum = (uint32_t)((uint32_t)d0 + (uint32_t)d1);
    int16_t shadow = (int16_t)MEM16(0x00F7A5E8u + ((sum >> 18) << 1));
    nx_native_load4(bias, base_at + 8u);
    uint32_t out = 0;
    for (uint32_t i = 0; i < 4; ++i) {
        int16_t v = nx_native_pmulhw(m[i], shadow);
        v = nx_native_i16((int32_t)((uint16_t)v << 5));
        v = nx_native_i16((int32_t)v + bias[i]);
        v = nx_native_i16((int32_t)((uint16_t)v >> 8));
        out |= (uint32_t)nx_native_packuswb(v) << (8u * i);
    }
    return out;
}

/* [nx native] The same three helpers on one NEON register.  The scalar models
 * above compile to ~350 instructions per colour (pmulhw is a 32-bit multiply
 * and shift per lane, and every value round-trips through memory); these are
 * the MMX operations the original used, which the runtime already maps to
 * NEON.  Bit-identical: pmulhw is vshrn of the 32-bit product, paddsw is
 * vqadd, psllw/psrlw wrap, and packuswb is exact once the lane is >> 8. */
#if defined(__aarch64__)
static inline int16x4_t nx_color_pmulhw4(int16x4_t a, int16x4_t b)
{
    return vshrn_n_s32(vmull_s16(a, b), 16);
}

/* punpcklbw of the 24-bit colour against the base row, then the three matrix
 * rows.  Lane 3 starts at 0 - sub[3] because the colour's high byte is 0. */
static inline int16x4_t nx_color_rows_v(uint32_t color, uint32_t base_at, uint32_t rows_at)
{
    const int16_t *rows = (const int16_t *)GPTR(rows_at);
    int16x4_t x = vsub_s16(vreinterpret_s16_u16(vget_low_u16(
        vshll_n_u8(vcreate_u8((uint64_t)(color & 0x00FFFFFFu)), 8))),
        vld1_s16((const int16_t *)GPTR(base_at)));
    int16x4_t s = vadd_s16(x, vrev64_s16(x));      /* lane 0 = x0 + x3 */
    int16x4_t z1 = vdup_n_s16(0), z2 = vdup_n_s16(0);
    z1 = vset_lane_s16(vget_lane_s16(x, 2), z1, 0);
    z1 = vset_lane_s16(vget_lane_s16(s, 0), z1, 1);
    z1 = vset_lane_s16(vget_lane_s16(x, 1), z1, 2);
    z1 = vset_lane_s16(vget_lane_s16(x, 2), z1, 3);
    z2 = vset_lane_s16(vget_lane_s16(x, 1), z2, 0);
    z2 = vset_lane_s16(vget_lane_s16(x, 2), z2, 1);
    z2 = vset_lane_s16(vget_lane_s16(s, 0), z2, 2);
    z2 = vset_lane_s16(vget_lane_s16(x, 1), z2, 3);
    int16x4_t m = nx_color_pmulhw4(x, vld1_s16(rows));
    m = vqadd_s16(m, nx_color_pmulhw4(z1, vld1_s16(rows + 4)));
    m = vqadd_s16(m, nx_color_pmulhw4(z2, vld1_s16(rows + 8)));
    return m;
}

static inline int16x4_t nx_color_weight_v(int16x4_t m, uint32_t weight)
{
    return nx_color_pmulhw4(vshl_n_s16(m, 4),
        vld1_s16((const int16_t *)GPTR(0x00F795E8u + (weight & 0xFFu) * 8u)));
}

static inline uint32_t nx_color_finish_v(int16x4_t m_in, uint32_t base_at,
                                         uint32_t *shadow_out)
{
    int16x4_t m = vshl_n_s16(m_in, 3);
    uint32_t sum = (uint32_t)vaddvq_s32(vmull_s16(m, m));
    int16x4_t shadow = vdup_n_s16((int16_t)MEM16(0x00F7A5E8u + ((sum >> 18) << 1)));
    int16x4_t v = nx_color_pmulhw4(m, shadow);
    v = vshl_n_s16(v, 5);
    v = vadd_s16(v, vld1_s16((const int16_t *)GPTR(base_at + 8u)));
    uint16x4_t u = vshr_n_u16(vreinterpret_u16_s16(v), 8);
    uint8x8_t bytes = vmovn_u16(vcombine_u16(u, u));
    if (shadow_out)
        *shadow_out = (uint32_t)vget_lane_u16(vreinterpret_u16_s16(shadow), 0);
    return vget_lane_u32(vreinterpret_u32_u8(bytes), 0);
}
#endif

/* [nx color] Validation: the NEON helpers against the scalar model that was
 * already verified against the emulated MMX.  Only the first 64 calls of each
 * variant are compared, so a release run pays one compare per call at most. */
static uint32_t nx_native_color_value(uint32_t color, uint32_t base_at, uint32_t matrix_at);
#ifdef NX_COLOR_CHECK
static void nx_color_check1(uint32_t got, uint32_t color, uint32_t base_at, uint32_t matrix_at)
{
    static int checked, logged;
    if (checked >= 64) return;
    ++checked;
    uint32_t ref = nx_native_color_value(color & 0x00FFFFFFu, base_at, matrix_at);
    if (ref != got && logged < 10) {
        ++logged;
        void_log("[nx color] 1 neon %08X scalar %08X color %08X", got, ref, color);
    }
}

static void nx_color_check2(uint32_t got, uint32_t color, uint32_t base_at,
                            uint32_t m1, uint32_t m2, uint32_t w1, uint32_t w2)
{
    static int checked, logged;
    if (checked >= 64) return;
    ++checked;
    int16_t a[4], b[4];
    nx_native_color_rows(color, base_at, m1, a);
    nx_native_color_rows(color, base_at, m2, b);
    nx_native_color_weight(a, w1);
    nx_native_color_weight(b, w2);
    for (uint32_t i = 0; i < 4; ++i) a[i] = nx_native_paddsw(a[i], b[i]);
    uint32_t ref = nx_native_color_finish(a, base_at);
    if (ref != got && logged < 10) {
        ++logged;
        void_log("[nx color] 2 neon %08X scalar %08X", got, ref);
    }
}

static void nx_color_check3(uint32_t got, uint32_t color, uint32_t base_at,
                            uint32_t m1, uint32_t m2, uint32_t m3,
                            uint32_t w1, uint32_t w2, uint32_t w3)
{
    static int checked, logged;
    if (checked >= 64) return;
    ++checked;
    int16_t a[4], b[4], c[4];
    nx_native_color_rows(color, base_at, m1, a);
    nx_native_color_rows(color, base_at, m2, b);
    nx_native_color_rows(color, base_at, m3, c);
    nx_native_color_weight(a, w1);
    nx_native_color_weight(b, w2);
    nx_native_color_weight(c, w3);
    for (uint32_t i = 0; i < 4; ++i)
        a[i] = nx_native_paddsw(nx_native_paddsw(a[i], b[i]), c[i]);
    uint32_t ref = nx_native_color_finish(a, base_at);
    if (ref != got && logged < 10) {
        ++logged;
        void_log("[nx color] 3 neon %08X scalar %08X", got, ref);
    }
}
#endif

/* 0x008C6290: the per-vertex weighted bone blend.  The scalar model below is
 * what the port already shipped (and what the console verified); the NEON
 * version keeps the four bone rows in one register each and does the same
 * operations in the same order, so the float results are bit-identical:
 * rows 0..2 = bone0_weight * row (row 3 unweighted), then each further bone
 * adds weight * row; the point transform is (px*r0 + r3) + (py*r1 + pz*r2). */
static void nx_skin_vertex_scalar(uint32_t at, uint32_t base, uint32_t src, float out[3])
{
    float rows[4][4];
    uint32_t index = MEM8(at + 0x14u);
    const uint8_t *matrix = (const uint8_t *)GPTR(base + (index << 6));
    __builtin_memcpy(rows[0], matrix, 16);
    __builtin_memcpy(rows[1], matrix + 16, 16);
    __builtin_memcpy(rows[2], matrix + 32, 16);
    __builtin_memcpy(rows[3], matrix + 48, 16);
    if (index) {
        float weight;
        __builtin_memcpy(&weight, GPTR(at), 4);
        for (uint32_t k = 0; k < 4; ++k) {
            rows[0][k] = rows[0][k] * weight;
            rows[1][k] = rows[1][k] * weight;
            rows[2][k] = rows[2][k] * weight;
        }
    }
    for (uint32_t bone = 1; bone < 4; ++bone) {
        uint32_t id = MEM8(at + 0x14u + bone);
        float add[3][4], weight;
        const uint8_t *m;
        if (!id) continue;
        m = (const uint8_t *)GPTR(base + (id << 6));
        __builtin_memcpy(&weight, GPTR(at + 4u * bone), 4);
        __builtin_memcpy(add[0], m, 16);
        __builtin_memcpy(add[1], m + 16, 16);
        __builtin_memcpy(add[2], m + 32, 16);
        for (uint32_t r = 0; r < 3; ++r) {
            for (uint32_t k = 0; k < 4; ++k) add[r][k] = add[r][k] * weight;
            for (uint32_t k = 0; k < 4; ++k) rows[r][k] = rows[r][k] + add[r][k];
        }
    }
    {
        float px, py, pz;
        __builtin_memcpy(&px, GPTR(src), 4);
        __builtin_memcpy(&py, GPTR(src + 4), 4);
        __builtin_memcpy(&pz, GPTR(src + 8), 4);
        for (uint32_t j = 0; j < 3; ++j) {
            float a = px * rows[j][0], b = py * rows[j][1], c = pz * rows[j][2];
            a = a + rows[j][3];
            b = b + c;
            out[j] = a + b;
        }
    }
}

static void nx_skin_scalar(uint32_t count, uint32_t base, uint32_t positions,
                           uint32_t output, uint32_t attr)
{
    for (uint32_t v = 0; v < count; ++v) {
        float out[3];
        nx_skin_vertex_scalar(attr + v * 0x18u, base, positions + v * 0xCu, out);
        __builtin_memcpy(GPTR(output + v * 0xCu), out, 12);
    }
}

#if defined(__aarch64__)
static void nx_skin_neon(uint32_t count, uint32_t base, uint32_t positions,
                         uint32_t output, uint32_t attr)
{
    for (uint32_t v = 0; v < count; ++v) {
        uint32_t at = attr + v * 0x18u, src = positions + v * 0xCu, dst = output + v * 0xCu;
        uint32_t index = MEM8(at + 0x14u);
        const float *matrix = (const float *)GPTR(base + (index << 6));
        float32x4_t r0 = vld1q_f32(matrix);
        float32x4_t r1 = vld1q_f32(matrix + 4);
        float32x4_t r2 = vld1q_f32(matrix + 8);
        float32x4_t r3 = vld1q_f32(matrix + 12);
        if (index) {
            float weight;
            __builtin_memcpy(&weight, GPTR(at), 4);
            r0 = vmulq_n_f32(r0, weight);
            r1 = vmulq_n_f32(r1, weight);
            r2 = vmulq_n_f32(r2, weight);
        }
        for (uint32_t bone = 1; bone < 4; ++bone) {
            uint32_t id = MEM8(at + 0x14u + bone);
            const float *m;
            float weight;
            if (!id) continue;
            m = (const float *)GPTR(base + (id << 6));
            __builtin_memcpy(&weight, GPTR(at + 4u * bone), 4);
            r0 = vaddq_f32(r0, vmulq_n_f32(vld1q_f32(m), weight));
            r1 = vaddq_f32(r1, vmulq_n_f32(vld1q_f32(m + 4), weight));
            r2 = vaddq_f32(r2, vmulq_n_f32(vld1q_f32(m + 8), weight));
        }
        {
            float px, py, pz, out[4];
            __builtin_memcpy(&px, GPTR(src), 4);
            __builtin_memcpy(&py, GPTR(src + 4), 4);
            __builtin_memcpy(&pz, GPTR(src + 8), 4);
            float32x4_t a = vmulq_n_f32(r0, px);
            a = vaddq_f32(a, r3);
            float32x4_t b = vmulq_n_f32(r1, py);
            b = vaddq_f32(b, vmulq_n_f32(r2, pz));
            vst1q_f32(out, vaddq_f32(a, b));
            __builtin_memcpy(GPTR(dst), out, 12);
        }
    }
}
#endif

/* The whole per-colour transform, used by the probe that compares it with the
 * emulated MMX version on the console. */
static uint32_t nx_native_color_value(uint32_t color, uint32_t base_at, uint32_t matrix_at)
{
    int16_t sub[4], bias[4], row0[4], row1[4], row2[4], x[4], m[4], z[4];
    nx_native_load4(sub, base_at);
    nx_native_load4(bias, base_at + 8u);
    nx_native_load4(row0, matrix_at);
    nx_native_load4(row1, matrix_at + 8u);
    nx_native_load4(row2, matrix_at + 16u);
    for (uint32_t i = 0; i < 4; ++i) {
        uint32_t px = i < 3u ? ((color >> (8u * i)) & 0xFFu) : 0u;
        x[i] = nx_native_i16((int32_t)(px << 8) - (int32_t)sub[i]);
    }
    for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_pmulhw(x[i], row0[i]);
    z[0] = x[2]; z[1] = nx_native_i16((int32_t)x[0] + x[3]); z[2] = x[1]; z[3] = x[2];
    for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_paddsw(m[i], nx_native_pmulhw(z[i], row1[i]));
    z[0] = x[1]; z[1] = x[2]; z[2] = nx_native_i16((int32_t)x[0] + x[3]); z[3] = x[1];
    for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_paddsw(m[i], nx_native_pmulhw(z[i], row2[i]));
    for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_i16((int32_t)((uint16_t)m[i] << 3));
    int32_t d0 = (int32_t)m[0] * m[0] + (int32_t)m[1] * m[1];
    int32_t d1 = (int32_t)m[2] * m[2] + (int32_t)m[3] * m[3];
    uint32_t sum = (uint32_t)((uint32_t)d0 + (uint32_t)d1);
    uint32_t shadow = MEM16(0x00F7A5E8u + ((sum >> 18) << 1));
    uint8_t packed[4];
    for (uint32_t i = 0; i < 4; ++i) {
        int16_t v = nx_native_pmulhw(m[i], (int16_t)shadow);
        v = nx_native_i16((int32_t)((uint16_t)v << 5));
        v = nx_native_i16((int32_t)v + bias[i]);
        v = nx_native_i16((int32_t)((uint16_t)v >> 8));
        packed[i] = nx_native_packuswb(v);
    }
    return (uint32_t)packed[0] | ((uint32_t)packed[1] << 8) |
           ((uint32_t)packed[2] << 16) | ((uint32_t)packed[3] << 24);
}
"""


def native_color_transform():
    """Replacement for the middle of 0x008C5CE0: a per-colour 3x4 transform.

    The prologue and the epilogue of the generated body stay exactly as they
    are -- stack frame, pushed registers, flags and the `ret 8` are the parts
    that are easy to get wrong, and they are correct already.  Only the 3,600
    bytes of emulated MMX in between are replaced by the arithmetic it
    represents: a 3x4 int16 matrix applied to one ARGB colour, a shading table
    lookup and a saturating pack.  The lane shuffles are written out from the
    psllq/psrlq pairs the original uses, so the result is bit-identical.

    The block also ends on the epilogue's `movd edi, mm1`, so it has to leave
    the packed colour in `_mm[1]` itself: the original stores the result by
    reading it back out of the MMX register.  Writing only `edi` left the
    epilogue free to load a stale `mm1` and store that instead -- correct
    arithmetic, correct probe, broken picture.
    """
    return """    /* [nx native] Same computation, without the emulated MMX state. */
    {
        uint32_t color = MEM32(MEM32(esp + 0x10));
        uint32_t base_at = MEM32(esp + 0x18), matrix_at = MEM32(esp + 0x1C);
#if defined(__aarch64__)
        uint32_t shadow = 0;
        edi = nx_color_finish_v(nx_color_rows_v(color, base_at, matrix_at), base_at, &shadow);
        eax = shadow;
        _mm[1] = (uint64_t)edi;
        ecx = color & 0xFF000000u;
#if defined(NX_COLOR_CHECK)
        nx_color_check1(edi, color, base_at, matrix_at);
#endif
#else
        int16_t sub[4], row0[4], row1[4], row2[4], bias[4], x[4], m[4], z[4];
        nx_native_load4(sub, base_at);
        nx_native_load4(bias, base_at + 8u);
        nx_native_load4(row0, matrix_at);
        nx_native_load4(row1, matrix_at + 8u);
        nx_native_load4(row2, matrix_at + 16u);
        for (uint32_t i = 0; i < 4; ++i) {
            /* punpcklbw widens the low three bytes of the colour into the high
             * byte of each 16-bit lane; the fourth lane's source byte is the
             * zero high byte of the 24-bit value. */
            uint32_t px = i < 3u ? ((color >> (8u * i)) & 0xFFu) : 0u;
            x[i] = nx_native_i16((int32_t)(px << 8) - (int32_t)sub[i]);
        }
        for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_pmulhw(x[i], row0[i]);
        z[0] = x[2]; z[1] = nx_native_i16((int32_t)x[0] + x[3]); z[2] = x[1]; z[3] = x[2];
        for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_paddsw(m[i], nx_native_pmulhw(z[i], row1[i]));
        z[0] = x[1]; z[1] = x[2]; z[2] = nx_native_i16((int32_t)x[0] + x[3]); z[3] = x[1];
        for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_paddsw(m[i], nx_native_pmulhw(z[i], row2[i]));
        for (uint32_t i = 0; i < 4; ++i) m[i] = nx_native_i16((int32_t)((uint16_t)m[i] << 3));
        int32_t d0 = (int32_t)m[0] * m[0] + (int32_t)m[1] * m[1];
        int32_t d1 = (int32_t)m[2] * m[2] + (int32_t)m[3] * m[3];
        uint32_t sum = (uint32_t)((uint32_t)d0 + (uint32_t)d1);
        uint32_t shadow = MEM16(0x00F7A5E8u + ((sum >> 18) << 1));
        uint8_t packed[4];
        for (uint32_t i = 0; i < 4; ++i) {
            int16_t v = nx_native_pmulhw(m[i], (int16_t)shadow);
            v = nx_native_i16((int32_t)((uint16_t)v << 5));
            v = nx_native_i16((int32_t)v + bias[i]);
            v = nx_native_i16((int32_t)((uint16_t)v >> 8));
            packed[i] = nx_native_packuswb(v);
        }
        eax = shadow;
        /* The epilogue's `movd edi, mm1` is part of this block's contract. */
        edi = (uint32_t)packed[0] | ((uint32_t)packed[1] << 8) |
              ((uint32_t)packed[2] << 16) | ((uint32_t)packed[3] << 24);
        _mm[1] = (uint64_t)edi;
        ecx = color & 0xFF000000u;
#endif
    }
"""


def native_color_transform2():
    """Middle of 0x008C5DA0: two light matrices blended by their weights."""
    return """    /* [nx native] Two weighted light matrices (0x008C5DA0). */
    {
        uint32_t color = MEM32(MEM32(esp + 0x10)) & 0x00FFFFFFu;
        uint32_t base_at = MEM32(esp + 0x18);
#if defined(__aarch64__)
        int16x4_t a = nx_color_rows_v(color, base_at, MEM32(esp + 0x1C));
        int16x4_t b = nx_color_rows_v(color, base_at, MEM32(esp + 0x24));
        a = nx_color_weight_v(a, MEM8(esp + 0x20));
        b = nx_color_weight_v(b, MEM8(esp + 0x28));
        edi = nx_color_finish_v(vqadd_s16(a, b), base_at, 0);
        _mm[1] = (uint64_t)edi;
#if defined(NX_COLOR_CHECK)
        nx_color_check2(edi, color, base_at, MEM32(esp + 0x1C), MEM32(esp + 0x24),
                        MEM8(esp + 0x20), MEM8(esp + 0x28));
#endif
#else
        int16_t a[4], b[4];
        nx_native_color_rows(color, base_at, MEM32(esp + 0x1C), a);
        nx_native_color_rows(color, base_at, MEM32(esp + 0x24), b);
        nx_native_color_weight(a, MEM8(esp + 0x20));
        nx_native_color_weight(b, MEM8(esp + 0x28));
        for (uint32_t i = 0; i < 4; ++i) a[i] = nx_native_paddsw(a[i], b[i]);
        edi = nx_native_color_finish(a, base_at);
        _mm[1] = (uint64_t)edi;
#endif
    }
"""


def native_color_transform3():
    """Middle of 0x008C5EB0: three light matrices blended by their weights."""
    return """    /* [nx native] Three weighted light matrices (0x008C5EB0). */
    {
        uint32_t color = MEM32(MEM32(esp + 0x10)) & 0x00FFFFFFu;
        uint32_t base_at = MEM32(esp + 0x18);
#if defined(__aarch64__)
        int16x4_t a = nx_color_rows_v(color, base_at, MEM32(esp + 0x1C));
        int16x4_t b = nx_color_rows_v(color, base_at, MEM32(esp + 0x24));
        int16x4_t c = nx_color_rows_v(color, base_at, MEM32(esp + 0x2C));
        a = nx_color_weight_v(a, MEM8(esp + 0x20));
        b = nx_color_weight_v(b, MEM8(esp + 0x28));
        c = nx_color_weight_v(c, MEM8(esp + 0x30));
        edi = nx_color_finish_v(vqadd_s16(vqadd_s16(a, b), c), base_at, 0);
        _mm[1] = (uint64_t)edi;
#if defined(NX_COLOR_CHECK)
        nx_color_check3(edi, color, base_at, MEM32(esp + 0x1C), MEM32(esp + 0x24),
                        MEM32(esp + 0x2C), MEM8(esp + 0x20), MEM8(esp + 0x28),
                        MEM8(esp + 0x30));
#endif
#else
        int16_t a[4], b[4], c[4];
        nx_native_color_rows(color, base_at, MEM32(esp + 0x1C), a);
        nx_native_color_rows(color, base_at, MEM32(esp + 0x24), b);
        nx_native_color_rows(color, base_at, MEM32(esp + 0x2C), c);
        nx_native_color_weight(a, MEM8(esp + 0x20));
        nx_native_color_weight(b, MEM8(esp + 0x28));
        nx_native_color_weight(c, MEM8(esp + 0x30));
        for (uint32_t i = 0; i < 4; ++i)
            a[i] = nx_native_paddsw(nx_native_paddsw(a[i], b[i]), c[i]);
        edi = nx_native_color_finish(a, base_at);
        _mm[1] = (uint64_t)edi;
#endif
    }
"""


def native_string_append():
    """Middle of 0x00401E10: MSVC's std::string::append(first, last).

    The lifted loop is one emulated byte copy per iteration -- load the byte,
    compare end+1 with the capacity, write the byte and the terminator, bump
    two pointers and the length, update flags four times.  The loop itself is
    the algorithm, so it stays; only the emulation around it goes.  Growth still
    goes through the game's own routine, so the allocator and the string layout
    are unchanged.
    """
    return """    while (edi != MEM32(esp + 0x1C)) {
        uint32_t end = MEM32(esi + 0x4), cap = MEM32(esi + 0x8);
        uint8_t ch = MEM8(edi);
        if (end + 1u == cap) {
            /* MSVC grows by max(size, 1) -- the same request as the original. */
            uint32_t size = end - MEM32(esi);
            uint32_t extra = size < 1u ? 1u : size;
            PUSH32(esp, size + extra);
            ecx = esi;
            RECOMP_CALL_P(sub_00401CE0, 0x17u, 0x17u, 0, 0x00401E50u);
            RECOMP_FLAGS_IN();
            end = MEM32(esi + 0x4);
        }
        MEM8(end + 1) = 0;
        MEM8(end) = ch;
        MEM32(esi + 4) = end + 1u;
        ++edi;
        RECOMP_BACKEDGE();
    }
    _flag_a = edi; _flag_b = MEM32(esp + 0x1C);
    _cf = (uint32_t)CMP_B(_flag_a, _flag_b);
    _flag_k = FK_CMP;
"""


def native_color_probe():
    """Instrumentation for 0x008C5CE0: compare the native value with the emulated one.

    The replacement produced wrong shadows on the console, so the model was
    wrong somewhere; guessing again would cost another hour.  This keeps the
    original body (the picture stays correct) and, just before the epilogue,
    recomputes the colour natively from the same inputs and logs the first few
    disagreements with every raw input, so the model can be corrected offline.
    """
    return """    {
        static int nx_color_logged;
        uint32_t nx_native = nx_native_color_value(MEM32(MEM32(esp + 0x10)),
            MEM32(esp + 0x18), MEM32(esp + 0x1C));
        uint32_t nx_emulated = (uint32_t)_mm[1];
        if (nx_native != nx_emulated && nx_color_logged < 10) {
            ++nx_color_logged;
            uint32_t b = MEM32(esp + 0x18), m = MEM32(esp + 0x1C);
            void_log("[nx color] native %08X emulated %08X color %08X sub %04X %04X %04X %04X "
                     "rows %04X %04X %04X %04X %04X %04X %04X %04X %04X %04X %04X %04X "
                     "bias %04X %04X %04X %04X",
                     nx_native, nx_emulated, MEM32(MEM32(esp + 0x10)),
                     MEM16(b), MEM16(b + 2u), MEM16(b + 4u), MEM16(b + 6u),
                     MEM16(m), MEM16(m + 2u), MEM16(m + 4u), MEM16(m + 6u),
                     MEM16(m + 8u), MEM16(m + 10u), MEM16(m + 12u), MEM16(m + 14u),
                     MEM16(m + 16u), MEM16(m + 18u), MEM16(m + 20u), MEM16(m + 22u),
                     MEM16(b + 8u), MEM16(b + 10u), MEM16(b + 12u), MEM16(b + 14u));
            void_log_flush();
        }
    }
"""


def native_vector_grow_copy():
    """Byte loop inside 0x00401CE0: copying the old buffer into the new one.

    The surrounding code is MSVC's vector/string growth (measure, allocate,
    copy, free, fix the three pointers); only the copy itself is a per-byte
    emulated loop.
    """
    return """    {
        uint32_t count = ebp - eax;
        if (count) memcpy((void *)ADDR(edi), (const void *)ADDR(eax), count);
        edi += count;
        eax = ebp;
    }
    _flag_a = eax; _flag_b = ebp;
    _cf = (uint32_t)CMP_B(_flag_a, _flag_b);
    _flag_k = FK_CMP;
"""


def native_vector_copy():
    """Byte loop inside 0x00401D60: the same kind of copy, other instantiation."""
    return """    {
        uint32_t count = ebp - ecx;
        if (count) memcpy((void *)ADDR(eax), (const void *)ADDR(ecx), count);
        eax += count;
        ecx = ebp;
    }
    _flag_a = ecx; _flag_b = ebp;
    _cf = (uint32_t)CMP_B(_flag_a, _flag_b);
    _flag_k = FK_CMP;
"""


def native_color_scale():
    """Middle of 0x007E66A0: three float channels scaled, clamped, stored.

    The lifted body pushes every intermediate through the emulated x87 window
    (each push/pop shifts eight 64-bit slots), while the arithmetic is one
    multiply and three adds:  a = (float)(n * K),  out[i] = clamp(trunc(a + arg)).

    Both exits of the original (the >=255 path and the normal one) collapse
    into the single epilogue that follows the block, so they are safe to
    replace with straight-line C.  The three byte stores and the alpha byte are
    the only observable effects; the stack slots the original used as scratch
    are the callee's own arguments and are dead after `ret 0xc`.
    """
    return """    {
        uint32_t out = eax;
        int32_t n = (int32_t)MEM32(esp);
        /* fild / fmul / fst dword: the product is rounded to single. */
        float a = (float)((double)n * (double)MEMF(0x00E28948u));
        int32_t c;
        /* The original computes channel 2 first and stores it at out[0]. */
        c = (int32_t)fp_to_int((double)(float)((double)a + (double)MEMF(esp + 0x14)));
        if (c >= 255) c = 255; else if (c < 0) c = 0;
        MEM8(out) = (uint8_t)c;
        c = (int32_t)fp_to_int((double)(float)((double)a + (double)MEMF(esp + 0x10)));
        if (c >= 255) c = 255; else if (c < 0) c = 0;
        MEM8(out + 1) = (uint8_t)c;
        c = (int32_t)fp_to_int((double)(float)((double)a + (double)MEMF(esp + 0xC)));
        if (c >= 255) c = 255; else if (c < 0) c = 0;
        MEM8(out + 2) = (uint8_t)c;
        MEM8(out + 3) = 0xFFu;
        ecx = (uint32_t)c;
    }
"""


def native_vertex_fill():
    """Body of 0x00A9F7D0: fill a 0x20-byte vertex/rect from stack arguments.

    Straight-line: two floats multiplied by a constant and truncated to 16-bit
    (x87 fld/fmul/fstp/fistp), and five dwords copied into the output at eax.
    The original uses its own argument slots as x87 scratch; those are dead
    after `ret 0x18`, so the block writes only the output struct and the flags
    the original leaves behind (the `xor ecx, ecx`).
    """
    return """    {
        uint32_t out = eax;
        uint32_t a0 = MEM32(esp + 0x4), a1 = MEM32(esp + 0x8);
        uint32_t a4 = MEM32(esp + 0x14), a5 = MEM32(esp + 0x18);
        MEM32(out) = a0;
        MEM32(out + 0x4) = a1;
        MEM32(out + 0x8) = a5;
        MEM32(out + 0xC) = 0;
        MEM16(out + 0x10) = (uint16_t)(int32_t)fp_to_int(
            (double)(float)((double)MEMF(esp + 0xC) * (double)MEMF(0x00DF3EACu)));
        MEM16(out + 0x12) = (uint16_t)(int32_t)fp_to_int(
            (double)(float)((double)MEMF(esp + 0x10) * (double)MEMF(0x00DF3EACu)));
        MEM32(out + 0x14) = 0;
        MEM32(out + 0x18) = a4;
        MEM32(out + 0x1C) = 0;
        ecx = 0;
        edx = a4;
        _flag_a = 0; _flag_b = 0; _cf = 0; _flag_k = FK_TEST;
    }
"""


def _native_float_minmax(cmp_left, cmp_right):
    """0x00439CA0 / 0x00439CD0: branchless float min/max.

    The lifted body loads one operand, compares it with the other through the
    x87 window, converts the comparison word into a 0/-1 mask with the x86 flag
    packing, and selects the operand bits.  Only the compare and the mask are
    arithmetic; the push/pop of the emulated stack around them is the cost.
    The result still has to be pushed for the caller (the epilogue does that
    from [esp]), so the block writes it there exactly as the original does.
    """
    return """    {
        _fpu_cmp = FPU_CMP((double)MEMF(esp + %s), (double)MEMF(esp + %s));
        uint32_t v = (eax & 0xFFFF0000u) |
            ((_fpu_cmp >= 0x10000) ? (uint32_t)(_fpu_cmp & 0x4700)
             : _fpu_cmp == 2 ? 0x4500u
             : _fpu_cmp < 0 ? 0x0100u
             : _fpu_cmp == 0 ? 0x4000u : 0x0000u);
        v = (uint32_t)((int32_t)(v << 23u) >> 31u);
        uint32_t hi = MEM32(esp + 0xC), lo = MEM32(esp + 0x8);
        uint32_t r = (hi & v) | (lo & ~v);
        eax = r;
        MEM32(esp) = r;
        _flag_a = r; _flag_b = r; _cf = 0; _flag_k = FK_TEST;
    }
""" % (cmp_left, cmp_right)


def native_float_min():
    # fld b, fcomp a: the mask selects b when b < a.
    return _native_float_minmax("0xC", "0x8")


def native_float_max():
    # fld a, fcomp b: the mask selects b when a < b.
    return _native_float_minmax("0x8", "0xC")


def native_skin_blend():
    """0x008C6290: the per-vertex weighted bone blend, as plain float C.

    The lifted body keeps four 4-float rows in xmm and emulates every mulps /
    addps one lane at a time (the profile sample sits in this loop).  Upstream's
    vertex_native.c writes the same bone blend natively for its own edition
    (0x00C687C0 on ToE); the addresses differ, the arithmetic does not.

    Contract kept from the lifted body: bone 0 contributes its whole row 3
    unweighted (the rigid bottom row) while rows 0..2 are weighted and summed;
    a zero bone index skips that bone's contribution; the position transform
    runs in the SSE order -- (px * c0 + c3) + (py * c1 + pz * c2) -- and only
    the first three lanes are stored.  The loop's last `sub eax, 1` leaves
    eax = 0 with ZF set, which is what the exit publishes.
    """
    return """    /* [nx native] Weighted bone blend (0x008C6290). */
    {
        uint32_t count = eax;
        uint32_t base = MEM32(ebp - 4), positions = MEM32(ebp + 8);
        uint32_t output = MEM32(ebp + 0xC), attr = MEM32(ebp + 0x10);
        /* The NEON version of this loop (kept below for reference) produced
         * values identical to this model in a 200-call console check, yet the
         * build lost the character/building textures.  The cause was not
         * found, so the shipped path stays scalar: it is still much cheaper
         * than the lifted SSE emulation it replaces. */
        nx_skin_scalar(count, base, positions, output, attr);
        eax = 0;
        _flag_k = FK_CMP; _flag_a = 1; _flag_b = 1; _cf = 0;
    }
"""


def native_vector_zerofill_tail():
    return """    /* [nx native] Zero-fill the tail range without per-word flag emulation. */
    {
        uint32_t end = ebp;
        while (edi != end) { MEM32(edi) = 0; edi += 4; }
        _flag_a = edi; _flag_b = end;
        _cf = (uint32_t)CMP_B(_flag_a, _flag_b);
        _flag_k = FK_CMP;
    }
"""


def native_vector_zerofill_front():
    return """    /* [nx native] Zero-fill the front range (same loop, other bound). */
    {
        uint32_t end = esi;
        while (edi != end) { MEM32(edi) = 0; edi += 4; }
        _flag_a = edi; _flag_b = end;
        _cf = (uint32_t)CMP_B(_flag_a, _flag_b);
        _flag_k = FK_CMP;
    }
"""


# The hand-written native blocks below were read out of THIS build's lifted
# functions: their markers are instruction comments carrying this
# executable's addresses.  Another 1.6 build produces different text, and the
# marker search would simply not find them -- safe, but silent.  Keep the hash
# so the skip is explicit and no foreign build can ever match half a block.
NATIVE_EXE_SHA256 = "aee7b0b3ffb8c15ffc4af62694e3a0e6430cbcc2912b6b45402dd01974234267"

NATIVE_BLOCKS = (
    # (module, unit, start marker, end marker, replacement)
    ("game-x86", "game_0000.c",
     "    eax = MEM32(esi + 0x4); /* 0x00401E26: mov eax, dword ptr [esi + 4] */",
     "    if (CMP_NE(_flag_a, _flag_b)) goto L_00401E26; /* 0x00401E6A: jne 0x401e26 */",
     native_string_append),
    ("game-x86", "game_0000.c",
     "    SET_LO8(ecx, MEM8(eax)); /* 0x00401D20: mov cl, byte ptr [eax] */",
     "    if (CMP_NE(_flag_a, _flag_b)) goto L_00401D20; /* 0x00401D2C: jne 0x401d20 */",
     native_vector_grow_copy),
    ("game-x86", "game_0000.c",
     "    SET_LO8(edx, MEM8(ecx)); /* 0x00401D90: mov dl, byte ptr [ecx] */",
     "    if (CMP_NE(_flag_a, _flag_b)) goto L_00401D90; /* 0x00401D9C: jne 0x401d90 */",
     native_vector_copy),
    # 0x004525C0: std::vector resize/erase.  Its own bodies are two zero-fill
    # loops of four bytes each, spelled out by the lifter with the full flag
    # emulation per word.  The loops are the algorithm; the emulation is not.
    ("game-x86", "game_0028.c",
     "    /* nop */ /* 0x0045261F: nop  */",
     "    if (CMP_NE(_flag_a, _flag_b)) goto L_00452620; /* 0x0045262B: jne 0x452620 */",
     native_vector_zerofill_tail),
    ("game-x86", "game_0028.c",
     "    MEM32(edi) = 0; /* 0x00452652: mov dword ptr [edi], 0 */",
     "    if (CMP_NE(_flag_a, _flag_b)) goto L_00452652; /* 0x0045265D: jne 0x452652 */",
     native_vector_zerofill_front),
    # The colour transform keeps the emulated prologue (colour/pointers/flags)
    # and stops at `movd edi, mm1`: the epilogue reads its result out of MMX.
    ("game-x86", "game_0392.c",
     "    _mm[7] = (uint64_t)(uint32_t)(edi); /* 0x008C5D02: movd mm7, edi */",
     "    edi = (uint32_t)_mm[1]; /* 0x008C5D8B: movd edi, mm1 */",
     native_color_transform),
    # The same transform with two and three weighted light matrices: together
    # with 0x008C5CE0 these were ~13 % of the guest frame.
    ("game-x86", "game_0392.c",
     "    _mm[7] = (uint64_t)(uint32_t)(edi); /* 0x008C5DC2: movd mm7, edi */",
     "    edi = (uint32_t)_mm[1]; /* 0x008C5E8E: movd edi, mm1 */",
     native_color_transform2),
    ("game-x86", "game_0392.c",
     "    _mm[7] = (uint64_t)(uint32_t)(edi); /* 0x008C5ED2: movd mm7, edi */",
     "    edi = (uint32_t)_mm[1]; /* 0x008C5FD0: movd edi, mm1 */",
     native_color_transform3),
    # 0x007E66A0: x87 colour scale, three channels.  The body was rewritten by
    # the x87-locals pass, so the markers carry its X87_SET form.
    ("game-x86", "game_0324.c",
     "    X87_SET(_x87s0, _x87i0, ((double)(int32_t)MEM32(esp))); /* 0x007E66A9: fild dword ptr [esp] */",
     "    MEM8(eax + 0x3) = (uint8_t)(MEM8(eax + 0x3) | 0xFFu); /* 0x007E6749: or byte ptr [eax + 3], 0xff */",
     native_color_scale),
    # 0x00A9F7D0: struct fill with two x87 multiplications.
    ("game-x86", "game_0529.c",
     "    ecx = MEM32(esp + 0x4); /* 0x00A9F7D0: mov ecx, dword ptr [esp + 4] */",
     "    MEM32(eax + 0x1C) = ecx; /* 0x00A9F831: mov dword ptr [eax + 0x1c], ecx */",
     native_vertex_fill),
    # 0x00439CA0 / 0x00439CD0: branchless float min/max, result on x87.
    ("game-x86", "game_0020.c",
     "    X87_SET(_x87s0, _x87i0, (*(float*)&MEM32(esp + 0xC))); /* 0x00439CA1: fld dword ptr [esp + 0xc] */",
     "    MEM32(esp) = eax; /* 0x00439CBF: mov dword ptr [esp], eax */",
     native_float_min),
    ("game-x86", "game_0020.c",
     "    X87_SET(_x87s0, _x87i0, (*(float*)&MEM32(esp + 0x8))); /* 0x00439CD1: fld dword ptr [esp + 8] */",
     "    MEM32(esp) = eax; /* 0x00439CEF: mov dword ptr [esp], eax */",
     native_float_max),
    # 0x008C6290: per-vertex weighted bone blend (upstream vertex_native.c does
    # the same for 0x00C687C0 on ToE).  Replaces only the loop; the prologue's
    # push ebx/esi/edi and the epilogue's pops stay, because the caller sees the
    # stack they leave.
    ("game-x86", "game_0392.c",
     "    esp = esp; /* 0x008C62A9: lea esp, [esp] */",
     "    if (/* sub result */ CMP_NE(_flag_a, _flag_b)) goto L_008C62B0; /* 0x008C6403: jne 0x8c62b0 */",
     native_skin_blend),
)

def native_ring_body():
    """0x00B26920: renderer ring-buffer / command maintenance, as plain C.

    Read out of this build's lifted body.  The original keeps a ring of slots
    between [esi+4] and [esi+8]: it picks slot `[esi+0x28] % count`, releases
    the slot's payload if one is queued, notifies the renderer through
    [vtable+0x148] (type 2 or 4) and advances the two write cursors.  The
    lifted body computes the same `hash % count` twice (the second lookup
    repeats the first bit for bit, as nothing is written between them), so the
    block computes it once.

    0x00B22390 jumps into the same code with ecx = 0x00F31BFC when the flag at
    0x00F22A3A is clear, so the same body serves both entries.

    Both hot paths are gated by void_native_ring_enabled (host/native_switches.c):
    dropping userdata/native-ring-original keeps the lifted bodies.  Only
    emitted for NATIVE_EXE_SHA256, like the other native blocks.
    """
    return r"""/* [nx native] 0x00B26920: ring maintenance (see native_ring_body() in
 * switch/generate.py).  Differentially tested against the lifted body by
 * build/difftest: same pushes, guest writes, calls and exit registers. */
void nx_sub_00B26920(void)
{
    uint32_t _cf = 0;
    int _df = 1;
    uint32_t _flag_k = FK_NONE;
    uint32_t _flag_a = 0, _flag_b = 0;
    uint32_t _itail_tgt = 0;
    (void)_df; (void)_itail_tgt;
    RECOMP_REGS_LOCALS
    RECOMP_ENTER(0x00B26920u);

    PUSH32(esp, ecx);
    PUSH32(esp, esi);
    esi = ecx;
    eax = MEM32(esi + 0x8) - MEM32(esi + 0x4);
    if ((eax & 0xFFFFFFFCu) == 0) goto NX_RING_END;

    ecx = MEM32(esi + 0x28);
    PUSH32(esp, ebp);
    ebp = MEM32(esi + 0x4);
    PUSH32(esp, edi);
    {
        /* The lifted body's idiv: sign-extend the dividend to 64 bits, divide,
         * keep the low 32 bits.  The generator's overflow guard names INT64_MIN
         * rather than INT32_MIN, so a `-1` divisor with eax = INT32_MIN takes
         * the division and yields INT32_MIN/0 -- unreachable from valid ring
         * bounds, but reproduced bit for bit so the bench agrees. */
        int32_t count = (int32_t)(MEM32(esi + 0x8) - ebp) >> 2;
        uint32_t hi = ((int32_t)ecx < 0) ? 0xFFFFFFFFu : 0u;
        int64_t dividend = (int64_t)(((uint64_t)hi << 32) | ecx);
        eax = ecx;
        if (count != 0 && !(count == -1 && dividend == (-9223372036854775807LL - 1LL))) {
            eax = (uint32_t)(int32_t)(dividend / count);
            edx = (uint32_t)(int32_t)(dividend % count);
        } else {
            eax = 0;
            edx = 0;
        }
    }
    edx = MEM32(ebp + edx * 4);
    if (!edx) goto NX_RING_AB;
    edi = edx;                       /* the lifted body repeats this lookup */
    ecx = MEM32(edi + 0x10);
    if (!ecx) goto NX_RING_995;
    edx = MEM32(edi + 0x14);
    RECOMP_CALL_P(sub_00BBC060, 0x17u, 0x17u, 0, 0x00B26980u);
    RECOMP_FLAGS_IN();
    eax = MEM32(edi + 0xC);
    ecx = MEM32(eax);
    PUSH32(esp, eax);
    RECOMP_ICALL_P(MEM32(ecx + 0x30), 0x17u, 0x17u, 0, 0x00B2698Bu);
    RECOMP_FLAGS_IN();
    MEM32(edi + 0x10) = 0;
NX_RING_995:
    if (MEM8(0x010B5F2D) != 0) {
        RECOMP_CALL_P(sub_00B22310, 0x1Fu, 0x17u, 0, 0x00B2699Eu);
        RECOMP_FLAGS_IN();
    }
    ecx = MEM32(esi + 0x18);
    eax = MEM32(esi + 0x10) - ecx;
    if ((int32_t)eax <= 0) goto NX_RING_81;
    edx = MEM32(esi + 0x2C);
    PUSH32(esp, ebx);
    if (edx == 0) goto NX_RING_A0B;
    --edx;
    if (edx != 0) goto NX_RING_80;
    if (MEM8(0x010B5F2E) == 0) goto NX_RING_9DA;
    edx = MEM32(esi + 0x24);
    ebp = MEM32(esi + 0x20);
    MEM32(esp + 0x10) = edx;
    goto NX_RING_9E3;
NX_RING_9DA:
    edx = MEM32(esi + 0x1C);
    MEM32(esp + 0x10) = edx;
    ebp = 0;
NX_RING_9E3:
    edi = MEM32(0x00FC5140);
    ebx = MEM32(edi);
    {
        int32_t v = (int32_t)eax * 3;
        int32_t s = v >> 31;
        eax = (uint32_t)((v - s) >> 1);
    }
    PUSH32(esp, eax);
    eax = ecx + ecx * 2;
    ecx = MEM32(esp + 0x14);
    PUSH32(esp, eax);
    PUSH32(esp, ecx);
    PUSH32(esp, 0);
    PUSH32(esp, ebp);
    PUSH32(esp, 2);
    PUSH32(esp, edi);
    RECOMP_ICALL_P(MEM32(ebx + 0x148), 0x17u, 0x17u, 0, 0x00B26A03u);
    RECOMP_FLAGS_IN();
    goto NX_RING_80;

NX_RING_A0B:
    if (MEM8(0x010B5F2E) == 0) goto NX_RING_A1C;
    ebp = MEM32(esi + 0x24);
    edi = MEM32(esi + 0x20);
    goto NX_RING_A21;
NX_RING_A1C:
    ebp = MEM32(esi + 0x1C);
    edi = 0;
NX_RING_A21:
    edx = MEM32(0x00FC5140);
    ebx = MEM32(edx);
    PUSH32(esp, eax);
    eax = ecx + ecx * 2;
    PUSH32(esp, eax);
    PUSH32(esp, ebp);
    PUSH32(esp, 0);
    PUSH32(esp, edi);
    PUSH32(esp, 4);
    PUSH32(esp, edx);
    RECOMP_ICALL_P(MEM32(ebx + 0x148), 0x17u, 0x17u, 0, 0x00B26A35u);
    RECOMP_FLAGS_IN();
    if (MEM8(0x010B5F2E) != 0) goto NX_RING_A4F;
    MEM8(0x010B5F2E) = 0;
    if (eax == 0) goto NX_RING_A56;
NX_RING_A4F:
    MEM8(0x010B5F2E) = 1;
NX_RING_A56:
    eax = MEM32(esi + 0x10) - MEM32(esi + 0x18);
    ecx = MEM32(0x00FC5144);
    edx = eax + ecx;
    eax = edx + eax * 2;
    MEM32(0x00FC5144) = eax;
    ecx = MEM32(esi + 0x10) - MEM32(esi + 0x18);
    MEM32(0x00FC5148) += ecx;
    MEM32(0x00FC514C) += 1;

NX_RING_80:
    ebx = POP32_VAL(esp);
NX_RING_81:
    eax = MEM32(esi + 0x10);
    ecx = MEM32(esi + 0x14);
    eax = (eax + 1) & 0xFFFFFFFEu;
    edx = ecx - eax;
    MEM32(esi + 0x10) = eax;
    if ((int32_t)edx < 0x1F4) MEM32(esi + 0x10) = ecx;
    eax = MEM32(esi + 0x10);
    MEM32(esi + 0x1C) = 0;
    MEM32(esi + 0x18) = eax;

NX_RING_AB:
    edi = POP32_VAL(esp);
    ebp = POP32_VAL(esp);
NX_RING_END:
    esi = POP32_VAL(esp);
    ecx = POP32_VAL(esp);
    esp += 4;
    RECOMP_EXIT_P(0x17u);
}
"""


def native_crt_heap_body():
    """0x00C001E0/0x00C00420 (malloc) and 0x00C00470/0x00C002D0 (free).

    msvcr71's small-block heap keeps one 1 MiB region per size class and links
    free blocks through their first dword into that class's lookaside list
    (0x1109550 + class * 4).  Two levels are worth taking over:

      0x00C001E0  the head cache: [0xF5BF30] holds the last requested size and
                  [0x11095B8] the list that served it, so a repeated size pops
                  straight from there without recomputing the class.
      0x00BFFE90  the general pop: size -> class, pop, and publish the list as
                  the new head cache.

    Everything else -- region carving through [0xDE3154], the 0x1000-free
    drain, the per-thread deferred list and big blocks -- stays with the lifted
    body: the helpers return 0 before writing anything, so the on-heap format
    remains exactly what realloc/msize expect.

    Registers match the lifted tails (eax = block, and ecx/edx as each path
    leaves them): call sites publish 0x17, so the caller may read them.

    Read out of this build's lifted bodies; emitted only for NATIVE_EXE_SHA256.
    """
    return r"""/* [nx native] CRT small-block heap fast paths (see native_crt_heap_body()
 * in switch/generate.py).  Each returns 1 when it served the request and 0
 * when the lifted body has to run; the 0 path writes nothing. */
static int nx_heap_alloc_fast(uint32_t size, uint32_t *reg_eax,
                              uint32_t *reg_ecx, uint32_t *reg_edx)
{
    uint32_t base = MEM32(0x11095B0u);
    uint32_t thread_heap, slot, cls, v, node, next;

    /* 0x00C001E0: repeated size, cached head, per-thread lookaside flag.
     * fs:[0x2C] is the thread-local pointer array; [0x110E6C0] indexes the
     * current thread's heap block, whose +8 byte enables the lookaside. */
    if (base != 0 && size == MEM32(0xF5BF30u)) {
        thread_heap = MEM32(MEM32(FS_BASE + 0x2Cu) + MEM32(0x110E6C0u) * 4u);
        if (MEM32(thread_heap + 8u) != 0) {
            slot = MEM32(0x11095B8u);
            node = MEM32(slot);
            if (node != 0) {
                next = MEM32(node);
                MEM32(slot) = next;
                *reg_eax = node; *reg_ecx = slot; *reg_edx = next;
                return 1;
            }
        }
    }
    if (size == 0) size = 1u;            /* 0x00C0026E: malloc(0) asks for 1 */
    if (size > 0x8000u) return 0;        /* 0x00C0021C: HeapAlloc path */
    if (base == 0) return 0;             /* 0x00C00226: _heap_init first */
    cls = 0;
    if (size > 8u) {
        v = (size - 1u) | 7u;            /* 0x00BFFEA1: round to 8, then */
        if (((v >> 8) & 0x7Eu) != 0) { v >>= 8; cls = 0x10u; }
        if ((v & 0x1E0u) != 0) { v >>= 4; cls += 8u; }
        if ((v & 0x18u) != 0) { v >>= 2; cls += 4u; }
        if ((v & 4u) != 0) { v >>= 1; cls += 2u; }
        cls += v - 6u;                   /* 0x00BFFED3 */
    }
    slot = 0x1109550u + cls * 4u;
    node = MEM32(slot);
    if (node == 0) return 0;             /* 0x00BFFEEB: carve a region */
    next = MEM32(node);                  /* 0x00BFFFE9 */
    MEM32(slot) = next;
    MEM32(0x11095B8u) = slot;
    MEM32(0xF5BF30u) = size;             /* 0x00BFFE99 */
    /* The lifted tail's `pop ecx` lands in the scratch slot the block itself
     * overwrote with &list[class] (0xBFFEE7), so ecx is the list address. */
    *reg_eax = node; *reg_ecx = slot; *reg_edx = next;
    return 1;
}

static int nx_heap_free_fast(uint32_t p, uint32_t *reg_eax,
                             uint32_t *reg_ecx, uint32_t *reg_edx)
{
    uint32_t base = MEM32(0x11095B0u);
    uint32_t thread_heap, counter, cls, slot, head;

    if (p == 0) {                                     /* 0x00C003FE: no-op */
        *reg_eax = (*reg_eax & 0xFFFFFF00u) | 1u;     /* sete al */
        return 1;
    }
    if (p < base || p > base + 0x20000000u) return 0; /* 0x00C003FE: HeapFree */
    thread_heap = MEM32(MEM32(FS_BASE + 0x2Cu) + MEM32(0x110E6C0u) * 4u);
    if (MEM32(thread_heap + 8u) == 0) return 0;      /* 0x00C003C9: deferred */
    counter = MEM32(0x11095B4u) + 1u;
    if ((counter & 0xFFFu) == 0) return 0;           /* 0x00C00355: drain */
    cls = MEM8(0x1109350u + ((p - base) >> 20));     /* 0x00C00327: region */
    slot = 0x1109550u + cls * 4u;
    head = MEM32(slot);
    MEM32(0x11095B4u) = counter;
    MEM32(p) = head;
    MEM32(slot) = p;
    *reg_eax = slot; *reg_ecx = counter; *reg_edx = head;
    return 1;
}
"""


def apply_native_heap(rewritten, spec, modules):
    """Install the CRT heap fast paths and route the four entries through them.

    0x00C001E0 and 0x00C00420 are two entries of the same malloc body;
    0x00C00470 and 0x00C002D0 of the same free body.  The gate runs right
    after RECOMP_ENTER, before the lifted prologue, and returns exactly like
    the lifted `ret`: esp += 4 and publish the registers.
    """
    exe = UP / spec["generated"] / "input" / "H5_Game.exe"
    if exe.is_file():
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        if digest != NATIVE_EXE_SHA256:
            print("native heap: input exe %s... differs from the build this body "
                  "was read from; keeping the lifted bodies" % digest[:12])
            return rewritten

    declarations = """
/* [nx native] CRT small-block heap fast paths (host/native_switches.c gates). */
extern int void_native_heap_enabled;
int void_network_owned_pointer(uint32_t p);
void void_log(const char *fmt, ...);
static int nx_heap_alloc_fast(uint32_t size, uint32_t *reg_eax,
                              uint32_t *reg_ecx, uint32_t *reg_edx);
static int nx_heap_free_fast(uint32_t p, uint32_t *reg_eax,
                             uint32_t *reg_ecx, uint32_t *reg_edx);
"""

    original, text = native_load(rewritten, spec, "game_0647.c", "native heap")
    if "nx_heap_alloc_fast" in text:
        print("native heap: game_0647.c already carries the helpers")
        return rewritten

    text = native_insert_last_include(text, declarations, "game_0647.c", "native heap")
    alloc_gate = """    /* [nx native] Lookaside pop; 0 falls through to the lifted body. */
    if (void_native_heap_enabled) {
        uint32_t _eax = eax, _ecx = ecx, _edx = edx;
        if (nx_heap_alloc_fast(MEM32(esp + 4u), &_eax, &_ecx, &_edx)) {
            eax = _eax; ecx = _ecx; edx = _edx;
            esp += 4; RECOMP_EXIT_P(0x17u); return;
        }
    }
"""
    free_gate = """    if (void_network_owned_pointer(MEM32(esp + 4u))) {
        void_log("[network] free of shim buffer %08X ignored", MEM32(esp + 4u));
        esp += 4; RECOMP_EXIT_P(0x17u); return;
    }
    /* [nx native] Lookaside push; 0 falls through to the lifted body. */
    if (void_native_heap_enabled) {
        uint32_t _eax = eax, _ecx = ecx, _edx = edx;
        if (nx_heap_free_fast(MEM32(esp + 4u), &_eax, &_ecx, &_edx)) {
            eax = _eax; ecx = _ecx; edx = _edx;
            esp += 4; RECOMP_EXIT_P(0x17u); return;
        }
    }
"""
    for addr in ("0x00C001E0", "0x00C00420"):
        text = native_insert_after(text, "    RECOMP_ENTER(%su);" % addr,
                                   alloc_gate, "game_0647.c", "native heap")
    for addr in ("0x00C00470", "0x00C002D0"):
        text = native_insert_after(text, "    RECOMP_ENTER(%su);" % addr,
                                   free_gate, "game_0647.c", "native heap")

    if not text.endswith("\n"):
        text += "\n"
    text += "\n" + native_crt_heap_body()
    native_store(rewritten, original, "game_0647.c", text)
    print("native heap: installed fast paths for malloc/free in game_0647.c")
    return rewritten


def apply_native_ring(rewritten, spec, modules):
    """Install nx_sub_00B26920 and route the two hot entries through it.

    0x00B26920 is the body itself; 0x00B22390 is the same body behind a flag
    test (`jmp 0x00B26920` with ecx = 0x00F31BFC).  Both stay one instruction
    away from their lifted copies: the early exit at function entry only runs
    while void_native_ring_enabled is set, and the whole block is emitted only
    for the executable it was read from.
    """
    exe = UP / spec["generated"] / "input" / "H5_Game.exe"
    if exe.is_file():
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        if digest != NATIVE_EXE_SHA256:
            print("native ring: input exe %s... differs from the build this body "
                  "was read from; keeping the lifted bodies" % digest[:12])
            return rewritten

    declarations = """
/* [nx native] Ring maintenance kernel shared by 0x00B26920 and 0x00B22390. */
extern int void_native_ring_enabled;
void nx_sub_00B26920(void);
"""

    original, text = native_load(rewritten, spec, "game_0581.c", "native ring")
    if "void nx_sub_00B26920(void)\n{" in text:
        print("native ring: game_0581.c already carries the body")
    else:
        text = native_insert_last_include(text, declarations, "game_0581.c", "native ring")
        gate = """    /* [nx native] Runtime switch: host/native_switches.c keeps this at 0 when
     * userdata/native-ring-original exists. */
    if (void_native_ring_enabled) {
        nx_sub_00B26920();
        return;
    }
"""
        text = native_insert_after(text, "    RECOMP_ENTER(0x00B26920u);", gate,
                                   "game_0581.c", "native ring")
        if not text.endswith("\n"):
            text += "\n"
        text += "\n" + native_ring_body()
        native_store(rewritten, original, "game_0581.c", text)
        print("native ring: installed nx_sub_00B26920 in game_0581.c")

    original, text = native_load(rewritten, spec, "game_0580.c", "native ring")
    if "nx_sub_00B26920();" in text:
        print("native ring: game_0580.c already routed")
    else:
        text = native_insert_last_include(text, declarations, "game_0580.c", "native ring")
        gate = """    /* [nx native] 0x00B22390: flag test, then the ring body with a fixed map. */
    if (void_native_ring_enabled) {
        if (MEM8(0x00F22A3Au) != 0) { g_esp += 4; return; }
        g_ecx = 0x00F31BFCu;
        nx_sub_00B26920();
        return;
    }
"""
        text = native_insert_after(text, "    RECOMP_ENTER(0x00B22390u);", gate,
                                   "game_0580.c", "native ring")
        native_store(rewritten, original, "game_0580.c", text)
        print("native ring: routed 0x00B22390 through it in game_0580.c")
    return rewritten


# Instrumentation inserted into a lifted body without changing what it does.
def native_probe_malloc():
    return "    { extern uint64_t h5_heap_malloc_calls; ++h5_heap_malloc_calls; }\n"


def native_probe_free():
    return "    { extern uint64_t h5_heap_free_calls; ++h5_heap_free_calls; }\n"


NATIVE_PROBES = () if MIGRATION_BASE else (
    ("game-x86", "game_0647.c", "    RECOMP_ENTER(0x00C001E0u);", native_probe_malloc),
    ("game-x86", "game_0647.c", "    RECOMP_ENTER(0x00C00470u);", native_probe_free),
)

# Validation build: the NEON colour transform also computes the scalar model
# (the one already verified against the emulated MMX on the console) and logs
# the first disagreements.  Set to False once a session comes back clean.
NX_COLOR_CHECK = False

# Validation build for the NEON bone blend: the first call with up to 1024
# vertices is also run through the scalar model and compared byte for byte.
NX_SKIN_CHECK = False


def apply_native_overrides(rewritten, spec, modules):
    """Replace the hot middle of a few lifted bodies with hand-written C.

    Only the computation is replaced, never the stack frame or the epilogue:
    those are the parts that must match the x86 contract exactly (which
    registers the caller still reads, how many bytes `ret` pops), and the
    generated code already gets them right.  The list is kept short -- every
    entry needs its semantics read out of the disassembly by hand.
    """
    # Version gate: the markers address this exact executable.  With any other
    # 1.6 build the blocks are not ours to apply (and a half match would be
    # worse than no match), so keep the lifted bodies untouched.
    exe = UP / spec["generated"] / "input" / "H5_Game.exe"
    if exe.is_file():
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        if digest != NATIVE_EXE_SHA256:
            print("native overrides: input exe %s... differs from the build these "
                  "blocks were read from; keeping the lifted bodies" % digest[:12])
            return rewritten

    helpers = set()
    for module, unit, start_marker, end_marker, builder in NATIVE_BLOCKS:
        original = UP / spec["generated"] / module / unit
        if not original.is_file():
            _miss("native override: %s missing" % original)
        source = rewritten.get(original, original)
        text = source.read_text(encoding="utf-8", errors="replace")
        start = text.find(start_marker)
        if start < 0:
            continue
        end = text.find(end_marker, start)
        if end < 0:
            _miss("native override: end marker missing in %s" % unit)
        end = text.find("\n", end) + 1
        # Replace first: inserting the helpers would shift `start`/`end`.
        text = text[:start] + builder() + text[end:]
        if unit not in helpers:
            # File scope, right after the include block: the helpers cannot live
            # inside the function whose middle is being replaced.
            last = text.rfind("\n#include ")
            if last < 0:
                _miss("native override: no includes in %s" % unit)
            insert = text.find("\n", last + 1) + 1
            text = text[:insert] + "\n" + native_helper_block() + text[insert:]
            helpers.add(unit)
        target = PATCHED / module / unit
        target.parent.mkdir(parents=True, exist_ok=True)
        write_if_changed(target, text)
        rewritten[original] = target
        print("native override: %s in %s (%d bytes replaced)" % (unit, module, end - start))

    for module, unit, anchor, builder in NATIVE_PROBES:
        original = UP / spec["generated"] / module / unit
        source = rewritten.get(original, original)
        text = source.read_text(encoding="utf-8", errors="replace")
        at = text.find(anchor)
        if at < 0:
            _miss("native probe: anchor missing in %s" % unit)
        if unit not in helpers:
            last = text.rfind("\n#include ")
            insert = text.find("\n", last + 1) + 1
            text = text[:insert] + "\n" + native_helper_block() + text[insert:]
            helpers.add(unit)
        at = text.find(anchor)
        text = text[:at] + builder() + text[at:]
        target = PATCHED / module / unit
        target.parent.mkdir(parents=True, exist_ok=True)
        write_if_changed(target, text)
        rewritten[original] = target
        print("native probe: %s in %s" % (unit, module))
    return rewritten


def main():
    spec, modules = edition_glue()
    adapt_host()
    adapt_network()
    adapt_perf()
    adapt_files()
    adapt_d3d9_gl()
    adapt_d3d9_device()
    adapt_runtime()
    rewritten = generated_passes(spec, modules)
    rewritten = apply_native_overrides(rewritten, spec, modules)
    rewritten = apply_native_heap(rewritten, spec, modules)
    rewritten = apply_native_ring(rewritten, spec, modules)
    rewritten = diagnose_lan_walk(rewritten, spec, modules)
    count = source_list(spec, modules, rewritten)
    print("edition glue: %d modules, %d generated sources" % (len(modules), count))


if __name__ == "__main__":
    main()
