# Standalone CMake toolchain for devkitA64 (Nintendo Switch).
#
# devkitPro ships cmake/Switch.cmake, but it deliberately refuses to run on a
# native Windows CMake (`dkp-initialize-path.cmake` requires an msys2 build of
# CMake).  The Windows devkitA64 binaries themselves are native (KERNEL32 /
# msvcrt only), so the toolchain can be driven directly without msys2.
#
# Set DEVKITPRO before configuring, e.g.
#   $env:DEVKITPRO = 'C:\devkitPro\msys2\opt\devkitpro'

if(NOT DEFINED ENV{DEVKITPRO})
    message(FATAL_ERROR "DEVKITPRO is not set")
endif()

set(DEVKITPRO "$ENV{DEVKITPRO}")
set(DKP_BIN "${DEVKITPRO}/devkitA64/bin")

set(CMAKE_SYSTEM_NAME      Generic)
set(CMAKE_SYSTEM_VERSION   1)
set(CMAKE_SYSTEM_PROCESSOR aarch64)

set(CMAKE_C_COMPILER   "${DKP_BIN}/aarch64-none-elf-gcc.exe")
set(CMAKE_CXX_COMPILER "${DKP_BIN}/aarch64-none-elf-g++.exe")
set(CMAKE_ASM_COMPILER "${DKP_BIN}/aarch64-none-elf-gcc.exe")
set(CMAKE_AR           "${DKP_BIN}/aarch64-none-elf-gcc-ar.exe"     CACHE FILEPATH "")
set(CMAKE_RANLIB       "${DKP_BIN}/aarch64-none-elf-gcc-ranlib.exe" CACHE FILEPATH "")
set(CMAKE_OBJCOPY      "${DKP_BIN}/aarch64-none-elf-objcopy.exe"    CACHE FILEPATH "")
set(CMAKE_OBJDUMP      "${DKP_BIN}/aarch64-none-elf-objdump.exe"    CACHE FILEPATH "")
set(CMAKE_STRIP        "${DKP_BIN}/aarch64-none-elf-strip.exe"      CACHE FILEPATH "")

set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)

set(CMAKE_FIND_ROOT_PATH
    "${DEVKITPRO}/devkitA64"
    "${DEVKITPRO}/libnx"
    "${DEVKITPRO}/portlibs/switch")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
