/* [rt] GL command stream: the guest records what it would have called, one
 * render thread plays the stream back with the real GL.
 *
 * The host layer is compiled with this header force-included: every gl* name
 * below becomes a wrapper.  With H5_RENDER_THREAD=0 (h5_rec_on == 0) a wrapper
 * calls the real function immediately, so the old single-threaded path is
 * unchanged and the layer costs one predictable branch.
 *
 * Calls that need a result (glGen*, glGet*, glMapBufferRange, glDelete*, ...)
 * cannot be replayed later: h5_rec_drain() runs the queued prefix, hands the
 * EGL context back to the guest, and the call runs directly.  Calls with
 * pointer data (uniforms, buffer stores, texture uploads) copy their payload
 * into a per-frame blob arena so the render thread never reads guest memory
 * that the guest may already be rewriting. */
#ifndef H5_GL_RECORD_H
#define H5_GL_RECORD_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <GLES3/gl32.h>
#include <GLES2/gl2ext.h>
#include <EGL/egl.h>

#define H5_REC_ARGS 8

typedef struct h5_cmd {
    uint16_t op;
    uint16_t n;
    uint32_t len;
    uint64_t a[H5_REC_ARGS];
    const void *blob;
} h5_cmd;

enum {
    H5OP_NONE = 0,
    H5OP_ACTIVETEXTURE, H5OP_BINDTEXTURE, H5OP_BINDSAMPLER, H5OP_BINDBUFFER,
    H5OP_BINDVERTEXARRAY, H5OP_BINDFRAMEBUFFER, H5OP_FRAMEBUFFERTEXTURE2D,
    H5OP_FRAMEBUFFERTEXTURELAYER, H5OP_DRAWBUFFERS, H5OP_READBUFFER,
    H5OP_ENABLE, H5OP_DISABLE, H5OP_BLENDFUNCSEPARATE, H5OP_BLENDEQUATIONSEPARATE,
    H5OP_BLENDCOLOR, H5OP_COLORMASK, H5OP_COLORMASKI, H5OP_DEPTHFUNC,
    H5OP_DEPTHMASK, H5OP_DEPTHRANGE, H5OP_CULLFACE, H5OP_FRONTFACE,
    H5OP_POLYGONOFFSET, H5OP_STENCILFUNCSEPARATE, H5OP_STENCILOPSEPARATE,
    H5OP_STENCILMASK, H5OP_VIEWPORT, H5OP_SCISSOR, H5OP_USEPROGRAM,
    H5OP_PIXELSTOREI,
    H5OP_VERTEXATTRIBPOINTER, H5OP_VERTEXATTRIBDIVISOR, H5OP_ENABLEATTRIB,
    H5OP_DISABLEATTRIB, H5OP_VERTEXATTRIB4F,
    H5OP_UNIFORM1F, H5OP_UNIFORM1I, H5OP_UNIFORM2F, H5OP_UNIFORM4F,
    H5OP_UNIFORM1IV, H5OP_UNIFORM4FV, H5OP_UNIFORM4IV, H5OP_UNIFORMMATRIX4FV,
    H5OP_DRAWARRAYS, H5OP_DRAWARRAYSINSTANCED, H5OP_DRAWELEMENTS,
    H5OP_DRAWELEMENTSBASEVERTEX, H5OP_DRAWRANGEELEMENTSBASEVERTEX,
    H5OP_DRAWELEMENTSINSTANCEDBASEVERTEX,
    H5OP_CLEAR, H5OP_CLEARCOLOR, H5OP_CLEARDEPTHF, H5OP_CLEARSTENCIL,
    H5OP_BLITFRAMEBUFFER,
    H5OP_TEXPARAMETERI, H5OP_TEXSTORAGE2D, H5OP_TEXSTORAGE3D, H5OP_GENERATEMIPMAP,
    H5OP_TEXSUBIMAGE2D, H5OP_COMPRESSEDTEXSUBIMAGE2D,
    H5OP_BUFFERDATA, H5OP_BUFFERSUBDATA,
    H5OP_BEGINQUERY, H5OP_ENDQUERY, H5OP_QUERY_POLL, H5OP_CHECK_FBO,
    H5OP_EVENT_END, H5OP_EVENT_POLL,
    H5OP_PRESENT
};

/* h5_rec_on: recording is live (render thread present).  h5_q/h5_blob point at
 * the queue the guest is filling; they are swapped by h5_rec_submit_frame. */
extern int h5_rec_on;
extern h5_cmd *h5_q;
extern uint32_t h5_q_n, h5_q_cap;
extern uint8_t *h5_blob;
extern uint32_t h5_blob_n, h5_blob_cap;

void h5_rec_push_slow(const h5_cmd *c);
static inline void h5_rec_push(const h5_cmd *c)
{
    if (__builtin_expect(h5_q_n < h5_q_cap, 1)) h5_q[h5_q_n++] = *c;
    else h5_rec_push_slow(c);
}

void *h5_rec_blob_slow(const void *src, uint32_t len);
static inline void *h5_rec_blob(const void *src, uint32_t len)
{
    if (!len) return NULL;
    if (__builtin_expect(h5_blob_n + len <= h5_blob_cap, 1)) {
        void *dst = h5_blob + h5_blob_n;
        memcpy(dst, src, len);
        h5_blob_n += len;
        return dst;
    }
    return h5_rec_blob_slow(src, len);
}

/* Run everything queued so far and take the EGL context back.  No-op while the
 * guest already owns the context and nothing is pending. */
