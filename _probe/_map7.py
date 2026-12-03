# -*- coding: utf-8 -*-
"""数值验证：① 链201..233 = translation?  ② gap 的 81 四元数 vs 密集 47 组"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import decode_dense as dd
import decode_compressed as dc
import decode_stream as ds
from retarget_anim import read_glb

FP = '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'
GLB = '../提取输出/3200019907/glb/19907_character.glb'

d = dd.load(FP); b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
names, nodes = dc.read_tables(b, tend)
c = ds.load_clip(FP)
V = dd.values(d)
K = dd.rotation_layout(V)
print('dense 连续旋转组 = %d   dcc=%d  剩余列=%d' % (K, d['dcc'], d['dcc'] - 4 * K))

js, _ = read_glb(GLB)
rest, pos = {}, {}
for n in js['nodes']:
    nm = n.get('name')
    if nm and nm not in rest:
        rest[nm] = np.array(n.get('rotation', [0, 0, 0, 1]), float)
        pos[nm] = np.array(n.get('translation', [0, 0, 0]), float)


def ang(a, b_):
    a = a / max(1e-12, np.linalg.norm(a)); b_ = b_ / max(1e-12, np.linalg.norm(b_))
    return float(np.degrees(2 * np.arccos(min(1.0, abs(float(np.dot(a, b_)))))))


# ---------- ① translation 验证 ----------
print('\n=== ① stream 尾部 33 个三元组 = 链 201..233 的位移? ===')
cv = c['curves']
rows = []
for k in range(33):
    gi = 201 + k
    if gi >= len(nodes):
        break
    nm = names[nodes[gi]].split('/')[-1]
    if not all((804 + 3 * k + j) in cv for j in range(3)):
        continue
    v = np.array([ds.eval_curve(cv[804 + 3 * k + j], 0.0) for j in range(3)])
    if nm in pos:
        p_ = pos[nm]
        # 试两种镜像
        d1 = np.linalg.norm(v - p_)
        d2 = np.linalg.norm(np.array([-v[0], v[1], v[2]]) - p_)
        rows.append((min(d1, d2), d1, d2, nm, np.round(v, 3), np.round(p_, 3)))
rows.sort()
print('可比 %d 组，前 10:' % len(rows))
for r in rows[:10]:
    print('  d=%.3f  %-32s 曲线=%s 骨骼=%s' % (r[0], r[3][:32], r[4], r[5]))
if rows:
    print('中位距离 = %.3f' % np.median([r[0] for r in rows]))

# ---------- ② gap 四元数 vs dense 组 ----------
print('\n=== ② gap 81 四元数 vs dense 47 组 ===')
p_str, _ = dc.find_strtab(b, tend)
head = struct.unpack_from('<i', b, tend)[0]
fl = np.frombuffer(b[tend + 4:tend + 4 + head * 4], dtype='<f4').astype(np.float64)
G = fl[:81 * 4].reshape(81, 4)
Q = V[0, :4 * K].reshape(K, 4)

print('dense 组 0..%d 与 gap 四元数最近距离:' % (K - 1))
for k in range(min(K, 20)):
    q = np.array([Q[k][0], -Q[k][1], -Q[k][2], Q[k][3]])
    ds_ = [(ang(q, g), i) for i, g in enumerate(G)]
    ds_.sort()
    print('  dense%-3d -> gap%-3d %5.1f°   (次 %d %.1f°)' % (k, ds_[0][1], ds_[0][0], ds_[1][1], ds_[1][0]))

# 反向：gap 每个四元数最接近的 dense 组
print('\ngap 四元数 0..20 最近的 dense 组:')
for i in range(20):
    g = np.array([G[i][0], -G[i][1], -G[i][2], G[i][3]])
    ds_ = sorted((ang(g, np.array([q[0], -q[1], -q[2], q[3]]), ) if False else ang(g, q), k) for k, q in enumerate(Q))
    print('  gap%-3d -> dense%-3d %5.1f°' % (i, ds_[0][1], ds_[0][0]))
