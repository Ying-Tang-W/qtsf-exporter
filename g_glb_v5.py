# -*- coding: utf-8 -*-
"""g_glb_v5.py —— 统一空间导出：顶点烘焙 + 场景姿势骨架 + 动画曲线直通

为什么不是 v4：
  v4 的骨架世界矩阵取自各部件 bindpose（多坐标系混杂：Y-up / Z-up / 特效偏移），
  再用「多数投票 + 顶点旋转」凑成一套。静态下 J·IBM=I 所以看着不动，
  但一旦播放动画，被驱动骨的世界矩阵就暴露了 bindpose 坐标系的不一致 →
  裙摆/袖子被拉成大平面、角色整体歪倒。

v5 的做法（数学上只有一个基准空间，不再有「哪套 bindpose」的问题）：
  1. 骨架节点 = 场景 Transform 原始局部 TRS（X 镜像）。动画曲线本来就是
     「绝对局部 TRS，t=0 == 场景 TRS」，所以通道可以原样写入，零换算。
  2. 每个部件的顶点先烘焙到「场景静止姿势」：
        v' = Σ w · (W_scene[骨] · BP_part[骨]) · v
     这把该部件从它自己的绑定姿势搬到统一世界空间，顺手吃掉 Z-up / 偏移。
  3. IBM = inv(镜像(W_scene[骨]))，因此 v' 在这套骨架上 bind 恒等。
  4. 动画 = 曲线直接覆盖节点局部 TRS → 节点世界自动等于场景动画世界 → 蒙皮正确。

通用性：没有任何骨名 / 英雄 / 部件名硬编码，全部来自 CRC32 骨骼路径映射。
"""
import os, sys, json, struct, collections, zlib
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
RIG_FILTER = True      # True: 按骨架归属筛人物（通用）；False: 旧的关键词版
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from g_glb import (Scene, MergedScene, mesh_data, GlbBuilder, to_gltf_mat,
                   identity4, mat_inv, mat_vec, vtuple)
from g_glb_v4 import collect_parts, lo32


# ------------------------------------------------------------------ 数学 ---

