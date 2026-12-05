#!/usr/bin/env python3
"""Offline census of the lifted code: what the x86 becomes in ARM64.

Every optimisation decision so far has been measured on the console, which
costs a rebuild plus a 120 MB upload per idea.  The same question can often be
answered here in seconds: compile one generated unit, disassemble it, and count
what each x86 instruction turned into.  Two numbers decide the shape of the
port:

  * ARM instructions per x86 instruction -- the expansion factor of the
    recompiler.  Anything the lifter emits once per x86 instruction is paid
    ~30 000 000 times a frame.
  * the per-call protocol cost -- the guest register file is memory, so every
    lifted call stores and reloads it.  A tiny function called millions of
    times is mostly protocol.

    python -X utf8 switch/asm_census.py                 # game_0647.c
    python -X utf8 switch/asm_census.py game_0600.c
    python -X utf8 switch/asm_census.py game_0647.c --top 30

The object must already be built
(build/switch/CMakeFiles/h5_generated.dir/generated/patched/<module>/<unit>.obj).
"""

import argparse
import collections
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "switch")
OBJDUMP = r"C:\devkitPro\msys2\opt\devkitpro\devkitA64\bin\aarch64-none-elf-objdump.exe"
PATCHED = os.path.join(BUILD, "generated", "patched")
OBJECTS = os.path.join(BUILD, "CMakeFiles", "h5_generated.dir", "generated", "patched")

# Guest registers live in memory between calls; these are the symbols the
# RECOMP_ENTER/RECOMP_REGS_IN protocol touches.
PROTOCOL_SYMBOLS = re.compile(
    r"<(g_eax|g_ebx|g_ecx|g_edx|g_esi|g_edi|g_ebp|g_esp|g_flags|g_backedges|g_fs_base|g_cur_func)>")

INSN = re.compile(r"^\s*[0-9a-f]+:\s+(\S+)(?:\s+(.*))?$")
LABEL = re.compile(r"^([0-9a-f]+) <([^>]+)>:$")


def objdump(path):
    """Per-function instruction lists, from a UTF-16 objdump dump on Windows.

    The object is passed relative to the project root: objdump converts its
    command line through the ANSI code page, so a path with the project's
    non-ASCII directory in it cannot be opened (the same limit as GNU ld and
    gcov).  A relative path from the root is plain ASCII.
    """
    relative = os.path.relpath(path, ROOT)
    proc = subprocess.run([OBJDUMP, "-d", "--no-show-raw-insn", relative],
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
        raise SystemExit("objdump produced no disassembly: %s" % path)

    functions, current = {}, None
    for line in text.splitlines():
        label = LABEL.match(line)
        if label:
            current = label.group(2)
            functions[current] = []
            continue
        if current is None or not line.strip():
            continue
        insn = INSN.match(line)
        if insn:
            functions[current].append((insn.group(1), (insn.group(2) or "").split("//")[0].strip()))
    return functions


def parse_c(path):
    """Per-function x86 instruction counts from the generated C."""
    text = open(path, encoding="utf-8", errors="replace").read()
    parts = re.split(r"^(void (sub_[0-9A-F]{8})\(void\) \{)", text, flags=re.M)
    result = {}
    for i in range(1, len(parts), 3):
        name, body = parts[i + 1], parts[i + 2]
        x86 = len(re.findall(r"/\* 0x[0-9A-Fa-f]+: ", body))
        result[name] = {"x86": x86, "lines": body.count("\n")}
    return result


def protocol_cost(insns):
    """Instructions that only move the guest register file in or out.

    The prologue reloads the guest registers and the epilogue stores them back;
    both are identifiable by their symbol operands.  Everything else is real
    work (including the stack emulation in guest memory, which is the program).
    """
    return sum(1 for _mn, ops in insns if PROTOCOL_SYMBOLS.search(ops))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("unit", nargs="?", default="game_0647.c")
    ap.add_argument("--module", default="game-x86")
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args()

    source = os.path.join(PATCHED, args.module, args.unit)
    obj = os.path.join(OBJECTS, args.module, args.unit + ".obj")
    if not os.path.exists(obj):
        raise SystemExit("build the unit first: %s" % obj)

    c = parse_c(source)
    dis = objdump(obj)

    rows = []
    for name, data in c.items():
        insns = dis.get(name, [])
        if not insns:
            continue
        rows.append((name, data["x86"], data["lines"], len(insns), protocol_cost(insns)))

    total_arm = sum(r[3] for r in rows)
    total_x86 = sum(r[1] for r in rows)
    total_proto = sum(r[4] for r in rows)
    print("%s: %d functions, %d x86 instructions, %d ARM instructions"
          % (args.unit, len(rows), total_x86, total_arm))
    print("  %.2f ARM per x86 instruction, %.1f %% of them call protocol"
          % (total_arm / max(total_x86, 1), 100.0 * total_proto / max(total_arm, 1)))

    mnemonics = collections.Counter()
    for insns in dis.values():
        for mn, _ops in insns:
            mnemonics[mn] += 1
    print("\n  ARM mix (whole unit):")
    for mn, count in mnemonics.most_common(14):
        print("    %-8s %7d  %5.1f %%" % (mn, count, 100.0 * count / max(total_arm, 1)))

    print("\n  Largest functions:")
    print("    %-12s %6s %8s %7s %8s %8s" % ("function", "x86", "C lines", "ARM", "ARM/x86", "proto %"))
    for name, x86, lines, arm, proto in sorted(rows, key=lambda r: -r[3])[:args.top]:
        print("    %-12s %6d %8d %7d %8.2f %7.0f%%"
              % (name, x86, lines, arm, arm / max(x86, 1), 100.0 * proto / max(arm, 1)))

    small = [r for r in rows if r[1] <= 12]
    if small:
        print("\n  Small functions (<=12 x86 instructions), where protocol dominates:")
        for name, x86, lines, arm, proto in sorted(small, key=lambda r: -r[4] / max(r[3], 1))[:10]:
            print("    %-12s x86 %3d  ARM %4d  protocol %4d (%.0f%%)"
                  % (name, x86, arm, proto, 100.0 * proto / max(arm, 1)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
