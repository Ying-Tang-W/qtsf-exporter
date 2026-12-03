# -*- coding: utf-8 -*-
"""Come 的 dense 组按新偏移映射后，用骨长守恒验证"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import decode_dense as dd
import decode_compressed as dc
import decode_stream as ds
from retarget_anim import read_glb

FP = '../提取输出/3200019907/anims/SF_077_1173975_eb22c306.anim.bin'
GLB = '../提取输出/3200019907/glb/19907_character.glb'
ST = 174   # 由 stream 覆盖数推出

d = dd.load(FP); b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
names, nodes = dc.read_tables(b, tend)
V = dd.values(d)
K = dd.rotation_layout(V)
print('Come dense 旋转组=%d rows=%d 起点链=%d' % (K, V.shape[0], ST))

js, _ = read_glb(GLB)
node2i = {}
for i, n in enumerate(js['nodes']):
    nm = n.get('name')
    if nm and nm not in node2i:
        node2i[nm] = i
# 父子关系（GLB 里用 children 列表）
par = {}
for i, n in enumerate(js['nodes']):
    for ch in n.get('children', []):
        par[ch] = i
ra = np.array([n.get('rotation', [0, 0, 0, 1]) for n in js['nodes']], float)
pos = np.array([n.get('translation', [0, 0, 0]) for n in js['nodes']], float)


def qmat(q):
    x, y, z, w = q
    return np.array([
        [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
        [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
        [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])


def world(qmap):
    W = [None] * len(js['nodes'])
    def get(i, d_=0):
        if W[i] is not None:
            return W[i]
        if d_ > 60:
            return np.eye(4)
        q = qmap.get(i, ra[i])
        q = q / max(1e-12, np.linalg.norm(q))
        L = np.eye(4); L[:3, :3] = qmat(q); L[:3, 3] = pos[i]
        M = L if i not in par else get(par[i], d_+1) @ L
        W[i] = M
        return M
    for i in range(len(js['nodes'])):
        get(i)
    return W


# 用 dense 组构造 qmap：组 k -> 链 ST+k 的骨
qmaps = []
for k in range(min(K, 186)):
    gi = ST + k
    if gi >= len(nodes):
        break
    nm = names[nodes[gi]].split('/')[-1]
    if nm not in node2i:
        continue
    q = V[0, 4*k:4*k+4]
    q = np.array([q[0], -q[1], -q[2], q[3]])   # 镜像
    qmaps.append((k, nm, node2i[nm], q))

print('能映射到模型的组数=%d / %d' % (len(qmaps), K))
bip = [x for x in qmaps if x[1].startswith('Bip001') or 'Pelvis' in x[1] or 'Spine' in x[1]]
print('其中 Bip001/躯干 骨 %d 个: %s' % (len(bip), [x[1] for x in bip[:8]]))

# 骨长守恒：只用映射到的骨，比较其与父骨的静止距离
W0 = world({i: q for _, _, i, q in qmaps})
bad = []
for _, nm, i, _ in qmaps:
    if i not in par:
        continue
    p = par[i]
    d0 = np.linalg.norm(np.array(js['nodes'][i].get('translation', [0, 0, 0])) )  # 局部向量长度
    # 世界距离与 rest 世界距离比
    Wr = world({})
    r0 = np.linalg.norm(Wr[i][:3, 3] - Wr[p][:3, 3])
    r1 = np.linalg.norm(W0[i][:3, 3] - W0[p][:3, 3])
    if r0 > 1e-6:
        bad.append((r1/r0, nm, js['nodes'][p].get('name')))
ratios = np.array([x[0] for x in bad]) if bad else np.array([1.0])
print('\n骨长比 中位=%.3f  min=%.3f max=%.3f' % (np.median(ratios), ratios.min(), ratios.max()))
print('异常(>1.05 或 <0.95) %d / %d' % (int(((ratios > 1.05) | (ratios < 0.95)).sum()), len(ratios)))
for x in sorted(bad, key=lambda t: -abs(t[0]-1))[:10]:
    print('   x%.2f  %-30s <- %s' % x)
