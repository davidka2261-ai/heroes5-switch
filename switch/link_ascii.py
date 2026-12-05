#!/usr/bin/env python3
"""Link heroes5_game with an ASCII-only object list.

GNU ld on Windows converts its command line through the ANSI code page, so it
cannot open object files whose path contains non-ASCII characters; the project
lives under "E:\\Проект Герои".  gcc itself opens source files through the wide
API, which is why compiling works and only the link step fails.

This script hard-links every object into an ASCII directory on the same volume
(no extra space, instant), writes a response file and runs the same link gcc
invocation CMake would.  Run it after `cmake --build ... --target heroes5_game`
has compiled the objects (the link step itself may fail).

The longer-term fix is to configure the build from an ASCII path (e.g. a
`subst` drive); until then this keeps the tree where it is.

    python switch/link_ascii.py [-v]
"""

import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# H5_BUILD lets a second configuration (e.g. the LTO experiment) link its own
# objects instead of build/switch.  The hard-link directory gets a suffix so
# the two builds never share objects.
BUILD = os.environ.get("H5_BUILD") or os.path.join(ROOT, "build", "switch")
TARGETS = ("h5_generated", "h5_host", "h5_zlib", "h5_mojoshader")

DEVKITPRO = os.environ.get("DEVKITPRO", "")
if not os.path.isdir(DEVKITPRO):
    DEVKITPRO = r"C:\devkitPro\msys2\opt\devkitpro"
GCC = os.path.join(DEVKITPRO, "devkitA64", "bin", "aarch64-none-elf-gcc.exe")
TOOLS = os.path.join(DEVKITPRO, "tools", "bin")

# Keep the hard links on the same volume as the objects (hard links cannot
# cross volumes) but under a pure ASCII path.
DRIVE = os.path.splitdrive(ROOT)[0] or "C:"
LINK_DIR = DRIVE + os.sep + "h5build"
if os.environ.get("H5_BUILD"):
    LINK_DIR += "_" + os.path.basename(BUILD)
MANIFEST = os.path.join(LINK_DIR, "manifest.json")


def objects():
    """The object files of the current build graph.

    Walking CMakeFiles/<target>.dir would also pick up objects whose source
    has since left the graph (a generated source moving from the upstream
    tree into generated/patched leaves the old .obj behind), and two objects
    for the same symbols break the link with multiple definitions.  ninja
    knows the live edges, so ask it.
    """
    found = []
    ninja = shutil.which("ninja") or os.path.join(DEVKITPRO, "tools", "bin", "ninja.exe")
    if os.path.exists(ninja):
        listing = subprocess.run([ninja, "-t", "targets", "all"], cwd=BUILD,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
        prefixes = tuple("CMakeFiles/" + target + ".dir/" for target in TARGETS)
        for line in listing.stdout.splitlines():
            output = line.split(":", 1)[0].strip().replace("$ ", " ").replace("$:", ":")
            if not output.endswith(".obj") or not output.startswith(prefixes):
                continue
            path = os.path.join(BUILD, output.replace("/", os.sep))
            if os.path.isfile(path):
                found.append(path)
    if not found:
        # No ninja: fall back to the directory walk (may include stale objects).
        for target in TARGETS:
            base = os.path.join(BUILD, "CMakeFiles", target + ".dir")
            for parent, _dirs, files in os.walk(base):
                for name in files:
                    if name.endswith(".obj"):
                        found.append(os.path.join(parent, name))
    found.sort()
    return found


def sync_links(paths):
    """Give every object a stable ASCII name; refresh changed ones."""
    os.makedirs(LINK_DIR, exist_ok=True)
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            previous = json.load(f)
    except (OSError, ValueError):
        previous = {}

    current = {}
    for index, path in enumerate(paths):
        name = "%05d.o" % index
        link = os.path.join(LINK_DIR, name)
        stat = os.stat(path)
        stamp = [stat.st_size, stat.st_mtime_ns]
        current[name] = [path, stamp]
        if previous.get(name, [None, None])[1] == stamp and os.path.exists(link):
            continue
        if os.path.exists(link):
            os.unlink(link)
        os.link(path, link)

    for name in set(previous) - set(current):
        stale = os.path.join(LINK_DIR, name)
        if os.path.exists(stale):
            os.unlink(stale)

    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=0)
    return [os.path.join(LINK_DIR, name) for name in sorted(current)], current


def link_profiles(current):
    """Hard-link every object's .gcda next to its ASCII .o name.

    With -flto the profile is read again during the link (ltrans), and GCC
    derives the .gcda name from the object file it was given -- which here is
    E:\\h5build\\00001.o, not the original path under build/switch.  Without
    this the link silently compiles without feedback.
    """
    linked = 0
    for name, (path, _stamp) in current.items():
        gcda = path[:-4] + ".gcda"
        if not os.path.exists(gcda):
            continue
        target = os.path.join(LINK_DIR, name[:-2] + ".gcda")
        try:
            if os.path.exists(target):
                os.unlink(target)
            os.link(gcda, target)
            linked += 1
        except OSError:
            shutil.copy2(gcda, target)
            linked += 1
    return linked


