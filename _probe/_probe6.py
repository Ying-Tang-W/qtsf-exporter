# -*- coding: utf-8 -*-
"""_probe6.py：用尾段量化表 + 密集矩阵做自校验解码（单位四元数约束）"""
import sys, struct
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
import numpy as np
import anim_parser as ap

def load(fp):
    b = open(fp, 'rb').read()
    nm, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    r.f32(); r.i32(); r.o += 24; r.u32()
    frames, cc, di, after = ap.try_stream(b, r.o)
    de = after - 24 - di[3] * 4
    fc, dcc, sr, bt, z, n = struct.unpack_from('<iiffii', b, de + 4)
    raw = np.frombuffer(b[de + 28:de + 28 + 2 * n], dtype='<i2').reshape(fc, dcc).astype(np.float64)
    tbl_at = de + 28 + 2 * n
    cnt = struct.unpack_from('<i', b, tbl_at)[0]
    recs = [struct.unpack_from('<ffi', b, tbl_at + 4 + 12 * k) for k in range(cnt)]
    return dict(b=b, name=nm, fc=fc, dcc=dcc, sr=sr, raw=raw, recs=recs, cc=cc, frames=frames)

def chan_table(recs):
    out = []
    for a, s, tag in recs:
        for _ in range(4 if tag == 1 else 3):
            out.append((a, s, tag))
    return out

def report(A, label):
    fc, dcc = A.shape
    ok = 0
    samples = []
    for i in range(min(dcc // 4, 60)):
        Q = A[:, 4 * i:4 * i + 4]
        nr = np.linalg.norm(Q, axis=1)
        m = float(np.median(nr))
        samples.append(round(m, 3))
        if 0.9 < m < 1.1:
            ok += 1
    print('%-28s 四元组中位模长前12=%s  单位占比(前60组)=%d/60' % (label, samples[:12], ok))

for fp, lbl in (('../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin', 'Idleshow'),):
    d = load(fp)
    print('%s fc=%d dcc=%d 记录=%d' % (lbl, d['fc'], d['dcc'], len(d['recs'])))
    ch = chan_table(d['recs'])
    print('   通道合计=%d  前6条=%s' % (len(ch), [tuple(round(x, 5) for x in c[:2]) for c in ch[:6]]))
    raw = d['raw']
    u = raw.astype(np.int64) & 0xFFFF
    for name, V in (('min + u16*step', np.array([[ch[j][0] + u[f, j] * ch[j][1] for j in range(min(len(ch), d['dcc']))]
                                                 for f in range(d['fc'])])),
                    ('min + i16*step', np.array([[ch[j][0] + raw[f, j] * ch[j][1] for j in range(min(len(ch), d['dcc']))]
                                                 for f in range(d['fc'])]))):
        report(V, name)
    # 无表：按列归一化后
    Vn = raw / (np.abs(raw).max(0, keepdims=True) + 1e-9)
    report(Vn, '仅按列极值归一')
