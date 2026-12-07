# -*- coding: utf-8 -*-
"""
g_glb_v4.py —— 按 OBJ 导出路径的装配原则重建 GLB

金标准：runme.py::write_obj 直接把 MeshHandler.m_Vertices 原样写出（X 取负），
没有任何 transform / bindpose 运算，人物天然拼好且坐标自洽。
说明原始 mesh 顶点已经处在同一个「人体空间」。

因此本导出器：
  1. 顶点 = h.m_Vertices，X 取负（与 OBJ 完全一致），mesh 节点单位阵，绝不乘 M_go。
  2. 骨骼世界矩阵 = inv(Unity m_BindPose)（已验证画出来是清晰 Biped 人形）；
     层级取场景树 Bip001 父子链，局部矩阵 = inv(W父)·W子。
  3. PPtr path_id 一律用低 32 位匹配（signed/unsigned 解释不一致是缺 65 件的根因）。
  4. bindpose 行序不过滤，SMR 骨骼数组完整保留，避免行错位。
  5. 无 SMR 引用的 mesh（场景/特效）作为静态网格原样导出，与 OBJ 行为一致。
"""
import os, sys, json, struct, collections
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from g_glb import (Scene, MergedScene, decode_smr, mesh_data, vtuple, pptr,
                   mat_inv, mat_mul, mat_vec, identity4, mirror_ibm,
                   to_gltf_mat, GlbBuilder)

try:
    import qts_skin_weights as QSW
except Exception:                                    # 模块缺失时降级
    QSW = None


def _build_hash_map(scene):
    """CRC32(骨骼路径) -> 骨名，用于把 m_BoneNameHashes 的局部索引翻成骨名。

    与 diag_anim_owner.build_hash_map 同构；这里自包含，避免额外依赖。
    """
    import zlib
    if scene is None:
        return {}
    father = getattr(scene, 'father', {})
    tr_go = getattr(scene, 'tr_go', {})
    go_name = getattr(scene, 'go_name', {})
    tr_pos = getattr(scene, 'tr_pos', {})
    hm = {}
    for tr in tr_pos.keys():
        chain, cur, seen = [], tr, set()
        while cur in father and cur not in seen:
            seen.add(cur)
            chain.append(go_name.get(tr_go.get(cur, 0), '?'))
            cur = father[cur]
        chain.append(go_name.get(tr_go.get(cur, 0), '?'))
        chain.reverse()
        for k in range(len(chain)):
            h = zlib.crc32('/'.join(chain[k:]).encode('utf-8')) & 0xFFFFFFFF
            hm.setdefault(h, []).append((k, '/'.join(chain)))
    return hm


def lo32(x):
    return x & 0xFFFFFFFF


# 部件顶点偏移。用户指出硬编码偏移不通用（换英雄就失效），应完整解决 DB 格式。
# 默认留空，不硬编码；如临时需要可在外部按需注入。
VERTEX_OFFSET = {}


def offset_for(name):
    for key, off in VERTEX_OFFSET.items():
        if key.lower() in (name or '').lower():
            return off
    return (0.0, 0.0, 0.0)


class Lo32Registry(dict):
    """让 decode_smr 的 {mesh path_id: bindpose 数} 校验用低32位查询。"""

    def get(self, k, default=None):
        return super().get(lo32(k), default)

    def __contains__(self, k):
        return super().__contains__(lo32(k))

    def __getitem__(self, k):
        return super().__getitem__(lo32(k))


# ---------------------------------------------------------------- 装配 -------

def build_place_maps(sf_objs, scene):
    """全局「网格 → GameObject → Transform」映射。

    渲染器（MeshRenderer 23 / SkinnedMeshRenderer 137）的 typetree 在部分包里读不了
    （西施：Expected 204 read 144），而 m_Mesh 的字节偏移随类与版本变化
    （实测 23 在 +20，137 在 +192/+228）。所以不猜偏移：
      · m_GameObject 恒为第一个字段，pathID 在 +4；
      · 网格 pathID 用「原始字节里扫已知 mesh 集合」命中。
    网格本体常独占一个 SerializedFile（西施 SF_087 里 GO=0，渲染器在 SF_055），
    所以必须全包范围收集。
    """
    mesh_pids = set()
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id == 43:
                mesh_pids.add(pid)
    mesh2go = {}
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id not in (23, 137):
                continue
            try:
                b = o.get_raw_data()
            except Exception:
                continue
            if len(b) < 12:
                continue
            go = struct.unpack_from('<q', b, 4)[0]
            if not go:
                continue
            for off in range(12, len(b) - 7, 4):
                v = struct.unpack_from('<q', b, off)[0]
                if v in mesh_pids:
                    mesh2go.setdefault(v, go)
    go2tr = {}
    for tr, gid in scene.tr_go.items():
        if gid:
            go2tr.setdefault(gid, tr)
    return mesh2go, go2tr


def static_world_matrix(mesh_pid, mesh2go, go2tr, scene):
    """返回静态件的世界矩阵（g_glb 行主序 16 列表），拿不到返回 None。"""
    go = mesh2go.get(mesh_pid)
    if not go:
        return None
    tr = go2tr.get(go)
    if not tr or tr not in scene.tr_pos:
        return None
    return scene.world_of_chain(tr)


def _find_mesh_anywhere(sf_objs, path_id, cache={}):
    """跨 SF 按 pathID 兜底找网格。

    SMR 的 `m_Mesh` 是个 PPtr，fileID 在展示包里会是个**很大的数**（实测 64），
    远超包内 SF 数量 —— 意思是「不是本文件的对象」。王者包的 PPtr 外部引用又是坏的
    （m_External.pathName 空串，无法按 fileID 定位文件），所以没法老老实实顺着
    fileID 找过去。

    可行的替代：所有 SF 已经在内存里了，直接在**全部对象**里按 pathID 搜。同一份内容
    在不同 SF 里 pathID 相同（导出时按内容派生），所以能自然撞上。

    带进程内缓存：同一次运行里大量 SMR 共享少数几个 mesh，不缓存会退化成 O(SMR × 对象数)。
    """
    key = (id(sf_objs), path_id)
    if key in cache:
        return cache[key]
    res = None
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id == 43 and pid == path_id:
                res = (sf, pid)
                break
        if res:
            break
    cache[key] = res
    return res


