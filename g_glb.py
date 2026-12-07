# -*- coding: utf-8 -*-
"""
g_glb.py —— 骨骼 + 蒙皮网格导出为 glTF/GLB（Blender: File > Import > glTF 2.0）

原理：
  1. Transform 树（GameObject 名 + m_LocalPosition/Rotation/Scale）→ 骨骼节点
  2. SkinnedMeshRenderer：从对象原始字节尾部回扫出 [Mesh PPtr][骨骼数][骨骼 PPtr 数组]
     [BlendShape 数][RootBone]，骨骼顺序与 Mesh.m_BindPose 一一对应（数量已验证相等）
  3. 蒙皮权重被游戏剥离（m_Skin 为空）→ 用「最近骨骼」自动近似（刚性绑定）
  4. 坐标转换：Unity 左手 → glTF 右手，X 轴镜像
     位置 (-x,y,z)，法线 (-x,y,z)，平移 (-tx,ty,tz)，四元数 (qx,-qy,-qz,qw)，
     三角形绕序反转，逆绑定矩阵 IBM' = R·IBM·R（i==0 xor j==0 变号）
"""
import os, sys, json, struct, collections
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import t_sf
from UnityPy.helpers.MeshHelper import MeshHandler

BASE = os.path.dirname(os.path.abspath(__file__))


def vtuple(sf):
    v = sf.unity_version.replace("f", ".").replace("a", ".").replace("b", ".").replace("c", ".").replace("p", ".")
    parts = [int(x) for x in v.split(".") if x.isdigit()][:4]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts)


def pptr(raw, off):
    return struct.unpack_from("<i", raw, off)[0], struct.unpack_from("<Q", raw, off + 4)[0]


# ---------------------------------------------------------------- 场景 -------

class Scene:
    """Transform 树 + GameObject 名"""

    def __init__(self, sf):
        self.sf = sf
        self.go_name = {}
        self.tr_pos = {}
        self.tr_go = {}
        self.father = {}
        self.kids = collections.defaultdict(list)
        for pid, o in sf.objects.items():
            if o.class_id == 1:
                try:
                    self.go_name[pid] = o.read().m_Name
                except Exception:
                    pass
            elif o.class_id == 4:
                t = o.read()
                p, q = t.m_LocalPosition, t.m_LocalRotation
                s = getattr(t, "m_LocalScale", None)
                self.tr_pos[pid] = ((p.x, p.y, p.z), (q.x, q.y, q.z, q.w),
                                    (s.x, s.y, s.z) if s else (1.0, 1.0, 1.0))
                gid = t.m_GameObject.path_id if t.m_GameObject else 0
                self.tr_go[pid] = gid
                fpid = t.m_Father.path_id if t.m_Father else 0
                self.father[pid] = fpid
                self.kids[fpid].append(pid)

    def name_of_tr(self, pid):
        return self.go_name.get(self.tr_go.get(pid, 0), "bone_%x" % (pid & 0xFFFF))

    def root_trs(self):
        return [p for p in self.tr_pos if self.father.get(p, 0) not in self.tr_pos]

    def world_mat(self, pid):
        """Unity 行主序 4x4 世界矩阵（T*R*S）"""
        pos, q, s = self.tr_pos[pid]
        return trs_to_mat(pos, q, s)

    def world_of_chain(self, pid):
        cur = pid
        m = identity4()
        while cur:
            m = mat_mul(self.world_mat(cur), m)
            cur = self.father.get(cur, 0)
        return m