void h5_rec_drain(void);
/* Same, tagged with the caller's line in this header, so the stats can name
 * which calls still take the context back every frame. */
void h5_rec_drain_site(int line);
void h5_rec_drain_report(void);


/* Render thread lifecycle.  start() spawns the player; the guest calls
 * submit_frame() at the end of every recorded frame (it releases the context
 * and does not wait); set_boundary() installs the end-of-frame hook the player
 * runs between the last command and the swap (the streaming-ring fences). */
int h5_rec_start(EGLDisplay dpy, EGLSurface surface, EGLContext ctx);
void h5_rec_stop(void);
void h5_rec_submit_frame(void);
/* Occlusion queries: the guest must not take the context back three times a
 * frame just to poll, so it asks the player and reads the answer a frame later
 * (D3D9 GetData is a status poll and may answer S_FALSE).  Returns 1 with the
 * value once one has been read. */
int h5_rec_query_poll(GLuint id, GLuint *value);/* Event queries (D3DQUERYTYPE_EVENT): the player keeps one fence for the
 * stream position it was asked about and answers when the GPU passes it. */
void h5_rec_event_mark(void);
int h5_rec_event_poll(void);

extern uint32_t h5_rec_frame_no;

void h5_rec_set_boundary(void (*fn)(void));
void h5_rec_suspend(void);
void h5_rec_resume(void);

void h5_rec_stats(uint64_t *cmds, uint64_t *blob_bytes, uint64_t *drains,
                  uint64_t *direct, double *play_ms);

/* Float bits travel in the integer argument slots. */
static inline uint64_t h5_f(float f) { uint32_t u; memcpy(&u, &f, 4); return u; }
static inline float h5_fr(uint64_t u) { uint32_t v = (uint32_t)u; float f; memcpy(&f, &v, 4); return f; }

/* Unwrapped calls for code that already runs on the player thread. */
static inline GLsync h5_raw_fence_sync(GLenum c, GLbitfield f) { return glFenceSync(c, f); }
static inline GLenum h5_raw_client_wait(GLsync s, GLbitfield f, GLuint64 t) { return glClientWaitSync(s, f, t); }
static inline void h5_raw_delete_sync(GLsync s) { glDeleteSync(s); }
static inline GLenum h5_raw_get_error(void) { return glGetError(); }

#ifndef H5_GL_RECORD_IMPL
/* ------------------------------------------------------------- recorded */
#define H5REC(op, n, ...) do { \
    if (h5_rec_on) { h5_cmd h5__c = { (op), (n), 0, { __VA_ARGS__ }, 0 }; h5_rec_push(&h5__c); return; } \
} while (0)

static inline void h5rec_glActiveTexture(GLenum a) { H5REC(H5OP_ACTIVETEXTURE, 1, a); glActiveTexture(a); }
static inline void h5rec_glBindTexture(GLenum a, GLuint b) { H5REC(H5OP_BINDTEXTURE, 2, a, b); glBindTexture(a, b); }
static inline void h5rec_glBindSampler(GLuint a, GLuint b) { H5REC(H5OP_BINDSAMPLER, 2, a, b); glBindSampler(a, b); }
static inline void h5rec_glBindBuffer(GLenum a, GLuint b) { H5REC(H5OP_BINDBUFFER, 2, a, b); glBindBuffer(a, b); }
static inline void h5rec_glBindVertexArray(GLuint a) { H5REC(H5OP_BINDVERTEXARRAY, 1, a); glBindVertexArray(a); }
static inline void h5rec_glBindFramebuffer(GLenum a, GLuint b) { H5REC(H5OP_BINDFRAMEBUFFER, 2, a, b); glBindFramebuffer(a, b); }
static inline void h5rec_glFramebufferTexture2D(GLenum a, GLenum b, GLenum c, GLuint d, GLint e)
{ H5REC(H5OP_FRAMEBUFFERTEXTURE2D, 5, a, b, c, d, (uint64_t)(int64_t)e); glFramebufferTexture2D(a, b, c, d, e); }
static inline void h5rec_glFramebufferTextureLayer(GLenum a, GLenum b, GLuint c, GLint d, GLint e)
{ H5REC(H5OP_FRAMEBUFFERTEXTURELAYER, 5, a, b, c, (uint64_t)(int64_t)d, (uint64_t)(int64_t)e); glFramebufferTextureLayer(a, b, c, d, e); }
static inline void h5rec_glReadBuffer(GLenum a) { H5REC(H5OP_READBUFFER, 1, a); glReadBuffer(a); }

static inline void h5rec_glDrawBuffers(GLsizei n, const GLenum *bufs)
{
    if (h5_rec_on) {
        const void *b = n > 0 ? h5_rec_blob(bufs, (uint32_t)n * 4u) : NULL;
        if (b) {
            h5_cmd c = { H5OP_DRAWBUFFERS, 1, (uint32_t)n * 4u, { (uint64_t)(int64_t)n }, b };
            h5_rec_push(&c);
            return;
        }
        h5_rec_drain_site(__LINE__);
    }
    glDrawBuffers(n, bufs);
}

