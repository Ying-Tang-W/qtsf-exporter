# -*- coding: utf-8 -*-
"""探针3：检验每个 4 元组 (4i..4i+3) 的 coeff[3] 是否构成单位四元数，
即「流区是否已完整覆盖全部旋转曲线」。"""
import os, sys, struct, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import anim_parser as ap

D = '../提取输出/3200019907/anims'
targets = sys.argv[1:] or ['Idleshow', 'Come', 'Idleshow_Action1']

for f in sorted(os.listdir(D)):
    if not f.endswith('.anim.bin'):
        continue
    b = open(os.path.join(D, f), 'rb').read()
    nm, o0 = ap.rs(b, 0)
    if nm not in targets:
        continue
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32()
    M0 = r.o
    try:
        frames, cc, dinfo, after = ap.try_stream(b, M0)
    except Exception as e:
        print('%-18s 解析失败 %s n0=%d len=%d M0=%d'
              % (nm, e, struct.unpack_from('<I', b, M0)[0], len(b), M0))
        continue
    cur = {}
    for t, ks in frames:
        for idx, co in ks:
            cur.setdefault(idx, []).append((t, co))
    for k in cur:
        cur[k].sort()
    ngood = nbad = nmiss = 0
    bad = []
    for i in range(cc // 4):
        quads = [cur.get(4 * i + k) for k in range(4)]
        if any(q is None for q in quads):
            nmiss += 1
            continue
        # 对齐到第一组共有时间
        t0 = max(q[0][0] for q in quads)
        v = []
        for q in quads:
            hit = [c for tt, c in q if abs(tt - t0) < 1e-4]
            v.append(hit[0][3] if hit else float('nan'))
        v = np.array(v)
        n = np.linalg.norm(v)
        if 0.9 < n < 1.1:
            ngood += 1
        else:
            nbad += 1
            if len(bad) < 6:
                bad.append((i, round(n, 3), np.round(v, 2).tolist()))
    print('%-18s cc=%-4d 四元组=%-4d 单位=%-4d 非单位=%-3d 缺分量=%d'
          % (nm, cc, cc // 4, ngood, nbad, nmiss))
    for x in bad:
        print('      bad i=%d |q|=%.3f %s' % x)
