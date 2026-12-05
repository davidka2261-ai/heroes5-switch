#!/usr/bin/env python3
"""Run upstream's x87-local analysis on the vanilla generated code.

tools/x87_locals.py reads the same parsed/decoded bodies as
tools/call_protocol.py (it calls cp.prepare) and hardcodes the Tribes of the
East inputs, so this driver patches the same two globals as
switch/tools/run_call_protocol.py and forces the decode cache directory to the
one the call-protocol run filled.  The second pass then only re-runs the
stack-depth fixed point.

    python switch/tools/run_x87.py
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
UP = REPO / "upstream" / "pc_decomp_homm5"
CACHE = REPO / "build" / "switch" / "call-protocol"
sys.path.insert(0, str(UP / "tools"))

import call_protocol as cp

cp.ROOT = REPO / "build" / "switch" / "vanilla_root"
cp.MANIFEST = json.loads((UP / "config" / "vanilla.modules.json").read_text(encoding="utf-8"))
_prepare = cp.prepare
cp.prepare = lambda out_dir: _prepare(CACHE)

import x87_locals

out = CACHE / "x87.json"
x87_locals.analyse(out)
print("x87 plan -> %s" % out)
