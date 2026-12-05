#!/usr/bin/env python3
"""Check a hand-written replacement against the lifted MMX sequence.

The native bodies in switch/generate.py replace the middle of a lifted function
with ordinary C.  Getting a lane order or a saturation wrong is invisible until
the console renders something strange, and a build cycle there costs an hour, so
the arithmetic is checked here first: the original instruction sequence is
transcribed straight from the generated C (using the same definitions the
runtime header has, including the packed-lane semantics) and compared with the
replacement over random inputs.

    python -X utf8 switch/native_check.py
"""

import random
import sys

M16 = 0xFFFF
M32 = 0xFFFFFFFF


def i16(v):
    v &= M16
    return v - 0x10000 if v & 0x8000 else v


def i32(v):
    v &= M32
    return v - 0x100000000 if v & 0x80000000 else v


def sat16(v):
    return 32767 if v > 32767 else (-32768 if v < -32768 else v)


def lanes16(v):
    return [i16(v >> (16 * i)) for i in range(4)]


def pack16(values):
    out = 0
    for i, v in enumerate(values):
        out |= (v & M16) << (16 * i)
    return out


# --- the MMX helpers, transcribed from recomp_types.h ---------------------
def punpcklbw(a, b):
    r = 0
    for i in range(4):
        r |= ((a >> (i * 8)) & 0xFF) << (i * 16)
        r |= ((b >> (i * 8)) & 0xFF) << (i * 16 + 8)
    return r


def psubw(a, b):
    return pack16([(x - y) & M16 for x, y in zip(lanes16(a), lanes16(b))])


def paddw(a, b):
    return pack16([(x + y) & M16 for x, y in zip(lanes16(a), lanes16(b))])


def paddsw(a, b):
    out = []
    for x, y in zip(lanes16(a), lanes16(b)):
        v = x + y
        out.append(32767 if v > 32767 else (-32768 if v < -32768 else v))
    return pack16(out)


def pmulhw(a, b):
    return pack16([i16((x * y) >> 16) for x, y in zip(lanes16(a), lanes16(b))])


def pmaddwd(a, b):
    wa, wb = lanes16(a), lanes16(b)
    d0 = i32(wa[0] * wb[0] + wa[1] * wb[1])
    d1 = i32(wa[2] * wb[2] + wa[3] * wb[3])
    return (d0 & M32) | ((d1 & M32) << 32)


def paddd(a, b):
    return ((a & M32) + (b & M32)) & M32 | ((((a >> 32) & M32) + ((b >> 32) & M32)) & M32) << 32


def punpcklwd(a, b):
    return pack16([lanes16(a)[0], lanes16(b)[0], lanes16(a)[1], lanes16(b)[1]])


def punpckldq(a, b):
    return (a & M32) | ((b & M32) << 32)


def psllq(a, c):
    return (a << c) & 0xFFFFFFFFFFFFFFFF if c <= 63 else 0


def psrlq(a, c):
    return (a >> c) if c <= 63 else 0


def psllw(a, c):
    return 0 if c > 15 else pack16([(x << c) & M16 for x in lanes16(a)])


def psrlw(a, c):
    return 0 if c > 15 else pack16([(x & M16) >> c for x in lanes16(a)])


def packuswb(a, b):
    wa = lanes16(a)
    wb = lanes16(b)
    out = 0
    for i, v in enumerate(wa + wb):
        out |= (0 if v < 0 else (255 if v > 255 else v)) << (8 * i)
    return out


def mem64(qwords):
    return qwords & 0xFFFFFFFFFFFFFFFF


