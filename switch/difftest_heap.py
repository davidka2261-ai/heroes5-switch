"""Set up the PC differential bench for the CRT heap fast paths.

Extracts the two lifted bodies (malloc 0x00C001E0, free 0x00C00470) from the
upstream generated tree and exports the native helpers straight out of
switch/generate.py, so the bench tests the body the game runs.
"""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "upstream/pc_decomp_homm5/generated/vanilla/game-x86"
OUT = ROOT / "build/difftest"
OUT.mkdir(parents=True, exist_ok=True)

TARGETS = ("00C001E0", "00C00470")


def extract_function(text, name):
    match = re.search(r"\nvoid\s+sub_" + name + r"\s*\([^)]*\)\s*\{", text, re.I)
    assert match, "sub_%s not found" % name
    start = match.start() + 1
    depth = 0
    for i in range(text.index("{", start), len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1] + "\n"
    raise AssertionError("unbalanced body for sub_%s" % name)


bodies = []
source = None
for name in TARGETS:
    for path in sorted(GEN.glob("*.c")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\nvoid\s+sub_" + name + r"\s*\(", text):
            bodies.append(extract_function(text, name))
            source = source or path.name
            break
    else:
        raise SystemExit("sub_%s not found in %s" % (name, GEN))

leaf = ['#include "recomp_types.h"\n',
        '\n/* Reached only on paths the bench does not take (heap creation, region\n'
        ' * carving, big blocks); the harness stubs it. */\n'
        'void sub_00BFFDF0(void);\n\n']
(OUT / "leaf_heap.c").write_text("".join(leaf) + "\n".join(bodies), encoding="utf-8")

spec = importlib.util.spec_from_file_location("h5_generate", ROOT / "switch" / "generate.py")
generate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generate)

native = ['#include "recomp_types.h"\n', '#include "harness.h"\n\n',
          generate.native_crt_heap_body(),
          """
/* The generated gates, verbatim except that the argument arrives as a
 * parameter: it is the value at [esp+4] either way. */
int nx_bench_alloc(uint32_t size)
{
    uint32_t eax = g_eax, ecx = g_ecx, edx = g_edx;
    if (!nx_heap_alloc_fast(size, &eax, &ecx, &edx)) return 0;
    g_eax = eax; g_ecx = ecx; g_edx = edx; g_esp += 4;
    return 1;
}

int nx_bench_free(uint32_t p)
{
    uint32_t eax = g_eax, ecx = g_ecx, edx = g_edx;
    if (!nx_heap_free_fast(p, &eax, &ecx, &edx)) return 0;
    g_eax = eax; g_ecx = ecx; g_edx = edx; g_esp += 4;
    return 1;
}
"""]
(OUT / "native_heap.c").write_text("".join(native), encoding="utf-8")
print("extracted %s; wrote leaf_heap.c and native_heap.c" % source)