def collect_parts(sf_objs, verbose=True, scene=None):
    """返回 (skinned_parts, static_parts)。
    skinned: {name, data, bone_pids(lo32), mesh_key}
    static : {name, data}  —— 无 SMR 引用的 mesh（场景/特效），原样导出
    """
    mesh_reg = {}                       # lo32 mesh pid -> (sf, real pid)
    bp_count = {}
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id == 43:
                mesh_reg.setdefault(lo32(pid), (sf, pid))
                try:
                    bp_count[lo32(pid)] = len(o.parse_as_object().m_BindPose or [])
                except Exception:
                    bp_count[lo32(pid)] = 0

    regx = Lo32Registry(bp_count)
    skinned, used = [], set()
    seen_mesh = set()   # 按 mesh 去重：同一 mesh 被多个 SMR 引用时，骨骼/bindpose 完全一致
                        # （已验证 16 组重复全部 bone数组种类=1、bindpose种类=1），
                        # 不去重会让同一部件画 3~9 次，就是用户看到的"一堆重叠模型/两只水母"。
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id != 137:
                continue
            raw = o.get_raw_data()
            d = decode_smr(raw, mesh_registry=regx)
            if not d:
                continue
            mkey = lo32(d['mesh'][1])
            if mkey in seen_mesh:
                continue
            hit = mesh_reg.get(mkey)
            if not hit:
                # SMR 的 mesh 指针带一个跨文件的 fileID（实测可达 64，远超本包 SF 数），
                # 说明它指向的是「别处的同名网格」。这里不退让成跳过，而是在**全部已加载
                # SF** 里按 pathID 再兜一遍：王者包里同一个 pathID 经常在多份 SF 里都存在
                # （导出时按内容派生的稳定 ID），跨文件引用就是靠这个「撞」上的。
                hit = _find_mesh_anywhere(sf_objs, d['mesh'][1])
            if not hit:
                continue
            msf, mpid = hit
            try:
                md = mesh_data(msf, vtuple(msf), msf.objects[mpid].parse_as_object())
            except Exception:
                continue
            bone_pids = [lo32(bp[1]) for bp in d['bones']]
            seen_mesh.add(mkey)
            skinned.append({'name': md['name'], 'data': md,
                            'bone_pids': bone_pids, 'mesh_key': mkey})
            used.add((id(msf), mpid))

    static = []
    if scene is None:
        _main = max(sf_objs, key=lambda s: sum(1 for o in s.objects.values()
                                               if o.class_id == 4))
        scene = MergedScene(_main, sf_objs)
    _m2g, _g2t = build_place_maps(sf_objs, scene)
    for sf in sf_objs:
        for pid, o in sf.objects.items():
            if o.class_id != 43:
                continue
            if (id(sf), pid) in used:
                continue
            try:
                md = mesh_data(sf, vtuple(sf), o.parse_as_object())
            except Exception:
                continue
            ent = {'name': md['name'], 'data': md}
            # 静态件没有 SMR，摆位只能从 MeshRenderer → GameObject → Transform 链拿。
            # 不拿的话全部堆在原点（西施四个部件揉成一个球就是这条）。
            wm = static_world_matrix(pid, _m2g, _g2t, scene)
            if wm is not None:
                ent['matrix'] = wm
            static.append(ent)

    if verbose:
        print('  装配：SMR 蒙皮部件 %d，静态网格 %d，合计 %d'
              % (len(skinned), len(static), len(skinned) + len(static)))
    return skinned, static


def build_bones(skinned, scene, verbose=True, return_meta=False):
    """全局骨骼表：lo32(pid) -> {world, name, father(lo32)}；world = inv(bindpose)。

    关键：同一骨骼在不同部件里 bindpose 坐标系可能不同（Y-up 与 Z-up 混杂，
    即部分模型"脸贴地面"的来源）。顶点数据统一是 Y-up（与 OBJ 一致），
    所以骨骼必须取 Y-up 版本的 bindpose，不能取"第一个遇到的"。
    """
    tr_by_lo = {lo32(t): t for t in scene.tr_pos}

    # 1) 判定每个部件的坐标系：用 Bip001 Head 的 bindpose 世界位置，
    #    Y-up 时 head.y≈1.7/|z|≈0.07；Z-up 时 head.z≈1.7/|y|≈0.07。
    part_axis = {}
    for p in skinned:
        # 判定该部件的 bindpose 坐标系（Y-up / Z-up）。
        # 旧做法靠找 'Bip001 Head' 这个骨名，遇到 Bip_001_Head / 换皮命名就失效。
        # 改为数据驱动：站立的人形骨架在「竖直轴」上的跨度远大于另一轴，
        # 比较整副骨架的 Y 跨度与 Z 跨度即可，不需要知道任何骨名。
        axis = 'unknown'
        bps = p['data']['bindpose']
        ys, zs = [], []
        for i in range(min(len(p['bone_pids']), len(bps))):
            iv = mat_inv(bps[i])
            if not iv:
                continue
            t = mat_vec(iv, (0, 0, 0))
            ys.append(t[1])
            zs.append(t[2])
        if len(ys) >= 4:
            axis = 'Y-up' if (max(ys) - min(ys)) >= (max(zs) - min(zs)) else 'Z-up'
        part_axis[id(p)] = axis
        part_axis[id(p)] = axis

    # 2) 每个骨骼收集所有候选，Y-up 部件的候选优先；
    #    再用"多数位置聚类"剔除离散值（特效部件的极端坐标）。
    cands = collections.defaultdict(list)
    for p in skinned:
        bps = p['data']['bindpose']
        prefer = 1 if part_axis.get(id(p)) == 'Y-up' else 0
        for i, key in enumerate(p['bone_pids']):
            if i >= len(bps):
                break
            W = mat_inv(bps[i])
            if W is None:
                continue
            cands[key].append((prefer, W))

    bones = {}
    for key, lst in cands.items():
        best_prefer = max(x[0] for x in lst)
        pool = [x[1] for x in lst if x[0] == best_prefer]
        # 平移聚类：选与中位数最接近的那个（避免极端离散值）
        ts = np.array([[w[3], w[7], w[11]] for w in pool])
        med = np.median(ts, axis=0)
        dist = np.linalg.norm(ts - med, axis=1)
        W = pool[int(dist.argmin())]

        tp = tr_by_lo.get(key)
        if tp is not None:
            nm = scene.name_of_tr(tp)
            f = scene.father.get(tp, 0)
            flo = lo32(f) if f else 0
        else:
            nm = 'bone_%08x' % key
            flo = 0
        bones[key] = {'world': W, 'name': nm, 'father': flo}

    # 补全场景树里有、但没有任何 bindpose 引用的 Bip001 骨（典型：Forearm/根Bip001）。
    # 这些骨虽不直接蒙皮，却是袖子骨/手指骨的父——缺失会让子骨变根骨，
    # Blender 用默认 +Y 画成朝上的锥。位置用其子骨世界坐标的中位近似。
    name_to_key = {b['name']: k for k, b in bones.items()}
    for tp in scene.tr_pos:
        nm = scene.name_of_tr(tp) or ''
        if not nm.startswith('Bip001') or nm in name_to_key:
            continue
        key = lo32(tp)
        if key in bones:
            continue
        f = scene.father.get(tp, 0)
        flo = lo32(f) if f else 0
        child_keys = [lo32(c) for c in scene.tr_pos
                      if scene.father.get(c, 0) == tp and lo32(c) in bones]
        pos = None
        if child_keys:
            pts = np.array([[bones[ck]['world'][3], bones[ck]['world'][7],
                             bones[ck]['world'][11]] for ck in child_keys])
            pos = np.median(pts, axis=0)
        else:
            fk = lo32(f) if f else 0
            if fk in bones:
                pos = np.array([bones[fk]['world'][3], bones[fk]['world'][7],
                                bones[fk]['world'][11]])
        if pos is None:
            continue
        W = [0.0] * 16
        W[0] = W[5] = W[10] = W[15] = 1.0
        W[3], W[7], W[11] = float(pos[0]), float(pos[1]), float(pos[2])
        bones[key] = {'world': W, 'name': nm, 'father': flo}
        name_to_key[nm] = key
        if verbose:
            print('  补全 Bip001 骨: %s' % nm)

    # ---- 父链传播：统一 Z-up 骨骼链坐标系 ----
    # 现象：同一骨架里，父骨(如 Pelvis/UpperArm)是 Y-up(y≈1.1, z≈0)，
    #       子骨链(裙摆 Qunzi2/QunBai2)却是 Z-up(y≈0, z≈1.2)。
    #       这些子骨只被 Z-up 部件引用，没被多数投票纠正，导致：
    #         a) 裙摆顶点旋转到 Y-up 后，骨骼仍在 Z-up -> 网格与骨骼错位/悬空；
    #         b) 袖子骨等挂在这些骨上的子骨变根骨 -> 朝上的锥。
    # 修法：若父 Y-up、子 Z-up，则对子骨整条子树应用 (x,y,z)->(x,z,-y)。
    children_of = collections.defaultdict(list)
    for k, b in bones.items():
        f = b['father']
        if f in bones:
            children_of[f].append(k)

    def _subtree(k, out):
        out.append(k)
        for c in children_of[k]:
            _subtree(c, out)

    z_roots = []
    for k, b in bones.items():
        f = b['father']
        if f not in bones:
            continue
        Wp, Wc = bones[f]['world'], b['world']
        py, pz = Wp[7], Wp[11]
        cy, cz = Wc[7], Wc[11]
        # 父 Y-up（高度在 y）且子 Z-up（高度在 z）
        if py > 0.7 and abs(pz) < abs(py) * 0.5 and abs(cz) > abs(cy) + 0.15 and cy < 0.8:
            z_roots.append(k)
    rotated_keys = set()
    for k in z_roots:
        if k in rotated_keys:
            continue
        sub = []
        _subtree(k, sub)
        for sk_ in sub:
            if sk_ in rotated_keys:
                continue
            rotated_keys.add(sk_)
            W = bones[sk_]['world']
            tx, ty, tz = W[3], W[7], W[11]
            W[3], W[7], W[11] = -tx, tz, -ty   # (x,y,z)->(x,z,-y)，X 镜像
    if verbose and rotated_keys:
        print('  父链传播修正 Z-up 骨: %d' % len(rotated_keys))

    if verbose:
        bip = sum(1 for b in bones.values() if b['name'].startswith('Bip001'))
        print('  全局骨骼 %d（其中 Bip001 %d，场景树外 %d）'
              % (len(bones), bip, sum(1 for b in bones.values()
                                      if b['name'].startswith('bone_%08x'))))
        n_yup = sum(1 for v in part_axis.values() if v == 'Y-up')
        n_zup = sum(1 for v in part_axis.values() if v == 'Z-up')
        print('  部件坐标系: Y-up %d, Z-up %d, 无头骨 %d' %
              (n_yup, n_zup, len(part_axis) - n_yup - n_zup))
    if return_meta:
        return bones, rotated_keys
    return bones


