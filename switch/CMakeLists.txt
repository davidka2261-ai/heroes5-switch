cmake_minimum_required(VERSION 3.21)

project(heroes5 VERSION 0.1.0 LANGUAGES C)

# Nintendo Switch homebrew (devkitA64 + libnx).
# Configure with: -DCMAKE_TOOLCHAIN_FILE=<this dir>/switch-toolchain.cmake

set(NX_ROOT  "$ENV{DEVKITPRO}/libnx")
set(NX_TOOLS "$ENV{DEVKITPRO}/tools/bin")

set(NX_ARCH
    -march=armv8-a+crc+crypto
    -mtune=cortex-a57
    -mtp=soft
    -ftls-model=local-exec
)

add_executable(heroes5
    src/main.c
)

target_compile_options(heroes5 PRIVATE
    ${NX_ARCH}
    -ffunction-sections -fdata-sections
    -fno-strict-aliasing
    -D__SWITCH__
    -O2
    -Wall
)

target_include_directories(heroes5 PRIVATE
    ${NX_ROOT}/include
    "$ENV{DEVKITPRO}/portlibs/switch/include"
)

target_link_directories(heroes5 PRIVATE
    ${NX_ROOT}/lib
    "$ENV{DEVKITPRO}/portlibs/switch/lib"
)

target_link_options(heroes5 PRIVATE
    ${NX_ARCH}
    -fPIE
    -specs=${NX_ROOT}/switch.specs
    -Wl,--gc-sections
    -Wl,-Map=${CMAKE_BINARY_DIR}/heroes5.map
)

target_link_libraries(heroes5 PRIVATE
    nx
    m
)

# Keep the ELF alongside the NRO (elf2nro/--icon and debugging both want it).
set_target_properties(heroes5 PROPERTIES SUFFIX ".elf")

add_custom_command(TARGET heroes5 POST_BUILD
    COMMAND "${NX_TOOLS}/nacptool.exe" --create "Heroes V" "David" "${PROJECT_VERSION}"
            "${CMAKE_BINARY_DIR}/heroes5.nacp"
    COMMAND "${NX_TOOLS}/elf2nro.exe" "$<TARGET_FILE:heroes5>"
            "${CMAKE_BINARY_DIR}/heroes5.nro"
            "--icon=${NX_ROOT}/default_icon.jpg"
            "--nacp=${CMAKE_BINARY_DIR}/heroes5.nacp"
    COMMENT "Building heroes5.nro"
    VERBATIM
)

# --- memory / svcMapMemory probe (stage 0.5) --------------------------------
# Run once from the album and once as a title override; both modes differ in
# how much memory the process gets.
add_executable(heroes5_diag
    diag/diag.c
)

target_compile_options(heroes5_diag PRIVATE
    ${NX_ARCH}
    -ffunction-sections -fdata-sections
    -fno-strict-aliasing
    -D__SWITCH__
    -O2
    -Wall
)

target_include_directories(heroes5_diag PRIVATE
    ${NX_ROOT}/include
    "$ENV{DEVKITPRO}/portlibs/switch/include"
)

target_link_directories(heroes5_diag PRIVATE
    ${NX_ROOT}/lib
    "$ENV{DEVKITPRO}/portlibs/switch/lib"
)

target_link_options(heroes5_diag PRIVATE
    ${NX_ARCH}
    -fPIE
    -specs=${NX_ROOT}/switch.specs
    -Wl,--gc-sections
    -Wl,-Map=${CMAKE_BINARY_DIR}/heroes5_diag.map
)

target_link_libraries(heroes5_diag PRIVATE
    nx
    m
)

set_target_properties(heroes5_diag PROPERTIES SUFFIX ".elf")

add_custom_command(TARGET heroes5_diag POST_BUILD
    COMMAND "${NX_TOOLS}/nacptool.exe" --create "Heroes V diag" "David" "${PROJECT_VERSION}"
            "${CMAKE_BINARY_DIR}/heroes5_diag.nacp"
    COMMAND "${NX_TOOLS}/elf2nro.exe" "$<TARGET_FILE:heroes5_diag>"
            "${CMAKE_BINARY_DIR}/heroes5_diag.nro"
            "--icon=${NX_ROOT}/default_icon.jpg"
            "--nacp=${CMAKE_BINARY_DIR}/heroes5_diag.nacp"
    COMMENT "Building heroes5_diag.nro"
    VERBATIM
)