def lifted(color, sub_q, row0, row1, row2, bias_q, table_word):
    """Exactly the generated body of 0x008C5CE0, middle part."""
    mm = [0] * 8
    ecx = color
    edi = ecx & 0x00FFFFFF
    ecx = ecx & 0xFF000000
    mm[7] = edi & M32
    mm[0] = 0
    mm[0] = punpcklbw(mm[0], mm[7])
    mm[0] = psubw(mm[0], sub_q)
    mm[1] = mm[0]
    mm[1] = pmulhw(mm[1], row0)
    mm[2] = mm[0]
    mm[3] = mm[0]
    mm[2] = psllq(mm[2], 16)
    mm[3] = psrlq(mm[3], 32)
    mm[2] = paddw(mm[2], mm[3])
    mm[2] = pmulhw(mm[2], row1)
    mm[3] = mm[0]
    mm[4] = mm[0]
    mm[1] = paddsw(mm[1], mm[2])
    mm[3] = psllq(mm[3], 32)
    mm[4] = psrlq(mm[4], 16)
    mm[3] = paddw(mm[3], mm[4])
    mm[3] = pmulhw(mm[3], row2)
    mm[1] = paddsw(mm[1], mm[3])
    mm[1] = psllw(mm[1], 3)
    mm[2] = mm[1]
    mm[2] = pmaddwd(mm[2], mm[2])
    mm[3] = mm[2]
    mm[3] = psrlq(mm[3], 32)
    mm[2] = paddd(mm[2], mm[3])
    ebx = mm[2] & M32
    ebx = ebx >> 18
    eax = table_word & M16
    mm[2] = eax & M32
    mm[2] = punpcklwd(mm[2], mm[2])
    mm[2] = punpckldq(mm[2], mm[2])
    mm[1] = pmulhw(mm[1], mm[2])
    mm[1] = psllw(mm[1], 5)
    mm[1] = paddw(mm[1], bias_q)
    mm[1] = psrlw(mm[1], 8)
    mm[1] = packuswb(mm[1], mm[1])
    edi = mm[1] & M32
    return (ecx | edi) & M32


def native(color, sub_q, row0, row1, row2, bias_q, table_word):
    """The replacement in switch/generate.py, same inputs."""
    sub = lanes16(sub_q)
    bias = lanes16(bias_q)
    r0, r1, r2 = lanes16(row0), lanes16(row1), lanes16(row2)
    x = []
    for i in range(4):
        px = (color >> (8 * i)) & 0xFF if i < 3 else 0
        x.append(i16((px << 8) - sub[i]))
    m = [i16((x[i] * r0[i]) >> 16) for i in range(4)]
    z = [x[2], i16(x[0] + x[3]), x[1], x[2]]
    m = [sat16(m[i] + i16((z[i] * r1[i]) >> 16)) for i in range(4)]
    z = [x[1], x[2], i16(x[0] + x[3]), x[1]]
    m = [sat16(m[i] + i16((z[i] * r2[i]) >> 16)) for i in range(4)]
    m = [i16((m[i] & M16) << 3) for i in range(4)]
    d0 = i32(m[0] * m[0] + m[1] * m[1])
    d1 = i32(m[2] * m[2] + m[3] * m[3])
    total = ((d0 & M32) + (d1 & M32)) & M32
    shadow = total >> 18
    scale = i16(table_word)
    out = []
    for i in range(4):
        v = i16((m[i] * scale) >> 16)
        v = i16((v & M16) << 5)
        v = i16(v + bias[i])
        v = (v & M16) >> 8
        out.append(0 if v < 0 else (255 if v > 255 else v))
    rgb = out[0] | (out[1] << 8) | (out[2] << 16) | (out[3] << 24)
    return ((color & 0xFF000000) | rgb) & M32


def tail(mm1, bias_q, table_word, alpha):
    """The shared normalisation after the light rows (psllw 3 ... packuswb)."""
    mm = [0] * 8
    mm[1] = psllw(mm1, 3)
    mm[2] = pmaddwd(mm[1], mm[1])
    mm[3] = psrlq(mm[2], 32)
    mm[2] = paddd(mm[2], mm[3])
    mm[2] = table_word & M16
    mm[2] = punpcklwd(mm[2], mm[2])
    mm[2] = punpckldq(mm[2], mm[2])
    mm[1] = pmulhw(mm[1], mm[2])
    mm[1] = psllw(mm[1], 5)
    mm[1] = paddw(mm[1], bias_q)
    mm[1] = psrlw(mm[1], 8)
    mm[1] = packuswb(mm[1], mm[1])
    return (alpha | (mm[1] & M32)) & M32