static inline void h5rec_glEnable(GLenum a) { H5REC(H5OP_ENABLE, 1, a); glEnable(a); }
static inline void h5rec_glDisable(GLenum a) { H5REC(H5OP_DISABLE, 1, a); glDisable(a); }
static inline void h5rec_glBlendFuncSeparate(GLenum a, GLenum b, GLenum c, GLenum d)
{ H5REC(H5OP_BLENDFUNCSEPARATE, 4, a, b, c, d); glBlendFuncSeparate(a, b, c, d); }
static inline void h5rec_glBlendEquationSeparate(GLenum a, GLenum b)
{ H5REC(H5OP_BLENDEQUATIONSEPARATE, 2, a, b); glBlendEquationSeparate(a, b); }
static inline void h5rec_glBlendColor(GLfloat r, GLfloat g, GLfloat b, GLfloat a)
{ H5REC(H5OP_BLENDCOLOR, 4, h5_f(r), h5_f(g), h5_f(b), h5_f(a)); glBlendColor(r, g, b, a); }
static inline void h5rec_glColorMask(GLboolean r, GLboolean g, GLboolean b, GLboolean a)
{ H5REC(H5OP_COLORMASK, 4, r, g, b, a); glColorMask(r, g, b, a); }
static inline void h5rec_glColorMaski(GLuint i, GLboolean r, GLboolean g, GLboolean b, GLboolean a)
{ H5REC(H5OP_COLORMASKI, 5, i, r, g, b, a); glColorMaski(i, r, g, b, a); }
static inline void h5rec_glDepthFunc(GLenum a) { H5REC(H5OP_DEPTHFUNC, 1, a); glDepthFunc(a); }
static inline void h5rec_glDepthMask(GLboolean a) { H5REC(H5OP_DEPTHMASK, 1, a); glDepthMask(a); }
static inline void h5rec_glDepthRangef(GLfloat a, GLfloat b) { H5REC(H5OP_DEPTHRANGE, 2, h5_f(a), h5_f(b)); glDepthRangef(a, b); }
static inline void h5rec_glCullFace(GLenum a) { H5REC(H5OP_CULLFACE, 1, a); glCullFace(a); }
static inline void h5rec_glFrontFace(GLenum a) { H5REC(H5OP_FRONTFACE, 1, a); glFrontFace(a); }
static inline void h5rec_glPolygonOffset(GLfloat a, GLfloat b) { H5REC(H5OP_POLYGONOFFSET, 2, h5_f(a), h5_f(b)); glPolygonOffset(a, b); }
static inline void h5rec_glStencilFuncSeparate(GLenum a, GLenum b, GLint c, GLuint d)
{ H5REC(H5OP_STENCILFUNCSEPARATE, 4, a, b, (uint64_t)(int64_t)c, d); glStencilFuncSeparate(a, b, c, d); }
static inline void h5rec_glStencilOpSeparate(GLenum a, GLenum b, GLenum c, GLenum d)
{ H5REC(H5OP_STENCILOPSEPARATE, 4, a, b, c, d); glStencilOpSeparate(a, b, c, d); }
static inline void h5rec_glStencilMask(GLuint a) { H5REC(H5OP_STENCILMASK, 1, a); glStencilMask(a); }
static inline void h5rec_glViewport(GLint x, GLint y, GLsizei w, GLsizei h)
{ H5REC(H5OP_VIEWPORT, 4, (uint64_t)(int64_t)x, (uint64_t)(int64_t)y, (uint64_t)(int64_t)w, (uint64_t)(int64_t)h); glViewport(x, y, w, h); }
static inline void h5rec_glScissor(GLint x, GLint y, GLsizei w, GLsizei h)
{ H5REC(H5OP_SCISSOR, 4, (uint64_t)(int64_t)x, (uint64_t)(int64_t)y, (uint64_t)(int64_t)w, (uint64_t)(int64_t)h); glScissor(x, y, w, h); }
static inline void h5rec_glUseProgram(GLuint a) { H5REC(H5OP_USEPROGRAM, 1, a); glUseProgram(a); }
static inline void h5rec_glPixelStorei(GLenum a, GLint b) { H5REC(H5OP_PIXELSTOREI, 2, a, (uint64_t)(int64_t)b); glPixelStorei(a, b); }

static inline void h5rec_glVertexAttribPointer(GLuint i, GLint size, GLenum type, GLboolean norm, GLsizei stride, const void *ptr)
{
    H5REC(H5OP_VERTEXATTRIBPOINTER, 6, i, (uint64_t)(int64_t)size, type, norm, (uint64_t)(int64_t)stride, (uint64_t)(uintptr_t)ptr);
    glVertexAttribPointer(i, size, type, norm, stride, ptr);
}
static inline void h5rec_glVertexAttribDivisor(GLuint i, GLuint d) { H5REC(H5OP_VERTEXATTRIBDIVISOR, 2, i, d); glVertexAttribDivisor(i, d); }
static inline void h5rec_glEnableVertexAttribArray(GLuint i) { H5REC(H5OP_ENABLEATTRIB, 1, i); glEnableVertexAttribArray(i); }
static inline void h5rec_glDisableVertexAttribArray(GLuint i) { H5REC(H5OP_DISABLEATTRIB, 1, i); glDisableVertexAttribArray(i); }
static inline void h5rec_glVertexAttrib4f(GLuint i, GLfloat x, GLfloat y, GLfloat z, GLfloat w)
{ H5REC(H5OP_VERTEXATTRIB4F, 5, i, h5_f(x), h5_f(y), h5_f(z), h5_f(w)); glVertexAttrib4f(i, x, y, z, w); }

