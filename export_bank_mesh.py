"""从一个/多个 SerializedFile 里导出指定网格为静态 GLB（T-pose/bind 姿势，无蒙皮）。

用于「网格库」类包（300100<英雄ID>00）：这些包只有 Mesh 资产，
没有 SMR 绑定、没有骨架，但 mesh 自带 bindpose，顶点即绑定姿势。

用法：
    python export_bank_mesh.py --sf <SF文件或目录> --match 19106_DaQiao --out x.glb
"""
import argparse
import json
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import t_sf
from g_glb import mesh_data
from g_glb_v4 import vtuple

CT_FLOAT = 5126
CT_UINT = 5125
CT_USHORT = 5123


class Buf:
    def __init__(self):
        self.data = bytearray()
        self.views = []
        self.accs = []

    def add_view(self, raw, target=None):
        while len(self.data) % 4:
            self.data.append(0)
        off = len(self.data)
        self.data.extend(raw)
        v = {"buffer": 0, "byteOffset": off, "byteLength": len(raw)}
        if target:
            v["target"] = target
        self.views.append(v)
        return len(self.views) - 1

    def add_acc(self, view, ctype, comp, count, mn=None, mx=None):
        a = {"bufferView": view, "componentType": ctype, "count": count, "type": comp}
        if mn is not None:
            a["min"] = mn
            a["max"] = mx
        self.accs.append(a)
        return len(self.accs) - 1


def collect(sf_path, match):
    """扫描一个 SF 文件或目录，返回匹配的 mesh 数据列表。"""
    out = []
    targets = []
    if os.path.isdir(sf_path):
        targets = [os.path.join(sf_path, f) for f in sorted(os.listdir(sf_path))
                   if f.startswith('SF_')]
    else:
        targets = [sf_path]

    for p in targets:
        try:
            sf = t_sf.load(p)
        except Exception:
            continue
        for pid, o in list(sf.objects.items()):
            if o.class_id != 43:
                continue
            try:
                m = o.parse_as_object()
            except Exception:
                continue
            name = getattr(m, 'm_Name', None) or ''
            if match and match.lower() not in name.lower():
                continue
            try:
                md = mesh_data(sf, vtuple(sf), m)
            except Exception as e:
                print('  ! 解码失败 %s: %s' % (name, e))
                continue
            if not md.get('verts'):
                continue
            out.append(md)
            print('  + %-38s 顶点%-6d 文件%s' % (name, len(md['verts']), os.path.basename(p)))
    return out


