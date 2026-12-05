/* FSR1 (EASU upscale + RCAS sharpen) for the final present.
 *
 * Docked the engine renders 1280x720 while the window is 1920x1080 (see
 * switch/host/platform_nx.c).  A bilinear glBlitFramebuffer stretch loses the
 * detail FSR1's edge-adaptive upscale keeps, so the present uses the AMD
 * filter instead.  The shaders are the upstream port of ffx_fsr1.h
 * (android/host/fsr1.h, MIT, copied verbatim); only the wrapper that feeds
 * them the source texture lives here.
 *
 * All gl* names are the gl_record wrappers: shader creation/linking and the
 * one-time framebuffer check drain the recorded prefix and run directly, the
 * per-frame uniforms and draw are recorded with the rest of the frame, so the
 * render thread executes them in order before the swap.
 */
#include "host.h"
#include "fsr1.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <GLES3/gl32.h>

#define UP_EASU 0
#define UP_RCAS 1
#define UP_UNITS 2

static GLuint up_program[UP_UNITS];
static GLint up_loc_image[UP_UNITS], up_loc_target[UP_UNITS], up_loc_sharp[UP_UNITS];
static int up_state;                       /* 0 untried, 1 ready, -1 failed */
static GLuint up_vao, up_sampler, up_fbo, up_scratch;
static int up_scratch_w, up_scratch_h;
static int up_env_known, up_enabled = 1;

/* One triangle that covers the window.  A strip of four vertices is cut in
 * half the moment a stale GL_CULL_FACE survives into the pass (the two strip
 * triangles have opposite winding); a single triangle either draws or does
 * not, and the fragment shaders work from gl_FragCoord anyway. */
static const char up_vertex[] =
    "#version 310 es\n"
    "void main(){vec2 p=vec2(gl_VertexID==1?3.0:-1.0,gl_VertexID==2?3.0:-1.0);"
    "gl_Position=vec4(p,0.0,1.0);}";

/* The macros ffx_fsr1.h expects the includer to provide; identical to the
 * upstream wrapper (android/host/d3d9_filter.c). */
static const char up_common[] =
    "#version 310 es\n"
    "precision highp float;precision highp int;\n"
    "uniform sampler2D image;uniform vec2 target;uniform float sharp;"
    "layout(location=0)out vec4 color;\n"
    "#define FSR_ALPHA 0\n#define VP_FILTER_OPAQUE 1\n"
    "#define FSR_EASU_BASE(fp) ivec2 vpBase=ivec2(fp);\n"
    "#define T(x,y) texelFetch(image,clamp(vpBase+ivec2(x,y),ivec2(0),textureSize(image,0)-1),0)\n"
    "#define FSR_RCAS_BASE ivec2 vpBase=ivec2(gl_FragCoord.xy);\n"
    "#define L(x,y) texelFetch(image,clamp(vpBase+ivec2(x,y),ivec2(0),textureSize(image,0)-1),0)\n";

/* The BLIT path flips the frame when it copies to the window (that is what
 * the dy+dh -> dy rect in d3d9_gl.c does), because the guest's backbuffer is
 * stored the other way up.  EASU has to flip as well, or the docked image is
 * upside down: sample the source row mirrored around the output height. */
static const char up_body_easu[] =
    "void main(){vec2 p=vec2(gl_FragCoord.x,target.y-gl_FragCoord.y);"
    "color=FsrEasuH(p*vec2(textureSize(image,0))/target);color.a=1.0;}";
static const char up_body_rcas[] = "void main(){color=FsrRcasH(sharp);}";

static GLuint up_shader(GLenum type, const char *const *source, int count)
{
    GLuint shader = glCreateShader(type);
    if (!shader) return 0;
    glShaderSource(shader, count, source, NULL);
    glCompileShader(shader);
    GLint ok = 0;
    glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[2048];
        glGetShaderInfoLog(shader, (GLsizei)sizeof log, NULL, log);
        void_log("[fsr] shader failed: %s", log);
        glDeleteShader(shader);
        return 0;
    }
    return shader;
}

static GLuint up_link(int kind)
{
    const char *fragment[3] = { up_common,
        kind == UP_EASU ? fsr1_easu_glsl : fsr1_rcas_glsl,
        kind == UP_EASU ? up_body_easu : up_body_rcas };
    const char *vertex[1] = { up_vertex };
    GLuint vs = up_shader(GL_VERTEX_SHADER, vertex, 1);
    GLuint fs = up_shader(GL_FRAGMENT_SHADER, fragment, 3);
    GLuint program = (vs && fs) ? glCreateProgram() : 0;
    if (program) {
        glAttachShader(program, vs);
        glAttachShader(program, fs);
        glLinkProgram(program);
        GLint ok = 0;
        glGetProgramiv(program, GL_LINK_STATUS, &ok);
        if (!ok) {
            char log[2048];
            glGetProgramInfoLog(program, (GLsizei)sizeof log, NULL, log);
            void_log("[fsr] link failed: %s", log);
            glDeleteProgram(program);
            program = 0;
        }
    }
    if (vs) glDeleteShader(vs);
    if (fs) glDeleteShader(fs);
    return program;
}

