/* [rt] GL command stream player: see gl_record.h.
 *
 * The guest thread appends one h5_cmd per GL call.  At the end of a frame it
 * publishes the buffer and continues recording the next frame into the other
 * one; this thread plays the published commands with the real GL, blits the
 * backbuffer and swaps.  The EGL context is owned by whichever thread is
 * currently using it: the guest only takes it for a call that needs a result
 * (h5_rec_drain), and gives it back at the next submit.
 */
#define _GNU_SOURCE
#define H5_GL_RECORD_IMPL
#include "gl_record.h"
#include <pthread.h>
#include <stdlib.h>
#include <stdio.h>
#include <time.h>
#include "host.h"

#define H5_QUEUES 2u
#define H5_QCAP 49152u
#define H5_BLOBCAP (8u << 20)

int h5_rec_on;
h5_cmd *h5_q;
uint32_t h5_q_n, h5_q_cap;
uint8_t *h5_blob;
uint32_t h5_blob_n, h5_blob_cap;

/* Published chunk metadata, indexed by queue buffer. */
typedef struct {
    uint32_t n, blob_n, frame;   /* frame != 0: the chunk ends the frame */
} chunk_meta;

static h5_cmd *qtmp[H5_QUEUES];
static uint8_t *btmp[H5_QUEUES];
static chunk_meta meta[H5_QUEUES];
static int qcur, qfree[H5_QUEUES];
static int pend[H5_QUEUES], pend_head, pend_n;

static pthread_mutex_t mx = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv_work = PTHREAD_COND_INITIALIZER;
static pthread_cond_t cv_done = PTHREAD_COND_INITIALIZER;
static pthread_t player, watchdog;
static int running, started;
static int owner;            /* 0 nobody, 1 guest, 2 player */
static int flush_req;
static uint32_t flush_want, flush_done;
static uint32_t submitted, frames_done;
static EGLDisplay egl_dpy;
static EGLSurface egl_surf;
static EGLContext egl_ctx;
static void (*boundary)(void);

/* Deferred occlusion-query results: the guest polls, the player reads the GL
 * query when it plays that point of the stream and stores the answer here. */
#define H5_QUERY_SLOTS 64
typedef struct {
    GLuint id;
    volatile uint32_t value, done, pending, queued_frame;
} h5_query_slot;
static h5_query_slot qslots[H5_QUERY_SLOTS];
uint32_t h5_rec_frame_no;

static uint64_t st_cmds, st_blob, st_drains, st_direct, st_play_ns, st_swap_ns, st_chunks;