def human_component(bones):
    """按 father 连通分量分组，返回 Bip001 最多的那一组（人形骨架）及其余。"""
    parent = {k: k for k in bones}
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
    for k, b in bones.items():
        f = b['father']
        if f in bones:
            union(k, f)
    comps = collections.defaultdict(list)
    for k in bones:
        comps[find(k)].append(k)
    # 人形分量 = Bip001 数量最多的那个
    hero = max(comps.values(),
               key=lambda ms: sum(1 for k in ms if bones[k]['name'].startswith('Bip001')))
    hero_set = set(hero)
    return hero_set, bones.keys() - hero_set


def split_human(skinned, bones, verbose=True):
    """筛出人体部件 & 人形骨骼。

    关键修正（用户反馈手指骨消失/裙摆被拉飞）：
      - 不能用"连通分量"定义人形：手/手指骨在场景树里是另一棵子树，
        father 链断开 → 32 根 Bip001 手指被误判为特效而剔除。
      - 人形骨 = 全部 Bip001 + 所有"人体部件"引用的骨。
      - 绝不做骨骼重映射：部件 bone_pids 原样保留，否则根骨会被映射到
        最近的人形骨，导致"8面体强行连过去拉得特别远"。
      - 识别人体部件：骨骼里含 Bip001，或名字是人体部位关键词。
    """
    all_bip = {k for k, b in bones.items() if b['name'].startswith('Bip001')}
    HUMAN_KW = ('face', 'eye', 'leg', 'foot', 'xie', 'hair', 'head', 'body',
                'skin', 'qun', 'xiuzi', 'sichou', 'peishi', 'hand', 'finger',
                'waist', 'chest', 'neck', 'arm', 'bosom', 'redstreamer')
    # 特效/场景关键词黑名单：这些是水母、待机、背景特效，绝不属于人物本体。
    # 用户反馈"头脑顶两只水母"——它们因误沾 1 根 Bip001 骨被旧逻辑收进来。
    FX_KW = ('shuimu', 'mutou', 'daiji', 'gc', 'bj_', '_bj', 'show', 'idle',
             'light', 'fx_', 'effect', 'particle')

    def is_human(p):
        nm = (p['name'] or '').lower()
        if any(kw in nm for kw in FX_KW):
            return False
        if any(kw in nm for kw in HUMAN_KW):
            return True
        nbip = sum(1 for k in p['bone_pids'] if k in all_bip)
        # 单靠 1 根误沾的 Bip 骨不足以判定人体部件（水母就是这种）；
        # 真人体部件含多根 Bip，或骨骼数少但确属人体关键词。
        return nbip >= 3 or (nbip >= 1 and len(p['bone_pids']) <= 3)

    kept, skipped = [], []
    for p in skinned:
        (kept if is_human(p) else skipped).append(p)

    # 人形骨骼集 = 全部 Bip001 + 人体部件引用的所有骨
    hero_set = set(all_bip)
    for p in kept:
        hero_set.update(k for k in p['bone_pids'] if k in bones)
    # 补上这些人形骨的所有祖先（保证层级链完整、不出现悬空父节点）
    changed = True
    while changed:
        changed = False
        for k in list(hero_set):
            f = bones[k]['father']
            if f in bones and f not in hero_set:
                hero_set.add(f); changed = True

    if verbose:
        print('  人物专版：人体部件 %d，剔除特效部件 %d，人形骨 %d（Bip001 %d 全保留）'
              % (len(kept), len(skipped), len(hero_set), len(all_bip)))
    return kept, hero_set