class MergedScene(Scene):
    """跨文件合并的 Transform 树（骨骼可能引用其它文件里的 rig 预制体）

    合并会把所有 SF 的对象塞进一张按 pathID 索引的大表，等于「不分文件，全都当同一个
    池子」。这绕开了「PPtr 的 m_FileID 指向哪个文件」这个难题（王者的 m_External
    pathName 从第二条起全是空串，按 fileID 找文件根本找不到），但代价是**不同文件里
    同 pathID 的对象会撞车**，撞了就是静默串号 —— 最难查的一类 bug。

    实测撞车确实存在（群里已在 MonoScript 上撞过；王者存在同 pathID 的不同对象）。
    这里不改成 (fileID, pathID) 复合键（那要连带改 PPtr 解析全链，风险远大于收益），
    只做两件事：
      1. 首次撞车时记进 self.collisions，build 时打印前几条；
      2. 保留「先来先赢」的原行为，保证既有产物逐字节不变。
    """

    def __init__(self, main_sf, all_sfs):
        super().__init__(main_sf)
        self.collisions = []          # [(kind, pid, 先到的 sf 名, 后来的 sf 名)]
        self._src = {}                # pid -> sf.name（只为碰撞报告服务）
        for pid in self.tr_pos:
            self._src[pid] = getattr(main_sf, 'name', '?')
        for sf in all_sfs:
            if sf is main_sf:
                continue
            sfname = getattr(sf, 'name', '?')
            for pid, o in sf.objects.items():
                if o.class_id == 1:
                    if pid in self.go_name:
                        self._note('GameObject', pid, sfname)
                    else:
                        try:
                            self.go_name[pid] = o.read().m_Name
                            self._src[pid] = sfname
                        except Exception:
                            pass
                elif o.class_id == 4:
                    if pid in self.tr_pos:
                        self._note('Transform', pid, sfname)
                        continue
                    # 大包里会有 typetree 读不出来的对象（实测 3200000000 的 8122 个 SF
                    # 中存在 EOFError: read_int out of bounds）。一条读不了不该让整包失败 ——
                    # Transform 只是拼骨架用的，读不出就跳过并计数，由调用方决定要不要在意。
                    try:
                        t = o.read()
                        p, q = t.m_LocalPosition, t.m_LocalRotation
                        s = getattr(t, "m_LocalScale", None)
                    except Exception:
                        self._note('TransformUnreadable', pid, sfname)
                        continue
                    self.tr_pos[pid] = ((p.x, p.y, p.z), (q.x, q.y, q.z, q.w),
                                        (s.x, s.y, s.z) if s else (1.0, 1.0, 1.0))
                    gid = t.m_GameObject.path_id if t.m_GameObject else 0
                    self.tr_go[pid] = gid
                    fpid = t.m_Father.path_id if t.m_Father else 0
                    self.father[pid] = fpid
                    self.kids[fpid].append(pid)
                    self._src[pid] = sfname

    def _note(self, kind, pid, later_sf):
        if len(self.collisions) < 200:
            self.collisions.append((kind, pid, self._src.get(pid, '?'), later_sf))

    def report_collisions(self, verbose=True):
        """撞车是「可能串号」的信号，必须让人看见，不能沉默。"""
        if not self.collisions:
            return 0
        if verbose:
            print('  ! pathID 跨 SF 撞车 %d 处（保留先到者，可能串号）:'
                  % len(self.collisions))
            seen = set()
            for kind, pid, a, b in self.collisions:
                key = (kind, a, b)
                if key in seen:
                    continue
                seen.add(key)
                print('      %-12s pid=%d  %s → %s' % (kind, pid, a, b))
                if len(seen) >= 6:
                    break
        return len(self.collisions)


def identity4():
    return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def quat_to_mat(q):
    x, y, z, w = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return [1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy), 0,
            2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx), 0,
            2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy), 0,
            0, 0, 0, 1]


def trs_to_mat(pos, q, s):
    R = quat_to_mat(q)
    s4 = (list(s) + [1.0, 1.0, 1.0, 1.0])[:4]
    m = [R[i * 4 + j] * s4[j] for i in range(4) for j in range(4)]
    m[3], m[7], m[11] = pos[0], pos[1], pos[2]
    return m


def mat_mul(a, b):
    return [sum(a[i * 4 + k] * b[k * 4 + j] for k in range(4))
            for i in range(4) for j in range(4)]


def mat_vec(m, v):
    x, y, z = v
    return (m[0] * x + m[1] * y + m[2] * z + m[3],
            m[4] * x + m[5] * y + m[6] * z + m[7],
            m[8] * x + m[9] * y + m[10] * z + m[11])


