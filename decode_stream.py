# -*- coding: utf-8 -*-
"""decode_stream.py —— 用「流区 Hermite 曲线」直接还原压缩型 AnimationClip

结论（已实测）：
  * 流区里每条曲线是一串稀疏关键点，每点 4 个系数 (a,b,c,d)，含义是
        f(t) = a·u³ + b·u² + c·u + d,   u = t - 该键时刻
    相邻两段在键时刻的取值严格连续（实测误差 0.00000），说明这就是原始动画
    数据的等价表示 —— 不是「丢失了很多帧」，而是 Unity 的关键帧压缩表示。
  * 曲线号排布：前 4·N 条是旋转（每 4 条一组构成单位四元数），其后是
    位移/缩放等其它通道。
  * 绑定顺序 = 路径链表的顺序，第 i 组链路的末元素就是第 i 个绑定的节点名。

所以压缩片段不需要解「密集量化块」也能拿到完整动画。

用法：
  python decode_stream.py <clip.anim.bin> [--glb model.glb --out x.glb]
"""
import os, sys, json, struct, argparse
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import anim_parser as ap
import decode_compressed as dc


def load_clip(path):
    b = open(path, 'rb').read()
    name, o0 = ap.rs(b, 0)
    r = ap.R(b, o0); r.o += 32; r.o = (r.o + 3) & ~3
    rate = r.f32(); wrap = r.i32(); r.o += 24; r.u32()
    frames, cc, dinfo, after = ap.try_stream(b, r.o)
    names, nodes = dc.read_tables(b, after)

    curves = {}
    for t, ks in frames:
        for idx, co in ks:
            curves.setdefault(idx, []).append((t, np.array(co, float)))
    for k in curves:
        curves[k].sort(key=lambda x: x[0])

    # 前 4·N 条曲线是旋转：按四元数模长判据找出 N
    nrot = 0
    for i in range(cc // 4):
        q = [curves.get(4 * i + k) for k in range(4)]
        if any(x is None for x in q):
            break
        keys = set(t for t, _ in q[0])
        for x in q[1:]:
            keys &= set(t for t, _ in x)
        if not keys:
            break
        vals = np.array([[dict(x)[t][3] for x in q] for t in sorted(keys)])
        nrm = np.linalg.norm(vals, axis=1)
        if np.mean((nrm > 0.95) & (nrm < 1.05)) < 0.8:
            break
        nrot += 1

    stop = max((max(t for t, _ in v) for v in curves.values()), default=0.0)
    return {'name': name, 'rate': rate, 'wrap': wrap, 'cc': cc, 'frames': len(frames),
            'curves': curves, 'nrot': nrot, 'names': names, 'groups': nodes,
            'stop': stop, 'size': len(b)}


def eval_curve(keys, t):
    """Hermite 段求值：a·u³+b·u²+c·u+d"""
    i = 0
    n = len(keys)
    while i + 1 < n and keys[i + 1][0] <= t:
        i += 1
    t0, co = keys[i]
    if i + 1 < n:
        t1 = keys[i + 1][0]
        u = min(max(t - t0, 0.0), t1 - t0)
    else:
        u = max(t - t0, 0.0)
    a, b, c, d = co
    return a * u ** 3 + b * u ** 2 + c * u + d


def sample_rotations(clip, fps=None, max_frames=600):
    """把前 nrot 组旋转采样成 [{name, times, quats}]"""
    fps = fps or clip['rate'] or 30.0
    dur = clip['stop']
    n = int(round(dur * fps)) + 1
    step = max(1, int(np.ceil(n / max_frames)))
    times = np.arange(0, n, step, dtype=np.float64) / fps
    out = []
    for i in range(clip['nrot']):
        grp = clip['groups'][i] if i < len(clip['groups']) else None
        if not grp:
            continue
        node = grp if isinstance(grp, str) else grp
        nm = clip['names'][node] if 0 <= node < len(clip['names']) else None
        if nm is None:
            continue
        q = [clip['curves'].get(4 * i + k) for k in range(4)]
        if any(x is None for x in q):
            continue
        vals = np.zeros((len(times), 4))
        for k in range(4):
            vals[:, k] = [eval_curve(q[k], t) for t in times]
        nrm = np.linalg.norm(vals, axis=1, keepdims=True)
        nrm[nrm < 1e-9] = 1.0
        vals = vals / nrm
        for k in range(1, len(vals)):
            if np.dot(vals[k], vals[k - 1]) < 0:
                vals[k] = -vals[k]
        out.append({'name': nm.split('/')[-1], 'times': times, 'quats': vals})
    return out


def inject(model_path, tracks, out_path, name):
    from retarget_anim import read_glb, write_glb, Bin
    js, bn = read_glb(model_path)
    n2i = {}
    for i, nd in enumerate(js['nodes']):
        nm = nd.get('name')
        if nm and nm not in n2i:
            n2i[nm] = i
    B = Bin(js, bn)
    chans, sams, hit, miss = [], [], [], []
    for tr in tracks:
        ni = n2i.get(tr['name'])
        if ni is None:
            miss.append(tr['name'])
            continue
        hit.append(tr['name'])
        t = np.ascontiguousarray(tr['times'], np.float32)
        v = np.ascontiguousarray(tr['quats'], np.float64)
        v = np.stack([v[:, 0], -v[:, 1], -v[:, 2], v[:, 3]], 1)   # X 镜像约定
        ti = B.push(t, 5126, 'SCALAR', len(t), True)
        vi = B.push(np.ascontiguousarray(v, np.float32), 5126, 'VEC4', len(v))
        sams.append({'input': ti, 'output': vi})
        chans.append({'sampler': len(sams) - 1, 'target': {'node': ni, 'path': 'rotation'}})
    if not chans:
        raise SystemExit('没有通道命中骨架')
    js.setdefault('animations', []).append({'name': name, 'samplers': sams, 'channels': chans})
    js['buffers'][0]['byteLength'] = len(bn)
    write_glb(out_path, js, bn)
    print('命中 %d 通道，未命中 %d' % (len(hit), len(miss)))
    if miss:
        print('  未命中样例:', miss[:8])


def main():
    a = argparse.ArgumentParser()
    a.add_argument('clip')
    a.add_argument('--glb', default=None)
    a.add_argument('--out', default=None)
    a.add_argument('--name', default=None)
    a.add_argument('--json', default=None)
    args = a.parse_args()

    c = load_clip(args.clip)
    print('片段 %-20s size=%-8d cc=%-4d 帧=%-4d 旋转绑定=%-4d 时长=%.2fs 路径=%d 组=%d'
          % (c['name'], c['size'], c['cc'], c['frames'], c['nrot'], c['stop'],
             len(c['names']), len(c['groups'])))
    tr = sample_rotations(c)
    print('采样轨道 %d 条，样点 %d' % (len(tr), len(tr[0]['times']) if tr else 0))
    if tr:
        print('  样例骨名:', [t['name'] for t in tr[:6]])
    if args.json:
        json.dump({'name': c['name'], 'nrot': c['nrot'], 'stop': c['stop'],
                   'tracks': [{'name': t['name'], 'times': t['times'].tolist(),
                               'quats': t['quats'].tolist()} for t in tr]},
                  open(args.json, 'w', encoding='utf-8'), ensure_ascii=False)
        print('轨道 →', args.json)
    if args.glb:
        inject(args.glb, tr, args.out or args.glb.replace('.glb', '_s.glb'),
               args.name or ('S_' + c['name']))


if __name__ == '__main__':
    main()
