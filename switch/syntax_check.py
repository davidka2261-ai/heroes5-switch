#!/usr/bin/env python3
"""Parallel -fsyntax-only pass over the generated (lifted) sources.

A full object build of the generated modules takes tens of minutes, and ninja
stops at the first failing file, so bring-up iterations would otherwise find
one C-library incompatibility per rebuild.  This script compiles every source
with the same include paths and defines but without code generation, collects
all failures and prints the first error of each.

Usage (after a CMake configure has written build/switch/generated):
    python switch/syntax_check.py [-j N]
"""

import concurrent.futures
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UP = os.path.join(ROOT, "upstream", "pc_decomp_homm5")
GEN = os.path.join(ROOT, "build", "switch", "generated")
DEVKITPRO = os.environ.get("DEVKITPRO", "")
if not os.path.isdir(DEVKITPRO):
    DEVKITPRO = r"C:\devkitPro\msys2\opt\devkitpro"
GCC = os.path.join(DEVKITPRO, "devkitA64", "bin", "aarch64-none-elf-gcc.exe")

FLAGS = [
    "-march=armv8-a+crc+crypto", "-mtune=cortex-a57", "-mtp=soft",
    "-ftls-model=local-exec",
    "-fno-strict-aliasing",
    "-fwrapv", "-fno-math-errno", "-fvisibility=hidden", "-g0",
    "-D__SWITCH__", "-DVOID_GUEST_BASE=g_guest_base",
    "-O1", "-w",
    "-DRECOMP_GENERATED_CODE", "-DRECOMP_LOCAL_REGS",
    "-DRECOMP_PLAIN_MEMORY", "-DRECOMP_X87_WINDOW",
    "-I" + os.path.join(UP, "android", "runtime"),
    "-I" + os.path.join(UP, "android", "host"),
    "-I" + os.path.join(UP, "reference", "zlib"),
    "-I" + os.path.join(ROOT, "switch", "host"),
    "-I" + os.path.join(ROOT, "switch", "host", "include"),
    "-I" + GEN,
    "-I" + os.path.join(DEVKITPRO, "libnx", "include"),
    "-I" + os.path.join(DEVKITPRO, "portlibs", "switch", "include"),
    "-include", os.path.join(ROOT, "switch", "host", "nx_prelude.h"),
    "-include", os.path.join(ROOT, "switch", "host", "guest_base.h"),
    "-include", os.path.join(GEN, "edition.h"),
    "-fsyntax-only",
]


def sources():
    listing = os.path.join(GEN, "generated-sources.txt")
    with open(listing, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield os.path.join(UP, line.replace("/", os.sep))


def check(path):
    result = subprocess.run([GCC] + FLAGS + [path], capture_output=True, text=True,
                            errors="replace")
    if result.returncode == 0:
        return path, None
    lines = [l for l in result.stderr.splitlines() if re.search(r": (error|fatal error):", l)]
    return path, lines[0] if lines else result.stderr.splitlines()[0:1]


def main():
    jobs = int(sys.argv[sys.argv.index("-j") + 1]) if "-j" in sys.argv else os.cpu_count() or 4
    todo = list(sources())
    bad = []
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        for path, error in pool.map(check, todo):
            done += 1
            if error:
                bad.append((path, error))
                print("FAIL", os.path.relpath(path, UP), "\n    ", error, flush=True)
            elif done % 100 == 0:
                print("%d/%d ok" % (done, len(todo)), flush=True)
    print("\n%d sources, %d failed" % (len(todo), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
