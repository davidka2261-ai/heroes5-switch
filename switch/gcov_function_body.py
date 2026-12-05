"""Print one lifted function with its PGO execution counts, from a .gcov file.

`switch/gcov_ascii.py` produces build/gcov/<unit>.gcov; this shows the body of
one function line by line with "how many times this line ran", which is what
turns a hot address into an algorithm: the hot path of a 380-line function is
usually ten lines with millions of hits.

    python -X utf8 switch/gcov_function_body.py game_0647.c 0x00C00470
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "build", "gcov")


def main():
    unit = sys.argv[1] if len(sys.argv) > 1 else "game_0647.c"
    address = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0x00C002D0
    name = "sub_%08X" % address
    path = os.path.join(WORK, unit + ".gcov")
    if not os.path.exists(path):
        print("run switch/gcov_ascii.py %s first" % unit)
        return 1
    body = []
    inside = False
    for line in open(path, encoding="utf-8", errors="replace"):
        m = re.match(r"\s*([\d#-]+):\s*(\d+):(.*)", line.rstrip("\n"))
        if not m:
            continue
        count, number, text = m.group(1), int(m.group(2)), m.group(3)
        if "void %s(void) {" % name in text:
            inside = True
        elif inside and re.match(r"\s*void sub_[0-9A-F]{8}\(void\) \{", text):
            break
        elif inside and text.startswith("}"):
            body.append((count, text))
            break
        if inside:
            body.append((count, text))
    if not body:
        print("%s not found in %s" % (name, path))
        return 1
    for count, text in body:
        marker = " " if count == "-" else ("*" if count == "#" else " ")
        print("%s %10s | %s" % (marker, count, text[:150]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
