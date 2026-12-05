#!/usr/bin/env python3
"""Unpack the PGO archive the console writes at exit.

A build with -DH5_GEN_PROFILE=generate collects GCC's block counters for the
lifted code and packs them (main_nx.c, nx_pgo_dump) into
sdmc:/switch/heroes5/userdata/pgo.bin, one entry per .gcda file.  Extract them
where the next build's -fprofile-use looks for them: next to the objects.

    curl.exe -o build/sdcard/pgo.bin ftp://<console>:5000/switch/heroes5/userdata/pgo.bin
    python switch/pgo_unpack.py build/sdcard/pgo.bin
"""

import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "switch")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "sdcard", "pgo.bin")
    with open(path, "rb") as f:
        data = f.read()
    offset = 0
    files = 0
    total = 0
    missing = []
    while offset + 4 <= len(data):
        (name_length,) = struct.unpack_from("<I", data, offset)
        offset += 4
        if not name_length or offset + name_length + 4 > len(data):
            break
        name = data[offset:offset + name_length].decode("utf-8", "replace")
        offset += name_length
        (length,) = struct.unpack_from("<I", data, offset)
        offset += 4
        if offset + length > len(data):
            break
        target = os.path.join(BUILD, name.replace("\\", "/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as out:
            out.write(data[offset:offset + length])
        offset += length
        files += 1
        total += length
        # GCC derives the profile name from the object name: x.c.obj -> x.c.gcda.
        if not os.path.exists(target[: -len(".gcda")] + ".obj"):
            missing.append(name)
    print("%s: %d profile files, %.1f MiB -> %s" % (path, files, total / 1048576.0, BUILD))
    if missing:
        print("%d archive entries have no object next to them, e.g. %s" % (len(missing), missing[0]))
    return 0 if files else 1


if __name__ == "__main__":
    sys.exit(main())