def mat_inv(m):
    A = [m[i * 4:i * 4 + 4] for i in range(4)]

    def sub(mat, i, j):
        return [row[:j] + row[j + 1:] for row in (mat[:i] + mat[i + 1:])]

    def det3(m3):
        return (m3[0][0] * (m3[1][1] * m3[2][2] - m3[1][2] * m3[2][1])
                - m3[0][1] * (m3[1][0] * m3[2][2] - m3[1][2] * m3[2][0])
                + m3[0][2] * (m3[1][0] * m3[2][1] - m3[1][1] * m3[2][0]))

    det = (A[0][0] * det3(sub(A, 0, 0)) - A[0][1] * det3(sub(A, 0, 1))
           + A[0][2] * det3(sub(A, 0, 2)) - A[0][3] * det3(sub(A, 0, 3)))
    if abs(det) < 1e-12:
        return None
    cof = []
    for i in range(4):
        for j in range(4):
            sg = -1 if (i + j) % 2 else 1
            cof.append(sg * det3(sub(A, i, j)))
    return [cof[j * 4 + i] / det for i in range(4) for j in range(4)]


def matrix4x4_to_list(mobj):
    """UnityPy Matrix4x4 → 行主序 16 列表。
    Unity 序列化顺序为 e00,e10,e20,e30,e01,...（列主序平铺），
    所以按属性名顺序读出后正是行主语义的第 i 列。"""
    names = ("e00", "e10", "e20", "e30", "e01", "e11", "e21", "e31",
             "e02", "e12", "e22", "e32", "e03", "e13", "e23", "e33")
    seq = [getattr(mobj, n) for n in names]
    # seq[k] 按存储顺序；行主序矩阵 m[row*4+col]：
    # 存储顺序是列主序：第 col 列的 4 个行值
    out = [0.0] * 16
    for k, v in enumerate(seq):
        col, row = divmod(k, 4)
        out[row * 4 + col] = float(v)
    return out


# ---------------------------------------------------------------- SMR 回扫 ---

def decode_smr(raw, mesh_registry=None, expect_bones=None):
    """尾部回扫：[Mesh PPtr][骨骼数][骨骼数组][BS 数][RootBone][AABB][dirty]
    mesh_registry: {mesh path_id: bindpose 数量} —— 用于自验证候选结构
    expect_bones: 可选强制骨骼数"""
    n = len(raw)
    rb_off = n - 40
    if rb_off < 60:
        return None
    rb = pptr(raw, rb_off)
    if rb[1] == 0:
        return None
    cands = []
    for bs in range(0, 9):
        bs_pos = rb_off - 4 - 4 * bs
        if bs_pos < 60:
            break
        if struct.unpack_from("<I", raw, bs_pos)[0] != bs:
            continue
        for cnt in range(1, 400):
            cnt_pos = bs_pos - 4 - 12 * cnt
            if cnt_pos < 60:
                break
            if struct.unpack_from("<I", raw, cnt_pos)[0] != cnt:
                continue
            if expect_bones is not None and cnt != expect_bones:
                continue
            good = all(
                (lambda fp: fp[0] <= 50 and fp[1] != 0)(pptr(raw, cnt_pos + 4 + 12 * k))
                for k in range(cnt))
            if not good:
                continue
            mesh = pptr(raw, cnt_pos - 12)
            # mesh 的 fileID 上限：原本写死 50（假设「一个包不超过 50 个 SF」）。
            # 展示包不满足这个假设 —— 实测 `3201990402` 有 109 个 SF，SMR 的 m_Mesh
            # fileID 直接给到 64，被这条挡掉，结果 33 个 SMR 全部解析失败、整包零蒙皮件。
            # 这里放宽到 512：只用来排除「明显不是 PPtr 的噪声值」，不再假装能判断文件数。
            if mesh[0] > 512 or mesh[1] == 0:
                continue
            bones = [pptr(raw, cnt_pos + 4 + 12 * k) for k in range(cnt)]
            cands.append({"mesh": mesh, "bones": bones, "root": rb, "bs": bs,
                          "cnt": cnt, "cnt_pos": cnt_pos})
    if not cands:
        return None
    if mesh_registry is not None:
        for c in cands:
            nb = mesh_registry.get(c["mesh"][1])
            if nb is not None and nb == c["cnt"]:
                return c          # mesh 指针指向真实网格且骨骼数=BindPose 数
        for c in cands:
            if c["mesh"][1] in mesh_registry:
                return c
    return cands[0]


