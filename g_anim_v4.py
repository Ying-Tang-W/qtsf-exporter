# -*- coding: utf-8 -*-
"""
g_anim_v4.py —— 正确的王者动画导出（通用解，零硬编码）

关键 breakthrough（2026-11-28 验证）：
  1. AnimationClip 的 binding 数 ≠ 曲线数。712 binding → 2336 曲线，
     按 binding 顺序展开：attr=1(pos) 占 3 条、attr=2(rot) 占 4 条、attr=3(scale) 占 3 条。
     展开总数 = 2336 = 实际曲线数（完美闭合）。
  2. 每条曲线是【逐分量标量】。rot 的 4 条构成【单位四元数 xyzw】(|q|=1.0000)，
     scale 的 3 条是 [s,s,s]，pos 的 3 条是真实 xyz。
     旧导出器把每条当独立 binding 塞进 [v,0,0]，是动画全错的根因。
  3. 曲线 t=0 值与原始 Transform 的 m_LocalPosition/Rotation/Scale 完全吻合
     （误差中位 0.0000）→ 曲线是【绝对局部TRS】，必须套在原始 Transform 骨架上，
     不能套在 v4 重建朝向的骨架（那套只适合看静态骨架结构）。
  4. binding 的 path 是 CRC32(骨架路径) 哈希，用场景树反查即可映射到骨名（通用）。

用法：导出一个"动画版"GLB —— 骨架忠实还原原始 Transform 局部TRS，
      顶点仍按 OBJ 金标准（X 取负），IBM = inv(原始骨骼世界矩阵)。
"""
import os, sys, struct, json, zlib, collections
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from g_glb import (MergedScene, trs_to_mat, mat_inv, mat_mul, mat_vec,
                   identity4, to_gltf_mat, vtuple)
from g_glb_v4 import collect_parts, lo32


# ---------------------------------------------------------------- 动画解析 ---

def parse_clip(raw):
    """解析 AnimationClip，返回 {name, rate, tracks:[{path,attr,typeID,times,values}]}

    先走 hok_anim（支持 HOK 私有 legacy 段 + dense u16 位打包，这是 Come/Idleshow
    这类主体动画的唯一通路）；失败再退回标准 Unity muscle 布局的 anim_full。

    values 是重组的 TRS：pos→(N,3), rot→(N,4) quat, scale→(N,3)。"""
    try:
        return _parse_clip_hok(raw)
    except Exception:
        pass
    return _parse_clip_std(raw)


def _parse_clip_hok(raw):
    """hok_anim 结果 → 本模块的 track 结构（path 统一成 CRC32）。"""
    import hok_anim
    r = hok_anim.parse_auto(raw)
    if not r['tracks']:
        raise ValueError('hok: 无轨道')
    tracks = []
    for t in r['tracks']:
        attr = t['attr']
        if attr not in (1, 2, 3):
            continue    # euler(4)/自定义属性，glTF 无对应通道
        vals = np.asarray(t['values'], dtype=np.float32)
        if vals.ndim == 1:
            vals = vals.reshape(-1, 1)
        want = 4 if attr == 2 else 3
        if vals.shape[1] != want:
            continue
        if t.get('path_hash') is not None:
            h = int(t['path_hash'])
        elif t.get('path'):
            h = zlib.crc32(t['path'].encode('utf-8')) & 0xFFFFFFFF
        else:
            continue
        if attr == 2:
            nrm = np.linalg.norm(vals, axis=1, keepdims=True)
            nrm[nrm < 1e-8] = 1.0
            vals = vals / nrm
        tracks.append({'path': h, 'attr': attr, 'typeID': 4,
                       'times': list(t['times']), 'values': vals})
    if not tracks:
        raise ValueError('hok: 轨道维度不合法')
    return {'name': r['name'], 'rate': r.get('sample_rate') or 30, 'tracks': tracks}


