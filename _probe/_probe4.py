# -*- coding: utf-8 -*-
"""探针4：按曲线号扫描，判断每条曲线属于 旋转/位移/缩放/其它，
用来还原压缩片段「曲线号 -> 通道」的真实排布。"""
import os, sys, struct, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import anim_parser as ap

D = '../提取输出/3200019907/anims'
targets = sys.argv[1:] or ['Idleshow']

for f in sorted(os.listdir(D)):
    if not f.endswith('.anim.bin'):
        continue
    b = open(os.path.join(D, f), 'rb').read()
    nm, o0 = ap.rs(b, 0)
    if nm not in targets:
        continue
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32()
    frames, cc, dinfo, after = ap.try_stream(b, r.o)
    cur = {}
    for t, ks in frames:
        for idx, co in ks:
            cur.setdefault(idx, []).append((t, co[3]))
    for k in cur:
        cur[k].sort()

    tot = cc
    print('== %s  cc=%d  frames=%d  rate=%.1f' % (nm, cc, len(frames), rate))
    for i in range(tot // 4):
        qs = [np.array([v for _, v in cur.get(4 * i + k, [])]) for k in range(4)]
        if any(len(q) == 0 for q in qs):
            print('  i=%-4d 缺分量' % i)
            continue
        n = min(len(q) for q in qs)
        Q = np.stack([q[:n] for q in qs], 1)
        nrm = np.linalg.norm(Q, axis=1)
        frac = float(np.mean((nrm > 0.95) & (nrm < 1.05)))
        rng = Q.max(0) - Q.min(0)
        tag = 'ROT' if frac > 0.8 else ('SCL' if abs(Q.mean() - 1) < 0.15 and rng.max() < 0.3 else '?')
        if i < 8 or frac < 0.8 or i % 25 == 0:
            print('  i=%-4d 单位率=%.2f |q|中位=%.2f 均值=%s 极差=%s %s'
                  % (i, frac, float(np.median(nrm)), np.round(Q.mean(0), 2),
                     np.round(rng, 2), tag))
