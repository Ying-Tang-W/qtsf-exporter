# -*- coding: utf-8 -*-
"""legacy_world.py —— 旧版(Unity5)传统曲线动画 → 新版 GLB，按「世界空间重定向」

为什么不能直接搬局部旋转：
  旧版公孙离(FBX Biped 骨轴) 与新版原版模型(重新绑定) 骨名相同，但每根骨的
  局部坐标轴朝向不同 —— 实测 Forearm 局部四元数差 121°、Hand 差 88°。
  直接覆盖 = 手臂举到头顶。

正确做法（与骨轴无关）：
  new_world(t)  = old_world(t) · inv(old_world_rest) · new_world_rest
  new_local(t)  = inv(parent_new_world(t)) · new_world(t)
  「骨骼世界朝向相对静止姿势的变化量」被完整保留，骨轴差异自动吸收。

用法:
  python legacy_world.py --bundle old.assetbundle --glb model.glb --out out.glb
                         [--only Idle,Run] [--fps 30] [--prefix LW_]
"""
import os, sys, argparse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from retarget_anim import read_glb, write_glb, Bin

# ------------------------------------------------------------------ 四元数 ---


def qmat(q):
    x, y, z, w = q
    n = np.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return np.eye(3)
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def qnorm(a):
    n = np.linalg.norm(a)
    return a / n if n > 1e-12 else np.array([0.0, 0.0, 0.0, 1.0])


def slerp(a, b, u):
    a = qnorm(a); b = qnorm(b)
    d = float(np.dot(a, b))
    if d < 0:
        b, d = -b, -d
    if d > 0.9995:
        return qnorm(a + u * (b - a))
    th = np.arccos(np.clip(d, -1, 1))
    return (np.sin((1 - u) * th) * a + np.sin(u * th) * b) / np.sin(th)


def mat2q(M):
    t = np.trace(M)
    if t > 0:
        s = np.sqrt(t + 1.0) * 2
        return np.array([(M[2, 1] - M[1, 2]) / s, (M[0, 2] - M[2, 0]) / s,
                         (M[1, 0] - M[0, 1]) / s, 0.25 * s])
    i = int(np.argmax(np.diag(M)))
    if i == 0:
        s = np.sqrt(1 + M[0, 0] - M[1, 1] - M[2, 2]) * 2
        return np.array([0.25 * s, (M[0, 1] + M[1, 0]) / s, (M[0, 2] + M[2, 0]) / s,
                         (M[2, 1] - M[1, 2]) / s])
    if i == 1:
        s = np.sqrt(1 + M[1, 1] - M[0, 0] - M[2, 2]) * 2
        return np.array([(M[0, 1] + M[1, 0]) / s, 0.25 * s, (M[1, 2] + M[2, 1]) / s,
                         (M[0, 2] - M[2, 0]) / s])
    s = np.sqrt(1 + M[2, 2] - M[0, 0] - M[1, 1]) * 2
    return np.array([(M[0, 2] + M[2, 0]) / s, (M[1, 2] + M[2, 1]) / s, 0.25 * s,
                     (M[1, 0] - M[0, 1]) / s])


def ortho(M):
    U, _, Vt = np.linalg.svd(M)
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1
        R = U @ Vt
    return R


def trs(t, q, s):
    M = np.eye(4)
    M[:3, :3] = qmat(q) @ np.diag(s)
    M[:3, 3] = t
    return M