static inline void h5rec_glUniform1f(GLint l, GLfloat x) { H5REC(H5OP_UNIFORM1F, 2, (uint64_t)(int64_t)l, h5_f(x)); glUniform1f(l, x); }
static inline void h5rec_glUniform1i(GLint l, GLint x) { H5REC(H5OP_UNIFORM1I, 2, (uint64_t)(int64_t)l, (uint64_t)(int64_t)x); glUniform1i(l, x); }
static inline void h5rec_glUniform2f(GLint l, GLfloat x, GLfloat y) { H5REC(H5OP_UNIFORM2F, 3, (uint64_t)(int64_t)l, h5_f(x), h5_f(y)); glUniform2f(l, x, y); }
static inline void h5rec_glUniform4f(GLint l, GLfloat x, GLfloat y, GLfloat z, GLfloat w)
{ H5REC(H5OP_UNIFORM4F, 5, (uint64_t)(int64_t)l, h5_f(x), h5_f(y), h5_f(z), h5_f(w)); glUniform4f(l, x, y, z, w); }

static inline void h5rec_glUniform1iv(GLint l, GLsizei n, const GLint *v)
{
    if (h5_rec_on) {
        const void *b = h5_rec_blob(v, (uint32_t)n * 4u);
        if (b) { h5_cmd c = { H5OP_UNIFORM1IV, 2, (uint32_t)n * 4u, { (uint64_t)(int64_t)l, (uint64_t)(int64_t)n }, b }; h5_rec_push(&c); return; }
        h5_rec_drain_site(__LINE__);
    }
    glUniform1iv(l, n, v);
}
static inline void h5rec_glUniform4fv(GLint l, GLsizei n, const GLfloat *v)
{
    if (h5_rec_on) {
        const void *b = h5_rec_blob(v, (uint32_t)n * 16u);
        if (b) { h5_cmd c = { H5OP_UNIFORM4FV, 2, (uint32_t)n * 16u, { (uint64_t)(int64_t)l, (uint64_t)(int64_t)n }, b }; h5_rec_push(&c); return; }
        h5_rec_drain_site(__LINE__);
    }
    glUniform4fv(l, n, v);
}
static inline void h5rec_glUniform4iv(GLint l, GLsizei n, const GLint *v)
{
    if (h5_rec_on) {
        const void *b = h5_rec_blob(v, (uint32_t)n * 16u);
        if (b) { h5_cmd c = { H5OP_UNIFORM4IV, 2, (uint32_t)n * 16u, { (uint64_t)(int64_t)l, (uint64_t)(int64_t)n }, b }; h5_rec_push(&c); return; }
        h5_rec_drain_site(__LINE__);
    }
    glUniform4iv(l, n, v);
}
static inline void h5rec_glUniformMatrix4fv(GLint l, GLsizei n, GLboolean t, const GLfloat *v)
{
    if (h5_rec_on) {
        const void *b = h5_rec_blob(v, (uint32_t)n * 64u);
        if (b) { h5_cmd c = { H5OP_UNIFORMMATRIX4FV, 3, (uint32_t)n * 64u, { (uint64_t)(int64_t)l, (uint64_t)(int64_t)n, t }, b }; h5_rec_push(&c); return; }
        h5_rec_drain_site(__LINE__);
    }
    glUniformMatrix4fv(l, n, t, v);
}

static inline void h5rec_glDrawArrays(GLenum m, GLint f, GLsizei c)
{ H5REC(H5OP_DRAWARRAYS, 3, m, (uint64_t)(int64_t)f, (uint64_t)(int64_t)c); glDrawArrays(m, f, c); }
static inline void h5rec_glDrawArraysInstanced(GLenum m, GLint f, GLsizei c, GLsizei n)
{ H5REC(H5OP_DRAWARRAYSINSTANCED, 4, m, (uint64_t)(int64_t)f, (uint64_t)(int64_t)c, (uint64_t)(int64_t)n); glDrawArraysInstanced(m, f, c, n); }
static inline void h5rec_glDrawElements(GLenum m, GLsizei c, GLenum t, const void *i)
{ H5REC(H5OP_DRAWELEMENTS, 4, m, (uint64_t)(int64_t)c, t, (uint64_t)(uintptr_t)i); glDrawElements(m, c, t, i); }
static inline void h5rec_glDrawElementsBaseVertex(GLenum m, GLsizei c, GLenum t, const void *i, GLint b)
{ H5REC(H5OP_DRAWELEMENTSBASEVERTEX, 5, m, (uint64_t)(int64_t)c, t, (uint64_t)(uintptr_t)i, (uint64_t)(int64_t)b); glDrawElementsBaseVertex(m, c, t, i, b); }
static inline void h5rec_glDrawRangeElementsBaseVertex(GLenum m, GLuint s, GLuint e, GLsizei c, GLenum t, const void *i, GLint b)
{ H5REC(H5OP_DRAWRANGEELEMENTSBASEVERTEX, 7, m, s, e, (uint64_t)(int64_t)c, t, (uint64_t)(uintptr_t)i, (uint64_t)(int64_t)b); glDrawRangeElementsBaseVertex(m, s, e, c, t, i, b); }
static inline void h5rec_glDrawElementsInstancedBaseVertex(GLenum m, GLsizei c, GLenum t, const void *i, GLsizei n, GLint b)
{ H5REC(H5OP_DRAWELEMENTSINSTANCEDBASEVERTEX, 6, m, (uint64_t)(int64_t)c, t, (uint64_t)(uintptr_t)i, (uint64_t)(int64_t)n, (uint64_t)(int64_t)b); glDrawElementsInstancedBaseVertex(m, c, t, i, n, b); }

