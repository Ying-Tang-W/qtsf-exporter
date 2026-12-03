# -*- coding: utf-8 -*-
"""探针5：看路径字符串表与链式索引的真实语义。"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import anim_parser as ap
import decode_compressed as dc

D = '../提取输出/3200019907/anims'
for f in sorted(os.listdir(D)):
    if not f.endswith('.anim.bin'):
        continue
    b = open(os.path.join(D, f), 'rb').read()
    nm, o0 = ap.rs(b, 0)
    if nm != 'Idleshow':
        continue
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); r.i32(); r.o += 24; r.u32()
    frames, cc, dinfo, after = ap.try_stream(b, r.o)
    names, nodes = dc.read_tables(b, after)
    print('cc=%d  strings=%d  groups=%d' % (cc, len(names), len(nodes)))
    print('--- 前 25 条字符串')
    for i, s in enumerate(names[:25]):
        print('  %3d %s' % (i, s[:80]))
    print('--- 字符串尾部 10 条')
    for i, s in enumerate(names[-10:], len(names) - 10):
        print('  %3d %s' % (i, s[:80]))
    # 完整读出组的原始内容
    p, n = dc.find_strtab(b, after)
    o = p + 4
    for _ in range(n):
        L = struct.unpack_from('<i', b, o)[0]
        o = (o + 4 + L + 3) & ~3
    cnt = struct.unpack_from('<I', b, o)[0]
    arr = [struct.unpack_from('<i', b, o + 4 + 4 * i)[0] for i in range(cnt)]
    groups, cur = [], []
    for v in arr:
        if v == -1:
            groups.append(cur); cur = []
        else:
            cur.append(v)
    if cur:
        groups.append(cur)
    print('--- 前 12 组的链路（索引 -> 字符串）')
    for g in groups[:12]:
        print('  len=%d  %s' % (len(g), ' / '.join(names[x] if 0 <= x < len(names) else '?%d' % x for x in g)))
    print('--- 组长度分布', sorted(set(len(g) for g in groups))[:12])
    print('--- 末 6 组')
    for g in groups[-6:]:
        print('  len=%d  %s' % (len(g), ' / '.join(names[x] if 0 <= x < len(names) else '?%d' % x for x in g)))
    break
