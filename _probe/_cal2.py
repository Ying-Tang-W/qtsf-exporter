# -*- coding: utf-8 -*-
"""临时诊断 2：不抛异常，尽量多打印候选结构"""
import os, sys, struct
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap
import decode_compressed as dc


def scan(path):
    b = open(path, 'rb').read()
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32(); M0 = r.o
    cands = []
    for p in range(M0, min(M0 + 262144, len(b) - 64), 4):
        try:
            fr, cc, di, after = ap.try_stream(b, p)
        except Exception:
            continue
        cands.append((p, len(fr), cc, di, after))
        if len(cands) >= 6:
            break
    print('%s  len=%d  M0=%d' % (name, len(b), M0))
    print('  流区候选 %d 个:' % len(cands))
    for p, nf, cc, di, after in cands:
        print('    @%d 帧=%d cc=%d dense=%s after=%d' % (p, nf, cc, di, after))
    # 全文件找字符串表
    tabs = []
    for p in range(M0, len(b) - 64, 4):
        n = struct.unpack_from('<i', b, p)[0]
        if not (4 < n < 20000):
            continue
        o, cnt = p + 4, 0
        while cnt < 8:
            if o + 4 > len(b):
                break
            L = struct.unpack_from('<i', b, o)[0]
            if not (0 < L < 80):
                break
            try:
                s = b[o + 4:o + 4 + L].decode('utf-8')
            except Exception:
                break
            if not s or not all(32 <= ord(c) < 127 for c in s):
                break
            cnt += 1
            o = (o + 4 + L + 3) & ~3
        if cnt >= 8:
            tabs.append((p, n))
            if len(tabs) >= 4:
                break
    print('  字符串表候选:', tabs)
    return b, M0, cands, tabs


if __name__ == '__main__':
    scan(sys.argv[1])