def make_checker(n=512, cells=16, a=(235, 225, 215), b=(150, 120, 110)):
    """生成 UV 校验棋盘格（PNG 编码交给后续 embed 处理，这里先返回 RGBA 像素）"""
    img = np.zeros((n, n, 4), dtype=np.uint8)
    step = max(1, n // cells)
    for y in range(n):
        for x in range(n):
            c = a if ((x // step) + (y // step)) % 2 == 0 else b
            img[y, x, :3] = c
            img[y, x, 3] = 255
    return img


def png_encode(img):
    """不依赖 PIL：用 zlib 手写最小 PNG（RGBA8）。"""
    import zlib
    h, w, _ = img.shape
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(img[y].tobytes())

    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data +
                struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
            chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


def build_glb(items, out_path, yup=False, checker=False, color=(0.80, 0.76, 0.72, 1.0),
              mat_name='19106_DaQiao_02_VeryHigh', double_sided=True):
    B = Buf()
    meshes = []
    nodes = []
    # Z-up -> Y-up：(x, y, z) -> (x, z, -y)
    def conv(P):
        if not yup:
            return P
        out = np.empty_like(P)
        out[:, 0] = P[:, 0]
        out[:, 1] = P[:, 2]
        out[:, 2] = -P[:, 1]
        return out

    # 落地对齐：把所有网格的最低点统一移到 y=0，避免导入后悬空/陷入地面
    _all = [conv(np.asarray(md['verts'], dtype='<f4')) for md in items]
    _miny = min(float(a[:, 1].min()) for a in _all) if yup else 0.0
    if yup:
        for a in _all:
            a[:, 1] -= _miny

    for md, P in zip(items, _all):
        pos_v = B.add_view(P.tobytes(), 34962)
        mn = [float(x) for x in P.min(0)]
        mx = [float(x) for x in P.max(0)]
        pos_a = B.add_acc(pos_v, CT_FLOAT, 'VEC3', len(P), mn, mx)

        attrs = {'POSITION': pos_a}
        if md.get('norms'):
            N = conv(np.asarray(md['norms'], dtype='<f4'))
            attrs['NORMAL'] = B.add_acc(B.add_view(N.tobytes(), 34962), CT_FLOAT, 'VEC3', len(N))
        if md.get('uvs'):
            T = np.asarray(md['uvs'], dtype='<f4')
            attrs['TEXCOORD_0'] = B.add_acc(B.add_view(T.tobytes(), 34962), CT_FLOAT, 'VEC2', len(T))

        I = np.asarray(md['idx'], dtype='<u4') if md.get('idx') else np.arange(len(P), dtype='<u4')
        idx_a = B.add_acc(B.add_view(I.tobytes(), 34963), CT_UINT, 'SCALAR', len(I))

        meshes.append({'name': md['name'], 'primitives': [
            {'attributes': attrs, 'indices': idx_a, 'mode': 4, 'material': 0}]})
        nodes.append({'name': md['name'], 'mesh': len(meshes) - 1})

    gltf = {
        'asset': {'version': '2.0', 'generator': 'export_bank_mesh'},
        'scene': 0,
        'scenes': [{'nodes': list(range(len(nodes)))}],
        'nodes': nodes,
        'meshes': meshes,
        'materials': [],
        'accessors': B.accs,
        'bufferViews': B.views,
        'buffers': [{'byteLength': len(B.data)}],
    }

    mat = {'name': mat_name, 'doubleSided': bool(double_sided),
           'pbrMetallicRoughness': {'baseColorFactor': list(color),
                                    'metallicFactor': 0.0, 'roughnessFactor': 0.65}}
    if checker:
        img = make_checker()
        png = png_encode(img)
        tv = B.add_view(png)
        gltf['images'] = [{'bufferView': tv, 'mimeType': 'image/png'}]
        gltf['samplers'] = [{'magFilter': 9729, 'minFilter': 9987,
                             'wrapS': 10497, 'wrapT': 10497}]
        gltf['textures'] = [{'sampler': 0, 'source': 0}]
        mat['pbrMetallicRoughness']['baseColorTexture'] = {'index': 0}
    gltf['materials'] = [mat]

    js = json.dumps(gltf, separators=(',', ':')).encode()
    while len(js) % 4:
        js += b' '
    bin_data = bytes(B.data)
    while len(bin_data) % 4:
        bin_data += b'\x00'

    total = 12 + 8 + len(js) + 8 + len(bin_data)
    with open(out_path, 'wb') as f:
        f.write(b'glTF' + struct.pack('<II', 2, total))
        f.write(struct.pack('<II', len(js), 0x4E4F534A) + js)
        f.write(struct.pack('<II', len(bin_data), 0x004E4942) + bin_data)
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sf', required=True)
    ap.add_argument('--match', default=None)
    ap.add_argument('--out', required=True)
    ap.add_argument('--yup', action='store_true', help='Z-up 转 glTF 标准 Y-up')
    ap.add_argument('--checker', action='store_true', help='内嵌棋盘格贴图（校验 UV）')
    ap.add_argument('--mat-name', default='19106_DaQiao_02_VeryHigh')
    a = ap.parse_args()

    items = collect(a.sf, a.match)
    if not items:
        print('没有匹配到网格')
        return 1
    size = build_glb(items, a.out, yup=a.yup, checker=a.checker, mat_name=a.mat_name)
    print('→ %s  %.2f MB  %d 个网格' % (a.out, size / 2**20, len(items)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
