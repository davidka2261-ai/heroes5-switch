"""List what one lifted function calls, with call-site counts.

The sampler says *where* the frame goes; the generated source says what that
function does.  This prints the callees of one guest function (and how many
call sites each has), which is usually enough to recognise the algorithm --
e.g. a heap allocator calling into a lock routine per allocation.

    python -X utf8 switch/guest_callees.py 0x00C002D0
"""

import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "upstream", "pc_decomp_homm5", "generated", "vanilla")


def find(address):
    name = "sub_%08X" % address
    header = "void %s(void) {" % name
    for module in os.listdir(ROOT):
        directory = os.path.join(ROOT, module)
        if not os.path.isdir(directory):
            continue
        for entry in os.listdir(directory):
            if not entry.endswith(".c"):
                continue
            path = os.path.join(directory, entry)
            text = open(path, encoding="utf-8", errors="replace").read()
            start = text.find(header)
            if start < 0:
                continue
            end = text.find("\nvoid sub_", start + len(header))
            body = text[start:end if end > 0 else len(text)]
            return path, body
    return None, None


def main():
    address = int(sys.argv[1], 0)
    path, body = find(address)
    if not body:
        print("sub_%08X not found" % address)
        return 1
    print("%s: sub_%08X, %d lines of generated C" % (path, address, body.count("\n")))
    calls = {}
    for m in re.finditer(r"RECOMP_(?:CALL|ICALL)\((?:sub_([0-9A-F]{8})|([^)]*))", body):
        key = "sub_" + m.group(1) if m.group(1) else "indirect " + m.group(2).strip()
        calls[key] = calls.get(key, 0) + 1
    for key, count in sorted(calls.items(), key=lambda kv: -kv[1]):
        print("  %4d  %s" % (count, key))
    ops = {}
    for m in re.finditer(r"/\* 0x([0-9A-F]{8}): ([a-z]+)", body):
        ops[m.group(2)] = ops.get(m.group(2), 0) + 1
    print("opcodes:", ", ".join("%s %d" % kv for kv in sorted(ops.items(), key=lambda kv: -kv[1])[:12]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