# ---------------------------------------------------------------- 网格 -------

def _decode_indices(m):
    """自己解索引：UnityPy 的 MeshHandler 在部分版本上不填 m_IndexBuffer
    （西施 52308_XiShi_Face_High 这类：m_IndexBuffer 有 43668 字节，handler 却给空），
    结果是 indexCount 明明 21834 却判成 0 三角面 → 整个部件 0 顶点被丢掉。
    这里按 m_IndexFormat（0=UInt16, 1=UInt32）直接读字节，与副网格 firstByte 对齐。
    """
    raw = getattr(m, 'm_IndexBuffer', None)
    if not raw:
        return None, None
    fmt = getattr(m, 'm_IndexFormat', 0) or 0
    u16 = (fmt == 0)
    bpi = 2 if u16 else 4
    n = len(raw) // bpi
    idx = np.frombuffer(bytes(raw[:n * bpi]),
                        dtype='<u2' if u16 else '<u4').astype(np.uint32).tolist()
    subs = [(sm.firstByte // bpi, sm.indexCount) for sm in (m.m_SubMeshes or [])]
    bv = [int(getattr(sm, 'baseVertex', 0) or 0) for sm in (m.m_SubMeshes or [])]
    if any(bv):
        print('  ! 副网格带 baseVertex，已按 0 处理: %s' % bv[:6])
    return idx, subs


def mesh_data(sf, ver, m):
    h = MeshHandler(m, version=ver, endianess=sf.header.endian)
    h.process()
    idx = list(h.m_IndexBuffer or [])
    if idx:
        subs = [(sm.firstByte // (2 if h.m_Use16BitIndices else 4), sm.indexCount)
                for sm in (m.m_SubMeshes or [])]
    else:
        idx2, subs2 = _decode_indices(m)
        if idx2:
            idx, subs = idx2, subs2
        else:
            subs = [(sm.firstByte // 2, sm.indexCount) for sm in (m.m_SubMeshes or [])]
    bp = [matrix4x4_to_list(b) for b in (m.m_BindPose or [])]

    # ---- 真实蒙皮权重 ----
    # 两条存储路径都要覆盖：
    #   a) m_VertexData 的 channel 12/13（王昭君这类）
    #   b) m_CompressedMesh（廉颇这类，VertexCount=0/ch12 为空，5-bit 量化 weight/31）
    # MeshHandler 两者都解，索引都是 m_BoneNameHashes 的局部下标（CRC32 骨骼路径），
    # 与 SMR.m_Bones / m_BindPose 数组**不是同一套**。之前不读这里、改用"最近骨刚性"
    # 伪造权重，就是各部件拐弯、袖子/裙摆拧花的根因。
    geom = None
    nverts = len(h.m_Vertices or [])
    hbw = getattr(h, 'm_BoneWeights', None)
    hbi = getattr(h, 'm_BoneIndices', None)
    hashes = list(getattr(m, 'm_BoneNameHashes', None) or [])
    if hbw is not None and hbi is not None and nverts and hashes \
            and len(hbw) == nverts and len(hbi) == nverts:
        W = np.zeros((nverts, 4), dtype=np.float32)
        J = np.zeros((nverts, 4), dtype=np.uint32)
        for i in range(nverts):
            w = hbw[i]
            j = hbi[i]
            for k in range(min(4, len(w))):
                W[i, k] = float(w[k])
                J[i, k] = int(j[k]) if k < len(j) else 0
        geom = {'vertex_count': nverts, 'weights': W, 'joints': J,
                'bone_hashes': hashes}
    if geom is None:
        try:
            import qts_skin_weights as _QSW
            geom = _QSW.decode_weights(m)
        except Exception as e:
            print('  ! 权重解码失败 %s: %s' % (m.m_Name, e))
            geom = None

    return {"name": m.m_Name,
            "verts": [(v[0], v[1], v[2]) for v in h.m_Vertices],
            "norms": [(v[0], v[1], v[2]) for v in h.m_Normals] if h.m_Normals else None,
            "uvs": [(v[0], v[1]) for v in h.m_UV0] if h.m_UV0 else None,
            "idx": idx, "subs": subs, "bindpose": bp, "geom": geom}


# ---------------------------------------------------------------- GLB -------

class GlbBuilder:
    def __init__(self):
        self.bin = bytearray()
        self.views = []
        self.accessors = []

    def _pad(self):
        while len(self.bin) % 4:
            self.bin.append(0)

    def view(self, data, target=None):
        self._pad()
        off = len(self.bin)
        self.bin.extend(data)
        v = {"buffer": 0, "byteOffset": off, "byteLength": len(data)}
        if target:
            v["target"] = target
        self.views.append(v)
        return len(self.views) - 1

    def acc(self, view, ctype, comp, count, mn=None, mx=None):
        a = {"bufferView": view, "componentType": ctype, "count": count, "type": comp}
        if mn is not None:
            a["min"] = mn
            a["max"] = mx
        self.accessors.append(a)
        return len(self.accessors) - 1

    def finish(self):
        self._pad()
        return bytes(self.bin)


def mirror_ibm(m):
    """R·M·R，R=diag(-1,1,1)：i==0 xor j==0 的元素变号"""
    return [(-v if (i == 0) != (j == 0) else v) for i, j, v in
            ((i, j, m[i * 4 + j]) for i in range(4) for j in range(4))]


def to_gltf_mat(m):
    """行主序 16 列表 → glTF 列主序（即转置平铺）。
    glTF 的 node.matrix 与 MAT4 访问器均按列主序存储：
    out[col*4+row] = m[row*4+col]，平移应落在 m[12:15] 位置。"""
    return [m[j * 4 + i] for i in range(4) for j in range(4)]


def export_glb(scene, parts, out_path, verify_csv=None):
    """parts: [{name, data(mesh_data), bone_pids(可部分解析), go_tr}] → GLB 文件
    骨骼世界矩阵由 BindPose 推导：W_i = M_go · B_i^-1（B_i = 逆绑定矩阵）
    即使骨架父级缺失（公共 rig 不在包内），骨骼位置也精确。"""
    B = GlbBuilder()

    # 网格 GO 世界矩阵（缺失时按单位阵处理）
    def go_matrix(p):
        if p.get("go_tr"):
            return scene.world_of_chain(p["go_tr"])
        return identity4()

    nodes = []
    meshes = []
    skins = []
    ibm_data = []
    scene_nodes = []

    for pi, p in enumerate(parts):
        md = p["data"]
        M = go_matrix(p)
        # 已解析的骨骼（pid + 对应 bindpose 行）
        pairs = []
        for i, bpid in enumerate(p["bone_pids"]):
            if i < len(md["bindpose"]):
                pairs.append((bpid, md["bindpose"][i]))
        nb = len(pairs)
        nv = len(md["verts"])
        va_raw = np.asarray(md["verts"], dtype=np.float32)      # 原始（Unity 空间）
        va = np.stack([-va_raw[:, 0], va_raw[:, 1], va_raw[:, 2]], 1)  # 镜像 X

        # 骨骼 bind 世界位置（网格空间）用于最近骨骼权重
        bpos = []
        for _, bp in pairs:
            iv = mat_inv(bp)
            bpos.append(mat_vec(iv, (0.0, 0.0, 0.0)) if iv else (0.0, 0.0, 0.0))
        ba = np.asarray(bpos, dtype=np.float32) if bpos else np.zeros((1, 3), np.float32)
        d2 = ((va[:, None, :] - ba[None, :, :]) ** 2).sum(-1)
        nearest = d2.argmin(1).astype(np.uint16)
        jnt = np.zeros((nv, 4), dtype=np.uint16)
        wgt = np.zeros((nv, 4), dtype=np.float32)
        jnt[:, 0] = nearest
        wgt[:, 0] = 1.0
        a_j = B.acc(B.view(jnt.tobytes()), 5123, "VEC4", nv)
        a_w = B.acc(B.view(wgt.tobytes()), 5126, "VEC4", nv)
        a_v = B.acc(B.view(va.tobytes()), 5126, "VEC3", nv,
                    [float(x) for x in va.min(0)], [float(x) for x in va.max(0)])
        prim_attrs = {"POSITION": a_v, "JOINTS_0": a_j, "WEIGHTS_0": a_w}
        if md["norms"]:
            na_raw = np.asarray(md["norms"], dtype=np.float32)
            na = np.stack([-na_raw[:, 0], na_raw[:, 1], na_raw[:, 2]], 1)
            prim_attrs["NORMAL"] = B.acc(B.view(na.tobytes()), 5126, "VEC3", nv)
        if md["uvs"]:
            ua = np.asarray(md["uvs"], dtype=np.float32)
            prim_attrs["TEXCOORD_0"] = B.acc(B.view(ua.tobytes()), 5126, "VEC2", nv)
        prims = []
        for (first, icount) in md["subs"]:
            tri = md["idx"][first:first + icount]
            out = []
            for k in range(0, len(tri) - 2, 3):
                out.extend([tri[k + 2], tri[k + 1], tri[k]])   # 绕序反转
            ab = B.view(np.asarray(out, dtype=np.uint32).tobytes())
            prims.append({"attributes": dict(prim_attrs),
                          "indices": B.acc(ab, 5125, "SCALAR", len(out)),
                          "material": 0})
        meshes.append({"name": p["name"], "primitives": prims})

        # 骨骼节点：世界矩阵直接来自 bindpose（镜像后挂到场景根）
        joint_nodes = []
        M_mir = mirror_ibm(M)
        for bpid, bp in pairs:
            W = mat_mul(M, mat_inv(bp))          # Unity 场景空间
            Wm = mirror_ibm(W)                    # R·W·R
            ni = len(nodes)
            nodes.append({"name": scene.name_of_tr(bpid) if bpid in scene.tr_pos
                          else "bone_%x" % (bpid & 0xFFFF),
                          "matrix": to_gltf_mat(Wm)})
            joint_nodes.append(ni)
        # 网格节点：写世界矩阵 R·M·R（顶点为镜像后的网格空间坐标，
        # N·(R·v) = R·M·v 即 bind 姿态世界位置；蒙皮引擎会忽略此矩阵，仅用于静态预览/校验）
        mi = len(nodes)
        nodes.append({"name": p["name"] + "_mesh", "mesh": pi, "skin": pi,
                      "matrix": to_gltf_mat(M_mir)})
        skins.append({"joints": joint_nodes, "skeleton": joint_nodes[0] if joint_nodes else 0})
        scene_nodes.append(mi)
        scene_nodes.extend(joint_nodes)   # 关节节点也挂到场景根（否则骨骼不在场景图内）

        # IBM（= Unity bindpose，镜像 + glTF 列主序）
        for _, bp in pairs:
            ibm_data.extend(to_gltf_mat(mirror_ibm(bp)))

    for sk in skins:
        sk["inverseBindMatrices"] = B.acc(B.view(np.asarray(ibm_data, dtype=np.float32).tobytes()),
                                          5126, "MAT4", len(sk["joints"]))

    gltf = {
        "asset": {"version": "2.0", "generator": "qtsf-glb-exporter"},
        "scene": 0,
        "scenes": [{"nodes": scene_nodes}],
        "nodes": nodes,
        "meshes": meshes,
        "skins": skins,
        "materials": [{"name": "default",
                       "pbrMetallicRoughness": {"baseColorFactor": [0.85, 0.85, 0.85, 1.0],
                                                "metallicFactor": 0.0, "roughnessFactor": 0.8},
                       "doubleSided": True}],
        "accessors": B.accessors,
        "bufferViews": B.views,
        "buffers": [{"byteLength": 0}],
    }
    bin_data = B.finish()
    gltf["buffers"][0]["byteLength"] = len(bin_data)

    js = json.dumps(gltf, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    while len(js) % 4:
        js += b" "
    pad = (4 - len(bin_data) % 4) % 4
    bin_data += b"\x00" * pad
    total = 12 + 8 + len(js) + 8 + len(bin_data)
    with open(out_path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A))
        f.write(js)
        f.write(struct.pack("<II", len(bin_data), 0x004E4942))
        f.write(bin_data)
    print("GLB:", out_path, "%.2f MB" % (os.path.getsize(out_path) / 1048576))
    return gltf
