# -*- coding: utf-8 -*-
"""临时诊断 5：按「Dense = 原始 float32」重解

依据：Unity 的 Dense 段存的是未编码原始值（float），Stream 段存的是
Hermite 系数（value(t) = ((t*a+b)*t+c)*t+d，故关键帧处 = 第 4 个系数）。
之前误判成 int16 量化，导致全部对不上。
"""
import os, sys, struct
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap

AD = os.path.join(HERE, '../提取输出/3200019907/anims')


def find(name):
    for f in sorted(x for x in os.listdir(AD) if x.endswith('.anim.bin')):
        b = open(os.path.join(AD, f), 'rb').read()
        L = int.from_bytes(b[:4], 'little')
        if b[4:4 + L].decode('utf-8', 'replace') == name:
            return f, b
    return None, None


def main():
    fn, b = find('Come')
    nm, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32(); M0 = r.o
    for p in range(M0, min(M0 + 262144, len(b) - 64), 4):
        try:
            fr, cc, di, after = ap.try_stream(b, p)
            break
        except Exception:
            continue
    print('%s len=%d cc=%d dense头=%s after=%d' % (nm, len(b), cc, di, after))
    # 字符串表位置 -> dense 区间的右边界
    import decode_compressed as dc
    tabs = None
    for q in range(after, len(b) - 64, 4):
        t, n = dc.find_strtab(b, q)
        if t is not None:
            tabs = (t, n)
            break
    print('字符串表 @%s' % (tabs,))
    lo = after
    hi = tabs[0] if tabs else len(b)
    span = hi - lo
    print('dense 区 %d..%d 共 %d 字节 = %d 个 float' % (lo, hi, span, span // 4))
    d_fc = di[0]
    print('若按 %d 帧：每帧 %.2f 个 float' % (d_fc, span / 4 / d_fc))
    for ncand in (int(span // 4 // d_fc), int(span // 4 // d_fc) + 1):
        if ncand <= 0:
            continue
        need = d_fc * ncand * 4
        if need > span:
            continue
        A = np.frombuffer(b[lo:lo + need], dtype='<f4').astype(np.float64).reshape(d_fc, ncand)
        row = A[0]
        ns = [np.linalg.norm(row[4 * i:4 * i + 4]) for i in range(ncand // 4)]
        u = sum(1 for v in ns if abs(v - 1) < 0.02)
        print('  候选 曲线数=%d：首帧四元数单位占比 %d/%d，值域 %.3g..%.3g'
              % (ncand, u, len(ns), A.min(), A.max()))
        if u > len(ns) * 0.5:
            print('  ★ 命中：dense = %d 帧 × %d 曲线 × float32' % (d_fc, ncand))
            print('     前 8 个四元数模:', np.round(ns[:8], 3))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
