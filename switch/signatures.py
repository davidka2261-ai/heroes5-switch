#!/usr/bin/env python3
"""Find a guest function by its machine code, not by its address.

The port's hand-written native blocks are read out of one build's lifted
functions.  The same engine version compiled the same way should produce the
same function bodies in every 1.6 build, but the addresses move with the
packaging, so a block cannot be keyed on a VA alone.

This tool takes the reference executable (the one the blocks were read from),
normalizes the selected functions and searches another executable for the same
normalized bytes.  Normalization masks the operands that legitimately differ
between builds: relative call/jump displacements and absolute 32-bit addresses
inside the image.

Usage:
    python switch/signatures.py <target.exe> <VA> [<VA> ...]
    python switch/signatures.py --self                 # sanity check
"""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "upstream" / "pc_decomp_homm5" / "generated" / "vanilla" / "input" / "H5_Game.exe"
GENERATED = ROOT / "upstream" / "pc_decomp_homm5" / "generated" / "vanilla" / "game-x86" / "game_funcs.h"


class Pe:
    def __init__(self, path):
        self.data = Path(path).read_bytes()
        d = self.data
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        nsec = struct.unpack_from("<H", d, pe + 6)[0]
        opt = pe + 24
        self.base = struct.unpack_from("<I", d, opt + 28)[0]
        self.image_size = struct.unpack_from("<I", d, opt + 56)[0]
        self.sections = []
        table = opt + struct.unpack_from("<H", d, pe + 20)[0]
        for i in range(nsec):
            o = table + i * 40
            name = d[o:o + 8].rstrip(b"\x00").decode("latin1")
            vsz, va, rsz, raw = struct.unpack_from("<IIII", d, o + 8)
            chars = struct.unpack_from("<I", d, o + 36)[0]
            self.sections.append({"name": name, "va": va, "vsz": vsz, "raw": raw, "rsz": rsz, "code": bool(chars & 0x20)})

    def read(self, va, size):
        rva = va - self.base
        for s in self.sections:
            if s["va"] <= rva < s["va"] + max(s["vsz"], s["rsz"]):
                off = s["raw"] + (rva - s["va"])
                return self.data[off:off + size]
        return None

    def text(self):
        for s in self.sections:
            if s["code"]:
                start = self.base + s["va"]
                return start, self.data[s["raw"]:s["raw"] + min(s["vsz"], s["rsz"])]
        return None, None


def function_sizes():
    """Sizes from the reference's generated tree: next entry minus this one."""
    names = []
    if GENERATED.is_file():
        for line in GENERATED.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("void sub_") and line.endswith("(void);"):
                try:
                    names.append(int(line[9:17], 16))
                except ValueError:
                    pass
    names = sorted(set(names))
    sizes = {}
    for i, va in enumerate(names):
        nxt = names[i + 1] if i + 1 < len(names) else va + 64
        sizes[va] = max(8, min(nxt - va, 1024))
    return sizes


def normalize(code, base, image_size):
    """Mask rel8/rel32 branch operands and absolute image addresses."""
    out = bytearray(code)
    n = len(out)
    i = 0
    while i < n:
        op = out[i]
        # E8 rel32 (call), E9 rel32 (jmp), 0F 8x rel32 (jcc near)
        if op in (0xE8, 0xE9) and i + 5 <= n:
            out[i + 1:i + 5] = b"\x00" * 4
            i += 5
            continue
        if op == 0x0F and i + 6 <= n and 0x80 <= out[i + 1] <= 0x8F:
            out[i + 2:i + 6] = b"\x00" * 4
            i += 6
            continue
        # EB rel8, 7x rel8 (jcc short)
        if (op == 0xEB or 0x70 <= op <= 0x7F) and i + 2 <= n:
            out[i + 1] = 0
            i += 2
            continue
        i += 1
    # Absolute image addresses anywhere in operands.
    for i in range(0, n - 3):
        v = struct.unpack_from("<I", out, i)[0]
        if base <= v < base + image_size:
            out[i:i + 4] = b"\x00" * 4
    return bytes(out)


def signature(pe, va, size):
    code = pe.read(va, size)
    return normalize(code, pe.base, pe.image_size) if code else None


def find(pe, sig, normalized_text=None):
    start, text = pe.text()
    if text is None:
        return []
    if normalized_text is None:
        normalized_text = normalize(text, pe.base, pe.image_size)
    hits = []
    at = normalized_text.find(sig)
    while at >= 0:
        hits.append(start + at)
        at = normalized_text.find(sig, at + 1)
    return hits


def main(argv):
    sizes = function_sizes()
    if "--self" in argv:
        pe = Pe(REFERENCE)
        targets = [0x008C6290, 0x008C5CE0, 0x00BE4650, 0x00B26920]
        for va in targets:
            size = sizes.get(va, 96)
            sig = signature(pe, va, size)
            hits = find(pe, sig)
            print("%08X size %-4d -> %s" % (va, size, ["%08X" % h for h in hits] or "not found"))
        return 0

    target = Path(argv[0])
    ref = Pe(REFERENCE)
    pe = Pe(target)
    print("reference %s (base %08X, image %08X)" % (REFERENCE.name, ref.base, ref.image_size))
    print("target    %s (base %08X, image %08X)" % (target.name, pe.base, pe.image_size))
    for arg in argv[1:]:
        va = int(arg, 16)
        size = sizes.get(va, 128)
        sig = signature(ref, va, size)
        if not sig:
            print("%08X: no reference bytes" % va)
            continue
        hits = find(pe, sig)
        print("%08X size %-4d -> %s" % (va, size, " ".join("%08X" % h for h in hits) or "not found"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
