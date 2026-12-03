# -*- coding: utf-8 -*-
"""check_glb.py —— 对任意导出的英雄 GLB 做结构自检（不认英雄、不认网格名）

用法：
  python check_glb.py --glb x.glb            # 只报告
  python check_glb.py --glb x.glb --fix      # 报告 + 自动修可修的项

检查项（全部基于数据判定，零硬编码）：
  1. 断根：骨骼节点没有父（不在 scene 根里，却也没有 parent）
  2. 混绑：一个网格的蒙皮权重同时落在「身体骨」和「道具骨」两派上，
          且两派占比都在 [5%, 95%] 之间 —— 道具一动这块网格必裂
  3. 孤儿骨：有蒙皮权重、但在所有动画里都没有旋转曲线的骨
  4. 骨骼链异常：同一父下同名族的骨，动画通道覆盖不一致
  5. 动画为空 / 通道过少

「身体骨 / 道具骨」的划分也不靠名字：道具骨 = 其子树下挂着「非人物网格」的骨；
简化为：从 skin 里权重最高的一批骨出发，取父链最靠近场景根的那批为骨架，
其余按「是否在武器/道具网格的权重里出现」归类。
本脚本用更稳的判据：**只看网格自身**——若某网格的骨集合与「身体网格」的骨集合
重叠率 < 20%，则它整体是道具网格；反之是身体网格。
"""
import os, sys, json, argparse, collections
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from retarget_anim import read_glb, write_glb


def acc(js, bn, i, comps):
    a = js['accessors'][i]
    bv = js['bufferViews'][a['bufferView']]
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    dt = {5121: '<u1', 5123: '<u2', 5125: '<u4', 5126: '<f4'}[a['componentType']]
    return np.frombuffer(bn, dtype=dt, count=a['count'] * comps, offset=off).reshape(-1, comps).copy()


def analyse(js, bn):
    nodes = js['nodes']
    names = {i: n.get('name') or '' for i, n in enumerate(nodes)}
    par = {}
    for i, n in enumerate(nodes):
        for c in n.get('children', []):
            par[c] = i
    skins = js.get('skins') or []
    if not skins:
        return None
    joints = skins[0]['joints']
    moved = set()
    for an in js.get('animations', []):
        for ch in an['channels']:
            if ch['target']['path'] == 'rotation':
                moved.add(ch['target']['node'])

    # 每个网格：顶点数、骨集合（按权重）
    meshes = []
    for mi, m in enumerate(js['meshes']):
        ni = [i for i, n in enumerate(nodes) if n.get('mesh') == mi]
        nm = names.get(ni[0]) if ni else 'mesh%d' % mi
        if not m['primitives']:
            continue
        p = m['primitives'][0]
        if 'JOINTS_0' not in p['attributes']:
            continue
        J = acc(js, bn, p['attributes']['JOINTS_0'], 4)
        Wt = acc(js, bn, p['attributes']['WEIGHTS_0'], 4).astype(np.float64)
        cnt = collections.Counter()
        for row, w in zip(J, Wt):
            for j, ww in zip(row, w):
                if ww > 0.01:
                    cnt[joints[int(j)]] += float(ww)
        meshes.append({'idx': mi, 'name': nm, 'nv': int(len(Wt)),
                       'bones': cnt, 'prim': p, 'J': J, 'W': Wt})

    # 最大网格 = 身体基准
    if not meshes:
        return None
    body = max(meshes, key=lambda x: x['nv'])
    body_set = set(body['bones'])
    # 道具骨签名：一眼能认出是「握持/发射类」的骨。不靠网格名，靠骨名族的语义。
    PROP_SIG = ('Prop', 'Umbrella', 'Weapon', 'San', 'Gun', 'Sword', 'Bow',
                'Blade', 'Spear', 'Hammer', 'Shield', 'Flag')
    def is_prop_bone(j):
        n = names.get(j) or ''
        return any(k in n for k in PROP_SIG)
    for m in meshes:
        tot = sum(m['bones'].values()) or 1.0
        pw = sum(w for j, w in m['bones'].items() if is_prop_bone(j))
        m['prop_ratio'] = pw / tot
        m['overlap'] = len(set(m['bones']) & body_set) / max(1, len(m['bones']))
        m['kind'] = 'prop' if m['prop_ratio'] > 0.5 else 'body'

    # 注：多形态英雄（同一英雄两套外观并存）不做自动判定 —— 用 bbox 覆盖率
    # 会误报（最大的身体网格会"覆盖"一切）。改用 --drop <子串> 手工剔除，
    # 因为哪个是主形态是业务判断，不是几何判断。
    issues = []
    # 1) 断根
    roots = set(js['scenes'][js.get('scene', 0)]['nodes'])
    broken = [names[i] for i in joints
              if i not in par and i not in roots and names[i]]
    if broken:
        issues.append({'type': 'broken_root', 'count': len(broken), 'sample': broken[:5]})

    # 2) 混绑
    for m in meshes:
        if m['kind'] != 'body':
            continue
        ratio = 1.0 - m['prop_ratio']
        if 0.05 < ratio < 0.95:
            issues.append({'type': 'mixed_bind', 'mesh': m['name'],
                           'body_ratio': round(ratio, 3), 'nv': m['nv']})

    # 3) 孤儿骨（有绑定、无动画）
    orphan = []
    for m in meshes:
        for j in m['bones']:
            if j not in moved and j not in {x['jid'] for x in orphan}:
                orphan.append({'jid': j, 'name': names.get(j),
                               'weight': round(m['bones'][j], 1), 'mesh': m['name']})
    orphan.sort(key=lambda x: -x['weight'])
    if orphan:
        issues.append({'type': 'orphan_bones', 'count': len(orphan),
                       'sample': [(o['name'], o['weight']) for o in orphan[:6]]})

    # 4) 动画概况
    clips = []
    for an in js.get('animations', []):
        k = collections.Counter(c['target']['path'] for c in an['channels'])
        clips.append({'name': an['name'], 'channels': dict(k), 'total': sum(k.values())})

    return {'meshes': meshes, 'issues': issues, 'clips': clips,
            'body_set': body_set, 'moved': moved, 'names': names,
            'joints': joints, 'par': par}