def _parse_clip_std(raw):
    # 复用 anim_full 的成熟解析（闭合到 EOF）。同目录模块，无需外部路径。
    import anim_full
    info = anim_full.parse_full(raw)

    B = info['bindings']; curves = info['curves']

    def comps(b):
        if b['typeID'] == 4 and b['attr'] in (1, 2, 3):
            return {1: 3, 2: 4, 3: 3}[b['attr']]
        return 1

    # 展开 binding → 曲线区间
    spans = []
    ci = 0
    for b in B:
        n = comps(b)
        spans.append((b, list(range(ci, ci + n))))
        ci += n

    tracks = []
    for b, ids in spans:
        if b['typeID'] != 4 or b['attr'] not in (1, 2, 3):
            continue
        # 取这些分量的时间轴（用第一条有 streamed 的曲线的时间）
        times = None
        comp_vals = []
        for cid in ids:
            c = curves.get(cid)
            if c is None:
                comp_vals.append(None); continue
            if 'streamed' in c:
                pts = sorted(c['streamed'], key=lambda p: p[0])
                ct = [p[0] for p in pts]; cv = [p[1] for p in pts]
                if times is None or len(ct) > len(times):
                    times = ct
                comp_vals.append(dict(zip(ct, cv)))
            else:
                comp_vals.append(c['const'])  # 标量常量
        if times is None:
            continue
        # 按 times 对齐每条分量（常量补全程，streamed 缺失补最近值）
        # 压缩型片段常有「binding 存在但分量曲线缺失」（cv is None）：
        # 这类 binding 无法重组 TRS，整条跳过，不能让 `t in None` 把整个片段炸掉。
        if any(cv is None for cv in comp_vals):
            continue
        mat = np.zeros((len(times), len(ids)), dtype=np.float32)
        for j, cv in enumerate(comp_vals):
            if isinstance(cv, (int, float)):
                mat[:, j] = float(cv)
            else:
                last = 0.0
                for k, t in enumerate(times):
                    if t in cv:
                        last = cv[t]
                    mat[k, j] = last
        # rot 四元数归一化
        if b['attr'] == 2 and mat.shape[1] == 4:
            nrm = np.linalg.norm(mat, axis=1, keepdims=True)
            nrm[nrm < 1e-8] = 1.0
            mat = mat / nrm
        tracks.append({'path': b['path'], 'attr': b['attr'],
                       'typeID': b['typeID'], 'times': times, 'values': mat})
    return {'name': info['name'], 'rate': info.get('rate', 30), 'tracks': tracks}


def build_path_map(scene):
    """CRC32(骨架路径) -> 骨名  及  骨名 -> Transform pid。"""
    father = scene.father; tr_go = scene.tr_go; go_name = scene.go_name
    h2name = {}
    name2tr = {}
    for tr in scene.tr_pos:
        chain = []; cur = tr
        seen = set()
        while cur in father and cur not in seen:
            seen.add(cur)
            chain.append(go_name.get(tr_go.get(cur, 0), '?'))
            cur = father[cur]
        chain.append(go_name.get(tr_go.get(cur, 0), '?'))
        chain.reverse()
        nm = chain[-1]
        name2tr.setdefault(nm, tr)
        for k in range(len(chain)):
            h2name.setdefault(zlib.crc32('/'.join(chain[k:]).encode('utf-8')) & 0xFFFFFFFF, nm)
    return h2name, name2tr


# ---------------------------------------------------------------- GLB 构建 ---

class AnimGlbBuilder:
    def __init__(self):
        self.bin = bytearray()
        self.views = []
        self.accs = []

    def view(self, data):
        while len(self.bin) % 4:
            self.bin.append(0)
        off = len(self.bin)
        self.bin.extend(data)
        self.views.append({'buffer': 0, 'byteOffset': off, 'byteLength': len(data)})
        return len(self.views) - 1

    def acc(self, view, ctype, comp, count, mn=None, mx=None):
        a = {'bufferView': view, 'componentType': ctype, 'count': count, 'type': comp}
        if mn is not None: a['min'] = mn; a['max'] = mx
        self.accs.append(a)
        return len(self.accs) - 1


