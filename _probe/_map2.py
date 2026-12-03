# -*- coding: utf-8 -*-
"""检验链式索引的绑定顺序语义"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import anim_parser as ap
import decode_dense as dd
import decode_compressed as dc

FP = sys.argv[1] if len(sys.argv) > 1 else \
    '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'

d = dd.load(FP)
b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
names, nodes = dc.read_tables(b, tend)
print('cc(流区曲线)=%d  dcc(密集列)=%d  绑定链=%d  names=%d' % (d['cc'], d['dcc'], len(nodes), len(names)))

print('\n--- 末元素序列是否单调 ---')
mono = all(nodes[i] <= nodes[i+1] for i in range(len(nodes)-1))
print('全序列单调递增:', mono)
print('前 30:', nodes[:30])
print('30..60:', nodes[30:60])
print('中段 500..520:', nodes[500:520])
print('末 20:', nodes[-20:])

# 找断点
brk = [i for i in range(len(nodes)-1) if nodes[i] > nodes[i+1]]
print('逆序断点数=%d  前 10 个位置=%s' % (len(brk), brk[:10]))
for i in brk[:12]:
    print('   @%d: %d -> %d  (name %s -> %s)' % (i, nodes[i], nodes[i+1],
          names[nodes[i]][:26] if 0 <= nodes[i] < len(names) else '?',
          names[nodes[i+1]][:26] if 0 <= nodes[i+1] < len(names) else '?'))

# 若按属性分段，每段长度应≈names 数
import collections
c = collections.Counter(nodes)
rep = [(k, v) for k, v in c.items() if v > 1]
print('\n重复节点数=%d  重复次数分布=%s' % (len(rep), collections.Counter(v for _, v in rep)))
print('只出现 1 次的节点数=%d' % sum(1 for v in c.values() if v == 1))

print('\n--- 假设三段式：前 N 条=rotation ---')
for N in (len(names), len(names)-1, 346, 347):
    seg = nodes[:N]
    print('  取前 %d 条: 单调=%s 唯一=%d' % (N, all(seg[i] <= seg[i+1] for i in range(len(seg)-1)), len(set(seg))))
