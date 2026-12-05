#!/usr/bin/env python3
"""Rank lifted functions by *executed instructions*, from the profile counters.

The sampling profiler reads g_cur_func, which the lifted code only writes on
function entry, so the time a caller spends between calls is attributed to the
last function entered -- fast, frequently called helpers (the CRT heap above
all) look far hotter than they are.  Measured against a microbenchmark, the
allocator cluster was credited with 20 % of a frame while its real cost is
~3 ms; the profile could not be trusted for the next decision.

The PGO counters have no such bias: they are exact executiön counts.  gcov can
read them (see switch/gcov_ascii.py for the non-ASCII path trick), and summing
the per-line counts of a function gives how often its lines ran.  Multiplying
by the function's ARM/C-line ratio from objdump turns that into instructions
executed per run -- a profiler that costs no console time at all.

    python -X utf8 switch/gcov_scan.py --limit 20      # first, quick check
    python -X utf8 switch/gcov_scan.py                 # all 1371 units
"""

import argparse
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "switch")
OBJ_BUILD = os.path.join(BUILD, "CMakeFiles", "h5_generated.dir", "generated", "patched")
SRC_BUILD = os.path.join(BUILD, "generated", "patched")
WORK = os.path.join(ROOT, "build", "gcov", "scan")
ANALYSIS = os.path.join(ROOT, "build", "gcov", "scan_result.json")
GCOV = r"C:\devkitPro\msys2\opt\devkitpro\devkitA64\bin\aarch64-none-elf-gcov.exe"


def alias_root():
    root_unix = ROOT.replace("\\", "/")
    width = len(root_unix.encode("utf-8"))
    name = "H5_PROJECT_ASCII"
    while len(name) < width - 3:
        name += "X"
    return root_unix, root_unix[:2] + "/" + name[: width - 3]


ALIAS_JUNCTION = alias_root()[1].replace("/", "\\")


def ensure_alias(root_unix, alias):
    if os.path.isdir(ALIAS_JUNCTION):
        return
    subprocess.run(["cmd", "/c", "mklink", "/J", ALIAS_JUNCTION, ROOT], capture_output=True, check=False)
    if not os.path.isdir(ALIAS_JUNCTION):
        raise SystemExit("cannot create junction %s" % ALIAS_JUNCTION)


def function_ranges(source):
    """(start_line, name) for every lifted function, and the file's line list."""
    lines = open(source, encoding="utf-8", errors="replace").read().splitlines()
    starts = []
    for index, line in enumerate(lines, 1):
        m = re.match(r"void (sub_[0-9A-F]{8})\(void\) \{", line)
        if m:
            starts.append((index, m.group(1)))
    return lines, starts


def unit_function_of_line(starts, line):
    low, high, best = 0, len(starts) - 1, None
    while low <= high:
        middle = (low + high) // 2
        if starts[middle][0] <= line:
            best = starts[middle][1]
            low = middle + 1
        else:
            high = middle - 1
    return best


def arm_counts(module, unit):
    """Per-function ARM instruction counts, from objdump (relative path: ASCII)."""
    obj = os.path.join(OBJ_BUILD, module, unit + ".obj")
    if not os.path.exists(obj):
        return {}
    proc = subprocess.run(
        [r"C:\devkitPro\msys2\opt\devkitpro\devkitA64\bin\aarch64-none-elf-objdump.exe",
         "-d", "--no-show-raw-insn", os.path.relpath(obj, ROOT)],
        capture_output=True, cwd=ROOT)
    text = None
    for encoding in ("utf-16", "utf-8"):
        try:
            candidate = proc.stdout.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "Disassembly of section" in candidate:
            text = candidate
            break
    if text is None:
        return {}
    counts, current = {}, None
    for line in text.splitlines():
        label = re.match(r"^[0-9a-f]+ <([A-Za-z_][A-Za-z0-9_]*)>:$", line)
        if label:
            current = label.group(1)
            counts[current] = 0
            continue
        if current and re.match(r"^\s*[0-9a-f]+:\s+\S+", line):
            counts[current] += 1
    return counts


