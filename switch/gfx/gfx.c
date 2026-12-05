/*
 * Heroes V on Nintendo Switch — EGL / OpenGL ES 2.0 probe.
 *
 * Verifies that the switch-mesa port (EGL + GLESv2 + nouveau) can take over
 * the default NWindow, create a context and present frames.  This is the
 * graphics stack the Win32/D3D9 host HLE (android/host/d3d9_gl) will render
 * through, so it must work from a plain homebrew NRO before the engine is
 * brought up.
 *
 * The window is cleared with a moving colour and a few GL objects are
 * created (shader + buffer) to make sure the GLSL compiler and the command
 * stream work, not just eglInitialize.
 *
 * Results: sdmc:/switch/heroes5/gfx.log  (no console — EGL owns the display)
 * Press + to exit.
 */

#include <switch.h>
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <sys/stat.h>

#define APP_DIR  "sdmc:/switch/heroes5"
#define LOG_PATH APP_DIR "/gfx.log"

static FILE *g_log;

static void out(const char *fmt, ...)
{
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (g_log) {
        fputs(buf, g_log);
        fputc('\n', g_log);
        fflush(g_log);
    }
}

static const char *egl_str(EGLDisplay d, EGLint what)
{
    const char *s = eglQueryString(d, what);
    return s ? s : "(null)";
}

static GLuint compile(GLenum type, const char *src)
{
    GLuint s = glCreateShader(type);
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[512] = {0};
        glGetShaderInfoLog(s, sizeof log - 1, NULL, log);
        out("shader compile failed: %s", log);
        glDeleteShader(s);
        return 0;
    }
    return s;
}

