# -*- coding: utf-8 -*-
"""
runme.py —— QTSF 资源包解包（第一段流水线）

用法:
  python runme.py <包目录> [输出目录]

输入: 包目录内需含 <名>.db（索引）+ <名>_0.db（数据卷，大包可能还有 _1.db ... 续卷）
输出: <输出目录>/
      SF_*.bin / RS_*.bin     还原的原始文件（SF_* 是 SerializedFile，供后续导出使用）
      OBJ/                    全部网格 (含 MTL)
      TEX/                    全部贴图 PNG
      <角色名>_skeleton.glb   骨骼 + 蒙皮网格（Blender: File > Import > glTF 2.0）
      manifest.csv            总清单

依赖: ooz.dll(与本脚本同目录), zstandard, lz4, UnityPy, texture2ddecoder, PIL, numpy
"""
import os, sys, re, csv, json, struct, math, collections, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ctypes
import numpy as np

# zstd / lz4 为可选依赖：英雄包主要用 Oodle，没有这两个库也能正常跑
try:
    import zstandard as zstd
    _dz = zstd.ZstdDecompressor()
except ImportError:
    _dz = None
    print('[提示] 未安装 zstandard（pip install zstandard），zstd 压缩的记录将跳过')
try:
    import lz4.block
except ImportError:
    lz4 = None
    print('[提示] 未安装 lz4（pip install lz4），lz4 压缩的记录将跳过')

_OOZ_PATH = None
for _cand in (os.path.join(HERE, 'ooz.dll'),                       # 脚本同目录
              os.path.join(os.path.dirname(HERE), 'ooz', 'ooz.dll')):  # 上级/ooz/
    if os.path.exists(_cand):
        _OOZ_PATH = _cand
        break
if not _OOZ_PATH:
    raise RuntimeError('找不到 ooz.dll，请把它放到脚本同目录')
dll = ctypes.CDLL(_OOZ_PATH)
_ooz = dll.ooz_decompress
_ooz.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
_ooz.restype = ctypes.c_int
if _dz is None:                       # zstandard 没装就不覆盖，保持 _dz=None
    try:
        import zstandard as zstd
        _dz = zstd.ZstdDecompressor()
    except ImportError:
        pass

import t_sf
import g_glb
from g_glb import Scene, MergedScene, decode_smr, mesh_data, vtuple, pptr
from g_glb_v4 import collect_parts, export_glb_v4
from UnityPy.helpers.MeshHelper import MeshHandler


# ------------------------------------------------------------ 容器层 -------

def find_chain_start(buf, min_chain=10):
    """自动定位记录链起点：u32 自址且链能延续 min_chain 条以上"""
    best, best_n = 0x30, 0
    p = 0
    n = len(buf)
    while p + 32 <= n:
        if struct.unpack_from('<I', buf, p)[0] == p:
            q, cnt = p, 0
            while q + 32 <= n and struct.unpack_from('<I', buf, q)[0] == q:
                t = struct.unpack_from('<I', buf, q + 8)[0]
                if t < 36 or q + t > n:
                    break
                q += t
                cnt += 1
                if cnt > best_n:
                    best, best_n = p, cnt
            p += 4
        else:
            p += 4
    if best_n < min_chain:
        raise RuntimeError('未找到记录链（找 %d 条）' % best_n)
    return best, best_n


def walk(buf, start):
    recs, p = [], start
    n = len(buf)
    while p + 32 <= n and buf[p:p + 4] == struct.pack('<I', p):
        t = struct.unpack_from('<I', buf, p + 8)[0]
        if t < 36 or p + t > n:
            break
        recs.append({'off': p, 'total': t,
                     'plen': struct.unpack_from('<I', buf, p + 0x18)[0],
                     'usize': struct.unpack_from('<I', buf, p + 0x1C)[0]})
        p += t
    return recs


def decode(dat, r):
    p, plen, us = r['off'], r['plen'], r['usize']
    pay = dat[p + 32:p + 32 + plen]
    if len(pay) >= 5 and (pay[0] & 0xF) == 0xC:            # Oodle (Kraken/Leviathan...)
        for tail in (4, 5, 0):
            src = pay[:plen - tail] if tail else pay
            buf = ctypes.create_string_buffer(us + 256)
            if _ooz(src, len(src), buf, us) == us:
                return buf.raw[:us]
        return None
    if pay[:4] == b'\x28\xb5\x2f\xfd':                      # zstd
        if _dz is None:
            return None
        for tail in (4, 0):
            try:
                d = _dz.decompress(pay[:plen - tail] if tail else pay,
                                   max_output_size=us)
                if len(d) == us:
                    return d
            except Exception:
                pass
        return None
    if lz4 is None:
        if plen >= us:
            return pay[:us]
        return None
    for tail in (4, 0):                                     # LZ4
        try:
            d = lz4.block.decompress(pay[:plen - tail] if tail else pay,
                                     uncompressed_size=us)
            if len(d) == us:
                return d
        except Exception:
            pass
    if plen >= us:
        return pay[:us]
    return None


