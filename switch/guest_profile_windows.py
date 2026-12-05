"""Per-window view of the guest sampler log.

The sampler keeps running while the console writes the PGO archive at exit, and
`g_cur_func` still points at the CRT's exit stub, so the last windows are pure
artifact (sub_13008CD5 shows tens of percent).  This prints one line per window
so the real gameplay windows can be selected with guest_profile_top.py --skip.

    python -X utf8 switch/guest_profile_windows.py build/sdcard/guest_profile_map.log
"""

import re
import sys

WINDOW = re.compile(r"^\[guest\] window: (\d+) samples, (\d+) with no lifted function")
LINE = re.compile(r"^\[guest\]\s+([\d.]+)%\s+(\d+)\s+sub_([0-9A-F]{8})")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "build/sdcard/guest_profile_map.log"
    index = 0
    samples = 0
    entries = []

    def flush():
        if not entries or not samples:
            return
        top = entries[0]
        print("window %3d  %7d samples  top %s %5.1f%%  (%d fn)"
              % (index, samples, top[0], top[1], len(entries)))

    for line in open(path, encoding="utf-8", errors="replace"):
        m = WINDOW.match(line)
        if m:
            flush()
            index += 1
            samples = int(m.group(1))
            entries = []
            continue
        m = LINE.match(line)
        if m:
            entries.append((m.group(3), float(m.group(1))))
    flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
