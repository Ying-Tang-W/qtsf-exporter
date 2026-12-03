# -*- coding: utf-8 -*-
"""临时诊断 7：拟合 dense 的 16bit 反量化参数（value = a*raw + b）

若 dense 存的是四元数分量，那么每组 4 个值必须满足模长 = 1。
对 (a,b) 做网格搜索，看能不能让大部分 4 组归一 —— 能的话就拿到了反量化公式。
"""
import os, sys, glob
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap


def load(dirpath, name):
    for f in sorted(glob.glob(os.path.join(dirpath, '*.anim.bin'))):
        b = open(f, 'rb').read()
        L = int.from_bytes(b[:4], 'little')
        if b[4:4 + L].decode('utf-8', 'replace') == name:
            return b
    return None


def stream_of(b):
    nm, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    r.f32(); r.i32(); r.o += 24; r.u32(); M0 = r.o
    for p in range(M0, min(M0 + 262144, len(b) - 64), 4):
        try:
            return ap.try_stream(b, p)
        except Exception:
            continue
    return None


def fit(b, tag):
    st = stream_of(b)
    if st is None:
        print(tag, '无流区'); return
    fr, cc, di, after = st
    fc, nc, sr, _ = di
    raw = np.frombuffer(b[after + 4:after + 4 + fc * nc * 2], dtype='<h').astype(np.float64)
    A = raw.reshape(fc, nc)
    row = A[0]
    G = row[:nc // 4 * 4].reshape(-1, 4)
    print('%s: fc=%d nc=%d  组数=%d' % (tag, fc, nc, len(G)))
    best = None
    for a in np.arange(0.5 / 32767, 4.0 / 32767, 0.25 / 32767):
        for bb in np.arange(-1.0, 1.01, 0.02):
            V = G * a + bb
            n = np.linalg.norm(V, axis=1)
            score = float(np.mean(np.abs(n - 1) < 0.02))
            if best is None or score > best[0]:
                best = (score, a, bb, float(np.median(n)))
    print('  最佳: 命中率 %.2f  a=%.3e (≈%.3f/32767)  b=%.2f  中位模长 %.3f'
          % (best[0], best[1], best[1] * 32767, best[2], best[3]))


if __name__ == '__main__':
    try:
        b = load(os.path.join(HERE, '../提取输出/3200019907/anims'), 'Come')
        fit(b, '公孙离 Come')
        b2 = load(os.path.join(HERE, '../提取输出/_fresh_wzj/anims'), '15213_Global_Action1')
        fit(b2, '昭君 Global_Action1')
    except Exception:
        import traceback
        traceback.print_exc()