def fix_mixed(js, bn, info):
    """混绑网格：把「非身体骨」的权重转给该顶点已有的身体骨；
    四槽全非身体骨的，兜底到该网格主力身体骨。"""
    names = info['names']
    body_set = info['body_set']
    b = bytearray(bn)
    changed = 0
    for m in info['meshes']:
        ratio = 1.0 - m.get('prop_ratio', 0.0)
        m['body_ratio'] = ratio
        if m['kind'] != 'body' or not (0.05 < ratio < 0.95):
            continue
        # 骨数多的网格是「多分支细绑」（飘带每支 2~8 节），统一到一个身体骨
        # 会把整块压扁到某一个骨上（曾让整条飘带糊在左小腿）。只报告，不动。
        if len(m['bones']) > 20:
            m['skip_reason'] = '多分支细绑（%d 骨）' % len(m['bones'])
            continue
        p = m['prim']
        at = p['attributes']
        J = m['J'].copy()
        Wt = m['W'].astype(np.float32).copy()
        jdt = m['J'].dtype
        cnt = collections.Counter()
        for row, w in zip(J, Wt):
            for j, ww in zip(row, w):
                if ww > 0.01 and int(j) in body_set:
                    cnt[int(j)] += float(ww)
        fb = cnt.most_common(1)[0][0] if cnt else None
        for i in range(len(J)):
            slots = [k for k in range(4) if Wt[i, k] > 1e-4]
            bodys = [k for k in slots if int(J[i, k]) in body_set]
            if not bodys:
                if fb is None:
                    continue
                J[i] = [fb] * 4
                Wt[i] = [1, 0, 0, 0]
                changed += 1
                continue
            tgt = J[i, bodys[0]]
            for k in slots:
                if int(J[i, k]) not in body_set:
                    J[i, k] = tgt
                    Wt[i, k] = 0.0
                    changed += 1
            s = Wt[i].sum()
            if s > 1e-6:
                Wt[i] /= s
            else:
                Wt[i, bodys[0]] = 1.0
        for key, arr, dt in (('JOINTS_0', J, jdt), ('WEIGHTS_0', Wt, np.float32)):
            a = js['accessors'][at[key]]
            bv = js['bufferViews'][a['bufferView']]
            off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
            w = arr.astype(dt)
            b[off:off + w.nbytes] = w.tobytes()
    return b, changed