def lifted2(color, sub_q, a0, a1, a2, b0, b1, b2, wa_q, wb_q, bias_q, table_word):
    """0x008C5DA0, exactly as generated: two light matrices, weighted."""
    mm = [0] * 8
    alpha = color & 0xFF000000
    mm[7] = color & 0x00FFFFFF
    mm[0] = punpcklbw(0, mm[7])
    mm[0] = psubw(mm[0], sub_q)
    mm[1] = mm[0]
    mm[5] = mm[1]
    mm[1] = pmulhw(mm[1], a0)
    mm[5] = pmulhw(mm[5], b0)
    mm[2] = mm[0]
    mm[3] = mm[0]
    mm[2] = psllq(mm[2], 16)
    mm[3] = psrlq(mm[3], 32)
    mm[2] = paddw(mm[2], mm[3])
    mm[6] = mm[2]
    mm[2] = pmulhw(mm[2], a1)
    mm[6] = pmulhw(mm[6], b1)
    mm[3] = mm[0]
    mm[4] = mm[0]
    mm[1] = paddsw(mm[1], mm[2])
    mm[5] = paddsw(mm[5], mm[6])
    mm[3] = psllq(mm[3], 32)
    mm[4] = psrlq(mm[4], 16)
    mm[3] = paddw(mm[3], mm[4])
    mm[6] = mm[3]
    mm[3] = pmulhw(mm[3], a2)
    mm[6] = pmulhw(mm[6], b2)
    mm[1] = paddsw(mm[1], mm[3])
    mm[5] = paddsw(mm[5], mm[6])
    mm[1] = psllw(mm[1], 4)
    mm[5] = psllw(mm[5], 4)
    mm[1] = pmulhw(mm[1], wa_q)
    mm[5] = pmulhw(mm[5], wb_q)
    mm[1] = paddsw(mm[1], mm[5])
    return tail(mm[1], bias_q, table_word, alpha)


def lifted3(color, sub_q, a0, a1, a2, b0, b1, b2, c0, c1, c2,
            wa_q, wb_q, wc_q, bias_q, table_word):
    """0x008C5EB0: three light matrices, weighted."""
    mm = [0] * 8
    alpha = color & 0xFF000000
    mm[7] = color & 0x00FFFFFF
    mm[0] = punpcklbw(0, mm[7])
    mm[0] = psubw(mm[0], sub_q)
    mm[1] = mm[0]
    mm[5] = mm[0]
    mm[7] = mm[0]
    mm[1] = pmulhw(mm[1], a0)
    mm[5] = pmulhw(mm[5], b0)
    mm[7] = pmulhw(mm[7], c0)
    mm[2] = psllq(mm[0], 16)
    mm[3] = psrlq(mm[0], 32)
    mm[2] = paddw(mm[2], mm[3])
    mm[6] = mm[2]
    mm[3] = mm[2]
    mm[2] = pmulhw(mm[2], a1)
    mm[6] = pmulhw(mm[6], b1)
    mm[3] = pmulhw(mm[3], c1)
    mm[7] = paddsw(mm[7], mm[3])
    mm[3] = psllq(mm[0], 32)
    mm[4] = psrlq(mm[0], 16)
    mm[1] = paddsw(mm[1], mm[2])
    mm[5] = paddsw(mm[5], mm[6])
    mm[3] = paddw(mm[3], mm[4])
    mm[6] = mm[3]
    mm[4] = mm[3]
    mm[3] = pmulhw(mm[3], a2)
    mm[6] = pmulhw(mm[6], b2)
    mm[4] = pmulhw(mm[4], c2)
    mm[1] = paddsw(mm[1], mm[3])
    mm[5] = paddsw(mm[5], mm[6])
    mm[7] = paddsw(mm[7], mm[4])
    mm[1] = psllw(mm[1], 4)
    mm[5] = psllw(mm[5], 4)
    mm[7] = psllw(mm[7], 4)
    mm[1] = pmulhw(mm[1], wa_q)
    mm[5] = pmulhw(mm[5], wb_q)
    mm[7] = pmulhw(mm[7], wc_q)
    mm[1] = paddsw(mm[1], mm[5])
    mm[1] = paddsw(mm[1], mm[7])
    return tail(mm[1], bias_q, table_word, alpha)


def rows_model(color, sub_q, r0, r1, r2):
    """nx_native_color_rows: one light matrix, no weighting."""
    sub = lanes16(sub_q)
    x = []
    for i in range(4):
        px = (color >> (8 * i)) & 0xFF if i < 3 else 0
        x.append(i16((px << 8) - sub[i]))
    m = [i16((x[i] * lanes16(r0)[i]) >> 16) for i in range(4)]
    z = [x[2], i16(x[0] + x[3]), x[1], x[2]]
    m = [sat16(m[i] + i16((z[i] * lanes16(r1)[i]) >> 16)) for i in range(4)]
    z = [x[1], x[2], i16(x[0] + x[3]), x[1]]
    m = [sat16(m[i] + i16((z[i] * lanes16(r2)[i]) >> 16)) for i in range(4)]
    return m


def weight_model(m, weight_q):
    """nx_native_color_weight: psllw 4 then pmulhw with the weight table."""
    t = lanes16(weight_q)
    return [i16((i16((m[i] & M16) << 4) * t[i]) >> 16) for i in range(4)]