static int up_init(void)
{
    if (up_state) return up_state > 0;
    up_state = -1;
    up_program[UP_EASU] = up_link(UP_EASU);
    up_program[UP_RCAS] = up_link(UP_RCAS);
    if (!up_program[UP_EASU] || !up_program[UP_RCAS]) {
        void_log("[fsr] disabled (shader build failed)");
        return 0;
    }
    for (int i = 0; i < UP_UNITS; ++i) {
        up_loc_image[i] = glGetUniformLocation(up_program[i], "image");
        up_loc_target[i] = glGetUniformLocation(up_program[i], "target");
        up_loc_sharp[i] = glGetUniformLocation(up_program[i], "sharp");
    }
    glGenVertexArrays(1, &up_vao);
    glBindVertexArray(up_vao);
    glGenSamplers(1, &up_sampler);
    glSamplerParameteri(up_sampler, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glSamplerParameteri(up_sampler, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glSamplerParameteri(up_sampler, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glSamplerParameteri(up_sampler, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    up_state = 1;
    void_log("[fsr] EASU + RCAS ready (H5_FSR=0 turns it off)");
    return 1;
}

/* The intermediate EASU target: RGBA8, target size, its own framebuffer. */
static int up_prepare_scratch(int width, int height)
{
    if (up_scratch && (width != up_scratch_w || height != up_scratch_h)) {
        glDeleteTextures(1, &up_scratch);
        glDeleteFramebuffers(1, &up_fbo);
        up_scratch = 0;
        up_fbo = 0;
    }
    if (!up_scratch) {
        glGenTextures(1, &up_scratch);
        if (!up_scratch) return 0;
        /* Unit 31, like the draws below: the unit the D3D9 layer had active
         * belongs to the engine, and binding here would replace its texture
         * without its cache knowing. */
        glActiveTexture(GL_TEXTURE31);
        glBindTexture(GL_TEXTURE_2D, up_scratch);
        glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA8, width, height);
        glGenFramebuffers(1, &up_fbo);
        glBindFramebuffer(GL_FRAMEBUFFER, up_fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, up_scratch, 0);
        const GLenum draw = GL_COLOR_ATTACHMENT0;
        glDrawBuffers(1, &draw);
        /* Drains once: the queue plays and the context comes back. */
        if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
            void_log("[fsr] intermediate framebuffer incomplete");
            glDeleteFramebuffers(1, &up_fbo);
            glDeleteTextures(1, &up_scratch);
            up_fbo = up_scratch = 0;
            return 0;
        }
        up_scratch_w = width;
        up_scratch_h = height;
    }
    return 1;
}

static void up_draw(int kind, GLuint source, GLuint target_fbo, int width, int height, float sharpness)
{
    glBindFramebuffer(GL_FRAMEBUFFER, target_fbo);
    glActiveTexture(GL_TEXTURE31);
    glBindTexture(GL_TEXTURE_2D, source);
    glBindSampler(31, up_sampler);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_STENCIL_TEST);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_BLEND);
    glDisable(GL_CULL_FACE);
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glViewport(0, 0, width, height);
    glBindVertexArray(up_vao);
    glUseProgram(up_program[kind]);
    glUniform1i(up_loc_image[kind], 31);
    glUniform2f(up_loc_target[kind], (GLfloat)width, (GLfloat)height);
    glUniform1f(up_loc_sharp[kind], fsr1_rcas_con(2.0f * (1.0f - sharpness)));
    /* One fullscreen triangle, see up_vertex. */
    glDrawArrays(GL_TRIANGLES, 0, 3);
}

int h5_upscale_present(GLuint source, int src_w, int src_h, GLuint target_fbo,
                       int dst_w, int dst_h, int mode, float sharpness)
{
    if (!up_env_known) {
        const char *off = getenv("H5_FSR");
        up_enabled = !(off && off[0] == '0');
        up_env_known = 1;
    }
    if (!up_enabled || mode < 1 || mode > 2) return 0;
    if (!source || src_w <= 0 || src_h <= 0 || dst_w <= 0 || dst_h <= 0) return 0;
    if (!up_init()) return 0;
    /* One line per size change: the log says whether the docked path really
     * took the FSR route and what it stretched. */
    static int logged_w, logged_h, logged_sw, logged_sh;
    if (src_w != logged_sw || src_h != logged_sh || dst_w != logged_w || dst_h != logged_h) {
        logged_sw = src_w; logged_sh = src_h; logged_w = dst_w; logged_h = dst_h;
        void_log("[fsr] upscale %dx%d -> %dx%d (stretch to the window)", src_w, src_h, dst_w, dst_h);
    }
    if (mode == 2) {
        if (!up_prepare_scratch(dst_w, dst_h)) return 0;
        up_draw(UP_EASU, source, up_fbo, dst_w, dst_h, sharpness);
        up_draw(UP_RCAS, up_scratch, target_fbo, dst_w, dst_h, sharpness);
    } else {
        up_draw(UP_EASU, source, target_fbo, dst_w, dst_h, sharpness);
    }
    /* Runs on the present thread, where recording is off, so this really asks
     * the driver.  Attributes a GL error to this pass instead of the engine's
     * draws (d3d9_gl_present checks the same state at the next frame). */
    GLenum err = glGetError();
    if (err) {
        static int reported;
        if (reported++ < 3) void_log("[fsr] gl error 0x%X after the upscale", (unsigned)err);
    }
    return 1;
}