/* Watchdog: what the player is doing, so a guest stuck waiting can name it. */
static int trace_ops;   /* H5_RT_TRACE: log every command and each handoff */
static volatile int player_op;
static volatile uint32_t player_frame;
static const char *op_name(int op)
{
    switch (op) {
    case -2: return "present/boundary";
    case -3: return "present/swap";
    case -4: return "idle";
    case H5OP_ACTIVETEXTURE: return "glActiveTexture";
    case H5OP_BINDTEXTURE: return "glBindTexture";
    case H5OP_BINDSAMPLER: return "glBindSampler";
    case H5OP_BINDBUFFER: return "glBindBuffer";
    case H5OP_BINDVERTEXARRAY: return "glBindVertexArray";
    case H5OP_BINDFRAMEBUFFER: return "glBindFramebuffer";
    case H5OP_FRAMEBUFFERTEXTURE2D: return "glFramebufferTexture2D";
    case H5OP_FRAMEBUFFERTEXTURELAYER: return "glFramebufferTextureLayer";
    case H5OP_DRAWBUFFERS: return "glDrawBuffers";
    case H5OP_READBUFFER: return "glReadBuffer";
    case H5OP_ENABLE: return "glEnable";
    case H5OP_DISABLE: return "glDisable";
    case H5OP_BLENDFUNCSEPARATE: return "glBlendFuncSeparate";
    case H5OP_BLENDEQUATIONSEPARATE: return "glBlendEquationSeparate";
    case H5OP_BLENDCOLOR: return "glBlendColor";
    case H5OP_COLORMASK: return "glColorMask";
    case H5OP_COLORMASKI: return "glColorMaski";
    case H5OP_DEPTHFUNC: return "glDepthFunc";
    case H5OP_DEPTHMASK: return "glDepthMask";
    case H5OP_DEPTHRANGE: return "glDepthRangef";
    case H5OP_CULLFACE: return "glCullFace";
    case H5OP_FRONTFACE: return "glFrontFace";
    case H5OP_POLYGONOFFSET: return "glPolygonOffset";
    case H5OP_STENCILFUNCSEPARATE: return "glStencilFuncSeparate";
    case H5OP_STENCILOPSEPARATE: return "glStencilOpSeparate";
    case H5OP_STENCILMASK: return "glStencilMask";
    case H5OP_VIEWPORT: return "glViewport";
    case H5OP_SCISSOR: return "glScissor";
    case H5OP_USEPROGRAM: return "glUseProgram";
    case H5OP_PIXELSTOREI: return "glPixelStorei";
    case H5OP_VERTEXATTRIBPOINTER: return "glVertexAttribPointer";
    case H5OP_VERTEXATTRIBDIVISOR: return "glVertexAttribDivisor";
    case H5OP_ENABLEATTRIB: return "glEnableVertexAttribArray";
    case H5OP_DISABLEATTRIB: return "glDisableVertexAttribArray";
    case H5OP_VERTEXATTRIB4F: return "glVertexAttrib4f";
    case H5OP_UNIFORM1F: return "glUniform1f";
    case H5OP_UNIFORM1I: return "glUniform1i";
    case H5OP_UNIFORM2F: return "glUniform2f";
    case H5OP_UNIFORM4F: return "glUniform4f";
    case H5OP_UNIFORM1IV: return "glUniform1iv";
    case H5OP_UNIFORM4FV: return "glUniform4fv";
    case H5OP_UNIFORM4IV: return "glUniform4iv";
    case H5OP_UNIFORMMATRIX4FV: return "glUniformMatrix4fv";
    case H5OP_DRAWARRAYS: return "glDrawArrays";
    case H5OP_DRAWARRAYSINSTANCED: return "glDrawArraysInstanced";
    case H5OP_DRAWELEMENTS: return "glDrawElements";
    case H5OP_DRAWELEMENTSBASEVERTEX: return "glDrawElementsBaseVertex";
    case H5OP_DRAWRANGEELEMENTSBASEVERTEX: return "glDrawRangeElementsBaseVertex";
    case H5OP_DRAWELEMENTSINSTANCEDBASEVERTEX: return "glDrawElementsInstancedBaseVertex";
    case H5OP_CLEAR: return "glClear";
    case H5OP_CLEARCOLOR: return "glClearColor";
    case H5OP_CLEARDEPTHF: return "glClearDepthf";
    case H5OP_CLEARSTENCIL: return "glClearStencil";
    case H5OP_BLITFRAMEBUFFER: return "glBlitFramebuffer";
    case H5OP_TEXPARAMETERI: return "glTexParameteri";
    case H5OP_TEXSTORAGE2D: return "glTexStorage2D";
    case H5OP_TEXSTORAGE3D: return "glTexStorage3D";
    case H5OP_GENERATEMIPMAP: return "glGenerateMipmap";
    case H5OP_TEXSUBIMAGE2D: return "glTexSubImage2D";
    case H5OP_COMPRESSEDTEXSUBIMAGE2D: return "glCompressedTexSubImage2D";
    case H5OP_BUFFERDATA: return "glBufferData";
    case H5OP_BUFFERSUBDATA: return "glBufferSubData";
    case H5OP_BEGINQUERY: return "glBeginQuery";
    case H5OP_ENDQUERY: return "glEndQuery";
    case H5OP_QUERY_POLL: return "glGetQueryObjectuiv(poll)";
    case H5OP_CHECK_FBO: return "glCheckFramebufferStatus";
    case H5OP_EVENT_END: return "glFenceSync(event)";
    case H5OP_EVENT_POLL: return "glClientWaitSync(event)";
    case H5OP_PRESENT: return "present";
    default: return "?";
    }
}

/* Wait for the player, reporting what it is doing once every 5 s. */
static void wait_player(pthread_cond_t *cv, int what)
{
    struct timespec deadline;
    clock_gettime(CLOCK_REALTIME, &deadline);
    deadline.tv_sec += 5;
    while (pthread_cond_timedwait(cv, &mx, &deadline) == ETIMEDOUT) {
        void_log("[rt] guest stuck waiting %s: player is in %s (chunk frame %u, %u queued)",
                 what == 0 ? "for the drain" : "at submit", op_name(player_op),
                 player_frame, pend_n);
        clock_gettime(CLOCK_REALTIME, &deadline);
        deadline.tv_sec += 5;
    }
}
static uint64_t st_play_ns_all, st_swap_ns_all, st_frames_all;

/* ------------------------------------------------------------------ queue */
static void publish_locked(int end_of_frame)
{
    /* The guest fills qcur; it may publish only if the buffer it will fill next
     * is already played, so nothing it is about to overwrite is still read. */
    while (!qfree[qcur ^ 1]) wait_player(&cv_done, 1);
    int b = qcur;
    meta[b].n = h5_q_n;
    meta[b].blob_n = h5_blob_n;
    meta[b].frame = end_of_frame ? ++submitted : 0;
    qfree[b] = 0;
    pend[(pend_head + pend_n) % H5_QUEUES] = b;
    ++pend_n;
    qcur = b ^ 1;
    h5_q = qtmp[qcur];
    h5_q_n = 0;
    h5_blob = btmp[qcur];
    h5_blob_n = 0;
    pthread_cond_broadcast(&cv_work);
}

void h5_rec_push_slow(const h5_cmd *c)
{
    if (!h5_rec_on) return;
    /* Full: play the prefix, which also switches to the other buffer. */
    h5_rec_drain();
    if (h5_q_n < h5_q_cap) h5_q[h5_q_n++] = *c;
}

