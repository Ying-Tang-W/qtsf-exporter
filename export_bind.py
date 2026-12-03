# -*- coding: utf-8 -*-
"""export_bind.py —— 用 bind_map 解出的命名轨道注入 GLB

用法:
  python export_bind.py --anim xxx.anim.bin --glb model.glb --out out.glb [--name Idleshow]
"""
import os, sys, argparse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import bind_map as bm
from retarget_anim import read_glb, write_glb, Bin


def inject(model, anim_path, out, name=None, prefer='dense', rot_only=False,
           with_scale=False, verbose=True):
    js, bn = read_glb(model)
    rest, rest_pos = {}, {}
    for n in js['nodes']:
        nm = n.get('name')
        if nm and nm not in rest:
            rest[nm] = np.array(n.get('rotation', [0, 0, 0, 1]), float)
            rest_pos[nm] = np.array(n.get('translation', [0, 0, 0]), float)
    tracks, info = bm.build_tracks(anim_path, rest, verbose=verbose, rest_pos=rest_pos)
    name2node = {}
    for i, n in enumerate(js['nodes']):
        nm = n.get('name')
        if nm and nm not in name2node:
            name2node[nm] = i

    # 同一根骨可能同时有 rotation / translation / scale 三条轨道，
    # 所以 key 必须是 (骨名, 通道类)；同名同类的再按 dense 优先。
    order = sorted(tracks, key=lambda t: (t['src'] != prefer))
    used, skipped = {}, []
    for t in order:
        nm = t['name']
        kind = t.get('kind', 'rotation')
        if nm not in name2node:
            skipped.append(nm); continue
        if rot_only and kind != 'rotation':
            continue
        if kind == 'scale' and not with_scale:
            continue
        key = (nm, kind)
        if key in used:
            continue
        used[key] = t

    B = Bin(js, bn)
    chans, sams = [], []
    nkind = {}
    for (nm, kind), t in used.items():
        ni = name2node[nm]
        tm = np.asarray(t['times'], dtype=np.float64)
        v = np.asarray(t['values'], dtype=np.float64)
        if kind == 'rotation':
            v = np.stack([v[:, 0], -v[:, 1], -v[:, 2], v[:, 3]], 1)   # X 镜像
        # translation / scale 的 X 镜像已在 build_tracks 里完成
        ti = B.push(np.ascontiguousarray(tm, dtype=np.float32), 5126, 'SCALAR', len(tm), True)
        vi = B.push(np.ascontiguousarray(v, dtype=np.float32), 5126,
                    'VEC4' if v.shape[1] == 4 else 'VEC3', len(v))
        sams.append({'input': ti, 'output': vi})
        chans.append({'sampler': len(sams) - 1,
                      'target': {'node': ni, 'path': kind}})
        nkind[kind] = nkind.get(kind, 0) + 1
    if not chans:
        raise SystemExit('没有通道命中模型')
    clip = {'name': name or info['d']['name'], 'samplers': sams, 'channels': chans}
    js.setdefault('animations', []).append(clip)
    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(out, js, bn)
    print('  写入 %d 通道 %s（骨名未命中 %d）→ %s'
          % (len(chans), nkind, len(set(skipped)), out))
    return info, len(chans), len(skipped)


if __name__ == '__main__':
    ap_ = argparse.ArgumentParser()
    ap_.add_argument('--anim', required=True)
    ap_.add_argument('--glb', required=True)
    ap_.add_argument('--out', required=True)
    ap_.add_argument('--name', default=None)
    ap_.add_argument('--prefer', default='dense', choices=('dense', 'stream'))
    ap_.add_argument('--rot-only', action='store_true')
    ap_.add_argument('--with-scale', action='store_true')
    a = ap_.parse_args()
    inject(a.glb, a.anim, a.out, a.name, a.prefer,
           rot_only=a.rot_only, with_scale=a.with_scale)
