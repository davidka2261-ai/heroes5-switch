/* Small libc shims that both the host layer and the generated (lifted) code
 * need, force-included before anything else.
 *
 * bionic exposes _setjmp()/_longjmp() as the signal-mask-free variants of
 * setjmp()/longjmp(); the guest exception runtime (android/host/eh.c) and the
 * RECOMP_EH_ENTER landing pad are written against them.  newlib only offers
 * sigsetjmp()/siglongjmp() here, and those make a signal system call on every
 * lifted function with an EH frame, which Horizon does not provide.  Plain
 * setjmp()/longjmp() are exactly what the code wants. */
#pragma once

#include <setjmp.h>

/* machine/setjmp.h may have defined these as sigsetjmp(sig, 0) wrappers. */
#undef _setjmp
#undef _longjmp
#define _setjmp(env) setjmp(env)
#define _longjmp(env, value) longjmp((env), (value))

/* Upstream's host layer is written for clang, whose <stdatomic.h> exposes the
 * __c11_atomic_* builtins.  GCC has the same operations as __atomic_*, and
 * the memory orders are the same constants (__ATOMIC_*), so the mapping is
 * exact.  Added for the 0.9.1 host layer (native_mode.h, ai/network code). */
#ifndef __c11_atomic_load
#define __c11_atomic_load(p, o) __atomic_load_n((p), (o))
#define __c11_atomic_store(p, v, o) __atomic_store_n((p), (v), (o))
#define __c11_atomic_exchange(p, v, o) __atomic_exchange_n((p), (v), (o))
#define __c11_atomic_fetch_add(p, v, o) __atomic_fetch_add((p), (v), (o))
#define __c11_atomic_compare_exchange_strong(p, e, d, s, f) \
    __atomic_compare_exchange_n((p), (e), (d), 0, (s), (f))
#endif
