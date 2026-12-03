# -*- coding: utf-8 -*-
"""探针1：逐片段打印流区/密集区/字符串表的位置与头部字段，判断压缩型片段的真实布局。"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import anim_parser as ap
import decode_compressed as dc

D = sys.argv[1] if len(sys.argv) > 1 else '../提取输出/3200019907/anims'

def hd(b, o, n=96):
    s = b[o:o+n]
    return ' '.join('%02x' % x for x in s)

for f in sorted(os.listdir(D)):
    if not f.endswith('.anim.bin'):
        continue
    b = open(os.path.join(D, f), 'rb').read()
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; mcs = r.u32()
    M0 = r.o
    try:
        frames, cc, dinfo, after = ap.try_stream(b, M0)
    except Exception as e:
        print('%-22s size=%-7d 流区解析失败 %s' % (name[:22], len(b), str(e)[:20]))
        continue
    d_fc, d_cc, d_sr, d_n = dinfo
    de = after - 24 - d_n * 4      # 流区末尾 = dense 头起点
    print('%-22s size=%-7d rate=%.1f mcs=%d cc=%-4d frames=%-4d dense(fc=%d cc=%d sr=%.1f n=%d) hdrend=%d strtab=%s'
          % (name[:22], len(b), rate, mcs, cc, len(frames), d_fc, d_cc, d_sr, d_n, de, '?'))
    print('   密集头:', hd(b, de, 48))
    p, nstr = dc.find_strtab(b, after)
    print('   strtab@%s n=%d  尾部%d' % (p, nstr, len(b) - (p or 0)))
    if p:
        print('   密集区长度 =', p - de, ' 字节  (含24字节头)', '每样本=%.2fB' % ((p - de - 24) / max(1, d_n)))