# --- EGL / GLES probe (stage 0.6) ------------------------------------------
add_executable(heroes5_gfx
    gfx/gfx.c
)

target_compile_options(heroes5_gfx PRIVATE
    ${NX_ARCH}
    -ffunction-sections -fdata-sections
    -fno-strict-aliasing
    -D__SWITCH__
    -O2
    -Wall
)

target_include_directories(heroes5_gfx PRIVATE
    ${NX_ROOT}/include
    "$ENV{DEVKITPRO}/portlibs/switch/include"
)

target_link_directories(heroes5_gfx PRIVATE
    ${NX_ROOT}/lib
    "$ENV{DEVKITPRO}/portlibs/switch/lib"
)

target_link_options(heroes5_gfx PRIVATE
    ${NX_ARCH}
    -fPIE
    -specs=${NX_ROOT}/switch.specs
    -Wl,--gc-sections
    -Wl,-Map=${CMAKE_BINARY_DIR}/heroes5_gfx.map
)

target_link_libraries(heroes5_gfx PRIVATE
    EGL
    GLESv2
    glapi
    drm_nouveau
    nx
    stdc++
    m
)

set_target_properties(heroes5_gfx PROPERTIES SUFFIX ".elf")

add_custom_command(TARGET heroes5_gfx POST_BUILD
    COMMAND "${NX_TOOLS}/nacptool.exe" --create "Heroes V gfx" "David" "${PROJECT_VERSION}"
            "${CMAKE_BINARY_DIR}/heroes5_gfx.nacp"
    COMMAND "${NX_TOOLS}/elf2nro.exe" "$<TARGET_FILE:heroes5_gfx>"
            "${CMAKE_BINARY_DIR}/heroes5_gfx.nro"
            "--icon=${NX_ROOT}/default_icon.jpg"
            "--nacp=${CMAKE_BINARY_DIR}/heroes5_gfx.nacp"
    COMMENT "Building heroes5_gfx.nro"
    VERBATIM
)

# --- generic-timer probe (CNTVCT vs CNTPCT from EL0) ------------------------
add_executable(heroes5_time
    time/time.c
)

target_compile_options(heroes5_time PRIVATE
    ${NX_ARCH}
    -ffunction-sections -fdata-sections
    -fno-strict-aliasing
    -D__SWITCH__
    -O2
    -Wall
)

target_include_directories(heroes5_time PRIVATE
    ${NX_ROOT}/include
    "$ENV{DEVKITPRO}/portlibs/switch/include"
)

target_link_directories(heroes5_time PRIVATE
    ${NX_ROOT}/lib
    "$ENV{DEVKITPRO}/portlibs/switch/lib"
)

target_link_options(heroes5_time PRIVATE
    ${NX_ARCH}
    -fPIE
    -specs=${NX_ROOT}/switch.specs
    -Wl,--gc-sections
    -Wl,-Map=${CMAKE_BINARY_DIR}/heroes5_time.map
)

target_link_libraries(heroes5_time PRIVATE
    nx
    m
)

set_target_properties(heroes5_time PROPERTIES SUFFIX ".elf")

add_custom_command(TARGET heroes5_time POST_BUILD
    COMMAND "${NX_TOOLS}/nacptool.exe" --create "Heroes V time" "David" "${PROJECT_VERSION}"
            "${CMAKE_BINARY_DIR}/heroes5_time.nacp"
    COMMAND "${NX_TOOLS}/elf2nro.exe" "$<TARGET_FILE:heroes5_time>"
            "${CMAKE_BINARY_DIR}/heroes5_time.nro"
            "--icon=${NX_ROOT}/default_icon.jpg"
            "--nacp=${CMAKE_BINARY_DIR}/heroes5_time.nacp"
    COMMENT "Building heroes5_time.nro"
    VERBATIM
)

# --- the game --------------------------------------------------------------
# android/host is the platform layer; switch/host replaces its Android glue and
# its Win32 memory backend.  The generated module sources come from the
# reference vanilla edition (upstream/generated/vanilla) and are compiled
# unchanged (see docs about re-identification).
set(UPSTREAM "${CMAKE_CURRENT_SOURCE_DIR}/../upstream/pc_decomp_homm5")
# A second configuration (the LTO experiment) reuses the first one's generated
# tree: generate.py is not parameterised by build directory, and the generated
# C is identical for both -- only the compile flags differ.
set(GEN_DIR "${CMAKE_BINARY_DIR}/generated" CACHE PATH "generated source tree")
option(H5_SKIP_GENERATE "reuse an existing generated tree (H5_GEN_DIR)" OFF)

