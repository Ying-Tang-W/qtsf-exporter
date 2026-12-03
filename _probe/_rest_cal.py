# -*- coding: utf-8 -*-
"""临时诊断 8：用 Rest（静止）片段当标定尺

Rest 片段每一帧都是同一个静止姿势，所以：
  * dense 数组按 (帧, 曲线) 重排后，每一列应当几乎恒定（方差≈0）——可用来确认布局；
  * 每一列的恒定值 = 某根骨的某个分量的静止值，而静止值是已知的（骨架 TRS），
    于是可以直接反解「曲线 -> (骨, 分量)」以及 16bit 的反量化系数。
"""
import os, sys, glob
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap


def find_all(dirs, name):
    for d in dirs:
        for f in sorted(glob.glob(os.path.join(d, '*.anim.bin'))):
            b = open(f, 'rb').read()
            L = int.from_bytes(b[:4], 'little')
            if b[4:4 + L].decode('utf-8', 'replace') == name:
                return f, b
    return None, None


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


def main():
    dirs = [os.path.join(HERE, '../提取输出/_fresh_wzj/anims'),
            os.path.join(HERE, '../提取输出/15200/anims')]
    f, b = find_all(dirs, 'Rest')
    if b is None:
        print('没找到 Rest'); return
    print('文件', os.path.basename(f), 'size', len(b))
    st = stream_of(b)
    if st is None:
        print('无流区'); return
    fr, cc, di, after = st
    fc, nc, sr, dn = di
    print('stream 帧=%d cc=%d ; dense 头 fc=%d cc=%d sr=%.1f' % (len(fr), cc, fc, nc, sr))
    n = int.from_bytes(b[after:after + 4], 'little')
    print('after 处的数 n=%d ; fc*nc=%d ; n/2=%d' % (n, fc * nc, n // 2))
    # 找字符串表做右边界
    import decode_compressed as dc
    tab = dc.find_strtab(b, after)[0]
    print('字符串表 @%s' % tab)
    hi = tab if tab else len(b)
    lo = after + 4
    span = hi - lo
    print('dense 区 %d 字节 = %d 个 int16 = %d 个 float' % (span, span // 2, span // 4))
    for per in range(1, 400):
        if span >= fc * per * 2 and (fc * per * 2) > span - 8 * per:
            A = np.frombuffer(b[lo:lo + fc * per * 2], dtype='<h').astype(np.float64).reshape(fc, per)
            var = A.std(0)
            med = np.median(var)
            if med < 30 and A.std() > 50:
                print('  ★ 每帧 %d 个 int16：列内标准差中位 %.1f（越小越像静止）  值域 %d..%d'
                      % (per, med, A.min(), A.max()))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