void *h5_rec_blob_slow(const void *src, uint32_t len)
{
    if (!h5_rec_on) return NULL;
    h5_rec_drain();
    if (len > h5_blob_cap) return NULL;
    void *dst = h5_blob;
    memcpy(dst, src, len);
    h5_blob_n = len;
    return dst;
}

/* Which call sites still need the context, for the periodic log. */
#define H5_DRAIN_SITES 128
static struct { int line; uint64_t n; } drain_sites[H5_DRAIN_SITES];
static uint64_t drain_site_other;

void h5_rec_drain_site(int line)
{
    if (trace_ops) void_log("[rt] drain site %d", line);
    int known = 0;
    for (int i = 0; i < H5_DRAIN_SITES; ++i) {
        if (drain_sites[i].line == line) { ++drain_sites[i].n; known = 1; break; }
    }
    if (!known) {
        for (int i = 0; i < H5_DRAIN_SITES; ++i) {
            if (!drain_sites[i].line) { drain_sites[i].line = line; drain_sites[i].n = 1; known = 1; break; }
        }
    }
    if (!known) ++drain_site_other;
    h5_rec_drain();
    /* Nothing may block between this line and the call it belongs to. */
    if (trace_ops) void_log("[rt] drain site %d: direct call next", line);
}

void h5_rec_drain_report(void)
{
    int best[3] = {-1, -1, -1};
    for (int i = 0; i < H5_DRAIN_SITES; ++i) {
        if (!drain_sites[i].n) continue;
        for (int b = 0; b < 3; ++b) {
            if (best[b] < 0 || drain_sites[i].n > drain_sites[best[b]].n) {
                for (int m = 2; m > b; --m) best[m] = best[m - 1];
                best[b] = i;
                break;
            }
        }
    }
    for (int b = 0; b < 3; ++b) {
        if (best[b] < 0) break;
        void_log("[rt] drain site gl_record.h:%d x%llu", drain_sites[best[b]].line,
                 (unsigned long long)drain_sites[best[b]].n);
        drain_sites[best[b]].n = 0;
    }
    for (int i = 0; i < H5_DRAIN_SITES; ++i) drain_sites[i].n = 0;
    if (drain_site_other) void_log("[rt] drain sites: %llu untracked", (unsigned long long)drain_site_other);
    drain_site_other = 0;
}