static inline void h5rec_glClear(GLbitfield m) { H5REC(H5OP_CLEAR, 1, m); glClear(m); }
static inline void h5rec_glClearColor(GLfloat r, GLfloat g, GLfloat b, GLfloat a)
{ H5REC(H5OP_CLEARCOLOR, 4, h5_f(r), h5_f(g), h5_f(b), h5_f(a)); glClearColor(r, g, b, a); }
static inline void h5rec_glClearDepthf(GLfloat d) { H5REC(H5OP_CLEARDEPTHF, 1, h5_f(d)); glClearDepthf(d); }
static inline void h5rec_glClearStencil(GLint s) { H5REC(H5OP_CLEARSTENCIL, 1, (uint64_t)(int64_t)s); glClearStencil(s); }

static inline void h5rec_glBlitFramebuffer(GLint x0, GLint y0, GLint x1, GLint y1,
                                           GLint dx0, GLint dy0, GLint dx1, GLint dy1,
                                           GLbitfield mask, GLenum filter)
{
    if (h5_rec_on) {
        uint64_t args[10] = { (uint64_t)(int64_t)x0, (uint64_t)(int64_t)y0, (uint64_t)(int64_t)x1,
                              (uint64_t)(int64_t)y1, (uint64_t)(int64_t)dx0, (uint64_t)(int64_t)dy0,
                              (uint64_t)(int64_t)dx1, (uint64_t)(int64_t)dy1, mask, filter };
        const void *b = h5_rec_blob(args, sizeof args);
        if (b) { h5_cmd c = { H5OP_BLITFRAMEBUFFER, 0, sizeof args, { 0 }, b }; h5_rec_push(&c); return; }
        h5_rec_drain_site(__LINE__);
    }
    glBlitFramebuffer(x0, y0, x1, y1, dx0, dy0, dx1, dy1, mask, filter);
}

static inline void h5rec_glTexParameteri(GLenum t, GLenum p, GLint v)
{ H5REC(H5OP_TEXPARAMETERI, 3, t, p, (uint64_t)(int64_t)v); glTexParameteri(t, p, v); }
static inline void h5rec_glTexStorage2D(GLenum t, GLsizei l, GLenum f, GLsizei w, GLsizei h)
{ H5REC(H5OP_TEXSTORAGE2D, 5, t, (uint64_t)(int64_t)l, f, (uint64_t)(int64_t)w, (uint64_t)(int64_t)h); glTexStorage2D(t, l, f, w, h); }
static inline void h5rec_glTexStorage3D(GLenum t, GLsizei l, GLenum f, GLsizei w, GLsizei h, GLsizei d)
{ H5REC(H5OP_TEXSTORAGE3D, 6, t, (uint64_t)(int64_t)l, f, (uint64_t)(int64_t)w, (uint64_t)(int64_t)h, (uint64_t)(int64_t)d); glTexStorage3D(t, l, f, w, h, d); }
static inline void h5rec_glGenerateMipmap(GLenum t) { H5REC(H5OP_GENERATEMIPMAP, 1, t); glGenerateMipmap(t); }

/* Uploads carry pixels; the scalars fill the argument slots and the payload
 * follows in the blob.  Unknown/oversized cases drain. */
uint32_t h5_rec_image_size(GLenum format, GLenum type, GLsizei w, GLsizei h, GLsizei d);

static inline void h5rec_glTexSubImage2D(GLenum t, GLint l, GLint x, GLint y, GLsizei w, GLsizei h,
                                         GLenum f, GLenum ty, const void *px)
{
    if (h5_rec_on) {
        uint32_t bytes = h5_rec_image_size(f, ty, w, h, 1);
        const void *b = bytes ? h5_rec_blob(px, bytes) : NULL;
        if (b) {
            h5_cmd c = { H5OP_TEXSUBIMAGE2D, 8, bytes,
                         { t, (uint64_t)(int64_t)l, (uint64_t)(int64_t)x, (uint64_t)(int64_t)y,
                           (uint64_t)(int64_t)w, (uint64_t)(int64_t)h, f, ty }, b };
            h5_rec_push(&c);
            return;
        }
        h5_rec_drain_site(__LINE__);
    }
    glTexSubImage2D(t, l, x, y, w, h, f, ty, px);
}
static inline void h5rec_glCompressedTexSubImage2D(GLenum t, GLint l, GLint x, GLint y, GLsizei w, GLsizei h,
                                                   GLenum f, GLsizei size, const void *px)
{
    if (h5_rec_on && size > 0) {
        const void *b = h5_rec_blob(px, (uint32_t)size);
        if (b) {
            h5_cmd c = { H5OP_COMPRESSEDTEXSUBIMAGE2D, 8, (uint32_t)size,
                         { t, (uint64_t)(int64_t)l, (uint64_t)(int64_t)x, (uint64_t)(int64_t)y,
                           (uint64_t)(int64_t)w, (uint64_t)(int64_t)h, f, (uint64_t)(int64_t)size }, b };
            h5_rec_push(&c);
            return;
        }
        h5_rec_drain_site(__LINE__);
    }
    glCompressedTexSubImage2D(t, l, x, y, w, h, f, size, px);
}

