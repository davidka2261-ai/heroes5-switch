/* Host-side native overrides and this build.
 *
 * Upstream binds the Switch-side implementations of lifted functions in the
 * android/host C files by renaming the generated definition to <name>_lifted
 * (tools/port_patches.py).
 * The generated copy in this repository was produced from the reference
 * vanilla executable; the 1C executable is a different build, so those
 * address-named seams are not valid here yet.
 *
 * Compiling the host files still needs their names to be distinct from the
 * generated ones (the FMOD addresses are identical across editions), and the
 * dead native bodies still reference <name>_lifted.  This header renames every
 * host-side address-named symbol out of the generated namespace and
 * nx_hooks.c provides weak _lifted stubs; a later re-identification pass will
 * replace this mechanism with real address mapping.
 */
#ifndef VOID_NX_HOOKS_H
#define VOID_NX_HOOKS_H

/* game (ToE addresses; vanilla uses different ones) */
#define sub_00A46BC0 nx_sub_00A46BC0
#define sub_008CD870 nx_sub_008CD870
#define sub_0081F500 nx_sub_0081F500
#define sub_0081F670 nx_sub_0081F670
#define sub_00C11400 nx_sub_00C11400
#define sub_00A9CDC0 nx_sub_00A9CDC0
#define sub_00CC5F50 nx_sub_00CC5F50
#define sub_008863A0 nx_sub_008863A0
#define sub_006B92E0 nx_sub_006B92E0
#define sub_00A50560 nx_sub_00A50560

/* fmod: the DLL is byte-identical across editions, so the generated vanilla
 * module really does define these; keep the host wrappers out of its way. */
#define sub_1102BC0B nx_sub_1102BC0B
#define sub_110277DD nx_sub_110277DD
#define sub_1102B103 nx_sub_1102B103
#define sub_1102B635 nx_sub_1102B635
#define sub_1102B659 nx_sub_1102B659
#define sub_1102B6BB nx_sub_1102B6BB
#define sub_1102B6F8 nx_sub_1102B6F8
#define sub_1102B716 nx_sub_1102B716
#define sub_1102B7CA nx_sub_1102B7CA
#define sub_1102B844 nx_sub_1102B844
#define sub_1102B8A8 nx_sub_1102B8A8
#define sub_1102B9C5 nx_sub_1102B9C5
#define sub_1102BAB5 nx_sub_1102BAB5
#define sub_1102BABE nx_sub_1102BABE
#define sub_1102BE47 nx_sub_1102BE47
#define sub_1102D53A nx_sub_1102D53A

#endif