# --------------------------------------------------------------- 旧版骨架 ---
def load_old(bundle):
    """name -> (father_name, localT, localR, localS)，旋转已做 X 镜像"""
    import UnityPy
    env = UnityPy.load(bundle)
    goname = {}
    for o in env.objects:
        if o.type.name == 'GameObject':
            try:
                goname[o.path_id] = o.read().m_Name
            except Exception:
                pass
    raw = {}
    for o in env.objects:
        if o.type.name != 'Transform':
            continue
        try:
            t = o.read()
            p, r, s = t.m_LocalPosition, t.m_LocalRotation, t.m_LocalScale
            raw[o.path_id] = {
                'go': t.m_GameObject.path_id,
                'f': t.m_Father.path_id if t.m_Father else 0,
                't': np.array([p.x, p.y, p.z], float),
                'r': np.array([r.x, r.y, r.z, r.w], float),
                's': np.array([s.x, s.y, s.z], float)}
        except Exception:
            pass

    # 同名骨可能有多套（不同 LOD 各有骨架）。优先用「蒙皮实际引用的那套」。
    bones = set()
    best_n = 0
    for o in env.objects:
        if o.type.name != 'SkinnedMeshRenderer':
            continue
        try:
            smr = o.read()
            bl = [b.path_id for b in (smr.m_Bones or [])]
            if len(bl) > best_n:
                best_n = len(bl)
                bones = set(bl)
        except Exception:
            pass
    print('  蒙皮骨骼 %d 根（取骨骼最多的 SMR）' % best_n)

    out = {}
    for pid, v in raw.items():
        nm = goname.get(v['go'])
        if not nm:
            continue
        if nm in out and (bones and pid not in bones):
            continue          # 已有同名且已有的是正选骨架，这次不是 -> 跳过
        fv = raw.get(v['f'])
        fn = goname.get(fv['go']) if fv else None
        out[nm] = (fn, np.array([-v['t'][0], v['t'][1], v['t'][2]]),
                   np.array([v['r'][0], -v['r'][1], -v['r'][2], v['r'][3]]),
                   v['s'])
    return out


def world_rest(old):
    W = {}

    def get(nm, d=0):
        if nm in W:
            return W[nm]
        if d > 40 or nm not in old or nm in W:
            return np.eye(4)
        fn, t, r, s = old[nm]
        L = trs(t, qnorm(r), s)
        M = L if fn not in old else get(fn, d + 1) @ L
        W[nm] = M
        return M

    for nm in old:
        get(nm)
    return W


# ------------------------------------------------------------------ 采样 ---
def keys_of(rc):
    out = []
    for k in rc.m_Curve:
        v = k.value
        q = np.array([v.x, -v.y, -v.z, v.w], float)
        out.append((float(k.time), qnorm(q)))
    out.sort(key=lambda x: x[0])
    return out


def sample(keys, t):
    if not keys:
        return None
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    lo, hi = 0, len(keys) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if keys[mid][0] <= t:
            lo = mid
        else:
            hi = mid
    t0, v0 = keys[lo]
    t1, v1 = keys[hi]
    u = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
    return slerp(v0, v1, u)


