# -*- coding: utf-8 -*-
"""map_dense.py —— 给密集块的旋转绑定找骨名，并输出可注入的轨道

难点：密集块（第二段曲线）没有路径表，只有量化表，量化表里**没有骨名**。
线索：同一片段的绑定顺序 = 节点顺序（流区已用「t=0 姿势≈rest」验证过，
偏移 0 时 89% 的骨在 15° 以内）。所以密集块的旋转绑定就是「流区之后
继续按节点顺序排列的那批骨」。

做法：把密集组按顺序与候选节点做**单调对齐**（允许跳节点），代价用
「t=0 四元数与 rest 的角度差」，用动态规划求全局最优，再人工验收
（骨长守恒 + 姿势渲染）。
"""
import os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import decode_dense as dd
import decode_stream as ds


def qang(a, b):
    a = a / max(1e-12, np.linalg.norm(a))
    b = b / max(1e-12, np.linalg.norm(b))
    return float(np.degrees(2 * np.arccos(min(1.0, abs(float(np.dot(a, b)))))))


def map_bindings(clip, dense, rest, gap=6.0):
    """返回 [(dense_group_index, node_name, cost)]"""
    c = dd.values(dense)
    nrot = dd.rotation_layout(c)
    ns = clip['nrot']
    names = clip['names']
    groups = clip['groups']

    cand = []          # (group_index, bone_name)
    for gi in range(ns, len(groups)):
        g = groups[gi]
        if not (0 <= g < len(names)):
            continue
        nm = names[g].split('/')[-1]
        if nm in rest:
            cand.append((gi, nm))
    if not cand:
        return [], nrot

    C = np.zeros((nrot, len(cand)))
    for k in range(nrot):
        q = c[0, 4 * k:4 * k + 4].copy()
        q = np.array([q[0], -q[1], -q[2], q[3]])
        for j, (_, nm) in enumerate(cand):
            C[k, j] = qang(q, rest[nm])

    # 单调对齐 DP：D[k][j] = 前 k 个密集组对齐到前 j 个候选的最小代价
    K, J = nrot, len(cand)
    INF = 1e18
    D = np.full((K + 1, J + 1), INF)
    P = np.zeros((K + 1, J + 1), dtype=np.int8)   # 0=跳候选 1=配对
    D[0, 0] = 0
    for j in range(1, J + 1):
        D[0, j] = D[0, j - 1] + gap
        P[0, j] = 0
    for k in range(1, K + 1):
        D[k, 0] = D[k - 1, 0] + 20.0            # 组落空，重罚
        P[k, 0] = 2
        for j in range(1, J + 1):
            skip = D[k, j - 1] + gap
            take = D[k - 1, j - 1] + C[k - 1, j - 1]
            if take <= skip:
                D[k, j] = take
                P[k, j] = 1
            else:
                D[k, j] = skip
                P[k, j] = 0
    out = []
    k, j = K, J
    while k > 0:
        if P[k, j] == 1:
            out.append((k - 1, cand[j - 1][1], float(C[k - 1, j - 1])))
            k -= 1
            j -= 1
        elif P[k, j] == 0:
            j -= 1
        else:
            out.append((k - 1, None, float('nan')))
            k -= 1
    out.reverse()
    return out, nrot


def dense_tracks(clip, dense, mapping, fps=None, max_frames=600):
    V = dd.values(dense)
    rows = V.shape[0]
    fps = fps or dense['sr'] or 30.0
    times = np.arange(rows) / fps + (dense['begin'] if abs(dense['begin']) > 1e-4 else 0.0)
    step = max(1, int(np.ceil(rows / max_frames)))
    sel = np.arange(0, rows, step)
    out = []
    for k, nm, _cost in mapping:
        if nm is None:
            continue
        q = V[:, 4 * k:4 * k + 4][sel]
        n = np.linalg.norm(q, axis=1, keepdims=True)
        n[n < 1e-9] = 1.0
        q = q / n
        for i in range(1, len(q)):
            if np.dot(q[i], q[i - 1]) < 0:
                q[i] = -q[i]
        out.append({'name': nm, 'times': times[sel], 'quats': q})
    return out