find_program(PYTHON NAMES python3 python)
if(NOT PYTHON)
    message(FATAL_ERROR "Python 3 is required to prepare the edition glue")
endif()
if(NOT H5_SKIP_GENERATE)
    execute_process(
        COMMAND "${PYTHON}" "${CMAKE_CURRENT_SOURCE_DIR}/generate.py"
        RESULT_VARIABLE GENERATE_RC)
    if(NOT GENERATE_RC EQUAL 0)
        message(FATAL_ERROR "switch/generate.py failed (${GENERATE_RC})")
    endif()
endif()

file(STRINGS "${GEN_DIR}/generated-sources.txt" H5_GENERATED_SOURCES)
# The list holds paths relative to the project root (see generate.py): most
# point at the upstream tree, the call-protocol pass writes patched copies
# under build/switch/generated/patched.
list(TRANSFORM H5_GENERATED_SOURCES PREPEND "${CMAKE_CURRENT_SOURCE_DIR}/../")
# The patched copies sit in a mirror tree, so each module's own folder joins
# the include path for its *_funcs.h.
file(STRINGS "${GEN_DIR}/generated-includes.txt" H5_GENERATED_INCLUDES)
list(TRANSFORM H5_GENERATED_INCLUDES PREPEND "${CMAKE_CURRENT_SOURCE_DIR}/../")

file(GLOB H5_UPSTREAM_HOST "${UPSTREAM}/android/host/*.c")
list(REMOVE_ITEM H5_UPSTREAM_HOST
    "${UPSTREAM}/android/host/android_main.c"
    "${UPSTREAM}/android/host/main.c"
    "${UPSTREAM}/android/host/memory.c"
    "${UPSTREAM}/android/host/core.c"
    "${UPSTREAM}/android/host/kernel32.c"
    "${UPSTREAM}/android/host/files.c"
    "${UPSTREAM}/android/host/d3d9_gl.c"
    "${UPSTREAM}/android/host/d3d9_device.c"
    "${UPSTREAM}/android/host/d3d9_resource.c"
    "${UPSTREAM}/android/host/perf.c"
    "${UPSTREAM}/android/host/network.c"
    # Migration base: Android-only units (properties/AAudio/touch UI/DXVK) and
    # the two clang-vector native files.  They come back one by one once the
    # base runs on the console.
    "${UPSTREAM}/android/host/fmod_output.c"
    "${UPSTREAM}/android/host/particle_native.c"
    "${UPSTREAM}/android/host/particle_spawn_native.c"
    "${UPSTREAM}/android/host/perf_diag.c"
    "${UPSTREAM}/android/host/vertex_native.c"
    "${UPSTREAM}/android/host/worldpose_native.c")

set_source_files_properties(
    "${UPSTREAM}/android/host/zlib_deflate_native.c"
    PROPERTIES COMPILE_OPTIONS "-Dz_errmsg=h5z_errmsg")

set(H5_HOST_SOURCES
    ${H5_UPSTREAM_HOST}
    "${GEN_DIR}/host/core.c"
    "${GEN_DIR}/host/kernel32.c"
    "${GEN_DIR}/host/files.c"
    "${GEN_DIR}/host/network.c"
    "${GEN_DIR}/host/d3d9_gl.c"
    "${GEN_DIR}/host/d3d9_device.c"
    "${GEN_DIR}/host/d3d9_resource.c"
    "${GEN_DIR}/host/perf.c"
    "${UPSTREAM}/android/host/zlib_deflate_native.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/gl_record.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/audio_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/memory.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/platform_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/main_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/nx_compat.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/nx_threads.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/wininet_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/nx_ifaddrs.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/nx_hooks.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/profile_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/bench_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/zlib_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/native_switches.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/upscale_nx.c"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/migration_stubs.c"
)

# Guest sampling profiler (host/profile_nx.c): -DRECOMP_PROFILE_GUEST makes
# RECOMP_ENTER record g_cur_func, and this file samples it.  Diagnostic only:
# the store costs a little on every lifted call, and the sampler wakes a thread
# 4000 times a second, so keep it off for normal builds and turn it on from the
# cache (cmake -DH5_GUEST_PROFILE=ON) when looking for hot functions.
option(H5_GUEST_PROFILE "Sample g_cur_func to find hot lifted functions" OFF)

