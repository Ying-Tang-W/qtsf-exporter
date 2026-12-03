# -*- coding: utf-8 -*-
"""临时诊断 4：解剖解不出来的片段，看它到底长什么样"""
import os, sys, struct
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap

AD = os.path.join(HERE, '../提取输出/_fresh_wzj/anims')


def find(name):
    for f in sorted(x for x in os.listdir(AD) if x.endswith('.anim.bin')):
        b = open(os.path.join(AD, f), 'rb').read()
        L = int.from_bytes(b[:4], 'little')
        if b[4:4 + L].decode('utf-8', 'replace') == name:
            return os.path.join(AD, f), b
    return None, None


def dump(name):
    p, b = find(name)
    if p is None:
        print(name, '未找到'); return
    nm, o0 = ap.rs(b, 0)
    print('=== %s   len=%d  name_len=%d' % (nm, len(b), o0 - 4))
    print('  名字后 8 字节:', b[o0:o0 + 8].hex(), list(b[o0:o0 + 3]))
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); wrap = r.i32(); r.o += 24; mcs = r.u32(); M0 = r.o
    print('  rate=%.1f wrap=%d mcs=%d M0=%d' % (rate, wrap, mcs, M0))
    # 前 24 个 u32
    print('  M0 起 24 个 u32:', [struct.unpack_from('<I', b, M0 + 4 * k)[0] for k in range(24)])
    # 流区扫描
    cands = 0
    for q in range(M0, min(M0 + 400000, len(b) - 64), 4):
        try:
            fr, cc, di, after = ap.try_stream(b, q)
            cands += 1
            if cands <= 3:
                print('  流区候选 @%d 帧=%d cc=%d dense=%s' % (q, len(fr), cc, di))
        except Exception:
            pass
    print('  流区候选总数 %d' % cands)
    # 字符串表
    tabs = []
    for q in range(M0, len(b) - 64, 4):
        n = struct.unpack_from('<i', b, q)[0]
        if not (4 < n < 20000):
            continue
        o, c = q + 4, 0
        while c < 6:
            if o + 4 > len(b):
                break
            L = struct.unpack_from('<i', b, o)[0]
            if not (0 < L < 80):
                break
            try:
                s = b[o + 4:o + 4 + L].decode('utf-8')
            except Exception:
                break
            if not s or not all(32 <= ord(ch) < 127 for ch in s):
                break
            c += 1
            o = (o + 4 + L + 3) & ~3
        if c >= 6:
            tabs.append((q, n))
            if len(tabs) >= 3:
                break
    print('  字符串表候选:', tabs)
    print('  含 "Bip001" @', b.find(b'Bip001'))
    # 零区长
    runs = []
    i = 0
    while i < len(b) - 36:
        if b[i:i + 36] == b'\x00' * 36:
            j = i
            while j < len(b) and b[j] == 0:
                j += 1
            runs.append((i, j - i)); i = j
        else:
            i += 4
    print('  零区(>=36B):', runs[:6], ' 共', len(runs))


if __name__ == '__main__':
    for nm in ('15213_C Action1', '15213_Global_Action1', '15213_Global_Come_FS01'):
        try:
            dump(nm)
        except Exception:
            import traceback
            traceback.print_exc()
        print()
