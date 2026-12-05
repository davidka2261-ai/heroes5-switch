#!/usr/bin/env python3
"""Run upstream's whole-program call analysis on the vanilla generated code.

upstream's tools/call_protocol.py hardcodes the Tribes of the East inputs
(config/modules.json, generated/...).  The Switch port compiles the vanilla
reference tree, so this driver points the same analysis at generated/vanilla
through a small junction tree (build/switch/vanilla_root) and writes the
summary to build/switch/call-protocol/summary.json.

    python switch/tools/run_call_protocol.py
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
UP = REPO / "upstream" / "pc_decomp_homm5"
sys.path.insert(0, str(UP / "tools"))

import call_protocol as cp

cp.ROOT = REPO / "build" / "switch" / "vanilla_root"
cp.MANIFEST = json.loads((UP / "config" / "vanilla.modules.json").read_text(encoding="utf-8"))

out = REPO / "build" / "switch" / "call-protocol" / "summary.json"
sys.argv = ["call_protocol.py", "--out", str(out)]
raise SystemExit(cp.main() or 0)