def quat_to_mat(q):
    x, y, z, w = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def mat_to_quat(R):
    R = np.asarray(R, dtype=np.float64)
    tr = R[0, 0] + R[1, 1] + R[2, 2]
    if tr > 0:
        s = np.sqrt(tr + 1.0) * 2
        w, x, y, z = 0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        w, x, y, z = (R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        w, x, y, z = (R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        w, x, y, z = (R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s
    q = np.array([x, y, z, w])
    n = np.linalg.norm(q)
    return (q / n if n > 1e-12 else np.array([0.0, 0.0, 0.0, 1.0])).tolist()


def hash_index(scene):
    """CRC32 骨骼路径 -> 骨 key 的两级索引。

    为什么必须两级：一个包里常有多套同构骨架（本体 + NPC + 展示用副本），
    骨骼**名字完全相同**，于是「只取后缀路径 hash」会把不同 rig 的骨混进一张表，
    `setdefault` 留谁全看遍历顺序 —— 结果就是部件绑到另一套骨架的骨上，
    顶点被搬到别处（实测公孙离离恨烟：145 根骨全部解析到另一套 rig，命中率 0）。

    返回 (full, suf)：
      full[完整路径 hash] = key           —— Unity 存的就是完整路径，优先用它
      suf[任意后缀 hash]   = [key, ...]   —— 兜底，调用方需给候选集消歧
    """
    full, suf = {}, collections.defaultdict(list)
    father, tr_go, go_name = scene.father, scene.tr_go, scene.go_name
    for tr in scene.tr_pos:
        chain, cur, seen = [], tr, set()
        while cur in father and cur not in seen:
            seen.add(cur)
            chain.append(go_name.get(tr_go.get(cur, 0), '?'))
            cur = father[cur]
        chain.append(go_name.get(tr_go.get(cur, 0), '?'))
        chain.reverse()
        key = lo32(tr)
        h = zlib.crc32('/'.join(chain).encode('utf-8')) & 0xFFFFFFFF
        full.setdefault(h, key)
        for k in range(len(chain)):
            hs = zlib.crc32('/'.join(chain[k:]).encode('utf-8')) & 0xFFFFFFFF
            suf[hs].append(key)
    return full, suf


def hash_to_key(scene):
    """兼容旧接口：完整路径优先的单值表。新代码请用 hash_index + resolve_hash。"""
    full, suf = hash_index(scene)
    out = dict(full)
    for h, keys in suf.items():
        out.setdefault(h, keys[0])
    return out


def resolve_hash(h, index, prefer=None, must=None):
    """把一个路径 hash 解析成唯一骨 key。

    prefer: 该部件 SMR.m_Bones 里的骨集合 —— 有它就能精确消歧（权重的金标准）。
    must:   结果必须落在该集合内（例如「已保留的骨架节点」）。
    返回 None 表示解析不出来（调用方要显式报错，不能静默当 0 号骨）。
    """
    full, suf = index
    h = int(h) & 0xFFFFFFFF
    cands = []
    f = full.get(h)
    if f is not None:
        cands.append(f)
    for c in suf.get(h, ()):
        if c not in cands:
            cands.append(c)
    if not cands:
        return None
    if prefer is not None:
        for c in cands:
            if c in prefer:
                return c
    if must is not None:
        for c in cands:
            if c in must:
                return c
    return cands[0]



def scene_world_matrices(scene):
    """每根 Transform 的 Unity 世界矩阵（行主序 4x4）+ 深度序。"""
    def depth(tr):
        d, cur, seen = 0, tr, set()
        while cur in scene.father and cur not in seen:
            seen.add(cur); d += 1
            cur = scene.father[cur]
        return d

    order = sorted(scene.tr_pos.keys(), key=depth)
    W = {}
    for tr in order:
        p, q, s = scene.tr_pos[tr]
        L = np.eye(4)
        L[:3, :3] = quat_to_mat(q) * np.asarray(s, dtype=np.float64)
        L[:3, 3] = p
        f = scene.father.get(tr, 0)
        W[tr] = (W[f] @ L) if f in W else L
    return W, order, depth


# ------------------------------------------------------------------ 导出 ---

def _qmat(q):
    x, y, z, w = q
    n = (x * x + y * y + z * z + w * w) ** 0.5
    if n < 1e-12:
        return np.eye(3)
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def export_glb_v5(scene, skinned, static, out_path, anim_clips=None,
                  keep_all_bones=False, only_human=True, verbose=True, rig_root=None,
                  rest_rig=None, static_prefix=None, root_motion='anchor'):
    B = GlbBuilder()
    nodes, meshes, root_nodes = [], [], []
    M4 = np.eye(4); M4[0, 0] = -1.0

    # 只导出人物本体：复用 v4 的部件/骨骼筛选（特效水母/场景装饰会撑爆包围盒）
    hero_keys = None
    if only_human:
        from g_glb_v4 import build_bones, split_human, split_human_rig, split_by_rig_root
        bones_all = build_bones(skinned, scene, verbose=False)
        if RIG_FILTER:
            keep_a, keys_a = split_human_rig(skinned, bones_all, verbose=verbose)
            # 关键词版兜底：小块器官（眼睛/睫毛这类挂在独立子层级上的）
            # 靠骨架归属会判成别的分量，用旧规则补回来（只做并集，不删减）。
            keep_b, keys_b = split_human(skinned, bones_all, verbose=False)
            seen = {id(x) for x in keep_a}
            extra = [x for x in keep_b if id(x) not in seen]
            skinned = keep_a + extra
            hero_keys = keys_a | keys_b
            if verbose and extra:
                print('  关键词补回 %d 个部件: %s'
                      % (len(extra), [x.get('name') for x in extra][:6]))
        else:
            skinned, hero_keys = split_human(skinned, bones_all, verbose=verbose)
        # 西施这类「展示模型」的人物本体不是 SMR，而是静态网格（Face/Hair/Sleeve/Skirt），
        # 一刀切成 [] 会把人物直接切没。给个前缀白名单：命中就按静态件带出去。
        if not static_prefix and not skinned and static:
            # 没有蒙皮件时自动推前缀：场景根名形如 52308_XiShi_Show1 → 取 52308_XiShi
            import re as _re
            for rn in (scene.name_of_tr(r) for r in scene.root_trs()):
                mm = _re.match(r'^(\d{3,6}_[A-Za-z]+)', rn or '')
                if mm:
                    static_prefix = mm.group(1)
                    if verbose:
                        print('  无蒙皮件，按场景根自动推静态件前缀: %s' % static_prefix)
                    break
            if not static_prefix:
                # 纯资源包（3200054003：场景 transforms=0）连根名都没有，
                # 就从静态件名里取出现最多的 <英雄号_拼音> 前缀。
                cnt = collections.Counter()
                for p in static:
                    mm = _re.match(r'^(\d{3,6}_[A-Za-z]+)', p['name'] or '')
                    if mm:
                        cnt[mm.group(1)] += 1
                if cnt:
                    static_prefix = cnt.most_common(1)[0][0]
                    if verbose:
                        print('  场景无根节点，按静态件名推前缀: %s（%d 个件）'
                              % (static_prefix, cnt[static_prefix]))
        if static_prefix:
            static = [p for p in static if static_prefix.lower() in (p['name'] or '').lower()]
            if verbose:
                print('  静态件白名单 "%s" 命中 %d 个: %s'
                      % (static_prefix, len(static), [p['name'] for p in static][:8]))
        elif not skinned:
            # 实在推不出前缀，宁可全给也不要输出 0 字节
            if verbose:
                print('  推不出前缀，静态件全量导出 %d 个' % len(static))
        else:
            static = []

    key2tr = {lo32(t): t for t in scene.tr_pos}
    hindex = hash_index(scene)
    Wscene_all, tr_order, tr_depth = scene_world_matrices(scene)

    # ---- 需要保留的骨：所有权重引用骨 + 祖先链（或全部骨） ----
    need = set()
    for p in skinned:
        geom = p['data'].get('geom')
        keys = set()
        prefer = set(p['bone_pids'])
        if geom:
            for h in geom['bone_hashes']:
                k = resolve_hash(h, hindex, prefer=prefer)
                if k is not None:
                    keys.add(k)
        for k in p['bone_pids']:
            keys.add(k)
        for k in keys:
            cur, guard = k, 0
            while cur and cur in key2tr and guard < 500:
                if cur in need:
                    break
                need.add(cur)
                cur = lo32(scene.father.get(key2tr[cur], 0))
                guard += 1
    # 场景里常并存多个角色（本体 + 临时登场的 NPC + 预览体）。它们共享场景根，
    # 上面按连通分量分不开，这里再按「骨架根」细分，只保留顶点最多的那个（主角）。
    if hero_keys is not None and not keep_all_bones:
        main_keys, _groups = split_by_rig_root(bones_all, skinned, hero_keys, verbose=verbose)
        if main_keys:
            before = len(need)
            need &= main_keys
            # 网格也要按主角骨架根过滤，否则 NPC 的网格会留下来但没有骨架
            root_of = {}
            for k in hero_keys:
                cur, g2 = k, 0
                while g2 < 80:
                    f = bones_all.get(cur, {}).get('father')
                    if not f or f not in hero_keys:
                        break
                    cur = f; g2 += 1
                root_of[k] = cur
            main_root = None
            for k in main_keys:
                if k in root_of:
                    main_root = root_of[k]
                    break
            # 组的「骨架深度」：真正独立的角色骨架结构很深（根→骨盆→脊柱→四肢），
            # 而断链的小部件（眼睛骨挂在没被收录的 EyeRoot 下）深度只有 1~2。
            # 只有深度足够的组才当成「别的角色」剔除，否则视为主角的部件保留。
            gdeep = {}
            for k in hero_keys:
                d, cur, g3 = 0, k, 0
                while g3 < 80:
                    f = bones_all.get(cur, {}).get('father')
                    if not f or f not in hero_keys:
                        break
                    cur = f; d += 1; g3 += 1
                r = root_of.get(k)
                gdeep[r] = max(gdeep.get(r, 0), d)
            keep_parts, drop_n = [], 0
            for pt in skinned:
                cnt = __import__('collections').Counter()
                for k in pt['bone_pids']:
                    if k in root_of:
                        cnt[root_of[k]] += 1
                if not cnt:
                    keep_parts.append(pt)
                    continue
                r = cnt.most_common(1)[0][0]
                if r == main_root or gdeep.get(r, 0) < 4:
                    keep_parts.append(pt)
                else:
                    drop_n += 1
            if keep_parts and drop_n:
                if verbose:
                    print('  非主角网格剔除 %d / %d 个' % (drop_n, len(skinned)))
                skinned = keep_parts
            if verbose and before != len(need):
                print('  主角骨架过滤 %d → %d 骨' % (before, len(need)))
    if keep_all_bones:
        need = set(key2tr.keys())
    if hero_keys is not None:
        need &= hero_keys
    if RIG_FILTER and hero_keys is not None:
        # 人物骨架整套都留：头发/飘带/Twist 这类骨不绑网格，但动画要驱动它们，
        # 只留「被权重引用的骨」会把这些通道整段丢掉（昭君 95 根 Bip001 只剩 57）。
        need |= hero_keys
        # 必须补齐祖先：眼睛骨挂在 Bone_EyeRoot_L 下，而 EyeRoot 本身不绑网格，
        # 若被过滤掉，眼球骨就会因为「父不在保留集合」被当成场景根（跑到原点附近）。
        for k in list(hero_keys):
            cur, guard = k, 0
            while cur and cur in key2tr and guard < 500:
                need.add(cur)
                cur = lo32(scene.father.get(key2tr[cur], 0))
                guard += 1
    if rig_root:
        # 一个包里常有两套同构骨架（本体 + 预览体 _Pure），本体的骨架才是站姿。
        # 指定 rig_root 后只保留该子树，避免选到预览骨架导致整体错位。
        roots = [tp for tp in scene.tr_pos if scene.name_of_tr(tp) == rig_root]
        if roots:
            keep = set()
            stack = [roots[0]]
            guard = 0
            while stack and guard < 20000:
                tp = stack.pop(); guard += 1
                k = lo32(tp)
                if k in key2tr:
                    keep.add(k)
                stack.extend(scene.kids.get(tp, []))
            before = len(need)
            need &= keep
            if verbose:
                print('  rig_root=%s 保留骨 %d → %d' % (rig_root, before, len(need)))
    if verbose:
        print('  保留骨 %d / 场景 %d' % (len(need), len(key2tr)))

    # rest_rig：用另一套同名骨架（站姿版）的局部 TRS 覆盖当前骨架的静止姿势。
    # 场景里常有「预览骨架」（如 *_Pure）负责绑定网格，但它的 rest 是某个动作姿势；
    # 动画只驱动一部分骨，没驱动到的布/裙骨留在错误位置 → 蒙皮撕拉。
    rest_map = None
    if rest_rig:
        roots = [tp for tp in scene.tr_pos if scene.name_of_tr(tp) == rest_rig]
        if roots:
            rest_map = {}
            stack = [roots[0]]; guard = 0
            while stack and guard < 20000:
                tp = stack.pop(); guard += 1
                nm = scene.name_of_tr(tp)
                if nm and nm not in rest_map:
                    rest_map[nm] = scene.tr_pos[tp]
                stack.extend(scene.kids.get(tp, []))
            if verbose:
                print('  rest_rig=%s 提供 %d 个同名骨的静止姿势' % (rest_rig, len(rest_map)))

    order = [lo32(t) for t in tr_order if lo32(t) in need]

    # 必须「父先于子」建节点：旧逻辑按 tr_order 顺序建，若子先出现则 fk 还不在
    # key2node 里，会被当成场景根（王昭君 Bone_Xiuzi000~007 就是这么断的）。
    def _depth(k):
        d, cur, seen = 0, k, set()
        while cur and cur in key2tr and cur not in seen:
            seen.add(cur); d += 1
            cur = lo32(scene.father.get(key2tr[cur], 0))
        return d
    order.sort(key=_depth)

    key2node = {}
    key2world = {}
    for k in order:
        tp = key2tr[k]
        p, q, s = scene.tr_pos[tp]
        if rest_map:
            got = rest_map.get(scene.name_of_tr(tp))
            if got is not None:
                p, q, s = got
        pg = [-p[0], p[1], p[2]]
        qg = [q[0], -q[1], -q[2], q[3]]
        sg = list(s)
        fk = lo32(scene.father.get(tp, 0))
        if rest_map:
            # 换了静止姿势，世界矩阵必须按新 TRS 重新累乘，
            # 否则 IBM（= inv(world)）与节点变换不一致，蒙皮会撕开。
            chain, cur, g2 = [], tp, 0
            while cur and g2 < 64:
                chain.append(cur); cur = scene.father.get(cur, 0); g2 += 1
            Wn = np.eye(4)
            for x in reversed(chain):
                pp, qq, ss = rest_map.get(scene.name_of_tr(x)) or scene.tr_pos[x]
                L = np.eye(4)
                L[:3, :3] = _qmat(qq) @ np.diag(ss)
                L[:3, 3] = pp
                Wn = Wn @ L
            Wg = M4 @ Wn @ M4
        else:
            Wg = M4 @ Wscene_all[tp] @ M4
        key2world[k] = Wg
        if fk in key2node:
            # 局部 TRS 直接用场景值（与动画曲线同基准）
            nd = {'name': scene.name_of_tr(tp),
                  'translation': [float(x) for x in pg],
                  'rotation': [float(x) for x in qg],
                  'scale': [float(x) for x in sg]}
            parent = key2node[fk]
            nodes[parent].setdefault('children', []).append(len(nodes))
        else:
            # 父不在保留集合：节点即根，局部 = 世界。世界矩阵可能带缩放（特效节点
            # 常见 0.01~200），必须先把缩放从旋转里拆出来，否则根旋转会算错，
            # 整套骨架被整体拧一下（症状：所有关节点 bind 误差相同）。
            M3 = Wg[:3, :3]
            sc = np.linalg.norm(M3, axis=0)
            sc[sc < 1e-9] = 1.0
            nd = {'name': scene.name_of_tr(tp),
                  'translation': [float(x) for x in Wg[:3, 3]],
                  'rotation': mat_to_quat(M3 / sc),
                  'scale': [float(x) for x in sc]}
            root_nodes.append(len(nodes))
        key2node[k] = len(nodes)
        nodes.append(nd)

    if verbose:
        print('  节点 %d（根 %d）' % (len(nodes), len(root_nodes)))

    # ---- 全局 skin（joints 只含骨节点，mesh 节点稍后追加在末尾）----
    n_bones = len(nodes)
    joints = list(range(n_bones))
    ibm = np.zeros((n_bones, 4, 4), dtype=np.float32)
    for k, ni in key2node.items():
        ibm[ni] = np.linalg.inv(key2world[k]).T.astype(np.float32)
    a_ibm = B.acc(B.view(ibm.reshape(-1).tobytes()), 5126, 'MAT4', len(joints))
    # skeleton 只是 glTF 的提示字段（不影响蒙皮计算），但别硬写某个英雄的骨名：
    # 先找 Bip001 Pelvis，再按 pelvis/hip/root 模糊找，最后退回 0 号关节。
    def _pick_skeleton():
        names = [(key2node[k], scene.name_of_tr(key2tr[k])) for k in order]
        for ni, nm in names:
            if nm == 'Bip001 Pelvis':
                return ni
        for kw in ('pelvis', 'hip', 'root'):
            for ni, nm in names:
                if kw in (nm or '').lower():
                    return ni
        return joints[0] if joints else -1

    # 展示型模型（西施 3200052308、3200050205 这类）没有 SMR，joints 会是空的。
    # 旧代码直接 joints[0] → IndexError，整个包输出 0 字节。
    skins = []
    if joints:
        skins = [{'joints': joints, 'skeleton': _pick_skeleton(),
                  'inverseBindMatrices': a_ibm}]

    def add_mesh(p, skinned_part=None):
        md = p['data']
        nv = len(md['verts'])
        if nv == 0:
            return
        va = np.asarray(md['verts'], dtype=np.float64)
        na = np.asarray(md['norms'], dtype=np.float64) if md['norms'] else None
        vh = np.hstack([va, np.ones((nv, 1))])
        out_v = None
        out_n = None
        jnt = wgt = None
        geom = md.get('geom') if skinned_part is not None else None

        if geom and geom.get('vertex_count') == nv:
            jidx = np.asarray(geom['joints'], dtype=np.int64)
            w = np.asarray(geom['weights'], dtype=np.float64).copy()
            w = np.clip(w, 0.0, None)
            ssum = w.sum(1, keepdims=True)
            ssum[ssum < 1e-8] = 1.0
            w = w / ssum
            hashes = list(geom['bone_hashes'])
            prefer = set(skinned_part['bone_pids'])
            hk = np.zeros(len(hashes), dtype=np.int64)
            nbad = 0
            for i, h in enumerate(hashes):
                k = resolve_hash(h, hindex, prefer=prefer)
                if k is None:
                    nbad += 1
                    k = 0
                hk[i] = k
            if nbad and verbose:
                print('    ! %s 有 %d 个骨骼 hash 解析不出，权重会缺失' % (p.get('name'), nbad))
            if len(hashes):
                jk = hk[np.clip(jidx, 0, len(hashes) - 1)]
            else:
                jk = jidx
            kl = np.array(sorted(key2node.keys()), dtype=np.int64)
            kpos = np.array([key2node[k] for k in kl], dtype=np.int64)
            where = np.clip(np.searchsorted(kl, jk), 0, max(0, len(kl) - 1))
            hit = (kl[where] == jk) if len(kl) else np.zeros_like(jk, dtype=bool)
            jglob = kpos[np.where(hit, where, 0)].astype(np.uint16)
            jnt = jglob
            wgt = w.astype(np.float32)

            # 顶点烘焙：v' = Σ w · (W_scene[骨] · BP_part[骨]) · v
            # BP 行序对应 SMR.m_Bones（p['bone_pids']），与 m_BoneNameHashes
            # **不是同一套下标**，所以必须按「骨 key」建表，不能按下标硬对。
            bp = md.get('bindpose') or []
            Mkey = {}
            for i, pid in enumerate(p.get('bone_pids') or []):
                if i >= len(bp):
                    break
                kk = lo32(pid)
                if kk in Mkey or kk not in key2tr:
                    continue
                Mkey[kk] = Wscene_all[key2tr[kk]] @ np.asarray(bp[i], dtype=np.float64).reshape(4, 4)
            kl2 = np.array(sorted(Mkey.keys()), dtype=np.int64)
            if len(kl2):
                kpos2 = np.array([key2node.get(k, 0) for k in kl2], dtype=np.int64)
                w2 = np.clip(np.searchsorted(kl2, jk), 0, len(kl2) - 1)
                h2 = (kl2[w2] == jk)
                kbody = np.stack([Mkey[k] for k in kl2])
                out_v = np.zeros((nv, 3))
                out_n = np.zeros((nv, 3)) if na is not None else None
                for kk in range(4):
                    Mk = kbody[np.where(h2[:, kk], w2[:, kk], 0)]
                    wv = w[:, kk, None] * np.where(h2[:, kk, None], 1.0, 0.0)
                    out_v += wv * (np.einsum('nij,nj->ni', Mk, vh)[:, :3])
                    if out_n is not None:
                        out_n += wv * (np.einsum('nij,nj->ni', Mk[:, :3, :3], na))
                nrm = np.linalg.norm(out_n, axis=1, keepdims=True)
                nrm[nrm < 1e-9] = 1.0
                out_n = out_n / nrm
                out_v = np.stack([-out_v[:, 0], out_v[:, 1], out_v[:, 2]], 1)
                if out_n is not None:
                    out_n = np.stack([-out_n[:, 0], out_n[:, 1], out_n[:, 2]], 1)
            else:
                out_v = np.stack([-va[:, 0], va[:, 1], va[:, 2]], 1)
                out_n = np.stack([-na[:, 0], na[:, 1], na[:, 2]], 1) if na is not None else None
            if verbose:
                print('    部件 %-34s nv=%5d hit=%.3f bp=%d bbox=%s..%s'
                      % ((p.get('name') or '')[:34], nv, float(hit.mean()), len(Mkey),
                         np.round(out_v.min(0), 2).tolist(), np.round(out_v.max(0), 2).tolist()))
        else:
            vg = np.stack([-va[:, 0], va[:, 1], va[:, 2]], 1)
            out_v = vg
            if na is not None:
                out_n = np.stack([-na[:, 0], na[:, 1], na[:, 2]], 1)

        attrs = {'POSITION': B.acc(B.view(np.asarray(out_v, dtype=np.float32).tobytes()),
                                  5126, 'VEC3', nv,
                                  [float(x) for x in out_v.min(0)],
                                  [float(x) for x in out_v.max(0)])}
        if out_n is not None:
            attrs['NORMAL'] = B.acc(B.view(np.asarray(out_n, dtype=np.float32).tobytes()),
                                    5126, 'VEC3', nv)
        if md['uvs']:
            ua = np.asarray(md['uvs'], dtype=np.float32)
            attrs['TEXCOORD_0'] = B.acc(B.view(ua.tobytes()), 5126, 'VEC2', nv)
        if jnt is not None:
            attrs['JOINTS_0'] = B.acc(B.view(np.ascontiguousarray(jnt).tobytes()),
                                      5123, 'VEC4', nv)
            attrs['WEIGHTS_0'] = B.acc(B.view(np.ascontiguousarray(wgt).tobytes()),
                                       5126, 'VEC4', nv)

        prims = []
        for (first, icount) in md['subs']:
            tri = md['idx'][first:first + icount]
            outi = []
            for k in range(0, len(tri) - 2, 3):
                outi.extend([tri[k + 2], tri[k + 1], tri[k]])   # X 镜像 → 绕序反转
            if not outi:
                continue
            prims.append({'attributes': dict(attrs),
                          'indices': B.acc(B.view(np.asarray(outi, dtype=np.uint32).tobytes()),
                                           5125, 'SCALAR', len(outi)),
                          'material': 0})
        if not prims:
            return
        meshes.append({'name': p['name'] or 'mesh', 'primitives': prims})
        mi = len(nodes)
        # 静态件带自己的世界矩阵（顶点已做 X 镜像，节点矩阵要 M·Wᵀ·M 共轭）
        nmat = identity4()
        if jnt is None and p.get('matrix') is not None:
            m = p['matrix']
            nmat = [(-v if (i == 0) != (j == 0) else v)
                    for i in range(4) for j, v in enumerate(m[i * 4:i * 4 + 4])]
        nd = {'name': (p['name'] or 'mesh') + '_mesh', 'mesh': len(meshes) - 1,
              'matrix': to_gltf_mat(nmat)}
        if jnt is not None:
            nd['skin'] = 0
        nodes.append(nd)
        root_nodes.append(mi)

    for p in skinned:
        add_mesh(p, p)
    for p in static:
        add_mesh(p, None)

    # ---- 根位移载体 ----
    # 非蒙皮部件（伞、披风、面饰这些静态件）是独立的场景根节点，骨架一动它们不跟。
    # 所以把「整段走位」从骨头提到所有根节点共同的父节点上：骨架自身回到原地，
    # 载体节点带整组一起走，世界结果与「骨头直接带位移」完全等价。
    root_wrapper = None
    if root_motion == 'anchor' and anim_clips and len(root_nodes) > 1:
        nodes.append({'name': 'CharacterRoot', 'children': list(root_nodes)})
        root_wrapper = len(nodes) - 1
        root_nodes = [root_wrapper]

    # ---- 动画 ----
    animations = []
    if anim_clips:
        animations = build_animations_v5(scene, hindex, key2node, key2tr, nodes,
                                         anim_clips, B, verbose,
                                         root_motion=root_motion,
                                         root_wrapper=root_wrapper)

    gltf = {
        'asset': {'version': '2.0', 'generator': 'qtsf-glb-exporter-v5'},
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
    odir = os.path.dirname(os.path.abspath(out_path))
    if odir and not os.path.isdir(odir):
        os.makedirs(odir, exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(js), 0x4E4F534A))
        f.write(js)
        f.write(struct.pack('<II', len(bin_data), 0x004E4942))
        f.write(bin_data)
    if verbose:
        print('GLB v5: %s  %.2f MB  nodes=%d meshes=%d skins=%d anims=%d'
              % (out_path, os.path.getsize(out_path) / 1048576,
                 len(nodes), len(meshes), len(skins), len(animations)))
    return gltf


def build_animations_v5(scene, hindex, key2node, key2tr, nodes, clips, B, verbose=True,
                        root_motion='anchor', root_wrapper=None):
    """曲线 = 绝对局部 TRS（t=0 == 场景 TRS），直接写到同名骨节点上。

    root_motion 决定平移通道怎么落进单角色资产：
      anchor（默认）—— 每条平移曲线整体挪一个常量，使其「最接近静止位」的那一帧正好落在
        静止位上。相对位移原样保留，入场/走位/跳跃都在；常量只吸收「片段作者空间」与
        「本场景摆位」的差值，且逐曲线独立求、幅度最小，摆动类骨骼不会被顶歪。
        跨度最大那条（整段走位）会被「提」到 root_wrapper 节点上，骨头本身回静止，
        这样非蒙皮的伞/披风/面饰会跟着一起走，不会人和伞分家。
      drop  —— 丢掉根节点平移与跨度 >4 的平移，得到原地动画（给需要 in-place 的引擎用）。
      raw   —— 原样写入，不做对齐（只用于对照排查）。
    """
    stat = collections.Counter()
    animations = []
    # 有父节点的索引集合：骨架根 = 没有父的那几个。
    has_parent = set()
    for nd in nodes:
        for c in nd.get('children', []):
            has_parent.add(c)
    # 父节点表（判「谁在最上层」用）
    parent_of = {}
    for i, nd in enumerate(nodes):
        for c in nd.get('children', []):
            parent_of[c] = i
    for clip in clips:
        chans, sams = [], []
        used = set()
        # 挑「走位载体」：平移轨道里层级最靠上、且上方没有别的平移轨道的那一个。
        # 只按跨度挑会挑错——伞柄骨 Prop2 的摆动跨度（12.75）比骨盆（10.79）还大。
        carrier, carrier_span = None, -1.0
        if root_wrapper is not None:
            cands = {}
            for trk in clip['tracks']:
                if trk['attr'] != 1:
                    continue
                _k = resolve_hash(trk['path'], hindex, must=key2node)
                if _k is None or _k not in key2node:
                    continue
                _v = np.asarray(trk['values'], dtype=np.float64)
                if not len(_v):
                    continue
                _v = np.stack([-_v[:, 0], _v[:, 1], _v[:, 2]], 1)
                _sp = float(np.abs(_v.max(0) - _v.min(0)).max())
                _ni = key2node[_k]
                cands[_ni] = max(cands.get(_ni, 0.0), _sp)
            for _ni, _sp in cands.items():
                p, topmost = parent_of.get(_ni), True
                while p is not None:
                    if p in cands:
                        topmost = False
                        break
                    p = parent_of.get(p)
                if topmost and _sp > carrier_span:
                    carrier, carrier_span = _ni, _sp
        for trk in clip['tracks']:
            # 动画路径 hash 同样会撞多套同构骨架，用「已保留的骨架节点」当候选集消歧
            k = resolve_hash(trk['path'], hindex, must=key2node)
            if k is None or k not in key2node:
                stat['track_nobone'] += 1
                continue
            ni = key2node[k]
            if (ni, trk['attr']) in used:
                if trk['attr'] == 1 and os.environ.get('HOK_ANIM_DEBUG'):
                    _v = np.asarray(trk['values'], dtype=np.float64)
                    print('  [DUP] 撞节点 %-26s path=%-12s span=%8.3f  （已占用，跳过）'
                          % (str(nodes[ni].get('name'))[:26], trk['path'],
                             float(np.abs(_v.max(0) - _v.min(0)).max()) if len(_v) else 0.0))
                stat['track_dup'] += 1
                continue
            used.add((ni, trk['attr']))
            times = np.asarray(trk['times'], dtype=np.float64)
            vals = np.asarray(trk['values'], dtype=np.float64)
            good = times > -1e30
            times, vals = times[good], vals[good]
            if len(times) < 1:
                continue
            path = {1: 'translation', 2: 'rotation', 3: 'scale'}[trk['attr']]
            if path == 'translation' and os.environ.get('HOK_ANIM_DEBUG'):
                _nm = str(nodes[ni].get('name'))[:30]
                _sp = float(np.abs(vals.max(0) - vals.min(0)).max())
                print('  [TRK] %-32s root=%-5s rest=%-26s span=%8.3f  first=%-26s last=%s'
                      % (_nm, ni not in has_parent,
                         np.round(nodes[ni].get('translation') or [0, 0, 0], 3),
                         _sp, np.round(vals[0], 3), np.round(vals[-1], 3)))
            out_ni = ni
            if path == 'translation':
                vals = np.stack([-vals[:, 0], vals[:, 1], vals[:, 2]], 1)
                rest = nodes[ni].get('translation')
                if root_motion == 'drop':
                    span = float(np.abs(vals.max(0) - vals.min(0)).max()) if len(vals) else 0.0
                    if ni not in has_parent:
                        stat['root_trans_dropped'] += 1
                        continue
                    if span > 4.0:
                        stat['big_trans_dropped'] += 1
                        continue
                    if rest is not None and len(vals):
                        vals = vals - (vals[0] - np.asarray(rest, dtype=np.float64))
                elif root_motion == 'anchor' and rest is not None and len(vals):
                    # 对齐到静止位：取「离静止位最近」的那一帧当锚点，只消除常量偏差。
                    # 这样走位/跳跃/入场都保留，且曲线本身形状一个点都不改。
                    r = np.asarray(rest, dtype=np.float64)
                    i0 = int(np.linalg.norm(vals - r, axis=1).argmin())
                    vals = vals + (r - vals[i0])
                    if ni == carrier and root_wrapper is not None:
                        # 整段走位提到公共父节点：骨头本身不发平移通道（回静止），
                        # 位移改由 CharacterRoot 承担，非蒙皮的伞/披风才会跟着走。
                        out_ni = root_wrapper
                        vals = vals - r
                        stat['root_motion_lifted'] += 1
                    else:
                        stat['trans_anchored'] += 1
                else:
                    stat['trans_raw'] += 1
            elif path == 'rotation':
                vals = np.stack([vals[:, 0], -vals[:, 1], -vals[:, 2], vals[:, 3]], 1)
                n = np.linalg.norm(vals, axis=1, keepdims=True)
                n[n < 1e-12] = 1.0
                vals = vals / n
            tv = B.view(np.asarray(times, dtype=np.float32).tobytes())
            tacc = B.acc(tv, 5126, 'SCALAR', len(times),
                         [float(times.min())], [float(times.max())])
            vv = B.view(np.ascontiguousarray(np.asarray(vals, dtype=np.float32)).tobytes())
            comp = vals.shape[1]
            vacc = B.acc(vv, 5126, 'VEC%d' % comp, len(times),
                         [float(x) for x in vals.min(0)], [float(x) for x in vals.max(0)])
            sams.append({'input': tacc, 'output': vacc})
            chans.append({'sampler': len(sams) - 1, 'target': {'node': out_ni, 'path': path}})
            stat[path] += 1
        if chans:
            animations.append({'name': clip.get('name') or 'clip',
                               'samplers': sams, 'channels': chans})
            stat['clip_ok'] += 1
        else:
            stat['clip_empty'] += 1
    if verbose:
        print('  动画 %d 段，通道 %s' % (len(animations), dict(stat)))
    return animations
