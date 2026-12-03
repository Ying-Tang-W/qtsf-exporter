# -*- coding: utf-8 -*-
"""decode_dense.py —— 解「密集量化块」（压缩型片段的第二段曲线）

已实测确认的布局：
  密集头（紧接流区之后，24 字节，首个字是流区 curveCount 的重复）：
      [fc 帧数][cc 曲线数][sr 采样率][begin 起始时间][0][n = fc*cc 样本数]
  数据：n 个 **uint16**，按 [帧][曲线] 行主序
  量化表（紧跟数据）：
      [cnt][cnt × (float min, float step, int tag)]   tag 1=旋转(4 通道) 2=位移(3) 3=缩放(3)
  还原： value = min + raw_u16 * step       （step 恒为正，min + 65535*step 即该曲线上界）

自校验：旋转通道按 4 个一组归一化后模长必须 = 1（实测中位 1.000）。
"""
import os, sys, struct
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import anim_parser as ap


def _find_table(b, lo, hi):
    """扫出最长的 12 字节量化记录串，返回 (记录数, 起点)"""
    best = (0, 0)
    run, s = 0, 0
    o = lo
    while o + 12 <= hi:
        a, s2, tag = struct.unpack_from('<ffi', b, o)
        if tag in (1, 2, 3) and -1e4 < a < 1e4 and 1e-12 < s2 < 100:
            if run == 0:
                s = o
            run += 1
            o += 12
        else:
            if run > best[0]:
                best = (run, s)
            run = 0
            o += 4
    if run > best[0]:
        best = (run, s)
    return best


def load(path):
    b = open(path, 'rb').read()
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); wrap = r.i32(); r.o += 24; r.u32()
    frames, cc, dinfo, after = ap.try_stream(b, r.o)
    de = after - 24 - dinfo[3] * 4
    fc, dcc, sr, begin, _z, n = struct.unpack_from('<iiffii', b, de + 4)

    cnt, tbl = _find_table(b, de + 28, len(b) - 12)
    dstart = de + 28
    nsamp = (tbl - 4 - dstart) // 2
    rows = nsamp // dcc if dcc else 0
    raw = np.frombuffer(b[dstart:dstart + rows * dcc * 2], dtype='<u2').reshape(rows, dcc)

    declared = struct.unpack_from('<i', b, tbl - 4)[0]
    recs = [struct.unpack_from('<ffi', b, tbl + 12 * k) for k in range(cnt)]
    return dict(name=name, b=b, fc=fc, dcc=dcc, sr=sr, begin=begin, n=n, rows=rows,
                raw=raw, recs=recs, declared=declared, table_at=tbl, de=de,
                frames=frames, cc=cc, rate=rate)


def channels(d, limit=None):
    """把记录展开成逐通道 (min, step, tag)"""
    out = []
    for a, s, tag in d['recs']:
        for _ in range(4 if tag == 1 else 3):
            out.append((a, s, tag))
    return out


def values(d, use_records=True):
    ch = channels(d)
    rows, dcc = d['raw'].shape
    V = np.zeros((rows, dcc))
    for j in range(dcc):
        if use_records and j < len(ch):
            a, s, _t = ch[j]
        else:                      # 表不够长时按列回退：假定 16bit 覆盖 [min,1]
            a, s = 0.0, 1.0 / 65535.0
        V[:, j] = a + d['raw'][:, j].astype(np.float64) * s
    return V


def rotation_layout(V, limit=400):
    """按 4 列一组判定旋转组，返回连续的旋转组数与该处中位模长"""
    rows, dcc = V.shape
    ok = 0
    for i in range(min(dcc // 4, limit)):
        nr = np.linalg.norm(V[:, 4 * i:4 * i + 4], axis=1)
        if 0.9 < float(np.median(nr)) < 1.1:
            ok += 1
        else:
            break
    return ok


if __name__ == '__main__':
    for fp in sys.argv[1:]:
        d = load(fp)
        V = values(d)
        nrot = rotation_layout(V)
        print('%-22s fc=%-4d dcc=%-4d 行=%-4d 记录=%-4d 通道=%-4d 连续旋转组=%-4d'
              % (d['name'], d['fc'], d['dcc'], d['rows'], len(d['recs']), len(channels(d)), nrot))