def export_anim_glb(scene, skeleton_nodes, anim_clips, out_path, verbose=True):
    """skeleton_nodes: 由 g_anim_skeleton 生成的节点列表（原始Transform局部TRS）
       anim_clips: [(name, clip_dict), ...]"""
    B = AnimGlbBuilder()
    h2name, name2tr = build_path_map(scene)
    # 骨名 -> 节点 index（只取骨架 TRS 节点）
    name2node = {}
    for i, nd in enumerate(skeleton_nodes):
        nm = nd.get('name')
        if nm and nm not in name2node:
            name2node[nm] = i

    animations = []
    stat = collections.Counter()
    for anim_name, clip in anim_clips:
        sams = []; chans = []
        for trk in clip['tracks']:
            nm = h2name.get(trk['path'])
            if not nm:
                stat['path_miss'] += 1; continue
            ni = name2node.get(nm)
            if ni is None:
                stat['node_miss'] += 1; continue
            tgt = {1: 'translation', 2: 'rotation', 3: 'scale'}[trk['attr']]
            times = trk['times']; vals = trk['values']
            if not times:
                continue
            tv = B.view(struct.pack('<%df' % len(times), *[float(x) for x in times]))
            tacc = B.acc(tv, 5126, 'SCALAR', len(times),
                         [float(min(times))], [float(max(times))])
            flat = [float(x) for row in vals for x in row]
            vv = B.view(struct.pack('<%df' % len(flat), *flat))
            nc = vals.shape[1]
            mn = [float(vals[:, k].min()) for k in range(nc)]
            mx = [float(vals[:, k].max()) for k in range(nc)]
            vacc = B.acc(vv, 5126, {1: 'VEC3', 2: 'VEC4', 3: 'VEC3'}[trk['attr']],
                         len(vals), mn, mx)
            sams.append({'input': tacc, 'output': vacc})
            chans.append({'sampler': len(sams) - 1,
                          'target': {'node': ni, 'path': tgt}})
            stat[tgt] += 1
        if chans:
            animations.append({'name': anim_name, 'samplers': sams, 'channels': chans})
            stat['anim_ok'] += 1

    if verbose:
        print('  动画: %d 段, 通道统计 %s' % (len(animations), dict(stat)))
    return animations, B


def write_anim_glb(nodes, meshes, skins, animations, builder, root_nodes, out_path):
    """把动画版 GLB 写出（骨架节点 + 网格 + skin + animations）。"""
    gltf = {
        'asset': {'version': '2.0', 'generator': 'qtsf-anim-exporter-v4'},
        'scene': 0, 'scenes': [{'nodes': root_nodes}],
        'nodes': nodes, 'meshes': meshes, 'skins': skins,
        'animations': animations,
        'materials': [{'name': 'default',
                       'pbrMetallicRoughness': {'baseColorFactor': [0.85, 0.85, 0.85, 1],
                                                'metallicFactor': 0, 'roughnessFactor': 0.8},
                       'doubleSided': True}],
        'accessors': builder.accs, 'bufferViews': builder.views,
        'buffers': [{'byteLength': 0}],
    }
    bin_data = bytes(builder.bin)
    gltf['buffers'][0]['byteLength'] = len(bin_data)
    js = json.dumps(gltf, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    while len(js) % 4: js += b' '
    bin_data += b'\x00' * ((4 - len(bin_data) % 4) % 4)
    total = 12 + 8 + len(js) + 8 + len(bin_data)
    with open(out_path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(js), 0x4E4F534A))
        f.write(js)
        f.write(struct.pack('<II', len(bin_data), 0x004E4942))
        f.write(bin_data)
    return os.path.getsize(out_path)