static inline void h5rec_glBufferData(GLenum t, GLsizeiptr size, const void *data, GLenum usage)
{
    if (h5_rec_on) {
        const void *b = data && size > 0 ? h5_rec_blob(data, (uint32_t)size) : NULL;
        if (b || !data || size <= 0) {
            h5_cmd c = { H5OP_BUFFERDATA, 3, b ? (uint32_t)size : 0,
                         { t, (uint64_t)size, usage }, b };
            h5_rec_push(&c);
            return;
        }
        h5_rec_drain_site(__LINE__);
    }
    glBufferData(t, size, data, usage);
}
static inline void h5rec_glBufferSubData(GLenum t, GLintptr off, GLsizeiptr size, const void *data)
{
    if (h5_rec_on && size > 0 && data) {
        const void *b = h5_rec_blob(data, (uint32_t)size);
        if (b) {
            h5_cmd c = { H5OP_BUFFERSUBDATA, 3, (uint32_t)size,
                         { t, (uint64_t)off, (uint64_t)size }, b };
            h5_rec_push(&c);
            return;
        }
        h5_rec_drain_site(__LINE__);
    }
    glBufferSubData(t, off, size, data);
}

static inline void h5rec_glBeginQuery(GLenum t, GLuint id) { H5REC(H5OP_BEGINQUERY, 2, t, id); glBeginQuery(t, id); }
static inline void h5rec_glEndQuery(GLenum t) { H5REC(H5OP_ENDQUERY, 1, t); glEndQuery(t); }

/* ------------------------------------------------------------ forwarded */
/* These need their result (or delete/allocate objects) so they run on the
 * guest thread after the queued prefix has been played. */
#define H5FWD1(ret, name, t1, a1) \
    static inline ret h5rec_##name(t1 a1) { if (!h5_rec_on) return name(a1); h5_rec_drain_site(__LINE__); return name(a1); }
#define H5FWD2(ret, name, t1, a1, t2, a2) \
    static inline ret h5rec_##name(t1 a1, t2 a2) { if (!h5_rec_on) return name(a1, a2); h5_rec_drain_site(__LINE__); return name(a1, a2); }
#define H5FWD3(ret, name, t1, a1, t2, a2, t3, a3) \
    static inline ret h5rec_##name(t1 a1, t2 a2, t3 a3) { if (!h5_rec_on) return name(a1, a2, a3); h5_rec_drain_site(__LINE__); return name(a1, a2, a3); }
#define H5FWD4(ret, name, t1, a1, t2, a2, t3, a3, t4, a4) \
    static inline ret h5rec_##name(t1 a1, t2 a2, t3 a3, t4 a4) { if (!h5_rec_on) return name(a1, a2, a3, a4); h5_rec_drain_site(__LINE__); return name(a1, a2, a3, a4); }
#define H5FWD5(ret, name, t1, a1, t2, a2, t3, a3, t4, a4, t5, a5) \
    static inline ret h5rec_##name(t1 a1, t2 a2, t3 a3, t4 a4, t5 a5) { if (!h5_rec_on) return name(a1, a2, a3, a4, a5); h5_rec_drain_site(__LINE__); return name(a1, a2, a3, a4, a5); }
#define H5FWD6(ret, name, t1, a1, t2, a2, t3, a3, t4, a4, t5, a5, t6, a6) \
    static inline ret h5rec_##name(t1 a1, t2 a2, t3 a3, t4 a4, t5 a5, t6 a6) { if (!h5_rec_on) return name(a1, a2, a3, a4, a5, a6); h5_rec_drain_site(__LINE__); return name(a1, a2, a3, a4, a5, a6); }

H5FWD2(void, glGenBuffers, GLsizei, n, GLuint *, b)
H5FWD2(void, glGenTextures, GLsizei, n, GLuint *, t)
H5FWD2(void, glGenFramebuffers, GLsizei, n, GLuint *, f)
H5FWD2(void, glGenSamplers, GLsizei, n, GLuint *, s)
H5FWD2(void, glGenVertexArrays, GLsizei, n, GLuint *, a)
H5FWD2(void, glGenQueries, GLsizei, n, GLuint *, q)
H5FWD2(void, glDeleteBuffers, GLsizei, n, const GLuint *, b)
H5FWD2(void, glDeleteTextures, GLsizei, n, const GLuint *, t)
H5FWD2(void, glDeleteFramebuffers, GLsizei, n, const GLuint *, f)
H5FWD2(void, glDeleteSamplers, GLsizei, n, const GLuint *, s)
H5FWD2(void, glDeleteVertexArrays, GLsizei, n, const GLuint *, a)
H5FWD2(void, glDeleteQueries, GLsizei, n, const GLuint *, q)
H5FWD1(void, glDeleteProgram, GLuint, p)
H5FWD1(void, glDeleteShader, GLuint, s)
H5FWD1(GLuint, glCreateShader, GLenum, t)
H5FWD1(void, glCompileShader, GLuint, s)
H5FWD1(void, glLinkProgram, GLuint, p)
H5FWD2(void, glAttachShader, GLuint, p, GLuint, s)
H5FWD3(void, glBindAttribLocation, GLuint, p, GLuint, i, const GLchar *, n)
H5FWD3(void, glGetShaderiv, GLuint, s, GLenum, p, GLint *, v)
H5FWD3(void, glGetProgramiv, GLuint, p, GLenum, n, GLint *, v)
H5FWD4(void, glGetShaderInfoLog, GLuint, s, GLsizei, n, GLsizei *, l, GLchar *, log)
H5FWD4(void, glGetProgramInfoLog, GLuint, p, GLsizei, n, GLsizei *, l, GLchar *, log)
H5FWD4(void, glGetShaderSource, GLuint, s, GLsizei, n, GLsizei *, l, GLchar *, src)
H5FWD2(GLint, glGetUniformLocation, GLuint, p, const GLchar *, n)
H5FWD3(void, glGetUniformfv, GLuint, p, GLint, l, GLfloat *, v)
H5FWD3(void, glGetUniformiv, GLuint, p, GLint, l, GLint *, v)
H5FWD5(void, glGetProgramBinary, GLuint, p, GLsizei, n, GLsizei *, l, GLenum *, f, void *, b)
H5FWD4(void, glProgramBinary, GLuint, p, GLenum, f, const void *, b, GLsizei, n)
H5FWD3(void, glProgramParameteri, GLuint, p, GLenum, n, GLint, v)
H5FWD2(void, glGetIntegerv, GLenum, p, GLint *, v)
H5FWD2(void, glGetFloatv, GLenum, p, GLfloat *, v)
H5FWD2(void, glGetBooleanv, GLenum, p, GLboolean *, v)
H5FWD4(void, glGetTexLevelParameteriv, GLenum, t, GLint, l, GLenum, p, GLint *, v)
H5FWD3(void, glGetQueryObjectuiv, GLuint, id, GLenum, p, GLuint *, v)
H5FWD1(GLenum, glCheckFramebufferStatus, GLenum, t)
H5FWD1(GLboolean, glIsEnabled, GLenum, c)
H5FWD4(void *, glMapBufferRange, GLenum, t, GLintptr, o, GLsizeiptr, l, GLbitfield, a)
H5FWD1(GLboolean, glUnmapBuffer, GLenum, t)
H5FWD2(GLsync, glFenceSync, GLenum, c, GLbitfield, f)
H5FWD3(GLenum, glClientWaitSync, GLsync, s, GLbitfield, f, GLuint64, t)
H5FWD1(void, glDeleteSync, GLsync, s)
H5FWD3(void, glSamplerParameteri, GLuint, s, GLenum, p, GLint, v)
H5FWD3(void, glSamplerParameterf, GLuint, s, GLenum, p, GLfloat, v)
H5FWD3(void, glSamplerParameterfv, GLuint, s, GLenum, p, const GLfloat *, v)
H5FWD2(void, glVertexAttrib4fv, GLuint, i, const GLfloat *, v)

