"""Compile one generated object twice and show whether the profile was read.

The PGO build is silent about its profile (`-w`, `-Wno-missing-profile`), so a
run can look successful while GCC ignored every `.gcda`.  This recompiles a
single object with `-Wmissing-profile` and reports the warning GCC prints when
no profile is found, then compares the object size with the one ninja built.

    python -X utf8 switch/probe_pgo.py game-x86/game_1184.c
"""

import os
import shlex
import subprocess
import sys

NINJA = r"C:\devkitPro\msys2\opt\devkitpro\tools\bin\ninja.exe"
BUILD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build", "switch")
OUT = r"E:\h5build\probe.obj"


def main():
    source = sys.argv[1] if len(sys.argv) > 1 else "game-x86/game_1184.c"
    target = "CMakeFiles/h5_generated.dir/generated/patched/%s.obj" % source
    # With -o <somewhere>/probe.obj GCC looks for <somewhere>/probe.gcda, so
    # the real profile has to be copied under that name; without the copy the
    # run is the "no profile" baseline.
    gcda = os.path.join(BUILD, target[:-4] + ".gcda")
    probe_gcda = OUT[:-4] + ".gcda"
    if os.path.exists(probe_gcda):
        os.remove(probe_gcda)
    if "--noprofile" not in sys.argv and os.path.exists(gcda):
        with open(gcda, "rb") as src, open(probe_gcda, "wb") as dst:
            dst.write(src.read())
    text = subprocess.run([NINJA, "-C", BUILD, "-t", "commands", target],
                          capture_output=True).stdout.decode("utf-8", "replace")
    line = [l for l in text.splitlines() if l.strip()][-1]
    # posix quoting: include paths contain a space ("Проект Герои") and are
    # quoted in the command ninja prints.  Backslashes are turned into slashes
    # first, or posix quoting would eat the compiler's C:\ path.
    args = shlex.split(line.replace("\\", "/"))
    result = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-MD",):            # depfile tracking: not needed here
            i += 1
            continue
        if arg in ("-MT", "-MF"):
            i += 2
            continue
        if arg == "-o":
            result += ["-o", OUT]
            i += 2
            continue
        result.append("-Wmissing-profile" if arg == "-w" else arg)
        i += 1
    run = subprocess.run(result, capture_output=True)
    err = run.stderr.decode("utf-8", "replace")
    print("rc %d" % run.returncode)
    if err.strip():
        print(err.strip()[:1200])
    if os.path.exists(OUT):
        print("probe %d bytes, ninja build %d bytes"
              % (os.path.getsize(OUT), os.path.getsize(os.path.join(BUILD, target))))
    return run.returncode


if __name__ == "__main__":
    sys.exit(main())