int main(int argc, char **argv)
{
    (void)argc; (void)argv;

    mkdir("sdmc:/switch", 0777);
    mkdir(APP_DIR, 0777);
    g_log = fopen(LOG_PATH, "w");

    out("Heroes V — Switch EGL/GLES probe");
    out("firmware %u.%u.%u %s", HOSVER_MAJOR(hosversionGet()),
        HOSVER_MINOR(hosversionGet()), HOSVER_MICRO(hosversionGet()),
        hosversionIsAtmosphere() ? "(Atmosphere)" : "");

    NWindow *win = nwindowGetDefault();
    u32 win_w = 0, win_h = 0;
    nwindowGetDimensions(win, &win_w, &win_h);
    out("NWindow %p default size %ux%u", (void *)win, win_w, win_h);
    Result dim_rc = nwindowSetDimensions(win, 1280, 720);
    out("nwindowSetDimensions(1280x720) -> 0x%x", (unsigned)dim_rc);

    EGLDisplay dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    out("eglGetDisplay -> %p (err 0x%x)", (void *)dpy, eglGetError());
    if (dpy == EGL_NO_DISPLAY) { out("FAIL: no display"); goto done; }

    EGLint major = 0, minor = 0;
    EGLBoolean ok = eglInitialize(dpy, &major, &minor);
    out("eglInitialize -> %d (%d.%d) err 0x%x", ok, major, minor, eglGetError());
    if (!ok) { out("FAIL: eglInitialize"); goto done; }

    out("EGL vendor   : %s", egl_str(dpy, EGL_VENDOR));
    out("EGL version  : %s", egl_str(dpy, EGL_VERSION));
    out("EGL client   : %s", egl_str(dpy, EGL_CLIENT_APIS));
    out("EGL ext      : %s", egl_str(dpy, EGL_EXTENSIONS));

    ok = eglBindAPI(EGL_OPENGL_ES_API);
    out("eglBindAPI -> %d err 0x%x", ok, eglGetError());

    const EGLint cfg_attr[] = {
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_SURFACE_TYPE,    EGL_WINDOW_BIT,
        EGL_RED_SIZE,        8,
        EGL_GREEN_SIZE,      8,
        EGL_BLUE_SIZE,       8,
        EGL_ALPHA_SIZE,      8,
        EGL_DEPTH_SIZE,      24,
        EGL_STENCIL_SIZE,    8,
        EGL_NONE
    };
    EGLConfig cfg = NULL;
    EGLint ncfg = 0;
    ok = eglChooseConfig(dpy, cfg_attr, &cfg, 1, &ncfg);
    out("eglChooseConfig -> %d n=%d cfg=%p err 0x%x", ok, ncfg, (void *)cfg, eglGetError());
    if (!ok || ncfg < 1) { out("FAIL: no config"); goto done; }

    EGLint vis = 0, rs = 0, gs = 0, bs = 0, as = 0, ds = 0, ss = 0, sid = 0;
    eglGetConfigAttrib(dpy, cfg, EGL_NATIVE_VISUAL_ID, &vis);
    eglGetConfigAttrib(dpy, cfg, EGL_RED_SIZE, &rs);
    eglGetConfigAttrib(dpy, cfg, EGL_GREEN_SIZE, &gs);
    eglGetConfigAttrib(dpy, cfg, EGL_BLUE_SIZE, &bs);
    eglGetConfigAttrib(dpy, cfg, EGL_ALPHA_SIZE, &as);
    eglGetConfigAttrib(dpy, cfg, EGL_DEPTH_SIZE, &ds);
    eglGetConfigAttrib(dpy, cfg, EGL_STENCIL_SIZE, &ss);
    eglGetConfigAttrib(dpy, cfg, EGL_SAMPLE_BUFFERS, &sid);
    out("config: visual=%d rgba=%d%d%d%d depth=%d stencil=%d samples=%d",
        vis, rs, gs, bs, as, ds, ss, sid);

    EGLSurface surf = eglCreateWindowSurface(dpy, cfg, (EGLNativeWindowType)win, NULL);
    out("eglCreateWindowSurface -> %p err 0x%x", (void *)surf, eglGetError());
    if (surf == EGL_NO_SURFACE) { out("FAIL: no surface"); goto done; }

    const EGLint ctx_attr[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    EGLContext ctx = eglCreateContext(dpy, cfg, EGL_NO_CONTEXT, ctx_attr);
    out("eglCreateContext -> %p err 0x%x", (void *)ctx, eglGetError());
    if (ctx == EGL_NO_CONTEXT) { out("FAIL: no context"); goto done; }

    ok = eglMakeCurrent(dpy, surf, surf, ctx);
    out("eglMakeCurrent -> %d err 0x%x", ok, eglGetError());
    if (!ok) { out("FAIL: make current"); goto done; }

    out("GL_VENDOR    : %s", (const char *)glGetString(GL_VENDOR));
    out("GL_RENDERER  : %s", (const char *)glGetString(GL_RENDERER));
    out("GL_VERSION   : %s", (const char *)glGetString(GL_VERSION));
    out("GL_SL_VERSION: %s", (const char *)glGetString(GL_SHADING_LANGUAGE_VERSION));
    out("GL_EXTENSIONS: %s", (const char *)glGetString(GL_EXTENSIONS));

    /* A minimal program: passes through a constant colour. */
    static const char *vs_src =
        "attribute vec2 a_pos;\n"
        "void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }\n";
    static const char *fs_src =
        "precision mediump float;\n"
        "uniform vec4 u_col;\n"
        "void main() { gl_FragColor = u_col; }\n";

    GLuint vs = compile(GL_VERTEX_SHADER, vs_src);
    GLuint fs = compile(GL_FRAGMENT_SHADER, fs_src);
    GLuint prog = 0;
    if (vs && fs) {
        prog = glCreateProgram();
        glAttachShader(prog, vs);
        glAttachShader(prog, fs);
        glBindAttribLocation(prog, 0, "a_pos");
        glLinkProgram(prog);
        GLint linked = 0;
        glGetProgramiv(prog, GL_LINK_STATUS, &linked);
        char log[512] = {0};
        glGetProgramInfoLog(prog, sizeof log - 1, NULL, log);
        out("program link -> %d %s", linked, log);
        if (!linked) prog = 0;
    }
    out("shaders: vs=%u fs=%u program=%u err 0x%x", vs, fs, prog, glGetError());

    static const GLfloat verts[] = {
        -0.8f, -0.8f,  0.8f, -0.8f,  0.0f, 0.8f
    };
    GLuint vbo = 0;
    glGenBuffers(1, &vbo);
    glBindBuffer(GL_ARRAY_BUFFER, vbo);
    glBufferData(GL_ARRAY_BUFFER, sizeof verts, verts, GL_STATIC_DRAW);
    out("vbo=%u err 0x%x", vbo, glGetError());

    PadState pad;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);

    int frames = 0;
    while (appletMainLoop() && frames < 1800) {   /* ~30 s at 60 Hz */
        padUpdate(&pad);
        if (padGetButtonsDown(&pad) & (HidNpadButton_Plus | HidNpadButton_Minus | HidNpadButton_B))
            break;

        glViewport(0, 0, 1280, 720);
        float t = (float)(frames % 120) / 120.0f;
        glClearColor(0.1f + 0.5f * t, 0.2f, 0.8f - 0.5f * t, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);

        if (prog) {
            glUseProgram(prog);
            glUniform4f(glGetUniformLocation(prog, "u_col"), 1.0f, 0.9f, 0.2f, 1.0f);
            glBindBuffer(GL_ARRAY_BUFFER, vbo);
            glEnableVertexAttribArray(0);
            glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, (const void *)0);
            glDrawArrays(GL_TRIANGLES, 0, 3);
        }

        eglSwapBuffers(dpy, surf);
        if (frames == 0)
            out("first frame: gl err 0x%x swap err 0x%x", glGetError(), eglGetError());
        frames++;
    }

    out("frames=%d final gl err 0x%x egl err 0x%x", frames, glGetError(), eglGetError());

done:
    if (g_log) {
        out("exit");
        fclose(g_log);
    }
    return 0;
}