/* Hand-written forwards: signatures with more arguments than the macros take,
 * or with a differently shaped return type. */
static inline void h5rec_glReadPixels(GLint x, GLint y, GLsizei w, GLsizei h, GLenum f, GLenum ty, void *p)
{ if (!h5_rec_on) { glReadPixels(x, y, w, h, f, ty, p); return; } h5_rec_drain_site(__LINE__); glReadPixels(x, y, w, h, f, ty, p); }
static inline void h5rec_glTexSubImage3D(GLenum t, GLint l, GLint x, GLint y, GLint z, GLsizei w, GLsizei h, GLsizei d,
                                         GLenum f, GLenum ty, const void *p)
{
    if (!h5_rec_on) { glTexSubImage3D(t, l, x, y, z, w, h, d, f, ty, p); return; }
    h5_rec_drain_site(__LINE__);
    glTexSubImage3D(t, l, x, y, z, w, h, d, f, ty, p);
}
static inline void h5rec_glShaderSource(GLuint s, GLsizei n, const GLchar *const *src, const GLint *len)
{ if (!h5_rec_on) { glShaderSource(s, n, src, len); return; } h5_rec_drain_site(__LINE__); glShaderSource(s, n, src, len); }
static inline GLuint h5rec_glCreateProgram(void)
{ if (!h5_rec_on) return glCreateProgram(); h5_rec_drain_site(__LINE__); return glCreateProgram(); }
static inline void h5rec_glFlush(void) { if (!h5_rec_on) glFlush(); }
static inline const GLubyte *h5rec_glGetString(GLenum n)
{ if (!h5_rec_on) return glGetString(n); h5_rec_drain_site(__LINE__); return glGetString(n); }

/* glGetError must not cost a handoff: while recording it reports no error
 * (the diagnostics it feeds are off in the render-thread build). */
static inline GLenum h5rec_glGetError(void) { return h5_rec_on ? 0 : glGetError(); }