set(H5_ZLIB_SOURCES
    "${UPSTREAM}/reference/zlib/adler32.c"
    "${UPSTREAM}/reference/zlib/crc32.c"
    "${UPSTREAM}/reference/zlib/inffast.c"
    "${UPSTREAM}/reference/zlib/inflate.c"
    "${UPSTREAM}/reference/zlib/inftrees.c"
    "${UPSTREAM}/reference/zlib/zutil.c"
    # The reference tree vendors only the inflate subset; the resource loader
    # calls inflateBack*, so the missing zlib 1.3.1 file lives in the port.
    "${CMAKE_CURRENT_SOURCE_DIR}/third_party/zlib/infback.c"
)

# MojoShader (zlib), same pinned snapshot and profile set as the Android build
# (upstream tools/build_android.py); d3d9_shader.c and d3dx9.c need it.
set(H5_MOJOSHADER_DIR "${UPSTREAM}/reference/mojoshader")
set(H5_MOJOSHADER_SOURCES
    "${H5_MOJOSHADER_DIR}/mojoshader.c"
    "${H5_MOJOSHADER_DIR}/mojoshader_common.c"
    "${H5_MOJOSHADER_DIR}/mojoshader_assembler.c"
    "${H5_MOJOSHADER_DIR}/mojoshader_preprocessor.c"
    "${H5_MOJOSHADER_DIR}/mojoshader_lexer.c"
    "${H5_MOJOSHADER_DIR}/profiles/mojoshader_profile_common.c"
    "${H5_MOJOSHADER_DIR}/profiles/mojoshader_profile_glsl.c"
    "${H5_MOJOSHADER_DIR}/profiles/mojoshader_profile_d3d.c"
    "${H5_MOJOSHADER_DIR}/profiles/mojoshader_profile_bytecode.c"
)

set(H5_INCLUDES
    "${GEN_DIR}/runtime"
    "${UPSTREAM}/android/runtime"
    "${UPSTREAM}/android/host"
    "${UPSTREAM}/reference/zlib"
    "${CMAKE_CURRENT_SOURCE_DIR}/host"
    "${CMAKE_CURRENT_SOURCE_DIR}/host/include"
    "${GEN_DIR}"
    ${H5_GENERATED_INCLUDES}
    "${NX_ROOT}/include"
    "$ENV{DEVKITPRO}/portlibs/switch/include"
)

# CMake drops repeated identical options, so the -include flags have to be one
# SHELL: string; otherwise only the last file would be pre-included.
set(H5_PREINCLUDE
    "SHELL:-include \"${CMAKE_CURRENT_SOURCE_DIR}/host/nx_prelude.h\" -include \"${CMAKE_CURRENT_SOURCE_DIR}/host/guest_base.h\" -include \"${GEN_DIR}/edition.h\"")
set(H5_HOST_PREINCLUDE
    "SHELL:-include \"${CMAKE_CURRENT_SOURCE_DIR}/host/nx_prelude.h\" -include \"${CMAKE_CURRENT_SOURCE_DIR}/host/guest_base.h\" -include \"${CMAKE_CURRENT_SOURCE_DIR}/host/nx_compat.h\" -include \"${CMAKE_CURRENT_SOURCE_DIR}/host/nx_hooks.h\" -include \"${GEN_DIR}/edition.h\"")

set(H5_ALL_FLAGS
    ${NX_ARCH}
    -ffunction-sections -fdata-sections
    -fno-strict-aliasing
    -fwrapv
    -fno-math-errno
    # The x86 original never fuses a*b+c: keep the same rounding, or the
    # simulation's float results drift from the game's own checksums.
    -ffp-contract=off
    -fvisibility=hidden
    -fPIC
    -g0
    -D__SWITCH__
    -DVOID_GUEST_BASE=g_guest_base
)
# Keep the guest base in x28 (see host/guest_base.h): one add per guest memory
# access instead of a load plus an add.  It must be off for an LTO build: a
# global register variable cannot survive GCC's IR merge (lto1: "global
# register variable follows a function definition"), so LTO and x28 are
# mutually exclusive until the base becomes a function argument.
option(H5_GUEST_BASE_REG "Keep the guest base in the callee-saved x28" ON)
if(H5_GUEST_BASE_REG)
    list(APPEND H5_ALL_FLAGS -DH5_GUEST_BASE_REG)
