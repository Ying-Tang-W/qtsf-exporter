# -*- coding: utf-8 -*-
"""pose_preview.py —— 把 GLB 的骨架姿势画成 PNG 线框图（无渲染器依赖）

用法:
  python pose_preview.py model.glb --anim Idle --frames 0,0.5,1.0,1.5 --out p.png

同时画「静止姿势」作参照。红=正面(x,y)，蓝=侧面(z,y)。
判断动画对不对，只看两件事：1) t=0 是否≈静止 2) 骨段长度是否守恒（不拉长）。
"""
import os, sys, argparse
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import rcParams

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from retarget_anim import read_glb, acc_array

rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
rcParams['axes.unicode_minus'] = False


def quat_mat(q):
    x, y, z, w = q
    n = np.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return np.eye(3)
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def slerp(a, b, t):
    a = np.asarray(a, float); b = np.asarray(b, float)
    d = float(np.dot(a, b))
    if d < 0:
        b, d = -b, -d
    if d > 0.9995:
        r = a + t * (b - a)
        return r / max(1e-9, np.linalg.norm(r))
    th = np.arccos(np.clip(d, -1, 1))
    return (np.sin((1 - t) * th) * a + np.sin(t * th) * b) / np.sin(th)


def sample(js, bn, anim, t):
    """返回 node -> (T, R, S) 的覆盖表"""
    out = {}
    for ch in anim['channels']:
        sm = anim['samplers'][ch['sampler']]
        ti = acc_array(js, bn, sm['input'])[:, 0]
        vo = acc_array(js, bn, sm['output'])
        if t <= ti[0]:
            v = vo[0]
        elif t >= ti[-1]:
            v = vo[-1]
        else:
            k = int(np.searchsorted(ti, t) - 1)
            u = (t - ti[k]) / max(1e-9, (ti[k + 1] - ti[k]))
            v = slerp(vo[k], vo[k + 1], u) if ch['target']['path'] == 'rotation' \
                else vo[k] * (1 - u) + vo[k + 1] * u
        out.setdefault(ch['target']['node'], {})[ch['target']['path']] = np.asarray(v, float)
    return out


def world(js, anim, t, bn):
    ov = sample(js, bn, anim, t) if anim else {}
    nodes = js['nodes']
    parent = {}
    for i, n in enumerate(nodes):
        for c in n.get('children', []):
            parent[c] = i
    W = {}

    def get(i):
        if i in W:
            return W[i]
        n = nodes[i]
        o = ov.get(i, {})
        tr = np.asarray(o.get('translation', n.get('translation', [0, 0, 0])), float)
        ro = np.asarray(o.get('rotation', n.get('rotation', [0, 0, 0, 1])), float)
        sc = np.asarray(o.get('scale', n.get('scale', [1, 1, 1])), float)
        L = np.eye(4)
        L[:3, :3] = quat_mat(ro) @ np.diag(sc)
        L[:3, 3] = tr
        M = L if i not in parent else get(parent[i]) @ L
        W[i] = M
        return M

    for i in range(len(nodes)):
        get(i)
    return W, parent


SKIP_KW = ('ErDuo', 'TouFa', 'WeiBa', 'Prop', 'Xtra', 'Fx', 'FX', 'San', 'mesh',
           'Lian', 'Point', 'Dummy', 'Bone_', 'weapon', 'Weapon')


def draw(ax, W, parent, nodes, plane, title):
    xs, ys = [], []
    for i, p in parent.items():
        nm = nodes[i].get('name') or ''
        if any(k in nm for k in SKIP_KW):
            continue
        a, b = W[p][:3, 3], W[i][:3, 3]
        if np.linalg.norm(a - b) > 0.6:      # 异常长骨段不画（挂点/特效）
            continue
        if plane == 0:      # 正面 x-y
            ax.plot([a[0], b[0]], [a[1], b[1]], '-', lw=1.0, color='#c0392b', alpha=.9)
            xs += [a[0], b[0]]; ys += [a[1], b[1]]
        else:               # 侧面 z-y
            ax.plot([a[2], b[2]], [a[1], b[1]], '-', lw=1.0, color='#2471a3', alpha=.9)
            xs += [a[2], b[2]]; ys += [a[1], b[1]]
    ax.set_title(title, fontsize=10)
    ax.set_aspect('equal')
    if xs:
        ax.set_xlim(min(xs) - .3, max(xs) + .3)
        ax.set_ylim(min(ys) - .2, max(ys) + .2)
    ax.grid(alpha=.2, lw=.4)


def main():
    a = argparse.ArgumentParser()
    a.add_argument('glb')
    a.add_argument('--anim', default='')
    a.add_argument('--frames', default='0,0.5,1.0')
    a.add_argument('--out', default=None)
    g = a.parse_args()

    js, bn = read_glb(g.glb)
    nodes = js['nodes']
    anim = None
    if g.anim:
        for an in js.get('animations', []):
            if g.anim.lower() in (an.get('name') or '').lower():
                anim = an; break
        if anim is None:
            print('可用动画:', [x.get('name') for x in js.get('animations', [])][:40])
            return
    ts = [float(x) for x in g.frames.split(',')]
    cols = len(ts) + 1
    fig, axes = plt.subplots(2, cols, figsize=(3.4 * cols, 7.2))
    W0, par = world(js, None, 0, bn)
    for r, plane in enumerate((0, 1)):
        draw(axes[r][0], W0, par, nodes, plane, 'rest' + (' 正面' if plane == 0 else ' 侧面'))
        for c, t in enumerate(ts):
            W, _ = world(js, anim, t, bn)
            draw(axes[r][c + 1], W, par, nodes, plane, '%s t=%.2f' % (gan(anim, g.anim), t))
    fig.tight_layout()
    out = g.out or (os.path.splitext(g.glb)[0] + '_pose.png')
    fig.savefig(out, dpi=110)
    print('→', out)


def gan(anim, s):
    return (anim.get('name') if anim else (s or 'rest'))


if __name__ == '__main__':
    main()
