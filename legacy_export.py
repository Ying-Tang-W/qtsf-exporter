# -*- coding: utf-8 -*-
"""legacy_export.py —— 从「旧版 assetbundle」里导出传统曲线动画并注入 GLB

旧版（Unity 5.x 打包）的 AnimationClip 是 legacy 形式：
    m_RotationCurves / m_PositionCurves / m_ScaleCurves
每条曲线带可读的 path（如 "Bip001 Pelvis"）和完整关键帧（time + value + 切线）。
没有肌肉压缩、没有量化，可以按 30fps 采样后直接写成 glTF 动画。

用法：
  python legacy_export.py --bundle x.assetbundle --glb model.glb --out out.glb
                          [--only Idle,Run] [--fps 30] [--prefix LEG_]
"""
import os, sys, json, argparse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from retarget_anim import read_glb, write_glb, Bin


def _to_vec(v):
    for names in (('x', 'y', 'z', 'w'), ('X', 'Y', 'Z', 'W')):
        if all(hasattr(v, n) for n in names[:3]):
            out = []
            for n in names:
                if hasattr(v, n):
                    out.append(float(getattr(v, n)))
            return out
    if hasattr(v, '__iter__'):
        return [float(x) for x in v]
    raise TypeError('无法转换 %r' % (v,))


def _keys(curve):
    return [(float(k.time), _to_vec(k.value)) for k in curve.m_Curve]


def _slerp(a, b, t):
    a = np.asarray(a, float); b = np.asarray(b, float)
    d = float(np.dot(a, b))
    if d < 0:
        b = -b; d = -d
    if d > 0.9995:
        r = a + t * (b - a)
        n = np.linalg.norm(r)
        return r / n if n > 1e-9 else r
    th = np.arccos(np.clip(d, -1, 1))
    s = np.sin(th)
    return (np.sin((1 - t) * th) * a + np.sin(t * th) * b) / s


def _lerp3(a, b, t):
    return np.asarray(a, float) * (1 - t) + np.asarray(b, float) * t


def sample(curves, duration, fps, kind):
    n = max(2, int(round(duration * fps)) + 1)
    times = np.linspace(0.0, duration, n)
    out = np.zeros((n, 4 if kind == 'rotation' else 3))
    for i, t in enumerate(times):
        if not curves:
            out[i] = [0, 0, 0, 1] if kind == 'rotation' else [0, 0, 0]
            continue
        # 找区间
        lo = 0
        hi = len(curves) - 1
        if t <= curves[0][0]:
            v = curves[0][1]
        elif t >= curves[-1][0]:
            v = curves[-1][1]
        else:
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if curves[mid][0] <= t:
                    lo = mid
                else:
                    hi = mid
            t0, v0 = curves[lo]; t1, v1 = curves[hi]
            u = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
            v = _slerp(v0, v1, u) if kind == 'rotation' else _lerp3(v0, v1, u)
        out[i] = list(v)
    return times, out


def build_clip(c, fps):
    rots = {r.path: _keys(r.curve) for r in (c.m_RotationCurves or [])}
    poss = {p.path: _keys(p.curve) for p in (c.m_PositionCurves or [])}
    scls = {s.path: _keys(s.curve) for s in (c.m_ScaleCurves or [])}
    dur = 0.0
    for d in (rots, poss, scls):
        for ks in d.values():
            if ks:
                dur = max(dur, ks[-1][0])
    if dur <= 0:
        return None
    tracks = []
    for name, ks in rots.items():
        t, v = sample(ks, dur, fps, 'rotation')
        tracks.append({'name': name, 'attr': 'rotation', 'times': t, 'values': v})
    for name, ks in poss.items():
        t, v = sample(ks, dur, fps, 'translation')
        tracks.append({'name': name, 'attr': 'translation', 'times': t, 'values': v})
    for name, ks in scls.items():
        t, v = sample(ks, dur, fps, 'scale')
        tracks.append({'name': name, 'attr': 'scale', 'times': t, 'values': v})
    return {'name': c.m_Name, 'duration': dur, 'tracks': tracks}


ROT_ONLY = False


def inject(model, clips, out, prefix='LEG_'):
    js, bn = read_glb(model)
    n2i = {}
    for i, n in enumerate(js['nodes']):
        k = n.get('name')
        if k and k not in n2i:
            n2i[k] = i
    B = Bin(js, bn)
    made = []
    for clip in clips:
        chans, sams = [], []
        for tr in clip['tracks']:
            if ROT_ONLY and tr['attr'] != 'rotation':
                continue
            # 旧版曲线的 path 是完整层级，模型节点是叶名，取末段匹配
            leaf = tr['name'].split('/')[-1]
            ni = n2i.get(leaf, n2i.get(tr['name']))
            if ni is None:
                continue
            t = np.asarray(tr['times'], dtype=np.float32)
            v = np.asarray(tr['values'], dtype=np.float64)
            if tr['attr'] == 'rotation':
                # Unity 局部四元数 -> 本导出器约定（X 镜像）
                v = np.stack([v[:, 0], -v[:, 1], -v[:, 2], v[:, 3]], 1)
            elif tr['attr'] == 'translation':
                v = np.stack([-v[:, 0], v[:, 1], v[:, 2]], 1)
            ti = B.push(t, 5126, 'SCALAR', len(t), True)
            vi = B.push(np.ascontiguousarray(v, dtype=np.float32), 5126,
                        'VEC%d' % v.shape[1], len(v))
            sams.append({'input': ti, 'output': vi})
            chans.append({'sampler': len(sams) - 1,
                          'target': {'node': ni, 'path': tr['attr']}})
        if chans:
            js.setdefault('animations', []).append(
                {'name': prefix + clip['name'], 'samplers': sams, 'channels': chans})
            made.append((clip['name'], len(chans)))
    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(out, js, bn)
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--bundle', required=True)
    ap.add_argument('--glb', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--only', default='')
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--prefix', default='LEG_')
    ap.add_argument('--rot-only', action='store_true',
                    help='只套旋转（旧骨架与新模型骨长不同时，位移会拉长四肢）')
    a = ap.parse_args()

    global ROT_ONLY
    ROT_ONLY = a.rot_only
    import UnityPy
    env = UnityPy.load(a.bundle)
    want = set(x.strip() for x in a.only.split(',') if x.strip())
    clips = []
    for o in env.objects:
        if o.type.name != 'AnimationClip':
            continue
        c = o.read()
        if want and c.m_Name not in want:
            continue
        b = build_clip(c, a.fps)
        if b:
            clips.append(b)
            print('  %-16s %.2fs  %d 条曲线' % (b['name'], b['duration'], len(b['tracks'])))
    if not clips:
        print('没有可用片段'); return
    made = inject(a.glb, clips, a.out, a.prefix)
    print('注入 %d 段 -> %s' % (len(made), a.out))
    for n, k in made[:10]:
        print('   %-16s 通道 %d' % (n, k))


if __name__ == '__main__':
    main()
