#!/usr/bin/env python3
"""Turn userdata/guest_profile.log into a list of hot lifted functions.

The sampler in switch/host/profile_nx.c records the guest VA of the function
that lifted code is currently executing (g_cur_func, written by RECOMP_ENTER
under -DRECOMP_PROFILE_GUEST).  Each 5-second window lists the top 40 VAs;
this script adds the windows up and names the file that defines each function.

    python -X utf8 switch/profile_report.py [path/to/guest_profile.log]

Without an argument it reads build/sdcard/guest_profile.log, then
build/guest_profile.log.  The VA -> file index is cached in
build/switch/profile_index.json and rebuilt when the generated tree changes.
"""

import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATCHED = os.path.join(ROOT, "build", "switch", "generated", "patched")
BUILD = os.path.join(ROOT, "build")
INDEX = os.path.join(BUILD, "switch", "profile_index.json")

WINDOW = re.compile(r"^\[guest\] window: (\d+) samples, (\d+) with no lifted function")
HOT = re.compile(r"^\[guest\]\s+([\d.]+)%\s+(\d+)\s+sub_([0-9A-Fa-f]{8})")
DEFINE = re.compile(r"^void sub_([0-9A-Fa-f]{8})\(", re.M)


def index_paths():
    """VA (upper-case hex) -> (module, file, line) for every generated file."""
    stamp = {}
    for parent, _dirs, files in os.walk(PATCHED):
        for name in files:
            if name.endswith(".c"):
                path = os.path.join(parent, name)
                stat = os.stat(path)
                stamp[path] = [stat.st_size, stat.st_mtime_ns]
    if os.path.exists(INDEX):
        try:
            with open(INDEX, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("stamp") == stamp:
                return cached["functions"]
        except (OSError, ValueError):
            pass

    functions = {}
    for path in sorted(stamp):
        module = os.path.basename(os.path.dirname(path))
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        # Whole-file match: line-by-line iteration over ~1400 files of 300 KB
        # costs minutes, one regex pass over the text costs seconds.
        pos = 0
        line = 1
        for match in DEFINE.finditer(text):
            line += text.count("\n", pos, match.start())
            pos = match.start()
            va = match.group(1).upper()
            functions.setdefault(va, [module, path, line])

    try:
        with open(INDEX, "w", encoding="utf-8") as f:
            json.dump({"stamp": stamp, "functions": functions}, f)
    except OSError:
        pass
    return functions


def find_log(argv):
    if len(argv) > 1:
        return argv[1]
    for candidate in (os.path.join(BUILD, "sdcard", "guest_profile.log"),
                      os.path.join(BUILD, "guest_profile.log"),
                      os.path.join(ROOT, "guest_profile.log")):
        if os.path.exists(candidate):
            return candidate
    return None


def main(argv):
    log = find_log(argv)
    if not log or not os.path.exists(log):
        print("no guest_profile.log: pass its path, or copy it to build/")
        return 2

    total = 0
    idle = 0
    windows = 0
    hits = {}
    with open(log, encoding="utf-8", errors="replace") as f:
        for line in f:
            match = WINDOW.match(line)
            if match:
                total += int(match.group(1))
                idle += int(match.group(2))
                windows += 1
                continue
            match = HOT.match(line)
            if match:
                va = match.group(3).upper()
                hits[va] = hits.get(va, 0) + int(match.group(2))

    if not total:
        print("%s: no [guest] windows (was the build made with -DH5_GUEST_PROFILE=ON?)" % log)
        return 1

    functions = index_paths()
    ranked = sorted(hits.items(), key=lambda item: -item[1])
    print("%s: %d windows, %d samples (%.1f s at 4 kHz)" % (log, windows, total, total / 4000.0))
    print("  host layer / no lifted function: %.2f%% (%d samples)" % (100.0 * idle / total, idle))
    print()
    print("%7s %9s  %-8s  %-28s %s" % ("share", "samples", "VA", "module", "source"))
    known = 0.0
    for va, count in ranked:
        share = 100.0 * count / total
        known += share
        entry = functions.get(va)
        if entry:
            module, path, number = entry
            where = "%s:%d" % (os.path.relpath(path, ROOT), number)
        else:
            module, where = "?", "not in generated/patched (import thunk or data?)"
        print("%6.2f%% %9d  sub_%s  %-28s %s" % (share, count, va, module, where))
    print()
    print("listed VAs: %.2f%% of samples" % known)
    return 0


if __name__ == "__main__":
    start = time.time()
    code = main(sys.argv)
    if os.environ.get("VOID_PROFILE_REPORT_TIME"):
        print("(%.1f s)" % (time.time() - start))
    sys.exit(code)