endif()

set(H5_GEN_OPT "-O2" CACHE STRING "optimisation flag for the lifted (generated) code")
set(H5_GEN_PROFILE "" CACHE STRING "PGO for the lifted code: empty, generate, or use")
set(H5_GEN_LTO OFF CACHE BOOL "link-time optimisation for the lifted code")

if(H5_GEN_LTO)
    # The lifted code is 1371 translation units of mostly tiny functions, and
    # upstream's Android build uses ThinLTO + PGO precisely for the cross-unit
    # inlining.  switch/link_ascii.py repeats the optimisation level and the
    # codegen flags on the link line, because ltrans would otherwise run at
    # -O0.
    set(H5_GEN_LTO_FLAGS -flto)
else()
    set(H5_GEN_LTO_FLAGS "")
endif()
if(H5_GEN_PROFILE STREQUAL "generate")
    # -ftest-coverage only writes the .gcno notes file next to the object; the
    # code is unchanged.  Without it the .gcda holds function idents that no
    # tool can name (gcov needs the notes), and the only way to attribute the
    # collected counters to functions is to recompile the whole tree again.
    # A list, not one quoted string: CMake would pass a single argument with
    # spaces in it and GCC rejects it ("unrecognized command-line option").
    set(H5_GEN_PGO_FLAGS -fprofile-generate -ftest-coverage)
    set(H5_PGO_DUMP 1)
elseif(H5_GEN_PROFILE STREQUAL "use")
    # -fprofile-correction: the guest runs several threads, so the counters of
    # a few blocks disagree; without it GCC drops those functions' profiles.
    set(H5_GEN_PGO_FLAGS -fprofile-use -fprofile-correction -Wno-missing-profile)
    set(H5_PGO_DUMP 0)
else()
    set(H5_GEN_PGO_FLAGS "")
    set(H5_PGO_DUMP 0)
endif()

add_library(h5_generated OBJECT ${H5_GENERATED_SOURCES})
target_compile_options(h5_generated PRIVATE
    ${H5_ALL_FLAGS}
    # Upstream's Android build compiles the lifted code at -O2 (plus ThinLTO and
    # PGO); -O1 here cost more than a third of the speed.  Measured on this
    # toolchain: -O2 also builds faster and produces smaller objects than -O1.
    ${H5_GEN_OPT}
    -w
    -DRECOMP_GENERATED_CODE
    -DRECOMP_LOCAL_REGS
    -DRECOMP_PLAIN_MEMORY
    -DRECOMP_X87_WINDOW
    ${H5_GEN_PGO_FLAGS}
    ${H5_GEN_LTO_FLAGS}
    $<$<BOOL:${H5_GUEST_PROFILE}>:-DRECOMP_PROFILE_GUEST>
    ${H5_PREINCLUDE}
)
target_include_directories(h5_generated PRIVATE ${H5_INCLUDES})

add_library(h5_host OBJECT ${H5_HOST_SOURCES})
target_compile_options(h5_host PRIVATE
    ${H5_ALL_FLAGS}
    # The host layer is where the frame actually goes: the GL/D3D9 shims (draw
    # path, sparse/remap, API).  It was the only target left at -O2; the guest
    # code has always been -O3.  Universal: nothing game-specific here.
    -O3
    -std=gnu11
    -Wall
    -Wno-unused-function -Wno-unused-variable -Wno-unused-but-set-variable
    -DRECOMP_TRACE -DRECOMP_X87_WINDOW
    -DH5_PGO_DUMP=${H5_PGO_DUMP}
    $<$<BOOL:${H5_GUEST_PROFILE}>:-DH5_GUEST_PROFILE=1>
    ${H5_HOST_PREINCLUDE}
)
target_include_directories(h5_host PRIVATE ${H5_INCLUDES})