def split_human_rig(skinned, bones, verbose=True, min_overlap=0.5):
    """按「部件骨骼落在哪一套骨架」筛人物 —— 不看部件名、不看 Bip001 前缀。

    为什么换掉关键词版：
      - 关键词白名单/黑名单是英雄专属经验（'xiuzi'/'sichou'/'shuimu'…），
        换个英雄就漏，比如公孙离的 Umbrella/Doupeng/Weapon 全被当特效剔掉。
      - 一个包里常有多套同构骨架（本体 + 6 个 NPC 立绘），名字完全一样，
        靠 'Bip001' 前缀会把 6 套 rig 全收进来（7 个根节点）。

    这里的判据只有一条：**这个部件主要绑在哪套骨架上**。
      1. 按 father 链做连通分量 = 一套骨架；
      2. 每个部件投票给它引用骨最多的那个分量；
      3. 分量得分 = 绑在它上面的部件顶点总数（本体顶点最多，稳赢 NPC）；
      4. 保留「主分量 = 赢家分量」且占比 >= min_overlap 的部件。
    特效（水母那种只沾 1 根骨、其余骨在别处的）占比天然很低，会被剔掉。
    """
    parent = {k: k for k in bones}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for k, b in bones.items():
        f = b['father']
        if f in bones:
            ra, rb = find(k), find(f)
            if ra != rb:
                parent[rb] = ra

    comp_of = {k: find(k) for k in bones}

    # 每个部件的骨分量投票
    score = collections.Counter()
    pmain = {}
    for p in skinned:
        cnt = collections.Counter()
        nv = len(p['data']['verts'])
        for k in p['bone_pids']:
            if k in comp_of:
                cnt[comp_of[k]] += 1
        if not cnt:
            pmain[id(p)] = None
            continue
        c, n = cnt.most_common(1)[0]
        pmain[id(p)] = (c, n, sum(cnt.values()))
        score[c] += nv
    if not score:
        return list(skinned), set(bones.keys())

    hero_comp = score.most_common(1)[0][0]

    # 骨架归属正确 ≠ 是本体：水母/飘带这类透明特效也挂在本体骨上。
    # 所以再叠一层「显式特效词」黑名单（只黑无争议的，不搞英雄专属白名单）。
    FX_KW = ('shuimu', 'mutou', 'daiji', 'effect', 'fx_', 'particle', 'light',
             'glow', 'smoke', 'trail_', '_bj', 'bj_', 'gcship')

    kept, skipped = [], []
    for p in skinned:
        v = pmain.get(id(p))
        nm = (p.get('name') or '').lower()
        if not v or v[0] != hero_comp or v[1] < min_overlap * max(1, v[2]) \
                or any(kw in nm for kw in FX_KW):
            skipped.append(p)
        else:
            kept.append(p)

    hero_set = {k for k in bones if comp_of[k] == hero_comp}
    # 部件引用了「另一个分量」的骨时，把那个分量整条链都带上。
    # 典型：手指骨在场景树里是独立子树（father 断链），只补单根骨会留下断指。
    memb = collections.defaultdict(list)
    for k in bones:
        memb[comp_of[k]].append(k)
    for p in kept:
        for k in p['bone_pids']:
            if k in bones:
                hero_set.update(memb[comp_of[k]])
    changed = True
    while changed:                       # 补祖先，避免悬空父节点
        changed = False
        for k in list(hero_set):
            f = bones[k]['father']
            if f in bones and f not in hero_set:
                hero_set.add(f)
                changed = True

    if verbose:
        print('  人物专版(骨架归属)：保留部件 %d，剔除 %d，骨架骨 %d，分量总分 %d'
              % (len(kept), len(skipped), len(hero_set), score[hero_comp]))
        for p in skipped[:6]:
            print('    剔除 %-40s（%d 顶点）' % ((p.get('name') or '')[:40],
                                              len(p['data']['verts'])))
    return kept, hero_set


def _depth(k, bones):
    d, cur, seen = 0, k, set()
    while cur in bones and cur not in seen:
        seen.add(cur)
        f = bones[cur]['father']
        if not f or f not in bones:
            break
        cur = f
        d += 1
        if d > 300:
            break
    return d


def rot_align_y(dir_vec, up_hint=(0.0, 0.0, 1.0)):
    """构造 3x3 旋转矩阵（numpy, 行主序），使局部 +Y 轴指向 dir_vec。
    glTF/Blender 骨骼约定：骨头沿关节局部 +Y 轴，这样黑线才会顺着骨头。"""
    d = np.asarray(dir_vec, dtype=np.float64)
    n = np.linalg.norm(d)
    if n < 1e-9:
        d = np.array([0.0, 1.0, 0.0])
    else:
        d = d / n
    up = np.asarray(up_hint, dtype=np.float64)
    if abs(np.dot(d, up)) > 0.95:
        up = np.array([0.0, 1.0, 0.0])
        if abs(np.dot(d, up)) > 0.95:
            up = np.array([1.0, 0.0, 0.0])
    x = np.cross(d, up)
    x = x / np.linalg.norm(x)
    z = np.cross(x, d)
    z = z / np.linalg.norm(z)
    # 列向量 x,d,z 组成旋转矩阵：R[:,1]=d（局部Y指向骨头）
    return np.column_stack([x, d, z])


def mat_to_quat(R):
    """3x3 旋转矩阵 → glTF 四元数 [x,y,z,w]"""
    R = np.asarray(R, dtype=np.float64)
    tr = R[0, 0] + R[1, 1] + R[2, 2]
    if tr > 0:
        s = np.sqrt(tr + 1.0) * 2
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w])
    return (q / np.linalg.norm(q)).tolist()


def mat_to_quat_batch(R):
    """(N,3,3) → (N,4) 四元数 [x,y,z,w]，逐元素掩码向量化。"""
    N = R.shape[0]
    q = np.empty((N, 4), dtype=np.float64)
    m00, m01, m02 = R[:, 0, 0], R[:, 0, 1], R[:, 0, 2]
    m10, m11, m12 = R[:, 1, 0], R[:, 1, 1], R[:, 1, 2]
    m20, m21, m22 = R[:, 2, 0], R[:, 2, 1], R[:, 2, 2]
    tr = m00 + m11 + m22
    cand = np.stack([1.0 + tr, 1.0 + m00 - m11 - m22,
                     1.0 - m00 + m11 - m22, 1.0 - m00 - m11 + m22], 1)
    idx = np.argmax(cand, 1)
    for k in range(4):
        sel = idx == k
        if not sel.any():
            continue
        if k == 0:
            s = np.sqrt(np.maximum(1.0 + tr[sel], 1e-12)) * 2.0
            w = 0.25 * s
            x = (m21[sel] - m12[sel]) / s
            y = (m02[sel] - m20[sel]) / s
            z = (m10[sel] - m01[sel]) / s
        elif k == 1:
            s = np.sqrt(np.maximum(1.0 + m00[sel] - m11[sel] - m22[sel], 1e-12)) * 2.0
            w = (m21[sel] - m12[sel]) / s
            x = 0.25 * s
            y = (m01[sel] + m10[sel]) / s
            z = (m02[sel] + m20[sel]) / s
        elif k == 2:
            s = np.sqrt(np.maximum(1.0 - m00[sel] + m11[sel] - m22[sel], 1e-12)) * 2.0
            w = (m02[sel] - m20[sel]) / s
            x = (m01[sel] + m10[sel]) / s
            y = 0.25 * s
            z = (m12[sel] + m21[sel]) / s
        else:
            s = np.sqrt(np.maximum(1.0 - m00[sel] - m11[sel] + m22[sel], 1e-12)) * 2.0
            w = (m10[sel] - m01[sel]) / s
            x = (m02[sel] + m20[sel]) / s
            y = (m12[sel] + m21[sel]) / s
            z = 0.25 * s
        q[sel, 0] = x
        q[sel, 1] = y
        q[sel, 2] = z
        q[sel, 3] = w
    n = np.linalg.norm(q, axis=1, keepdims=True)
    n[n < 1e-12] = 1.0
    q /= n
    q[q[:, 3] < 0] *= -1.0        # 半球连续，避免插值时符号翻转
    return q


def _quat_to_mat_batch(q):
    """(N,4)[x,y,z,w] → (N,3,3)"""
    x, y, z, w = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    N = q.shape[0]
    R = np.empty((N, 3, 3), dtype=np.float64)
    R[:, 0, 0] = 1 - 2 * (y * y + z * z)
    R[:, 0, 1] = 2 * (x * y - z * w)
    R[:, 0, 2] = 2 * (x * z + y * w)
    R[:, 1, 0] = 2 * (x * y + z * w)
    R[:, 1, 1] = 1 - 2 * (x * x + z * z)
    R[:, 1, 2] = 2 * (y * z - x * w)
    R[:, 2, 0] = 2 * (x * z - y * w)
    R[:, 2, 1] = 2 * (y * z + x * w)
    R[:, 2, 2] = 1 - 2 * (x * x + y * y)
    return R


