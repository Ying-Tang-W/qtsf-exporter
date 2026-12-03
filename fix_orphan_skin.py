# -*- coding: utf-8 -*-
"""fix_orphan_skin.py —— 把「没有动画的骨」的蒙皮权重重定向到有动画的祖先

背景：布料骨（cloth01 / ThighTwist / Zhanzi05-06 等）在 AnimationClip 里没有曲线，
游戏里靠 Cloth 物理驱动。导出后它们保持静止，而相邻的身体骨在动，
两类顶点被往不同方向拉 → 蒙皮撕开 / 折叠。

做法：对每个网格的 JOINTS_0，把指向「三段动画里都没曲线」的骨的索引，
换成它祖先链上最近的「有曲线」骨。权重不变，只换索引。
代价：布料不再独立摆动，但会牢牢跟随身体，不会撕。
"""
import os, sys, json, argparse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from retarget_anim import read_glb, write_glb


def acc_read(js, bn, idx, comps, dt=None):
    a = js['accessors'][idx]
    bv = js['bufferViews'][a['bufferView']]
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    ct = a['componentType']
    t = dt or {5121: '<u1', 5123: '<u2', 5125: '<u4', 5126: '<f4'}[ct]
    return np.frombuffer(bn, dtype=t, count=a['count'] * comps, offset=off).reshape(-1, comps).copy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--glb', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()

    js, bn = read_glb(a.glb)
    nodes = js['nodes']
    names = {i: n.get('name') for i, n in enumerate(nodes)}
    par = {}
    for i, n in enumerate(nodes):
        for c in n.get('children', []):
            par[c] = i
    skins = js.get('skins') or []
    if not skins:
        raise SystemExit('没有 skin')
    skin = skins[0]
    joints = skin['joints']

    # 所有动画里出现过的旋转通道 → 视为「会动」
    moved = set()
    for an in js.get('animations', []):
        for ch in an['channels']:
            if ch['target']['path'] == 'rotation':
                moved.add(ch['target']['node'])

    # 索引 → 最近的有动画祖先（含自身）
    def resolve(ni, guard=0):
        cur = ni
        while cur is not None and guard < 64:
            if cur in moved:
                return cur
            cur = par.get(cur)
            guard += 1
        return ni

    # 伞/武器/特效类骨不参与重定向：它们天然跟着挂点骨（Prop2）走，
    # 若把它们的权重并到挂点上，特效会变成刚体整体平移，穿过伞面。
    EXCLUDE = ('Umbrella', 'Prop', 'San', 'Weapon', 'Weapon', 'Ghost', 'BJ')
    def excluded(ni):
        nm = names.get(ni) or ''
        cur, g = ni, 0
        while cur is not None and g < 64:
            if any(k in (names.get(cur) or '') for k in EXCLUDE):
                return True
            cur = par.get(cur); g += 1
        return False

    orphan = [ji for ji in joints if ji not in moved]
    print('joints=%d 有动画=%d 无动画=%d' % (len(joints), len(moved), len(orphan)))
    remap = {}
    for i, ji in enumerate(joints):
        if ji in moved or excluded(ji):
            continue
        tgt = resolve(ji)
        if tgt != ji and not excluded(tgt):
            remap[i] = joints.index(tgt) if tgt in joints else i
    print('需重定向的 joint 槽位 %d 个' % len(remap))
    if not remap:
        write_glb(a.out, js, bn)
        print('无需改动')
        return

    total_changed = 0
    for mi, m in enumerate(js['meshes']):
        for p in m['primitives']:
            at = p['attributes']
            if 'JOINTS_0' not in at:
                continue
            J = acc_read(js, bn, at['JOINTS_0'], 4)
            old = J.copy()
            for slot, newj in remap.items():
                J[J == slot] = newj
            n_ch = int((J != old).sum())
            total_changed += n_ch
            if n_ch:
                ac = js['accessors'][at['JOINTS_0']]
                bv = js['bufferViews'][ac['bufferView']]
                off = bv.get('byteOffset', 0) + ac.get('byteOffset', 0)
                b = bn if isinstance(bn, bytearray) else bytearray(bn)
                b[off:off + J.nbytes] = J.astype(J.dtype).tobytes()
                bn = b
    print('重定向的顶点槽位 %d 个' % total_changed)
    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(a.out, js, bn)
    print('→', a.out)


if __name__ == '__main__':
    main()
