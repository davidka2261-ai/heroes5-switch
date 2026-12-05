"""Aggregate the guest sampler log into one hot-function list.

The Switch sampler (switch/host/profile_nx.c) prints a window of the top
functions every PROF_WINDOW_NS, so the same address shows up in many windows
with different percentages.  This sums them, which is what "where does the
frame go" needs, and prints the share of samples that landed in each function.

    python -X utf8 switch/guest_profile_top.py build/sdcard/guest_profile.log
    python -X utf8 switch/guest_profile_top.py <log> --skip 12

`--skip N` drops the first N windows (loading screens, menus) so the list
describes the scene that matters.
"""

import re
import sys

LINE = re.compile(r"^\[guest\]\s+([\d.]+)%\s+(\d+)\s+sub_([0-9A-F]{8})")
WINDOW = re.compile(r"^\[guest\] window: (\d+) samples, (\d+) with no lifted function")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "build/sdcard/guest_profile.log"
    skip = 0
    if "--skip" in sys.argv:
        skip = int(sys.argv[sys.argv.index("--skip") + 1])
    until = 0
    if "--until" in sys.argv:
        until = int(sys.argv[sys.argv.index("--until") + 1])

    windows = []
    current = []
    samples = 0
    for line in open(path, encoding="utf-8", errors="replace"):
        m = WINDOW.match(line)
        if m:
            if current:
                windows.append((samples, current))
            current = []
            samples = int(m.group(1))
            continue
        m = LINE.match(line)
        if m:
            current.append((m.group(3), float(m.group(1)), int(m.group(2))))
    if current:
        windows.append((samples, current))

    used = windows[skip:until] if until else windows[skip:]
    if not used:
        print("no windows after --skip %d (%d total)" % (skip, len(windows)))
        return 1
    total = sum(w[0] for w in used)
    hits = {}
    windows_seen = {}
    for _, entries in used:
        for addr, pct, count in entries:
            hits[addr] = hits.get(addr, 0) + count
            windows_seen[addr] = windows_seen.get(addr, 0) + 1
    ranked = sorted(hits.items(), key=lambda kv: -kv[1])
    print("%d windows (skipped %d), %d samples, top %d distinct functions"
          % (len(used), skip, total, len(ranked)))
    print("%-6s %-12s %10s %8s %7s" % ("rank", "function", "samples", "share", "windows"))
    cumulative = 0
    for rank, (addr, count) in enumerate(ranked[:30], 1):
        cumulative += count
        print("%-6d sub_%s %10d %7.2f%% %7d"
              % (rank, addr, count, 100.0 * count / total, windows_seen[addr]))
    print("top 30 cover %.1f%% of samples" % (100.0 * cumulative / total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
