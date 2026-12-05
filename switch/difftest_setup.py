"""Set up the PC differential-test scaffold for one lifted function.

Extracts the function's lifted C from the generated tree and writes a PC
adaptation of recomp_types.h (the ARM64 assertion and the ARM-only __rdtsc are
removed, exactly as upstream's tests do it).
"""
import io
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "build/switch/generated/patched/game-x86"
OUT = ROOT / "build/difftest"
OUT.mkdir(parents=True, exist_ok=True)

TARGET = "00B26920"
TARGET_FILE = None
FUNC = None
for path in sorted(GEN.glob("*.c")):
    text = io.open(path, encoding="utf-8", errors="replace").read()
    match = re.search(r"\nvoid\s+sub_" + TARGET + r"\s*\([^)]*\)\s*\{", text, re.I)
    if match:
        start = match.start() + 1
        depth = 0
        end = None
        for i in range(text.index("{", start), len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if not depth:
                    end = i + 1
                    break
        FUNC = text[start:end] + "\n"
        TARGET_FILE = path.name
        break
assert FUNC, "function not found"
(OUT / "leaf.c").write_text('#include "recomp_types.h"\n#include "harness.h"\n' + FUNC, encoding="utf-8")
print("extracted sub_%s from %s (%d bytes)" % (TARGET, TARGET_FILE, len(FUNC)))

header = io.open(ROOT / "build/switch/generated/runtime/recomp_types.h", encoding="utf-8").read()
header = header.replace(
    '#if defined(_MSC_VER) || !defined(__aarch64__)\n'
    '#error "This header is the ARM64 runtime model; x86 builds use native/recomp_types.h"\n'
    '#endif',
    '/* PC test build: the architecture assertion is omitted. */', 1)
header = re.sub(r'static inline uint64_t __rdtsc\(void\) \{.*?\n\}',
                '/* PC test build: the ARM-only RDTSC is omitted. */', header, count=1, flags=re.S)
(OUT / "recomp_types.h").write_text(header, encoding="utf-8", newline="\n")
print("pc header written")