def run(command, cwd=None):
    print(" ".join(command[:4]) + " ...")
    env = dict(os.environ)
    # switch.specs expands $DEVKITPRO when it includes switch.ld; the shell may
    # carry a POSIX-style value that only MSYS understands.
    env["DEVKITPRO"] = DEVKITPRO
    env["DEVKITARM"] = os.path.join(DEVKITPRO, "devkitA64")
    env["PATH"] = os.pathsep.join([
        os.path.join(DEVKITPRO, "tools", "bin"),
        os.path.join(DEVKITPRO, "devkitA64", "bin"),
        os.path.join(DEVKITPRO, "portlibs", "switch", "bin"),
        env.get("PATH", ""),
    ])
    result = subprocess.run(command, cwd=cwd, env=env)
    if result.returncode != 0:
        raise SystemExit("command failed (%d)" % result.returncode)


def main():
    verbose = "-v" in sys.argv
    paths = objects()
    if not paths:
        raise SystemExit("no objects in %s; build the targets first" % BUILD)

    # PGO: objects built with -fprofile-generate need libgcov at link time; the
    # driver adds it when the same flag is on the link line.
    pgo = ""
    lto = ""
    host_lto = False
    gen_opt = "-O3"
    try:
        with open(os.path.join(BUILD, "CMakeCache.txt"), encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("H5_GEN_PROFILE:"):
                    pgo = line.split("=", 1)[1].strip()
                elif line.startswith("H5_GEN_LTO:"):
                    lto = line.split("=", 1)[1].strip()
                elif line.startswith("H5_HOST_LTO:"):
                    host_lto = line.split("=", 1)[1].strip() in ("ON", "TRUE", "1")
                elif line.startswith("H5_GEN_OPT:"):
                    gen_opt = line.split("=", 1)[1].strip() or "-O3"
    except OSError:
        pass
    # Host-only LTO: the generated guest code is not compiled with -flto (it
    # keeps x28); only the port's host layer is.  The link still has to run
    # LTRANS and repeat the optimisation and profile flags.
    if host_lto or os.environ.get("H5_LINK_LTO") == "1":
        lto = "host"

    linked, current = sync_links(paths)
    elf = os.path.join(LINK_DIR, "heroes5_game.elf")
    response = os.path.join(LINK_DIR, "heroes5_game.rsp")
    with open(response, "w", encoding="ascii") as f:
        for path in linked:
            f.write(path.replace("\\", "/") + "\n")

    map_path = os.path.join(LINK_DIR, "heroes5_game.map").replace("\\", "/")
    command = [
        GCC,
        "-march=armv8-a+crc+crypto", "-mtune=cortex-a57", "-mtp=soft",
        "-ftls-model=local-exec",
        "-fPIE",
        "-specs=" + os.path.join(DEVKITPRO, "libnx", "switch.specs").replace("\\", "/"),
        "-Wl,--gc-sections",
        # host/nx_threads.c: every new thread starts with the x28 guest base.
        "-Wl,--wrap=pthread_create",
        "-Wl,-Map=" + map_path,
        "-o", elf,
    ]
    if pgo == "generate":
        # host/main_nx.c: __wrap_fopen rewrites libgcov's .gcda paths, which
        # otherwise carry "E:\..." and cannot exist on Horizon.
        command.append("-Wl,--wrap=fopen")
        command.append("-fprofile-generate")
    if lto:
        # Link-time optimisation: the generated code is 1371 translation units
        # of small functions, and LTO is what upstream's Android build uses
        # (ThinLTO + PGO).  The optimisation level and the codegen flags must
        # be repeated here -- ltrans re-runs the passes at link time and would
        # otherwise fall back to -O0.
        command[1:1] = [
            "-flto=8", gen_opt,
            "-fno-strict-aliasing", "-fwrapv", "-fno-math-errno",
            "-ffp-contract=off", "-fvisibility=hidden",
            # LTRANS is where the code is actually generated: without this the
            # host IR would use x28 as an ordinary callee-saved register and
            # clobber the guest base that non-LTO code still reads.
            "-ffixed-x28",
        ]
        if pgo == "use":
            command[1:1] = ["-fprofile-use", "-fprofile-correction",
                            "-Wno-missing-profile"]
            print("lto: linked %d profile files" % link_profiles(current))
    command += [
        "-Wl,--start-group",
        "@" + response.replace("\\", "/"),
        "-L" + os.path.join(DEVKITPRO, "libnx", "lib").replace("\\", "/"),
        "-L" + os.path.join(DEVKITPRO, "portlibs", "switch", "lib").replace("\\", "/"),
        "-lEGL", "-lGLESv2", "-lglapi", "-ldrm_nouveau", "-lnx", "-lstdc++", "-lm",
        "-Wl,--end-group",
    ]
    if verbose:
        print("\n".join(command))
    run(command)

    # Same packaging step as the CMake post-build command.
    nacp = os.path.join(LINK_DIR, "heroes5_game.nacp")
    nro = os.path.join(LINK_DIR, "heroes5_game.nro")
    run([os.path.join(TOOLS, "nacptool.exe"), "--create", "Heroes V", "David", "0.1.0", nacp])
    run([os.path.join(TOOLS, "elf2nro.exe"), elf, nro,
         "--icon=" + os.path.join(DEVKITPRO, "libnx", "default_icon.jpg"), "--nacp=" + nacp])

    # Keep the artifacts where the build tree (and upload.ps1) expect them.
    os.makedirs(BUILD, exist_ok=True)
    for name in ("heroes5_game.elf", "heroes5_game.nro", "heroes5_game.nacp"):
        source = os.path.join(LINK_DIR, name)
        if os.path.exists(source):
            shutil.copy2(source, os.path.join(BUILD, name))
    print("linked %d objects -> %s" % (len(linked), os.path.join(BUILD, "heroes5_game.nro")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
