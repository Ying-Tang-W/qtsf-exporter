# -*- coding: utf-8 -*-
"""解析量化表后的四元数表，判断它是不是 per-binding rest pose"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import anim_parser as ap
import decode_dense as dd
import decode_compressed as dc
from retarget_anim import read_glb

FP = sys.argv[1] if len(sys.argv) > 1 else \
    '../提取输出/3200019907/anims/SF_051_332911_4c3f422e.anim.bin'
GLB = '../提取输出/3200019907/glb/19907_character.glb'

d = dd.load(FP)
b = d['b']
tend = d['table_at'] + 12 * len(d['recs'])
p_str, nstr = dc.find_strtab(b, tend)
head = struct.unpack_from('<i', b, tend)[0]
print('gap=%d..%d  首字=%d' % (tend, p_str, head))

# 假定 [count][count floats]，之后是 48 字节尾
n_fl = head
q0 = tend + 4
fl = np.frombuffer(b[q0:q0 + n_fl * 4], dtype='<f4').astype(np.float64)
print('float 数=%d  余下到路径表=%d' % (n_fl, p_str - (q0 + n_fl * 4)))

# 逐 4 组模长
K = n_fl // 4
M = fl[:K * 4].reshape(K, 4)
nr = np.linalg.norm(M, axis=1)
good = np.abs(nr - 1) < 0.01
print('四元数候选 %d 组，模长∈[0.99,1.01] 的 %d 组' % (K, good.sum()))
print('前 5 组:', np.round(M[:5], 3).tolist())
print('末 5 组:', np.round(M[-5:], 3).tolist())
print('连续 good 前缀长度=%d' % (np.argmin(good) if not good.all() else K))
bad = np.where(~good)[0]
print('不合格组位置(前 10):', bad[:10].tolist())

# 与模型 rest 比对
js, bn = read_glb(GLB)
rest = {}
for n in js['nodes']:
    nm = n.get('name')
    if nm and nm not in rest:
        rest[nm] = np.array(n.get('rotation', [0, 0, 0, 1]), float)


def ang(a, b_):
    a = a / max(1e-12, np.linalg.norm(a)); b_ = b_ / max(1e-12, np.linalg.norm(b_))
    return float(np.degrees(2 * np.arccos(min(1.0, abs(float(np.dot(a, b_)))))))


names, nodes = dc.read_tables(b, tend)
print('\n=== 四元数表前 40 组，与模型 rest 的最近骨 ===')
for i in range(min(40, K)):
    q = M[i]
    # Unity 约定 (x,y,z,w) -> 本导出器 (x,-y,-z,w)
    qm = np.array([q[0], -q[1], -q[2], q[3]])
    best = min(((ang(qm, r), n) for n, r in rest.items()), key=lambda x: x[0])
    # 与链式索引给的名字比
    ln = names[nodes[i]].split('/')[-1] if i < len(nodes) and 0 <= nodes[i] < len(names) else '?'
    hit = '✓' if ln == best[1] else ('~' if ln in best[1] or best[1] in ln else '')
    print('  %3d 最近=%-30s %5.1f°   链名=%-30s %s' % (i, best[1][:30], best[0], ln[:30], hit))
