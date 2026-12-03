# -*- coding: utf-8 -*-
"""定位 dense 47 个旋转组在绑定链中的起点"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import decode_dense as dd
import decode_compressed as dc
from retarget_anim import read_glb

FP = sys.argv[1] if len(sys.argv) > 1 else \
    '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'
GLB = '../提取输出/3200019907/glb/19907_character.glb'

d = dd.load(FP); b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
names, nodes = dc.read_tables(b, tend)
V = dd.values(d)
K = dd.rotation_layout(V)
Q0 = V[0, :4 * K].reshape(K, 4)

js, _ = read_glb(GLB)
rest = {}
for n in js['nodes']:
    nm = n.get('name')
    if nm and nm not in rest:
        rest[nm] = np.array(n.get('rotation', [0, 0, 0, 1]), float)
ident = [nm for nm, q in rest.items() if abs(q[3] - 1) < 1e-6 and np.linalg.norm(q[:3]) < 1e-6]
print('模型骨 %d，其中 identity 骨 %d' % (len(rest), len(ident)))


def ang(a, b_):
    a = a / max(1e-12, np.linalg.norm(a)); b_ = b_ / max(1e-12, np.linalg.norm(b_))
    return float(np.degrees(2 * np.arccos(min(1.0, abs(float(np.dot(a, b_)))))))


def score(off, skip_ident=True):
    ds_ = []
    for k in range(K):
        gi = off + k
        if gi >= len(nodes):
            break
        nm = names[nodes[gi]].split('/')[-1]
        if nm not in rest:
            continue
        if skip_ident and nm in ident:
            continue
        q = Q0[k]
        q = np.array([q[0], -q[1], -q[2], q[3]])
        ds_.append(ang(q, rest[nm]))
    if len(ds_) < 12:
        return None
    return float(np.median(ds_)), len(ds_), float(np.mean(np.array(ds_) < 15))


print('\n=== 指定偏移的得分 ===')
for off in (0, 201, 222, 230, 233, 234, 235, 240, 247, 280):
    s = score(off)
    print('  off=%-4d %s' % (off, ('中位=%.1f° n=%d <15°占比=%.2f' % s) if s else '样本不足'))

print('\n=== 全偏移扫描（降序前 12） ===')
rows = []
for off in range(0, len(nodes) - 20):
    s = score(off)
    if s:
        rows.append((s[0], off, s[1], s[2]))
rows.sort()
for m, off, n, r in rows[:12]:
    print('  off=%-4d 中位=%5.1f° n=%-3d <15°占比=%.2f' % (off, m, n, r))

print('\n=== off=234 逐组明细 ===')
for k in range(K):
    gi = 234 + k
    if gi >= len(nodes):
        break
    nm = names[nodes[gi]].split('/')[-1]
    q = Q0[k]; q = np.array([q[0], -q[1], -q[2], q[3]])
    if nm in rest:
        a = ang(q, rest[nm])
        print('  dense%-3d 链%-4d %-42s %5.1f°%s' % (k, gi, nm[:42], a, '  [identity]' if nm in ident else ''))
    else:
        print('  dense%-3d 链%-4d %-42s  不在模型' % (k, gi, nm[:42]))
