# -*- coding: utf-8 -*-
"""探针2：压缩片段的曲线号分布 + 密集区头部逐字解析。"""
import os, sys, struct, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import anim_parser as ap

D = '../提取输出/3200019907/anims'
for fn in ('Idleshow', 'Come', 'Idleshow_Action1'):
    for f in os.listdir(D):
        if not f.endswith('.anim.bin'):
            continue
        b = open(os.path.join(D, f), 'rb').read()
        nm, o0 = ap.rs(b, 0)
        if nm != fn:
            continue
        r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
        rate = r.f32(); r.i32(); r.o += 24; mcs = r.u32()
        M0 = r.o
        frames, cc, dinfo, after = ap.try_stream(b, M0)
        de = after - 24 - dinfo[3] * 4
        idxs = [i for _, ks in frames for i, _ in ks]
        c = collections.Counter(idxs)
        print('== %-18s size=%d cc=%d frames=%d  流内曲线=%d  idx范围=[%d..%d] 每曲线键数=%s'
              % (nm, len(b), cc, len(frames), len(c), min(c), max(c),
                 sorted(set(c.values()))[:6]))
        print('   密集头6字:', [struct.unpack_from('<i', b, de + 4 * k)[0] for k in range(7)])
        print('   密集头浮点:', ['%.4g' % struct.unpack_from('<f', b, de + 4 * k)[0] for k in range(7)])
        nfc, ncc = struct.unpack_from('<ii', b, de + 4)
        print('   假设fc=%d cc=%d -> fc*cc=%d' % (nfc, ncc, nfc * ncc))
        dstart = de + 24
        p, nstr = 0, 0
        import decode_compressed as dc
        p, nstr = dc.find_strtab(b, after)
        print('   密集区数据 %d 字节, 采样 %d -> %.3f B/样本' % (p - dstart, nfc * ncc, (p - dstart) / max(1, nfc * ncc)))
        print('   数据首48B:', ' '.join('%02x' % x for x in b[dstart:dstart + 48]))
        break
