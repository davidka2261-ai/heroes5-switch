/* dlfcn shim for Horizon: no shared libraries are loaded at run time.
 * core.c resolves host frames through dladdr() and d3d9_dxvk.c (disabled for
 * the legacy-UI editions) probes for libh5dxvk.so; both degrade gracefully. */
#ifndef VOID_NX_DLFCN_H
#define VOID_NX_DLFCN_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    const char *dli_fname;
    void *dli_fbase;
    const char *dli_sname;
    void *dli_saddr;
} Dl_info;

#define RTLD_LAZY 1
#define RTLD_NOW 2
#define RTLD_LOCAL 0
#define RTLD_GLOBAL 0x100

void *dlopen(const char *file, int mode);
void *dlsym(void *handle, const char *name);
int dlclose(void *handle);
char *dlerror(void);
int dladdr(const void *address, Dl_info *info);

#ifdef __cplusplus
}
#endif

#endif
