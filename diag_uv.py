# -*- coding: utf-8 -*-
"""diag_uv.py —— 用像素统计判定「未匹配网格 ↔ 候选贴图」的归属。

判据不是"看起来像"，而是：把网格 UV 包围盒（含实际三角形重心采样）投到候选
贴图上，统计该区域内的 alpha 有效比例与 RGB 方差。
  - 正确的主贴图：区域内 alpha 基本有效、RGB 有明显纹理变化
  - 错配的贴图：区域落在空白/纯色区（alpha≈0 或 RGB 方差≈0）
"""
import os, sys, json, struct, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bind_tex import read_glb, load_inventory, index_textures, norm_mesh, match_stem
import numpy as np
from PIL import Image

CT = {5120: ('b', 1), 5121: ('B', 1), 5122: ('h', 2), 5123: ('H', 2),
      5125: ('I', 4), 5126: ('f', 4)}
NC = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}


def acc(js, bin_, i):
    a = js['accessors'][i]
    fmt, sz = CT[a['componentType']]
    n = NC[a['type']]
    bv = js['bufferViews'][a['bufferView']]
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    stride = bv.get('byteStride') or sz * n
    out = []
    for k in range(a['count']):
        p = off + k * stride
        out.append(struct.unpack_from('<' + fmt * n, bin_, p))
    return out


def main(glb, tex_dir):
    js, bin_ = read_glb(glb)
    rows = load_inventory(tex_dir)
    tex, _ = index_textures(rows)
    # 候选池：所有带 D 的 main stem
    cands = [(s, m['D']) for s, m in tex.items() if 'D' in m and m['D'].get('role') == 'main']
    cache = {}

    def img(row):
        if row['png'] not in cache:
            im = Image.open(row['png']).convert('RGBA')
            cache[row['png']] = np.asarray(im, dtype=np.float32)
        return cache[row['png']]

    for mesh in js['meshes']:
        nm = norm_mesh(mesh.get('name', ''))
        stem, how = match_stem(nm, tex)
        if stem:
            continue
        uvs = []
        for pr in mesh['primitives']:
            ai = pr['attributes'].get('TEXCOORD_0')
            if ai is not None:
                uvs += acc(js, bin_, ai)
        if not uvs:
            print('%-44s 无UV' % nm)
            continue
        u = np.array([p[0] for p in uvs]); v = np.array([p[1] for p in uvs])
        score = []
        for s, row in cands:
            a = img(row)                       # 注意：贴图未翻转时 v 原点在左下，正好对 Unity UV
            h, w = a.shape[:2]
            uu = np.clip((u % 1.0) * (w - 1), 0, w - 1).astype(int)
            vv = np.clip((v % 1.0) * (h - 1), 0, h - 1).astype(int)
            px = a[vv, uu]
            alpha_ok = float((px[:, 3] > 8).mean())
            rgb = px[:, :3]
            std = float(rgb.std(axis=0).mean())
            score.append((alpha_ok * min(std / 24.0, 1.0), s, alpha_ok, std))
        score.sort(reverse=True)
        print('%-44s uv[%.2f,%.2f]x[%.2f,%.2f]' % (nm, u.min(), u.max(), v.min(), v.max()))
        for sc, s, ao, sd in score[:3]:
            print('    %.3f  %-48s alpha%.2f rgbstd%.1f' % (sc, s[-40:], ao, sd))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