void h5_rec_drain(void)
{
    if (!h5_rec_on) return;
    pthread_mutex_lock(&mx);
    if (owner == 1 && h5_q_n == 0) {
        pthread_mutex_unlock(&mx);
        return;
    }
    /* Release first: the player can only take the context while owner is 0. */
    if (owner == 1) {
        pthread_mutex_unlock(&mx);
        eglMakeCurrent(egl_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        pthread_mutex_lock(&mx);
        owner = 0;
        pthread_cond_broadcast(&cv_done);
    }
    if (h5_q_n) publish_locked(0);
    uint32_t want = ++flush_want;
    flush_req = 1;
    pthread_cond_broadcast(&cv_work);
    pthread_cond_broadcast(&cv_done);
    while (flush_done < want || owner != 0) wait_player(&cv_done, 0);
    owner = 1;
    pthread_mutex_unlock(&mx);
    if (trace_ops) void_log("[rt] drain: taking the context back");
    EGLBoolean ok = eglMakeCurrent(egl_dpy, egl_surf, egl_surf, egl_ctx);
    if (trace_ops) void_log("[rt] drain: context back (%d)", (int)ok);
    ++st_drains;
}

void h5_rec_submit_frame(void)
{
    if (!h5_rec_on) return;
    pthread_mutex_lock(&mx);
    if (owner == 1) {
        pthread_mutex_unlock(&mx);
        if (trace_ops) void_log("[rt] submit: releasing the context");
        eglMakeCurrent(egl_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        pthread_mutex_lock(&mx);
        owner = 0;
        pthread_cond_broadcast(&cv_done);
    }
    if (trace_ops) void_log("[rt] submit: publishing");
    publish_locked(1);
    if (trace_ops) void_log("[rt] submit: published");
    ++h5_rec_frame_no;
    pthread_mutex_unlock(&mx);
}

/* Pause recording for code that mixes recorded calls with raw ones fetched
 * through eglGetProcAddress: the queued prefix is played, the guest keeps the
 * context, and everything until h5_rec_resume() runs directly in order. */
void h5_rec_suspend(void)
{
    if (!h5_rec_on) return;
    h5_rec_drain();
    h5_rec_on = 0;
}

void h5_rec_resume(void)
{
    if (started) h5_rec_on = 1;
}

void h5_rec_set_boundary(void (*fn)(void)) { boundary = fn; }

void h5_rec_stats(uint64_t *cmds, uint64_t *blob_bytes, uint64_t *drains,
                  uint64_t *direct, double *play_ms)
{
    pthread_mutex_lock(&mx);
    *cmds = st_cmds;
    *blob_bytes = st_blob;
    *drains = st_drains;
    *direct = st_direct;
    *play_ms = (double)st_play_ns / 1e6;
    st_cmds = st_blob = st_drains = st_direct = st_play_ns = 0;
    pthread_mutex_unlock(&mx);
}

static void push_query_poll(int slot, GLuint id)
{
    h5_cmd c = { H5OP_QUERY_POLL, 2, 0, { id, (uint64_t)slot }, NULL };
    h5_rec_push(&c);
}

/* NOT USED: answering a D3D9 query a frame later deadlocks any app that spins
 * in GetData until it sees D3D_OK -- the answer needs a *future* present, and
 * the app never gets there.  Kept as the shape a safe version would take: the
 * poll would have to pump the queue itself (h5_rec_drain) before answering.
 * d3d9_resource.c therefore keeps the direct path. */
int h5_rec_query_poll(GLuint id, GLuint *value)
{
    if (!h5_rec_on) return 0;
    int spare = -1;
    for (int i = 0; i < H5_QUERY_SLOTS; ++i) {
        if (qslots[i].id == id) {
            if (qslots[i].done) { --qslots[i].done; *value = qslots[i].value; return 1; }
            if (qslots[i].queued_frame == h5_rec_frame_no) return 0;
            qslots[i].queued_frame = h5_rec_frame_no;
            push_query_poll(i, id);
            return 0;
        }
        if (!qslots[i].id && spare < 0) spare = i;
    }
    if (spare < 0) return 0;
    qslots[spare].id = id;
    qslots[spare].value = qslots[spare].done = 0;
    qslots[spare].queued_frame = h5_rec_frame_no;
    push_query_poll(spare, id);
    return 0;
}

/* Event queries: same deadlock as the occlusion poll above (Issue replaces the
 * fence every frame, so it is never observed), so d3d9_resource.c keeps the
 * direct glFenceSync/glClientWaitSync path.  Unused. */
static GLsync ev_fence;
static volatile uint32_t ev_done, ev_queued_frame;

void h5_rec_event_mark(void)
{
    if (!h5_rec_on) return;
    h5_cmd c = { H5OP_EVENT_END, 0, 0, { 0 }, NULL };
    h5_rec_push(&c);
}

int h5_rec_event_poll(void)
{
    if (!h5_rec_on) return 0;
    if (ev_done) { --ev_done; return 1; }
    if (ev_queued_frame == h5_rec_frame_no) return 0;
    ev_queued_frame = h5_rec_frame_no;
    h5_cmd c = { H5OP_EVENT_POLL, 0, 0, { 0 }, NULL };
    h5_rec_push(&c);
    return 0;
}

/* --------------------------------------------------------------- formats */
static uint32_t texel_bytes(GLenum f, GLenum t)
{
    switch (f) {
    case GL_RGBA: case GL_BGRA_EXT: case GL_RGBA_INTEGER:
        switch (t) {
        case GL_UNSIGNED_BYTE: return 4;
        case GL_UNSIGNED_SHORT_4_4_4_4: case GL_UNSIGNED_SHORT_5_5_5_1:
        case GL_UNSIGNED_INT_2_10_10_10_REV: case GL_UNSIGNED_SHORT: return 4;
        case GL_FLOAT: return 16;
        case GL_HALF_FLOAT: return 8;
        case GL_UNSIGNED_INT: return 16;
        case GL_SHORT: return 8;
        }
        return 0;
    case GL_RGB: case GL_RGB_INTEGER:
        switch (t) {
        case GL_UNSIGNED_BYTE: return 3;
        case GL_UNSIGNED_SHORT_5_6_5: return 2;
        case GL_FLOAT: return 12;
        case GL_HALF_FLOAT: return 6;
        case GL_UNSIGNED_SHORT: return 6;
        }
        return 0;
    case GL_RG: case GL_RG_INTEGER:
        switch (t) {
        case GL_UNSIGNED_BYTE: return 2;
        case GL_FLOAT: return 8;
        case GL_HALF_FLOAT: return 4;
        case GL_UNSIGNED_SHORT: return 4;
        }
        return 0;
    case GL_RED: case GL_RED_INTEGER:
        switch (t) {
        case GL_UNSIGNED_BYTE: return 1;
        case GL_UNSIGNED_SHORT: return 2;
        case GL_FLOAT: return 4;
        case GL_HALF_FLOAT: return 2;
        case GL_UNSIGNED_INT: return 4;
        }
        return 0;
    case GL_ALPHA: case GL_LUMINANCE:
        return t == GL_UNSIGNED_BYTE ? 1u : 0u;
    case GL_LUMINANCE_ALPHA:
        return t == GL_UNSIGNED_BYTE ? 2u : 0u;
    case GL_DEPTH_COMPONENT:
        switch (t) {
        case GL_UNSIGNED_INT: case GL_FLOAT: return 4;
        case GL_UNSIGNED_SHORT: return 2;
        }
        return 0;
    case GL_DEPTH_STENCIL:
        switch (t) {
        case GL_UNSIGNED_INT_24_8: return 4;
        case GL_FLOAT_32_UNSIGNED_INT_24_8_REV: return 8;
        }
        return 0;
    }
    return 0;
}

uint32_t h5_rec_image_size(GLenum format, GLenum type, GLsizei w, GLsizei h, GLsizei d)
{
    if (w <= 0 || h <= 0 || d <= 0) return 0;
    uint32_t bpp = texel_bytes(format, type);
    if (!bpp) return 0;
    uint64_t bytes = (uint64_t)bpp * (uint64_t)w * (uint64_t)h * (uint64_t)d;
    if (bytes > (64u << 20)) return 0;
    return (uint32_t)bytes;
}

/* ------------------------------------------------------------------ play */
static void play(const h5_cmd *c)
{
    const uint64_t *a = c->a;
    switch (c->op) {
    case H5OP_ACTIVETEXTURE: glActiveTexture((GLenum)a[0]); break;
    case H5OP_BINDTEXTURE: glBindTexture((GLenum)a[0], (GLuint)a[1]); break;
    case H5OP_BINDSAMPLER: glBindSampler((GLuint)a[0], (GLuint)a[1]); break;
    case H5OP_BINDBUFFER: glBindBuffer((GLenum)a[0], (GLuint)a[1]); break;
    case H5OP_BINDVERTEXARRAY: glBindVertexArray((GLuint)a[0]); break;
    case H5OP_BINDFRAMEBUFFER: glBindFramebuffer((GLenum)a[0], (GLuint)a[1]); break;
    case H5OP_FRAMEBUFFERTEXTURE2D:
        glFramebufferTexture2D((GLenum)a[0], (GLenum)a[1], (GLenum)a[2], (GLuint)a[3], (GLint)(int64_t)a[4]); break;
    case H5OP_FRAMEBUFFERTEXTURELAYER:
        glFramebufferTextureLayer((GLenum)a[0], (GLenum)a[1], (GLuint)a[2], (GLint)(int64_t)a[3], (GLint)(int64_t)a[4]); break;
    case H5OP_DRAWBUFFERS: glDrawBuffers((GLsizei)(int64_t)a[0], (const GLenum *)c->blob); break;
    case H5OP_READBUFFER: glReadBuffer((GLenum)a[0]); break;
    case H5OP_ENABLE: glEnable((GLenum)a[0]); break;
    case H5OP_DISABLE: glDisable((GLenum)a[0]); break;
    case H5OP_BLENDFUNCSEPARATE:
        glBlendFuncSeparate((GLenum)a[0], (GLenum)a[1], (GLenum)a[2], (GLenum)a[3]); break;
    case H5OP_BLENDEQUATIONSEPARATE: glBlendEquationSeparate((GLenum)a[0], (GLenum)a[1]); break;
    case H5OP_BLENDCOLOR: glBlendColor(h5_fr(a[0]), h5_fr(a[1]), h5_fr(a[2]), h5_fr(a[3])); break;
    case H5OP_COLORMASK:
        glColorMask((GLboolean)a[0], (GLboolean)a[1], (GLboolean)a[2], (GLboolean)a[3]); break;
    case H5OP_COLORMASKI:
        glColorMaski((GLuint)a[0], (GLboolean)a[1], (GLboolean)a[2], (GLboolean)a[3], (GLboolean)a[4]); break;
    case H5OP_DEPTHFUNC: glDepthFunc((GLenum)a[0]); break;
    case H5OP_DEPTHMASK: glDepthMask((GLboolean)a[0]); break;
    case H5OP_DEPTHRANGE: glDepthRangef(h5_fr(a[0]), h5_fr(a[1])); break;
    case H5OP_CULLFACE: glCullFace((GLenum)a[0]); break;
    case H5OP_FRONTFACE: glFrontFace((GLenum)a[0]); break;
    case H5OP_POLYGONOFFSET: glPolygonOffset(h5_fr(a[0]), h5_fr(a[1])); break;
    case H5OP_STENCILFUNCSEPARATE:
        glStencilFuncSeparate((GLenum)a[0], (GLenum)a[1], (GLint)(int64_t)a[2], (GLuint)a[3]); break;
    case H5OP_STENCILOPSEPARATE:
        glStencilOpSeparate((GLenum)a[0], (GLenum)a[1], (GLenum)a[2], (GLenum)a[3]); break;
    case H5OP_STENCILMASK: glStencilMask((GLuint)a[0]); break;
    case H5OP_VIEWPORT:
        glViewport((GLint)(int64_t)a[0], (GLint)(int64_t)a[1], (GLsizei)(int64_t)a[2], (GLsizei)(int64_t)a[3]); break;
    case H5OP_SCISSOR:
        glScissor((GLint)(int64_t)a[0], (GLint)(int64_t)a[1], (GLsizei)(int64_t)a[2], (GLsizei)(int64_t)a[3]); break;
    case H5OP_USEPROGRAM: glUseProgram((GLuint)a[0]); break;
    case H5OP_PIXELSTOREI: glPixelStorei((GLenum)a[0], (GLint)(int64_t)a[1]); break;
    case H5OP_VERTEXATTRIBPOINTER:
        glVertexAttribPointer((GLuint)a[0], (GLint)(int64_t)a[1], (GLenum)a[2], (GLboolean)a[3],
                              (GLsizei)(int64_t)a[4], (const void *)(uintptr_t)a[5]); break;
    case H5OP_VERTEXATTRIBDIVISOR: glVertexAttribDivisor((GLuint)a[0], (GLuint)a[1]); break;
    case H5OP_ENABLEATTRIB: glEnableVertexAttribArray((GLuint)a[0]); break;
    case H5OP_DISABLEATTRIB: glDisableVertexAttribArray((GLuint)a[0]); break;
    case H5OP_VERTEXATTRIB4F:
        glVertexAttrib4f((GLuint)a[0], h5_fr(a[1]), h5_fr(a[2]), h5_fr(a[3]), h5_fr(a[4])); break;
    case H5OP_UNIFORM1F: glUniform1f((GLint)(int64_t)a[0], h5_fr(a[1])); break;
    case H5OP_UNIFORM1I: glUniform1i((GLint)(int64_t)a[0], (GLint)(int64_t)a[1]); break;
    case H5OP_UNIFORM2F: glUniform2f((GLint)(int64_t)a[0], h5_fr(a[1]), h5_fr(a[2])); break;
    case H5OP_UNIFORM4F:
        glUniform4f((GLint)(int64_t)a[0], h5_fr(a[1]), h5_fr(a[2]), h5_fr(a[3]), h5_fr(a[4])); break;
    case H5OP_UNIFORM1IV:
        glUniform1iv((GLint)(int64_t)a[0], (GLsizei)(int64_t)a[1], (const GLint *)c->blob); break;
    case H5OP_UNIFORM4FV:
        glUniform4fv((GLint)(int64_t)a[0], (GLsizei)(int64_t)a[1], (const GLfloat *)c->blob); break;
    case H5OP_UNIFORM4IV:
        glUniform4iv((GLint)(int64_t)a[0], (GLsizei)(int64_t)a[1], (const GLint *)c->blob); break;
    case H5OP_UNIFORMMATRIX4FV:
        glUniformMatrix4fv((GLint)(int64_t)a[0], (GLsizei)(int64_t)a[1], (GLboolean)a[2],
                           (const GLfloat *)c->blob); break;
    case H5OP_DRAWARRAYS:
        glDrawArrays((GLenum)a[0], (GLint)(int64_t)a[1], (GLsizei)(int64_t)a[2]); break;
    case H5OP_DRAWARRAYSINSTANCED:
        glDrawArraysInstanced((GLenum)a[0], (GLint)(int64_t)a[1], (GLsizei)(int64_t)a[2], (GLsizei)(int64_t)a[3]); break;
    case H5OP_DRAWELEMENTS:
        glDrawElements((GLenum)a[0], (GLsizei)(int64_t)a[1], (GLenum)a[2], (const void *)(uintptr_t)a[3]); break;
    case H5OP_DRAWELEMENTSBASEVERTEX:
        glDrawElementsBaseVertex((GLenum)a[0], (GLsizei)(int64_t)a[1], (GLenum)a[2],
                                 (const void *)(uintptr_t)a[3], (GLint)(int64_t)a[4]); break;
    case H5OP_DRAWRANGEELEMENTSBASEVERTEX:
        glDrawRangeElementsBaseVertex((GLenum)a[0], (GLuint)a[1], (GLuint)a[2], (GLsizei)(int64_t)a[3],
                                      (GLenum)a[4], (const void *)(uintptr_t)a[5], (GLint)(int64_t)a[6]); break;
    case H5OP_DRAWELEMENTSINSTANCEDBASEVERTEX:
        glDrawElementsInstancedBaseVertex((GLenum)a[0], (GLsizei)(int64_t)a[1], (GLenum)a[2],
                                          (const void *)(uintptr_t)a[3], (GLsizei)(int64_t)a[4],
                                          (GLint)(int64_t)a[5]); break;
    case H5OP_CLEAR: glClear((GLbitfield)a[0]); break;
    case H5OP_CLEARCOLOR: glClearColor(h5_fr(a[0]), h5_fr(a[1]), h5_fr(a[2]), h5_fr(a[3])); break;
    case H5OP_CLEARDEPTHF: glClearDepthf(h5_fr(a[0])); break;
    case H5OP_CLEARSTENCIL: glClearStencil((GLint)(int64_t)a[0]); break;
    case H5OP_BLITFRAMEBUFFER: {
        const uint64_t *b = (const uint64_t *)c->blob;
        glBlitFramebuffer((GLint)(int64_t)b[0], (GLint)(int64_t)b[1], (GLint)(int64_t)b[2], (GLint)(int64_t)b[3],
                          (GLint)(int64_t)b[4], (GLint)(int64_t)b[5], (GLint)(int64_t)b[6], (GLint)(int64_t)b[7],
                          (GLbitfield)b[8], (GLenum)b[9]);
        break;
    }
    case H5OP_TEXPARAMETERI: glTexParameteri((GLenum)a[0], (GLenum)a[1], (GLint)(int64_t)a[2]); break;
    case H5OP_TEXSTORAGE2D:
        glTexStorage2D((GLenum)a[0], (GLsizei)(int64_t)a[1], (GLenum)a[2], (GLsizei)(int64_t)a[3], (GLsizei)(int64_t)a[4]); break;
    case H5OP_TEXSTORAGE3D:
        glTexStorage3D((GLenum)a[0], (GLsizei)(int64_t)a[1], (GLenum)a[2], (GLsizei)(int64_t)a[3],
                       (GLsizei)(int64_t)a[4], (GLsizei)(int64_t)a[5]); break;
    case H5OP_GENERATEMIPMAP: glGenerateMipmap((GLenum)a[0]); break;
    case H5OP_TEXSUBIMAGE2D:
        glTexSubImage2D((GLenum)a[0], (GLint)(int64_t)a[1], (GLint)(int64_t)a[2], (GLint)(int64_t)a[3],
                        (GLsizei)(int64_t)a[4], (GLsizei)(int64_t)a[5], (GLenum)a[6], (GLenum)a[7],
                        c->blob);
        break;
    case H5OP_COMPRESSEDTEXSUBIMAGE2D:
        glCompressedTexSubImage2D((GLenum)a[0], (GLint)(int64_t)a[1], (GLint)(int64_t)a[2], (GLint)(int64_t)a[3],
                                  (GLsizei)(int64_t)a[4], (GLsizei)(int64_t)a[5], (GLenum)a[6],
                                  (GLsizei)(int64_t)a[7], c->blob);
        break;
    case H5OP_BUFFERDATA:
        glBufferData((GLenum)a[0], (GLsizeiptr)a[1], a[1] ? c->blob : NULL, (GLenum)a[2]); break;
    case H5OP_BUFFERSUBDATA:
        glBufferSubData((GLenum)a[0], (GLintptr)a[1], (GLsizeiptr)a[2], c->blob); break;
    case H5OP_QUERY_POLL: {
        GLuint avail = 0, any = 0;
        glGetQueryObjectuiv((GLuint)a[0], GL_QUERY_RESULT_AVAILABLE, &avail);
        if (avail) {
            glGetQueryObjectuiv((GLuint)a[0], GL_QUERY_RESULT, &any);
            int i = (int)a[1];
            qslots[i].value = any;
            ++qslots[i].done;
        }
        break;
    }
    case H5OP_CHECK_FBO: {
        static int warned;
        GLenum st = glCheckFramebufferStatus(GL_FRAMEBUFFER);
        if (st != GL_FRAMEBUFFER_COMPLETE && warned++ < 20)
            void_log("[gl] framebuffer incomplete %04X (render thread)", (unsigned)st);
        break;
    }
    case H5OP_EVENT_END:
        if (ev_fence) h5_raw_delete_sync(ev_fence);
        ev_fence = h5_raw_fence_sync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
        break;
    case H5OP_EVENT_POLL:
        if (ev_fence) {
            GLenum r = h5_raw_client_wait(ev_fence, 0, 0);
            if (r == GL_ALREADY_SIGNALED || r == GL_CONDITION_SATISFIED) {
                h5_raw_delete_sync(ev_fence);
                ev_fence = 0;
                ++ev_done;
            }
        }
        break;
    case H5OP_BEGINQUERY: glBeginQuery((GLenum)a[0], (GLuint)a[1]); break;
    case H5OP_ENDQUERY: glEndQuery((GLenum)a[0]); break;
    default: break;
    }
}

static void *player_main(void *arg)
{
    (void)arg;
    for (;;) {
        pthread_mutex_lock(&mx);
        while (running && !pend_n && !flush_req) pthread_cond_wait(&cv_work, &mx);
        if (!running) {
            /* Leave the context released so the guest can take it again. */
            if (owner == 2) {
                eglMakeCurrent(egl_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
                owner = 0;
            }
            pthread_cond_broadcast(&cv_done);
            pthread_mutex_unlock(&mx);
            break;
        }
        int b = -1, end = 0, take = 0, flush = flush_req;
        uint32_t frame = 0;
        if (pend_n) {
            b = pend[pend_head];
            pend_head = (pend_head + 1) % H5_QUEUES;
            --pend_n;
            end = meta[b].frame != 0;
            frame = meta[b].frame;
        }
        /* Claim the context here, under the lock: a guest that wants it back
         * (drain) sets owner to 1, and only one thread may make it current. */
        while (owner == 1) pthread_cond_wait(&cv_done, &mx);
        if (b >= 0 && owner == 0) { owner = 2; take = 1; }
        pthread_mutex_unlock(&mx);
        if (take) eglMakeCurrent(egl_dpy, egl_surf, egl_surf, egl_ctx);
        if (b >= 0 && st_chunks < 200)
            void_log("[rt] play: buffer %d, %u cmds, blob %u, frame %u", b, meta[b].n,
                     meta[b].blob_n, frame);
        ++st_chunks;

        if (b >= 0) {
            uint64_t t0 = void_perf_now_ns();
            const h5_cmd *q = qtmp[b];
            player_frame = frame;
            int trace = trace_ops && st_chunks < 40;
            for (uint32_t i = 0; i < meta[b].n; ++i) {
                if (q[i].op == H5OP_PRESENT) {
                    player_op = -2;
                    if (boundary) boundary();
                    player_op = -3;
                    eglSwapBuffers(egl_dpy, egl_surf);
                    ++st_frames_all;
                    continue;
                }
                player_op = (int)q[i].op;
                if (trace) void_log("[rt] op %u/%u: %s", i, meta[b].n, op_name(player_op));
                play(&q[i]);
            }
            player_op = -4;
            uint64_t t1 = void_perf_now_ns();
            st_play_ns += t1 - t0;
            st_play_ns_all += t1 - t0;
            st_blob += meta[b].blob_n;
            st_cmds += meta[b].n;
            pthread_mutex_lock(&mx);
            qfree[b] = 1;
            if (end) frames_done = frame;
            pthread_cond_broadcast(&cv_done);
            pthread_mutex_unlock(&mx);
        }
        if (flush) {
            pthread_mutex_lock(&mx);
            flush_req = 0;
            flush_done = flush_want;
            if (owner == 2) {
                pthread_mutex_unlock(&mx);
                eglMakeCurrent(egl_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
                pthread_mutex_lock(&mx);
                owner = 0;
            }
            pthread_cond_broadcast(&cv_done);
            pthread_mutex_unlock(&mx);
        }
    }
    return NULL;
}

/* A guest that spins in game code never reaches a drain or a submit, so the
 * waits above stay silent.  This thread notices that frames stopped and prints
 * what the recording layer was doing when they stopped. */
static void *watchdog_main(void *arg)
{
    (void)arg;
    uint64_t last_presents = 0, quiet_s = 0;
    for (;;) {
        struct timespec t = { 0, 500000000 };
        nanosleep(&t, NULL);
        if (!running) break;
        uint64_t presents = __atomic_load_n(&st_frames_all, __ATOMIC_RELAXED);
        if (presents != last_presents) {
            last_presents = presents;
            quiet_s = 0;
            continue;
        }
        if (++quiet_s % 2) continue;          /* once a second */
        if (quiet_s != 2 && quiet_s % 60) continue;
        pthread_mutex_lock(&mx);
        void_log("[rt] no present for %llu s: %s, %u queued commands, %u pending chunks, "
                 "owner %s, flush %u, player in %s (frame %u)",
                 (unsigned long long)quiet_s, h5_rec_on ? "recording" : "direct",
                 h5_q_n, pend_n, owner == 1 ? "guest" : owner == 2 ? "player" : "nobody",
                 flush_req, op_name(player_op), player_frame);
        pthread_mutex_unlock(&mx);
    }
    return NULL;
}

int h5_rec_start(EGLDisplay dpy, EGLSurface surface, EGLContext ctx)
{
    if (started) return 1;
    for (unsigned i = 0; i < H5_QUEUES; ++i) {
        qtmp[i] = (h5_cmd *)calloc(H5_QCAP, sizeof(h5_cmd));
        btmp[i] = (uint8_t *)malloc(H5_BLOBCAP);
        if (!qtmp[i] || !btmp[i]) {
            void_log("[rt] command stream: out of memory");
            for (unsigned j = 0; j <= i; ++j) { free(qtmp[j]); free(btmp[j]); qtmp[j] = NULL; btmp[j] = NULL; }
            return 0;
        }
        qfree[i] = 1;
    }
    egl_dpy = dpy;
    egl_surf = surface;
    egl_ctx = ctx;
    qcur = 0;
    owner = 1;
    h5_q = qtmp[0];
    h5_q_cap = H5_QCAP;
    h5_q_n = 0;
    h5_blob = btmp[0];
    h5_blob_cap = H5_BLOBCAP;
    h5_blob_n = 0;
    pthread_mutex_lock(&mx);
    running = 1;
    pthread_mutex_unlock(&mx);
    if (pthread_create(&player, NULL, player_main, NULL) != 0) {
        void_log("[rt] command stream: pthread_create failed");
        pthread_mutex_lock(&mx);
        running = 0;
        pthread_mutex_unlock(&mx);
        return 0;
    }
    started = 1;
    const char *trace = getenv("H5_RT_TRACE");
    trace_ops = trace && *trace && *trace != '0';
    if (pthread_create(&watchdog, NULL, watchdog_main, NULL) != 0)
        void_log("[rt] watchdog: pthread_create failed");
    void_log("[rt] command stream: %u commands x %u buffers, %u MiB blob",
             H5_QCAP, H5_QUEUES, H5_BLOBCAP >> 20);
    return 1;
}

void h5_rec_stop(void)
{
    if (!started) return;
    pthread_mutex_lock(&mx);
    running = 0;
    pthread_cond_broadcast(&cv_work);
    pthread_mutex_unlock(&mx);
    pthread_join(player, NULL);
    pthread_join(watchdog, NULL);
    started = 0;
    h5_rec_on = 0;
}
