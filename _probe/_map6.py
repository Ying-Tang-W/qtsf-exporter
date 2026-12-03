# -*- coding: utf-8 -*-
"""打印链 190..300 的节点序列，判断是"属性轮次"还是"骨架实例" """
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import decode_dense as dd
import decode_compressed as dc
import decode_stream as ds

FP = '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'
d = dd.load(FP); b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
names, nodes = dc.read_tables(b, tend)

o = dc.find_strtab(b, tend)[0] + 4
for _ in range(len(names)):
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

print('=== 链 190..300 ===')
for i in range(190, min(300, len(groups))):
    g = groups[i]
    nd = g[-1] if g else -1
    print('  %4d len=%-2d last=%-4d %-44s  path=%s' %
          (i, len(g), nd, names[nd][:44] if 0 <= nd < len(names) else '?',
           '>'.join(str(x) for x in g)))

# 每轮首个节点号
print('\n=== 节点号回退点（第二轮/第三轮候选起点） ===')
for i in range(1, len(nodes)):
    if nodes[i] < nodes[i-1]:
        print('  @%d: %s(%d) -> %s(%d)' % (i, names[nodes[i-1]][:30], nodes[i-1],
                                          names[nodes[i]][:30], nodes[i]))