def scan_unit(module, unit, root_unix, alias):
    gcno_dir = os.path.join(OBJ_BUILD, module)
    gcno = os.path.join(gcno_dir, unit + ".gcno")
    gcda = os.path.join(gcno_dir, unit + ".gcda")
    source = os.path.join(SRC_BUILD, module, unit)
    if not (os.path.exists(gcno) and os.path.exists(gcda) and os.path.exists(source)):
        return None

    flat = module + "__" + unit
    work_gcno = os.path.join(WORK, flat + ".gcno")
    work_gcda = os.path.join(WORK, flat + ".gcda")
    notes = open(gcno, "rb").read()
    patched = notes.replace(root_unix.encode("utf-8"), alias.encode("ascii"))
    with open(work_gcno, "wb") as f:
        f.write(patched)
    shutil.copy2(gcda, work_gcda)

    run = subprocess.run([GCOV, "-i", "-b", flat + ".gcda"], cwd=WORK, capture_output=True)
    produced = os.path.join(WORK, flat + ".gcov.json.gz")
    if not os.path.exists(produced):
        return None
    data = json.loads(gzip.open(produced, "rt", encoding="utf-8", errors="replace").read())
    os.unlink(produced)

    lines, starts = function_ranges(source)
    arm = arm_counts(module, unit)
    per_function = {}
    for entry in data.get("files", []):
        if not entry.get("file", "").endswith(unit):
            continue
        for item in entry.get("lines", []):
            name = unit_function_of_line(starts, item["line_number"])
            if not name:
                continue
            per_function[name] = per_function.get(name, 0) + int(item["count"])
    result = {}
    for name, count in per_function.items():
        if not count:
            continue
        lines_in_function = None
        for index, (start, label) in enumerate(starts):
            if label == name:
                end = starts[index + 1][0] if index + 1 < len(starts) else len(lines)
                lines_in_function = max(end - start, 1)
                break
        total_arm = arm.get(name, 0)
        ratio = (total_arm / lines_in_function) if lines_in_function and total_arm else 1.0
        result[name] = {"executed_lines": count, "arm": total_arm,
                        "lines": lines_in_function or 0, "instructions": count * ratio}
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="only the first N units (quick check)")
    ap.add_argument("--top", type=int, default=25)
    args = ap.parse_args()

    root_unix, alias = alias_root()
    os.makedirs(WORK, exist_ok=True)
    ensure_alias(root_unix, alias)

    units = []
    for module in sorted(os.listdir(OBJ_BUILD)):
        directory = os.path.join(OBJ_BUILD, module)
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            if name.endswith(".gcda"):
                units.append((module, name[: -len(".gcda")]))
    if args.limit:
        units = units[: args.limit]

    totals, started = {}, time.time()
    done = 0
    for module, unit in units:
        result = scan_unit(module, unit, root_unix, alias)
        done += 1
        if done % 50 == 0:
            print("  %d/%d units, %.0f s" % (done, len(units), time.time() - started), flush=True)
        if not result:
            continue
        for name, row in result.items():
            key = (module, name)
            totals[key] = row

    ranked = sorted(totals.items(), key=lambda kv: -kv[1]["instructions"])
    grand = sum(row["instructions"] for _k, row in ranked) or 1.0
    print("\n%d functions executed; %.3f billion estimated ARM instructions per run\n"
          % (len(ranked), grand / 1e9))
    print("%-24s %-12s %14s %10s %8s" % ("module", "function", "instructions", "share", "ARM"))
    for (module, name), row in ranked[: args.top]:
        print("%-24s %-12s %14.0f %9.2f%% %8d"
              % (module, name, row["instructions"], 100.0 * row["instructions"] / grand, row["arm"]))

    with open(ANALYSIS, "w", encoding="utf-8") as f:
        json.dump([{"module": m, "function": n, **r} for (m, n), r in ranked], f, indent=1)
    print("\nfull table: %s" % ANALYSIS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
