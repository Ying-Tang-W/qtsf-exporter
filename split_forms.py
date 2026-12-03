# -*- coding: utf-8 -*-
"""split_forms.py —— 把「一个 GLB 里并存的多形态外观」拆成每形态一个文件

适用：同一个英雄有多套外观（战斗/休闲、原皮/觉醒…），网格全绑同一副骨架，
导出来会互相穿插。靠网格名的「形态段」分组（如 `..._Fight_YiFu` vs `..._Plus_Clothes`）。

分组规则（数据驱动，不写死 Fight/Plus）：
  1. 把每个网格名按下划线切段
  2. 统计每一段位置上的取值分布
  3. 某个位置若出现 >= 2 种取值、且每种取值被 >= 2 个网格共享 → 该位置是「形态段」
  4. 只在 1 个网格出现的取值（如 Face / Eyes）→ 判为共用件，每个形态都带上

用法：
  python split_forms.py --glb x.glb --out-dir out/ [--prefix name]
"""
import os, sys, argparse, collections
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from retarget_anim import read_glb, write_glb


def seg(name):
    n = name.replace('_mesh', '')
    return n.split('_')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--glb', required=True)
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--prefix', default=None)
    ap.add_argument('--dry', action='store_true', help='只分析不写文件')
    a = ap.parse_args()

    js, bn = read_glb(a.glb)
    names = {i: (n.get('name') or '') for i, n in enumerate(js['nodes'])}
    meshes = [(i, names[i]) for i, n in enumerate(js['nodes']) if 'mesh' in n]
    if len(meshes) < 2:
        print('网格不足，无需拆分')
        return

    # 找形态段位置
    segs = {i: seg(nm) for i, nm in meshes}
    maxlen = max(len(s) for s in segs.values())
    # 形态段要「靠前 + 分组少」：部位名（YiFu/Hair/QunZi）也会被 >=2 个网格共享，
    # 但它们是同一套外观里的不同部件，不是形态。形态的真实特征是：
    # 取值 2~3 种、每种至少 2 个网格、且位置尽量靠前。
    best_pos, best_vals = None, None
    for pos in range(maxlen):
        vals = collections.Counter()
        for s in segs.values():
            if pos < len(s):
                vals[s[pos]] += 1
        multi = {v: c for v, c in vals.items() if c >= 2}
        if 2 <= len(multi) <= 3:
            best_pos, best_vals = pos, multi
            break          # 取最靠前的那个，不再往后找
    if best_pos is None:
        print('没找到形态段（各网格命名没有可分的公共维度），不拆分')
        for i, nm in meshes:
            print('   ', nm)
        return

    print('形态段位置 = 第 %d 段，取值: %s' % (best_pos + 1, dict(best_vals)))
    groups = collections.defaultdict(list)
    shared = []
    for i, nm in meshes:
        s = segs[i]
        v = s[best_pos] if best_pos < len(s) else ''
        if v in best_vals:
            groups[v].append(i)
        else:
            shared.append(i)
    print('共用件 %d 个: %s' % (len(shared), [names[i] for i in shared][:6]))

    os.makedirs(a.out_dir, exist_ok=True)
    base = a.prefix or os.path.splitext(os.path.basename(a.glb))[0]
    for v, idxs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        keep = set(idxs) | set(shared)
        js2 = {k: (list(v2) if isinstance(v2, list) else v2) for k, v2 in js.items()}
        # 深拷贝节点（只需改 mesh 键）
        import copy
        js2 = copy.deepcopy(js)
        for i, nm in meshes:
            if i not in keep and 'mesh' in js2['nodes'][i]:
                del js2['nodes'][i]['mesh']
        out = os.path.join(a.out_dir, '%s_%s.glb' % (base, v))
        if a.dry:
            print('  [dry] %s ← %d 个网格' % (os.path.basename(out), len(keep)))
        else:
            js2['buffers'][0]['byteLength'] = len(bn)
            write_glb(out, js2, bn)
            print('  → %s  (%d 个网格)' % (out, len(keep)))


if __name__ == '__main__':
    main()
