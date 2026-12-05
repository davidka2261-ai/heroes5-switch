"""Materialise the in-game native body for the PC differential bench.

The body that goes into the game is the body the bench tests: importing
switch/generate.py and asking for native_ring_body() keeps one source of truth.
"""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("h5_generate", ROOT / "switch" / "generate.py")
generate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generate)

out = ROOT / "build" / "difftest" / "native_game.c"
out.write_text('#include "recomp_types.h"\n#include "harness.h"\n\n' + generate.native_ring_body(),
               encoding="utf-8")
print("wrote", out)