/* ---------------------------------------------------------------- macros */
#define glActiveTexture h5rec_glActiveTexture
#define glBindTexture h5rec_glBindTexture
#define glBindSampler h5rec_glBindSampler
#define glBindBuffer h5rec_glBindBuffer
#define glBindVertexArray h5rec_glBindVertexArray
#define glBindFramebuffer h5rec_glBindFramebuffer
#define glFramebufferTexture2D h5rec_glFramebufferTexture2D
#define glFramebufferTextureLayer h5rec_glFramebufferTextureLayer
#define glReadBuffer h5rec_glReadBuffer
#define glDrawBuffers h5rec_glDrawBuffers
#define glEnable h5rec_glEnable
#define glDisable h5rec_glDisable
#define glBlendFuncSeparate h5rec_glBlendFuncSeparate
#define glBlendEquationSeparate h5rec_glBlendEquationSeparate
#define glBlendColor h5rec_glBlendColor
#define glColorMask h5rec_glColorMask
#define glColorMaski h5rec_glColorMaski
#define glDepthFunc h5rec_glDepthFunc
#define glDepthMask h5rec_glDepthMask
#define glDepthRangef h5rec_glDepthRangef
#define glCullFace h5rec_glCullFace
#define glFrontFace h5rec_glFrontFace
#define glPolygonOffset h5rec_glPolygonOffset
#define glStencilFuncSeparate h5rec_glStencilFuncSeparate
#define glStencilOpSeparate h5rec_glStencilOpSeparate
#define glStencilMask h5rec_glStencilMask
#define glViewport h5rec_glViewport
#define glScissor h5rec_glScissor
#define glUseProgram h5rec_glUseProgram
#define glPixelStorei h5rec_glPixelStorei
#define glVertexAttribPointer h5rec_glVertexAttribPointer
#define glVertexAttribDivisor h5rec_glVertexAttribDivisor
#define glEnableVertexAttribArray h5rec_glEnableVertexAttribArray
#define glDisableVertexAttribArray h5rec_glDisableVertexAttribArray
#define glVertexAttrib4f h5rec_glVertexAttrib4f
#define glVertexAttrib4fv h5rec_glVertexAttrib4fv
#define glUniform1f h5rec_glUniform1f
#define glUniform1i h5rec_glUniform1i
#define glUniform2f h5rec_glUniform2f
#define glUniform4f h5rec_glUniform4f
#define glUniform1iv h5rec_glUniform1iv
#define glUniform4fv h5rec_glUniform4fv
#define glUniform4iv h5rec_glUniform4iv
#define glUniformMatrix4fv h5rec_glUniformMatrix4fv
#define glDrawArrays h5rec_glDrawArrays
#define glDrawArraysInstanced h5rec_glDrawArraysInstanced
#define glDrawElements h5rec_glDrawElements
#define glDrawElementsBaseVertex h5rec_glDrawElementsBaseVertex
#define glDrawRangeElementsBaseVertex h5rec_glDrawRangeElementsBaseVertex
#define glDrawElementsInstancedBaseVertex h5rec_glDrawElementsInstancedBaseVertex
#define glClear h5rec_glClear
#define glClearColor h5rec_glClearColor
#define glClearDepthf h5rec_glClearDepthf
#define glClearStencil h5rec_glClearStencil
#define glBlitFramebuffer h5rec_glBlitFramebuffer
#define glTexParameteri h5rec_glTexParameteri
#define glTexStorage2D h5rec_glTexStorage2D
#define glTexStorage3D h5rec_glTexStorage3D
#define glGenerateMipmap h5rec_glGenerateMipmap
#define glTexSubImage2D h5rec_glTexSubImage2D
#define glTexSubImage3D h5rec_glTexSubImage3D
#define glCompressedTexSubImage2D h5rec_glCompressedTexSubImage2D
#define glBufferData h5rec_glBufferData
#define glBufferSubData h5rec_glBufferSubData
#define glBeginQuery h5rec_glBeginQuery
#define glEndQuery h5rec_glEndQuery

#define glGenBuffers h5rec_glGenBuffers
#define glGenTextures h5rec_glGenTextures
#define glGenFramebuffers h5rec_glGenFramebuffers
#define glGenSamplers h5rec_glGenSamplers
#define glGenVertexArrays h5rec_glGenVertexArrays
#define glGenQueries h5rec_glGenQueries
#define glDeleteBuffers h5rec_glDeleteBuffers
#define glDeleteTextures h5rec_glDeleteTextures
#define glDeleteFramebuffers h5rec_glDeleteFramebuffers
#define glDeleteSamplers h5rec_glDeleteSamplers
#define glDeleteVertexArrays h5rec_glDeleteVertexArrays
#define glDeleteQueries h5rec_glDeleteQueries
#define glDeleteProgram h5rec_glDeleteProgram
#define glDeleteShader h5rec_glDeleteShader
#define glCreateShader h5rec_glCreateShader
#define glCreateProgram h5rec_glCreateProgram
#define glCompileShader h5rec_glCompileShader
#define glLinkProgram h5rec_glLinkProgram
#define glAttachShader h5rec_glAttachShader
#define glBindAttribLocation h5rec_glBindAttribLocation
#define glGetShaderiv h5rec_glGetShaderiv
#define glGetProgramiv h5rec_glGetProgramiv
#define glGetShaderInfoLog h5rec_glGetShaderInfoLog
#define glGetProgramInfoLog h5rec_glGetProgramInfoLog
#define glGetShaderSource h5rec_glGetShaderSource
#define glGetUniformLocation h5rec_glGetUniformLocation
#define glGetUniformfv h5rec_glGetUniformfv
#define glGetUniformiv h5rec_glGetUniformiv
#define glGetProgramBinary h5rec_glGetProgramBinary
#define glProgramBinary h5rec_glProgramBinary
#define glProgramParameteri h5rec_glProgramParameteri
#define glGetIntegerv h5rec_glGetIntegerv
#define glGetFloatv h5rec_glGetFloatv
#define glGetBooleanv h5rec_glGetBooleanv
#define glGetTexLevelParameteriv h5rec_glGetTexLevelParameteriv
#define glGetQueryObjectuiv h5rec_glGetQueryObjectuiv
#define glCheckFramebufferStatus h5rec_glCheckFramebufferStatus
#define glIsEnabled h5rec_glIsEnabled
#define glMapBufferRange h5rec_glMapBufferRange
#define glUnmapBuffer h5rec_glUnmapBuffer
#define glFenceSync h5rec_glFenceSync
#define glClientWaitSync h5rec_glClientWaitSync
#define glDeleteSync h5rec_glDeleteSync
#define glReadPixels h5rec_glReadPixels
#define glSamplerParameteri h5rec_glSamplerParameteri
#define glSamplerParameterf h5rec_glSamplerParameterf
#define glSamplerParameterfv h5rec_glSamplerParameterfv
#define glShaderSource h5rec_glShaderSource
#define glFlush h5rec_glFlush
#define glGetString h5rec_glGetString
#define glGetError h5rec_glGetError

#endif /* !H5_GL_RECORD_IMPL */

#endif /* H5_GL_RECORD_H */
