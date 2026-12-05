"""Read the PGO counters with gcov from this project's non-ASCII path.

gcov is a console program: it converts the source path it is given through the
ANSI code page, so it cannot open "E:/Проект Герои/..." even though every other
tool can (gcc itself uses the wide API).  Compiling never had this problem --
only gcov and GNU ld do.

Fix: the .gcno notes file stores the source name as a plain string with an
explicit length, so the bytes can be replaced in place.  This rewrites the
project root to a junction with an ASCII name of exactly the same length, runs
gcov on the copy, and prints per-function execution counts.

    python -X utf8 switch/gcov_ascii.py game_0647.c 0x00C002D0
"""

import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GCOV = r"C:\devkitPro\msys2\opt\devkitpro\devkitA64\bin\aarch64-none-elf-gcov.exe"
WORK = os.path.join(ROOT, "build", "gcov")


def alias_for(root):
    """An ASCII path of exactly the same byte length as the UTF-8 project root."""
    width = len(root.encode("utf-8"))
    name = "H5_PROJECT_ASCII"
    while len(name) < width - 3:
        name += "X"
    return root[:2] + "/" + name[: width - 3]


def ensure_junction(alias):
    """The alias only has to resolve for gcov's fopen; a junction is enough."""
    path = alias.replace("/", "\\")
    if os.path.isdir(path):
        return
    subprocess.run(["cmd", "/c", "mklink", "/J", path, ROOT], capture_output=True, check=False)
    if not os.path.isdir(path):
        raise SystemExit("cannot create junction %s -> %s" % (path, ROOT))


def main():
    unit = sys.argv[1] if len(sys.argv) > 1 else "game_0647.c"
    want = int(sys.argv[2], 0) if len(sys.argv) > 2 else None
    module = sys.argv[3] if len(sys.argv) > 3 else "game-x86"
    src_dir = os.path.join(ROOT, "build", "switch", "CMakeFiles", "h5_generated.dir",
                           "generated", "patched", module)

    root_unix = ROOT.replace("\\", "/")
    alias = alias_for(root_unix)
    ensure_junction(alias)

    os.makedirs(WORK, exist_ok=True)
    notes = open(os.path.join(src_dir, unit + ".gcno"), "rb").read()
    old = root_unix.encode("utf-8")
    new = alias.encode("ascii")
    if len(old) != len(new):
        raise SystemExit("alias length mismatch: %d vs %d" % (len(old), len(new)))
    patched = notes.replace(old, new)
    print("rewrote %d path reference(s) to %s" % (notes.count(old), alias))
    with open(os.path.join(WORK, unit + ".gcno"), "wb") as f:
        f.write(patched)
    shutil.copy2(os.path.join(src_dir, unit + ".gcda"), os.path.join(WORK, unit + ".gcda"))

    run = subprocess.run([GCOV, "-b", "-c", unit + ".gcda"], cwd=WORK, capture_output=True)
    print(run.stdout.decode("utf-8", "replace").strip()[:700])
    err = run.stderr.decode("utf-8", "replace").strip()
    if err:
        print("stderr:", err[:400])

    path = os.path.join(WORK, unit + ".gcov")
    if not os.path.exists(path):
        return 1
    lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    if len(lines) < 20:
        print("gcov produced only a header (source still unreadable)")
        return 1
    counts, order = {}, []
    for line in lines:
        m = re.match(r"\s*([\d#-]+):\s*\d+:\s*void (sub_[0-9A-F]{8})\(void\) \{", line)
        if m:
            order.append(m.group(2))
            counts[m.group(2)] = m.group(1)
    print("%s: %d functions" % (unit, len(order)))
    if want is not None:
        name = "sub_%08X" % want
        print("  %s executed %s times" % (name, counts.get(name, "(not found)")))
    ranked = sorted(((int(c), n) for n, c in counts.items() if c.isdigit()), reverse=True)[:15]
    for count, name in ranked:
        print("  %12d  %s" % (count, name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
