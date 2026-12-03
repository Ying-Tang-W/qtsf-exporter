# -*- coding: utf-8 -*-
"""临时诊断 6：dense 段的精确布局（对照大片段与小片段）

小片段（昭君 Global_Action1）帧×曲线×4 装得下，可用来验证「标准 float32」
是否成立；大片段（公孙离 Come）装不下，说明多压了一层。两个一起看更容易定位。
"""
import os, sys, struct, glob
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import anim_parser as ap
import decode_compressed as dc


def load(dirpath, name):
    for f in sorted(glob.glob(os.path.join(dirpath, '*.anim.bin'))):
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
            fr, cc, di, after = ap.try_stream(b, p)
            return nm, p, fr, cc, di, after
        except Exception:
            continue
    return nm, M0, None, None, None, None


def probe(dirpath, name):
    f, b = load(dirpath, name)
    if b is None:
        print(name, '未找到'); return
    nm, sp, fr, cc, di, after = stream_of(b)
    print('=== %s  len=%d' % (nm, len(b)))
    if fr is None:
        print('  无有效流区'); return
    d_fc, d_cc, d_sr, d_n = di
    print('  stream@%d 帧=%d cc=%d' % (sp, len(fr), cc))
    print('  dense 头: fc=%d cc=%d sr=%.1f d_n=%d  after=%d' % (d_fc, d_cc, d_sr, d_n, after))
    print('  after 起 40 字节: %s' % b[after:after + 40].hex())
    print('  after 起 8 个 u32: %s' % [struct.unpack_from('<I', b, after + 4 * k)[0] for k in range(8)])
    print('  after 起 8 个 f32: %s' % [round(struct.unpack_from('<f', b, after + 4 * k)[0], 4) for k in range(8)])
    need_f32 = d_fc * d_cc * 4
    need_u16 = d_fc * d_cc * 2
    print('  需要 float32 %d 字节 / int16 %d 字节；文件剩余 %d 字节' % (need_f32, need_u16, len(b) - after))
    # 找字符串表作为右边界
    tab = dc.find_strtab(b, after)[0]
    print('  字符串表 @%s，dense 可用区间 %d..%s（%s 字节）'
          % (tab, after, tab, (tab - after) if tab else '?'))

    # 尝试 1：float32，从 after 开始（可能前面有 count）
    for skip in (0, 4, 8):
        n = d_fc * d_cc
        if after + skip + n * 4 > len(b):
            continue
        A = np.frombuffer(b[after + skip:after + skip + n * 4], dtype='<f4').astype(np.float64).reshape(d_fc, d_cc)
        if np.isnan(A).any() or np.abs(A).max() > 1e6:
            print('  float32(skip=%d): 值不合理 (nan/过大)' % skip); continue
        row = A[0]
        ns = [np.linalg.norm(row[4 * i:4 * i + 4]) for i in range(d_cc // 4)]
        u = sum(1 for v in ns if abs(v - 1) < 0.02)
        print('  float32(skip=%d): 首帧四元数单位 %d/%d，值域 %.3f..%.3f' % (skip, u, len(ns), A.min(), A.max()))


if __name__ == '__main__':
    try:
        probe(os.path.join(HERE, '../提取输出/_fresh_wzj/anims'), '15213_Global_Action1')
        probe(os.path.join(HERE, '../提取输出/3200019907/anims'), 'Come')
    except Exception:
        import traceback
        traceback.print_exc()