def finish_model(m_in, bias_q, table_word, alpha):
    m = [i16((v & M16) << 3) for v in m_in]
    d0 = i32(m[0] * m[0] + m[1] * m[1])
    d1 = i32(m[2] * m[2] + m[3] * m[3])
    total = ((d0 & M32) + (d1 & M32)) & M32
    scale = i16(table_word)
    bias = lanes16(bias_q)
    rgb = 0
    for i in range(4):
        v = i16((m[i] * scale) >> 16)
        v = i16((v & M16) << 5)
        v = i16(v + bias[i])
        v = (v & M16) >> 8
        v = 0 if v < 0 else (255 if v > 255 else v)
        rgb |= v << (8 * i)
    return (alpha | rgb) & M32


def native2(color, sub_q, a0, a1, a2, b0, b1, b2, wa_q, wb_q, bias_q, table_word):
    alpha = color & 0xFF000000
    c = color & 0x00FFFFFF
    ma = weight_model(rows_model(c, sub_q, a0, a1, a2), wa_q)
    mb = weight_model(rows_model(c, sub_q, b0, b1, b2), wb_q)
    m = [sat16(ma[i] + mb[i]) for i in range(4)]
    return finish_model(m, bias_q, table_word, alpha)


def native3(color, sub_q, a0, a1, a2, b0, b1, b2, c0, c1, c2,
            wa_q, wb_q, wc_q, bias_q, table_word):
    alpha = color & 0xFF000000
    c = color & 0x00FFFFFF
    ma = weight_model(rows_model(c, sub_q, a0, a1, a2), wa_q)
    mb = weight_model(rows_model(c, sub_q, b0, b1, b2), wb_q)
    mc = weight_model(rows_model(c, sub_q, c0, c1, c2), wc_q)
    m = [sat16(sat16(ma[i] + mb[i]) + mc[i]) for i in range(4)]
    return finish_model(m, bias_q, table_word, alpha)


def main():
    rng = random.Random(0xC0FFEE)
    bad = 0
    for case in range(200000):
        color = rng.getrandbits(32)
        sub_q = rng.getrandbits(64)
        row0 = rng.getrandbits(64)
        row1 = rng.getrandbits(64)
        row2 = rng.getrandbits(64)
        bias_q = rng.getrandbits(64)
        table_word = rng.getrandbits(16)
        a = lifted(color, sub_q, row0, row1, row2, bias_q, table_word)
        b = native(color, sub_q, row0, row1, row2, bias_q, table_word)
        if a != b:
            bad += 1
            if bad <= 5:
                print("MISMATCH case %d\n  lifted %08X\n  native %08X\n  color %08X sub %016X rows %016X %016X %016X bias %016X table %04X"
                      % (case, a, b, color, sub_q, row0, row1, row2, bias_q, table_word))
    print("checked 200000 random inputs, %d mismatches" % bad)

    bad2 = 0
    for case in range(200000):
        args = [rng.getrandbits(32) if i == 0 else rng.getrandbits(64) for i in range(9)]
        color, sub_q = args[0], args[1]
        a0, a1, a2, b0, b1, b2 = args[2:8]
        wa_q, wb_q = rng.getrandbits(64), rng.getrandbits(64)
        bias_q, table_word = rng.getrandbits(64), rng.getrandbits(16)
        a = lifted2(color, sub_q, a0, a1, a2, b0, b1, b2, wa_q, wb_q, bias_q, table_word)
        b = native2(color, sub_q, a0, a1, a2, b0, b1, b2, wa_q, wb_q, bias_q, table_word)
        if a != b:
            bad2 += 1
            if bad2 <= 5:
                print("MISMATCH2 case %d\n  lifted %08X\n  native %08X" % (case, a, b))
    print("two matrices: 200000 random inputs, %d mismatches" % bad2)

    bad3 = 0
    for case in range(200000):
        color = rng.getrandbits(32)
        sub_q = rng.getrandbits(64)
        mats = [rng.getrandbits(64) for _ in range(9)]
        ws = [rng.getrandbits(64) for _ in range(3)]
        bias_q, table_word = rng.getrandbits(64), rng.getrandbits(16)
        a = lifted3(color, sub_q, *mats, *ws, bias_q, table_word)
        b = native3(color, sub_q, *mats, *ws, bias_q, table_word)
        if a != b:
            bad3 += 1
            if bad3 <= 5:
                print("MISMATCH3 case %d\n  lifted %08X\n  native %08X" % (case, a, b))
    print("three matrices: 200000 random inputs, %d mismatches" % bad3)
    return 1 if (bad or bad2 or bad3) else 0



if __name__ == "__main__":
    sys.exit(main())