def _trs_to_mats(pos, quat, scl):
    """逐帧 TRS → (N,4,4) 矩阵（glTF 空间）。"""
    N = pos.shape[0]
    R = _quat_to_mat_batch(quat)
    M = np.zeros((N, 4, 4), dtype=np.float64)
    M[:, :3, :3] = R * scl[:, None, :]
    M[:, :3, 3] = pos
    M[:, 3, 3] = 1.0
    return M


def _resample(times, vals, T, is_quat):
    """把 (times, vals) 线性/nlerp 重采样到时间轴 T。"""
    times = np.asarray(times, dtype=np.float64)
    vals = np.asarray(vals, dtype=np.float64)
    if len(times) == len(T) and np.allclose(times, T):
        return vals.copy()
    idx = np.searchsorted(times, T, side='right') - 1
    idx = np.clip(idx, 0, max(0, len(times) - 2))
    t0 = times[idx]
    t1 = times[idx + 1] if len(times) > 1 else times[idx]
    a = np.clip((T - t0) / np.maximum(t1 - t0, 1e-12), 0.0, 1.0)
    v0 = vals[idx]
    v1 = vals[idx + 1] if len(vals) > 1 else vals[idx]
    if is_quat:
        # 符号对齐后 nlerp
        dot = (v0 * v1).sum(1, keepdims=True)
        v1 = np.where(dot < 0, -v1, v1)
        out = v0 * (1 - a)[:, None] + v1 * a[:, None]
        n = np.linalg.norm(out, axis=1, keepdims=True)
        n[n < 1e-12] = 1.0
        return out / n
    return v0 * (1 - a)[:, None] + v1 * a[:, None]


def build_animations(scene, bones_all, bones, rotated_keys, joint_node,
                     world_pos, R_global, clips, B, verbose=True):
    """把 AnimationClip 曲线转换成「导出骨架」上的 glTF 动画通道。

    原理（关键）：
      v4 骨架每根骨的 rest 旋转 R_global 是为了让 Blender 把骨头画直而【构造】的，
      和 Unity 原始骨骼旋转无关；但 IBM = inv(J_bind) 也是按构造旋转算的，
      所以 bind pose 下蒙皮恒等。
      动画曲线给的是 Unity 原始「绝对局部 TRS」，直接套到构造骨架上会算错世界位置。
      正确做法：把曲线还原成【原始世界变换】(W_anim)，求相对原始 bind 的增量
          Δ = W_anim · inv(W_bind)
      再把这个增量左乘到导出骨架的 bind 世界矩阵上：
          J_anim = Δ · J_bind
      即：J_anim · IBM = Δ，蒙皮只由 Δ 决定，与构造旋转完全解耦。
    """
    import zlib as _zlib
    M4 = np.eye(4); M4[0, 0] = -1.0                     # X 镜像
    RZ4 = np.eye(4)
    RZ4[:3, :3] = np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])  # (x,y,z)->(x,z,-y)

    # --- hash → 骨 key ---
    h2key = {}
    for tr in scene.tr_pos:
        chain, cur, seen = [], tr, set()
        while cur in scene.father and cur not in seen:
            seen.add(cur)
            chain.append(scene.go_name.get(scene.tr_go.get(cur, 0), '?'))
            cur = scene.father[cur]
        chain.append(scene.go_name.get(scene.tr_go.get(cur, 0), '?'))
        chain.reverse()
        for kk in range(len(chain)):
            h = _zlib.crc32('/'.join(chain[kk:]).encode('utf-8')) & 0xFFFFFFFF
            h2key.setdefault(h, lo32(tr))
    key2tr = {lo32(t): t for t in scene.tr_pos}

    # --- 原始 bind 世界矩阵（导出空间：镜像 + 与 v4 相同的 Z-up 修正） ---
    bindW = {}
    for k, b in bones_all.items():
        W = np.array(b['world'], dtype=np.float64).reshape(4, 4)
        Wg = M4 @ W @ M4
        if k in rotated_keys:
            Wg = RZ4 @ Wg @ RZ4.T
        bindW[k] = Wg

    # --- 导出骨架的 bind 世界矩阵 ---
    Jbind = {}
    for k in bones:
        J = np.eye(4)
        J[:3, :3] = R_global[k]
        J[:3, 3] = world_pos[k]
        Jbind[k] = J

    # 导出骨架的 rest 局部（用于判断某通道是否可省略）
    rest_local = {}
    for k in bones:
        f = bones[k]['father']
        Jp = Jbind.get(f)
        rest_local[k] = (np.linalg.inv(Jp) @ Jbind[k]) if Jp is not None else Jbind[k].copy()

    order_all = sorted(bones_all.keys(), key=lambda k: _depth(k, bones_all))
    dmap = {k: _depth(k, bones_all) for k in bones_all}

    animations = []
    stat = collections.Counter()
    for clip in clips:
        name = clip.get('name') or 'clip'
        cover = {}
        all_t = []
        for trk in clip['tracks']:
            key = h2key.get(trk['path'])
            if key is None or key not in bones_all:
                stat['track_nobone'] += 1
                continue
            times = np.asarray(trk['times'], dtype=np.float64)
            vals = np.asarray(trk['values'], dtype=np.float64)
            good = times > -1e30                     # 丢掉 -FLT_MAX 哨兵时间
            if good.sum() < 2:
                stat['track_empty'] += 1
                continue
            times, vals = times[good], vals[good]
            cover.setdefault(key, {})[trk['attr']] = (times, vals)
            all_t.append(times)
        if not cover:
            stat['clip_empty'] += 1
            continue

        # 需要计算的骨：被驱动骨 + 全部祖先
        need = set()
        for k in cover:
            cur, guard = k, 0
            while cur and cur in bones_all and cur not in need and guard < 400:
                need.add(cur)
                cur = bones_all[cur]['father']
                guard += 1
        # 世界矩阵按父先子后
        seq = [k for k in order_all if k in need]

        T = np.unique(np.concatenate(all_t))
        nT = len(T)

        Wanim = {}
        for k in seq:
            tp = key2tr.get(k)
            tr = scene.tr_pos.get(tp) if tp is not None else None
            if tr is None:
                continue
            rp, rq, rs = tr
            cv = cover.get(k, {})
            pos = np.tile(np.asarray(rp, dtype=np.float64), (nT, 1))
            quat = np.tile(np.asarray(rq, dtype=np.float64), (nT, 1))
            scl = np.array([1.0, 1.0, 1.0]) if rs is None else np.asarray(rs, dtype=np.float64)
            scl = np.tile(scl, (nT, 1))
            if 1 in cv:
                pos = _resample(cv[1][0], cv[1][1], T, False)
            if 2 in cv:
                quat = _resample(cv[2][0], cv[2][1], T, True)
            if 3 in cv:
                scl = _resample(cv[3][0], cv[3][1], T, False)
            # Unity → glTF（X 镜像）
            pos = np.stack([-pos[:, 0], pos[:, 1], pos[:, 2]], 1)
            quat = np.stack([quat[:, 0], -quat[:, 1], -quat[:, 2], quat[:, 3]], 1)
            L = _trs_to_mats(pos, quat, scl)
            f = bones_all[k]['father']
            Wp = Wanim.get(f)
            W = np.einsum('nij,njk->nik', np.broadcast_to(Wp, L.shape), L) if Wp is not None else L
            if k in rotated_keys:
                W = RZ4[None] @ W @ RZ4.T[None]
            Wanim[k] = W

        # 组装动画通道（只输出确实变化的 attr）
        chans, sams = [], []
        for k in cover:
            if k not in joint_node or k not in Wanim or k not in bindW:
                stat['joint_miss'] += 1
                continue
            Wa = Wanim[k]
            J = np.einsum('nij,jk->nik', Wa, np.linalg.inv(bindW[k])) @ Jbind[k]
            f = bones[k]['father']
            if f in joint_node and f in Wanim:
                Jp = Jbind[f]
                Jp = np.einsum('nij,jk->nik', Wanim[f], np.linalg.inv(bindW[f])) @ Jp
                L = np.einsum('nij,njk->nik', np.linalg.inv(Jp), J)
            else:
                L = J
            t_out = L[:, :3, 3]
            S = np.linalg.norm(L[:, :3, :3], axis=2)      # 列范数 = 每轴缩放
            S[S < 1e-12] = 1.0
            Rm = L[:, :3, :3] / S[:, None, :]             # 按列归一化 → 纯旋转
            q_out = mat_to_quat_batch(Rm)

            rest = rest_local[k]
            rest_t = rest[:3, 3]
            rest_q = np.array(mat_to_quat(rest[:3, :3]))
            rest_s = np.linalg.norm(rest[:3, :3], axis=0)

            attrs = []
            if np.abs(t_out - rest_t).max() > 1e-4:
                attrs.append(('translation', t_out.astype(np.float32)))
            if np.abs(q_out - rest_q).max() > 1e-5 or abs(float(np.dot(q_out[0], rest_q))) < 0.9999:
                attrs.append(('rotation', q_out.astype(np.float32)))
            if np.abs(S - rest_s).max() > 1e-4:
                attrs.append(('scale', S.astype(np.float32)))

            for path, arr in attrs:
                tv = B.view(np.asarray(T, dtype=np.float32).tobytes())
                tacc = B.acc(tv, 5126, 'SCALAR', len(T),
                             [float(T.min())], [float(T.max())])
                comp = 3 if path in ('translation', 'scale') else 4
                vv = B.view(np.ascontiguousarray(arr).tobytes())
                mn = arr.min(0).tolist(); mx = arr.max(0).tolist()
                vacc = B.acc(vv, 5126, 'VEC%d' % comp, len(T), mn, mx)
                sams.append({'input': tacc, 'output': vacc})
                chans.append({'sampler': len(sams) - 1,
                              'target': {'node': joint_node[k], 'path': path}})
                stat[path] += 1
        if chans:
            animations.append({'name': name, 'samplers': sams, 'channels': chans})
            stat['clip_ok'] += 1
        else:
            stat['clip_nochannel'] += 1

    if verbose:
        print('  动画: %d 段，通道 %s' % (len(animations), dict(stat)))
    return animations