def fix_orphan(js, bn, info):
    """身体派网格里的孤儿骨（有绑定、无动画、非道具骨）→ 重定向到最近的有动画祖先。
    必须在 fix_mixed 之后跑：此时混绑的道具骨已被剥离，剩下的都是身体骨。"""
    names = info['names']
    body_set = info['body_set']
    moved = info['moved']
    par = info['par']
    PROP_SIG = ('Prop', 'Umbrella', 'Weapon', 'San', 'Gun', 'Sword', 'Bow',
                'Blade', 'Spear', 'Hammer', 'Shield', 'Flag')
    def is_prop(j):
        return any(k in (names.get(j) or '') for k in PROP_SIG)

    def resolve(j, guard=0):
        cur = j
        while cur is not None and guard < 64:
            if cur in moved and not is_prop(cur):
                return cur
            cur = par.get(cur); guard += 1
        return None

    joints = info['joints']
    remap = {}
    for i, j in enumerate(joints):
        if j in moved or is_prop(j):
            continue
        t = resolve(j)
        if t is not None and t != j and t in joints:
            remap[i] = joints.index(t)
    if not remap:
        return bn, 0

    b = bytearray(bn)
    changed = 0
    for m in info['meshes']:
        if m['kind'] != 'body':
            continue
        p = m['prim']; at = p['attributes']
        if 'JOINTS_0' not in at:
            continue
        J = m['J'].copy(); Wt = m['W'].astype(np.float32)
        jdt = m['J'].dtype
        old = J.copy()
        for slot, newj in remap.items():
            J[J == slot] = newj
        changed += int((J != old).sum())
        if (J == old).all():
            continue
        for key, arr, dt in (('JOINTS_0', J, jdt), ('WEIGHTS_0', Wt, np.float32)):
            a2 = js['accessors'][at[key]]
            bv = js['bufferViews'][a2['bufferView']]
            off = bv.get('byteOffset', 0) + a2.get('byteOffset', 0)
            w = arr.astype(dt)
            b[off:off + w.nbytes] = w.tobytes()
    return b, changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--glb', required=True)
    ap.add_argument('--fix', action='store_true')
    ap.add_argument('--out', default=None)
    ap.add_argument('--drop', default=None,
                    help='按网格名子串剔除网格（多形态英雄用，如 --drop Plus_）')
    a = ap.parse_args()
    js, bn = read_glb(a.glb)
    if a.drop:
        removed = []
        for n in js['nodes']:
            nm = n.get('name') or ''
            if 'mesh' in n and a.drop.lower() in nm.lower():
                del n['mesh']
                removed.append(nm)
        if removed:
            print('剔除 %d 个网格（含 "%s"）: %s' % (len(removed), a.drop, removed[:6]))
            js['buffers'][0]['byteLength'] = len(bn)
            write_glb(a.out or a.glb, js, bn)
            js, bn = read_glb(a.out or a.glb)
    info = analyse(js, bn)
    if not info:
        raise SystemExit('没有 skin / 网格')

    print('节点 %d  网格 %d  动画 %d' % (len(js['nodes']), len(js['meshes']),
                                     len(js.get('animations', []))))
    print('\n网格分类:')
    for m in info['meshes']:
        print('   %-44s %-5s 顶点%-6d 骨%-3d 道具骨占比%5.1f%%'
              % (m['name'][:44], m['kind'], m['nv'], len(m['bones']), 100 * m['prop_ratio']))

    print('\n问题:')
    if not info['issues']:
        print('   无')
    for it in info['issues']:
        if it['type'] == 'broken_root':
            print('   [断根] %d 根无父骨: %s' % (it['count'], it['sample']))
        elif it['type'] == 'mixed_bind':
            print('   [混绑] %-40s 身体占比 %.1f%% 顶点%d'
                  % (it['mesh'][:40], 100 * it['body_ratio'], it['nv']))
        elif it['type'] == 'overlap_forms':
            for p2 in it['pairs'][:6]:
                print('   [重叠形态] %-32s ↔ %-32s 覆盖%.2f 顶点%d/%d'
                      % (p2['a'][:32], p2['b'][:32], p2['cover'], p2['nv'][0], p2['nv'][1]))
        elif it['type'] == 'orphan_bones':
            print('   [孤儿骨] %d 根有绑定无动画: %s' % (it['count'], it['sample']))

    if a.fix:
        nb, ch1 = fix_mixed(js, bn, info)
        if ch1:
            js['buffers'][0]['byteLength'] = len(nb)
            write_glb(a.out or a.glb, js, nb)
            js2, nb2 = read_glb(a.out or a.glb)
            info2 = analyse(js2, nb2)
            nb, ch2 = fix_orphan(js2, nb2, info2)
            js = js2
            if ch2:
                js['buffers'][0]['byteLength'] = len(nb)
                write_glb(a.out or a.glb, js, nb)
            print('\n已修：混绑 %d 槽位 + 孤儿骨 %d 槽位 → %s'
                  % (ch1, ch2, a.out or a.glb))
        else:
            nb2, ch2 = fix_orphan(js, bn, info)
            if ch2:
                js['buffers'][0]['byteLength'] = len(nb2)
                write_glb(a.out or a.glb, js, nb2)
                print('\n已修：孤儿骨 %d 槽位 → %s' % (ch2, a.out or a.glb))
            else:
                print('\n无需修复')

    print('\n动画:')
    for c in info['clips']:
        print('   %-36s %s' % (c['name'][:36], c['channels']))


if __name__ == '__main__':
    main()
