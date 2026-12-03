# -*- coding: utf-8 -*-
"""① gap 数据精确结构  ② 模型 rest 的区分度诊断"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import decode_dense as dd
import decode_compressed as dc
from retarget_anim import read_glb

FP = '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'
GLB = '../提取输出/3200019907/glb/19907_character.glb'

d = dd.load(FP); b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
p_str, _ = dc.find_strtab(b, tend)
head = struct.unpack_from('<i', b, tend)[0]
q0 = tend + 4
fl = np.frombuffer(b[q0:q0 + head * 4], dtype='<f4').astype(np.float64)

print('=== gap 结构 ===')
print('head=%d  float 区 %d..%d' % (head, q0, q0 + head * 4))

# 扫描所有模长≈1 的 4 元组位置
K = len(fl) // 4
M = fl[:K * 4].reshape(K, 4)
nr = np.linalg.norm(M, axis=1)
good = np.abs(nr - 1) < 0.01
print('good 组总数=%d / %d' % (good.sum(), K))
runs = []
i = 0
while i < K:
    if good[i]:
        j = i
        while j < K and good[j]:
            j += 1
        runs.append((i, j - 1, j - i)); i = j
    else:
        i += 1
print('连续 run:', runs[:12])
print('\nfloat 80..96 组（转折附近）:')
for i in range(78, 96):
    print('  %3d  %s   |q|=%.3f' % (i, np.round(M[i], 4).tolist(), nr[i]))

print('\n第 %d 个 float 起 20 个原始值:' % (324 * 4 // 4))
print(np.round(fl[320:360], 4).tolist())

# 也许这段是 [n][n × (2 float)] 或其他。尝试找所有可能的 count 字段
print('\n=== 模型 rest 区分度 ===')
js, _ = read_glb(GLB)
qs = []
for n in js['nodes']:
    nm = n.get('name')
    if nm:
        qs.append((nm, tuple(np.round(np.array(n.get('rotation', [0, 0, 0, 1]), float), 4))))
from collections import Counter
c = Counter(q for _, q in qs)
print('节点数=%d  不同 rest 四元数种类=%d' % (len(qs), len(c)))
print('最常见的 8 种 rest:')
for q, n in c.most_common(8):
    print('   %-40s × %d' % (str(q), n))
