# -*- coding: utf-8 -*-
"""临时诊断：压缩片段结构标定（不对外，仅调试用）"""
import os, sys, struct, json
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap
import decode_compressed as dc


def find_stream(b):
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0)
    r.o += 32
    r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32()
    M0 = r.o
    best = None
    for p in range(M0, min(M0 + 262144, len(b) - 64), 4):
        try:
            fr, cc, di, after = ap.try_stream(b, p)
        except Exception:
            continue
        if best is None or len(fr) > len(best[0]):
            best = (fr, cc, di, after, p)
            break
    return name, M0, best


def main(path):
    b = open(path, 'rb').read()
    name, M0, st = find_stream(b)
    if st is None:
        print(name, '流区未找到'); return
    fr, cc, di, after, sp = st
    d_fc, d_cc, d_sr, _ = di
    f0 = {k[0]: k[1][3] for k in fr[0][1]}
    v = np.array([f0.get(i, 0.0) for i in range(cc)])
    norms = [np.linalg.norm(v[4*i:4*i+4]) for i in range(cc // 4)]
    unit = [i for i, x in enumerate(norms) if abs(x - 1) < 0.02]
    first_bad = next((i for i in range(len(norms)) if abs(norms[i]-1) >= 0.02), -1)
    names, nodes = dc.read_tables(b, after)
    print('%s' % name)
    print('  流区@%d  M0=%d  帧=%d  cc=%d' % (sp, M0, len(fr), cc))
    print('  dense 头 fc=%d cc=%d sr=%.1f' % (d_fc, d_cc, d_sr))
    print('  4 组单位四元数 %d/%d，第一个非单位在组 %d（曲线 %d）'
          % (len(unit), len(norms), first_bad, 4*first_bad))
    print('  路径 %d 条，组 %d' % (len(names), len(nodes)))
    # 样本数
    try:
        n = struct.unpack_from('<I', b, after)[0]
        print('  dense 样本数@after = %d （fc*cc=%d）' % (n, d_fc*d_cc))
    except Exception:
        pass
    print('  前 8 组模:', ' '.join('%.3f' % x for x in norms[:8]))


if __name__ == '__main__':
    main(sys.argv[1])