# Host-only LTO: the six generated host files (D3D9/GL layer, file layer) are
# compiled as LTO IR, the generated guest code is not, so the guest keeps x28.
# These units see the guest base as an ordinary global (H5_HOST_LTO in
# host/guest_base.h); mixing the two views is safe because the address never
# changes after void_guest_reserve().  Measured on the console: the host draw
# path and glDraw submission get ~13 % cheaper, which is what the full LTO
# build gained while its guest side lost more than that on x28.
option(H5_HOST_LTO "LTO for the port's host layer only (guest keeps x28)" OFF)
if(H5_HOST_LTO)
    set_source_files_properties(
        "${GEN_DIR}/host/core.c" "${GEN_DIR}/host/kernel32.c"
        "${GEN_DIR}/host/files.c" "${GEN_DIR}/host/d3d9_gl.c"
        "${GEN_DIR}/host/d3d9_device.c" "${GEN_DIR}/host/d3d9_resource.c"
        PROPERTIES COMPILE_OPTIONS "-flto;-ffixed-x28;-UH5_GUEST_BASE_REG;-DH5_HOST_LTO")
endif()

# [rt] GL command stream: every host unit but the player itself sees the gl*
# names as recording wrappers (host/gl_record.h).  A per-source option, not a
# target one, because gl_record.c must call the real GL.  APPEND keeps the LTO
# flags set just above.
set(H5_RECORD_PREINCLUDE "-include" "${CMAKE_CURRENT_SOURCE_DIR}/host/gl_record.h")
foreach(H5_HOST_SRC ${H5_HOST_SOURCES})
    if(NOT "${H5_HOST_SRC}" STREQUAL "${CMAKE_CURRENT_SOURCE_DIR}/host/gl_record.c")
        set_property(SOURCE "${H5_HOST_SRC}" APPEND PROPERTY COMPILE_OPTIONS "${H5_RECORD_PREINCLUDE}")
    endif()
endforeach()

add_library(h5_zlib OBJECT ${H5_ZLIB_SOURCES})
target_compile_options(h5_zlib PRIVATE ${H5_ALL_FLAGS} -O2 -w)
target_include_directories(h5_zlib PRIVATE ${H5_INCLUDES})

add_library(h5_mojoshader OBJECT ${H5_MOJOSHADER_SOURCES})
target_compile_options(h5_mojoshader PRIVATE
    ${H5_ALL_FLAGS}
    -O2
    -w
    -DMOJOSHADER_FLIP_RENDERTARGET
    -DMOJOSHADER_DEPTH_CLIPPING
    -DSUPPORT_PROFILE_HLSL=0
    -DSUPPORT_PROFILE_ARB1=0
    -DSUPPORT_PROFILE_ARB1_NV=0
    -DSUPPORT_PROFILE_METAL=0
    -DSUPPORT_PROFILE_SPIRV=0
    -DSUPPORT_PROFILE_GLSPIRV=0
    -DSUPPORT_PROFILE_GLSL120=0
)
target_include_directories(h5_mojoshader PRIVATE
    "${H5_MOJOSHADER_DIR}"
    "${UPSTREAM}/android/runtime"
)

add_executable(heroes5_game
    $<TARGET_OBJECTS:h5_generated>
    $<TARGET_OBJECTS:h5_host>
    $<TARGET_OBJECTS:h5_zlib>
    $<TARGET_OBJECTS:h5_mojoshader>
)

target_link_directories(heroes5_game PRIVATE
    ${NX_ROOT}/lib
    "$ENV{DEVKITPRO}/portlibs/switch/lib"
)

target_link_options(heroes5_game PRIVATE
    ${NX_ARCH}
    -fPIE
    -specs=${NX_ROOT}/switch.specs
    -Wl,--gc-sections
    # host/nx_threads.c: every new thread starts with the x28 guest base.
    -Wl,--wrap=pthread_create
    -Wl,-Map=${CMAKE_BINARY_DIR}/heroes5_game.map
)

target_link_libraries(heroes5_game PRIVATE
    EGL
    GLESv2
    glapi
    drm_nouveau
    nx
    stdc++
    m
)

set_target_properties(heroes5_game PROPERTIES SUFFIX ".elf")

add_custom_command(TARGET heroes5_game POST_BUILD
    COMMAND "${NX_TOOLS}/nacptool.exe" --create "Heroes V" "David" "${PROJECT_VERSION}"
            "${CMAKE_BINARY_DIR}/heroes5_game.nacp"
    COMMAND "${NX_TOOLS}/elf2nro.exe" "$<TARGET_FILE:heroes5_game>"
            "${CMAKE_BINARY_DIR}/heroes5_game.nro"
            "--icon=${NX_ROOT}/default_icon.jpg"
            "--nacp=${CMAKE_BINARY_DIR}/heroes5_game.nacp"
    COMMENT "Building heroes5_game.nro"
    VERBATIM
)