# ---------------------------------------------------------------- 导出 -------

def export_glb_v4(scene, skinned, static, out_path, verbose=True, character_only=False,
                  anim_clips=None):
    B = GlbBuilder()
    nodes, meshes, skins, root_nodes = [], [], [], []

    bones_all, rotated_keys = build_bones(skinned, scene, verbose, return_meta=True)
    HASH_MAP = _build_hash_map(scene) if QSW is not None else {}

    # 坐标系检测必须在骨架裁剪前做（用完整骨骼表，否则部件骨骼被移出无法投票）。
    def detect_zup(md, bone_pids, bones):
        """检测部件是否 Z-up：其 bindpose 骨骼位置相对全局 Y-up 表差一个绕X 90°旋转。"""
        bps = md['bindpose']
        nb = min(len(bps), len(bone_pids))
        voted = []
        for i in range(nb):
            key = bone_pids[i]
            if key not in bones:
                continue
            iv = mat_inv(bps[i])
            if not iv:
                continue
            tl = mat_vec(iv, (0.0, 0.0, 0.0))
            W = bones[key]['world']
            tg = (W[3], W[7], W[11])
            d_yup = sum((tl[j] - tg[j]) ** 2 for j in range(3)) ** 0.5
            cand = (-tl[0], tl[2], -tl[1])
            d_zup = sum((cand[j] - tg[j]) ** 2 for j in range(3)) ** 0.5
            if abs(d_zup - d_yup) < 0.01:
                continue
            voted.append(d_zup < d_yup)
        return sum(voted) > len(voted) / 2 if voted else False

    for p in skinned:
        p['zup'] = detect_zup(p['data'], p['bone_pids'], bones_all)

    bones = bones_all

    # 人物专版：只保留人形连通分量的骨架 + 人体部件，特效骨/场景件隐藏。
    # 这样 Blender 里骨骼线清爽，能单独验证人形骨架是否正确。
    if character_only:
        skinned, hero_set = split_human(skinned, bones, verbose)
        static = []
        bones = {k: v for k, v in bones.items() if k in hero_set}

    # ---- 关节节点：TRS，局部 +Y 对准子关节（Blender 骨骼显示约定）----
    # 关键：骨骼节点全局旋转的 +Y 必须指向骨头方向，否则 Blender 把骨头画成横的。
    # 顶点/IBM 都按 glTF 空间构造，J_global = [R_k, pos_k]，IBM = inv(J_global)，
    # 因此 bind pose 下 J·IBM = I 依然成立，蒙皮恒等不受影响。
    order = sorted(bones.keys(), key=lambda k: _depth(k, bones))
    world_pos = {}
    for k, b in bones.items():
        W = b['world']                       # Unity 行主序 inv(bindpose)
        t = (W[3], W[7], W[11])
        world_pos[k] = np.array([-t[0], t[1], t[2]], dtype=np.float64)  # 镜像到 glTF

    children_of = collections.defaultdict(list)
    for k, b in bones.items():
        f = b['father']
        if f in bones:
            children_of[f].append(k)

    # 全局旋转：局部 +Y 必须指向「主干子骨」，而不是 children_of[k][0]。
    #
    # 为什么不能用第一个子节点（旧的 bug，用户看到"肩/臂不接、骨锥乱指"）：
    #   Bip001 L UpperArm 有 4 个子：Forearm(0.454m)、ForeTwist(0.269m)、
    #   Bone_DaXiuzi001(0.134m)、BoneL UpperArm(0.000m 重合辅助骨)。
    #   字典里第一个命中的是那个 0 距离辅助骨，d≈0 被 normalize 成任意方向，
    #   于是上臂骨指向肩膀内部 —— 看起来就是"手臂第一节没接上肩膀"。
    #   同理 Bip001 Spine 的第一个子是 R Thigh(往下)，导致躯干骨朝下；
    #   Bip001 Pelvis 的第一个子是 Qunzi004(裙摆)，导致骨盆骨指向裙摆。
    #
    # 通用规则（不依赖骨名/英雄）：主干 = 与「父->本骨」方向最一致的子骨。
    # 这等价于沿着骨架继续往前走，天然避开侧枝(裙摆/袖子/装饰)和重合辅助骨。
    MIN_BONE_LEN = 0.02          # 小于 2cm 视为重合辅助骨，不参与定向
    UP_Y = np.array([0.0, 1.0, 0.0])

    def primary_child(k):
        p = world_pos[k]
        f = bones[k]['father']
        travel = world_pos[k] - world_pos[f] if f in bones else None
        if travel is not None:
            travel = travel / np.linalg.norm(travel) if np.linalg.norm(travel) > 1e-9 else None
        best, best_score = None, -4.0
        is_bip = bones[k]['name'].startswith('Bip001')
        for c in children_of[k]:
            v = world_pos[c] - p
            n = np.linalg.norm(v)
            if n < MIN_BONE_LEN:
                continue
            score = float(np.dot(v / n, travel)) if travel is not None else n / 2.0
            # 同一套 rig 优先：Bip001 的主干必须接 Bip001（Spine），
            # 不能被 Bone_Qunzi* 裙摆骨/装饰骨抢走（cos∈[-1,1]，+2.5 保证压过）。
            if bones[c]['name'].startswith('Bip001') == is_bip:
                score += 2.5
            if score > best_score:
                best, best_score = c, score
        return best

    R_global = {}
    for k in order:
        f = bones[k]['father']
        pc = primary_child(k)
        if pc is not None:
            d = world_pos[pc] - world_pos[k]
        elif f in bones:
            d = world_pos[k] - world_pos[f]
            if f in R_global:
                d = R_global[f] @ UP_Y  # 叶子/重合骨：延续父骨方向
        else:
            d = UP_Y.copy()
        if np.linalg.norm(d) < MIN_BONE_LEN and f in R_global:
            d = R_global[f] @ UP_Y
        R_global[k] = rot_align_y(d, up_hint=(0.0, 0.0, 1.0))

    joint_node, n_root = {}, 0
    ibm_global = {}
    for k in order:
        R = R_global[k]
        f = bones[k]['father']
        if f in joint_node:
            Rp = R_global[f]
            R_local = Rp.T @ R
            t_local = Rp.T @ (world_pos[k] - world_pos[f])
            parent = joint_node[f]
        else:
            R_local = R
            t_local = world_pos[k]
            parent = None
            n_root += 1
        ni = len(nodes)
        nodes.append({'name': bones[k]['name'],
                      'translation': [float(x) for x in t_local],
                      'rotation': mat_to_quat(R_local),
                      'scale': [1.0, 1.0, 1.0]})
        joint_node[k] = ni
        if parent is not None:
            nodes[parent].setdefault('children', []).append(ni)
        else:
            root_nodes.append(ni)

        J = np.eye(4)
        J[:3, :3] = R
        J[:3, 3] = world_pos[k]
        ibm_global[k] = np.linalg.inv(J)     # IBM = inv(J_global)，保证 J·IBM=I
    if verbose:
        print('  关节节点 %d，根关节 %d（TRS，局部+Y对准骨头）' % (len(joint_node), n_root))

    # 统一 skeleton 根：必须指向人形骨架根 Bip001 Pelvis，
    # 否则每个 skin 指向各自第一个关节 → Blender 导入成多套骨架，显示全错。
    pelvis_key = next((k for k, b in bones.items()
                       if b['name'] == 'Bip001 Pelvis'), None)
    SKELETON_ROOT = joint_node.get(pelvis_key) if pelvis_key else None
    if verbose:
        print('  统一 skeleton 根: %s' %
              (nodes[SKELETON_ROOT].get('name') if SKELETON_ROOT is not None else '无'))

    # ---- 全局唯一 skin ----
    # 以前每个部件单独建 skin，导出后在 Blender 里就是「21 套骨架」，
    # 动画只能驱动其中一套，其余部件不动 → 看上去绑错骨/不移位。
    # 这里所有部件共用一个 joints 数组，权重索引统一指向它。
    GLOBAL_JOINTS, GLOBAL_IBM, NAME2GJ = [], [], {}
    for k in order:
        if k not in joint_node:
            continue
        nmk = bones[k]['name']
        gi = len(GLOBAL_JOINTS)
        GLOBAL_JOINTS.append(joint_node[k])
        GLOBAL_IBM.extend(to_gltf_mat(ibm_global[k].reshape(-1).tolist()))
        NAME2GJ.setdefault(nmk, gi)
    if GLOBAL_JOINTS:
        a_ibm_g = B.acc(B.view(np.asarray(GLOBAL_IBM, dtype=np.float32).tobytes()),
                        5126, 'MAT4', len(GLOBAL_JOINTS))
        skins.append({'joints': GLOBAL_JOINTS,
                      'skeleton': SKELETON_ROOT if SKELETON_ROOT is not None else GLOBAL_JOINTS[0],
                      'inverseBindMatrices': a_ibm_g})
    if verbose:
        print('  全局 skin: %d 关节，%d 套' % (len(GLOBAL_JOINTS), len(skins)))

    def add_mesh(p, skinned_part=None):
        md = p['data']
        nv = len(md['verts'])
        if nv == 0:
            return
        va = np.asarray(md['verts'], dtype=np.float32)
        # Z-up 部件：顶点 (x,y,z)->(x,z,-y)，再 X 镜像 -> (-x, z, -y)
        zup = bool(p.get('zup', False)) if skinned_part else False
        if zup:
            vg = np.stack([-va[:, 0], va[:, 2], -va[:, 1]], 1)
        else:
            vg = np.stack([-va[:, 0], va[:, 1], va[:, 2]], 1)  # 与 OBJ 完全一致
        off = offset_for(p['name'])
        if off != (0.0, 0.0, 0.0):
            vg = vg + np.asarray(off, dtype=np.float32)
        a_v = B.acc(B.view(vg.tobytes()), 5126, 'VEC3', nv,
                    [float(x) for x in vg.min(0)], [float(x) for x in vg.max(0)])
        attrs = {'POSITION': a_v}
        if md['norms']:
            na = np.asarray(md['norms'], dtype=np.float32)
            if zup:
                na = np.stack([-na[:, 0], na[:, 2], -na[:, 1]], 1)
            else:
                na = np.stack([-na[:, 0], na[:, 1], na[:, 2]], 1)
            attrs['NORMAL'] = B.acc(B.view(na.tobytes()), 5126, 'VEC3', nv)
        if md['uvs']:
            ua = np.asarray(md['uvs'], dtype=np.float32)
            attrs['TEXCOORD_0'] = B.acc(B.view(ua.tobytes()), 5126, 'VEC2', nv)

        joints_data = ibm_data = None
        if skinned_part is not None:
            bps = md['bindpose']
            nb = len(bps)
            skinned_ok = bool(GLOBAL_JOINTS)

            # 回退路径：bindpose 下标 -> 全局 joints 下标
            bp2gj = []
            for i, key in enumerate(skinned_part['bone_pids']):
                if i >= nb or key not in joint_node:
                    bp2gj.append(0)
                else:
                    bp2gj.append(NAME2GJ.get(bones[key]['name'], 0))

            used_real = False
            geom = md.get('geom')
            if (QSW is not None and geom and skinned_ok
                    and geom.get('vertex_count') == nv
                    and geom.get('joints') is not None):
                gnames = QSW.hash_to_names(geom['bone_hashes'], HASH_MAP)
                missing = [x for x in gnames if x not in NAME2GJ]
                if not missing:
                    lookup = np.array([NAME2GJ[x] for x in gnames], dtype=np.uint32)
                    jnew = lookup[geom['joints']]
                    wnew = np.asarray(geom['weights'], dtype=np.float32).copy()
                    # CompressedMesh 的 5-bit 量化用 (1 - sum) 补足最后一根骨，
                    # 量化误差会让它越界成负数（实测 min≈-28）。裁到 0 再归一化。
                    wnew = np.clip(wnew, 0.0, None)
                    jnew = np.where(wnew > 1e-8, jnew, 0)
                    s = wnew.sum(1, keepdims=True)
                    zero = s[:, 0] <= 1e-8
                    s[zero] = 1.0
                    wnew = wnew / s
                    if zero.any():
                        jnew[zero] = 0
                        wnew[zero, 0] = 1.0
                    jnt = jnew.astype(np.uint16)
                    wgt = wnew.astype(np.float32)
                    attrs['JOINTS_0'] = B.acc(B.view(jnt.tobytes()), 5123, 'VEC4', nv)
                    attrs['WEIGHTS_0'] = B.acc(B.view(wgt.tobytes()), 5126, 'VEC4', nv)
                    used_real = True
                    if verbose:
                        mi = float((wgt > 1e-6).sum(1).mean())
                        print('    真权重 %-32s 骨=%d 平均影响=%.2f' % (p.get('name', '')[:32], len(gnames), mi))

            if not used_real and skinned_ok:
                # 仅当权重量缺失/无法映射时回退（历史行为：最近骨刚性）
                ba = []
                for bp in bps:
                    iv = mat_inv(bp)
                    t = mat_vec(iv, (0.0, 0.0, 0.0)) if iv else (0.0, 0.0, 0.0)
                    if zup:
                        ba.append((-t[0], t[2], -t[1]))
                    else:
                        ba.append((-t[0], t[1], t[2]))
                ba = np.asarray(ba, dtype=np.float32) if ba else np.zeros((1, 3), np.float32)
                d2 = ((vg[:, None, :] - ba[None, :, :]) ** 2).sum(-1)
                nearest = d2.argmin(1)
                gj = np.array([bp2gj[int(x)] if int(x) < len(bp2gj) else 0
                               for x in nearest], dtype=np.uint16)
                jnt = np.zeros((nv, 4), dtype=np.uint16)
                wgt = np.zeros((nv, 4), dtype=np.float32)
                jnt[:, 0] = gj
                wgt[:, 0] = 1.0
                attrs['JOINTS_0'] = B.acc(B.view(jnt.tobytes()), 5123, 'VEC4', nv)
                attrs['WEIGHTS_0'] = B.acc(B.view(wgt.tobytes()), 5126, 'VEC4', nv)
                if verbose:
                    print('    ! %-32s 回退最近骨（geom=%s）' % (p.get('name', '')[:32], bool(geom)))
            joints_data = GLOBAL_JOINTS

        prims = []
        for (first, icount) in md['subs']:
            tri = md['idx'][first:first + icount]
            out = []
            for k in range(0, len(tri) - 2, 3):
                out.extend([tri[k + 2], tri[k + 1], tri[k]])  # X 镜像 → 绕序反转
            if not out:
                continue
            prims.append({'attributes': dict(attrs),
                          'indices': B.acc(B.view(np.asarray(out, dtype=np.uint32).tobytes()),
                                           5125, 'SCALAR', len(out)),
                          'material': 0})
        if not prims:
            return
        meshes.append({'name': p['name'] or 'mesh', 'primitives': prims})

        mi = len(nodes)
        nd = {'name': (p['name'] or 'mesh') + '_mesh',
              'mesh': len(meshes) - 1}
        nd['matrix'] = to_gltf_mat(identity4())  # 顶点已是最终空间
        if skinned_part is not None and joints_data:
            nd['skin'] = 0                       # 所有部件共用全局 skin
        nodes.append(nd)
        root_nodes.append(mi)

    for p in skinned:
        add_mesh(p, p)
    for p in static:
        add_mesh(p, None)

    animations = []
    if anim_clips:
        animations = build_animations(scene, bones_all, bones, rotated_keys,
                                      joint_node, world_pos, R_global,
                                      anim_clips, B, verbose)

    gltf = {
        'asset': {'version': '2.0', 'generator': 'qtsf-glb-exporter-v4'},
        'scene': 0, 'scenes': [{'nodes': root_nodes}],
        'nodes': nodes, 'meshes': meshes, 'skins': skins,
        'animations': animations,
        'materials': [{'name': 'default',
                       'pbrMetallicRoughness': {'baseColorFactor': [0.85, 0.85, 0.85, 1],
                                                'metallicFactor': 0, 'roughnessFactor': 0.8},
                       'doubleSided': True}],
        'accessors': B.accessors, 'bufferViews': B.views,
        'buffers': [{'byteLength': 0}],
    }
    bin_data = B.finish()
    gltf['buffers'][0]['byteLength'] = len(bin_data)
    js = json.dumps(gltf, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    while len(js) % 4:
        js += b' '
    bin_data += b'\x00' * ((4 - len(bin_data) % 4) % 4)
    total = 12 + 8 + len(js) + 8 + len(bin_data)
    with open(out_path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(js), 0x4E4F534A))
        f.write(js)
        f.write(struct.pack('<II', len(bin_data), 0x004E4942))
        f.write(bin_data)
    if verbose:
        print('GLB v4: %s  %.2f MB  nodes=%d meshes=%d skins=%d'
              % (out_path, os.path.getsize(out_path) / 1048576,
                 len(nodes), len(meshes), len(skins)))
    return gltf