VER_RE = re.compile(rb'\d+\.\d+\.\d+[fabcp]\d+')


def is_sf_blob(d):
    return d is not None and len(d) > 0x40 and bool(VER_RE.match(d[0x30:0x40]))


def sf_file_size(d):
    try:
        return struct.unpack_from('>q', d, 0x18)[0]
    except Exception:
        return 0


# ------------------------------------------------------------ 导出层 -------

def write_obj(path, mesh, h):
    name = (mesh.m_Name or 'mesh').replace(' ', '_')
    L = ['# %s' % name, 'o %s' % name]
    for v in h.m_Vertices:
        L.append('v %.6f %.6f %.6f' % (-v[0], v[1], v[2]))
    have_n = bool(h.m_Normals)
    if have_n:
        for n in h.m_Normals:
            L.append('vn %.6f %.6f %.6f' % (-n[0], n[1], n[2]))
    have_t = bool(h.m_UV0)
    if have_t:
        for t in h.m_UV0:
            L.append('vt %.6f %.6f' % (t[0], t[1]))
    idx = h.m_IndexBuffer or []
    subs = mesh.m_SubMeshes or []
    if subs:
        for si, sm in enumerate(subs):
            first = sm.firstByte // 2 if h.m_Use16BitIndices else sm.firstByte // 4
            cnt = sm.indexCount
            L.append('g sub%d' % si)
            for i in range(first, min(first + cnt, len(idx)) - 2, 3):
                a, b, c = idx[i] + 1, idx[i + 1] + 1, idx[i + 2] + 1
                if have_n and have_t:
                    L.append('f %d/%d/%d %d/%d/%d %d/%d/%d' % (a, a, a, b, b, b, c, c, c))
                elif have_n:
                    L.append('f %d//%d %d//%d %d//%d' % (a, a, b, b, c, c))
                elif have_t:
                    L.append('f %d/%d %d/%d %d/%d' % (a, a, b, b, c, c))
                else:
                    L.append('f %d %d %d' % (a, b, c))
    else:
        for i in range(0, len(idx) - 2, 3):
            L.append('f %d %d %d' % (idx[i] + 1, idx[i + 1] + 1, idx[i + 2] + 1))
    open(path, 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')


def infer_px(size):
    blocks = size // 16
    side = int(math.floor(math.sqrt(blocks)))
    hi = side * 6
    for s in range(hi, hi - 6, -1):
        if s > 0 and (s & (s - 1)) == 0:
            return s
    return hi


def export_all(pkg_dir, out_dir):
    pkg_dir = os.path.abspath(pkg_dir)
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    for sub in ('OBJ', 'TEX', 'rebuild'):
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)

    # 找 *.db 对
    idx_path = dat_path = None
    pkg_name = os.path.basename(pkg_dir)
    for f in os.listdir(pkg_dir):
        if f.endswith('.db') and not f.endswith('_0.db'):
            idx_path = os.path.join(pkg_dir, f)
            pkg_name = f[:-3]
            cand = os.path.join(pkg_dir, f[:-3] + '_0.db')
            if os.path.exists(cand):
                dat_path = cand
    if not dat_path:
        for f in os.listdir(pkg_dir):
            if f.endswith('_0.db'):
                dat_path = os.path.join(pkg_dir, f)
    if not dat_path:
        raise RuntimeError('找不到 <名>.db + <名>_0.db')

    # 多卷支持：一个包可以拆成 <名>_0.db / _1.db / _2.db…，它们是同一数据流的续块。
    # 旧实现只认 _0.db，会把后面几卷的内容整段丢掉（例如包 1 的 _1.db 有 312MB）。
    vols = []
    stem = os.path.basename(dat_path)[:-len('_0.db')] if dat_path.endswith('_0.db') else None
    if stem:
        for f in os.listdir(pkg_dir):
            m = re.fullmatch(re.escape(stem) + r'_(\d+)\.db', f)
            if m:
                vols.append((int(m.group(1)), os.path.join(pkg_dir, f)))
        vols = [p for _, p in sorted(vols)]
    if not vols:
        vols = [dat_path]
    print('索引:', idx_path)
    print('数据卷:', dat_path + ('  (+%d 续卷)' % (len(vols) - 1) if len(vols) > 1 else ''))

    # 1) 索引 → 文件尺寸列表
    from qtsf_index import parse_index
    files, others = parse_index(idx_path)
    sizes = [f['size'] for f in files]
    print('索引文件记录 %d / 合计 %d 字节' % (len(sizes), sum(sizes)))

    # 2) 数据卷解码
    if len(vols) > 1:
        dat = b''.join(open(v, 'rb').read() for v in vols)
    else:
        dat = open(vols[0], 'rb').read()
    try:
        start, nrec = find_chain_start(dat)
    except RuntimeError:
        start, nrec = find_chain_start(dat, 2)   # 小包可能只有1-2条记录
        print('降级: 短记录链模式')
    recs = walk(dat, start)
    print('记录链起点 %#x，%d 条记录' % (start, nrec))
    dec = [decode(dat, r) for r in recs]
    print('解码成功 %d / %d' % (sum(1 for d in dec if d is not None), len(recs)))

    # 3) 重建：SF 组（自带 fileSize 精确切割）+ 其余贪心对齐
    sfs = []
    i, used = 0, [False] * len(recs)
    while i < len(recs):
        d = dec[i]
        if is_sf_blob(d):
            fsz = sf_file_size(d)
            if 0 < fsz < 200_000_000:
                j, tot = i, 0
                while j < len(recs) and tot < fsz and dec[j] is not None:
                    tot += len(dec[j])
                    j += 1
                    if tot >= fsz:
                        break
                if tot == fsz:
                    sfs.append((i, j, b''.join(dec[i:j])))
                    for k in range(i, j):
                        used[k] = True
                    i = j
                    continue
        i += 1
    print('SerializedFile 组 %d' % len(sfs))
    sf_sizes = collections.Counter(fsz for _, _, dd in sfs
                                   for fsz in [sf_file_size(dd)])
    tmp = collections.Counter(sf_sizes)
    todo = []
    for s in sizes:
        if tmp[s] > 0:
            tmp[s] -= 1
        else:
            todo.append(s)
    free = [k for k in range(len(recs)) if not used[k]]
    raws = []
    cur = coff = 0
    free = [k for k in free if dec[k] is not None]   # 跳过解码失败的记录
    for s in todo:
        parts, acc = [], 0
        while acc < s and cur < len(free):
            d = dec[free[cur]]
            take = min(len(d) - coff, s - acc)
            parts.append(d[coff:coff + take])
            acc += take
            coff += take
            if coff >= len(d):
                cur += 1
                coff = 0
        raws.append(b''.join(parts))
    print('裸文件 %d 个' % len(raws))

    for n, (a, b, blob) in enumerate(sfs):
        open(os.path.join(out_dir, 'rebuild', 'SF_%03d_%d.bin' % (n, len(blob))),
             'wb').write(blob)
    for n, blob in enumerate(raws):
        open(os.path.join(out_dir, 'rebuild', 'RS_%03d_%d.bin' % (n, len(blob))),
             'wb').write(blob)

    # 4) 解析全部 SF
    all_sf = []
    for a, b, blob in sfs:
        tmpf = os.path.join(out_dir, 'rebuild')
        pass
    sf_objs = []
    for n, (a, b, blob) in enumerate(sfs):
        p = os.path.join(out_dir, 'rebuild', 'SF_%03d_%d.bin' % (n, len(blob)))
        try:
            sf_objs.append(t_sf.load(p))
        except Exception as e:
            print('  SF load fail #%d: %s' % (n, e))

    # 5) 网格 → OBJ；贴图 → PNG；动画/材质统计
    obj_dir = os.path.join(out_dir, 'OBJ')
    tex_dir = os.path.join(out_dir, 'TEX')
    mesh_list, tex_list = [], []
    import texture2ddecoder
    from PIL import Image
    for sf in sf_objs:
        ver = vtuple(sf)
        for pid, o in sf.objects.items():
            if o.class_id == 43:
                try:
                    m = o.parse_as_object()
                    h = MeshHandler(m, version=ver, endianess=sf.header.endian)
                    h.process()
                    if not h.m_Vertices:
                        continue
                    tag = '%s_%x' % (os.path.basename(sf.name)[:-4], pid & 0xFFFFFFFF)
                    outp = os.path.join(obj_dir, tag + '.obj')
                    write_obj(outp, m, h)
                    mesh_list.append({'file': sf.name, 'name': m.m_Name,
                                      'obj': tag + '.obj',
                                      'verts': len(h.m_Vertices),
                                      'tris': len(h.m_IndexBuffer or []) // 3})
                except Exception:
                    pass
            elif o.class_id == 28:
                try:
                    t = o.parse_as_object()
                    img = t.image
                    if img is None:
                        continue
                    nm = ((t.m_Name or 'tex_%x' % (pid & 0xFFFFFFFF))
                          .replace('/', '_'))
                    outp = os.path.join(tex_dir, nm + '.png')
                    k = 1
                    base = nm
                    while os.path.exists(outp):
                        nm = '%s_%d' % (base, k)
                        k += 1
                        outp = os.path.join(tex_dir, nm + '.png')
                    img = img.transpose(Image.FLIP_TOP_BOTTOM)  # Unity 贴图上下颠倒，翻转存正
                    img.save(outp)
                    tex_list.append({'file': sf.name, 'name': base,
                                     'png': nm + '.png',
                                     'w': img.width, 'h': img.height})
                except Exception:
                    pass
    # 6) 裸数据块也尝试解 ASTC 贴图
    for n, blob in enumerate(raws):
        if len(blob) % 16 or len(blob) < 256:
            continue
        px = infer_px(len(blob))
        try:
            raw = texture2ddecoder.decode_astc(blob, px, px, 6, 6)
            arr = np.frombuffer(raw, dtype=np.uint8).reshape(px, px, 4)
            img = Image.fromarray(arr[:, :, [2, 1, 0, 3]], 'RGBA')
            img = img.transpose(Image.FLIP_TOP_BOTTOM)  # Unity 贴图上下颠倒，翻转存正
            img.save(os.path.join(tex_dir, 'raw_%03d_%dpx.png' % (n, px)))
            tex_list.append({'file': 'raw_%03d' % n, 'name': '', 'png':
                             'raw_%03d_%dpx.png' % (n, px), 'w': px, 'h': px})
        except Exception:
            pass
    print('OBJ %d 个, PNG %d 张' % (len(mesh_list), len(tex_list)))

    # 7) 骨骼 + 蒙皮 GLB
    scene_sf = None
    best = 0
    for sf in sf_objs:
        n4 = sum(1 for o in sf.objects.values() if o.class_id == 4)
        if n4 > best:
            best, scene_sf = n4, sf
    if scene_sf and best > 20:
        try:
            # v4：按 OBJ 装配原则重建。顶点原样不乘 transform；
            # path_id 低32位匹配避免符号问题丢件；骨骼不过滤以保持 bindpose 行序。
            scene = MergedScene(scene_sf, sf_objs)
            skinned, static = collect_parts(sf_objs, scene)
            export_glb_v4(scene, skinned, static,
                          os.path.join(out_dir, pkg_name + '_skeleton.glb'))
        except Exception:
            traceback.print_exc()

    # 8) manifest
    with open(os.path.join(out_dir, 'manifest.csv'), 'w', encoding='utf-8',
              newline='') as f:
        w = csv.writer(f)
        w.writerow(['kind', 'name', 'detail1', 'detail2', 'detail3'])
        for m in mesh_list:
            w.writerow(['mesh', m['name'], m['obj'], m['verts'], m['tris']])
        for t in tex_list:
            w.writerow(['tex', t['name'], t['png'], t['w'], t['h']])
        for n, (a, b, blob) in enumerate(sfs):
            w.writerow(['SF', 'SF_%03d_%d.bin' % (n, len(blob)), len(blob), '', ''])
        for n, blob in enumerate(raws):
            w.writerow(['raw', 'RS_%03d_%d.bin' % (n, len(blob)), len(blob), '', ''])
    print('完成 →', out_dir)


def reg_of(sf_objs):
    """mesh path_id -> bindpose 数量"""
    r = {}
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id == 43:
                try:
                    mo = o.parse_as_object()
                    r[pid] = len(mo.m_BindPose or [])
                except Exception:
                    pass
    return r


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('用法: python runme.py <包目录> [输出目录]')
    pkg = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else None
    export_all(pkg, out or os.path.join(HERE, 'export_' + os.path.basename(os.path.abspath(pkg))))