def main():
    ap_ = argparse.ArgumentParser()
    ap_.add_argument('--bundle', required=True)
    ap_.add_argument('--skel', default=None,
                     help='提供旧版骨架 rest 的包（曲线包里没有骨架时用）')
    ap_.add_argument('--glb', required=True)
    ap_.add_argument('--out', required=True)
    ap_.add_argument('--only', default='')
    ap_.add_argument('--fps', type=int, default=30)
    ap_.add_argument('--prefix', default='LW_')
    a = ap_.parse_args()

    old = load_old(a.skel or a.bundle)
    OW = world_rest(old)
    print('旧版 Transform %d，世界矩阵 %d' % (len(old), len(OW)))

    js, bn = read_glb(a.glb)
    nodes, parent, idx = {}, {}, {}
    for i, nd in enumerate(js['nodes']):
        nm = nd.get('name')
        if not nm or nm in nodes:
            continue
        nodes[nm] = {'t': np.array(nd.get('translation', [0, 0, 0]), float),
                     'q': np.array(nd.get('rotation', [0, 0, 0, 1]), float),
                     's': np.array(nd.get('scale', [1, 1, 1]), float)}
        idx[nm] = i
        for c in nd.get('children', []):
            cn = js['nodes'][c].get('name')
            if cn:
                parent[cn] = nm
    GW = {}

    def gget(nm, d=0):
        if nm in GW:
            return GW[nm]
        if d > 40 or nm not in nodes:
            return np.eye(4)
        v = nodes[nm]
        L = trs(v['t'], v['q'], v['s'])
        fn = parent.get(nm)
        M = L if fn is None else gget(fn, d + 1) @ L
        GW[nm] = M
        return M

    for nm in nodes:
        gget(nm)

    hit = [nm for nm in nodes if nm in OW]
    print('骨名命中 %d / 新版 %d' % (len(hit), len(nodes)))

    # 拓扑序（父先子后）
    order = []

    def walk(nm, d=0):
        order.append(nm)
        for cn in [k for k, v in parent.items() if v == nm]:
            walk(cn, d + 1)

    roots = [nm for nm in nodes if nm not in parent]
    for r in roots:
        walk(r)

    import UnityPy
    env = UnityPy.load(a.bundle)
    want = set(x.strip() for x in a.only.split(',') if x.strip())
    B = Bin(js, bn)
    made = 0
    for o in env.objects:
        if o.type.name != 'AnimationClip':
            continue
        c = o.read()
        if want and c.m_Name not in want:
            continue
        curves = {}
        dur = 0.0
        for rc in (c.m_RotationCurves or []):
            ks = keys_of(rc.curve)
            if ks:
                curves[rc.path.split('/')[-1]] = ks
                dur = max(dur, ks[-1][0])
        if dur <= 0 or not curves:
            continue
        n = max(2, int(round(dur * a.fps)) + 1)
        times = np.linspace(0.0, dur, n)

        # 每帧：旧版世界旋转 -> 新版目标世界 -> 局部四元数
        out = {nm: np.zeros((n, 4)) for nm in order}
        for fi, t in enumerate(times):
            # 1) 旧版当前帧世界旋转
            RO = {}

            def old_w(nm, d=0):
                if nm in RO:
                    return RO[nm]
                if d > 40 or nm not in OW:
                    return np.eye(3)
                fn = old[nm][0]
                Rp = old_w(fn, d + 1) if fn in OW else np.eye(3)
                q = sample(curves.get(nm), t)
                if q is None:
                    q = mat2q(ortho(np.linalg.inv(OW[fn])[:3, :3] @ OW[nm][:3, :3])) \
                        if fn in OW else mat2q(ortho(OW[nm][:3, :3]))
                R = Rp @ qmat(q)
                RO[nm] = R
                return R

            for nm in OW:
                old_w(nm)

            # 2) 新版逐节点
            RW = {}
            for nm in order:
                fn = parent.get(nm)
                Rp = RW[fn] if fn else np.eye(3)
                if nm in RO and nm in OW:
                    target = RO[nm] @ np.linalg.inv(ortho(OW[nm][:3, :3])) \
                        @ ortho(GW[nm][:3, :3])
                    try:
                        Rl = np.linalg.inv(Rp) @ target
                    except np.linalg.LinAlgError:
                        Rl = target
                    q = qnorm(mat2q(ortho(Rl)))
                else:
                    q = qnorm(nodes[nm]['q'])
                RW[nm] = Rp @ qmat(q)
                out[nm][fi] = q

        chans, sams = [], []
        for nm in order:
            if nm not in RO:
                continue
            v = out[nm]
            for k in range(1, len(v)):
                if np.dot(v[k], v[k - 1]) < 0:
                    v[k] = -v[k]
            ti = B.push(np.asarray(times, dtype=np.float32), 5126, 'SCALAR', n, True)
            vi = B.push(np.ascontiguousarray(v, dtype=np.float32), 5126, 'VEC4', n)
            sams.append({'input': ti, 'output': vi})
            chans.append({'sampler': len(sams) - 1,
                          'target': {'node': idx[nm], 'path': 'rotation'}})
        if chans:
            js.setdefault('animations', []).append(
                {'name': a.prefix + c.m_Name, 'samplers': sams, 'channels': chans})
            made += 1
            print('  %-14s %.2fs 通道 %d' % (c.m_Name, dur, len(chans)))
    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(a.out, js, bn)
    print('写入 %d 段 -> %s' % (made, a.out))


if __name__ == '__main__':
    main()