def split_by_rig_root(bones, skinned, keep_keys=None, verbose=True):
    """按「骨架根」把骨/网格分组 —— 场景里常有多个角色（本体 + NPC + 预览体）。

    为什么需要：`split_human_rig` 按 father 连通分量分组，但多个角色的
    骨架常常共享同一个场景根，连通分量会被连成一片，分不开。

    判据（纯数据，不看名字）：
      1. 骨架根 = 沿 father 上溯、father 已不在 bones 里的那个骨
      2. 每个网格把权重投给「它绑定的骨所属的骨架根」
      3. 得票（顶点数）最多的那个根 = 主角

    返回 (main_keys, groups)，groups 是 {root_key: {'keys':set, 'meshes':[...], 'verts':int}}
    """
    keys = set(keep_keys) if keep_keys is not None else set(bones.keys())
    root_of = {}
    for k in keys:
        cur, guard = k, 0
        while guard < 80:
            f = bones.get(cur, {}).get('father')
            if not f or f not in keys:
                break
            cur = f
            guard += 1
        root_of[k] = cur

    groups = {}
    for k in keys:
        r = root_of[k]
        groups.setdefault(r, {'keys': set(), 'meshes': [], 'verts': 0})['keys'].add(k)

    for p in skinned:
        cnt = collections.Counter()
        nv = len(p['data']['verts'])
        for k in p['bone_pids']:
            if k in root_of:
                cnt[root_of[k]] += 1
        if not cnt:
            continue
        r = cnt.most_common(1)[0][0]
        g = groups.setdefault(r, {'keys': set(), 'meshes': [], 'verts': 0})
        g['meshes'].append(p.get('name'))
        g['verts'] += nv

    if not groups:
        return keys, groups
    main = max(groups.items(), key=lambda kv: kv[1]['verts'])[0]
    if verbose:
        print('  骨架根 %d 个:' % len(groups))
        for r, g in sorted(groups.items(), key=lambda kv: -kv[1]['verts']):
            nm = bones.get(r, {}).get('name') or str(r)
            tag = '← 主角' if r == main else ''
            print('     %-32s 骨%-4d 网格%-2d 顶点%-6d %s'
                  % (nm[:32], len(g['keys']), len(g['meshes']), g['verts'], tag))
    return groups[main]['keys'], groups
